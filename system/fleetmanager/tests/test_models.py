import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import time

import psutil
import pytest

from openpilot.common.basedir import BASEDIR
from openpilot.common.params import Params
from openpilot.system.fleetmanager import fleet_manager, models
from openpilot.system.fleetmanager.tests.test_fleet_manager import client, user, vehicle  # noqa: F401
from openpilot.system.fleetmanager.tests.test_settings_backup import translations  # noqa: F401
from openpilot.system.fleetmanager.vehicle import DRIVE, OFF, PARK
from openpilot.tools import model_selector

FILE = b"model" * 250_000
REAL_SELECTOR = models.SELECTOR


def manifest_model(model_id, added_at, content=FILE, **values):
  spec = {"size": len(content), "sha256": hashlib.sha256(content).hexdigest()}
  return {"id": model_id, "name": model_id, "added_at": added_at, "base_url": "https://example.test", "files": {"driving_supercombo.onnx": spec}, **values}


MODELS = [manifest_model("Old", "2026-01-01"), manifest_model("New", "2026-12-01"), manifest_model("Fast", "2026-11-01"),
          manifest_model("Close", "2026-10-02"), manifest_model("Slow", "2026-10-01"),
          manifest_model("Future", "2026-12-24", minimum_selector_version=99)]


def add_bundle(cache_root, model, compiled=True, **bundle):
  directory = model_selector.bundle_dir_for_model(cache_root, model)
  directory.mkdir(parents=True)
  (directory / "driving_supercombo.onnx").write_bytes(FILE)
  if compiled:
    for name in ("driving_supercombo_metadata.pkl", "driving_supercombo_tinygrad.pkl"):
      (directory / name).write_bytes(b"x")
    (directory / "bundle.json").write_text(json.dumps({"id": model["id"], "name": model["name"], **bundle}))
  return directory


@pytest.fixture
def cache_root(tmp_path, monkeypatch):
  root = tmp_path / "models"
  monkeypatch.setenv("OPENPILOT_MODEL_CACHE", str(root))
  monkeypatch.setattr(model_selector, "load_cached_manifest", lambda _: {"models": MODELS})
  monkeypatch.setattr(fleet_manager, "installer", models.Installer())
  old, _, fast, close, slow, _ = MODELS
  add_bundle(root, old, compiled=False)
  add_bundle(root, fast, benchmark_ms=31.5)
  add_bundle(root, close, benchmark_ms=37.)
  add_bundle(root, slow, benchmark_ms=55.)
  model_selector.activate_bundle(root, model_selector.bundle_dir_for_model(root, slow))
  yield root
  fleet_manager.installer.stop("end of the test")


@pytest.fixture
def selector(cache_root, tmp_path, monkeypatch):
  """Replaces the model selector, but it doesn't change what gets asked for."""
  def replace(code):
    script = tmp_path / "selector.py"
    script.write_text(f"import subprocess, sys, time\n{code}")
    monkeypatch.setattr(models, "SELECTOR", str(script))
  replace("print('MODEL_STATUS activating')")
  return replace


@pytest.fixture
def car(vehicle, monkeypatch):  # noqa: F811
  def set_state(state):
    vehicle(state)
    monkeypatch.setattr(models, "get_vehicle_state", lambda params: state)
    Params().put_bool("IsOnroad", state != OFF)
  set_state(OFF)
  return set_state


def wait_for(condition, seconds=10):
  end = time.monotonic() + seconds
  while not condition():
    assert time.monotonic() < end, fleet_manager.installer.get_status()
    time.sleep(0.01)


def finish():
  wait_for(lambda: fleet_manager.installer.process is None)
  return fleet_manager.installer.get_status()


def test_list(user, car, cache_root):  # noqa: F811
  listed = user.get("/api/models").json
  assert [tuple(model[key] for key in ("name", "ready", "cached", "active", "speed", "close", "slow")) for model in listed] == [
    ("New", False, False, False, None, False, False),
    ("Fast", True, True, False, 31.5, False, False),
    ("Close", True, True, False, 37., True, False),
    ("Slow", False, True, True, 55., False, True),
    ("Old", False, True, False, None, False, False)]


