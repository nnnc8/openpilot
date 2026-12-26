import pytest

from cereal import car, log
from opendbc.car.toyota.values import CAR
from opendbc.car.car_helpers import interfaces
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.selfdrive.controls.controlsd import Controls
from openpilot.selfdrive.controls.lib.blinker_pause import BlinkerPause
from openpilot.selfdrive.controls.lib.desire_helper import LANE_CHANGE_ATL_SPEED_MIN, LANE_CHANGE_SPEED_MIN


def car_state(kph=30., left=False, right=False, angle=0., pressed=False):
  return car.CarState.new_message(vEgo=kph * CV.KPH_TO_MS, leftBlinker=left, rightBlinker=right, steeringAngleDeg=angle,
                                  steeringPressed=pressed, canValid=True, cruiseState={"available": True}, gearShifter='drive').as_reader()


@pytest.fixture(autouse=True)
def settings():
  params = Params()
  params.put_bool("BlinkerPauseSteering", True)
  params.put_bool("dp_atl", True)
  return params


def test_off_by_default(settings):
  settings.remove("BlinkerPauseSteering")
  assert not BlinkerPause().update(car_state(left=True))


@pytest.mark.parametrize("state, paused", [
  ({"left": True}, True), ({"right": True}, True), ({}, False),
  ({"left": True, "right": True}, False),  # hazard lights
  ({"left": True, "kph": 45}, False),
])
def test_when_it_pauses(state, paused):
  assert BlinkerPause().update(car_state(**state)) == paused


def test_never_releases_in_a_curve_without_the_driver():
  pause = BlinkerPause()
  assert not any(pause.update(car_state(right=True, angle=30)) for _ in range(500))
  assert pause.update(car_state(right=True, angle=30, pressed=True))


def test_stays_paused_through_the_turn_and_resumes_after_the_blinker():
  pause = BlinkerPause()
  pause.update(car_state(left=True))
  assert all(pause.update(car_state(kph=15, left=True, angle=300)) for _ in range(500))
  paused = [pause.update(car_state(kph=20)) for _ in range(200)]
  assert 95 <= sum(paused) <= 101 and not paused[-1]


def test_no_flicker_around_the_limit():
  pause = BlinkerPause()
  pause.update(car_state(kph=39, left=True))
  assert pause.update(car_state(kph=42, left=True))
  assert not pause.update(car_state(kph=44, left=True))
  assert not pause.update(car_state(kph=42, left=True))


@pytest.mark.parametrize("always_on, lane_change_speed", [(True, LANE_CHANGE_ATL_SPEED_MIN), (False, LANE_CHANGE_SPEED_MIN)])
def test_never_affects_a_lane_change(settings, always_on, lane_change_speed):
  settings.put_bool("dp_atl", always_on)
  pause = BlinkerPause()
  pause.update(car_state(kph=10, left=True))
  assert not pause.update(car_state(kph=lane_change_speed * CV.MS_TO_KPH, left=True))


def test_controlsd_releases_the_steering(settings):
  CP = interfaces[CAR.TOYOTA_COROLLA_TSS2].get_non_essential_params(CAR.TOYOTA_COROLLA_TSS2)
  settings.put("CarParams", CP.to_bytes())
  controls = Controls()
  controls.sm.alive['modelV2'] = True

  def lat_active(CS):
    controls.sm.data['carState'] = CS
    CC, _ = controls.state_control()
    return CC.latActive, controls.alka_active

  assert lat_active(car_state()) == (True, True)
  assert lat_active(car_state(left=True)) == (False, False)
  for _ in range(105):
    result = lat_active(car_state())
  assert result == (True, True)


def test_controlsd_follows_the_lane_keeping_button(settings):
  CP = interfaces[CAR.TOYOTA_COROLLA_TSS2].get_non_essential_params(CAR.TOYOTA_COROLLA_TSS2)
  settings.put("CarParams", CP.to_bytes())
  controls = Controls()
  controls.sm.alive['modelV2'] = True

  for names, steering in [([], True), (['steeringPaused'], False), (['leadDeparture'], True)]:
    controls.sm.data['carState'] = car_state(kph=90)
    controls.sm.data['selfdriveState'] = log.SelfdriveState.new_message(active=True, enabled=True).as_reader()
    controls.sm.data['onroadEvents'] = log.Event.new_message(onroadEvents=[{"name": n} for n in names]).as_reader().onroadEvents
    CC, _ = controls.state_control()
    assert CC.enabled and (CC.latActive, controls.alka_active) == (steering, steering)
