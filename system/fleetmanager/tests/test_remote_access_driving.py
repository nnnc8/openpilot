import fcntl
import json
import os
import subprocess
import sys

import pytest

from openpilot.common.params import Params
from openpilot.system.fleetmanager import driving_shell, remote_access, remote_access_driving
from openpilot.system.fleetmanager.tests.test_remote_access import DAEMON, add_program, root  # noqa: F401

SEGMENT = "0000032d--0123456789--4"
CLOSED = {"TCP": {"22": {"TCPForward": "127.0.0.1:1"}}}

# writes what it was asked, and answers like Tailscale
CLIENT = """#!/bin/sh
echo "$*" >> {root}/calls
case "$*" in
  *"serve status"*) cat {root}/ports;;
  *status*) echo '{{"BackendState": "{state}"}}';;
esac
"""


@pytest.fixture
def device(tmp_path, monkeypatch, capsys):
  for name in ("PARAMS", "SHARED_PARAMS", "RECORDINGS", "LOGS"):
    monkeypatch.setattr(driving_shell, name, tmp_path / name)
    (tmp_path / name).mkdir()
  monkeypatch.setattr(driving_shell, "LOCK", tmp_path / "lock")
  (tmp_path / "lock").touch()
  for name in ("signal.alarm", "resource.setrlimit", "signal.signal"):  # they would stay for the other tests
    module, function = name.split(".")
    monkeypatch.setattr(getattr(driving_shell, module), function, lambda *_: None)

  def run(command):
    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", command)
    code = driving_shell.main()
    output = capsys.readouterr()
    return code, output.out, output.err
  run.path = tmp_path
  return run


@pytest.mark.parametrize("command", [
  "", "bash", "sh -c id", "sudo reboot", "status; reboot", "status && id", "status\nid", "$(id)", "`id`", "/bin/status", "scp -t /data", "'", "STATUS",
  "status /etc", "log -5", "log 5 6", "log ../x", "trips x", "get", f"get {SEGMENT}", f"get {SEGMENT}/fcamera.hevc", f"get {SEGMENT}/../../params/d/x",
  f"get ../{SEGMENT}/qlog", "get /data/params/d/GithubSshKeys", f"get {SEGMENT}/qlog {SEGMENT}/rlog", f"get {SEGMENT}\n/qlog",
])
def test_everything_else_is_refused(device, command):
  code, out, err = device(command)
  assert code == 2 and not out and err


def test_status_shows_nothing_private(device):
  for name, value in (("GitCommit", "0bb9341"), ("GithubSshKeys", "SECRET"), ("FleetManagerPassword", "SECRET"), ("HardwareSerial", "SECRET")):
    (device.path / "PARAMS" / name).write_text(value)
  code, out, _ = device("status")
  assert code == 0 and "GitCommit: 0bb9341" in out and "MemAvailable" in out and "SECRET" not in out


def test_log(device):
  (device.path / "LOGS" / "swaglog.0000000001").write_text("old\n")
  (device.path / "LOGS" / "swaglog.0000000002").write_text("".join(f"line {i}\n" for i in range(1000)) + '{"msg": {"event": "STATUS_PACKET", "location": 1}}\n')
  assert device("log 2")[1] == "line 998\nline 999\n"
  (device.path / "LOGS" / "swaglog.0000000003").write_text("newest\n")
  assert device("log 2")[1] == "line 999\nnewest\n"
  assert len(device("log 9999")[1].splitlines()) == driving_shell.MAX_LOG_LINES


def test_log_never_shows_a_part_of_a_hidden_line(device, monkeypatch):
  hidden = '{"msg": {"event": "STATUS_PACKET", "location": 25.03}}\n'
  (device.path / "LOGS" / "swaglog.0000000001").write_text("old\n" + hidden + "after\n")
  (device.path / "LOGS" / "swaglog.0000000002").write_text("newest\n")
  for limit in range(1, len("old\n" + hidden + "after\nnewest\n") + 5):
    monkeypatch.setattr(driving_shell, "MAX_LOG_BYTES", limit)
    out = device("log 100")[1]
    assert "location" not in out and set(out.splitlines()) <= {"old", "after", "newest"}


def test_get_only_reads_the_logs(device, tmp_path):
  segment = device.path / "RECORDINGS" / SEGMENT
  segment.mkdir()
  (segment / "qlog.zst").write_text("numbers")
  (segment / "rlog").symlink_to("/etc/passwd")
  os.mkfifo(segment / "qlog")
  assert device("trips")[1].split()[0] == SEGMENT
  assert device(f"get {SEGMENT}/qlog.zst")[:2] == (0, "numbers")
  for name in ("rlog", "qlog", "rlog.zst"):
    assert device(f"get {SEGMENT}/{name}")[:2] == (2, "")


