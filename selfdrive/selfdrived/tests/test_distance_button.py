from cereal import car, log
from openpilot.common.params import Params
from openpilot.selfdrive.selfdrived.events import Events
from openpilot.top.selfdrive.car.cruise_helpers import CruiseHelper, DISTANCE_LONG_PRESS

ButtonType = car.CarState.ButtonEvent.Type
EventName = log.OnroadEvent.EventName


def frame(pressed=None):
  CS = car.CarState.new_message()
  CS.cruiseState.available = True
  if pressed is not None:
    CS.buttonEvents = [car.CarState.ButtonEvent(type=ButtonType.gapAdjustCruise, pressed=pressed)]
  return CS.as_reader()


class TestDistanceButton:
  def setup_method(self):
    self.params = Params()
    self.params.put_bool("ExperimentalMode", False)
    self.helper = CruiseHelper(car.CarParams.new_message(openpilotLongitudinalControl=True))
    self.events = Events()

  def update(self, *frames):
    for CS in frames:
      self.helper.update(CS, self.events, experimental_mode=False)

  def test_holding_it_switches_experimental_mode_once(self):
    self.update(frame(pressed=True), *[frame()] * (DISTANCE_LONG_PRESS - 2))
    assert EventName.experimentalModeSwitched not in self.events.names

    self.update(*[frame()] * DISTANCE_LONG_PRESS)
    assert self.events.names.count(EventName.experimentalModeSwitched) == 1
    assert self.helper.experimental_mode_switched

  def test_many_short_presses_change_nothing(self):
    for _ in range(2 * DISTANCE_LONG_PRESS):
      self.update(frame(pressed=True), *[frame()] * 5, frame(pressed=False), *[frame()] * 5)
    assert not self.helper.experimental_mode_switched
    assert len(self.events) == 0
    assert not self.params.get_bool("ExperimentalMode")
