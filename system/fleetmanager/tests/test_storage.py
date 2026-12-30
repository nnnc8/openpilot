from collections import namedtuple

import pytest

from openpilot.system.fleetmanager import helpers as fleet
from openpilot.system.fleetmanager import library, storage
from openpilot.system.fleetmanager.tests.conftest import ROUTE

Stats = namedtuple("Stats", ["f_blocks", "f_bfree", "f_bavail", "f_frsize"])
GB = 10 ** 9


@pytest.fixture
def disk(monkeypatch):
  def set_disk(total, free):
    monkeypatch.setattr(storage.os, "statvfs", lambda _: Stats(total // 4096, free // 4096, free // 4096, 4096))
  return set_disk


def add_files(directory, **sizes):
  for name, size in sizes.items():
    with open(directory / name.replace("_", "."), "wb") as f:
      f.truncate(size)  # needs no space


def test_storage(add_segment, disk):
  sizes = {"fcamera_hevc": 75_000_000, "ecamera_hevc": 75_000_000, "dcamera_hevc": 75_000_000, "rlog_zst": 15_000_000,
           "qcamera_ts": 1_900_000, "qlog_zst": 500_000}
  minute = sum(sizes.values())
  for num in range(5):
    add_files(add_segment(num), **sizes)
  library.set_saved(library.get_trip(ROUTE), 200, 201, True)
  disk(128 * GB, 30 * GB)

  result = storage.get_storage(fleet.get_segments())
  assert result["saved"] == 3 * minute  # with the two before it
  assert result["hoursLeft"] == pytest.approx((30 - 12.8) * GB / minute / 60)
  # the disk also has 98 GB minus five segments of other things on it
  available = (128 - 12.8 - 98) * GB + 5 * minute - 3 * minute
  hours = available / (1 * 75_000_000 + 2 * 75_000_000 + 4 * 75_000_000 + 8 * 15_000_000 + 40 * 2_400_000) / 60
  assert result["hoursKept"] == {camera: pytest.approx(weight * hours) for camera, weight in
                                 {"ecamera": 1, "dcamera": 2, "fcamera": 4, "qcamera": 40}.items()}

  disk(128 * GB, 12 * GB)
  assert storage.get_storage(fleet.get_segments())["hoursLeft"] == 0


def test_without_driver_camera(add_segment):
  add_segment(0)
  assert set(storage.get_storage(fleet.get_segments())["hoursKept"]) == {"qcamera", "fcamera", "ecamera"}


def test_empty_disk(log_root):
  result = storage.get_storage([])
  assert (result["hoursLeft"], result["hoursKept"], result["saved"]) == (None, {}, 0)
  assert result["total"] > result["free"] > 0
