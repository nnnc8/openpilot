#!/usr/bin/env python3
import math
import pyray as rl
import select
import sys

from openpilot.system.ui.lib.application import FONT_DIR, FONT_SCALE, gui_app
from openpilot.system.ui.widgets import Widget

MARGIN_H = 100
LOGO_SIZE = 360
NAME = "DSF"
TAGLINE = "Driver Stays First"

WHITE = rl.Color(0xF2, 0xF3, 0xF0, 255)
MUTED = rl.Color(0xA3, 0xA9, 0xB0, 255)
TRACK = rl.Color(0x24, 0x29, 0x2F, 255)

# The logo is one line, which is also the progress bar. On a grid of 100, from start to end:
# straight parts are (x0, y0, x1, y1), arcs are (x, y, radius, start angle, end angle).
LINE_WIDTH = 9
LOGO: list[tuple[float, ...]] = [
  (66, 31, 40, 31),
  (40, 40.5, 9.5, -90, -270),
  (40, 50, 57.5, 50),
  (57.5, 59.5, 9.5, -90, 90),
  (57.5, 69, 12, 69),
  (12, 69, 12, 12),
  (12, 12, 50, 12),
  (50, 50, 38, -90, 90),
  (50, 88, 7.5, 88),
]
CORNERS = (4, 5)  # these end in a square corner


def clamp(value, min_value, max_value):
  return max(min(value, max_value), min_value)


def _is_arc(part: tuple[float, ...]) -> bool:
  return len(part) == 5


def _length(part: tuple[float, ...]) -> float:
  if _is_arc(part):
    return math.radians(abs(part[4] - part[3])) * part[2]
  return math.dist(part[:2], part[2:])


LOGO_LENGTH = sum(_length(part) for part in LOGO)


def draw_logo(x: float, y: float, size: float, progress: float, color: rl.Color) -> None:
  """Draws the line from its start up to progress, from 0 to 1."""
  scale = size / 100
  half = LINE_WIDTH / 2
  left = progress * LOGO_LENGTH
  for i, part in enumerate(LOGO):
    if left <= 0:
      return
    done = min(left / _length(part), 1.)
    left -= _length(part)

    if _is_arc(part):
      cx, cy, radius, start, end = part
      rl.draw_ring(rl.Vector2(x + cx * scale, y + cy * scale), (radius - half) * scale, (radius + half) * scale,
                   start, start + (end - start) * done, 64, color)
    else:
      x0, y0, x1, y1 = part
      dx, dy = (x1 - x0) * done, (y1 - y0) * done
      if i in CORNERS and done == 1.:
        dx += math.copysign(half, dx) if dx else 0
        dy += math.copysign(half, dy) if dy else 0
      rl.draw_line_ex(rl.Vector2(x + x0 * scale, y + y0 * scale), rl.Vector2(x + (x0 + dx) * scale, y + (y0 + dy) * scale),
                      LINE_WIDTH * scale, color)


class PixelFont:
  """Cubic 11 at one size. It is drawn on a grid of 12, so only multiples of 12 are sharp."""

  def __init__(self, size: int):
    # raylib counts the full line height, which is 1.4 / 1.2 times the size
    self._load_size = size * 7 // 6
    self._chars = {chr(c) for c in range(32, 127)}
    self._font = self._load()
    self.line_height = self._load_size

  def require(self, text: str) -> None:
    if set(text) <= self._chars:
      return
    self._chars |= set(text)
    rl.unload_font(self._font)
    self._font = self._load()

  def _load(self) -> rl.Font:
    count = rl.ffi.new("int *", 1)
    codepoints = rl.load_codepoints("".join(sorted(self._chars)), count)
    font = rl.load_font_ex(str(FONT_DIR.joinpath("Cubic_11.ttf")), self._load_size, codepoints, count[0])
    rl.unload_codepoints(codepoints)
    return font

  def width(self, text: str) -> float:
    return rl.measure_text_ex(self._font, text, self._load_size, 0).x  # noqa: TID251

  def draw(self, text: str, x: float, y: float, color: rl.Color) -> None:
    # draw_text_ex applies a scale that is meant for Inter
    rl.draw_text_ex(self._font, text, rl.Vector2(round(x), round(y)), self._load_size / FONT_SCALE, 0, color)

  def draw_centered(self, text: str, x: float, y: float, color: rl.Color) -> None:
    self.draw(text, x - self.width(text) / 2, y, color)

  def wrap(self, text: str, max_width: float) -> list[str]:
    self.require(text)
    lines = [""]
    for word in text.split():
      line = f"{lines[-1]} {word}".strip()
      if lines[-1] and self.width(line) > max_width:
        lines.append(word)
      else:
        lines[-1] = line
    return lines if lines[0] else []


class Spinner(Widget):
  def __init__(self):
    super().__init__()
    self._name_font = PixelFont(72)
    self._font = PixelFont(36)
    self._text_font = PixelFont(48)
    self._progress = 0
    self._wrapped_lines: list[str] = []

  def set_text(self, text: str) -> None:
    if text.isdigit():
      self._progress = clamp(int(text), 0, 100)
      self._wrapped_lines = []
    else:
      self._wrapped_lines = self._text_font.wrap(text, gui_app.width - MARGIN_H * 2)

  def _render(self, rect: rl.Rectangle):
    # text comes below the name, and doesn't move the logo
    center_x = rect.width / 2
    x = center_x - LOGO_SIZE / 2
    y = rect.height / 2 - LOGO_SIZE / 2 - 80

    if self._wrapped_lines:
      draw_logo(x, y, LOGO_SIZE, 1., WHITE)
    else:
      draw_logo(x, y, LOGO_SIZE, 1., TRACK)
      draw_logo(x, y, LOGO_SIZE, self._progress / 100, WHITE)

    y += LOGO_SIZE + 72
    self._name_font.draw_centered(NAME, center_x, y, WHITE)
    y += self._name_font.line_height + 16
    self._font.draw_centered(TAGLINE, center_x, y, MUTED)

    y += self._font.line_height + 56
    for line in self._wrapped_lines:
      self._text_font.draw_centered(line, center_x, y, WHITE)
      y += self._text_font.line_height + 12


def _read_stdin():
  """Non-blocking read of available lines from stdin."""
  lines = []
  while True:
    rlist, _, _ = select.select([sys.stdin], [], [], 0.0)
    if not rlist:
      break
    line = sys.stdin.readline().strip()
    if line == "":
      break
    lines.append(line)
  return lines


def main():
  gui_app.init_window("Spinner")
  spinner = Spinner()
  for _ in gui_app.render():
    text_list = _read_stdin()
    if text_list:
      spinner.set_text(text_list[-1])

    spinner.render(rl.Rectangle(0, 0, gui_app.width, gui_app.height))


if __name__ == "__main__":
  main()
