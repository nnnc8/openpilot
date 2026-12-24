import json
import threading
import time

import pytest

import cereal.messaging as messaging
from opendbc.car.can_definitions import CanData
from opendbc.car.structs import CarParams
from opendbc.safety.tests.libsafety import libsafety_py
from openpilot.common.params import Params
from openpilot.selfdrive.car import key_probe
from openpilot.selfdrive.car.card import can_comm_callbacks
from openpilot.selfdrive.car.key_probe import BODY, METER, REQUESTS, SMART_KEY, KeyProbe
from openpilot.selfdrive.pandad import can_list_to_can_capnp

PARKED = bytes(8)
STILL = key_probe.STANDSTILL_RAW.to_bytes(2, "big") * 4


class FakeCar:
  """Answers like the ECUs behind the gateway, 10 ms per step"""
  def __init__(self, values, silent=()):
    self.time = 100.
    self.values, self.silent = values, silent
    self.sent: list[CanData] = []
    self.queue: list[CanData] = []
    self.rest: list[bytes] = []
    self.gear, self.wheels = PARKED, STILL
    self.allowed = True
    self.on_step = lambda t: None

  def now(self):
    return self.time

  def recv(self, wait_for_one=False):
    self.time += 0.01
    self.on_step(self.time - 100.)
    messages = [CanData(0x127, self.gear, 0), CanData(0xAA, self.wheels, 0), *self.queue]
    self.queue = []
    return [messages]

  def answer(self, dat, address=0x758):
    self.queue.append(CanData(address, dat.ljust(8, b"\x00"), 0))

  def send(self, messages):
    self.sent += messages
    for address, dat, bus in messages:
      assert (bus, len(dat)) == (0, 8)
      # the meter has an address of its own, without the byte in front
      target = (address, dat[0]) if address == 0x750 else (address, None)
      assert target in key_probe.TARGETS
      prefix = dat[:1] if address == 0x750 else b""
      dat = dat[len(prefix):]
      size = 7 - len(prefix)  # of the data in a frame

      def answer(frame, prefix=prefix, address=address):
        self.answer(prefix + frame, address + 8)

      if dat[0] == 0x30:
        for frame in self.rest:
          answer(frame)
        continue
      request = dat[1:1 + dat[0]]
      if target in self.silent:
        continue
      value = self.values.get((target, request))
      if value is None:
        # KWP only, like the body ECU of the car
        answer(bytes([3, 0x7F, request[0], 0x12 if request[0] == 0x21 else 0x11]))
        continue
      full = bytes([request[0] + 0x40]) + request[1:] + value
      if len(full) <= size:
        answer(bytes([len(full)]) + full)
      else:
        answer(bytes([0x10, len(full)]) + full[:size - 1])
        rest = full[size - 1:]
        self.rest = [bytes([0x20 | n + 1]) + rest[k:k + size] for n, k in enumerate(range(0, len(rest), size))]


@pytest.fixture
def probe(tmp_path):
  def make(fake):
    states = []
    result = KeyProbe(fake.recv, fake.send, lambda: fake.allowed, states.append, tmp_path / "key" / "result.json", fake.now)
    end = result.run()
    return end, json.loads(result.path.read_text()), states
  return make


def test_finds_the_value_that_changes(probe):
  fake = FakeCar({(SMART_KEY, b"\x21\xa1"): b"\x01", (BODY, b"\x21\xa3"): b"0123456789",
                  (SMART_KEY, b"\x21\xb4"): b"\x00", (METER, b"\x21\x10"): b"0123456789"})

  def leave(t):
    if t > 200:
      fake.values[SMART_KEY, b"\x21\xa1"] = b"\x00"
      fake.queue += [CanData(0x620, b"\x00\x00\x00\x00\x00\x20\x00\x00", 0), CanData(0x758, b"\x40\x02\x70\x11\x00\x00\x00\x00", 0)]
  fake.on_step = leave
  end, data, states = probe(fake)
  assert end == "done"
  assert data["ecus"] == {"smart_key": {"21": "2 values"}, "body": {"21": "1 values"}, "meter": {"21": "1 values", "22": "not_supported"}}
  assert [entry[1:] for entry in data["first"]] == [["smart_key", "21a1", "01"], ["smart_key", "21b4", "00"],
                                                    ["body", "21a3", b"0123456789".hex()], ["meter", "2110", b"0123456789".hex()]]
  assert [entry[1:4] for entry in data["changes"]] == [["smart_key", "21a1", "00"]]
  changed, before = data["changes"][0][0], data["changes"][0][4]
  assert before <= 200 < changed < before + 0.5
  assert [entry[1] for entry in data["doors"]] == [{"open": 8}]
  assert [s["phase"] for s in states[:2]] == ["scan", "watch"] and states[-1] == {"phase": "done", "during": "watch"}


