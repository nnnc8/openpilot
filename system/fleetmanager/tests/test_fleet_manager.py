import io
import json
import os
import re
import threading
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask.testing import FlaskClient

from openpilot.common.basedir import BASEDIR
from openpilot.common.params import Params
from openpilot.system.fleetmanager import auth, fleet_manager
from openpilot.system.fleetmanager import helpers as fleet
from openpilot.system.fleetmanager import vehicle as vehicle_module
from openpilot.system.fleetmanager.tests.conftest import ROUTE, TAIPEI, index_all, write_log
from openpilot.system.fleetmanager.vehicle import DRIVE, OFF, PARK, get_vehicle_state
from openpilot.system.loggerd.config import get_trash_root
from openpilot.system.loggerd.deleter import empty_trash

TICKET = "0123456789abcdef" * 2


class Client(FlaskClient):
  def open(self, *args, **kwargs):
    # reads the whole response and closes it, like the web server does
    return super().open(*args, buffered=True, **kwargs)


@pytest.fixture
def client(log_root, monkeypatch):
  app = fleet_manager.app
  monkeypatch.setattr(app, "testing", True)
  monkeypatch.setattr(app, "test_client_class", Client)
  monkeypatch.setattr(fleet_manager, "renders", fleet_manager.media.RenderQueue(lambda: False))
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


def test_vehicle_state(tmp_path, monkeypatch):
  monkeypatch.setattr(vehicle_module, "SHARED_PARAMS", str(tmp_path))
  params, shared_params = Params(), Params(str(tmp_path))
  now = int(time.clock_gettime(time.CLOCK_BOOTTIME))
  shared_params.put("InPark", now)
  assert get_vehicle_state(params) == OFF
  params.put_bool("IsOnroad", True)
  assert get_vehicle_state(params) == PARK

  # the UI stopped, or it's from something else
  for wrong in (now - 10, now + 100, 0):
    shared_params.put("InPark", wrong)
    assert get_vehicle_state(params) == DRIVE
  shared_params.remove("InPark")
  assert get_vehicle_state(params) == DRIVE


def test_everything_needs_a_login(client):
  # these only have what anybody can know
  open_endpoints = {"login", "api_login", "app_page", "download_page", "manifest", "ping", "static"}
  assert fleet_manager.OPEN_ENDPOINTS == open_endpoints
  for rule in fleet_manager.app.url_map.iter_rules():
    if rule.endpoint in open_endpoints:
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


def test_login_does_not_depend_on_the_clock(client, monkeypatch):
  # which is wrong after every start of the device
  monkeypatch.setattr(time, "time", lambda: 1_700_000_000.)
  cookie = client.post("/login", data={"key": auth.get_password()}).headers["Set-Cookie"]
  assert "Max-Age=31536000" in cookie and "Expires=Tue, 01 Jan 2036" in cookie
  monkeypatch.undo()
  assert client.get("/api/state").status_code == 200


def test_password_can_not_be_guessed(client):
  for _ in range(auth.MAX_FAILURES):
    client.post("/login", data={"key": "wrong"})
  response = client.post("/login", data={"key": auth.get_password()})
  assert response.status_code == 403 and "一分鐘" in response.text


def test_changing_the_password_ends_sessions(user):
  assert user.get("/api/state").status_code == 200
  Params().put("FleetManagerPassword", "12345678")
  assert user.get("/api/state").status_code == 401


def test_the_device_does_not_show_that_this_page_exists():
  """The owner wants to be the only one who knows. Everything about it is in PhonePagePopup, which has no button."""
  secret = re.compile(r"網頁|手機控制台|手機鎖車門|用手機看|:808\d|RemoteDoorLocks|FleetManagerPassword|fleetmanager")
  ui = Path(BASEDIR, "selfdrive/ui")
  sources = [path for path in ui.glob("qt/**/*") if path.suffix in (".cc", ".h") and not path.name.startswith(("moc_", "myqrcodes."))]
  assert len(sources) > 50
  assert [path.name for path in sources if secret.search(path.read_text())] == []
  texts = (ui / "translations/main_zh-CHT.ts").read_text()
  start = texts.index("<name>PhonePagePopup</name>")
  assert secret.search(texts, start)
  assert not secret.search(texts[:start] + texts[texts.index("</context>", start):])
  # shown before an update is installed
  assert not secret.search(Path(BASEDIR, "RELEASES.md").read_text().split("\n\n", 1)[0])


