import pytest

from cereal import car
from openpilot.common.params import Params
from openpilot.selfdrive.selfdrived.steering_pause import SteeringPause


def press(button='lkas', gear='drive', can_valid=True):
  return car.CarState.new_message(gearShifter=gear, canValid=can_valid, buttonEvents=[{"type": button, "pressed": True},
                                                                                      {"type": button, "pressed": False}]).as_reader()


@pytest.fixture(autouse=True)
def settings():
  params = Params()
  params.put_bool("LkasButtonPause", True)
  return params


def test_toggles():
  pause = SteeringPause()
  states = []
  for _ in range(4):
    assert pause.update(press())
    assert not pause.update(car.CarState.new_message(gearShifter='drive', canValid=True).as_reader())
    states.append(pause.paused)
  assert states == [True, False, True, False]


def test_every_drive_starts_with_the_steering_on():
  pause = SteeringPause()
  pause.update(press())
  assert pause.paused and not SteeringPause().paused


@pytest.mark.parametrize("CS", [press('gapAdjustCruise'), press(gear='park'), press(gear='reverse'), press(can_valid=False)])
def test_ignored(CS):
  pause = SteeringPause()
  assert not pause.update(CS) and not pause.paused


def test_off_by_default(settings):
  settings.remove("LkasButtonPause")
  pause = SteeringPause()
  assert not pause.update(press()) and not pause.paused
