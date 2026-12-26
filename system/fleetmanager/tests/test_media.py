import json
import os
import subprocess
import threading
import time
from pathlib import Path

import pytest

from openpilot.common.params import Params
from openpilot.system.fleetmanager import helpers as fleet
from openpilot.system.fleetmanager import indexer, library, media
from openpilot.system.fleetmanager.tests.conftest import make_video
from openpilot.system.loggerd.config import get_archive_root

SLOW = ["ffmpeg", "-loglevel", "error", "-re", "-f", "lavfi", "-i", "color=s=64x64:r=20:d=600"]  # real time, so ten minutes


def frames(path, crop="16:16:8:8") -> list[str]:
  raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(path), "-vf", f"crop={crop},scale=1:1", "-fps_mode", "passthrough",
                        "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], check=True, capture_output=True).stdout
  pixels = [raw[i:i + 3] for i in range(0, len(raw), 3)]
  return ["black" if max(p) < 40 else ("red", "green", "blue")[p.index(max(p))] for p in pixels]


def probe(path) -> dict:
  info: dict = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
                                         check=True, capture_output=True).stdout)
  return info


@pytest.mark.parametrize("camera, codec, tag", [("qcamera", "h264", "avc1"), ("fcamera", "hevc", "hvc1")])
def test_playable_is_a_copy(video_route, camera, codec, tag):
  path = media.get_playable(f"{video_route}--0", camera)
  stream = probe(path)["streams"][0]
  # Safari only plays hevc with this tag
  assert (stream["codec_name"], stream["codec_tag_string"]) == (codec, tag)
  assert float(stream["duration"]) == pytest.approx(6, abs=0.1)
  with open(path, "rb") as f:
    data = f.read()
  assert data.index(b"moov") < data.index(b"mdat")
  modified = os.path.getmtime(path)
  assert os.path.getmtime(media.get_playable(f"{video_route}--0", camera)) == modified


def test_recording_segment_keeps_one_version(video_route, log_root):
  Params().put("CurrentRoute", video_route)
  Params().put_bool("IsOnroad", True)
  first = media.get_playable(f"{video_route}--2", "qcamera", "1")
  size = os.path.getsize(first)
  os.utime(log_root / f"{video_route}--2" / "qcamera.ts", (time.time() + 60,) * 2)  # noqa: TID251
  assert media.get_playable(f"{video_route}--2", "qcamera", "1") == first and os.path.getsize(first) == size
  assert media.get_playable(f"{video_route}--2", "qcamera", "2") != first