def test_only_reads(probe):
  fake = FakeCar({(SMART_KEY, b"\x21\xa1"): b"0123456789"})
  probe(fake)
  safety = libsafety_py.libsafety
  safety.set_safety_hooks(CarParams.SafetyModel.elm327, 1)
  safety.init_tests()
  for address, dat, bus in fake.sent:
    frame = dat if address == 0x7C0 else dat[1:]
    assert frame[0] == 0x30 or (frame[0], frame[1]) in ((2, 0x21), (3, 0x22))
    assert safety.safety_tx_hook(libsafety_py.make_CANPacket(address, bus, dat))
  assert all(request[0] in (0x21, 0x22) for services in REQUESTS.values() for requests in services.values() for request in requests)
  with pytest.raises(ValueError):
    KeyProbe(fake.recv, fake.send, lambda: True, lambda s: None, None, fake.now).ask(BODY, b"\x30\x11\x00\x80")


def test_short_change_is_seen(probe):
  """Every value that the car has, and the main one is only different for a quarter of a second"""
  fake = FakeCar({(target, request): b"\x01" for target, services in REQUESTS.items() for request in services.get(0x21, [])[:40]})

  def blink(t):
    fake.values[SMART_KEY, b"\x21\xa1"] = b"\x81" if 100 < t < 100.25 else b"\x01"
  fake.on_step = blink
  _, data, _ = probe(fake)
  assert [entry[1:4] for entry in data["changes"]] == [["smart_key", "21a1", "81"], ["smart_key", "21a1", "01"]]


def test_no_answer(probe):
  fake = FakeCar({}, silent=set(key_probe.TARGETS))
  end, data, _ = probe(fake)
  assert end == "no_answer" and data["ecus"]["smart_key"] == {"21": "silent"}


@pytest.mark.parametrize("change, result", [
  ({"gear": b"\x00\x00\x00\x00\x00\x30\x00\x00"}, "not_parked"),
  ({"wheels": (key_probe.STANDSTILL_RAW + 200).to_bytes(2, "big") * 4}, "not_parked"),
  ({"gear": b""}, "not_parked"),
  ({"allowed": False}, "blocked"),
])
@pytest.mark.parametrize("when", [0, 5, 100])
def test_stops(probe, change, result, when):
  fake = FakeCar({(SMART_KEY, b"\x21\xa1"): b"\x01"})
  sent = []

  def step(t):
    if t > when:
      sent.append(len(fake.sent))
      fake.__dict__.update(change)
  fake.on_step = step
  end, data, _ = probe(fake)
  assert end == data["end"] == result
  assert len(fake.sent) - sent[0] <= 20  # at most half a second, when the car says nothing anymore
  if when == 0:
    assert not fake.sent


DRIVE = {"gear": b"\x00\x00\x00\x00\x00\x30\x00\x00"}
ROLLING = {"wheels": (key_probe.STANDSTILL_RAW + 200).to_bytes(2, "big") * 4}


class SlowCar(FakeCar):
  """Never finishes an answer: it keeps asking for more time, or it has 4095 bytes to say"""
  def __init__(self, long_answer):
    super().__init__({})
    self.long_answer = long_answer
    self.next_frame, self.index = 0., 0
    self.on_step = self.step
    self.change: dict = {}
    self.change_at: float | None = None
    self.sent_before = 0

  def send(self, messages):
    self.sent += messages
    for _, dat, _ in messages:
      if dat[1] != 0x30:
        self.target, self.index = dat[:1], 0
        self.next_frame = self.time + 0.05

  def step(self, t):
    if self.change_at is not None and t > self.change_at:
      self.sent_before = len(self.sent)
      self.__dict__.update(self.change)
      self.change_at = None
    if self.sent and self.time >= self.next_frame:
      if not self.long_answer:
        self.answer(self.target + b"\x03\x7f\x21\x78")
        self.next_frame = self.time + 0.5
      else:
        first = self.index == 0
        self.answer(self.target + (b"\x1f\xff\x61\x01\x00\x00\x00" if first else bytes([0x20 | self.index % 16]) + bytes(6)))
        self.index += 1
        self.next_frame = self.time + 0.09


