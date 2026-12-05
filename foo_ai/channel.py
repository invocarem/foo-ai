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
ANNOUNCE = "foo-ai-channel:"
MAX_TEXT = 16384
MAX_BODY = 65536
MAX_WAIT = 25
DEFAULT_WAIT = 25
MAX_LOG = 200
PRESENCE_GRACE = 6.0
_ROLES = {"user", "assistant", "error"}
_PRESENCE = {"idle", "busy"}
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
  input, textarea {
    width: 100%;
    font: inherit;
    color: inherit;
    background: var(--field);
    border: 1px solid var(--line);
    border-radius: 0.8rem;
    padding: 0.7rem 0.8rem;
  }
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
const log = document.querySelector("#log");
const status = document.querySelector("#status");
const saved = "foo-ai-channel-token";
let since = 0;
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
  document.body.classList.remove("presence-idle", "presence-busy", "presence-offline");
}
function setPresence(state, queued) {
  clearPresence();
  if (state) document.body.classList.add("presence-" + state);
  let line = "Foo is not connected.";
  if (state === "idle") line = "Foo is waiting.";
  if (state === "busy") line = "Foo is working.";
  if (queued === 1) line += " 1 command is on the server.";
  else if (queued > 1) line += " " + queued + " commands are on the server.";
  setStatus(line);
}
function fit() {
  commandInput.style.height = "auto";
  commandInput.style.height = Math.min(commandInput.scrollHeight, 128) + "px";
}
function addEntry(entry) {
  const row = document.createElement("article");
  row.className = entry.role;
  const who = document.createElement("span");
  who.textContent = entry.role === "user" ? "You" : entry.role === "error" ? "Error" : "Foo";
  const body = document.createElement("p");
  body.textContent = entry.text;
  row.append(who, body);
  log.appendChild(row);
  since = entry.id;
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
  setPresence(report.state, report.queued || 0);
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
      body: JSON.stringify({text: command}),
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
    """The JSONL file: append a command, or take the oldest one.

    One lock covers the file and the wait, so a blocked take wakes when a
    command is appended. A line that is not a JSON object with a string
    ``text`` is ignored and left out of the next write.
    """

    def __init__(self, path: Path):
        self.path = path
        self._waiting = threading.Condition()

    def append(self, text: str) -> None:
        with self._waiting:
            items = self._load()
            items.append(text)
            self._store(items)
            self._waiting.notify()

    def pop(self, wait: float) -> str | None:
        """The oldest command, or ``None`` when the wait ends with an empty queue."""
        deadline = time.monotonic() + wait
        with self._waiting:
            while True:
                items = self._load()
                if items:
                    text = items.pop(0)
                    self._store(items)
                    return text
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._waiting.wait(timeout=remaining)

    def pending(self) -> int:
        """How many commands are still waiting."""
        with self._waiting:
            return len(self._load())

    def _load(self) -> list[str]:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        items: list[str] = []
        for line in raw.splitlines():
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict) and isinstance(value.get("text"), str):
                text = value["text"].strip()
                if text:
                    items.append(text)
        return items

    def _store(self, items: list[str]) -> None:
        text = "".join(
            json.dumps({"text": item}, ensure_ascii=False) + "\n" for item in items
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

    def append(self, role: str, text: str) -> int:
        with self._lock:
            entries = self._load()
            ident = entries[-1]["id"] + 1 if entries else 1
            entries.append({"id": ident, "role": role, "text": text})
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
                    {"id": value["id"], "role": value["role"], "text": value["text"].strip()}
                )
        return entries

    def _store(self, entries: list[dict]) -> None:
        text = "".join(
            json.dumps(item, ensure_ascii=False) + "\n" for item in entries
        )
        _replace(self.path, text)


class Presence:
    """Whether a console program is at the prompt, in a turn, or gone.

    ``note`` keeps a state until ``ttl`` seconds after the clock ``now``.
    A later note replaces it. No note, or an expired one, is ``offline``.
    """

    def __init__(self, now=None):
        self._now = time.monotonic if now is None else now
        self._lock = threading.Lock()
        self._state = "offline"
        self._until = 0.0

    def note(self, state: str, ttl: float) -> None:
        if state not in _PRESENCE:
            return
        with self._lock:
            self._state = state
            self._until = self._now() + ttl

    def state(self) -> str:
        with self._lock:
            if self._until <= self._now():
                return "offline"
            return self._state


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
        self.server.presence.note("idle", wait + PRESENCE_GRACE)
        text = self.server.queue.pop(wait)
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
        command, error = _command_json(body)
        if error:
            self._json(400, {"error": error})
            return
        self.server.queue.append(command)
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
        role, text, error = _entry_json(body)
        if error:
            self._json(400, {"error": error})
            return
        ident = self.server.transcript.append(role, text)
        self._json(200, {"ok": True, "id": ident})

    def _presence(self) -> None:
        if not _authorized(_bearer(self.headers.get("Authorization", "")), self.server.token):
            self._json(401, {"error": "unauthorized"})
            return
        self._json(
            200,
            {"state": self.server.presence.state(), "queued": self.server.queue.pending()},
        )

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
        state, error = _presence_json(body)
        if error:
            self._json(400, {"error": error})
            return
        self.server.presence.note(state, PRESENCE_GRACE)
        self._json(200, {"ok": True})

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
        self.server.queue.append(command)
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
    ):
        super().__init__(address, ChannelHandler)
        self.token = token
        self.queue = commands
        self.transcript = Transcript(log_path(commands.path)) if transcript is None else transcript
        self.presence = Presence()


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


