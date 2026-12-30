#!/usr/bin/env python3
"""Keeps the disk from filling up, by deleting what is least useful first."""
import os
import shutil
import threading

import xattr

from openpilot.system.hardware.hw import Paths
from openpilot.common.swaglog import cloudlog
from openpilot.system.loggerd.config import get_archive_root, get_available_bytes, get_available_percent, get_trash_root
from openpilot.system.loggerd.uploader import listdir_by_creation

MIN_BYTES = 5 * 1024 * 1024 * 1024
MIN_PERCENT = 10
CHECK_INTERVAL = 5.

DELETE_LAST = ['boot', 'crash']

# An old segment loses its large files one after the other. The numbers are how long they are kept compared to each other,
# so that this works for any size of the disk, and with or without the driver camera.
STAGES: list[tuple[int, set[str]]] = [
  (1, {"ecamera.hevc"}),
  (2, {"dcamera.hevc"}),
  (4, {"fcamera.hevc"}),
  (8, {"rlog", "rlog.bz2", "rlog.zst"}),  # 5% of a segment, and needed to find out why the car did something weeks later
]
ARCHIVE_STAGE = 40  # what is left is only 1% of it: the small copy of the road camera, and the qlog

PRESERVE_ATTR_NAME = 'user.preserve'
PRESERVE_ATTR_VALUE = b'1'
PRESERVE_MAX_PERCENT = 30  # of the disk, so that saved footage never gets in the way of new recordings
PRESERVE_MIN_SEGMENTS = 15
SEGMENT_BYTES = 250 * 1024 * 1024  # one minute of all cameras and logs


def has_preserve_xattr(d: str, root: str | None = None) -> bool:
  # not cached, since loggerd and fleetmanager set and clear this while we're running
  try:
    value: bytes = xattr.getxattr(os.path.join(root or Paths.log_root(), d), PRESERVE_ATTR_NAME)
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


def is_out_of_space() -> bool:
  return get_available_bytes(default=MIN_BYTES + 1) < MIN_BYTES or get_available_percent(default=MIN_PERCENT + 1) < MIN_PERCENT


def is_locked(directory: str) -> bool:
  return any(name.endswith(".lock") for name in os.listdir(directory))


class Deleter:
  def __init__(self) -> None:
    self.files: dict[str, set[str]] = {}  # nothing is added to a finished segment, so this only has to be read once
    self.failed: set[str] = set()

  def list_files(self, segment: str) -> set[str]:
    """Empty when the segment is still being recorded."""
    if segment not in self.files:
      files = set(os.listdir(os.path.join(Paths.log_root(), segment)))
      if not files or any(name.endswith(".lock") for name in files):
        return set()
      self.files[segment] = files
    return self.files[segment]

  def get_overdue(self, dirs: list[str], preserved: set[str]) -> list[tuple[float, str, set[str]]]:
    """The oldest segment of every stage, with how long ago it was recorded compared to how long that stage is kept.
    And the files to delete, or none of them when it's the whole segment."""
    segments = [d for d in dirs if d.rpartition("--")[2].isdigit()]
    overdue = []
    stages = list(STAGES)
    for i, segment in enumerate(segments[:-2]):  # loggerd can still be busy with the last two
      if not stages:
        break
      if segment in preserved or segment in self.failed:
        continue
      try:
        files = self.list_files(segment)
        if files and not any(files & large for _, large in STAGES):
          os.makedirs(get_archive_root(), exist_ok=True)
          os.rename(os.path.join(Paths.log_root(), segment), os.path.join(get_archive_root(), segment))
          continue
      except OSError:
        cloudlog.exception(f"issue archiving {segment}")
        self.failed.add(segment)
        continue
      for stage in list(stages):
        if names := files & stage[1]:
          overdue.append(((len(segments) - i) / stage[0], segment, names))
          stages.remove(stage)

    archive = listdir_by_creation(get_archive_root())
    oldest = next((d for d in archive if d not in self.failed and not has_preserve_xattr(d, get_archive_root())), None)
    if oldest is not None:
      overdue.append(((len(segments) + len(archive)) / ARCHIVE_STAGE, oldest, set()))
    return sorted(overdue, key=lambda entry: entry[0], reverse=True)

  def delete(self, segment: str, names: set[str]) -> None:
    if not names:
      shutil.rmtree(os.path.join(get_archive_root(), segment))
    for name in names:
      os.unlink(os.path.join(Paths.log_root(), segment, name))
      self.files[segment].remove(name)

  def delete_next(self) -> None:
    """Frees some space."""
    dirs = listdir_by_creation(Paths.log_root())
    preserved = get_preserved_segments(dirs)
    for _, segment, names in self.get_overdue(dirs, preserved):
      try:
        cloudlog.info(f"deleting {segment} {sorted(names)}")
        self.delete(segment, names)
        return
      except OSError:
        cloudlog.exception(f"issue deleting {segment}")
        self.failed.add(segment)

    # nothing else is left, so remove the earliest directory we can
    for d in sorted(dirs, key=lambda d: (d in DELETE_LAST, d in preserved)):
      delete_path = os.path.join(Paths.log_root(), d)
      try:
        if is_locked(delete_path):
          continue
        cloudlog.info(f"deleting {delete_path}")
        shutil.rmtree(delete_path)
        return
      except OSError:
        cloudlog.exception(f"issue deleting {delete_path}")


def empty_trash() -> None:
  # the directory itself stays, since fleetmanager can be moving something to it
  for d in listdir_by_creation(get_trash_root()):
    shutil.rmtree(os.path.join(get_trash_root(), d), ignore_errors=True)


def deleter_thread(exit_event: threading.Event):
  deleter = Deleter()
  while not exit_event.is_set():
    empty_trash()
    if is_out_of_space():
      deleter.delete_next()
      exit_event.wait(.1)
    else:
      exit_event.wait(CHECK_INTERVAL)


def main():
  deleter_thread(threading.Event())


if __name__ == "__main__":
  main()
