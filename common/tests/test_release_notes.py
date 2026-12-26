import os
import subprocess
import unicodedata

import pytest
from fontTools.ttLib import TTFont

from openpilot.common.basedir import BASEDIR
from openpilot.common.markdown import parse_markdown

CAR_BRANCH = "origin/friday-test-c3"  # what is pushed there gets installed in the car
FONT = os.path.join(BASEDIR, "selfdrive/assets/fonts/Cubic_11.ttf")

# what fits on the page of selfdrive/ui/qt/widgets/offroad_alerts.cc without scrolling
MAX_LINES = 8
MAX_WIDTH = 30  # Chinese characters


def git(*args: str) -> subprocess.CompletedProcess:
  return subprocess.run(["git", *args], cwd=BASEDIR, capture_output=True, text=True, encoding="utf-8")


def get_newest(releases: str) -> list[str]:
  return releases.split("\n\n", 1)[0].splitlines()  # same as parse_release_notes() in updated.py


class TestReleaseNotes:
  """What the comma three shows when it has downloaded an update, before it's installed. It comes from the new version."""

  def setup_method(self):
    with open(os.path.join(BASEDIR, "RELEASES.md"), encoding="utf-8") as f:
      self.title, self.underline, *self.changes = get_newest(f.read())

  def test_format(self):
    assert self.underline.startswith("===")
    assert len(self.changes) > 0
    for change in self.changes:
      assert change.startswith("* ") and any("\u4e00" <= c <= "\u9fff" for c in change), f"not a line in Chinese: {change}"
      assert "<" not in change, "it's shown as HTML"
    assert parse_markdown("\n".join([self.title, self.underline, *self.changes])).startswith(f"<h1>{self.title}</h1>\n<ul>\n<li>")

  def test_can_be_shown(self):
    with TTFont(FONT) as font:
      missing = set("".join([self.title, *self.changes])) - {chr(c) for c in font.getBestCmap()}
    assert not missing, "the pixel font doesn't have these characters"

    widths = [sum(1 if unicodedata.east_asian_width(c) in "WF" else 0.5 for c in change[2:]) for change in self.changes]
    assert sum(-(-width // MAX_WIDTH) for width in widths) <= MAX_LINES, "too long, it has to scroll"

  def test_belongs_to_this_version(self):
    base = git("merge-base", "HEAD", CAR_BRANCH).stdout.strip()
    if not base:
      pytest.skip(f"no {CAR_BRANCH} to compare with")

    changed = git("diff", "--name-only", base, "HEAD", "--", ".", ":!*/tests/*", ":!*.md").stdout.split()
    if changed:
      assert self.changes != get_newest(git("show", f"{base}:RELEASES.md").stdout)[2:], \
             f"write in RELEASES.md what is new for the driver, these files changed: {changed}"
