import math
from statistics import median

from cereal import car
from openpilot.common.params import Params
from openpilot.common.realtime import DT_CTRL
from openpilot.common.swaglog import cloudlog

GearShifter = car.CarState.GearShifter

DATA_PARAM = "TireAlignmentData"

MIN_ANGLE_SPEED = 11.  # m/s, paramsd learns little about the straight-ahead angle in slow traffic
MIN_GPS_SPEED = 15.  # m/s
MAX_ACCEL = 0.5  # m/s^2, the GPS speed is a bit late
MAX_GPS_ERROR = 0.5  # m/s, what the receiver says about itself
MAX_GPS_AGE = 0.3  # s

SAMPLE_FRAMES = round(1. / DT_CTRL)
BLOCK = 60  # samples, so a minute of usable driving

MIN_DRIVES = 3  # before anything is compared
KEEP_DRIVES = 8  # slow changes, like worn tires and the seasons, become the usual value
KEEP_CHANGE = 10  # drives, for how long the settings mention it
SAME_CAUSE = 2  # drives, new tires can show up in one value first

SHOWS = 2  # the car may be turned off right after the first time
SHOW_TIME = 10.  # s
SEEN_TIME = 3.  # s


class Measurement:
  """One value for every drive, compared with the drives before"""
  def __init__(self, limit: float, min_blocks: int, window: int, max_spread: float, saved):
    self.limit = limit
    self.min_blocks = min_blocks
    self.window = window
    self.max_spread = max_spread

    saved = saved if isinstance(saved, dict) else {}
    self.drives = [float(x) for x in saved.get("drives", []) if math.isfinite(x)][-KEEP_DRIVES:]
    self.suspect = self.finite(saved.get("suspect"))
    self.value: float | None = None

    self.samples: list[float] = []
    self.blocks: list[float] = []

    # there is no time to finish a drive, because the power is cut when the car is turned off
    last = self.finite(saved.get("last"))
    self.is_new_drive = last is not None
    if last is not None:
      if self.differs(last):
        self.suspect = last
      else:
        self.drives = [*self.drives, last][-KEEP_DRIVES:]
        self.suspect = None

  @staticmethod
  def finite(value) -> float | None:
    return float(value) if value is not None and math.isfinite(value) else None

  @property
  def usual(self) -> float | None:
    return median(self.drives) if len(self.drives) >= MIN_DRIVES else None

  def add(self, sample: float) -> bool:
    """Returns True when there is a new value for this drive"""
    if not math.isfinite(sample):
      return False
    self.samples.append(sample)
    if len(self.samples) < BLOCK:
      return False
    self.blocks = [*self.blocks, median(self.samples)][-max(self.window, self.min_blocks):]
    self.samples = []

    recent = self.blocks[-self.window:]
    if len(self.blocks) < self.min_blocks or max(recent) - min(recent) > self.max_spread:
      return False  # still learning
    self.value = median(recent)
    return True

  def differs(self, value: float | None) -> bool:
    return value is not None and self.usual is not None and abs(value - self.usual) >= self.limit

  @property
  def is_sure(self) -> bool:
    """Wind, a sloping road or a bad GPS signal can fool a single drive, but not that much, or twice in the same way"""
    if self.value is None or not self.differs(self.value):
      return False
    return abs(self.value - self.usual) >= 2 * self.limit or (self.suspect is not None and abs(self.value - self.suspect) < self.limit)  # type: ignore[operator]

  def accept(self) -> tuple[float, float]:
    """The new value becomes the usual one"""
    change = (self.usual, self.value)
    self.drives = []
    self.suspect = None
    return change  # type: ignore[return-value]

  def save(self) -> dict:
    return {"drives": self.drives, "suspect": self.suspect, "last": self.value}


