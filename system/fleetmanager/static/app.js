"use strict";

const SEGMENT_SEC = 60;
const LEAD_SEC = 10;   // how long before an event to start playing
const CLIP_SEC = 30;
const MAX_CLIP_SEC = 600;
const PREVIEW_SEC = 3;  // media.py has the same numbers
const PREVIEW_COLUMNS = 5;
const CAMERAS = [
  {id: "qcamera", label: "前鏡頭", megabytes: 2},  // per minute
  {id: "fcamera", label: "前鏡頭原畫質", megabytes: 75},
  {id: "ecamera", label: "廣角", megabytes: 75},
  {id: "dcamera", label: "車內", megabytes: 75},
];
const EVENTS = {hard_brake: "重煞車", takeover: "接管", mark: "手動標記"};
const WEEKDAYS = "日一二三四五六";

const $ = (id) => document.getElementById(id);
const video = $("video");

let trips = [];
let storage = null;
let selected = null;        // the ids of trips, only while selecting
let vehicle = null;         // off, park or drive
let jobs = [];
let tab = "trips";
let trip = null;
let camera = "qcamera";
let clip = {start: 0, end: 0};
let segment = null;         // the one that is loaded
let position = 0;           // in the trip
let wantPlay = false;
let compatible = false;     // re-encoded, for browsers that can't play HEVC
let warmed = null;
let nameTimer = null;
let pendingTime = null;     // for when the video is loaded
let dragging = null;        // the position, while it's dragged with the slider or on the map
let track = null;           // where the car was
let loadingPreviews = false;
let listScroll = 0;

const previews = new Map(); // pictures of every segment of the trip, or null when that failed
const phone = matchMedia("(max-width: 860px)");

// ---- helpers ----

function element(tag, properties = {}, children = []) {
  const node = Object.assign(document.createElement(tag), properties);
  node.append(...children);
  return node;
}

async function api(path, body) {
  const options = body === undefined ? {} : {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)};
  const response = await fetch(path, options);
  if (response.status === 401) location.href = "/login";
  const result = await response.json();
  if (!response.ok) throw new Error(result.error);
  return result;
}

const pad = (n) => String(n).padStart(2, "0");

// always in Taiwan time, like the file names, whatever the phone is set to
function taiwan(seconds) {
  const d = new Date((seconds + 8 * 3600) * 1000);
  return {
    year: d.getUTCFullYear(), month: d.getUTCMonth() + 1, day: d.getUTCDate(), weekday: WEEKDAYS[d.getUTCDay()],
    time: `${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}`, seconds: pad(d.getUTCSeconds()), dayNumber: Math.floor(seconds / 86400 + 1 / 3),
  };
}

function dayName(seconds) {
  if (seconds === null) return "日期不明";
  const d = taiwan(seconds);
  const ago = taiwan(Date.now() / 1000).dayNumber - d.dayNumber;
  const prefix = ago === 0 ? "今天　" : ago === 1 ? "昨天　" : "";
  const year = d.year === taiwan(Date.now() / 1000).year ? "" : `${d.year}/`;
  return `${prefix}${year}${d.month}/${d.day} 週${d.weekday}`;
}

// the start of a trip isn't known when the device had no connection and no GPS position
const timeAt = (t, offset) => t.start === null ? null : t.start + offset;

function clockAt(t, offset) {
  if (t.start === null) return `${pad(Math.floor(offset / 60))}:${pad(Math.floor(offset % 60))}`;
  const d = taiwan(t.start + offset);
  return `${d.time}:${d.seconds}`;
}

function gigabytes(bytes) {
  return bytes < 1e9 ? `${Math.max(1, Math.round(bytes / 1e6))} MB` : `${(bytes / 1e9).toFixed(bytes < 1e10 ? 1 : 0)} GB`;
}

function hours(value) {
  return value < 1 ? `${Math.max(1, Math.round(value * 60))} 分鐘` : `${value.toFixed(value < 10 ? 1 : 0)} 小時`;
}

const townName = (place) => place ? place.town : "";
const isRecording = (t) => t.segments.at(-1).recording;

function tripTitle(t) {
  if (!t.from && !t.to) return "地點不明";
  return t.from && t.to && t.from.town !== t.to.town ? `${t.from.town} → ${t.to.town}` : townName(t.from || t.to);
}

const normalize = (text) => text.toLowerCase().replaceAll("臺", "台").replaceAll(/\s+/g, "");

