"""Reads the logs of loggerd."""
from __future__ import annotations

import struct
from collections.abc import Iterator

import capnp
import zstandard as zstd

from cereal import log


def read_events(path: str) -> Iterator[tuple[str, bytes]]:
  """The type and the data of every event. One at a time, because a whole log needs a lot of memory.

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
        event = header + body
        try:
          with log.Event.from_bytes(event) as msg:
            which = msg.which()
        except capnp.KjException:  # only another version of openpilot knows this type
          continue
        yield which, event
    except zstd.ZstdError:
      return
