import html
import json

import pytest

from openpilot.common.params import Params, ParamKeyType
from openpilot.system.fleetmanager import settings_backup, settings_page
from openpilot.system.fleetmanager.settings_backup import CHOICES, TOGGLES
from openpilot.system.fleetmanager.tests.test_fleet_manager import client, user, vehicle  # noqa: F401
from openpilot.system.fleetmanager.vehicle import DRIVE, OFF, PARK


def backup(**settings):
  return {"backup": {"format": "friday-settings", "version": 1, "settings": settings}}


def test_only_known_settings_with_the_right_type():
  params = Params()
  assert all(params.get_type(key) == ParamKeyType.BOOL for key in TOGGLES)
  assert all(params.get_type(key) == ParamKeyType.INT for key in CHOICES)


def test_export_has_nothing_private(user, vehicle):  # noqa: F811
  params = Params()
  secrets = {"DongleId": "dongle-secret", "HardwareSerial": "serial-secret", "GithubSshKeys": "ssh-secret",
             "LastGPSPosition": "gps-secret", "AccessToken": "token-secret", "GithubUsername": "name-secret"}
  password = params.get("FleetManagerPassword")
  for key, value in secrets.items():
    params.put(key, value)
  text = user.get("/api/settings/backup.json").text
  assert not any(value in text for value in (*secrets.values(), password))
  assert set(json.loads(text)["settings"]) <= {*TOGGLES, *CHOICES}


def test_round_trip(user, vehicle):  # noqa: F811
  params = Params()
  for key in TOGGLES:
    params.put_bool(key, True)
  params.put("LongitudinalPersonality", 0)
  params.put("AccelPersonality", 2)
  params.put("CameraRightOfCenter", 3)
  exported = user.get("/api/settings/backup.json").json
  for key in TOGGLES:
    params.put_bool(key, False)
  params.put("LongitudinalPersonality", 1)
  params.remove("AccelPersonality")
  params.put("CameraRightOfCenter", 0)

  preview = user.post("/api/settings/preview", json={"backup": exported}).json
  assert len(preview["changes"]) == len(TOGGLES) + len(CHOICES) and preview["unknown"] == 0
  assert {"key": "AccelPersonality", "name": "加速風格", "from": "未設定", "to": "節能"} in preview["changes"]
  assert {"key": "CameraRightOfCenter", "name": "鏡頭偏右修正", "from": "不修正", "to": "15公分"} in preview["changes"]
  assert not params.get_bool("SmoothStops")  # a preview changes nothing

  assert user.post("/api/settings/restore", json={"backup": exported}).json["changes"] == preview["changes"]
  assert settings_backup.read_settings(params) == exported["settings"]
  assert user.post("/api/settings/restore", json={"backup": exported}).json["changes"] == []


@pytest.mark.parametrize("data, status", [
  (None, ""), ([], ""), ({}, ""), ({"text": 1, "change_text": 2}, "最近一趟：1"),
  ({"text": "方向盤 +0.8 度", "change_text": ""}, "最近一趟：方向盤 +0.8 度"),
  ({"text": "方向盤 +0.8 度", "change_text": "從 -1.6 變成 +0.8 度"}, "從 -1.6 變成 +0.8 度\n最近一趟：方向盤 +0.8 度"),
])
def test_status_of_the_tire_check(user, vehicle, data, status):  # noqa: F811
  if data is not None:
    Params().put("TireAlignmentData", data)
  settings = {s["key"]: s["status"] for group in user.get("/api/settings").json["groups"] for s in group["settings"]}
  assert settings.pop("TireAlignmentCheck") == status
  assert set(settings.values()) == {""}


