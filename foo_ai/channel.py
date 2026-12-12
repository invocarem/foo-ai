"""A command queue the phone can post to and the console program can read.

The service listens on one port and stores each command in a JSONL file. The
phone page is ``GET /``. The console program takes one line with ``GET /next``
when it is back at the prompt. An ``ask`` question is held in memory beside the
queue: the session publishes it with ``POST /ask``, the page draws it from
``GET /ask``, the phone answers with ``POST /answer``, and the session takes the
answer with ``GET /answer``. The service does not run the agent.
"""

from __future__ import annotations

import argparse
import hmac
import html
import json
import os
import queue
import secrets
import socket
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from foo_ai.config import user_config_path, valid_channel_token
from foo_ai.notify import https_context

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_SLOTS = 1
ANNOUNCE = "foo-ai-channel:"
MAX_TEXT = 16384
MAX_BODY = 65536
MAX_WAIT = 25
DEFAULT_WAIT = 25
MAX_LOG = 200
MAX_QUESTIONS = 3
MAX_OPTIONS = 4
MAX_LABEL = 64
MAX_NAME = 32
MAX_ID = 64
MAX_KNOWN = 200
PRESENCE_GRACE = 6.0
CONNECT_GRACE = 30.0
_ROLES = {"user", "assistant", "error"}
_PRESENCE = {"idle", "busy", "waiting"}
_LOOPBACK = {"127.0.0.1", "localhost", "::1"}

_PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>Foo AI</title>
<style>
  :root {
    color-scheme: light dark;
    --bg: #f4f2ec;
    --ink: #1c1b19;
    --muted: #6d675e;
    --line: #e3ded4;
    --user: #1f4b99;
    --user-ink: #fff;
    --bot: #fff;
    --bot-ink: #1c1b19;
    --error: #fde8e6;
    --error-ink: #8a241c;
    --field: #fff;
  }
  @media (prefers-color-scheme: dark) {
    :root {
      --bg: #141413;
      --ink: #f4f1ea;
      --muted: #a39c92;
      --line: #2e2c28;
      --user: #8eb0ff;
      --user-ink: #10141c;
      --bot: #262420;
      --bot-ink: #f4f1ea;
      --error: #3a2220;
      --error-ink: #ffc9c4;
      --field: #1e1d1b;
    }
  }
  * { box-sizing: border-box; }
  html, body { height: 100%; }
  body {
    margin: 0;
    font: 17px/1.4 system-ui, sans-serif;
    color: var(--ink);
    background: var(--bg);
  }
  .app {
    height: 100dvh;
    max-width: 40rem;
    margin: 0 auto;
    display: flex;
    flex-direction: column;
    padding: env(safe-area-inset-top) 0 env(safe-area-inset-bottom);
  }
  header {
    padding: 0.75rem 1rem;
    border-bottom: 1px solid var(--line);
  }
  .bar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 1rem;
  }
  h1 { font-size: 1.05rem; font-weight: 650; margin: 0; }
  #status { margin: 0.35rem 0 0; color: var(--muted); font-size: 0.8rem; min-height: 1.1em; }
  body[class*="presence-"] #status::before {
    content: "";
    display: inline-block;
    width: 0.55rem;
    height: 0.55rem;
    margin-right: 0.4rem;
    border-radius: 50%;
    background: var(--muted);
    vertical-align: 0.05em;
  }
  body.presence-idle #status::before { background: #2f8f4e; }
  body.presence-busy #status::before { background: #c48a12; }
  body.presence-waiting #status::before { background: #8e44ad; }
  body.presence-offline #status::before { background: #b5483d; }
  #show-token, button[type="submit"] {
    font: inherit;
    border: 0;
    border-radius: 999px;
    background: var(--ink);
    color: var(--bg);
  }
  #show-token { padding: 0.4rem 0.8rem; }
  #log {
    flex: 1;
    overflow: auto;
    display: flex;
    flex-direction: column;
    gap: 0.85rem;
    padding: 1rem;
  }
  #log:empty { display: none; }
  #empty {
    flex: 1;
    display: grid;
    place-items: center;
    margin: 0;
    padding: 1.5rem;
    text-align: center;
    color: var(--muted);
  }
  #log:not(:empty) + #empty { display: none; }
  article { max-width: 85%; display: flex; flex-direction: column; gap: 0.2rem; }
  article.user { margin-left: auto; align-items: flex-end; }
  article > span { font-size: 0.75rem; color: var(--muted); }
  article .body {
    margin: 0;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    padding: 0.65rem 0.85rem;
    border-radius: 1.1rem;
  }
  article.user .body { background: var(--user); color: var(--user-ink); border-bottom-right-radius: 0.35rem; }
  article.assistant .body { background: var(--bot); color: var(--bot-ink); border-bottom-left-radius: 0.35rem; white-space: normal; }
  article.error { max-width: 100%; }
  article.error .body { background: var(--error); color: var(--error-ink); }
  .body > :first-child { margin-top: 0; }
  .body > :last-child { margin-bottom: 0; }
  .body p { margin: 0 0 0.55rem; }
  .body h1, .body h2, .body h3, .body h4, .body h5, .body h6 { margin: 0.7rem 0 0.35rem; line-height: 1.25; }
  .body h1 { font-size: 1.15rem; }
  .body h2 { font-size: 1.1rem; }
  .body h3 { font-size: 1.02rem; }
  .body h4, .body h5, .body h6 { font-size: 0.95rem; color: var(--muted); }
  .body ul, .body ol { margin: 0 0 0.55rem; padding-left: 1.35rem; }
  .body li { margin: 0.15rem 0; }
  .body code { font: 0.85em ui-monospace, SFMono-Regular, Menlo, monospace; background: var(--line); border-radius: 0.35rem; padding: 0.05rem 0.3rem; }
  .body pre { margin: 0 0 0.55rem; padding: 0.6rem 0.7rem; background: var(--line); border-radius: 0.6rem; overflow-x: auto; }
  .body pre code { background: none; padding: 0; font-size: 0.82rem; line-height: 1.35; }
  .body blockquote { margin: 0 0 0.55rem; padding: 0.1rem 0 0.1rem 0.7rem; border-left: 3px solid var(--line); color: var(--muted); }
  .body hr { border: 0; border-top: 1px solid var(--line); margin: 0.7rem 0; }
  .body .scroll { overflow-x: auto; margin: 0 0 0.55rem; }
  .body table { border-collapse: collapse; font-size: 0.85rem; min-width: 100%; }
  .body th, .body td { border: 1px solid var(--line); padding: 0.3rem 0.5rem; text-align: left; vertical-align: top; }
  .body th { background: var(--line); font-weight: 600; }
  .body a { color: inherit; }
  #ask {
    margin: 0 1rem 0.6rem;
    padding: 0.7rem 0.85rem;
    border: 1px solid var(--line);
    border-radius: 1rem;
    background: var(--bot);
  }
  #ask[hidden] { display: none; }
  #ask .ask-head { margin: 0 0 0.4rem; font-size: 0.8rem; font-weight: 650; color: #8e44ad; }
  #ask .ask-done { margin: 0; color: var(--muted); }
  #ask .ask-question + .ask-question { margin-top: 0.7rem; }
  #ask .ask-header { margin: 0; font-size: 0.75rem; color: var(--muted); text-transform: uppercase; letter-spacing: 0.04em; }
  #ask .ask-text { margin: 0.15rem 0 0.45rem; }
  #ask .ask-options { display: flex; flex-direction: column; gap: 0.35rem; }
  #ask label { display: flex; flex-wrap: wrap; align-items: baseline; gap: 0.4rem; padding: 0.45rem 0.6rem; border: 1px solid var(--line); border-radius: 0.7rem; }
  #ask label input { width: auto; margin: 0; }
  #ask .ask-desc { flex-basis: 100%; color: var(--muted); font-size: 0.8rem; }
  #ask .ask-own { margin-top: 0.45rem; }
  #ask .ask-actions { display: flex; gap: 0.5rem; margin-top: 0.6rem; }
  #ask .ask-actions button { font: inherit; border: 0; border-radius: 999px; padding: 0.55rem 0.9rem; background: var(--ink); color: var(--bg); }
  #ask .ask-actions #ask-dismiss { background: transparent; color: var(--muted); border: 1px solid var(--line); }
  .notice { margin: 0; padding: 0.55rem 1rem 0; color: var(--muted); }
  form { padding: 0.75rem 1rem 0.9rem; }
  .token label span { display: block; margin-bottom: 0.25rem; color: var(--muted); font-size: 0.8rem; }
  body.ready:not(.token-open) .token { display: none; }
  input, select, textarea {
    width: 100%;
    font: inherit;
    color: inherit;
    background: var(--field);
    border: 1px solid var(--line);
    border-radius: 0.8rem;
    padding: 0.7rem 0.8rem;
  }
  .target { margin-bottom: 0.55rem; }
  .target label span { display: block; margin-bottom: 0.25rem; color: var(--muted); font-size: 0.8rem; }
  .composer { display: flex; align-items: flex-end; gap: 0.5rem; margin-top: 0.6rem; }
  textarea { resize: none; max-height: 8rem; min-height: 2.8rem; }
  button[type="submit"] { padding: 0.7rem 1rem; min-height: 2.8rem; }
