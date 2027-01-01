import threading
import time

import pytest

from openpilot.common.params import Params
from openpilot.system.fleetmanager import doors
from openpilot.system.fleetmanager.tests.test_fleet_manager import client, user, vehicle  # noqa: F401
from openpilot.system.fleetmanager.vehicle import DRIVE, OFF, PARK


@pytest.fixture
def card():
  """Answers the next request like card does"""
  params = Params()
  params.put_bool("RemoteDoorLocks", True)
  params.put("DoorLockState", {"locked": False, "result": None})
  requests, threads = [], []

  def answer(status, locked=False):
    def run():
      end = time.monotonic() + 5
      while time.monotonic() < end:
        if request := params.get("DoorLockRequest"):
          requests.append(request)
          return params.put("DoorLockState", {"locked": locked, "result": {"id": request["id"], "status": status}})
        time.sleep(0.01)
    threads.append(threading.Thread(target=run))
    threads[-1].start()
    return requests
  yield answer
  for thread in threads:
    thread.join()


def test_lock(user, vehicle, card):  # noqa: F811
  vehicle(PARK)
  assert user.get("/api/doors").json == {"state": PARK, "enabled": True, "available": True, "locked": False}
  requests = card("done", locked=True)
  response = user.post("/api/doors", json={"action": "lock"})
  assert response.status_code == 200 and response.json["message"] == "已上鎖"
  assert requests[0]["action"] == "lock" and 0 <= time.monotonic() - requests[0]["time"] < 5
  assert user.get("/api/doors").json["locked"]
  assert Params().get("DoorLockRequest") is None


@pytest.mark.parametrize("status", doors.ERRORS)
def test_car_refuses(user, vehicle, card, status):  # noqa: F811
  vehicle(PARK)
  card(status)
  response = user.post("/api/doors", json={"action": "lock"})
  assert response.status_code == 409 and response.json["error"] == doors.ERRORS[status]


def test_no_answer(user, vehicle, card, monkeypatch):  # noqa: F811
  vehicle(PARK)
  monkeypatch.setattr(doors, "ANSWER_TIMEOUT", 0.2)
  assert user.post("/api/doors", json={"action": "unlock"}).status_code == 409
  assert Params().get("DoorLockRequest") is None


def test_only_in_park(user, vehicle, card):  # noqa: F811
  for state in (OFF, DRIVE):
    vehicle(state)
    assert user.post("/api/doors", json={"action": "unlock"}).status_code == 423
  assert Params().get("DoorLockRequest") is None


def test_off_by_default(user, vehicle):  # noqa: F811
  vehicle(PARK)
  assert user.get("/api/doors").json == {"state": PARK, "enabled": False, "available": False, "locked": None}
  assert user.post("/api/doors", json={"action": "lock"}).status_code == 409
  assert "/doors" not in user.get("/").text
  assert user.get("/doors").status_code == 200


def test_other_websites_and_bad_actions(user, vehicle, card):  # noqa: F811
  vehicle(PARK)
  assert user.post("/api/doors", data={"action": "unlock"}).status_code == 400
  assert user.post("/api/doors", json={"action": "open"}).status_code == 409
  assert user.post("/api/doors", json={"action": ["lock"]}).status_code == 409
