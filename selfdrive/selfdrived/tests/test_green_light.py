import pytest

from cereal import car, log
from openpilot.common.params import Params
from openpilot.selfdrive.selfdrived.green_light import GreenLight
from openpilot.selfdrive.selfdrived.lead_departure import LeadDeparture
from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD
from openpilot.selfdrive.selfdrived.tests.test_lead_departure import WAIT as LEAD_WAIT, car_state, drive_off, lead

EventName = log.OnroadEvent.EventName


def model(path):
  return log.ModelDataV2.new_message(position={"x": [path * i / 32 for i in range(33)]}).as_reader()


STAY, GO = model(0.5), model(60.)
NO_LEAD = lead(status=False)
DRIVING = car_state(standstill=False, vEgo=12.)
WAIT = [STAY] * 400


@pytest.fixture(autouse=True)
def settings():
  params = Params()
  params.put_bool("GreenLightAlert", True)
  params.put_bool("LeadDepartureAlert", True)
  return params


def at_light():
  green = GreenLight()
  green.update(DRIVING, GO, NO_LEAD, True, False)
  return green


def count(green, models, CS=None, one_lead=NO_LEAD, valid=True, engaged=False):
  CS = CS or car_state()
  return sum(green.update(CS, m, one_lead, valid, engaged) for m in models)


def test_off_by_default(settings):
  settings.remove("GreenLightAlert")
  assert count(at_light(), WAIT + [GO] * 500) == 0


def test_alerts_once_per_stop():
  green = at_light()
  assert count(green, WAIT + [GO] * 500 + WAIT + [GO] * 500) == 1
  green.update(DRIVING, GO, NO_LEAD, True, False)
  assert count(green, WAIT + [GO] * 500) == 1


@pytest.mark.parametrize("models", [
  WAIT * 5,
  WAIT + ([GO] * 20 + [STAY] * 20) * 10,  # the plan flickers
  WAIT + [model(25.)] * 500,  # only plans to creep
  [STAY] * 200 + [GO] * 500,  # only a brief stop
  [GO] * 1000,  # the model never saw a reason to wait
  WAIT + [log.ModelDataV2.new_message().as_reader()] * 200,
])
def test_no_alert(models):
  assert count(at_light(), models) == 0


@pytest.mark.parametrize("CS", [car_state(standstill=False, vEgo=0.3), car_state(gas=True), car_state(gear='park'), car_state(gear='reverse')])
def test_no_alert_unless_waiting(CS):
  assert count(at_light(), WAIT + [GO] * 500, CS) == 0


def test_no_alert_without_valid_data():
  assert count(at_light(), WAIT + [GO] * 500, valid=False) == 0


@pytest.mark.parametrize("meters, expected", [(10, 1), (70, 0)])
def test_not_in_a_car_park(meters, expected):
  green = at_light()
  count(green, [GO] * (meters * 100 // 2), car_state(standstill=False, vEgo=2.))
  assert count(green, WAIT + [GO] * 500) == expected


def test_not_after_shifting_out_of_drive():
  green = at_light()
  count(green, [STAY] * 100, car_state(gear='reverse'))
  assert count(green, WAIT + [GO] * 500) == 0


def test_openpilot_gets_the_time_to_drive_off_first():
  delays = []
  for engaged in (False, True):
    green = at_light()
    count(green, WAIT, engaged=engaged)
    delays.append([green.update(car_state(), GO, NO_LEAD, True, engaged) for _ in range(500)].index(True) / 100)
  assert delays[0] < 0.5 and delays[1] > delays[0] + 1.


@pytest.mark.parametrize("leaves_view", [False, True])
def test_only_lead_departure_alerts_behind_a_car(leaves_view):
  green, departure = at_light(), LeadDeparture()
  alerts = [0, 0]
  leads = LEAD_WAIT + drive_off(8) + [NO_LEAD if leaves_view else lead(60., 10.)] * 500
  for i, one_lead in enumerate(leads):
    alerts[0] += green.update(car_state(), STAY if i < len(LEAD_WAIT) + 50 else GO, one_lead, True, False)
    alerts[1] += departure.update(car_state(), one_lead, True, False)
  assert alerts == [0, 1]


def test_selfdrived_event():
  selfdrived = SelfdriveD(CP=car.CarParams.new_message(brand='toyota', pcmCruise=True, openpilotLongitudinalControl=True).as_reader())
  selfdrived.initialized = True
  sm = selfdrived.sm
  for service in sm.services:
    sm.alive[service] = sm.freq_ok[service] = sm.valid[service] = True

  seen = 0
  for CS, m in [(DRIVING, GO)] + [(car_state(), m) for m in WAIT + [GO] * 300]:
    sm.data['modelV2'] = m
    selfdrived.update_events(CS)
    seen += EventName.greenLight in selfdrived.events.names
  assert seen == 1
