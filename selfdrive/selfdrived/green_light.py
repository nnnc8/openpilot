from cereal import car
from openpilot.common.params import Params
from openpilot.common.realtime import DT_CTRL

GearShifter = car.CarState.GearShifter

# The model doesn't report the color of a light. It plans to stay when it sees a reason to wait, and a long path once that is gone.
STAY_DISTANCE = 10.  # m, planned for the next 10 s
GO_DISTANCE = 35.  # m
STAY_TIME = 3.  # s, without interruption
CONFIRM_TIME = 0.3  # s
CONFIRM_TIME_ENGAGED = 1.5  # s, openpilot gets the time to drive off by itself
LEAD_DISTANCE = 20.  # m, with a car ahead the driver waits for that car, see LeadDeparture

# Maneuvering in a car park isn't waiting at a light
ROAD_SPEED = 5.  # m/s
ROAD_DISTANCE = 50.  # m, driven since the last time at road speed


class GreenLight:
  """Tells the driver once per stop that the model sees no more reason to wait. It never controls the car."""
  def __init__(self, params: Params | None = None):
    self.enabled = (params or Params()).get_bool("GreenLightAlert")
    self.since_road = ROAD_DISTANCE
    self.reset()

  def reset(self) -> None:
    self.stayed = 0.
    self.going = 0.
    self.alerted = False

  def update(self, CS, model, lead, valid: bool, long_engaged: bool) -> bool:
    if not self.enabled:
      return False

    if CS.gearShifter not in (GearShifter.drive, GearShifter.brake):
      self.since_road = ROAD_DISTANCE
    elif CS.vEgo > ROAD_SPEED:
      self.since_road = 0.
    elif not CS.standstill:
      self.since_road += CS.vEgo * DT_CTRL

    if not CS.standstill or CS.gasPressed or self.since_road >= ROAD_DISTANCE:
      self.reset()
      return False

    if self.alerted:
      return False

    path = model.position.x
    if not valid or len(path) == 0 or (lead.status and lead.dRel < LEAD_DISTANCE):
      self.stayed = 0.
      self.going = 0.
      return False

    if self.stayed < STAY_TIME:
      self.stayed = self.stayed + DT_CTRL if path[-1] < STAY_DISTANCE else 0.
      return False

    self.going = self.going + DT_CTRL if path[-1] > GO_DISTANCE else 0.
    self.alerted = self.going > (CONFIRM_TIME_ENGAGED if long_engaged else CONFIRM_TIME)
    return self.alerted
