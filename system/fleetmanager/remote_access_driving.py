"""The remote access while the car isn't parked. It can only read, and the device enforces that, not the other side.

The SSH of the system gives a full shell, whose user can stop openpilot and use sudo. So out of park, Tailscale doesn't pass connections on
to it. There is another sshd instead, at PORT, that always runs driving_shell.py, whatever the other side asks for. That only knows a few
commands. Neither can get more rights than this process, and everything has the lowest priority and stays on the small cores.
"""
from __future__ import annotations

import ctypes
import getpass
import json
import os
import resource
import shutil
import subprocess
import sys
import time
from pathlib import Path

from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.common.time_helpers import system_time_valid
from openpilot.system.fleetmanager import remote_access
from openpilot.system.fleetmanager.remote_access import RemoteAccessError, tailscale

PORT = 2222
SYSTEM_SSH_PORT = 22
CLOSED = "tcp://127.0.0.1:1"  # nothing listens there, and only root could
SHELL = Path(__file__).with_name("driving_shell.py")
CHECK_INTERVAL = 5.
# This only gets what the other programs leave of the small cores, so starting a program can take many seconds during a drive
COMMAND_TIMEOUT = 60.
MAX_RETRY_DELAY = 30.  # a drive is short
PR_SET_NO_NEW_PRIVS = 38


class LoginNeeded(RemoteAccessError):
  pass


def get_sshd_options(directory: Path) -> dict[str, str]:
  return {
    "ListenAddress": f"127.0.0.1:{PORT}",  # not on the Wi-Fi
    "HostKey": str(directory / "host_key"),
    "PidFile": "none",
    # the same keys as the SSH of the system
    "AuthorizedKeysFile": Params().get_param_path("GithubSshKeys"),
    "StrictModes": "no",
    "AllowUsers": getpass.getuser(),
    "AuthenticationMethods": "publickey",
    "PubkeyAuthentication": "yes",
    "PasswordAuthentication": "no",
    "KbdInteractiveAuthentication": "no",
    "UsePAM": "no",
    # -I and -B: nothing from the environment or the current directory, and nothing is written
    "ForceCommand": f"exec {sys.executable} -IB {SHELL}",
    "DisableForwarding": "yes",
    "PermitTTY": "no",
    "PermitTunnel": "no",
    "PermitUserEnvironment": "no",
    "PermitUserRC": "no",
    "MaxStartups": "3",
    "MaxSessions": "1",
    "LoginGraceTime": "20",
    "ClientAliveInterval": "15",
    "ClientAliveCountMax": "3",
    "UseDNS": "no",
    "LogLevel": "ERROR",
  }


def _limit() -> None:
  libc = ctypes.CDLL(None)
  # also for everything that it starts, so sudo doesn't work
  if libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
    os._exit(1)
  resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
  remote_access._end_with_parent()


def start_sshd() -> subprocess.Popen[bytes]:
  directory = remote_access.ROOT / "driving"
  directory.mkdir(exist_ok=True)
  key = directory / "host_key"
  if not key.exists():
    temporary = directory / "new_key"
    temporary.unlink(missing_ok=True)
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "", "-f", str(temporary)], stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=COMMAND_TIMEOUT, check=True)
    remote_access._sync(temporary)
    temporary.replace(key)
  config = directory / "sshd_config"
  config.write_text("".join(f"{name} {value}\n" for name, value in get_sshd_options(directory).items()))
  sshd = shutil.which("sshd", path="/usr/sbin:/usr/bin:/sbin:/bin")
  if sshd is None:
    raise RemoteAccessError("no sshd")
  return subprocess.Popen([sshd, "-D", "-e", "-f", str(config)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, preexec_fn=_limit)


def _command(*arguments: str) -> str:
  try:
    return subprocess.run(tailscale(*arguments), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=COMMAND_TIMEOUT, check=True).stdout
  except subprocess.SubprocessError:
    raise RemoteAccessError(f"tailscale {arguments[0]} failed") from None


def check_closed() -> None:
  """The full SSH isn't reachable"""
  ports = json.loads(_command("serve", "status", "--json")).get("TCP") or {}
  if ports != {str(SYSTEM_SSH_PORT): {"TCPForward": CLOSED.removeprefix("tcp://")}}:
    raise RemoteAccessError("the full SSH isn't closed")


def run() -> None:
  directory = remote_access.ROOT / "driving"
  directory.mkdir(exist_ok=True)
  # Tailscale remembers that the port is closed. That has to stay out of the file for park, which other versions of openpilot use too
  shutil.copyfile(remote_access.ROOT / "tailscaled.state", directory / "tailscaled.state")
  config = directory / "tailscaled.json"
  # Blocks every connection from the start, until the port of the full SSH is closed
  config.write_text(json.dumps({"version": "alpha0", "locked": False, "shieldsUp": True}))
  processes = [start_sshd()]
  try:
    processes.append(remote_access.start_daemon(directory, f"--config={config}"))
    remote_access.wait_for_daemon(processes[1], COMMAND_TIMEOUT)
    # Tailscale connects by itself when there is a network, which can be much later. Starting again would only take longer
    while (state := remote_access._read_connection(COMMAND_TIMEOUT).get("BackendState")) != "Running":
      # logging in is only possible in park
      if state in ("NeedsLogin", "NeedsMachineAuth"):
        raise LoginNeeded(f"not connected: {state}")
      if any(process.poll() is not None for process in processes):
        raise RemoteAccessError("a program ended")
      time.sleep(CHECK_INTERVAL)  # often without a network for the whole drive, and every check starts a program
    _command("serve", "--bg", "--yes", f"--tcp={SYSTEM_SSH_PORT}", CLOSED)
    check_closed()
    subprocess.run(remote_access.get_up_command(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   timeout=COMMAND_TIMEOUT, check=True)  # without the block
    check_closed()
    cloudlog.info("remote access while driving: ready")
    while all(process.poll() is None for process in processes):
      time.sleep(CHECK_INTERVAL)
    raise RemoteAccessError("a program ended")
  finally:
    for process in processes:
      process.kill()
      process.wait()


def main() -> None:
  os.umask(0o077)
  delay = remote_access.RETRY_DELAY
  while True:
    started = time.monotonic()
    # nothing is downloaded during a drive
    if system_time_valid() and remote_access.get_programs().is_dir() and (remote_access.ROOT / "tailscaled.state").exists():
      try:
        run()
      except RemoteAccessError as error:
        cloudlog.error(f"remote access while driving: {error}")
        if isinstance(error, LoginNeeded):
          delay = remote_access.MAX_RETRY_DELAY
      except (OSError, ValueError, subprocess.SubprocessError):
        cloudlog.exception("remote access while driving failed")
    if time.monotonic() - started >= remote_access.LONG_RUN:
      delay = remote_access.RETRY_DELAY
    time.sleep(delay)
    delay = min(delay * 2, MAX_RETRY_DELAY)


if __name__ == "__main__":
  main()
