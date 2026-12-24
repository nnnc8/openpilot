#!/usr/bin/env python3
import json
import math
import os
import signal
import threading
import time
import traceback
from urllib.parse import quote

from flask import Flask, Request, Response, jsonify, redirect, render_template, request, send_file, url_for
from werkzeug.serving import make_server

from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.car.key_probe import result_path
from openpilot.system.fleetmanager import auth, doors, library, mdns, media, models, remote_access, reports, settings_backup, settings_page, signals, storage, updates
from openpilot.system.fleetmanager import helpers as fleet
from openpilot.system.fleetmanager.vehicle import DRIVE, OFF, PARK, get_vehicle_state

PORT = 8082
FILES_PORT = 8083  # the same website, see startDownload in common.js
OPEN_ENDPOINTS = {"login", "api_login", "app_page", "download_page", "manifest", "ping", "static"}
DOWNLOADS = {"api_clip", "api_full", "api_job_file", "api_evidence", "api_signals", "api_load", "api_report", "api_settings_backup",
             "api_key_test_result"}
COOKIE = "fleetmanager"
COOKIE_MAX_AGE = 365 * 24 * 3600
NEVER = "Tue, 01 Jan 2036 00:00:00 GMT"

app = Flask(__name__)
app.json.ensure_ascii = False  # type: ignore[attr-defined]


def vehicle_state() -> str:
  return get_vehicle_state(Params())


renders = media.RenderQueue(lambda: vehicle_state() != DRIVE)
installer = models.Installer()


class ApiError(Exception):
  def __init__(self, message: str, status: int):
    self.message = message
    self.status = status


def require(*states: str) -> None:
  if vehicle_state() not in states:
    raise ApiError("打到 P 檔就能使用", 423)


def get_trip(route_id: str):
  try:
    return library.get_trip(route_id)
  except FileNotFoundError:
    raise ApiError("找不到這趟行程，可能已經自動刪除", 404) from None


def parse_range(values) -> tuple[float, float]:
  try:
    start, end = float(values["start"]), float(values["end"])
  except (KeyError, TypeError, ValueError):
    raise ApiError("片段的時間不正確", 400) from None
  if not (math.isfinite(start) and math.isfinite(end) and 0 <= start < end):
    raise ApiError("片段的時間不正確", 400)
  return start, end


def parse_clip(values) -> tuple[float, float]:
  start, end = parse_range(values)
  if end - start > media.MAX_CLIP_SEC:
    raise ApiError("片段最長 10 分鐘", 400)
  return start, end


def stream_download(chunks, mimetype: str, name: str) -> Response:
  # headers can only be ASCII
  return Response(chunks, mimetype=mimetype, headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})


def json_body() -> dict:
  # a form on another website can't send this content type
  body = request.get_json(silent=True)
  if not isinstance(body, dict):
    raise ApiError("invalid request", 400)
  return body


def show_error(message: str, status: int):
  if "ticket" in request.args:  # opened by a person, not by a script
    return render_template("error.html", error=message), status
  return jsonify({"error": message}), status


def is_logged_in() -> bool:
  return auth.check_token(request.cookies.get(COOKIE, ""))


def get_download(download: Request) -> tuple:
  """What a ticket is for: the file, and which part of it."""
  return download.path, tuple(item for item in download.args.items(multi=True) if item[0] != "ticket")


def log_in(response: Response) -> Response:
  # expires would be a year after the time of the device, which can be wrong, see auth.py
  response.set_cookie(COOKIE, auth.get_token(), max_age=COOKIE_MAX_AGE, expires=NEVER, httponly=True, samesite="Lax")
  return response


@app.before_request
def require_login():
  if request.endpoint in OPEN_ENDPOINTS or is_logged_in():
    return None
  if request.endpoint in DOWNLOADS and "ticket" in request.args:
    if auth.check_ticket(request.args["ticket"], get_download(request)):
      return None
    return show_error("這個下載連結失效了。請按「完成」回到 DSF，再按一次下載。", 403)
  if request.path.startswith(("/api/", "/video/")):
    return jsonify({"error": "請重新登入"}), 401
  return redirect("/login")