function searchText(t, events) {
  const texts = events.flatMap((e) => dateTexts(timeAt(t, e.t)));
  for (const place of [t.from, t.to, ...events.map((e) => e.place)]) if (place) texts.push(place.county + place.town);
  return normalize([...dateTexts(t.start), ...texts, ...events.map((e) => e.label)].join("\n").replaceAll("\n", "|"));
}

function dateTexts(seconds) {
  if (seconds === null) return ["日期不明"];
  const d = taiwan(seconds);
  return [`${d.year}/${d.month}/${d.day}`, `${d.year}-${pad(d.month)}-${pad(d.day)}`, `${pad(d.month)}/${pad(d.day)}`,
          `${d.month}月${d.day}日`, `週${d.weekday}`, `星期${d.weekday}`, d.time];
}

const matches = (text, query) => query.every((word) => text.includes(word));

function setMessage(text) {
  $("message").textContent = text;
}

// ---- list ----

function renderList() {
  for (const button of $("tabs").children) button.setAttribute("aria-pressed", button.dataset.tab === tab);
  if (tab === "merged") return renderJobs();
  const query = $("search").value.trim().split(/\s+/).map(normalize).filter(Boolean);
  const days = [];
  const add = (seconds, row) => {
    const day = dayName(seconds);
    if (days.at(-1)?.day !== day) days.push({day, rows: []});
    days.at(-1).rows.push(row);
  };

  for (const t of trips) {
    if (tab === "trips") {
      if (matches(searchText(t, t.events), query)) add(t.start, tripRow(t));
      continue;
    }
    for (const event of [...t.events].reverse()) {
      if (tab === "saved" && !event.saved) continue;
      if (matches(searchText({...t, from: null, to: null}, [event]), query)) add(timeAt(t, event.t), eventRow(t, event));
    }
  }

  const nodes = days.flatMap(({day, rows}) => [element("h3", {textContent: day}), ...rows]);
  if (!nodes.length) {
    const empty = query.length ? "找不到符合的紀錄。換個地點或日期試試。"
      : tab === "saved" ? "還沒有保存的片段。" : tab === "events" ? "目前沒有事件。" : "裝置上還沒有錄影。";
    nodes.push(element("p", {className: "muted", textContent: empty}));
  }
  $("list").replaceChildren(...nodes);

  const waiting = trips.filter((t) => !t.indexed).length;
  $("indexing").hidden = waiting === 0;
  $("indexing").textContent = `正在整理 ${waiting} 趟行程的事件和地點。`;
  renderToolbar();
}

function renderToolbar() {
  $("toolbar").hidden = tab !== "trips" || !trips.length || storage === null;
  $("select").hidden = selected !== null || vehicle === "drive";
  $("selection").hidden = selected === null;
  if (selected !== null) {
    const bytes = trips.filter((t) => selected.has(t.id)).reduce((sum, t) => sum + t.bytes, 0);
    $("selected").textContent = selected.size ? `已選 ${selected.size} 趟，約 ${gigabytes(bytes)}` : "點選要刪除的行程";
    $("delete-selected").disabled = !selected.size;
  }
  if (storage === null) return;

  const {hoursLeft: left, hoursKept: kept} = storage;
  $("storage").textContent = left === null ? `剩餘 ${gigabytes(storage.free)}`
    : left >= 0.5 ? `剩餘 ${gigabytes(storage.free)}，約可再錄 ${hours(left)}`
    : kept.fcamera ? `空間已滿，原畫質約保留最近 ${hours(kept.fcamera)}` : "空間已滿，新影片會取代最舊的";
  $("storage-details").textContent = `共 ${gigabytes(storage.total)}，剩餘 ${gigabytes(storage.free)}，其中 ${gigabytes(storage.reserve)} 要留給系統。`
    + "空間不夠時從最舊的開始刪，依序是廣角、車內、前鏡頭原畫質，最後才是低畫質。依最近的錄影大小估計，大約會保留：";
  $("storage-kept").replaceChildren(...["ecamera", "dcamera", "fcamera", "qcamera"].filter((id) => kept[id]).map((id) =>
    element("tr", {}, [element("th", {scope: "row", textContent: id === "qcamera" ? "前鏡頭低畫質" : CAMERAS.find((c) => c.id === id).label}),
                       element("td", {textContent: `最近 ${hours(kept[id])}的行車`})])));
  $("storage-kept").hidden = !$("storage-kept").children.length;
  $("storage-saved").textContent = `保存的片段會留下所有鏡頭，目前共 ${gigabytes(storage.saved)}，最多用到空間的 30%。`;
}

