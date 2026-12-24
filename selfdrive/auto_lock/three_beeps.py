"""
Recognizes the three beeps of the car when the driver has left with the key: three short tones of the same pitch, evenly spaced,
with nothing like them before or after.
"""
import numpy as np

SAMPLE_RATE = 16000
WINDOW = 800  # 50 ms
STEP = 400

# A Corolla Hybrid with nothing else to hear in it: 2000 Hz, 0.13 s every 1.13 s, and a level of 0.0013. They start 0.9 s after the door is
# closed. The first one is followed by a tone of 800 Hz for 0.92 s, with a level of 0.009
# These are close to that, because a false alarm could lock the key in the car. Without the beeps the doors only stay unlocked
MIN_FREQUENCY, MAX_FREQUENCY = 1500., 2500.  # everything else is ignored
BEEP_FREQUENCY = 2000.
MIN_LEVEL = 0.0008  # RMS of the tone, 1 is the loudest that the microphone can record
MIN_TONE_RATIO = 0.5  # how much of the sound in this range is the tone
MIN_BEEP, MAX_BEEP = 0.08, 0.3  # s
MIN_PERIOD, MAX_PERIOD = 1., 1.3  # s, from one beep to the next
MAX_FREQUENCY_ERROR = 60.  # Hz
MAX_PERIOD_ERROR = 0.1  # of the period
MAX_GAP = 0.05  # s, a beep may drop out for this long
QUIET = 1.7  # periods without another beep, to know that it were three


class Series:
  """Beeps of the same pitch"""
  def __init__(self, start: float, end: float, frequency: float) -> None:
    self.beeps = [(start, end)]
    self.frequency = frequency
    self.even = True

  def period(self) -> float:
    if len(self.beeps) < 2:
      return MAX_PERIOD
    return (self.beeps[-1][0] - self.beeps[0][0]) / (len(self.beeps) - 1)

  def add(self, start: float, end: float) -> None:
    self.beeps.append((start, end))
    periods = np.diff([beep[0] for beep in self.beeps])
    self.even = bool(np.all(np.abs(periods - periods.mean()) <= MAX_PERIOD_ERROR * periods.mean()) and
                     MIN_PERIOD <= periods.min() and periods.max() <= MAX_PERIOD)

  def is_three_beeps(self) -> bool:
    return len(self.beeps) == 3 and self.even and abs(self.frequency - BEEP_FREQUENCY) <= MAX_FREQUENCY_ERROR and all(MIN_BEEP <= end - start <= MAX_BEEP for start, end in self.beeps)


class ThreeBeeps:
  def __init__(self) -> None:
    self.samples = np.empty(0, dtype=np.float32)
    self.position = 0  # of the first one, since the start
    self.window = np.hanning(WINDOW).astype(np.float32)
    frequencies = np.fft.rfftfreq(WINDOW, 1 / SAMPLE_RATE)
    self.first = int(np.searchsorted(frequencies, MIN_FREQUENCY))
    self.last = int(np.searchsorted(frequencies, MAX_FREQUENCY))
    self.frequencies = frequencies[self.first:self.last]
    self.beep: list[float] | None = None  # start, end, frequency, level
    self.finished: list[tuple[float, ...]] = []  # the same of every beep during the last update, whatever it was
    self.series: list[Series] = []

  def find_tone(self, samples: np.ndarray) -> tuple[float, float] | None:
    """Returns its frequency and level"""
    power = np.abs(np.fft.rfft(samples * self.window))[self.first:self.last] ** 2
    peak = int(power.argmax())
    tone = float(power[max(peak - 2, 0):peak + 3].sum())
    total = float(power.sum())
    # of a sine with this RMS, the window keeps 3/8 of the power
    level = float(np.sqrt(2 * tone / (WINDOW ** 2 * 3 / 8)))
    return (float(self.frequencies[peak]), level) if level >= MIN_LEVEL and tone >= MIN_TONE_RATIO * total else None

  def finish_beep(self) -> None:
    assert self.beep is not None
    start, end, frequency, _ = self.beep
    finished, self.beep = tuple(self.beep), None
    if end - start < MIN_BEEP:
      return
    self.finished.append(finished)
    for series in self.series:
      if abs(series.frequency - frequency) <= MAX_FREQUENCY_ERROR:
        return series.add(start, end)
    self.series.append(Series(start, end, frequency))

  def update(self, samples: np.ndarray) -> bool:
    """Takes 16-bit audio, and returns True once, a moment after the last of three beeps"""
    self.samples = np.concatenate((self.samples, samples.astype(np.float32) / 32768))
    heard = False
    self.finished = []
    while len(self.samples) >= WINDOW:
      now = self.position / SAMPLE_RATE
      tone = self.find_tone(self.samples[:WINDOW])
      self.samples = self.samples[STEP:]
      self.position += STEP

      if self.beep is not None and (now - self.beep[1] > MAX_GAP or
                                    (tone is not None and abs(tone[0] - self.beep[2]) > MAX_FREQUENCY_ERROR)):
        self.finish_beep()
      if tone is not None:
        if self.beep is None:
          self.beep = [now, now, *tone]
        self.beep[1] = now + STEP / SAMPLE_RATE
        self.beep[3] = max(self.beep[3], tone[1])

      for series in self.series[:]:
        same_tone = self.beep is not None and abs(series.frequency - self.beep[2]) <= MAX_FREQUENCY_ERROR
        if not same_tone and now - series.beeps[-1][0] > QUIET * series.period():
          self.series.remove(series)
          heard |= series.is_three_beeps()
    return heard