@pytest.mark.parametrize("long_answer", [False, True])
def test_answers_that_never_end(probe, long_answer):
  fake = SlowCar(long_answer)
  end, _, _ = probe(fake)
  assert end == "no_answer"
  assert fake.time - 100 < key_probe.MAX_SCAN_TIME + key_probe.MAX_ANSWER_TIME + 1
  questions = [i for i, msg in enumerate(fake.sent) if msg.dat[1] != 0x30]
  assert len(questions) >= 6  # it went on with the next one


@pytest.mark.parametrize("long_answer", [False, True])
@pytest.mark.parametrize("change", [DRIVE, ROLLING])
@pytest.mark.parametrize("when", [0.05, 1., 5.])  # 0.05 is before the first frame of a long answer
def test_stops_during_an_answer(probe, long_answer, change, when):
  fake = SlowCar(long_answer)
  fake.change, fake.change_at = change, when
  end, _, _ = probe(fake)
  assert end == "not_parked"
  assert fake.time - 100 < when + 0.05
  assert len(fake.sent) == fake.sent_before


def test_time_limit(probe, monkeypatch):
  monkeypatch.setattr(key_probe, "MAX_TIME", 20.)
  fake = FakeCar({(SMART_KEY, b"\x21\xa1"): b"\x01"})
  end, _, _ = probe(fake)
  assert end == "timeout" and fake.time - 100 < 20.1


def test_already_moving(probe):
  fake = FakeCar({})
  fake.__dict__.update(ROLLING)
  end, _, _ = probe(fake)
  assert end == "not_parked" and fake.time - 100 < 0.1 and not fake.sent


def test_request_counts_once():
  params = Params()
  assert not key_probe.is_requested(params)
  params.put("KeyProbeRequest", time.monotonic())
  assert key_probe.is_requested(params) and not key_probe.is_requested(params)
  params.put("KeyProbeRequest", time.monotonic() - key_probe.REQUEST_TIMEOUT - 1)
  assert not key_probe.is_requested(params)


def test_never_keeps_openpilot_from_starting(monkeypatch):
  def fail(**kwargs):
    raise RuntimeError
  key_probe.run(Params(), fail, fail, None)
  assert Params().get("KeyProbeState") == {"phase": "failed"}


def test_with_real_messages(monkeypatch, tmp_path):
  """The way card starts it, with the messages of pandad"""
  monkeypatch.setattr(key_probe, "REQUESTS", {target: {0x21: [b"\x21\xa1"]} for target in key_probe.TARGETS})
  monkeypatch.setattr(key_probe, "WATCH_TIME", 1.)
  monkeypatch.setattr(key_probe, "result_path", lambda: tmp_path / "result.json")
  fake = FakeCar({(SMART_KEY, b"\x21\xa1"): b"\x01"})
  pm = messaging.PubMaster(["can", "pandaStates", "sendcan"])
  sendcan = messaging.sub_sock("sendcan", timeout=0)
  can_recv, can_send = can_comm_callbacks(messaging.sub_sock("can", timeout=20), pm.sock["sendcan"])
  sm = messaging.SubMaster(["pandaStates"])
  done = threading.Event()

  def pandad():
    while not done.is_set():
      panda_states = messaging.new_message("pandaStates", 1)
      panda_states.pandaStates[0].safetyModel = "elm327"
      pm.send("pandaStates", panda_states)
      for msg in messaging.drain_sock(sendcan):
        fake.send([CanData(c.address, c.dat, c.src) for c in msg.sendcan])
      pm.send("can", messaging.log_from_bytes(can_list_to_can_capnp(fake.recv()[0])).as_builder())
      time.sleep(0.01)
  thread = threading.Thread(target=pandad)
  thread.start()
  try:
    key_probe.run(Params(), can_recv, can_send, sm)
  finally:
    done.set()
    thread.join()
  assert Params().get("KeyProbeState") == {"phase": "done", "during": "watch"}
  assert json.loads((tmp_path / "result.json").read_text())["first"][0][1:] == ["smart_key", "21a1", "01"]
