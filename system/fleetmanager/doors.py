"""Asks card to lock or unlock the doors, see selfdrive/car/door_locks.py. Also starts the test in selfdrive/car/key_probe.py."""
import threading
import time
import uuid

from openpilot.common.params import Params

ANSWER_TIMEOUT = 5.  # s, longer than card needs to send the command and wait for the car

MESSAGES = {"lock": "已上鎖", "unlock": "已解鎖"}
ERRORS = {
  "not_parked": "車子要停好並打到 P 檔",
  "door_open": "有車門沒關好，沒有上鎖",
  "unconfirmed": "指令已送出，但車子沒有回報結果。請拉門把確認",
}

_busy = threading.Lock()


class DoorError(Exception):
  pass


def is_enabled(params: Params) -> bool:
  return bool(params.get_bool("RemoteDoorLocks"))


def read_state(params: Params) -> dict:
  """available is False when the setting was turned on after the car was started, or when the car can't do this"""
  state = params.get("DoorLockState")
  return {"available": state is not None, "locked": state["locked"] if state else None}


def start_key_test(params: Params) -> None:
  """openpilot restarts for this, and stays off until the test is over"""
  if not is_enabled(params):
    raise DoorError("車門鎖功能還沒啟用")
  if params.get_bool("IsEngaged"):
    raise DoorError("先解除 openpilot，再開始測試")
  params.put("KeyProbeState", {"phase": "starting"})
  params.put("KeyProbeRequest", time.monotonic())
  params.put_bool("OnroadCycleRequested", True)


def move(params: Params, action) -> str:
  if not isinstance(action, str) or action not in MESSAGES:
    raise DoorError("不認得的指令")
  if not is_enabled(params) or not read_state(params)["available"]:
    raise DoorError("車門鎖功能還沒啟用")
  if not _busy.acquire(blocking=False):
    raise DoorError("上一個指令還在處理")
  try:
    request_id = uuid.uuid4().hex
    params.put("DoorLockRequest", {"id": request_id, "action": action, "time": time.monotonic()})
    end = time.monotonic() + ANSWER_TIMEOUT
    while time.monotonic() < end:
      result = (params.get("DoorLockState") or {}).get("result")
      if result and result["id"] == request_id:
        if result["status"] == "done":
          return MESSAGES[action]
        raise DoorError(ERRORS[result["status"]])
      time.sleep(0.1)
    raise DoorError("裝置沒有回應。請拉門把確認")
  finally:
    params.remove("DoorLockRequest")
    _busy.release()
