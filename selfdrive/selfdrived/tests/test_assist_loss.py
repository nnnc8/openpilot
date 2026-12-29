from types import SimpleNamespace
import time

import pytest

from cereal import car, log
from opendbc.safety import ALTERNATIVE_EXPERIENCE
from openpilot.common.params import Params
from openpilot.selfdrive.selfdrived.assist_loss import (ALARM_TIME, HELD_TIME, IMPORTANT_PROCESSES, LOST_DELAY, START_DELAY, START_TIME, WORKS_AGAIN,
                                                        AlertsLost, AssistLoss)
from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD

AudibleAlert = car.CarControl.HUDControl.AudibleAlert
VisualAlert = car.CarControl.HUDControl.VisualAlert
SafetyModel = car.CarParams.SafetyModel
EventName = log.OnroadEvent.EventName
ThermalStatus = log.DeviceState.ThermalStatus
OUR_EVENTS = {EventName.steeringAssistLost, EventName.steeringProcessStopped, EventName.brakeHoldLost, EventName.deviceOverheating}


def car_state(**kwargs):
  values = {"vEgo": 20., "gearShifter": "drive", "canValid": True, "cruiseState": {"available": True}} | kwargs
  return car.CarState.new_message(**values).as_reader()


def stopped(**kwargs):
  return car_state(vEgo=0., standstill=True, **kwargs)


class Drive:
  def __init__(self):
    CP = car.CarParams.new_message(brand='toyota', pcmCruise=True, openpilotLongitudinalControl=True,
                                   alternativeExperience=ALTERNATIVE_EXPERIENCE.ALKA).as_reader()
    self.selfdrived = SelfdriveD(CP=CP)
    self.selfdrived.initialized = True
    self.sm = self.selfdrived.sm
    for service in self.sm.services:
      self.sm.alive[service] = self.sm.freq_ok[service] = self.sm.valid[service] = self.sm.seen[service] = True
    self.steer(True)
    self.run()

  def steer(self, active):
    self.sm.data['carControl'] = car.CarControl.new_message(latActive=active).as_reader()

  def processes(self, **running):
    processes = [{"name": name, "running": r, "shouldBeRunning": True} for name, r in running.items()]
    self.sm.recv_frame['managerState'] = 1
    self.sm.updated['managerState'] = True
    self.sm.data['managerState'] = log.ManagerState.new_message(processes=processes).as_reader()

  def temperature(self, status):
    self.sm.data['deviceState'] = log.DeviceState.new_message(thermalStatus=status, freeSpacePercent=50.).as_reader()

  def panda(self, safety_model):
    self.sm.data['pandaStates'] = [log.PandaState.new_message(safetyModel=safety_model).as_reader()]

  def stop(self, service):
    self.sm.alive[service] = False

  def run(self, seconds=1., CS=None):
    """how many seconds every event was there"""
    seen = {}
    for _ in range(round(seconds * 100)):
      state = CS or car_state()
      self.selfdrived.update_events(state)
      self.selfdrived.CS_prev = state
      for name in set(self.selfdrived.events.names) & OUR_EVENTS:
        seen[name] = round(seen.get(name, 0) + 0.01, 2)
    return seen


@pytest.fixture(autouse=True)
def settings():
  params = Params()
  params.put_bool("dp_atl", True)
  params.put_bool("LkasButtonPause", True)
  params.put_bool("AssistLossWarning", True)
  return params


CONTROLSD, CARD, PANDAD = 'carControl', 'carOutput', 'pandaStates'
LOST = [
  (None, {"steerFaultPermanent": True}),
  (None, {"canValid": False}),
  (CONTROLSD, {}),
  # carState stays as it was
  (CARD, {}),
  (PANDAD, {}),
  (None, {"canTimeout": True}),
]


HELD = stopped(brakeholdGovernor=True)


def lose(drive, stop):
  if stop is not None:
    drive.stop(stop)


@pytest.mark.parametrize("stop, state", LOST)
def test_steering_lost(stop, state):
  drive = Drive()
  lose(drive, stop)
  assert not drive.run(LOST_DELAY - 0.01, car_state(**state))
  # then it's there until the driver steers
  assert drive.run(1., car_state(**state))[EventName.steeringAssistLost] >= 0.98
  drive.run(0.01, car_state(steeringPressed=True, **state))
  assert not drive.run(20., car_state(**state))


