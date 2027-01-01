import pytest

from cereal import car, log
from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD

EventName = log.OnroadEvent.EventName


class TestCommIssue:
  def setup_method(self):
    self.selfdrived = SelfdriveD(CP=car.CarParams.new_message(brand='toyota', pcmCruise=True).as_reader())
    self.selfdrived.initialized = True
    sm = self.selfdrived.sm
    for service in sm.services:
      sm.alive[service] = sm.freq_ok[service] = sm.valid[service] = True

  def comm_events(self):
    self.selfdrived.update_events(car.CarState.new_message(canValid=True).as_reader())
    return {EventName.commIssue, EventName.commIssueAvgFreq} & set(self.selfdrived.events.names)

  def test_no_event_when_all_services_are_healthy(self):
    assert not self.comm_events()

  @pytest.mark.parametrize("service", ["modelV2", "radarState", "longitudinalPlan", "driverMonitoringState", "liveCalibration", "livePose"])
  def test_running_service_with_invalid_data(self, service):
    self.selfdrived.sm.valid[service] = False
    assert self.comm_events() == {EventName.commIssue}

  def test_missing_and_slow_services(self):
    self.selfdrived.sm.freq_ok['modelV2'] = False
    assert self.comm_events() == {EventName.commIssueAvgFreq}
    self.selfdrived.sm.alive['modelV2'] = False
    assert self.comm_events() == {EventName.commIssue}
