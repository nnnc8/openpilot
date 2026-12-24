import json

import numpy as np
import pytest
import zstandard as zstd

import cereal.messaging as messaging
from openpilot.selfdrive.auto_lock import beepd
from openpilot.selfdrive.auto_lock.collect import collect
from openpilot.selfdrive.auto_lock.long_tone import LongTone
from openpilot.selfdrive.auto_lock.three_beeps import SAMPLE_RATE, ThreeBeeps

RNG = np.random.default_rng(0)
BLOCK = 800  # like micd
PERIOD = 1.13


def sound(beeps, seconds=8., noise=0.001, level=0.05):
  """beeps are (start, duration, frequency)"""
  t = np.arange(int(seconds * SAMPLE_RATE)) / SAMPLE_RATE
  samples = RNG.normal(0, noise, len(t))
  for start, duration, frequency in beeps:
    samples += level * np.sin(2 * np.pi * frequency * t) * ((t >= start) & (t < start + duration))
  return (np.clip(samples, -1, 1) * 32767).astype(np.int16)


def listen(samples):
  """Returns when it heard three beeps"""
  detector = ThreeBeeps()
  return [i / SAMPLE_RATE for i in range(0, len(samples), BLOCK) if detector.update(samples[i:i + BLOCK])]


@pytest.mark.parametrize("frequency", [1960, 2000, 2040])
@pytest.mark.parametrize("duration", [0.13, 0.2])
def test_hears_three_beeps(frequency, duration):
  heard = listen(sound([(2 + i * PERIOD, duration, frequency) for i in range(3)]))
  assert len(heard) == 1 and 2 + 3 * PERIOD < heard[0] < 2 + 4 * PERIOD


@pytest.mark.parametrize("beeps", [
  [],
  [(2, 0.17, 2000)],
  [(2 + i * PERIOD, 0.17, 2000) for i in range(2)],
  [(1 + i * PERIOD, 0.17, 2000) for i in range(4)],
  [(0.5 + i * PERIOD, 0.17, 2000) for i in range(6)],
  [(2 + i * 0.5, 0.17, 2000) for i in range(3)],  # too fast
  [(2, 0.17, 2000), (3.05, 0.17, 2000), (4.35, 0.17, 2000)],  # not even
  [(2 + i * PERIOD, 0.17, 1900 + 100 * i) for i in range(3)],  # another pitch each time
  [(2 + i * PERIOD, 0.17, 2300) for i in range(3)],
  [(2 + i * PERIOD, 0.6, 2000) for i in range(3)],  # too long
  [(1, 6, 2000)],
])
def test_ignores_other_sounds(beeps):
  assert listen(sound(beeps)) == []


def test_hears_the_car():
  """The levels and times are from a recording of 2026-12-24, with a tone after the first beep"""
  beeps = sound([(2 + i * PERIOD, 0.17, 2000) for i in range(3)], noise=0.0003, level=0.0013 * np.sqrt(2))
  chime = sound([(2.14, 0.92, 800)], noise=0, level=0.0093 * np.sqrt(2))
  assert len(listen(beeps + chime)) == 1


def test_ignores_loud_noise():
  assert listen(sound([], seconds=30, noise=0.2)) == []


def test_hears_beeps_in_noise():
  assert len(listen(sound([(2 + i * PERIOD, 0.2, 2000) for i in range(3)], noise=0.03))) == 1


# measured every 25 ms in the car on 2026-12-24
CAR_LEVELS = [
  [91, 86, 85, 83, 81, 80, 80, 78, 76, 74, 73, 72, 70, 68, 67, 67, 65, 63, 61, 59, 58, 56, 56, 54, 52, 51, 49, 48, 46, 43, 43, 40],
  [89, 85, 83, 82, 81, 80, 78, 76, 75, 73, 73, 71, 69, 68, 66, 65, 63, 62, 60, 59, 58, 56, 54, 52, 51, 50, 49, 47, 45, 43, 42, 41],
]


def long_tone(frequency=801.4, levels=CAR_LEVELS[0], start=2., noise=0.0003, seconds=8.):
  t = np.arange(int(seconds * SAMPLE_RATE)) / SAMPLE_RATE
  # the measured levels don't have the first and the last 0.05 s
  times = start + 0.075 + 0.025 * np.arange(len(levels))
  level = np.interp(t, times, np.array(levels) * 1e-4) * ((t >= start) & (t < times[-1] + 0.075))
  samples = RNG.normal(0, noise, len(t)) + np.sqrt(2) * level * np.sin(2 * np.pi * frequency * t)
  return (samples * 32767).astype(np.int16)


