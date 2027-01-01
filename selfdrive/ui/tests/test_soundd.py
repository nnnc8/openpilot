from cereal import car, custom, log
from cereal import messaging
from cereal.messaging import SubMaster, PubMaster
import numpy as np
import pytest
from opendbc.car.toyota.values import ToyotaFlags
from openpilot.common.params import Params
from openpilot.selfdrive.ui.soundd import BRAKEHOLD_VOLUME_BOOST, SAMPLE_RATE, SELFDRIVE_STATE_TIMEOUT, SERVICES, Soundd, check_selfdrive_timeout_alert

import time

AudibleAlert = car.CarControl.HUDControl.AudibleAlert


class TestSoundd:
  def test_check_selfdrive_timeout_alert(self):
    sm = SubMaster(['selfdriveState'])
    pm = PubMaster(['selfdriveState'])

    for _ in range(100):
      cs = messaging.new_message('selfdriveState')
      cs.selfdriveState.enabled = True

      pm.send("selfdriveState", cs)

      time.sleep(0.01)

      sm.update(0)

      assert not check_selfdrive_timeout_alert(sm)

    for _ in range(SELFDRIVE_STATE_TIMEOUT * 110):
      sm.update(0)
      time.sleep(0.01)

    assert check_selfdrive_timeout_alert(sm)

  def test_alarm_without_selfdrived_while_the_always_on_steering_goes_on(self, monkeypatch):
    now = 1000.
    monkeypatch.setattr(time, 'monotonic', lambda: now)

    def sounds(warning=True, steers_from=0., steers_until=1000., controlsd=True, enabled=False, seen=True):
      """when, in seconds after the last message of selfdrived"""
      nonlocal now
      Params().put_bool("AssistLossWarning", warning)
      soundd = Soundd()
      sm = SubMaster(SERVICES)
      sm.data['selfdriveState'] = log.SelfdriveState.new_message(enabled=enabled).as_reader()
      sm.seen['selfdriveState'] = seen
      sm.recv_time['selfdriveState'] = 1000.
      sm.alive['topControlsState'] = controlsd
      times = []
      for i in range(60 * 20):
        now = 1000. + i / 20
        sm.data['topControlsState'] = custom.TopControlsState.new_message(alkaActive=steers_from <= i / 20 < steers_until).as_reader()
        soundd.get_audible_alert(sm)
        soundd.get_sound_data(SAMPLE_RATE // 20)
        if soundd.current_alert == AudibleAlert.warningImmediate:
          times.append(i / 20)
      return (times[0], times[-1]) if times else None

    assert sounds() == pytest.approx((5., 15.), abs=0.11)
    assert sounds(steers_from=10.) == pytest.approx((10., 20.), abs=0.11)  # drives off
    assert sounds(steers_from=30.) == pytest.approx((30., 40.), abs=0.11)
    assert sounds(steers_from=30., steers_until=31.) == pytest.approx((30., 40.), abs=0.11)
    for kwargs in ({"warning": False}, {"steers_from": 100.}, {"controlsd": False}, {"seen": False}):
      assert sounds(**kwargs) is None
    # as before
    for warning in (True, False):
      assert sounds(warning=warning, steers_from=100., enabled=True) == pytest.approx((5., 15.), abs=0.11)
    # one alarm, not two
    assert sounds(enabled=True) == pytest.approx((5., 15.), abs=0.11)

  @pytest.mark.parametrize("warning, ends", [(True, True), (False, False)])
  def test_sound_of_a_stopped_selfdrived_ends(self, monkeypatch, warning, ends):
    now = 1000.
    monkeypatch.setattr(time, 'monotonic', lambda: now)
    Params().put_bool("AssistLossWarning", warning)
    soundd = Soundd()
    sm = SubMaster(SERVICES)
    sm.data['selfdriveState'] = log.SelfdriveState.new_message(alertSound=AudibleAlert.promptRepeat).as_reader()
    sm.seen['selfdriveState'] = True
    sm.recv_time['selfdriveState'] = 1000.
    for i in range(20 * 20):
      now = 1000. + i / 20
      sm.updated['selfdriveState'] = i == 0
      soundd.get_audible_alert(sm)
      soundd.get_sound_data(SAMPLE_RATE // 20)
    assert (soundd.current_alert == AudibleAlert.none) == ends

  @pytest.mark.parametrize("before", [0.2, 1., 3.])
  def test_the_distance_button_is_heard_after_another_reminder(self, before):
    Params().put_bool("DistanceButtonBookmark", True)
    soundd = Soundd()
    soundd.current_volume = 1.
    sm = SubMaster(SERVICES)
    sm.updated['selfdriveState'] = True

    def heard(seconds, sound, alert_type):
      sm.data['selfdriveState'] = log.SelfdriveState.new_message(alertSound=sound, alertType=alert_type).as_reader()
      starts = 0
      for _ in range(round(seconds * 20)):
        soundd.get_audible_alert(sm)
        starts += sound != AudibleAlert.none and soundd.current_sound_frame == 0
        soundd.get_sound_data(SAMPLE_RATE // 20)
      return starts

    assert heard(before, AudibleAlert.prompt, 'leadDeparture/permanent') == 1
    for _ in range(3):
      heard(0.1, AudibleAlert.none, 'bookmarkedByButton/permanent')
      assert heard(before, AudibleAlert.prompt, 'bookmarkedByButton/permanent') == 1
      assert not heard(1., AudibleAlert.prompt, 'leadDeparture/permanent')
      # and the other way round
      heard(0.1, AudibleAlert.none, 'greenLight/permanent')
      assert heard(before, AudibleAlert.prompt, 'greenLight/permanent') == 1
      # not when it comes back after something without a sound, while it still plays
      if before < 1.2:
        heard(0.2, AudibleAlert.none, 'preDriverDistracted/permanent')
        assert not heard(0.2, AudibleAlert.prompt, 'greenLight/permanent')

  def test_an_alarm_after_a_muted_sound(self):
    Params().put_bool("QuietDrive", True)
    soundd = Soundd()
    soundd.current_volume = 1.
    for sound, heard in [(AudibleAlert.engage, False), (AudibleAlert.warningSoft, True), (AudibleAlert.disengage, False), (AudibleAlert.prompt, True)]:
      soundd.update_alert(sound)
      assert np.any(np.abs([soundd.get_sound_data(4096) for _ in range(5)]) > 0.01) == heard

  # TODO: add test with micd for checking that soundd actually outputs sounds

  def test_engage_brakehold_has_extra_gain(self):
    soundd = Soundd.__new__(Soundd)
    soundd.loaded_sounds = {
      AudibleAlert.engage: np.array([0.25, -0.25], dtype=np.float32),
      AudibleAlert.engageBrakehold: np.array([0.7, -0.7], dtype=np.float32),
    }
    soundd.current_sound_frame = 0
    soundd.current_volume = 1.0
    soundd.quiet_drive = False

    soundd.current_alert = AudibleAlert.engage
    standard = soundd.get_sound_data(2)

    soundd.current_alert = AudibleAlert.engageBrakehold
    soundd.current_sound_frame = 0
    boosted = soundd.get_sound_data(2)

    assert np.allclose(standard, np.array([0.25, -0.25], dtype=np.float32))
    assert np.allclose(boosted, np.array([1.0, -1.0], dtype=np.float32))
    assert BRAKEHOLD_VOLUME_BOOST > 1.0

  def test_the_car_plays_the_reminders(self):
    def alert_after(sound, flags, passive=False):
      params = Params()
      params.put("CarParams", car.CarParams.new_message(brand="toyota", flags=int(flags), passive=passive).to_bytes())
      soundd = Soundd.__new__(Soundd)
      soundd.params = params
      soundd.dash_chimes = False
      soundd.current_alert = AudibleAlert.none
      soundd.current_sound_frame = 0
      msg = messaging.new_message('selfdriveState')
      msg.selfdriveState.alertSound = sound

      class SM(dict):
        updated = {'selfdriveState': True}
      soundd.get_audible_alert(SM(selfdriveState=msg.as_reader().selfdriveState))
      return soundd.current_alert

    for sound in (AudibleAlert.prompt, AudibleAlert.refuse):
      assert alert_after(sound, ToyotaFlags.DASH_CHIME) == AudibleAlert.none
      assert alert_after(sound, 0) == sound
      assert alert_after(sound, ToyotaFlags.DASH_CHIME, passive=True) == sound
    # what repeats or is urgent always sounds on the device
    for sound in (AudibleAlert.promptRepeat, AudibleAlert.promptDistracted, AudibleAlert.warningSoft, AudibleAlert.warningImmediate,
                  AudibleAlert.engage, AudibleAlert.engageBrakehold):
      assert alert_after(sound, ToyotaFlags.DASH_CHIME) == sound
