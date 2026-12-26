"""Choosing the driving model from the phone. tools/model_selector.py does the work, like for the settings on the device."""
from __future__ import annotations

import contextlib
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import psutil

from openpilot.common.basedir import BASEDIR
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.system.fleetmanager.vehicle import DRIVE, OFF, PARK, get_vehicle_state
from openpilot.tools import model_selector

SELECTOR = os.path.join(BASEDIR, "tools/model_selector.py")
BUILT_IN = "內建模型"
SHOWN_ERROR_CHARACTERS = 300

# These are the texts of the device, see DrivingModelSelectorControl in selfdrive/ui
STEPS = {
  "downloading": "下載中",
  "retrying": "重試中",
  "validating": "檢查模型中",
  "compiling": "編譯中",
  "activating": "啟用模型中",
  "using_cached_bundle": "使用已下載的模型",
  "using_cached_files": "使用已下載的模型",
}
ERRORS = {
  "download": "模型下載失敗，請確認網路連線後再試一次。",
  "space": "儲存空間不足。",
  "memory": "準備模型時記憶體不足，請重新啟動裝置後再試一次。",
  "unsupported": "這個模型和目前的 openpilot 版本不相容。",
  "compile": "這個模型無法在這台裝置上編譯。",
  "slow": "這個模型在這台裝置上太慢，所以沒有啟用。",
  "busy": "另一個模型還在安裝中，請稍候再試。",
  "other": "發生未預期的錯誤。",
}
STARTED = "車子發動了，所以停止安裝。下載好的檔案會保留，切到 ACC（未發動）後再按一次安裝就會接著做。"
DROVE_OFF = "車子開走了，所以停止切換。打到 P 檔後再試一次。"


class NoList(Exception):
  pass


class Busy(Exception):
  pass


def get_active_name(params: Params) -> str:
  active = model_selector.active_bundle_target(model_selector.default_cache_root())
  if active is None:
    return BUILT_IN
  name = params.get("DrivingModelNameV5") or active.name
  failed = re.fullmatch(r"Stock \((.+) failed to load\)", name)  # from modeld, which uses the built-in model then
  return f"{BUILT_IN}（{failed[1]} 載入失敗）" if failed else name


def _load(cache_root: Path) -> list[dict[str, Any]]:
  """model_sync keeps the list up to date, so it's only downloaded here when there is none."""
  try:
    manifest = model_selector.load_cached_manifest(cache_root)
  except Exception:
    try:
      manifest = model_selector.sync_manifest(cache_root=cache_root)
    except Exception as error:
      cloudlog.exception("fleetmanager: no list of models")
      raise NoList from error
  return model_selector.sort_newest_first(model_selector.list_installable_models(manifest))


def _describe(model: dict[str, Any], cache_root: Path) -> dict[str, Any]:
  """Reads all files of a model that was downloaded before, so this can take a second."""
  summary = model_selector.model_summary(model, cache_root)
  speed, slow = summary["benchmark_ms"], summary["too_slow"]
  return {
    **{key: summary[key] for key in ("id", "name", "added_at", "size", "size_mb", "cached", "active")},
    "ready": summary["compiled"] and speed is not None and not slow,  # the others get compiled and measured again
    "speed": speed,
    "slow": slow,
    "close": speed is not None and not slow and speed > model_selector.MODEL_GOOD_MS,
  }


def get_models() -> list[dict[str, Any]]:
  """The newest one first."""
  cache_root = model_selector.default_cache_root()
  return [_describe(model, cache_root) for model in _load(cache_root)]


def get_model(model_id: str) -> dict[str, Any] | None:
  cache_root = model_selector.default_cache_root()
  return next((_describe(model, cache_root) for model in _load(cache_root) if model["id"] == model_id), None)


def allowed_states(model: dict[str, Any] | None) -> tuple[str, ...]:
  """Compiling needs the GPU and a lot of memory, and openpilot uses both as soon as the car is on."""
  return (OFF, PARK) if model is None or model["ready"] else (OFF,)


def kill_tree(pid: int) -> None:
  """Each process gets stopped before looking for those that it started, so that none of them is missed."""
  with contextlib.suppress(psutil.NoSuchProcess):
    processes = [psutil.Process(pid)]
    for process in processes:
      with contextlib.suppress(psutil.NoSuchProcess):
        process.suspend()
        processes += process.children()
    for process in processes:
      with contextlib.suppress(psutil.NoSuchProcess):
        process.kill()


