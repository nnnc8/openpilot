import pytest

from openpilot.common.params import Params
from openpilot.common.realtime import DT_MDL
from openpilot.top.selfdrive.controls.lib.accel_personality.accel_controller import AccelController, AccelPersonality


def update_for_a_second(controller):
  for _ in range(int(1 / DT_MDL)):
    controller.update()


@pytest.mark.parametrize("personality", [AccelPersonality.sport, AccelPersonality.normal, AccelPersonality.eco, AccelPersonality.stock])
def test_uses_the_setting(personality):
  Params().put("AccelPersonality", personality)
  controller = AccelController()
  update_for_a_second(controller)
  assert controller.personality == personality
  assert controller.is_personality_enabled() == (personality != AccelPersonality.stock)


def test_setting_can_change_while_driving():
  params = Params()
  controller = AccelController()
  max_accel = []
  for personality in (AccelPersonality.eco, AccelPersonality.normal, AccelPersonality.sport):
    params.put("AccelPersonality", personality)
    update_for_a_second(controller)
    max_accel.append(controller.get_accel_limits(10., [-3.5, 2.])[1])
  assert max_accel == sorted(set(max_accel)), "eco has to be the gentlest and sport the quickest"
