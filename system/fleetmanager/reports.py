"""Packs what is needed to find out what went wrong at one moment of a trip."""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import zipfile
from collections.abc import Callable, Iterator
from typing import Any

import zstandard as zstd

from cereal import log
from openpilot.common.params import Params
from openpilot.system.fleetmanager import helpers as fleet
from openpilot.system.fleetmanager import library, media, settings_backup, signals
from openpilot.system.fleetmanager.logs import get_first_frame_time, read_events

BEFORE_SEC = (60, 120)
AFTER_SEC = 30
MAX_NOTE = 500
CRASH_FILES = 3

# Everything that has to do with how the car drove. Without positions, sound and pictures, and without the texts of other programs.
SERVICES = {
  "initData", "carParams", "clocks", "userBookmark",
  "can", "sendcan", "pandaStates", "peripheralState",
  "carState", "carStateTOP", "carControl", "carOutput", "controlsState", "topControlsState", "selfdriveState", "onroadEvents",
  "longitudinalPlan", "longitudinalPlanTOP", "driverAssistance", "radarState", "liveTracks",
  "modelV2", "modelExt", "drivingModelData", "cameraOdometry", "roadCameraState", "wideRoadCameraState", "roadEncodeIdx",
  "livePose", "liveCalibration", "liveParameters", "liveTorqueParameters", "liveDelay",
  "driverMonitoringState", "driverStateV2", "deviceState", "managerState", "procLog",
}
LOG_NAMES = ("rlog.zst", "qlog.zst")  # the full one gets deleted earlier when the space runs out

SECRET_PARAMS = ("AccessToken", "AssistNowToken", "DongleId", "FleetManagerPassword", "GithubUsername", "HardwareSerial", "SecOCKey")
SECRETS = re.compile(r"""
    eyJ[\w-]+\.[\w.-]+                       # a token
  | [\w.+-]+@[\w-]+\.[\w.]+                  # an email address
  | \b\d{1,3}(?:\.\d{1,3}){3}\b              # an IP address
  | \b[0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5}\b # a MAC address
  | \b[0-9a-f]{24}\b                         # the serial number of a panda
""", re.VERBOSE)


def make_cleaner() -> Callable[[str], str]:
  params = Params()
  secrets = [str(value) for key in SECRET_PARAMS if (value := params.get(key))]

  def clean(text: str) -> str:
    for secret in secrets:
      text = text.replace(secret, "***")
    return SECRETS.sub("***", text)
  return clean


def _format_error(text: str) -> str:
  """The program and the device are the same in all of them, and the latter is private."""
  try:
    record = json.loads(text)
    record["daemon"] = record.pop("ctx", {}).get("daemon")
    for key in ("host", "level", "levelnum", "pathname", "module", "name", "process", "thread", "threadName"):
      record.pop(key, None)
    exception = record.pop("exc_info", None)
    return json.dumps(record, ensure_ascii=False) + (f"\n{exception}" if exception else "")
  except (ValueError, AttributeError):
    return text


def _read_crashes() -> Iterator[str]:
  # the other file there is a copy of the last one
  names = [name for name in fleet.list_file(fleet.ERROR_LOGS_PATH) if name.endswith(".log")]
  for name in names[:CRASH_FILES]:
    try:
      with open(os.path.join(fleet.ERROR_LOGS_PATH, name), encoding="utf-8", errors="replace") as f:
        yield f"==== {name}\n{f.read()}"
    except OSError:
      pass


def _read_init(event: bytes) -> dict[str, Any]:
  with log.Event.from_bytes(event) as msg:
    init = msg.initData
    params = {entry.key: bytes(entry.value).decode(errors="replace") for entry in init.params.entries}
    return {
      "openpilot": {"version": init.version, "commit": init.gitCommit, "branch": init.gitBranch, "dirty": init.dirty},
      "drivingModel": params.pop(signals.MODEL_PARAM, None),
      "settings": params,
    }


