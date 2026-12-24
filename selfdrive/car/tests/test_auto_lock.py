import threading
import time

import pytest

import cereal.messaging as messaging
from cereal import car
from opendbc.can import CANPacker
from opendbc.car import gen_empty_fingerprint, structs
from opendbc.car.car_helpers import interfaces
from opendbc.car.toyota.values import CAR
from openpilot.common.params import Params
from openpilot.selfdrive.car.auto_lock import DOORS_ADDR, DRIVER_DOOR_OPEN, LOCK_DELAY, MAX_AGE, MAX_WAIT, MIN_WAIT, AutoLock
from openpilot.selfdrive.car.card import Car
from openpilot.selfdrive.car.door_locks import COMMANDS, DIAGNOSTIC_ADDR, DoorLocks

GearShifter = car.CarState.GearShifter
PASSENGER_DOOR_OPEN = 0x10
packer = CANPacker("toyota_nodsu_pt_generated")


def car_state(gear=GearShifter.park, standstill=True, door_open=False):
  return car.CarState.new_message(gearShifter=gear, standstill=standstill, doorOpen=door_open).as_reader()


def doors(value, bus=0):
  return [(0, [(DOORS_ADDR, bytes([0, 0, 0, 0, 0, value, 0, 0]), bus)])]


def lock_status(locked):
  return [(0, [packer.make_can_msg("DOOR_LOCKS", 0, {"LOCK_STATUS": not locked})])]


class Parked:
  """The driver's door closes at 14 s, and the doors are unlocked"""
  def __init__(self, get_out=True):
    self.auto_lock, self.door_locks = AutoLock(), DoorLocks()
    self.door_locks.update_can(lock_status(False))
    self.auto_lock.update_can(doors(0), 1.)
    if get_out:
      self.auto_lock.update_can(doors(DRIVER_DOOR_OPEN), 10.)
      self.update(None, 12., door_open=True)
      self.auto_lock.update_can(doors(0), 14.)

  def update(self, request, now, **state):
    return self.auto_lock.update(request, self.door_locks, car_state(**state), now)


def test_locks_once():
  parked = Parked()
  assert parked.update(None, 14.5) is None
  assert parked.update(15., 15. + LOCK_DELAY - 0.1) is None  # the car is still beeping
  assert parked.update(15., 18.1) == {"id": "auto 15.0", "action": "lock", "time": 18.1}
  assert parked.update(15., 18.2) is None
  # somebody unlocked the doors, and the driver's door stayed closed
  assert parked.update(16., 19.1) is None
  # the next time
  parked.auto_lock.update_can(doors(DRIVER_DOOR_OPEN), 30.)
  parked.auto_lock.update_can(doors(0), 32.)
  assert parked.update(33., 36.1)


@pytest.mark.parametrize("state", [{"gear": GearShifter.drive}, {"gear": GearShifter.unknown}, {"standstill": False}, {"door_open": True}])
def test_only_parked_with_closed_doors(state):
  parked = Parked()
  assert parked.update(15., 18.1, **state) is None
  assert parked.update(15., 18.2) is None  # it doesn't come back


@pytest.mark.parametrize("state", [{"gear": GearShifter.drive}, {"standstill": False}])
def test_moved_during_the_warning(state):
  parked = Parked()
  assert parked.update(15., 16., **state) is None
  assert parked.update(15., 18.1) is None


def test_door_opened_during_the_warning():
  parked = Parked()
  assert parked.update(15., 16.) is None
  parked.auto_lock.update_can(doors(DRIVER_DOOR_OPEN), 16.5)
  assert parked.update(15., 18.1) is None
  # and closed again, the warning was for the time before
  parked = Parked()
  parked.auto_lock.update_can(doors(DRIVER_DOOR_OPEN), 16.5)
  parked.auto_lock.update_can(doors(0), 17.5)
  assert parked.update(15., 18.1) is None


def test_warning_has_to_follow_the_door():
  assert Parked(get_out=False).update(15., 18.1) is None
  for wait in (-1., MIN_WAIT - 0.1, MAX_WAIT + 0.1):
    assert Parked().update(14. + wait, 14. + wait + LOCK_DELAY + 0.1) is None
  assert Parked().update(15., 15. + MAX_AGE + 0.1) is None
  assert Parked().update(16., 15.) is None


