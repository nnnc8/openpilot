import pytest

from cereal import log
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.selfdrive.controls.lib.coast_mode import CoastMode

V_CRUISE = 100 * CV.KPH_TO_MS
GAP = 42.


@pytest.fixture(autouse=True)
def enabled():
  Params().put_bool("CoastMode", True)


def radar(**lead):
  msg = log.RadarState.new_message()
  if lead:
    msg.leadOne = {"status": True, "dRel": 200., "vLead": V_CRUISE, **lead}
  return msg


def coast(mode=None, over=2., pitch=0., a_target=-0.4, allowed=True, lead=None, v_cruise=V_CRUISE, steps=100):
  mode = mode or CoastMode()
  for _ in range(steps):
    a = mode.update(radar(**(lead or {})), v_cruise + over * CV.KPH_TO_MS, v_cruise, pitch, GAP, a_target, allowed)
  return a


def test_off_by_default():
  Params().remove("CoastMode")
  assert coast() == -0.4


def test_rolls_when_slightly_over_the_set_speed():
  assert -0.32 < coast() < -0.25  # flat road
  assert 0. < coast(pitch=-0.04) <= 0.15  # downhill it may gain speed
  assert coast(pitch=0.05) == -0.4  # uphill it would slow down more by itself, so nothing changes


@pytest.mark.parametrize("change", [
  {"over": -1.}, {"over": 5.1}, {"allowed": False}, {"a_target": -1.5}, {"v_cruise": 13.},
  {"lead": {"dRel": 60.}}, {"lead": {"vLead": V_CRUISE - 5.}}, {"lead": {"aLeadK": -1.}},
])
def test_nothing_changes(change):
  a_target = change.get("a_target", -0.4)
  assert coast(pitch=-0.04, **{"a_target": a_target, **change}) == a_target


def test_ends_at_once_for_a_lead():
  mode = CoastMode()
  coast(mode, pitch=-0.04)
  assert mode.active
  assert coast(mode, pitch=-0.04, lead={"dRel": 60.}, steps=1) == -0.4
  # and doesn't come back when the radar loses it for a moment
  assert coast(mode, pitch=-0.04, steps=10) == -0.4
  assert coast(mode, pitch=-0.04, steps=20) > 0.


def test_lets_go_smoothly():
  mode = CoastMode()
  coast(mode, pitch=-0.04, allowed=False)
  accels = [coast(mode, pitch=-0.04, steps=1) for _ in range(20)]
  assert max(b - a for a, b in zip([-0.4, *accels], accels, strict=False)) <= 0.05 + 1e-6
  assert accels[-1] > 0.


def test_fades_out_towards_the_limit():
  accels = [coast(over=over, pitch=-0.04) for over in (3., 3.5, 4., 4.5, 4.99)]
  assert accels == sorted(accels, reverse=True)
  assert accels[-1] == pytest.approx(-0.4, abs=0.02)


@pytest.mark.parametrize("a_target", [-3.5, -1.2, -0.3, 0., 0.5])
@pytest.mark.parametrize("pitch", [-0.1, 0., 0.1])
def test_never_brakes_more_than_planned(a_target, pitch):
  assert coast(a_target=a_target, pitch=pitch) >= a_target
