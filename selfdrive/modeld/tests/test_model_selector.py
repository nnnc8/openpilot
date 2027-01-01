import errno
import hashlib
import io
import json
import subprocess
import tempfile
import unittest  # noqa: TID251
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch  # noqa: TID251

from openpilot.common.params import Params
from openpilot.tools.model_selector import (
  CACHE_ACTIVE_NAME,
  CACHE_BUNDLES_DIR,
  CACHE_OLD_ACTIVE_NAME,
  CACHE_TMP_DIR,
  InstallError,
  SHOWN_ERROR_LINES,
  TINYGRAD_CACHE_NAME,
  activate_bundle,
  active_bundle_target,
  cached_benchmark_ms,
  install_model,
  installing,
  download_file,
  load_cached_manifest,
  CACHE_MANIFEST_NAME,
  DOWNLOAD_ATTEMPTS,
  SELECTOR_VERSION,
  main,
  rebuild_artifacts,
  list_installable_models,
  model_file_plan,
  prepare_bundle,
  print_benchmark,
  prune_cache,
  restore_model_params,
  run_checked,
  set_current_model_param,
  sync_manifest,
  verify_manifest_signature,
)


TEST_PUBLIC_KEY = """-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEASxeyf4IxaLi/0qFr1jPLoeZmWYMAWdFbGz9W/PEGiXQ=
-----END PUBLIC KEY-----"""
TEST_SIGNATURE = "IMfhXUU/TBmkMTi5OKy9j3PBcHhDnyaqhQ411Hdwy5zUDUU6YHlmA2o/J16K4+42t0MfmIx2pgeYq6rakbbFBA=="


def signed_manifest() -> tuple[dict, str]:
  manifest = {
    "version": 1,
    "updated_at": "2026-06-08T00:00:00Z",
    "models": [],
    "key_id": "test_key",
    "signature": TEST_SIGNATURE,
  }
  return manifest, TEST_PUBLIC_KEY


def model(model_id: str, files: dict[str, dict], minimum_selector_version: int = SELECTOR_VERSION) -> dict:
  return {
    "id": model_id,
    "name": model_id,
    "base_url": f"https://example.test/models/{model_id}",
    "files": files,
    "minimum_selector_version": minimum_selector_version,
    "added_at": "2026-06-08",
  }


def file_spec(size: int = 4096, sha256: str = "0" * 64) -> dict:
  return {"size": size, "sha256": sha256}


