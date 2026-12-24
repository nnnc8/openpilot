import threading
import time

import pytest

import cereal.messaging as messaging
from cereal import car
from opendbc.can import CANPacker
from opendbc.car import gen_empty_fingerprint, structs
from opendbc.car.car_helpers import interfaces
from opendbc.car.toyota.values import CAR
from opendbc.safety.tests.libsafety import libsafety_py
from openpilot.common.params import Params
from openpilot.selfdrive.car.card import Car
from openpilot.selfdrive.car.door_locks import COMMANDS, CONFIRM_TIMEOUT, DIAGNOSTIC_ADDR, REQUEST_TIMEOUT, DoorLocks, is_supported
from openpilot.system.fleetmanager import doors

GearShifter = car.CarState.GearShifter
packer = CANPacker("toyota_nodsu_pt_generated")


def car_state(gear=GearShifter.park, standstill=True, door_open=False):
  return car.CarState.new_message(gearShifter=gear, standstill=standstill, doorOpen=door_open).as_reader()


def request(action="lock", id_="a", time=10.):
  return {"id": id_, "action": action, "time": time}


def report(locks: DoorLocks, locked: bool, bus=0):
  address, dat, _ = packer.make_can_msg("DOOR_LOCKS", bus, {"LOCK_STATUS": not locked})
  locks.update_can([(0, [(address, dat, bus)])])


@pytest.mark.parametrize("action, locked", [("lock", True), ("unlock", False)])
def test_sends_once_and_waits_for_the_car(action, locked):
  locks = DoorLocks()
  report(locks, not locked)
  assert locks.update(request(action), car_state(), 10.1) == [(DIAGNOSTIC_ADDR, COMMANDS[action], 0)]
  assert locks.update(request(action), car_state(), 10.2) == []
  assert locks.state() == {"locked": not locked, "result": None}
  report(locks, locked)
  assert locks.update(request(action), car_state(), 10.3) == []
  assert locks.state() == {"locked": locked, "result": {"id": "a", "status": "done"}}
  assert locks.update(request(action), car_state(), 10.4) == []


def test_sends_once_with_another_request_in_between():
  locks = DoorLocks()
  report(locks, True)
  for id_, action, locked, now in (("a", "unlock", False, 10.), ("b", "lock", True, 10.5)):
    assert len(locks.update(request(action, id_), car_state(), now)) == 1
    report(locks, locked)
    assert locks.update(request(action, id_), car_state(), now + 0.1) == []
  assert locks.update(request("unlock", "a"), car_state(), 10.7) == []


def test_no_answer_from_the_car():
  locks = DoorLocks()
  assert len(locks.update(request(), car_state(), 10.)) == 1
  report(locks, True, bus=2)  # not the car itself
  assert locks.update(request(), car_state(), 10. + CONFIRM_TIMEOUT + 0.1) == []
  assert locks.state() == {"locked": None, "result": {"id": "a", "status": "unconfirmed"}}


@pytest.mark.parametrize("state, action, status", [
  ({"gear": GearShifter.drive}, "lock", "not_parked"),
  ({"gear": GearShifter.unknown}, "unlock", "not_parked"),
  ({"standstill": False}, "unlock", "not_parked"),
  ({"door_open": True}, "lock", "door_open"),
])
def test_refuses(state, action, status):
  locks = DoorLocks()
  assert locks.update(request(action), car_state(**state), 10.) == []
  assert locks.state()["result"] == {"id": "a", "status": status}
  # it isn't sent either when the car is ready later on
  assert locks.update(request(action), car_state(), 10.1) == []


def test_unlocks_with_an_open_door():
  assert len(DoorLocks().update(request("unlock"), car_state(door_open=True), 10.)) == 1


@pytest.mark.parametrize("bad", [None, {}, request("open"), {"id": "a", "action": "lock"}, request(time=10. - REQUEST_TIMEOUT - 0.1), request(time=11.)])
def test_ignores_old_and_bad_requests(bad):
  assert DoorLocks().update(bad, car_state(), 10.) == []


@pytest.mark.parametrize("stock_long", [False, True])
def test_panda_allows_exactly_these_commands(stock_long):
  top_params = int(structs.TopFlags.ToyotaStockLong) if stock_long else 0
  interface = interfaces[CAR.TOYOTA_COROLLA_TSS2]
  CP = interface.get_params(CAR.TOYOTA_COROLLA_TSS2, gen_empty_fingerprint(), [], False, False, top_params, False)
  assert is_supported(CP) == (not stock_long)

  safety = libsafety_py.libsafety
  safety.set_safety_hooks(CP.safetyConfigs[0].safetyModel.raw, CP.safetyConfigs[0].safetyParam)
  safety.init_tests()
  safety.set_controls_allowed(False)  # nobody is driving
  for command in COMMANDS.values():
    assert safety.safety_tx_hook(libsafety_py.make_CANPacket(DIAGNOSTIC_ADDR, 0, command)) == (not stock_long)
  assert not safety.safety_tx_hook(libsafety_py.make_CANPacket(DIAGNOSTIC_ADDR, 0, b"\x40\x05\x30\x11\x00\xc0\x00\x00"))


def test_card_sends_what_the_web_page_asks_for(monkeypatch):
  """The whole way, from the web page to the CAN bus and back. Only the car and the rest of openpilot are missing."""
  params = Params()
  params.put_bool("RemoteDoorLocks", True)
  params.put_bool("OpenpilotEnabledToggle", True)
  interface = interfaces[CAR.TOYOTA_COROLLA_TSS2]
  CP = interface.get_params(CAR.TOYOTA_COROLLA_TSS2, gen_empty_fingerprint(), [], False, False, 0, False)
  card = Car(interface(CP), interface.RadarInterface(CP))
  monkeypatch.setattr(card.sm, "all_alive", lambda *_: True)
  card.initialized_prev = True
  sendcan = messaging.sub_sock("sendcan", timeout=100)

  evt = threading.Event()
  answers: list[str] = []
  threads = [threading.Thread(target=card.params_thread, args=(evt,)),
             threading.Thread(target=lambda: answers.append(doors.move(params, "lock")))]
  locked, commands, total = False, [], 0
  try:
    threads[0].start()
    for frame in range(500):
      address, dat, _ = packer.make_can_msg("DOOR_LOCKS", 0, {"LOCK_STATUS": not locked})
      card.door_locks.update_can([(0, [(address, dat, 0)])])
      card.controls_update(car_state(), car.CarControl.new_message().as_reader())
      card.publish_door_state()
      for msg in messaging.drain_sock(sendcan):
        total += len(msg.sendcan)
        commands += [c.dat for c in msg.sendcan if c.address == DIAGNOSTIC_ADDR and c.dat in COMMANDS.values()]
      locked = bool(commands)
      if frame == 20:
        threads[1].start()
      if answers:
        break
      time.sleep(0.01)
  finally:
    evt.set()
    for thread in threads:
      if thread.ident:
        thread.join()

  assert answers == ["已上鎖"]
  assert commands == [COMMANDS["lock"]]
  assert total > len(commands)  # everything else is still sent
