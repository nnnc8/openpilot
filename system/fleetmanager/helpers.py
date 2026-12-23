"""Where the recordings are, and running ffmpeg on them."""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from openpilot.system.hardware import PC
from openpilot.system.hardware.hw import Paths
from openpilot.system.loggerd.uploader import listdir_by_creation

CAMERA_FILES = {
  "qcamera": "qcamera.ts",     # small h264 copy of the road camera
  "fcamera": "fcamera.hevc",
  "ecamera": "ecamera.hevc",
  "dcamera": "dcamera.hevc",
}
CAMERA_LABELS = {
  "qcamera": "前鏡頭",
  "fcamera": "前鏡頭",
  "ecamera": "廣角",
  "dcamera": "車內",
}
SEGMENT_SEC = 60
LOCK_MAX_AGE = 5 * 60
CHUNK_SIZE = 1024 * 512
SEGMENT_NAME = re.compile(r"[0-9A-Za-z-]+--\d+")

# what changes how the car drives, for the evidence pack
DRIVING_SETTINGS = (
  "AccelPersonality",
  "AleSato_AutomaticBrakeHold",
  "AlwaysOnDM",
  "BlinkerPauseSteering",
  "CoastMode",
  "Dynamic_Follow",
  "EarlyLeadBraking",
  "EarlySteerCut",
  "ExperimentalMode",
  "HighSpeedGap",
  "LkasButtonPause",
  "LongitudinalPersonality",
  "NudgelessLaneChange",
  "ReverseAccChange",
  "SmartCruiseControlVision",
  "SmoothStops",
  "TimSignals",
  "road_edge_detection",
)

# next to the recordings, since /tmp is a 150MB RAM disk on AGNOS and too small for rendered videos
DEVICE_CACHE_ROOT = "/data/media/0/fleetmanager_cache"
DEVICE_INDEX_ROOT = "/data/media/0/fleetmanager_index"
CACHE_MAX_BYTES = 2 * 1024 * 1024 * 1024
EMPTY_VIDEO_BYTES = 500

if PC:
  ERROR_LOGS_PATH = os.path.join(str(Path.home()), ".comma", "community", "crashes", "")
else:
  ERROR_LOGS_PATH = "/data/community/crashes/"

_encode_lock = threading.Lock()
_copy_lock = threading.Lock()
_prune_lock = threading.Lock()
_ffmpeg_processes: dict[subprocess.Popen, bool] = {}  # and whether they encode
_shutting_down = threading.Event()


@dataclass(slots=True)
class Segment:
  segment_id: str
  route_id: str
  num: int
  directory: str
  files: dict[str, str]
  lock_time: float | None  # when loggerd started with it, it removes the lock at the end

  @property
  def recording(self) -> bool:
    # the lock stays behind when the device loses power
    return self.lock_time is not None and time.time() - self.lock_time < LOCK_MAX_AGE  # noqa: TID251, compared with file times


def list_file(path: str) -> list[str]:
  return sorted(os.listdir(path), reverse=True) if os.path.exists(path) else []


def get_log_root() -> str:
  return Paths.log_root()


def get_cache_root() -> str:
  root = os.path.join(Paths.download_cache_root(), "fleetmanager") if PC else DEVICE_CACHE_ROOT
  os.makedirs(root, exist_ok=True)
  return root


def get_index_root() -> str:
  root = os.path.join(Paths.download_cache_root(), "fleetmanager_index") if PC else DEVICE_INDEX_ROOT
  os.makedirs(root, exist_ok=True)
  return root


def get_index_path(name: str) -> str:
  return os.path.join(get_index_root(), f"{name}.json")


def is_segment_name(name: str) -> bool:
  return SEGMENT_NAME.fullmatch(name) is not None


def get_segment(segment_id: str) -> Segment:
  """Raises FileNotFoundError when there is no such segment."""
  if not is_segment_name(segment_id):
    raise FileNotFoundError(segment_id)
  directory = os.path.join(get_log_root(), segment_id)
  names = set(os.listdir(directory))
  route_id, _, num = segment_id.rpartition("--")
  lock = first_existing(directory, ["rlog.lock"])
  return Segment(
    segment_id=segment_id,
    route_id=route_id,
    num=int(num),
    directory=directory,
    files={camera: os.path.join(directory, name) for camera, name in CAMERA_FILES.items() if name in names},
    lock_time=os.path.getmtime(lock) if lock else None,
  )


def get_segments(route_id: str | None = None) -> list[Segment]:
  segments = []
  for name in listdir_by_creation(get_log_root()):
    if is_segment_name(name) and (route_id is None or name.rpartition("--")[0] == route_id):
      try:
        segments.append(get_segment(name))
      except FileNotFoundError:  # deleted in the meantime
        pass
  return segments


def first_existing(directory: str, candidates: list[str]) -> str | None:
  for candidate in candidates:
    path = os.path.join(directory, candidate)
    if os.path.exists(path):
      return path
  return None


