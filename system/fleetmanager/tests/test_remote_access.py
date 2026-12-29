import hashlib
import io
import json
import os
import subprocess
import tarfile
import time
from collections.abc import Callable
from multiprocessing import Process
from pathlib import Path

import pytest
import requests

from openpilot.common.params import Params
from openpilot.system.fleetmanager import remote_access, settings_backup
from openpilot.system.fleetmanager.tests.test_fleet_manager import client, user, vehicle  # noqa: F401
from openpilot.system.fleetmanager.vehicle import DRIVE, OFF, PARK

LOGIN = "https://login.tailscale.com/a/0123456789"

# stands in for tailscaled: makes the socket, and waits
DAEMON = """#!/usr/bin/env python3
import sys, time
open(next(a for a in sys.argv if a.startswith("--socket=")).removeprefix("--socket="), "w").close()
time.sleep(600)
"""


@pytest.fixture
def root(tmp_path, monkeypatch):
  monkeypatch.setattr(remote_access, "ROOT", tmp_path / "tailscale")
  monkeypatch.setattr(remote_access, "SOCKET", tmp_path / "socket")
  monkeypatch.setattr(remote_access, "STATUS", tmp_path / "status.json")
  remote_access.ROOT.mkdir()
  return remote_access.ROOT


def add_program(name: str, text: str) -> None:
  remote_access.get_programs().mkdir(exist_ok=True)
  path = remote_access.get_programs() / name
  path.write_text(text)
  path.chmod(0o755)


def add_connection(status: dict) -> None:
  remote_access.write_status("running")
  add_program("tailscale", f"#!/bin/sh\ncat <<'END'\n{json.dumps(status)}\nEND\n")


@pytest.fixture
def server(monkeypatch):
  """Answers with an archive like the official one, which can be changed or cut off."""
  buffer = io.BytesIO()
  with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
    for name in (*remote_access.PROGRAMS, "systemd/tailscaled.service", "../../outside"):
      info = tarfile.TarInfo(f"{remote_access.NAME}/{name}")
      info.size = len(name)
      tar.addfile(info, io.BytesIO(name.encode()))
  data = buffer.getvalue()
  monkeypatch.setattr(remote_access, "SHA256", hashlib.sha256(data).hexdigest())

  class Response:
    headers = {"Content-Length": str(len(data))}
    body, error, requests = data, None, 0

    def __enter__(self):
      return self

    def __exit__(self, *_):
      pass

    def raise_for_status(self):
      pass

    def iter_content(self, _):
      yield self.body
      if self.error:
        raise self.error

  response = Response()
  def get(url, **_):
    response.requests += 1
    return response
  monkeypatch.setattr(remote_access.requests, "get", get)
  return response


def run_main(monkeypatch, sleeps: int, on_sleep: Callable[[int], None] = lambda count: None) -> list[float]:
  """Returns how long it waited after each problem"""
  monkeypatch.setattr(remote_access, "_end_when_driving", lambda: None)  # it would end the tests
  waits: list[float] = []

  def sleep(seconds):
    waits.append(seconds)
    on_sleep(len(waits))
    if len(waits) >= sleeps:
      raise SystemExit
  monkeypatch.setattr(remote_access.time, "sleep", sleep)
  monkeypatch.setattr(remote_access, "system_time_valid", lambda: True)
  umask = os.umask(0o022)
  try:
    with pytest.raises(SystemExit):
      remote_access.main()
  finally:
    os.umask(umask)
  return waits


def test_install(root, server):
  (root / "1.0.0").mkdir()
  (root / "1.0.0" / "tailscaled").touch()
  (root / "tailscaled.state").write_text("{}")
  remote_access.install()
  remote_access.clean_up()
  assert sorted(path.name for path in root.iterdir()) == [remote_access.VERSION, "tailscaled.state"]
  assert sorted(path.name for path in remote_access.get_programs().iterdir()) == sorted(remote_access.PROGRAMS)
  assert all(os.access(remote_access.get_programs() / name, os.X_OK) for name in remote_access.PROGRAMS)
  assert not (root.parent / "outside").exists()

  server.body = b"not needed anymore"
  remote_access.install()


def test_only_the_official_file_is_installed(root, server):
  official, server.body = server.body, server.body + b"\0"
  with pytest.raises(remote_access.DownloadStopped):
    remote_access.install()
  assert not remote_access.get_programs().exists()
  remote_access._get_downloads_path().unlink()

  # the connection or the power is lost in the middle
  server.body, server.error = official[:50], requests.ConnectionError()
  with pytest.raises(requests.ConnectionError):
    remote_access.install()
  assert not remote_access.get_programs().exists()

  server.body, server.error = official, None
  remote_access.install()
  assert remote_access.get_programs().exists()