def test_login_page_does_not_tell_where_the_password_is(client):
  pages = [client.get(path) for path in ("/login", "/app", "/download")]
  assert [page.status_code for page in pages] == [200] * 3
  assert not any("序號" in page.text for page in pages)


def test_app_on_the_home_screen(client):
  assert client.get("/ping").text == "DSF" and client.get("/ping").headers["Access-Control-Allow-Origin"] == "*"
  page = client.get(f"/app?key={auth.get_token()}")
  # the phone keeps it for when it can't reach the device, so it's the same for everybody
  assert "max-age" in page.headers["Cache-Control"] and "Vary" not in page.headers and "Set-Cookie" not in page.headers
  assert auth.get_token() not in page.text and auth.get_password() not in page.text

  assert client.get(f"/app.webmanifest?key={auth.get_token()}").get_json()["start_url"] == f"/app?key={auth.get_token()}"
  assert client.get("/app.webmanifest?key=wrong").get_json()["start_url"] == "/"

  # an old icon keeps trying, which must not lock out the user
  for _ in range(auth.MAX_FAILURES):
    assert client.post("/api/login", json={"key": auth.get_password()}).status_code == 403
  assert client.post("/api/login", data={"key": auth.get_token()}).status_code == 400
  assert not auth.is_blocked()
  assert client.get("/api/state").status_code == 401
  assert client.post("/api/login", json={"key": auth.get_token()}).status_code == 200
  assert client.get("/api/state").status_code == 200


@pytest.fixture
def small_browser(vehicle, add_segment, monkeypatch):
  """Opens on top of the app, and doesn't have its login"""
  add_segment(0)
  monkeypatch.setattr(auth, "TICKET_WAIT_SEC", 0.)
  monkeypatch.setattr(auth, "_tickets", {})
  return Client(fleet_manager.app)


def test_download_ticket(user, small_browser):
  path = f"/api/trips/{ROUTE}/load.zip?start=0&end=30"
  assert user.post("/api/tickets", json={"ticket": TICKET, "path": path}).status_code == 200
  for _ in range(2):  # a phone can ask more than once
    response = small_browser.get(f"{path}&ticket={TICKET}")
    assert response.status_code == 200 and response.mimetype == "application/zip" and "Set-Cookie" not in response.headers

  # nothing else
  for other in (f"/api/trips/{ROUTE}/load.zip?start=0&end=60", f"/api/trips/{ROUTE}/load.zip?start=0&end=30&end=60",
                f"/api/trips/{ROUTE}/signals.zip?start=0&end=30", "/api/settings/backup.json?"):
    assert small_browser.get(f"{other}&ticket={TICKET}").status_code == 403, other
  for other in ("/api/trips", f"/api/trips/{ROUTE}/track", "/api/settings", f"/video/{ROUTE}--0/qcamera.mp4"):
    user.post("/api/tickets", json={"ticket": TICKET, "path": other})
    assert small_browser.get(f"{other}?ticket={TICKET}").status_code == 401, other
  assert small_browser.get(f"/?ticket={TICKET}").location == "/login"
  assert small_browser.post(f"/api/trips/delete?ticket={TICKET}", json={"trips": [ROUTE]}).status_code == 401
  assert small_browser.post(f"/api/tickets?ticket={TICKET}", json={"ticket": TICKET, "path": path}).status_code == 401


