import json
import os

import pytest

from openpilot.system.fleetmanager import helpers as fleet
from openpilot.system.fleetmanager import indexer, library
from openpilot.system.fleetmanager.places import find_town
from openpilot.system.fleetmanager.tests.conftest import ROUTE, START, index_all, make_video, write_qlog
from openpilot.system.loggerd.deleter import has_preserve_xattr


def read_index(num=0):
  with open(fleet.get_index_path(f"{ROUTE}--{num}")) as f:
    return json.load(f)


def read_track(num=0):
  with open(fleet.get_track_path(f"{ROUTE}--{num}")) as f:
    return json.load(f)


def north(t):
  return 25 + t / 1e4, 121.5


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
  assert index_all() == 1

  index = read_index()
  assert [(e["type"], e["t"]) for e in index["events"]] == [("hard_brake", 20.), ("takeover", 30.), ("mark", 40.)]
  assert index["startTime"] == pytest.approx(START, abs=0.01)
  assert index["distance"] == pytest.approx(600, abs=5)
  assert index["from"] == ["台北市", "中正區"]
  assert has_preserve_xattr(f"{ROUTE}--0")


def test_times_are_those_of_the_video(add_segment):
  add_segment(0, bookmarks=[1., 20.], video_start=3.)
  index_all()
  index = read_index()
  assert [e["t"] for e in index["events"]] == [0., 17.]
  assert index["startTime"] == pytest.approx(START + 3, abs=0.01)
  assert index["duration"] == pytest.approx(57, abs=0.2)


def test_track(add_segment):
  add_segment(0, gps=north, video_start=0.5)
  index_all()
  track = read_track()
  assert track[:3] == [[0., 25., 121.5], [0.5, 25.0001, 121.5], [1.5, 25.0002, 121.5]]
  assert len(track) == 60


def test_track_without_a_good_position(add_segment):
  # in a tunnel, and between high buildings
  add_segment(0, gps=lambda t: None if 10 <= t < 20 else north(t), accuracy=lambda t: 200. if 30 <= t < 40 else 5.)
  add_segment(1, gps=None)
  index_all()
  assert [t for t, _, _ in read_track()] == [*range(10), *range(20, 30), *range(40, 60)]
  assert read_track(1) == []


def test_track_of_a_stop(add_segment):
  # the position drifts, but the car doesn't move
  add_segment(0, gps=north, speed=lambda t: 0. if 20 < t < 40 else 10.)
  add_segment(1, gps=north, speed=0.)
  index_all()
  track = read_track()
  assert [p for p in track if 20 <= p[0] < 40] == [[20., *north(20)], [39., *north(20)]]
  assert len(track) == 42
  assert read_track(1) == [[0., *north(0)], [59., *north(0)]]


def test_track_for_an_older_index(add_segment):
  add_segment(0, accels=lambda t: -4. if t < 2 else 0.)
  index_all()
  track = read_track()
  os.remove(fleet.get_track_path(f"{ROUTE}--0"))
  os.remove(fleet.get_motion_path(f"{ROUTE}--0"))
  library.set_saved(library.get_trip(ROUTE), 0, 10, False)
  assert index_all() == 1
  assert read_track() == track
  assert os.path.exists(fleet.get_motion_path(f"{ROUTE}--0"))
  # that was up to the user
  assert not has_preserve_xattr(f"{ROUTE}--0")


def test_ordinary_driving_has_no_events(add_segment):
  # braking firmly, and a single spike
  add_segment(0, accels=lambda t: -2.4 if t < 5 else -6. if t == 10 else 0.)
  # taking over for an ordinary stop, and at standstill
  add_segment(1, enabled=lambda t: t < 30, accels=lambda t: -1.5 if t > 30 else 0.)
  add_segment(2, speed=0., enabled=lambda t: t < 30, critical=lambda t: t > 29)
  index_all()
  assert [read_index(num)["events"] for num in range(3)] == [[], [], []]
  assert not has_preserve_xattr(f"{ROUTE}--0")


def test_takeover_that_openpilot_asked_for(add_segment):
  add_segment(0, enabled=lambda t: t < 30, critical=lambda t: 28 <= t < 30)
  index_all()
  assert [(e["type"], e["t"]) for e in read_index()["events"]] == [("takeover", 30.)]


def test_lock_that_was_left_behind(add_segment):
  # the device lost power, so nobody has removed it
  (add_segment(0) / "rlog.lock").touch()
  assert index_all() == 1
  assert not library.get_trip(ROUTE)["segments"][0]["recording"]


def test_only_finished_segments_and_only_once(add_segment):
  add_segment(0, accels=lambda t: -4. if t < 2 else 0.)
  add_segment(1, recording=True)
  assert index_all() == 1
  trip = library.get_trip(ROUTE)
  assert trip["indexed"] and [s["recording"] for s in trip["segments"]] == [False, True]

  # it must not be saved again after the user has changed that
  library.set_saved(trip, 0, 10, False)
  assert index_all() == 0
  assert not has_preserve_xattr(f"{ROUTE}--0")


def test_broken_log(add_segment):
  directory = add_segment(0)
  (directory / "qlog.zst").write_bytes(b"not a log")
  assert index_all() == 1
  assert library.get_trip(ROUTE)["indexed"]
  assert index_all() == 0


@pytest.mark.parametrize("log", ["short", "empty", "missing", "zeros"])
def test_power_loss(add_segment, log):
  # the last seconds of the video are not in the log
  directory = add_segment(0)
  make_video(directory / "qcamera.ts", "red", 8)
  qlog = directory / "qlog.zst"
  write_qlog(qlog, START, seconds=5)
  if log == "empty":
    qlog.write_bytes(b"")
  elif log == "missing":
    qlog.unlink()
  elif log == "zeros":
    qlog.write_bytes(qlog.read_bytes()[:1000] + bytes(5000))
  assert index_all() == 1
  assert read_index()["duration"] == pytest.approx(8, abs=0.1)
  trip = library.get_trip(ROUTE)
  assert trip["duration"] == 8 and trip["indexed"]


def test_damaged_index(add_segment):
  add_segment(0)
  index_all()
  for content in ("", "{\"startTime\": 17820", "\0" * 100):
    library._index_cache.clear()
    with open(fleet.get_index_path(f"{ROUTE}--0"), "w") as f:
      f.write(content)
    assert not library.get_trip(ROUTE)["indexed"]
    assert index_all() == 1
    assert library.get_trip(ROUTE)["indexed"]


def test_newest_first(add_segment, monkeypatch):
  for num in range(9, 12):
    add_segment(num)
  indexed = []
  index_segment = indexer.index_segment
  monkeypatch.setattr(indexer, "index_segment", lambda segment_id: indexed.append(segment_id) or index_segment(segment_id))
  index_all()
  assert indexed == [f"{ROUTE}--{num}" for num in (11, 10, 9)]


def test_indexes_of_deleted_segments_are_removed(add_segment):
  directory = add_segment(0)
  index_all()
  library._add_mark(f"{ROUTE}--0", 3)
  # the server can be writing at the same time
  with open(fleet.get_index_path("marks") + ".part", "w"):
    pass
  for path in directory.iterdir():
    path.unlink()
  directory.rmdir()
  index_all()
  assert sorted(os.listdir(fleet.get_index_root())) == ["marks.json", "marks.json.part"]
