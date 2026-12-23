"use strict";

const $ = (id) => document.getElementById(id);
let backup = null;

function say(text) {
  $("message").textContent = text;
}

async function api(path, options) {
  const response = await fetch(path, options);
  if (response.status === 401) {
    location.href = "/login";
    throw new Error("請重新登入");
  }
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "裝置處理失敗，請再試一次");
  return result;
}

const post = (path) => api(path, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({backup})});

// shows errors, and prevents a second tap while it's busy
async function run(button, action) {
  button.disabled = true;
  say("");
  try {
    await action();
  } catch (error) {
    say(error instanceof TypeError ? "連不到裝置，請確認手機和裝置在同一個網路" : error.message);
  } finally {
    button.disabled = false;
  }
}

$("export").onclick = () => run($("export"), async () => {
  const settings = await api("/api/settings");
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([JSON.stringify(settings, null, 2)], {type: "application/json"}));
  link.download = `FRIDAY設定_${settings.created.slice(0, 10)}.json`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 60000);
});

$("choose").onclick = () => $("file").click();

$("file").onchange = () => run($("choose"), async () => {
  const file = $("file").files[0];
  $("file").value = "";  // so the same file can be chosen again
  $("preview").hidden = true;
  if (!file) return;
  if (file.size > 65536) throw new Error("這不是 FRIDAY 的設定檔");
  try {
    backup = JSON.parse(await file.text());
  } catch {
    throw new Error("這不是 FRIDAY 的設定檔");
  }

  const {changes, unknown} = await post("/api/settings/preview");
  $("changes").replaceChildren(...changes.map((change) => {
    const row = document.createElement("li");
    const name = document.createElement("span");
    const value = document.createElement("strong");
    name.textContent = change.name;
    value.textContent = `${change.from} → ${change.to}`;
    row.append(name, value);
    return row;
  }));
  $("preview").hidden = !changes.length;
  const skipped = unknown ? `檔案裡有 ${unknown} 項這個版本沒有的設定，會略過。` : "";
  say(changes.length ? skipped : `目前的設定和檔案相同，不用還原。${skipped}`);
});

$("restore").onclick = () => run($("restore"), async () => {
  const {changes, restarting} = await post("/api/settings/restore");
  $("preview").hidden = true;
  say(`已還原 ${changes.length} 項設定，${restarting ? "openpilot 正在重新啟動，請等它就緒再上路。" : "下次發動後全部生效。"}`);
});
