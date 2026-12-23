import os
from openpilot.system.hardware.hw import Paths


CAMERA_FPS = 20
SEGMENT_LENGTH = 60

STATS_DIR_FILE_LIMIT = 10000
STATS_SOCKET = "ipc:///tmp/stats"
STATS_FLUSH_TIME_S = 60

def get_archive_root() -> str:
  """Old segments, with only their small files left. They're not in the log root, because other processes keep going through all of that."""
  return Paths.log_root().rstrip("/") + "_archive"


def get_trash_root() -> str:
  """Segments that are moved here disappear at once, also when the device loses power before the deleter is done with them."""
  return Paths.log_root().rstrip("/") + "_trash"


def get_available_percent(default: float) -> float:
  try:
    statvfs = os.statvfs(Paths.log_root())
    available_percent = 100.0 * statvfs.f_bavail / statvfs.f_blocks
  except OSError:
    available_percent = default

  return available_percent


def get_available_bytes(default: int) -> int:
  try:
    statvfs = os.statvfs(Paths.log_root())
    available_bytes = statvfs.f_bavail * statvfs.f_frsize
  except OSError:
    available_bytes = default

  return available_bytes
