#!/usr/bin/env python3
"""Reads the small log of every segment once, so that the web page can show events, times, places and the track right away.

Also while driving, because the device can lose power as soon as the car is turned off."""
import os
import time

import xattr

from cereal import log
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.system.fleetmanager import helpers as fleet
from openpilot.system.fleetmanager.logs import get_first_frame_time, read_events
from openpilot.system.fleetmanager.places import find_town
from openpilot.system.fleetmanager.vehicle import DRIVE, get_vehicle_state
from openpilot.system.loggerd.deleter import PRESERVE_ATTR_NAME, PRESERVE_ATTR_VALUE
from openpilot.system.loggerd.uploader import get_directory_sort

HARD_BRAKE_ACCEL = -2.5     # m/s^2
HARD_BRAKE_MIN_TIME = 0.4   # s
TAKEOVER_MIN_SPEED = 3.     # m/s
TAKEOVER_ACCEL = -2.        # m/s^2, most of the time it's just an ordinary stop
TAKEOVER_TIME = 3.          # s
MAX_POSITION_ERROR = 50.    # m
STOPPED_SPEED = 0.5         # m/s
MOVING_SPEED = 0.1          # m/s, the same as in common/journey.cc
SCAN_INTERVAL = 10.
SETTLE_TIME = 5.
DRIVING_DELAY = 5.          # s between two segments, when there are many of them

SERVICES = {"carState", "selfdriveState", "userBookmark", "gpsLocation", "gpsLocationExternal", "clocks", "roadEncodeIdx"}


def get_video_start(messages) -> int:
  start: int = messages[0].logMonoTime
  first_frame = next((msg.roadEncodeIdx for msg in messages if msg.which() == "roadEncodeIdx"), None)
  return start if first_frame is None else get_first_frame_time(first_frame) or start


def get_track(messages) -> list[tuple[float, float, float]]:
  """The time, latitude and longitude, once per second. In seconds from the first frame of the video."""
  track: list[tuple[float, float, float]] = []
  if not messages:
    return track

  start = get_video_start(messages)
  v_ego = 0.
  for msg in messages:
    which = msg.which()
    if which == "carState":
      v_ego = msg.carState.vEgo
    elif which.startswith("gpsLocation"):
      gps = getattr(msg, which)
      if not gps.hasFix or gps.horizontalAccuracy > MAX_POSITION_ERROR:
        continue
      t = round(max(0., (msg.logMonoTime - start) / 1e9), 1)
      lat, lon = round(gps.latitude, 6), round(gps.longitude, 6)
      if track and v_ego < STOPPED_SPEED:
        _, lat, lon = track[-1]  # it still drifts when the car doesn't move
      # only the start and the end of a stop
      if track and (track[-1][0] == t or len(track) > 1 and track[-1][1:] == track[-2][1:] == (lat, lon)):
        track.pop()
      track.append((t, lat, lon))
  return track


def get_motion(messages) -> dict | None:
  """When the car first and last moved, in seconds from the first frame of the video, for how long, and how far with the engine
  off and on. None without data."""
  start = get_video_start(messages) if messages else 0
  first = last = None
  moving_time, last_car_state = 0., None
  engine_distance = {"off": 0., "running": 0.}
  for msg in messages:
    if msg.which() != "carState":
      continue
    t = max(0., (msg.logMonoTime - start) / 1e9)
    if not msg.carState.standstill and msg.carState.vEgo > MOVING_SPEED:
      first = t if first is None else first
      last = t
      if last_car_state is not None and 0 < t - last_car_state < 1.:
        moving_time += t - last_car_state
        engine = str(msg.carState.engineState)
        if engine in engine_distance:
          engine_distance[engine] += msg.carState.vEgo * (t - last_car_state)
    last_car_state = t
  if last_car_state is None:
    return None
  return {"first": first, "last": last, "time": moving_time, "engineOff": engine_distance["off"], "engineOn": engine_distance["running"]}


def index_messages(messages) -> dict:
  """All times are in seconds from the first frame of the video."""
  if not messages:
    return {}

  start = get_video_start(messages)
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


def read_messages(path: str) -> list:
  data = b"".join(event.data for event in read_events(path) if event.which in SERVICES)
  return sorted(log.Event.read_multiple_bytes(data), key=lambda msg: msg.logMonoTime)


def index_segment(segment_id: str) -> None:
  directory = fleet.find_segment(segment_id)
  qlog = os.path.join(directory, "qlog.zst")
  index, track, motion = {}, [], None
  if os.path.exists(qlog):
    try:
      messages = read_messages(qlog)
      index, track, motion = index_messages(messages), get_track(messages), get_motion(messages)
    except FileNotFoundError:  # moved by the deleter
      raise
    except Exception:
      cloudlog.exception(f"fleetmanager: failed to index {segment_id}")

  fleet.write_json(fleet.get_track_path(segment_id), track)
  fleet.write_json(fleet.get_motion_path(segment_id), {"motion": motion})
  if os.path.exists(fleet.get_index_path(segment_id)):  # made before there were tracks or average speeds
    return

  if index.get("duration", 0.) < fleet.SEGMENT_SEC - 1:
    # when the device lost power, the log misses the last seconds of the video
    index["duration"] = fleet.get_video_duration(os.path.join(directory, "qcamera.ts")) or index.get("duration")

  if any(event["type"] == "hard_brake" for event in index.get("events", [])):
    # only done once per segment, so it stays off when the user turns it off
    xattr.setxattr(directory, PRESERVE_ATTR_NAME, PRESERVE_ATTR_VALUE)
  fleet.write_json(fleet.get_index_path(segment_id), index)


def index_next() -> bool:
  """The newest one first. Returns whether there was one."""
  segments = fleet.find_segments()
  names = os.listdir(fleet.get_index_root())
  indexed = {name.removesuffix(".json") for name in names if name.endswith(".json")}
  tracked = {name.removesuffix(".track") for name in names if name.endswith(".track")}
  moved = {name.removesuffix(".motion") for name in names if name.endswith(".motion")}
  for name in indexed - set(segments) - {"marks", "jobs"}:
    fleet.remove_file(fleet.get_index_path(name))
  for name in tracked - set(segments):
    fleet.remove_file(fleet.get_track_path(name))
  for name in moved - set(segments):
    fleet.remove_file(fleet.get_motion_path(name))

  recording_id = fleet.get_recording_id()
  for segment_id in sorted(set(segments) - (indexed & tracked & moved), key=get_directory_sort, reverse=True):
    try:
      # loggerd writes the last part of a log after it has removed the lock
      if segment_id == recording_id or abs(time.time() - os.stat(segments[segment_id]).st_ctime) < SETTLE_TIME:  # noqa: TID251
        continue
      index_segment(segment_id)
      return True
    except FileNotFoundError:  # moved or deleted in the meantime
      pass
  return False


def main() -> None:
  params = Params()
  while True:
    if not index_next():
      time.sleep(SCAN_INTERVAL)
    elif get_vehicle_state(params) == DRIVE:
      time.sleep(DRIVING_DELAY)


if __name__ == "__main__":
  main()
