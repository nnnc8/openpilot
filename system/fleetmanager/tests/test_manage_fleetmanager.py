import os
import subprocess
import time

from openpilot.system.fleetmanager import manage_fleetmanager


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