class TestModelSelector(unittest.TestCase):
  def test_download_file_reports_live_progress(self):
    class Response:
      def __init__(self):
        self.chunks = [b"a" * 2, b"b"]

      def __enter__(self):
        return self

      def __exit__(self, *_args):
        return False

      def read(self, _size):
        return self.chunks.pop(0) if self.chunks else b""

    with tempfile.TemporaryDirectory() as temp_dir:
      output_path = Path(temp_dir) / "model.onnx"
      output = io.StringIO()
      with patch("openpilot.tools.model_selector.urllib.request.urlopen", return_value=Response()), \
           redirect_stdout(output):
        download_file("https://example.test/model.onnx", output_path, progress_label="model.onnx", expected_size=3)

      self.assertEqual(output_path.read_bytes(), b"aab")
      self.assertIn("MODEL_PROGRESS model.onnx 3 3", output.getvalue())

  def test_download_file_resumes_after_dropped_connection(self):
    content = b"0123456789"
    requests = []

    class Response(io.BytesIO):
      status = 200

    def urlopen(request, timeout):
      start = int((request.get_header("Range") or "bytes=0-").removeprefix("bytes=").removesuffix("-"))
      requests.append(start)
      if len(requests) == 2:
        raise TimeoutError("timed out")
      response = Response(content[start:] if len(requests) > 2 else content[:4])
      response.status = 206 if start else 200
      return response

    with tempfile.TemporaryDirectory() as temp_dir:
      output_path = Path(temp_dir) / "model.onnx"
      with patch("openpilot.tools.model_selector.urllib.request.urlopen", side_effect=urlopen), \
           patch("openpilot.tools.model_selector.time.sleep"), redirect_stdout(io.StringIO()):
        download_file("https://example.test/model.onnx", output_path, expected_size=len(content))
      self.assertEqual(output_path.read_bytes(), content)
    self.assertEqual(requests, [0, 4, 4])

  def test_download_file_gives_up(self):
    with tempfile.TemporaryDirectory() as temp_dir, \
         patch("openpilot.tools.model_selector.urllib.request.urlopen", side_effect=TimeoutError("timed out")) as urlopen, \
         patch("openpilot.tools.model_selector.time.sleep"), redirect_stdout(io.StringIO()):
      with self.assertRaisesRegex(RuntimeError, "timed out"):
        download_file("https://example.test/model.onnx", Path(temp_dir) / "model.onnx", expected_size=3)
    self.assertEqual(urlopen.call_count, DOWNLOAD_ATTEMPTS)

  def test_off_policy_model_is_installed(self):
    plan = model_file_plan(model("opv12", {name: file_spec() for name in (
      "driving_vision.onnx", "driving_on_policy.onnx", "driving_off_policy.onnx")}))
    self.assertEqual([item.install_name for item in plan], ["driving_vision.onnx", "driving_policy.onnx", "driving_off_policy.onnx"])

  def test_rebuild_measures_the_speed(self):
    def run(ms):
      runs = "".join(f"enqueue   1.00 ms -- total run {value:6.2f} ms\n" for value in (900, ms, ms, ms))
      with tempfile.TemporaryDirectory() as temp_dir, redirect_stdout(io.StringIO()), \
           patch("openpilot.tools.model_selector.run_checked", return_value=subprocess.CompletedProcess([], 0, runs, "")):
        repo_root = Path(temp_dir)
        for path in ("tinygrad_repo/examples/openpilot/compile3.py", "selfdrive/modeld/get_model_metadata.py", "a.onnx", "b.onnx"):
          (repo_root / path).parent.mkdir(parents=True, exist_ok=True)
          (repo_root / path).touch()
        return rebuild_artifacts(repo_root, repo_root, "python3", ("a", "b"))

    self.assertEqual(run(20), 40)

  def test_speed_is_shown(self):
    output = io.StringIO()
    with redirect_stdout(output):
      print_benchmark(31.5)
      print_benchmark(None)
    self.assertEqual(output.getvalue(), "MODEL_SPEED 31.5 40 35\n")

  def test_verify_manifest_signature_accepts_valid_manifest(self):
    manifest, public_key = signed_manifest()

    verify_manifest_signature(manifest, {"test_key": public_key})

  def test_verify_manifest_signature_rejects_tampering(self):
    manifest, public_key = signed_manifest()
    manifest["updated_at"] = "tampered"

    with self.assertRaises(ValueError):
      verify_manifest_signature(manifest, {"test_key": public_key})

  def test_sync_manifest_keeps_a_verified_manifest_for_offline_reads(self):
    manifest, _ = signed_manifest()

    with tempfile.TemporaryDirectory() as temp_dir:
      cache_root = Path(temp_dir) / "cache"
      with patch("openpilot.tools.model_selector.load_manifest", return_value=manifest), \
           patch("openpilot.tools.model_selector.verify_manifest_signature"):
        sync_manifest("https://example.test/models_v4.json", cache_root=cache_root)
        cached = load_cached_manifest(cache_root)

      self.assertEqual(cached, manifest)
      self.assertEqual((cache_root / "manifest_status.json").read_text().count("example.test"), 1)

  def test_list_installable_models_filters_by_selector_version_and_bundle_shape(self):
    manifest = {
      "version": 1,
      "models": [
        model("opv7", {
          "driving_vision.onnx": file_spec(),
          "driving_policy.onnx": file_spec(),
        }),
        model("policy-alias", {
          "driving_vision.onnx": file_spec(),
          "driving_on_policy.onnx": file_spec(),
        }),
        model("missing-policy", {
          "driving_vision.onnx": file_spec(),
        }),
        model("future", {
          "driving_vision.onnx": file_spec(),
          "driving_policy.onnx": file_spec(),
        }, minimum_selector_version=SELECTOR_VERSION + 1),
      ],
    }

    installable_ids = [entry["id"] for entry in list_installable_models(manifest)]

    self.assertEqual(installable_ids, ["opv7", "policy-alias"])

  def test_list_is_sorted_from_new_to_old(self):
    dates = {
      "SSH": "2026-11-03", "SSHv10": "2026-11-03", "SSHv9": "2026-11-03",
      "Smoked Cheddar": "2026-11-25T10:13:35+09:00", "CD210": "2026-02-01", "no date": None, "bad date": "last week",
    }
    models = []
    for name, added_at in dates.items():
      models.append(model(name, {"driving_supercombo.onnx": file_spec()}) | {"added_at": added_at})

    with tempfile.TemporaryDirectory() as temp_dir:
      (Path(temp_dir) / CACHE_MANIFEST_NAME).write_text(json.dumps({"models": models}))
      output = io.StringIO()
      with patch("sys.argv", ["model_selector.py", "--cache-root", temp_dir, "list", "--format", "json", "--offline"]), \
           patch("openpilot.tools.model_selector.verify_manifest_signature"), redirect_stdout(output):
        self.assertEqual(main(), 0)

    names = [entry["name"] for entry in json.loads(output.getvalue())]
    self.assertEqual(names, ["Smoked Cheddar", "SSHv10", "SSHv9", "SSH", "CD210", "no date", "bad date"])

  def test_going_back_to_the_built_in_model(self):
    with tempfile.TemporaryDirectory() as temp_dir:
      cache_root = Path(temp_dir)
      bundle_dir = cache_root / CACHE_BUNDLES_DIR / "cheddar"
      bundle_dir.mkdir(parents=True)
      activate_bundle(cache_root, bundle_dir)
      set_current_model_param("cheddar", "Cheddar")

      with patch("sys.argv", ["model_selector.py", "--cache-root", temp_dir, "stock"]), redirect_stdout(io.StringIO()):
        self.assertEqual(main(), 0)
        self.assertIsNone(active_bundle_target(cache_root))
        self.assertIsNone(Params().get("DrivingModelNameV5"))
        # it can be selected again without a download
        prune_cache(cache_root, force=True)
        self.assertTrue(bundle_dir.is_dir())

        self.assertEqual(main(), 0)  # when it's already in use

  def test_model_file_plan_maps_on_policy_alias_to_driving_policy_artifact(self):
    plan = model_file_plan(model("policy-alias", {
      "driving_vision.onnx": file_spec(),
      "driving_on_policy.onnx": file_spec(),
    }))

    self.assertEqual([item.install_name for item in plan], [
      "driving_vision.onnx",
      "driving_policy.onnx",
    ])
    self.assertEqual([item.remote_name for item in plan], [
      "driving_vision.onnx",
      "driving_on_policy.onnx",
    ])

  def test_model_file_plan_accepts_single_supercombo_artifact(self):
    plan = model_file_plan(model("revert-rebellious-hope", {
      "driving_supercombo.onnx": file_spec(),
    }))

    self.assertEqual([item.install_name for item in plan], ["driving_supercombo.onnx"])

  def test_install_model_activates_cache_without_touching_repo_models(self):
    manifest = {"models": [model("opv7", {
      "driving_vision.onnx": file_spec(),
      "driving_policy.onnx": file_spec(),
    })]}

    def stage_files(_model, staging_dir: Path):
      for name in ("driving_vision.onnx", "driving_policy.onnx"):
        (staging_dir / name).write_bytes(f"new {name}".encode())
      return model_file_plan(_model)

    with tempfile.TemporaryDirectory() as temp_dir:
      root = Path(temp_dir)
      models_dir = root / "models"
      models_dir.mkdir()
      for name in ("driving_vision.onnx", "driving_policy.onnx"):
        (models_dir / name).write_bytes(f"old {name}".encode())

      with patch("openpilot.tools.model_selector.load_manifest", return_value=manifest), \
           patch("openpilot.tools.model_selector.verify_manifest_signature"), \
           patch("openpilot.tools.model_selector.stage_model_files", side_effect=stage_files), \
           patch("openpilot.tools.model_selector.inspect_staged_bundle", return_value="top01013-two-onnx"), \
           patch("openpilot.tools.model_selector.set_current_model_param") as set_param:
        result = install_model(
          "opv7",
          repo_root=root,
          models_dir=models_dir,
          cache_root=root / "cache",
          python_bin="python3",
          skip_rebuild=True,
        )

      self.assertEqual(result.layout, "top01013-two-onnx")
      self.assertIsNone(result.previous_dir)
      self.assertTrue((root / "cache" / CACHE_ACTIVE_NAME).is_symlink())
      self.assertEqual((result.bundle_dir / "driving_vision.onnx").read_bytes(), b"new driving_vision.onnx")
      self.assertEqual((models_dir / "driving_vision.onnx").read_bytes(), b"old driving_vision.onnx")
      set_param.assert_called_once_with("opv7", "opv7")

  def test_install_model_keeps_active_model_when_rebuild_fails(self):
    manifest = {"models": [model("opv7", {
      "driving_vision.onnx": file_spec(),
      "driving_policy.onnx": file_spec(),
    })]}

    def stage_files(_model, staging_dir: Path):
      for name in ("driving_vision.onnx", "driving_policy.onnx"):
        (staging_dir / name).write_bytes(f"new {name}".encode())
      return model_file_plan(_model)

    with tempfile.TemporaryDirectory() as temp_dir:
      root = Path(temp_dir)
      models_dir = root / "models"
      models_dir.mkdir()
      for name in ("driving_vision.onnx", "driving_policy.onnx"):
        (models_dir / name).write_bytes(f"old {name}".encode())

      with patch("openpilot.tools.model_selector.load_manifest", return_value=manifest), \
           patch("openpilot.tools.model_selector.verify_manifest_signature"), \
           patch("openpilot.tools.model_selector.stage_model_files", side_effect=stage_files), \
           patch("openpilot.tools.model_selector.inspect_staged_bundle", return_value="top01013-two-onnx"), \
           patch("openpilot.tools.model_selector.rebuild_artifacts", side_effect=RuntimeError("compile failed")), \
           patch("openpilot.tools.model_selector.set_current_model_param"):
        with self.assertRaises(RuntimeError):
          install_model(
            "opv7",
            repo_root=root,
            models_dir=models_dir,
            cache_root=root / "cache",
            python_bin="python3",
          )

      self.assertEqual((models_dir / "driving_vision.onnx").read_bytes(), b"old driving_vision.onnx")
      self.assertFalse((root / "cache" / CACHE_ACTIVE_NAME).exists())

  def test_older_versions_keep_the_model_they_selected(self):
    with tempfile.TemporaryDirectory() as temp_dir:
      cache_root = Path(temp_dir)
      old, first, second, unused = (cache_root / CACHE_BUNDLES_DIR / name for name in ("old", "first", "second", "unused"))
      for bundle_dir in (old, first, second, unused):
        bundle_dir.mkdir(parents=True)
      (cache_root / CACHE_OLD_ACTIVE_NAME).symlink_to(old, target_is_directory=True)
      self.assertIsNone(active_bundle_target(cache_root))

      activate_bundle(cache_root, first)
      activate_bundle(cache_root, second)
      prune_cache(cache_root, force=True)

      self.assertEqual(active_bundle_target(cache_root), second.resolve())
      self.assertEqual((cache_root / CACHE_OLD_ACTIVE_NAME).resolve(), old.resolve())
      self.assertEqual({path.name for path in (cache_root / CACHE_BUNDLES_DIR).iterdir()}, {"old", "first", "second"})

  def test_selected_model_is_shown_after_using_an_older_version(self):
    params = Params()
    params.put("DrivingModel", "opv6")
    with tempfile.TemporaryDirectory() as temp_dir:
      cache_root = Path(temp_dir)
      bundle_dir = cache_root / CACHE_BUNDLES_DIR / "cheddar"
      bundle_dir.mkdir(parents=True)
      (bundle_dir / "bundle.json").write_text('{"id": "cheddar", "name": "Cheddar"}')
      activate_bundle(cache_root, bundle_dir)
      set_current_model_param("cheddar", "Cheddar")
      self.assertEqual(params.get("DrivingModel"), "opv6")

      # it deletes the params that it doesn't know
      params.remove("DrivingModelV5")
      params.remove("DrivingModelNameV5")
      restore_model_params(params, cache_root)
      self.assertEqual((params.get("DrivingModelV5"), params.get("DrivingModelNameV5")), ("cheddar", "Cheddar"))

      # modeld changes the name when the model doesn't load
      params.put("DrivingModelNameV5", "Stock (Cheddar failed to load)")
      restore_model_params(params, cache_root)
      self.assertEqual(params.get("DrivingModelNameV5"), "Stock (Cheddar failed to load)")

      # and it can delete the model to free up space
      bundle_dir.rename(cache_root / "deleted")
      restore_model_params(params, cache_root)
      self.assertEqual((params.get("DrivingModelV5"), params.get("DrivingModelNameV5")), (None, None))

  def test_model_with_its_own_history_gets_the_right_compiler(self):
    def stage_files(_model, staging_dir: Path):
      (staging_dir / "driving_supercombo.onnx").write_bytes(b"onnx")

    for layout, stateful in (("stateful-supercombo", True), ("top01013-supercombo", False)):
      with tempfile.TemporaryDirectory() as temp_dir, redirect_stdout(io.StringIO()), \
           patch("openpilot.tools.model_selector.CACHE_MIN_FREE_BYTES", 0), \
           patch("openpilot.tools.model_selector.stage_model_files", side_effect=stage_files), \
           patch("openpilot.tools.model_selector.inspect_staged_bundle", return_value=layout), \
           patch("openpilot.tools.model_selector.bundle_is_compiled", return_value=True), \
           patch("openpilot.tools.model_selector.rebuild_artifacts", return_value=30.0) as compile_model:
        prepare_bundle(model("cheddar", {"driving_supercombo.onnx": file_spec()}), Path(temp_dir), Path(temp_dir), "python3", offline=False, skip_rebuild=False)
      self.assertEqual(compile_model.call_args.kwargs["stateful"], stateful)

  def test_cached_model_without_speed_is_compiled_again(self):
    content = b"onnx"
    sha256 = hashlib.sha256(content).hexdigest()
    manifest_model = model("brh", {"driving_supercombo.onnx": file_spec(len(content), sha256)})

    def stage_files(_model, staging_dir: Path):
      (staging_dir / "driving_supercombo.onnx").write_bytes(content)

    def rebuild(_repo_root, models_dir: Path, *_args, **_kwargs):
      for suffix in ("metadata", "tinygrad"):
        (models_dir / f"driving_supercombo_{suffix}.pkl").write_bytes(b"compiled")
      return speeds.pop(0)

    speeds = [None, 35.0]  # the first one is a bundle from before the speed was measured
    with tempfile.TemporaryDirectory() as temp_dir, redirect_stdout(io.StringIO()), \
         patch("openpilot.tools.model_selector.MIN_MODEL_BYTES", 0), \
         patch("openpilot.tools.model_selector.CACHE_MIN_FREE_BYTES", 0), \
         patch("openpilot.tools.model_selector.stage_model_files", side_effect=stage_files) as download, \
         patch("openpilot.tools.model_selector.inspect_staged_bundle", return_value="top01013-supercombo"), \
         patch("openpilot.tools.model_selector.rebuild_artifacts", side_effect=rebuild) as compile_model:
      for _ in range(3):
        bundle_dir, _, _ = prepare_bundle(manifest_model, Path(temp_dir), Path(temp_dir), "python3", offline=False, skip_rebuild=False)
      self.assertEqual(cached_benchmark_ms(bundle_dir), 35.0)

    self.assertEqual(download.call_count, 1)
    self.assertEqual(compile_model.call_count, 2)

  def install(self, cache_root: Path, speed: float = 30.0, **mocks) -> tuple[int, list[str]]:
    """Runs what the settings run. Returns the exit code and the lines that the settings show."""
    content = b"onnx"
    spec = file_spec(len(content), hashlib.sha256(content).hexdigest())

    def stage_files(_model, staging_dir: Path):
      (staging_dir / "driving_supercombo.onnx").write_bytes(content)

    def rebuild(_repo_root, models_dir: Path, *_args, **_kwargs):
      for suffix in ("metadata", "tinygrad"):
        (models_dir / f"driving_supercombo_{suffix}.pkl").write_bytes(b"compiled")
      return speed

    steps = {
      "MIN_MODEL_BYTES": 0, "CACHE_MIN_FREE_BYTES": 0,
      "manifest_for_install": Mock(return_value={"models": [model("cheddar", {"driving_supercombo.onnx": spec})]}),
      "stage_model_files": Mock(side_effect=stage_files), "inspect_staged_bundle": Mock(return_value="stateful-supercombo"),
      "rebuild_artifacts": Mock(side_effect=rebuild), **mocks,
    }
    output = io.StringIO()
    with patch.multiple("openpilot.tools.model_selector", **steps), redirect_stdout(output), redirect_stderr(io.StringIO()), \
         patch("sys.argv", ["model_selector.py", "--cache-root", str(cache_root), "install", "cheddar"]):
      exit_code = main()
    self.assertEqual(list((cache_root / CACHE_TMP_DIR).glob("bundle-*")), [])
    return exit_code, [line for line in output.getvalue().splitlines() if line.startswith(("MODEL_SPEED", "MODEL_ERROR"))]

  def test_reason_of_a_failure_is_shown(self):
    compile_error = "Traceback (most recent call last):\n" + "  File\n" * 30 + "    ~~~~^^^^\nCompileError: OpenCL Compile Error\n\nPass"
    steps = {
      "download": {"stage_model_files": RuntimeError("download of driving_supercombo.onnx failed: timed out")},
      "unsupported": {"inspect_staged_bundle": RuntimeError("the units are different")},
      "compile": {"rebuild_artifacts": RuntimeError(compile_error)},
      "memory": {"rebuild_artifacts": RuntimeError("MemoryError: Allocation of 1.00 MB failed")},
      "space": {"stage_model_files": OSError(errno.ENOSPC, "No space left on device")},
      "other": {"activate_bundle": PermissionError("not allowed")},
    }
    for reason, mocks in steps.items():
      with tempfile.TemporaryDirectory() as temp_dir:
        exit_code, lines = self.install(Path(temp_dir), **{name: Mock(side_effect=error) for name, error in mocks.items()})
      self.assertEqual((exit_code, lines[0 if reason != "other" else 1]), (1, f"MODEL_ERROR {reason}"))
      self.assertLessEqual(len(lines), SHOWN_ERROR_LINES + 2)
      if reason == "compile":
        self.assertEqual(lines[-3:], ["MODEL_ERROR_LINE File", "MODEL_ERROR_LINE CompileError: OpenCL Compile Error", "MODEL_ERROR_LINE Pass"])

  def test_killed_compiler_is_out_of_memory(self):
    with self.assertRaises(InstallError) as error:
      run_checked(["sh", "-c", "kill -9 $$"], Path("/"))
    self.assertEqual(error.exception.reason, "memory")

  def test_interrupted_installation_is_continued(self):
    with tempfile.TemporaryDirectory() as temp_dir:
      cache_root = Path(temp_dir)
      # what is left after a power loss while downloading
      (cache_root / CACHE_TMP_DIR / "bundle-abc").mkdir(parents=True)
      (cache_root / CACHE_TMP_DIR / "bundle-abc" / "driving_supercombo.onnx").write_bytes(b"on")
      self.assertEqual(self.install(cache_root, rebuild_artifacts=Mock(side_effect=RuntimeError("failed")))[0], 1)
      self.assertIsNone(active_bundle_target(cache_root))

      # the model is there already, it only has to be compiled
      download = Mock(side_effect=RuntimeError("no internet"))
      self.assertEqual(self.install(cache_root, stage_model_files=download), (0, ["MODEL_SPEED 30.0 40 35"]))
      download.assert_not_called()
      self.assertIsNotNone(active_bundle_target(cache_root))

  def test_model_that_is_too_slow_is_refused(self):
    params = Params()
    with tempfile.TemporaryDirectory() as temp_dir:
      cache_root = Path(temp_dir)
      in_use = cache_root / CACHE_BUNDLES_DIR / "in-use"
      in_use.mkdir(parents=True)
      activate_bundle(cache_root, in_use)
      set_current_model_param("in-use", "In use")

      for _ in range(2):  # the second time, it's in the cache
        self.assertEqual(self.install(cache_root, speed=40.1), (1, [
          "MODEL_SPEED 40.1 40 35", "MODEL_ERROR slow", "MODEL_ERROR_LINE the test runs took 40.1 ms, the limit is 40 ms"]))
        self.assertEqual(active_bundle_target(cache_root), in_use.resolve())
        self.assertEqual((params.get("DrivingModelV5"), params.get("DrivingModelNameV5")), ("in-use", "In use"))

      # one bad measurement isn't the end: it's measured again, without another download
      download = Mock(side_effect=RuntimeError("no internet"))
      self.assertEqual(self.install(cache_root, speed=40.0, stage_model_files=download), (0, ["MODEL_SPEED 40.0 40 35"]))
      self.assertNotEqual(active_bundle_target(cache_root), in_use.resolve())
      self.assertEqual(params.get("DrivingModelNameV5"), "cheddar")

  def test_slow_model_that_was_selected_before(self):
    """Older versions only warned about it. Refusing it must not mean that it's still in use."""
    with tempfile.TemporaryDirectory() as temp_dir:
      cache_root = Path(temp_dir)
      self.assertEqual(self.install(cache_root, speed=50.0, MODEL_MAX_MS=1000.0)[0], 0)
      self.assertIsNotNone(active_bundle_target(cache_root))

      exit_code, lines = self.install(cache_root, speed=50.0)
      self.assertEqual((exit_code, lines[1]), (1, "MODEL_ERROR slow"))
      self.assertIsNone(active_bundle_target(cache_root))
      self.assertIsNone(Params().get("DrivingModelNameV5"))

  def test_only_one_installation_at_a_time(self):
    with tempfile.TemporaryDirectory() as temp_dir:
      with installing(Path(temp_dir)):
        exit_code, lines = self.install(Path(temp_dir))
      self.assertEqual((exit_code, lines[0]), (1, "MODEL_ERROR busy"))
      self.assertEqual(self.install(Path(temp_dir))[0], 0)

  def test_damaged_compiler_cache_is_deleted(self):
    with tempfile.TemporaryDirectory() as temp_dir:
      repo_root, tmp = Path(temp_dir), Path(temp_dir) / "tmp"
      for path in ("tinygrad_repo/examples/openpilot/compile3.py", "selfdrive/modeld/get_model_metadata.py", "a.onnx", f"tmp/{TINYGRAD_CACHE_NAME}"):
        (repo_root / path).parent.mkdir(parents=True, exist_ok=True)
        (repo_root / path).touch()
      for error, kept in (("CompileError: Pass", True), ("sqlite3.DatabaseError: database disk image is malformed", False)):
        with patch("openpilot.tools.model_selector.run_checked", side_effect=[None, RuntimeError(error)]), redirect_stdout(io.StringIO()):
          with self.assertRaises(RuntimeError):
            rebuild_artifacts(repo_root, repo_root, "python3", ("a",), temp_dir=tmp)
        self.assertEqual((tmp / TINYGRAD_CACHE_NAME).exists(), kept)


if __name__ == "__main__":
  unittest.main()
