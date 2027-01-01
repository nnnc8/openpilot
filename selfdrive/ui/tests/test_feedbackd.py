import cereal.messaging as messaging
from cereal import log
from openpilot.system.manager.process_config import managed_processes


class TestFeedbackd:
  def setup_method(self):
    self.pm = messaging.PubMaster(['bookmarkButton', 'onroadEvents'])
    self.sm = messaging.SubMaster(['userBookmark'])
    managed_processes["feedbackd"].start()
    assert self.pm.wait_for_readers_to_update('bookmarkButton', timeout=10)

  def teardown_method(self):
    managed_processes["feedbackd"].stop()

  def test_every_press_is_a_bookmark(self):
    self.sm.update(timeout=300)
    assert not self.sm.updated['userBookmark']

    for _ in range(3):
      self.pm.send('bookmarkButton', messaging.new_message('bookmarkButton', valid=True))
      self.sm.update(timeout=2000)
      assert self.sm.updated['userBookmark']
      assert self.sm.valid['userBookmark']

      self.sm.update(timeout=300)
      assert not self.sm.updated['userBookmark']

  def test_distance_button(self):
    def events(*names):
      msg = messaging.new_message('onroadEvents', len(names), valid=True)
      for event, name in zip(msg.onroadEvents, names, strict=True):
        event.name = name
      self.pm.send('onroadEvents', msg)
      self.sm.update(timeout=300)
      return self.sm.updated['userBookmark']

    EventName = log.OnroadEvent.EventName
    assert self.pm.wait_for_readers_to_update('onroadEvents', timeout=10)
    for _ in range(3):
      assert not events(EventName.greenLight)
      assert events(EventName.greenLight, EventName.bookmarkedByButton)
      # still the same press
      assert not events(EventName.bookmarkedByButton)
      self.pm.send('bookmarkButton', messaging.new_message('bookmarkButton', valid=True))
      self.sm.update(timeout=2000)
      assert self.sm.updated['userBookmark']
