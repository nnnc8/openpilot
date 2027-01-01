#include "common/journey.h"

#include <fcntl.h>
#include <unistd.h>

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <sstream>
#include <unordered_set>

#include "common/swaglog.h"
#include "common/util.h"
#include "third_party/json11/json11.hpp"

namespace {

const double MIN_TRIP_DISTANCE = 100.;    // m
const double MAX_STOP_TIME = 30. * 60.;   // s, a longer stop splits the trip
const double MAX_SAMPLE_GAP = 2.;         // s
const double MAX_SPEED = 100.;            // m/s, anything else is not a measurement

// same as system/fleetmanager/indexer.py, so that both pages count the same events
const double HARD_BRAKE_ACCEL = -2.5;     // m/s^2
const double HARD_BRAKE_MIN_TIME = 0.4;   // s
const double TAKEOVER_MIN_SPEED = 3.;     // m/s
const double TAKEOVER_ACCEL = -2.;        // m/s^2
const double TAKEOVER_TIME = 3.;          // s

double positive(const json11::Json &obj, const std::string &key) {
  const double value = obj[key].number_value();
  return std::isfinite(value) ? std::max(0., value) : 0.;
}

json11::Json::object trip_to_json(const JourneyTrip &trip) {
  return {
    {"id", trip.id},
    {"start_time", trip.start_time},
    {"duration", trip.duration},
    {"moving_time", trip.moving_time},
    {"full_distance", trip.full_distance},
    {"steer_distance", trip.steer_distance},
    {"manual_distance", trip.manual_distance},
    {"engine_off_distance", trip.engine_off_distance},
    {"engine_on_distance", trip.engine_on_distance},
    {"takeovers", trip.takeovers},
    {"hard_brakes", trip.hard_brakes},
  };
}

std::optional<JourneyTrip> trip_from_json(const json11::Json &obj) {
  JourneyTrip trip;
  trip.id = obj["id"].string_value();
  if (trip.id.empty()) return std::nullopt;

  trip.start_time = positive(obj, "start_time");
  trip.duration = positive(obj, "duration");
  trip.moving_time = positive(obj, "moving_time");
  trip.full_distance = positive(obj, "full_distance");
  trip.steer_distance = positive(obj, "steer_distance");
  trip.manual_distance = positive(obj, "manual_distance");
  trip.engine_off_distance = positive(obj, "engine_off_distance");
  trip.engine_on_distance = positive(obj, "engine_on_distance");
  trip.takeovers = positive(obj, "takeovers");
  trip.hard_brakes = positive(obj, "hard_brakes");
  return trip;
}

bool write_and_sync(const std::string &path, const std::string &data, int flags) {
  int fd = HANDLE_EINTR(open(path.c_str(), O_WRONLY | O_CREAT | O_CLOEXEC | flags, 0664));
  if (fd < 0) return false;
  bool ok = HANDLE_EINTR(write(fd, data.data(), data.size())) == (ssize_t)data.size();
  ok = HANDLE_EINTR(fsync(fd)) == 0 && ok;
  close(fd);
  return ok;
}

void sync_dir(const std::string &dir) {
  int fd = HANDLE_EINTR(open(dir.c_str(), O_RDONLY | O_CLOEXEC));
  if (fd >= 0) {
    HANDLE_EINTR(fsync(fd));
    close(fd);
  }
}

}  // namespace

bool journey_worth_keeping(const JourneyTrip &trip) {
  return trip.distance() >= MIN_TRIP_DISTANCE;
}

std::optional<JourneyTrip> JourneyTracker::update(const JourneySample &sample) {
  std::optional<JourneyTrip> finished;
  if (active() && sample.t - last_move > MAX_STOP_TIME) {
    finished = finish();
  }
  if (!(std::abs(sample.v_ego) < MAX_SPEED)) return finished;  // also when it's NaN

  const bool moving = !sample.standstill && sample.v_ego > 0.1;
  if (moving) {
    if (!active()) {
      start = sample.t;
    }
    const double dt = prev ? sample.t - prev->t : 0.;
    if (dt > 0. && dt <= MAX_SAMPLE_GAP) {
      const double distance = sample.v_ego * dt;
      current.moving_time += dt;
      if (sample.enabled) {
        current.full_distance += distance;
      } else if (sample.lat_active) {
        current.steer_distance += distance;
      } else {
        current.manual_distance += distance;
      }
      if (sample.engine == JourneySample::Engine::OFF) current.engine_off_distance += distance;
      if (sample.engine == JourneySample::Engine::RUNNING) current.engine_on_distance += distance;
    }
    last_move = sample.t;
    current.duration = last_move - start;
  }

  updateEvents(sample);
  prev = sample;
  return finished;
}

