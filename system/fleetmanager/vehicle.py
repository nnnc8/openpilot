from openpilot.common.params import Params

OFF = "off"      # openpilot is offroad
PARK = "park"    # the car is on and in park
DRIVE = "drive"  # anything else, including when we don't know


def get_vehicle_state(params: Params) -> str:
  if not params.get_bool("IsOnroad"):
    return OFF
  return PARK if params.get_bool("InPark") else DRIVE
