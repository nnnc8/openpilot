import multiprocessing
import time

import psutil

from cereal import messaging
from openpilot.common.timeout import Timeout
from openpilot.system.ubloxd import ubloxd


def nav_pvt() -> bytes:
  payload = bytearray(92)
  payload[4:6] = (2026).to_bytes(2, "little")
  payload[6:8] = bytes([12, 30])  # month and day
  frame = b"\xb5\x62\x01\x07" + len(payload).to_bytes(2, "little") + payload
  a = b = 0
  for byte in frame[2:]:
    a = (a + byte) & 0xFF
    b = (b + a) & 0xFF
  return frame + bytes([a, b])


def test_waits_for_messages_without_using_a_core():
  pm = messaging.PubMaster(["ubloxRaw"])
  location = messaging.sub_sock("gpsLocationExternal", timeout=100)
  process = multiprocessing.get_context("fork").Process(target=ubloxd.main, daemon=True)
  process.start()
  try:
    data = nav_pvt()
    received = None
    with Timeout(10, "no location"):
      while received is None:
        msg = messaging.new_message("ubloxRaw", len(data), valid=True)
        msg.ubloxRaw = data
        pm.send("ubloxRaw", msg)
        received = messaging.recv_one(location)
    assert received.which() == "gpsLocationExternal"

    cpu = psutil.Process(process.pid).cpu_times
    before = sum(cpu()[:2])
    time.sleep(1)
    assert sum(cpu()[:2]) - before < 0.3
  finally:
    process.kill()
    process.join()