function row(seconds, title, details, onClick, pressed) {
  const button = element("button", {className: "row"}, [
    element("time", {textContent: seconds === null ? "－" : taiwan(seconds).time}),
    element("span", {}, [element("strong", {textContent: title}), ...details]),
  ]);
  button.setAttribute("aria-pressed", pressed);
  button.addEventListener("click", onClick);
  return button;
}

function tripRow(t) {
  const parts = [`${Math.max(1, Math.round(t.duration / 60))} 分`];
  if (t.distance >= 100) parts.push(`${(t.distance / 1000).toFixed(t.distance < 10000 ? 1 : 0)} 公里`);
  if (t.events.length) parts.push(`${t.events.length} 個事件`);
  if (!t.segments.some((s) => s.cameras.includes("fcamera"))) parts.push("只剩低畫質");
  const ticks = element("span", {className: "ticks"}, t.events.map((e) => {
    const tick = element("i", {className: e.type});
    tick.style.left = `${Math.min(99, 100 * e.t / t.duration)}%`;
    return tick;
  }));
  ticks.setAttribute("aria-hidden", "true");
  if (selected !== null && isRecording(t)) parts.push("正在錄影，不能刪除");
  const details = [element("small", {textContent: parts.join("・")}), ticks];
  if (selected === null) return row(t.start, tripTitle(t), details, () => openTrip(t, 0, true), trip !== null && t.id === trip.id);

  const button = row(t.start, tripTitle(t), details, () => {
    if (!selected.delete(t.id)) selected.add(t.id);
    renderList();
  }, selected.has(t.id));
  button.classList.add("selectable");
  button.disabled = isRecording(t);
  return button;
}

function eventRow(t, event) {
  const text = EVENTS[event.type] + (event.saved ? "・已保存" : "");
  const pressed = trip !== null && t.id === trip.id && clip.start <= event.t && event.t <= clip.end;
  return row(timeAt(t, event.t), townName(event.place) || "地點不明",
             [element("small", {className: `kind ${event.type}`, textContent: text})],
             () => openTrip(t, event.t - LEAD_SEC, true), pressed);
}

// segments that are next to each other and the same come together
function expandSegments(t) {
  const first = t.segments[0].first;
  t.segments = t.segments.flatMap((run) => Array.from({length: run.count}, (_, i) => (
    {id: `${t.id}--${run.first + i}`, t: (run.first + i - first) * SEGMENT_SEC, cameras: run.cameras, recording: run.recording, saved: run.saved})));
}

async function loadTrips() {
  ({trips, storage} = await api("/api/trips"));
  for (const t of trips) {
    expandSegments(t);
    if (t.start === null && isRecording(t)) t.start = Date.now() / 1000 - t.duration;
  }
  if (selected) selected = new Set(trips.filter((t) => selected.has(t.id)).map((t) => t.id));
  if (trip) trip = trips.find((t) => t.id === trip.id) || trip;
  if (!trip && trips.length && !phone.matches) {
    setTrip(trips[0]);
    seek(0);
    selectClip(0);
  }
  $("viewer").hidden = trip === null;
  renderList();
  renderViewer();
  loadTrack();
}

// ---- player ----

const segmentAt = (t) => trip.segments.find((s) => t >= s.t && t < s.t + SEGMENT_SEC);

function setTrip(t) {
  trip = t;
  segment = track = null;
  previews.clear();
  trackMap.setTrack([], []);
}

function openTrip(t, start, play) {
  if (trip?.id !== t.id) setTrip(t);
  start = Math.max(0, start);
  setMessage("");
  if (phone.matches && !document.body.classList.contains("viewing")) {
    listScroll = scrollY;
    document.body.classList.add("viewing");
    history.pushState({viewing: true}, "");
  }
  $("viewer").hidden = false;
  selectClip(start);
  seek(start, play);
  trackMap.setTime(position, true);
  renderList();
  renderViewer();
  scrollTo(0, 0);
  loadTrack();
  loadPreviews();
}

function closeViewer() {
  document.body.classList.remove("viewing");
  wantPlay = false;
  video.pause();
  scrollTo(0, listScroll);
}

