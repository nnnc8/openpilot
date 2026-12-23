import io
import json
import zipfile

import pytest
import zstandard as zstd

from cereal import log
from openpilot.common.params import Params
from openpilot.system.fleetmanager import signals
from openpilot.system.fleetmanager.logs import read_events
from openpilot.system.fleetmanager.tests.conftest import VIN
from openpilot.tools.lib.logreader import LogReader


def make_pack(*segment_ids: str, export=signals.CAN, allowed=lambda: True) -> zipfile.ZipFile:
  segments = [{"id": segment_id, "recording": False} for segment_id in segment_ids]
  return zipfile.ZipFile(io.BytesIO(b"".join(signals.pack(segments, export, allowed))))


def decompress(data: bytes) -> bytes:
  content: bytes = zstd.ZstdDecompressor().stream_reader(data).read()
  return content


def which(event: bytes) -> str:
  with log.Event.from_bytes(event) as msg:
    name: str = msg.which()
    return name


def test_can_messages_are_complete(add_log):
  segment_id, events = add_log(0)
  with make_pack(segment_id) as pack:
    data = decompress(pack.read(f"{segment_id}/rlog.zst"))
  copied = signals.CAN.services - signals.FIELDS.keys() - {"carParams"}
  expected = [event for event in events if which(event) in copied and b"PRIVATE" not in event]
  assert {which(event) for event in expected} == copied
  # not a bit has changed, and they are still in the same order
  position = 0
  for event in expected:
    position = data.index(event, position) + len(event)


@pytest.mark.parametrize("export", [signals.CAN, signals.LOAD])
def test_nothing_private(add_log, export):
  segment_id, events = add_log(0, name=export.log_name)
  assert b"PRIVATE" in b"".join(events)
  with make_pack(segment_id, export=export) as pack:
    data = pack.read(f"{segment_id}/{export.log_name}")
  assert b"PRIVATE" not in decompress(data)
  messages = list(LogReader.from_bytes(data))
  assert {msg.which() for msg in messages} == export.services

  by_type = {msg.which(): msg for msg in messages}
  init = by_type["initData"].initData
  assert (init.version, init.gitCommit, init.dongleId, init.gitRemote) == ("0.10.1", "abc123", "", "")
  assert [(param.key, param.value) for param in init.params.entries] == [("DrivingModelName", b"CD210")]
  car_params = by_type["carParams"].carParams
  assert (car_params.carFingerprint, car_params.carVin, len(car_params.carFw)) == ("TOYOTA_COROLLA_TSS2", "", 0)
  device = by_type["deviceState"]
  assert (device.deviceState.started, device.deviceState.maxTempC, device.deviceState.wifiIpAddress, device.valid) == (True, 80., "", True)
  assert 0 <= by_type["clocks"].logMonoTime - device.logMonoTime < 1e9  # the times are the original ones


def test_answer_of_the_car_with_its_number(add_log):
  segment_id, events = add_log(0)
  assert all(part.encode() in b"".join(events) for part in (VIN[3:10], VIN[10:]))
  with make_pack(segment_id) as pack:
    messages = [msg for msg in LogReader.from_bytes(pack.read(f"{segment_id}/rlog.zst")) if msg.which() == "can"]
  # only that is empty, everything else in the same event is still there
  assert [(frame.address, frame.dat) for frame in messages[1].can] == [(0x7e8, b"\x01\x02"), (0x7e8, b"")]
  assert len(messages) == sum(which(event) == "can" for event in events)


def test_load(add_log):
  segment_id, _ = add_log(0, name="qlog.zst")
  with make_pack(segment_id, export=signals.LOAD) as pack:
    by_type = {msg.which(): msg for msg in LogReader.from_bytes(pack.read(f"{segment_id}/qlog.zst"))}
  process, = by_type["procLog"].procLog.procs
  assert (process.pid, process.cpuUser, list(process.cmdline), process.exe) == (7, 250., ["selfdrive.modeld.modeld"], "")
  assert by_type["drivingModelData"].drivingModelData.modelExecutionTime == pytest.approx(0.04)
  driver = by_type["driverStateV2"].driverStateV2
  assert (driver.modelExecutionTime, driver.leftDriverData.faceProb) == (pytest.approx(0.02), 0.)


def test_every_segment_is_separate(add_log):
  names = [add_log(num, seconds=1)[0] for num in (3, 4)]
  Params().put("DrivingModelName", "CD210")
  with make_pack(*names) as pack:
    assert pack.testzip() is None
    assert pack.namelist() == [f"{names[0]}/rlog.zst", f"{names[1]}/rlog.zst", "info.json"]
    info = json.loads(pack.read("info.json"))
  assert [segment["id"] for segment in info["segments"]] == names and info["drivingModelNow"] == "CD210"


@pytest.mark.parametrize("part", [0., 0.01, 0.3, 0.9, 0.999])
def test_incomplete_log(add_log, log_root, part):
  # loggerd is still writing it, or the device lost power
  segment_id, events = add_log(0)
  path = log_root / segment_id / "rlog.zst"
  data = path.read_bytes()
  path.write_bytes(data[:int(part * len(data))])
  found = list(read_events(signals.CAN.get_log_path(segment_id)))
  assert [event.data for event in found] == events[:len(found)]
  assert (len(found) > 0) == (part >= 0.9)
  with make_pack(segment_id) as pack:
    messages = list(LogReader.from_bytes(pack.read(f"{segment_id}/rlog.zst")))
  assert len(messages) == sum(event.which in signals.CAN.services for event in found)


def test_broken_log(add_log, log_root):
  segment_id, _ = add_log(0)
  path = log_root / segment_id / "rlog.zst"
  data = path.read_bytes()
  path.write_bytes(data[:len(data) // 2] + bytes(len(data) // 2))
  with make_pack(segment_id) as pack:
    assert pack.testzip() is None


def test_stops_when_driving(add_log):
  segment_id, _ = add_log(0)
  states = iter([True, False])
  with pytest.raises(RuntimeError):
    make_pack(segment_id, allowed=lambda: next(states))
