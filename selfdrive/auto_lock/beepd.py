#!/usr/bin/env python3
"""
Listens for the warning of the car when the driver leaves with the key: a long tone inside, and three beeps outside. With AutoLockDoors
it tells card when the long tone started, which decides whether to lock the doors, see selfdrive/car/auto_lock.py. With only BeepTest,
it does nothing but log them.

While the car is in park, it writes the pitch, the loudness and the time of every beep to the log. The sound itself isn't kept. The log
also has the doors and the driver monitoring, so collect.py can compare all of them later on.
"""
import time

import numpy as np

import cereal.messaging as messaging
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.auto_lock.long_tone import LongTone
from openpilot.selfdrive.auto_lock.three_beeps import SAMPLE_RATE, ThreeBeeps
from openpilot.system.fleetmanager.vehicle import PARK, get_vehicle_state

MAX_BEEPS = 1000  # in the log, each time the car is parked. Music has a lot of them


class BeepListener:
  def __init__(self) -> None:
    self.beeps: ThreeBeeps | None = None
    self.long_tone = LongTone()
    self.logged = 0

  def update(self, samples: np.ndarray, parked: bool, now: float) -> float | None:
    """Returns when the long tone started, right after it"""
    if not parked:
      self.beeps = None
      return None
    if self.beeps is None:
      self.beeps = ThreeBeeps()
      self.long_tone = LongTone()
      self.logged = 0
      cloudlog.event("beep test: parked")

    heard = self.beeps.update(samples)
    heard_until = self.beeps.position / SAMPLE_RATE
    for start, end, frequency, level in self.beeps.finished:
      if self.logged < MAX_BEEPS:
        self.logged += 1
        cloudlog.event("beep test: beep", start=round(now - heard_until + start, 3), duration=round(end - start, 3),
                       frequency=round(frequency), level=round(level, 5))
    if heard:
      cloudlog.event("beep test: three beeps", time=round(now, 3))

    age = self.long_tone.update(samples)
    if age is None:
      return None
    cloudlog.event("beep test: long tone", start=round(now - age, 3))
    return now - age


def main():
  params = Params()
  listener = BeepListener()
  auto_lock = params.get_bool("AutoLockDoors")
  audio = messaging.sub_sock("rawAudioData", timeout=1000)
  parked, checked_at = False, -1e9
  while True:
    messages = messaging.drain_sock(audio, wait_for_one=True)
    now = time.monotonic()
    if now - checked_at > 0.5:
      parked, checked_at = get_vehicle_state(params) == PARK, now
    for msg in messages:
      if msg.rawAudioData.sampleRate == SAMPLE_RATE:
        started_at = listener.update(np.frombuffer(msg.rawAudioData.data, dtype=np.int16), parked, now)
        if started_at is not None and auto_lock:
          params.put("AutoLockRequest", started_at)


if __name__ == "__main__":
  main()
