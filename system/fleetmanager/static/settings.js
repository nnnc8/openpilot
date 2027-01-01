"use strict";

const pending = new Map();  // changes that aren't applied yet
let settings = new Map();
let rows = [];
let state = null;           // off, park or drive
let restartedAt = -Infinity;
let accept = null;          // what the dialog is about

const RESTART_MS = 40000;  // looks like driving until the car says that it's in park

const valueOf = (key) => pending.has(key) ? pending.get(key) : settings.get(key).value;
const describe = ({options}, value) => value === undefined || value === null ? "未設定" : options ? options[value] : value ? "開" : "關";

function settingRow(setting) {
  const {key, name, description, options, notes, status} = setting;
  const control = options
    ? element("select", {}, options.map((option, i) => element("option", {value: i, textContent: option})))
    : element("input", {type: "checkbox", className: "switch"});
  if (!options) control.setAttribute("role", "switch");
  control.setAttribute("aria-label", name);
  control.addEventListener("change", () => {
    const value = options ? Number(control.value) : control.checked;
    if (value === setting.value) pending.delete(key);
    else pending.set(key, value);
    render();
  });
  const title = description ? element("details", {}, [element("summary", {textContent: name}), element("p", {textContent: description})])
    : element("span", {textContent: name});
  const note = element("p", {className: "note"});
  const row = element("div", {className: "setting"}, [title, control, note, ...(status ? [element("p", {className: "status", textContent: status})] : [])]);

  rows.push(() => {
    const value = valueOf(key);
    if (options) control.value = value ?? "";
    else control.checked = value;
    control.disabled = state !== "off" && state !== "park";
    row.classList.toggle("changed", pending.has(key));
    const active = notes.find(([other, when]) => settings.has(other) && valueOf(other) === when);
    note.textContent = active ? active[2] : "";
    note.hidden = !active;
  });
  return row;
}

function render() {
  for (const update of rows) update();
  $("pending").hidden = !pending.size;
  $("count").textContent = `${pending.size} 項變更`;
  $("review").disabled = state !== "off" && state !== "park";
  $("hint").textContent = state !== "drive" ? "點名稱看說明，改好後按「套用」。在 P 檔套用時，openpilot 會重新啟動，設定才生效。沒有發動時，下次發動才生效。"
    : Date.now() - restartedAt < RESTART_MS ? "openpilot 正在重新啟動，請等畫面就緒再上路。"
    : "行駛中只能看，打到 P 檔就能修改。";
}

async function load() {
  const {groups} = await api("/api/settings");
  settings = new Map(groups.flatMap((group) => group.settings.map((setting) => [setting.key, setting])));
  for (const [key, value] of pending) if (settings.get(key)?.value === value) pending.delete(key);
  rows = [];
  $("groups").replaceChildren(...groups.map((group) => element("section", {}, [
    element("h2", {textContent: group.name}), ...group.settings.map(settingRow),
    ...(group.name === "提示與其他" ? [element("p", {className: "muted", textContent: "「手機鎖車門」、密碼和 QR 碼在 C3 的隱藏頁面：到「設定 > 裝置」，連點「序號」5 下。"})] : []),
  ])));
  render();
}

async function poll() {
  try {
    const before = state;
    ({state} = await api("/api/state"));
    if (state === before) return;
    if (settings.size) render();
    else await load();
  } catch (error) {
    state = null;
    if (settings.size) render();
    $("hint").textContent = errorText(error);
  }
}

// ---- applying ----

function confirmChanges(title, changes, action) {
  accept = action;
  $("confirm-title").textContent = title;
  $("changes").replaceChildren(...changes.map((change) => element("li", {}, [
    element("span", {textContent: change.name}), element("strong", {textContent: `${change.from} → ${change.to}`}),
  ])));
  $("confirm-text").textContent = state === "park" ? "openpilot 會重新啟動來套用設定，這段時間沒有輔助。請等畫面就緒再上路。" : "下次發動後生效。";
  $("confirm-error").textContent = "";
  $("confirm").showModal();
}

function confirmPending() {
  const changes = [...pending].map(([key, value]) => {
    const setting = settings.get(key);
    return {name: setting.name, from: describe(setting, setting.value), to: describe(setting, value)};
  });
  confirmChanges(`套用 ${changes.length} 項變更？`, changes, () => api("/api/settings", {settings: Object.fromEntries(pending)}));
}

$("apply").addEventListener("click", async () => {
  const button = $("apply");
  button.disabled = true;
  try {
    const {changes, restarting} = await accept();
    $("confirm").close();
    if (restarting) restartedAt = Date.now();
    pending.clear();
    await load();
    $("message").textContent = "";
    $("hint").textContent = `已套用 ${changes.length} 項。${restarting ? "openpilot 正在重新啟動，請等畫面就緒再上路。" : "下次發動後生效。"}`;
    scrollTo(0, 0);
  } catch (error) {
    $("confirm-error").textContent = errorText(error);
  }
  button.disabled = false;
});
$("cancel").addEventListener("click", () => $("confirm").close());
$("review").addEventListener("click", confirmPending);
$("undo").addEventListener("click", () => {
  pending.clear();
  render();
});

// ---- backup ----

$("export").addEventListener("click", () => startDownload("/api/settings/backup.json"));
$("choose").addEventListener("click", () => $("file").click());
$("file").addEventListener("change", async () => {
  const file = $("file").files[0];
  $("file").value = "";  // so the same file can be chosen again
  if (!file) return;
  try {
    let backup;
    try {
      if (file.size > 65536) throw new Error();
      backup = JSON.parse(await file.text());
    } catch {
      throw new Error("這不是 DSF 的設定檔");
    }
    const {changes, unknown} = await api("/api/settings/preview", {backup});
    const skipped = unknown ? `檔案裡有 ${unknown} 項這個版本沒有的設定，會略過。` : "";
    $("message").textContent = changes.length ? skipped : `目前的設定和檔案相同，不用還原。${skipped}`;
    if (changes.length) confirmChanges(`還原 ${changes.length} 項設定？`, changes, () => api("/api/settings/restore", {backup}));
  } catch (error) {
    $("message").textContent = errorText(error);
  }
});

poll();
setInterval(poll, 2000);
