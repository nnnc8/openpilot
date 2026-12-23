"use strict";

let backup = null;

function say(text) {
  $("message").textContent = text;
}

// shows errors, and prevents a second tap while it's busy
async function run(button, action) {
  button.disabled = true;
  say("");
  try {
    await action();
  } catch (error) {
    say(errorText(error));
  } finally {
    button.disabled = false;
  }
}

$("export").onclick = () => startDownload("/api/settings/backup.json");

$("choose").onclick = () => $("file").click();

$("file").onchange = () => run($("choose"), async () => {
  const file = $("file").files[0];
  $("file").value = "";  // so the same file can be chosen again
  $("preview").hidden = true;
  if (!file) return;
  if (file.size > 65536) throw new Error("這不是 DSF 的設定檔");
  try {
    backup = JSON.parse(await file.text());
  } catch {
    throw new Error("這不是 DSF 的設定檔");
  }

  const {changes, unknown} = await api("/api/settings/preview", {backup});
  $("changes").replaceChildren(...changes.map((change) => element("li", {}, [
    element("span", {textContent: change.name}), element("strong", {textContent: `${change.from} → ${change.to}`}),
  ])));
  $("preview").hidden = !changes.length;
  const skipped = unknown ? `檔案裡有 ${unknown} 項這個版本沒有的設定，會略過。` : "";
  say(changes.length ? skipped : `目前的設定和檔案相同，不用還原。${skipped}`);
});

$("restore").onclick = () => run($("restore"), async () => {
  const {changes, restarting} = await api("/api/settings/restore", {backup});
  $("preview").hidden = true;
  say(`已還原 ${changes.length} 項設定，${restarting ? "openpilot 正在重新啟動，請等它就緒再上路。" : "下次發動後全部生效。"}`);
});
