import os
import tempfile
import unittest  # noqa: TID251
from pathlib import Path
from unittest.mock import patch  # noqa: TID251

from openpilot.selfdrive.modeld import modeld
from openpilot.selfdrive.modeld.modeld import DEFAULT_MODEL_DIR, load_model, resolve_model_dir, update_model_name
from openpilot.tools.model_selector import CACHE_ACTIVE_NAME, CACHE_OLD_ACTIVE_NAME


class TestModeldCache(unittest.TestCase):
  def test_resolve_model_dir_falls_back_to_repo_models(self):
    with tempfile.TemporaryDirectory() as temp_dir, patch.dict(os.environ, {"OPENPILOT_MODEL_CACHE": temp_dir}):
      self.assertEqual(resolve_model_dir(), DEFAULT_MODEL_DIR)

  def test_resolve_model_dir_accepts_split_bundle(self):
    with tempfile.TemporaryDirectory() as temp_dir:
      active = Path(temp_dir) / CACHE_ACTIVE_NAME
      active.mkdir(parents=True)
      for name in (
        "driving_vision_tinygrad.pkl",
        "driving_vision_metadata.pkl",
        "driving_policy_tinygrad.pkl",
        "driving_policy_metadata.pkl",
      ):
        (active / name).touch()

      with patch.dict(os.environ, {"OPENPILOT_MODEL_CACHE": temp_dir}):
        self.assertEqual(resolve_model_dir(), active)

  def test_resolve_model_dir_accepts_supercombo_bundle(self):
    with tempfile.TemporaryDirectory() as temp_dir:
      active = Path(temp_dir) / CACHE_ACTIVE_NAME
      active.mkdir(parents=True)
      (active / "driving_supercombo_tinygrad.pkl").touch()
      (active / "driving_supercombo_metadata.pkl").touch()

      with patch.dict(os.environ, {"OPENPILOT_MODEL_CACHE": temp_dir}):
        self.assertEqual(resolve_model_dir(), active)

  def test_resolve_model_dir_ignores_the_selection_of_older_versions(self):
    with tempfile.TemporaryDirectory() as temp_dir:
      active = Path(temp_dir) / CACHE_OLD_ACTIVE_NAME
      active.mkdir(parents=True)
      (active / "driving_supercombo_tinygrad.pkl").touch()
      (active / "driving_supercombo_metadata.pkl").touch()

      with patch.dict(os.environ, {"OPENPILOT_MODEL_CACHE": temp_dir}):
        self.assertEqual(resolve_model_dir(), DEFAULT_MODEL_DIR)

  def test_load_model_falls_back_to_the_built_in_model(self):
    def load(_context, model_dir):
      if model_dir != DEFAULT_MODEL_DIR:
        raise ValueError("unsupported driving model")
      return "built-in"

    with patch.object(modeld, "ModelState", side_effect=load):
      self.assertEqual(load_model(None, Path("/data/model-cache/active-v5")), ("built-in", DEFAULT_MODEL_DIR))

  def test_settings_show_the_model_that_drives(self):
    class FakeParams(dict):
      put = dict.__setitem__

    with tempfile.TemporaryDirectory() as temp_dir:
      active = Path(temp_dir)
      (active / "bundle.json").write_text('{"id": "opv12", "name": "OP v12"}')
      params = FakeParams(DrivingModelV5="opv12", DrivingModelNameV5="OP v12")

      update_model_name(params, active, DEFAULT_MODEL_DIR)
      self.assertEqual(params["DrivingModelNameV5"], "Stock (OP v12 failed to load)")
      # it is corrected as soon as the model works again
      update_model_name(params, active, active)
      self.assertEqual(params["DrivingModelNameV5"], "OP v12")

  def test_load_model_raises_when_the_built_in_model_is_broken(self):
    with patch.object(modeld, "ModelState", side_effect=ValueError), self.assertRaises(ValueError):
      load_model(None, DEFAULT_MODEL_DIR)


if __name__ == "__main__":
  unittest.main()