</style>
</head>
<body class="token-open">
<div class="app">
<header>
<div class="bar">
<h1>Foo AI</h1>
<button type="button" id="show-token">Token</button>
</div>
<p id="status"></p>
</header>
<div id="log"></div>
<p id="empty">Lines from the session show up here.</p>
{notice}
<section id="ask" hidden></section>
<form method="post" action="/">
<div class="token">
<label><span>Token</span><input name="token" type="password" autocomplete="current-password"></label>
</div>
<div class="target">
<label><span>To</span><select name="to" id="to"></select></label>
</div>
<div class="composer">
<textarea name="text" rows="1" placeholder="the next prompt">{text}</textarea>
<button type="submit">Send</button>
</div>
</form>
</div>
<script>
const form = document.querySelector("form");
const tokenInput = form.elements.token;
const commandInput = form.elements.namedItem("text");
const targetInput = form.elements.namedItem("to");
const log = document.querySelector("#log");
const status = document.querySelector("#status");
const saved = "foo-ai-channel-token";
let since = 0;
let selected = "";
const stored = localStorage.getItem(saved);
if (stored) tokenInput.value = stored;
function currentToken() { return tokenInput.value.trim(); }
function remember() {
  const value = currentToken();
  if (value) localStorage.setItem(saved, value);
}
function showToken(open) {
  document.body.classList.toggle("token-open", open);
}
function setStatus(text) { status.textContent = text; }
function clearPresence() {
  document.body.classList.remove("presence-idle", "presence-busy", "presence-waiting", "presence-offline");
}
function optionText(client) {
  const base = !client.name
    ? "client (no name)"
    : client.label ? client.name + " · " + client.label : "client " + client.name;
  return client.state === "waiting" ? base + " · needs you" : base;
}
let rendered = null;
function renderTargets(list) {
  const signature = list
    .map((client) => client.name + "|" + client.label + "|" + client.state)
    .join(",");
  const names = list.map((client) => client.name);
  const keep = names.includes(selected) ? selected : (names[0] || "");
  if (signature !== rendered) {
    rendered = signature;
    targetInput.textContent = "";
    for (const client of list) {
      const option = document.createElement("option");
      option.value = client.name;
      option.textContent = optionText(client);
      targetInput.append(option);
    }
    const any = document.createElement("option");
    any.value = "";
    any.textContent = list.length ? "any client" : "no client is connected";
    targetInput.append(any);
  }
  targetInput.value = keep;
  if (keep !== selected) {
    selected = keep;
    log.textContent = "";
    hideAsk();
    since = 0;
  }
}
function setPresence(list) {
  const client = list.find((item) => item.name === selected);
  clearPresence();
  if (!client || client.state === "offline") {
    setStatus("Foo is not connected.");
    return;
  }
  document.body.classList.add("presence-" + client.state);
  let line = "Foo is waiting.";
  if (client.state === "busy") line = "Foo is working.";
  if (client.state === "waiting") line = "Foo needs you.";
  const queued = client.queued || 0;
  if (queued === 1) line += " 1 command is on the server.";
  else if (queued > 1) line += " " + queued + " commands are on the server.";
  setStatus(line);
}
function fit() {
  commandInput.style.height = "auto";
  commandInput.style.height = Math.min(commandInput.scrollHeight, 128) + "px";
}
function element(tag, text) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  return node;
}
function inlineNode(token) {
  if (token[0] === "`") return element("code", token.slice(1, -1));
  if (token.startsWith("**")) return element("strong", token.slice(2, -2));
  if (token.startsWith("__")) return element("strong", token.slice(2, -2));
  if (token.startsWith("~~")) return element("del", token.slice(2, -2));
  if (token[0] === "[") {
    const cut = token.indexOf("](");
    const text = token.slice(1, cut);
    const url = token.slice(cut + 2, -1);
    if (!/^(https?:\/\/|mailto:)/i.test(url)) return document.createTextNode(token);
    const link = element("a", text);
    link.href = url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    return link;
  }
  return element("em", token.slice(1, -1));
}
function appendInline(text, parent) {
  const pattern = /(\*\*[^*]+\*\*|__[^_]+__|\*[^*]+\*|_[^_]+_|`[^`]+`|~~[^~]+~~|\[[^\]]*\]\([^)\s]+\))/g;
  let at = 0;
  for (const found of text.matchAll(pattern)) {
    const before = found.index > 0 ? text[found.index - 1] : "";
    if (found[0][0] === "_" && /\w/.test(before)) continue;
    if (found.index > at) parent.append(document.createTextNode(text.slice(at, found.index)));
    parent.append(inlineNode(found[0]));
    at = found.index + found[0].length;
  }
  if (at < text.length) parent.append(document.createTextNode(text.slice(at)));
}
function tableCells(line) {
  const text = line.trim().replace(/^\|/, "").replace(/\|$/, "");
  const cells = [];
  let cell = "";
  let code = false;
  let escaped = false;
  for (const char of text) {
    if (escaped) {
      cell += char;
      escaped = false;
      continue;
    }
    if (char === "\\") {
      escaped = true;
      continue;
    }
    if (char === "`") code = !code;
    if (char === "|" && !code) {
      cells.push(cell.trim());
      cell = "";
      continue;
    }
    cell += char;
  }
  cells.push(cell.trim());
  return cells;
}
function separatorRow(line) {
  if (!line.includes("-")) return false;
  const cells = tableCells(line);
  return cells.length > 0 && cells.every((cell) => /^:?-+:?$/.test(cell));
}
function cellAlign(cell) {
  const left = cell.startsWith(":");
  const right = cell.endsWith(":");
  if (left && right) return "center";
  if (right) return "right";
  if (left) return "left";
  return "";
}
function appendTable(header, aligns, rows, parent) {
  const wrap = element("div");
  wrap.className = "scroll";
  const table = element("table");
  const head = element("thead");
  const headRow = element("tr");
  header.forEach((cell, index) => {
    const th = element("th");
    if (aligns[index]) th.style.textAlign = aligns[index];
    appendInline(cell, th);
    headRow.append(th);
  });
  head.append(headRow);
  table.append(head);
  if (rows.length) {
    const body = element("tbody");
    for (const row of rows) {
      const tr = element("tr");
      header.forEach((cell, index) => {
        const td = element("td");
        if (aligns[index]) td.style.textAlign = aligns[index];
        appendInline(row[index] || "", td);
        tr.append(td);
      });
      body.append(tr);
    }
    table.append(body);
  }
  wrap.append(table);
  parent.append(wrap);
}
function renderMarkdown(text, parent) {
  const lines = text.replace(/\r\n?/g, "\n").split("\n");
  let index = 0;
  let paragraph = [];
  const flush = () => {
    if (!paragraph.length) return;
    const node = element("p");
    paragraph.forEach((line, at) => {
      if (at) node.append(element("br"));
      appendInline(line, node);
    });
    parent.append(node);
    paragraph = [];
  };
  while (index < lines.length) {
    const line = lines[index];
    const trimmed = line.trim();
    if (trimmed === "") {
      flush();
      index += 1;
      continue;
    }
    if (trimmed.startsWith("```")) {
      flush();
      const block = [];
      index += 1;
      while (index < lines.length && !lines[index].trim().startsWith("```")) {
        block.push(lines[index]);
        index += 1;
      }
      index += 1;
      const pre = element("pre");
      pre.append(element("code", block.join("\n")));
      parent.append(pre);
      continue;
    }
    const heading = /^(#{1,6})\s+(.*)$/.exec(trimmed);
    if (heading) {
      flush();
      const node = element("h" + heading[1].length);
      appendInline(heading[2], node);
      parent.append(node);
      index += 1;
      continue;
    }
    if (/^(?:-\s*){3,}$|^(?:\*\s*){3,}$|^(?:_\s*){3,}$/.test(trimmed)) {
      flush();
      parent.append(element("hr"));
      index += 1;
      continue;
    }
    if (trimmed.includes("|") && index + 1 < lines.length && separatorRow(lines[index + 1])) {
      flush();
      const header = tableCells(trimmed);
      const aligns = tableCells(lines[index + 1]).map(cellAlign);
      const rows = [];
      index += 2;
      while (index < lines.length && lines[index].includes("|") && lines[index].trim() !== "") {
        rows.push(tableCells(lines[index]));
        index += 1;
      }
      appendTable(header, aligns, rows, parent);
      continue;
    }
    const bullet = /^[-*+]\s+(.*)$/.exec(trimmed);
    if (bullet) {
      flush();
      const list = element("ul");
      while (index < lines.length) {
        const item = /^[-*+]\s+(.*)$/.exec(lines[index].trim());
        if (!item) break;
        const entry = element("li");
        appendInline(item[1], entry);
        list.append(entry);
        index += 1;
      }
      parent.append(list);
      continue;
    }
    const numbered = /^\d{1,9}[.)]\s+(.*)$/.exec(trimmed);
    if (numbered) {
      flush();
      const list = element("ol");
      while (index < lines.length) {
        const item = /^\d{1,9}[.)]\s+(.*)$/.exec(lines[index].trim());
        if (!item) break;
        const entry = element("li");
        appendInline(item[1], entry);
        list.append(entry);
        index += 1;
      }
      parent.append(list);
      continue;
    }
    const quote = /^>\s?(.*)$/.exec(trimmed);
    if (quote) {
      flush();
      const quoted = [];
      while (index < lines.length) {
        const item = /^>\s?(.*)$/.exec(lines[index].trim());
        if (!item) break;
        quoted.push(item[1]);
        index += 1;
      }
      const block = element("blockquote");
      const node = element("p");
      quoted.forEach((text, at) => {
        if (at) node.append(element("br"));
        appendInline(text, node);
      });
      block.append(node);
      parent.append(block);
      continue;
    }
    paragraph.push(trimmed);
    index += 1;
  }
  flush();
}
function addEntry(entry) {
  since = entry.id;
  if ((entry.name || "") !== selected) return;
  const row = document.createElement("article");
  row.className = entry.role;
  const who = document.createElement("span");
  who.textContent = entry.role === "user" ? "You" : entry.role === "error" ? "Error" : "Foo";
  const body = document.createElement("div");
  body.className = "body";
  if (entry.role === "assistant") renderMarkdown(entry.text, body);
  else body.textContent = entry.text;
  row.append(who, body);
  log.appendChild(row);
  log.scrollTop = log.scrollHeight;
}
const askBox = document.querySelector("#ask");
let askShown = "";
function hideAsk() {
  if (askBox.hidden && askShown === "") return;
  askShown = "";
  askBox.textContent = "";
  askBox.hidden = true;
}
function askSignature(questions, answers) {
  const shape = questions
    .map((question) => question.id + "|" + question.header + "|" + question.question)
    .join(",");
  return (answers ? "answered|" : "open|") + shape;
}
function askQuestion(question, index) {
  const block = document.createElement("div");
  block.className = "ask-question";
  const header = element("p", question.header);
  header.className = "ask-header";
  const text = element("p", question.question);
  text.className = "ask-text";
  block.append(header, text);
  const options = document.createElement("div");
  options.className = "ask-options";
  (question.options || []).forEach((option) => {
    const label = document.createElement("label");
    const input = document.createElement("input");
    input.type = question.multiSelect ? "checkbox" : "radio";
    input.name = "ask-" + index;
    input.value = option.label;
    label.append(input, element("span", option.label));
    if (option.description) {
      const description = element("span", option.description);
      description.className = "ask-desc";
      label.append(description);
    }
    options.append(label);
  });
  block.append(options);
  const own = document.createElement("input");
  own.type = "text";
  own.className = "ask-own";
  own.placeholder = "your own answer";
  block.append(own);
  return block;
}
function renderAsk(questions, answers) {
  if (!questions.length) {
    hideAsk();
    return;
  }
  const signature = askSignature(questions, answers);
  if (signature === askShown) return;
  if (askBox.contains(document.activeElement)) return;
  askShown = signature;
  askBox.textContent = "";
  const head = element("p", "Foo needs you.");
  head.className = "ask-head";
  askBox.append(head);
  if (answers) {
    const done = element("p", "Answered. Waiting for Foo to take it.");
    done.className = "ask-done";
    askBox.append(done);
  } else {
    questions.forEach((question, index) => askBox.append(askQuestion(question, index)));
    const actions = document.createElement("div");
    actions.className = "ask-actions";
    const send = element("button", "Send answer");
    send.type = "button";
    send.addEventListener("click", () => sendAnswer(questions, false));
    const dismiss = element("button", "Dismiss");
    dismiss.type = "button";
    dismiss.id = "ask-dismiss";
    dismiss.addEventListener("click", () => sendAnswer(questions, true));
    actions.append(send, dismiss);
    askBox.append(actions);
  }
  askBox.hidden = false;
}
async function sendAnswer(questions, dismissed) {
  const value = currentToken();
  const answers = [];
  if (!dismissed) {
    const blocks = Array.from(askBox.querySelectorAll(".ask-question"));
    blocks.forEach((block, index) => {
      const question = questions[index];
      if (!question) return;
      const own = block.querySelector(".ask-own").value.trim();
      const picked = Array.from(block.querySelectorAll("input"))
        .filter((input) => input.checked)
        .map((input) => input.value);
      const selected = own ? (question.multiSelect ? picked.concat([own]) : [own]) : picked;
      if (selected.length) answers.push({id: question.id, selected: selected});
    });
    if (!answers.length) {
      showNotice("Pick an answer, or dismiss.");
      return;
    }
  }
  let response;
  try {
    response = await fetch("/answer", {
      method: "POST",
      headers: {"Content-Type": "application/json", Authorization: "Bearer " + value},
      body: JSON.stringify({name: selected, answers: answers}),
    });
  } catch (err) {
    showNotice("The channel server did not answer.");
    return;
  }
  if (response.ok) {
    showNotice(dismissed ? "Dismissed." : "Answered.");
    askShown = "";
    pull();
    return;
  }
  if (response.status === 401) showToken(true);
  let message = "unauthorized";
  try {
    const body = await response.json();
    if (body.error) message = body.error;
  } catch (err) {}
  showNotice(message);
}
async function pullAsk(value) {
  let response;
  try {
    response = await fetch("/ask?name=" + encodeURIComponent(selected), {
      headers: {Authorization: "Bearer " + value},
      cache: "no-store",
    });
  } catch (err) {
    return;
  }
  if (response.status === 204) {
    hideAsk();
    return;
  }
  if (!response.ok) return;
  const body = await response.json();
  renderAsk(body.questions || [], body.answers);
}
async function pull() {
  const value = currentToken();
  if (value.length < 16) {
    showToken(true);
    clearPresence();
    hideAsk();
    setStatus("Paste the channel token.");
    return;
  }
  let response;
  try {
    response = await fetch("/log?since=" + since, {
      headers: {Authorization: "Bearer " + value},
      cache: "no-store",
    });
  } catch (err) {
    clearPresence();
    setStatus("The channel server did not answer.");
    return;
  }
  if (response.status === 401) {
    showToken(true);
    clearPresence();
    hideAsk();
    setStatus("The token was refused.");
    return;
  }
  if (!response.ok) return;
  if (document.activeElement !== tokenInput) showToken(false);
  const body = await response.json();
  (body.entries || []).forEach(addEntry);
  let presence;
  try {
    presence = await fetch("/presence", {
      headers: {Authorization: "Bearer " + value},
      cache: "no-store",
    });
  } catch (err) {
    clearPresence();
    setStatus("The channel server did not answer.");
    return;
  }
  if (!presence.ok) return;
  const report = await presence.json();
  const clients = report.clients || [];
  renderTargets(clients);
  setPresence(clients);
  await pullAsk(value);
}
function showNotice(message) {
  let note = document.querySelector(".notice");
  if (!note) {
    note = document.createElement("p");
    note.className = "notice";
    form.before(note);
  }
  note.textContent = message;
}
document.querySelector("#show-token").addEventListener("click", () => {
  showToken(true);
  tokenInput.focus();
});
tokenInput.addEventListener("change", remember);
commandInput.addEventListener("input", fit);
commandInput.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    form.requestSubmit();
  }
});
form.addEventListener("submit", async (event) => {
  event.preventDefault();
  remember();
  const value = currentToken();
  const command = commandInput.value;
  let response;
  try {
    response = await fetch("/", {
      method: "POST",
      headers: {"Content-Type": "application/json", Authorization: "Bearer " + value},
      body: JSON.stringify({text: command, to: selected}),
    });
  } catch (err) {
    showNotice("The channel server did not answer.");
    return;
  }
  if (response.ok) {
    commandInput.value = "";
    fit();
    showNotice("Sent.");
    pull();
    return;
  }
  if (response.status === 401) showToken(true);
  let message = "unauthorized";
  try {
    const body = await response.json();
    if (body.error) message = body.error;
  } catch (err) {}
  showNotice(message);
});
targetInput.addEventListener("change", () => {
  selected = targetInput.value;
  log.textContent = "";
  hideAsk();
  since = 0;
  pull();
});
document.body.classList.add("ready");
if (currentToken().length < 16) showToken(true);
fit();
pull();
setInterval(pull, 2000);
</script>
</body>
</html>
"""


class ChannelError(Exception):
    """The service did not return a command. The text is safe to show."""


class _RefuseRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect would carry the token to another host. Fail instead."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ChannelError(f"HTTP {code}")


def valid_channel_url(url: str) -> bool:
    """An http or https URL that names a host and carries no user or password."""
    try:
        parsed = urllib.parse.urlparse(url.strip())
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    return True


def default_channel_file() -> Path:
    """``channel.jsonl`` beside the settings file in the user's config directory."""
    return user_config_path().parent / "channel.jsonl"