function videoUrl(s) {
  const query = new URLSearchParams();
  // a segment that is still recording grows, so ask for one copy of it and stick to that
  if (s.recording) query.set("r", Date.now());
  if (compatible && camera !== "qcamera") query.set("compatible", "1");
  return `/video/${s.id}/${camera}.mp4?${query}`;
}

function seek(t, play = wantPlay) {
  position = Math.min(Math.max(0, t), trip.duration);
  wantPlay = play && vehicle !== "drive";
  if (vehicle === null || vehicle === "drive") return renderPosition();

  // continue with the next one when a part has been deleted
  const next = segmentAt(position) || trip.segments.find((s) => s.t >= position);
  if (!next) {
    wantPlay = false;
    return renderPosition();
  }
  position = Math.max(position, next.t);
  if (!next.cameras.includes(camera)) {
    unload();
    segment = next;
    if (camera !== "dcamera") {
      showNotice("這段影片已經刪除", "空間不夠時會先刪除較舊的原始影片。想留下完整畫質的片段，請按「保存這段」。");
    } else if (next.cameras.includes("ecamera")) {  // which would have been deleted before it
      showNotice("未錄影", "要在裝置的設定裡開啟「記錄並上傳駕駛監控影像」，之後的行程才會有車內影片。");
    } else {
      showNotice("沒有這段影片", "可能是空間不夠時刪除了，或是當時沒有錄。");
    }
    return renderPosition();
  }

  hideNotice();
  if (segment?.id !== next.id || !video.getAttribute("src")) {
    segment = next;
    if (previews.get(next.id) && ["qcamera", "fcamera"].includes(camera)) drawPreview(position);  // until the video is there
    video.src = videoUrl(next);
  }
  pendingTime = position - next.t;
  video.currentTime = pendingTime;
  if (wantPlay) video.play().catch(() => {});
  else video.pause();
  renderPosition();
}

function unload() {
  video.pause();
  video.removeAttribute("src");
  video.load();
  segment = null;
}

function warmNext() {
  const next = trip.segments.find((s) => s.t > segment.t);
  if (!next || next.recording || !next.cameras.includes(camera)) return;
  const url = videoUrl(next);
  if (warmed === url) return;
  warmed = url;
  fetch(url, {headers: {Range: "bytes=0-0"}}).catch(() => {});
}

function showNotice(title, text = "", button = "", onClick = null) {
  $("preview").hidden = true;
  $("notice").hidden = false;
  $("notice-title").textContent = title;
  $("notice-text").textContent = text;
  $("notice-button").hidden = !button;
  $("notice-button").textContent = button;
  $("notice-button").onclick = onClick;
}

function hideNotice() {
  $("notice").hidden = true;
}

video.addEventListener("error", async () => {
  const failed = video.getAttribute("src");
  if (!failed) return;
  // the browser doesn't say why, so ask the device
  let status = 0, message = "";
  try {
    const response = await fetch(failed, {headers: {Range: "bytes=0-0"}});
    status = response.status;
    if (!response.ok) message = (await response.json()).error;
  } catch { /* no connection */ }
  if (video.getAttribute("src") !== failed) return;
  if (status === 401) {
    location.href = "/login";
  } else if (status === 423) {
    poll();
  } else if (status === 0) {
    showNotice("連不上裝置", "請確認手機和裝置在同一個網路。", "重試", retry);
  } else if (message) {
    showNotice(message, "", "重試", retry);
  } else if (camera === "qcamera" || compatible) {
    showNotice("這段影片無法播放", "檔案可能不完整。");
  } else {
    showNotice("這個瀏覽器不支援原始格式", "可以改播裝置轉檔後的版本，每分鐘的影片要先等一下。", "播放相容版本", () => {
      compatible = true;
      retry();
    });
  }
});

function retry() {
  const at = position;
  unload();
  seek(at, true);
}

// Safari ignores a position that is set before this
video.addEventListener("loadedmetadata", () => {
  if (Math.abs(video.currentTime - pendingTime) > 0.5) video.currentTime = pendingTime;
});
video.addEventListener("timeupdate", () => {
  if (!segment || !video.getAttribute("src") || video.seeking || video.readyState < 2) return;
  position = segment.t + video.currentTime;
  if (!video.paused && video.currentTime > SEGMENT_SEC / 2) warmNext();
  renderPosition();
});
video.addEventListener("ended", () => {
  const next = trip.segments.find((s) => s.t > segment.t);
  if (next) seek(next.t, true);
  else {
    wantPlay = false;
    renderPosition();
  }
});
video.addEventListener("play", renderPosition);
video.addEventListener("pause", renderPosition);
for (const name of ["loadeddata", "seeked", "timeupdate"]) {
  video.addEventListener(name, () => {
    if (dragging === null && !video.seeking && video.readyState >= 2) $("preview").hidden = true;
  });
}

