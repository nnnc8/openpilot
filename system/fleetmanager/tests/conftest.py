import json
import subprocess
from pathlib import Path

import pytest
import zstandard as zstd

import cereal.messaging as messaging
from openpilot.common.params import Params
from openpilot.system.fleetmanager import helpers as fleet
from openpilot.system.fleetmanager import indexer, library

ROUTE = "0000012a--c20ba54385"
START = 1782000000  # 2026-06-21 08:00:00 in Taiwan
TAIPEI = (25.0445, 121.5230)  # 中正區
VIN = "JTDPRIVATEPRIVATE"


def write_qlog(path: Path, start: float, speed=10., accels=None, enabled=None, critical=None, bookmarks=(), gps=TAIPEI, accuracy=None,
               seconds=60, video_start=None, engine=None) -> None:
  """accels, enabled, critical, accuracy, engine, and also speed and gps when they change, are functions of the time in the segment"""
  payload = bytearray()
  boot = 5_000_000_000

  def add(which, t):
    msg = messaging.new_message(which)
    msg.logMonoTime = boot + int(t * 1e9)
    msg.valid = True
    return msg

  for i in range(seconds * 10):
    t = i / 10
    msg = add("carState", t)
    msg.carState.vEgo = speed(t) if callable(speed) else speed
    msg.carState.aEgo = accels(t) if accels else 0.
    if engine:
      msg.carState.engineState = engine(t)
    payload += msg.to_bytes()
    msg = add("selfdriveState", t)
    msg.selfdriveState.enabled = enabled(t) if enabled else False
    msg.selfdriveState.alertStatus = "critical" if critical and critical(t) else "normal"
    payload += msg.to_bytes()
    if gps and i % 10 == 0:
      msg = add("gpsLocation", t)
      position = gps(t) if callable(gps) else gps
      msg.gpsLocation.hasFix = position is not None
      msg.gpsLocation.latitude, msg.gpsLocation.longitude = position or (0., 0.)
      msg.gpsLocation.horizontalAccuracy = accuracy(t) if accuracy else 0.
      msg.gpsLocation.unixTimestampMillis = int((start + t) * 1000)
      payload += msg.to_bytes()
  if video_start is not None:
    for frame in range(3):
      msg = add("roadEncodeIdx", video_start + frame * 0.05 + 0.1)  # sent a little later, when it's encoded
      msg.roadEncodeIdx.segmentId = frame
      msg.roadEncodeIdx.timestampEof = boot + int((video_start + frame * 0.05) * 1e9)
      payload += msg.to_bytes()
  for t in bookmarks:
    payload += add("userBookmark", t).to_bytes()
  path.write_bytes(zstd.compress(bytes(payload), 3))


def write_log(path: Path, seconds=3, video_start=0.) -> list[bytes]:
  """Has CAN messages, and much that is nobody's business. Returns all of its events."""
  events = []
  boot = 5_000_000_000

  def add(which, t, size=None):
    msg = messaging.new_message(which, size, valid=True, logMonoTime=boot + int(t * 1e9))
    events.append(msg)
    return getattr(msg, which) if which else msg

  init = add("initData", 0)
  init.version, init.gitCommit, init.wallTimeNanos = "0.10.1", "abc123", START * 1_000_000_000
  init.dongleId, init.kernelArgs, init.gitRemote = "PRIVATE", ["serialno=PRIVATE"], "PRIVATE"
  params = (("GithubSshKeys", b"PRIVATE"), ("DrivingModelName", b"CD210"), ("SmoothStops", b"1"))
  for entry, param in zip(init.params.init("entries", len(params)), params, strict=True):
    entry.key, entry.value = param
  if path.parent.name.endswith("--0"):
    # the answer of the car, when openpilot asks for its number
    answer = b"\x10\x14\x49\x02\x01" + VIN[:3].encode(), b"\x21" + VIN[3:10].encode(), b"\x22" + VIN[10:].encode()
    for data in answer:
      for frame, dat in zip(add("can", 0, 2), (b"\x01\x02", data), strict=True):
        frame.address, frame.dat = 0x7e8, dat
  car_params = add("carParams", 0)
  car_params.carFingerprint, car_params.carVin = "TOYOTA_COROLLA_TSS2", VIN
  car_params.init("carFw", 1)[0].fwVersion = b"PRIVATE"
  add(None, 0).logMessage = "PRIVATE"
  add(None, 0).errorLogMessage = json.dumps({"msg": "no answer from 192.168.43.7", "ctx": {"daemon": "card", "dongle_id": "PRIVATE"},
                                             "exc_info": "Traceback of the error"})
  for i in range(seconds * 100):
    for which, size in (("can", 600 if i == 0 else 3), ("sendcan", 2)):  # the first one doesn't fit in one capnp segment
      for n, frame in enumerate(add(which, i / 100, size)):
        frame.address, frame.dat, frame.src = 0x100 + n, bytes([i % 256, n % 256] * 4), (0, 1, 2, 128)[n % 4]
    add("carState", i / 100).vEgo = i
    add("modelV2", i / 100)
    if i % 5 == 0 and i / 100 >= video_start:
      frame = add("roadEncodeIdx", i / 100)
      frame.segmentId, frame.timestampEof = round((i / 100 - video_start) * 20), boot + i * 10_000_000
    if i % 50 == 0:
      device = add("deviceState", i / 100)
      device.started, device.maxTempC, device.wifiIpAddress, device.networkInfo.operator = True, 80., "PRIVATE", "PRIVATE"
      process, = add("procLog", i / 100).init("procs", 1)
      process.pid, process.cpuUser, process.cmdline, process.exe = 7, i, ["selfdrive.modeld.modeld", "PRIVATE"], "PRIVATE"
      driver = add("driverStateV2", i / 100)
      driver.modelExecutionTime, driver.rawPredictions, driver.leftDriverData.faceProb = 0.02, b"PRIVATE", 1.
      add("drivingModelData", i / 100).modelExecutionTime = 0.04
      for which in ("managerState", "peripheralState", "selfdriveState", "onroadEvents"):
        add(which, i / 100, *((0,) if which == "onroadEvents" else ()))
      add("pandaStates", i / 100, 1)[0].ignitionLine = True
      gps = add("gpsLocation", i / 100)
      gps.latitude, gps.longitude = TAIPEI
      add("clocks", i / 100).wallTimeNanos = START * 1_000_000_000
      add("rawAudioData", i / 100).data = b"PRIVATE"
  messages = [event.to_bytes() for event in events]
  path.write_bytes(zstd.compress(b"".join(messages), 3))
  return messages


