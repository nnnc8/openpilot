"""Everything that was on the CAN bus during a part of a trip, for finding out what a message means.

This needs the full log. The small one, which the indexer reads, has almost no CAN messages."""
from __future__ import annotations

import json
import os
import struct
import zipfile
from collections.abc import Callable, Iterator
from typing import Any

import zstandard as zstd

import cereal.messaging as messaging
from cereal import log
from openpilot.system.fleetmanager import helpers as fleet

MAX_SIGNALS_SEC = 30 * 60
COMPRESSION_LEVEL = 10  # like loggerd
CHECK_INTERVAL = 1000   # events, a car that is on has about 1500 per second

# copied without any change
SERVICES = {"can", "sendcan", "carState", "pandaStates", "clocks"}
# the rest of these is about the device and its owner: serial numbers, settings, networks
FIELDS = {
  "initData": ("version", "gitCommit", "gitBranch", "dirty", "deviceType", "wallTimeNanos"),
  "carParams": ("carFingerprint",),
  "deviceState": ("started", "startedMonoTime"),
}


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


def get_log_path(segment_id: str) -> str:
  return os.path.join(fleet.get_log_root(), segment_id, "rlog.zst")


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


def _select(event: bytes) -> bytes:
  with log.Event.from_bytes(event) as msg:
    which = msg.which()
    if which in SERVICES:
      return event
    if which not in FIELDS:
      return b""
    selected = messaging.new_message(which, valid=msg.valid, logMonoTime=msg.logMonoTime)
    for field in FIELDS[which]:
      setattr(getattr(selected, which), field, getattr(getattr(msg, which), field))
    data: bytes = selected.to_bytes()
    return data


def pack(segments: list[dict[str, Any]], allowed: Callable[[], bool]) -> Iterator[bytes]:
  """A zip file with a log for every segment, which LogReader can read.

  It is sent while it's being made, since the browser doesn't wait for minutes until something arrives."""
  output = _Output()
  with zipfile.ZipFile(output, "w") as archive:  # type: ignore[call-overload]
    for segment in segments:
      with archive.open(f"{segment['id']}/rlog.zst", "w") as entry, \
           zstd.ZstdCompressor(level=COMPRESSION_LEVEL).stream_writer(entry, closefd=False) as writer:
        for i, event in enumerate(_read_events(get_log_path(segment["id"]))):
          writer.write(_select(event))
          if i % CHECK_INTERVAL == 0:
            if not allowed():
              # this closes the connection, otherwise the browser takes a part of the file for a finished download
              raise RuntimeError("the car started driving")
            yield output.take()
    archive.writestr("segments.json", json.dumps([{"id": s["id"], "recording": s["recording"]} for s in segments], indent=2))
  yield output.take()