@app.route("/login", methods=["GET", "POST"])
def login():
  key = request.form.get("key") if request.method == "POST" else request.args.get("key")
  if key is not None:
    if auth.check_password(key):
      return log_in(redirect("/"))
    error = "試太多次了，請一分鐘後再試" if auth.is_blocked() else "密碼不對"
    return render_template("login.html", error=error), 403
  return redirect("/") if is_logged_in() else render_template("login.html", error=None)


@app.context_processor
def layout_values() -> dict:
  if not is_logged_in():
    return {}
  pages = [("/", "紀錄"), ("/report", "回報"), ("/settings", "設定"), ("/updates", "更新")]
  if doors.is_enabled(Params()):
    pages.insert(2, ("/doors", "車門"))
  # the address of the device that this browser can reach
  connection = request.environ.get("werkzeug.socket")
  host = connection.getsockname()[0] if connection else "127.0.0.1"
  return {"pages": pages, "login_key": auth.get_token(), "files_url": f"http://{host}:{FILES_PORT}"}


@app.route("/ping")
def ping():
  """For a page from another address, to find out whether the device is here."""
  return Response("DSF", mimetype="text/plain", headers={"Access-Control-Allow-Origin": "*", "Cache-Control": "no-store"})


@app.route("/app")
def app_page():
  """The icon on the home screen opens this. The phone keeps a copy, so that there is something to show when it can't reach the device.
  That's also why nothing in it can depend on the login."""
  response = app.make_response(render_template("app.html", port=PORT, name=mdns.NAME))
  response.headers["Cache-Control"] = f"max-age={COOKIE_MAX_AGE}"
  return response


@app.route("/app.webmanifest")
def manifest():
  key = request.args.get("key", "")
  response = jsonify({
    "name": "DSF", "short_name": "DSF", "display": "standalone", "scope": "/", "background_color": "#ffffff",
    "start_url": url_for("app_page", key=key) if auth.check_token(key) else "/",
    "icons": [{"src": url_for("static", filename="icon.png"), "sizes": "180x180", "type": "image/png"}],
  })
  response.mimetype = "application/manifest+json"
  return response


@app.route("/api/login", methods=["POST"])
def api_login():
  """An app on the home screen doesn't share the login of the browser, but its address has a key. A wrong one doesn't count
  as a failure, because an icon from before a new password would try again and again."""
  if not auth.check_token(str(json_body().get("key"))):
    raise ApiError("密碼已經改過", 403)
  return log_in(jsonify({"ok": True}))


@app.route("/api/tickets", methods=["POST"])
def api_add_ticket():
  body = json_body()
  try:
    auth.add_ticket(str(body.get("ticket")), get_download(Request.from_values(str(body.get("path")))))
  except ValueError:
    raise ApiError("invalid request", 400) from None
  return jsonify({"ok": True})


@app.route("/download")
def download_page():
  """For the browser that opens on top of the app. Everything it needs is behind the # of the address, which isn't sent to the device."""
  return render_template("download.html")


@app.errorhandler(ApiError)
def api_error(error):
  return show_error(error.message, error.status)


@app.errorhandler(500)
def internal_error(_):
  tberror = traceback.format_exc()
  cloudlog.error(f"fleetmanager: {tberror}")
  if request.path.startswith(("/api/", "/video/")):
    return show_error("裝置處理失敗，請再試一次", 500)
  return render_template("error.html", error=tberror), 500


@app.route("/")
def home_page():
  return render_template("index.html")


@app.route("/footage")
@app.route("/footage/")
@app.route("/footage/<path:_>")
def old_footage_page(_=None):
  return redirect("/")


@app.route("/api/state")
def api_state():
  return jsonify({"state": vehicle_state(), "jobs": renders.list()})


@app.route("/api/trips")
def api_trips():
  segments = fleet.get_segments()
  return jsonify({"trips": [library.compress(trip) for trip in library.get_trips(segments)], "storage": storage.get_storage(segments)})