class Installer:
  """Runs the model selector, for one model at a time. It is made to lose its power at any time, so stopping it is the same:
  the selected model stays as it was, and a finished download is used the next time."""

  def __init__(self) -> None:
    self.lock = threading.Lock()
    self.process: subprocess.Popen[str] | None = None
    self.states: tuple[str, ...] = ()
    self.stop_reason: str | None = None
    self.step_started = 0.
    self.status: dict[str, Any] = {"state": "idle"}

  def get_status(self) -> dict[str, Any]:
    with self.lock:
      if self.status["state"] != "running":
        return dict(self.status)
      return {**self.status, "seconds": int(time.monotonic() - self.step_started)}

  def start(self, model: dict[str, Any] | None, states: tuple[str, ...]) -> None:
    """Without a model, it goes back to the built-in one."""
    command = [sys.executable, SELECTOR, "--cache-root", str(model_selector.default_cache_root())]
    command += ["stock"] if model is None else ["install", model["id"], "--repo-root", BASEDIR, "--python-bin", sys.executable]
    with self.lock:
      if self.process is not None:
        raise Busy
      # It stays in the process group of the server. When the server crashes, manage_fleetmanager stops both.
      process = subprocess.Popen(command, cwd=BASEDIR, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 encoding="utf-8", errors="replace")
      if states == (OFF,):
        # The server only gets what openpilot leaves over, on the small cores. That would make the model look slower than it is.
        with contextlib.suppress(OSError):
          os.sched_setaffinity(process.pid, range(os.sysconf("SC_NPROCESSORS_CONF")))  # includes those that are turned off now
          os.setpriority(os.PRIO_PROCESS, process.pid, 0)
      self.states = states
      self.stop_reason = None
      self.step_started = time.monotonic()
      self.status = {"state": "running", "name": model["name"] if model else BUILT_IN, "step": "準備中", "percent": None}
      self.process = process
    threading.Thread(target=self._follow, args=(process,), daemon=True).start()

  def check(self, state: str) -> None:
    """Has to be called all the time, with the state of the car."""
    if self.process is not None:
      if state not in self.states:
        self.stop(DROVE_OFF if PARK in self.states else STARTED)
    elif state == DRIVE:
      with self.lock:
        if self.status["state"] == "done":  # the new model is used from now on
          self.status = {"state": "idle"}

  def stop(self, reason: str) -> None:
    with self.lock:
      if self.process is not None:
        self.stop_reason = self.stop_reason or reason
        kill_tree(self.process.pid)

  def _set_step(self, status: str) -> None:
    with self.lock:
      if status in ("downloading", "compiling"):
        self.states = (OFF,)  # also for a model that was ready, but has a damaged file
      if STEPS[status] != self.status["step"]:
        self.step_started = time.monotonic()
        self.status.update(step=STEPS[status], percent=None)

  def _follow(self, process: subprocess.Popen[str]) -> None:
    result: dict[str, Any] = {}
    error, details = "other", []
    with process:
      assert process.stdout is not None
      for line in process.stdout:
        kind, _, text = line.strip().partition(" ")
        words = text.split(" ")
        if kind == "MODEL_STATUS" and words[0] in STEPS:
          self._set_step(words[0])
        elif kind == "MODEL_PROGRESS" and len(words) == 3:
          self._set_step("downloading")
          with self.lock:
            self.status["percent"] = min(100, 100 * int(words[1]) // max(1, int(words[2])))
        elif kind == "MODEL_SPEED" and len(words) == 3:
          result |= zip(("speed", "limit", "good"), map(float, words), strict=True)
        elif kind == "MODEL_ERROR":
          error = text
        elif kind == "MODEL_ERROR_LINE":
          details.append(text[:SHOWN_ERROR_CHARACTERS])

    if process.returncode == 0:
      # the model that is running stays until openpilot starts again
      params = Params()
      restarting = get_vehicle_state(params) == PARK
      if restarting:
        params.put_bool("OnroadCycleRequested", True)
      result |= {"state": "done", "restarting": restarting}
    elif self.stop_reason is not None:
      result = {"state": "stopped", "error": self.stop_reason}
    else:
      cloudlog.error(f"fleetmanager: a model could not be installed: {error} {details}")
      result |= {"state": "failed", "error": ERRORS.get(error, ERRORS["other"]), "details": details}
    with self.lock:
      self.process = None
      self.status = {"name": self.status["name"], **result}
