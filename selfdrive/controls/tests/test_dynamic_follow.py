import numpy as np
import pytest

from cereal import log
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import get_dynamic_follow

Personality = log.LongitudinalPersonality


def test_unchanged_unless_turned_on():
  assert not Params().get_bool("HighSpeedGap")
  for v in np.arange(0., 40., 0.5):
    assert get_dynamic_follow(v, Personality.aggressive) == np.interp(v, [0., 6, 10., 10.01, 15., 27.7], [0.95, 1.0, 1.0, 1.05, 1.05, 1.1])


@pytest.mark.parametrize("personality", [Personality.standard, Personality.relaxed])
def test_only_for_the_aggressive_personality(personality):
  for v in np.arange(0., 40., 0.5):
    assert get_dynamic_follow(v, personality, True) == get_dynamic_follow(v, personality)


@pytest.mark.parametrize("kph, meters", [(50, 19), (80, 32), (100, 42)])
def test_high_speed_gap(kph, meters):
  v = kph * CV.KPH_TO_MS
  assert v * get_dynamic_follow(v, Personality.aggressive, True) + 4.5 == pytest.approx(meters, abs=0.8)