@app.route("/api/trips/delete", methods=["POST"])
def api_delete():
  route_ids = json_body().get("trips")
  if not isinstance(route_ids, list) or not all(isinstance(route_id, str) for route_id in route_ids):
    raise ApiError("invalid request", 400)
  require(OFF, PARK)
  recording_id = fleet.get_recording_id()
  if recording_id is not None and recording_id.rpartition("--")[0] in route_ids:
    raise ApiError("正在錄影的行程不能刪除", 409)
  for route_id in route_ids:
    fleet.delete_route(route_id)
    renders.forget(route_id)
  return jsonify({"ok": True})


@app.route("/api/trips/<route_id>/name")
def api_name(route_id):
  start, end = parse_range(request.args)
  return jsonify({"name": library.file_stem(get_trip(route_id), start, end)})


@app.route("/api/trips/<route_id>/track")
def api_track(route_id):
  require(OFF, PARK)
  return jsonify(library.get_track(get_trip(route_id)))


@app.route("/api/trips/<route_id>/save", methods=["POST"])
def api_save(route_id):
  body = json_body()
  start, end = parse_clip(body)
  try:
    library.set_saved(get_trip(route_id), start, end, bool(body.get("saved")))
  except FileNotFoundError:
    raise ApiError("這段影片已經不在裝置上", 404) from None
  return jsonify({"ok": True})


@app.route("/api/mark", methods=["POST"])
def api_mark():
  json_body()
  try:
    if vehicle_state() == OFF:
      raise FileNotFoundError("not recording")
    library.mark_now()
  except FileNotFoundError:
    raise ApiError("現在沒有在錄影", 409) from None
  return jsonify({"ok": True})


@app.route("/video/<segment_id>/<camera>.mp4")
def video(segment_id, camera):
  require(OFF, PARK)
  compatible = request.args.get("compatible") == "1"
  version = request.args.get("r", "")
  if version and not (version.isascii() and version.isdigit() and len(version) < 20):
    raise ApiError("invalid request", 400)
  try:
    path = media.get_compatible(segment_id, camera) if compatible else media.get_playable(segment_id, camera, version)
  except FileNotFoundError:
    raise ApiError("這顆鏡頭沒有錄影", 404) from None
  except RuntimeError:
    cloudlog.exception("fleetmanager: failed to prepare a video")
    raise ApiError("這段影片讀不出來", 500) from None
  return send_file(path, mimetype="video/mp4")


@app.route("/video/<segment_id>/preview.jpg")
def preview(segment_id):
  require(OFF, PARK)
  try:
    path = media.get_preview(segment_id)
  except FileNotFoundError:
    raise ApiError("找不到這段影片", 404) from None
  except RuntimeError:
    cloudlog.exception("fleetmanager: failed to make a preview")
    raise ApiError("這段影片讀不出來", 500) from None
  return send_file(path, mimetype="image/jpeg")


@app.route("/api/trips/<route_id>/clip/<camera>")
def api_clip(route_id, camera):
  require(OFF, PARK)
  start, end = parse_clip(request.args)
  try:
    path, name = media.get_clip(get_trip(route_id), camera, start, end)
  except (FileNotFoundError, KeyError):
    raise ApiError("這段時間裡，這顆鏡頭沒有完整的錄影", 404) from None
  except RuntimeError:
    cloudlog.exception("fleetmanager: failed to cut a clip")
    raise ApiError("這段影片讀不出來", 500) from None
  return send_file(path, mimetype="video/mp4", as_attachment=True, download_name=name)


@app.route("/api/trips/<route_id>/full/<camera>")
def api_full(route_id, camera):
  require(OFF, PARK)
  trip = get_trip(route_id)
  try:
    command = media.build_trip_command(trip, camera)
  except (FileNotFoundError, KeyError):
    raise ApiError("這趟行程裡，這顆鏡頭沒有完整的錄影", 404) from None
  return stream_download(fleet.stream_ffmpeg(command), "video/mp4", f"{library.file_stem(trip)}_{fleet.CAMERA_LABELS[camera]}.mp4")


@app.route("/api/trips/<route_id>/merge", methods=["POST"])
def api_merge(route_id):
  start, end = parse_range(json_body())
  if end - start > media.MAX_MERGE_SEC:
    raise ApiError("合成最長 60 分鐘，請改選其中一段", 400)
  try:
    job = renders.add_merge(get_trip(route_id), start, end)
  except FileNotFoundError:
    raise ApiError("這段時間沒有兩顆以上鏡頭的原始影片，無法合成", 404) from None
  return jsonify({"job": job})


