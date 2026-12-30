import os
import pty
import pytest
import random
import threading
import time

import cereal.messaging as messaging
from cereal.services import SERVICE_LIST
from openpilot.common.gpio import gpio_read
from openpilot.selfdrive.test.helpers import with_processes
from openpilot.system.manager.process_config import managed_processes
from openpilot.system.hardware.tici.pins import GPIO
from openpilot.system.ubloxd import pigeond


def test_receives_everything_without_polling_all_the_time(monkeypatch):
  ublox, tty = pty.openpty()
  monkeypatch.setattr(pigeond, "UBLOX_TTY", os.ttyname(tty))
  sent, received = [], []

  class PubMaster:
    def __init__(self, services):
      pass

    def send(self, service, msg):
      received.append(msg.ubloxRaw)

  def init(pigeon):
    pigeon.set_baud(460800)
    threading.Thread(target=send).start()

  def send():
    for _ in range(20):
      time.sleep(0.04)
      sent.append(bytes(random.choices(range(1, 256), k=1500)))  # it starts again when it reads a zero first
      os.write(ublox, sent[-1])

  reads = 0
  receive = pigeond.TTYPigeon.receive

  def count_reads(self):
    nonlocal reads
    reads += 1
    return receive(self)

  monkeypatch.setattr(pigeond, "init", init)
  monkeypatch.setattr(pigeond.messaging, "PubMaster", PubMaster)
  monkeypatch.setattr(pigeond.TTYPigeon, "receive", count_reads)
  monkeypatch.setattr(pigeond.cloudlog, "warning", lambda *args: None)
  try:
    pigeond.run_receiving(duration=2)
  finally:
    os.close(ublox)
    os.close(tty)
  assert len(sent) == 20
  assert b"".join(received) == b"".join(sent)
  assert reads < 400  # it was more than 1500


# TODO: test TTFF when we have good A-GNSS
@pytest.mark.tici
class TestPigeond:

  def teardown_method(self):
    managed_processes['pigeond'].stop()

  @with_processes(['pigeond'])
  def test_frequency(self):
    sm = messaging.SubMaster(['ubloxRaw'])

    # setup time
    for _ in range(int(5 * SERVICE_LIST['ubloxRaw'].frequency)):
      sm.update()

    for _ in range(int(10 * SERVICE_LIST['ubloxRaw'].frequency)):
      sm.update()
      assert sm.all_checks()

  def test_startup_time(self):
    for _ in range(5):
      sm = messaging.SubMaster(['ubloxRaw'])
      managed_processes['pigeond'].start()

      start_time = time.monotonic()
      for __ in range(10):
        sm.update(1 * 1000)
        if sm.updated['ubloxRaw']:
          break
      assert sm.recv_frame['ubloxRaw'] > 0, "pigeond didn't start outputting messages in time"

      et = time.monotonic() - start_time
      assert et < 5, f"pigeond took {et:.1f}s to start"
      managed_processes['pigeond'].stop()

  def test_turns_off_ublox(self):
    for s in (0.1, 0.5, 1, 5):
      managed_processes['pigeond'].start()
      time.sleep(s)
      managed_processes['pigeond'].stop()

      assert gpio_read(GPIO.UBLOX_RST_N) == 0
      assert gpio_read(GPIO.GNSS_PWR_EN) == 0
