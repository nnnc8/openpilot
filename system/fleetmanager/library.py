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

from openpilot.system.fleetmanager import helpers as fleet
from openpilot.system.loggerd.deleter import PRESERVE_ATTR_NAME, PRESERVE_ATTR_VALUE, has_preserve_xattr

# the device's own clock setting is UTC, and Taiwan has no daylight saving time
TIMEZONE = dt.timezone(dt.timedelta(hours=8))
EVENT_LABELS = {"hard_brake": "重煞車", "takeover": "接管", "mark": "手動標記"}

_marks_lock = threading.Lock()
_index_cache: dict[str, dict[str, Any]] = {}


def _read_index(segment_id: str) -> dict[str, Any] | None:
  # an index is written once and never changes
  if segment_id not in _index_cache:
    try:
      with open(fleet.get_index_path(segment_id), encoding="utf-8") as f:
        _index_cache[segment_id] = json.load(f)
    except (OSError, json.JSONDecodeError):
      return None
  return _index_cache[segment_id]


def _read_marks() -> list[dict[str, Any]]:
  try:
    with open(fleet.get_index_path("marks"), encoding="utf-8") as f:
      marks: list[dict[str, Any]] = json.load(f)
      return marks
  except (OSError, json.JSONDecodeError):
    return []


def _add_mark(segment_id: str, t: float) -> None:
  with _marks_lock:
    marks = [m for m in _read_marks() if os.path.isdir(os.path.join(fleet.get_log_root(), m["segment"]))]
    marks.append({"segment": segment_id, "t": round(t, 1)})
    path = fleet.get_index_path("marks")
    with open(path + ".part", "w", encoding="utf-8") as f:
      json.dump(marks, f)
    os.replace(path + ".part", path)


def _place(place: list[str] | None) -> dict[str, str] | None:
  return {"county": place[0], "town": place[1]} if place else None


def _build_trip(route_id: str, segments: list[fleet.Segment], marks: list[dict[str, Any]]) -> dict[str, Any]:
  segments = sorted(segments, key=lambda s: s.num)
  first_num = segments[0].num
  indexes = [_read_index(s.segment_id) for s in segments]

  start = next((index["startTime"] - (s.num - first_num) * fleet.SEGMENT_SEC
                for s, index in zip(segments, indexes, strict=True) if index and index.get("startTime")), None)
  if start is None:
    # the folder last changes when the segment is finished
    start = os.path.getmtime(segments[0].directory) - (0 if segments[0].recording else fleet.SEGMENT_SEC)

  events = []
  for segment, index in zip(segments, indexes, strict=True):
    offset = (segment.num - first_num) * fleet.SEGMENT_SEC
    saved = has_preserve_xattr(segment.segment_id)
    found = [(e["t"], e["type"], e["place"]) for e in (index or {}).get("events", [])]
    found += [(m["t"], "mark", (index or {}).get("from")) for m in marks if m["segment"] == segment.segment_id]
    for t, kind, place in found:
      events.append({"t": round(offset + t, 1), "type": kind, "label": EVENT_LABELS[kind], "place": _place(place), "saved": saved})
  events.sort(key=lambda e: e["t"])

  last_duration = (indexes[-1] or {}).get("duration") or fleet.SEGMENT_SEC
  known = [index for index in indexes if index]
  return {
    "id": route_id,
    "start": round(start, 1),
    "duration": round((segments[-1].num - first_num) * fleet.SEGMENT_SEC + min(last_duration, fleet.SEGMENT_SEC)),
    "distance": sum(index.get("distance", 0) for index in known),
    "from": _place(next((i["from"] for i in known if i.get("from")), None)),
    "to": _place(next((i["to"] for i in reversed(known) if i.get("to")), None)),
    "indexed": None not in indexes,
    "events": events,
    "segments": [{
      "id": s.segment_id,
      "t": (s.num - first_num) * fleet.SEGMENT_SEC,
      "cameras": list(s.files),
      "recording": s.recording,
      "saved": has_preserve_xattr(s.segment_id),
    } for s in segments],
  }


def get_trips() -> list[dict[str, Any]]:
  by_route: dict[str, list[fleet.Segment]] = {}
  for segment in fleet.get_segments():
    if segment.files:
      by_route.setdefault(segment.route_id, []).append(segment)
  marks = _read_marks()
  trips = [_build_trip(route_id, segments, marks) for route_id, segments in by_route.items()]
  return sorted(trips, key=lambda t: t["start"], reverse=True)


def get_trip(route_id: str) -> dict[str, Any]:
  """Raises FileNotFoundError when there is no such trip."""
  segments = [s for s in fleet.get_segments(route_id) if s.files]
  if not segments:
    raise FileNotFoundError(route_id)
  return _build_trip(route_id, segments, _read_marks())


def segments_between(trip: dict[str, Any], start: float, end: float) -> list[dict[str, Any]]:
  return [s for s in trip["segments"] if s["t"] < end and s["t"] + fleet.SEGMENT_SEC > start]


def set_saved(trip: dict[str, Any], start: float, end: float, saved: bool) -> None:
  """Saved segments are the last ones to be deleted when the disk is full, see loggerd/deleter.py."""
  segments = segments_between(trip, start, end)
  if not segments:
    raise FileNotFoundError(trip["id"])
  for segment in segments:
    directory = os.path.join(fleet.get_log_root(), segment["id"])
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
  segment = next(reversed(fleet.get_segments()), None)
  if segment is None or segment.lock_time is None:
    raise FileNotFoundError("not recording")
  xattr.setxattr(segment.directory, PRESERVE_ATTR_NAME, PRESERVE_ATTR_VALUE)
  elapsed = time.time() - segment.lock_time  # noqa: TID251, compared with file times
  _add_mark(segment.segment_id, min(max(0., elapsed), fleet.SEGMENT_SEC))


def time_stem(trip: dict[str, Any], t: float) -> str:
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
