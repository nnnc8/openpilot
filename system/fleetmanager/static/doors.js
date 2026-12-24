"use strict";

let busy = false;

function hint({state, enabled, available}) {
  if (!enabled) return "先在 C3 的「設定 > 裝置」連點「序號」5 下，再開啟「手機鎖車門」。";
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
    const doors = await api("/api/doors");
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
    const {message} = await api("/api/doors", {action});
    $("message").textContent = message;
  } catch (error) {
    $("message").textContent = error instanceof TypeError ? "連線中斷，不確定有沒有完成。請拉門把確認" : error.message;
  }
  busy = false;
  refresh();
}

// ---- the test with the key ----

const TEST_ENDS = {
  done: "測試完成，請下載結果。",
  no_answer: "測試完成，車子沒有回答。請下載結果。",
  not_parked: "測試停止了，因為車子不在 P 檔或移動了。",
  blocked: "測試停止了，因為裝置不能再詢問車子。",
  timeout: "測試太久了，已經停止。請下載結果。",
  failed: "測試出了問題，沒有完成。",
};

function testStatus(test) {
  if (!test) return "";
  if (test.phase === "starting") return "正在重新啟動 openpilot，約 20 秒。";
  if (test.phase === "scan") return "第 1 步：正在找資料，最多 3 分鐘。請帶著鑰匙留在車上，先不要開門。";
  if (test.phase === "watch") return `第 2 步：可以下車了，剩 ${Math.ceil(test.left / 60)} 分鐘。斷線沒關係，裝置會自己做完。`;
  return TEST_ENDS[test.phase];
}

async function refreshTest() {
  try {
    const [doors, {test, result}] = await Promise.all([api("/api/doors"), api("/api/key-test")]);
    const running = test !== null && !(test.phase in TEST_ENDS);
    $("test-status").textContent = testStatus(test);
    $("test").disabled = running || !doors.enabled || doors.state !== "park";
    $("test-result").hidden = running || !result;
  } catch (error) {
    $("test").disabled = true;
  }
}

$("test").onclick = async () => {
  $("test").disabled = true;
  try {
    await api("/api/key-test", {});
    refreshTest();
  } catch (error) {
    $("test-status").textContent = errorText(error);
  }
};
$("test-result").onclick = () => startDownload("/api/key-test/result");
refreshTest();
setInterval(refreshTest, 2000);

$("lock").onclick = () => move("lock");
$("unlock").onclick = () => move("unlock");
refresh();
setInterval(refresh, 2000);
