#!/usr/bin/env python3
import math
import os
import signal
import threading
import time
import traceback
from urllib.parse import quote

from flask import Flask, Response, jsonify, redirect, render_template, request, send_file

from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.system.fleetmanager import auth, doors, library, media, settings_backup, signals, storage
from openpilot.system.fleetmanager import helpers as fleet
from openpilot.system.fleetmanager.vehicle import DRIVE, OFF, PARK, get_vehicle_state

PORT = 8082
COOKIE = "fleetmanager"
COOKIE_MAX_AGE = 365 * 24 * 3600
NEVER = "Tue, 01 Jan 2036 00:00:00 GMT"

app = Flask(__name__)
app.json.ensure_ascii = False  # type: ignore[attr-defined]


def vehicle_state() -> str:
  return get_vehicle_state(Params())


merges = media.MergeQueue(lambda: vehicle_state() != DRIVE)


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


def is_logged_in() -> bool:
  return auth.check_token(request.cookies.get(COOKIE, ""))


@app.before_request
def require_login():
  if request.endpoint in ("login", "static") or is_logged_in():
    return None
  if request.path.startswith(("/api/", "/video/")):
    return jsonify({"error": "請重新登入"}), 401
  return redirect("/login")


@app.route("/login", methods=["GET", "POST"])
def login():
  key = request.form.get("key") if request.method == "POST" else request.args.get("key")
  if key is not None:
    if auth.check_password(key):
      response = redirect("/")
      # expires would be a year after the time of the device, which can be wrong, see auth.py
      response.set_cookie(COOKIE, auth.get_token(), max_age=COOKIE_MAX_AGE, expires=NEVER, httponly=True, samesite="Lax")
      return response
    error = "試太多次了，請一分鐘後再試" if auth.is_blocked() else "密碼不對"
    return render_template("login.html", error=error), 403
  return redirect("/") if is_logged_in() else render_template("login.html", error=None)


@app.errorhandler(ApiError)
def api_error(error):
  return jsonify({"error": error.message}), error.status


@app.errorhandler(500)
def internal_error(_):
  tberror = traceback.format_exc()
  cloudlog.error(f"fleetmanager: {tberror}")
  if request.path.startswith(("/api/", "/video/")):
    return jsonify({"error": "裝置處理失敗，請再試一次"}), 500
  return render_template("error.html", error=tberror), 500


@app.route("/")
def home_page():
  return render_template("index.html", doors=doors.is_enabled(Params()))


@app.route("/footage")
@app.route("/footage/")
@app.route("/footage/<path:_>")
def old_footage_page(_=None):
  return redirect("/")


@app.route("/api/state")
def api_state():
  return jsonify({"state": vehicle_state(), "jobs": merges.list()})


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
    merges.forget(route_id)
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
    job = merges.add(get_trip(route_id), start, end)
  except FileNotFoundError:
    raise ApiError("這段時間沒有兩顆以上鏡頭的原始影片，無法合成", 404) from None
  return jsonify({"job": job})


@app.route("/api/jobs/<job_id>/file")
def api_job_file(job_id):
  require(OFF, PARK)
  job = next((job for job in merges.list() if job["id"] == job_id and job["status"] == "done"), None)
  if job is None:
    raise ApiError("找不到這支影片，請重新合成", 404)
  return send_file(merges.output_path(job_id), mimetype="video/mp4", as_attachment=True, download_name=job["name"])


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


@app.route("/settings")
def settings_page():
  return render_template("settings.html", count=len(settings_backup.TOGGLES) + len(settings_backup.CHOICES))


@app.route("/api/settings")
def api_settings():
  require(OFF, PARK)
  return jsonify(settings_backup.export(Params()))


@app.route("/api/settings/preview", methods=["POST"])
def api_settings_preview():
  require(OFF, PARK)
  settings, unknown = read_backup()
  return jsonify({"changes": settings_backup.get_changes(Params(), settings), "unknown": unknown})


@app.route("/api/settings/restore", methods=["POST"])
def api_settings_restore():
  require(OFF, PARK)
  settings, _ = read_backup()
  params = Params()
  changes = settings_backup.restore(params, settings)
  # most settings are only read at the start, so restart openpilot like the toggles on the device do
  restarting = bool(changes) and vehicle_state() == PARK
  if restarting:
    params.put_bool("OnroadCycleRequested", True)
  return jsonify({"changes": changes, "restarting": restarting})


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
    if vehicle_state() == DRIVE:
      fleet.stop_ffmpeg()
    time.sleep(0.5)


def stop(*_) -> None:
  fleet.shut_down()
  os._exit(0)


def main():
  signal.signal(signal.SIGTERM, stop)
  try:
    fleet.clear_cache()
  except OSError:
    cloudlog.exception("fleetmanager: failed to clear the cache")
  threading.Thread(target=monitor, daemon=True).start()
  threading.Thread(target=merges.run, daemon=True).start()
  app.run(host="0.0.0.0", port=PORT)


if __name__ == "__main__":
  main()
