import pytest

from openpilot.system.fleetmanager import indexer, library
from openpilot.system.fleetmanager.tests.conftest import ROUTE, START
from openpilot.system.loggerd.deleter import has_preserve_xattr


def test_trip(add_segment):
  # the first segments have been deleted already
  add_segment(18, gps=(25.0142, 121.4594))
  add_segment(19, cameras=("qcamera",), accels=lambda t: -4. if 20 <= t < 21 else 0.)
  add_segment(0, route="00000129--aaaaaaaaaa", gps=None)
  indexer.index_new_segments()

  trips = library.get_trips()
  assert len(trips) == 2
  trip = next(t for t in trips if t["id"] == ROUTE)
  assert trip["start"] == pytest.approx(START + 18 * 60, abs=0.1)
  assert trip["duration"] == pytest.approx(120, abs=1)
  assert (trip["from"]["town"], trip["to"]["town"]) == ("板橋區", "中正區")
  assert [(e["t"], e["label"], e["saved"]) for e in trip["events"]] == [(80., "重煞車", True)]
  assert [s["cameras"] for s in trip["segments"]] == [["qcamera", "fcamera", "ecamera"], ["qcamera"]]
  # without a location the rest still works
  assert next(t for t in trips if t["id"] != ROUTE)["from"] is None


def test_file_names(add_segment):
  add_segment(0, accels=lambda t: -4. if 20 <= t < 21 else 0., enabled=lambda t: t < 15, critical=lambda t: t > 14)
  add_segment(1, gps=(25.0142, 121.4594))
  indexer.index_new_segments()
  trip = library.get_trip(ROUTE)
  assert library.file_stem(trip, 10, 40) == "2026-06-21_0800_重煞車_中正區"
  assert library.file_stem(trip, 10, 17) == "2026-06-21_0800_接管_中正區"
  assert library.file_stem(trip, 65, 95) == "2026-06-21_0801_中正區"
  assert library.file_stem(trip) == "2026-06-21_0800_中正區到板橋區"


def test_save_and_unsave(add_segment):
  for num in range(3):
    add_segment(num)
  indexer.index_new_segments()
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
