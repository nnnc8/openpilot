#!/usr/bin/env python3
"""
Collects what the logs say about getting in and out of a car that is on: the doors, the driver monitoring, the loudness in the car, and
the beeps, from beepd or from the recorded audio if that's on. It only reads the logs, and prints one JSON object per line. It can run on the device, before anything is
copied: nice -n 19 python3 selfdrive/auto_lock/collect.py > parked.jsonl

There is no position, picture, sound or serial number in the output.
"""
import argparse
import json
import re
import sys
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np

from cereal import car, log
from openpilot.selfdrive.auto_lock.long_tone import LongTone
from openpilot.selfdrive.auto_lock.three_beeps import SAMPLE_RATE, ThreeBeeps
from openpilot.system.fleetmanager.logs import read_events
from openpilot.system.hardware.hw import Paths

GearShifter = car.CarState.GearShifter
SEGMENT = re.compile(r"(.+)--(\d+)")
DOORS_ADDR, DOOR_LOCKS_ADDR = 0x620, 0x638
FACE_LIMITS = (0.3, 0.5, 0.7)


def read(path: Path, services: set[str]) -> Iterator[Any]:
  for item in read_events(str(path)):
    if item.which in services:
      with log.Event.from_bytes(item.data) as event:
        yield event


def summarize(path: Path) -> dict[str, Any]:
  """From the small log: whether a door was opened in park, and how often there seems to be nobody in the driver's seat while driving"""
  gears, doors = set(), 0
  parked = False
  speed = 0.
  driving = 0
  no_face = dict.fromkeys(FACE_LIMITS, 0)
  door_open = None
  for event in read(path, {"carState", "driverStateV2"}):
    which = event.which()
    if which == "carState":
      CS = event.carState
      parked = CS.gearShifter == GearShifter.park
      speed = CS.vEgo
      gears.add(str(CS.gearShifter))
      if parked and door_open is not None and CS.doorOpen != door_open:
        doors += 1
      door_open = CS.doorOpen
    elif which == "driverStateV2" and speed > 5.:
      driving += 1
      for limit in FACE_LIMITS:
        no_face[limit] += event.driverStateV2.leftDriverData.faceProb < limit
  return {"doors": doors, "door_open": bool(door_open), "parked": parked, "gears": sorted(gears), "driving": driving, "no_face": no_face}


class Listener:
  """Finds the beeps in the recorded audio, while the car is parked. They can continue in the next segment"""
  def __init__(self) -> None:
    self.beeps: ThreeBeeps | None = None
    self.long_tone = LongTone()
    self.last_time = 0.

  def update(self, samples: np.ndarray, t: float, parked: bool) -> Iterator[dict[str, Any]]:
    if not parked or t - self.last_time > 1.:
      self.beeps = None
    self.last_time = t
    if not parked:
      return
    if self.beeps is None:
      self.beeps = ThreeBeeps()
      self.long_tone = LongTone()
    heard = self.beeps.update(samples)
    heard_until = self.beeps.position / SAMPLE_RATE
    for start, end, frequency, level in self.beeps.finished:
      yield {"event": "beep", "start": round(t - heard_until + start, 2), "duration": round(end - start, 2),
             "frequency": round(frequency), "level": round(level, 5)}
    if heard:
      yield {"event": "three beeps", "time": round(t, 2)}
    if (age := self.long_tone.update(samples)) is not None:
      yield {"event": "long tone", "start": round(t - age, 2)}


def get_details(path: Path, listener: Listener) -> dict[str, Any]:
  """From the full log. All times are seconds since the device started, faces are left and right, loudness is in dB"""
  result: dict[str, Any] = defaultdict(list)
  last: dict[str, Any] = {}

  def changed(name: str, value: Any, t: float) -> None:
    if last.get(name) != value:
      last[name] = value
      result[name].append([round(t, 2), value])

  for event in read(path, {"can", "carState", "driverStateV2", "driverMonitoringState", "soundPressure", "logMessage",
                           "rawAudioData"}):
    which, t = event.which(), event.logMonoTime / 1e9
    result["end"] = round(t, 2)
    if which == "can":
      for msg in event.can:
        if msg.src == 0 and msg.address == DOORS_ADDR and len(msg.dat) == 8:
          changed("doors", msg.dat[5] >> 2 & 0xF, t)  # front left, front right, rear right, rear left
        elif msg.src == 0 and msg.address == DOOR_LOCKS_ADDR and len(msg.dat) == 8:
          changed("locked", not msg.dat[2] & 0x10, t)
    elif which == "carState":
      changed("gear", str(event.carState.gearShifter), t)
      changed("belt", not event.carState.seatbeltUnlatched, t)
    elif which == "driverStateV2":
      state = event.driverStateV2
      if t - last.get("faces", 0.) > 0.19:
        last["faces"] = t
        result["faces"].append([round(t, 1), round(state.leftDriverData.faceProb, 2), round(state.rightDriverData.faceProb, 2)])
    elif which == "driverMonitoringState":
      changed("isRHD", event.driverMonitoringState.isRHD, t)
    elif which == "soundPressure":
      result["loudness"].append([round(t, 2), round(event.soundPressure.soundPressureWeightedDb, 1)])
    elif which == "rawAudioData" and event.rawAudioData.sampleRate == SAMPLE_RATE:
      samples = np.frombuffer(event.rawAudioData.data, dtype=np.int16)
      result["recorded_beeps"] += listener.update(samples, t, last.get("gear") == "park")
    elif which == "logMessage" and "beep test: " in event.logMessage:
      message = json.loads(event.logMessage)["msg"]
      result["beeps"].append({"log_time": round(t, 2), **message})
  return dict(result)


def collect(root: Path) -> Iterator[dict[str, Any]]:
  segments = sorted((match[1], int(match[2]), path) for path in root.iterdir() if (match := SEGMENT.fullmatch(path.name)))
  summaries = {}
  for route, number, path in segments:
    if not (path / "qlog.zst").is_file() or (path / "rlog.lock").exists():
      continue
    try:
      summaries[route, number] = summary = summarize(path / "qlog.zst")
    except Exception as e:  # damaged when the power went off
      print(f"{path.name}: {e}", file=sys.stderr)
      continue
    yield {"route": route, "segment": number, **summary}

  # somebody can stay away for some minutes
  wanted = {(route, number + i) for (route, number), summary in summaries.items() if summary["doors"] or (summary["parked"] and summary["door_open"])
            for i in (-1, 0, 1)}
  listener = Listener()
  for route, number, path in segments:
    if (route, number) not in wanted or not (path / "rlog.zst").is_file() or (path / "rlog.lock").exists():
      continue
    try:
      yield {"route": route, "segment": number, "details": get_details(path / "rlog.zst", listener)}
    except Exception as e:
      print(f"{path.name}: {e}", file=sys.stderr)


if __name__ == "__main__":
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("root", nargs="?", default=Paths.log_root())
  for item in collect(Path(parser.parse_args().root)):
    print(json.dumps(item), flush=True)