def test_only_the_drivers_door():
  parked = Parked(get_out=False)
  parked.auto_lock.update_can(doors(PASSENGER_DOOR_OPEN), 10.)
  parked.auto_lock.update_can(doors(0), 14.)
  parked.auto_lock.update_can(doors(DRIVER_DOOR_OPEN, bus=2), 14.1)  # not the car itself
  parked.auto_lock.update_can(doors(0, bus=2), 14.2)
  assert parked.update(15., 18.1) is None


def test_door_was_already_open():
  parked = Parked(get_out=False)
  parked.auto_lock = AutoLock()
  parked.auto_lock.update_can(doors(DRIVER_DOOR_OPEN), 10.)
  parked.auto_lock.update_can(doors(0), 14.)
  assert parked.update(15., 18.1) is None


def test_door_opened_before_park():
  parked = Parked(get_out=False)
  parked.auto_lock.update_can(doors(DRIVER_DOOR_OPEN), 10.)
  parked.update(None, 11., gear=GearShifter.drive)
  parked.auto_lock.update_can(doors(0), 14.)
  assert parked.update(15., 18.1) is None


@pytest.mark.parametrize("locked", [True, None])
def test_only_when_unlocked(locked):
  parked = Parked()
  parked.door_locks.locked = locked
  assert parked.update(15., 18.1) is None


def test_waits_for_the_phone():
  parked = Parked()
  parked.door_locks.update({"id": "phone", "action": "lock", "time": 18.}, car_state(), 18.)
  assert parked.door_locks.pending
  assert parked.update(15., 18.1) is None


@pytest.mark.parametrize("enabled", [False, True])
def test_card(monkeypatch, enabled):
  """From the param of beepd to the CAN bus. A request of the web page has to stay without effect, because that isn't turned on"""
  params = Params()
  params.put_bool("RemoteDoorLocks", False)
  params.put_bool("AutoLockDoors", enabled)
  params.put_bool("OpenpilotEnabledToggle", True)
  interface = interfaces[CAR.TOYOTA_COROLLA_TSS2]
  CP = interface.get_params(CAR.TOYOTA_COROLLA_TSS2, gen_empty_fingerprint(), [], False, False, 0, False)
  card = Car(interface(CP), interface.RadarInterface(CP))
  assert (card.auto_lock is not None) == (card.door_locks is not None) == enabled
  monkeypatch.setattr(card.sm, "all_alive", lambda *_: True)
  card.initialized_prev = True
  sendcan = messaging.sub_sock("sendcan", timeout=100)

  now = time.monotonic()
  if enabled:
    card.door_locks.update_can(lock_status(False))
    for value, t in ((0, now - 20), (DRIVER_DOOR_OPEN, now - 10), (0, now - 5)):
      card.auto_lock.update_can(doors(value), t)
  params.put("AutoLockRequest", now - 4)
  params.put("DoorLockRequest", {"id": "a", "action": "unlock", "time": now})

  evt = threading.Event()
  thread = threading.Thread(target=card.params_thread, args=(evt,))
  commands, total = [], 0
  try:
    thread.start()
    for _ in range(50):
      card.controls_update(car_state(), car.CarControl.new_message().as_reader())
      for msg in messaging.drain_sock(sendcan):
        total += len(msg.sendcan)
        commands += [c.dat for c in msg.sendcan if c.address == DIAGNOSTIC_ADDR and c.dat in COMMANDS.values()]
      time.sleep(0.01)
  finally:
    evt.set()
    thread.join()
  assert commands == ([COMMANDS["lock"]] if enabled else [])
  assert total > len(commands)


def test_not_with_the_stock_cruise_control():
  """The panda blocks the command then"""
  Params().put_bool("AutoLockDoors", True)
  interface = interfaces[CAR.TOYOTA_COROLLA_TSS2]
  CP = interface.get_params(CAR.TOYOTA_COROLLA_TSS2, gen_empty_fingerprint(), [], False, False, int(structs.TopFlags.ToyotaStockLong), False)
  assert Car(interface(CP), interface.RadarInterface(CP)).auto_lock is None
