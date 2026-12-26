import io
import json
import zipfile
from pathlib import Path

import pytest

from cereal.services import SERVICE_LIST
from openpilot.common.params import Params
from openpilot.system.fleetmanager import helpers as fleet
from openpilot.system.fleetmanager import library, reports
from openpilot.system.fleetmanager.tests.conftest import ROUTE, START, make_video
from openpilot.system.fleetmanager.tests.test_media import probe
from openpilot.system.fleetmanager.tests.test_signals import decompress
from openpilot.tools.lib.logreader import LogReader


@pytest.fixture
def trip(log_root, add_log, monkeypatch):
  """Three segments of 6 seconds. The video starts one second after the first log."""
  monkeypatch.setattr(fleet, "SEGMENT_SEC", 6)
  monkeypatch.setattr(reports, "AFTER_SEC", 2)
  monkeypatch.setattr(fleet, "ERROR_LOGS_PATH", str(log_root.parent / "crashes"))
  for num in range(3):
    segment_id, _ = add_log(num, seconds=6, video_start=1. if num == 0 else 0.)
    (log_root / segment_id / fleet.CAMERA_FILES["qcamera"]).write_bytes(b"video")
  return library.get_trip(ROUTE) | {"start": START, "events": [{"t": 6.5, "type": "hard_brake", "label": "重煞車", "place": None, "saved": True}]}


def make_pack(report: reports.Report, note="", video=None, allowed=lambda: True) -> zipfile.ZipFile:
  return zipfile.ZipFile(io.BytesIO(b"".join(report.pack(note, video, allowed))))


def test_only_the_time_around_the_moment(trip):
  with make_pack(reports.Report(trip, moment=7, before=4), note="突然煞車") as pack:
    messages = list(LogReader.from_bytes(pack.read("rlog.zst")))
    info = json.loads(pack.read("info.json"))
  # the speed is the number of the message, 100 per second
  speeds = [msg.carState.vEgo for msg in messages if msg.which() == "carState"]
  assert speeds == [*range(400, 600), *range(301)]
  assert [msg.which() for msg in messages].count("initData") == 1

  assert info["note"] == "突然煞車" and info["range"] == [-4, 2]
  assert info["moment"] == {"time": "2026-06-21 08:00:07", "logMonoTime": 6_000_000_000}
  assert info["events"] == [{"label": "重煞車", "seconds": -0.5}]
  assert info["openpilot"]["commit"] == "abc123" and info["drivingModel"] == "CD210" and info["settings"] == {"SmoothStops": "1"}


def test_the_start_and_the_end_of_a_trip(trip):
  assert [round(t) for t in (reports.Report(trip, 1, 4).start, reports.Report(trip, 1, 4).end)] == [0, 3]
  report = reports.Report(trip, 18, 4)
  assert (report.start, report.end) == (14, 18)
  with make_pack(report) as pack:
    assert pack.testzip() is None
  assert not reports.Report(trip, 100, 4).logs


def test_nothing_private(trip, tmp_path):
  Params().put("DongleId", "0123456789abcdef")
  (tmp_path / "crashes").mkdir()
  for name in ("2026-06-20--10-00-00.log", "2026-06-21--08-00-01.log", "error.txt"):
    (tmp_path / "crashes" / name).write_text(f"{name}: 0123456789abcdef failed at 1c:2d:3e:4f:5a:6b")
  with make_pack(reports.Report(trip, moment=3, before=4), note="寫信到 someone@example.com") as pack:
    contents = {name: pack.read(name) for name in pack.namelist()}
  contents["rlog.zst"] = decompress(contents["rlog.zst"])
  assert set(contents) == {"rlog.zst", "errors.txt", "info.json"}
  for name, content in contents.items():
    for private in (b"PRIVATE", b"0123456789abcdef", b"192.168.43.7", b"1c:2d:3e:4f:5a:6b", b"someone@example.com"):
      assert private not in content, name
  errors = contents["errors.txt"].decode()
  assert "no answer from ***" in errors and '"daemon": "card"' in errors and "\nTraceback of the error\n" in errors
  assert "==== 2026-06-21--08-00-01.log\n2026-06-21--08-00-01.log: *** failed" in errors and "error.txt" not in errors


def test_services():
  assert reports.SERVICES <= {"initData", *SERVICE_LIST}
  # nothing that says where the car was, and no sounds, pictures and texts
  forbidden = ("gps", "ublox", "qcomGnss", "gnss", "nav", "liveMapData", "audio", "thumbnail", "EncodeData", "logMessage", "androidLog", "uploader")
  assert not [name for name in reports.SERVICES if any(part.lower() in name.lower() for part in forbidden)]


def test_only_the_short_log_is_left(trip, add_log, log_root):
  add_log(1, name="qlog.zst")
  (log_root / f"{ROUTE}--1" / "rlog.zst").unlink()
  with make_pack(reports.Report(trip, moment=7, before=4)) as pack:
    assert json.loads(pack.read("info.json"))["logs"] == ["rlog.zst", "qlog.zst"]
    assert len(list(LogReader.from_bytes(pack.read("rlog.zst")))) > 100


def test_stops_when_driving(trip):
  states = iter([True, False])
  with pytest.raises(RuntimeError):
    make_pack(reports.Report(trip, 7, 4), allowed=lambda: next(states))


def test_video_has_no_sound(trip, log_root):
  for num, color in enumerate(("red", "green", "blue")):
    make_video(log_root / f"{ROUTE}--{num}" / fleet.CAMERA_FILES["qcamera"], color, 6, sound=True)
  report = reports.Report(trip, 7, 4)
  video = report.get_video()
  assert [stream["codec_type"] for stream in probe(video)["streams"]] == ["video"]
  assert 6 <= float(probe(video)["format"]["duration"]) <= 8
  sizes = report.estimate_bytes()
  with make_pack(report, video=video) as pack:
    assert pack.read("video.mp4") == Path(video).read_bytes()
    assert 0.5 < sizes["log"] / pack.getinfo("rlog.zst").file_size < 2


def test_no_video(trip, log_root):
  (log_root / f"{ROUTE}--1" / fleet.CAMERA_FILES["qcamera"]).unlink()
  assert reports.Report(library.get_trip(ROUTE), 7, 4).get_video() is None
