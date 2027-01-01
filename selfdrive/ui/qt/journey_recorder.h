#pragma once

#include <optional>
#include <string>
#include <vector>

#include <QObject>
#include <QThreadPool>

#include "common/journey.h"
#include "selfdrive/ui/ui.h"

// Records the trips. This runs in the UI since msgq has no room for another carState subscriber.
class JourneyRecorder : public QObject {
  Q_OBJECT

public:
  explicit JourneyRecorder(QObject *parent = nullptr);
  ~JourneyRecorder();

  // finished trips, oldest first
  const std::vector<JourneyTrip> &trips() const { return history; }
  std::optional<JourneyTrip> currentTrip() const;
  void clear();

private:
  void updateState(const UIState &s);
  void startSession(uint64_t new_session, uint64_t frame);
  void addTrip(std::optional<JourneyTrip> trip, double start);
  void saveCheckpoint();
  JourneyTrip stamp(JourneyTrip trip, double start) const;

  const std::string boot_id;
  JourneyStore store;  // only used in the writer's thread after the constructor
  QThreadPool writer;

  std::vector<JourneyTrip> history;
  std::optional<JourneyCheckpoint> unfinished;  // from before the UI started
  JourneyTracker tracker;
  std::optional<uint64_t> session;  // when the car was turned on, 0 while it's off
  uint64_t session_frame = 0;
  double last_save = 0.0;
};

JourneyRecorder *journeyRecorder();
