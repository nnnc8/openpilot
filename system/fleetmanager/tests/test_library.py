import datetime as dt
import os

import pytest

from openpilot.system.fleetmanager import helpers as fleet
from openpilot.system.fleetmanager import library
from openpilot.system.fleetmanager.tests.conftest import ROUTE, START, index_all
from openpilot.system.loggerd.deleter import has_preserve_xattr


def test_trip(add_segment):
  # the first segments have been deleted already
  add_segment(18, gps=(25.0142, 121.4594))
  add_segment(19, cameras=("qcamera",), accels=lambda t: -4. if 20 <= t < 21 else 0.)
  add_segment(0, route="00000129--aaaaaaaaaa", gps=None)
  index_all()

  trips = library.get_trips(fleet.get_segments())
  assert len(trips) == 2
  trip = next(t for t in trips if t["id"] == ROUTE)
  assert trip["start"] == pytest.approx(START + 18 * 60, abs=0.1)
  assert trip["duration"] == pytest.approx(120, abs=1)
  assert (trip["from"]["town"], trip["to"]["town"]) == ("板橋區", "中正區")
  assert [(e["t"], e["label"], e["saved"]) for e in trip["events"]] == [(80., "重煞車", True)]
  assert [s["cameras"] for s in trip["segments"]] == [["qcamera", "fcamera", "ecamera"], ["qcamera"]]
  # without a location the rest still works
  assert next(t for t in trips if t["id"] != ROUTE)["from"] is None


def test_speeds(add_segment):
  def get_speeds():
    trip = library.get_trip(ROUTE)
    return trip["averageSpeed"], trip["movingSpeed"]

  # waiting before it leaves and after it arrives, and one red light of 30 s
  add_segment(3, speed=lambda t: 10. if t >= 30 else 0.)
  add_segment(4, speed=lambda t: 0. if 10 <= t < 40 else 10.)
  assert get_speeds() == (None, None)
  add_segment(5, speed=lambda t: 10. if t < 30 else 0.)
  index_all()
  assert get_speeds() == (pytest.approx(3.6 * 900 / 120, abs=0.3), pytest.approx(36, abs=0.3))

  # the device lost power before anything of the last log was written
  directory = add_segment(6)
  (directory / "qlog.zst").write_bytes(b"")
  assert get_speeds() == (None, None)
  index_all()
  assert get_speeds() == (pytest.approx(27, abs=0.3), pytest.approx(36, abs=0.3))

  # nobody knows what happened in a segment that is missing
  add_segment(8)
  index_all()
  assert get_speeds() == (None, None)


def test_engine_off(add_segment):
  # by distance, so waiting with the engine off doesn't count
  add_segment(0, speed=lambda t: 0. if t < 20 else 5. if t < 40 else 15., engine=lambda t: "off" if t < 40 else "running")
  index_all()
  assert library.get_trip(ROUTE)["engineOff"] == pytest.approx(25, abs=1)
  # recorded before the update
  add_segment(1, speed=10.)
  index_all()
  assert library.get_trip(ROUTE)["engineOff"] is None

  library._motion_cache.clear()
  for num in range(2):
    fleet.write_json(fleet.get_motion_path(f"{ROUTE}--{num}"), {"motion": {"first": 0., "last": 60., "time": 60.}})
  trip = library.get_trip(ROUTE)
  assert trip["averageSpeed"] is not None and trip["engineOff"] is None

  add_segment(0, route="00000129--aaaaaaaaaa", engine=lambda t: "running")
  index_all()
  assert library.get_trip("00000129--aaaaaaaaaa")["engineOff"] == 0


def test_no_speed_without_driving(add_segment):
  add_segment(0, speed=0.)
  add_segment(0, route="00000129--aaaaaaaaaa", speed=lambda t: 5. if t < 3 else 0.)
  index_all()
  assert [(t["averageSpeed"], t["movingSpeed"]) for t in library.get_trips(fleet.get_segments())] == [(None, None)] * 2


