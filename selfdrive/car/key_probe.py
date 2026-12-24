"""
A test that is started by hand: does the car say whether the key is there, when it gets asked?

It only reads. It keeps asking for a few values while the driver walks away with the key, and the answers go to a file.

The first test in the car read everything from the smart key, body and power source ECUs. Nothing there stays different while the
key is gone, but every value was only read once in 4 to 8 s. So this one asks for fewer values, more often. It also looks for
values in the meter, which shows the warning.

This can't run next to openpilot. The panda only lets these questions through before it's told which car this is, so card does
this before anything else. The car drives like it does without openpilot until then, and card carries on right after it.
"""
import itertools
import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from cereal import car
from opendbc.car import uds
from opendbc.car.can_definitions import CanData, CanRecvCallable, CanSendCallable
from openpilot.common.file_helpers import atomic_write_in_dir
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.system.hardware.hw import Paths

BUS = 0
ANSWER_OFFSET = 8

# behind the gateway at 0x750, the first byte of every message says who it's for
Target = tuple[int, int | None]
SMART_KEY: Target = (0x750, 0xB5)
BODY: Target = (0x750, 0x40)
METER: Target = (0x7C0, None)
TARGETS = {SMART_KEY: "smart_key", BODY: "body", METER: "meter"}
ANSWER_ADDRS = {address + ANSWER_OFFSET for address, _ in TARGETS}

# the only two services that are used, both of them just read a value
READ_LOCAL_ID = 0x21  # KWP2000, one byte
READ_DATA_ID = 0x22  # UDS, two bytes
READS = (READ_LOCAL_ID, READ_DATA_ID)

# this one was on when the driver came back with the key and opened the door
MAIN_VALUE = (SMART_KEY, b"\x21\xa1")
# the rest of what the smart key ECU has, without its counters and its list of old events
SMART_KEY_VALUES = bytes.fromhex("1112131932606465666768a0b1b3b4b5b6b7c0c1c2c3c4c5c6d1d2d3d4d5e0e2")
BODY_VALUES = bytes.fromhex("a3aa")  # changed together with the door

REQUESTS: dict[Target, dict[int, list[bytes]]] = {
  SMART_KEY: {READ_LOCAL_ID: [MAIN_VALUE[1], *(bytes([READ_LOCAL_ID, i]) for i in SMART_KEY_VALUES)]},
  BODY: {READ_LOCAL_ID: [bytes([READ_LOCAL_ID, i]) for i in BODY_VALUES]},
  METER: {
    READ_LOCAL_ID: [bytes([READ_LOCAL_ID, i]) for i in range(0x100)],
    READ_DATA_ID: [bytes([READ_DATA_ID, high, low]) for high in (0x01, 0x10, 0x11, 0x12, 0x16) for low in range(0x100)],
  },
}
FIRST_READS = {READ_LOCAL_ID: b"\x21\x01", READ_DATA_ID: b"\x22\x10\x01"}

NEGATIVE = 0x7F
NOT_SUPPORTED = 0x11
PENDING = 0x78

ANSWER_TIMEOUT = 0.1  # s
PENDING_TIMEOUT = 1.
MAX_ANSWER_TIME = 3.  # also when the ECU keeps asking for more time, or has a lot to say
MIN_INTERVAL = 0.03  # s between two questions
MAX_SILENT = 10  # in a row, the ECU doesn't answer this service then
MAX_SCAN_TIME = 150.
WATCH_TIME = 240.
SAVE_INTERVAL = 5.  # the device loses power together with the car

REQUEST_TIMEOUT = 60.  # an old request must not start this later on
START_TIMEOUT = 10.
MAX_TIME = START_TIMEOUT + MAX_SCAN_TIME + WATCH_TIME + 20.  # openpilot can't start before this is over
STALE = 0.5

GEAR_ADDR = 0x127  # of the hybrid
WHEEL_SPEEDS_ADDR = 0xAA
DOORS_ADDR = 0x620
DOOR_LOCKS_ADDR = 0x638
STANDSTILL_RAW, MAX_SPEED_RAW = 6767, 50  # 0.01 km/h


class Stopped(Exception):
  pass