class Report:
  """All times are in seconds from the start of the trip."""

  def __init__(self, trip: dict[str, Any], moment: float, before: float) -> None:
    self.trip, self.moment = trip, moment
    self.start, self.end = max(0., moment - before), min(trip["duration"], moment + AFTER_SEC)
    self.logs = []  # when each segment starts, and its log
    for segment in library.segments_between(trip, self.start, self.end):
      directory = fleet.find_segment(segment["id"])
      path = next((path for name in LOG_NAMES if os.path.exists(path := os.path.join(directory, name))), None)
      if path is not None:
        self.logs.append((segment["t"], path))

  def estimate_bytes(self) -> dict[str, int]:
    sizes = {"log": 0., "video": 0.}
    for segment_start, path in self.logs:
      seconds = min(self.end, segment_start + fleet.SEGMENT_SEC) - max(self.start, segment_start)
      video = os.path.join(os.path.dirname(path), fleet.CAMERA_FILES["qcamera"])
      for kind, file in (("log", path), ("video", video)):
        if os.path.exists(file):
          sizes[kind] += os.path.getsize(file) * seconds / fleet.SEGMENT_SEC
    return {kind: round(size) for kind, size in sizes.items()}

  def get_video(self) -> str | None:
    try:
      return media.get_clip(self.trip, "qcamera", self.start, self.end, sound=False)[0]
    except (FileNotFoundError, RuntimeError):
      return None

  def _get_info(self, note: str, video: str | None) -> dict[str, Any]:
    params = Params()
    start = self.trip["start"]
    time = None if start is None else dt.datetime.fromtimestamp(start + self.moment, library.TIMEZONE).strftime("%Y-%m-%d %H:%M:%S")
    return {
      "note": note,
      "moment": {"time": time, "logMonoTime": None},
      "range": [round(self.start - self.moment, 1), round(self.end - self.moment, 1)],
      "events": [{"label": e["label"], "seconds": round(e["t"] - self.moment, 1)} for e in self.trip["events"] if self.start <= e["t"] <= self.end],
      "logs": [os.path.basename(path) for _, path in self.logs],
      "video": video is not None,
      "now": {"commit": params.get("GitCommit"), "drivingModel": params.get(signals.MODEL_PARAM), "settings": settings_backup.read_settings(params)},
    }

  def pack(self, note: str, video: str | None, allowed: Callable[[], bool]) -> Iterator[bytes]:
    """A zip file that is sent while it's being made: one log of just these minutes, the errors, the video, and what was set."""
    info = self._get_info(note, video)
    errors = []
    kept_params = {signals.MODEL_PARAM, *settings_backup.TOGGLES, *settings_backup.CHOICES}
    output = signals.ZipOutput()
    with zipfile.ZipFile(output, "w") as archive:  # type: ignore[call-overload]
      if video is not None:
        archive.write(video, "video.mp4")
      with archive.open("rlog.zst", "w") as entry, zstd.ZstdCompressor(level=signals.COMPRESSION_LEVEL).stream_writer(entry, closefd=False) as writer:
        for segment_start, path in self.logs:
          select = signals.Filter(path, kept_params)
          first_frame = None  # when the video starts
          for i, event in enumerate(read_events(path)):
            if i % signals.CHECK_INTERVAL == 0:
              if not allowed():
                raise RuntimeError("the car started driving")
              yield output.take()

            if event.which == "roadEncodeIdx" and first_frame is None:
              with log.Event.from_bytes(event.data) as msg:
                first_frame = get_first_frame_time(msg.roadEncodeIdx)
              if first_frame is not None and segment_start <= self.moment:
                info["moment"]["logMonoTime"] = first_frame + round((self.moment - segment_start) * 1e9)
            t = segment_start + (0 if first_frame is None else (event.time - first_frame) / 1e9)

            if event.which == "initData":
              if path == self.logs[0][1]:
                data = select(event)
                info |= _read_init(data)
                writer.write(data)
            elif event.which == "errorLogMessage":
              with log.Event.from_bytes(event.data) as msg:
                errors.append(_format_error(msg.errorLogMessage))
            elif event.which in SERVICES and self.start <= t <= self.end:
              writer.write(select(event))
      clean = make_cleaner()
      archive.writestr("errors.txt", clean("\n".join([*errors, *_read_crashes()])), zipfile.ZIP_DEFLATED)
      archive.writestr("info.json", clean(json.dumps(info, indent=2, ensure_ascii=False)), zipfile.ZIP_DEFLATED)
    yield output.take()