// ---- looking for a position ----

// The video is too slow to follow a finger, so there are small pictures for that.
function drag(t) {
  if (vehicle === "drive") return;
  if (dragging === null) video.pause();
  dragging = t;
  $("screen").classList.add("dragging");
  $("seek").value = t;
  renderClock(t);
  trackMap.setTime(t, true);
  drawPreview(t);
  loadPreviews();
}

function drop(t) {
  dragging = null;
  $("screen").classList.remove("dragging");
  seek(t);
}

function drawPreview(t) {
  const s = segmentAt(t);
  const pictures = s && previews.get(s.id);
  const canvas = $("preview"), context = canvas.getContext("2d");
  if (pictures) {
    const width = pictures.naturalWidth / PREVIEW_COLUMNS;
    const height = pictures.naturalHeight * PREVIEW_COLUMNS * PREVIEW_SEC / SEGMENT_SEC;
    // each of them was taken 0.75 seconds after the start of its part
    const n = Math.min(SEGMENT_SEC / PREVIEW_SEC - 1, Math.floor((t - s.t + 0.75) / PREVIEW_SEC));
    context.drawImage(pictures, n % PREVIEW_COLUMNS * width, Math.floor(n / PREVIEW_COLUMNS) * height, width, height, 0, 0, canvas.width, canvas.height);
  } else if (canvas.hidden) {
    context.clearRect(0, 0, canvas.width, canvas.height);
    context.drawImage(video, 0, 0, canvas.width, canvas.height);
  }
  canvas.classList.toggle("waiting", !pictures);  // then it's still the last one, darkened
  canvas.hidden = false;
}

// the closest one to where the user is looking
function nextPreview() {
  if (!trip || !vehicle || vehicle === "drive" || document.hidden || !$("viewer").offsetParent) return null;
  const distance = (s) => Math.abs(s.t + SEGMENT_SEC / 2 - (dragging ?? position));
  return trip.segments.filter((s) => !s.recording && !previews.has(s.id)).sort((a, b) => distance(a) - distance(b))[0];
}

async function loadPreviews() {
  if (loadingPreviews) return;
  loadingPreviews = true;
  try {
    for (let s; (s = nextPreview());) {
      const {id} = trip;
      const response = await fetch(`/video/${s.id}/preview.jpg`);
      const pictures = response.ok ? new Image() : null;
      if (pictures) {
        pictures.src = URL.createObjectURL(await response.blob());
        await pictures.decode();
        URL.revokeObjectURL(pictures.src);
      }
      if (trip?.id !== id) continue;
      previews.set(s.id, pictures);
      if (dragging !== null) drawPreview(dragging);
    }
  } catch { /* no connection, so it goes on the next time */ }
  loadingPreviews = false;
}

const trackMap = createTrackMap({
  onDrag: drag,
  onDrop: drop,
  onPick: (event) => openTrip(trip, event.t - LEAD_SEC, true),
});

async function loadTrack() {
  if (!trip || !vehicle || vehicle === "drive") {
    $("track").hidden = $("no-track").hidden = true;
    return;
  }
  if (track === null) {
    $("track").hidden = !trip.from;  // already takes its place when there will be a map
    $("no-track").hidden = true;
  }
  if (track === null || !track.complete && dragging === null) {
    const {id} = trip;
    let result;
    try {
      result = await api(`/api/trips/${id}/track`);
    } catch {
      return;
    }
    if (trip?.id !== id || track !== null && dragging !== null) return;  // it can't be replaced while it's dragged
    const keepView = Boolean(track?.points.length);
    track = result;
    $("track").hidden = !track.points.length;
    trackMap.setTrack(track.points, trip.events, keepView);
  }
  $("track").hidden = !track.points.length;
  $("no-track").hidden = track.points.length > 0;
  $("no-track").textContent = track.complete ? "這趟沒有定位，所以沒有地圖。" : "正在整理這趟的軌跡。";
}

// ---- viewer ----

function selectClip(start) {
  clip = {start, end: Math.min(trip.duration, start + CLIP_SEC)};
  if (clip.end - clip.start < 1) clip.start = Math.max(0, clip.end - CLIP_SEC);
  renderClip();
}

