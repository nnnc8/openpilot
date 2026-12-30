#include <cmath>
#include <cstdlib>
#include <fstream>

#include "catch2/catch.hpp"
#include "common/journey.h"
#include "common/util.h"

namespace {

const double DT = 0.05;

struct Drive {
  JourneyTracker tracker;
  std::vector<JourneyTrip> finished;
  JourneySample sample;

  Drive() { sample.t = 100.; }

  void run(double seconds, double v_ego, double a_ego = 0.) {
    sample.v_ego = v_ego;
    sample.a_ego = a_ego;
    sample.standstill = v_ego == 0.;
    for (int i = 0; i < std::lround(seconds / DT); ++i) {
      sample.t += DT;
      if (auto trip = tracker.update(sample)) finished.push_back(*trip);
    }
  }
};

std::string make_dir() {
  char path[] = "/tmp/journey_XXXXXX";
  return mkdtemp(path);
}

JourneyTrip make_trip(const std::string &id) {
  JourneyTrip trip;
  trip.id = id;
  trip.start_time = 1.7e9;
  trip.duration = 600.;
  trip.moving_time = 500.;
  trip.full_distance = 4000.;
  trip.steer_distance = 2000.;
  trip.manual_distance = 1000.;
  trip.engine_off_distance = 2100.;
  trip.engine_on_distance = 4900.;
  trip.takeovers = 1;
  trip.hard_brakes = 2;
  return trip;
}

}  // namespace

TEST_CASE("journey: a trip is from the first to the last movement") {
  Drive d;
  d.run(600, 0.);  // warming up
  REQUIRE(!d.tracker.active());
  d.run(100, 10.);
  d.run(60, 0.);   // red light
  d.run(100, 10.);
  d.run(900, 0.);  // parked with the car on

  auto trip = d.tracker.finish();
  REQUIRE(trip);
  REQUIRE(trip->duration == Approx(260.).margin(0.2));
  REQUIRE(trip->moving_time == Approx(200.).margin(0.2));
  REQUIRE(trip->distance() == Approx(2000.).margin(2.));
  REQUIRE(trip->average_speed() == Approx(2000. / 260.).margin(0.02));
  REQUIRE(trip->moving_speed() == Approx(10.).margin(0.02));
  REQUIRE(JourneyTrip().average_speed() == 0.);
  REQUIRE(JourneyTrip().moving_speed() == 0.);
  REQUIRE(!d.tracker.active());
  REQUIRE(!d.tracker.finish());
}

TEST_CASE("journey: how much of the distance the engine was off") {
  using Engine = JourneySample::Engine;
  Drive d;
  d.sample.engine = Engine::OFF;
  d.run(100, 5.);
  d.run(300, 0.);  // standing still with the engine off doesn't count
  d.sample.engine = Engine::RUNNING;
  d.run(100, 15.);
  REQUIRE(*d.tracker.trip().engine_off_share() == Approx(0.25).margin(0.005));

  // a short gap is left out, and with a long one it isn't known
  d.sample.engine = Engine::UNKNOWN;
  d.run(10, 15.);
  REQUIRE(*d.tracker.trip().engine_off_share() == Approx(0.25).margin(0.005));
  d.run(100, 15.);
  REQUIRE(!d.tracker.trip().engine_off_share());

  // never off is not the same as unknown
  Drive running;
  running.sample.engine = Engine::RUNNING;
  running.run(100, 10.);
  REQUIRE(*running.tracker.trip().engine_off_share() == 0.);
  REQUIRE(!JourneyTrip().engine_off_share());
}

TEST_CASE("journey: a long stop splits the trip, also if the device never goes offroad") {
  Drive d;
  d.run(100, 10.);
  d.run(3 * 3600, 0.);
  d.run(50, 10.);

  REQUIRE(d.finished.size() == 1);
  REQUIRE(d.finished[0].duration == Approx(100.).margin(0.2));
  auto second = d.tracker.finish();
  REQUIRE(second);
  REQUIRE(second->duration == Approx(50.).margin(0.2));
  REQUIRE(second->distance() == Approx(500.).margin(1.));
}

TEST_CASE("journey: moving the car a few meters is not a trip") {
  Drive d;
  d.run(20, 2.);
  REQUIRE(!d.tracker.finish());
}

TEST_CASE("journey: distance is split by who is driving") {
  Drive d;
  d.run(10, 10.);
  d.sample.lat_active = true;
  d.run(20, 10.);
  d.sample.enabled = true;
  d.run(30, 10.);
  d.sample.lat_active = false;  // e.g. steering paused by the blinker
  d.run(10, 10.);

  auto trip = d.tracker.finish();
  REQUIRE(trip);
  REQUIRE(trip->manual_distance == Approx(100.).margin(1.));
  REQUIRE(trip->steer_distance == Approx(200.).margin(1.));
  REQUIRE(trip->full_distance == Approx(400.).margin(1.));
}

TEST_CASE("journey: a gap in the data adds no distance") {
  Drive d;
  d.run(100, 10.);
  d.sample.t += 60.;
  d.run(100, 10.);
  REQUIRE(d.tracker.trip().distance() == Approx(2000.).margin(2.));
}

TEST_CASE("journey: a speed that can't be real is skipped") {
  Drive d;
  d.run(100, 10.);
  for (double v_ego : {INFINITY, -INFINITY, NAN, 1000.f}) {
    d.run(1, v_ego, -10.);
    d.run(1, 10.);
  }
  REQUIRE(d.tracker.trip().distance() == Approx(1080.).margin(1.));
  REQUIRE(d.tracker.trip().hard_brakes == 0);
}

