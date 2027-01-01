import pytest

from cereal import log
from openpilot.common.params import Params
from openpilot.selfdrive.controls.lib.early_lead_braking import EarlyLeadBraking, JERK_ON, MAX_DECEL

DT = 0.05
GAP = 30.


def lead(**kwargs):
  return log.RadarState.LeadData.new_message(**{"status": True, "radar": True, "dRel": 25., "vLead": 18., "aLeadK": -2., **kwargs})


def run(controller, lead_data, v_ego=20., a_target=0., reset=False, steps=60):
  return [controller.update(lead_data, v_ego, GAP, a_target, reset) for _ in range(steps)]


@pytest.fixture(autouse=True)
def enabled():
  Params().put_bool("EarlyLeadBraking", True)


def test_off_by_default():
  Params().remove("EarlyLeadBraking")
  assert set(run(EarlyLeadBraking(), lead())) == {0.}


def test_brakes_with_the_lead_smoothly():
  accels = run(EarlyLeadBraking(), lead())
  assert accels[-1] == pytest.approx(-1.3)
  assert max(a - b for a, b in zip(accels, accels[1:], strict=False)) <= JERK_ON * DT + 1e-6
  assert run(EarlyLeadBraking(), lead(aLeadK=-6.))[-1] == -MAX_DECEL


@pytest.mark.parametrize("change", [
  {"status": False}, {"radar": False}, {"dRel": 37.}, {"yRel": 1.5}, {"aLeadK": -0.5}, {"vLead": 19.5}, {"vLead": 1.},
  {"aLeadK": float("nan")},
])
def test_other_leads_change_nothing(change):
  assert set(run(EarlyLeadBraking(), lead(**change))) == {0.}


def test_never_at_low_speed():
  assert set(run(EarlyLeadBraking(), lead(vLead=5.), v_ego=9.)) == {0.}


def test_ignores_a_radar_glitch():
  assert set(run(EarlyLeadBraking(), lead(), steps=2)) == {0.}


@pytest.mark.parametrize("a_target", [-3.5, -2., -0.5, 0., 1.])
def test_never_brakes_less_than_planned(a_target):
  controller = EarlyLeadBraking()
  accels = run(controller, lead(), a_target=a_target) + run(controller, lead(aLeadK=0.), a_target=a_target)
  assert max(accels) <= a_target
  assert accels[-1] == a_target


def test_reset_when_disengaged():
  controller = EarlyLeadBraking()
  run(controller, lead())
  assert controller.update(lead(), 20., GAP, 0.5, True) == 0.5
  assert controller.accel == 0.
