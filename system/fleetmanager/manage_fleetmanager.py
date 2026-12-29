#!/usr/bin/env python3
"""Keeps the web server and the indexer running, and the remote access."""
import ctypes
import importlib.util
import os
import signal
import time
from multiprocessing import Process

from openpilot.common.params import Params
from openpilot.common.realtime import set_core_affinity
from openpilot.common.swaglog import cloudlog
from openpilot.system.fleetmanager.vehicle import DRIVE, OFF, get_vehicle_state
from openpilot.system.manager.process import launcher

RESTART_DELAY = 10.
POLL_INTERVAL = 1.
DRIVING_SYNC_INTERVAL = 5.
REMOTE_ACCESS_DELAY = 30.


def run_child(name: str) -> None:
  os.setpgrp()  # so that ffmpeg can be stopped together with the server
  ctypes.CDLL(None).prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG: never outlive the supervisor
  signal.signal(signal.SIGTERM, signal.SIG_DFL)
  try:
    with open("/proc/self/oom_score_adj", "w") as f:
      f.write("1000")  # the first to go when memory runs out
  except OSError:
    cloudlog.exception("fleetmanager: failed to set the oom score")
  launcher(f"system.fleetmanager.{name}", name)


def kill_group(proc: Process) -> None:
  assert proc.pid is not None
  try:
    os.killpg(proc.pid, signal.SIGKILL)
  except ProcessLookupError:
    pass


class Child:
  def __init__(self, name: str):
    self.name = name
    self.proc: Process | None = None
    self.stopped_at = -RESTART_DELAY

  def update(self, should_run: bool) -> None:
    if self.proc is not None and not self.proc.is_alive():
      cloudlog.event("fleetmanager child exited", child=self.name, exitcode=self.proc.exitcode)
      kill_group(self.proc)
      self.proc = None
      self.stopped_at = time.monotonic()

    if not should_run:
      self.stop()
    elif self.proc is None and time.monotonic() - self.stopped_at >= RESTART_DELAY:
      self.proc = Process(name=self.name, target=run_child, args=(self.name,))
      self.proc.start()

  def stop(self) -> None:
    if self.proc is None:
      return
    self.proc.terminate()
    self.proc.join(5)
    kill_group(self.proc)
    self.proc.join()
    self.proc = None


class Syncer:
  """The device can lose power as soon as the car is turned off, or in an accident, and new data stays in memory for up to
  half a minute. This makes sure that only the last few seconds of a recording can be missing."""
  def __init__(self) -> None:
    self.synced_at = 0.
    self.state = OFF

  def update(self, state: str) -> None:
    interval = DRIVING_SYNC_INTERVAL if state == DRIVE else POLL_INTERVAL
    # once more after the recording has stopped
    if (state != OFF or self.state != OFF) and time.monotonic() - self.synced_at >= interval:
      os.sync()
      self.synced_at = time.monotonic()
    self.state = state


class ParkedTimer:
  """Whether the car has been off or in park for a while. It also looks off for a moment when the device starts together with the car."""
  def __init__(self) -> None:
    self.since: float | None = None

  def update(self, state: str) -> bool:
    if state == DRIVE:
      self.since = None
      return False
    if self.since is None:
      self.since = time.monotonic()
    return time.monotonic() - self.since >= REMOTE_ACCESS_DELAY


class DrivingTimer:
  """Whether the car is on the road. It starts late, because openpilot needs the processor when the car is turned on, and goes on until
  the car is really parked, so that a short stop in park doesn't interrupt it."""
  def __init__(self) -> None:
    self.since: float | None = None
    self.is_driving = False

  def update(self, state: str, is_parked: bool) -> bool:
    if state == DRIVE:
      if self.since is None:
        self.since = time.monotonic()
      self.is_driving = self.is_driving or time.monotonic() - self.since >= REMOTE_ACCESS_DELAY
    else:
      self.since = None
      self.is_driving = self.is_driving and not is_parked
    return self.is_driving


def main() -> None:
  # everything here is optional, so it always gives way to driving
  try:
    set_core_affinity([0, 1, 2, 3])
    os.nice(19)
  except OSError:
    cloudlog.exception("fleetmanager: failed to lower the priority")

  signal.signal(signal.SIGTERM, lambda *_: exit(0))
  params = Params()
  installed = importlib.util.find_spec("flask") is not None
  server, indexer, syncer = Child("fleet_manager"), Child("indexer"), Syncer()
  remote, remote_driving = Child("remote_access"), Child("remote_access_driving")
  parked_timer, driving_timer = ParkedTimer(), DrivingTimer()
  try:
    while True:
      enabled = installed and params.get_bool("fleetmanager")
      server.update(enabled)
      indexer.update(enabled)
      state = get_vehicle_state(params)
      # out of park it can only read, so that nobody can change anything during a drive. The page is the only place to turn it off again
      is_parked = parked_timer.update(state)
      is_driving = driving_timer.update(state, is_parked)
      has_remote = enabled and params.get_bool("RemoteAccess")
      # they use the same login, so one has to end before the other starts
      if not is_driving:
        remote_driving.update(False)
      remote.update(has_remote and is_parked)
      if is_driving:
        remote_driving.update(has_remote and params.get_bool("SshEnabled"))
      if enabled:
        syncer.update(state)
      time.sleep(POLL_INTERVAL)
  finally:
    server.stop()
    indexer.stop()
    remote.stop()
    remote_driving.stop()
    params.remove("FleetManagerPid")


if __name__ == "__main__":
  main()