@pytest.mark.parametrize("stop, state", LOST)
def test_off_by_default(settings, stop, state):
  settings.remove("AssistLossWarning")
  drive = Drive()
  lose(drive, stop)
  drive.processes(locationd=False)
  drive.temperature(ThermalStatus.danger)
  assert not drive.run(20., car_state(**state))


def test_alarm_ends_when_the_driver_cannot_be_seen():
  drive = Drive()
  drive.stop(CARD)
  assert drive.run(60.) == {EventName.steeringAssistLost: pytest.approx(ALARM_TIME, abs=0.02)}


def test_again_after_it_came_back():
  drive = Drive()
  for _ in range(2):
    assert EventName.steeringAssistLost in drive.run(3., car_state(steerFaultPermanent=True))
    assert not drive.run(3.)


PAUSED = [{"standstill": True, "vEgo": 0.}, {"gearShifter": "reverse"}, {"leftBlinker": True, "vEgo": 5.}]


@pytest.mark.parametrize("state", [*PAUSED, {"cruiseState": {"available": False}}])
@pytest.mark.parametrize("stop, fault", LOST[:3])
def test_not_while_it_would_not_steer(settings, stop, fault, state):
  settings.put_bool("BlinkerPauseSteering", True)
  drive = Drive()
  drive.run(1., car_state(**state))
  lose(drive, stop)
  drive.processes(locationd=False)
  assert not drive.run(20., car_state(**state | fault))


@pytest.mark.parametrize("state", PAUSED)
@pytest.mark.parametrize("stop, fault", LOST[3:])
def test_old_car_state(settings, stop, fault, state):
  # the car drives on, but nobody can see that the pause is over
  settings.put_bool("BlinkerPauseSteering", True)
  drive = Drive()
  drive.run(1., car_state(**state))
  lose(drive, stop)
  assert drive.run(60., car_state(**state | fault)) == {EventName.steeringAssistLost: pytest.approx(ALARM_TIME, abs=0.02)}


def test_the_model_stops_as_well():
  # its own alarm would last forever, because nobody can see that the driver steers
  drive = Drive()
  drive.stop('modelV2')
  drive.stop(CARD)
  drive.run(10.)
  assert not {EventName.steeringModelLost, EventName.steeringUnavailable} & set(drive.selfdrived.events.names)


def test_a_loose_contact_is_only_said_once():
  drive = Drive()
  alarm = 0.
  for _ in range(60):
    alarm += drive.run(0.4, car_state(steerFaultPermanent=True)).get(EventName.steeringAssistLost, 0.)
    alarm += drive.run(WORKS_AGAIN - 0.1).get(EventName.steeringAssistLost, 0.)
  assert alarm == pytest.approx(ALARM_TIME, abs=0.5)


def test_steering_at_the_start_of_the_fault_does_not_end_the_alarm():
  # a hand on the wheel when it happens doesn't mean that the driver has noticed
  drive = Drive()
  assert not drive.run(0.2, car_state(steerFaultPermanent=True, steeringPressed=True))
  assert drive.run(20., car_state(steerFaultPermanent=True)) == {EventName.steeringAssistLost: pytest.approx(ALARM_TIME, abs=0.02)}


@pytest.mark.parametrize("stop", [CONTROLSD, CARD, PANDAD])
def test_a_process_that_never_started(stop):
  drive = Drive()
  drive.selfdrived.assist_loss = AssistLoss()
  drive.steer(False)
  drive.sm.seen[stop] = False
  drive.stop(stop)
  assert not drive.run(START_TIME - 0.1)
  assert EventName.steeringAssistLost in drive.run(START_DELAY + 1.)


@pytest.mark.parametrize("enabled", [True, False])
def test_a_model_that_never_started(settings, enabled):
  # the driver hears that it's on, but it never steers
  settings.put_bool("AssistLossWarning", enabled)
  drive = Drive()
  drive.selfdrived.assist_loss = AssistLoss()
  drive.steer(False)
  drive.sm.seen['modelV2'] = False
  drive.stop('modelV2')
  drive.run(START_TIME - 0.1)
  assert EventName.steeringModelLost not in drive.selfdrived.events.names
  drive.run(0.2)
  assert (EventName.steeringModelLost in drive.selfdrived.events.names) == enabled
  drive.run(0.01, car_state(steeringPressed=True))
  drive.run(5.)
  assert EventName.steeringModelLost not in drive.selfdrived.events.names
  assert (EventName.steeringUnavailable in drive.selfdrived.events.names) == enabled