def test_a_wrong_file_is_only_downloaded_once(root, server, monkeypatch):
  server.body += b"\0"
  for _ in range(3):  # also after a restart
    run_main(monkeypatch, 5)
  assert server.requests == 1 and "不符" in json.loads(remote_access.STATUS.read_text())["error"]
  assert json.loads(remote_access.STATUS.read_text())["step"] == "stopped"

  # another version is another file
  monkeypatch.setattr(remote_access, "SHA256", "0" * 64)
  run_main(monkeypatch, 1)
  assert server.requests == 2


def test_turned_off_and_on_again_before_it_ended(root, server, monkeypatch):
  server.body += b"\0"
  params = Params()
  remote_access.set_enabled(params, True)

  def toggle(count):
    if count == 2:
      remote_access.set_enabled(params, False)
      remote_access.set_enabled(params, True)
  run_main(monkeypatch, 5, toggle)
  assert server.requests == 2


def test_downloads_that_are_cut_off_are_limited(root, server, monkeypatch):
  official = server.body
  server.body, server.error = official[:50], requests.ConnectionError()
  for _ in range(3):
    run_main(monkeypatch, 8)
  assert server.requests == remote_access.MAX_DOWNLOADS
  # requests doesn't always notice it
  remote_access._get_downloads_path().unlink()
  server.error = None
  run_main(monkeypatch, 8)
  assert server.requests == 2 * remote_access.MAX_DOWNLOADS and not remote_access.read_downloads()["wrong"]

  # until the owner turns it on again
  server.body = official
  remote_access.set_enabled(Params(), True)
  remote_access.install()
  assert remote_access.get_programs().exists() and not remote_access._get_downloads_path().exists()


def test_without_a_connection_it_waits_longer_each_time(root, server, monkeypatch):
  def fail(url, **_):
    raise requests.ConnectionError
  monkeypatch.setattr(remote_access.requests, "get", fail)
  assert run_main(monkeypatch, 7) == [10, 20, 40, 80, 160, 300, 300]
  assert remote_access.read_downloads()["count"] == 0


def test_nothing_is_downloaded_without_enough_space(root, server, monkeypatch):
  monkeypatch.setattr(remote_access.shutil, "disk_usage", lambda _: type("Usage", (), {"free": remote_access.NEEDED_BYTES - 1}))
  run_main(monkeypatch, 5)
  assert server.requests == 0 and "空間" in json.loads(remote_access.STATUS.read_text())["error"]


def test_ends_itself_when_the_car_leaves_park(root, tmp_path, monkeypatch):
  """manage_fleetmanager.py isn't there to stop it, as if it waits for the disk."""
  state = tmp_path / "state"
  state.write_text(PARK)
  monkeypatch.setattr(remote_access, "get_vehicle_state", lambda params: state.read_text())
  monkeypatch.setattr(remote_access, "PARK_CHECK_INTERVAL", 0.05)
  monkeypatch.setattr(remote_access, "system_time_valid", lambda: True)
  add_program("tailscaled", DAEMON.replace("time.sleep", f"open({str(tmp_path / 'pid')!r}, 'w').write(str(__import__('os').getpid())); time.sleep"))
  add_program("tailscale", "#!/bin/sh\ncase \"$*\" in *serve*) exit 1;; esac\nsleep 600\n")
  proc = Process(target=remote_access.main)
  proc.start()
  try:
    pid = ""
    end = time.monotonic() + 20
    while not pid and time.monotonic() < end:
      pid = (tmp_path / "pid").read_text() if (tmp_path / "pid").exists() else ""
      time.sleep(0.05)
    assert pid and proc.is_alive()
    state.write_text(DRIVE)
    proc.join(5)
    assert proc.exitcode == 0
    time.sleep(0.2)
    stat = Path(f"/proc/{pid}/stat")
    assert not stat.exists() or stat.read_text().split(" ")[2] == "Z"
  finally:
    proc.kill()


def test_expired_login_can_be_renewed(root, monkeypatch):
  monkeypatch.setattr(remote_access, "UP_INTERVAL", 0.05)
  monkeypatch.setattr(remote_access, "LOGIN_CHECK_INTERVAL", 0.)
  add_program("tailscaled", DAEMON.replace("600", "1.5"))
  add_program("tailscale", f"""#!/bin/sh
case "$*" in
  *status*) echo '{{"BackendState": "NeedsLogin"}}';;
  *) echo up >> {root}/ups;;
esac
""")
  with pytest.raises(remote_access.RemoteAccessError):
    remote_access.run()
  assert len((root / "ups").read_text().split()) > 1


