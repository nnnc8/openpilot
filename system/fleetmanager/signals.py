"""Smaller logs of a part of a trip, to send to somebody who wants to know what a CAN message means, or whether a driving
model is too much for the device."""
from __future__ import annotations

import json
import os
import struct
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

import zstandard as zstd

import cereal.messaging as messaging
from cereal import log
from openpilot.common.params import Params
from openpilot.system.fleetmanager import helpers as fleet

MAX_SEC = 30 * 60
COMPRESSION_LEVEL = 10  # like loggerd
CHECK_INTERVAL = 1000   # events, a car that is on has about 1500 per second


@dataclass(frozen=True)
class Export:
  log_name: str
  services: set[str]

  def get_log_path(self, segment_id: str) -> str:
    return os.path.join(fleet.get_log_root(), segment_id, self.log_name)


# only the full log has all of the CAN messages
CAN = Export("rlog.zst", {"initData", "carParams", "deviceState", "can", "sendcan", "carState", "pandaStates", "clocks"})
LOAD = Export("qlog.zst", {"initData", "carParams", "deviceState", "procLog", "managerState", "peripheralState", "drivingModelData",
                           "driverStateV2", "selfdriveState", "onroadEvents", "clocks"})

# The other messages are copied without any change. These also have serial numbers, settings, networks, or what the driver is doing,
# so only this is kept.
FIELDS = {
  "initData": ("version", "gitCommit", "gitBranch", "dirty", "deviceType", "wallTimeNanos"),
  "carParams": ("carFingerprint",),
  "deviceState": ("started", "startedMonoTime", "deviceType", "freeSpacePercent", "memoryUsagePercent", "gpuUsagePercent", "cpuUsagePercent",
                  "powerDrawW", "somPowerDrawW", "cpuTempC", "gpuTempC", "dspTempC", "memoryTempC", "pmicTempC", "intakeTempC", "exhaustTempC",
                  "caseTempC", "maxTempC", "thermalStatus", "fanSpeedPercentDesired", "screenBrightnessPercent"),
  "driverStateV2": ("frameId", "modelExecutionTime", "gpuExecutionTime"),
  "procLog": ("cpuTimes", "mem", "procs"),
}
PARAMS = {"DrivingModelName"}


class _Output:
  """The zip file is written to this, and sent from it."""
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


def _read_events(path: str) -> Iterator[bytes]:
  """One at a time, because a whole log needs a lot of memory. Ends at the last complete event: the log can still be
  growing, or it was cut off when the device lost power."""
  with open(path, "rb") as f, zstd.ZstdDecompressor().stream_reader(f) as reader:
    try:
      # https://capnproto.org/encoding.html#serialization-over-a-stream
      while len(header := reader.read(8)) == 8:
        count = int.from_bytes(header[:4], "little") + 1
        header += reader.read(count // 2 * 8)
        if len(header) < 4 + 4 * count:
          return
        size = 8 * sum(struct.unpack_from(f"<{count}I", header, 4))
        body = reader.read(size)
        if len(body) < size:
          return
        yield header + body
    except zstd.ZstdError:
      return


def _select(event: bytes, services: set[str]) -> bytes:
  with log.Event.from_bytes(event) as msg:
    which = msg.which()
    if which not in services:
      return b""
    if which not in FIELDS:
      return event

    old = getattr(msg, which)
    selected = messaging.new_message(which, valid=msg.valid, logMonoTime=msg.logMonoTime)
    new = getattr(selected, which)
    for field in FIELDS[which]:
      setattr(new, field, getattr(old, field))
    if which == "initData":
      params = [entry for entry in old.params.entries if entry.key in PARAMS]
      for entry, param in zip(new.params.init("entries", len(params)), params, strict=True):
        entry.key, entry.value = param.key, param.value
    elif which == "procLog":
      for process in new.procs:
        # the first one is the name of the process, the others can be anything
        process.cmdline, process.exe = list(process.cmdline)[:1], ""
    data: bytes = selected.to_bytes()
    return data


def pack(segments: list[dict[str, Any]], export: Export, allowed: Callable[[], bool]) -> Iterator[bytes]:
  """A zip file with a log for every segment, which LogReader can read.

  It is sent while it's being made, since the browser doesn't wait for minutes until something arrives."""
  info = {
    "segments": [{"id": segment["id"], "recording": segment["recording"]} for segment in segments],
    "drivingModelNow": Params().get("DrivingModelName"),  # the log can still have the name of the one before
  }
  output = _Output()
  with zipfile.ZipFile(output, "w") as archive:  # type: ignore[call-overload]
    for segment in segments:
      with archive.open(f"{segment['id']}/{export.log_name}", "w") as entry, \
           zstd.ZstdCompressor(level=COMPRESSION_LEVEL).stream_writer(entry, closefd=False) as writer:
        for i, event in enumerate(_read_events(export.get_log_path(segment["id"]))):
          writer.write(_select(event, export.services))
          if i % CHECK_INTERVAL == 0:
            if not allowed():
              # this closes the connection, otherwise the browser takes a part of the file for a finished download
              raise RuntimeError("the car started driving")
            yield output.take()
    archive.writestr("info.json", json.dumps(info, indent=2, ensure_ascii=False))
  yield output.take()