class TireCheck:
  """
  Tells the driver when the steering wheel is at another angle while driving straight, or the wheels turn faster or slower
  compared to the GPS speed than in the drives before. That is a different alignment, or tires of another size.

  It can't measure the tire pressure. By estimate, a tire that lost a quarter of it turns half a percent faster at most, and
  only the average of the four wheels is known here. It never controls the car.
  """
  def __init__(self, params: Params | None = None):
    self.params = params or Params()
    self.enabled = self.params.get_bool("TireAlignmentCheck")
    self.frame = 0
    self.show_time = 0.
    self.was_shown = False
    if self.enabled:
      try:
        self.load(self.params.get(DATA_PARAM))
      except Exception:
        cloudlog.exception("tire check: starting over")
        self.load(None)

  def load(self, saved) -> None:
    saved = saved if isinstance(saved, dict) else {}
    # degrees at the steering wheel. on recorded drives it moved by up to 0.8 in half an hour
    self.angle = Measurement(1., 6, 4, 0.4, saved.get("angle"))
    # percent. on recorded drives a minute was up to 0.3 off, and more when the GPS signal was bad
    self.speed = Measurement(0.8, 4, 10, math.inf, saved.get("speed"))

    self.change: dict | None = None
    if (change := saved.get("change")) is not None:
      self.change = {"angle": self.pair(change["angle"]), "speed": self.pair(change["speed"]), "shown": int(change["shown"]),
                     "drives": int(change["drives"]) + int(self.angle.is_new_drive or self.speed.is_new_drive)}
      if self.change["drives"] > KEEP_CHANGE:
        self.change = None

  @staticmethod
  def pair(values) -> list[float] | None:
    return None if values is None else [float(values[0]), float(values[1])]

  def update(self, CS, sm, gps_service: str) -> bool:
    """Returns True while the driver should be told, which is only in park"""
    if not self.enabled:
      return False
    try:
      self.frame += 1
      if self.frame % SAMPLE_FRAMES == 0:
        self.measure(CS, sm, gps_service)
      return self.show(CS)
    except Exception:
      # nobody needs this to drive
      cloudlog.exception("tire check failed")
      self.enabled = False
      return False

  def measure(self, CS, sm, gps_service: str) -> None:
    if not CS.canValid:
      return

    new_value = False
    lp = sm['liveParameters']
    if CS.vEgo > MIN_ANGLE_SPEED and sm.all_checks(['liveParameters']) and lp.valid:
      new_value |= self.angle.add(lp.angleOffsetAverageDeg)

    gps = sm[gps_service]
    has_gps = sm.seen[gps_service] and (sm.frame - sm.recv_frame[gps_service]) * DT_CTRL < MAX_GPS_AGE
    if has_gps and gps.hasFix and gps.speedAccuracy < MAX_GPS_ERROR and min(CS.vEgo, gps.speed) > MIN_GPS_SPEED and abs(CS.aEgo) < MAX_ACCEL:
      new_value |= self.speed.add((CS.vEgo / gps.speed - 1.) * 100.)

    if new_value:
      self.compare()
      self.save()

  def compare(self) -> None:
    for name, m in (("angle", self.angle), ("speed", self.speed)):
      if self.change is not None and self.change["drives"] == 0 and self.change[name] is not None and m.value is not None:
        self.change[name][1] = m.value  # it was still learning

    both = self.angle.differs(self.angle.value) and self.speed.differs(self.speed.value)
    changed = {name: list(m.accept()) for name, m in (("angle", self.angle), ("speed", self.speed)) if both or m.is_sure}
    if not changed:
      return

    cloudlog.event("tire check: changed", **changed)
    known = self.change is not None and self.change["drives"] <= SAME_CAUSE and all(self.change[name] is None for name in changed)
    if known:
      self.change |= changed  # type: ignore[operator]
    else:
      self.change = {"angle": None, "speed": None, "shown": 0, "drives": 0} | changed
      self.show_time = 0.
      self.was_shown = False

  def show(self, CS) -> bool:
    if self.change is None or self.was_shown or (self.show_time == 0. and self.change["shown"] >= SHOWS):
      return False

    if CS.gearShifter != GearShifter.park or not CS.standstill:
      self.was_shown = self.show_time >= SEEN_TIME
      self.show_time = 0.
      return False

    before = self.show_time
    self.show_time += DT_CTRL
    if before < SEEN_TIME <= self.show_time:
      self.change["shown"] += 1
      self.save()
    self.was_shown = self.show_time > SHOW_TIME
    return not self.was_shown

  def save(self) -> None:
    self.params.put_nonblocking(DATA_PARAM, {"angle": self.angle.save(), "speed": self.speed.save(), "change": self.change,
                                             "text": self.describe(), "change_text": self.describe_change()})

  def describe(self) -> str:
    """For the settings on the device and in the web page"""
    angle, speed = (m.value if m.value is not None else m.drives[-1] if m.drives else None for m in (self.angle, self.speed))
    parts = []
    if angle is not None:
      parts.append(f"直走時方向盤角度 {angle:+.1f} 度")
    if speed is not None:
      parts.append(f"輪速比 GPS {'快' if speed >= 0 else '慢'} {abs(speed):.1f}%")
    return "，".join(parts)

  def describe_change(self) -> str:
    if self.change is None:
      return ""
    parts = []
    if self.change["angle"] is not None:
      parts.append("直走時方向盤角度從 {:+.1f} 變成 {:+.1f} 度".format(*self.change["angle"]))
    if self.change["speed"] is not None:
      parts.append("輪速和 GPS 的差從 {:+.1f}% 變成 {:+.1f}%".format(*self.change["speed"]))
    return "，".join(parts)