@app.route("/api/trips/<route_id>/share", methods=["POST"])
def api_share(route_id):
  body = json_body()
  start, end = parse_range(body)
  if end - start > media.MAX_SHARE_SEC:
    raise ApiError("分享短片最長 5 分鐘", 400)
  try:
    job = renders.add_share(get_trip(route_id), str(body.get("camera")), start, end)
  except FileNotFoundError:
    raise ApiError("這段時間裡，這顆鏡頭沒有完整的錄影", 404) from None
  return jsonify({"job": job})


@app.route("/api/jobs/<job_id>/file")
def api_job_file(job_id):
  require(OFF, PARK)
  job = next((job for job in renders.list() if job["id"] == job_id and job["status"] == "done"), None)
  if job is None:
    raise ApiError("找不到這支影片，請重新製作", 404)
  return send_file(renders.output_path(job_id), mimetype="video/mp4", as_attachment=True, download_name=job["name"])


@app.route("/api/trips/<route_id>/evidence.zip")
def api_evidence(route_id):
  trip = get_trip(route_id)
  path = fleet.build_evidence_pack(route_id, trip)
  return send_file(path, mimetype="application/zip", as_attachment=True, download_name=f"{library.file_stem(trip)}_診斷封包.zip")


def send_logs(route_id: str, export: signals.Export, label: str) -> Response:
  require(OFF, PARK)
  start, end = parse_range(request.args)
  if end - start > signals.MAX_SEC:
    raise ApiError("一次最長 30 分鐘", 400)
  trip = get_trip(route_id)
  try:
    segments = [s for s in library.segments_between(trip, start, end) if os.path.exists(export.get_log_path(s["id"]))]
  except FileNotFoundError:
    raise ApiError("找不到這趟行程，可能已經自動刪除", 404) from None
  if not segments:
    raise ApiError("這段時間沒有紀錄", 404)
  # without the place, since these are for sharing
  return stream_download(signals.pack(segments, export, lambda: vehicle_state() != DRIVE), "application/zip",
                         f"{library.time_stem(trip, segments[0]['t'])}_{label}.zip")


@app.route("/api/trips/<route_id>/signals.zip")
def api_signals(route_id):
  return send_logs(route_id, signals.CAN, "車輛訊號")


@app.route("/api/trips/<route_id>/load.zip")
def api_load(route_id):
  return send_logs(route_id, signals.LOAD, "裝置負載")


def get_report(route_id: str) -> reports.Report:
  require(OFF, PARK)
  try:
    moment, before = float(request.args["t"]), int(request.args["before"])
  except (KeyError, ValueError):
    raise ApiError("時間不正確", 400) from None
  if not (math.isfinite(moment) and moment >= 0 and before in reports.BEFORE_SEC):
    raise ApiError("時間不正確", 400)
  report = reports.Report(get_trip(route_id), moment, before)
  if not report.logs:
    raise ApiError("這段時間的紀錄已經刪除", 404)
  return report


@app.route("/report")
def report_page():
  return render_template("report.html")


@app.route("/api/trips/<route_id>/report")
def api_report_size(route_id):
  return jsonify({"bytes": get_report(route_id).estimate_bytes()})


@app.route("/api/trips/<route_id>/report.zip")
def api_report(route_id):
  report = get_report(route_id)
  video = report.get_video() if request.args.get("video") == "1" else None
  chunks = report.pack(request.args.get("note", "")[:reports.MAX_NOTE], video, lambda: vehicle_state() != DRIVE)
  # without the place, since it's for sharing
  return stream_download(chunks, "application/zip", f"{library.time_stem(report.trip, report.moment)}_回報.zip")


def read_backup() -> tuple[dict, int]:
  if (request.content_length or 0) > settings_backup.MAX_BYTES:
    raise ApiError("這不是 DSF 的設定檔", 400)
  try:
    return settings_backup.parse(json_body().get("backup"))
  except settings_backup.InvalidBackup as e:
    raise ApiError(str(e), 400) from None