@pytest.mark.parametrize("stop, fault", LOST[3:])
def test_switching_the_car_off(stop, fault):
  # the main switch stays on in the last carState, and everything else runs a little longer than the CAN bus
  drive = Drive()
  parked = stopped(gearShifter="park", **fault)
  drive.run(1., stopped(gearShifter="park"))
  lose(drive, stop)
  assert not drive.run(START_DELAY - 0.01, parked)
  # but the car could also drive off
  assert drive.run(20., parked) == {EventName.steeringAssistLost: pytest.approx(ALARM_TIME, abs=0.02)}


@pytest.mark.parametrize("safety_model", [SafetyModel.noOutput, SafetyModel.silent])
def test_the_panda_blocks_everything(safety_model):
  drive = Drive()
  # it's like that before the start
  drive.selfdrived.assist_loss = AssistLoss()
  drive.panda(safety_model)
  assert not drive.run(5.)
  drive.panda(SafetyModel.toyota)
  assert not drive.run(5.)
  drive.panda(safety_model)
  assert drive.run(20.) == {EventName.steeringAssistLost: pytest.approx(ALARM_TIME, abs=0.02)}


@pytest.mark.parametrize("stop, fault", LOST[:3])
def test_lasting_fault_is_only_said_once(settings, stop, fault):
  settings.put_bool("BlinkerPauseSteering", True)
  drive = Drive()
  lose(drive, stop)
  assert EventName.steeringAssistLost in drive.run(1., car_state(**fault))
  drive.run(1., car_state(steeringPressed=True, **fault))
  for state in PAUSED * 3:
    assert not drive.run(5., car_state(**state | fault))
    assert not drive.run(10., car_state(**fault))


def test_fault_during_a_stop_is_said_when_it_would_steer():
  drive = Drive()
  assert not drive.run(20., stopped(steerFaultPermanent=True))
  assert EventName.steeringAssistLost in drive.run(1., car_state(steerFaultPermanent=True))


def test_not_while_paused_by_the_driver():
  drive = Drive()
  drive.run(0.01, car_state(buttonEvents=[{"type": "lkas", "pressed": True}]))
  assert not drive.run(5., car_state(steerFaultPermanent=True))


@pytest.mark.parametrize("stop", [CONTROLSD, CARD, PANDAD])
def test_hiccup(stop):
  drive = Drive()
  for _ in range(10):
    for CS in (car_state(), HELD):
      drive.run(1., CS)
      drive.stop(stop)
      assert not drive.run(LOST_DELAY - 0.02, CS)
      drive.sm.alive[stop] = True


def test_not_while_openpilot_is_active():
  # it has its own alerts
  drive = Drive()
  drive.selfdrived.active = True
  drive.stop(CONTROLSD)
  assert not drive.run(5.)


def test_what_the_driver_does_is_no_fault():
  drive = Drive()
  drive.steer(False)
  assert not drive.run(5., car_state(steeringPressed=True, steeringTorque=600.))


def test_time_to_start():
  drive = Drive()
  drive.selfdrived.assist_loss.has_steered = False
  drive.steer(False)
  assert not drive.run(START_DELAY - 0.01, car_state(steerFaultPermanent=True))
  assert EventName.steeringAssistLost in drive.run(1., car_state(steerFaultPermanent=True))


def test_process_stopped():
  drive = Drive()
  drive.processes(locationd=True, paramsd=True)
  assert not drive.run()
  drive.processes(locationd=False, paramsd=True)
  assert drive.run(20.) == {EventName.steeringProcessStopped: 0.01}
  drive.processes(locationd=False, paramsd=False)
  assert drive.run(20.) == {EventName.steeringProcessStopped: 0.01}


@pytest.mark.parametrize("name", sorted(IMPORTANT_PROCESSES))
def test_every_important_process(name):
  drive = Drive()
  drive.processes(**{name: False})
  assert drive.run(20.) == {EventName.steeringProcessStopped: 0.01}


