"""
Locks and unlocks the doors when the web page asks for it, while the car is on and in park.

The web page can't do this by itself: only card may send CAN messages, and there is no room for another reader of
carState. So the page writes DoorLockRequest, and this answers in DoorLockState.
"""
import time
from typing import Any

from cereal import car
from opendbc.car.can_definitions import CanData
from opendbc.car.structs import CarParams
from opendbc.car.toyota.values import ToyotaSafetyFlags

GearShifter = car.CarState.GearShifter

# what Techstream sends to the body ECU for its door lock test, the panda allows exactly these two
DIAGNOSTIC_ADDR = 0x750
COMMANDS = {
  "lock": b"\x40\x05\x30\x11\x00\x80\x00\x00",
  "unlock": b"\x40\x05\x30\x11\x00\x40\x00\x00",
}

DOOR_LOCKS_ADDR = 0x638
REQUEST_TIMEOUT = 2.  # s, an old request must never move the locks later on
CONFIRM_TIMEOUT = 2.  # s, for the car to report the new state


def is_supported(CP) -> bool:
  """The panda blocks all diagnostic messages when the stock cruise control is used"""
  return (CP.brand == "toyota" and not CP.passive and
          CP.safetyConfigs[-1].safetyModel == CarParams.SafetyModel.toyota and
          not CP.safetyConfigs[-1].safetyParam & ToyotaSafetyFlags.STOCK_LONGITUDINAL.value)


class DoorLocks:
  def __init__(self) -> None:
    self.locked: bool | None = None  # not known until the car says so
    self.last_id: str | None = None
    self.pending: dict[str, Any] | None = None
    self.sent_at = 0.
    self.result: dict[str, str] | None = None

  def update_can(self, can_list) -> None:
    for _, frames in can_list:
      for address, dat, src in frames:
        if address == DOOR_LOCKS_ADDR and src == 0 and len(dat) == 8:
          self.locked = not dat[2] & 0x10

  def update(self, request: dict | None, CS, now: float | None = None) -> list[CanData]:
    """Every request is sent once at most, and gets one result"""
    now = time.monotonic() if now is None else now

    if self.pending is not None:
      if self.locked == (self.pending["action"] == "lock"):
        self._finish("done")
      elif now - self.sent_at > CONFIRM_TIMEOUT:
        self._finish("unconfirmed")
      return []

    if not request or request.get("id") == self.last_id:
      return []
    action, sent = request.get("action"), request.get("time")
    if action not in COMMANDS or not isinstance(sent, int | float) or not 0 <= now - sent <= REQUEST_TIMEOUT:
      self.last_id = request.get("id")
      return []
    self.last_id = request["id"]
    self.pending = request
    if CS.gearShifter != GearShifter.park or not CS.standstill:
      self._finish("not_parked")
    elif action == "lock" and CS.doorOpen:
      self._finish("door_open")
    else:
      self.sent_at = now
      return [CanData(DIAGNOSTIC_ADDR, COMMANDS[action], 0)]
    return []

  def _finish(self, status: str) -> None:
    assert self.pending is not None
    self.result = {"id": self.pending["id"], "status": status}
    self.pending = None

  def state(self) -> dict[str, Any]:
    return {"locked": self.locked, "result": self.result}
