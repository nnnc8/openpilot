#define CATCH_CONFIG_MAIN

#include "catch2/catch.hpp"
#include "cereal/messaging/messaging.h"
#include "selfdrive/pandad/cluster_fallback.h"

using Frame = ClusterFallback::Frame;

// what create_ui_command() makes
const Frame GREEN = {0x95, 0x04, 0x0c, 0, 0, 0x2c, 0x38, 0x02};       // green icon, solid lines, bands
const Frame WHITE = {0x68, 0x04, 0x0c, 0, 0, 0x2c, 0x38, 0x02};       // white icon, faded lines
const Frame BANDS = {0x55, 0x04, 0x0c, 0, 0, 0x2c, 0x38, 0x02};       // white icon, solid lines, bands: without the setting
const Frame ORANGE = {0xb5, 0x15, 0x0c, 0, 0, 0x2c, 0x38, 0x02};      // green, over the left line, with a beep and hold the wheel

const uint64_t MS = 1'000'000;
const uint64_t START = 100'000 * MS;

void send(ClusterFallback &cluster, uint64_t now, const Frame &hud, uint32_t address = 0x412, uint8_t src = 0) {
  MessageBuilder msg;
  auto can = msg.initEvent().initSendcan(2);
  Frame other = {1, 2, 3, 4, 5};
  can[0].setAddress(0x2e4);
  can[0].setDat(kj::arrayPtr(other.data(), 5));
  can[1].setAddress(address);
  can[1].setSrc(src);
  Frame copy = hud;
  can[1].setDat(kj::arrayPtr(copy.data(), copy.size()));
  cluster.update(can.asReader(), now);
}

// what is sent after the last message of card, every 100 ms
std::vector<Frame> silence(ClusterFallback &cluster, uint64_t start, bool warn, int seconds = 10) {
  std::vector<Frame> frames;
  for (int i = 1; i <= seconds * 10; ++i) {
    if (auto frame = cluster.next(start + i * 100 * MS, warn)) {
      REQUIRE(i > 5);
      frames.push_back(*frame);
    }
  }
  return frames;
}

TEST_CASE("the icon turns white, and then it's quiet") {
  ClusterFallback cluster;
  for (const Frame &hud : {GREEN, ORANGE}) {
    send(cluster, START, hud);
    REQUIRE(silence(cluster, START, false) == std::vector<Frame>(ClusterFallback::CLEAR_FRAMES, WHITE));
  }
}

TEST_CASE("with the warning") {
  ClusterFallback cluster;
  for (const Frame &hud : {GREEN, ORANGE, BANDS}) {
    send(cluster, START, hud);
    auto frames = silence(cluster, START, true);

    Frame hold = WHITE, beep = WHITE;
    hold[1] |= 0x01;
    beep[1] |= 0x11;
    std::vector<Frame> expected(5, beep);
    expected.insert(expected.end(), 25, hold);
    expected.insert(expected.end(), ClusterFallback::CLEAR_FRAMES, WHITE);  // nothing stays on
    REQUIRE(frames == expected);
  }
}

TEST_CASE("without the warning only a green icon is taken back") {
  ClusterFallback cluster;
  REQUIRE(!cluster.green());
  for (const Frame &hud : {GREEN, ORANGE}) {
    send(cluster, START, hud);
    REQUIRE(cluster.green());
  }
  for (const Frame &hud : {BANDS, WHITE}) {
    send(cluster, START, hud);
    REQUIRE(!cluster.green());
  }
}

TEST_CASE("nothing to take back") {
  ClusterFallback cluster;
  REQUIRE(silence(cluster, START, true).empty());

  send(cluster, START, WHITE);
  REQUIRE(silence(cluster, START, true).empty());

  // the driver paused the steering before card stopped
  send(cluster, START, GREEN);
  send(cluster, START + 200 * MS, WHITE);
  REQUIRE(silence(cluster, START + 200 * MS, true).empty());

  // not the message to the instrument cluster
  send(cluster, START, GREEN, 0x411);
  send(cluster, START, GREEN, 0x412, 2);
  REQUIRE(silence(cluster, START, true).empty());
}

TEST_CASE("card comes back") {
  ClusterFallback cluster;
  send(cluster, START, GREEN);
  REQUIRE(!cluster.next(START + 400 * MS, true));
  REQUIRE(cluster.next(START + 600 * MS, true));

  // messages without the one to the cluster also count, it's only sent every 0.2 seconds
  send(cluster, START + 700 * MS, GREEN, 0x411);
  REQUIRE(!cluster.next(START + 1100 * MS, true));
  REQUIRE(silence(cluster, START + 700 * MS, false).size() == ClusterFallback::CLEAR_FRAMES);
}