def log_path(queue: Path) -> Path:
    """The transcript beside a queue file: ``channel.jsonl`` keeps ``channel-log.jsonl``."""
    return queue.with_name(queue.stem + "-log.jsonl")


def names_path(queue: Path) -> Path:
    """The client id to name map beside a queue file."""
    return queue.with_name(queue.stem + "-names.json")


def channel_id(workspace: Path | None) -> str:
    """The id this workspace keeps, made in ``.foo-ai/channel-id`` the first time.

    The id is what owns a name, so the service hands this workspace the same
    name back after a restart or a dropped lease. A run without a workspace
    takes a fresh id that lives only as long as the process.
    """
    if workspace is None:
        return secrets.token_hex(16)
    path = workspace / ".foo-ai" / "channel-id"
    try:
        text = path.read_text(encoding="utf-8").strip()
    except (FileNotFoundError, OSError):
        text = ""
    if 0 < len(text) <= MAX_ID and not any(character.isspace() for character in text):
        return text
    fresh = secrets.token_hex(16)
    try:
        _replace(path, fresh + "\n")
    except OSError:
        pass
    return fresh


def channel_label(workspace: Path | None) -> str:
    """What the page shows beside a name: the workspace folder and this computer."""
    if workspace is None:
        return socket.gethostname()
    return f"{Path(workspace).name}@{socket.gethostname()}"


def _authorized(presented: str, token: str) -> bool:
    """Constant-time compare for two tokens of equal length."""
    left = presented.encode("utf-8")
    right = token.encode("utf-8")
    if len(left) != len(right):
        return False
    return hmac.compare_digest(left, right)


def _bearer(header: str) -> str:
    """The token after ``Bearer``, or an empty string when the header is absent."""
    scheme, _, rest = header.partition(" ")
    if scheme.lower() != "bearer" or not rest:
        return ""
    return rest.strip()


def _media_type(header: str) -> str:
    return header.split(";", 1)[0].strip().lower()


def render_page(notice: str = "", text: str = "") -> str:
    """The phone page. The token is never written into it."""
    block = f'<p class="notice">{html.escape(notice)}</p>' if notice else ""
    # The style block has its own braces, so this is a plain replacement.
    return _PAGE.replace("{notice}", block, 1).replace("{text}", html.escape(text), 1)


class CommandQueue:
    """The JSONL file: append a command, or take the oldest one for a name.

    One lock covers the file and the wait, so a blocked take wakes when a
    command is appended. A line that is not a JSON object with a string
    ``text`` is ignored and left out of the next write. ``to`` names the client
    the line is for; a line with no ``to`` is for whichever client asks first.
    """

    def __init__(self, path: Path):
        self.path = path
        self._waiting = threading.Condition()

    def append(self, text: str, to: str = "") -> None:
        with self._waiting:
            items = self._load()
            items.append({"text": text, "to": to})
            self._store(items)
            self._waiting.notify_all()

    def pop(self, wait: float, name: str = "") -> str | None:
        """The oldest command for ``name``, or ``None`` when the wait ends without one."""
        deadline = time.monotonic() + wait
        with self._waiting:
            while True:
                items = self._load()
                for index, item in enumerate(items):
                    if item["to"] in {"", name}:
                        text = items.pop(index)["text"]
                        self._store(items)
                        return text
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._waiting.wait(timeout=remaining)

    def pending(self, name: str | None = None) -> int:
        """How many commands are waiting, or how many ``name`` would take."""
        with self._waiting:
            items = self._load()
            if name is None:
                return len(items)
            return sum(1 for item in items if item["to"] in {"", name})

    def _load(self) -> list[dict]:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        items: list[dict] = []
        for line in raw.splitlines():
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(value, dict) or not isinstance(value.get("text"), str):
                continue
            text = value["text"].strip()
            if not text:
                continue
            to = value.get("to")
            items.append({"text": text, "to": to.strip() if isinstance(to, str) else ""})
        return items

    def _store(self, items: list[dict]) -> None:
        text = "".join(
            json.dumps({"text": item["text"], "to": item["to"]}, ensure_ascii=False) + "\n"
            for item in items
        )
        _replace(self.path, text)


