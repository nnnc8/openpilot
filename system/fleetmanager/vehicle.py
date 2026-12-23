from openpilot.common.params import Params

OFF = "off"      # openpilot is offroad: everything is allowed
PARK = "park"    # the car is on and in park: playing and copying is allowed, encoding isn't
DRIVE = "drive"  # anything else, including when we don't know


def get_vehicle_state(params: Params) -> str:
  if not params.get_bool("IsOnroad"):
    return OFF
  return PARK if params.get_bool("InPark") else DRIVE