@pytest.fixture
def log_root(tmp_path, monkeypatch) -> Path:
  root: Path = tmp_path / "logs"
  root.mkdir()
  monkeypatch.setattr(fleet, "PC", True)
  monkeypatch.setattr(fleet.Paths, "log_root", lambda: str(root))
  monkeypatch.setattr(fleet.Paths, "download_cache_root", lambda: str(tmp_path / "cache"))
  monkeypatch.setattr(library, "_index_cache", {})
  monkeypatch.setattr(library, "_motion_cache", {})
  monkeypatch.setattr(indexer, "SETTLE_TIME", 0)
  return root


def index_all() -> int:
  count = 0
  while indexer.index_next():
    count += 1
  return count


@pytest.fixture
def add_segment(log_root):
  def add(num: int, cameras=("qcamera", "fcamera", "ecamera"), route=ROUTE, recording=False, **qlog) -> Path:
    directory: Path = log_root / f"{route}--{num}"
    directory.mkdir()
    for camera in cameras:
      (directory / fleet.CAMERA_FILES[camera]).write_bytes(b"video")
    write_qlog(directory / "qlog.zst", START + num * 60, **qlog)
    if recording:
      (directory / "rlog.lock").touch()
      Params().put("CurrentRoute", route)
      Params().put_bool("IsOnroad", True)
    return directory
  return add


@pytest.fixture
def add_log(log_root):
  def add(num: int, name="rlog.zst", **kwargs) -> tuple[str, list[bytes]]:
    directory = log_root / f"{ROUTE}--{num}"
    directory.mkdir(exist_ok=True)
    return directory.name, write_log(directory / name, **kwargs)
  return add


def make_video(path: Path, color: str, seconds: float = 60, sound=False) -> None:
  hevc = path.suffix == ".hevc"
  codec = ["-c:v", "libx265", "-x265-params", "log-level=none:keyint=30:min-keyint=30:bframes=0", "-f", "hevc"] if hevc else \
          ["-c:v", "libx264", "-g", "15", "-bf", "0", "-f", "mpegts"]
  audio = ["-f", "lavfi", "-i", f"sine=sample_rate=16000:d={seconds}", "-c:a", "aac"] if sound else []
  subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"color=c={color}:s=128x80:r=20:d={seconds}",
                  *audio, "-preset", "ultrafast", *codec, str(path)], check=True)


@pytest.fixture
def video_route(log_root, monkeypatch) -> str:
  """Three short segments of real video, each with its own color. The middle one has no driver camera."""
  monkeypatch.setattr(fleet, "SEGMENT_SEC", 6)
  for num, color in enumerate(("red", "green", "blue")):
    directory = log_root / f"{ROUTE}--{num}"
    directory.mkdir()
    for camera in ("qcamera", "fcamera", "ecamera") if num == 1 else ("qcamera", "fcamera", "ecamera", "dcamera"):
      make_video(directory / fleet.CAMERA_FILES[camera], color, 6)
  return ROUTE