def _replace(path: Path, text: str) -> None:
    """Write ``text`` by replacing a temporary file in the same directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        "w",
        encoding="utf-8",
        newline="\n",
        dir=path.parent,
        prefix=f"{path.name}.",
        suffix=".tmp",
        delete=False,
    )
    try:
        with handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if os.name != "nt":
            os.chmod(handle.name, 0o600)
        os.replace(handle.name, path)
    except OSError:
        try:
            os.unlink(handle.name)
        except OSError:
            pass
        raise
    if os.name != "nt":
        os.chmod(path, 0o600)


class Transcript:
    """The turns the console program has run, newest 200 entries."""

    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()

    def append(self, role: str, text: str, name: str = "") -> int:
        with self._lock:
            entries = self._load()
            ident = entries[-1]["id"] + 1 if entries else 1
            entries.append({"id": ident, "role": role, "text": text, "name": name})
            if len(entries) > MAX_LOG:
                entries = entries[-MAX_LOG:]
            self._store(entries)
            return ident

    def after(self, since: int) -> list[dict]:
        with self._lock:
            return [item for item in self._load() if item["id"] > since]

    def _load(self) -> list[dict]:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        entries: list[dict] = []
        for line in raw.splitlines():
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if (
                isinstance(value, dict)
                and isinstance(value.get("id"), int)
                and not isinstance(value.get("id"), bool)
                and value.get("role") in _ROLES
                and isinstance(value.get("text"), str)
                and value["text"].strip()
            ):
                entries.append(
                    {
                        "id": value["id"],
                        "role": value["role"],
                        "text": value["text"].strip(),
                        "name": value["name"].strip() if isinstance(value.get("name"), str) else "",
                    }
                )
        return entries

    def _store(self, entries: list[dict]) -> None:
        text = "".join(
            json.dumps(item, ensure_ascii=False) + "\n" for item in entries
        )
        _replace(self.path, text)


class Asks:
    """The question a session is blocked on, and the answer the phone posted.

    This lives in memory, unlike the queue and the transcript: a question is
    worth nothing once the turn that asked it has moved on, and a service
    restart ends that turn anyway.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._open: dict[str, dict] = {}

    def put(self, name: str, questions: list[dict]) -> None:
        """Hold the questions this session waits on, replacing an earlier set."""
        with self._lock:
            self._open[name] = {
                "questions": questions,
                "answers": None,
                "event": threading.Event(),
            }

    def read(self, name: str) -> dict | None:
        """What the page shows: the questions, and the answer once one is posted."""
        with self._lock:
            held = self._open.get(name)
            if held is None:
                return None
            return {"questions": held["questions"], "answers": held["answers"]}

    def answer(self, name: str, answers: list[dict]) -> bool:
        """Take the phone's answer. ``False`` when nothing waits on that name."""
        with self._lock:
            held = self._open.get(name)
            if held is None:
                return False
            held["answers"] = answers
            held["event"].set()
            return True

    def take(self, name: str, wait: int) -> list[dict] | None:
        """Wait for the answer, then remove the question. ``None`` when the wait ends."""
        with self._lock:
            held = self._open.get(name)
            if held is None:
                return None
            event = held["event"]
        if not event.wait(wait):
            return None
        with self._lock:
            held = self._open.pop(name, None)
        if held is None:
            return None
        return held["answers"]

    def drop(self, name: str) -> None:
        """Forget the question a name was waiting on, answered or not."""
        with self._lock:
            self._open.pop(name, None)


class Clients:
    """The names the service has handed out, and which client holds each one.

    A client id is what owns a name: ``connect`` hands a client the name it had
    before when that name is free, and the lowest free slot otherwise, while
    ``note`` refuses a name another client holds, so two console programs can
    never answer to one name. The id-to-name map is written beside the queue, so
    a restart of the service gives each workspace its name back. ``note`` keeps
    a name's state until ``ttl`` seconds after the clock ``now``, and a name
    with no live lease is free. The empty name is the anonymous client an older
    console program uses, and it never takes a slot.
    """

    def __init__(self, slots: int = DEFAULT_SLOTS, names: Path | None = None, now=None):
        self.slots = slots
        self.names = names
        self._now = time.monotonic if now is None else now
        self._lock = threading.Lock()
        self._held: dict[str, dict] = {}
        self._known: dict[str, str] = self._load()

    def connect(self, client_id: str, label: str, ttl: float) -> str | None:
        """The name this client had, or the lowest free one, or ``None`` when full."""
        with self._lock:
            self._expire()
            remembered = self._known.get(client_id)
            if remembered is not None and self._is_free(remembered, client_id):
                name = remembered
            else:
                name = self._lowest_free()
            if name is None:
                return None
            self._held[name] = {
                "id": client_id,
                "label": label,
                "state": "idle",
                "until": self._now() + ttl,
            }
            self._remember(client_id, name)
            return name

    def note(
        self,
        name: str,
        client_id: str,
        state: str,
        ttl: float,
        label: str | None = None,
    ) -> bool:
        """Record a state, or answer ``False`` when another client holds the name."""
        if state not in _PRESENCE:
            return False
        with self._lock:
            entry = self._held.get(name)
            if entry is not None and entry["id"] != client_id:
                return False
            if entry is None:
                entry = {"id": client_id, "label": "", "state": state, "until": 0.0}
                self._held[name] = entry
                self._remember(client_id, name)
            if label is not None:
                entry["label"] = label
            entry["state"] = state
            entry["until"] = self._now() + ttl
            return True

    def release(self, name: str, client_id: str) -> bool:
        """Give a name back, answering whether this client was the one holding it."""
        with self._lock:
            self._expire()
            entry = self._held.get(name)
            if entry is None or entry["id"] != client_id:
                return False
            del self._held[name]
            return True

    def update(self, name: str, client_id: str, label: str | None) -> bool:
        """Give a held name another owner, keeping the slot the phone shows.

        The name is never free here, so no other program can take it while the
        owner changes, and the page keeps the name it already lists. The new id
        remembers the name from now on, so a later launch of that workspace gets
        it back; the old id keeps its own memory of it. ``False`` when the name
        is not held, which is what a service restart leaves behind.
        """
        with self._lock:
            self._expire()
            entry = self._held.get(name)
            if entry is None:
                return False
            entry["id"] = client_id
            if label is not None:
                entry["label"] = label
            entry["until"] = self._now() + PRESENCE_GRACE
            self._remember(client_id, name)
            return True

    def owner(self, name: str) -> str | None:
        """The client id holding ``name``, or ``None`` when nobody does."""
        with self._lock:
            self._expire()
            entry = self._held.get(name)
            return None if entry is None else entry["id"]

    def state(self, name: str) -> str:
        with self._lock:
            self._expire()
            entry = self._held.get(name)
            return entry["state"] if entry is not None else "offline"

    def report(self) -> list[dict]:
        """Every name the service still hears from, slots first and in order."""
        with self._lock:
            self._expire()
            names = sorted(self._held, key=_name_order)
            return [
                {
                    "name": name,
                    "label": self._held[name]["label"],
                    "state": self._held[name]["state"],
                }
                for name in names
            ]

    def _expire(self) -> None:
        now = self._now()
        for name in [name for name, entry in self._held.items() if entry["until"] <= now]:
            del self._held[name]

    def _is_free(self, name: str, client_id: str) -> bool:
        entry = self._held.get(name)
        return entry is None or entry["id"] == client_id

    def _lowest_free(self) -> str | None:
        for number in range(1, self.slots + 1):
            name = str(number)
            if name not in self._held:
                return name
        return None

    def _remember(self, client_id: str, name: str) -> None:
        if client_id == "":
            return
        others = [key for key, value in self._known.items() if value == name and key != client_id]
        if self._known.get(client_id) == name and not others:
            return
        for key in others:
            del self._known[key]
        self._known[client_id] = name
        while len(self._known) > MAX_KNOWN:
            self._known.pop(next(iter(self._known)))
        self._save()

    def _load(self) -> dict[str, str]:
        if self.names is None:
            return {}
        try:
            raw = self.names.read_text(encoding="utf-8")
        except (FileNotFoundError, OSError):
            return {}
        try:
            value = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        if not isinstance(value, dict):
            return {}
        return {
            client_id: name
            for client_id, name in value.items()
            if isinstance(client_id, str)
            and isinstance(name, str)
            and name.isdigit()
            and 1 <= int(name) <= self.slots
        }

    def _save(self) -> None:
        if self.names is None:
            return
        try:
            _replace(self.names, json.dumps(self._known, ensure_ascii=False) + "\n")
        except OSError:
            pass


def _name_order(name: str) -> tuple[int, int | str]:
    """Slots in numeric order, then the anonymous name."""
    return (0, int(name)) if name.isdigit() else (1, name)


