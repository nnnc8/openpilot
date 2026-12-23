#!/usr/bin/env python3
"""Reads the small log of every segment once, so that the web page can list events, times and places right away.

Only runs while the car is off, see manage_fleetmanager.py."""
import json
import os
import time

import xattr

from openpilot.common.swaglog import cloudlog
from openpilot.system.fleetmanager import helpers as fleet
from openpilot.system.fleetmanager.places import find_town
from openpilot.system.loggerd.deleter import PRESERVE_ATTR_NAME, PRESERVE_ATTR_VALUE
from openpilot.system.loggerd.uploader import listdir_by_creation
from openpilot.tools.lib.logreader import LogReader

HARD_BRAKE_ACCEL = -2.5     # m/s^2
HARD_BRAKE_MIN_TIME = 0.4   # s
TAKEOVER_MIN_SPEED = 3.     # m/s
TAKEOVER_ACCEL = -2.        # m/s^2, most of the time it's just an ordinary stop
TAKEOVER_TIME = 3.          # s
FRAME_NS = 50_000_000       # the cameras run at 20 Hz
SCAN_INTERVAL = 30.

SERVICES = {"carState", "selfdriveState", "userBookmark", "gpsLocation", "gpsLocationExternal", "clocks", "roadEncodeIdx"}


def index_messages(messages) -> dict:
  """All times are in seconds from the first frame of the video."""
  messages = [msg for msg in messages if msg.which() in SERVICES]
  if not messages:
    return {}

  # at the start of a trip, the cameras are a few seconds later than the log
  first_frame = next((msg.roadEncodeIdx for msg in messages if msg.which() == "roadEncodeIdx"), None)
  if first_frame is not None and first_frame.timestampEof > 0:
    start = first_frame.timestampEof - first_frame.segmentId * FRAME_NS
  else:
    start = messages[0].logMonoTime

  wall_offset = None  # ns between the log's clock and the real time
  points: list[tuple[float, float, float]] = []
  events: list[dict] = []
  distance = 0.
  v_ego, last_car_state = 0., None
  brake_start = brake_end = None
  was_enabled = False
  last_critical = -TAKEOVER_TIME
  disengaged = None
  t = 0.

  def flush_brake():
    if brake_start is not None and brake_end - brake_start >= HARD_BRAKE_MIN_TIME:
      events.append({"t": brake_start, "type": "hard_brake"})

  for msg in messages:
    which = msg.which()
    t = max(0., (msg.logMonoTime - start) / 1e9)

    if which == "carState":
      cs = msg.carState
      if last_car_state is not None and 0 < t - last_car_state < 1.:
        distance += cs.vEgo * (t - last_car_state)
      v_ego, last_car_state = cs.vEgo, t
      if disengaged is not None and t - disengaged <= TAKEOVER_TIME and cs.aEgo <= TAKEOVER_ACCEL:
        events.append({"t": disengaged, "type": "takeover"})
        disengaged = None
      if cs.aEgo <= HARD_BRAKE_ACCEL and not cs.standstill:
        brake_start = t if brake_start is None else brake_start
        brake_end = t + 0.1  # qlogs have carState at 10 Hz
      else:
        flush_brake()
        brake_start = brake_end = None
    elif which == "selfdriveState":
      enabled = msg.selfdriveState.enabled
      if was_enabled and msg.selfdriveState.alertStatus == "critical":
        last_critical = t
      if was_enabled and not enabled and v_ego >= TAKEOVER_MIN_SPEED:
        if t - last_critical <= TAKEOVER_TIME:  # openpilot asked for it
          events.append({"t": t, "type": "takeover"})
        else:
          disengaged = t
      was_enabled = enabled
    elif which == "userBookmark":
      events.append({"t": t, "type": "mark"})
    elif which == "clocks":
      if wall_offset is None and msg.valid:
        wall_offset = msg.clocks.wallTimeNanos - msg.logMonoTime
    elif which.startswith("gpsLocation"):
      gps = getattr(msg, which)
      if gps.hasFix:
        points.append((t, gps.latitude, gps.longitude))
        if gps.unixTimestampMillis > 0:
          wall_offset = gps.unixTimestampMillis * 1_000_000 - msg.logMonoTime
  flush_brake()

  def place(at: float):
    if not points:
      return None
    _, lat, lon = min(points, key=lambda p: abs(p[0] - at))
    return find_town(lat, lon)

  events.sort(key=lambda e: e["t"])
  return {
    "startTime": (start + wall_offset) / 1e9 if wall_offset is not None else None,
    "duration": round(t, 1),
    "distance": round(distance),
    "from": place(0.),
    "to": place(t),
    "events": [{**e, "t": round(e["t"], 1), "place": place(e["t"])} for e in events],
  }


def index_segment(segment_id: str) -> None:
  directory = os.path.join(fleet.get_log_root(), segment_id)
  qlog = fleet.first_existing(directory, ["qlog.zst", "qlog.bz2", "qlog"])
  try:
    index = index_messages(LogReader(qlog, sort_by_time=True)) if qlog else {}
  except Exception:  # a log can be cut off when the device loses power
    cloudlog.exception(f"fleetmanager: failed to index {segment_id}")
    index = {}

  if any(event["type"] == "hard_brake" for event in index.get("events", [])):
    # only done once per segment, so it stays off when the user turns it off
    xattr.setxattr(directory, PRESERVE_ATTR_NAME, PRESERVE_ATTR_VALUE)

  path = fleet.get_index_path(segment_id)
  with open(path + ".part", "w", encoding="utf-8") as f:
    json.dump(index, f, ensure_ascii=False)
  os.replace(path + ".part", path)


def index_new_segments() -> int:
  segments = [s for s in listdir_by_creation(fleet.get_log_root()) if fleet.is_segment_name(s)]
  indexed = {name.removesuffix(".json") for name in os.listdir(fleet.get_index_root()) if name.endswith(".json")}
  for name in indexed - set(segments) - {"marks", "jobs"}:
    os.unlink(fleet.get_index_path(name))

  count = 0
  for segment_id in reversed(segments):
    if segment_id in indexed:
      continue
    try:
      if not fleet.get_segment(segment_id).recording:
        index_segment(segment_id)
        count += 1
    except FileNotFoundError:  # deleted in the meantime
      pass
  return count


def main() -> None:
  while True:
    index_new_segments()
    time.sleep(SCAN_INTERVAL)


if __name__ == "__main__":
  main()
