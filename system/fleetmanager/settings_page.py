"""What the page says about the settings that can be changed there. The settings themselves are listed in settings_backup.py.

The texts and the groups are the same as on the device, see friday_panel.cc and the TogglesPanel in settings.cc.
"""
from __future__ import annotations

from typing import Any

from openpilot.common.params import Params
from openpilot.system.fleetmanager.settings_backup import CHOICES, TOGGLES, label, read_settings

GROUPS = {
  "轉向": {
    "dp_atl": "定速待命時就持續輔助方向盤，踩煞車也不會中斷。車子停住或倒車時會暫停。",
    "NNFF": "改用 Twilsonco 的神經網路控制方向盤，取代新的轉向控制器。切換時會清除已學習的轉向參數，車輛通電時系統會重新啟動。",
    "NudgelessLaneChange": ("開啟：打方向燈約半秒後自動變換車道。關閉：還要輕推方向盤才會變換。\n"
                            + "時速 32 公里以上可用；開啟「橫向控制常開」時，要 64 公里以上。變換前請自行確認車道安全。"),
    "road_edge_detection": "鏡頭看到該側是道路邊緣時，暫停變換車道。畫面會顯示盲點警示。",
    "BlinkerPauseSteering": ("時速 40 公里以下打方向燈時，系統會放開方向盤讓你轉彎（未開「橫向控制常開」時為 28 公里以下）。"
                             + "正在彎道中時，要等你握住方向盤才會放開。方向燈關閉 1 秒後恢復。"),
    "LkasButtonPause": "按方向盤上的車道維持鍵，系統會放開方向盤，再按一次恢復。不影響車速控制。每次重新發動後，轉向都會恢復開啟。",
    "EarlySteerCut": "方向盤快速轉動太久時，原廠轉向系統可能會暫時罷工。開啟後，系統會在較低的轉動速度就瞬間放手一下，避免發生。",
    "SpeedAwareSteering": "在彎道中加速時，方向盤比較不會轉不夠；煞車時比較不會轉過頭。低速時最明顯，車速穩定時沒有差別。煞車過彎會比關閉時少轉一點，請握好方向盤。",
    "DrivingModelFirst": "C3 的圖形晶片一次只能算一個模型。開啟後會先算駕駛模型，再看駕駛人，方向盤可能會早千分之幾秒反應。監看駕駛人的結果約晚 0.03 秒。",
    "CameraRightOfCenter": ("系統會讓鏡頭走在車道中央。這台裝置裝在車子正中央的右邊時，車身就會偏左。請量出鏡頭偏右幾公分，選最接近的數字，"
                            + "車子會往右修正那麼多。把裝置移到正中央後，請改回「不修正」。重新發動後生效。"),
  },
  "跟車與煞車": {
    "toyota_stock_long": "加速和煞車交給 Toyota 原廠系統，openpilot 只控制方向盤。實驗模式、駕駛風格和加速風格都會失去作用。",
    "Dynamic_Follow": "車速越快，與前車保持的秒數越長：\n積極：0.95 到 1.1 秒\n標準：1.2 到 1.35 秒\n輕鬆：1.55 到 1.9 秒",
    "HighSpeedGap": "「積極」在時速 50 公里以上會拉大車距，時速 100 公里時約 42 公尺，原本約 35 公尺。要同時打開「動態跟車距離」並使用「積極」才有作用。",
    "EarlyLeadBraking": "時速 36 公里以上，雷達一看到前車減速就先輕煞，不等距離縮短。",
    "CoastMode": "時速 54 公里以上，只需小幅減速時不踩煞車。前方淨空時，下坡也會順勢滑行，最多比設定車速快約 5 公里。前方有車接近時立刻停止滑行。",
    "SmoothStops": "停住前的最後一刻逐漸放鬆煞車，減少點頭。系統規劃的煞車力道不會減弱。",
    "SmartCruiseControlVision": "依鏡頭看到的前方彎道，提前降低車速。",
    "AleSato_AutomaticBrakeHold": "停住約 1 秒後自動維持煞車，可以放開踏板，踩油門就會起步。系統控制車速時，或在較陡的下坡，不會啟動。",
    "BrakeHoldGuarded": "打過 R 或 P 檔後，車速要超過 15 km/h 才會恢復，而且踩著煞車時才會自動啟動。想取消時，腳先放開 0.3 秒以上，再踩一次煞車。",
    "BrakeHoldOnPress": "停住後要再把煞車踩深一點，才會維持煞車。想取消時，腳先放開 0.3 秒以上，再踩一次煞車。沒聽到提示音就代表沒有維持，放開踏板車子會滑動。",
    "ReverseAccChange": "開啟：+/- 鍵改用較大的級距調整定速。\n關閉：短按 1、長按 5。",
  },
  "提示與其他": {
    "ClusterSteeringStatus": "系統控制方向盤滿 1 秒後，儀表板的車道圖示會變成綠色，一停止就變回白色。這台裝置當機時，可能要幾秒後才會變白。圖示是綠色時，也請握好方向盤。",
    "AssistLossWarning": "沒有開啟定速時，轉向因為車子或這台裝置故障而停止，或煞停維持自己放開，也會發出警示音。這台裝置過熱，轉向和煞停維持可能停止時，或有程式停止，轉向可能變差時，會先響幾聲提醒。之後真的停止時不一定會再響。和轉向有關時，儀表板也可能提示握住方向盤。",
    "LeadDepartureAlert": "停車等待時，前車開走會發出提示音。只提醒，不會讓車子起步。請自行確認號誌和路況。",
    "GreenLightAlert": "停在第一台時，駕駛模型判斷可以前進就發出提示音。它不能直接辨識燈號，可能誤報或沒響。只提醒，不會讓車子起步。請自行確認號誌和路況。",
    "DashChime": "短提示音改由車子的儀表板發出。連續或緊急的警示，以及啟用和解除的聲音，仍由這台裝置播放。",
    "DistanceButtonBookmark": "沒有開啟定速時，按方向盤上的車距鍵，會保留這一刻的行車紀錄，並發出提示音。使用這項功能時，要先開啟定速，才能用這個鍵切換駕駛風格和實驗模式。",
    "TireAlignmentCheck": ("每趟記錄直走時的方向盤角度，以及輪速和 GPS 車速的差。累積幾趟後，如果和平常差很多，會在 P 檔提醒你檢查，例如撞到坑洞或路緣之後。"
                           + "剛換輪胎、做四輪定位或重新安裝這台裝置後也會提醒，這是正常的。這不是胎壓偵測，胎壓不足請看車子原本的警示燈。"),
    "AutoLockDoors": "P 檔、車子發動著時，你下車關好門，車子因為鑰匙不在而發出提示音，就會自動上鎖。這台裝置沒聽到就不會上鎖，離開前請自行確認。車上還有其他人時也會上鎖。請不要把小孩單獨留在車上。",
    "QuietDrive": "關閉啟用和解除時的提示音，其他警示音照常發出。",
    "MeterBrightness": "開大燈使儀表板變暗時，這個螢幕也會立刻變暗，並跟隨儀表板的亮度調整。",
    "OnroadScreenOff": "行駛中關閉螢幕，觸碰螢幕或出現警示時會亮起。",
  },
  "一般": {
    "OpenpilotEnabledToggle": "openpilot 系統提供「主動式巡航」與「車道維持」等駕駛輔助功能。使用這些功能時，您必須隨時保持專注。",
    "ExperimentalMode": "由駕駛模型決定油門和煞車，會嘗試在紅燈和停止標誌前停車。車速由模型決定，設定的速度只是上限。這項功能仍在測試，可能會判斷錯誤。",
    "DisengageOnAccelerator": "開啟後，踩油門會解除 openpilot。",
    "LongitudinalPersonality": "建議使用標準。積極會跟得比較近，油門和煞車也比較重；輕鬆會離前車比較遠。支援的車款可以用方向盤上的車距按鍵切換。",
    "AccelPersonality": ("建議使用普通模式。在運動模式下，DSF 會提供較積極的加速，帶來更靈敏的駕駛感；在節能模式下，DSF 會採用更平順、更柔和的加速。"
                         + "支援的車型可在行車畫面的 Onroad Settings 中切換這些加速模式。"),
    "IsLdwEnabled": "車速在時速 50 公里 (31 英里) 以上且未打方向燈的情況下，如果偵測到車輛駛出目前車道線時，發出車道偏離警告。",
    "AlwaysOnDM": "沒有啟用 openpilot 時也監控駕駛。",
    "RecordFront": "錄下並上傳車內鏡頭的影像，協助改善駕駛監控。",
    "RecordAudio": "行車時錄音，聲音會收錄在行車紀錄影片裡。",
    "IsMetric": "以 km/h 顯示車速。",
  },
}