@app.route("/doors")
def doors_page():
  return render_template("doors.html")


@app.route("/api/doors")
def api_doors():
  params = Params()
  return jsonify({"state": vehicle_state(), "enabled": doors.is_enabled(params), **doors.read_state(params)})


@app.route("/api/doors", methods=["POST"])
def api_move_doors():
  action = json_body().get("action")
  if vehicle_state() != PARK:
    raise ApiError("車子要發動著，並打到 P 檔", 423)
  try:
    return jsonify({"message": doors.move(Params(), action)})
  except doors.DoorError as e:
    raise ApiError(str(e), 409) from None


@app.route("/api/key-test")
def api_key_test():
  return jsonify({"test": Params().get("KeyProbeState"), "result": result_path().is_file()})


@app.route("/api/key-test", methods=["POST"])
def api_start_key_test():
  json_body()
  if vehicle_state() != PARK:
    raise ApiError("車子要發動著，並打到 P 檔", 423)
  try:
    doors.start_key_test(Params())
  except doors.DoorError as e:
    raise ApiError(str(e), 409) from None
  return jsonify({"ok": True})


@app.route("/api/key-test/result")
def api_key_test_result():
  path = result_path()
  if not path.is_file():
    raise ApiError("還沒有測試結果", 404)
  return send_file(path, mimetype="application/json", as_attachment=True, download_name="鑰匙測試.json", max_age=0)


def apply_settings(settings: dict) -> Response:
  require(OFF, PARK)
  params = Params()
  if vehicle_state() == PARK and params.get_bool("IsEngaged"):
    raise ApiError("先解除 openpilot，再改設定", 423)
  changes = settings_backup.restore(params, settings)
  # Most settings are only read at the start. Restarting openpilot like the toggles on the device do makes sure that none of
  # them change something in the middle of a drive.
  restarting = bool(changes) and vehicle_state() == PARK
  if restarting:
    params.put_bool("OnroadCycleRequested", True)
  return jsonify({"changes": changes, "restarting": restarting})


@app.route("/settings")
def show_settings():
  return render_template("settings.html")


@app.route("/api/settings")
def api_settings():
  return jsonify({"groups": settings_page.get_groups(Params())})


@app.route("/api/settings", methods=["POST"])
def api_change_settings():
  settings = json_body().get("settings")
  if not isinstance(settings, dict) or not all(settings_backup.is_valid(key, value) for key, value in settings.items()):
    raise ApiError("這項設定不能在這裡修改", 400)
  return apply_settings(settings)


@app.route("/api/settings/backup.json")
def api_settings_backup():
  require(OFF, PARK)
  backup = settings_backup.export(Params())
  return stream_download(json.dumps(backup, indent=2, ensure_ascii=False), "application/json", f"DSF設定_{backup['created'][:10]}.json")


@app.route("/api/settings/preview", methods=["POST"])
def api_settings_preview():
  require(OFF, PARK)
  settings, unknown = read_backup()
  return jsonify({"changes": settings_backup.get_changes(Params(), settings), "unknown": unknown})


@app.route("/api/settings/restore", methods=["POST"])
def api_settings_restore():
  require(OFF, PARK)
  return apply_settings(read_backup()[0])


@app.route("/remote")
def remote_page():
  return render_template("remote.html")


@app.route("/api/remote")
def api_remote():
  state = vehicle_state()
  return jsonify({"state": state, **remote_access.get_status(Params(), state == OFF)})


@app.route("/api/remote", methods=["POST"])
def api_control_remote():
  action = json_body().get("action")
  if action not in ("on", "off", "logout"):
    raise ApiError("invalid request", 400)
  require(OFF, PARK)
  if action != "logout":
    remote_access.set_enabled(Params(), action == "on")
    return jsonify({"ok": True})
  try:
    remote_access.log_out(Params())
  except remote_access.RemoteAccessError as error:
    raise ApiError(str(error), 409) from None
  return jsonify({"ok": True})


@app.route("/updates")
def updates_page():
  return render_template("updates.html")


