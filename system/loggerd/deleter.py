#!/usr/bin/env python3
import os
import shutil
import threading

import xattr

from openpilot.system.hardware.hw import Paths
from openpilot.common.swaglog import cloudlog
from openpilot.system.loggerd.config import get_available_bytes, get_available_percent
from openpilot.system.loggerd.uploader import listdir_by_creation

MIN_BYTES = 5 * 1024 * 1024 * 1024
MIN_PERCENT = 10

DELETE_LAST = ['boot', 'crash']

PRESERVE_ATTR_NAME = 'user.preserve'
PRESERVE_ATTR_VALUE = b'1'
PRESERVE_MAX_PERCENT = 30  # of the disk, so that saved footage never gets in the way of new recordings
PRESERVE_MIN_SEGMENTS = 15
SEGMENT_BYTES = 250 * 1024 * 1024  # one minute of all cameras and logs


def has_preserve_xattr(d: str) -> bool:
  # not cached, since loggerd and fleetmanager set and clear this while we're running
  try:
    value: bytes = xattr.getxattr(os.path.join(Paths.log_root(), d), PRESERVE_ATTR_NAME)
  except OSError:
    return False
  return value == PRESERVE_ATTR_VALUE


def max_preserved_segments() -> int:
  try:
    statvfs = os.statvfs(Paths.log_root())
    disk_bytes = statvfs.f_blocks * statvfs.f_frsize
  except OSError:
    disk_bytes = 0
  return max(PRESERVE_MIN_SEGMENTS, int(disk_bytes * PRESERVE_MAX_PERCENT / 100 / SEGMENT_BYTES))


def get_preserved_segments(dirs_by_creation: list[str]) -> set[str]:
  # skip deleting the most recent preserved segments (and their two prior segments)
  preserved: set[str] = set()
  max_segments = max_preserved_segments()
  for d in filter(has_preserve_xattr, reversed(dirs_by_creation)):
    if len(preserved) >= max_segments:
      break
    date_str, _, seg_str = d.rpartition("--")

    # ignore non-segment directories
    if not date_str:
      continue
    try:
      seg_num = int(seg_str)
    except ValueError:
      continue

    # preserve segment and two prior
    for _seg_num in range(max(0, seg_num - 2), seg_num + 1):
      preserved.add(f"{date_str}--{_seg_num}")

  return preserved


def deleter_thread(exit_event: threading.Event):
  while not exit_event.is_set():
    out_of_bytes = get_available_bytes(default=MIN_BYTES + 1) < MIN_BYTES
    out_of_percent = get_available_percent(default=MIN_PERCENT + 1) < MIN_PERCENT

    if out_of_percent or out_of_bytes:
      dirs = listdir_by_creation(Paths.log_root())
      preserved_dirs = get_preserved_segments(dirs)

      # remove the earliest directory we can
      for delete_dir in sorted(dirs, key=lambda d: (d in DELETE_LAST, d in preserved_dirs)):
        delete_path = os.path.join(Paths.log_root(), delete_dir)

        if any(name.endswith(".lock") for name in os.listdir(delete_path)):
          continue

        try:
          cloudlog.info(f"deleting {delete_path}")
          shutil.rmtree(delete_path)
          break
        except OSError:
          cloudlog.exception(f"issue deleting {delete_path}")
      exit_event.wait(.1)
    else:
      exit_event.wait(30)


def main():
  deleter_thread(threading.Event())


if __name__ == "__main__":
  main()
