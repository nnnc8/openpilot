import pytest

from cereal import car, log
from openpilot.common.params import Params
from openpilot.selfdrive.selfdrived.lead_departure import LeadDeparture
from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD

EventName = log.OnroadEvent.EventName


def car_state(standstill=True, gas=False, gear='drive', **kwargs):
  return car.CarState.new_message(standstill=standstill, gasPressed=gas, gearShifter=gear, canValid=True, **kwargs).as_reader()


def lead(d=4., v=0., status=True):
  return log.RadarState.LeadData.new_message(dRel=d, vLead=v, status=status).as_reader()


def drive_off(seconds, start=4., accel=1.):
  return [lead(start + accel * (i / 100) ** 2 / 2, accel * i / 100) for i in range(int(seconds * 100))]


@pytest.fixture(autouse=True)
def settings():
  params = Params()
  params.put_bool("LeadDepartureAlert", True)
  return params


def count(departure, leads, CS=None, valid=True, engaged=False):
  CS = CS or car_state()
  return sum(departure.update(CS, one_lead, valid, engaged) for one_lead in leads)


WAIT = [lead()] * 300


def test_off_by_default(settings):
  settings.remove("LeadDepartureAlert")
  assert count(LeadDeparture(), WAIT + drive_off(5)) == 0


def test_alerts_once_per_stop():
  departure = LeadDeparture()
  assert count(departure, WAIT + drive_off(5) + WAIT + drive_off(5)) == 1
  departure.update(car_state(standstill=False), lead(), True, False)
  assert count(departure, WAIT + drive_off(5)) == 1


@pytest.mark.parametrize("leads", [
  WAIT + [lead(4 + 0.4 * (i % 2)) for i in range(500)],  # radar noise
  WAIT + [lead(9.)] * 500,  # the radar switches to another stopped car
  WAIT + [lead(status=False)] * 500,  # the radar loses the lead
  WAIT + [lead(4 + min(i / 100, 1.)) for i in range(500)],  # creeps one meter
  [lead(20.)] * 300 + drive_off(5, start=20.),  # not waiting behind it
  [lead()] * 100 + drive_off(5),  # only a brief stop
])
def test_no_alert(leads):
  assert count(LeadDeparture(), leads) == 0


@pytest.mark.parametrize("CS", [car_state(standstill=False), car_state(gas=True), car_state(gear='park'), car_state(gear='reverse')])
def test_no_alert_unless_waiting(CS):
  assert count(LeadDeparture(), WAIT + drive_off(5), CS) == 0


def test_no_alert_without_valid_radar():
  departure = LeadDeparture()
  count(departure, WAIT)
  assert count(departure, drive_off(5), valid=False) == 0


def test_openpilot_gets_the_time_to_drive_off_first():
  delays = []
  for engaged in (False, True):
    departure = LeadDeparture()
    count(departure, WAIT, engaged=engaged)
    delays.append([departure.update(car_state(), one_lead, True, engaged) for one_lead in drive_off(5)].index(True) / 100)
  assert delays[0] < 2.2 and delays[1] > delays[0] + 1.


class TestSelfdrived:
  def setup_method(self):
    Params().put_bool("BlinkerPauseSteering", True)
    Params().put_bool("LkasButtonPause", True)
    Params().put_bool("dp_atl", True)
    self.selfdrived = SelfdriveD(CP=car.CarParams.new_message(brand='toyota', pcmCruise=True, openpilotLongitudinalControl=True,
                                                             alternativeExperience=0).as_reader())
    self.selfdrived.initialized = True
    self.selfdrived.alka = True
    sm = self.selfdrived.sm
    for service in sm.services:
      sm.alive[service] = sm.freq_ok[service] = sm.valid[service] = True

  def names(self, CS):
    self.selfdrived.update_events(CS)
    return set(self.selfdrived.events.names)

  def test_lead_departure_event(self):
    seen = 0
    for one_lead in WAIT + drive_off(4):
      self.selfdrived.sm.data['radarState'] = log.RadarState.new_message(leadOne=one_lead).as_reader()
      seen += EventName.leadDeparture in self.names(car_state())
    assert seen == 1

  @pytest.mark.parametrize("available, standstill, expected", [(True, False, True), (False, False, False), (True, True, False)])
  def test_says_when_the_steering_is_paused(self, available, standstill, expected):
    CS = car_state(standstill=standstill, vEgo=5., leftBlinker=True, cruiseState={"available": available})
    assert (EventName.blinkerSteeringPaused in self.names(CS)) == expected

  def test_lane_keeping_button_pauses_until_pressed_again(self):
    press = car_state(standstill=False, vEgo=20., buttonEvents=[{"type": "lkas", "pressed": True}, {"type": "lkas", "pressed": False}])
    driving = car_state(standstill=False, vEgo=20.)
    pause_events = {EventName.steeringPaused, EventName.steeringPausedByButton, EventName.steeringResumedByButton}

    assert not self.names(driving) & pause_events
    assert self.names(press) & pause_events == {EventName.steeringPaused, EventName.steeringPausedByButton}
    for _ in range(300):
      assert self.names(driving) & pause_events == {EventName.steeringPaused}
    assert self.names(press) & pause_events == {EventName.steeringResumedByButton}
    assert not self.names(driving) & pause_events