class ChannelHandler(BaseHTTPRequestHandler):
    """The phone page, the form, and ``GET /next``."""

    server: ChannelServer

    def log_message(self, format: str, *args) -> None:
        """The service does not log requests."""

    def do_GET(self) -> None:
        path, query = _split(self.path)
        if path == "/":
            notice = "Sent." if query.get("sent") == ["1"] else ""
            self._html(200, render_page(notice))
            return
        if path == "/next":
            self._next(query)
            return
        if path == "/log":
            self._log(query)
            return
        if path == "/presence":
            self._presence()
            return
        if path == "/ask":
            self._ask(query)
            return
        if path == "/answer":
            self._answer(query)
            return
        self._json(404, {"error": "not found"})

    def do_POST(self) -> None:
        path, _query = _split(self.path)
        if path == "/connect":
            self._connect()
            return
        if path == "/release":
            self._release()
            return
        if path == "/log":
            self._post_log()
            return
        if path == "/presence":
            self._post_presence()
            return
        if path == "/ask":
            self._post_ask()
            return
        if path == "/answer":
            self._post_answer()
            return
        if path == "/update":
            self._post_update()
            return
        if path != "/":
            self._json(404, {"error": "not found"})
            return
        body = self._body()
        if body is None:
            self._fail(400, "the body is too large", "")
            return
        kind = _media_type(self.headers.get("Content-Type", ""))
        if kind == "application/json":
            self._post_json(body)
            return
        if kind == "application/x-www-form-urlencoded":
            self._post_form(body)
            return
        self._json(400, {"error": "expected a JSON object or a form"})

    def _next(self, query: dict[str, list[str]]) -> None:
        if not _authorized(_bearer(self.headers.get("Authorization", "")), self.server.token):
            self._json(401, {"error": "unauthorized"})
            return
        wait = _wait(query)
        if wait is None:
            self._json(400, {"error": "wait must be an integer from 0 to 25"})
            return
        name = _name(query.get("name"))
        if name is None or not self._slot(name):
            self._json(400, {"error": "name must be a slot"})
            return
        client_id = _client_id(query.get("id"))
        if client_id is None:
            self._json(400, {"error": "id must be a string"})
            return
        claimed = self.server.clients.note(
            name, client_id, "idle", wait + PRESENCE_GRACE, _query_label(query)
        )
        if not claimed:
            self._json(409, {"error": "name is held by another client"})
            return
        text = self.server.queue.pop(wait, name)
        if text is None:
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self._json(200, {"text": text})

    def _post_json(self, body: bytes) -> None:
        if not _authorized(_bearer(self.headers.get("Authorization", "")), self.server.token):
            self._json(401, {"error": "unauthorized"})
            return
        command, to, error = _command_json(body)
        if error:
            self._json(400, {"error": error})
            return
        self.server.queue.append(command, to)
        self._json(200, {"ok": True})

    def _log(self, query: dict[str, list[str]]) -> None:
        if not _authorized(_bearer(self.headers.get("Authorization", "")), self.server.token):
            self._json(401, {"error": "unauthorized"})
            return
        since = _since(query)
        if since is None:
            self._json(400, {"error": "since must be an integer from 0 up"})
            return
        self._json(200, {"entries": self.server.transcript.after(since)})

    def _post_log(self) -> None:
        if not _authorized(_bearer(self.headers.get("Authorization", "")), self.server.token):
            self._json(401, {"error": "unauthorized"})
            return
        body = self._body()
        if body is None:
            self._json(400, {"error": "the body is too large"})
            return
        if _media_type(self.headers.get("Content-Type", "")) != "application/json":
            self._json(400, {"error": "expected a JSON object or a form"})
            return
        role, text, name, error = _entry_json(body)
        if error:
            self._json(400, {"error": error})
            return
        ident = self.server.transcript.append(role, text, name)
        self._json(200, {"ok": True, "id": ident})

    def _presence(self) -> None:
        if not _authorized(_bearer(self.headers.get("Authorization", "")), self.server.token):
            self._json(401, {"error": "unauthorized"})
            return
        entries = [
            {**entry, "queued": self.server.queue.pending(entry["name"])}
            for entry in self.server.clients.report()
        ]
        self._json(200, {"clients": entries, "queued": self.server.queue.pending()})

    def _post_presence(self) -> None:
        if not _authorized(_bearer(self.headers.get("Authorization", "")), self.server.token):
            self._json(401, {"error": "unauthorized"})
            return
        body = self._body()
        if body is None:
            self._json(400, {"error": "the body is too large"})
            return
        if _media_type(self.headers.get("Content-Type", "")) != "application/json":
            self._json(400, {"error": "expected a JSON object or a form"})
            return
        state, name, client_id, label, error = _presence_json(body)
        if error:
            self._json(400, {"error": error})
            return
        if not self._slot(name):
            self._json(400, {"error": "name must be a slot"})
            return
        claimed = self.server.clients.note(name, client_id, state, PRESENCE_GRACE, label)
        if not claimed:
            self._json(409, {"error": "name is held by another client"})
            return
        self._json(200, {"ok": True})

    def _ask(self, query: dict[str, list[str]]) -> None:
        """The question a session is blocked on, as the page draws it."""
        if not _authorized(_bearer(self.headers.get("Authorization", "")), self.server.token):
            self._json(401, {"error": "unauthorized"})
            return
        name = _name(query.get("name"))
        if name is None or not self._slot(name):
            self._json(400, {"error": "name must be a slot"})
            return
        held = self.server.asks.read(name)
        if held is None:
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self._json(200, held)

    def _answer(self, query: dict[str, list[str]]) -> None:
        """The session takes the phone's answer; taking removes the question."""
        if not _authorized(_bearer(self.headers.get("Authorization", "")), self.server.token):
            self._json(401, {"error": "unauthorized"})
            return
        wait = _wait(query)
        if wait is None:
            self._json(400, {"error": "wait must be an integer from 0 to 25"})
            return
        name = _name(query.get("name"))
        if name is None or not self._slot(name):
            self._json(400, {"error": "name must be a slot"})
            return
        answers = self.server.asks.take(name, wait)
        if answers is None:
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self._json(200, {"answers": answers})

    def _post_ask(self) -> None:
        """A session publishes the questions it is waiting on, or clears them."""
        if not _authorized(_bearer(self.headers.get("Authorization", "")), self.server.token):
            self._json(401, {"error": "unauthorized"})
            return
        body = self._body()
        if body is None:
            self._json(400, {"error": "the body is too large"})
            return
        if _media_type(self.headers.get("Content-Type", "")) != "application/json":
            self._json(400, {"error": "expected a JSON object or a form"})
            return
        name, client_id, label, questions, error = _ask_json(body)
        if error:
            self._json(400, {"error": error})
            return
        if not self._slot(name):
            self._json(400, {"error": "name must be a slot"})
            return
        if not questions:
            self.server.asks.drop(name)
            self._json(200, {"ok": True})
            return
        claimed = self.server.clients.note(name, client_id, "waiting", PRESENCE_GRACE, label)
        if not claimed:
            self._json(409, {"error": "name is held by another client"})
            return
        self.server.asks.put(name, questions)
        self._json(200, {"ok": True})

    def _post_answer(self) -> None:
        """The phone answers the question a session is waiting on."""
        if not _authorized(_bearer(self.headers.get("Authorization", "")), self.server.token):
            self._json(401, {"error": "unauthorized"})
            return
        body = self._body()
        if body is None:
            self._json(400, {"error": "the body is too large"})
            return
        if _media_type(self.headers.get("Content-Type", "")) != "application/json":
            self._json(400, {"error": "expected a JSON object or a form"})
            return
        name, answers, error = _answer_json(body)
        if error:
            self._json(400, {"error": error})
            return
        if not self._slot(name):
            self._json(400, {"error": "name must be a slot"})
            return
        if not self.server.asks.answer(name, answers):
            self._json(409, {"error": "no question is waiting"})
            return
        self._json(200, {"ok": True})

    def _connect(self) -> None:
        """Hand this client the name it had, or the lowest free one."""
        if not _authorized(_bearer(self.headers.get("Authorization", "")), self.server.token):
            self._json(401, {"error": "unauthorized"})
            return
        body = self._body()
        if body is None:
            self._json(400, {"error": "the body is too large"})
            return
        if _media_type(self.headers.get("Content-Type", "")) != "application/json":
            self._json(400, {"error": "expected a JSON object or a form"})
            return
        client_id, label, error = _connect_json(body)
        if error:
            self._json(400, {"error": error})
            return
        name = self.server.clients.connect(client_id, label, CONNECT_GRACE)
        if name is None:
            self._json(409, {"error": "no free name"})
            return
        self._json(200, {"name": name, "label": label})

    def _release(self) -> None:
        """Take a name back, so another console program can take the slot."""
        if not _authorized(_bearer(self.headers.get("Authorization", "")), self.server.token):
            self._json(401, {"error": "unauthorized"})
            return
        body = self._body()
        if body is None:
            self._json(400, {"error": "the body is too large"})
            return
        if _media_type(self.headers.get("Content-Type", "")) != "application/json":
            self._json(400, {"error": "expected a JSON object or a form"})
            return
        name, client_id, error = _release_json(body)
        if error:
            self._json(400, {"error": error})
            return
        owner = self.server.clients.owner(name)
        if owner is None:
            self._json(400, {"error": "name is not connected"})
            return
        if owner != client_id:
            self._json(409, {"error": "name is held by another client"})
            return
        self.server.clients.release(name, client_id)
        self.server.asks.drop(name)
        self._json(200, {"ok": True})

    def _post_update(self) -> None:
        """Point a held name at another identity, keeping the name.

        The id that holds the name now is what authorises the change, so a
        second client cannot claim a slot that is already answered for. The
        name is not freed at any point, so the page never loses the session.
        """
        if not _authorized(_bearer(self.headers.get("Authorization", "")), self.server.token):
            self._json(401, {"error": "unauthorized"})
            return
        body = self._body()
        if body is None:
            self._json(400, {"error": "the body is too large"})
            return
        if _media_type(self.headers.get("Content-Type", "")) != "application/json":
            self._json(400, {"error": "expected a JSON object or a form"})
            return
        name, client_id, new_id, label, error = _update_json(body)
        if error:
            self._json(400, {"error": error})
            return
        if not self._slot(name):
            self._json(400, {"error": "name must be a slot"})
            return
        owner = self.server.clients.owner(name)
        if owner is None:
            self._json(400, {"error": "name is not connected"})
            return
        if owner != client_id:
            self._json(409, {"error": "name is held by another client"})
            return
        self.server.clients.update(name, new_id, label)
        self._json(200, {"ok": True, "name": name})

    def _slot(self, name: str) -> bool:
        """A name the service hands out, or the anonymous one."""
        if name == "":
            return True
        return name.isdigit() and 1 <= int(name) <= self.server.clients.slots

    def _post_form(self, body: bytes) -> None:
        try:
            fields = urllib.parse.parse_qs(body.decode("utf-8"), keep_blank_values=True)
        except UnicodeError:
            self._html(400, render_page("expected a JSON object or a form"))
            return
        token = (fields.get("token") or [""])[0].strip()
        text = (fields.get("text") or [""])[0]
        if not _authorized(token, self.server.token):
            self._html(401, render_page("unauthorized", text))
            return
        command, error = _command_text(text)
        if error:
            self._html(400, render_page(error, text))
            return
        to, to_error = _to_text((fields.get("to") or [""])[0])
        if to_error:
            self._html(400, render_page(to_error, text))
            return
        self.server.queue.append(command, to)
        self.send_response(303)
        self.send_header("Location", "/?sent=1")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _fail(self, status: int, error: str, text: str) -> None:
        kind = _media_type(self.headers.get("Content-Type", ""))
        if kind == "application/x-www-form-urlencoded":
            self._html(status, render_page(error, text))
            return
        self._json(status, {"error": error})

    def _body(self) -> bytes | None:
        """The request body, or ``None`` when it is larger than the limit."""
        raw = self.headers.get("Content-Length")
        if raw is None:
            body = self.rfile.read(MAX_BODY + 1)
            return None if len(body) > MAX_BODY else body
        try:
            length = int(raw)
        except ValueError:
            return b""
        if length < 0 or length > MAX_BODY:
            return None
        return self.rfile.read(length)

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _html(self, status: int, page: str) -> None:
        body = page.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


