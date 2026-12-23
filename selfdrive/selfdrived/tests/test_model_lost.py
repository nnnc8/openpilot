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


def car_state(available=True, enabled=False, standstill=False, gear='drive', pressed=False):
  return car.CarState.new_message(vEgo=0. if standstill else 25., standstill=standstill, gearShifter=gear, steeringPressed=pressed,
                                  canValid=True, cruiseState={"available": available, "enabled": enabled}).as_reader()


def receive(sm, i, with_model=True):
  """The model at 20 Hz until it stops"""
  t = i / 100
  msgs = []
  if with_model and i % 5 == 0 and t < MODEL_STOPS:
    msgs.append(messaging.new_message('modelV2', valid=True, modelV2={"action": {"desiredCurvature": 0.004}}).as_reader())
  sm.update_msgs(1000. + t, msgs)


def test_always_on_steering_stops_with_the_model():
  controls = Controls()

  def steering(i, with_model=True):
    receive(controls.sm, i, with_model)
    controls.sm.data['carState'] = car_state()
    CC, _ = controls.state_control()
    assert not CC.enabled and CC.latActive == controls.alka_active
    return CC.latActive

  assert not any(steering(-i, with_model=False) for i in range(100, 0, -1))  # not before the first output either
  active = [steering(i) for i in range(500)]
  stop = active.index(False) / 100
  assert MODEL_STOPS < stop < MODEL_STOPS + 0.5 and not any(active[int(stop * 100):])


class TestAlert:
  def setup_method(self):
    self.selfdrived = SelfdriveD(CP=car.CarParams.new_message(brand='toyota', pcmCruise=True, openpilotLongitudinalControl=True).as_reader())
    self.selfdrived.alka = self.selfdrived.state_machine.alka = True
    self.selfdrived.initialized = True
    self.selfdrived.startup_event = None
    self.selfdrived.sm.data |= {
      'deviceState': log.DeviceState.new_message(freeSpacePercent=50.).as_reader(),
      'liveCalibration': log.LiveCalibrationData.new_message(calStatus='calibrated').as_reader(),
      'livePose': log.LivePose.new_message(posenetOK=True, inputsOK=True).as_reader(),
      'liveParameters': log.LiveParametersData.new_message(valid=True).as_reader(),
    }

  def drive(self, seconds=4., with_model=True, **kwargs):
    """Returns the time and the alert of every step in which there is one about the steering"""
    selfdrived = self.selfdrived
    alerts = []
    for i in range(int(seconds * 100)):
      receive(selfdrived.sm, i, with_model)
      CS = car_state(**{k: v(i / 100) if callable(v) else v for k, v in kwargs.items()})
      selfdrived.update_events(CS)
      selfdrived.enabled, selfdrived.active = selfdrived.state_machine.update(selfdrived.events)
      selfdrived.update_alerts(CS)
      if selfdrived.AM.current_alert.alert_type.startswith("steering"):
        alerts.append((i / 100, selfdrived.AM.current_alert))
    return alerts

  def test_alarm_with_cruise_off(self):
    alerts = self.drive()
    assert MODEL_STOPS < alerts[0][0] < MODEL_STOPS + 0.6
    assert len(alerts) > 140  # until the end
    for _, alert in alerts:
      assert alert.visual_alert == VisualAlert.steerRequired and alert.audible_alert == AudibleAlert.warningSoft

  @pytest.mark.parametrize("pressed, taken_over", [(lambda t: 7. < t < 7.2, 7.), (lambda t: 3. < t < 3.2, 3.), (True, MODEL_STOPS)])
  def test_quiet_once_the_driver_steers(self, pressed, taken_over):
    alerts = self.drive(9., pressed=pressed)
    loud = [t for t, alert in alerts if alert.audible_alert == AudibleAlert.warningSoft]
    shortest = EVENTS[EventName.steeringModelLost][ET.WARNING].duration * DT_CTRL
    assert loud[-1] == pytest.approx(max(taken_over, loud[0] + shortest), abs=0.1)
    assert alerts[-1][0] > 8.9 and alerts[-1][1].audible_alert == AudibleAlert.none and alerts[-1][1].visual_alert == VisualAlert.none

  @pytest.mark.parametrize("state", [{"available": False}, {"standstill": True}, {"gear": 'reverse'}, {"with_model": False}])
  def test_no_alarm_unless_it_was_steering(self, state):
    assert not self.drive(**state)

  def test_no_alarm_with_always_on_steering_off(self):
    self.selfdrived.alka = self.selfdrived.state_machine.alka = False
    assert not self.drive()

  def test_soft_disable_comes_first(self):
    self.selfdrived.state_machine.state = State.enabled
    self.selfdrived.active = self.selfdrived.enabled = True
    self.selfdrived.CS_prev = car_state(enabled=True)
    sm = self.selfdrived.sm
    alerts = []
    for i in range(700):
      receive(sm, i)
      for service in sm.services:
        sm.freq_ok[service] = True
        if service != 'modelV2':
          sm.alive[service] = sm.valid[service] = True
      self.selfdrived.update_events(car_state(enabled=True))
      self.selfdrived.enabled, self.selfdrived.active = self.selfdrived.state_machine.update(self.selfdrived.events)
      self.selfdrived.update_alerts(car_state(enabled=True))
      alerts.append(self.selfdrived.AM.current_alert.alert_type)
    assert list(dict.fromkeys(filter(None, alerts))) == [f"commIssue/{ET.SOFT_DISABLE}", f"steeringModelLost/{ET.WARNING}"]
