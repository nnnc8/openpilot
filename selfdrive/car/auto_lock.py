"""
Decides whether to lock the doors after beepd heard the warning for a missing key, see selfdrive/auto_lock/beepd.py.

Only if the warning started right after the driver's door was opened and closed in park, and all doors are closed. At most once each time
that door closes, so it doesn't lock again after somebody unlocked the doors. Without the warning the key can still be in the car.
"""
from cereal import car
from openpilot.selfdrive.car.door_locks import DoorLocks

GearShifter = car.CarState.GearShifter

DOORS_ADDR = 0x620
DRIVER_DOOR_OPEN = 0x20  # front left, in byte 5
MIN_WAIT, MAX_WAIT = 0.3, 2.5  # s from closing the driver's door to the start of the warning, it was 0.7 to 1 s
LOCK_DELAY = 3.  # s after the start of the warning, the last of its beeps is 2.3 s after it
MAX_AGE = 5.  # s after the start of the warning


class AutoLock:
  def __init__(self) -> None:
    self.door_open: bool | None = None
    self.opened_in_park = False
    self.closed_at: float | None = None
    self.last_warning: float | None = None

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

  def update(self, warning: float | None, door_locks: DoorLocks, CS, now: float) -> dict | None:
    """Takes when the last warning started, and returns a request for DoorLocks, once"""
    if CS.gearShifter != GearShifter.park or not CS.standstill:
      self.opened_in_park = False
      self.closed_at = None

    if warning is None or warning == self.last_warning or 0 <= now - warning < LOCK_DELAY:
      return None
    self.last_warning = warning
    if not 0 <= now - warning <= MAX_AGE or self.closed_at is None or not MIN_WAIT <= warning - self.closed_at <= MAX_WAIT:
      return None
    if CS.doorOpen or door_locks.locked is not False or door_locks.pending is not None:
      return None
    self.closed_at = None
    return {"id": f"auto {warning}", "action": "lock", "time": now}