def test_preview(log_root, tmp_path):
  segment_id = "0000012a--c20ba54385--0"
  directory = log_root / segment_id
  directory.mkdir()
  # another color every three seconds
  colors = ["red", "green", "blue", "black"] * 5
  subprocess.run(["ffmpeg", "-loglevel", "error", *(arg for color in colors for arg in ("-f", "lavfi", "-i", f"color=c={color}:s=526x330:r=20:d=3")),
                  "-filter_complex", "concat=n=20", "-c:v", "libx264", "-preset", "ultrafast", "-g", "15", "-bf", "0", "-f", "mpegts",
                  str(directory / "qcamera.ts")], check=True)
  path = media.get_preview(segment_id)
  assert (probe(path)["streams"][0]["width"], probe(path)["streams"][0]["height"]) == (5 * 352, 4 * 220)
  assert [frames(path, f"300:180:{352 * (i % 5) + 26}:{220 * (i // 5) + 20}")[0] for i in range(20)] == colors

  # the device lost power
  data = (directory / "qcamera.ts").read_bytes()
  (directory / "qcamera.ts").write_bytes(data[:len(data) // 2])
  path = media.get_preview(segment_id)
  shown = [frames(path, f"300:180:{352 * (i % 5) + 26}:{220 * (i // 5) + 20}")[0] for i in range(20)]
  assert shown[:8] == colors[:8] and set(shown[12:]) == {"black"}


@pytest.mark.parametrize("camera", ["qcamera", "fcamera"])
def test_clip(video_route, camera):
  path, name = media.get_clip(library.get_trip(video_route), camera, 5, 13)
  colors = frames(path)
  assert name.endswith("_前鏡頭.mp4")
  # nothing of what was asked for is missing, and there's little more
  assert 20 <= colors.count("red") <= 60
  assert colors.count("green") == 120
  assert 18 <= colors.count("blue") <= 22


def test_archived_segment(video_route, log_root):
  # the deleter moves a segment without large files out of the way
  archive = Path(get_archive_root())
  archive.mkdir()
  segment = log_root / f"{video_route}--0"
  for camera in ("fcamera", "ecamera", "dcamera"):
    (segment / fleet.CAMERA_FILES[camera]).unlink()
  segment.rename(archive / segment.name)

  trip = library.get_trip(video_route)
  assert [s["cameras"] for s in trip["segments"]] == [["qcamera"], ["qcamera", "fcamera", "ecamera"], ["qcamera", "fcamera", "ecamera", "dcamera"]]
  assert set(frames(media.get_playable(segment.name, "qcamera"))) == {"red"}
  assert set(frames(media.get_clip(trip, "qcamera", 4, 8)[0])) == {"red", "green"}
  assert set(frames(media.get_clip(trip, "fcamera", 7, 9)[0])) == {"green"}
  with pytest.raises(FileNotFoundError):
    media.get_clip(trip, "fcamera", 4, 8)
  library.set_saved(trip, 0, 2, True)
  assert library.get_trip(video_route)["segments"][0]["saved"]


@pytest.mark.parametrize("damage", ["truncated", "zeros"])
def test_power_loss(video_route, log_root, damage, tmp_path):
  """The last segment ends at any byte, and not at the same time for all cameras."""
  directory = log_root / f"{video_route}--2"
  for camera, part in {"qcamera": 0.5, "fcamera": 0.9, "ecamera": 0.8, "dcamera": 0.8}.items():
    path = directory / fleet.CAMERA_FILES[camera]
    data = path.read_bytes()
    path.write_bytes(data[:int(part * len(data))] + (bytes(3000) if damage == "zeros" else b""))
  indexer.index_segment(directory.name)
  trip = library.get_trip(video_route)
  assert 14 <= trip["duration"] <= 15

  recorded = {camera: frames(media.get_playable(directory.name, camera)) for camera in ("qcamera", "fcamera", "ecamera")}
  assert all(set(colors) == {"blue"} for colors in recorded.values())
  assert len(recorded["fcamera"]) / 20 > trip["duration"] - 12 + 0.5
  # everything there is, also what comes after the end of the trip
  assert frames(media.get_clip(trip, "fcamera", 10, trip["duration"])[0]).count("blue") == len(recorded["fcamera"])
  output = tmp_path / "trip.mp4"
  output.write_bytes(b"".join(fleet.stream_ffmpeg(media.build_trip_command(trip, "fcamera"))))
  assert frames(output).count("blue") == len(recorded["fcamera"])
  queue = media.RenderQueue(lambda: True)
  job = queue.add_merge(trip, 0, trip["duration"])
  assert queue.run_next() and queue.list()[0]["status"] == "done"
  colors = frames(queue.output_path(job["id"]))
  assert colors[:240] == ["red"] * 120 + ["green"] * 120 and colors.count("blue") == len(recorded["fcamera"])


def test_clip_needs_all_segments(video_route):
  trip = library.get_trip(video_route)
  media.get_clip(trip, "dcamera", 1, 3)
  with pytest.raises(FileNotFoundError):
    media.get_clip(trip, "dcamera", 5, 8)
  with pytest.raises(FileNotFoundError):
    media.get_clip({**trip, "segments": [trip["segments"][0], trip["segments"][2]]}, "fcamera", 1, 14)


@pytest.mark.parametrize("camera", ["qcamera", "fcamera"])
def test_whole_trip(video_route, camera, tmp_path):
  output = tmp_path / "trip.mp4"
  output.write_bytes(b"".join(fleet.stream_ffmpeg(media.build_trip_command(library.get_trip(video_route), camera))))
  colors = frames(output)
  assert [colors.count(c) for c in ("red", "green", "blue")] == [120, 120, 120]
  assert not fleet._ffmpeg_processes


def test_sound(video_route, log_root, tmp_path):
  # qcamera.ts has the microphone in it when RecordAudio is on
  for num in range(3):
    make_video(log_root / f"{video_route}--{num}" / "qcamera.ts", "red", 6, sound=True)
  trip = library.get_trip(video_route)
  whole = tmp_path / "trip.mp4"
  whole.write_bytes(b"".join(fleet.stream_ffmpeg(media.build_trip_command(trip, "qcamera"))))
  for path, seconds in ((media.get_playable(f"{video_route}--0", "qcamera"), 6), (media.get_clip(trip, "qcamera", 4, 14)[0], 11.5), (whole, 18)):
    result = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(path), "-vn", "-f", "s16le", "-"], check=True, capture_output=True)
    assert result.stderr == b""
    assert len(result.stdout) / 2 / 16000 == pytest.approx(seconds, abs=0.3)  # aac comes in blocks of 64 ms


