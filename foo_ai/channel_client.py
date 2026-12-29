"""Channel client shared by the CLI and desktop."""

from __future__ import annotations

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
from pathlib import Path

from foo_ai import recovery
from foo_ai.config import valid_channel_token
from foo_ai.notify import https_context

MAX_LABEL = 64
MAX_ID = 64
_ROLES = {"user", "assistant", "error"}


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

    def checkpoint(self):
        return len(self._parts)

    def rewind(self, mark):
        del self._parts[mark:]

    def wait_retry(self, delay):
        recovery.wait(self._inner, delay)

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
