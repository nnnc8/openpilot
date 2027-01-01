import pytest

from openpilot.common.params import Params
from openpilot.selfdrive.modeld.modeld import CAMERA_RIGHT_OF_CENTER, get_camera_right_of_center
from openpilot.system.fleetmanager.settings_backup import CHOICES


def test_off_by_default():
  assert get_camera_right_of_center(Params()) == 0.


def test_the_choices_mean_what_they_say():
  _, choices = CHOICES["CameraRightOfCenter"]
  assert choices == ("不修正", *(f"{offset * 100:.0f}公分" for offset in CAMERA_RIGHT_OF_CENTER[1:]))
  params = Params()
  for choice, offset in enumerate(CAMERA_RIGHT_OF_CENTER):
    params.put("CameraRightOfCenter", choice)
    assert get_camera_right_of_center(params) == offset


@pytest.mark.parametrize("choice", [-1, len(CAMERA_RIGHT_OF_CENTER), 100])
def test_unknown_choices_are_ignored(choice):
  params = Params()
  params.put("CameraRightOfCenter", choice)
  assert get_camera_right_of_center(params) == 0.