def test_other_params_are_never_written(user, vehicle):  # noqa: F811
  params = Params()
  password = params.get("FleetManagerPassword")
  body = backup(SmoothStops=True, SshEnabled=True, FleetManagerPassword="x", GithubSshKeys="x", FridayQuietCabin=True)
  assert user.post("/api/settings/preview", json=body).json["unknown"] == 4
  assert [c["key"] for c in user.post("/api/settings/restore", json=body).json["changes"]] == ["SmoothStops"]
  assert params.get_bool("SmoothStops") and not params.get_bool("SshEnabled")
  assert params.get("FleetManagerPassword") == password and params.get("GithubSshKeys") is None


@pytest.mark.parametrize("body", [
  {}, {"backup": None}, {"backup": []}, {"backup": {"settings": {}}},
  {"backup": {"format": "friday-settings", "version": 2, "settings": {}}},
  {"backup": {"format": "friday-settings", "version": 1, "settings": []}},
  backup(SmoothStops=True, NNFF="1"), backup(SmoothStops=True, NNFF=1), backup(SmoothStops=True, NNFF=None),
  backup(SmoothStops=True, LongitudinalPersonality=3), backup(SmoothStops=True, LongitudinalPersonality=-1),
  backup(SmoothStops=True, AccelPersonality=True), backup(SmoothStops=True, AccelPersonality=1.0),
  backup(SmoothStops=True, x="x" * settings_backup.MAX_BYTES),
])
def test_a_wrong_file_changes_nothing(user, vehicle, body):  # noqa: F811
  for path in ("/api/settings/preview", "/api/settings/restore"):
    assert user.post(path, json=body).status_code == 400
  assert not Params().get_bool("SmoothStops")


def test_a_form_can_not_restore(user, vehicle):  # noqa: F811
  assert user.post("/api/settings/restore", data=json.dumps(backup(SmoothStops=True)), content_type="text/plain").status_code == 400
  assert not Params().get_bool("SmoothStops")


def test_vehicle_state(user, vehicle):  # noqa: F811
  for state, export, restore in ((OFF, 200, 200), (PARK, 200, 200), (DRIVE, 423, 423)):
    vehicle(state)
    assert user.get("/api/settings/backup.json").status_code == export
    for path in ("/api/settings/preview", "/api/settings/restore"):
      assert user.post(path, json=backup(SmoothStops=True)).status_code == restore
  assert user.get("/settings").status_code == 200


def test_restoring_in_park_restarts_openpilot(user, vehicle):  # noqa: F811
  params = Params()
  assert not user.post("/api/settings/restore", json=backup(SmoothStops=True)).json["restarting"]
  vehicle(PARK)
  assert not user.post("/api/settings/restore", json=backup(SmoothStops=True)).json["restarting"]  # nothing changed
  assert not params.get_bool("OnroadCycleRequested")
  assert user.post("/api/settings/restore", json=backup(SmoothStops=False)).json["restarting"]
  assert params.get_bool("OnroadCycleRequested")


@pytest.mark.parametrize("writes", range(5))
def test_losing_power_halfway(monkeypatch, writes):
  """After every possible number of writes, the settings are either all old or all new at the next start."""
  settings = {"NNFF": True, "SmoothStops": True, "LongitudinalPersonality": 0}
  params = Params()
  before = settings_backup.read_settings(params)

  class PowerLoss(Exception):
    pass

  class Dying:
    left = writes

    def __getattr__(self, name):
      if name in ("put", "remove"):
        if self.left == 0:
          raise PowerLoss
        self.left -= name == "put"
      return getattr(params, name)

  try:
    settings_backup.restore(Dying(), settings)
  except PowerLoss:
    pass
  settings_backup.finish_restore(params)
  assert settings_backup.read_settings(params) == (before if writes == 0 else {**before, **settings})
  assert params.get("SettingsRestore") is None


def test_an_unknown_unfinished_restore_is_dropped():
  params = Params()
  params.put("SettingsRestore", {"format": "friday-settings", "version": 99, "settings": {"SmoothStops": True}})
  settings_backup.finish_restore(params)
  assert not params.get_bool("SmoothStops") and params.get("SettingsRestore") is None