def require_off() -> None:
  if vehicle_state() != OFF:
    raise ApiError("車輛發動時不能安裝。請切到 ACC（未發動），或停車後在 C3 的「設定 > 軟體」按「進入待命」", 423)


@app.route("/api/updates")
def api_updates():
  params = Params()
  return jsonify({"state": vehicle_state(), "update": updates.get_update(params), "model": models.get_active_name(params),
                  "install": installer.get_status()})


@app.route("/api/updates", methods=["POST"])
def api_control_update():
  action = json_body().get("action")
  if action not in ("check", "download", "restart"):
    raise ApiError("invalid request", 400)
  require_off()
  params = Params()
  update = updates.get_update(params)
  if update["step"]:
    raise ApiError(f"更新程式{update['step']}，請稍候", 409)
  if action == "restart":
    if not update["new"]:
      raise ApiError("沒有已下載的更新，請先檢查更新", 409)
    if installer.get_status()["state"] == "running":
      raise ApiError("模型還在安裝中，請等它完成", 409)
    updates.restart(params)
  elif not updates.request(action):
    raise ApiError("更新程式還沒啟動，請過幾秒再試", 409)
  return jsonify({"ok": True})


@app.errorhandler(models.NoList)
def no_list_of_models(_):
  return jsonify({"error": "讀不到模型清單，請確認 C3 能上網後再試一次"}), 503


@app.errorhandler(models.Busy)
def installer_is_busy(_):
  return jsonify({"error": models.ERRORS["busy"]}), 409


@app.route("/api/models")
def api_models():
  require(OFF, PARK)
  return jsonify(models.get_models())


@app.route("/api/models", methods=["POST"])
def api_choose_model():
  """The id of the built-in model is null. That one doesn't need the list, so it's always possible to go back to it."""
  body = json_body()
  if "id" not in body:
    raise ApiError("invalid request", 400)
  require(OFF, PARK)
  model = None
  if body["id"] is not None:
    model = models.get_model(body["id"])
    if model is None:
      raise ApiError("清單裡沒有這個模型", 404)
  states = models.allowed_states(model)
  if PARK not in states:
    require_off()
  if Params().get_bool("IsEngaged"):
    raise ApiError("請先解除 openpilot，再換模型", 423)
  installer.start(model, states)
  return jsonify({"ok": True})


@app.route("/api/models/cancel", methods=["POST"])
def api_cancel_install():
  json_body()
  installer.stop("已取消，仍使用原本的模型。")
  return jsonify({"ok": True})


@app.route("/about")
def about():
  return render_template("about.html")


@app.route("/error_logs")
def error_logs():
  return render_template("error_logs.html", rows=fleet.list_file(fleet.ERROR_LOGS_PATH))


@app.route("/error_logs/<file_name>")
def open_error_log(file_name):
  try:
    with open(os.path.join(fleet.ERROR_LOGS_PATH, file_name), encoding="utf-8", errors="ignore") as handle:
      content = handle.read()
  except OSError:
    return render_template("error.html", error="找不到這份錯誤日誌"), 404
  return render_template("error_log.html", file_name=file_name, file_content=content)


def monitor() -> None:
  """Driving always wins from what is still running."""
  while True:
    try:
      state = vehicle_state()
      if state == DRIVE:
        fleet.stop_ffmpeg()
      installer.check(state)
    except Exception:  # this has to keep going, whatever happens
      cloudlog.exception("fleetmanager: failed to look after the car")
    time.sleep(0.5)


def stop(*_) -> None:
  installer.stop("行車紀錄網頁重新啟動了，請再安裝一次。")
  fleet.shut_down()
  os._exit(0)


def main():
  signal.signal(signal.SIGTERM, stop)
  try:
    fleet.clear_cache()
  except OSError:
    cloudlog.exception("fleetmanager: failed to clear the cache")
  threading.Thread(target=monitor, daemon=True).start()
  threading.Thread(target=renders.run, daemon=True).start()
  threading.Thread(target=mdns.run, daemon=True).start()
  threading.Thread(target=make_server("0.0.0.0", FILES_PORT, app, threaded=True).serve_forever, daemon=True).start()
  app.run(host="0.0.0.0", port=PORT)


if __name__ == "__main__":
  main()
