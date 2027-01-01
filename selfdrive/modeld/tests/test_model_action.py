import numpy as np
import pytest

from cereal import log
from openpilot.selfdrive.modeld.constants import ModelConstants, Plan
from openpilot.selfdrive.modeld.modeld import get_action_from_model

V_EGO = 20.


def settled_action(**extra_outputs):
  plan = np.zeros((1, ModelConstants.IDX_N, ModelConstants.PLAN_WIDTH), dtype=np.float32)
  plan[0, :, Plan.VELOCITY.start] = V_EGO + 0.5 * np.array(ModelConstants.T_IDXS)
  plan[0, :, Plan.ACCELERATION.start] = 0.5
  action = log.ModelDataV2.Action()
  for _ in range(200):  # the outputs are smoothed
    action = get_action_from_model({"plan": plan, **extra_outputs}, action, 0.3, 0.3, V_EGO)
  return action


def test_plan_is_used_without_action_output():
  action = settled_action()
  assert action.desiredAcceleration == pytest.approx(0.5, abs=1e-3)
  assert action.desiredCurvature == pytest.approx(0)


def test_action_output_replaces_the_plan():
  action = settled_action(action=np.array([[2.0, -1.5, 0.1, 0.1]], dtype=np.float32))
  assert action.desiredAcceleration == pytest.approx(-1.5, abs=1e-3)
  assert action.desiredCurvature == pytest.approx(2.0 / V_EGO**2, abs=1e-5)
  assert not action.shouldStop