def test_nnff_forgets_what_the_other_controller_learned():
  params = Params()
  params.put("LiveTorqueParameters", b"learned")
  params.put("LiveDelay", b"learned")
  settings_backup.restore(params, {"NNFF": False})
  assert params.get("LiveTorqueParameters") == b"learned"
  settings_backup.restore(params, {"NNFF": True})
  assert params.get("LiveTorqueParameters") is None and params.get("LiveDelay") is None


def test_changing_some(user, vehicle):  # noqa: F811
  params = Params()
  def values():
    return {setting["key"]: setting["value"] for group in user.get("/api/settings").json["groups"] for setting in group["settings"]}
  assert values().keys() == {*TOGGLES, *CHOICES} and not values()["SmoothStops"]

  change = {"settings": {"SmoothStops": True, "LongitudinalPersonality": 0}}
  vehicle(DRIVE)
  assert user.get("/api/settings").status_code == 200  # only looking
  assert user.post("/api/settings", json=change).status_code == 423
  vehicle(PARK)
  params.put_bool("IsEngaged", True)
  assert user.post("/api/settings", json=change).status_code == 423
  assert not values()["SmoothStops"] and not params.get_bool("OnroadCycleRequested")

  params.put_bool("IsEngaged", False)
  response = user.post("/api/settings", json=change).json
  assert [change["name"] for change in response["changes"]] == ["平順停車", "駕駛風格"] and response["restarting"]
  assert params.get_bool("OnroadCycleRequested")
  assert values()["SmoothStops"] and values()["LongitudinalPersonality"] == 0
  params.remove("OnroadCycleRequested")
  vehicle(OFF)
  assert not user.post("/api/settings", json={"settings": {"SmoothStops": False}}).json["restarting"]
  assert not params.get_bool("OnroadCycleRequested")


@pytest.mark.parametrize("settings", [
  {"RemoteDoorLocks": True}, {"fleetmanager": False}, {"FleetManagerPassword": "x"}, {"SshEnabled": True},  # these only on the device
  {"SmoothStops": 1}, {"SmoothStops": None}, {"LongitudinalPersonality": 3}, {"LongitudinalPersonality": True}, {"AccelPersonality": "1"},
  None, [], ["SmoothStops"],
])
def test_what_can_not_be_changed(user, vehicle, settings):  # noqa: F811
  params = Params()
  password = params.get("FleetManagerPassword")
  if isinstance(settings, dict):
    settings = {"NNFF": True, **settings}
  assert user.post("/api/settings", json={"settings": settings}).status_code == 400
  assert not params.get_bool("NNFF") and not params.get_bool("RemoteDoorLocks") and params.get("FleetManagerPassword") == password
  assert user.post("/api/settings", data=json.dumps({"settings": {"NNFF": True}}), content_type="text/plain").status_code == 400
  assert not params.get_bool("NNFF")


@pytest.fixture(scope="module")
def translations():
  from openpilot.common.basedir import BASEDIR
  with open(f"{BASEDIR}/selfdrive/ui/translations/main_zh-CHT.ts", encoding="utf8") as f:
    return html.unescape(f.read())


def test_descriptions_match_the_device(translations):
  described = [key for texts in settings_page.GROUPS.values() for key in texts]
  assert sorted(described) == sorted({*TOGGLES, *CHOICES})
  texts = [text.replace("\n", "<br>") for texts in settings_page.GROUPS.values() for text in texts.values()]
  texts += [text for notes in settings_page.NOTES.values() for _, _, text in notes]
  assert [text for text in texts if f"<translation>{text}</translation>" not in translations] == []
  assert settings_page.NOTES.keys() | {other for notes in settings_page.NOTES.values() for other, _, _ in notes} <= {*TOGGLES, *CHOICES}


def test_names_match_the_device(translations):
  names = [*TOGGLES.values(), *(name for name, _ in CHOICES.values()), *(option for _, options in CHOICES.values() for option in options)]
  assert [name for name in names if f"<translation>{name}</translation>" not in translations] == []