class ChannelServer(ThreadingHTTPServer):
    """The queue and the token, beside the listening socket."""

    daemon_threads = True

    def __init__(
        self,
        address: tuple[str, int],
        token: str,
        commands: CommandQueue,
        transcript: Transcript | None = None,
        slots: int = DEFAULT_SLOTS,
    ):
        super().__init__(address, ChannelHandler)
        self.token = token
        self.queue = commands
        self.transcript = Transcript(log_path(commands.path)) if transcript is None else transcript
        self.clients = Clients(slots, names_path(commands.path))
        self.asks = Asks()


def _split(target: str) -> tuple[str, dict[str, list[str]]]:
    parsed = urllib.parse.urlsplit(target)
    return parsed.path, urllib.parse.parse_qs(parsed.query, keep_blank_values=True)


def _wait(query: dict[str, list[str]]) -> int | None:
    """Seconds to hold an empty queue. ``None`` means the query is refused."""
    raw = query.get("wait")
    if not raw or raw[0] == "":
        if raw is None:
            return DEFAULT_WAIT
        return None
    text = raw[0]
    if not text.isdigit():
        return None
    value = int(text)
    if value > MAX_WAIT:
        return None
    return value


def _since(query: dict[str, list[str]]) -> int | None:
    """The last transcript id the page already has. ``None`` refuses the query."""
    raw = query.get("since")
    if raw is None:
        return 0
    text = raw[0]
    if not text.isdigit():
        return None
    return int(text)