def test_process_stopped_during_a_stop():
  drive = Drive()
  drive.processes(locationd=False)
  assert not drive.run(5., stopped())
  assert drive.run(5.) == {EventName.steeringProcessStopped: 0.01}


def test_process_that_has_nothing_to_do_with_the_steering():
  drive = Drive()
  drive.processes(fleetmanager=False, loggerd=False)
  assert not drive.run(20.)


@pytest.mark.parametrize("in_use, state", [
  (True, {}), (True, {"standstill": True, "vEgo": 0., "brakeholdGovernor": True}),
  (False, {"cruiseState": {"available": False}}), (False, {"standstill": True, "vEgo": 0.}),
])
def test_overheating(in_use, state):
  drive = Drive()
  drive.temperature(ThermalStatus.yellow)
  assert not drive.run(1., car_state(**state))
  drive.temperature(ThermalStatus.red)
  assert drive.run(5., car_state(**state)) == ({EventName.deviceOverheating: 0.01} if in_use else {})
  assert (EventName.deviceOverheating in drive.run(5.)) != in_use
  # once per drive
  drive.temperature(ThermalStatus.green)
  drive.run(1.)
  drive.temperature(ThermalStatus.danger)
  assert not drive.run(5.)


@pytest.mark.parametrize("state, expected", [
  (stopped(), True), (car_state(vEgo=0.3), True), (stopped(cruiseState={"available": False}), True),
  (car_state(vEgo=0.3, gasPressed=True), False), (stopped(brakePressed=True), False), (stopped(gearShifter="park"), False),
  (stopped(gearShifter="reverse"), False), (stopped(cruiseState={"available": True, "enabled": True}), False),
])
def test_brake_hold_lost(state, expected):
  drive = Drive()
  assert not drive.run(5., HELD)
  assert drive.run(2., state) == ({EventName.brakeHoldLost: 0.01} if expected else {})


@pytest.mark.parametrize("seconds, expected", [(HELD_TIME - 0.1, False), (HELD_TIME + 0.1, True)])
def test_rolls_right_after_the_brake_hold_came_on(seconds, expected):
  # in slow traffic the driver takes the foot off just before, and then there's no pressure yet
  drive = Drive()
  assert not drive.run(1., stopped(brakePressed=True))
  drive.run(seconds, HELD)
  assert (EventName.brakeHoldLost in drive.run(2., car_state(vEgo=0.3))) == expected


FOOT_ON_BRAKE = stopped(brakePressed=True)


@pytest.mark.parametrize("then, expected", [
  # it lets go on a slope. The driver heard that it holds, and takes the foot off
  ([stopped(), car_state(vEgo=0.3)], True),
  ([car_state(vEgo=0.3)], True),
  # stands without it, or the driver knows
  ([stopped()], False),
  ([FOOT_ON_BRAKE, stopped(gasPressed=True), car_state(vEgo=0.3)], False),
  ([car_state(vEgo=0.3, gasPressed=True), car_state(vEgo=0.3)], False),
  ([stopped(brakePressed=True, gearShifter="park"), car_state(vEgo=0.3)], False),
  ([stopped(brakePressed=True, cruiseState={"available": False}), car_state(vEgo=0.3)], False),
  # still counts on it, whatever the foot did in the meantime
  ([stopped(), FOOT_ON_BRAKE, car_state(vEgo=0.3)], True),
  # it still rolls slowly with the foot on the brake
  ([car_state(vEgo=0.3, brakePressed=True), car_state(vEgo=0.3)], False),
])
def test_brake_hold_lost_with_the_foot_on_the_brake(then, expected):
  drive = Drive()
  assert not drive.run(5., stopped(brakeholdGovernor=True, brakePressed=True))
  assert not drive.run(2., FOOT_ON_BRAKE)
  seen = {}
  for CS in then:
    seen |= drive.run(2., CS)
  assert seen == ({EventName.brakeHoldLost: 0.01} if expected else {})


def test_brake_hold_comes_and_goes_on_a_slope():
  drive = Drive()
  for _ in range(5):
    assert not drive.run(2., stopped(brakeholdGovernor=True, brakePressed=True))
    assert not drive.run(0.5, FOOT_ON_BRAKE)
  assert not drive.run(2., car_state(vEgo=2., gasPressed=True))
  assert not drive.run(2., car_state(vEgo=2.))


