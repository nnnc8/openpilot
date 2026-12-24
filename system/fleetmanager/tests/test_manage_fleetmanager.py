import os
import signal
import subprocess
import time

import pytest

from openpilot.common.params import Params
from openpilot.system.fleetmanager import manage_fleetmanager
from openpilot.system.fleetmanager.vehicle import DRIVE, OFF, PARK


def _launch(module, name):
  with open(os.environ["PID_FILE"], "w") as f:
    f.write(str(subprocess.Popen(["sleep", "600"]).pid))
  time.sleep(600)


def test_stopping_a_child_stops_its_subprocesses(tmp_path, monkeypatch):
  pid_file = tmp_path / "pid"
  monkeypatch.setenv("PID_FILE", str(pid_file))
  monkeypatch.setattr(manage_fleetmanager, "launcher", _launch)
  child = manage_fleetmanager.Child("test")
  child.update(True)
  while not pid_file.exists() or not pid_file.read_text():
    time.sleep(0.01)
  pid = int(pid_file.read_text())
  child.update(False)
  assert child.proc is None
  time.sleep(0.2)
  with open(f"/proc/{pid}/stat") if os.path.exists(f"/proc/{pid}") else open(os.devnull) as f:
    assert f.read().split(" ")[2:3] in ([], ["Z"])


def test_crashed_child_is_restarted_after_a_while(monkeypatch):
  monkeypatch.setattr(manage_fleetmanager, "launcher", lambda module, name: os._exit(1))
  child = manage_fleetmanager.Child("test")
  child.update(True)
  child.proc.join()
  child.update(True)
  assert child.proc is None
  monkeypatch.setattr(manage_fleetmanager, "RESTART_DELAY", 0.)
  child.update(True)
  assert child.proc is not None
  child.stop()


def test_recordings_are_written_to_the_disk(monkeypatch):
  now, synced = 100., []
  monkeypatch.setattr(manage_fleetmanager.time, "monotonic", lambda: now)
  monkeypatch.setattr(os, "sync", lambda: synced.append(state))
  syncer = manage_fleetmanager.Syncer()
  for state, seconds in ((OFF, 10), (DRIVE, 20), (PARK, 5), (OFF, 10)):
    for _ in range(seconds):
      syncer.update(state)
      now += 1.
  assert synced == [DRIVE] * 4 + [PARK] * 5 + [OFF]


@pytest.mark.parametrize("page, remote_access, state, expected", [
  (True, True, OFF, True),
  (True, True, PARK, True),
  (True, True, DRIVE, False),
  (True, False, OFF, False),
  (True, False, PARK, False),
  (False, True, OFF, False),  # nobody could turn it off
])
def test_remote_access_only_runs_while_the_car_is_parked(monkeypatch, page, remote_access, state, expected):
  running = {}

  class FakeChild:
    def __init__(self, name):
      self.name = name

    def update(self, should_run):
      running[self.name] = bool(should_run)

    def stop(self):
      pass

  def end(_):
    raise SystemExit

  monkeypatch.setattr(manage_fleetmanager, "Child", FakeChild)
  monkeypatch.setattr(manage_fleetmanager, "get_vehicle_state", lambda params: state)
  monkeypatch.setattr(manage_fleetmanager, "REMOTE_ACCESS_DELAY", 0.)
  monkeypatch.setattr(manage_fleetmanager, "set_core_affinity", lambda cores: None)
  monkeypatch.setattr(os, "nice", lambda increment: None)
  monkeypatch.setattr(signal, "signal", lambda signalnum, handler: None)
  monkeypatch.setattr(os, "sync", lambda: None)
  monkeypatch.setattr(time, "sleep", end)
  params = Params()
  params.put_bool("fleetmanager", page)
  params.put_bool("RemoteAccess", remote_access)
  with pytest.raises(SystemExit):
    manage_fleetmanager.main()
  assert running == {"fleet_manager": page, "indexer": page, "remote_access": expected}


def test_remote_access_waits_until_the_car_is_really_parked(monkeypatch):
  now = 100.
  monkeypatch.setattr(manage_fleetmanager.time, "monotonic", lambda: now)
  timer, started = manage_fleetmanager.ParkedTimer(), []
  for state, seconds in ((OFF, 20), (DRIVE, 5), (PARK, 32), (OFF, 5), (PARK, 5), (DRIVE, 1), (PARK, 30)):
    for _ in range(seconds):
      started.append(timer.update(state))
      now += 1.
  assert started == [False] * 55 + [True] * 12 + [False] * 31
