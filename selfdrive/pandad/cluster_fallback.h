#pragma once

#include <array>
#include <cstdint>
#include <cstring>
#include <optional>

#include "cereal/gen/cpp/log.capnp.h"

// The lane icon and the bands beside the lane in the instrument cluster say whether openpilot steers. Only card sends
// them (LKAS_HUD), and the panda doesn't let the camera's own through. When card or controlsd stops, nothing would take
// them back, and the cluster could go on saying that the car steers. pandad still runs then, so it does.
class ClusterFallback {
public:
  static constexpr uint32_t LKAS_HUD = 0x412;
  static constexpr uint64_t LOST_TIME = 500'000'000;    // ns without a message from card, which sends at 100 Hz
  static constexpr uint64_t WARN_TIME = 3'000'000'000;  // ns
  static constexpr uint64_t BEEP_TIME = 500'000'000;    // ns
  static constexpr int CLEAR_FRAMES = 5;

  using Frame = std::array<uint8_t, 8>;

  // card is sending
  void update(const capnp::List<cereal::CanData>::Reader &can, uint64_t now) {
    last_sent = now;
    since = 0;
    cleared = 0;
    for (const auto &msg : can) {
      if (msg.getAddress() == LKAS_HUD && msg.getSrc() == 0 && msg.getDat().size() == hud.size()) {
        std::memcpy(hud.data(), msg.getDat().begin(), hud.size());
        steering = green() || (hud[0] & 3) != 0;  // BARRIERS
      }
    }
  }

  // card has sent nothing. Whether the cluster still says that openpilot steers
  bool stale(uint64_t now) const {
    return steering && now > last_sent + LOST_TIME;
  }

  // only with the steering status setting. card read it when it started, and it may have been changed since
  bool green() const {
    return (hud[0] >> 6) == 2;  // LKAS_STATUS
  }

  // what to send instead, until the cluster has been told. After that it's quiet, so the car can tell for itself that
  // the messages are missing
  std::optional<Frame> next(uint64_t now, bool warn) {
    if (!stale(now)) return std::nullopt;
    if (since == 0) since = now;

    Frame frame = hud;
    frame[0] = (1 << 6) | (2 << 4) | (2 << 2);  // white icon, faded lines, no bands
    frame[1] &= ~0x13;                          // no LDA_ALERT and TWO_BEEPS
    if (warn && now - since < WARN_TIME) {
      frame[1] |= 1;  // hold the steering wheel
      if (now - since < BEEP_TIME) frame[1] |= 0x10;
    } else if (++cleared >= CLEAR_FRAMES) {
      steering = false;
    }
    return frame;
  }

private:
  Frame hud = {};
  bool steering = false;
  uint64_t last_sent = 0;
  uint64_t since = 0;
  int cleared = 0;
};