function clipSegments() {
  return trip.segments.filter((s) => s.t < clip.end && s.t + SEGMENT_SEC > clip.start);
}

// the best copy that there is
const downloadCamera = () => camera === "qcamera" && clipSegments().every((s) => s.cameras.includes("fcamera")) ? "fcamera" : camera;

function renderClock(t) {
  const now = trip.start === null ? null : taiwan(trip.start + t);
  $("clock").textContent = `${now ? `${now.year}/${pad(now.month)}/${pad(now.day)}` : "日期不明"}　${clockAt(trip, t)}`;
}

function size(cameraId, seconds) {
  const megabytes = CAMERAS.find((c) => c.id === cameraId).megabytes * seconds / 60;
  return megabytes < 1000 ? `${Math.max(1, Math.round(megabytes))} MB` : `${(megabytes / 1000).toFixed(1)} GB`;
}

function renderPosition() {
  if (!trip) return;
  if (dragging === null) {
    renderClock(position);
    $("seek").max = trip.duration;
    $("seek").value = position;
    trackMap.setTime(position);
  }
  $("play").textContent = !video.paused && !video.ended ? "暫停" : "播放";
}

function renderClip() {
  $("clip-length").textContent = `片段 ${Math.round(clip.end - clip.start)} 秒`;
  $("clip-times").textContent = `${clockAt(trip, clip.start)} 到 ${clockAt(trip, clip.end)}`;
  $("download").textContent = downloadCamera() === "qcamera" ? "下載片段" : "下載原畫質片段";
  $("download").disabled = vehicle === "drive" || !clipSegments().every((s) => s.cameras.includes(downloadCamera()));
  const saved = clipSegments().length > 0 && clipSegments().every((s) => s.saved);
  $("save").textContent = saved ? "已保存，取消保存" : "保存這段";
  $("save").classList.toggle("on", saved);

  clearTimeout(nameTimer);
  const id = trip.id, {start, end} = clip;
  nameTimer = setTimeout(async () => {
    try {
      const {name} = await api(`/api/trips/${id}/name?${new URLSearchParams({start, end})}`);
      if (trip.id === id && clip.start === start && clip.end === end) {
        const label = CAMERAS.find((c) => c.id === camera).label.replace("原畫質", "");
        $("clip-name").textContent = `${name}_${label}.mp4（約 ${size(downloadCamera(), end - start)}）`;
      }
    } catch { /* shown when downloading */ }
  }, 200);
}

function renderViewer() {
  if (!trip) return;
  $("title").textContent = tripTitle(trip);
  $("subtitle").textContent = dayName(trip.start)
    + (trip.start === null ? "" : `　${taiwan(trip.start).time} 到 ${taiwan(trip.start + trip.duration).time}`);

  $("events").replaceChildren(...trip.events.map((event) => {
    const button = element("button", {className: event.type, textContent: `${clockAt(trip, event.t).slice(0, 5)} ${EVENTS[event.type]}`});
    button.addEventListener("click", () => openTrip(trip, event.t - LEAD_SEC, true));
    return button;
  }));
  if (!trip.events.length) {
    $("events").append(element("span", {className: "muted", textContent: trip.indexed ? "這趟沒有事件" : "正在整理這趟的事件"}));
  }

  $("cameras").replaceChildren(...CAMERAS.map(({id, label}) => {
    const recorded = trip.segments.some((s) => s.cameras.includes(id));
    const button = element("button", {textContent: recorded ? label : `${label}（沒有影片）`});
    button.setAttribute("aria-pressed", id === camera);
    button.addEventListener("click", () => {
      const playing = !video.paused;
      camera = id;
      unload();
      seek(position, playing);
      renderViewer();
    });
    return button;
  }));

  const driving = vehicle === "drive";
  for (const id of ["back", "play", "forward", "seek", "signals", "load"]) $(id).disabled = driving;
  $("full").disabled = driving || !trip.segments.every((s, i) => s.t === i * SEGMENT_SEC && s.cameras.includes(camera));
  $("delete").disabled = driving || isRecording(trip);
  $("merge").textContent = driving ? "打到 P 檔後合成多鏡頭" : "合成多鏡頭影片";
  const label = CAMERAS.find((c) => c.id === camera).label;
  $("full-summary").textContent = `整趟行程（${label}約 ${size(camera, trip.duration)}）`;
  renderPosition();
  renderClip();
}

