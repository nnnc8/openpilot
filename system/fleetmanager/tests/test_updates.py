import datetime as dt
import subprocess

import pytest

from openpilot.common.basedir import BASEDIR
from openpilot.common.params import Params
from openpilot.system.fleetmanager import fleet_manager, models, updates
from openpilot.system.fleetmanager.tests.test_fleet_manager import client, user, vehicle  # noqa: F401
from openpilot.system.fleetmanager.tests.test_settings_backup import translations  # noqa: F401
from openpilot.system.fleetmanager.vehicle import DRIVE, PARK


@pytest.fixture
def commands(monkeypatch):
  """What gets sent to updated. The tests must not send signals to a real one."""
  sent = []
  monkeypatch.setattr(updates.subprocess, "run", lambda command: sent.append(command) or subprocess.CompletedProcess(command, 0))
  return sent


def test_status(user, vehicle):  # noqa: F811
  params = Params()
  assert user.get("/api/updates").json["update"] == {"step": None, "current": None, "new": None, "available": False, "build_failed": False,
                                                     "branch": None, "checked": None, "error": None}

  params.put("UpdaterState", "idle")
  params.put("UpdaterTargetBranch", "friday-test-c3")
  params.put("UpdaterCurrentDescription", "0.10.1 / friday-test-c3 / 88c27c9 / Dec 23")
  params.put("UpdaterNewDescription", "0.10.1 / friday-test-c3 / 6ab78e1 / Jan 02")
  params.put("LastUpdateTime", dt.datetime(2026, 12, 24, 1, 2))
  params.put("LastUpdateException", "an old one")
  update = user.get("/api/updates").json["update"]
  assert update["current"] == {"version": "0.10.1", "branch": "friday-test-c3", "commit": "88c27c9", "date": "12/23"}
  assert update["checked"] == dt.datetime(2026, 12, 24, 1, 2, tzinfo=dt.UTC).timestamp()
  assert update["new"] is None and update["error"] is None and update["step"] is None and update["branch"] == "friday-test-c3"

  params.put("UpdaterState", "downloading...")
  params.put_bool("UpdaterFetchAvailable", True)
  params.put_bool("UpdateAvailable", True)
  params.put("UpdateFailedCount", 1)
  params.put("LastUpdateException", "x" * 2000 + "the cause\n")
  update = user.get("/api/updates").json["update"]
  assert update["step"] == "下載中" and update["available"] and update["new"]["date"] == "1/2"
  assert update["error"].endswith("the cause") and len(update["error"]) <= updates.SHOWN_ERROR_CHARACTERS


@pytest.mark.parametrize("state", [PARK, DRIVE])
def test_only_when_the_car_is_off(user, vehicle, commands, state):  # noqa: F811
  params = Params()
  params.put("UpdaterNewDescription", "0.10.1 / friday-test-c3 / 6ab78e1 / Dec 24")
  params.put_bool("UpdateAvailable", True)
  vehicle(state)
  for action in ("check", "download", "restart"):
    assert user.post("/api/updates", json={"action": action}).status_code == 423
  assert commands == [] and not params.get_bool("DoReboot")


def test_requests(user, vehicle, commands, monkeypatch):  # noqa: F811
  for action in ("check", "download"):
    assert user.post("/api/updates", json={"action": action}).status_code == 200
  # these are the same as in the settings of the device
  with open(f"{BASEDIR}/selfdrive/ui/qt/offroad/software_settings.cc") as f:
    source = f.read()
  assert len(commands) == 2 and all(f'"{" ".join(command)}"' in source for command in commands)

  Params().put("UpdaterState", "checking...")
  response = user.post("/api/updates", json={"action": "download"})
  assert response.status_code == 409 and "檢查中" in response.json["error"]
  Params().put("UpdaterState", "idle")
  monkeypatch.setattr(updates.subprocess, "run", lambda command: subprocess.CompletedProcess(command, 1))
  assert user.post("/api/updates", json={"action": "check"}).status_code == 409


def test_restart(user, vehicle, commands, monkeypatch):  # noqa: F811
  params = Params()
  assert user.post("/api/updates", json={"action": "restart"}).status_code == 409  # nothing was downloaded
  params.put("UpdaterNewDescription", "0.10.1 / friday-test-c3 / 6ab78e1 / Dec 24")
  params.put_bool("UpdateAvailable", True)

  installer = models.Installer()
  monkeypatch.setattr(fleet_manager, "installer", installer)
  installer.status = {"state": "running"}
  assert user.post("/api/updates", json={"action": "restart"}).status_code == 409
  assert not params.get_bool("DoReboot")

  installer.status = {"state": "idle"}
  assert user.post("/api/updates", json={"action": "restart"}).status_code == 200
  assert params.get_bool("DoReboot") and commands == []


def test_nothing_else_can_be_asked_for(user, vehicle, commands):  # noqa: F811
  for body in ({}, {"action": "uninstall"}, {"action": ["check"]}, {"branch": "other", "url": "https://example.test"}):
    assert user.post("/api/updates", json=body).status_code == 400
  assert user.post("/api/updates", data='{"action": "restart"}').status_code == 400  # what another website could send
  branch = Params().get("UpdaterTargetBranch")
  assert user.post("/api/updates", json={"action": "check", "branch": "other"}).status_code == 200
  assert Params().get("UpdaterTargetBranch") == branch and len(commands) == 1


def test_texts_match_the_device(translations):  # noqa: F811
  assert all(text in translations for text in updates.STEPS.values())
