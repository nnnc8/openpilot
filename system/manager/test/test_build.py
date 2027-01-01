import os
import subprocess
from pathlib import Path

import pytest

from openpilot.common.spinner import Spinner
from openpilot.system.manager import build as build_module

# notes how it was started, and fails until there's a file called "works"
FAKE_SCONS = """#!/bin/sh
echo "$1" >> calls
if [ "$1" = "-c" ]; then [ -f cleaning_helps ] && touch works; exit 0; fi
touch .sconsign.dblite
[ -f output ] && cat output >&2
[ -f killed ] && kill -9 $$
[ -f works ]
"""


@pytest.fixture
def tree(tmp_path, monkeypatch, mocker):
  tree, cache, bin_dir = tmp_path / "openpilot", tmp_path / "scons_cache", tmp_path / "bin"
  for d in (tree, cache / "0A", bin_dir):
    d.mkdir(parents=True)
  (bin_dir / "scons").write_text(FAKE_SCONS)
  (bin_dir / "scons").chmod(0o755)
  (cache / "config").write_text('{"prefix_len": 2}')

  monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
  monkeypatch.setenv("CI", "1")  # without this, an error waits for a tap on the screen
  monkeypatch.setattr(build_module, "BASEDIR", str(tree))
  monkeypatch.setattr(build_module, "CACHE_DIR", cache)
  monkeypatch.setattr(build_module, "AGNOS", True)
  mocker.patch.object(build_module, "HARDWARE")
  mocker.patch.object(build_module.os, "cpu_count", return_value=8)
  mocker.patch.object(build_module.os, "sched_setaffinity")
  return tree


@pytest.fixture
def previous(mocker):
  """There is a version to go back to"""
  mocker.patch.object(build_module.previous_version, "find_previous", return_value="its commit")
  return mocker.patch.object(build_module.previous_version, "replace_failed_build", return_value=True)


class NoSpinner(Spinner):
  def __init__(self):
    self.spinner_proc = None


def run_build(tree: Path) -> tuple[bool, list[str]]:
  (tree / "calls").unlink(missing_ok=True)
  try:
    build_module.build(NoSpinner())
    ok = True
  except SystemExit:
    ok = False
  return ok, (tree / "calls").read_text().split()


class TestBuild:
  def test_nothing_is_left_after_a_build(self, tree):
    (tree / "works").touch()
    assert run_build(tree) == (True, ["-j8"])
    assert {f.name for f in tree.iterdir()} == {"works", "calls", ".sconsign.dblite"}

  def test_empty_files_are_not_used(self, tree):
    (tree / "works").touch()
    cache = build_module.CACHE_DIR
    (cache / "config").write_text("")
    (cache / "config.lock").touch()
    (cache / "0A" / "0A01").touch()
    (cache / "0A" / "0A02").write_text("object file")
    run_build(tree)
    assert {f.name for f in cache.rglob("*") if f.is_file()} == {"0A02"}

  def test_build_after_a_power_loss(self, tree, mocker):
    (tree / "works").touch()
    (tree / ".sconsign.dblite").write_text("written before the power loss")
    run_build(tree)
    assert (tree / ".sconsign.dblite").read_text() != ""  # it was a complete build, so it's kept

    # the power is lost while scons is running, or before everything is on the disk
    for module, function in ((build_module.subprocess, "Popen"), (build_module.os, "sync")):
      power_loss = mocker.patch.object(module, function, side_effect=KeyboardInterrupt)
      with pytest.raises(KeyboardInterrupt):
        build_module.build(NoSpinner())
      mocker.stop(power_loss)
      (tree / ".sconsign.dblite").write_text("written before the power loss")
      assert run_build(tree) == (True, ["-j8"])
      assert (tree / ".sconsign.dblite").read_text() == ""

  def test_starts_over_once(self, tree):
    tries = ["-j8", "-j4", "-j1"]
    assert run_build(tree) == (False, [*tries, "-c", "-j4"])
    assert not build_module.CACHE_DIR.exists()
    assert run_build(tree) == (False, tries)

    (tree / "works").touch()
    assert run_build(tree) == (True, ["-j8"])

    # it's possible again after a build that worked
    (tree / "works").unlink()
    (tree / "cleaning_helps").touch()
    assert run_build(tree) == (True, [*tries, "-c", "-j4"])

  def test_only_the_device_starts_over(self, tree, monkeypatch):
    monkeypatch.setattr(build_module, "AGNOS", False)
    assert run_build(tree) == (False, ["-j8", "-j4", "-j1"])

  @pytest.mark.parametrize("paths, code_is_wrong", [
    (["ui/known.cc"], True), (["./ui/known.cc"], True), (["{tree}/ui/known.cc"], True), (["/usr/include/some.h", "ui/known.cc"], True),
    (["ui/generated.h"], False), (["ui/generated.h", "ui/known.cc"], False), (["../ui/known.cc"], False), (["/usr/include/some.h"], False),
    (["ui/kn\0wn.cc"], False),
  ])
  def test_goes_back_to_the_previous_version(self, tree, previous, paths, code_is_wrong):
    (tree / "ui").mkdir()
    (tree / "ui/known.cc").touch()
    for command in (["init", "-q"], ["add", "ui/known.cc"]):
      subprocess.check_call(["git", *command], cwd=tree)

    # a file that was damaged by a power loss is tried again, but starting over can't help when the code is wrong
    tries = ["-j8", "-j4", "-j1"]
    errors = [f"{path.format(tree=tree)}:12:34: error: not like this" for path in paths]
    (tree / "output").write_text("\n".join(("In file included from ui/known.cc:1:", *errors, "")))
    assert run_build(tree) == (False, tries if code_is_wrong else [*tries, "-c", "-j4"])
    previous.assert_called_once()
    assert all(error in previous.call_args.args[0] for error in errors)

  def test_starts_over_after_a_power_loss(self, tree, previous, mocker):
    mocker.patch.object(build_module, "is_code_wrong", return_value=True)
    (tree / build_module.UNFINISHED_BUILD).touch()
    tries = ["-j8", "-j4", "-j1"]
    assert run_build(tree) == (False, [*tries, "-c", "-j4"])
    assert run_build(tree) == (False, tries)
    assert previous.call_count == 2

  def test_nothing_to_go_back_to(self, tree, mocker):
    code_is_wrong = mocker.patch.object(build_module, "is_code_wrong", return_value=True)
    assert run_build(tree) == (False, ["-j8", "-j4", "-j1", "-c", "-j4"])
    code_is_wrong.assert_called_once()

  def test_stopped_build(self, tree, previous):
    (tree / "killed").touch()
    assert not run_build(tree)[0]
    previous.assert_not_called()

  def test_failure_is_over_after_a_build(self, tree, mocker):
    build_succeeded = mocker.patch.object(build_module.previous_version, "build_succeeded")
    run_build(tree)
    build_succeeded.assert_not_called()
    (tree / "works").touch()
    run_build(tree)
    build_succeeded.assert_called_once()
