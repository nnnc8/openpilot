import json
import random
import time

import pytest

from cereal import car, log
from openpilot.common.params import Params
from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD
from openpilot.selfdrive.selfdrived.tire_check import DATA_PARAM, SAMPLE_FRAMES, SEEN_TIME, SHOW_TIME, SHOWS, TireCheck

EventName = log.OnroadEvent.EventName
GPS = "gpsLocationExternal"

# his car: before and after other tires (225/45R17 to 215/45R17) and a wheel alignment
BEFORE = (-1.6, -1.2)
AFTER = (0.75, 0.4)


class MemoryParams:
  """Only keeps what was written, like the comma three when the power is cut"""
  def __init__(self, enabled=True, data=None):
    self.enabled = enabled
    self.data = data
    self.writes = 0

  def get_bool(self, key):
    assert key == "TireAlignmentCheck"
    return self.enabled

  def get(self, key):
    assert key == DATA_PARAM
    return None if self.data is None else json.loads(self.data)

  def put_nonblocking(self, key, value):
    assert key == DATA_PARAM
    self.data = json.dumps(value)
    self.writes += 1


class FakeSM(dict):
  def __init__(self):
    super().__init__(liveParameters=log.LiveParametersData.new_message(), **{GPS: log.GpsLocationData.new_message()})
    self.frame = 0
    self.seen = {GPS: False}
    self.recv_frame = {GPS: 0}
    self.valid = True

  def all_checks(self, services):
    assert services == ['liveParameters']
    return self.valid


def car_state(v=25., a=0., gear="drive", valid=True):
  return car.CarState.new_message(vEgo=v, aEgo=a, gearShifter=gear, standstill=v == 0., canValid=valid).as_reader()


class Car:
  def __init__(self, params=None):
    self.params = params or MemoryParams()
    self.start()

  def start(self):
    """also what is left after the power was cut"""
    self.check = TireCheck(self.params)
    self.sm = FakeSM()
    self.random = random.Random(0)

  def drive(self, angle, speed, minutes=20, v=25., accuracy=0.2, gps=True, valid=True, a=0., noise=1.):
    """angle in degrees, speed in percent compared to the GPS"""
    CS = car_state(v, a)
    for _ in range(int(minutes * 60)):
      self.sm.frame += SAMPLE_FRAMES
      self.sm['liveParameters'] = log.LiveParametersData.new_message(angleOffsetAverageDeg=angle + noise * self.random.uniform(-.2, .2), valid=valid)
      self.sm[GPS] = log.GpsLocationData.new_message(speed=v / (1 + speed / 100) * (1 + noise * self.random.gauss(0, .01)), speedAccuracy=accuracy, hasFix=gps)
      self.sm.seen[GPS] = True
      self.sm.recv_frame[GPS] = self.sm.frame - 5
      self.check.frame += SAMPLE_FRAMES - 1
      assert not self.check.update(CS, self.sm, GPS), "nothing is shown while driving"
    return self

  def park(self, seconds=20.):
    """for how long the driver is told"""
    CS = car_state(0., gear="park")
    return sum(self.check.update(CS, self.sm, GPS) for _ in range(round(seconds * 100))) / 100

  def trips(self, n, *args, **kwargs):
    told = []
    for _ in range(n):
      self.start()
      told.append(self.drive(*args, **kwargs).park() > 0)
    return told


def test_off_by_default():
  assert not TireCheck(Params()).enabled
  off = Car(MemoryParams(enabled=False))
  assert off.trips(4, *BEFORE) + off.trips(3, *AFTER) == [False] * 7
  assert off.params.writes == 0


def test_new_tires_and_alignment():
  mine = Car()
  assert not any(mine.trips(5, *BEFORE, noise=0.))
  assert mine.trips(4, *AFTER, noise=0.) == [True] * SHOWS + [False] * 2
  data = json.loads(mine.params.data)
  assert data["change_text"] == "直走時方向盤角度從 -1.6 變成 +0.8 度，輪速和 GPS 的差從 -1.2% 變成 +0.4%"
  assert data["text"] == "直走時方向盤角度 +0.8 度，輪速比 GPS 快 0.4%"
  # and it's the usual value from now on
  assert not any(mine.trips(12, *AFTER))
  assert json.loads(mine.params.data)["change_text"] == ""


@pytest.mark.parametrize("after, trips_until_told", [
  ((-1.6 + 2.3, -1.2), 1),  # a hard hit
  ((-1.6 - 2.3, -1.2), 1),
  ((-1.6 + 1.3, -1.2), 2),  # smaller changes have to come back in the next drive
  ((-1.6 - 1.3, -1.2), 2),
  ((-1.6, -1.2 + 1.1), 2),
  ((-1.6, -1.2 - 1.1), 2),
  ((-1.6 + 1.3, -1.2 + 1.1), 1),  # unless both changed
  ((-1.6 + .6, -1.2), None),
  ((-1.6, -1.2 + .5), None),  # by estimate, all four tires with a quarter less pressure
])
def test_when_it_tells(after, trips_until_told):
  mine = Car()
  assert not any(mine.trips(5, *BEFORE))
  told = mine.trips(5, *after)
  assert (told.index(True) + 1 if any(told) else None) == trips_until_told


