#include "selfdrive/ui/qt/journey_recorder.h"

#include <QCoreApplication>
#include <QtConcurrent>

#include "common/timing.h"
#include "common/util.h"
#include "system/hardware/hw.h"

namespace {

const double SAVE_INTERVAL = 10.;             // s
const double MIN_VALID_TIME = 1740096000.;    // 2025-02-21, the clock isn't set before this

std::string journey_dir() {
  return Hardware::PC() ? Path::comma_home() + "/journey" : "/data/journey";
}

}  // namespace

JourneyRecorder::JourneyRecorder(QObject *parent)
    : QObject(parent), boot_id(util::strip(util::read_file("/proc/sys/kernel/random/boot_id"))), store(journey_dir()) {
  writer.setMaxThreadCount(1);  // keeps the writes in order
  history = store.loadTrips();
  unfinished = store.loadCheckpoint();

  QObject::connect(uiState(), &UIState::uiUpdate, this, &JourneyRecorder::updateState);
  QObject::connect(qApp, &QCoreApplication::aboutToQuit, this, [this]() {
    saveCheckpoint();
    writer.waitForDone();
  });
}

JourneyRecorder::~JourneyRecorder() {
  writer.waitForDone();
}

JourneyTrip JourneyRecorder::stamp(JourneyTrip trip, double start) const {
  // derived from the time since boot, so that setting the clock during the trip doesn't matter
  const double now = seconds_since_epoch();
  if (now > MIN_VALID_TIME) {
    trip.start_time = now - (seconds_since_boot() - start);
  }
  trip.id = boot_id + "-" + std::to_string((uint64_t)(start * 1000));
  return trip;
}

std::optional<JourneyTrip> JourneyRecorder::currentTrip() const {
  if (!tracker.active() || !journey_worth_keeping(tracker.trip())) return std::nullopt;
  return stamp(tracker.trip(), tracker.startedAt());
}

void JourneyRecorder::updateState(const UIState &s) {
  const SubMaster &sm = *(s.sm);
  if (sm.rcv_frame("deviceState") == 0) return;

  const auto device_state = sm["deviceState"].getDeviceState();
  const uint64_t new_session = device_state.getStarted() ? device_state.getStartedMonoTime() : 0;
  if (!session || *session != new_session) {
    startSession(new_session, sm.frame);
  }
  if (*session == 0 || !sm.updated("carState")) return;

  // messages from before the car was turned on are still in the SubMaster
  auto recent = [&](const char *name) {
    return sm.rcv_frame(name) >= session_frame && sm.frame - sm.rcv_frame(name) < UI_FREQ;
  };
  const auto car_state = sm["carState"].getCarState();

  JourneySample sample;
  sample.t = sm["carState"].getLogMonoTime() / 1e9;
  sample.v_ego = car_state.getVEgo();
  sample.a_ego = car_state.getAEgo();
  sample.standstill = car_state.getStandstill();
  switch (car_state.getEngineState()) {
    case cereal::CarState::EngineState::OFF: sample.engine = JourneySample::Engine::OFF; break;
    case cereal::CarState::EngineState::RUNNING: sample.engine = JourneySample::Engine::RUNNING; break;
    default: break;
  }
  if (recent("selfdriveState")) {
    const auto selfdrive_state = sm["selfdriveState"].getSelfdriveState();
    sample.enabled = selfdrive_state.getEnabled();
    sample.critical_alert = selfdrive_state.getAlertStatus() == cereal::SelfdriveState::AlertStatus::CRITICAL;
  }
  if (recent("carControl")) {
    sample.lat_active = sm["carControl"].getCarControl().getLatActive();
  }

  const double start = tracker.startedAt();
  if (auto trip = tracker.update(sample)) {
    addTrip(trip, start);
  }
  if (seconds_since_boot() - last_save > SAVE_INTERVAL) {
    saveCheckpoint();
  }
}

void JourneyRecorder::startSession(uint64_t new_session, uint64_t frame) {
  if (tracker.active()) {
    const double start = tracker.startedAt();
    addTrip(tracker.finish(), start);
  }
  tracker.reset();

  if (unfinished) {
    const bool same_boot = unfinished->boot_id == boot_id;
    if (same_boot && new_session != 0 && unfinished->session == new_session) {
      // only the UI was restarted
      tracker.resume(unfinished->trip, unfinished->start);
    } else {
      // the device lost power or was restarted before the trip was finished
      const JourneyTrip trip = same_boot ? stamp(unfinished->trip, unfinished->start) : unfinished->trip;
      const bool known = std::any_of(history.begin(), history.end(), [&](const JourneyTrip &t) { return t.id == trip.id; });
      const bool keep = !known && journey_worth_keeping(trip);
      if (keep) history.push_back(trip);
      QtConcurrent::run(&writer, [this, t = keep ? std::make_optional(trip) : std::nullopt]() { store.addTrip(t); });
    }
    unfinished.reset();
  }

  session = new_session;
  session_frame = frame;
  last_save = seconds_since_boot();
}

void JourneyRecorder::addTrip(std::optional<JourneyTrip> trip, double start) {
  if (trip) {
    trip = stamp(*trip, start);
    history.push_back(*trip);
  }
  QtConcurrent::run(&writer, [this, trip]() { store.addTrip(trip); });
}

void JourneyRecorder::saveCheckpoint() {
  if (!tracker.active() || !session) return;
  last_save = seconds_since_boot();

  const double start = tracker.startedAt();
  const JourneyCheckpoint checkpoint = {stamp(tracker.trip(), start), boot_id, *session, start};
  QtConcurrent::run(&writer, [this, checkpoint]() { store.saveCheckpoint(checkpoint); });
}

void JourneyRecorder::clear() {
  history.clear();
  unfinished.reset();
  tracker.reset();
  QtConcurrent::run(&writer, [this]() { store.clear(); });
}

JourneyRecorder *journeyRecorder() {
  static JourneyRecorder *recorder = new JourneyRecorder(qApp);
  return recorder;
}