def _command_json(body: bytes) -> tuple[str, str, str]:
    """The command, the name it is for, and the error sentence."""
    try:
        value = json.loads(body.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        return "", "", "expected a JSON object or a form"
    if not isinstance(value, dict):
        return "", "", "expected a JSON object or a form"
    text = value.get("text")
    if not isinstance(text, str):
        return "", "", "text must be a string"
    to, to_error = _to_text(value.get("to", ""))
    if to_error:
        return "", "", to_error
    command, error = _command_text(text)
    return command, to, error


def _entry_json(body: bytes) -> tuple[str, str, str, str]:
    """Role, text, name, and an error sentence. The sentence is empty when valid."""
    try:
        value = json.loads(body.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        return "", "", "", "expected a JSON object or a form"
    if not isinstance(value, dict):
        return "", "", "", "expected a JSON object or a form"
    role = value.get("role")
    if role not in _ROLES:
        return "", "", "", "role must be user, assistant, or error"
    text = value.get("text")
    if not isinstance(text, str):
        return "", "", "", "text must be a string"
    name = value.get("name", "")
    if not isinstance(name, str):
        return "", "", "", "name must be a string"
    command, error = _command_text(text)
    return role, command, name.strip()[:MAX_NAME], error


def _presence_json(body: bytes) -> tuple[str, str, str, str | None, str]:
    """The state, the name, the client id, the label, and the error sentence."""
    try:
        value = json.loads(body.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        return "", "", "", None, "expected a JSON object or a form"
    if not isinstance(value, dict):
        return "", "", "", None, "expected a JSON object or a form"
    state = value.get("state")
    if state not in _PRESENCE:
        return "", "", "", None, "state must be idle, busy, or waiting"
    name = _name_from(value.get("name"))
    if name is None:
        return "", "", "", None, "name must be a string"
    client_id = _client_id(value.get("id"))
    if client_id is None:
        return "", "", "", None, "id must be a string"
    label = _label_from(value.get("label"))
    if label is False:
        return "", "", "", None, "label must be a string"
    return state, name, client_id, label, ""


def _ask_json(body: bytes) -> tuple[str, str, str | None, list[dict], str]:
    """Name, client id, label, questions, and the error sentence.

    An empty question list is how a session says nothing is waiting any more,
    so it is valid and clears the name's question.
    """
    try:
        value = json.loads(body.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        return "", "", None, [], "expected a JSON object or a form"
    if not isinstance(value, dict):
        return "", "", None, [], "expected a JSON object or a form"
    name = _name_from(value.get("name"))
    if name is None:
        return "", "", None, [], "name must be a string"
    client_id = _client_id(value.get("id"))
    if client_id is None:
        return "", "", None, [], "id must be a string"
    label = _label_from(value.get("label"))
    if label is False:
        return "", "", None, [], "label must be a string"
    questions, error = _questions_json(value.get("questions"))
    return name, client_id, label, questions, error


def _questions_json(raw) -> tuple[list[dict], str]:
    """The questions the page draws, or ``([], error)``.

    The service checks the shape the page needs, not the tool's own rules: one
    to three questions, each with an id, a header, a question, and one to four
    labelled options.
    """
    if not isinstance(raw, list) or len(raw) > MAX_QUESTIONS:
        return [], f"questions must be a list of at most {MAX_QUESTIONS} objects"
    cleaned: list[dict] = []
    for item in raw:
        if not isinstance(item, dict):
            return [], "each question must be an object"
        ident = item.get("id")
        header = item.get("header")
        question = item.get("question")
        if not isinstance(ident, str) or ident.strip() == "":
            return [], "each question needs an id"
        if not isinstance(header, str) or not isinstance(question, str):
            return [], "each question needs a header and a question"
        if len(header) > MAX_TEXT or len(question) > MAX_TEXT:
            return [], "the question is too long"
        options = item.get("options")
        if not isinstance(options, list) or not 1 <= len(options) <= MAX_OPTIONS:
            return [], f"each question needs 1 to {MAX_OPTIONS} options"
        shown: list[dict] = []
        for option in options:
            if not isinstance(option, dict):
                return [], "each option must be an object"
            label = option.get("label")
            if not isinstance(label, str) or label.strip() == "":
                return [], "each option needs a label"
            description = option.get("description", "")
            if not isinstance(description, str):
                return [], "an option description must be a string"
            shown.append({"label": label.strip(), "description": description.strip()})
        multi = item.get("multiSelect", False)
        if not isinstance(multi, bool):
            return [], "multiSelect must be a boolean"
        cleaned.append(
            {
                "id": ident.strip()[:MAX_NAME],
                "header": header.strip(),
                "question": question,
                "options": shown,
                "multiSelect": multi,
            }
        )
    return cleaned, ""


def _answer_json(body: bytes) -> tuple[str, list[dict], str]:
    """The name the answer is for, the answers, and the error sentence.

    An empty answer list is a dismissal, which is what ``Dismiss`` posts.
    """
    try:
        value = json.loads(body.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        return "", [], "expected a JSON object or a form"
    if not isinstance(value, dict):
        return "", [], "expected a JSON object or a form"
    name = _name_from(value.get("name"))
    if name is None:
        return "", [], "name must be a string"
    raw = value.get("answers")
    if not isinstance(raw, list):
        return "", [], "answers must be a list"
    answers: list[dict] = []
    for item in raw:
        if not isinstance(item, dict):
            return "", [], "each answer needs an id and a selected list"
        selected = item.get("selected")
        if not isinstance(item.get("id"), str) or not isinstance(selected, list):
            return "", [], "each answer needs an id and a selected list"
        if not all(isinstance(label, str) for label in selected):
            return "", [], "each answer needs an id and a selected list"
        answers.append(
            {"id": item["id"], "selected": [label.strip()[:MAX_TEXT] for label in selected]}
        )
    return name, answers, ""


def _update_json(body: bytes) -> tuple[str, str, str, str | None, str]:
    """The name, the id that holds it, the id that takes it, the label, and the error sentence."""
    try:
        value = json.loads(body.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        return "", "", "", None, "expected a JSON object or a form"
    if not isinstance(value, dict):
        return "", "", "", None, "expected a JSON object or a form"
    name = _name_from(value.get("name"))
    if name is None:
        return "", "", "", None, "name must be a string"
    client_id = _client_id(value.get("id"))
    if client_id is None:
        return "", "", "", None, "id must be a string"
    new_id = _client_id(value.get("new_id"))
    if new_id is None or new_id == "":
        return "", "", "", None, "new_id must be a client id"
    label = _label_from(value.get("label"))
    if label is False:
        return "", "", "", None, "label must be a string"
    return name, client_id, new_id, label, ""


def _client_id(raw) -> str | None:
    """A client id from a query list or a body value: "" when absent, ``None`` when refused."""
    if isinstance(raw, list):
        raw = raw[0] if raw else ""
    if raw is None:
        return ""
    if not isinstance(raw, str):
        return None
    client_id = raw.strip()
    if client_id == "":
        return ""
    if len(client_id) > MAX_ID or any(character.isspace() for character in client_id):
        return None
    return client_id


def _label_from(value) -> str | None | bool:
    """The label in a body: ``None`` when absent, ``False`` when refused."""
    if value is None:
        return None
    if not isinstance(value, str):
        return False
    return value.strip()[:MAX_LABEL]


def _connect_json(body: bytes) -> tuple[str, str, str]:
    """The client id, the label, and an error sentence."""
    try:
        value = json.loads(body.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        return "", "", "expected a JSON object or a form"
    if not isinstance(value, dict):
        return "", "", "expected a JSON object or a form"
    raw = value.get("id")
    if raw is None or not isinstance(raw, str):
        return "", "", "id must be a string"
    client_id = raw.strip()
    if client_id == "" or len(client_id) > MAX_ID:
        return "", "", "id must be 1 to 64 characters with no spaces"
    if any(character.isspace() for character in client_id):
        return "", "", "id must be 1 to 64 characters with no spaces"
    label = value.get("label", "")
    if not isinstance(label, str):
        return "", "", "label must be a string"
    return client_id, label.strip()[:MAX_LABEL], ""


def _release_json(body: bytes) -> tuple[str, str, str]:
    """The name to give back, the client id, and an error sentence."""
    try:
        value = json.loads(body.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        return "", "", "expected a JSON object or a form"
    if not isinstance(value, dict):
        return "", "", "expected a JSON object or a form"
    name = value.get("name")
    if not isinstance(name, str):
        return "", "", "name must be a string"
    client_id = _client_id(value.get("id"))
    if client_id is None:
        return "", "", "id must be a string"
    return name.strip(), client_id, ""


def _name(raw: list[str] | None) -> str | None:
    """The client name in a query, ``""`` when absent, or ``None`` when refused."""
    if raw is None:
        return ""
    name = raw[0].strip()
    return None if len(name) > MAX_NAME else name


def _name_from(value) -> str | None:
    """The client name in a body, ``""`` when absent, or ``None`` when refused."""
    if value is None:
        return ""
    if not isinstance(value, str):
        return None
    name = value.strip()
    return None if len(name) > MAX_NAME else name


def _to_text(value) -> tuple[str, str]:
    """The name a command is for, or an empty name and the error sentence."""
    if not isinstance(value, str):
        return "", "to must be a string"
    to = value.strip()
    if len(to) > MAX_NAME:
        return "", "to must be a slot"
    return to, ""


def _query_label(query: dict[str, list[str]]) -> str | None:
    """The label in a query, ``None`` when absent."""
    raw = query.get("label")
    if raw is None:
        return None
    return raw[0].strip()[:MAX_LABEL]


def _command_text(text: str) -> tuple[str, str]:
    command = text.strip()
    if command == "":
        return "", "the prompt is empty"
    if len(command) > MAX_TEXT:
        return "", "the prompt is too long"
    return command, ""


class ChannelClient:
    """The console program's reader: one command from ``GET /next``, or a typed line.

    The service is asked only while the prompt is showing. A line already
    taken when a typed line wins is held and runs at the next prompt.
    """

    retry_wait = 3.0

    def __init__(
        self,
        url: str,
        token: str,
        name: str = "",
        label: str = "",
        client_id: str = "",
        opener=None,
    ):
        self.url = _root(url)
        self.token = token
        self.name = name
        self.label = label[:MAX_LABEL]
        self.id = client_id
        self.connected = False
        self._opener = opener
        self._held: str | None = None
        self._down = False
        self._busy = False
        self._state = "busy"
        self._beater: threading.Thread | None = None
        self._stdin: queue.Queue[object] | None = None
        self._stdin_terminal = False
        self._stdin_done = False

    presence_interval = 2.0

    def take(self, wait: int = 1) -> str | None:
        """One command, or ``None`` when the queue is empty. Raise ``ChannelError`` on failure.

        A name another client has taken answers ``409``: the client asks for a
        name again, prints the one it got, and retries once.
        """
        try:
            return self._take(wait)
        except ChannelError as exc:
            if str(exc) != "HTTP 409" or not self.connected:
                raise
            chosen = self.connect()
            sys.stderr.write(f"channel name: {chosen}\n")
            sys.stderr.flush()
            return self._take(wait)

    def _take(self, wait: int) -> str | None:
        query = f"wait={wait}"
        if self.name:
            query += "&name=" + urllib.parse.quote(self.name)
            if self.id:
                query += "&id=" + urllib.parse.quote(self.id)
            if self.label:
                query += "&label=" + urllib.parse.quote(self.label)
        request = urllib.request.Request(
            f"{self.url}/next?{query}",
            method="GET",
            headers={"Authorization": f"Bearer {self.token}"},
        )
        response = self._send(request, wait + 5)
        try:
            status = getattr(response, "status", None) or response.getcode()
            if status == 204:
                return None
            if status != 200:
                raise ChannelError(f"HTTP {status}")
            raw = response.read()
        finally:
            response.close()
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError):
            raise ChannelError("") from None
        if not isinstance(value, dict) or not isinstance(value.get("text"), str):
            raise ChannelError("") from None
        return value["text"]

    def publish(self, role: str, text: str) -> None:
        """Post one transcript line. A failure is reported once and does not raise."""
        if role not in _ROLES or not text.strip():
            return
        payload = {"role": role, "text": text}
        if self.name:
            payload["name"] = self.name
        request = urllib.request.Request(
            f"{self.url}/log",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            method="POST",
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
            },
        )
        try:
            response = self._send(request, 10)
        except ChannelError as exc:
            self._report(exc)
            return
        try:
            status = getattr(response, "status", None) or response.getcode()
            if status != 200:
                self._report(ChannelError(f"HTTP {status}"))
            else:
                self._down = False
        finally:
            response.close()

    def mark_busy(self, busy: bool) -> None:
        """Tell the service a turn is running. The page then says Foo is working."""
        self._busy = busy
        self._state = "busy"
        if not busy:
            return
        self._ensure_beat()
        self._post_presence("busy")

    def mark_waiting(self, waiting: bool) -> None:
        """Tell the service a turn is blocked on the user, or back to working."""
        if not self._busy:
            return
        self._state = "waiting" if waiting else "busy"
        self._post_presence(self._state)

    def _ensure_beat(self) -> None:
        if self._beater is not None:
            return
        self._beater = threading.Thread(
            target=self._beat, name="foo-ai-channel-presence", daemon=True
        )
        self._beater.start()

    def _beat(self) -> None:
        while True:
            time.sleep(self.presence_interval)
            if self._busy:
                self._post_presence(self._state)

    def _post_presence(self, state: str) -> None:
        payload = {"state": state}
        if self.name:
            payload["name"] = self.name
            if self.id:
                payload["id"] = self.id
            if self.label:
                payload["label"] = self.label
        request = urllib.request.Request(
            f"{self.url}/presence",
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
            },
        )
        try:
            response = self._send(request, 10)
        except ChannelError as exc:
            self._report(exc)
            return
        try:
            status = getattr(response, "status", None) or response.getcode()
            if status != 200:
                self._report(ChannelError(f"HTTP {status}"))
            else:
                self._down = False
        finally:
            response.close()

    def publish_ask(self, questions: list[dict]) -> bool:
        """Post the questions this turn is blocked on. ``False`` when the service refuses."""
        payload: dict = {"questions": questions}
        if self.name:
            payload["name"] = self.name
            if self.id:
                payload["id"] = self.id
            if self.label:
                payload["label"] = self.label
        request = urllib.request.Request(
            f"{self.url}/ask",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            method="POST",
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
            },
        )
        try:
            response = self._send(request, 10)
        except ChannelError as exc:
            self._report(exc)
            return False
        try:
            status = getattr(response, "status", None) or response.getcode()
        finally:
            response.close()
        if status != 200:
            self._report(ChannelError(f"HTTP {status}"))
            return False
        self._down = False
        return True

    def clear_ask(self) -> None:
        """Say nothing is waiting any more, so the page drops the question."""
        payload: dict = {"questions": []}
        if self.name:
            payload["name"] = self.name
            if self.id:
                payload["id"] = self.id
        request = urllib.request.Request(
            f"{self.url}/ask",
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
            },
        )
        try:
            response = self._send(request, 10)
        except ChannelError as exc:
            self._report(exc)
            return
        try:
            status = getattr(response, "status", None) or response.getcode()
            if status != 200:
                self._report(ChannelError(f"HTTP {status}"))
        finally:
            response.close()

    def take_answers(self, wait: int = 1) -> list[dict] | None:
        """The phone's answer, or ``None`` when none came. Raise ``ChannelError`` on failure."""
        query = f"wait={wait}"
        if self.name:
            query += "&name=" + urllib.parse.quote(self.name)
        request = urllib.request.Request(
            f"{self.url}/answer?{query}",
            method="GET",
            headers={"Authorization": f"Bearer {self.token}"},
        )
        response = self._send(request, wait + 5)
        try:
            status = getattr(response, "status", None) or response.getcode()
            if status == 204:
                return None
            if status != 200:
                raise ChannelError(f"HTTP {status}")
            raw = response.read()
        finally:
            response.close()
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError):
            raise ChannelError("") from None
        if not isinstance(value, dict) or not isinstance(value.get("answers"), list):
            raise ChannelError("") from None
        return value["answers"]

    def wait_for_answer(self, wait: int = 1, typed: bool = True):
        """What answered the question: the phone, a typed line, or nothing yet.

        ``("phone", answers)``, ``("typed", line)``, ``("eof", None)``, or
        ``("none", None)`` when neither side has answered within ``wait``
        seconds. ``typed`` is off for a session fed by a pipe, where the phone
        is the only place an answer can come from.
        """
        if typed:
            self._ensure_stdin()
            line = self._typed()
            if line is None:
                return ("eof", None)
            if line is not _MISSING:
                return ("typed", line)
        try:
            answers = self.take_answers(wait)
        except ChannelError as exc:
            self._report(exc)
            time.sleep(self.retry_wait)
        else:
            if answers is not None:
                return ("phone", answers)
        if typed:
            line = self._typed()
            if line is None:
                return ("eof", None)
            if line is not _MISSING:
                return ("typed", line)
        return ("none", None)

    def typed_line(self) -> str | None:
        """The next typed line, waiting for it; ``None`` at the end of the keyboard.

        The reader thread is the run's one reader of standard input, and it
        holds the stream's lock for as long as a read waits. A prompt in the
        main thread that called ``readline`` itself would wait on that lock with
        no way back, not even Ctrl-C, so the approval bar and a refused ``ask``
        publish take their line from here instead. The wait returns to Python
        between reads, so Ctrl-C still ends the prompt.
        """
        self._ensure_stdin()
        assert self._stdin is not None
        while True:
            value = self._typed()
            if value is None or self._stdin_done:
                return None
            if value is not _MISSING:
                return value
            try:
                value = self._stdin.get(timeout=0.2)
            except queue.Empty:
                continue
            if value is _NO_MORE:
                self._stdin_done = True
                return None
            return value

    def update(self, label: str, client_id: str) -> str:
        """Keep this name and point it at another workspace identity.

        The service changes the owner and the label in one step, so the name is
        never free: the phone keeps the name it already lists, and another
        program cannot take the slot in between. The client takes the new
        identity first, so a service that has forgotten the name can be joined
        again with ``connect`` afterwards. Raise ``ChannelError`` when the
        service refuses, and the caller decides whether to rejoin.
        """
        self.label = label[:MAX_LABEL]
        previous, self.id = self.id, client_id
        request = urllib.request.Request(
            f"{self.url}/update",
            data=json.dumps(
                {"name": self.name, "id": previous, "new_id": client_id, "label": self.label},
                ensure_ascii=False,
            ).encode("utf-8"),
            method="POST",
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
            },
        )
        response = self._send(request, 10)
        try:
            status = getattr(response, "status", None) or response.getcode()
            raw = response.read()
        finally:
            response.close()
        if status != 200:
            raise ChannelError(f"HTTP {status}")
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError):
            raise ChannelError("") from None
        if not isinstance(value, dict) or not isinstance(value.get("name"), str):
            raise ChannelError("") from None
        self.name = value["name"]
        self._down = False
        return self.name

    def connect(self) -> str:
        """Take this client's name from the service. Raise ``ChannelError`` when none is free."""
        request = urllib.request.Request(
            f"{self.url}/connect",
            data=json.dumps({"id": self.id, "label": self.label}, ensure_ascii=False).encode(
                "utf-8"
            ),
            method="POST",
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
            },
        )
        try:
            response = self._send(request, 10)
        except ChannelError as exc:
            if str(exc) == "HTTP 409":
                raise ChannelError("no free name") from None
            raise
        try:
            status = getattr(response, "status", None) or response.getcode()
            raw = response.read()
        finally:
            response.close()
        if status != 200:
            raise ChannelError(f"HTTP {status}")
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError):
            raise ChannelError("") from None
        if not isinstance(value, dict) or not isinstance(value.get("name"), str):
            raise ChannelError("") from None
        self.name = value["name"]
        self.connected = True
        self._down = False
        return self.name

    def release(self) -> None:
        """Give the name back, so another program can take the slot."""
        if not self.connected:
            return
        request = urllib.request.Request(
            f"{self.url}/release",
            data=json.dumps({"name": self.name, "id": self.id}).encode("utf-8"),
            method="POST",
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
            },
        )
        self.connected = False
        try:
            response = self._send(request, 10)
        except ChannelError as exc:
            self._report(exc)
            return
        try:
            status = getattr(response, "status", None) or response.getcode()
            if status != 200:
                self._report(ChannelError(f"HTTP {status}"))
        finally:
            response.close()

    def _send(self, request: urllib.request.Request, timeout: float):
        opener = self._opener or urllib.request.build_opener(
            _RefuseRedirect, urllib.request.HTTPSHandler(context=https_context())
        )
        try:
            return opener.open(request, timeout=timeout)
        except ChannelError:
            raise
        except urllib.error.HTTPError as exc:
            exc.close()
            raise ChannelError(f"HTTP {exc.code}") from None
        except urllib.error.URLError:
            raise ChannelError("the channel server did not answer") from None
        except (TimeoutError, OSError):
            raise ChannelError("the channel server did not answer") from None
        except Exception:
            raise ChannelError("") from None

    def read(self, prompt: str) -> str:
        """The next command: a held line, a typed line, or one the service returns.

        A service line is written after the prompt. A typed line is not written
        again, because the terminal already echoed it. End of file on a terminal
        raises ``EOFError``; end of file on a pipe or a file only stops the
        keyboard, so a run fed by a pipe keeps serving the channel.
        """
        self._ensure_stdin()
        sys.stdout.write(prompt)
        sys.stdout.flush()
        if self._held is not None:
            return self._release_held()
        while True:
            typed = self._typed()
            if typed is None:
                raise EOFError
            if typed is not _MISSING:
                return typed
            try:
                text = self.take(1)
            except ChannelError as exc:
                self._report(exc)
                woke = self._sleep_or_typed()
                if woke is None:
                    raise EOFError
                if woke is not _MISSING:
                    return woke
                continue
            self._down = False
            typed = self._typed()
            if typed is None:
                if text is not None:
                    self._held = text
                raise EOFError
            if typed is not _MISSING:
                if text is not None:
                    self._held = text
                return typed
            if text is not None:
                self._echo(text)
                return text

    def _ensure_stdin(self) -> None:
        if self._stdin is not None or self._stdin_done:
            return
        self._stdin = queue.Queue()
        self._stdin_terminal = sys.stdin.isatty()
        thread = threading.Thread(target=self._read_stdin, name="foo-ai-channel-stdin", daemon=True)
        thread.start()

    def _read_stdin(self) -> None:
        assert self._stdin is not None
        end: object = None if self._stdin_terminal else _NO_MORE
        while True:
            try:
                line = sys.stdin.readline()
            except Exception:
                self._stdin.put(end)
                return
            if line == "":
                self._stdin.put(end)
                return
            self._stdin.put(line.rstrip("\n"))

    def _typed(self):
        """A line already read, ``None`` at the end of a terminal, or ``_MISSING``."""
        if self._stdin is None or self._stdin_done:
            return _MISSING
        try:
            value = self._stdin.get_nowait()
        except queue.Empty:
            return _MISSING
        if value is _NO_MORE:
            self._stdin_done = True
            return _MISSING
        return value

    def _sleep_or_typed(self):
        deadline = time.monotonic() + self.retry_wait
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return _MISSING
            if self._stdin is None or self._stdin_done:
                time.sleep(min(remaining, 0.2))
                continue
            try:
                value = self._stdin.get(timeout=min(remaining, 0.2))
            except queue.Empty:
                continue
            if value is _NO_MORE:
                self._stdin_done = True
                continue
            return value

    def _release_held(self) -> str:
        text = self._held or ""
        self._held = None
        self._echo(text)
        return text

    def _echo(self, text: str) -> None:
        sys.stdout.write(text + "\n")
        sys.stdout.flush()

    def _report(self, exc: ChannelError) -> None:
        if self._down:
            return
        self._down = True
        detail = str(exc)
        line = f"channel failed: {detail}" if detail else "channel failed"
        sys.stderr.write(line + "\n")
        sys.stderr.flush()


