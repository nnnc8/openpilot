import math
from collections import deque

import numpy as np
import pytest

from cereal import car, log
from opendbc.car.car_helpers import interfaces
from opendbc.car.toyota.values import CAR as TOYOTA
from opendbc.car.vehicle_model import VehicleModel
from openpilot.common.params import Params
from openpilot.common.realtime import DT_CTRL, DT_MDL
from openpilot.selfdrive.controls.lib.latcontrol_torque import LatControlTorque

LAT_DELAY = 0.32
STEER_UP, STEER_DOWN = 10 / 1500, 25 / 1500  # Toyota command rate limits, per control frame


class SteeringPlant:
  """Steering torque to lateral acceleration: rate limit, transport delay, first order lag and Coulomb friction."""
  def __init__(self, torque_params, delay=0.12, tau=0.15):
    self.gain, self.friction, self.tau = torque_params.latAccelFactor, torque_params.friction, tau
    self.commands = deque([0.] * int(delay / DT_CTRL))
    self.torque = 0.
    self.lat_accel = 0.

  def step(self, torque):
    limits = (STEER_DOWN, STEER_UP) if self.torque > 0 else (STEER_UP, STEER_DOWN)
    self.torque = float(np.clip(np.clip(torque, self.torque - limits[0], self.torque + limits[1]), -1, 1))
    self.commands.append(self.torque)
    net = self.commands.popleft() * self.gain - self.lat_accel
    if abs(net) > self.friction:
      self.lat_accel += (net - math.copysign(self.friction, net)) / self.tau * DT_CTRL


@pytest.mark.parametrize("v_ego", [10., 20., 30.])
@pytest.mark.parametrize("direction", [1., -1.])
def test_corolla_holds_a_curve(v_ego, direction):
  Params().put_bool("DisableLagLearning", True)
  CarInterface = interfaces[TOYOTA.TOYOTA_COROLLA_TSS2]
  CP = CarInterface.get_non_essential_params(TOYOTA.TOYOTA_COROLLA_TSS2)
  VM = VehicleModel(CP)
  controller = LatControlTorque(CP.as_reader(), CarInterface(CP), DT_CTRL)
  plant = SteeringPlant(CP.lateralTuning.torque)
  params = log.LiveParametersData.new_message()

  def curve(t):  # enter over 1.5 s, then hold 1 m/s^2
    return direction * float(np.clip((t - 1.) / 1.5, 0., 1.))

  errors = []
  for frame in range(int(8. / DT_CTRL)):
    t = frame * DT_CTRL
    if frame % int(DT_MDL / DT_CTRL) == 0:  # the model asks for what the car needs one delay from now
      desired_curvature = curve(t + LAT_DELAY + 1.5 * DT_MDL) / v_ego ** 2

    CS = car.CarState.new_message(vEgo=v_ego)
    CS.steeringAngleDeg = math.degrees(VM.get_steer_from_curvature(-plant.lat_accel / v_ego ** 2, v_ego, 0.))
    torque, _, lac_log = controller.update(True, CS, VM, params, False, desired_curvature, None, False, LAT_DELAY)
    plant.step(-torque)  # left is positive in the command
    errors.append(plant.lat_accel - curve(t))

  assert max(np.abs(errors)) < 0.35
  assert np.abs(np.mean(errors[-200:])) < 0.1
  assert np.std(errors[-200:]) < 0.05  # settles instead of weaving
  assert not lac_log.saturated


def drive_curve(speed_aware, v_ego, a_ego, radius, seconds=3., direction=1.):
  """Settles in a curve of a constant radius, then changes speed in it. Returns how much of what is asked the car turns."""
  Params().put_bool("DisableLagLearning", True)
  Params().put_bool("SpeedAwareSteering", speed_aware)
  CarInterface = interfaces[TOYOTA.TOYOTA_COROLLA_TSS2]
  CP = CarInterface.get_non_essential_params(TOYOTA.TOYOTA_COROLLA_TSS2)
  VM = VehicleModel(CP)
  controller = LatControlTorque(CP.as_reader(), CarInterface(CP), DT_CTRL)
  plant = SteeringPlant(CP.lateralTuning.torque)
  params = log.LiveParametersData.new_message()

  turned, torques = [], []
  settle = int(4. / DT_CTRL)
  for frame in range(settle + int(seconds / DT_CTRL)):
    if frame > settle:
      v_ego += a_ego * DT_CTRL
    CS = car.CarState.new_message(vEgo=v_ego)
    CS.steeringAngleDeg = math.degrees(VM.get_steer_from_curvature(-plant.lat_accel / v_ego ** 2, v_ego, 0.))
    torque, _, _ = controller.update(True, CS, VM, params, False, direction / radius, None, False, LAT_DELAY)
    plant.step(-torque)
    turned.append(direction * plant.lat_accel / v_ego ** 2 * radius)
    torques.append(torque)
  return np.array(turned[settle:]), np.array(torques)


@pytest.mark.parametrize("v_ego, a_ego, radius", [(3., 1., 25.), (5., 1.5, 50.), (8., 1.5, 100.), (8., -1.5, 50.), (12., -1.5, 100.)])
@pytest.mark.parametrize("direction", [1., -1.])
def test_turns_as_asked_while_the_speed_changes(v_ego, a_ego, radius, direction):
  before, _ = drive_curve(False, v_ego, a_ego, radius, direction=direction)
  after, _ = drive_curve(True, v_ego, a_ego, radius, direction=direction)
  before, after = before[50:].mean(), after[50:].mean()
  if a_ego > 0:
    assert before < 0.95 and before + 0.05 < after < 1.03  # doesn't turn too far instead
  else:
    assert before > 1. and 0.85 < after < before


@pytest.mark.parametrize("v_ego, radius", [(3., 25.), (8., 60.), (25., 600.)])
def test_speed_aware_steering_is_the_same_at_a_steady_speed(v_ego, radius):
  (_, before), (_, after) = (drive_curve(on, v_ego, 0., radius) for on in (False, True))
  np.testing.assert_allclose(before, after, atol=1e-6)