void JourneyTracker::updateEvents(const JourneySample &sample) {
  const double dt = prev ? std::clamp(sample.t - prev->t, 0., MAX_SAMPLE_GAP) : 0.;

  // hard braking counts once, when it has lasted long enough
  if (sample.a_ego <= HARD_BRAKE_ACCEL && !sample.standstill) {
    const bool counted = brake_time >= HARD_BRAKE_MIN_TIME;
    brake_time += dt;
    if (!counted && brake_time >= HARD_BRAKE_MIN_TIME) current.hard_brakes++;
  } else {
    brake_time = 0.;
  }

  // a takeover is a disengagement that openpilot asked for, or one with strong braking.
  // Most of the others are just ordinary stops.
  if (disengaged && sample.t - *disengaged <= TAKEOVER_TIME && sample.a_ego <= TAKEOVER_ACCEL) {
    current.takeovers++;
    disengaged.reset();
  }
  if (prev && prev->enabled) {
    if (sample.critical_alert) last_critical = sample.t;
    if (!sample.enabled && sample.v_ego >= TAKEOVER_MIN_SPEED) {
      if (last_critical && sample.t - *last_critical <= TAKEOVER_TIME) {
        current.takeovers++;
      } else {
        disengaged = sample.t;
      }
    }
  }
}

std::optional<JourneyTrip> JourneyTracker::finish() {
  const JourneyTrip trip = current;
  reset();
  return journey_worth_keeping(trip) ? std::make_optional(trip) : std::nullopt;
}

void JourneyTracker::resume(const JourneyTrip &trip, double start_) {
  reset();
  current = trip;
  start = start_;
  last_move = start + trip.duration;
}

JourneyStore::JourneyStore(const std::string &dir_)
    : dir(dir_), trips_path(dir_ + "/trips.jsonl"), checkpoint_path(dir_ + "/current.json") {
  if (!util::create_directories(dir, 0775)) {
    LOGE("journey: can't create %s", dir.c_str());
  }
}

std::vector<JourneyTrip> JourneyStore::loadTrips() const {
  std::vector<JourneyTrip> trips;
  std::unordered_set<std::string> ids;
  std::istringstream lines(util::read_file(trips_path));
  for (std::string line; std::getline(lines, line);) {
    // a power loss can leave part of a line, or the same trip twice
    std::string err;
    auto trip = trip_from_json(json11::Json::parse(line, err));
    if (trip && ids.insert(trip->id).second) {
      trips.push_back(*trip);
    }
  }
  return trips;
}

std::optional<JourneyCheckpoint> JourneyStore::loadCheckpoint() const {
  std::string err;
  const json11::Json obj = json11::Json::parse(util::read_file(checkpoint_path), err);
  auto trip = trip_from_json(obj["trip"]);
  if (!trip) return std::nullopt;
  return JourneyCheckpoint{*trip, obj["boot_id"].string_value(),
                           std::strtoull(obj["session"].string_value().c_str(), nullptr, 10),
                           positive(obj, "start")};
}

bool JourneyStore::flush() {
  if (pending.empty()) return true;

  // start with a newline, in case the last write was cut off
  std::string data = "\n";
  for (const auto &trip : pending) {
    data += json11::Json(trip_to_json(trip)).dump() + "\n";
  }
  if (!write_and_sync(trips_path, data, O_APPEND)) {
    LOGE("journey: failed to write %s, errno=%d", trips_path.c_str(), errno);
    return false;
  }
  sync_dir(dir);
  pending.clear();
  return true;
}

bool JourneyStore::addTrip(const std::optional<JourneyTrip> &trip) {
  if (trip) pending.push_back(*trip);
  if (!flush()) return false;
  unlink(checkpoint_path.c_str());
  sync_dir(dir);
  return true;
}

bool JourneyStore::saveCheckpoint(const JourneyCheckpoint &checkpoint) {
  // the old checkpoint may be the only copy of a trip that couldn't be added yet
  if (!flush()) return false;

  const std::string data = json11::Json(json11::Json::object{
    {"trip", trip_to_json(checkpoint.trip)},
    {"boot_id", checkpoint.boot_id},
    {"session", std::to_string(checkpoint.session)},
    {"start", checkpoint.start},
  }).dump();

  const std::string tmp_path = checkpoint_path + ".tmp";
  if (!write_and_sync(tmp_path, data, O_TRUNC) || rename(tmp_path.c_str(), checkpoint_path.c_str()) != 0) {
    LOGE("journey: failed to write %s, errno=%d", checkpoint_path.c_str(), errno);
    return false;
  }
  sync_dir(dir);
  return true;
}

void JourneyStore::clear() {
  pending.clear();
  unlink(checkpoint_path.c_str());
  unlink(trips_path.c_str());
  sync_dir(dir);
}

JourneySummary parse_old_journey_totals(const std::string &json) {
  std::string err;
  const json11::Json totals = json11::Json::parse(json, err)["totals"];
  return {positive(totals, "moving_distance_m"), positive(totals, "moving_time_s"), positive(totals, "assisted_distance_m")};
}
