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
// another address opens in a small browser instead, that can be closed. It doesn't share the login, so it gets a ticket.
const standalone = navigator.standalone === true;

function startDownload(path) {
  const {files, ticket} = document.body.dataset;
  const link = element("a", standalone ? {href: `${files}/download?ticket=${ticket}#${path}`, target: "_blank"} : {href: path, download: ""});
  document.body.append(link);
  link.click();
  link.remove();
}