def test_one_strange_drive_is_not_enough():
  mine = Car()
  mine.trips(5, *BEFORE)
  for strange in ((-.3, -1.2), (-2.9, -1.2), (-1.6, -.1), (-.3, -1.2)):  # in another direction is something else, too
    assert not any(mine.trips(1, *strange))
    if strange[0] == -2.9:
      assert not any(mine.trips(1, *BEFORE))


def test_needs_some_drives_first():
  assert not any(Car().trips(2, *AFTER))
  mine = Car()
  assert not any(mine.trips(1, *BEFORE) + mine.trips(4, *AFTER))


def test_slow_changes_become_usual():
  mine = Car()
  assert not any(told for i in range(60) for told in mine.trips(1, i * .05, i * .03))


def test_changes_again():
  mine = Car()
  mine.trips(5, *BEFORE)
  assert mine.trips(4, *AFTER) == [True, True, False, False]
  assert mine.trips(3, *BEFORE) == [True, True, False]


def test_other_value_follows_later():
  """the first drive with new tires was too slow for the GPS speed"""
  mine = Car()
  mine.trips(5, *BEFORE)
  assert mine.trips(1, *AFTER, v=13.) == [True]
  assert "GPS" not in json.loads(mine.params.data)["change_text"]
  assert mine.trips(3, *AFTER) == [True, False, False]
  assert json.loads(mine.params.data)["change_text"].count("變成") == 2


@pytest.mark.parametrize("wrong", [
  {"v": 8.}, {"minutes": 3}, {"valid": False, "gps": False}, {"valid": False, "accuracy": .8}, {"valid": False, "a": 1.}, {"valid": False, "v": 14.},
])
def test_ignores_what_it_cannot_measure(wrong):
  mine = Car()
  mine.trips(5, *BEFORE)
  before = json.loads(mine.params.data)["angle"]
  assert not any(mine.trips(3, *AFTER, **wrong))
  assert mine.check.angle.value is None and mine.check.speed.value is None
  assert before["drives"] == json.loads(mine.params.data)["angle"]["drives"]


def test_waits_until_the_angle_is_learned():
  mine = Car()
  mine.trips(5, *BEFORE)
  mine.start()
  for i in range(10):
    mine.drive(-1.6 + .3 * i, BEFORE[1], minutes=1, noise=0.)
    assert mine.check.angle.value is None


def test_showing():
  mine = Car()
  mine.trips(5, *BEFORE)
  mine.start()
  mine.drive(*AFTER)
  # the power is cut before anyone could read it, that's not enough
  assert mine.park(SEEN_TIME - 1.) == pytest.approx(SEEN_TIME - 1.)
  for _ in range(SHOWS):
    mine.start()
    assert mine.park(2 * SHOW_TIME) == pytest.approx(SHOW_TIME, abs=.05)
    mine.drive(*AFTER, minutes=1)
    assert mine.park() == 0., "once per drive"
  mine.start()
  assert mine.park() == 0.


@pytest.mark.parametrize("data", ['3', '[]', '{}', '{"angle": 3}', '{"angle": {"drives": ["x"]}}', '{"angle": {"drives": [null]}}', '{"change": {}}',
                                  '{"angle": {"drives": [NaN, -1.6, -1.6, -1.6], "suspect": NaN, "last": Infinity}}', '{"change": {"angle": [1], "speed": null, "shown": 0, "drives": 0}}'])
def test_damaged_data(data):
  mine = Car(MemoryParams(data=data))
  assert mine.check.enabled
  assert not any(mine.trips(3, *BEFORE))
  assert json.loads(mine.params.data)["angle"]["last"] == pytest.approx(-1.6, abs=.1)


def test_stops_by_itself_after_an_error(mocker):
  mine = Car()
  mocker.patch.object(mine.check, "measure", side_effect=ZeroDivisionError)
  assert not mine.drive(*BEFORE, minutes=1).check.enabled


def test_writes_little():
  mine = Car()
  mine.drive(*BEFORE, minutes=60)
  assert 50 < mine.params.writes < 125


@pytest.mark.parametrize("enabled", [True, False])
def test_event(enabled):
  params = Params()
  params.put_bool("TireAlignmentCheck", enabled)
  drives = {"drives": [-1.6] * 5, "suspect": None, "last": None}
  params.put(DATA_PARAM, {"angle": drives, "speed": {"drives": [], "suspect": None, "last": None},
                          "change": {"angle": [-1.6, .8], "speed": None, "shown": 0, "drives": 0}})
  selfdrived = SelfdriveD(CP=car.CarParams.new_message(brand='toyota', pcmCruise=True, openpilotLongitudinalControl=True).as_reader())
  selfdrived.initialized = True

  def seen(CS, seconds):
    n = 0
    for _ in range(round(seconds * 100)):
      selfdrived.update_events(CS)
      n += EventName.tireAlignmentChanged in selfdrived.events.names
    return n / 100

  assert seen(car_state(), 1.) == 0.
  assert seen(car_state(0.), 1.) == 0., "not at a red light"
  assert seen(car_state(0., gear="park"), 12.) == (pytest.approx(SHOW_TIME, abs=.05) if enabled else 0.)
  time.sleep(.2)  # it's written in the background
  assert params.get(DATA_PARAM)["change"]["shown"] == int(enabled)