def video_input(paths: list[str]) -> list[str]:
  """ffmpeg input arguments for consecutive files of one camera."""
  if paths[0].endswith(".hevc"):
    return ["-f", "hevc", "-r", "20", "-i", "concat:" + "|".join(paths)]  # these have no timestamps
  if len(paths) == 1:
    return ["-i", paths[0]]
  # the timestamps start over in every file, and only the concat demuxer takes that into account
  playlist = "ffconcat version 1.0\n" + "".join(f"file 'file:{path}'\n" for path in paths)
  return ["-f", "concat", "-safe", "0", "-protocol_whitelist", "file,data",
          "-i", "data:text/plain;base64," + base64.b64encode(playlist.encode()).decode()]


def is_encoding(command: list[str]) -> bool:
  return "libx264" in command


def _track(command: list[str], **kwargs) -> subprocess.Popen:
  process = subprocess.Popen(command, **kwargs)
  _ffmpeg_processes[process] = is_encoding(command)
  if _shutting_down.is_set():
    process.kill()
  return process


def run_ffmpeg(command: list[str]) -> None:
  process = _track(command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
  try:
    _, stderr = process.communicate()
  finally:
    _ffmpeg_processes.pop(process, None)
  if process.returncode != 0:
    raise RuntimeError(stderr.decode("utf-8", errors="ignore") or "ffmpeg failed")


def stream_ffmpeg(command: list[str]):
  process = _track(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=CHUNK_SIZE)
  assert process.stdout is not None
  try:
    while chunk := process.stdout.read(CHUNK_SIZE):
      yield chunk
    if process.wait() != 0:
      # this closes the connection, otherwise the browser takes half a video for a finished download
      raise RuntimeError("ffmpeg stopped")
  finally:
    process.kill()
    process.wait()
    process.stdout.close()
    _ffmpeg_processes.pop(process, None)


def stop_ffmpeg(only_encoding: bool = False) -> None:
  for process, encoding in list(_ffmpeg_processes.items()):
    if encoding or not only_encoding:
      process.kill()


def shut_down() -> None:
  _shutting_down.set()
  stop_ffmpeg()


def is_stale(cache_path: str, source_paths: list[str]) -> bool:
  if not os.path.exists(cache_path):
    return True
  cache_mtime = os.path.getmtime(cache_path)
  return any(os.path.getmtime(path) > cache_mtime for path in source_paths)


def render_cached(cache_path: str, source_paths: list[str], build_command: Callable[[str], list[str]]) -> str:
  """build_command gets the output path, and returns a command that ends with it."""
  # one of each kind at a time: they are heavy, and the browser often asks for the same file twice
  with _encode_lock if is_encoding(build_command(cache_path)) else _copy_lock:
    if is_stale(cache_path, source_paths):
      prune_cache()
      os.makedirs(os.path.dirname(cache_path), exist_ok=True)
      # an interrupted render must not be served as a finished file
      partial_path = f"{cache_path}.{threading.get_ident()}.part"
      try:
        run_ffmpeg(build_command(partial_path))
        if os.path.getsize(partial_path) < EMPTY_VIDEO_BYTES:  # not an error for ffmpeg
          raise RuntimeError("there is no video in this range")
        os.replace(partial_path, cache_path)
      finally:
        if os.path.exists(partial_path):
          os.unlink(partial_path)
  return cache_path


def remove_partial_files() -> None:
  """What was left behind when the server got killed. Only for when nothing is rendering."""
  for directory, _, names in os.walk(get_cache_root()):
    for name in names:
      if name.endswith(".part"):
        os.unlink(os.path.join(directory, name))


def prune_cache() -> None:
  """Drop the oldest generated files. They share the disk with the recordings, which get deleted when it fills up."""
  with _prune_lock:
    files = []
    for directory, subdirectories, names in os.walk(get_cache_root()):
      # merging takes too long to do it again, so media.py looks after those
      subdirectories[:] = [name for name in subdirectories if name not in ("merged", "merging")]
      for name in names:
        path = os.path.join(directory, name)
        try:
          stats = os.stat(path)
        except FileNotFoundError:
          continue
        files.append((stats.st_mtime, stats.st_size, path))

    total = sum(size for _, size, _ in files)
    for _, size, path in sorted(files):
      if total <= CACHE_MAX_BYTES:
        break
      if path.endswith(".part"):  # still being written
        continue
      os.unlink(path)
      total -= size


def build_evidence_pack(route_id: str, trip: dict[str, Any]) -> str:
  import zipfile
  from openpilot.common.params import Params

  params = Params()
  contents = {
    "route.json": trip,
    "params.json": {key: params.get(key) for key in DRIVING_SETTINGS},
    "git.json": {
      "commit": params.get("GitCommit") or "unknown",
      "branch": params.get("GitBranch") or "unknown",
      "version": params.get("Version") or "unknown",
    },
  }
  zip_path = os.path.join(get_cache_root(), f"evidence-{route_id}.zip")
  with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
    for name, content in contents.items():
      zf.writestr(name, json.dumps(content, indent=2, ensure_ascii=False))
  return zip_path
