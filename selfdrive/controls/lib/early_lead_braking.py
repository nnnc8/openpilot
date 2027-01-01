import math

from openpilot.common.params import Params

MIN_SPEED = 10.  # m/s, stopping and the brake hold are far below this
MIN_LEAD_SPEED = 2.  # m/s
MAX_LATERAL_OFFSET = 1.2  # m
MIN_LEAD_DECEL = 0.6  # m/s^2
MIN_CLOSING_SPEED = 0.75  # m/s
MAX_DISTANCE = 60.  # m
MAX_HEADWAY = 3.  # s
GAP_MARGIN = 6.  # m, over the desired gap
MATCH_RATIO = 0.65  # of the lead's deceleration
MAX_DECEL = 1.5  # m/s^2
MIN_TIME = 0.1  # s, radar acceleration is noisy
JERK_ON = 3.  # m/s^3
JERK_OFF = 1.5  # m/s^3


class EarlyLeadBraking:
  """
  Brakes along with the car ahead as soon as the radar sees it slowing down, instead of when the gap has shrunk.

  The thresholds are from StarPilot's tune for the Corolla TSS2 (firestar5683/StarPilot, MIT license).
  """
  def __init__(self, params: Params | None = None, dt: float = 0.05):
    self.enabled = (params or Params()).get_bool("EarlyLeadBraking")
    self.dt = dt
    self.time = 0.
    self.accel = 0.

  def get_target(self, lead, v_ego: float, desired_gap: float) -> float:
    lead_decel = -lead.aLeadK
    braking_lead = (lead.status and lead.radar and v_ego > MIN_SPEED and lead.vLead > MIN_LEAD_SPEED and
                    abs(lead.yRel) < MAX_LATERAL_OFFSET and lead_decel > MIN_LEAD_DECEL and
                    v_ego - lead.vLead > MIN_CLOSING_SPEED and
                    0. < lead.dRel < min(MAX_DISTANCE, MAX_HEADWAY * v_ego, desired_gap + GAP_MARGIN))
    self.time = self.time + self.dt if braking_lead else 0.
    return -min(MATCH_RATIO * lead_decel, MAX_DECEL) if self.time > MIN_TIME else 0.

  def update(self, lead, v_ego: float, desired_gap: float, a_target: float, reset: bool) -> float:
    if not self.enabled:
      return a_target
    if reset or not math.isfinite(lead.aLeadK):
      self.time = self.accel = 0.
      return a_target

    target = self.get_target(lead, v_ego, desired_gap)
    if target < self.accel:
      # start from the planned braking, so there's no delay when it already brakes
      self.accel = max(target, min(self.accel, a_target) - JERK_ON * self.dt)
    else:
      self.accel = min(target, self.accel + JERK_OFF * self.dt)
    return min(a_target, self.accel) if self.accel < 0. else a_target