class _Missing:
    """No typed line is waiting. Distinct from end of file, which is ``None``."""


_MISSING = _Missing()


class _NoMore:
    """The keyboard ended and was not a terminal, so only the channel is left."""


_NO_MORE = _NoMore()


def _root(url: str) -> str:
    """The service root, without a trailing slash, query, or fragment."""
    parsed = urllib.parse.urlsplit(url.strip())
    path = parsed.path.rstrip("/")
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


class TranscriptSink:
    """Records the answer text the console prints, and forwards every sink call.

    ``take_output`` returns the answer collected since the previous take and
    clears it. Tool traces and reasoning are forwarded and not recorded.
    """

    def __init__(self, inner):
        self._inner = inner
        self._parts: list[str] = []

    def content(self, text: str) -> None:
        self._inner.content(text)
        self._parts.append(text)

    def reasoning(self, text: str) -> None:
        self._inner.reasoning(text)

    def tool_name(self, name: str) -> None:
        self._inner.tool_name(name)

    def tool_result(self, name: str, result: str) -> None:
        self._inner.tool_result(name, result)

    def status(self, text: str) -> None:
        self._inner.status(text)

    def todos(self, items: list) -> None:
        self._inner.todos(items)

    def take_output(self) -> str:
        text = "".join(self._parts).strip()
        self._parts.clear()
        return text


def make_channel(
    url: str | None,
    token: str,
    label: str = "",
    workspace: Path | None = None,
) -> ChannelClient | None:
    """The reader for this run, or ``None`` when the channel stays off.

    A URL that fails the check, or a token that is too short or contains
    whitespace, prints one line on standard error and leaves the run without
    a channel. ``url`` of ``None`` is neither the flag nor ``[channel] url``
    naming one, and prints nothing.
    The service hands out the name and the run prints the name it took; a
    service with every slot held prints one line and leaves the run without a
    channel. ``workspace`` is where the client id is kept, so the same
    workspace gets the same name back.
    """
    if url is None:
        return None
    if not valid_channel_url(url):
        sys.stderr.write("channel url must start with http:// or https://\n")
        return None
    if not valid_channel_token(token):
        sys.stderr.write("channel has no token\n")
        return None
    client = ChannelClient(url, token, label=label, client_id=channel_id(workspace))
    try:
        chosen = client.connect()
    except ChannelError as exc:
        detail = str(exc)
        sys.stderr.write(f"channel failed: {detail}\n" if detail else "channel failed\n")
        return None
    sys.stderr.write(f"channel name: {chosen}\n")
    return client


def open_server(
    host: str,
    port: int,
    token: str,
    path: Path,
    slots: int = DEFAULT_SLOTS,
) -> ChannelServer:
    """Bind, warn when the host is not loopback, and print the URL."""
    if host not in _LOOPBACK:
        sys.stderr.write(
            f"warning: {host} serves the channel off the loopback interface, "
            "and the token is the only gate\n"
        )
    server = ChannelServer((host, port), token, CommandQueue(path), slots=slots)
    bound = server.server_address
    print(f"{ANNOUNCE} http://{bound[0]}:{bound[1]}/", flush=True)
    return server


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="foo-ai-channel", allow_abbrev=False)
    parser.add_argument("--host", default=DEFAULT_HOST, metavar="ADDR")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, metavar="PORT")
    parser.add_argument("--file", default=None, metavar="PATH")
    parser.add_argument("--token", default=None, metavar="TOKEN")
    parser.add_argument(
        "--slots",
        type=int,
        default=DEFAULT_SLOTS,
        metavar="COUNT",
        help="how many console programs may hold a name (default: 1)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        if code is None:
            return 0
        if isinstance(code, int):
            return code
        return 2
    token = args.token if args.token is not None else os.environ.get("FOO_AI_CHANNEL_TOKEN", "")
    if not isinstance(token, str):
        token = ""
    token = token.strip()
    if token == "":
        sys.stderr.write("channel has no token\n")
        return 1
    if not valid_channel_token(token):
        sys.stderr.write("channel token must be at least 16 characters with no spaces\n")
        return 1
    if not 0 <= args.port < 65536:
        sys.stderr.write(f"port {args.port} is outside 0..65535\n")
        return 1
    if args.slots < 1:
        sys.stderr.write("slots must be a positive integer\n")
        return 1
    path = Path(args.file).expanduser() if args.file else default_channel_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        sys.stderr.write(f"cannot write {path}: {exc}\n")
        return 1
    try:
        server = open_server(args.host, args.port, token, path, args.slots)
    except OSError as exc:
        sys.stderr.write(f"cannot listen on {args.host}:{args.port}: {exc}\n")
        return 1
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        return 0
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
