import math

import numpy as np

from openpilot.common.constants import CV
from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.common.params import Params

MIN_SPEED = 15.  # m/s, the same as in the Toyota car controller
MIN_OVERSPEED = -0.5 * CV.KPH_TO_MS
FULL_COAST_OVERSPEED = 3. * CV.KPH_TO_MS
MAX_OVERSPEED = 5. * CV.KPH_TO_MS
MAX_PLANNED_DECEL = 1.  # m/s^2, more than this is never for the set speed alone
MAX_DOWNHILL_ACCEL = 0.15  # m/s^2
JERK = 1.  # m/s^3, for letting go. It ends without a limit

# what a Corolla loses by rolling freely on a flat road, estimated from its weight, drag and tires
ROLLING_DECEL = 0.08  # m/s^2
DRAG_DECEL = 0.00025  # 1/m

LEAD_GAP_MARGIN = 1.  # s, more than the desired gap
LEAD_CLOSING_SPEED = 1.  # m/s
LEAD_DECEL = 0.5  # m/s^2
LEAD_COOLDOWN = 1.  # s


class CoastMode:
  """
  Lets the car roll when it's at or slightly over the set speed on a free road, instead of holding it back.

  It asks for the acceleration that the car would have with neither power nor braking, so a hybrid doesn't recuperate
  either. The car controller keeps the brakes off for it. Any car ahead that matters ends it at once.
  """
  def __init__(self, params: Params | None = None, dt: float = 0.05):
    self.enabled = (params or Params()).get_bool("CoastMode")
    self.dt = dt
    self.pitch = FirstOrderFilter(0., 0.5, dt)
    self.cooldown = 0.
    self.active = False
    self.last_accel = 0.

  @staticmethod
  def lead_matters(lead, v_ego: float, desired_gap: float) -> bool:
    return bool(lead.status and (lead.dRel < desired_gap + LEAD_GAP_MARGIN * v_ego or
                                 v_ego - lead.vLead > LEAD_CLOSING_SPEED or
                                 lead.aLeadK < -LEAD_DECEL))

  def update(self, radar_state, v_ego: float, v_cruise: float, pitch: float, desired_gap: float, a_target: float, allowed: bool) -> float:
    if not self.enabled:
      return a_target
    self.last_accel = self.get_accel(radar_state, v_ego, v_cruise, pitch, desired_gap, a_target, allowed)
    return self.last_accel

  def get_accel(self, radar_state, v_ego: float, v_cruise: float, pitch: float, desired_gap: float, a_target: float, allowed: bool) -> float:
    self.active = False
    pitch = self.pitch.update(pitch)

    if any(self.lead_matters(lead, v_ego, desired_gap) for lead in (radar_state.leadOne, radar_state.leadTwo)):
      self.cooldown = LEAD_COOLDOWN
    else:
      self.cooldown = max(self.cooldown - self.dt, 0.)

    overspeed = v_ego - v_cruise
    if (not allowed or self.cooldown > 0. or v_ego < MIN_SPEED or not MIN_OVERSPEED < overspeed < MAX_OVERSPEED or
        a_target < -MAX_PLANNED_DECEL):
      return a_target

    coast_accel = -(ROLLING_DECEL + DRAG_DECEL * v_ego**2) - math.sin(pitch) * 9.81
    coast_accel = min(coast_accel, MAX_DOWNHILL_ACCEL)
    # hand over to the planned deceleration on the way to the limit
    coast_accel = float(np.interp(overspeed, [FULL_COAST_OVERSPEED, MAX_OVERSPEED], [coast_accel, min(coast_accel, a_target)]))
    self.active = coast_accel > a_target
    return max(min(coast_accel, self.last_accel + JERK * self.dt), a_target)
