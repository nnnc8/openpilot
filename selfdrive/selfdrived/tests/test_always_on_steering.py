import time

import pytest

import cereal.messaging as messaging
from cereal import car, log
from opendbc.car.car_helpers import interfaces
from opendbc.car.toyota.values import CAR
from openpilot.common.params import Params
from openpilot.common.realtime import DT_CTRL
from openpilot.selfdrive.controls.controlsd import Controls
from openpilot.selfdrive.selfdrived.events import ET, EVENTS
from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD

AudibleAlert = car.CarControl.HUDControl.AudibleAlert
VisualAlert = car.CarControl.HUDControl.VisualAlert
EventName = log.OnroadEvent.EventName
State = log.SelfdriveState.OpenpilotState

MODEL_STOPS = 2.  # s


@pytest.fixture(autouse=True)
def settings():
  params = Params()
  params.put_bool("dp_atl", True)
  CP = interfaces[CAR.TOYOTA_COROLLA_TSS2].get_non_essential_params(CAR.TOYOTA_COROLLA_TSS2)
  params.put("CarParams", CP.to_bytes())
  return params


def car_state(available=True, enabled=False, standstill=False, gear='drive', pressed=False, fault=False):
  return car.CarState.new_message(vEgo=0. if standstill else 25., standstill=standstill, gearShifter=gear, steeringPressed=pressed,
                                  steerFaultTemporary=fault, canValid=True, cruiseState={"available": available, "enabled": enabled}).as_reader()


def receive(sm, i, model_stops=MODEL_STOPS):
  """The model at 20 Hz until it stops"""
  t = i / 100
  msgs = []
  if i % 5 == 0 and t < model_stops:
    msgs.append(messaging.new_message('modelV2', valid=True, modelV2={"action": {"desiredCurvature": 0.004}}).as_reader())
  sm.update_msgs(1000. + t, msgs)


def test_always_on_steering_stops_with_the_model():
  controls = Controls()

  def steering(i, model_stops=MODEL_STOPS):
    receive(controls.sm, i, model_stops)
    controls.sm.data['carState'] = car_state()
    CC, _ = controls.state_control()
    assert not CC.enabled and CC.latActive == controls.alka_active
    return CC.latActive

  assert not any(steering(-i, model_stops=-10.) for i in range(100, 0, -1))  # not before the first output either
  active = [steering(i) for i in range(500)]
  stop = active.index(False) / 100
  assert MODEL_STOPS < stop < MODEL_STOPS + 0.5 and not any(active[int(stop * 100):])


@pytest.mark.parametrize("warning, stopped_until, asks", [(True, 0., (1., 15.)), (True, 30., (30., 44.)), (False, 0., None)])
def test_cluster_asks_to_hold_the_wheel_without_selfdrived(settings, monkeypatch, warning, stopped_until, asks):
  settings.put_bool("AssistLossWarning", warning)
  controls = Controls()
  controls.sm.alive['modelV2'] = True
  now = 1000.
  monkeypatch.setattr(time, 'monotonic', lambda: now)
  controls.sm.recv_time['selfdriveState'] = 1000.

  def asked():
    controls.sm.data['carState'] = car_state(standstill=now < 1000. + stopped_until)
    CC, lac_log = controls.state_control()
    controls.publish(CC, lac_log)
    return CC.hudControl.visualAlert == VisualAlert.steerRequired

  assert not asked()  # selfdrived hasn't started yet
  controls.sm.seen['selfdriveState'] = True
  times = []
  for i in range(600):
    now = 1000. + i / 10
    if asked():
      times.append(i / 10)
  assert (times[0], times[-1]) == pytest.approx(asks, abs=0.11) if asks else not times


