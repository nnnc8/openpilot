"""Lets the owner reach SSH of this device from another network, with Tailscale.

manage_fleetmanager.py only runs this while the car is off or in park, and it is turned on in the page. Out of park, it runs
remote_access_driving.py instead, which can only read. Everything is in ROOT, and nothing of the system is changed: Tailscale runs without
root, and without a network interface, routes or DNS settings of its own.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import shutil
import signal
import subprocess
import tarfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import requests

from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.common.time_helpers import system_time_valid
from openpilot.system.fleetmanager.vehicle import DRIVE, get_vehicle_state

VERSION = "1.106.6"
# of the official file, see https://pkgs.tailscale.com/stable. The device only runs a file with this hash
SHA256 = "76acc25127c51ea02241030e996e986144d8b9e1097140bba84bd37853ed0c28"
NAME = f"tailscale_{VERSION}_arm64"
URL = f"https://pkgs.tailscale.com/stable/{NAME}.tgz"
PROGRAMS = ("tailscale", "tailscaled")
MAX_DOWNLOAD_BYTES = 50_000_000
# The connection is usually the hotspot of a phone. An attempt counts when any of the file arrives, also when the power goes during it
MAX_DOWNLOADS = 3
NEEDED_BYTES = 500_000_000

ROOT = Path("/data/tailscale")  # stays when openpilot is updated or changed to another branch
SOCKET = Path("/tmp/dsf_tailscaled.sock")
STATUS = Path("/tmp/dsf_remote_access.json")
HOSTNAME = "dsf-c3"
LOGIN_PAGE = "https://login.tailscale.com/"

RETRY_DELAY = 10.
MAX_RETRY_DELAY = 300.
LONG_RUN = 300.  # s, a problem after that is a new one
START_TIMEOUT = 30.
UP_INTERVAL = 5.
LOGIN_CHECK_INTERVAL = 30.
COMMAND_TIMEOUT = 5.
PARK_CHECK_INTERVAL = 1.
LOGOUT_TIMEOUT = 15.


class RemoteAccessError(Exception):
  """Has a text for the page."""


class DownloadStopped(RemoteAccessError):
  """Trying again would only use up more of the mobile data. The owner can turn it off and on again."""


def write_status(step: str, **values: Any) -> None:
  temporary = STATUS.with_suffix(".tmp")
  temporary.write_text(json.dumps({"step": step, **values}))
  temporary.replace(STATUS)


def get_programs() -> Path:
  return ROOT / VERSION


def tailscale(*arguments: str) -> list[str]:
  return [str(get_programs() / "tailscale"), f"--socket={SOCKET}", *arguments]


# ---- on the device ----

def _sync(path: Path) -> None:
  fd = os.open(path, os.O_RDONLY)
  try:
    os.fsync(fd)
  finally:
    os.close(fd)


def _get_downloads_path() -> Path:
  return ROOT / "downloads.json"


def read_downloads() -> dict[str, Any]:
  """What was tried for this file, also before a restart. Another version starts from zero."""
  try:
    downloads = json.loads(_get_downloads_path().read_text())
    if downloads["file"] == SHA256:
      return {"file": SHA256, "count": int(downloads["count"]), "wrong": bool(downloads["wrong"])}
  except (OSError, ValueError, KeyError, TypeError):
    pass
  return {"file": SHA256, "count": 0, "wrong": False}


def write_downloads(downloads: dict[str, Any]) -> None:
  temporary = ROOT / "downloads.tmp"
  temporary.write_text(json.dumps(downloads))
  _sync(temporary)
  temporary.replace(_get_downloads_path())
  _sync(ROOT)


def check_downloads() -> dict[str, Any]:
  downloads = read_downloads()
  if downloads["wrong"]:
    raise DownloadStopped("下載的檔案和官方版本不符，沒有安裝")
  if downloads["count"] >= MAX_DOWNLOADS:
    raise DownloadStopped(f"下載中斷了 {MAX_DOWNLOADS} 次，先停止以節省流量")
  return downloads


def download(target: Path, on_progress: Callable[[int], None]) -> None:
  downloads = check_downloads()
  digest, size, shown = hashlib.sha256(), 0, -1
  with requests.get(URL, stream=True, timeout=20) as response, target.open("wb") as f:
    response.raise_for_status()
    total = int(response.headers.get("Content-Length", 0))
    for chunk in response.iter_content(256 * 1024):
      if not size:
        downloads["count"] += 1
        write_downloads(downloads)
      size += len(chunk)
      if size > MAX_DOWNLOAD_BYTES:
        break
      digest.update(chunk)
      f.write(chunk)
      percent = min(size * 100 // total, 100) if total else 0
      if percent != shown:
        on_progress(percent)
        shown = percent
  if size < total:
    raise requests.ConnectionError("the download ended early")
  if digest.hexdigest() != SHA256:
    write_downloads(downloads | {"wrong": True})
    check_downloads()


def install() -> None:
  """The power can go at any time, so the directory only gets its name when everything in it is on the disk."""
  if get_programs().is_dir():
    return
  temporary = ROOT / "download"
  shutil.rmtree(temporary, ignore_errors=True)
  check_downloads()
  if shutil.disk_usage(ROOT).free < NEEDED_BYTES:
    raise RemoteAccessError("C3 的空間不足，沒有下載")
  programs = temporary / VERSION
  programs.mkdir(parents=True)
  archive = temporary / "tailscale.tgz"
  write_status("download", percent=0)
  download(archive, lambda percent: write_status("download", percent=percent))
  with tarfile.open(archive) as tar:
    for name in PROGRAMS:
      source = tar.extractfile(f"{NAME}/{name}")
      if source is None:
        raise RemoteAccessError("下載的檔案不完整，沒有安裝")
      with source, (programs / name).open("wb") as f:
        shutil.copyfileobj(source, f)
      (programs / name).chmod(0o755)
      _sync(programs / name)
  _sync(programs)
  programs.rename(get_programs())
  _sync(ROOT)
  _get_downloads_path().unlink(missing_ok=True)


def clean_up() -> None:
  """Removes older versions and downloads that didn't finish. The login is in tailscaled.state, and stays."""
  for path in ROOT.iterdir():
    if path.is_dir() and path.name != VERSION and (path.name == "download" or (path / "tailscaled").exists()):
      shutil.rmtree(path, ignore_errors=True)