def test_interrupted_download_is_an_error(video_route):
  stream = fleet.stream_ffmpeg([*SLOW, "-c:v", "rawvideo", "-f", "rawvideo", "-"])
  next(stream)
  fleet.stop_ffmpeg()
  with pytest.raises(RuntimeError):
    list(stream)


def test_empty_clip_is_an_error(video_route, monkeypatch):
  # the last segment can be shorter than it seems
  monkeypatch.setattr(fleet, "SEGMENT_SEC", 12)
  with pytest.raises(RuntimeError):
    media.get_clip(library.get_trip(video_route), "fcamera", 8, 11)
  assert os.listdir(os.path.join(fleet.get_cache_root(), "clips")) == []


def test_merge(video_route):
  may_encode = [False]
  queue = media.RenderQueue(lambda: may_encode[0])
  job = queue.add_merge(library.get_trip(video_route), 4, 14)
  assert queue.add_merge(library.get_trip(video_route), 4, 14)["id"] == job["id"]
  assert not queue.run_next() and queue.list()[0]["status"] == "queued"

  # the queue survives a restart
  may_encode[0] = True
  queue = media.RenderQueue(lambda: may_encode[0])
  assert queue.run_next()
  assert [(j["status"], j["progress"]) for j in queue.list()] == [("done", 1)]
  assert job["name"].endswith("_多鏡頭.mp4")
  output = queue.output_path(job["id"])
  stream = probe(output)["streams"][0]
  assert (stream["width"], stream["height"]) == (1280, 1200)
  # road camera on top, wide camera below it, and no driver camera since that isn't there all the time
  colorful, empty = ["red", "green", "blue"], ["black"] * 3
  for crop, colors in {"16:16:600:400": colorful, "16:16:100:1000": empty, "16:16:600:1000": colorful, "16:16:1100:1000": empty}.items():
    pixels = frames(output, crop)
    assert len(pixels) == 200
    assert [pixels[i] for i in (0, 39, 40, 159, 160, 199)] == [color for color in colors for _ in range(2)]
  assert os.listdir(os.path.join(fleet.get_cache_root(), "merging")) == []


def test_merge_with_driver_camera(video_route, tmp_path):
  trip = library.get_trip(video_route)
  cameras = media.get_merge_cameras(trip, 1, 2)
  assert cameras == ["fcamera", "ecamera", "dcamera"]
  output = str(tmp_path / "merged.mp4")
  subprocess.run(media.build_merge_command(trip, cameras, 1, 2, output), check=True)
  for crop in ("16:16:600:400", "16:16:300:1000", "16:16:900:1000"):
    assert frames(output, crop) == ["red"] * 20