class AlertTest:
  model_stops: float

  def setup_method(self):
    self.selfdrived = SelfdriveD(CP=car.CarParams.new_message(brand='toyota', pcmCruise=True, openpilotLongitudinalControl=True).as_reader())
    self.selfdrived.alka = self.selfdrived.state_machine.alka = True
    self.selfdrived.initialized = True
    self.selfdrived.startup_event = None
    self.seen_events = set()
    self.selfdrived.sm.data |= {
      'deviceState': log.DeviceState.new_message(freeSpacePercent=50.).as_reader(),
      'liveCalibration': log.LiveCalibrationData.new_message(calStatus='calibrated').as_reader(),
      'livePose': log.LivePose.new_message(posenetOK=True, inputsOK=True).as_reader(),
      'liveParameters': log.LiveParametersData.new_message(valid=True).as_reader(),
    }

  def engage(self):
    self.selfdrived.state_machine.state = State.enabled
    self.selfdrived.active = self.selfdrived.enabled = True
    self.selfdrived.CS_prev = car_state(enabled=True)

  def drive(self, seconds=4., model_stops=None, **kwargs):
    """Returns the time and the alert of every step"""
    selfdrived, sm = self.selfdrived, self.selfdrived.sm
    alerts = []
    for i in range(int(seconds * 100)):
      receive(sm, i, self.model_stops if model_stops is None else model_stops)
      for service in sm.services:
        sm.freq_ok[service] = True
        if service != 'modelV2':
          sm.alive[service] = sm.valid[service] = True
      CS = car_state(**{k: v(i / 100) if callable(v) else v for k, v in kwargs.items()})
      selfdrived.update_events(CS)
      self.seen_events.update(selfdrived.events.names)
      selfdrived.enabled, selfdrived.active = selfdrived.state_machine.update(selfdrived.events)
      selfdrived.update_alerts(CS)
      selfdrived.CS_prev = CS
      alerts.append((i / 100, selfdrived.AM.current_alert))
    return alerts


class TestModelLost(AlertTest):
  model_stops = MODEL_STOPS

  def steering_alerts(self, *args, **kwargs):
    return [(t, alert) for t, alert in self.drive(*args, **kwargs) if alert.alert_type.startswith("steering")]

  def test_alarm_with_cruise_off(self):
    alerts = self.steering_alerts()
    assert MODEL_STOPS < alerts[0][0] < MODEL_STOPS + 0.6
    assert len(alerts) > 140  # until the end
    for _, alert in alerts:
      assert alert.visual_alert == VisualAlert.steerRequired and alert.audible_alert == AudibleAlert.warningSoft

  @pytest.mark.parametrize("pressed, taken_over", [(lambda t: 7. < t < 7.2, 7.), (lambda t: 3. < t < 3.2, 3.), (True, MODEL_STOPS)])
  def test_quiet_once_the_driver_steers(self, pressed, taken_over):
    alerts = self.steering_alerts(9., pressed=pressed)
    loud = [t for t, alert in alerts if alert.audible_alert == AudibleAlert.warningSoft]
    shortest = EVENTS[EventName.steeringModelLost][ET.WARNING].duration * DT_CTRL
    assert loud[-1] == pytest.approx(max(taken_over, loud[0] + shortest), abs=0.1)
    assert alerts[-1][0] > 8.9 and alerts[-1][1].audible_alert == AudibleAlert.none and alerts[-1][1].visual_alert == VisualAlert.none

  @pytest.mark.parametrize("state", [{"available": False}, {"standstill": True}, {"gear": 'reverse'}, {"model_stops": 0.}])
  def test_no_alarm_unless_it_was_steering(self, state):
    assert not self.steering_alerts(**state)

  def test_no_alarm_with_always_on_steering_off(self):
    self.selfdrived.alka = self.selfdrived.state_machine.alka = False
    assert not self.steering_alerts()

  def test_soft_disable_comes_first(self):
    self.engage()
    alerts = [alert.alert_type for _, alert in self.drive(7., enabled=True)]
    assert list(dict.fromkeys(filter(None, alerts))) == [f"commIssue/{ET.SOFT_DISABLE}", f"steeringModelLost/{ET.WARNING}"]


