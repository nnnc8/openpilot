"""
Uses the driving model's longitudinal output only while the model plans to stop
(red light, stop line, queue ahead) and plain ACC the rest of the time.

Idea from Conditional Experimental Mode (FrogPilot) and sng_e2e (CT921 T.O.P), both MIT licensed.
Runs inside the planner: no extra subscriptions, and the ExperimentalMode param is never written.
"""
import numpy as np

from openpilot.common.constants import CV
from openpilot.common.realtime import DT_MDL

MAX_ENTER_SPEED = 75. * CV.KPH_TO_MS
MAX_HOLD_SPEED = 80. * CV.KPH_TO_MS

# moving: the plan loses this much of the current speed within the horizon
STOP_HORIZON = 8.0
STOP_ENTER_RATIO = 0.5
STOP_EXIT_RATIO = 0.7

# crawling or stopped: how far the plan goes in 10 s
LOW_SPEED = 3.0
STOP_PLAN_LENGTH = 25.
GO_PLAN_LENGTH = 35.

ENTER_TIME = 0.4
ENTER_TIME_LEAD = 0.8  # the radar already handles the lead, so ask for more evidence
EXIT_TIME = 1.0

# After a stop, stay with the model until the car is through the junction. ACC would
# accelerate to the set speed on a single wrong "go".
LAUNCH_SPEED = 25. * CV.KPH_TO_MS

WEIGHT_UP_RATE = 2.0  # 1/s
WEIGHT_DOWN_RATE = 1.0


class AutoExperimental:
  def __init__(self, dt=DT_MDL):
    self.dt = dt
    self.reset()

  def reset(self):
    self.active = False
    self.stopped = False
    self.weight = 0.
    self.stop_time = 0.
    self.go_time = 0.

  def _plan_stops(self, v_ego, model):
    """True: the plan stops, False: the plan drives on, None: in between"""
    if model.action.shouldStop:
      return True
    if len(model.position.x) == 0 or len(model.velocity.x) == 0:
      return None

    if v_ego < LOW_SPEED:
      length = model.position.x[-1]
      if length < STOP_PLAN_LENGTH:
        return True
      return False if length > GO_PLAN_LENGTH else None

    v = np.array(model.velocity.x)
    v_min = v[np.array(model.velocity.t) <= STOP_HORIZON].min()
    if v_min <= STOP_ENTER_RATIO * v_ego:
      return True
    return False if v_min >= STOP_EXIT_RATIO * v_ego else None

  def update(self, engaged, v_ego, standstill, has_lead, model):
    if not engaged or v_ego > MAX_HOLD_SPEED:
      self.reset()
      return self.active

    plan_stops = self._plan_stops(v_ego, model)
    self.stop_time = self.stop_time + self.dt if plan_stops is True else 0.
    self.go_time = self.go_time + self.dt if plan_stops is False else 0.

    if self.active:
      self.stopped |= standstill
      launching = self.stopped and v_ego < LAUNCH_SPEED
      if self.go_time >= EXIT_TIME and not launching:
        self.active = False
        self.stopped = False
    elif v_ego <= MAX_ENTER_SPEED and self.stop_time >= (ENTER_TIME_LEAD if has_lead else ENTER_TIME):
      self.active = True
      self.stopped = standstill

    step = (WEIGHT_UP_RATE if self.active else -WEIGHT_DOWN_RATE) * self.dt
    self.weight = float(np.clip(self.weight + step, 0., 1.))
    return self.active

  def apply(self, a_mpc, stop_mpc, a_model, stop_model):
    """The model may only brake more than ACC, never less"""
    a_target = a_mpc + self.weight * (min(a_model, a_mpc) - a_mpc)
    return a_target, stop_mpc or (self.active and stop_model)
