"""Trips, their events, and what has been saved."""
from __future__ import annotations

import datetime as dt
import errno
import json
import os
import threading
import time
from typing import Any

import xattr

from openpilot.common.time_helpers import min_date
from openpilot.system.fleetmanager import helpers as fleet
from openpilot.system.loggerd.deleter import PRESERVE_ATTR_NAME, PRESERVE_ATTR_VALUE

# the device's own clock setting is UTC, and Taiwan has no daylight saving time
TIMEZONE = dt.timezone(dt.timedelta(hours=8))
MIN_SPEED_DISTANCE = 100.  # m
EVENT_LABELS = {"hard_brake": "重煞車", "takeover": "接管", "mark": "手動標記"}

_marks_lock = threading.Lock()
_index_cache: dict[str, dict[str, Any]] = {}
_motion_cache: dict[str, dict[str, Any]] = {}


def _read_json(path: str) -> Any:
  """None when the indexer still has to make it."""
  try:
    with open(path, encoding="utf-8") as f:
      return json.load(f)
  except FileNotFoundError:
    return None
  except ValueError:  # damaged, so the indexer has to do it again
    fleet.remove_file(path)
    return None


def _read_once(path: str, segment_id: str, cache: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
  # these are written once and never change
  if segment_id not in cache:
    content = _read_json(path)
    if content is None:
      return None
    cache[segment_id] = content
  return cache[segment_id]


def _read_index(segment_id: str) -> dict[str, Any] | None:
  return _read_once(fleet.get_index_path(segment_id), segment_id, _index_cache)


def _get_motion(segments: list[fleet.Segment], distance: float) -> dict[str, float | None]:
  """The average speed from the first to the last movement, and without the stops, in km/h, and how much of the distance
  the engine was off, in percent. None when a part of the trip isn't known."""
  unknown: dict[str, float | None] = {"averageSpeed": None, "movingSpeed": None, "engineOff": None}
  files = [_read_once(fleet.get_motion_path(s.segment_id), s.segment_id, _motion_cache) for s in segments if not s.recording]
  # the last log can be empty when the device lost power, and then it isn't part of the distance either
  if files and files[-1] == {"motion": None}:
    files.pop()
  first, last, moving_time = None, 0., 0.
  engine_off = engine_on = 0.
  for n, (segment, file) in enumerate(zip(segments, files, strict=False)):
    motion = (file or {}).get("motion")
    if motion is None or segment.num != segments[0].num + n:
      return unknown
    if motion["first"] is not None:
      offset = n * fleet.SEGMENT_SEC
      first = offset + motion["first"] if first is None else first
      last = offset + motion["last"]
    moving_time += motion["time"]
    engine_off += motion.get("engineOff", 0.)  # not in the files of the version before
    engine_on += motion.get("engineOn", 0.)
  if first is None or last <= first or moving_time <= 0. or distance < MIN_SPEED_DISTANCE:
    return unknown
  engine_known = engine_off + engine_on
  return {
    "averageSpeed": round(3.6 * distance / (last - first), 1),
    "movingSpeed": round(3.6 * distance / moving_time, 1),
    "engineOff": round(100 * engine_off / engine_known) if engine_known >= 0.9 * distance else None,  # as in common/journey.h
  }


def _read_marks() -> list[dict[str, Any]]:
  try:
    with open(fleet.get_index_path("marks"), encoding="utf-8") as f:
      marks: list[dict[str, Any]] = json.load(f)
      return marks
  except (FileNotFoundError, ValueError):
    return []


def _add_mark(segment_id: str, t: float) -> None:
  with _marks_lock:
    segments = fleet.find_segments()
    marks = [m for m in _read_marks() if m["segment"] in segments]
    marks.append({"segment": segment_id, "t": round(t, 1)})
    fleet.write_json(fleet.get_index_path("marks"), marks)


def _place(place: list[str] | None) -> dict[str, str] | None:
  return {"county": place[0], "town": place[1]} if place else None


def _get_start(segments: list[fleet.Segment], indexes: list[dict[str, Any] | None]) -> float | None:
  """None when it isn't known, because the clock of the device is wrong until it has a connection or a GPS position."""
  for segment, index in zip(segments, indexes, strict=True):
    if index and index.get("startTime"):
      start: float = index["startTime"] - (segment.num - segments[0].num) * fleet.SEGMENT_SEC
      return start
  start = segments[0].modified - fleet.SEGMENT_SEC
  return start if start > min_date().timestamp() else None


def _has_video(segment: fleet.Segment) -> bool:
  # this is the last one to be deleted, and it's only missing when the device lost power in the first second of a segment
  return "qcamera" in segment.files


def _build_trip(route_id: str, segments: list[fleet.Segment], marks: list[dict[str, Any]]) -> dict[str, Any]:
  first_num = segments[0].num
  indexes = [_read_index(s.segment_id) for s in segments]
  start = _get_start(segments, indexes)

  events = []
  for segment, index in zip(segments, indexes, strict=True):
    offset = (segment.num - first_num) * fleet.SEGMENT_SEC
    found = [(e["t"], e["type"], e["place"]) for e in (index or {}).get("events", [])]
    found += [(m["t"], "mark", (index or {}).get("from")) for m in marks if m["segment"] == segment.segment_id]
    for t, kind, place in found:
      events.append({"t": round(offset + t, 1), "type": kind, "label": EVENT_LABELS[kind], "place": _place(place), "saved": segment.saved})
  events.sort(key=lambda e: e["t"])

  last_duration = (indexes[-1] or {}).get("duration") or fleet.SEGMENT_SEC
  known = [index for index in indexes if index]
  distance = sum(index.get("distance", 0) for index in known)
  return {
    "id": route_id,
    "start": round(start, 1) if start is not None else None,
    "duration": round((segments[-1].num - first_num) * fleet.SEGMENT_SEC + min(last_duration, fleet.SEGMENT_SEC)),
    "distance": distance,
    **_get_motion(segments, distance),
    "from": _place(next((i["from"] for i in known if i.get("from")), None)),
    "to": _place(next((i["to"] for i in reversed(known) if i.get("to")), None)),
    "indexed": all(index is not None or s.recording for s, index in zip(segments, indexes, strict=True)),
    "bytes": sum(s.bytes for s in segments),
    "events": events,
    "segments": [{
      "id": s.segment_id,
      "t": (s.num - first_num) * fleet.SEGMENT_SEC,
      "cameras": list(s.files),
      "recording": s.recording,
      "saved": s.saved,
    } for s in segments],
  }


def get_trips(segments: list[fleet.Segment]) -> list[dict[str, Any]]:
  """The newest one first."""
  by_route: dict[str, list[fleet.Segment]] = {}
  for segment in segments:
    if _has_video(segment):
      by_route.setdefault(segment.route_id, []).append(segment)
  marks = _read_marks()
  trips = [_build_trip(route_id, route, marks) for route_id, route in by_route.items()]

  # they are in the order in which they were recorded, so one without a time comes after the one before it
  last = 0.
  order = {}
  for trip in trips:
    last = trip["start"] or last
    order[trip["id"]] = last
  trips.sort(key=lambda t: order[t["id"]])
  return trips[::-1]


def get_trip(route_id: str) -> dict[str, Any]:
  """Raises FileNotFoundError when there is no such trip."""
  segments = [s for s in fleet.get_segments(route_id) if _has_video(s)]
  if not segments:
    raise FileNotFoundError(route_id)
  return _build_trip(route_id, segments, _read_marks())


def get_track(trip: dict[str, Any]) -> dict[str, Any]:
  """Where the car was: the time in the trip, latitude and longitude of every point."""
  points: list[list[float]] = []
  complete = True
  for segment in trip["segments"]:
    track = _read_json(fleet.get_track_path(segment["id"]))
    if track is None:
      complete = False
      continue
    for t, lat, lon in track:
      t = round(segment["t"] + t, 1)
      if not points or t > points[-1][0]:  # the logs of two segments can overlap a little
        points.append([t, lat, lon])
  return {"points": points, "complete": complete}


def compress(trip: dict[str, Any]) -> dict[str, Any]:
  """For the web page. Segments next to each other are often the same, and there are thousands of them."""
  runs: list[dict[str, Any]] = []
  for segment in trip["segments"]:
    num = int(segment["id"].rpartition("--")[2])
    run = {key: segment[key] for key in ("cameras", "recording", "saved")}
    if runs and runs[-1].items() >= run.items() and runs[-1]["first"] + runs[-1]["count"] == num:
      runs[-1]["count"] += 1
    else:
      runs.append({"first": num, "count": 1, **run})
  return {**trip, "segments": runs}


def segments_between(trip: dict[str, Any], start: float, end: float) -> list[dict[str, Any]]:
  return [s for s in trip["segments"] if s["t"] < end and s["t"] + fleet.SEGMENT_SEC > start]


def set_saved(trip: dict[str, Any], start: float, end: float, saved: bool) -> None:
  """Saved segments are the last ones to be deleted when the disk is full, see loggerd/deleter.py."""
  segments = segments_between(trip, start, end)
  if not segments:
    raise FileNotFoundError(trip["id"])
  for segment in segments:
    directory = fleet.find_segment(segment["id"])
    if saved:
      xattr.setxattr(directory, PRESERVE_ATTR_NAME, PRESERVE_ATTR_VALUE)
    else:
      try:
        xattr.removexattr(directory, PRESERVE_ATTR_NAME)
      except OSError as e:
        if e.errno != errno.ENODATA:  # it wasn't saved
          raise

  # so that it can be found in the list of saved events
  if saved and not any(segments[0]["t"] <= e["t"] < segments[-1]["t"] + fleet.SEGMENT_SEC for e in trip["events"]):
    _add_mark(segments[0]["id"], max(0., start - segments[0]["t"]))


def mark_now() -> None:
  """Save what is being recorded right now. Raises FileNotFoundError when nothing is."""
  segment_id = fleet.get_recording_id()
  if segment_id is None:
    raise FileNotFoundError("not recording")
  directory = fleet.find_segment(segment_id)
  elapsed = time.time() - os.stat(directory).st_mtime  # noqa: TID251, all of its files are made at the start
  xattr.setxattr(directory, PRESERVE_ATTR_NAME, PRESERVE_ATTR_VALUE)
  _add_mark(segment_id, min(max(0., elapsed), fleet.SEGMENT_SEC))


def time_stem(trip: dict[str, Any], t: float) -> str:
  if trip["start"] is None:
    return f"日期不明_{int(t // 60):02d}分{int(t % 60):02d}秒"
  return dt.datetime.fromtimestamp(trip["start"] + t, TIMEZONE).strftime("%Y-%m-%d_%H%M")


def file_stem(trip: dict[str, Any], start: float | None = None, end: float | None = None) -> str:
  """For example 2026-12-23_0830_重煞車_中山區. The files on the device keep their own names."""
  parts = [time_stem(trip, start or 0)]
  events = [] if start is None or end is None else [e for e in trip["events"] if start <= e["t"] <= end]
  if events:
    # the most important one names the file
    event = min(events, key=lambda e: list(EVENT_LABELS).index(e["type"]))
    parts.append(event["label"])
    place = event["place"]
  else:
    place = trip["from"]
    if start is not None:
      earlier = [e["place"] for e in trip["events"] if e["t"] <= start and e["place"]]
      place = earlier[-1] if earlier else place
  if start is None and trip["from"] and trip["to"]:
    parts.append(f"{trip['from']['town']}到{trip['to']['town']}")
  elif place:
    parts.append(place["town"])
  return "_".join(parts)