@pytest.mark.parametrize("state", [{}, {"brakePressed": True}])
@pytest.mark.parametrize("stop, fault", LOST[2:])
def test_nothing_is_sent_to_hold_the_car(stop, fault, state):
  drive = Drive()
  drive.run(5., stopped(brakeholdGovernor=True, **state))
  assert EventName.automaticBrakehold in drive.selfdrived.events.names or "brakePressed" in state
  lose(drive, stop)
  CS = stopped(brakeholdGovernor=True, **state, **fault)
  assert drive.run(20., CS)[EventName.brakeHoldLost] == 0.01
  # the last carState still says that it holds, but that must not be confirmed again
  assert EventName.automaticBrakehold not in drive.selfdrived.events.names


def test_brake_hold_lost_off_by_default(settings):
  settings.remove("AssistLossWarning")
  drive = Drive()
  drive.run(5., HELD)
  drive.stop(CARD)
  assert not drive.run(2., HELD)
  assert not drive.run(2., stopped())


def alert(drive, CS, seconds):
  for _ in range(round(seconds * 100)):
    drive.selfdrived.update_events(CS)
    drive.selfdrived.enabled, drive.selfdrived.active = drive.selfdrived.state_machine.update(drive.selfdrived.events)
    drive.selfdrived.update_alerts(CS)
    drive.selfdrived.CS_prev = CS
    drive.selfdrived.sm.updated['managerState'] = False
  a = drive.selfdrived.AM.current_alert
  return a.alert_text_2, a.audible_alert, a.visual_alert


@pytest.mark.parametrize("CS, fail, expected", [
  (car_state(), lambda d: d.stop(CARD), ("轉向輔助已失效", AudibleAlert.warningSoft, VisualAlert.steerRequired)),
  (HELD, lambda d: d.stop(CARD), ("煞停維持已放開", AudibleAlert.warningSoft, VisualAlert.none)),
  (car_state(), lambda d: d.processes(paramsd=False), ("有程式停止運作，輔助可能變差", AudibleAlert.promptRepeat, VisualAlert.steerRequired)),
  (car_state(), lambda d: d.temperature(ThermalStatus.red), ("裝置過熱，轉向和煞停維持可能停止", AudibleAlert.promptRepeat, VisualAlert.steerRequired)),
])
def test_alerts(CS, fail, expected):
  drive = Drive()
  drive.run(1., CS)
  fail(drive)
  assert alert(drive, CS, 1.) == expected


@pytest.fixture
def clock(monkeypatch):
  now = SimpleNamespace(time=1000.)
  monkeypatch.setattr(time, 'monotonic', lambda: now.time)
  return now


def alerts_lost_times(clock, alive, steers, seconds=60):
  """alive and steers: whether selfdrived is alive and it steers, by the time in seconds"""
  sm = SimpleNamespace(recv_time={'selfdriveState': 0.}, seen={'selfdriveState': False})
  lost = AlertsLost(delay=5., duration=10.)
  times: list[list[float]] = []
  start = clock.time
  previous = False
  for i in range(seconds * 20):
    t = i / 20
    clock.time = start + t
    if alive(t):
      sm.recv_time['selfdriveState'], sm.seen['selfdriveState'] = clock.time, True
    now = lost.update(sm, steers(t))
    if now and not previous:
      times.append([t, t])
    elif now:
      times[-1][1] = t
    previous = now
  return [tuple(x) for x in times]


def test_alerts_lost(clock):
  def times(*args):
    return [pytest.approx(t, abs=0.11) for t in alerts_lost_times(clock, *args)]
  assert times(lambda t: True, lambda t: True) == []
  assert times(lambda t: False, lambda t: True) == []  # it never started, and so it never steered
  assert times(lambda t: t < 10, lambda t: False) == []
  assert times(lambda t: t < 10, lambda t: True) == [(15., 25.)]
  # hangs twice
  assert times(lambda t: t < 10 or 20 < t < 30, lambda t: True) == [(15., 20.), (35., 45.)]
  # the steering stops before the alarm
  assert times(lambda t: t < 10, lambda t: t < 12) == [(15., 25.)]
  # it had stopped before
  assert times(lambda t: t < 10, lambda t: t < 8) == []
