"""
Recognizes the long tone in the car when the driver has left with the key. It sounds together with the three beeps outside, which are
seven times quieter in the car, and couldn't be heard in two out of four recordings.

In all four, it was 800 Hz for 0.95 s with a level of 0.009, and started 0.7 to 1 s after the driver's door was closed. In the two that were
measured more precisely it was 801.4 Hz, and got quieter in a straight line, from 0.0090 to 0.0041.
"""
import numpy as np

from openpilot.selfdrive.auto_lock.three_beeps import MAX_GAP, SAMPLE_RATE, STEP, WINDOW

FREQUENCY = 801.4  # Hz
MAX_FREQUENCY_ERROR = 30.  # at any moment
MAX_MEDIAN_ERROR = 8.  # of the whole tone, the closest notes in music are 784 and 831 Hz
MIN_FREQUENCY, MAX_FREQUENCY = 600., 1100.  # everything else is ignored
MIN_LEVEL = 0.003  # RMS of the tone, 1 is the loudest that the microphone can record
MIN_TONE_RATIO = 0.6  # how much of the sound in this range is the tone
MIN_DURATION, MAX_DURATION = 0.8, 1.1  # s
EDGE = 2  # steps at both ends of the tone, that are only partly in it
MIN_FADE, MAX_FADE = 0.3, 0.65  # level at the end, compared to the start
MAX_FADE_ERROR = 0.12  # RMS of the difference to the straight line, compared to the average level


class LongTone:
  def __init__(self) -> None:
    self.samples = np.empty(0, dtype=np.float32)
    self.position = 0  # of the first one, since the start
    self.window = np.hanning(WINDOW).astype(np.float32)
    frequencies = np.fft.rfftfreq(WINDOW, 1 / SAMPLE_RATE)
    self.band = (frequencies >= MIN_FREQUENCY) & (frequencies <= MAX_FREQUENCY)
    self.frequencies = frequencies[self.band]
    self.start: float | None = None
    self.end = 0.
    self.tones: list[tuple[float, float]] = []  # frequency and level of every step

  def find_tone(self, samples: np.ndarray) -> tuple[float, float] | None:
    """Returns its frequency and level"""
    power = np.abs(np.fft.rfft(samples * self.window))[self.band] ** 2
    peak = int(power.argmax())
    tone = float(power[max(peak - 2, 0):peak + 3].sum())
    # of a sine with this RMS, the window keeps 3/8 of the power
    level = float(np.sqrt(2 * tone / (WINDOW ** 2 * 3 / 8)))
    if level < MIN_LEVEL or tone < MIN_TONE_RATIO * power.sum() or not 0 < peak < len(power) - 1:
      return None
    # the frequencies are 20 Hz apart, the top of a parabola through the three highest is a lot more precise
    left, middle, right = np.log(power[peak - 1:peak + 2] + 1e-12)
    frequency = float(self.frequencies[peak] + (left - right) / (left - 2 * middle + right + 1e-12) / 2 * SAMPLE_RATE / WINDOW)
    return (frequency, level) if abs(frequency - FREQUENCY) <= MAX_FREQUENCY_ERROR else None

  def is_warning(self) -> bool:
    assert self.start is not None
    if not MIN_DURATION <= self.end - self.start <= MAX_DURATION:
      return False
    frequencies, levels = np.array(self.tones[EDGE:-EDGE]).T
    if abs(np.median(frequencies) - FREQUENCY) > MAX_MEDIAN_ERROR:
      return False
    steps = np.arange(len(levels))
    line = np.polyval(np.polyfit(steps, levels, 1), steps)
    error = np.sqrt(np.mean((levels - line) ** 2)) / levels.mean()
    return bool(MIN_FADE <= line[-1] / line[0] <= MAX_FADE and error <= MAX_FADE_ERROR)

  def update(self, samples: np.ndarray) -> float | None:
    """Takes 16-bit audio. Right after the tone, returns how many seconds ago it started"""
    self.samples = np.concatenate((self.samples, samples.astype(np.float32) / 32768))
    started = None
    while len(self.samples) >= WINDOW:
      now = self.position / SAMPLE_RATE
      tone = self.find_tone(self.samples[:WINDOW])
      if tone is not None:
        if self.start is None:
          self.start = now
          self.tones = []
        self.tones.append(tone)
        self.end = now + STEP / SAMPLE_RATE
      elif self.start is not None and now - self.end > MAX_GAP:
        if self.is_warning():
          started = self.start
        self.start = None
      self.samples = self.samples[STEP:]
      self.position += STEP
    return None if started is None else (self.position + len(self.samples)) / SAMPLE_RATE - started
