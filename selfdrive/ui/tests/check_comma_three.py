#!/usr/bin/env python3
"""
Checks that the UI compiles on the comma three, which builds it after an update.

The comma three has Qt 5.12.8, and CI and PCs have a newer version. Functions that are too new compile there, and then fail in the car.
This only checks the syntax, with the headers of Qt 5.12.8 from Ubuntu 20.04. Run it after building with scons.
"""
import argparse
import concurrent.futures
import hashlib
import json
import os
import shlex
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

from openpilot.common.basedir import BASEDIR

PACKAGES_URL = "http://archive.ubuntu.com/ubuntu/pool/"
PACKAGES = {
  "universe/q/qtbase-opensource-src/qtbase5-dev_5.12.8+dfsg-0ubuntu1_amd64.deb": "895413a6cb6a7fae65f6e26b7ac88e48440b49665bbc0181dc023b987064049e",
  "universe/q/qtbase-opensource-src/qtbase5-private-dev_5.12.8+dfsg-0ubuntu1_amd64.deb": "2b75949bb5593c5993915476d871e040b73791b7e1e7702e356147474e30240d",
  "universe/q/qtsvg-opensource-src/libqt5svg5-dev_5.12.8-0ubuntu1_amd64.deb": "a9b54eeb1e8950ae88e250ffecdedc3a138c29a77efce847b42f98fe92c33e78",
  "main/w/wayland/libwayland-dev_1.18.0-1_amd64.deb": "e043c913353de70e1a6a95c6c347f2bfe44543f10174e07d83aa2b296d2de03d",
}
QT_HEADERS = "/usr/include/x86_64-linux-gnu/qt5"
COMMA_THREE_FLAGS = ["-D__TICI__", "-funsigned-char"]  # char is unsigned on arm


def get_headers(root: Path) -> None:
  for package, sha256 in PACKAGES.items():
    with urllib.request.urlopen(PACKAGES_URL + package, timeout=60) as response:
      content = response.read()
    assert hashlib.sha256(content).hexdigest() == sha256, f"wrong checksum: {package}"
    deb = root / "package.deb"
    deb.write_bytes(content)
    subprocess.check_call(["dpkg", "-x", str(deb), str(root)])


def get_commands(root: Path) -> dict[str, list[str]]:
  with open(os.path.join(BASEDIR, "compile_commands.json")) as f:
    entries = json.load(f)

  qt_headers = f"{root}{QT_HEADERS}"
  qt_gui_private = f"-I{qt_headers}/QtGui/5.12.8/QtGui"
  commands = {}
  for entry in entries:
    path = os.path.relpath(entry["file"], BASEDIR)
    # moc files are generated for the installed version of Qt
    if not path.startswith("selfdrive/ui/") or "/tests/" in path or os.path.basename(path).startswith("moc_") or f"-I{QT_HEADERS}" not in entry["command"]:
      continue
    args = shlex.split(entry["command"])
    output = args.index("-o")
    del args[output:output + 2]
    args = [arg.replace(f"-I{QT_HEADERS}", f"-I{qt_headers}") for arg in args if arg != "-c" and not arg.startswith(f"-I{QT_HEADERS}/QtGui/")]
    commands[path] = [*args, qt_gui_private, "-isystem", f"{root}/usr/include", *COMMA_THREE_FLAGS, "-fsyntax-only"]
  return commands


def main() -> int:
  parser = argparse.ArgumentParser(description="Checks that the UI compiles with the version of Qt on the comma three")
  parser.add_argument("-j", "--jobs", type=int, default=os.cpu_count())
  args = parser.parse_args()

  with tempfile.TemporaryDirectory() as temp_dir:
    get_headers(Path(temp_dir))
    commands = get_commands(Path(temp_dir))
    assert "selfdrive/ui/main.cc" in commands, "compile_commands.json is missing the UI, build with scons first"

    with concurrent.futures.ThreadPoolExecutor(args.jobs) as pool:
      results = pool.map(lambda command: subprocess.run(command, cwd=BASEDIR, capture_output=True, text=True), commands.values())
      failed = {path: result.stderr for path, result in zip(commands, results, strict=True) if result.returncode != 0}

  for path, error in failed.items():
    print(f"\n{path} doesn't compile on the comma three:\n{error}")
  print(f"{len(commands) - len(failed)} of {len(commands)} files compile with Qt 5.12.8")
  return int(len(failed) > 0)


if __name__ == "__main__":
  sys.exit(main())