def test_file_names(add_segment):
  add_segment(0, accels=lambda t: -4. if 20 <= t < 21 else 0., enabled=lambda t: t < 15, critical=lambda t: t > 14)
  add_segment(1, gps=(25.0142, 121.4594))
  index_all()
  trip = library.get_trip(ROUTE)
  assert library.file_stem(trip, 10, 40) == "2026-06-21_0800_重煞車_中正區"
  assert library.file_stem(trip, 10, 17) == "2026-06-21_0800_接管_中正區"
  assert library.file_stem(trip, 65, 95) == "2026-06-21_0801_中正區"
  assert library.file_stem(trip) == "2026-06-21_0800_中正區到板橋區"


def test_trip_without_a_time(add_segment, monkeypatch):
  # the clock of the device starts in the past, until it has a connection or a GPS position
  wrong = dt.datetime(2025, 7, 1)
  monkeypatch.setattr(library, "min_date", lambda: wrong + dt.timedelta(days=1))
  add_segment(0, route="00000129--aaaaaaaaaa")
  directory = add_segment(0, gps=None, accels=lambda t: -4. if 20 <= t < 21 else 0.)
  for path in directory.iterdir():
    os.utime(path, (wrong.timestamp(),) * 2)
  add_segment(0, route="0000012b--bbbbbbbbbb")

  for indexed in (False, True):
    if indexed:
      index_all()
    trips = library.get_trips(fleet.get_segments())
    # still in the order in which they were recorded
    assert [t["id"][:8] for t in trips] == ["0000012b", "0000012a", "00000129"]
    assert trips[1]["start"] is None and trips[0]["start"] and trips[2]["start"]
  assert library.file_stem(trips[1], 80, 90) == "日期不明_01分20秒"
  assert library.file_stem(trips[1], 10, 40) == "日期不明_00分10秒_重煞車"


def test_track(add_segment):
  for num in range(1, 4):
    # a log can go on until the next one has started
    add_segment(num, gps=lambda t, num=num: (25 + (num * 60 + t) / 1e4, 121.5), seconds=62)
  trip = library.get_trip(ROUTE)
  assert library.get_track(trip) == {"points": [], "complete": False}
  index_all()
  track = library.get_track(trip)
  assert track["complete"]
  assert track["points"] == [[t, 25 + (60 + t) / 1e4, 121.5] for t in range(182)]

  # the device lost power
  with open(fleet.get_track_path(f"{ROUTE}--2"), "w") as f:
    f.write("[[0.0, 25.01")
  track = library.get_track(trip)
  assert not track["complete"] and [t for t, _, _ in track["points"]] == [*range(62), *range(120, 182)]
  assert index_all() == 1
  assert library.get_track(trip)["complete"]


def test_segment_without_video(add_segment):
  # the device lost power right after it started this one
  add_segment(0)
  add_segment(1, cameras=("fcamera",))
  assert len(library.get_trip(ROUTE)["segments"]) == 1


def test_compress(add_segment):
  for num in (3, 4, 5, 7, 8):
    add_segment(num, cameras=("qcamera",) if num < 5 else ("qcamera", "fcamera"))
  segments = library.compress(library.get_trip(ROUTE))["segments"]
  assert [(s["first"], s["count"], s["cameras"]) for s in segments] == [(3, 2, ["qcamera"]), (5, 1, ["qcamera", "fcamera"]), (7, 2, ["qcamera", "fcamera"])]


def test_save_and_unsave(add_segment):
  for num in range(3):
    add_segment(num)
  index_all()
  library.set_saved(library.get_trip(ROUTE), 50, 80, True)

  trip = library.get_trip(ROUTE)
  assert [s["saved"] for s in trip["segments"]] == [True, True, False]
  # it can be found under the saved ones
  assert [(e["t"], e["type"], e["saved"]) for e in trip["events"]] == [(50., "mark", True)]

  library.set_saved(trip, 50, 80, False)
  library.set_saved(trip, 50, 80, False)
  assert not any(s["saved"] for s in library.get_trip(ROUTE)["segments"])


def test_mark_now(add_segment):
  add_segment(0)
  with pytest.raises(FileNotFoundError):
    library.mark_now()
  add_segment(1, recording=True)
  library.mark_now()
  assert has_preserve_xattr(f"{ROUTE}--1") and not has_preserve_xattr(f"{ROUTE}--0")
  event, = library.get_trip(ROUTE)["events"]
  assert event["type"] == "mark" and 60 <= event["t"] <= 62
