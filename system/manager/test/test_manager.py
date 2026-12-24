import os
import pytest
import signal
import time

from cereal import car
from openpilot.common.git import get_commit
from openpilot.common.params import Params
import openpilot.system.manager.manager as manager
from openpilot.system.manager.process import DaemonProcess, ensure_running
from openpilot.system.manager.process_config import managed_processes, procs
from openpilot.system.hardware import HARDWARE
from openpilot.system.updated import previous_version

os.environ['FAKEUPLOAD'] = "1"

MAX_STARTUP_TIME = 3
BLACKLIST_PROCS = ['manage_athenad', 'pandad', 'pigeond']


class TestManager:
  def setup_method(self):
    HARDWARE.set_power_save(False)

    # ensure clean CarParams
    params = Params()
    params.clear_all()

  def teardown_method(self):
    manager.manager_cleanup()

  def test_manager_prepare(self):
    os.environ['PREPAREONLY'] = '1'
    manager.main()

  def test_duplicate_procs(self):
    assert len(procs) == len(managed_processes), "Duplicate process names"

  def test_blacklisted_procs(self):
    # TODO: ensure there are blacklisted procs until we have a dedicated test
    assert len(BLACKLIST_PROCS), "No blacklisted procs to test not_run"

  def test_fleetmanager_can_not_disengage(self):
    # selfdrived disengages when a process in managerState stops unexpectedly
    fleetmanager = managed_processes["fleetmanager"]
    assert isinstance(fleetmanager, DaemonProcess)
    assert not fleetmanager.get_process_state_msg().shouldBeRunning

  def test_failed_build_is_shown(self, tmp_path, monkeypatch):
    monkeypatch.setattr(previous_version, "RECORD", tmp_path / "failed_build.json")
    monkeypatch.setattr(manager, "managed_processes", {})
    monkeypatch.setattr(manager, "save_bootlog", lambda: None)
    for previous, extra in ((get_commit(), "some-branch 1234567\nerror: 1/0"), ("another version", None)):
      previous_version._write_record(previous_version.FailedBuild("1234567890", "some-branch", previous, ["error: 1/0"]))
      manager.manager_init()
      alert = Params().get("Offroad_BuildFailed")
      assert (alert and alert["extra"]) == extra

  def test_clear_legacy_top_params_removes_unknown_keys(self):
    params = Params()
    legacy_path = params.get_param_path(manager.LEGACY_TOP_PARAMS[0])
    with open(legacy_path, "wb") as f:
      f.write(b"legacy")

    manager.clear_legacy_top_params(params)

    assert not os.path.exists(legacy_path)

  def test_clear_legacy_top_params_keeps_params_in_use(self):
    in_use = {key.decode() if isinstance(key, bytes) else key for key in Params().all_keys()}
    assert in_use.isdisjoint(manager.LEGACY_TOP_PARAMS)

  def test_set_params_with_default_value(self):
    params = Params()
    params.clear_all()

    os.environ['PREPAREONLY'] = '1'
    manager.main()
    for k in params.all_keys():
      default_value = params.get_default_value(k)
      if default_value is not None:
        assert params.get(k) == default_value
    assert params.get("OpenpilotEnabledToggle")
    assert params.get("RouteCount") == 0

  @pytest.mark.skip("this test is flaky the way it's currently written, should be moved to test_onroad")
  def test_clean_exit(self, subtests):
    """
      Ensure all processes exit cleanly when stopped.
    """
    HARDWARE.set_power_save(False)
    manager.manager_init()

    CP = car.CarParams.new_message()
    procs = ensure_running(managed_processes.values(), True, Params(), CP, not_run=BLACKLIST_PROCS)

    time.sleep(10)

    for p in procs:
      with subtests.test(proc=p.name):
        state = p.get_process_state_msg()
        assert state.running, f"{p.name} not running"
        exit_code = p.stop(retry=False)

        assert p.name not in BLACKLIST_PROCS, f"{p.name} was started"

        assert exit_code is not None, f"{p.name} failed to exit"

        # TODO: interrupted blocking read exits with 1 in cereal. use a more unique return code
        exit_codes = [0, 1]
        if p.sigkill:
          exit_codes = [-signal.SIGKILL]
        assert exit_code in exit_codes, f"{p.name} died with {exit_code}"
