"""Reads the logs of loggerd."""
from __future__ import annotations

import struct
from collections.abc import Iterator
from typing import NamedTuple

import capnp
import zstandard as zstd

from cereal import log

FRAME_NS = 50_000_000  # the cameras run at 20 Hz


class LogEvent(NamedTuple):
  which: str
  time: int  # logMonoTime
  data: bytes


def read_events(path: str) -> Iterator[LogEvent]:
  """One at a time, because a whole log needs a lot of memory.

  Ends at the last complete event: the log can still be growing, and it's cut off when the device loses power."""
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
        data = header + body
        try:
          with log.Event.from_bytes(data) as msg:
            event = LogEvent(msg.which(), msg.logMonoTime, data)
        except capnp.KjException:  # only another version of openpilot knows this type
          continue
        yield event
    except zstd.ZstdError:
      return


def get_first_frame_time(frame) -> int | None:
  """When the video of a segment starts, from the roadEncodeIdx of any of its frames.

  At the start of a trip, the cameras are a few seconds later than the log."""
  if frame.timestampEof == 0:
    return None
  start: int = frame.timestampEof - frame.segmentId * FRAME_NS
  return start
