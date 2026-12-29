from cereal import car
from openpilot.common.params import Params
from openpilot.common.realtime import DT_CTRL

AudibleAlert = car.CarControl.HUDControl.AudibleAlert
ButtonType = car.CarState.ButtonEvent.Type

SHOW_TIME = 1.  # s
SOUND_GAP = 0.1  # s


class BookmarkButton:
  """
  Marks this moment with the distance button on the steering wheel, while cruise control is off.

  There is nothing to keep a distance to then, and without a look at the screen nobody notices that the button
  still changes the driving personality, or experimental mode when it's held.
  """
  def __init__(self, params: Params | None = None):
    params = params or Params()
    self.enabled = params.get_bool("DistanceButtonBookmark")
    self.held = False
    self.time_left = 0.

  @property
  def marked(self) -> bool:
    """Stays on for a while, because feedbackd saves the bookmark and could miss a single message"""
    return self.time_left > 0.

  def update(self, CS, engaged: bool) -> bool:
    """Returns True for as long as the button is used for this, including its release"""
    self.time_left = max(self.time_left - DT_CTRL, 0.)
    if not self.enabled:
      return False

    in_use = self.held
    for be in CS.buttonEvents:
      if be.type != ButtonType.gapAdjustCruise:
        continue
      if be.pressed and CS.canValid and not engaged:
        self.held = in_use = True
        if not self.marked:
          self.time_left = SHOW_TIME
      elif not be.pressed:
        self.held = False
    return in_use


class ReminderGap:
  """
  soundd and the car only play a sound when it changes, but all reminders have the same one, and the car beeps the same way
  for a refusal. So this lets go of it for a moment when the button is pressed right after another reminder, or another
  reminder comes right after the button
  """
  def __init__(self):
    self.alert_type = ''
    self.start_frame = -1
    self.gap_end = -1

  def update(self, AM, frame: int) -> bool:
    alert = AM.current_alert
    start_frame = AM.alerts[alert.alert_type].start_frame if alert.alert_type else -1
    # not when an older one comes back
    if start_frame > self.start_frame and any(t.startswith('bookmarkedByButton') for t in (alert.alert_type, self.alert_type)):
      self.gap_end = frame + round(SOUND_GAP / DT_CTRL)
    self.alert_type = alert.alert_type
    self.start_frame = start_frame
    return frame < self.gap_end and alert.audible_alert in (AudibleAlert.prompt, AudibleAlert.refuse)
