"""Where the recordings are, and running ffmpeg on them."""
from __future__ import annotations

import base64
import functools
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

from openpilot.common.params import Params
from openpilot.system.hardware import PC
from openpilot.system.hardware.hw import Paths
from openpilot.system.loggerd.config import get_archive_root, get_trash_root
from openpilot.system.loggerd.deleter import has_preserve_xattr
from openpilot.system.loggerd.uploader import get_directory_sort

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
CHUNK_SIZE = 1024 * 512
SEGMENT_NAME = re.compile(r"[0-9A-Za-z-]+--\d+")

# what changes how the car drives, for the evidence pack
DRIVING_SETTINGS = (
  "AccelPersonality",
  "AleSato_AutomaticBrakeHold",
  "AlwaysOnDM",
  "BlinkerPauseSteering",
  "BrakeHoldGuarded",
  "BrakeHoldOnPress",
  "CoastMode",
  "DrivingModelFirst",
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
  "SpeedAwareSteering",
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
_preview_lock = threading.Lock()
_prune_lock = threading.Lock()
_ffmpeg_processes: set[subprocess.Popen] = set()
_shutting_down = threading.Event()
_segment_cache: dict[str, tuple[int, Segment]] = {}


@dataclass(slots=True, frozen=True)
class Segment:
  segment_id: str
  route_id: str
  num: int
  directory: str
  files: dict[str, str]  # the path for every camera
  sizes: dict[str, int]  # of all files, by name
  modified: float
  saved: bool
  recording: bool

  @property
  def bytes(self) -> int:
    return sum(self.sizes.values())


def list_file(path: str) -> list[str]:
  return sorted(os.listdir(path), reverse=True) if os.path.exists(path) else []


def get_log_root() -> str:
  return Paths.log_root()


def get_cache_root() -> str:
  root = os.path.join(Paths.download_cache_root(), "fleetmanager") if PC else DEVICE_CACHE_ROOT
  os.makedirs(root, exist_ok=True)
  return root


@functools.cache  # the list of trips asks for thousands of paths in it
def make_index_root(root: str) -> str:
  os.makedirs(root, exist_ok=True)
  return root


def get_index_root() -> str:
  return make_index_root(os.path.join(Paths.download_cache_root(), "fleetmanager_index") if PC else DEVICE_INDEX_ROOT)


def get_index_path(name: str) -> str:
  return os.path.join(get_index_root(), f"{name}.json")


def get_track_path(segment_id: str) -> str:
  """Not in the index, because the list of trips reads all of those."""
  return os.path.join(get_index_root(), f"{segment_id}.track")


def get_motion_path(segment_id: str) -> str:
  """When the car moved."""
  return os.path.join(get_index_root(), f"{segment_id}.motion")


def write_json(path: str, data: Any) -> None:
  """The device can lose power at any time, and this never leaves half a file behind."""
  with open(path + ".part", "w", encoding="utf-8") as f:
    json.dump(data, f, ensure_ascii=False)
  replace_file(path + ".part", path)


def sync_file(path: str) -> None:
  """Or a directory, which has the names of its files."""
  descriptor = os.open(path, os.O_RDONLY)
  try:
    os.fsync(descriptor)
  finally:
    os.close(descriptor)


def replace_file(source: str, destination: str) -> None:
  sync_file(source)  # otherwise the new name can reach the disk before the content does
  os.replace(source, destination)
  sync_file(os.path.dirname(destination))


def remove_file(path: str) -> None:
  try:
    os.unlink(path)
  except FileNotFoundError:
    pass


def is_segment_name(name: str) -> bool:
  return SEGMENT_NAME.fullmatch(name) is not None


def find_segments(route_id: str | None = None) -> dict[str, str]:
  """The directories, in no particular order. Old segments with only small files are in the archive, see loggerd/deleter.py."""
  found = {}
  for root in (get_archive_root(), get_log_root()):
    for name in os.listdir(root) if os.path.isdir(root) else ():
      if is_segment_name(name) and (route_id is None or name.rpartition("--")[0] == route_id):
        found[name] = os.path.join(root, name)
  return found


def find_segment(segment_id: str) -> str:
  """Raises FileNotFoundError when there is no such segment."""
  for root in (get_log_root(), get_archive_root()):
    directory = os.path.join(root, segment_id)
    if is_segment_name(segment_id) and os.path.isdir(directory):
      return directory
  raise FileNotFoundError(segment_id)


def get_recording_id() -> str | None:
  """The segment that is being recorded. The lock of loggerd can't tell, since it stays behind when the device loses power."""
  params = Params()
  route_id = params.get("CurrentRoute") if params.get_bool("IsOnroad") else None
  if not route_id:
    return None
  return max(find_segments(route_id), key=get_directory_sort, default=None)


def _read_segment(directory: str, recording: bool) -> Segment:
  stats = os.stat(directory)
  changed = stats.st_ctime_ns  # also when it's saved
  cached = _segment_cache.get(directory)
  if cached is not None and cached[0] == changed and not recording:
    return cached[1]

  root, segment_id = os.path.split(directory)
  with os.scandir(directory) as entries:
    files = {entry.name: entry.stat() for entry in entries}
  # files are empty when the device lost power right after they were made
  sizes = {name: file.st_size for name, file in files.items() if file.st_size > 0}
  route_id, _, num = segment_id.rpartition("--")
  segment = Segment(
    segment_id=segment_id,
    route_id=route_id,
    num=int(num),
    directory=directory,
    files={camera: os.path.join(directory, name) for camera, name in CAMERA_FILES.items() if name in sizes},
    sizes=sizes,
    # the directory also changes when the deleter removes a file from it
    modified=max((file.st_mtime for file in files.values()), default=stats.st_mtime),
    saved=has_preserve_xattr(segment_id, root),
    recording=recording,
  )
  # the clock of the file system is too coarse to notice another change right after this one
  if not recording and abs(time.time_ns() - changed) > 2e9:
    _segment_cache[directory] = (changed, segment)
  return segment


def get_segment(segment_id: str) -> Segment:
  """Raises FileNotFoundError when there is no such segment."""
  return _read_segment(find_segment(segment_id), segment_id == get_recording_id())


def get_segments(route_id: str | None = None) -> list[Segment]:
  """In the order in which they were recorded."""
  directories = find_segments(route_id)
  recording_id = get_recording_id()
  segments = []
  for segment_id in sorted(directories, key=get_directory_sort):
    try:
      segments.append(_read_segment(directories[segment_id], segment_id == recording_id))
    except OSError:  # deleted in the meantime
      pass
  if route_id is None:
    for directory in set(_segment_cache) - set(directories.values()):
      _segment_cache.pop(directory, None)
  return segments


def delete_route(route_id: str) -> None:
  """Also everything that was made from it."""
  segments = find_segments(route_id)
  if not segments:
    return
  os.makedirs(get_trash_root(), exist_ok=True)
  for segment_id, directory in segments.items():
    try:
      os.rename(directory, os.path.join(get_trash_root(), segment_id))  # the deleter does the rest
    except FileNotFoundError:
      pass
  for root in (get_log_root(), get_archive_root()):
    if os.path.isdir(root):
      sync_file(root)  # otherwise it can come back when the device loses power
  for path, _ in list_cache():
    if route_id in path:
      remove_file(path)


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


def _get_lock(command: list[str]) -> threading.Lock:
  if is_encoding(command):
    return _encode_lock
  return _preview_lock if "mjpeg" in command else _copy_lock


def _track(command: list[str], **kwargs) -> subprocess.Popen:
  process = subprocess.Popen(command, **kwargs)
  _ffmpeg_processes.add(process)
  if _shutting_down.is_set():
    process.kill()
  return process


def run_ffmpeg(command: list[str]) -> None:
  process = _track(command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
  try:
    _, stderr = process.communicate()
  finally:
    _ffmpeg_processes.discard(process)
  if process.returncode != 0:
    raise RuntimeError(stderr.decode("utf-8", errors="ignore") or "ffmpeg failed")


def get_video_duration(path: str) -> float | None:
  command = ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path]
  try:
    return float(subprocess.run(command, capture_output=True, check=True, timeout=10).stdout)
  except (OSError, subprocess.SubprocessError, ValueError):
    return None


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
    _ffmpeg_processes.discard(process)


def stop_ffmpeg() -> None:
  for process in list(_ffmpeg_processes):
    process.kill()


def shut_down() -> None:
  _shutting_down.set()
  stop_ffmpeg()


def render_cached(cache_path: str, source_paths: list[str], build_command: Callable[[str], list[str]], keep: bool = False) -> str:
  """build_command gets the output path, and returns a command that ends with it. With keep, the file survives a power loss."""
  if source_paths:
    # a file that is still being recorded grows, and the times of files can be wrong, see auth.py
    stem, extension = os.path.splitext(cache_path)
    cache_path = f"{stem}-{sum(os.path.getsize(path) for path in source_paths)}{extension}"
  # one of each kind at a time: they are heavy, and the browser often asks for the same file twice
  with _get_lock(build_command(cache_path)):
    if not os.path.exists(cache_path):
      prune_cache()
      os.makedirs(os.path.dirname(cache_path), exist_ok=True)
      # an interrupted render must not be served as a finished file
      partial_path = f"{cache_path}.{threading.get_ident()}.part"
      try:
        run_ffmpeg(build_command(partial_path))
        if os.path.getsize(partial_path) < EMPTY_VIDEO_BYTES:  # not an error for ffmpeg
          raise RuntimeError("there is no video in this range")
        if keep:
          replace_file(partial_path, cache_path)
        else:
          os.replace(partial_path, cache_path)
      finally:
        if os.path.exists(partial_path):
          os.unlink(partial_path)
  return cache_path


def list_cache() -> list[tuple[str, os.stat_result]]:
  files = []
  for directory, _, names in os.walk(get_cache_root()):
    for name in names:
      path = os.path.join(directory, name)
      try:
        files.append((path, os.stat(path)))
      except FileNotFoundError:
        pass
  return files


def is_merge(path: str) -> bool:
  """Merging takes too long to do it again, so media.py looks after these."""
  return os.path.relpath(path, get_cache_root()).split(os.sep)[0] in ("merged", "merging")


def clear_cache() -> None:
  """Only when nothing is running yet. The device can have lost power while it was writing these, and they are quick to make."""
  for path, _ in list_cache():
    if path.endswith(".part") or not is_merge(path):
      remove_file(path)


def prune_cache() -> None:
  """Drop the oldest generated files. They share the disk with the recordings, which get deleted when it fills up."""
  with _prune_lock:
    files = sorted(((stats.st_mtime, stats.st_size, path) for path, stats in list_cache() if not is_merge(path)))
    total = sum(size for _, size, _ in files)
    for _, size, path in files:
      if total <= CACHE_MAX_BYTES:
        break
      if not path.endswith(".part"):  # still being written
        remove_file(path)
        total -= size


def build_evidence_pack(route_id: str, trip: dict[str, Any]) -> str:
  import zipfile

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