def test_ticket_is_not_a_login(user, small_browser):
  path = f"/api/trips/{ROUTE}/evidence.zip"
  user.post("/api/tickets", json={"ticket": TICKET, "path": path})
  assert small_browser.post("/api/login", json={"key": TICKET}).status_code == 403
  assert small_browser.get(f"/login?key={TICKET}").status_code == 403
  assert small_browser.get(f"/app.webmanifest?key={TICKET}").get_json()["start_url"] == "/"
  small_browser.set_cookie(fleet_manager.COOKIE, TICKET)
  assert small_browser.get("/api/state").status_code == 401
  # and the login isn't a ticket, or on a page that opens without it
  assert small_browser.get(f"{path}?ticket={auth.get_token()}").status_code == 403
  for page in ("/download", "/login", f"{path}?ticket=wrong"):
    assert auth.get_token() not in small_browser.get(page).text, page
  assert auth.get_token() in user.get("/").text  # for the icon on the home screen


def test_tickets_end(user, small_browser, monkeypatch):
  path = f"/api/trips/{ROUTE}/evidence.zip"

  def get():
    return small_browser.get(f"{path}?ticket={TICKET}")
  assert get().status_code == 403 and "再按一次下載" in get().text and get().mimetype == "text/html"

  now = time.monotonic()
  monkeypatch.setattr(auth, "time", SimpleNamespace(monotonic=lambda: now))
  user.post("/api/tickets", json={"ticket": TICKET, "path": path})
  now += auth.TICKET_SEC - 1
  assert get().status_code == 200
  now += 2
  assert get().status_code == 403

  user.post("/api/tickets", json={"ticket": TICKET, "path": path})
  assert get().status_code == 200
  Params().put("FleetManagerPassword", "12345678")
  assert get().status_code == 403


def test_errors_of_a_download_are_readable(user, small_browser, vehicle):
  path = f"/api/trips/{ROUTE}/signals.zip?start=0&end=30"
  user.post("/api/tickets", json={"ticket": TICKET, "path": path})
  vehicle(DRIVE)
  response = small_browser.get(f"{path}&ticket={TICKET}")
  assert response.status_code == 423 and response.mimetype == "text/html" and "打到 P 檔就能使用" in response.text


def test_ticket_can_arrive_later(user, small_browser, monkeypatch):
  monkeypatch.setattr(auth, "TICKET_WAIT_SEC", 10.)
  path = f"/api/trips/{ROUTE}/evidence.zip"
  thread = threading.Timer(0.3, user.post, ("/api/tickets",), {"json": {"ticket": TICKET, "path": path}})
  thread.start()
  assert small_browser.get(f"{path}?ticket={TICKET}").status_code == 200
  thread.join()


@pytest.mark.parametrize("ticket", ["", "1", None, TICKET[:-1], TICKET + "0", TICKET.upper(), ["0"] * 32])
def test_tickets_that_could_be_guessed(user, small_browser, ticket):
  path = f"/api/trips/{ROUTE}/evidence.zip"
  assert user.post("/api/tickets", json={"ticket": ticket, "path": path}).status_code == 400
  assert user.post("/api/tickets", data=json.dumps({"ticket": TICKET, "path": path})).status_code == 400  # what another website could send
  assert not auth._tickets


def test_number_of_tickets(user, small_browser):
  for i in range(auth.MAX_TICKETS + 5):
    user.post("/api/tickets", json={"ticket": f"{i:032x}", "path": f"/api/jobs/{i}/file"})
  assert [int(ticket, 16) for ticket in auth._tickets] == list(range(5, auth.MAX_TICKETS + 5))


def test_every_download_of_the_app_takes_a_ticket():
  static = Path(fleet_manager.__file__).parent / "static"
  scripts = "".join(script.read_text(encoding="utf-8") for script in static.glob("*.js"))
  paths = re.findall(r'startDownload\(["`](/api/[^"`?]+)', scripts)
  assert len(paths) == scripts.count("startDownload(") - 1  # the function itself
  names = {name for path in paths for name in ([path] if "${name}" not in path else [path.replace("${name}", name) for name in ("signals", "load")])}
  urls = fleet_manager.app.url_map.bind("")
  assert {urls.match(re.sub(r"\$\{[^}]+\}", "x", name))[0] for name in names} == fleet_manager.DOWNLOADS


