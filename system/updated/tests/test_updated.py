import os
import subprocess
import threading
from pathlib import Path

import pytest

from openpilot.common.params import Params
from openpilot.system.updated import previous_version, updated
from openpilot.system.updated.updated import Updater, UserRequest

BRANCH = "some-branch"
NEWEST = "1234567890" * 4


class Done(Exception):
  pass


@pytest.fixture
def run_updated(tmp_path, monkeypatch, mocker):
  """Runs the update loop once for each request. Returns how often it downloaded the newest version."""
  monkeypatch.setattr(previous_version, "RECORD", tmp_path / "failed_build.json")
  monkeypatch.setattr(updated, "LOCK_FILE", str(tmp_path / "lock"))
  mocker.patch.object(updated, "init_overlay")
  mocker.patch.object(updated, "system_time_valid", return_value=True)
  mocker.patch.object(Updater, "update_available", new_callable=mocker.PropertyMock, return_value=True)
  mocker.patch.object(Updater, "is_installed", new_callable=mocker.PropertyMock, return_value=False)
  mocker.patch.object(Updater, "check_for_update", autospec=True, side_effect=lambda self: setattr(self, "branches", {BRANCH: NEWEST}))
  fetch_update = mocker.patch.object(Updater, "fetch_update")
  Params().put("UpdaterTargetBranch", BRANCH)

  def run(*requests):
    class WaitTimeHelper:
      def __init__(self):
        self.ready_event = threading.Event()
        self.user_request = UserRequest.NONE
        self.requests = list(requests)

      def sleep(self, _):
        if not self.requests:
          raise Done
        self.user_request = self.requests.pop(0)

    monkeypatch.setattr(updated, "WaitTimeHelper", WaitTimeHelper)
    fetch_update.reset_mock()
    with pytest.raises(Done):
      updated.main()
    return fetch_update.call_count
  return run


def failed(commit, previous=None):
  previous_version._write_record(previous_version.FailedBuild(commit, BRANCH, previous or Updater().get_commit_hash(updated.BASEDIR), ["error: 1/0"]))


def state():
  params = Params()
  alert = params.get("Offroad_BuildFailed")
  return params.get_bool("UpdaterFetchAvailable"), params.get_bool("UpdaterBuildFailed"), alert and alert["extra"]


def test_normal_update(run_updated):
  assert run_updated(UserRequest.CHECK) == 0
  assert state() == (True, False, None)
  assert run_updated(UserRequest.NONE) == 1
  assert run_updated(UserRequest.FETCH) == 1


def test_version_that_can_not_be_built(run_updated):
  failed(NEWEST)
  assert run_updated(UserRequest.NONE, UserRequest.CHECK, UserRequest.NONE) == 0
  assert state() == (False, True, f"{BRANCH} {NEWEST[:7]}\nerror: 1/0")

  # but somebody can ask for it
  assert run_updated(UserRequest.FETCH) == 1
  assert state() == (True, False, None)
  assert previous_version.get_failed_build() is None


def test_next_version(run_updated):
  failed("an older version")
  assert run_updated(UserRequest.NONE) == 1
  assert state() == (True, False, None)


def test_shown_before_the_first_check(run_updated):
  updater = Updater()
  failed(NEWEST)
  updater.set_params(False, 0, None)
  assert state()[1:] == (True, f"{BRANCH} {NEWEST[:7]}\nerror: 1/0")

  # this isn't the version that took over
  failed(NEWEST, previous="another version")
  updater.set_params(False, 0, None)
  assert state()[1:] == (False, None)


def test_already_installed(run_updated, mocker):
  mocker.patch.object(Updater, "is_installed", new_callable=mocker.PropertyMock, return_value=True)
  set_consistent_flag = mocker.patch.object(updated, "set_consistent_flag")
  assert run_updated(UserRequest.NONE) == 0
  # nothing gets installed on the next boot, not even what was downloaded for another branch
  assert [call.args for call in set_consistent_flag.call_args_list] == [(False,), (False,)]
  # so that a newer version isn't downloaded right away with a metered connection
  assert Params().get("UpdaterLastFetchTime") is not None

  # but somebody can ask for it
  assert run_updated(UserRequest.FETCH) == 1


def test_is_installed(tmp_path, monkeypatch):
  def git(*args: str) -> str:
    return subprocess.check_output(["git", "-c", "user.name=test", "-c", "user.email=test@localhost", *args], cwd=tmp_path, encoding="utf8").strip()

  git("init", "-q", "-b", BRANCH)
  (tmp_path / "file").write_text("content")
  git("add", ".")
  git("commit", "-q", "-m", "version")
  monkeypatch.setattr(updated, "BASEDIR", str(tmp_path))
  Params().put("UpdaterTargetBranch", BRANCH)

  updater = Updater()
  assert not updater.is_installed  # not checked yet
  updater.branches = {BRANCH: git("rev-parse", "HEAD"), "another-branch": git("rev-parse", "HEAD")}
  assert updater.is_installed

  (tmp_path / "built").touch()
  index = Path(tmp_path / ".git/index")
  os.utime(tmp_path / "file", (1, 1))  # git would like to write this down
  before = index.stat().st_mtime_ns
  assert updater.is_installed
  assert index.stat().st_mtime_ns == before

  Params().put("UpdaterTargetBranch", "another-branch")
  assert not updater.is_installed
  Params().put("UpdaterTargetBranch", BRANCH)

  # after a power loss, a file can be empty. The next boot repairs it with the same version
  (tmp_path / "file").write_text("")
  assert not updater.is_installed
  (tmp_path / "file").write_text("content")
  assert updater.is_installed

  updater.branches[BRANCH] = NEWEST
  assert not updater.is_installed
