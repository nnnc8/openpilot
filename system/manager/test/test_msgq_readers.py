"""
A msgq service has room for NUM_READERS subscribers. When one more joins, all of them are evicted, come back and
evict each other again: every one of them only gets about a fifth of the messages, which shows up as invalid data
and communication issues all over the place. Nothing in the running system says so, hence this check on the sources.
"""
import ast
import re
from collections import defaultdict
from pathlib import Path

from cereal import car
from cereal.services import SERVICE_LIST
from openpilot.common.basedir import BASEDIR
from openpilot.common.params import Params
from openpilot.system.manager.process import NativeProcess
from openpilot.system.manager.process_config import procs

ROOT = Path(BASEDIR)
NEVER_ON_DEVICE = {"webcamerad", "raylib_ui", "_pandad"}
# processes whose subscriptions aren't in the file that the manager starts
EXTRA_SOURCES = {
  "manage_athenad": ["system/athena/athenad.py"],
  "pandad": ["selfdrive/pandad/pandad.cc"],
  "selfdrived": ["selfdrive/car/car_specific.py"],
}


def python_subscriptions(source: str) -> set[str]:
  tree = ast.parse(source)
  lists = defaultdict(list)  # self.camera_packets = [...]
  for node in ast.walk(tree):
    if isinstance(node, ast.Assign):
      for target in node.targets:
        lists[ast.unparse(target)].append(node.value)

  found = set()
  for node in ast.walk(tree):
    if isinstance(node, ast.Call) and node.args and ast.unparse(node.func).split(".")[-1] in ("SubMaster", "sub_sock"):
      for arg in ast.walk(node.args[0]):
        for value in [arg, *(lists[ast.unparse(arg)] if isinstance(arg, ast.Name | ast.Attribute) else [])]:
          found |= {c.value for c in ast.walk(value) if isinstance(c, ast.Constant) and isinstance(c.value, str)}
  return found & SERVICE_LIST.keys()


def cpp_subscriptions(source: str) -> set[str]:
  statements = [s for s in source.split(";") if re.search(r"SubMaster|SubSocket::create|service_list = ", s)]
  return set(re.findall(r'"(\w+)"', "".join(statements))) & SERVICE_LIST.keys()


def subscriptions(proc) -> set[str]:
  if proc.name == "loggerd":
    return {name for name, service in SERVICE_LIST.items() if service.should_log}

  if isinstance(proc, NativeProcess):
    sources = [p for p in (ROOT / proc.cwd).rglob("*.cc") if "test" not in str(p.relative_to(ROOT))]
  else:
    sources = [ROOT / (proc.module.replace(".", "/") + ".py")]
  sources += [ROOT / p for p in EXTRA_SOURCES.get(proc.name, [])]

  parsers = {".py": python_subscriptions, ".cc": cpp_subscriptions}
  return set().union(*(parsers[p.suffix](p.read_text()) for p in sources))


def test_no_service_has_too_many_readers():
  limit = int(re.search(r"#define NUM_READERS (\d+)", (ROOT / "msgq_repo/msgq/msgq.h").read_text()).group(1))

  readers = defaultdict(set)
  readers_onroad = [p for p in procs if p.name not in NEVER_ON_DEVICE and p.should_run(True, Params(), car.CarParams.new_message())]
  for proc in readers_onroad:
    for service in subscriptions(proc):
      readers[service].add(proc.name)

  # the parsers above still understand the sources
  assert {"selfdrived", "controlsd", "plannerd", "modeld", "loggerd", "ui", "locationd_llk"} <= readers["carState"]
  assert {"soundd", "pandad", "hardwared"} <= readers["selfdriveState"]

  too_many = {service: sorted(names) for service, names in readers.items() if len(names) > limit}
  assert not too_many, f"msgq can't serve more than {limit} readers"
