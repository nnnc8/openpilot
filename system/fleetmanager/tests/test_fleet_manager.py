import io
import json
import zipfile

import pytest
from flask.testing import FlaskClient

from openpilot.common.params import Params
from openpilot.system.fleetmanager import auth, fleet_manager, indexer
from openpilot.system.fleetmanager import helpers as fleet
from openpilot.system.fleetmanager.tests.conftest import ROUTE, write_log
from openpilot.system.fleetmanager.vehicle import DRIVE, OFF, PARK, get_vehicle_state


class Client(FlaskClient):
  def open(self, *args, **kwargs):
    # reads the whole response and closes it, like the web server does
    return super().open(*args, buffered=True, **kwargs)


@pytest.fixture
def client(log_root, monkeypatch):
  app = fleet_manager.app
  monkeypatch.setattr(app, "testing", True)
  monkeypatch.setattr(app, "test_client_class", Client)
  monkeypatch.setattr(app, "secret_key", auth.get_session_key())
  monkeypatch.setattr(fleet_manager, "merges", fleet_manager.media.MergeQueue(lambda: False))
  auth._failures.clear()
  return app.test_client()


@pytest.fixture
def user(client):
  assert client.get(f"/login?key={auth.get_password()}").location == "/"
  return client


@pytest.fixture
def vehicle(monkeypatch):
  def set_state(state):
    monkeypatch.setattr(fleet_manager, "vehicle_state", lambda: state)
  set_state(OFF)
  return set_state


def test_vehicle_state():
  params = Params()
  assert get_vehicle_state(params) == OFF
  params.put_bool("IsOnroad", True)
  assert get_vehicle_state(params) == DRIVE
  params.put_bool("InPark", True)
  assert get_vehicle_state(params) == PARK


def test_everything_needs_a_login(client):
  open_rules = {"login", "static"}
  for rule in fleet_manager.app.url_map.iter_rules():
    if rule.endpoint in open_rules:
      continue
    path = rule.build(dict.fromkeys(rule.arguments, "x"))[1]
    response = client.open(path, method="POST" if "POST" in rule.methods else "GET")
    assert response.status_code == 401 or response.location == "/login", path


def test_login(client):
  assert client.post("/login", data={"key": "wrong"}).status_code == 403
  response = client.post("/login", data={"key": auth.get_password()})
  assert response.location == "/"
  assert "HttpOnly" in response.headers["Set-Cookie"] and "SameSite=Lax" in response.headers["Set-Cookie"]
  assert client.get("/").status_code == 200


def test_password_can_not_be_guessed(client):
  for _ in range(auth.MAX_FAILURES):
    client.post("/login", data={"key": "wrong"})
  response = client.post("/login", data={"key": auth.get_password()})
  assert response.status_code == 403 and "一分鐘" in response.text


def test_changing_the_password_ends_sessions(user, monkeypatch):
  Params().put("FleetManagerPassword", "12345678")
  monkeypatch.setattr(fleet_manager.app, "secret_key", auth.get_session_key())
  assert user.get("/api/state").status_code == 401


def test_pages(user):
  for path in ("/", "/about", "/error_logs"):
    assert user.get(path).status_code == 200, path
  assert user.get("/footage/some-route").location == "/"


@pytest.mark.parametrize("state, play, compatible", [(OFF, 200, 200), (PARK, 200, 423), (DRIVE, 423, 423)])
def test_what_is_allowed(user, vehicle, video_route, state, play, compatible):
  vehicle(state)
  assert user.get("/api/trips").status_code == 200
  assert user.get(f"/video/{video_route}--0/qcamera.mp4").status_code == play
  assert user.get(f"/video/{video_route}--0/qcamera.mp4?compatible=1").status_code == compatible
  assert user.get(f"/api/trips/{video_route}/clip/fcamera?start=1&end=8").status_code == play
  assert user.get(f"/api/trips/{video_route}/full/fcamera").status_code == play
  assert user.post(f"/api/trips/{video_route}/merge", json={"start": 1, "end": 8}).status_code == 200


def test_video_can_be_seeked(user, vehicle, video_route):
  # iPhones don't play a video without this
  response = user.get(f"/video/{video_route}--0/fcamera.mp4", headers={"Range": "bytes=0-1"})
  assert response.status_code == 206 and len(response.data) == 2


def test_download_names(user, vehicle, video_route):
  for path in ("clip/fcamera?start=1&end=8", "full/fcamera"):
    header = user.get(f"/api/trips/{video_route}/{path}").headers["Content-Disposition"]
    assert "filename*=UTF-8''" in header and "%E5%89%8D%E9%8F%A1%E9%A0%AD.mp4" in header