def listen_for_long_tone(samples):
  """Returns when they started"""
  detector = LongTone()
  ages = ((i + BLOCK, detector.update(samples[i:i + BLOCK])) for i in range(0, len(samples), BLOCK))
  return [end / SAMPLE_RATE - age for end, age in ages if age is not None]


@pytest.mark.parametrize("noise", [0.0003, 0.005])
@pytest.mark.parametrize("frequency", [796, 801.4, 807])
@pytest.mark.parametrize("levels", CAR_LEVELS)
def test_hears_the_long_tone(levels, frequency, noise):
  beeps = [(1.85 + i * PERIOD, 0.17, 2000) for i in range(3)]
  samples = long_tone(frequency, levels, noise=noise) + sound(beeps, noise=0, level=0.0013 * np.sqrt(2))
  assert listen_for_long_tone(samples) == pytest.approx([2], abs=0.06)


@pytest.mark.parametrize("change", [
  {"frequency": 784},  # G5
  {"frequency": 831},  # G#5
  {"levels": [60] * 32},  # as loud all the time
  {"levels": CAR_LEVELS[0][::-1]},
  {"levels": CAR_LEVELS[0][::2]},  # too short
  {"levels": [90, 60] * 16},
  {"levels": [round(95 * 0.9 ** i) + 30 for i in range(32)]},  # like a string
  {"levels": [level // 4 for level in CAR_LEVELS[0]]},
])
def test_ignores_other_long_tones(change):
  assert listen_for_long_tone(long_tone(**change)) == []


@pytest.mark.parametrize("beeps", [
  [(2, 0.5, 800)],
  [(2, 1.3, 800)],
  [(1, 6, 800)],
  [(2, 0.95, 720)],
  [(2, 0.95, 784)],  # G5
  [(2, 0.95, 831)],  # G#5
  [(2, 0.95, 900)],
  [(2, 0.95, 800), (2, 0.95, 1000)],  # music
  [(2, 0.4, 800), (2.55, 0.4, 800)],
])
def test_ignores_other_tones(beeps):
  assert listen_for_long_tone(sound(beeps)) == []


def test_no_long_tone_in_noise():
  assert listen_for_long_tone(sound([], seconds=30, noise=0.2)) == []


def test_only_logs_in_park(monkeypatch):
  events = []
  monkeypatch.setattr(beepd.cloudlog, "event", lambda name, **values: events.append((name, values)))
  test = beepd.BeepListener()
  samples = sound([(2 + i * PERIOD, 0.2, 2000) for i in range(3)])
  blocks = [samples[i:i + BLOCK] for i in range(0, len(samples), BLOCK)]
  for i, block in enumerate(blocks):
    test.update(block, False, 100 + i * 0.05)
  assert events == [] and test.beeps is None

  for i, block in enumerate(blocks):
    test.update(block, True, 100 + (i + 1) * 0.05)
  assert [name for name, _ in events] == ["beep test: parked"] + 3 * ["beep test: beep"] + ["beep test: three beeps"]
  for i, (_, beep) in enumerate(events[1:4]):
    assert beep["start"] == pytest.approx(102 + i * PERIOD, abs=0.06) and beep["duration"] == pytest.approx(0.2, abs=0.06)
    assert beep["frequency"] == pytest.approx(2000, abs=20) and beep["level"] == pytest.approx(0.05 / np.sqrt(2), rel=0.1)


def test_tells_when_the_long_tone_started(monkeypatch):
  monkeypatch.setattr(beepd.cloudlog, "event", lambda *args, **kwargs: None)
  samples = long_tone()
  for parked, expected in ((False, []), (True, [102])):
    listener = beepd.BeepListener()
    started = [listener.update(samples[i:i + BLOCK], parked, 100 + (i + BLOCK) / SAMPLE_RATE) for i in range(0, len(samples), BLOCK)]
    assert [t for t in started if t is not None] == pytest.approx(expected, abs=0.06)


def test_does_not_fill_the_log(monkeypatch):
  events = []
  monkeypatch.setattr(beepd.cloudlog, "event", lambda name, **values: events.append(name))
  monkeypatch.setattr(beepd, "MAX_BEEPS", 5)
  test = beepd.BeepListener()
  samples = sound([(0.5 + i * 0.5, 0.2, 2000) for i in range(14)])
  for i in range(0, len(samples), BLOCK):
    test.update(samples[i:i + BLOCK], True, i / SAMPLE_RATE)
  assert events.count("beep test: beep") == 5


def write_log(path, events):
  path.parent.mkdir(exist_ok=True)
  data = bytearray()
  for t, which, fill in events:
    msg = messaging.new_message(None if which == "logMessage" else which, 1 if which == "can" else None)
    msg.logMonoTime = int(t * 1e9)
    fill(msg)
    data += msg.to_bytes()
  path.write_bytes(zstd.compress(bytes(data)))


def car_state(gear, speed=0., door_open=False):
  def fill(msg):
    msg.carState.gearShifter, msg.carState.vEgo, msg.carState.doorOpen = gear, speed, door_open
  return "carState", fill


def driver(face):
  def fill(msg):
    msg.driverStateV2.leftDriverData.faceProb = face
  return "driverStateV2", fill


def doors(value):
  def fill(msg):
    frame = msg.can[0]
    frame.address, frame.src, frame.dat = 0x620, 0, bytes([0, 0, 0, 0, 0, value, 0, 0])
  return "can", fill


def message(text):
  def fill(msg):
    msg.logMessage = json.dumps({"msg": {"event": text}, "ctx": {"dongle_id": "secret"}})
  return "logMessage", fill


def test_collect(tmp_path):
  drive = [(i, *item) for i in range(10) for item in (car_state("drive", 20.), driver(0.1 if i == 3 else 0.9))]
  write_log(tmp_path / "a--0" / "qlog.zst", drive)
  write_log(tmp_path / "a--1" / "qlog.zst", drive)
  write_log(tmp_path / "a--2" / "qlog.zst", [(1, *car_state("park")), (2, *car_state("park", door_open=True)), (3, *car_state("park"))])
  write_log(tmp_path / "a--2" / "rlog.zst", [(1, *doors(0)), (2, *doors(0x20)), (3, *doors(0)), (3, *driver(0.02)),
                                             (4, *message("beep test: three beeps")), (5, *message("something else"))])
  (tmp_path / "b--0").mkdir()
  (tmp_path / "b--0" / "qlog.zst").write_bytes(b"damaged")

  items = {(item["route"], item["segment"], "details" in item): item for item in collect(tmp_path)}
  assert items["a", 0, False]["no_face"] == {0.3: 1, 0.5: 1, 0.7: 1} and items["a", 0, False]["driving"] == 10
  assert items["a", 2, False]["doors"] == 2 and items["a", 2, False]["parked"]
  assert [key for key in items if key[2]] == [("a", 2, True)]  # the others have no full log, or no door
  details = items["a", 2, True]["details"]
  assert details["doors"] == [[1, 0], [2, 8], [3, 0]] and details["faces"] == [[3, 0.02, 0]]
  assert details["beeps"] == [{"log_time": 4, "event": "beep test: three beeps"}]
  assert "secret" not in str(items)


def test_recorded_audio(tmp_path):
  def audio(samples):
    def fill(msg):
      msg.rawAudioData.data, msg.rawAudioData.sampleRate = samples.tobytes(), SAMPLE_RATE
    return "rawAudioData", fill

  # the three beeps go on in the next segment
  samples = sound([(2 + i * PERIOD, 0.2, 2000) for i in range(3)])
  events = [(100 + (i + BLOCK) / SAMPLE_RATE, *audio(samples[i:i + BLOCK])) for i in range(0, len(samples), BLOCK)]
  for number, part in enumerate((events[:50], events[50:])):
    write_log(tmp_path / f"a--{number}" / "qlog.zst", [(1, *car_state("park")), (2, *car_state("park", door_open=True))])
    write_log(tmp_path / f"a--{number}" / "rlog.zst", [(part[0][0], *car_state("park")), *part])
  beeps = [beep for item in collect(tmp_path) if "details" in item for beep in item["details"].get("recorded_beeps", [])]
  assert [beep["event"] for beep in beeps] == 3 * ["beep"] + ["three beeps"]
  assert [beep["start"] for beep in beeps[:3]] == pytest.approx([102, 103.13, 104.26], abs=0.06)

  write_log(tmp_path / "a--1" / "rlog.zst", [(102.5, *car_state("drive")), *events[50:]])
  write_log(tmp_path / "a--0" / "rlog.zst", [(100, *car_state("drive")), *events[:50]])
  assert not any(item.get("details", {}).get("recorded_beeps") for item in collect(tmp_path))
