"""Turns recordings into files that a browser can play and people can share."""
from __future__ import annotations

import json
import math
import os
import shutil
import threading
import time
from collections.abc import Callable
from functools import partial
from typing import Any

from openpilot.common.swaglog import cloudlog
from openpilot.system.fleetmanager import helpers as fleet
from openpilot.system.fleetmanager import library

FFMPEG = ["ffmpeg", "-loglevel", "error", "-nostdin", "-y"]
KEYFRAME_SEC = 1.5  # the cameras have one every 30 frames, and a copied clip can only start there
PREVIEW_SEC = 3  # the time between two pictures, app.js has the same numbers
PREVIEW_COLUMNS = 5
MAX_CLIP_SEC = 10 * 60
MAX_MERGE_SEC = 60 * 60
MAX_SHARE_SEC = 5 * 60  # LINE doesn't send a longer one
SHARE_PART_SEC = 10
MERGED_MAX_BYTES = 4 * 1024 * 1024 * 1024
MERGE_CAMERAS = ["fcamera", "ecamera", "dcamera"]

X264 = ["-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p"]
MP4 = ["-movflags", "+faststart", "-f", "mp4"]


def _copy_args(paths: list[str], sound: bool = True) -> list[str]:
  if paths[0].endswith(".hevc"):
    return ["-c", "copy", "-tag:v", "hvc1"]
  # the low quality video can have sound, which mp4 stores in another way
  return ["-c", "copy", *(["-bsf:a", "aac_adtstoasc"] if sound else ["-an"])]


def get_playable(segment_id: str, camera: str, version: str = "") -> str:
  """The original video in a container that browsers can seek in. Needs next to no CPU.

  A segment that is still recording keeps growing. The browser asks for a file in many parts, so
  version makes sure that all of those come from the same copy."""
  segment = fleet.get_segment(segment_id)
  if camera not in segment.files:
    raise FileNotFoundError(camera)
  source = segment.files[camera]
  suffix = f"-{version}" if segment.recording and version else ""
  path = os.path.join(fleet.get_cache_root(), "playable", f"{segment_id}-{camera}{suffix}.mp4")
  return fleet.render_cached(path, [] if suffix else [source],
                             lambda output: [*FFMPEG, *fleet.video_input([source]), *_copy_args([source]), *MP4, output])


def get_compatible(segment_id: str, camera: str) -> str:
  """For devices that can't play HEVC. Encodes."""
  segment = fleet.get_segment(segment_id)
  if camera not in segment.files:
    raise FileNotFoundError(camera)
  source = segment.files[camera]
  path = os.path.join(fleet.get_cache_root(), "compatible", f"{segment_id}-{camera}.mp4")
  return fleet.render_cached(path, [source],
                             lambda output: [*FFMPEG, *fleet.video_input([source]), "-an", "-vf", "scale=960:-2", *X264, "-crf", "28", *MP4, output])


def get_preview(segment_id: str) -> str:
  """All of a segment as small pictures in one file, to look for something without loading the video."""
  segment = fleet.get_segment(segment_id)
  if "qcamera" not in segment.files:
    raise FileNotFoundError("qcamera")
  source = segment.files["qcamera"]
  rows = math.ceil(fleet.SEGMENT_SEC / PREVIEW_SEC / PREVIEW_COLUMNS)
  path = os.path.join(fleet.get_cache_root(), "previews", f"{segment_id}.jpg")
  # there is a keyframe every 0.75 seconds, and skipping the others makes it many times faster
  return fleet.render_cached(path, [source], lambda output: [
    *FFMPEG, "-skip_frame", "nokey", *fleet.video_input([source]), "-an", "-frames:v", "1",
    "-vf", f"fps=1/{PREVIEW_SEC},scale=352:-2,tile={PREVIEW_COLUMNS}x{rows}", "-c:v", "mjpeg", "-q:v", "7", "-f", "mjpeg", output])


def _sources(trip: dict[str, Any], camera: str, start: float, end: float) -> tuple[list[str], float]:
  """The files of a camera for a part of a trip, and when the first one starts."""
  segments = library.segments_between(trip, start, end)
  if not segments or any(camera not in s["cameras"] for s in segments):
    raise FileNotFoundError(camera)
  if any(b["t"] - a["t"] != fleet.SEGMENT_SEC for a, b in zip(segments, segments[1:], strict=False)):
    raise FileNotFoundError("part of this has been deleted")
  return [os.path.join(fleet.find_segment(s["id"]), fleet.CAMERA_FILES[camera]) for s in segments], segments[0]["t"]


def _is_end(trip: dict[str, Any], end: float) -> bool:
  """When the device lost power, some files are a little longer than others. The last second can be the most important one."""
  return bool(end >= trip["duration"])