TEST_CASE("journey: takeovers") {
  Drive d;
  d.sample.enabled = true;
  d.run(20, 15.);

  SECTION("an ordinary stop is not a takeover") {
    d.sample.enabled = false;
    d.run(5, 10., -1.5);
    REQUIRE(d.tracker.trip().takeovers == 0);
  }
  SECTION("strong braking right after the disengagement") {
    d.sample.enabled = false;
    d.run(1, 15., -1.);
    d.run(2, 12., -2.2);
    REQUIRE(d.tracker.trip().takeovers == 1);
  }
  SECTION("strong braking much later") {
    d.sample.enabled = false;
    d.run(5, 15.);
    d.run(2, 12., -2.2);
    REQUIRE(d.tracker.trip().takeovers == 0);
  }
  SECTION("openpilot asked for it") {
    d.sample.critical_alert = true;
    d.run(1, 15.);
    d.sample.enabled = d.sample.critical_alert = false;
    d.run(5, 15.);
    REQUIRE(d.tracker.trip().takeovers == 1);
  }
}

TEST_CASE("journey: hard braking counts once") {
  Drive d;
  d.run(20, 15.);
  d.run(0.2, 15., -3.);  // too short
  d.run(1, 15.);
  REQUIRE(d.tracker.trip().hard_brakes == 0);
  d.run(3, 10., -3.);
  d.run(1, 10.);
  REQUIRE(d.tracker.trip().hard_brakes == 1);
  d.run(1, 10., -3.);
  REQUIRE(d.tracker.trip().hard_brakes == 2);
}

TEST_CASE("journey: resume keeps counting") {
  Drive d;
  d.run(100, 10.);
  const JourneyTrip saved = d.tracker.trip();
  const double start = d.tracker.startedAt();

  Drive restarted;
  restarted.sample.t = d.sample.t + 5.;
  restarted.tracker.resume(saved, start);
  restarted.run(100, 10.);
  REQUIRE(restarted.tracker.trip().duration == Approx(205.).margin(0.2));
  REQUIRE(restarted.tracker.trip().distance() == Approx(2000.).margin(2.));
}

TEST_CASE("journey store: trips and checkpoint") {
  const std::string dir = make_dir() + "/journey";
  JourneyStore store(dir);
  REQUIRE(store.loadTrips().empty());
  REQUIRE(!store.loadCheckpoint());

  // larger than a double can hold exactly
  REQUIRE(store.saveCheckpoint({make_trip("a"), "boot", 9007199254740993ULL, 12.5}));
  auto checkpoint = store.loadCheckpoint();
  REQUIRE(checkpoint);
  REQUIRE(checkpoint->trip.id == "a");
  REQUIRE(checkpoint->boot_id == "boot");
  REQUIRE(checkpoint->session == 9007199254740993ULL);
  REQUIRE(checkpoint->start == 12.5);

  REQUIRE(store.addTrip(make_trip("a")));
  REQUIRE(!store.loadCheckpoint());
  REQUIRE(store.addTrip(std::nullopt));

  auto trips = JourneyStore(dir).loadTrips();
  REQUIRE(trips.size() == 1);
  REQUIRE(trips[0].start_time == 1.7e9);
  REQUIRE(trips[0].distance() == 7000.);
  REQUIRE(trips[0].moving_time == 500.);
  REQUIRE(trips[0].takeovers == 1);
  REQUIRE(trips[0].hard_brakes == 2);

  store.clear();
  REQUIRE(store.loadTrips().empty());
}

TEST_CASE("journey store: survives a power loss while writing") {
  const std::string dir = make_dir();
  JourneyStore store(dir);
  store.addTrip(make_trip("a"));
  std::ofstream(dir + "/trips.jsonl", std::ios::app) << "{\"id\": \"cut o";
  store.addTrip(make_trip("b"));
  store.addTrip(make_trip("b"));  // written, but the checkpoint wasn't removed in time

  auto trips = store.loadTrips();
  REQUIRE(trips.size() == 2);
  REQUIRE(trips[0].id == "a");
  REQUIRE(trips[1].id == "b");

  std::ofstream(dir + "/current.json") << "{\"trip\": {";
  REQUIRE(!store.loadCheckpoint());
}

TEST_CASE("journey store: a trip that can't be written is kept") {
  const std::string dir = make_dir();
  JourneyStore store(dir);
  REQUIRE(util::create_directories(dir + "/trips.jsonl", 0775));  // makes writing fail
  REQUIRE(!store.addTrip(make_trip("a")));
  REQUIRE(!store.saveCheckpoint({make_trip("b"), "boot", 1, 1.}));
  REQUIRE(rmdir((dir + "/trips.jsonl").c_str()) == 0);
  REQUIRE(store.saveCheckpoint({make_trip("b"), "boot", 1, 1.}));
  REQUIRE(store.loadTrips().size() == 1);
}

TEST_CASE("journey: totals of the old board") {
  auto totals = parse_old_journey_totals(R"({"totals": {"moving_distance_m": 5000.0, "moving_time_s": 600, "assisted_distance_m": 3000}})");
  REQUIRE(totals.distance == 5000.);
  REQUIRE(totals.moving_time == 600.);
  REQUIRE(totals.full_distance == 3000.);
  REQUIRE(parse_old_journey_totals("").distance == 0.);
  REQUIRE(parse_old_journey_totals("[1").distance == 0.);
}