def test_the_limits_work_in_a_real_process(tmp_path):
  def run(command):
    return subprocess.run([sys.executable, "-IB", remote_access_driving.SHELL], env={"SSH_ORIGINAL_COMMAND": command}, capture_output=True, text=True, timeout=20)
  result = run("status")
  assert result.returncode == 0 and "load:" in result.stdout, result.stderr
  with remote_access_driving.SHELL.open("rb") as lock:  # as if another one is running
    fcntl.flock(lock, fcntl.LOCK_EX)
    assert run("status").returncode == 3


def prepare(root, monkeypatch, state="Running", ports=CLOSED):  # noqa: F811
  monkeypatch.setattr(remote_access_driving, "CHECK_INTERVAL", 0.05)
  monkeypatch.setattr(remote_access_driving, "start_sshd", lambda: subprocess.Popen(["sleep", "600"]))
  add_program("tailscaled", DAEMON.replace("600", "3"))
  add_program("tailscale", CLIENT.format(root=root, state=state))
  (root / "ports").write_text(json.dumps(ports))
  (root / "tailscaled.state").write_text('{"login": 1}')


def get_calls(root):  # noqa: F811
  return [line.split(" ", 1)[1] for line in (root / "calls").read_text().splitlines()]


def test_connections_are_only_allowed_after_the_full_ssh_is_closed(root, monkeypatch):  # noqa: F811
  prepare(root, monkeypatch)
  with pytest.raises(remote_access.RemoteAccessError, match="ended"):
    remote_access_driving.run()
  assert json.loads((root / "driving" / "tailscaled.json").read_text())["shieldsUp"] is True
  calls = get_calls(root)
  assert calls[0] == "status --json" and calls[1].startswith("serve --bg") and calls[2] == "serve status --json"
  assert calls[3].startswith("up --reset") and calls[4] == "serve status --json"


@pytest.mark.parametrize("ports", [{}, {"TCP": None}, {"TCP": {"22": {"TCPForward": "127.0.0.1:22"}}}, {"TCP": {"2222": {"TCPForward": "127.0.0.1:1"}}}])
def test_stays_blocked_when_the_full_ssh_is_not_closed(root, monkeypatch, ports):  # noqa: F811
  prepare(root, monkeypatch, ports=ports)
  with pytest.raises(remote_access.RemoteAccessError, match="isn't closed"):
    remote_access_driving.run()
  assert not any(call.startswith("up") for call in get_calls(root))


def test_the_login_for_park_is_only_copied(root, monkeypatch):  # noqa: F811
  prepare(root, monkeypatch)
  add_program("tailscaled", """#!/bin/sh
for argument; do case "$argument" in --statedir=*) echo changed > "${argument#--statedir=}/tailscaled.state";; esac; done
""")
  with pytest.raises(remote_access.RemoteAccessError):
    remote_access_driving.run()
  assert (root / "driving" / "tailscaled.state").read_text() == "changed\n"
  assert (root / "tailscaled.state").read_text() == '{"login": 1}'
  remote_access.clean_up()
  assert not (root / "driving" / "tailscaled.state").exists() and (root / "tailscaled.state").exists()


def test_waits_for_a_network(root, monkeypatch):  # noqa: F811
  prepare(root, monkeypatch)
  add_program("tailscale", CLIENT.format(root=root, state="Starting").replace("#!/bin/sh\n", f"#!/bin/sh\n[ -e {root}/calls ] && exec {root}/online \"$@\"\n"))
  (root / "online").write_text(CLIENT.format(root=root, state="Running"))
  (root / "online").chmod(0o755)
  with pytest.raises(remote_access.RemoteAccessError, match="ended"):
    remote_access_driving.run()
  calls = get_calls(root)
  assert calls[:2] == ["status --json"] * 2 and calls[2].startswith("serve --bg") and calls[4].startswith("up --reset")


def test_never_asks_for_a_login(root, monkeypatch):  # noqa: F811
  prepare(root, monkeypatch, state="NeedsLogin")
  with pytest.raises(remote_access.RemoteAccessError, match="not connected"):
    remote_access_driving.run()
  assert get_calls(root) == ["status --json"]


def test_sshd_accepts_its_settings(root, tmp_path):  # noqa: F811
  Params().put("GithubSshKeys", "ssh-ed25519 AAAA")
  sshd = remote_access_driving.start_sshd()
  try:
    with pytest.raises(subprocess.TimeoutExpired):
      sshd.wait(1)
    with open(f"/proc/{sshd.pid}/status") as f:
      assert "NoNewPrivs:\t1" in f.read()
    config = root / "driving" / "sshd_config"
    shown = subprocess.run(["/usr/sbin/sshd", "-T", "-f", config], capture_output=True, text=True, check=True).stdout.splitlines()
    for line in ("listenaddress 127.0.0.1:2222", "passwordauthentication no", "kbdinteractiveauthentication no", "permittty no", "disableforwarding yes",
                 "permituserrc no", "permituserenvironment no", "authenticationmethods publickey", "maxsessions 1"):
      assert line in shown
    assert any(line.startswith("forcecommand exec ") and line.endswith("driving_shell.py") for line in shown)
    assert (root / "driving" / "host_key").stat().st_mode & 0o077 == 0
  finally:
    sshd.kill()
    sshd.wait()
