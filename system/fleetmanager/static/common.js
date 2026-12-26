"use strict";

const $ = (id) => document.getElementById(id);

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

const errorText = (error) => error instanceof TypeError ? "連不上裝置，請確認手機和裝置在同一個網路。" : error.message;

// Opened with the icon on the home screen. iOS shows a downloaded file on top of everything then, without a way back. A page from
// another address opens in a small browser instead, that can be closed. It doesn't share the login, so it gets a ticket for this file.
const standalone = navigator.standalone === true;

// iOS may block a page that doesn't open right after the tap. That's why this can't wait for an answer, and makes the ticket itself.
function makeTicket(path) {
  const ticket = Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, "0")).join("");
  api("/api/tickets", {ticket, path}).catch(() => {});  // the small browser shows that it doesn't work
  return ticket;
}

function startDownload(path) {
  const link = element("a", standalone ? {href: `${document.body.dataset.files}/download#${makeTicket(path)}${path}`, target: "_blank"}
    : {href: path, download: ""});
  document.body.append(link);
  link.click();
  link.remove();
}

// ---- times and places ----

const EVENTS = {hard_brake: "重煞車", takeover: "接管", mark: "手動標記"};
const WEEKDAYS = "日一二三四五六";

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

const townName = (place) => place ? place.town : "";
