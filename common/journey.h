#pragma once

#include <cstdint>
#include <optional>
#include <string>
#include <vector>

// A trip goes from the first to the last time the car moved, so waiting at a red light
// counts, and sitting in the parked car before or after the drive doesn't.
struct JourneyTrip {
  std::string id;
  double start_time = 0.0;  // s since epoch, 0 if the clock was never set during the trip
  double duration = 0.0;    // s, from the first to the last movement
  double moving_time = 0.0; // s

  // every meter is in exactly one of these
  double full_distance = 0.0;    // m, openpilot controls speed and steering
  double steer_distance = 0.0;   // m, openpilot only steers
  double manual_distance = 0.0;  // m

  // m, both 0 for a trip from before this was recorded or in a car that doesn't say whether the engine runs
  double engine_off_distance = 0.0;
  double engine_on_distance = 0.0;

  int takeovers = 0;
  int hard_brakes = 0;

  double distance() const { return full_distance + steer_distance + manual_distance; }
  // in m/s, 0 if it isn't known. The average speed includes the stops, the moving speed doesn't.
  double average_speed() const { return duration > 0.0 ? distance() / duration : 0.0; }
  double moving_speed() const { return moving_time > 0.0 ? distance() / moving_time : 0.0; }
  // how much of the distance the engine was off, from 0 to 1. Nothing if it isn't known for nearly all of the trip.
  std::optional<double> engine_off_share() const {
    const double known = engine_off_distance + engine_on_distance;
    return known > 0.0 && known >= 0.9 * distance() ? std::make_optional(engine_off_distance / known) : std::nullopt;
  }
  double end_time() const { return start_time > 0.0 ? start_time + duration : 0.0; }
};

struct JourneySample {
  enum class Engine { UNKNOWN, OFF, RUNNING };

  double t = 0.0;  // s since boot
  double v_ego = 0.0;
  double a_ego = 0.0;
  bool standstill = true;
  bool enabled = false;
  bool lat_active = false;
  bool critical_alert = false;
  Engine engine = Engine::UNKNOWN;
};

class JourneyTracker {
public:
  // Returns the finished trip once the car has been parked for a long time
  std::optional<JourneyTrip> update(const JourneySample &sample);
  // The car was turned off. Returns nothing if it didn't really go anywhere.
  std::optional<JourneyTrip> finish();

  void resume(const JourneyTrip &trip, double start);
  void reset() { *this = JourneyTracker(); }

  bool active() const { return start > 0.0; }
  double startedAt() const { return start; }
  const JourneyTrip &trip() const { return current; }

private:
  void updateEvents(const JourneySample &sample);

  JourneyTrip current;
  double start = 0.0;      // s since boot of the first movement, 0 without a trip
  double last_move = 0.0;

  std::optional<JourneySample> prev;
  std::optional<double> last_critical;
  std::optional<double> disengaged;
  double brake_time = 0.0;
};

// The trip in progress, and what is needed to recognize it after a restart
struct JourneyCheckpoint {
  JourneyTrip trip;
  std::string boot_id;
  uint64_t session = 0;
  double start = 0.0;
};

// Finished trips are appended to a file and never rewritten. It isn't in Params, because
// other versions of openpilot delete the params they don't know.
class JourneyStore {
public:
  explicit JourneyStore(const std::string &dir);

  std::vector<JourneyTrip> loadTrips() const;
  std::optional<JourneyCheckpoint> loadCheckpoint() const;

  // Also removes the checkpoint. Trips that can't be written are kept for the next call.
  bool addTrip(const std::optional<JourneyTrip> &trip);
  bool saveCheckpoint(const JourneyCheckpoint &checkpoint);
  void clear();

private:
  bool flush();

  std::string dir, trips_path, checkpoint_path;
  std::vector<JourneyTrip> pending;
};

struct JourneySummary {
  double distance = 0.0;
  double moving_time = 0.0;
  double full_distance = 0.0;
};

// The totals of the previous journey board. Its trips are not usable, since a trip that
// ended with a power loss or reboot was merged into the next one.
JourneySummary parse_old_journey_totals(const std::string &json);
bool journey_worth_keeping(const JourneyTrip &trip);
