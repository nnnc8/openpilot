import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from openpilot.system.updated import previous_version

OS_VERSION = "12.8"
OUTPUT = """some warning
selfdrive/ui/ui.cc:12:34: error: call to member function 'toString' is ambiguous
1 error generated.
scons: *** [selfdrive/ui/ui.o] Error 1
"""
ERRORS = ["selfdrive/ui/ui.cc:12:34: error: call to member function 'toString' is ambiguous", "scons: *** [selfdrive/ui/ui.o] Error 1"]


def git(path: Path, *args: str) -> str:
  config = ["-c", "user.name=test", "-c", "user.email=test@localhost", "-c", "init.defaultBranch=some-branch"]
  return subprocess.check_output(["git", *config, *args], cwd=path, encoding="utf8").strip()


def make_version(path: Path, name: str, built: bool) -> None:
  for d in ("selfdrive/ui", "system/camerad", "system/loggerd", "system/ui"):
    (path / d).mkdir(parents=True)
  (path / "version").write_text(name)
  (path / "launch_env.sh").write_text(f'if [ -z "$AGNOS_VERSION" ]; then\n  export AGNOS_VERSION="{OS_VERSION}"\nfi\n')
  for script, content in (("launch_chffrplus.sh", ""), ("system/ui/failed_build.py", 'printf "%s\\n" "$@" > ../../notice')):
    (path / script).write_text(f"#!/bin/sh\n{content}\n")
    (path / script).chmod(0o755)
  (path / ".gitignore").write_text("/notice\n/selfdrive/ui/ui\n/system/camerad/camerad\n/system/loggerd/loggerd\n")
  git(path, "init", "-q")
  git(path, "add", ".")
  git(path, "commit", "-q", "-m", name)
  if built:
    for executable in previous_version.NEEDED:
      (path / executable).touch(0o755)


class Device:
  """An update was installed, but not built yet"""
  def __init__(self, root: Path):
    self.root = root
    self.current, self.previous = root / "openpilot", root / "safe_staging/old_openpilot"
    make_version(self.current, "new", built=False)
    make_version(self.previous, "old", built=True)
    self.new_commit, self.old_commit = git(self.current, "rev-parse", "HEAD"), git(self.previous, "rev-parse", "HEAD")

  def versions(self) -> tuple[str, str]:
    return (self.current / "version").read_text(), (self.previous / "version").read_text()

  def record(self) -> dict | None:
    return json.loads(previous_version.RECORD.read_text()) if previous_version.RECORD.exists() else None


@pytest.fixture
def device(tmp_path, monkeypatch, mocker):
  device = Device(tmp_path)
  monkeypatch.setattr(previous_version, "BASEDIR", str(device.current))
  monkeypatch.setattr(previous_version, "PREVIOUS", device.previous)
  monkeypatch.setattr(previous_version, "RECORD", tmp_path / "failed_build.json")
  monkeypatch.setattr(previous_version, "LOG_DIR", tmp_path / "community/crashes")
  mocker.patch.object(previous_version, "HARDWARE").get_os_version.return_value = OS_VERSION
  monkeypatch.setenv("AGNOS_VERSION", "the one of the running launch script")
  return device


def test_previous_version_takes_over(device):
  assert previous_version.replace_failed_build(OUTPUT)
  assert device.versions() == ("old", "new")
  assert device.record() == {"commit": device.new_commit, "branch": "some-branch", "previous": device.old_commit, "errors": ERRORS}

  # shown on the screen, and in the web page
  notice = (device.previous / "notice").read_text().splitlines()
  assert notice == [str(previous_version.FIRST_NOTICE), f"some-branch {device.new_commit[:7]}", *ERRORS]
  log, = previous_version.LOG_DIR.iterdir()
  assert log.suffix == ".log" and OUTPUT in log.read_text() and device.old_commit[:7] in log.read_text()


def no_previous(device):
  device.previous.rename(device.root / "deleted")

def previous_not_built(device):
  (device.previous / "selfdrive/ui/ui").unlink()

def previous_incomplete(device):
  shutil.rmtree(device.previous / "system/ui")

def previous_failed_too(device):
  previous_version._write_record(previous_version.FailedBuild(device.old_commit, "some-branch", device.new_commit, []))

def other_os(device):
  previous_version.HARDWARE.get_os_version.return_value = "13"

def local_changes(device):
  (device.current / "version").write_text("somebody works on this")

def broken_repository(device):
  (device.previous / ".git/HEAD").write_text("")


@pytest.mark.parametrize("problem", [
  no_previous, previous_not_built, previous_incomplete, previous_failed_too, other_os, local_changes, broken_repository,
])
def test_only_a_version_that_works_can_take_over(device, problem):
  problem(device)
  record = device.record()
  inode = device.current.stat().st_ino
  assert previous_version.find_previous() is None
  assert not previous_version.replace_failed_build(OUTPUT)
  assert not previous_version.replace_known_failure()
  assert device.current.stat().st_ino == inode and device.record() == record
  assert not (device.current / "notice").exists()