class TestTemporaryFault(AlertTest):
  model_stops = 100.
  ALWAYS_ON = f"steerTempUnavailableAlwaysOn/{ET.WARNING}"
  SILENT = f"steerTempUnavailableSilent/{ET.WARNING}"
  SOFT_DISABLE = f"steerTempUnavailable/{ET.SOFT_DISABLE}"

  def fault_alerts(self, *args, **kwargs):
    """Which alerts about the fault there are, one after the other, when they are shown, and what is heard"""
    shown = [(t, alert) if alert.alert_type.startswith("steerTemp") else (t, None) for t, alert in self.drive(*args, **kwargs)]
    types = list(dict.fromkeys(alert.alert_type for _, alert in shown if alert is not None))
    # soundd starts a sound when it changes, and doesn't repeat one that is still requested
    sounds = [AudibleAlert.none if alert is None else alert.audible_alert for _, alert in shown]
    heard = [sound for prev, sound in zip([AudibleAlert.none, *sounds], sounds, strict=False) if sound not in (prev, AudibleAlert.none)]
    return types, [t for t, alert in shown if alert is not None], heard

  @pytest.mark.parametrize("duration", [0.05, 1., 5.])
  def test_heard_once(self, duration):
    types, shown, heard = self.fault_alerts(12., fault=lambda t: 3. <= t < 3. + duration)
    assert types == [self.ALWAYS_ON] and heard == [AudibleAlert.prompt]
    assert shown[0] == pytest.approx(3., abs=0.02)
    assert shown[-1] == pytest.approx(3. + max(duration, 1.8), abs=0.05)  # for as long as the wheel is released
    assert len(shown) == pytest.approx((shown[-1] - shown[0]) * 100, abs=2)

  @pytest.mark.parametrize("pressed", [3.3, 6.])
  def test_silent_alert_does_not_repeat_it(self, pressed):
    types, _, heard = self.fault_alerts(12., fault=lambda t: 3. <= t < 8., pressed=lambda t: pressed <= t < pressed + 0.5)
    assert types == [self.ALWAYS_ON, self.SILENT] and heard == [AudibleAlert.prompt]

  def test_only_the_silent_alert_after_steering(self):
    types, _, heard = self.fault_alerts(12., fault=lambda t: 3. <= t < 8., pressed=lambda t: 2. <= t < 2.8)
    assert types == [self.SILENT] and heard == [AudibleAlert.prompt]

  def test_flickering_fault_is_heard_once(self):
    types, _, heard = self.fault_alerts(12., fault=lambda t: 3. <= t < 9. and t % 1. < 0.5)
    assert types == [self.ALWAYS_ON] and heard == [AudibleAlert.prompt]

  def test_next_fault_is_heard_again(self):
    _, _, heard = self.fault_alerts(12., fault=lambda t: 3. <= t < 4. or 8. <= t < 9.)
    assert heard == [AudibleAlert.prompt] * 2

  @pytest.mark.parametrize("state", [{"available": False}, {"standstill": True}, {"gear": 'reverse'}])
  def test_nothing_new_unless_it_was_steering(self, state):
    types, _, _ = self.fault_alerts(fault=lambda t: t >= 2., **state)
    assert self.ALWAYS_ON not in types

  def test_nothing_with_always_on_steering_off(self):
    self.selfdrived.alka = self.selfdrived.state_machine.alka = False
    assert self.fault_alerts(fault=lambda t: t >= 2.) == ([], [], [])

  def test_soft_disable_is_unchanged(self):
    self.engage()
    types, _, heard = self.fault_alerts(8., enabled=True, fault=lambda t: 2. <= t < 4.)
    assert types == [self.SOFT_DISABLE] and heard == [AudibleAlert.warningSoft]
    assert self.selfdrived.active and EventName.steerTempUnavailableAlwaysOn not in self.seen_events

  def test_after_the_soft_disable(self):
    self.engage()
    types, _, _ = self.fault_alerts(8., enabled=True, fault=lambda t: t >= 2.)
    assert types == [self.SOFT_DISABLE, self.ALWAYS_ON]
    assert not self.selfdrived.active
