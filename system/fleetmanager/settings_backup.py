"""
Copies the settings a user chooses on the device to a file and back.

Only what is listed here is ever written to a file or accepted from one. Keys, passwords, ids, positions, and what
openpilot learned about the car must never be added. The web page itself and the language aren't in it either: restoring
those would turn off the page that is being used, or need a restart of the UI.
"""
import datetime as dt

from openpilot.common.params import Params

FORMAT = "friday-settings"
VERSION = 1
MAX_BYTES = 64 * 1024

# param -> the name on the device
TOGGLES = {
  "dp_atl": "橫向控制常開",
  "NNFF": "NNFF 轉向控制器",
  "NudgelessLaneChange": "打燈自動變換車道",
  "road_edge_detection": "路緣偵測",
  "BlinkerPauseSteering": "打燈轉彎暫停轉向",
  "LkasButtonPause": "車道維持鍵暫停轉向",
  "EarlySteerCut": "急彎防轉向中斷",
  "SpeedAwareSteering": "加減速時轉向修正",
  "DrivingModelFirst": "駕駛模型優先",
  "toyota_stock_long": "使用原廠跟車",
  "Dynamic_Follow": "動態跟車距離",
  "HighSpeedGap": "高速拉大車距",
  "EarlyLeadBraking": "跟隨前車提早煞車",
  "CoastMode": "滑行模式",
  "SmoothStops": "平順停車",
  "SmartCruiseControlVision": "彎道自動減速",
  "AleSato_AutomaticBrakeHold": "煞停維持",
  "BrakeHoldGuarded": "煞停維持：減少誤觸發",
  "BrakeHoldOnPress": "煞停維持：踩深才啟動",
  "ReverseAccChange": "定速 +/- 大級距",
  "ClusterSteeringStatus": "儀表板顯示轉向狀態",
  "AssistLossWarning": "輔助中斷警告",
  "LeadDepartureAlert": "前車起步提醒",
  "GreenLightAlert": "綠燈提醒",
  "DashChime": "儀表板提示音",
  "DistanceButtonBookmark": "車距鍵標記此刻",
  "TireAlignmentCheck": "輪胎與定位檢查",
  "AutoLockDoors": "離車自動上鎖",
  "QuietDrive": "安靜模式",
  "MeterBrightness": "螢幕亮度跟隨儀表板",
  "OnroadScreenOff": "行車時關閉螢幕",
  "OpenpilotEnabledToggle": "啟用 openpilot",
  "ExperimentalMode": "實驗模式",
  "DisengageOnAccelerator": "踩油門時解除控制",
  "IsLdwEnabled": "車道偏離警告",
  "AlwaysOnDM": "駕駛監控常開",
  "RecordFront": "錄下並上傳車內影像",
  "RecordAudio": "錄下並上傳車內聲音",
  "IsMetric": "使用公制單位",
}
# the value is the index in the list
CHOICES = {
  "LongitudinalPersonality": ("駕駛風格", ("積極", "標準", "輕鬆")),
  "AccelPersonality": ("加速風格", ("運動", "普通", "節能", "原廠")),
  "CameraRightOfCenter": ("鏡頭偏右修正", ("不修正", "5公分", "10公分", "15公分", "20公分", "25公分")),
}


class InvalidBackup(Exception):
  pass


def label(key: str) -> str:
  return TOGGLES[key] if key in TOGGLES else CHOICES[key][0]


def describe(key: str, value) -> str:
  if value is None:
    return "未設定"
  return ("開" if value else "關") if key in TOGGLES else CHOICES[key][1][value]


def is_valid(key: str, value) -> bool:
  if key in TOGGLES:
    return isinstance(value, bool)
  if key not in CHOICES:
    return False
  # a bool is an int in Python
  return isinstance(value, int) and not isinstance(value, bool) and 0 <= value < len(CHOICES[key][1])


def read_settings(params: Params) -> dict:
  settings: dict = {key: params.get_bool(key) for key in TOGGLES}
  for key in CHOICES:
    value = params.get(key, return_default=True)
    if is_valid(key, value):
      settings[key] = value
  return settings


def export(params: Params) -> dict:
  return {
    "format": FORMAT,
    "version": VERSION,
    "created": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
    "settings": read_settings(params),
  }


def parse(backup) -> tuple[dict, int]:
  """The settings to restore, and how many this version doesn't know. One wrong value rejects the whole file."""
  if not isinstance(backup, dict) or backup.get("format") != FORMAT or not isinstance(backup.get("settings"), dict):
    raise InvalidBackup("這不是 DSF 的設定檔")
  if backup.get("version") != VERSION:
    raise InvalidBackup("這個設定檔的版本不支援")

  settings = {key: value for key, value in backup["settings"].items() if key in TOGGLES or key in CHOICES}
  for key, value in settings.items():
    if not is_valid(key, value):
      raise InvalidBackup(f"「{label(key)}」的內容不正確，沒有還原任何設定")
  return settings, len(backup["settings"]) - len(settings)


def get_changes(params: Params, settings: dict) -> list[dict]:
  current = read_settings(params)
  return [{"key": key, "name": label(key), "from": describe(key, current.get(key)), "to": describe(key, settings[key])}
          for key in (*TOGGLES, *CHOICES) if key in settings and settings[key] != current.get(key)]


def write_changes(params: Params, settings: dict) -> list[dict]:
  changes = get_changes(params, settings)
  for change in changes:
    key = change["key"]
    if key == "NNFF":
      # what was learned with one controller doesn't fit the other one, the toggle on the device does the same
      params.remove("LiveTorqueParameters")
      params.remove("LiveDelay")
    params.put(key, settings[key])
  return changes


def restore(params: Params, settings: dict) -> list[dict]:
  # the device can lose power at any moment, so keep the whole file until everything is written
  params.put("SettingsRestore", {"format": FORMAT, "version": VERSION, "settings": settings})
  changes = write_changes(params, settings)
  params.remove("SettingsRestore")
  return changes


def finish_restore(params: Params) -> None:
  """Finishes a restore that lost power halfway. Called by the manager, before anything reads the settings."""
  backup = params.get("SettingsRestore")
  if backup is None:
    return
  try:
    write_changes(params, parse(backup)[0])
  except InvalidBackup:
    pass  # from another version
  params.remove("SettingsRestore")
