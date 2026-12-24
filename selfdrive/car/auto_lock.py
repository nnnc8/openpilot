"""
Decides whether to lock the doors after beepd heard the three beeps for a missing key, see selfdrive/auto_lock/beepd.py.

Only if the beeps came right after the driver's door was opened and closed in park, and all doors are closed. At most once each time
that door closes, so it doesn't lock again after somebody unlocked the doors. Without the beeps the key can still be in the car.
"""
from cereal import car
from openpilot.selfdrive.car.door_locks import DoorLocks

GearShifter = car.CarState.GearShifter

DOORS_ADDR = 0x620
DRIVER_DOOR_OPEN = 0x20  # front left, in byte 5
# s from closing the driver's door until beepd is sure that it were three. The car starts 0.9 s after the door, they take 2.4 s, and
# then it waits 1.8 s for a fourth
MIN_WAIT, MAX_WAIT = 3., 9.
MAX_AGE = 2.  # s of the request


class AutoLock:
  def __init__(self) -> None:
    self.door_open: bool | None = None
    self.opened_in_park = False
    self.closed_at: float | None = None
    self.last_request: float | None = None

  def update_can(self, can_list, now: float) -> None:
    for _, frames in can_list:
      for address, dat, src in frames:
        if address == DOORS_ADDR and src == 0 and len(dat) == 8:
          door_open = bool(dat[5] & DRIVER_DOOR_OPEN)
          if door_open:
            self.closed_at = None
            # it has to be seen opening, it may have been open since the start
            self.opened_in_park |= self.door_open is False
          elif self.door_open and self.opened_in_park:
            self.closed_at = now
            self.opened_in_park = False
          self.door_open = door_open

  def update(self, request: float | None, door_locks: DoorLocks, CS, now: float) -> dict | None:
    """Returns a request for DoorLocks, once"""
    if CS.gearShifter != GearShifter.park or not CS.standstill:
      self.opened_in_park = False
      self.closed_at = None

    if request is None or request == self.last_request:
      return None
    self.last_request = request
    if not 0 <= now - request <= MAX_AGE or self.closed_at is None or not MIN_WAIT <= request - self.closed_at <= MAX_WAIT:
      return None
    if CS.doorOpen or door_locks.locked is not False or door_locks.pending is not None:
      return None
    self.closed_at = None
    return {"id": f"auto {request}", "action": "lock", "time": request}