def test_pages(user):
  for path in ("/", "/settings", "/updates", "/about", "/error_logs"):
    assert user.get(path).status_code == 200, path
  assert user.get("/footage/some-route").location == "/"


@pytest.mark.parametrize("state, play, compatible", [(OFF, 200, 200), (PARK, 200, 200), (DRIVE, 423, 423)])
def test_what_is_allowed(user, vehicle, video_route, state, play, compatible):
  vehicle(state)
  assert user.get("/api/trips").status_code == 200
  assert user.get(f"/video/{video_route}--0/qcamera.mp4").status_code == play
  assert user.get(f"/video/{video_route}--0/qcamera.mp4?compatible=1").status_code == compatible
  assert user.get(f"/video/{video_route}--0/preview.jpg").status_code == play
  assert user.get(f"/api/trips/{video_route}/track").status_code == play
  assert user.get(f"/api/trips/{video_route}/clip/fcamera?start=1&end=8").status_code == play
  assert user.get(f"/api/trips/{video_route}/full/fcamera").status_code == play
  assert user.post(f"/api/trips/{video_route}/merge", json={"start": 1, "end": 8}).status_code == 200


def test_video_can_be_seeked(user, vehicle, video_route):
  # iPhones don't play a video without this
  response = user.get(f"/video/{video_route}--0/fcamera.mp4", headers={"Range": "bytes=0-1"})
  assert response.status_code == 206 and len(response.data) == 2


def test_track(user, vehicle, add_segment):
  add_segment(0)
  assert user.get(f"/api/trips/{ROUTE}/track").get_json() == {"points": [], "complete": False}
  index_all()
  track = user.get(f"/api/trips/{ROUTE}/track").get_json()
  assert track["complete"] and track["points"][0] == [0, *TAIPEI]


def test_download_names(user, vehicle, video_route):
  for path in ("clip/fcamera?start=1&end=8", "full/fcamera"):
    header = user.get(f"/api/trips/{video_route}/{path}").headers["Content-Disposition"]
    assert "filename*=UTF-8''" in header and "%E5%89%8D%E9%8F%A1%E9%A0%AD.mp4" in header


def test_share(user, vehicle, video_route, monkeypatch):
  def share(**changes):
    return user.post(f"/api/trips/{video_route}/share", json={"camera": "fcamera", "start": 1, "end": 8, **changes})

  vehicle(DRIVE)
  job = share().get_json()["job"]
  assert [job["id"] for job in user.get("/api/state").get_json()["jobs"]] == [job["id"]]
  assert job["status"] == "queued" and "中正區" not in job["name"]
  for changes, status in (({"end": 302}, 400), ({"start": 9}, 400), ({"camera": "dcamera"}, 404), ({"camera": None}, 404), ({"camera": ["fcamera"]}, 404)):
    assert share(**changes).status_code == status, changes
  assert user.post(f"/api/trips/{video_route}/share", data={"camera": "fcamera", "start": 1, "end": 8}).status_code == 400
  assert len(user.get("/api/state").get_json()["jobs"]) == 1

  path = f"/api/jobs/{job['id']}/file"
  vehicle(PARK)
  assert user.get(path).status_code == 404  # not made yet
  monkeypatch.setattr(fleet_manager.renders, "may_encode", lambda: True)
  assert fleet_manager.renders.run_next()
  response = user.get(path)
  assert response.status_code == 200 and response.mimetype == "video/mp4"
  assert "%E5%88%86%E4%BA%AB.mp4" in response.headers["Content-Disposition"]
  vehicle(DRIVE)
  assert user.get(path).status_code == 423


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
    f"/video/{ROUTE}--0/preview.jpg": 500,
    f"/video/{ROUTE}--9/preview.jpg": 404,
    "/video/..--0/preview.jpg": 404,
    "/api/trips/nope/track": 404,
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
  index_all()
  vehicle(DRIVE)
  for saved in (True, False):
    assert user.post(f"/api/trips/{ROUTE}/save", json={"start": 5, "end": 20, "saved": saved}).status_code == 200
    assert user.get("/api/trips").get_json()["trips"][0]["segments"][0]["saved"] == saved