def _command_json(body: bytes) -> tuple[str, str]:
    """The command, or an empty command and the error sentence."""
    try:
        value = json.loads(body.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        return "", "expected a JSON object or a form"
    if not isinstance(value, dict):
        return "", "expected a JSON object or a form"
    text = value.get("text")
    if not isinstance(text, str):
        return "", "text must be a string"
    return _command_text(text)


def _entry_json(body: bytes) -> tuple[str, str, str]:
    """Role, text, and an error sentence. The sentence is empty when the entry is valid."""
    try:
        value = json.loads(body.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        return "", "", "expected a JSON object or a form"
    if not isinstance(value, dict):
        return "", "", "expected a JSON object or a form"
    role = value.get("role")
    if role not in _ROLES:
        return "", "", "role must be user, assistant, or error"
    text = value.get("text")
    if not isinstance(text, str):
        return "", "", "text must be a string"
    command, error = _command_text(text)
    return role, command, error


def _presence_json(body: bytes) -> tuple[str, str]:
    """The state, or an empty state and the error sentence."""
    try:
        value = json.loads(body.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        return "", "expected a JSON object or a form"
    if not isinstance(value, dict):
        return "", "expected a JSON object or a form"
    state = value.get("state")
    if state not in _PRESENCE:
        return "", "state must be idle or busy"
    return state, ""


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

    def __init__(self, url: str, token: str, opener=None):
        self.url = _root(url)
        self.token = token
        self._opener = opener
        self._held: str | None = None
        self._down = False
        self._busy = False
        self._beater: threading.Thread | None = None
        self._stdin: queue.Queue[str | None] | None = None

    presence_interval = 2.0

    def take(self, wait: int = 1) -> str | None:
        """One command, or ``None`` when the queue is empty. Raise ``ChannelError`` on failure."""
        request = urllib.request.Request(
            f"{self.url}/next?wait={wait}",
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
        request = urllib.request.Request(
            f"{self.url}/log",
            data=json.dumps({"role": role, "text": text}, ensure_ascii=False).encode("utf-8"),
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
        if not busy:
            return
        self._ensure_beat()
        self._post_presence("busy")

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
                self._post_presence("busy")

    def _post_presence(self, state: str) -> None:
        request = urllib.request.Request(
            f"{self.url}/presence",
            data=json.dumps({"state": state}).encode("utf-8"),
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
        raises ``EOFError``. When standard input is not a terminal it is not read.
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
        if self._stdin is not None or not sys.stdin.isatty():
            return
        self._stdin = queue.Queue()
        thread = threading.Thread(target=self._read_stdin, name="foo-ai-channel-stdin", daemon=True)
        thread.start()

    def _read_stdin(self) -> None:
        assert self._stdin is not None
        while True:
            try:
                line = sys.stdin.readline()
            except Exception:
                self._stdin.put(None)
                return
            if line == "":
                self._stdin.put(None)
                return
            self._stdin.put(line.rstrip("\n"))

    def _typed(self):
        """A line already read, ``None`` at end of file, or ``_MISSING``."""
        if self._stdin is None:
            return _MISSING
        try:
            return self._stdin.get_nowait()
        except queue.Empty:
            return _MISSING

    def _sleep_or_typed(self):
        deadline = time.monotonic() + self.retry_wait
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return _MISSING
            if self._stdin is None:
                time.sleep(min(remaining, 0.2))
                continue
            try:
                return self._stdin.get(timeout=min(remaining, 0.2))
            except queue.Empty:
                continue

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


def make_channel(url: str | None, token: str) -> ChannelClient | None:
    """The reader for this run, or ``None`` when the channel stays off.

    A URL that fails the check, or a token that is too short or contains
    whitespace, prints one line on standard error and leaves the run without
    a channel. ``url`` of ``None`` is the flag left off, and prints nothing.
    """
    if url is None:
        return None
    if not valid_channel_url(url):
        sys.stderr.write("channel url must start with http:// or https://\n")
        return None
    if not valid_channel_token(token):
        sys.stderr.write("channel has no token\n")
        return None
    return ChannelClient(url, token)


def open_server(host: str, port: int, token: str, path: Path) -> ChannelServer:
    """Bind, warn when the host is not loopback, and print the URL."""
    if host not in _LOOPBACK:
        sys.stderr.write(
            f"warning: {host} serves the channel off the loopback interface, "
            "and the token is the only gate\n"
        )
    server = ChannelServer((host, port), token, CommandQueue(path))
    bound = server.server_address
    print(f"{ANNOUNCE} http://{bound[0]}:{bound[1]}/", flush=True)
    return server


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="foo-ai-channel", allow_abbrev=False)
    parser.add_argument("--host", default=DEFAULT_HOST, metavar="ADDR")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, metavar="PORT")
    parser.add_argument("--file", default=None, metavar="PATH")
    parser.add_argument("--token", default=None, metavar="TOKEN")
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
    path = Path(args.file).expanduser() if args.file else default_channel_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        sys.stderr.write(f"cannot write {path}: {exc}\n")
        return 1
    try:
        server = open_server(args.host, args.port, token, path)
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
