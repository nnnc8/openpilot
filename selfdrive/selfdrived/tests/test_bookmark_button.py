from types import SimpleNamespace

import pytest

from cereal import car, log
from openpilot.common.params import Params
from openpilot.selfdrive.selfdrived.bookmark_button import SHOW_TIME
from openpilot.selfdrive.selfdrived.events import ET
from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD

AudibleAlert = car.CarControl.HUDControl.AudibleAlert
EventName = log.OnroadEvent.EventName
MARKED = EventName.bookmarkedByButton
CHANGES = {EventName.personalityChanged, EventName.experimentalModeSwitched}


class Drive:
  def __init__(self):
    self.selfdrived = SelfdriveD(CP=car.CarParams.new_message(brand='toyota', pcmCruise=True, openpilotLongitudinalControl=True).as_reader())
    self.selfdrived.initialized = True
    self.personality = self.selfdrived.personality
    self.before: set = set()

  def run(self, seconds, *buttons, engaged=False, valid=True):
    """what is new, in order"""
    seen = []
    for i in range(max(round(seconds * 100), 1)):
      events = [{"type": "gapAdjustCruise", "pressed": pressed} for pressed in buttons] if i == 0 else []
      CS = car.CarState.new_message(vEgo=20., gearShifter="drive", canValid=valid, buttonEvents=events,
                                    cruiseState={"available": True, "enabled": engaged}).as_reader()
      self.selfdrived.enabled = engaged
      self.selfdrived.update_events(CS)
      now = set(self.selfdrived.events.names) & {MARKED, *CHANGES}
      seen += now - self.before
      self.before = now
    return seen

  def press(self, seconds=0.2, **kwargs):
    return self.run(seconds, True, **kwargs) + self.run(SHOW_TIME, False, **kwargs)


@pytest.fixture(autouse=True)
def settings():
  params = Params()
  params.put_bool("DistanceButtonBookmark", True)
  return params


@pytest.mark.parametrize("seconds", [0.03, 0.2, 5.])
def test_marks_once_per_press(seconds):
  drive = Drive()
  for _ in range(3):
    assert drive.press(seconds) == [MARKED]
  assert drive.selfdrived.personality == drive.personality
  assert not drive.run(5.)


@pytest.mark.parametrize("seconds, change", [(0.2, EventName.personalityChanged), (2., EventName.experimentalModeSwitched)])
def test_as_before_with_cruise_control(settings, seconds, change):
  assert Drive().press(seconds, engaged=True) == [change]
  settings.remove("DistanceButtonBookmark")
  for engaged in (True, False):
    assert Drive().press(seconds, engaged=engaged) == [change]


def test_a_press_belongs_to_what_it_started_as():
  # cruise control goes on while the button is held
  drive = Drive()
  assert drive.run(0.5, True) == [MARKED]
  assert not drive.run(3., engaged=True)
  assert not drive.run(1., False, engaged=True)
  assert drive.press(engaged=True) == [EventName.personalityChanged]

  # and off
  drive = Drive()
  assert not drive.run(0.5, True, engaged=True)
  assert not drive.run(0.2)
  assert drive.run(1., False) == [EventName.personalityChanged]


def test_not_without_valid_messages():
  assert MARKED not in Drive().press(valid=False)


@pytest.mark.parametrize("name, saved", [("loggerd", False), ("feedbackd", False), ("encoderd", True)])
def test_no_sound_when_it_is_not_saved(name, saved):
  drive = Drive()
  drive.selfdrived.sm.recv_frame['managerState'] = 1
  drive.selfdrived.sm.data['managerState'] = log.ManagerState.new_message(processes=[{"name": name, "shouldBeRunning": True}]).as_reader()
  assert (MARKED in drive.press()) == saved
  assert drive.selfdrived.personality == drive.personality


class Published:
  """the sound in every selfdriveState"""
  def __init__(self):
    self.selfdrived = Drive().selfdrived
    self.selfdrived.startup_event = None
    self.selfdrived.pm = SimpleNamespace(send=self.send)
    self.sounds: list[int] = []

  def send(self, service, msg):
    if service == 'selfdriveState':
      self.sounds.append(msg.selfdriveState.alertSound.raw)

  def run(self, seconds, *buttons, event=None, event_time=0.01):
    self.sounds = []
    for i in range(round(seconds * 100)):
      self.selfdrived.sm.frame += 1
      CS = car.CarState.new_message(vEgo=20., gearShifter="drive", canValid=True, cruiseState={"available": True},
                                    buttonEvents=[{"type": "gapAdjustCruise", "pressed": b} for b in buttons] if i == 0 else []).as_reader()
      self.selfdrived.update_events(CS)
      if event is not None and i < event_time * 100:
        self.selfdrived.events.add(event)
      self.selfdrived.update_alerts(CS)
      self.selfdrived.publish_selfdriveState(CS)
    return self.sounds


NONE, PROMPT = AudibleAlert.none, AudibleAlert.prompt


def test_heard_after_another_reminder():
  drive = Published()
  assert drive.run(2., event=EventName.leadDeparture)[-1] == PROMPT
  assert drive.run(1., True) == [NONE] * 10 + [PROMPT] * 90


def test_another_reminder_is_heard_after_the_button():
  drive = Published()
  assert drive.run(0.8, True, False) == [NONE] * 10 + [PROMPT] * 70
  assert drive.run(1., event=EventName.leadDeparture) == [NONE] * 10 + [PROMPT] * 90


def test_a_refusal_is_heard_after_the_button():
  # the car beeps the same way for both
  drive = Published()
  drive.run(0.8, True, False)
  drive.selfdrived.state_machine.current_alert_types.append(ET.NO_ENTRY)
  assert drive.run(1., event=EventName.doorOpen) == [NONE] * 10 + [AudibleAlert.refuse] * 90


def test_an_alarm_does_not_wait_for_the_button():
  drive = Published()
  drive.run(0.8, True, False)
  assert drive.run(1., event=EventName.brakeHoldLost, event_time=1.) == [AudibleAlert.warningSoft] * 100


def test_an_older_reminder_is_not_heard_again():
  drive = Published()
  drive.run(0.2, event=EventName.leadDeparture)
  # the button's reminder is over after a while, but the other one is still there
  assert drive.run(2.5, True, False) == [NONE] * 10 + [PROMPT] * 240
  assert drive.selfdrived.AM.current_alert.alert_type.startswith('leadDeparture')


def test_sounds_stay_as_they_are_without_the_button(settings):
  settings.remove("DistanceButtonBookmark")
  drive = Published()
  assert drive.run(1., event=EventName.leadDeparture) == [PROMPT] * 100
