"""
The brake hold (AleSato's Automatic Brake Hold) keeps a hybrid without an electronic parking brake at standstill once
openpilot no longer does. How openpilot got the car to stop must not matter to it, so this drives a Corolla Hybrid
through a stop with the real car interface and longitudinal controller, and looks at what ends up on the CAN bus.
"""
import pytest

from cereal import car
from opendbc.can import CANPacker, CANParser
from opendbc.car import Bus, gen_empty_fingerprint, structs
from opendbc.car.car_helpers import interfaces
from opendbc.car.common.conversions import Conversions as CV
from opendbc.car.toyota.values import CAR, DBC, ToyotaFlags
from openpilot.common.params import Params
from openpilot.common.realtime import DT_CTRL
from openpilot.selfdrive.controls.lib.longcontrol import LongControl, LongCtrlState

ACCEL_LIMITS = (-3.5, 2.0)
BRAKE_HOLD_ADDR = 0x344  # PRE_COLLISION_2
HOLD_AFTER = 1.  # s, standstill time before the hold takes over


class HybridCorolla:
  def __init__(self, smooth_stops: bool):
    Params().put_bool("SmoothStops", smooth_stops)
    interface = interfaces[CAR.TOYOTA_COROLLA_TSS2]
    hybrid_ecu = structs.CarParams.CarFw(ecu=structs.CarParams.Ecu.hybrid)
    self.CP = interface.get_params(CAR.TOYOTA_COROLLA_TSS2, gen_empty_fingerprint(), [hybrid_ecu], False, False,
                                   int(structs.TopFlags.ToyotaAutoBrakeHold), False)
    assert self.CP.flags & ToyotaFlags.HYBRID and self.CP.flags & ToyotaFlags.AUTO_BRAKE_HOLD and self.CP.openpilotLongitudinalControl

    self.CI = interface(self.CP)
    self.LoC = LongControl(self.CP)
    self.packer = CANPacker(DBC[self.CP.carFingerprint][Bus.pt])
    self.hold_parser = CANParser(DBC[self.CP.carFingerprint][Bus.pt], [("PRE_COLLISION_2", 0)], 0)
    self.v_ego, self.accel, self.frame = 0., 0., 0

  def step(self, engaged: bool, gas: bool = False, main_on: bool = True, gear: int = 0):
    """10 ms of driving: the car moves the way openpilot told it to, the driver only touches what is passed in"""
    self.v_ego = max(self.v_ego + self.accel * DT_CTRL, 0.)
    wheels = dict.fromkeys(("WHEEL_SPEED_FR", "WHEEL_SPEED_FL", "WHEEL_SPEED_RR", "WHEEL_SPEED_RL"), self.v_ego * CV.MS_TO_KPH)
    now = int(self.frame * DT_CTRL * 1e9)
    self.CI.update([(now, [
      self.packer.make_can_msg("WHEEL_SPEEDS", 0, wheels),
      self.packer.make_can_msg("PCM_CRUISE", 0, {"GAS_RELEASED": not gas, "CRUISE_ACTIVE": engaged, "CRUISE_STATE": 8 if engaged else 0}),
      self.packer.make_can_msg("PCM_CRUISE_2", 0, {"MAIN_ON": main_on}),
      self.packer.make_can_msg("GEAR_PACKET", 0, {"GEAR": gear}),
      self.packer.make_can_msg("PRE_COLLISION_2", 2, {}),
    ])])
    CS = self.CI.CS.out

    CC = car.CarControl.new_message(enabled=engaged, longActive=engaged)
    stopping = self.v_ego < 0.8
    CC.actuators.accel = self.accel = self.LoC.update(engaged, CS, -0.8 * min(self.v_ego, 1.), stopping, ACCEL_LIMITS)
    CC.actuators.longControlState = self.LoC.long_control_state
    _, can_sends = self.CI.apply(CC.as_reader(), now)
    self.frame += 1
    return CS, can_sends

  def drive(self, seconds: float, **kwargs):
    return [self.step(**kwargs) for _ in range(round(seconds / DT_CTRL))]

  def stop_and_cancel(self):
    self.v_ego = 3.
    engaged = self.drive(12., engaged=True)
    assert engaged[-1][0].standstill and self.LoC.long_control_state == LongCtrlState.stopping
    # openpilot holds the car itself here
    assert not any(CS.brakeholdGovernor for CS, _ in engaged)
    assert self.accel < -0.3
    return self.drive(5., engaged=False)

  def braking(self, can_sends) -> bool:
    self.hold_parser.update([(0, [msg for msg in can_sends if msg[0] == BRAKE_HOLD_ADDR])])
    return self.hold_parser.vl["PRE_COLLISION_2"]["DSS1GDRV"] < 0


class TestToyotaBrakeHold:
  @pytest.mark.parametrize("smooth_stops", [False, True])
  def test_takes_over_after_a_stop(self, smooth_stops):
    corolla = HybridCorolla(smooth_stops)
    held = corolla.stop_and_cancel()

    first = next(i for i, (CS, _) in enumerate(held) if CS.brakeholdGovernor)
    assert first * DT_CTRL == pytest.approx(HOLD_AFTER, abs=0.05)
    assert all(CS.brakeholdGovernor for CS, _ in held[first:])
    assert not corolla.braking(held[first - 2][1])
    # the message goes out every other frame
    assert corolla.braking(held[first][1] + held[first + 1][1])
    assert all(corolla.braking(can_sends) for _, can_sends in held[first + 2:])

  @pytest.mark.parametrize("smooth_stops", [False, True])
  @pytest.mark.parametrize("driver", [{"gas": True}, {"main_on": False}, {"gear": 32}, {"gear": 16}])
  def test_lets_go(self, smooth_stops, driver):
    corolla = HybridCorolla(smooth_stops)
    corolla.stop_and_cancel()
    CS, _ = corolla.step(engaged=False, **driver)
    assert not CS.brakeholdGovernor
    assert not any(corolla.braking(can_sends) for _, can_sends in corolla.drive(0.5, engaged=False, **driver))

  def test_smooth_stops_changes_nothing_on_the_bus(self):
    stock, smooth = ([can_sends for _, can_sends in HybridCorolla(on).stop_and_cancel()] for on in (False, True))
    assert stock == smooth
