import json
import os

import pytest

from openpilot.system.fleetmanager import helpers as fleet
from openpilot.system.fleetmanager import indexer, library
from openpilot.system.fleetmanager.places import find_town
from openpilot.system.fleetmanager.tests.conftest import ROUTE, START
from openpilot.system.loggerd.deleter import has_preserve_xattr


def read_index(num=0):
  with open(fleet.get_index_path(f"{ROUTE}--{num}")) as f:
    return json.load(f)


@pytest.mark.parametrize("lat, lon, town", [
  (25.0339, 121.5645, ("台北市", "信義區")),
  (25.0142, 121.4594, ("新北市", "板橋區")),
  (24.8807, 121.2870, ("桃園市", "大溪區")),
  (22.6314, 120.3019, ("高雄市", "新興區")),
  (35.6812, 139.7671, None),
])
def test_find_town(lat, lon, town):
  assert find_town(lat, lon) == town


def test_index(add_segment):
  add_segment(0, accels=lambda t: -4. if 20 <= t < 21 else -2.2 if 31 <= t < 33 else 0., enabled=lambda t: t < 30, bookmarks=[40.])
  assert indexer.index_new_segments() == 1

  index = read_index()
  assert [(e["type"], e["t"]) for e in index["events"]] == [("hard_brake", 20.), ("takeover", 30.), ("mark", 40.)]
  assert index["startTime"] == pytest.approx(START, abs=0.01)
  assert index["distance"] == pytest.approx(600, abs=5)
  assert index["from"] == ["台北市", "中正區"]
  assert has_preserve_xattr(f"{ROUTE}--0")


def test_times_are_those_of_the_video(add_segment):
  add_segment(0, bookmarks=[1., 20.], video_start=3.)
  indexer.index_new_segments()
  index = read_index()
  assert [e["t"] for e in index["events"]] == [0., 17.]
  assert index["startTime"] == pytest.approx(START + 3, abs=0.01)
  assert index["duration"] == pytest.approx(57, abs=0.2)


def test_ordinary_driving_has_no_events(add_segment):
  # braking firmly, and a single spike
  add_segment(0, accels=lambda t: -2.4 if t < 5 else -6. if t == 10 else 0.)
  # taking over for an ordinary stop, and at standstill
  add_segment(1, enabled=lambda t: t < 30, accels=lambda t: -1.5 if t > 30 else 0.)
  add_segment(2, speed=0., enabled=lambda t: t < 30, critical=lambda t: t > 29)
  indexer.index_new_segments()
  assert [read_index(num)["events"] for num in range(3)] == [[], [], []]
  assert not has_preserve_xattr(f"{ROUTE}--0")


def test_takeover_that_openpilot_asked_for(add_segment):
  add_segment(0, enabled=lambda t: t < 30, critical=lambda t: 28 <= t < 30)
  indexer.index_new_segments()
  assert [(e["type"], e["t"]) for e in read_index()["events"]] == [("takeover", 30.)]


def test_lock_that_was_left_behind(add_segment):
  directory = add_segment(0)
  lock = directory / "rlog.lock"
  lock.touch()
  assert indexer.index_new_segments() == 0
  # the device lost power, so nobody removes it
  old = os.path.getmtime(lock) - 600
  os.utime(lock, (old, old))
  assert indexer.index_new_segments() == 1
  assert not library.get_trip(ROUTE)["segments"][0]["recording"]


def test_only_finished_segments_and_only_once(add_segment):
  add_segment(0, accels=lambda t: -4. if t < 2 else 0.)
  add_segment(1, recording=True)
  assert indexer.index_new_segments() == 1
  trip = library.get_trip(ROUTE)
  assert not trip["indexed"]

  # it must not be saved again after the user has changed that
  library.set_saved(trip, 0, 10, False)
  assert indexer.index_new_segments() == 0
  assert not has_preserve_xattr(f"{ROUTE}--0")


def test_broken_log(add_segment):
  directory = add_segment(0)
  (directory / "qlog.zst").write_bytes(b"not a log")
  assert indexer.index_new_segments() == 1
  assert library.get_trip(ROUTE)["indexed"]
  assert indexer.index_new_segments() == 0


def test_indexes_of_deleted_segments_are_removed(add_segment):
  directory = add_segment(0)
  indexer.index_new_segments()
  library._add_mark(f"{ROUTE}--0", 3)
  # the server can be writing at the same time
  with open(fleet.get_index_path("marks") + ".part", "w"):
    pass
  for path in directory.iterdir():
    path.unlink()
  directory.rmdir()
  indexer.index_new_segments()
  assert sorted(os.listdir(fleet.get_index_root())) == ["marks.json", "marks.json.part"]
