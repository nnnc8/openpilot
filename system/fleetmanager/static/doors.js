"use strict";

const $ = (id) => document.getElementById(id);
let busy = false;

async function api(options) {
  const response = await fetch("/api/doors", options);
  if (response.status === 401) {
    location.href = "/login";
    throw new Error("請重新登入");
  }
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "裝置處理失敗，請再試一次");
  return result;
}

function hint({state, enabled, available}) {
  if (!enabled) return "先到車機的「設定 > FRIDAY」開啟「手機鎖車門」。";
  if (state === "off") return "車子發動著才能使用。";
  if (state === "drive") return "打到 P 檔就能使用。";
  if (!available) return "下次發動後才能使用。如果一直不行，請確認沒有開啟「使用原廠跟車」。";
  return "";
}

function show(text, status, ready) {
  $("status").textContent = status;
  $("hint").textContent = text;
  for (const id of ["lock", "unlock"]) $(id).disabled = busy || !ready;
}

async function refresh() {
  if (busy) return;
  try {
    const doors = await api();
    if (busy) return;
    const text = hint(doors);
    const status = doors.locked === null ? "車門狀態不明" : doors.locked ? "車門已上鎖" : "車門沒有上鎖";
    show(text, text ? "現在不能使用" : status, !text);
  } catch (error) {
    if (!busy) show(error instanceof TypeError ? "請確認手機和裝置在同一個網路。" : error.message, "連不到裝置", false);
  }
}

async function move(action) {
  busy = true;
  $("lock").disabled = $("unlock").disabled = true;
  $("message").textContent = "處理中";
  try {
    const {message} = await api({method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({action})});
    $("message").textContent = message;
  } catch (error) {
    $("message").textContent = error instanceof TypeError ? "連線中斷，不確定有沒有完成。請拉門把確認" : error.message;
  }
  busy = false;
  refresh();
}

$("lock").onclick = () => move("lock");
$("unlock").onclick = () => move("unlock");
refresh();
setInterval(refresh, 2000);