def test_nothing_while_driving(user, car, selector):  # noqa: F811
  car(DRIVE)
  assert user.get("/api/models").status_code == 423
  for model_id in (None, "Fast", "New"):
    assert user.post("/api/models", json={"id": model_id}).status_code == 423
  assert fleet_manager.installer.process is None and fleet_manager.installer.get_status() == {"state": "idle"}
  assert user.get("/api/updates").json["state"] == DRIVE  # only looking


def test_installing_needs_the_car_to_be_off(user, car, selector):  # noqa: F811
  car(PARK)
  for model_id in ("New", "Old", "Slow"):  # a slow one gets measured again
    response = user.post("/api/models", json={"id": model_id})
    assert response.status_code == 423 and "ACC" in response.json["error"]
  assert fleet_manager.installer.process is None

  car(OFF)
  assert user.post("/api/models", json={"id": "New"}).status_code == 200
  assert finish() == {"state": "done", "name": "New", "restarting": False}
  assert not Params().get_bool("OnroadCycleRequested")


def test_switching_in_park(user, car, selector):  # noqa: F811
  params = Params()
  car(PARK)
  params.put_bool("IsEngaged", True)
  for model_id in (None, "Fast"):
    assert user.post("/api/models", json={"id": model_id}).status_code == 423
  params.put_bool("IsEngaged", False)
  for model_id, name in ((None, "內建模型"), ("Fast", "Fast")):
    params.remove("OnroadCycleRequested")
    assert user.post("/api/models", json={"id": model_id}).status_code == 200
    assert finish() == {"state": "done", "name": name, "restarting": True}
    assert params.get_bool("OnroadCycleRequested")

  # the new model is used now, so the message disappears
  fleet_manager.installer.check(DRIVE)
  assert fleet_manager.installer.get_status() == {"state": "idle"}


def test_openpilot_is_not_restarted_while_driving(user, car, selector):  # noqa: F811
  car(PARK)
  selector("sys.stdin.read(); time.sleep(0.5)")
  assert user.post("/api/models", json={"id": "Fast"}).status_code == 200
  car(DRIVE)
  assert finish()["restarting"] is False
  assert not Params().get_bool("OnroadCycleRequested")


PROCESS_TREE = """
code = "import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)']); time.sleep(600)"
child = subprocess.Popen([sys.executable, "-c", code])
print("MODEL_STATUS {status} driving_supercombo", flush=True)
time.sleep(600)
"""


@pytest.mark.parametrize("model_id, status, ok, stops, text", [
  ("New", "validating", OFF, PARK, "ACC"),
  ("New", "compiling", OFF, DRIVE, "ACC"),
  ("Fast", "activating", PARK, DRIVE, "P 檔"),
  ("Fast", "compiling", OFF, PARK, "ACC"),  # one of its files turned out to be damaged
])
def test_stops_when_the_car_starts(user, car, selector, cache_root, model_id, status, ok, stops, text):  # noqa: F811
  selector(PROCESS_TREE.format(status=status))
  active = model_selector.active_bundle_target(cache_root)
  car(ok)
  assert user.post("/api/models", json={"id": model_id}).status_code == 200
  installer = fleet_manager.installer
  selecting = psutil.Process(installer.process.pid)
  wait_for(lambda: len(selecting.children(recursive=True)) == 2 and installer.get_status()["step"] == models.STEPS[status])
  processes = [selecting, *selecting.children(recursive=True)]

  installer.check(ok)
  time.sleep(0.1)
  assert installer.get_status()["state"] == "running"

  car(stops)
  installer.check(stops)
  assert finish()["state"] == "stopped" and text in installer.get_status()["error"]
  wait_for(lambda: not any(process.is_running() and process.status() != psutil.STATUS_ZOMBIE for process in processes))
  assert model_selector.active_bundle_target(cache_root) == active
  assert not Params().get_bool("OnroadCycleRequested")


