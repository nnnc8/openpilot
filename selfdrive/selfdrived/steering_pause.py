from cereal import car
from openpilot.common.params import Params

ButtonType = car.CarState.ButtonEvent.Type
GearShifter = car.CarState.GearShifter


class SteeringPause:
  """
  Pauses and resumes the steering with the lane keeping button on the steering wheel.

  Nothing is saved, so every drive starts with the steering on. controlsd follows the steeringPaused event
  instead of counting the presses itself: a press is a single message, and missing one would swap on and off.
  """
  def __init__(self, params: Params | None = None):
    params = params or Params()
    self.enabled = params.get_bool("LkasButtonPause")
    self.paused = False

  def update(self, CS) -> bool:
    """Returns True when the button changed the state"""
    # On Toyota the press is read from a message on the dash, which may also show up while the car starts
    in_drive = CS.gearShifter not in (GearShifter.park, GearShifter.reverse, GearShifter.neutral, GearShifter.unknown)
    pressed = any(be.type == ButtonType.lkas and be.pressed for be in CS.buttonEvents)
    if not (self.enabled and in_drive and CS.canValid and pressed):
      return False
    self.paused = not self.paused
    return True
