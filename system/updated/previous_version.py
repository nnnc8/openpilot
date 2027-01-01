"""The way back when a new version can't be built on the device.

To install an update, the launch script moves the version that was running to old_openpilot. It stays there until updated
starts, so a new version that can't be built can still trade places with it. The power can be lost at any time, so:

- The failure is written down first. That version isn't built again while there is a previous one, or downloaded again.
- The two trade places in a single step, so there is always a complete version in /data/openpilot.

Then the launch script starts over with the version that's there now. If that one is too old to know about the failure, it
installs the same update again, which makes room again right away.

build.py uses this before the params are built, so they can't be used in here. When something goes wrong in here, it's as if
there was no previous version: openpilot can't start when an exception gets out.
"""
import ctypes
import json
import os
import subprocess
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from openpilot.common.basedir import BASEDIR
from openpilot.common.swaglog import cloudlog
from openpilot.system.hardware import HARDWARE

PREVIOUS = Path("/data/safe_staging/old_openpilot")
RECORD = Path("/data/failed_build.json")
LOG_DIR = Path("/data/community/crashes")  # shown by fleetmanager

# without these, the previous version would have to be built first
NEEDED = ("launch_chffrplus.sh", "selfdrive/ui/ui", "system/camerad/camerad", "system/loggerd/loggerd")

SHOWN_ERRORS = 3
SHOWN_CHARACTERS = 300
LOGGED_CHARACTERS = 50_000
FIRST_NOTICE = 25  # s
NEXT_NOTICE = 8    # s

AT_FDCWD = -100
RENAME_EXCHANGE = 2


@dataclass
class FailedBuild:
  commit: str
  branch: str
  previous: str  # the commit that took its place
  errors: list[str]

  def __str__(self) -> str:
    return "\n".join((f"{self.branch} {self.commit[:7]}", *self.errors))


def get_failed_build() -> FailedBuild | None:
  try:
    return FailedBuild(**json.loads(RECORD.read_text()))
  except FileNotFoundError:
    return None
  except (OSError, ValueError, TypeError):
    cloudlog.exception("failed to read what couldn't be built")
    return None


def forget_failed_build() -> None:
  RECORD.unlink(missing_ok=True)


def build_succeeded() -> None:
  """An earlier failure doesn't matter anymore, unless this is the version that took over because of it."""
  try:
    failed = get_failed_build()
    if failed is None or failed.previous != _git(BASEDIR, "rev-parse", "HEAD"):
      forget_failed_build()
  except Exception:
    cloudlog.exception("failed to forget what couldn't be built")


def find_previous() -> str | None:
  """Returns the commit of the previous version, if that one can take over."""
  if not all(os.access(PREVIOUS / name, os.X_OK) for name in NEEDED):
    return None

  try:
    previous = _git(PREVIOUS, "rev-parse", "HEAD")
    failed = get_failed_build()
    if failed is not None and failed.commit == previous:
      return None
    # what somebody changed here would be deleted together with this version
    if _git_status(BASEDIR):
      return None
    # updated deletes it, and that can be interrupted too
    if any("D" in line[:2] for line in _git_status(PREVIOUS)):
      return None
    # it would replace the operating system first
    needs_os = _run(["bash", "-c", "unset AGNOS_VERSION; source ./launch_env.sh; echo $AGNOS_VERSION"], PREVIOUS)
    return previous if needs_os == HARDWARE.get_os_version() else None
  except Exception:
    cloudlog.exception("failed to check the previous version")
    return None


def replace_failed_build(output: str) -> bool:
  """Called when this version can't be built. When this returns True, the previous one is in its place."""
  previous = find_previous()
  if previous is None:
    return False

  try:
    commit, branch = _git(BASEDIR, "rev-parse", "HEAD"), _git(BASEDIR, "rev-parse", "--abbrev-ref", "HEAD")
    failed = FailedBuild(commit, branch, previous, _find_errors(output))
    _write_record(failed)
  except Exception:
    cloudlog.exception("failed to write down what couldn't be built")
    return False
  _write_log(failed, output)
  return _trade_places(failed, FIRST_NOTICE)


def replace_known_failure() -> bool:
  """The same for a version that failed before, so that it doesn't get built again."""
  failed = get_failed_build()
  if failed is None:
    return False

  try:
    if failed.commit != _git(BASEDIR, "rev-parse", "HEAD"):
      return False
    previous = find_previous()
    if previous is None:
      return False
    if previous != failed.previous:
      failed.previous = previous
      _write_record(failed)
  except Exception:
    cloudlog.exception("failed to check what couldn't be built")
    return False
  return _trade_places(failed, NEXT_NOTICE)


def _trade_places(failed: FailedBuild, notice_seconds: int) -> bool:
  cloudlog.event("returning to the previous version", failed=failed.commit, previous=failed.previous)
  _show_notice(failed, notice_seconds)
  try:
    _exchange(Path(BASEDIR), PREVIOUS)
  except Exception:
    cloudlog.exception("failed to return to the previous version")
    return False
  os.sync()
  return True


def _exchange(a: Path, b: Path) -> None:
  # with two renames, there would be no openpilot at all if the power is lost in between
  libc = ctypes.CDLL(None, use_errno=True)
  if libc.renameat2(AT_FDCWD, os.fsencode(a), AT_FDCWD, os.fsencode(b), ctypes.c_uint(RENAME_EXCHANGE)) != 0:
    raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()), str(a), None, str(b))


def _show_notice(failed: FailedBuild, seconds: int) -> None:
  """It closes by itself. Nothing depends on it."""
  try:
    subprocess.run(["./failed_build.py", str(seconds), str(failed)], cwd=os.path.join(BASEDIR, "system", "ui"), timeout=seconds + 20)
  except Exception:
    cloudlog.exception("failed to show what couldn't be built")


def _write_record(failed: FailedBuild) -> None:
  tmp = RECORD.with_suffix(".tmp")
  tmp.write_text(json.dumps(asdict(failed)))
  tmp.replace(RECORD)
  os.sync()


def _write_log(failed: FailedBuild, output: str) -> None:
  text = f"{failed.branch} {failed.commit[:7]} 編譯失敗，換回 {failed.previous[:7]}\n\n{output[-LOGGED_CHARACTERS:]}"
  try:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    (LOG_DIR / datetime.now().strftime("%Y-%m-%d--%H-%M-%S.log")).write_text(text)
  except Exception:
    cloudlog.exception("failed to save the output of the build")


def _find_errors(output: str) -> list[str]:
  lines = [line.strip() for line in output.splitlines() if line.strip()]
  errors = [line for line in lines if " error: " in line or "undefined " in line or line.startswith("scons: ***")]
  shown = errors[:SHOWN_ERRORS] or lines[-SHOWN_ERRORS:]
  # the compiler also shows what it found in a damaged file
  return ["".join(c if c.isprintable() else " " for c in line[:SHOWN_CHARACTERS]) for line in shown]


def _run(cmd: list[str], cwd: Path | str) -> str:
  return subprocess.check_output(cmd, cwd=cwd, encoding="utf8").strip()


def _git(path: Path | str, *args: str) -> str:
  return _run(["git", *args], path)


def _git_status(path: Path | str) -> list[str]:
  return _git(path, "status", "--porcelain", "--untracked-files=no").splitlines()