class CarWatch:
  """What is needed from the car, without carState, which doesn't exist yet"""
  def __init__(self, now: Callable[[], float]) -> None:
    self.now = now
    self.parked_at = self.still_at = -1e9
    self.moved = False
    self.doors: dict[str, Any] = {}

  def update(self, msg: CanData) -> bool:
    """Returns whether a door was opened, closed, locked or unlocked"""
    if msg.src != BUS or len(msg.dat) != 8:
      return False
    dat = msg.dat
    if msg.address == GEAR_ADDR:
      if dat[5] >> 4 == 0:
        self.parked_at = self.now()
      else:
        self.moved = True
    elif msg.address == WHEEL_SPEEDS_ADDR:
      if all(abs(int.from_bytes(dat[i:i + 2], "big") - STANDSTILL_RAW) <= MAX_SPEED_RAW for i in range(0, 8, 2)):
        self.still_at = self.now()
      else:
        self.moved = True
    elif msg.address in (DOORS_ADDR, DOOR_LOCKS_ADDR):
      before = dict(self.doors)
      if msg.address == DOORS_ADDR:
        self.doors["open"] = dat[5] >> 2 & 0xF
      else:
        self.doors["locked"] = not dat[2] & 0x10
      return before != self.doors
    return False

  def is_parked(self) -> bool:
    return not self.moved and self.now() - min(self.parked_at, self.still_at) < STALE