def get_clip(trip: dict[str, Any], camera: str, start: float, end: float, sound: bool = True) -> tuple[str, str]:
  """Original quality, without encoding. Returns the path and a name for the download."""
  paths, first = _sources(trip, camera, start, end)
  # rather a second too much than the start missing
  seek = max(0., start - first - KEYFRAME_SEC)
  length = [] if _is_end(trip, end) else ["-t", f"{end - first - seek:.3f}"]
  directory = "clips" if sound else "silent"
  path = os.path.join(fleet.get_cache_root(), directory, f"{trip['id']}-{camera}-{round(start * 10)}-{round(end * 10)}.mp4")
  path = fleet.render_cached(path, paths, lambda output: [
    *FFMPEG, *fleet.video_input(paths), "-ss", f"{seek:.3f}", *length, *_copy_args(paths, sound), *MP4, output])
  return path, f"{library.file_stem(trip, start, end)}_{fleet.CAMERA_LABELS[camera]}.mp4"


def build_trip_command(trip: dict[str, Any], camera: str) -> list[str]:
  """The whole trip, for streaming. Too large to make a file of it first."""
  paths, _ = _sources(trip, camera, 0, trip["duration"])
  return [*FFMPEG, *fleet.video_input(paths), *_copy_args(paths), "-movflags", "frag_keyframe+empty_moov+delay_moov", "-f", "mp4", "-"]


def get_merge_cameras(trip: dict[str, Any], start: float, end: float) -> list[str]:
  """The ones that recorded all of it. Raises FileNotFoundError when there's nothing to merge."""
  cameras = []
  for camera in MERGE_CAMERAS:
    try:
      _sources(trip, camera, start, end)
      cameras.append(camera)
    except FileNotFoundError:
      pass
  if len(cameras) < 2:
    raise FileNotFoundError("only one camera was recorded")
  return cameras