def test_delete(user, vehicle, video_route, add_segment):
  other = "00000129--aaaaaaaaaa"
  add_segment(0, route=other)
  add_segment(3)
  index_all()
  for name in ("qcamera.mp4", "preview.jpg"):
    assert user.get(f"/video/{video_route}--0/{name}").status_code == 200
  assert user.post(f"/api/trips/{video_route}/merge", json={"start": 1, "end": 8}).status_code == 200

  def delete(*route_ids):
    return user.post("/api/trips/delete", json={"trips": route_ids}).status_code

  vehicle(DRIVE)
  assert delete(video_route) == 423
  vehicle(PARK)
  Params().put("CurrentRoute", video_route)
  Params().put_bool("IsOnroad", True)
  assert delete(other, video_route) == 409
  Params().put_bool("IsOnroad", False)
  assert delete(None) == delete(video_route, None) == 400
  assert delete("", "..", "nope") == 200
  assert len(user.get("/api/trips").get_json()["trips"]) == 2

  # moving them happens at once, and the deleter does the rest
  assert delete(video_route) == 200
  trip, = user.get("/api/trips").get_json()["trips"]
  assert trip["id"] == other
  assert user.get("/api/state").get_json()["jobs"] == []
  assert not any(video_route in path for path, _ in fleet.list_cache())
  assert len(os.listdir(get_trash_root())) == 4
  empty_trash()
  assert os.listdir(get_trash_root()) == []
  assert user.post("/api/trips/delete", json={"trips": "all"}).status_code == 400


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
      index_all()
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


def test_report(user, vehicle, add_segment):
  path = f"/api/trips/{ROUTE}/report"
  write_log(add_segment(0) / "rlog.zst", seconds=1)
  add_segment(1)
  index_all()
  for state, status in ((OFF, 200), (PARK, 200), (DRIVE, 423)):
    vehicle(state)
    for name in (path, f"{path}.zip"):
      assert user.get(f"{name}?t=30&before=60").status_code == status
  vehicle(PARK)
  assert user.get(f"{path}?t=30&before=60").json["bytes"]["log"] > 0
  response = user.get(f"{path}.zip?t=30&before=60&video=1&note=%E7%85%9E%E8%BB%8A")
  assert "2026-06-21_0800_%E5%9B%9E%E5%A0%B1.zip" in response.headers["Content-Disposition"]
  with zipfile.ZipFile(io.BytesIO(response.data)) as pack:
    info = json.loads(pack.read("info.json"))
  assert info["note"] == "煞車" and not info["video"]  # the one in the test can't be read
  for values in ("t=30", "t=x&before=60", "t=nan&before=60", "t=-1&before=60", "t=30&before=100000"):
    assert user.get(f"{path}?{values}").status_code == 400, values
  assert user.get(f"{path}?t=500&before=60").status_code == 404
  assert user.get("/report").status_code == 200


def test_driving_stops_everything(vehicle, monkeypatch):
  stopped, checked = [], []
  monkeypatch.setattr(fleet, "stop_ffmpeg", lambda: stopped.append(state))
  monkeypatch.setattr(fleet_manager.installer, "check", checked.append)

  def sleep(_):
    raise InterruptedError  # one round is enough
  monkeypatch.setattr(time, "sleep", sleep)
  for state in (OFF, PARK, DRIVE):
    vehicle(state)
    with pytest.raises(InterruptedError):
      fleet_manager.monitor()
  assert stopped == [DRIVE]
  assert checked == [OFF, PARK, DRIVE]


def test_the_watcher_survives_errors(vehicle, monkeypatch):
  vehicle(DRIVE)
  rounds = []

  def fail(state):
    raise RuntimeError(state)

  def sleep(_):
    rounds.append(1)
    if len(rounds) == 3:
      raise InterruptedError
  monkeypatch.setattr(fleet_manager.installer, "check", fail)
  monkeypatch.setattr(time, "sleep", sleep)
  with pytest.raises(InterruptedError):
    fleet_manager.monitor()
  assert len(rounds) == 3
