#!/usr/bin/env python3
import os
import re
import shutil
import subprocess
from pathlib import Path

# NOTE: Do NOT import anything here that needs be built (e.g. params)
from openpilot.common.basedir import BASEDIR
from openpilot.common.spinner import Spinner
from openpilot.common.text_window import TextWindow
from openpilot.common.swaglog import cloudlog, add_file_handler
from openpilot.system.hardware import HARDWARE, AGNOS
from openpilot.system.updated import previous_version
from openpilot.system.version import get_build_metadata

MAX_CACHE_SIZE = 4e9 if "CI" in os.environ else 2e9
CACHE_DIR = Path("/data/scons_cache" if AGNOS else "/tmp/scons_cache")

# The comma three can lose its power at any time, since it's usually powered by the car.
# What was written in the seconds before that is often empty afterwards.
UNFINISHED_BUILD = ".build_unfinished"
CLEANED_BUILD = ".build_cleaned"

COMPILE_ERROR = re.compile(rb"([^\s:\0]+):\d+:\d+: (fatal )?error: ")

TOTAL_SCONS_NODES = 2280
MAX_BUILD_PROGRESS = 100

def prepare_after_power_loss() -> bool:
  """Returns whether an earlier build of this version didn't finish."""
  # scons doesn't check what it finds in its cache, and an empty config or lock in there even makes every build fail
  for f in CACHE_DIR.rglob('*'):
    if f.is_file() and f.stat().st_size == 0:
      f.unlink()

  unfinished = Path(BASEDIR) / UNFINISHED_BUILD
  was_unfinished = unfinished.exists()
  if was_unfinished:
    # without this file, scons takes the finished files from its cache, instead of trusting the ones in the tree
    (Path(BASEDIR) / ".sconsign.dblite").unlink(missing_ok=True)
  unfinished.touch()
  return was_unfinished

def is_code_wrong(compile_output: list[bytes]) -> bool:
  """Whether the compiler only complained about files from git. A damaged file that was generated also causes errors in those."""
  paths = {os.path.normpath(os.path.join(BASEDIR, os.fsdecode(match[1]))) for line in compile_output if (match := COMPILE_ERROR.match(line))}
  paths = {os.path.relpath(path, BASEDIR) for path in paths if path.startswith(f"{BASEDIR}/")}  # the others are from the operating system
  if not paths:
    return False
  known = subprocess.run(["git", "ls-files", "--recurse-submodules", "--", *paths], cwd=BASEDIR, capture_output=True, encoding="utf8")
  return paths <= set(known.stdout.splitlines())

def build(spinner: Spinner, dirty: bool = False, minimal: bool = False) -> None:
  env = os.environ.copy()
  env['SCONS_PROGRESS'] = "1"
  nproc = os.cpu_count()
  if nproc is None:
    nproc = 2

  extra_args = ["--minimal"] if minimal else []

  if AGNOS:
    HARDWARE.set_power_save(False)
    os.sched_setaffinity(0, range(8))  # ensure we can use the isolcpus cores

  was_unfinished = prepare_after_power_loss()
  cleaned = Path(BASEDIR) / CLEANED_BUILD

  # building with all cores can result in using too
  # much memory, so retry with less parallelism
  compile_output: list[bytes] = []
  for n, clean in ((nproc, False), (nproc/2, False), (1, False), (nproc/2, True)):
    if clean:
      # A damaged file could be the reason, so start over once. This takes long, so it's not repeated on every boot.
      if not AGNOS or cleaned.exists():
        break
      if not was_unfinished and is_code_wrong(compile_output) and previous_version.find_previous() is not None:
        break
      cleaned.touch()
      shutil.rmtree(CACHE_DIR, ignore_errors=True)
      subprocess.run(["scons", "-c", *extra_args], cwd=BASEDIR, env=env)

    compile_output.clear()
    with subprocess.Popen(["scons", f"-j{int(n)}", "--cache-populate", *extra_args], cwd=BASEDIR, env=env, stderr=subprocess.PIPE) as scons:
      assert scons.stderr is not None

      # Read progress from stderr and update spinner
      while scons.poll() is None:
        try:
          line = scons.stderr.readline().rstrip()

          prefix = b'progress: '
          if line.startswith(prefix):
            i = int(line[len(prefix):])
            spinner.update_progress(MAX_BUILD_PROGRESS * min(1., i / TOTAL_SCONS_NODES), 100.)
          elif len(line):
            compile_output.append(line)
            print(line.decode('utf8', 'replace'))
        except Exception:
          pass

      if scons.returncode == 0:
        break

      # Read remaining output
      compile_output += scons.stderr.read().split(b'\n')

  if scons.returncode != 0:
    # Build failed log errors
    error_s = b"\n".join(compile_output).decode('utf8', 'replace')
    add_file_handler(cloudlog)
    cloudlog.error("scons build failed\n" + error_s)

    spinner.close()
    # it's negative when something stopped scons, which says nothing about this version
    if scons.returncode > 0 and previous_version.replace_failed_build(error_s):
      exit(1)

    # Show TextWindow
    if not os.getenv("CI"):
      with TextWindow("openpilot failed to build\n \n" + error_s) as t:
        t.wait_for_exit()
    exit(1)

  # enforce max cache size
  cache_files = [f for f in CACHE_DIR.rglob('*') if f.is_file()]
  cache_files.sort(key=lambda f: f.stat().st_mtime)
  cache_size = sum(f.stat().st_size for f in cache_files)
  for f in cache_files:
    if cache_size < MAX_CACHE_SIZE:
      break
    cache_size -= f.stat().st_size
    f.unlink()

  # from here on, a power loss can't damage the build
  os.sync()
  for name in (UNFINISHED_BUILD, CLEANED_BUILD):
    (Path(BASEDIR) / name).unlink(missing_ok=True)
  previous_version.build_succeeded()


if __name__ == "__main__":
  if previous_version.replace_known_failure():
    exit(1)

  spinner = Spinner()
  spinner.update_progress(0, 100)
  build_metadata = get_build_metadata()
  build(spinner, build_metadata.openpilot.is_dirty, minimal = AGNOS)
