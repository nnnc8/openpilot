#!/usr/bin/env python3
"""Says that the new version can't be built, until the previous one starts. See system/updated/previous_version.py"""
import math
import sys
import time

from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.spinner import MUTED, WHITE, PixelFont

MARGIN = 120
DEMO = ["25", "some-branch 1234567\nselfdrive/ui/ui.cc:12:34: error: use of undeclared identifier 'something'\nscons: *** [selfdrive/ui/ui.o] Error 1"]


class FailedBuildWindow:
  def __init__(self, seconds: int, details: str):
    self._end = time.monotonic() + seconds
    self._title_font = PixelFont(72)
    self._text_font = PixelFont(48)
    self._detail_font = PixelFont(36)

    self._version, *errors = details.splitlines()
    self._errors = [line for error in errors for line in self._detail_font.wrap(error, gui_app.width - 2 * MARGIN)]
    self._title_font.require("新版編譯失敗")
    self._text_font.require("0 秒後自動換回原本的版本，影片和設定都會保留。")
    self._detail_font.require("可以先拍下這個畫面，方便找出原因。" + self._version)

  def render(self) -> None:
    left = max(math.ceil(self._end - time.monotonic()), 0)
    if left == 0:
      gui_app.request_close()

    y = MARGIN
    for font, text, color, space in (
      (self._title_font, "新版編譯失敗", WHITE, 48),
      (self._text_font, f"{left} 秒後自動換回原本的版本，影片和設定都會保留。", WHITE, 24),
      (self._detail_font, "可以先拍下這個畫面，方便找出原因。", MUTED, 96),
      (self._detail_font, self._version, MUTED, 24),
      *((self._detail_font, line, WHITE, 12) for line in self._errors),
    ):
      font.draw(text, MARGIN, y, color)
      y += font.line_height + space


def main(seconds: str, details: str) -> None:
  gui_app.init_window("Failed build")
  window = FailedBuildWindow(int(seconds), details)
  for _ in gui_app.render():
    window.render()


if __name__ == "__main__":
  main(*(sys.argv[1:] or DEMO))