def check_state() -> None:
  """tailscaled doesn't start with a damaged file. Without the file, it asks for a new login."""
  state = ROOT / "tailscaled.state"
  try:
    json.loads(state.read_bytes())
  except FileNotFoundError:
    pass
  except ValueError:
    cloudlog.error("remote access: removed a damaged login")
    state.unlink()


def _end_with_parent() -> None:
  ctypes.CDLL(None).prctl(1, signal.SIGKILL)  # PR_SET_PDEATHSIG


def _read_connection() -> dict[str, Any]:
  try:
    result = subprocess.run(tailscale("status", "--json"), capture_output=True, timeout=COMMAND_TIMEOUT, check=True)
    status: dict[str, Any] = json.loads(result.stdout)
    return status
  except (OSError, subprocess.SubprocessError, ValueError):
    return {}


def start_daemon(*arguments: str) -> subprocess.Popen[bytes]:
  SOCKET.unlink(missing_ok=True)
  # Without a TUN device, connections from the other devices of the owner arrive at 127.0.0.1. SSH still asks for a key.
  # The output can have the address for logging in, so it isn't kept in a log.
  return subprocess.Popen([str(get_programs() / "tailscaled"), "--tun=userspace-networking", f"--statedir={ROOT}", f"--socket={SOCKET}",
                           "--port=0", "--no-logs-no-support", *arguments],
                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, preexec_fn=_end_with_parent)


def wait_for_daemon(daemon: subprocess.Popen[bytes]) -> None:
  end = time.monotonic() + START_TIMEOUT
  while not SOCKET.exists():
    if daemon.poll() is not None or time.monotonic() > end:
      raise RemoteAccessError("Tailscale 無法啟動")
    time.sleep(0.2)


def get_up_command() -> list[str]:
  return tailscale("up", "--reset", f"--hostname={HOSTNAME}", "--accept-dns=false", "--accept-routes=false")


def _open_ssh() -> bool:
  try:
    subprocess.run(tailscale("serve", "reset"), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   timeout=COMMAND_TIMEOUT, check=True)
  except subprocess.SubprocessError:
    return False
  return True


