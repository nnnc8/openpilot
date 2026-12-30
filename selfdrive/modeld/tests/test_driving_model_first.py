import threading
import time

import pytest

from cereal import messaging
from openpilot.selfdrive.modeld.dmonitoringmodeld import DRIVING_MODEL_TIMEOUT, wait_for_driving_model

FRAME = 50_000_000  # ns
NOW = 1000 * FRAME  # when the driver camera's picture was taken


def odometry(timestamp_eof: int):
  msg = messaging.new_message("cameraOdometry", valid=True)
  msg.cameraOdometry.timestampEof = timestamp_eof
  return msg


class Modeld:
  """sends the end of the driving model for the given frames, some seconds from now"""
  def __init__(self):
    self.pm = messaging.PubMaster(["cameraOdometry"])
    self.sm = messaging.SubMaster(["liveCalibration", "cameraOdometry"], poll="cameraOdometry")
    self.timers = []

  def sent(self, timestamp_eof: int):
    self.pm.send("cameraOdometry", odometry(timestamp_eof))
    self.sm.update(100)
    assert self.sm["cameraOdometry"].timestampEof == timestamp_eof

  def will_send(self, seconds: float, timestamp_eof: int):
    self.timers.append(threading.Timer(seconds, lambda: self.pm.send("cameraOdometry", odometry(timestamp_eof))))
    self.timers[-1].start()

  def waited(self, timestamp_eof: int = NOW) -> float:
    start = time.monotonic()
    wait_for_driving_model(self.sm, timestamp_eof)
    return time.monotonic() - start


@pytest.fixture
def modeld():
  modeld = Modeld()
  yield modeld
  for timer in modeld.timers:
    timer.join()


class TestDrivingModelFirst:
  def test_waits_until_the_driving_model_is_done(self, modeld):
    modeld.sent(NOW - FRAME)
    modeld.will_send(0.015, NOW)
    assert 0.014 < modeld.waited() < DRIVING_MODEL_TIMEOUT
    assert modeld.sm["cameraOdometry"].timestampEof == NOW

  @pytest.mark.parametrize("apart", [-5_000_000, 5_000_000])
  def test_cameras_a_little_apart(self, modeld, apart):
    modeld.sent(NOW + apart)
    assert modeld.waited() < 0.01

  def test_late_result_of_the_frame_before(self, modeld):
    modeld.sent(NOW - 2 * FRAME)
    modeld.will_send(0.005, NOW - FRAME)
    modeld.will_send(0.018, NOW)
    assert 0.017 < modeld.waited() < DRIVING_MODEL_TIMEOUT

  def test_slow_driving_model(self, modeld):
    modeld.sent(NOW - FRAME)
    assert DRIVING_MODEL_TIMEOUT - 0.001 < modeld.waited() < DRIVING_MODEL_TIMEOUT + 0.02

  def test_driver_view_without_modeld(self, modeld):
    assert modeld.waited() < 0.01

  def test_modeld_stopped(self, modeld):
    modeld.sent(NOW - FRAME)
    modeld.sm.recv_time["cameraOdometry"] -= 1.
    assert modeld.waited() < 0.01

  def test_calibration_that_came_while_waiting(self, modeld):
    pm = messaging.PubMaster(["liveCalibration"])
    modeld.sent(NOW - FRAME)
    msg = messaging.new_message("liveCalibration", valid=True)
    msg.liveCalibration.rpyCalib = [0., 0.01, 0.02]
    pm.send("liveCalibration", msg)
    modeld.will_send(0.01, NOW)
    modeld.waited()
    assert modeld.sm.seen["liveCalibration"]
    assert list(modeld.sm["liveCalibration"].rpyCalib) == pytest.approx([0., 0.01, 0.02])
