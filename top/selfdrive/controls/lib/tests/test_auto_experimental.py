import numpy as np
import pytest

from cereal import messaging
from openpilot.common.constants import CV
from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.top.selfdrive.controls.lib.auto_experimental import AutoExperimental

T = np.array(ModelConstants.T_IDXS)


def model(v_ego, decel=0., should_stop=False, length=None):
  msg = messaging.new_message('modelV2').modelV2
  v = np.maximum(v_ego - decel * T, 0.)
  x = np.concatenate([[0.], np.cumsum(np.diff(T) * (v[1:] + v[:-1]) / 2)])
  if length is not None:
    x = np.linspace(0., length, len(T))
  msg.velocity.t = msg.position.t = T.tolist()
  msg.velocity.x = v.tolist()
  msg.position.x = x.tolist()
  msg.action.shouldStop = should_stop
  return msg


def step(ctrl, seconds, v_ego, msg, engaged=True, has_lead=False):
  for _ in range(round(seconds / DT_MDL)):
    ctrl.update(engaged, v_ego, v_ego < 0.01, has_lead, msg)
  return ctrl.active


@pytest.mark.parametrize("kph, expected", [(30, True), (50, True), (70, True), (90, False), (110, False)])
def test_planned_stop_by_speed(kph, expected):
  v = kph * CV.KPH_TO_MS
  assert step(AutoExperimental(), 2., v, model(v, decel=1.5)) is expected


def test_plain_slowdown_stays_in_acc():
  assert not step(AutoExperimental(), 5., 14., model(14., decel=0.5))


def test_short_blip_is_ignored():
  assert not step(AutoExperimental(), 0.3, 14., model(14., decel=2.))
  assert not step(AutoExperimental(), 0.5, 14., model(14., decel=2.), has_lead=True)
  assert step(AutoExperimental(), 1.0, 14., model(14., decel=2.), has_lead=True)


def test_launch_stays_with_model_until_up_to_speed():
  ctrl = AutoExperimental()
  assert step(ctrl, 2., 0., model(0., should_stop=True, length=2.))
  assert step(ctrl, 5., 0., model(0., length=60.))
  assert step(ctrl, 5., 5., model(5., decel=-0.5))
  assert not step(ctrl, 1.5, 8., model(8., decel=-0.5))


def test_disengage_resets():
  ctrl = AutoExperimental()
  assert step(ctrl, 2., 14., model(14., decel=2.))
  assert not step(ctrl, 0.05, 14., model(14., decel=2.), engaged=False)
  assert ctrl.weight == 0.


def test_never_brakes_less_than_acc():
  ctrl = AutoExperimental()
  for _ in range(40):
    ctrl.update(True, 14., False, False, model(14., decel=2.))
    a, stop = ctrl.apply(-2., True, 1., False)
    assert a == -2. and stop


def test_entry_is_ramped():
  ctrl = AutoExperimental()
  a_prev = 0.
  for _ in range(40):
    ctrl.update(True, 14., False, False, model(14., decel=2.))
    a, _ = ctrl.apply(0., False, -2., False)
    assert a_prev - a <= 0.2 + 1e-6
    a_prev = a
  assert a_prev == -2.