function renderJobs() {
  const percent = (job) => job.progress ? `，已完成 ${Math.round(100 * job.progress)}%` : "";
  const status = {
    queued: (job) => (vehicle === "drive" ? "打到 P 檔後繼續" : "排隊中") + percent(job),
    working: (job) => `合成中${percent(job)}`,
    failed: () => "合成失敗，原始影片可能已經刪除",
    done: () => "完成，打到 P 檔就能下載",
  };
  $("indexing").hidden = true;
  renderToolbar();
  $("list").replaceChildren(...[...jobs].reverse().map((job) => element("p", {className: "job"}, [
    job.name,
    job.status === "done" && vehicle !== "drive" ? element("a", {href: `/api/jobs/${job.id}/file`, download: "", textContent: "下載"})
      : element("span", {className: "muted", textContent: status[job.status](job)}),
  ])));
}

// ---- actions ----

function startDownload(url) {
  const link = element("a", {href: url, download: ""});
  document.body.append(link);
  link.click();
  link.remove();
}

async function run(button, action) {
  button.disabled = true;
  try {
    await action();
  } catch (error) {
    setMessage(error instanceof TypeError ? "連不上裝置，請再試一次。" : error.message);
  } finally {
    button.disabled = false;
    renderViewer();
  }
}

$("tabs").addEventListener("click", (event) => {
  if (!event.target.dataset.tab) return;
  tab = event.target.dataset.tab;
  selected = null;
  renderList();
});
$("search").addEventListener("input", renderList);
$("play").addEventListener("click", () => {
  if (!video.paused) {
    wantPlay = false;
    video.pause();
  } else {
    seek(position >= trip.duration - 1 ? 0 : position, true);
  }
});
$("back").addEventListener("click", () => seek(position - 10));
$("forward").addEventListener("click", () => seek(position + 10));
$("seek").addEventListener("input", () => drag(Number($("seek").value)));
$("seek").addEventListener("change", () => drop(Number($("seek").value)));
$("clip-earlier").addEventListener("click", () => {
  if (clip.end - clip.start + 5 <= MAX_CLIP_SEC) clip.start = Math.max(0, clip.start - 5);
  renderClip();
});
$("clip-later").addEventListener("click", () => {
  if (clip.end - clip.start + 5 <= MAX_CLIP_SEC) clip.end = Math.min(trip.duration, clip.end + 5);
  renderClip();
});
$("clip-start").addEventListener("click", () => {
  const start = Math.floor(position);
  if (start >= clip.end - 1) return selectClip(start);
  clip = {start, end: Math.min(clip.end, start + MAX_CLIP_SEC)};
  renderClip();
});
$("clip-end").addEventListener("click", () => {
  const end = Math.max(1, Math.min(trip.duration, Math.ceil(position)));
  clip = {start: end <= clip.start + 1 ? Math.max(0, end - CLIP_SEC) : Math.max(clip.start, end - MAX_CLIP_SEC), end};
  renderClip();
});
$("close").addEventListener("click", () => history.back());
addEventListener("popstate", closeViewer);
history.replaceState(null, "");
$("mark").addEventListener("click", async () => {
  const button = $("mark");
  button.disabled = true;
  try {
    await api("/api/mark", {});
    button.textContent = "已標記並保存";
    loadTrips().catch(() => {});
  } catch (error) {
    button.textContent = error instanceof TypeError ? "連不上裝置" : error.message;
  }
  setTimeout(() => {
    button.textContent = "標記此刻";
    button.disabled = false;
  }, 3000);
});
$("save").addEventListener("click", () => run($("save"), async () => {
  const saved = !$("save").classList.contains("on");
  await api(`/api/trips/${trip.id}/save`, {...clip, saved});
  setMessage(saved ? "已保存這段前後的完整影片，空間不足時會最後才刪除。" : "已取消保存。");
  await loadTrips();
}));
$("download").addEventListener("click", () => {
  setMessage("裝置正在準備檔案，下載會自動開始。");
  startDownload(`/api/trips/${trip.id}/clip/${downloadCamera()}?${new URLSearchParams(clip)}`);
});
$("full").addEventListener("click", () => {
  setMessage("開始下載。離開 P 檔會中斷。");
  startDownload(`/api/trips/${trip.id}/full/${camera}`);
});
$("evidence").addEventListener("click", () => startDownload(`/api/trips/${trip.id}/evidence.zip`));

