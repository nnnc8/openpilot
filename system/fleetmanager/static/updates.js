"use strict";

const BUILT_IN = {id: null, name: "內建模型", ready: true};
const SHOWN_MODELS = 8;    // of those that aren't on the device
const RESTART_MS = 40000;  // looks like driving until the car says that it's in park

let status = null;         // the last answer of the device
let models = null;
let loading = false;
let loadFailed = false;
let showAll = false;
let restartedAt = -Infinity;
let rebooting = "";        // "asked" or "started"
let accept = null;         // what the dialog is about

const RESTARTING = "openpilot 正在重新啟動，請等畫面就緒再上路。";
const HINTS = {
  off: "現在可以安裝模型和更新。過程中請保持 ACC，不要熄火。",
  park: "在 P 檔可以切換已經在 C3 上的模型。安裝新模型或更新，要切到 ACC（未發動），或在 C3 的「設定 > 軟體」按「進入待命」。",
  drive: "行駛中只能看。打到 P 檔可以切換模型，切到 ACC（未發動）才能安裝和更新。",
};

const spaced = (name) => name.startsWith(BUILT_IN.name) ? name : ` ${name}`;
const duration = (seconds) => seconds < 60 ? `${seconds} 秒` : `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`;

// ---- models ----

function modelRow(model, active) {
  const {name, added_at: added, size_mb: size, cached, ready, speed, slow, close} = model;
  const isBuiltIn = model.id === null;
  const facts = isBuiltIn ? ["隨時可以換回"] : [added.replaceAll("-", "/"), `${size} MB`];
  if (cached && !ready) facts.push("已下載");
  const texts = [element("strong", {textContent: name}), element("small", {textContent: facts.filter(Boolean).join("　")})];
  if (speed) {
    // one that is too slow can only be in use when an older version allowed it
    const rating = slow ? active ? "，太慢，請換成其他模型" : "，太慢，不能使用" : close ? "，接近上限" : "";
    texts.push(element("small", {className: slow ? "hard_brake kind" : "", textContent: `每個畫面 ${speed} 毫秒${rating}`}));
  }
  const allowed = status.state === "off" || ready && status.state === "park";
  const action = active ? element("span", {className: "muted", textContent: "使用中"})
    : element("button", {className: "outline", textContent: ready ? "使用" : slow ? "重新測量" : "安裝", disabled: !allowed || status.install.state === "running"});
  if (!active) {
    action.setAttribute("aria-label", `${action.textContent} ${name}`);
    action.addEventListener("click", () => confirmModel(model));
  }
  return element("div", {className: "model"}, [element("span", {}, texts), action]);
}

function renderModels() {
  const none = (text) => element("p", {className: "muted", textContent: text});
  $("active").textContent = `使用中：${status.model}`;
  if (status.state === "drive") {
    $("ready").replaceChildren(none("打到 P 檔後顯示。"));
    $("others").replaceChildren(none("切到 ACC 後可以安裝。"));
    $("more").hidden = true;
    return;
  }
  // the built-in one doesn't need the list, so it's always possible to go back to it
  const rows = [modelRow(BUILT_IN, status.model === BUILT_IN.name)];
  $("ready").replaceChildren(...rows, ...(models || []).filter((model) => model.ready || model.active).map((model) => modelRow(model, model.active)));
  if (!models) {
    $("more").hidden = true;
    return;
  }
  const others = models.filter((model) => !model.ready && !model.active);
  $("others").replaceChildren(...others.slice(0, showAll ? undefined : SHOWN_MODELS).map((model) => modelRow(model, false)));
  $("more").hidden = showAll || others.length <= SHOWN_MODELS;
  $("more").textContent = `顯示全部 ${others.length} 個`;
}

async function loadModels() {
  if (loading) return;
  loading = true;
  loadFailed = false;
  if (!models) $("others").replaceChildren(element("p", {className: "muted", textContent: "讀取模型清單中，需要幾秒。"}));
  try {
    models = await api("/api/models");
    renderModels();
  } catch (error) {
    loadFailed = true;
    const retry = element("button", {className: "outline", textContent: "再試一次"});
    retry.addEventListener("click", loadModels);
    $("others").replaceChildren(element("p", {textContent: errorText(error)}), retry);
  }
  loading = false;
}

function renderInstall({state, name, step, percent, seconds, speed, limit, good, restarting, error, details}) {
  $("install").hidden = state === "idle";
  if (state === "idle") return;
  const downloading = typeof percent === "number";
  const measured = !speed ? "" : `這台裝置處理一個畫面需要 ${speed} 毫秒，上限是 ${limit} 毫秒。`;
  const close = speed > good && speed <= limit ? `已經接近上限，建議用 ${good} 毫秒以下的模型上路。` : "";
  const texts = {
    running: () => downloading ? `${step} ${percent}%` : `${step}，已經 ${duration(seconds)}`,
    done: () => measured + close + (restarting ? RESTARTING : "下次發動後生效。"),
    stopped: () => error,
    failed: () => `${error}${measured}目前使用${spaced(status.model)}。`,
  };
  $("install-title").textContent =
    {running: `正在準備${spaced(name)}`, done: `已換成${spaced(name)}`, stopped: `沒有換成${spaced(name)}`, failed: `${name} 安裝失敗`}[state];
  $("install-text").textContent = texts[state]();
  $("percent").hidden = !downloading;
  $("percent").value = percent || 0;
  $("install-details").hidden = !details?.length;
  $("install-details").textContent = details?.join("\n") || "";
  $("cancel-install").hidden = state !== "running";
}

// ---- updates ----

function updateText({step, current, new: next, available, build_failed: buildFailed, branch, checked, error}) {
  if (status.state !== "off") return "切到 ACC（未發動）才能檢查和安裝更新。";
  if (step) return `${step}…`;
  if (error) return "上次檢查或下載失敗，請確認 C3 能上網後再試一次。";
  if (next) {
    const effect = available ? "現在有比它更新的版本，建議先按「下載更新」。" : "重新開機就會安裝。";
    return `已下載新版本：${next.branch}，${next.date}（${next.commit}）。${effect}`;
  }
  if (available) return `有新版本可以下載${branch && branch !== current?.branch ? `，在另一個分支 ${branch}` : ""}。`;
  if (buildFailed) return "最新版在 C3 上編譯失敗，所以換回了原本的版本。下一版推出後會自動下載。原因在「錯誤日誌」。";
  if (!checked) return "尚未檢查。";
  const {month, day, time} = taiwan(checked);
  return `已是最新，上次檢查：${month}/${day} ${time}`;
}

function renderUpdate(update) {
  const {current, new: next, available, step, error} = update;
  const off = status.state === "off";
  $("version").textContent = current ? `目前版本：${current.branch}，${current.date}（${current.commit}）` : "";
  $("update-text").textContent = updateText(update);
  $("update-error").hidden = !off || !error || Boolean(step);
  $("update-error").textContent = error || "";
  $("download").hidden = !off || !available;
  $("restart").hidden = !off || !next;
  $("restart").className = available ? "outline" : "primary";
  for (const id of ["download", "restart", "check"]) $(id).disabled = !off || Boolean(step) || Boolean(rebooting);
}

async function control(action) {
  try {
    await api("/api/updates", {action});
    await poll();
  } catch (error) {
    $("update-text").textContent = errorText(error);
  }
}

// ---- all of it ----

async function poll() {
  const before = status;
  try {
    status = await api("/api/updates");
  } catch (error) {
    if (rebooting) rebooting = "started";
    else $("hint").textContent = errorText(error);
    return;
  }
  if (rebooting === "started") rebooting = "";
  const {state, install, update} = status;
  const finished = before?.install.state === "running" && install.state !== "running";
  $("hint").textContent = rebooting ? "C3 正在重新開機並安裝更新。要重新編譯，會比平常久，好了這個頁面會自己恢復。"
    : state !== "park" && Date.now() - restartedAt < RESTART_MS ? RESTARTING : HINTS[state];
  renderInstall(install);
  renderUpdate(update);
  const changed = !before || finished || before.state !== state || before.install.state !== install.state || before.model !== status.model;
  if (changed) renderModels();
  if (state !== "drive" && (finished || !models && !loadFailed)) loadModels();
}

function confirm(title, text, button, action) {
  $("confirm-title").textContent = title;
  $("confirm-text").textContent = text;
  $("confirm-error").textContent = "";
  $("accept").textContent = button;
  accept = action;
  $("confirm").showModal();
}

function confirmModel({id, name, ready, cached, size_mb: size, speed, slow, close}) {
  const choose = async () => {
    await api("/api/models", {id});
    if (status.state === "park") restartedAt = Date.now();
  };
  if (ready) {
    const warning = close ? `這個模型在 C3 上處理一個畫面需要 ${speed} 毫秒，接近上限。` : "";
    const effect = status.state === "park" ? "openpilot 會重新啟動，這段時間沒有輔助。請等畫面就緒再上路。" : "下次發動後生效。";
    confirm(`換成${spaced(name)}？`, warning + effect, "使用", choose);
  } else {
    const work = slow ? `上次測得每個畫面 ${speed} 毫秒，太慢，所以不能使用。這次會重新編譯，再測一次。`
      : cached ? "已經下載過，只要再編譯。" : `會下載 ${size} MB，再編譯成 C3 能用的格式。`;
    const text = `${work}過程中請保持 ACC，不要熄火或發動，這個頁面可以先關掉。最後會測量運算時間，夠快才會換成這個模型。`;
    confirm(slow ? `重新測量 ${name}？` : `安裝 ${name}？`, text, slow ? "重新測量" : "安裝", choose);
  }
}

$("accept").addEventListener("click", async () => {
  $("accept").disabled = true;
  try {
    await accept();
    $("confirm").close();
    await poll();
    scrollTo(0, 0);
  } catch (error) {
    $("confirm-error").textContent = errorText(error);
  }
  $("accept").disabled = false;
});
$("cancel").addEventListener("click", () => $("confirm").close());
$("cancel-install").addEventListener("click", async () => {
  try {
    await api("/api/models/cancel", {});
    await poll();
  } catch (error) {
    $("hint").textContent = errorText(error);
  }
});
$("more").addEventListener("click", () => {
  showAll = true;
  renderModels();
});
$("check").addEventListener("click", () => control("check"));
$("download").addEventListener("click", () => control("download"));
$("restart").addEventListener("click", () => {
  confirm("重新開機並安裝更新？", "C3 會重新開機並重新編譯，完成前沒有輔助，網頁也打不開。請保持 ACC，不要熄火。如果中途斷電，下次開機會接著做。", "重新開機", async () => {
    await api("/api/updates", {action: "restart"});
    rebooting = "asked";
  });
});

poll();
setInterval(poll, 2000);