def test_cancel(user, car, selector):  # noqa: F811
  assert user.post("/api/models/cancel", json={}).status_code == 200  # nothing to do
  selector("time.sleep(600)")
  user.post("/api/models", json={"id": "New"})
  assert user.post("/api/models/cancel", data="{}").status_code == 400
  assert user.post("/api/models/cancel", json={}).status_code == 200
  assert finish() == {"state": "stopped", "name": "New", "error": "已取消，仍使用原本的模型。"}
  selector("")
  assert user.post("/api/models", json={"id": "New"}).status_code == 200
  assert finish()["state"] == "done"


def test_progress(user, car, selector):  # noqa: F811
  selector("""
print("MODEL_STATUS downloading driving_supercombo.onnx")
print("MODEL_PROGRESS driving_supercombo.onnx 30 120", flush=True)
time.sleep(0.5)
print("MODEL_STATUS compiling driving_supercombo", flush=True)
print("something else, like MODEL_PROGRESS")
time.sleep(0.5)
print("MODEL_SPEED 33.3 40 35")
""")
  user.post("/api/models", json={"id": "New"})

  def install():
    return user.get("/api/updates").json["install"]
  wait_for(lambda: install().get("percent") == 25)
  assert install()["step"] == "下載中"
  wait_for(lambda: install()["step"] == "編譯中")
  assert install() == {"state": "running", "name": "New", "step": "編譯中", "percent": None, "seconds": 0}
  assert finish() == {"state": "done", "name": "New", "speed": 33.3, "limit": 40., "good": 35., "restarting": False}


@pytest.mark.parametrize("reason", [*models.ERRORS, "a new one"])
def test_failure(user, car, selector, reason):  # noqa: F811
  car(PARK)
  selector(f"print('MODEL_ERROR {reason}'); print('MODEL_ERROR_LINE ' + 'x' * 1000); print('MODEL_ERROR_LINE cause'); sys.exit(1)")
  user.post("/api/models", json={"id": "Fast"})
  assert finish() == {"state": "failed", "name": "Fast", "error": models.ERRORS.get(reason, "發生未預期的錯誤。"),
                      "details": ["x" * models.SHOWN_ERROR_CHARACTERS, "cause"]}
  assert not Params().get_bool("OnroadCycleRequested")
  # it stays until the next one, also when the car drives in between
  fleet_manager.installer.check(DRIVE)
  assert fleet_manager.installer.get_status()["state"] == "failed"


def test_too_slow(user, car, selector):  # noqa: F811
  selector("print('MODEL_SPEED 45.2 40 35'); print('MODEL_ERROR slow'); sys.exit(1)")
  user.post("/api/models", json={"id": "New"})
  assert finish() == {"state": "failed", "name": "New", "speed": 45.2, "limit": 40., "good": 35., "error": models.ERRORS["slow"], "details": []}


def test_one_at_a_time(user, car, selector):  # noqa: F811
  selector("time.sleep(600)")
  assert user.post("/api/models", json={"id": "New"}).status_code == 200
  for model_id in (None, "Fast"):
    response = user.post("/api/models", json={"id": model_id})
    assert response.status_code == 409 and "還在安裝中" in response.json["error"]
  assert fleet_manager.installer.get_status()["name"] == "New"


def test_while_the_device_installs_another_one(user, car, cache_root):  # noqa: F811
  (cache_root / model_selector.CACHE_TMP_DIR).mkdir()
  with (cache_root / model_selector.CACHE_LOCK_NAME).open("w") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    user.post("/api/models", json={"id": "New"})
    status = finish()
  assert status["state"] == "failed" and status["error"] == "另一個模型還在安裝中，請稍候再試。"