def test_interrupted_merge_continues_with_the_next_part(video_route, monkeypatch):
  may_encode = [True]
  queue = media.RenderQueue(lambda: may_encode[0])
  queue.add_merge(library.get_trip(video_route), 4, 14)
  rendered = []
  run_ffmpeg = fleet.run_ffmpeg

  def drive_away_after_one(command):
    if len(rendered) == 1:
      may_encode[0] = False
      raise RuntimeError("killed")
    rendered.append(command)
    run_ffmpeg(command)

  with monkeypatch.context() as m:
    m.setattr(fleet, "run_ffmpeg", drive_away_after_one)
    queue.run_next()
  assert (queue.list()[0]["status"], queue.list()[0]["progress"]) == ("queued", 0.333)
  # making room for other videos doesn't throw the work away
  monkeypatch.setattr(fleet, "CACHE_MAX_BYTES", 0)
  fleet.prune_cache()

  may_encode[0] = True
  rendered.clear()
  monkeypatch.setattr(fleet, "run_ffmpeg", lambda command: rendered.append(command) or run_ffmpeg(command))
  queue = media.RenderQueue(lambda: may_encode[0])
  queue.run_next()
  assert queue.list()[0]["status"] == "done"
  assert [fleet.is_encoding(command) for command in rendered] == [True, True, False]


def test_share(video_route, monkeypatch):
  monkeypatch.setattr(media, "SHARE_PART_SEC", 3)
  trip = library.get_trip(video_route)
  queue = media.RenderQueue(lambda: True)
  job = queue.add_share(trip, "fcamera", 4, 14)
  assert queue.add_share(trip, "fcamera", 4, 14)["id"] == job["id"] != queue.add_share(trip, "qcamera", 4, 14)["id"]
  assert queue.run_next() and queue.run_next() and not queue.run_next()
  for job in queue.list():
    path = queue.output_path(job["id"])
    assert (job["status"], job["progress"], job["bytes"]) == ("done", 1, os.path.getsize(path))
    assert job["name"].endswith("_分享.mp4")
    stream, = probe(path)["streams"]  # no sound
    assert (stream["codec_name"], stream["pix_fmt"], stream["width"], stream["height"]) == ("h264", "yuv420p", 128, 80)
    # it starts at a keyframe, and nothing is missing or twice where the parts come together
    pixels = frames(path)
    red = pixels.count("red")
    assert 40 <= red <= 70 and pixels == ["red"] * red + ["green"] * 120 + ["blue"] * 40


def test_share_is_not_too_long(video_route, monkeypatch):
  monkeypatch.setattr(media, "SHARE_PART_SEC", 3)
  monkeypatch.setattr(media, "MAX_SHARE_SEC", 10)
  queue = media.RenderQueue(lambda: True)
  job = queue.add_share(library.get_trip(video_route), "fcamera", 4, 14)
  assert queue.run_next()
  assert float(probe(queue.output_path(job["id"]))["format"]["duration"]) == pytest.approx(9.5, abs=0.06)


def test_share_goes_before_a_merge(video_route, monkeypatch):
  trip = library.get_trip(video_route)
  queue = media.RenderQueue(lambda: True)
  merge = queue.add_merge(trip, 0, 18)
  rendered = []
  run_ffmpeg = fleet.run_ffmpeg

  def share_after_the_first_part(command):
    if not rendered:
      queue.add_share(trip, "qcamera", 1, 5)
    rendered.append("xstack" in " ".join(command))
    run_ffmpeg(command)

  monkeypatch.setattr(fleet, "run_ffmpeg", share_after_the_first_part)
  assert queue.run_next()
  assert [(job["status"], job["progress"]) for job in queue.list()] == [("queued", 0.333), ("queued", 0)]
  assert queue.run_next() and queue.run_next() and not queue.run_next()
  assert {job["status"] for job in queue.list()} == {"done"}
  # the merge didn't start over
  assert rendered[0] and sum(rendered) == 3 and rendered[-3:] == [True, True, False]
  assert len(frames(queue.output_path(merge["id"]))) == 360