def test_errors(user, vehicle, add_segment):
  add_segment(0, cameras=("qcamera",))
  trip = f"/api/trips/{ROUTE}"
  for path, status in {
    "/api/trips/nope/name?start=0&end=1": 404,
    f"{trip}/name?start=5&end=5": 400,
    f"{trip}/name?start=nan&end=5": 400,
    f"{trip}/clip/qcamera?start=0&end=9999": 400,
    f"{trip}/clip/dcamera?start=0&end=5": 404,
    f"{trip}/clip/nope?start=0&end=5": 404,
    f"/video/{ROUTE}--0/dcamera.mp4": 404,
    f"/video/{ROUTE}--0/nope.mp4": 404,
    f"/video/{ROUTE}--9/qcamera.mp4": 404,
    f"/video/{ROUTE}--0/qcamera.mp4?r=../x": 400,
    f"/video/{ROUTE}--0/qcamera.mp4": 500,  # not a real video
    "/video/..--0/qcamera.mp4": 404,
    "/api/jobs/nope/file": 404,
  }.items():
    response = user.get(path)
    assert (response.status_code, bool(response.get_json()["error"])) == (status, True), path
  assert user.post(f"{trip}/merge", json={"start": 0, "end": 5}).status_code == 404
  assert user.post("/api/mark", json={}).status_code == 409
  # another website can only send forms
  assert user.post(f"{trip}/save", data={"start": 0, "end": 5}).status_code == 400


def test_save(user, vehicle, add_segment):
  add_segment(0)
  indexer.index_new_segments()
  vehicle(DRIVE)
  saved = user.post(f"/api/trips/{ROUTE}/save", json={"start": 5, "end": 20, "saved": True}).get_json()["trip"]
  assert saved["segments"][0]["saved"]
  not_saved = user.post(f"/api/trips/{ROUTE}/save", json={"start": 5, "end": 20, "saved": False}).get_json()["trip"]
  assert not not_saved["segments"][0]["saved"]


def test_mark(user, vehicle, add_segment):
  add_segment(0, recording=True)
  assert user.post("/api/mark", json={}).status_code == 409
  vehicle(DRIVE)
  assert user.post("/api/mark", json={}).status_code == 200
  event, = user.get("/api/trips").get_json()["trips"][0]["events"]
  assert (event["type"], event["saved"]) == ("mark", True)


def test_evidence(user, vehicle, add_segment):
  add_segment(0)
  Params().put("GitBranch", "my-branch")
  response = user.get(f"/api/trips/{ROUTE}/evidence.zip")
  with zipfile.ZipFile(io.BytesIO(response.data)) as pack:
    assert json.loads(pack.read("git.json"))["branch"] == "my-branch"
    assert json.loads(pack.read("route.json"))["id"] == ROUTE
    assert set(json.loads(pack.read("params.json"))) == set(fleet.DRIVING_SETTINGS)


@pytest.mark.parametrize("path, log_name", [("signals.zip", "rlog.zst"), ("load.zip", "qlog.zst")])
def test_logs(user, vehicle, add_segment, path, log_name):
  path = f"/api/trips/{ROUTE}/{path}"
  for num in range(3):
    directory = add_segment(num, recording=num == 2)
    if num == 0:
      indexer.index_new_segments()
      (directory / "qlog.zst").unlink()
    else:
      write_log(directory / log_name, seconds=1)
  for state, status in ((OFF, 200), (PARK, 200), (DRIVE, 423)):
    vehicle(state)
    assert user.get(f"{path}?start=0&end=180").status_code == status
  vehicle(PARK)
  assert user.get(f"{path}?start=0&end=60").status_code == 404
  assert user.get(f"{path}?start=0&end=99999").status_code == 400

  response = user.get(f"{path}?start=0&end=180")
  assert "filename*=UTF-8''2026-06-21_0801_%E8%" in response.headers["Content-Disposition"]
  with zipfile.ZipFile(io.BytesIO(response.data)) as pack:
    assert json.loads(pack.read("info.json"))["segments"] == [{"id": f"{ROUTE}--1", "recording": False}, {"id": f"{ROUTE}--2", "recording": True}]


def test_driving_stops_everything(monkeypatch):
  calls = []
  monkeypatch.setattr(fleet, "stop_ffmpeg", lambda only_encoding=False: calls.append(only_encoding))
  for state in (OFF, PARK, DRIVE):
    fleet_manager.enforce_vehicle_state(state)
  assert calls == [True, False]