def test_damaged_login_is_removed(root):
  state = root / "tailscaled.state"
  remote_access.check_state()
  state.write_text('{"a": "b"}')
  remote_access.check_state()
  assert state.exists()
  for damaged in (b"", b'{"a": ', b"\0" * 20):
    state.write_bytes(damaged)
    remote_access.check_state()
    assert not state.exists()


def test_run_ends_everything(root):
  add_program("tailscaled", DAEMON.replace("600", "0.5"))
  add_program("tailscale", "#!/bin/sh\ncase \"$*\" in *serve*) exit 1;; esac\nsleep 600\n")
  with pytest.raises(remote_access.RemoteAccessError):
    remote_access.run()
  time.sleep(0.1)
  assert subprocess.run(["pgrep", "-f", str(root)]).returncode == 1


def test_run_without_a_working_program(root):
  add_program("tailscaled", "#!/bin/sh\nexit 1\n")
  with pytest.raises(remote_access.RemoteAccessError):
    remote_access.run()


def test_status(user, vehicle, root):  # noqa: F811
  params = Params()
  status = user.get("/api/remote").json
  assert status["step"] == "off" and not status["enabled"] and not status["ssh"] and status["keys"] is None

  params.put_bool("SshEnabled", True)
  params.put("GithubUsername", "somebody")
  assert user.get("/api/remote").json["keys"] is None  # without any keys
  params.put("GithubSshKeys", "ssh-ed25519 SECRET")
  assert user.post("/api/remote", json={"action": "on"}).status_code == 200
  response = user.get("/api/remote")
  assert response.json["step"] == "start" and response.json["ssh"] and response.json["keys"] == "somebody"
  assert "SECRET" not in response.text

  remote_access.write_status("download", percent=12)
  assert user.get("/api/remote").json["percent"] == 12

  for connection, expected in (
    ({"BackendState": "NeedsLogin", "AuthURL": LOGIN}, {"step": "login", "login": LOGIN}),
    ({"BackendState": "NeedsLogin", "AuthURL": "https://example.test/a/1"}, {"step": "connecting"}),
    ({"BackendState": "NeedsMachineAuth"}, {"step": "approval"}),
    ({"BackendState": "Running", "Self": {"Online": False, "TailscaleIPs": None}}, {"step": "connecting"}),
    ({"BackendState": "Running", "User": {"7": {"LoginName": "owner@example.test"}}, "Self": {"Online": True, "UserID": 7, "TailscaleIPs": ["100.64.0.1", "fd7a::1"]}},
     {"step": "connected", "address": "100.64.0.1", "account": "owner@example.test"}),
  ):
    add_connection(connection)
    status = user.get("/api/remote").json
    assert expected.items() <= status.items()

  vehicle(PARK)
  assert user.get("/api/remote").json["step"] == "connected"
  vehicle(DRIVE)
  assert user.get("/api/remote").json["step"] == "paused"


def test_control(user, vehicle, root):  # noqa: F811
  params = Params()
  for body in ({}, {"action": "install"}, {"action": ["on"]}):
    assert user.post("/api/remote", json=body).status_code == 400
  assert user.post("/api/remote", data='{"action": "on"}').status_code == 400  # what another website could send
  vehicle(DRIVE)
  assert user.post("/api/remote", json={"action": "on"}).status_code == 423
  assert not params.get_bool("RemoteAccess")

  vehicle(OFF)
  assert user.post("/api/remote", json={"action": "on"}).status_code == 200
  assert params.get_bool("RemoteAccess")
  assert user.post("/api/remote", json={"action": "logout"}).status_code == 409  # nothing is running
  assert params.get_bool("RemoteAccess")
  add_program("tailscale", "#!/bin/sh\nexit 0\n")
  assert user.post("/api/remote", json={"action": "logout"}).status_code == 200
  assert not params.get_bool("RemoteAccess")


def test_needs_the_password(client, root):  # noqa: F811
  assert client.get("/remote").status_code == 302
  assert client.get("/api/remote").status_code == 401
  assert client.post("/api/remote", json={"action": "on"}).status_code == 401
  assert not Params().get_bool("RemoteAccess")


def test_stays_out_of_the_settings_file():
  assert not Params().get_bool("RemoteAccess")  # the default
  assert "RemoteAccess" not in settings_backup.TOGGLES