def test_failed_merge(video_route, log_root):
  queue = media.RenderQueue(lambda: True)
  queue.add_merge(library.get_trip(video_route), 4, 14)
  (log_root / f"{video_route}--1" / "ecamera.hevc").unlink()
  assert queue.run_next()
  assert queue.list()[0]["status"] == "failed"
  assert not queue.run_next()


def test_old_merges_are_removed(log_root, monkeypatch):
  monkeypatch.setattr(media, "MERGED_MAX_BYTES", 25)
  queue = media.RenderQueue(lambda: True)
  for age, (name, size) in enumerate({"newest": 20, "older": 5, "oldest": 1}.items()):
    path = queue.output_path(name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
      f.write(b"0" * size)
    os.utime(path, (1000 - age, 1000 - age))
  queue._prune()
  assert sorted(os.listdir(os.path.dirname(queue.output_path("")))) == ["newest.mp4", "older.mp4"]
  # a single one can be larger than the limit
  monkeypatch.setattr(media, "MERGED_MAX_BYTES", 1)
  queue._prune()
  assert os.listdir(os.path.dirname(queue.output_path(""))) == ["newest.mp4"]


def test_failed_render_is_not_cached(video_route, monkeypatch):
  def interrupted(command):
    with open(command[-1], "wb") as f:
      f.write(b"half a video")
    raise RuntimeError("no space left on device")

  monkeypatch.setattr(fleet, "run_ffmpeg", interrupted)
  with pytest.raises(RuntimeError):
    media.get_playable(f"{video_route}--0", "qcamera")
  assert os.listdir(os.path.join(fleet.get_cache_root(), "playable")) == []


def test_shutting_down(monkeypatch):
  monkeypatch.setattr(fleet, "_shutting_down", threading.Event())
  errors = []

  def run():
    try:
      fleet.run_ffmpeg([*SLOW, "-f", "null", "-"])
    except RuntimeError as exc:
      errors.append(exc)

  threads = [threading.Thread(target=run) for _ in range(2)]
  for thread in threads:
    thread.start()
  while len(fleet._ffmpeg_processes) < 2:
    time.sleep(0.01)
  fleet.shut_down()
  for thread in threads:
    thread.join(10)
  assert len(errors) == 2 and not fleet._ffmpeg_processes
  # a request that was waiting for its turn must not start a new one
  with pytest.raises(RuntimeError):
    fleet.run_ffmpeg([*SLOW, "-f", "null", "-"])


def test_cache_is_limited(log_root, monkeypatch):
  monkeypatch.setattr(fleet, "CACHE_MAX_BYTES", 25)
  root = fleet.get_cache_root()
  for age, name in enumerate(("new", "middle", "old", "older.part")):
    path = os.path.join(root, name)
    with open(path, "wb") as f:
      f.write(b"0" * (10 if age < 3 else 1))
    os.utime(path, (1000 - age, 1000 - age))
  fleet.prune_cache()
  assert sorted(os.listdir(root)) == ["middle", "new", "older.part"]


def test_clearing_the_cache(log_root):
  root = fleet.get_cache_root()
  names = ("playable/a.mp4", "clips/a.mp4.1.part", "merging/job/0.mp4", "merging/job/1.mp4.1.part", "merged/job.mp4")
  for name in names:
    os.makedirs(os.path.dirname(os.path.join(root, name)), exist_ok=True)
    with open(os.path.join(root, name), "w"):
      pass
  fleet.clear_cache()
  assert sorted(os.path.relpath(path, root) for path, _ in fleet.list_cache()) == ["merged/job.mp4", "merging/job/0.mp4"]
