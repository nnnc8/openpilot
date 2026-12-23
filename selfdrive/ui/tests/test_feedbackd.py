import cereal.messaging as messaging
from openpilot.system.manager.process_config import managed_processes


class TestFeedbackd:
  def setup_method(self):
    self.pm = messaging.PubMaster(['bookmarkButton'])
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
