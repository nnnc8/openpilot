from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.common.realtime import DT_CTRL

# Below the lowest speed for a lane change (64 km/h with Lateral Controls Always On, otherwise 32 km/h)
MAX_SPEED_ATL = 40 * CV.KPH_TO_MS
MAX_SPEED = 28 * CV.KPH_TO_MS
SPEED_HYSTERESIS = 3 * CV.KPH_TO_MS
STRAIGHT_ANGLE = 10.  # deg
RESUME_DELAY = 1.  # s


class BlinkerPause:
  """
  Pauses the steering for a turn at an intersection, so the driver doesn't have to fight it.

  In a curve, such as an off-ramp with the blinker on, the steering is only released once the driver
  holds the wheel. It never lets go in the middle of a curve on its own.
  """
  def __init__(self, params: Params | None = None):
    params = params or Params()
    self.enabled = params.get_bool("BlinkerPauseSteering")
    self.max_speed = MAX_SPEED_ATL if params.get_bool("dp_atl") else MAX_SPEED
    self.active = False
    self.time_off = 0.

  def update(self, CS) -> bool:
    if not self.enabled:
      return False

    # both at once are the hazard lights
    one_blinker = CS.leftBlinker != CS.rightBlinker
    if not self.active:
      safe_to_release = CS.steeringPressed or abs(CS.steeringAngleDeg) < STRAIGHT_ANGLE
      self.active = one_blinker and CS.vEgo < self.max_speed and safe_to_release
      self.time_off = 0.
    elif CS.vEgo > self.max_speed + SPEED_HYSTERESIS:
      self.active = False
    else:
      self.time_off = 0. if one_blinker else self.time_off + DT_CTRL
      self.active = self.time_off < RESUME_DELAY
    return self.active