def run() -> None:
  """Returns when tailscaled ends, which it shouldn't."""
  daemon = start_daemon()
  up = None
  is_open = False
  try:
    wait_for_daemon(daemon)
    write_status("running")
    checked = time.monotonic()
    while daemon.poll() is None:
      # remote_access_driving.py closes the port of the full SSH, and Tailscale remembers that
      if not is_open:
        is_open = _open_ssh()
      if up is not None and up.poll() == 0 and time.monotonic() - checked >= LOGIN_CHECK_INTERVAL:
        checked = time.monotonic()
        if _read_connection().get("BackendState") == "NeedsLogin":  # it expired, or the device was removed from the account
          up = None
      if up is None or up.poll():  # not again after it worked
        # waits for the login, and changes nothing when there already is one
        up = subprocess.Popen(get_up_command(),
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, preexec_fn=_end_with_parent)
      time.sleep(UP_INTERVAL)
    raise RemoteAccessError("Tailscale 停止了")
  finally:
    for process in (up, daemon):
      if process is not None:
        process.kill()
        process.wait()


def _end_when_driving() -> None:
  """manage_fleetmanager.py stops this too, but it can be stuck for a while when the disk is."""
  params = Params()
  while get_vehicle_state(params) != DRIVE:
    time.sleep(PARK_CHECK_INTERVAL)
  os._exit(0)  # whatever the main thread does. The programs end together with it


def main() -> None:
  threading.Thread(target=_end_when_driving, daemon=True).start()
  os.umask(0o077)  # the login is only for this user
  ROOT.mkdir(parents=True, exist_ok=True)
  delay = RETRY_DELAY
  while True:
    started = time.monotonic()
    try:
      # the clock is wrong until there is a connection, and nothing can be verified before that
      if not system_time_valid():
        write_status("network")
        while not system_time_valid():
          time.sleep(1)
      install()
      clean_up()
      check_state()
      write_status("start")
      run()
    except DownloadStopped as error:
      cloudlog.error(f"remote access: {error}")
      write_status("stopped", error=str(error))
      while _get_downloads_path().exists():  # until it's turned off, or on again before this was ended
        time.sleep(1.)
      delay = RETRY_DELAY
      continue
    except RemoteAccessError as error:
      cloudlog.error(f"remote access: {error}")
      write_status("error", error=str(error))
    except requests.RequestException:
      cloudlog.warning("remote access: the download failed")
      write_status("error", error="下載失敗，請確認 C3 能上網")
    except (OSError, tarfile.TarError, KeyError):
      cloudlog.exception("remote access failed")
      write_status("error", error="安裝失敗")
    if time.monotonic() - started >= LONG_RUN:
      delay = RETRY_DELAY
    time.sleep(delay)
    delay = min(delay * 2, MAX_RETRY_DELAY)


# ---- for the page ----

def _get_connection() -> dict[str, Any]:
  status = _read_connection()
  if not status:
    return {"step": "start"}
  if status.get("BackendState") == "Running":
    device = status.get("Self") or {}
    addresses = device.get("TailscaleIPs") or []
    account = (status.get("User") or {}).get(str(device.get("UserID"))) or {}
    return {"step": "connected" if device.get("Online") else "connecting", "address": addresses[0] if addresses else None,
            "expires": device.get("KeyExpiry"), "account": account.get("LoginName")}
  login = status.get("AuthURL") or ""
  if login.startswith(LOGIN_PAGE):
    return {"step": "login", "login": login}
  if status.get("BackendState") == "NeedsMachineAuth":
    return {"step": "approval"}
  return {"step": "connecting"}


def get_status(params: Params, is_parked: bool) -> dict[str, Any]:
  status: dict[str, Any] = {
    "enabled": params.get_bool("RemoteAccess"),
    "name": HOSTNAME,
    # both can only be set on the device
    "ssh": params.get_bool("SshEnabled"),
    "keys": params.get("GithubUsername") if params.get("GithubSshKeys") else None,
  }
  if not status["enabled"]:
    return status | {"step": "off"}
  if not is_parked:
    return status | {"step": "paused"}
  try:
    progress = json.loads(STATUS.read_text())
  except (OSError, ValueError):
    progress = {"step": "start"}
  return status | (_get_connection() if progress["step"] == "running" else progress)


def set_enabled(params: Params, enabled: bool) -> None:
  if enabled and not params.get_bool("RemoteAccess"):
    STATUS.unlink(missing_ok=True)  # of the last time
    _get_downloads_path().unlink(missing_ok=True)  # the owner asked for another try
  params.put_bool("RemoteAccess", enabled)


def log_out(params: Params) -> None:
  """Also turns it off. The next time asks for a login again."""
  try:
    subprocess.run(tailscale("logout"), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   timeout=LOGOUT_TIMEOUT, check=True)
  except (OSError, subprocess.SubprocessError):
    raise RemoteAccessError("沒有登出。車子要停在 P 檔或 ACC，C3 也要連上網路") from None
  set_enabled(params, False)


if __name__ == "__main__":
  main()
