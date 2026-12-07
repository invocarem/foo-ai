"""A command queue the phone can post to and the console program can read.

The service listens on one port and stores each command in a JSONL file. The
phone page is ``GET /``. The console program takes one line with ``GET /next``
when it is back at the prompt. The service does not run the agent.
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
MAX_LABEL = 64
MAX_NAME = 32
MAX_ID = 64
MAX_KNOWN = 200
PRESENCE_GRACE = 6.0
CONNECT_GRACE = 30.0
_ROLES = {"user", "assistant", "error"}
_PRESENCE = {"idle", "busy", "waiting"}
_LOOPBACK = {"127.0.0.1", "localhost", "::1"}

_PAGE = """\
<!DOCTYPE html>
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
  article span { font-size: 0.75rem; color: var(--muted); }
  article p {
    margin: 0;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    padding: 0.65rem 0.85rem;
    border-radius: 1.1rem;
  }
  article.user p { background: var(--user); color: var(--user-ink); border-bottom-right-radius: 0.35rem; }
  article.assistant p { background: var(--bot); color: var(--bot-ink); border-bottom-left-radius: 0.35rem; }
  article.error { max-width: 100%; }
  article.error p { background: var(--error); color: var(--error-ink); }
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
function addEntry(entry) {
  since = entry.id;
  if ((entry.name || "") !== selected) return;
  const row = document.createElement("article");
  row.className = entry.role;
  const who = document.createElement("span");
  who.textContent = entry.role === "user" ? "You" : entry.role === "error" ? "Error" : "Foo";
  const body = document.createElement("p");
  body.textContent = entry.text;
  row.append(who, body);
  log.appendChild(row);
  log.scrollTop = log.scrollHeight;
}
async function pull() {
  const value = currentToken();
  if (value.length < 16) {
    showToken(true);
    clearPresence();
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
        self._json(200, {"ok": True})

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
    a channel. ``url`` of ``None`` is the flag left off, and prints nothing.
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