class KeyProbe:
  def __init__(self, can_recv: CanRecvCallable, can_send: CanSendCallable, can_ask: Callable[[], bool],
               report: Callable[[dict], None], path: Path, now: Callable[[], float] = time.monotonic) -> None:
    self.can_recv, self.can_send, self.can_ask = can_recv, can_send, can_ask
    self.report, self.path, self.now = report, path, now
    self.start = now()
    self.car = CarWatch(now)
    self.answers: list[CanData] = []
    self.last_sent = -1e9
    self.phase = "scan"
    self.values: dict[tuple[Target, bytes], bytes] = {}
    self.asked: dict[tuple[Target, bytes], float] = {}
    self.data: dict[str, Any] = {"version": 2, "ecus": {}, "first": [], "changes": [], "doors": [], "end": None}

  def elapsed(self) -> float:
    return round(self.now() - self.start, 2)

  def receive(self) -> None:
    for packet in self.can_recv(wait_for_one=True):
      for msg in packet:
        if self.car.update(msg):
          self.data["doors"].append([self.elapsed(), dict(self.car.doors)])
        if msg.src == BUS and msg.address in ANSWER_ADDRS:
          self.answers.append(msg)

  def check(self) -> None:
    if self.now() - self.start > MAX_TIME:
      raise Stopped("timeout")
    if not self.car.is_parked():
      raise Stopped("not_parked")
    if not self.can_ask():
      raise Stopped("blocked")

  def ask(self, target: Target, request: bytes) -> bytes | int | None:
    """Returns the value, the code of a refusal, or None when nobody answers"""
    if request[0] not in READS:
      raise ValueError("this only reads")
    while True:
      self.receive()
      if self.now() - self.last_sent >= MIN_INTERVAL:
        break
    self.check()
    address, sub_address = target

    def send(addr: int, dat: bytes, bus: int) -> None:
      self.can_send([CanData(addr, dat, bus)])

    def receive() -> list[tuple[int, bytes, int]]:
      # the module that locks the doors uses the same address, and other ECUs do too
      answers = [(msg.address, msg.dat, msg.src) for msg in self.answers
                 if msg.address == address + ANSWER_OFFSET and (sub_address is None or msg.dat[:1] == bytes([sub_address]))]
      self.answers.clear()
      return answers

    self.answers.clear()
    message = uds.IsoTpMessage(uds.CanClient(send, receive, address, address + ANSWER_OFFSET, BUS, sub_addr=sub_address), timeout=0, separation_time=0.01)
    message.send(request)
    self.last_sent = self.now()
    deadline = self.last_sent + ANSWER_TIMEOUT
    expected = bytes([request[0] + 0x40]) + request[1:]
    while self.now() < min(deadline, self.last_sent + MAX_ANSWER_TIME):
      self.receive()
      self.check()  # before the answer, since a long one gets a reply
      try:
        answer, in_progress = message.recv()
      except (AssertionError, IndexError):  # somebody else's answer in between
        return None
      if in_progress:
        deadline = self.now() + ANSWER_TIMEOUT
      if not answer:
        continue
      if answer.startswith(expected):
        return answer[len(expected):]
      if len(answer) >= 3 and answer[0] == NEGATIVE and answer[1] == request[0]:
        if answer[2] != PENDING:
          return answer[2]
        deadline = self.now() + PENDING_TIMEOUT
      message.rx_dat, message.rx_done = b"", False  # not for this question
    return None

  def scan(self, target: Target, end: float) -> None:
    services: dict[str, str] = {}
    self.data["ecus"][TARGETS[target]] = services
    for service, requests in REQUESTS[target].items():
      first = self.ask(target, FIRST_READS[service])
      if first is None:
        first = self.ask(target, FIRST_READS[service])
      if first is None or first == NOT_SUPPORTED:
        services[f"{service:02x}"] = "silent" if first is None else "not_supported"
        continue
      silent = found = 0
      services[f"{service:02x}"] = "incomplete"
      for request in requests:
        if self.now() > end:
          return
        value = self.ask(target, request)
        silent = silent + 1 if value is None else 0
        if silent >= MAX_SILENT:
          break
        if isinstance(value, bytes):
          found += 1
          self.values[target, request] = value
          self.data["first"].append([self.elapsed(), TARGETS[target], request.hex(), value.hex()])
      else:
        services[f"{service:02x}"] = f"{found} values"

  def watch(self) -> None:
    self.phase = "watch"
    self.data["watch_start"] = self.elapsed()
    end = self.now() + WATCH_TIME
    saved = -1e9
    # of every five questions, one is for the main value, three for the rest of the smart key ECU, and one for the others
    main = itertools.cycle([key for key in self.values if key == MAIN_VALUE])
    own = itertools.cycle([key for key in self.values if key[0] == SMART_KEY and key != MAIN_VALUE])
    others = itertools.cycle([key for key in self.values if key[0] != SMART_KEY])
    order = (key for values in itertools.cycle((main, own, own, own, others)) for key in itertools.islice(values, 1))
    questions = 0
    while self.now() < end:
      if self.now() - saved > SAVE_INTERVAL:
        saved = self.now()
        self.save()
        self.report({"phase": "watch", "left": round(end - self.now())})
      target, request = key = next(order)
      questions += 1
      value = self.ask(target, request)
      before, self.asked[key] = self.asked.get(key), self.elapsed()
      if isinstance(value, bytes) and value != self.values[target, request]:
        self.values[target, request] = value
        self.data["changes"].append([self.elapsed(), TARGETS[target], request.hex(), value.hex(), before])  # it changed after before
    self.data["questions"] = questions

  def save(self) -> None:
    self.path.parent.mkdir(parents=True, exist_ok=True)
    with atomic_write_in_dir(str(self.path), overwrite=True) as f:
      json.dump(self.data, f)

  def run(self) -> str:
    self.report({"phase": "scan"})
    try:
      while not (self.car.is_parked() and self.can_ask()):
        self.receive()
        if self.car.moved or self.now() - self.start > START_TIMEOUT:
          self.check()
      end = self.now() + MAX_SCAN_TIME
      for target in TARGETS:
        self.scan(target, end)
      if self.values:
        self.watch()
        self.data["end"] = "done"
      else:
        self.data["end"] = "no_answer"
    except Stopped as e:
      self.data["end"] = str(e)
    self.save()
    self.report({"phase": self.data["end"], "during": self.phase})
    return str(self.data["end"])


def result_path() -> Path:
  return Path(Paths.log_root()).parent / "key_probe" / "key_probe.json"


def is_requested(params: Params) -> bool:
  """Only counts once"""
  request = params.get("KeyProbeRequest")
  if request is None:
    return False
  params.remove("KeyProbeRequest")
  return bool(0 <= time.monotonic() - request < REQUEST_TIMEOUT)


def run(params: Params, can_recv: CanRecvCallable, can_send: CanSendCallable, sm) -> None:
  """Never raises, because openpilot has to start after this"""
  def can_ask() -> bool:
    sm.update(0)
    states = sm["pandaStates"]
    return len(states) > 0 and all(ps.safetyModel == car.CarParams.SafetyModel.elm327 for ps in states)

  cloudlog.warning("key probe: started")
  try:
    result = KeyProbe(can_recv, can_send, can_ask, lambda state: params.put("KeyProbeState", state), result_path()).run()
    cloudlog.warning(f"key probe: {result}")
  except Exception:
    cloudlog.exception("key probe: failed")
    params.put("KeyProbeState", {"phase": "failed"})
