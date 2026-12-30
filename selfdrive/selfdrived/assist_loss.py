import time

from cereal import car, log
from openpilot.common.params import Params
from openpilot.common.realtime import DT_CTRL

GearShifter = car.CarState.GearShifter
SafetyModel = car.CarParams.SafetyModel
ThermalStatus = log.DeviceState.ThermalStatus

# selfdrived counts its own steps. Without card or pandad they take up to twice as long
LOST_DELAY = 0.3  # s
START_DELAY = 3.  # s, until it has steered for the first time
ALARM_TIME = 5.  # s, the driver may have taken over without us knowing it
WORKS_AGAIN = 1.  # s without a fault, so a loose contact doesn't start the alarm over and over
START_TIME = 30.  # s, a process that has sent nothing by then didn't start
HELD_TIME = 0.5  # s, until the brake hold has built up its pressure

# from pandad and card: carState is old without them. Without controlsd it isn't, but card sends nothing then
CAR_STATE_SOURCES = ('pandaStates', 'carOutput')
SENDERS = (*CAR_STATE_SOURCES, 'carControl')

# controlsd goes on steering without the first ones, with old values. The driver hears no warnings without soundd
IMPORTANT_PROCESSES = {"sensord", "locationd", "calibrationd", "paramsd", "torqued", "lagd", "soundd"}


class AssistLoss:
  """
  Warns when something that the driver relies on stops by itself, while openpilot isn't active.

  openpilot's own alerts for this only sound while it is active. With only the always-on steering or the brake hold,
  there is a text on the screen at most.
  """
  def __init__(self, params: Params | None = None):
    params = params or Params()
    self.enabled = params.get_bool("AssistLossWarning")
    self.time = 0.
    self.panda_was_on = False
    self.old_car_state = False  # nobody would notice what the car and the driver do now
    self.sends = True
    self.unsent_time = 0.

    self.has_steered = False
    self.lost_time = 0.
    self.works_time = 0.
    self.taken_over = False

    self.held = False
    self.held_time = 0.
    self.let_go = False

    self.overheated = False
    self.stopped_processes: set[str] = set()

  @property
  def started(self) -> bool:
    """Every process has had the time to start. What has sent nothing by now has failed"""
    return self.time > START_TIME

  @property
  def unsent(self) -> bool:
    """The car gets nothing from us any more, and not just for a moment"""
    return self.unsent_time > LOST_DELAY

  def update(self, CS, sm) -> None:
    if not self.enabled:
      return

    self.time += DT_CTRL
    # after a longer break of pandad, the panda blocks everything
    panda_on = not any(ps.safetyModel in (SafetyModel.silent, SafetyModel.noOutput) for ps in sm['pandaStates'])
    self.panda_was_on |= panda_on and sm.seen['pandaStates']

    def stopped(services) -> bool:
      return any(not sm.alive[s] and (sm.seen[s] or self.started) for s in services)

    self.old_car_state = CS.canTimeout or stopped(CAR_STATE_SOURCES)
    self.sends = not CS.canTimeout and not stopped(SENDERS) and (panda_on or not self.panda_was_on)
    self.unsent_time = 0. if self.sends else self.unsent_time + DT_CTRL
    self.has_steered |= sm.alive['carControl'] and sm['carControl'].latActive

  def steering_lost(self, CS, always_on: bool, paused: bool) -> bool:
    """
    always_on: the always-on steering is on, and openpilot isn't active. paused: by the driver or a stop.
    The alarm lasts until the driver steers, and only comes back when the steering has worked again
    """
    if not self.enabled:
      return False

    if CS.canValid and not CS.steerFaultPermanent and self.sends:
      self.works_time += DT_CTRL
      if self.works_time > WORKS_AGAIN:
        self.lost_time = 0.
        self.taken_over = False
      return False
    self.works_time = 0.

    if not always_on or (paused and not self.old_car_state):
      return False

    self.lost_time += DT_CTRL
    # the CAN bus is silent for a moment before everything stops when the car is switched off
    delay = LOST_DELAY if self.has_steered and CS.gearShifter != GearShifter.park else START_DELAY
    alarm = delay < self.lost_time < delay + ALARM_TIME and not self.taken_over
    self.taken_over |= alarm and CS.steeringPressed
    return alarm

  def brake_hold_lost(self, CS, CS_prev) -> bool:
    """The car isn't held any more, and it wasn't the driver who drives off or presses the brake again"""
    if not self.enabled:
      return False

    held_prev, held_time = self.held, self.held_time
    self.held = CS.brakeholdGovernor and not self.unsent
    self.held_time = held_time + DT_CTRL if self.held else 0.
    if self.unsent:
      self.let_go = False
      return held_prev

    driver = CS.gasPressed or CS.cruiseState.enabled or CS.gearShifter in (GearShifter.park, GearShifter.reverse) or \
             (CS.brakePressed and not CS.cruiseState.available)
    pressed = CS.brakePressed and not CS_prev.brakePressed
    # there is no pressure yet right after it came on: the car may roll because the driver let go of the brake before that
    lets_go = held_prev and not self.held and not pressed and (CS.standstill or held_time > HELD_TIME)
    self.let_go = (self.let_go or lets_go) and not self.held and not driver
    # with the foot on the brake it only matters if the car then rolls without it
    lost = self.let_go and not CS.brakePressed and (lets_go or not CS.standstill)
    self.let_go &= CS.standstill and not lost
    return lost

  def process_stopped(self, sm, steering: bool) -> bool:
    """Once for every process, while it still steers"""
    if not (self.enabled and steering and sm.updated['managerState']):
      return False
    not_running = {p.name for p in sm['managerState'].processes if p.shouldBeRunning and not p.running}
    new = (not_running & IMPORTANT_PROCESSES) - self.stopped_processes
    self.stopped_processes |= new
    return bool(new)

  def overheating(self, sm, in_use: bool) -> bool:
    """Once. If it gets hotter still, everything stops while driving, also what could warn then"""
    if not (self.enabled and in_use) or self.overheated or sm['deviceState'].thermalStatus < ThermalStatus.red:
      return False
    self.overheated = True
    return True


class AlertsLost:
  """
  selfdrived stopped, and with it all alerts, but controlsd goes on with the always-on steering.

  For soundd and controlsd. True for some time, from when both are the case. Also when the steering stops in the meantime
  """
  def __init__(self, delay: float, duration: float):
    self.delay = delay
    self.duration = duration
    self.steered = False
    self.since: float | None = None

  def update(self, sm, steering: bool) -> bool:
    now = time.monotonic()
    missing = now - sm.recv_time['selfdriveState']
    self.steered = steering or (self.steered and missing > 0.5)
    if not sm.seen['selfdriveState'] or missing < self.delay:
      self.since = None
      return False
    if self.since is None and self.steered:
      self.since = now
    return self.since is not None and now - self.since < self.duration
