"""
Recognizes the long tone in the car when the driver has left with the key. It sounds together with the three beeps outside, which are
seven times quieter in the car, and couldn't be heard in two out of four recordings.

In all four, it was 800 Hz for 0.95 s with a level of 0.009, and started 0.7 to 1 s after the driver's door was closed.
"""
import numpy as np

from openpilot.selfdrive.auto_lock.three_beeps import MAX_GAP, SAMPLE_RATE, STEP, WINDOW

FREQUENCY, MAX_FREQUENCY_ERROR = 800., 30.  # Hz
MIN_FREQUENCY, MAX_FREQUENCY = 600., 1100.  # everything else is ignored
MIN_LEVEL = 0.003  # RMS of the tone, 1 is the loudest that the microphone can record
MIN_TONE_RATIO = 0.6  # how much of the sound in this range is the tone
MIN_DURATION, MAX_DURATION = 0.8, 1.1  # s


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

  def is_tone(self, samples: np.ndarray) -> bool:
    power = np.abs(np.fft.rfft(samples * self.window))[self.band] ** 2
    peak = int(power.argmax())
    tone = float(power[max(peak - 2, 0):peak + 3].sum())
    # of a sine with this RMS, the window keeps 3/8 of the power
    level = np.sqrt(2 * tone / (WINDOW ** 2 * 3 / 8))
    return bool(abs(self.frequencies[peak] - FREQUENCY) <= MAX_FREQUENCY_ERROR and level >= MIN_LEVEL and tone >= MIN_TONE_RATIO * power.sum())

  def update(self, samples: np.ndarray) -> float | None:
    """Takes 16-bit audio. Right after the tone, returns how many seconds ago it started"""
    self.samples = np.concatenate((self.samples, samples.astype(np.float32) / 32768))
    started = None
    while len(self.samples) >= WINDOW:
      now = self.position / SAMPLE_RATE
      if self.is_tone(self.samples[:WINDOW]):
        if self.start is None:
          self.start = now
        self.end = now + STEP / SAMPLE_RATE
      elif self.start is not None and now - self.end > MAX_GAP:
        if MIN_DURATION <= self.end - self.start <= MAX_DURATION:
          started = self.start
        self.start = None
      self.samples = self.samples[STEP:]
      self.position += STEP
    return None if started is None else (self.position + len(self.samples)) / SAMPLE_RATE - started
