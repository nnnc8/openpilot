import time

from openpilot.common.params import Params
from openpilot.system.hardware.hw import Paths

OFF = "off"      # openpilot is offroad
PARK = "park"    # the car is on and in park
DRIVE = "drive"  # anything else, including when we don't know

# While the car is in park, the UI writes the seconds since boot here every second
SHARED_PARAMS = f"{Paths.shm_path()}/params"
IN_PARK_TIMEOUT = 5  # s


def get_vehicle_state(params: Params) -> str:
  if not params.get_bool("IsOnroad"):
    return OFF
  in_park = Params(SHARED_PARAMS).get("InPark")
  if in_park is None:
    return DRIVE
  return PARK if 0 <= time.clock_gettime(time.CLOCK_BOOTTIME) - in_park < IN_PARK_TIMEOUT else DRIVE