def build_merge_command(trip: dict[str, Any], cameras: list[str], start: float, end: float, output: str) -> list[str]:
  """The road camera on top, the others next to each other below it."""
  command = [*FFMPEG]
  filters, layout = [], []
  for n, camera in enumerate(cameras):
    paths, first = _sources(trip, camera, start, end)
    width, height = (1280, 800) if n == 0 else (1280 // (len(cameras) - 1), 400)
    command += fleet.video_input(paths)
    until = "" if _is_end(trip, end) else f":end={end - first:.3f}"
    filters.append(f"[{n}:v]trim=start={start - first:.3f}{until},setpts=PTS-STARTPTS,"
                   + f"scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1[v{n}]")
    layout.append("0_0" if n == 0 else f"{(n - 1) * width}_800")
  inputs = "".join(f"[v{n}]" for n in range(len(layout)))
  filters.append(f"{inputs}xstack=inputs={len(layout)}:layout={'|'.join(layout)}[v]")
  # the parts are joined without encoding again, which goes wrong with b-frames
  return [*command, "-filter_complex", ";".join(filters), "-map", "[v]", "-an", *X264, "-bf", "0", "-crf", "23",
          "-maxrate", "6M", "-bufsize", "12M", *MP4, output]


def get_merge_parts(trip: dict[str, Any], start: float, end: float) -> list[Callable[[str], list[str]]]:
  """The commands that make them. Every one of them gets the path of its output."""
  cameras = get_merge_cameras(trip, start, end)
  times = [(max(start, s["t"]), min(end, s["t"] + fleet.SEGMENT_SEC)) for s in library.segments_between(trip, start, end)]
  # not when it's less than two frames
  return [partial(build_merge_command, trip, cameras, *part) for part in times if part[1] - part[0] >= 0.1]


def build_share_command(trip: dict[str, Any], camera: str, start: float, end: float, part_start: int, last: bool, output: str) -> list[str]:
  # this has an index, so everything before it doesn't have to be decoded
  source, _ = get_clip(trip, camera, start, end, sound=False)
  length = MAX_SHARE_SEC - 0.5 - part_start if last else SHARE_PART_SEC
  return [*FFMPEG, "-ss", str(part_start), "-t", str(length), "-i", source, "-an", "-map_metadata", "-1",
          "-vf", "scale='min(1280,iw)':-2", *X264, "-bf", "0", "-crf", "25", "-maxrate", "3M", "-bufsize", "6M", *MP4, output]


def get_share_parts(trip: dict[str, Any], camera: str, start: float, end: float) -> list[Callable[[str], list[str]]]:
  """A small copy of one camera that plays everywhere, without the sound."""
  # the last one is at least half as long as the others, because the files can be a little shorter than they should be
  count = max(1, round((end - start) / SHARE_PART_SEC))
  return [partial(build_share_command, trip, camera, start, end, n * SHARE_PART_SEC, n == count - 1) for n in range(count)]


class RenderQueue:
  """Merging and making a small copy encode video, so they wait until the car is in park or off.

  That can take longer than the car stays there, and the device can lose power when it's turned off. So they are made in parts, and
  continue with the next one."""
  KEEP = 20

  def __init__(self, may_encode: Callable[[], bool]):
    self.may_encode = may_encode
    self.lock = threading.Lock()
    self.path = fleet.get_index_path("jobs")
    try:
      with open(self.path, encoding="utf-8") as f:
        self.jobs: list[dict[str, Any]] = json.load(f)
    except (FileNotFoundError, ValueError):
      self.jobs = []
    for job in self.jobs:
      if job["status"] == "working":
        job["status"] = "queued"

  def _save(self) -> None:
    fleet.write_json(self.path, self.jobs)

  def output_path(self, job_id: str) -> str:
    return os.path.join(fleet.get_cache_root(), "merged", f"{job_id}.mp4")

  def list(self) -> list[dict[str, Any]]:
    with self.lock:
      return [job for job in self.jobs if job["status"] != "done" or os.path.exists(self.output_path(job["id"]))]

  def add_merge(self, trip: dict[str, Any], start: float, end: float) -> dict[str, Any]:
    get_merge_cameras(trip, start, end)
    whole_trip = start <= 0 and end >= trip["duration"]
    stem = library.file_stem(trip) if whole_trip else library.file_stem(trip, start, end)
    return self._add(f"{trip['id']}-{round(start * 10)}-{round(end * 10)}",
                     {"route": trip["id"], "start": start, "end": end, "name": f"{stem}_多鏡頭.mp4"})

  def add_share(self, trip: dict[str, Any], camera: str, start: float, end: float) -> dict[str, Any]:
    _sources(trip, camera, start, end)
    # without the place in the name, since it's for sharing
    return self._add(f"{trip['id']}-{camera}-{round(start * 10)}-{round(end * 10)}",
                     {"route": trip["id"], "camera": camera, "start": start, "end": end, "name": f"{library.time_stem(trip, start)}_分享.mp4"})

  def _add(self, job_id: str, values: dict[str, Any]) -> dict[str, Any]:
    with self.lock:
      existing = next((job for job in self.jobs if job["id"] == job_id), None)
      if existing is not None:
        if existing["status"] in ("queued", "working") or os.path.exists(self.output_path(job_id)):
          return existing
        self.jobs.remove(existing)
      job = {"id": job_id, "status": "queued", "progress": 0., **values}
      self.jobs = [*self.jobs, job][-self.KEEP:]
      self._save()
      return job

  def forget(self, route_id: str) -> None:
    with self.lock:
      self.jobs = [job for job in self.jobs if job["route"] != route_id]
      self._save()

  def _update(self, job: dict[str, Any], **changes) -> None:
    with self.lock:
      job.update(changes)
      self._save()

  def _next(self) -> dict[str, Any] | None:
    """Somebody is waiting for a small copy, so those go first."""
    with self.lock:
      return min((job for job in self.jobs if job["status"] == "queued"), key=lambda job: "camera" not in job, default=None)

  def _render(self, job: dict[str, Any]) -> bool:
    """Returns whether it's done. Otherwise another one goes first."""
    trip, start, end = library.get_trip(job["route"]), job["start"], job["end"]
    is_share = "camera" in job
    commands = get_share_parts(trip, job["camera"], start, end) if is_share else get_merge_parts(trip, start, end)
    parts = []
    for n, command in enumerate(commands):
      following = None if is_share else self._next()
      if following is not None and "camera" in following:
        return False
      part = os.path.join(self._parts_directory(job), f"{n}.mp4")
      parts.append(fleet.render_cached(part, [], command, keep=True))
      self._update(job, progress=round((n + 1) / len(commands), 3))
    output = self.output_path(job["id"])
    fleet.render_cached(output, [], lambda path: [*FFMPEG, *fleet.video_input(parts), "-c", "copy", *MP4, path], keep=True)
    self._update(job, status="done", bytes=os.path.getsize(output))
    return True

  def _parts_directory(self, job: dict[str, Any]) -> str:
    return os.path.join(fleet.get_cache_root(), "merging", job["id"])

  def _prune(self) -> None:
    """Always keeps the last one, however large."""
    root = os.path.dirname(self.output_path(""))
    newest, *others = sorted((os.path.join(root, name) for name in os.listdir(root)), key=os.path.getmtime, reverse=True)
    total = os.path.getsize(newest)
    for path in others:
      total += os.path.getsize(path)
      if total > MERGED_MAX_BYTES:
        os.unlink(path)

  def run_next(self) -> bool:
    job = self._next()
    if job is None or not self.may_encode():
      return False
    self._update(job, status="working")
    try:
      if not self._render(job):
        self._update(job, status="queued")
        return True
      self._prune()
    except Exception:
      if not self.may_encode():  # the car started driving
        self._update(job, status="queued")
        return True
      cloudlog.exception("fleetmanager: failed to make a video")
      self._update(job, status="failed")
    shutil.rmtree(self._parts_directory(job), ignore_errors=True)
    return True

  def run(self) -> None:
    while True:
      if not self.run_next():
        time.sleep(2)
