"""Starts the real launch script and build.py, with /data in a temporary directory, and without the rest of openpilot."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from openpilot.common.basedir import BASEDIR
from openpilot.system.updated.tests.test_previous_version import OUTPUT, git

COPIED = ("launch_openpilot.sh", "launch_chffrplus.sh", "launch_env.sh", "RELEASES.md", "system/manager/build.py", "system/version.py")
BUILT = ("selfdrive/ui/ui", "system/camerad/camerad", "system/loggerd/loggerd")
IGNORED = (*BUILT, ".build_*", ".overlay_*", ".sconsign.dblite", "__pycache__", "/selfdrive/car/top_tmp/AllCars")

SCONS = f"""#!/bin/sh
echo "build $(cat version)" >> $LOG
if [ -f broken ]; then
  cat >&2 <<'EOF'
{OUTPUT}EOF
  exit 2
fi
touch {" ".join(BUILT)}
chmod +x {" ".join(BUILT)}
"""

# it would run until the power is turned off
MANAGER = """#!/bin/sh
echo "start $(cat ../../version)" >> $LOG
kill -9 $PPID
"""
NOTICE = """#!/bin/sh
echo "notice" >> $LOG
"""


class Device:
  def __init__(self, root: Path):
    self.root, self.data, self.log = root, root / "data", root / "log"
    self.openpilot, self.staging = self.data / "openpilot", self.data / "safe_staging"
    self.staging.mkdir(parents=True)
    (root / "AGNOS").touch()
    (root / "VERSION").write_text("12.8\n")
    self.write(root / "bin/scons", SCONS)
    self.write(root / "bin/sudo", "#!/bin/sh\n")

  @staticmethod
  def write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    path.chmod(0o755)

  def make_version(self, path: Path, name: str, broken: bool = False, knows_failures: bool = True) -> None:
    ignore = shutil.ignore_patterns("tests", "__pycache__", "*.so", "*.json", "agnos*")
    for d in ("common", "system/hardware"):
      shutil.copytree(f"{BASEDIR}/{d}", path / d, ignore=ignore)
    for f in (*COPIED, "system/updated/previous_version.py"):
      (path / f).parent.mkdir(parents=True, exist_ok=True)
      shutil.copy(f"{BASEDIR}/{f}", path / f)
    shutil.copytree(f"{BASEDIR}/openpilot", path / "openpilot", symlinks=True, ignore=ignore)
    (path / "cereal").symlink_to(f"{BASEDIR}/cereal")

    for file in [*path.glob("*.sh"), *path.glob("system/**/*.py")]:
      text = file.read_text().replace("/data", str(self.data)).replace("'/AGNOS'", f"'{self.root}/AGNOS'")
      file.write_text(text.replace(" /AGNOS ", f" {self.root}/AGNOS ").replace(" /VERSION", f" {self.root}/VERSION"))
    pc = path / "system/hardware/pc/hardware.py"
    pc.write_text(pc.read_text().replace("def get_os_version(self):\n    return None", 'def get_os_version(self):\n    return "12.8"'))
    if not knows_failures:
      (path / "system/updated/previous_version.py").write_text("\n".join(
        f"def {name}(*args): return None" for name in ("find_previous", "replace_failed_build", "replace_known_failure", "build_succeeded")))

    self.write(path / "system/manager/manager.py", MANAGER)
    self.write(path / "system/ui/failed_build.py", NOTICE)
    self.write(path / "system/ui/spinner.py", "#!/bin/sh\ncat > /dev/null\n")
    self.write(path / "opendbc_repo/opendbc/car/fingerprints.py", "")
    self.write(path / "force_car_recognition.py", "")
    self.write(path / "selfdrive/car/top_tmp/tmp", "")
    for f in BUILT:
      (path / f).parent.mkdir(parents=True, exist_ok=True)
    (path / "version").write_text(name)
    if broken:
      self.write(path / "broken", "")
      self.write(path / "selfdrive/ui/ui.cc", "")
    (path / ".gitignore").write_text("\n".join(IGNORED))
    git(path, "init", "-q")
    git(path, "add", ".")
    git(path, "commit", "-q", "-m", name)

  def download(self, name: str, **kwargs) -> None:
    """What updated does with an update"""
    shutil.rmtree(self.staging)
    self.staging.mkdir()
    self.make_version(self.staging / "finalized", name, **kwargs)
    (self.staging / "finalized/.overlay_consistent").touch()
    (self.openpilot / ".overlay_init").touch()

  def boot(self) -> list[str]:
    self.log.write_text("")
    env = {**os.environ, "PATH": f"{self.root}/bin:{os.environ['PATH']}", "LOG": str(self.log), "CI": "1"}
    env.pop("AGNOS_VERSION", None)
    subprocess.run(["./launch_openpilot.sh"], cwd=self.openpilot, env=env, timeout=60, stdout=subprocess.DEVNULL)
    return self.log.read_text().splitlines()


@pytest.fixture
def device(tmp_path):
  device = Device(tmp_path)
  device.make_version(device.openpilot, "old")
  assert device.boot() == ["build old", "start old"]
  assert device.boot() == ["start old"]
  return device


def test_update(device):
  device.download("new")
  assert device.boot() == ["build new", "start new"]
  assert device.boot() == ["start new"]
  assert (device.staging / "old_openpilot/version").read_text() == "old"


def test_update_that_can_not_be_built(device):
  device.download("new", broken=True)
  assert device.boot() == ["build new"] * 3 + ["notice", "start old"]
  assert device.boot() == ["start old"]
  assert (device.staging / "old_openpilot/version").read_text() == "new"
  assert (device.data / "failed_build.json").exists()

  # the next one is fine again
  device.download("newer")
  assert device.boot() == ["build newer", "start newer"]
  assert not (device.data / "failed_build.json").exists()


def test_previous_version_does_not_know_about_failures(tmp_path):
  device = Device(tmp_path)
  device.make_version(device.openpilot, "old", knows_failures=False)
  assert device.boot() == ["build old", "start old"]
  device.download("new", broken=True)
  assert device.boot() == ["build new"] * 3 + ["notice", "start old"]
  for _ in range(2):
    # it downloads the same version every time
    failed = device.staging / "old_openpilot"
    failed.rename(device.staging / "finalized")
    (device.staging / "finalized/.overlay_consistent").touch()
    (device.openpilot / ".overlay_init").touch()
    assert device.boot() == ["notice", "start old"]


def test_nothing_to_go_back_to(device):
  device.download("new", broken=True)
  (device.staging / "finalized").rename(device.staging / "new")
  shutil.rmtree(device.openpilot)
  (device.staging / "new").rename(device.openpilot)
  # the error stays on the screen, see build.py
  assert device.boot() == ["build new"] * 5 + ["start new"]
  assert not (device.data / "failed_build.json").exists()