function downloadLogs(name) {
  const seconds = Number($("logs-range").value);
  // a trip that is still recording can have become longer since the list was loaded
  const range = seconds ? {start: Math.max(0, trip.duration - seconds), end: trip.duration + SEGMENT_SEC} : clip;
  const recording = trip.segments.some((s) => s.recording && s.t < range.end);
  setMessage(`開始下載，裝置會邊整理邊傳。${recording ? "還在錄的這一分鐘只到現在為止。" : ""}離開 P 檔會中斷。`);
  startDownload(`/api/trips/${trip.id}/${name}.zip?${new URLSearchParams(range)}`);
}
for (const name of ["signals", "load"]) $(name).addEventListener("click", () => downloadLogs(name));

async function merge(button, range) {
  await run(button, async () => {
    await api(`/api/trips/${trip.id}/merge`, range);
    setMessage((vehicle === "drive" ? "已排入，打到 P 檔後開始。" : "已開始合成。")
      + "完成後可以在清單的「合成影片」下載。中途開走或熄火，下次打到 P 檔會接續。");
    await poll();
  });
}
$("merge").addEventListener("click", () => merge($("merge"), clip));
$("merge-full").addEventListener("click", () => merge($("merge-full"), {start: 0, end: trip.duration}));

// ---- delete ----

let deleting = [];

function confirmDelete(ids) {
  deleting = trips.filter((t) => ids.includes(t.id));
  const saved = deleting.filter((t) => t.segments.some((s) => s.saved)).length;
  const bytes = gigabytes(deleting.reduce((sum, t) => sum + t.bytes, 0));
  if (deleting.length === 1) {
    const [t] = deleting;
    $("confirm-title").textContent = "刪除這趟行程？";
    $("confirm-text").textContent = `${dayName(t.start)}${t.start === null ? "" : ` ${taiwan(t.start).time}`}，${tripTitle(t)}，約 ${bytes}。`
      + `${saved ? "裡面有保存的片段，也會一起刪除。" : ""}刪除後無法復原。`;
  } else {
    $("confirm-title").textContent = `刪除 ${deleting.length} 趟行程？`;
    $("confirm-text").textContent = `約 ${bytes}。${saved ? `其中 ${saved} 趟有保存的片段，也會一起刪除。` : ""}刪除後無法復原。`;
  }
  $("confirm-error").textContent = "";
  $("confirm").showModal();
}

$("select").addEventListener("click", () => {
  selected = new Set();
  renderList();
});
$("select-none").addEventListener("click", () => {
  selected = null;
  renderList();
});
$("delete-selected").addEventListener("click", () => confirmDelete([...selected]));
$("delete").addEventListener("click", () => confirmDelete([trip.id]));
$("confirm-cancel").addEventListener("click", () => $("confirm").close());
$("confirm-delete").addEventListener("click", async () => {
  const ids = deleting.map((t) => t.id);
  $("confirm-delete").disabled = true;
  try {
    await api("/api/trips/delete", {trips: ids});
    $("confirm").close();
    selected = null;
    if (trip && ids.includes(trip.id)) {
      unload();
      setTrip(null);
      if (document.body.classList.contains("viewing")) history.back();
    }
    await loadTrips();
  } catch (error) {
    $("confirm-error").textContent = error instanceof TypeError ? "連不上裝置，請再試一次。" : error.message;
  } finally {
    $("confirm-delete").disabled = false;
  }
});

// ---- vehicle state ----

async function poll() {
  let result;
  try {
    result = await api("/api/state");
  } catch {
    $("offline").hidden = false;
    return;
  }
  $("offline").hidden = true;
  jobs = result.jobs;
  $("merged-tab").hidden = jobs.length === 0;
  if (tab === "merged") renderList();
  if (result.state === vehicle) return;

  const before = vehicle;
  vehicle = result.state;
  $("driving").hidden = vehicle !== "drive";
  if (vehicle === "drive") {
    selected = null;
    dragging = null;
    $("screen").classList.remove("dragging");
    $("confirm").close();
    wantPlay = false;
    unload();
    showNotice("打到 P 檔就能播放");
  } else if (before === "drive" || before === null) {
    hideNotice();
    for (const [id, pictures] of previews) if (!pictures) previews.delete(id);  // try again
    if (trip) seek(position, false);
  }
  await loadTrips();
}

poll();
setInterval(() => { if (!document.hidden) poll(); }, 3000);
setInterval(() => { if (!document.hidden && vehicle !== "drive") loadTrips().catch(() => {}); }, 30000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });
