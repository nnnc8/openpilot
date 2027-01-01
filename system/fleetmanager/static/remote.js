"use strict";

let busy = false;

const HINTS = {
  off: () => "開啟後，C3 會從 Tailscale 官網下載約 38 MB 的程式，只下載一次。請停在 P 檔或 ACC，不要熄火。",
  paused: ({name}) => `開車時只能讀取狀態和紀錄，在電腦輸入：ssh -p 2222 comma@${name} status。停好排到 P 檔約 30 秒後，恢復完整的連線。`,
  network: () => "等 C3 連上網路。",
  download: ({percent}) => `下載中 ${percent}%`,
  start: () => "啟動中，停在 P 檔或 ACC 約 30 秒後才會開始…",
  login: () => "請按下面的按鈕，用你的帳號登入。還沒有帳號的話，可以用 Apple 或 Google 帳號直接建立。",
  approval: () => "登入完成，還要在 Tailscale 的管理頁面核准這台裝置。",
  connecting: () => "連線中…",
  connected: () => "已連上 Tailscale。離開 P 檔時會中斷，約 30 秒後改成只能讀取。",
  error: ({error}) => `${error}。稍後會自動再試。`,
  stopped: ({error}) => `${error}。要再試一次，請按「關閉遠端連線」，再重新開啟。`,
};

function sshText({ssh, keys}) {
  if (ssh && keys) return `只有 GitHub 帳號 ${keys} 的金鑰能登入。`;
  const steps = [...(ssh ? [] : ["打開「啟用 SSH 服務」"]), ...(keys ? [] : ["在「SSH 金鑰」按「新增」，輸入你的 GitHub 帳號"])];
  return `還差一步才能連線：在 C3 的「設定 > 開發人員」${steps.join("，再")}。`;
}

function render(status) {
  const {state, enabled, step, percent, login, name, address, expires, account} = status;
  const allowed = state === "off" || state === "park";
  $("hint").textContent = HINTS[step](status);
  $("percent").hidden = step !== "download";
  $("percent").value = percent || 0;
  $("login").hidden = step !== "login";
  if (login) $("login").href = login;
  $("on").hidden = enabled;
  $("on").disabled = busy || !allowed;
  $("connect").hidden = step !== "connected";
  $("account").textContent = account ? `登入的帳號：${account}。如果不是你的帳號，請按「登出 Tailscale」。` : "";
  $("command").textContent = `ssh comma@${name}\n\n找不到 ${name} 時：\nssh comma@${address}`;
  $("expires").textContent = expires ? `這次登入到 ${dayName(Date.parse(expires) / 1000)} 為止，之後要重新登入。在 Tailscale 的管理頁面對這台裝置選「Disable key expiry」，就不會到期。` : "";
  $("ssh").hidden = !enabled;
  $("ssh-text").textContent = sshText(status);
  $("stop").hidden = !enabled;
  $("off").disabled = busy || !allowed;
  $("logout").disabled = busy || !allowed || !["connected", "connecting"].includes(step);
}

async function poll() {
  try {
    render(await api("/api/remote"));
  } catch (error) {
    $("hint").textContent = errorText(error);
  }
}

async function control(action) {
  busy = true;
  for (const id of ["on", "off", "logout"]) $(id).disabled = true;
  $("error").textContent = "";
  try {
    await api("/api/remote", {action});
  } catch (error) {
    $("error").textContent = errorText(error);
  }
  busy = false;
  await poll();
}

for (const action of ["on", "off", "logout"]) $(action).addEventListener("click", () => control(action));

poll();
setInterval(poll, 2000);