STOCK_LONG = ("toyota_stock_long", True, "使用原廠跟車時沒有作用")
NO_BRAKE_HOLD = ("AleSato_AutomaticBrakeHold", False, "「煞停維持」關閉時沒有作用")
# another setting, and what it means for this one when it has this value
NOTES = {
  "NNFF": [("NNFF", True, "開啟時不會使用新的轉向控制器")],
  "SpeedAwareSteering": [("NNFF", True, "開啟「NNFF 轉向控制器」時沒有作用")],
  "HighSpeedGap": [("Dynamic_Follow", False, "「動態跟車距離」關閉時沒有作用"), STOCK_LONG],
  "BrakeHoldGuarded": [NO_BRAKE_HOLD, ("BrakeHoldOnPress", True, "「踩深才啟動」開啟時沒有作用")],
  "BrakeHoldOnPress": [NO_BRAKE_HOLD],
  "AutoLockDoors": [STOCK_LONG],
  **dict.fromkeys(("Dynamic_Follow", "EarlyLeadBraking", "CoastMode", "SmoothStops", "SmartCruiseControlVision", "ReverseAccChange",
                   "ExperimentalMode", "LongitudinalPersonality", "AccelPersonality"), [STOCK_LONG]),
}


def get_status(params: Params) -> dict[str, str]:
  """What a setting has found out, below its name"""
  data = params.get("TireAlignmentData")
  texts = [data.get("change_text"), data.get("text") and f"最近一趟：{data['text']}"] if isinstance(data, dict) else []
  return {"TireAlignmentCheck": "\n".join(text for text in texts if text and isinstance(text, str))}


def get_groups(params: Params) -> list[dict[str, Any]]:
  values = read_settings(params)
  status = get_status(params)

  def describe(key: str, description: str = "") -> dict[str, Any]:
    return {"key": key, "name": label(key), "description": description, "value": values.get(key),
            "options": CHOICES[key][1] if key in CHOICES else None, "notes": NOTES.get(key, []), "status": status.get(key, "")}

  groups = [{"name": name, "settings": [describe(key, text) for key, text in texts.items()]} for name, texts in GROUPS.items()]
  described = {key for texts in GROUPS.values() for key in texts}
  if new := [describe(key) for key in (*TOGGLES, *CHOICES) if key not in described]:
    groups.append({"name": "新功能", "settings": new})
  return groups
