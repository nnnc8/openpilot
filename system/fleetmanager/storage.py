"""How full the disk is, and for how long recordings stay on it."""
from __future__ import annotations

import os
import statistics
from typing import Any

from openpilot.system.fleetmanager import helpers as fleet
from openpilot.system.loggerd import deleter
from openpilot.system.loggerd.config import get_archive_root

RECENT_SEGMENTS = 30


def get_storage(segments: list[fleet.Segment]) -> dict[str, Any]:
  disk = os.statvfs(fleet.get_log_root())
  total, free = disk.f_blocks * disk.f_frsize, disk.f_bavail * disk.f_frsize
  reserve = max(deleter.MIN_BYTES, total * deleter.MIN_PERCENT / 100)
  archive_root = get_archive_root()
  archived = {s.segment_id for s in segments if os.path.dirname(s.directory) == archive_root}
  preserved = deleter.get_preserved_segments([s.segment_id for s in segments if s.segment_id not in archived])
  saved = sum(s.bytes for s in segments if s.segment_id in preserved or (s.saved and s.segment_id in archived))
  storage: dict[str, Any] = {"total": total, "free": free, "reserve": reserve, "saved": saved, "hoursLeft": None, "hoursKept": {}}

  # how large a minute of everything is
  recent = [s.sizes for s in segments if not s.recording and "fcamera" in s.files][-RECENT_SEGMENTS:]
  if not recent:
    return storage
  minute = {name: statistics.median(sizes.get(name, 0) for sizes in recent) for name in set().union(*recent)}
  storage["hoursLeft"] = max(0, free - reserve) / sum(minute.values()) / 60

  # what is left for recordings that aren't saved, and how much of that is needed for every minute of the first stage
  other = total - disk.f_bfree * disk.f_frsize - sum(s.bytes for s in segments)
  available = max(0, total - reserve - other - saved)
  stages = [*deleter.STAGES, (deleter.ARCHIVE_STAGE, set(minute).difference(*(names for _, names in deleter.STAGES)))]
  needed = sum(weight * sum(minute.get(name, 0) for name in names) for weight, names in stages)
  for camera, name in fleet.CAMERA_FILES.items():
    if minute.get(name):
      storage["hoursKept"][camera] = next(weight for weight, names in stages if name in names) * available / needed / 60
  return storage