def test_the_built_in_model_can_always_be_selected(user, car, cache_root, monkeypatch):  # noqa: F811
  def fail(*_, **__):
    raise OSError("no connection")
  monkeypatch.setattr(model_selector, "load_cached_manifest", fail)
  monkeypatch.setattr(model_selector, "sync_manifest", fail)
  params = Params()
  params.put("DrivingModelV5", "Slow")
  params.put("DrivingModelNameV5", "Slow")
  car(PARK)
  assert user.get("/api/models").status_code == 503
  assert user.post("/api/models", json={"id": "Fast"}).status_code == 503

  assert user.post("/api/models", json={"id": None}).status_code == 200
  assert finish() == {"state": "done", "name": "內建模型", "restarting": True}
  assert model_selector.active_bundle_target(cache_root) is None
  assert params.get("DrivingModelV5") is None and user.get("/api/updates").json["model"] == "內建模型"


@pytest.mark.parametrize("body, status", [({"id": "Future"}, 404), ({"id": "../../x"}, 404), ({"id": "https://example.test"}, 404),
                                          ({"id": ["New"]}, 404), ({"url": "https://example.test"}, 400), ({}, 400)])
def test_only_models_of_the_list(user, car, selector, body, status):  # noqa: F811
  assert user.post("/api/models", json=body).status_code == status
  assert user.post("/api/models", data=json.dumps({"id": "New"})).status_code == 400  # what another website could send
  assert fleet_manager.installer.get_status() == {"state": "idle"}


def test_name_of_the_model_in_use(cache_root):
  params = Params()
  assert models.get_active_name(params).startswith("Slow-")
  params.put("DrivingModelNameV5", "Slow")
  assert models.get_active_name(params) == "Slow"
  params.put("DrivingModelNameV5", "Stock (Slow failed to load)")
  assert models.get_active_name(params) == "內建模型（Slow 載入失敗）"
  model_selector.activate_built_in_model(cache_root)
  assert models.get_active_name(params) == "內建模型"


def test_texts_and_reasons(translations):  # noqa: F811
  for text in (*models.STEPS.values(), *models.ERRORS.values(), models.BUILT_IN):
    assert text in translations, text
  with open(REAL_SELECTOR) as f:
    source = f.read()
  assert {*re.findall(r'(?:InstallError|failing_as)\(\s*"(\w+)"', source), "other"} == models.ERRORS.keys()
  assert all(f"MODEL_STATUS {status}" in source for status in models.STEPS)


def test_the_speed_is_measured_on_all_cores(user, car, selector):  # noqa: F811
  selector("time.sleep(600)")
  cores = os.sched_getaffinity(0)
  os.sched_setaffinity(0, {min(cores)})  # like manage_fleetmanager does with the small ones
  try:
    user.post("/api/models", json={"id": "New"})
    assert os.sched_getaffinity(fleet_manager.installer.process.pid) >= cores
    fleet_manager.installer.stop("")
    finish()

    car(PARK)  # openpilot is running, and nothing gets measured
    user.post("/api/models", json={"id": "Fast"})
    assert os.sched_getaffinity(fleet_manager.installer.process.pid) == {min(cores)}
  finally:
    os.sched_setaffinity(0, cores)


def test_command(user, car, cache_root, monkeypatch):  # noqa: F811
  commands, priorities = [], []
  popen = subprocess.Popen
  monkeypatch.setattr(models.os, "setpriority", lambda _, pid, priority: priorities.append(priority))
  monkeypatch.setattr(models.subprocess, "Popen", lambda command, **options: commands.append(command) or popen([sys.executable, "-c", ""], **options))
  user.post("/api/models", json={"id": "New"})
  finish()
  assert priorities == [0]  # the speed of the model gets measured
  user.post("/api/models", json={"id": None})
  finish()
  assert priorities == [0]
  selector_command = [sys.executable, os.path.join(BASEDIR, "tools/model_selector.py"), "--cache-root", str(cache_root)]
  assert commands == [[*selector_command, "install", "New", "--repo-root", BASEDIR, "--python-bin", sys.executable], [*selector_command, "stock"]]