def test_failed_version_is_installed_again(device):
  """The previous version was too old to know that it shouldn't"""
  assert not previous_version.replace_known_failure()

  # it can also be another one than the first time
  previous_version._write_record(previous_version.FailedBuild(device.new_commit, "some-branch", "an older commit", ERRORS))
  assert previous_version.replace_known_failure()
  assert device.versions() == ("old", "new")
  assert device.record()["previous"] == device.old_commit
  assert (device.previous / "notice").read_text().splitlines()[0] == str(previous_version.NEXT_NOTICE)
  assert not previous_version.LOG_DIR.exists()

  # now the old version is running, so there's nothing to do
  assert not previous_version.replace_known_failure()
  # and it doesn't go back to the failed one
  assert previous_version.find_previous() is None


@pytest.mark.parametrize("content", ["", "{", "[]", "{}", '{"commit": "123"}'])
def test_unreadable_record(device, content):
  previous_version.RECORD.write_text(content)
  assert previous_version.get_failed_build() is None
  assert not previous_version.replace_known_failure()
  previous_version.build_succeeded()
  assert not previous_version.RECORD.exists()


def test_forgotten_after_a_build_that_worked(device):
  previous_version.build_succeeded()

  # the previous version still has to know what it replaced
  failed = previous_version.FailedBuild("a commit", "some-branch", device.new_commit, [])
  previous_version._write_record(failed)
  previous_version.build_succeeded()
  assert previous_version.get_failed_build() == failed

  failed.previous = "another commit"
  previous_version._write_record(failed)
  previous_version.build_succeeded()
  assert previous_version.get_failed_build() is None


def test_works_when_the_notice_cannot_start(device, mocker):
  mocker.patch.object(previous_version.FailedBuild, "__str__", side_effect=ValueError)
  assert previous_version.replace_failed_build(OUTPUT)
  assert device.versions() == ("old", "new")


@pytest.mark.parametrize("notice", ["exit 1", "sleep 100", None])
def test_works_without_the_notice(device, monkeypatch, mocker, notice):
  monkeypatch.setattr(previous_version, "FIRST_NOTICE", -19.5)  # gives it half a second
  mocker.patch.object(previous_version, "find_previous", return_value=device.old_commit)
  script = device.current / "system/ui/failed_build.py"
  if notice:
    script.write_text(f"#!/bin/sh\n{notice}\n")
  else:
    script.unlink()
  assert previous_version.replace_failed_build(OUTPUT)
  assert device.versions() == ("old", "new")


def test_damaged_file_in_the_output(device):
  assert previous_version.replace_failed_build("some.h:1:2: error: unknown type name '\0\x1b\ufffd'\n")
  assert device.versions() == ("old", "new")
  assert device.record()["errors"] == ["some.h:1:2: error: unknown type name '  \ufffd'"]
  assert (device.previous / "notice").exists()


@pytest.mark.parametrize("error", [OSError, RuntimeError])
@pytest.mark.parametrize("function", ["_write_record", "_exchange", "_find_errors", "_git"])
def test_nothing_gets_out(device, mocker, function, error):
  previous_version._write_record(previous_version.FailedBuild(device.new_commit, "some-branch", "another commit", ERRORS))
  mocker.patch.object(previous_version, function, side_effect=error)
  assert not previous_version.replace_failed_build(OUTPUT)
  if function != "_find_errors":
    assert not previous_version.replace_known_failure()
  previous_version.build_succeeded()
  assert device.versions() == ("new", "old")


def test_log_is_optional(device, monkeypatch):
  monkeypatch.setattr(previous_version, "LOG_DIR", device.current / "version" / "crashes")
  assert previous_version.replace_failed_build(OUTPUT)


@pytest.mark.parametrize("module, function", [(Path, "replace"), (os, "sync"), (previous_version, "_show_notice"), (previous_version, "_exchange")])
def test_power_loss(device, mocker, module, function):
  power_loss = mocker.patch.object(module, function, side_effect=KeyboardInterrupt)
  with pytest.raises(KeyboardInterrupt):
    previous_version.replace_failed_build(OUTPUT)
  mocker.stop(power_loss)
  assert device.versions() == ("new", "old")

  # on the next boot, it's only built again when the failure wasn't written down yet
  assert previous_version.replace_known_failure() == (function != "replace")


def test_nothing_missing_while_trading_places(tmp_path):
  a, b = tmp_path / "a", tmp_path / "somewhere/b"
  for path in (a, b):
    path.mkdir(parents=True)
    (path / path.name).touch()
  previous_version._exchange(a, b)
  assert (a / "b").exists() and (b / "a").exists()

  b.rename(tmp_path / "c")
  with pytest.raises(FileNotFoundError):
    previous_version._exchange(a, b)
  assert (a / "b").exists()
