import pytest

from cereal import car
from opendbc.car.car_helpers import interfaces
from opendbc.car.toyota.values import CAR as TOYOTA
from openpilot.common.params import Params
from openpilot.common.realtime import DT_CTRL
from openpilot.selfdrive.controls.lib.longcontrol import LongControl, LongCtrlState
from openpilot.selfdrive.controls.lib.smooth_stops import FIRM_HOLD_DECEL, STANDSTILL_HOLD_SPEED, STOP_GAP_MARGIN, STOP_KISS_DECEL

ACCEL_LIMITS = (-3.5, 2.0)
PLANNED_DECEL = -0.8


class TestSmoothStops:
  def setup_method(self):
    CarInterface = interfaces[TOYOTA.TOYOTA_COROLLA_TSS2]
    self.CP = CarInterface.get_non_essential_params(TOYOTA.TOYOTA_COROLLA_TSS2)

  def controller(self, enabled):
    Params().put_bool("SmoothStops", enabled)
    return LongControl(self.CP)

  @staticmethod
  def step(controller, v_ego, a_target=PLANNED_DECEL, should_stop=True, a_ego=None, **lead):
    CS = car.CarState.new_message(vEgo=v_ego, aEgo=a_target if a_ego is None else a_ego, standstill=v_ego < 1e-3)
    return controller.update(True, CS, a_target, should_stop, ACCEL_LIMITS, **lead)

  def stop(self, controller, v_ego=0.8, planned_decel=PLANNED_DECEL, gap=None):
    """Rolls to a stop with a car that does exactly what is commanded, returns the commands and the distance."""
    self.step(controller, v_ego, a_target=planned_decel, should_stop=False)
    commands, distance = [], 0.
    while v_ego > 0:
      lead = {} if gap is None else {"lead_distance": gap - distance, "has_lead": True}
      commands.append(self.step(controller, v_ego, a_target=planned_decel * v_ego, **lead))
      v_ego = max(v_ego + commands[-1] * DT_CTRL, 0.)
      distance += v_ego * DT_CTRL
      assert len(commands) < 10. / DT_CTRL, "never stopped"
    return commands, distance

  def test_off_is_the_stock_stop(self):
    controller = self.controller(False)
    commands, _ = self.stop(controller)
    assert controller.long_control_state == LongCtrlState.stopping
    # clamps as soon as the plan wants to stop and tightens at the car's own rate, whatever the speed
    assert commands[0] == pytest.approx(PLANNED_DECEL, abs=0.01)
    assert commands[-1] == pytest.approx(commands[0] - self.CP.stoppingDecelRate * DT_CTRL * (len(commands) - 1), abs=1e-3)

  def test_lands_softly_and_only_then_holds(self):
    controller = self.controller(True)
    self.step(controller, 0.8, should_stop=False)
    v_ego, command = 0.8, 0.
    while v_ego > 0:
      command = self.step(controller, v_ego, a_target=PLANNED_DECEL * v_ego)
      holding = controller.long_control_state == LongCtrlState.stopping
      assert not holding or v_ego <= STANDSTILL_HOLD_SPEED
      v_ego = max(v_ego + command * DT_CTRL, 0.)
    assert -2 * STOP_KISS_DECEL < command < 0

  def test_never_brakes_less_than_the_plan(self):
    controller = self.controller(True)
    self.step(controller, 0.6, should_stop=False)
    for a_target in (-0.3, -1., -2.5):
      assert self.step(controller, 0.6, a_target=a_target) <= a_target

  def test_brakes_harder_for_a_close_lead(self):
    # a plan that is too late: it would need more road than there is
    _, free = self.stop(self.controller(True), v_ego=1.2, planned_decel=-0.3)
    _, blocked = self.stop(self.controller(True), v_ego=1.2, planned_decel=-0.3, gap=4.)
    assert free > 2.
    assert 4. - blocked == pytest.approx(STOP_GAP_MARGIN, abs=0.1)

  def test_hold_gets_firm_and_stays_firm(self):
    controller = self.controller(True)
    self.stop(controller)
    hold = [self.step(controller, 0., a_target=0., a_ego=0.) for _ in range(int(10. / DT_CTRL))]
    assert all(b <= a for a, b in zip(hold, hold[1:], strict=False))
    assert hold[int(3.5 / DT_CTRL)] <= -FIRM_HOLD_DECEL + 0.01

  def test_hold_ignores_a_flicker_but_releases_for_real(self):
    controller = self.controller(True)
    self.stop(controller)
    held = self.step(controller, 0., a_target=0., a_ego=0.)
    for _ in range(5):
      assert self.step(controller, 0., a_target=0.5, should_stop=False, a_ego=0.) <= held
    self.step(controller, 0., a_target=0., a_ego=0.)
    released = [self.step(controller, 0., a_target=0.5, should_stop=False, a_ego=0.) for _ in range(30)]
    assert controller.long_control_state == LongCtrlState.pid
    assert released[-1] >= 0.5

  def test_toggle_waits_until_the_stop_is_over(self):
    controller = self.controller(True)
    self.stop(controller)
    Params().put_bool("SmoothStops", False)
    for _ in range(int(2. / DT_CTRL)):
      self.step(controller, 0., a_target=0., a_ego=0.)
    assert controller.smooth.enabled
    for _ in range(int(2. / DT_CTRL)):
      self.step(controller, 3., a_target=0.5, should_stop=False)
    assert not controller.smooth.enabled
