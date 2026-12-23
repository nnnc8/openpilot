import json

import pytest

from openpilot.common.params import Params, ParamKeyType
from openpilot.system.fleetmanager import settings_backup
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
  exported = user.get("/api/settings/backup.json").json
  for key in TOGGLES:
    params.put_bool(key, False)
  params.put("LongitudinalPersonality", 1)
  params.remove("AccelPersonality")

  preview = user.post("/api/settings/preview", json={"backup": exported}).json
  assert len(preview["changes"]) == len(TOGGLES) + len(CHOICES) and preview["unknown"] == 0
  assert {"key": "AccelPersonality", "name": "加速風格", "from": "未設定", "to": "節能"} in preview["changes"]
  assert not params.get_bool("SmoothStops")  # a preview changes nothing

  assert user.post("/api/settings/restore", json={"backup": exported}).json["changes"] == preview["changes"]
  assert settings_backup.read_settings(params) == exported["settings"]
  assert user.post("/api/settings/restore", json={"backup": exported}).json["changes"] == []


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


def test_names_match_the_device():
  from openpilot.common.basedir import BASEDIR
  with open(f"{BASEDIR}/selfdrive/ui/translations/main_zh-CHT.ts", encoding="utf8") as f:
    translations = f.read()
  names = [*TOGGLES.values(), *(name for name, _ in CHOICES.values()), *(option for _, options in CHOICES.values() for option in options)]
  assert [name for name in names if f"<translation>{name}</translation>" not in translations] == []
