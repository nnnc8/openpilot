"use strict";

const MAX_MOMENTS = 12;

const linked = new URLSearchParams(location.search);
let trips = [];
let moments = [];
let chosen = null;
let state = null;     // off, park or drive
let recording = false;

const same = (a, b) => a !== null && b !== null && a.trip.id === b.trip.id && a.t === b.t;

function findMoments() {
  const found = trips.flatMap((trip) => trip.events.map((event) => ({trip, t: event.t, type: event.type, place: event.place})).reverse());
  const trip = trips.find((t) => t.id === linked.get("trip"));
  const t = Number(linked.get("t"));
  const selected = trip && Number.isFinite(t) ? [{trip, t, type: null, place: null}] : [];
  return [...selected, ...found.slice(0, MAX_MOMENTS)];
}

function momentRow(moment, i) {
  const input = element("input", {type: "radio", name: "moment", value: i, checked: same(moment, chosen)});
  input.addEventListener("change", () => {
    chosen = moment;
    showSize();
  });
  const time = timeAt(moment.trip, moment.t);
  const label = moment.type ? EVENTS[moment.type] : "你選的時間點";
  return element("label", {className: "choice"}, [input, element("span", {}, [
    `${time === null ? "" : dayName(time).replace("　", " ")} ${clockAt(moment.trip, moment.t)}`,
    element("small", {className: `kind ${moment.type ?? ""}`, textContent: [label, townName(moment.place)].filter(Boolean).join("・")}),
  ])]);
}

function render() {
  $("message").textContent = state === "drive" || moments.length ? "" : "還沒有可以回報的時間點。先標記，或到「紀錄」選一個時間。";
  $("message").hidden = !$("message").textContent;
  $("now").hidden = state !== "drive" && !recording;
  $("now-hint").textContent = state === "drive" ? "行駛中先記下時間，打到 P 檔後再回到這裡下載。" : "剛剛才發生的話，先標記，再從下面選。";
  $("mark").className = state === "drive" ? "primary" : "outline";
  $("report").hidden = state === "drive" || !moments.length;
  $("moments").replaceChildren(...moments.map(momentRow));
}

async function loadTrips() {
  ({trips} = await api("/api/trips"));
  moments = findMoments();
  chosen = moments.find((moment) => same(moment, chosen)) ?? moments[0] ?? null;
  recording = Boolean(trips[0]?.segments.at(-1).recording);
  render();
  showSize();
}

function query() {
  return {t: chosen.t, before: document.querySelector("[name=before]:checked").value};
}

async function showSize() {
  if (state === "drive" || chosen === null) return;
  const asked = chosen, button = $("download");
  try {
    const {bytes} = await api(`/api/trips/${chosen.trip.id}/report?${new URLSearchParams(query())}`);
    if (asked !== chosen) return;
    button.disabled = false;
    button.textContent = `下載回報檔（約 ${gigabytes(bytes.log + ($("with-video").checked ? bytes.video : 0))}）`;
    $("download-hint").textContent = "";
  } catch (error) {
    if (asked !== chosen) return;
    button.disabled = true;
    button.textContent = "下載回報檔";
    $("download-hint").textContent = errorText(error);
  }
}

async function poll() {
  try {
    const before = state;
    ({state} = await api("/api/state"));
    if (state !== before) await loadTrips();
  } catch (error) {
    state = null;
    $("message").hidden = false;
    $("message").textContent = errorText(error);
  }
}

$("mark").addEventListener("click", async () => {
  const button = $("mark");
  button.disabled = true;
  try {
    await api("/api/mark", {});
    button.textContent = "已標記";
    chosen = null;  // the new one is the first in the list
    linked.delete("trip");
    await loadTrips();
  } catch (error) {
    button.textContent = errorText(error);
  }
  setTimeout(() => {
    button.textContent = "標記這一刻";
    button.disabled = false;
  }, 3000);
});
for (const input of [...document.querySelectorAll("[name=before]"), $("with-video")]) input.addEventListener("change", showSize);
$("report").addEventListener("submit", (event) => {
  event.preventDefault();
  $("download-hint").textContent = "裝置會邊整理邊傳，離開 P 檔會中斷。下載完成後，到 Claude 的專案聊天按「＋」附上這個檔案。";
  const options = {...query(), video: $("with-video").checked ? 1 : 0, note: $("note").value.trim()};
  startDownload(`/api/trips/${chosen.trip.id}/report.zip?${new URLSearchParams(options)}`);
});

poll();
setInterval(poll, 2000);
