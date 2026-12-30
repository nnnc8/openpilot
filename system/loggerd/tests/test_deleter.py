import os
import time
import threading
from collections import namedtuple
from pathlib import Path
from collections.abc import Sequence

import pytest

import openpilot.system.loggerd.deleter as deleter
from openpilot.common.timeout import Timeout, TimeoutException
from openpilot.system.loggerd.tests.loggerd_tests_common import UploaderTestCase
from openpilot.system.loggerd.xattr_cache import setxattr

Stats = namedtuple("Stats", ['f_bavail', 'f_blocks', 'f_frsize'])


class TestDeleter(UploaderTestCase):
  def fake_statvfs(self, d):
    return self.fake_stats

  def setup_method(self):
    self.f_type = "fcamera.hevc"
    super().setup_method()
    self.fake_stats = Stats(f_bavail=0, f_blocks=10, f_frsize=4096)

  @pytest.fixture(autouse=True)
  def use_fake_statvfs(self, monkeypatch):
    # has to be restored, other tests in the same process need the free space
    monkeypatch.setattr(deleter.os, "statvfs", self.fake_statvfs)

  def start_thread(self):
    self.end_event = threading.Event()
    self.del_thread = threading.Thread(target=deleter.deleter_thread, args=[self.end_event])
    self.del_thread.daemon = True
    self.del_thread.start()

  def join_thread(self):
    self.end_event.set()
    self.del_thread.join()

  def test_delete(self):
    f_path = self.make_file_with_data(self.seg_dir, self.f_type, 1)

    self.start_thread()

    try:
      with Timeout(2, "Timeout waiting for file to be deleted"):
        while f_path.exists():
          time.sleep(0.01)
    finally:
      self.join_thread()

  def assertDeleteOrder(self, f_paths: Sequence[Path], timeout: int = 5) -> None:
    deleted_order = []

    self.start_thread()
    try:
      with Timeout(timeout, "Timeout waiting for files to be deleted"):
        while True:
          for f in f_paths:
            if not f.exists() and f not in deleted_order:
              deleted_order.append(f)
          if len(deleted_order) == len(f_paths):
            break
          time.sleep(0.01)
    except TimeoutException:
      print("Not deleted:", [f for f in f_paths if f not in deleted_order])
      raise
    finally:
      self.join_thread()

    assert deleted_order == f_paths, "Files not deleted in expected order"

  def test_delete_order(self):
    self.assertDeleteOrder([
      self.make_file_with_data(self.seg_format.format(0), self.f_type),
      self.make_file_with_data(self.seg_format.format(1), self.f_type),
      self.make_file_with_data(self.seg_format2.format(0), self.f_type),
    ])

  def test_delete_many_preserved(self, mocker):
    mocker.patch.object(deleter, "PRESERVE_MIN_SEGMENTS", 5)
    self.assertDeleteOrder([
      self.make_file_with_data(self.seg_format.format(0), self.f_type),
      self.make_file_with_data(self.seg_format.format(1), self.f_type, preserve_xattr=deleter.PRESERVE_ATTR_VALUE),
      self.make_file_with_data(self.seg_format.format(2), self.f_type),
    ] + [
      self.make_file_with_data(self.seg_format2.format(i), self.f_type, preserve_xattr=deleter.PRESERVE_ATTR_VALUE)
      for i in range(5)
    ])

  def test_preserved_after_first_check(self):
    # segments get marked by other processes after the deleter has already looked at them
    self.make_file_with_data(self.seg_format.format(4), self.f_type)
    segment = self.seg_format.format(4)
    assert deleter.get_preserved_segments([segment]) == set()
    deleter.xattr.setxattr(str(Path(deleter.Paths.log_root()) / segment), deleter.PRESERVE_ATTR_NAME, deleter.PRESERVE_ATTR_VALUE)
    assert deleter.get_preserved_segments([segment]) == {self.seg_format.format(i) for i in (2, 3, 4)}

  def test_preserved_limit_follows_disk_size(self):
    self.fake_stats = Stats(f_bavail=0, f_blocks=10, f_frsize=4096)
    assert deleter.max_preserved_segments() == deleter.PRESERVE_MIN_SEGMENTS
    self.fake_stats = Stats(f_bavail=0, f_blocks=10**12 // 4096, f_frsize=4096)
    assert 1000 < deleter.max_preserved_segments() < 1200

  def test_delete_last(self):
    self.assertDeleteOrder([
      self.make_file_with_data(self.seg_format.format(1), self.f_type),
      self.make_file_with_data(self.seg_format2.format(0), self.f_type),
      self.make_file_with_data(self.seg_format.format(0), self.f_type, preserve_xattr=deleter.PRESERVE_ATTR_VALUE),
      self.make_file_with_data("boot", self.seg_format[:-4]),
      self.make_file_with_data("crash", self.seg_format2[:-4]),
    ])

  def test_no_delete_when_available_space(self):
    f_path = self.make_file_with_data(self.seg_dir, self.f_type)

    block_size = 4096
    available = (10 * 1024 * 1024 * 1024) / block_size  # 10GB free
    self.fake_stats = Stats(f_bavail=available, f_blocks=10, f_frsize=block_size)

    self.start_thread()
    start_time = time.monotonic()
    while f_path.exists() and time.monotonic() - start_time < 2:
      time.sleep(0.01)
    self.join_thread()

    assert f_path.exists(), "File deleted with available space"

  def test_no_delete_with_lock_file(self):
    f_path = self.make_file_with_data(self.seg_dir, self.f_type, lock=True)

    self.start_thread()
    start_time = time.monotonic()
    while f_path.exists() and time.monotonic() - start_time < 2:
      time.sleep(0.01)
    self.join_thread()

    assert f_path.exists(), "File deleted when locked"


FILES = {"ecamera.hevc": 75, "dcamera.hevc": 75, "fcamera.hevc": 75, "rlog.zst": 15, "qcamera.ts": 2, "qlog.zst": 1}
ALL, SMALL = set(FILES), {"qcamera.ts", "qlog.zst"}
SEGMENT = "0000000{}--0ac3964c96--{}"


class TestStages:
  """A disk with only recordings on it, where every byte counts for a megabyte."""
  @pytest.fixture(autouse=True)
  def disk(self, monkeypatch):
    self.capacity, self.used = 10_000, 0
    self.root, self.archive = Path(deleter.Paths.log_root()), Path(deleter.get_archive_root())
    self.deleter = deleter.Deleter()
    unlink = os.unlink

    def count_unlink(path, *, dir_fd=None):
      self.used -= os.stat(path, dir_fd=dir_fd).st_size
      unlink(path, dir_fd=dir_fd)
    monkeypatch.setattr(os, "unlink", count_unlink)
    monkeypatch.setattr(os, "statvfs", lambda _: Stats(self.capacity - self.used, self.capacity, 1))
    monkeypatch.setattr(deleter, "MIN_BYTES", 0)

  def record(self, num, route=1, files=ALL):
    segment = self.root / SEGMENT.format(route, num)
    segment.mkdir()
    for name in files:
      (segment / name).write_bytes(b"0" * FILES.get(name, 0))
      self.used += FILES.get(name, 0)
    return segment

  def make_room(self):
    while deleter.is_out_of_space():
      used = self.used
      self.deleter.delete_next()
      assert self.used < used

  def kept(self, name):
    return len([*self.root.glob(f"*/{name}"), *self.archive.glob(f"*/{name}")])

  def test_old_segments_lose_the_least_useful_files_first(self):
    segment = self.record(0)
    for num in range(1, 41):
      self.record(num)
    order = []
    before = ALL
    for _ in range(400):
      self.deleter.delete_next()
      directory = segment if segment.exists() else self.archive / segment.name
      files = {path.name for path in directory.glob("*")}
      if files != before:
        order.append(before - files)
        before = files
      if not files:
        break
    assert order == [{"ecamera.hevc"}, {"dcamera.hevc"}, {"fcamera.hevc"}, {"rlog.zst"}, SMALL]

  def test_how_long_everything_is_kept(self, monkeypatch):
    monkeypatch.setattr(deleter, "ARCHIVE_STAGE", 10)
    for num in range(400):
      self.record(num)
      self.make_room()
    kept = {name: self.kept(name) for name in FILES}
    assert kept["ecamera.hevc"] > 10
    assert kept["dcamera.hevc"] / kept["ecamera.hevc"] == pytest.approx(2, abs=0.3)
    assert kept["fcamera.hevc"] / kept["ecamera.hevc"] == pytest.approx(4, abs=0.6)
    assert kept["rlog.zst"] / kept["ecamera.hevc"] == pytest.approx(8, abs=1.2)
    assert kept["qcamera.ts"] / kept["ecamera.hevc"] == pytest.approx(10, abs=1.5)
    # the ones that are left are the newest
    assert all((self.root / SEGMENT.format(1, num) / "fcamera.hevc").exists() for num in range(400 - kept["fcamera.hevc"], 400))
    # other processes don't have to go through all the small ones
    assert len(list(self.root.iterdir())) <= kept["rlog.zst"] + 1

  def test_saved_segments_stay_complete(self):
    for num in range(1, 200):
      segment = self.record(num)
      if num == 10:
        setxattr(str(segment), deleter.PRESERVE_ATTR_NAME, deleter.PRESERVE_ATTR_VALUE)
      self.make_room()
    for num in (8, 9, 10):
      assert {path.name for path in (self.root / SEGMENT.format(1, num)).iterdir()} == ALL
    assert not (self.root / SEGMENT.format(1, 7)).exists() and not (self.root / SEGMENT.format(1, 11)).exists()

  def test_saved_after_the_large_files_are_gone(self):
    for num in range(2):
      segment = self.archive / SEGMENT.format(1, num)
      segment.mkdir(parents=True)
      (segment / "qcamera.ts").write_bytes(b"0")
    deleter.xattr.setxattr(str(self.archive / SEGMENT.format(1, 0)), deleter.PRESERVE_ATTR_NAME, deleter.PRESERVE_ATTR_VALUE)
    self.deleter.delete_next()
    assert [segment.name for segment in self.archive.iterdir()] == [SEGMENT.format(1, 0)]

  def test_leaves_loggerd_alone(self):
    # loggerd makes the directory first, then the lock, then the files, and the uploader can remove the lock at any time
    self.record(0, files={"rlog.lock", *ALL})
    self.record(1, files=set())
    for num in range(2, 5):
      self.record(num)
    self.record(5, files={"qlog.zst"})
    before = {path for num in (0, 1, 4, 5) for path in (self.root / SEGMENT.format(1, num)).glob("*")}
    for _ in range(9):  # four stages of two segments, and what is left of the first one
      self.deleter.delete_next()
    assert sorted(segment.name[-1] for segment in self.root.iterdir()) == ["0", "1", "4", "5"]
    assert set(self.root.glob("*/*")) == before
    # the lock is removed when it's finished
    (self.root / SEGMENT.format(1, 0) / "rlog.lock").unlink()
    self.deleter.delete_next()
    assert not (self.root / SEGMENT.format(1, 0) / "ecamera.hevc").exists()

  def test_continues_after_losing_power(self):
    # the last large file was gone, but it was still in the log root
    self.record(0, files=SMALL)
    for num in range(1, 5):
      self.record(num)
    self.deleter.delete_next()
    assert {path.name for path in (self.archive / SEGMENT.format(1, 0)).iterdir()} == SMALL
    assert not (self.root / SEGMENT.format(1, 0)).exists()

  def test_segment_that_can_not_be_deleted(self, monkeypatch):
    for num in range(5):
      self.record(num)
    unlink = deleter.os.unlink

    def fail(path, *args, **kwargs):
      if SEGMENT.format(1, 0) in str(path):
        raise OSError("Structure needs cleaning")
      unlink(path, *args, **kwargs)
    monkeypatch.setattr(deleter.os, "unlink", fail)
    self.deleter.delete_next()
    self.deleter.delete_next()
    assert not (self.root / SEGMENT.format(1, 1) / "ecamera.hevc").exists()

  def test_trash(self):
    deleted = Path(deleter.get_trash_root()) / SEGMENT.format(1, 0)
    deleted.parent.mkdir()
    self.record(0).rename(deleted)
    deleter.empty_trash()
    assert not deleted.exists() and deleted.parent.exists()
