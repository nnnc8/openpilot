from cereal import car
from openpilot.common.params import Params
from openpilot.common.realtime import DT_CTRL

GearShifter = car.CarState.GearShifter

MAX_LEAD_DISTANCE = 10.  # m, a lead that stopped further away isn't the one the driver waits for
WAIT_TIME = 2.  # s, both cars must have been stopped for this long
STOPPED_LEAD_SPEED = 0.5  # m/s
DEPARTED_DISTANCE = 1.5  # m
CONFIRM_TIME = 0.3  # s
CONFIRM_TIME_ENGAGED = 1.5  # s, openpilot gets the time to drive off by itself


class LeadDeparture:
  """Tells the driver once per stop that the car ahead has driven off. It never controls the car."""
  def __init__(self, params: Params | None = None):
    self.enabled = (params or Params()).get_bool("LeadDepartureAlert")
    self.reset()

  def reset(self) -> None:
    self.waited = 0.
    self.departing = 0.
    self.closest = 0.
    self.alerted = False

  def update(self, CS, lead, lead_valid: bool, long_engaged: bool) -> bool:
    if not self.enabled:
      return False

    if not CS.standstill or CS.gasPressed or CS.gearShifter not in (GearShifter.drive, GearShifter.brake):
      self.reset()
      return False

    if self.alerted:
      return False

    if not lead_valid or not lead.status:
      self.departing = 0.
      return False

    if self.waited < WAIT_TIME:
      waiting = lead.dRel < MAX_LEAD_DISTANCE and abs(lead.vLead) < STOPPED_LEAD_SPEED
      self.waited = self.waited + DT_CTRL if waiting else 0.
      self.closest = lead.dRel
      return False

    self.closest = min(self.closest, lead.dRel)
    # the speed rules out that the radar only switched to another stopped car further ahead
    departing = lead.dRel - self.closest > DEPARTED_DISTANCE and lead.vLead > STOPPED_LEAD_SPEED
    self.departing = self.departing + DT_CTRL if departing else 0.
    self.alerted = self.departing > (CONFIRM_TIME_ENGAGED if long_engaged else CONFIRM_TIME)
    return self.alerted
