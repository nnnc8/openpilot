"""Smaller logs of a part of a trip, to send to somebody who wants to know what a CAN message means, or whether a driving
model is too much for the device."""
from __future__ import annotations

import json
import os
import zipfile
from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass
from typing import Any

import zstandard as zstd

import cereal.messaging as messaging
from cereal import log
from openpilot.common.params import Params
from openpilot.system.fleetmanager import helpers as fleet
from openpilot.system.fleetmanager.logs import LogEvent, read_events

MAX_SEC = 30 * 60
COMPRESSION_LEVEL = 10  # like loggerd
CHECK_INTERVAL = 1000   # events, a car that is on has about 1500 per second


@dataclass(frozen=True)
class Export:
  log_name: str
  services: set[str]

  def get_log_path(self, segment_id: str) -> str:
    return os.path.join(fleet.find_segment(segment_id), self.log_name)


# only the full log has all of the CAN messages
CAN = Export("rlog.zst", {"initData", "carParams", "deviceState", "can", "sendcan", "carState", "pandaStates", "clocks"})
LOAD = Export("qlog.zst", {"initData", "carParams", "deviceState", "procLog", "managerState", "peripheralState", "drivingModelData",
                           "driverStateV2", "selfdriveState", "onroadEvents", "clocks"})

# These also have serial numbers, settings, networks, or what the driver is doing, so only this is kept.
FIELDS = {
  "initData": ("version", "gitCommit", "gitBranch", "dirty", "deviceType", "wallTimeNanos"),
  "deviceState": ("started", "startedMonoTime", "deviceType", "freeSpacePercent", "memoryUsagePercent", "gpuUsagePercent", "cpuUsagePercent",
                  "powerDrawW", "somPowerDrawW", "cpuTempC", "gpuTempC", "dspTempC", "memoryTempC", "pmicTempC", "intakeTempC", "exhaustTempC",
                  "caseTempC", "maxTempC", "thermalStatus", "fanSpeedPercentDesired", "screenBrightnessPercent"),
  "driverStateV2": ("frameId", "modelExecutionTime", "gpuExecutionTime"),
  "procLog": ("cpuTimes", "mem", "procs"),
}
MODEL_PARAM = "DrivingModelName"


class ZipOutput:
  """A zip file is written to this, and sent from it."""
  def __init__(self) -> None:
    self.data = bytearray()

  def write(self, data: bytes) -> int:
    self.data += data
    return len(data)

  def flush(self) -> None:
    pass

  def take(self) -> bytes:
    data, self.data = bytes(self.data), bytearray()
    return data


def _select_fields(which: str, event: bytes, params: Collection[str]) -> bytes:
  with log.Event.from_bytes(event) as msg:
    old = getattr(msg, which)
    selected = messaging.new_message(which, valid=msg.valid, logMonoTime=msg.logMonoTime)
    new = getattr(selected, which)
    for field in FIELDS[which]:
      setattr(new, field, getattr(old, field))
    if which == "initData":
      kept = [entry for entry in old.params.entries if entry.key in params]
      for entry, param in zip(new.params.init("entries", len(kept)), kept, strict=True):
        entry.key, entry.value = param.key, param.value
    elif which == "procLog":
      for process in new.procs:
        # the first one is the name of the process, the others can be anything
        process.cmdline, process.exe = list(process.cmdline)[:1], ""
    data: bytes = selected.to_bytes()
    return data


class Filter:
  """Takes everything out of the events of a log that says whose car or device it is."""

  def __init__(self, path: str, params: Collection[str] = (MODEL_PARAM,)) -> None:
    self.params = params
    # openpilot asks the car for its number at the start of a trip, and the answer is spread over three CAN messages
    vin = self._read_vin(path) if os.path.dirname(path).endswith("--0") else ""
    self.vin_parts = [vin[3:10].encode(), vin[10:17].encode()] if len(vin) == 17 else []

  @staticmethod
  def _read_vin(path: str) -> str:
    for event in read_events(path):
      if event.which == "carParams":
        with log.Event.from_bytes(event.data) as msg:
          vin: str = msg.carParams.carVin
          return vin
    return ""

  def __call__(self, event: LogEvent) -> bytes:
    if event.which in FIELDS:
      return _select_fields(event.which, event.data, self.params)
    if event.which == "carParams":
      return self._change(event.data, self._remove_identity)
    if event.which == "can" and any(part in event.data for part in self.vin_parts):
      return self._change(event.data, self._remove_vin)
    return event.data

  @staticmethod
  def _change(event: bytes, change: Callable) -> bytes:
    with log.Event.from_bytes(event) as msg:
      copy = msg.as_builder()
      change(copy)
      data: bytes = copy.to_bytes()
      return data

  @staticmethod
  def _remove_identity(msg) -> None:
    msg.carParams.carVin = ""
    msg.carParams.init("carFw", 0)

  def _remove_vin(self, msg) -> None:
    for frame in msg.can:
      if any(part in frame.dat for part in self.vin_parts):
        frame.dat = b""


def pack(segments: list[dict[str, Any]], export: Export, allowed: Callable[[], bool]) -> Iterator[bytes]:
  """A zip file with a log for every segment, which LogReader can read.

  It is sent while it's being made, since the browser doesn't wait for minutes until something arrives."""
  info = {
    "segments": [{"id": segment["id"], "recording": segment["recording"]} for segment in segments],
    "drivingModelNow": Params().get(MODEL_PARAM),  # the log can still have the name of the one before
  }
  output = ZipOutput()
  with zipfile.ZipFile(output, "w") as archive:  # type: ignore[call-overload]
    for segment in segments:
      path = export.get_log_path(segment["id"])
      clean = Filter(path)
      with archive.open(f"{segment['id']}/{export.log_name}", "w") as entry, \
           zstd.ZstdCompressor(level=COMPRESSION_LEVEL).stream_writer(entry, closefd=False) as writer:
        for i, event in enumerate(read_events(path)):
          if event.which in export.services:
            writer.write(clean(event))
          if i % CHECK_INTERVAL == 0:
            if not allowed():
              # this closes the connection, otherwise the browser takes a part of the file for a finished download
              raise RuntimeError("the car started driving")
            yield output.take()
    archive.writestr("info.json", json.dumps(info, indent=2, ensure_ascii=False))
  yield output.take()
