import numpy as np
import pytest

from openpilot.common.transformations.camera import DEVICE_CAMERAS, view_frame_from_device_frame
from openpilot.common.transformations.model import CAMERA_HEIGHT, get_warp_matrix, medmodel_intrinsics, sbigmodel_intrinsics
from openpilot.common.transformations.orientation import rot_from_euler

CAMERAS = DEVICE_CAMERAS[("tici", "ar0231")]
CALIBRATION = np.radians([0., 1.5, -2.])
DISTANCES = (8., 15., 30., 60.)


def project(intrinsics, rpy, points):
  """Pixels of points on the road (meters forward and to the left of the camera), without using get_warp_matrix."""
  from_camera = np.array([(x, -left, CAMERA_HEIGHT) for x, left in points])  # forward, right, down
  pixels = intrinsics @ view_frame_from_device_frame @ rot_from_euler(rpy) @ from_camera.T
  return (pixels[:2] / pixels[2]).T


def warp(matrix, pixels):
  mapped = matrix @ np.column_stack([pixels, np.ones(len(pixels))]).T
  return (mapped[:2] / mapped[2]).T


def line(left_of_camera):
  return [(x, left_of_camera) for x in DISTANCES]


@pytest.mark.parametrize("bigmodel", [False, True])
@pytest.mark.parametrize("right_of_center", [0., 0.05, 0.15, 0.25])
@pytest.mark.parametrize("left_of_car", [-3., -1.6, 0., 1.6, 3.])
def test_the_road_looks_as_from_the_middle_of_the_car(bigmodel, right_of_center, left_of_car):
  intrinsics = (CAMERAS.ecam if bigmodel else CAMERAS.fcam).intrinsics
  matrix = get_warp_matrix(CALIBRATION, intrinsics, bigmodel, right_of_center)
  # where the model expects this line when the camera is in the middle of the car, and where it really is in the picture:
  # a camera on the right of the car has everything further to its left
  expected_by_model = project(sbigmodel_intrinsics if bigmodel else medmodel_intrinsics, [0., 0., 0.], line(left_of_car))
  in_picture = project(intrinsics, CALIBRATION, line(left_of_car + right_of_center))
  np.testing.assert_allclose(warp(matrix, expected_by_model), in_picture, atol=1e-6)


def test_the_car_moves_to_the_right():
  """In the middle of the lane, a camera on the right is closer to the right line. The model then wants to go left, unless it's corrected."""
  def lines_in_model(right_of_center, setting):
    matrix = get_warp_matrix(CALIBRATION, CAMERAS.fcam.intrinsics, False, setting)
    return [warp(np.linalg.inv(matrix), project(CAMERAS.fcam.intrinsics, CALIBRATION, line(y + right_of_center)))[:, 0] - medmodel_intrinsics[0, 2]
            for y in (1.6, -1.6)]

  left, right = lines_in_model(0.15, 0.)
  assert (-left > right).all()
  left, right = lines_in_model(0.15, 0.15)
  np.testing.assert_allclose(-left, right, atol=1e-6)
  left, right = lines_in_model(0., 0.15)  # not needed, so the car looks too far left, and is steered to the right
  assert (-left < right).all()


def test_nothing_changes_at_the_horizon():
  horizon = np.array([(x, medmodel_intrinsics[1, 2]) for x in (0., 256., 512.)])
  matrices = [get_warp_matrix(CALIBRATION, CAMERAS.fcam.intrinsics, False, offset) for offset in (0., 0.25)]
  np.testing.assert_allclose(warp(matrices[0], horizon), warp(matrices[1], horizon), atol=1e-6)
