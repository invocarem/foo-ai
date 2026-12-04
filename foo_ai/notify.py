"""Phone notification through ntfy.sh.

Both programs post one message when a request finishes, fails, or starts
waiting on the user: the page through ``Hub``, the console program through
``Notifier``. The topic is the address, and with no signup it is also the
password, so a new one is three words from ``words.py`` rather than a fixed
default. This module builds that message and sends it. The settings file and
the decision to send live in the hub and in the CLI.
"""

from __future__ import annotations

import secrets
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request

from foo_ai.config import valid_topic
from foo_ai.words import WORDS

SERVER = "https://ntfy.sh"
_PREFIX = "foo-ai"
_WORDS = 3
_LIMIT = 160
# The console program gives the last message this long to land before it exits.
_WAIT = 3.0

# The platform's certificate bundle, in the order a distribution keeps it.
# Python's own store is tried first; this is the fallback for a build that
# ships none, such as the python.org framework on macOS.
_CA_BUNDLES = (
    "/etc/ssl/cert.pem",
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/pki/tls/certs/ca-bundle.crt",
    "/etc/ssl/ca-bundle.pem",
)
_context: ssl.SSLContext | None = None

_KINDS = {
    "ready": ("Foo AI is ready", "white_check_mark"),
    "error": ("Foo AI hit an error", "warning"),
    "approval": ("Foo AI needs approval", "hourglass_flowing_sand"),
    "question": ("Foo AI has a question", "question"),
    "test": ("Foo AI", "white_check_mark"),
}
_TEST_BODY = "Foo AI can reach this phone."


class NotifyError(Exception):
    """ntfy.sh did not accept the message. The text is safe to show."""


def https_context() -> ssl.SSLContext:
    """The context the POST verifies ntfy.sh with.

    ``create_default_context`` trusts nothing when the interpreter ships no
    bundle of its own, which the python.org framework build does not, and the
    handshake then fails before the message is sent. An empty store falls back
    to the platform bundle; a build with its own store keeps it. The context is
    made once and shared by every send.
    """
    global _context
    if _context is None:
        context = ssl.create_default_context()
        if context.cert_store_stats().get("x509_ca", 0) == 0:
            for bundle in _CA_BUNDLES:
                try:
                    context.load_verify_locations(cafile=bundle)
                except (OSError, ssl.SSLError):
                    continue
                if context.cert_store_stats().get("x509_ca", 0) > 0:
                    break
        _context = context
    return _context


class _RefuseRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect would carry the topic to another host. Fail instead."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise NotifyError(f"HTTP {code}")


def random_topic() -> str:
    """A new topic: ``foo-ai-`` and three words, drawn without repeats.

    Three words from the 1296-word list are about 31 bits, which nobody finds
    by trying the words, and short enough to type into the phone by hand.
    """
    words = secrets.SystemRandom().sample(WORDS, _WORDS)
    return "-".join([_PREFIX, *words])


def one_line(text: str) -> str:
    """The message body: one line, cut at 160 characters with an ellipsis."""
    line = " ".join(text.split())
    if len(line) <= _LIMIT:
        return line
    return line[: _LIMIT - 1].rstrip() + "…"


def question_text(questions: list[dict]) -> str:
    """The question lines, in order, joined for one notification."""
    parts: list[str] = []
    for question in questions:
        text = question.get("question")
        if isinstance(text, str) and text.strip():
            parts.append(text.strip())
    return " · ".join(parts)


def compose(kind: str, text: str) -> tuple[str, str, str]:
    """Title, body, and ntfy tag for one moment."""
    title, tag = _KINDS[kind]
    if kind == "test":
        return title, _TEST_BODY, tag
    body = one_line(text)
    return title, body or title, tag


def post_ntfy(topic: str, title: str, message: str, tag: str, *, timeout: float = 10.0) -> None:
    """POST one message to ntfy.sh. Raise ``NotifyError`` when it does not land.

    The error text never includes the topic. A redirect is a failure, and the
    message is not sent on to the new address.
    """
    if not valid_topic(topic):
        raise NotifyError("notification has no topic")
    request = urllib.request.Request(
        f"{SERVER}/{topic}",
        data=message.encode("utf-8"),
        method="POST",
        headers={
            "Title": title,
            "Priority": "high",
            "Tags": tag,
            "Content-Type": "text/plain; charset=utf-8",
        },
    )
    opener = urllib.request.build_opener(
        _RefuseRedirect, urllib.request.HTTPSHandler(context=https_context())
    )
    try:
        response = opener.open(request, timeout=timeout)
    except NotifyError:
        raise
    except urllib.error.HTTPError as exc:
        raise NotifyError(f"HTTP {exc.code}") from None
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, ssl.SSLCertVerificationError):
            raise NotifyError(
                "the notification server's certificate could not be verified"
            ) from None
        raise NotifyError("the notification server did not answer") from None
    except (TimeoutError, OSError):
        raise NotifyError("the notification server did not answer") from None
    try:
        response.read()
    finally:
        response.close()


class Notifier:
    """The console program's messages: one per moment, posted in the background.

    The run never waits for ntfy.sh, and a failure writes one line on standard
    error instead of failing the request. ``close`` gives the messages still in
    flight a moment to land, which a one-shot run needs: it reaches the end of
    the program as soon as the answer is printed.
    """

    def __init__(self, topic: str, send=None, *, wait: float = _WAIT):
        self.topic = topic
        # ``send`` is looked up at construction, so a test can patch the module.
        self.send = post_ntfy if send is None else send
        self.wait = wait
        self._lock = threading.Lock()
        self._threads: list[threading.Thread] = []

    def ready(self, prompt: str) -> None:
        self._post("ready", prompt)

    def error(self, text: str) -> None:
        self._post("error", text)

    def approval(self, command: str) -> None:
        self._post("approval", command)

    def question(self, questions: list[dict]) -> None:
        self._post("question", question_text(questions))

    def _post(self, kind: str, text: str) -> None:
        title, message, tag = compose(kind, text)
        thread = threading.Thread(
            target=self._send,
            args=(title, message, tag),
            name="foo-ai-notify",
            daemon=True,
        )
        with self._lock:
            # A finished message needs no wait at close, so the list only keeps
            # the ones still in flight.
            self._threads = [thread for thread in self._threads if thread.is_alive()]
            self._threads.append(thread)
        thread.start()

    def _send(self, title: str, message: str, tag: str) -> None:
        try:
            self.send(self.topic, title, message, tag)
        except NotifyError as exc:
            _notice(f"notification failed: {exc}")
        except Exception:
            _notice("notification failed")

    def close(self) -> None:
        """Wait up to ``wait`` seconds in all for the messages still in flight."""
        with self._lock:
            pending = list(self._threads)
            self._threads.clear()
        deadline = time.monotonic() + self.wait
        for thread in pending:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            thread.join(remaining)


def _notice(line: str) -> None:
    """One failure line on standard error, written from the sender thread too."""
    sys.stderr.write(line + "\n")
    sys.stderr.flush()
