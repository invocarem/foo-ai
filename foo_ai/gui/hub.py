"""The desktop session behind the page: agent, event log, approvals, cancel.

``server`` speaks HTTP. This module owns what ``cli.main`` owns in the console
program: the provider, the MCP pool, the skills, the transcript, and the agent.
One worker thread runs a request, and the sink turns each stream event into an
entry in a growing log the page reads with ``GET /api/events``.

``ask`` emits ``kind: "ask"`` with a ``questions`` list and sets ``status`` to
``asking``. ``GET /api/events`` repeats that list as ``question`` until the page
posts ``/api/answer``. The body is ``{"answers": [{"id": "q1", "selected": ["Label"]}]}``.
An empty ``answers`` list dismisses the question and ends the turn. Auto-approve
does not answer it. Stop cancels the turn instead of choosing.

``todo_write`` emits ``kind: "todos"`` with a ``todos`` list of ``content`` and
``status``. ``GET /api/state`` returns the same list as ``todos``.

A notification, when ``[notify]`` is on, posts to ntfy.sh once per moment: the
request finished, it failed, a shell command is waiting, or ``ask`` is waiting.
The POST runs on its own thread. A failure is a ``notice`` and does not fail
the request. See ``docs/notification.md``.
"""

from __future__ import annotations

import re
import threading
from pathlib import Path
from urllib.parse import urlsplit

from foo_ai import terminal
from foo_ai.agent import Agent
from foo_ai.channel_client import (
    ChannelClient,
    ChannelError,
    TranscriptSink,
    channel_id,
    channel_label,
    valid_channel_url,
)
from foo_ai.client import ChatError, Client
from foo_ai.config import (
    ConfigError,
    known_providers,
    load_channel_settings,
    load_config,
    load_notify_settings,
    load_page_settings,
    local_reasoning,
    merge_reasoning,
    save_channel_settings,
    save_notify_settings,
    save_page_settings,
    save_page_workspace,
    valid_channel_token,
    valid_topic,
    write_provider_settings,
)
from foo_ai.lock import FileLock, WorkspaceBusy, lock_workspace
from foo_ai.mcp import McpPool
from foo_ai.notify import NotifyError, compose, post_ntfy, question_text, random_topic
from foo_ai.session import Session
from foo_ai.skill import help_text, load_skills, match_slash, system_prompt
from foo_ai.tools import Toolbox, format_jobs, is_background_shell_result, latest_todos

_EVENT_LIMIT = 20_000
_WAIT = 0.1
# A round that sends nothing for this long is a stall, not a slow answer: the
# page would otherwise show "working" forever. 0 turns the bound off.
_READ_TIMEOUT = 300.0
# ``save_provider`` reads this as "the key in the file stays as it is".
KEEP_KEY = object()
# A skill round prefixes its status with ``[name] ``. That line is still the
# latest context, so the meter follows it the same way the activity log does.
_USAGE = re.compile(
    r"^(?:\[[^\]\n]+\] )?"
    r"context (?P<used>[0-9.]+[KM]?)(?:/(?P<window>[0-9.]+[KM]?))?"
    r" · usage total (?P<prompt>\d+) (?P<completion>\d+)"
    r"(?: · cache (?P<cache>[0-9.]+)%)?$"
)


def window_from_json(value: object) -> int | None:
    """A context window from the page: a whole number of tokens, or ``None``."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, str):
        digits = value.strip().replace("_", "")
        if digits.isdigit():
            return int(digits)
    return None


def provider_view(provider) -> dict:
    """The editable provider fields the page may read; never expose the key."""
    return {
        "name": provider.name,
        "model": provider.model,
        "base_url": provider.base_url,
        "context_window": provider.context_window,
        "api_key_set": bool(provider.api_key),
        "chat_template_kwargs": local_reasoning(provider.extra_body),
    }


def reasoning_from_json(value: object) -> dict | None:
    """The local reasoning block from the page, or ``None`` when it sends none.

    ``reasoning_effort`` is free text, as the TOML table takes it, and a blank
    one drops the key when the body is written, so a provider can send only
    ``thinking``. Any other shape raises ``ValueError``, which the save reports
    as a refusal.
    """
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("chat_template_kwargs must be an object")
    block: dict = {}
    effort = value.get("reasoning_effort")
    if effort is not None:
        if not isinstance(effort, str):
            raise ValueError("chat_template_kwargs.reasoning_effort must be a string")
        block["reasoning_effort"] = effort.strip()
    thinking = value.get("thinking")
    if thinking is not None:
        if not isinstance(thinking, bool):
            raise ValueError("chat_template_kwargs.thinking must be true or false")
        block["thinking"] = thinking
    return block


class Cancelled(BaseException):
    """The user stopped the request. A tool catches only ``Exception``, so this passes it."""


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _branch(workspace: Path) -> str:
    """The current git branch, read the way the console program's display reads it."""
    return terminal._branch(workspace)


def _number(text: str | None) -> float:
    """``178.1K`` is 178100.0, ``1M`` is 1000000.0, ``800`` is 800.0."""
    if not text:
        return 0.0
    try:
        if text.endswith("K"):
            return float(text[:-1]) * 1_000
        if text.endswith("M"):
            return float(text[:-1]) * 1_000_000
        return float(text)
    except ValueError:
        return 0.0


def usage_from_line(line: str) -> dict | None:
    """The context line, as the numbers the meter needs. ``None`` for another line."""
    match = _USAGE.match(line)
    if match is None:
        return None
    used = _number(match.group("used"))
    window = _number(match.group("window"))
    cache = match.group("cache")
    return {
        "line": line,
        "used": match.group("used"),
        "window": match.group("window") or "",
        "fraction": min(1.0, max(0.0, used / window)) if window > 0 else 0.0,
        "prompt": int(match.group("prompt")),
        "completion": int(match.group("completion")),
        "cache": float(cache) if cache is not None else None,
    }


class _HubSink:
    """The CLI's printing, turned into events. It is also where Stop takes effect."""

    def __init__(self, hub: "Hub") -> None:
        self.hub = hub

    @property
    def verbose(self) -> bool:
        return self.hub.verbose

    def content(self, text: str) -> None:
        self.hub._check_cancel()
        self.hub._emit("content", text)

    def reasoning(self, text: str) -> None:
        self.hub._check_cancel()
        if self.hub.thinking:
            self.hub._emit("reasoning", text)

    def tool_name(self, name: str) -> None:
        self.hub._emit("tool_name", name)

    def tool_result(self, name: str, result: str) -> None:
        full = (
            self.hub.verbose
            or name in {"edit_file", "write_file"}
            or is_background_shell_result(result)
        )
        self.hub._emit("tool_result", result, name=name, full=full, chars=len(result))

    def status(self, text: str) -> None:
        line = text.strip()
        if line == "":
            return
        usage = usage_from_line(line)
        # The poll copies the log and the meter under one lock. Publish the
        # new total before the line is visible, or the page can draw the line
        # and keep the previous total.
        with self.hub._lock:
            if usage is not None:
                self.hub._usage = usage
            extra = {"usage": usage} if usage is not None else {}
            self.hub._emit("status", line, **extra)

    def todos(self, items: list[dict]) -> None:
        copied = [dict(item) for item in items]
        with self.hub._lock:
            self.hub._todos = copied
        self.hub._emit("todos", "", todos=copied)


class ChannelRunner:
    """Poll a channel service while the session is idle, and run what arrives.

    A command runs the way a line typed on the page does, so the page shows the
    turn and the phone reads the answer. A command that arrives while the
    session is busy stays on the service until it is idle again; one taken in
    the moment a page request started is held and run at the next idle turn.
    """

    interval = 0.25

    def __init__(self, hub: "Hub", client: ChannelClient) -> None:
        self.hub = hub
        self.client = client
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._held = ""
        self._down = False

    def start(self) -> None:
        self._thread = threading.Thread(
            target=self._loop, name="foo-ai-channel-poll", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        """Stop polling and give the name back at once."""
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5)
        self.client.release()

    def _loop(self) -> None:
        while not self._stop.is_set():
            if self.hub.status != "idle":
                self._stop.wait(self.interval)
                continue
            text = self._next_command()
            if text is None:
                continue
            command = text.strip()
            if command:
                self._run(command, text)

    def _next_command(self) -> str | None:
        if self._held:
            text, self._held = self._held, ""
            return text
        try:
            text = self.client.take(1)
        except ChannelError as exc:
            self._failed(exc)
            self._stop.wait(self.client.retry_wait)
            return None
        self._down = False
        return text

    def _failed(self, exc: ChannelError) -> None:
        if self._down:
            return
        self._down = True
        detail = str(exc)
        self.hub.notice(f"channel failed: {detail}" if detail else "channel failed")

    def _run(self, command: str, text: str) -> None:
        """Run one command the way the prompt would, and report a refusal."""
        if command in {"/exit", "/quit"}:
            self.hub.notice("channel: left the channel on /exit")
            self.hub.disconnect_channel()
            return
        result = self.hub.command(command)
        if result is None:
            skills = self.hub.skills
            if skills is not None and match_slash(command, skills) is not None:
                result = self.hub.slash(command)
            else:
                result = self.hub.ask(text)
                if not result.get("ok"):
                    if self.hub.status != "idle":
                        self._held = text
                    else:
                        self.hub.notice(
                            f"channel: {result.get('error') or 'the command was refused'}"
                        )
                return
        if not result.get("ok"):
            reason = result.get("error") or "the command was refused"
            self.hub.notice(f"channel: {reason}")
            self.hub._reply(command, reason)


class Hub:
    """One session: the agent, its transcript, and the requests running against it."""

    def __init__(
        self,
        workspace: Path,
        *,
        provider: str | None = None,
        max_steps: int | None = None,
        yes: bool = False,
        verbose: bool = False,
        thinking: bool = False,
        client_factory=None,
        read_timeout: float | None = _READ_TIMEOUT,
        user_config: Path | None = None,
    ):
        self.workspace = Path(workspace).expanduser().resolve()
        self.provider_flag = provider
        self.max_steps_flag = max_steps
        self.user_config = None if user_config is None else Path(user_config).expanduser()
        self.yes = bool(yes)
        self.verbose = bool(verbose)
        self.thinking = bool(thinking)
        self.client_factory = client_factory
        self.read_timeout = read_timeout
        self.sink = _HubSink(self)
        self.collector = TranscriptSink(self.sink)
        self.events: list[dict] = []
        self.status = "idle"
        self.config = None
        self.pool: McpPool | None = None
        self.skills = None
        self.session: Session | None = None
        self.agent: Agent | None = None
        self.note: str | None = None
        self.mcp_lines: list[str] = []
        self.skipped: list[str] = []
        self.providers: list[str] = []
        self._lock = threading.RLock()
        self._seq = 0
        self._worker: threading.Thread | None = None
        self._cancelled = threading.Event()
        self._approval: dict | None = None
        self._question: dict | None = None
        self._todos: list[dict] = []
        self._usage: dict | None = None
        self.notify_enabled = False
        self.notify_topic = ""
        self.notify_send = post_ntfy
        self.channel: ChannelClient | None = None
        self.channel_url = ""
        self.channel_token = ""
        self._runner: ChannelRunner | None = None
        self._launch_lock: FileLock | None = None

    # ------------------------------------------------------------- lifecycle

    def start(self) -> None:
        """Load the configuration, start the MCP servers, and read the session."""
        page = load_page_settings(self.user_config)
        notify = load_notify_settings(self.user_config)
        # A launch flag turns an option on for this run; the saved value keeps
        # the ones no flag named. Both only ever turn an option on.
        self.thinking = self.thinking or page["thinking"]
        self.verbose = self.verbose or page["verbose"]
        self.yes = self.yes or page["yes"]
        self.notify_enabled = notify["enabled"] is True
        self.notify_topic = str(notify["topic"])
        self._build()
        for line in self.skipped:
            self._emit("notice", line.strip())
        if self.note:
            self._emit("notice", self.note)
        for line in self.mcp_lines:
            self._emit("notice", line)
        self._emit(
            "notice",
            f"Foo AI · {self.config.provider.name} · {self.config.provider.model}",
        )
        self._emit("notice", f"Workspace {self.workspace}")

    def close(self) -> None:
        self.disconnect_channel()
        self.cancel()
        worker = self._worker
        if worker is not None:
            worker.join(timeout=5)
        agent = self.agent
        if agent is not None:
            agent.toolbox.close_jobs()
        pool = self.pool
        self.pool = None
        if pool is not None:
            pool.close()
        lock, self._launch_lock = self._launch_lock, None
        if lock is not None:
            lock.release()

    def _build(self, workspace: Path | None = None) -> None:
        """Build a whole session for one workspace, then swap it in.

        Nothing is assigned until every step worked, so a failure leaves the
        session that was already loaded in place. The workspace's launch lock
        comes first: a folder another program holds raises ``WorkspaceBusy``
        before any work starts, and a later failure gives the new lock back and
        keeps the one this session already had.
        """
        target = self.workspace if workspace is None else workspace
        lock = lock_workspace(target)
        pool = None
        try:
            config = load_config(self.provider_flag, workspace=target, user_config=self.user_config)
            pool = McpPool(config.mcp_servers)
            mcp_lines = pool.connect()
            skills = load_skills(target)
            session = Session(target, prompt=system_prompt(skills, target))
            note = session.load()
            toolbox = Toolbox(target, self.confirm, pool, skills, asker=self.ask_user, decisions=session.decisions)
            toolbox.job_listener = self._job_changed
            restored = latest_todos(session.messages)
            if restored is not None:
                toolbox.todos = restored
            agent = Agent(
                provider=config.provider,
                session=session,
                toolbox=toolbox,
                client=self._make_client(config.provider),
                sink=self.collector,
                max_steps=self._budget(config),
                subagents=config.subagents,
            )
        except BaseException:
            if pool is not None:
                pool.close()
            lock.release()
            raise
        previous, self._launch_lock = self._launch_lock, lock
        if previous is not None:
            previous.release()
        old, self.pool = self.pool, pool
        self.workspace = target
        self.config = config
        self.skills = skills
        self.session = session
        self.note = note
        self.mcp_lines = mcp_lines
        self.skipped = list(skills.skipped)
        self.agent = agent
        self.providers = self._providers()
        self._usage = None
        self._todos = [dict(item) for item in agent.toolbox.todos]
        if old is not None:
            old.close()

    def _budget(self, config) -> int:
        return self.max_steps_flag if self.max_steps_flag is not None else config.max_steps

    def _apply_config(self, config) -> None:
        """Use a freshly loaded configuration on the agent already running."""
        self.config = config
        self.provider_flag = config.provider.name
        self.agent.provider = config.provider
        self.agent.client = self._make_client(config.provider)
        self.agent.max_steps = self._budget(config)
        self.agent.subagents = config.subagents
        self._usage = None

    def _make_client(self, provider):
        """The client for a provider: the caller's factory, else one with the stall bound."""
        if self.client_factory is not None:
            return self.client_factory(provider)
        return Client(provider, timeout=self.read_timeout)

    # ---------------------------------------------------------------- events

    def _emit(self, kind: str, text: str = "", **extra) -> dict:
        with self._lock:
            self._seq += 1
            event = {"seq": self._seq, "kind": kind, "text": text}
            event.update(extra)
            self.events.append(event)
            if len(self.events) > _EVENT_LIMIT:
                del self.events[: len(self.events) - _EVENT_LIMIT]
            return event

    def _job_changed(self, jobs: list[dict]) -> None:
        self._emit("background", "", background=jobs)

    def _check_cancel(self) -> None:
        if self._cancelled.is_set():
            raise Cancelled()

    def events_after(self, after: int) -> dict:
        with self._lock:
            events = [dict(event) for event in self.events if event["seq"] > after]
            agent = self.agent
            background = [] if agent is None else agent.toolbox.jobs_state()
            return {
                "events": events,
                "status": self.status,
                "usage": self._usage,
                "approval": None if self._approval is None else self._approval["command"],
                "question": None if self._question is None else self._question["questions"],
                "background": background,
                "seq": self._seq,
            }

    def state(self) -> dict:
        with self._lock:
            provider = self.config.provider if self.config is not None else None
            configured = self.config.configured_provider if self.config is not None else None
            session = self.session
            messages = 0 if session is None else max(0, len(session.messages) - 1)
            agent = self.agent
            background = [] if agent is None else agent.toolbox.jobs_state()
            return {
                "workspace": str(self.workspace),
                "provider": None if provider is None else provider_view(provider),
                "configured_provider": provider_view(configured) if configured else None,
                "providers": list(self.providers),
                "settings_file": None if self.user_config is None else str(self.user_config),
                "max_steps": None if self.agent is None else self.agent.max_steps,
                "skills": []
                if self.skills is None
                else [
                    {"name": skill.name, "run": skill.run, "description": skill.description}
                    for skill in self.skills.entries
                ],
                "skipped": list(self.skipped),
                "mcp": list(self.mcp_lines),
                "note": self.note,
                "session": {
                    "file": ".foo-ai/session.jsonl",
                    "messages": messages,
                },
                "status": self.status,
                "verbose": self.verbose,
                "thinking": self.thinking,
                "yes": self.yes,
                "notify": {"enabled": self.notify_enabled, "topic": self.notify_topic},
                "channel": self.channel_state(),
                "usage": self._usage,
                "todos": [dict(item) for item in self._todos],
                "background": background,
            }

    def _providers(self) -> list[str]:
        try:
            return known_providers(user_config=self.user_config)
        except ConfigError:
            return []

    def provider_details(self, name: str) -> dict:
        """Read one provider for the Settings selector without switching to it."""
        name = name.strip()
        if name == "":
            return {"ok": False, "error": "the provider name is empty"}
        with self._lock:
            try:
                config = load_config(name, workspace=self.workspace, user_config=self.user_config)
            except ConfigError as exc:
                return {"ok": False, "error": str(exc)}
            return {"ok": True, "provider": provider_view(config.configured_provider or config.provider)}

    def history(self) -> list[dict]:
        """The resumed transcript, as the cards the page draws on load."""
        with self._lock:
            session = self.session
            if session is None:
                return []
            items: list[dict] = []
            for message in session.messages:
                role = message.get("role")
                if role == "user":
                    text = _text(message.get("content"))
                    if text.startswith("[todo] "):
                        continue
                    items.append({"role": "user", "text": text})
                elif role == "assistant":
                    calls = [
                        call["function"]["name"]
                        for call in message.get("tool_calls") or []
                        if isinstance(call, dict)
                        and isinstance(call.get("function"), dict)
                        and isinstance(call["function"].get("name"), str)
                    ]
                    items.append(
                        {
                            "role": "assistant",
                            "text": _text(message.get("content")),
                            "reasoning": _text(message.get("reasoning_content")),
                            "tools": calls,
                        }
                    )
                elif role == "tool":
                    items.append(
                        {
                            "role": "tool",
                            "name": _text(message.get("name")),
                            "text": _text(message.get("content")),
                        }
                    )
            return items

    # -------------------------------------------------------------- requests

    def ask(self, text: str) -> dict:
        text = text.strip()
        if text == "":
            return {"ok": False, "error": "the prompt is empty"}
        local = self.command(text)
        if local is not None:
            return local
        return self._launch(lambda: self.agent.ask(text), prompt=text)

    def command(self, text: str) -> dict | None:
        """Run one local built-in command, or return ``None`` for another line."""
        command = text.strip()
        if command == "/pwd":
            return self.pwd()
        if command == "/status":
            return self.status_command()
        if command == "/help":
            return self.help_command()
        if command == "/reset":
            return self.reset()
        if command == "/resume":
            return self.resume()
        if command == "/jobs" or command.startswith("/jobs "):
            return self.jobs(command[len("/jobs"):].strip())
        if command == "/stop" or command.startswith("/stop "):
            return self.stop_command(command[len("/stop"):].strip())
        return None

    def slash(self, command: str) -> dict:
        command = command.strip()
        matched = match_slash(command, self.skills)
        if matched is None:
            return {"ok": False, "error": f"unknown command {command!r}"}
        name, arguments = matched
        return self._launch(
            lambda: self.agent.run_slash(command, name, arguments),
            prompt=command,
        )

    def resume(self) -> dict:
        """Answer the turn the transcript ends on. Nothing is added to the transcript."""
        with self._lock:
            if self.status != "idle":
                return {"ok": False, "error": "a request is running"}
            agent = self.agent
            if agent is None:
                return {"ok": False, "error": "the session is not loaded"}
            if not agent.pending():
                return {"ok": False, "error": "nothing to resume"}
            return self._launch(lambda: agent.resume(), "/resume")

    def _launch(self, call, prompt: str) -> dict:
        with self._lock:
            if self.agent is None:
                return {"ok": False, "error": "the session is not loaded"}
            if self.status != "idle":
                return {"ok": False, "error": f"a request is already {self.status}"}
            self.status = "running"
            self._cancelled.clear()
            self._approval = None
            self._question = None
            self._emit("user", prompt)
            self._emit("start", "")
            worker = threading.Thread(
                target=self._work, args=(call, prompt), name="foo-ai-request"
            )
            worker.daemon = True
            self._worker = worker
        worker.start()
        return {"ok": True}

    def _work(self, call, prompt: str) -> None:
        outcome = "ready"
        detail = prompt
        failed = ""
        self._publish("user", prompt)
        self._presence("busy")
        try:
            call()
        except Cancelled:
            self._emit("status", "Interrupted.")
            outcome = ""
        except ChatError as exc:
            detail = str(exc)
            failed = detail
            self._emit("error", detail)
            outcome = "error"
        except Exception as exc:
            detail = f"{type(exc).__name__}: {exc}"
            failed = detail
            self._emit("error", detail)
            outcome = "error"
        finally:
            answer = self.collector.take_output()
            with self._lock:
                self.status = "idle"
                self._worker = None
                self._approval = None
                self._question = None
            if outcome:
                self._notify(outcome, detail)
            self._emit("done", "")
            self._presence("idle")
            if answer:
                self._publish("assistant", answer)
            if failed:
                self._publish("error", failed)

    def cancel(self) -> dict:
        with self._lock:
            if self.status == "idle":
                return {"ok": False, "error": "nothing is running"}
            self._cancelled.set()
            pending = self._approval
            question = self._question
        if pending is not None:
            pending["answer"] = False
            pending["event"].set()
        if question is not None:
            question["answers"] = None
            question["event"].set()
        return {"ok": True}

    def approve(self, answer: bool) -> dict:
        with self._lock:
            pending = self._approval
        if pending is None:
            return {"ok": False, "error": "no command is waiting for an answer"}
        pending["answer"] = bool(answer)
        pending["event"].set()
        return {"ok": True}

    def confirm(self, command: str) -> bool:
        """The shell tool's gate. It blocks this request until the page answers."""
        if self.yes:
            self._emit("confirm", command, auto=True)
            return True
        self._check_cancel()
        pending = {"command": command, "event": threading.Event(), "answer": False}
        with self._lock:
            self._approval = pending
            self.status = "approving"
        self._notify("approval", command)
        self._emit("confirm", command)
        self._presence("waiting")
        try:
            while not pending["event"].wait(_WAIT):
                self._check_cancel()
            return bool(pending["answer"])
        finally:
            with self._lock:
                self._approval = None
                if self.status == "approving":
                    self.status = "running"
            self._presence("busy")
            self._emit("confirm_done", "allowed" if pending["answer"] else "denied")

    def answer(self, answers: object) -> dict:
        """Resolve a pending ``ask``. An empty list dismisses it."""
        if not isinstance(answers, list):
            return {"ok": False, "error": "answers must be a list"}
        cleaned: list[dict] = []
        for item in answers:
            if not isinstance(item, dict):
                return {"ok": False, "error": "each answer needs an id and a selected list"}
            selected = item.get("selected")
            if not isinstance(item.get("id"), str) or not isinstance(selected, list):
                return {"ok": False, "error": "each answer needs an id and a selected list"}
            if not all(isinstance(label, str) for label in selected):
                return {"ok": False, "error": "each answer needs an id and a selected list"}
            cleaned.append({"id": item["id"], "selected": list(selected)})
        with self._lock:
            pending = self._question
        if pending is None:
            return {"ok": False, "error": "no question is waiting for an answer"}
        pending["answers"] = cleaned
        pending["event"].set()
        return {"ok": True}

    def ask_user(self, questions: list[dict]) -> list[dict] | None:
        """The ask tool's gate. ``None`` means Stop; ``[]`` means the user dismissed it.

        Auto-approve does not answer this. The page posts ``/api/answer``.
        """
        self._check_cancel()
        pending = {
            "questions": [dict(question) for question in questions],
            "event": threading.Event(),
            "answers": None,
        }
        with self._lock:
            self._question = pending
            self.status = "asking"
        self._notify("question", question_text(questions))
        self._emit("ask", "", questions=pending["questions"])
        self._presence("waiting")
        try:
            while not pending["event"].wait(_WAIT):
                self._check_cancel()
            self._check_cancel()
            answers = pending["answers"]
            return [] if answers is None else answers
        finally:
            with self._lock:
                self._question = None
                if self.status == "asking":
                    self.status = "running"
            self._presence("busy")
            self._emit("ask_done", "")

    # --------------------------------------------------------------- channel

    def notice(self, text: str) -> None:
        """One line in the activity log, without failing anything."""
        self._emit("notice", text)

    def _reply(self, command: str, text: str) -> None:
        """Post a local command and its reply to the channel, when one is on."""
        self._publish("user", command)
        self._publish("assistant", text)

    def _presence(self, state: str) -> None:
        """Tell the service what this session is doing, when a channel is on."""
        client = self.channel
        if client is None:
            return
        if state == "busy":
            client.mark_busy(True)
        elif state == "waiting":
            client.mark_waiting(True)
        elif state == "idle":
            client.mark_busy(False)

    def _publish(self, role: str, text: str) -> None:
        """Post one transcript line to the channel, when there is one."""
        client = self.channel
        if client is not None and text.strip():
            client.publish(role, text)

    def channel_state(self) -> dict:
        with self._lock:
            client = self.channel
            return {
                "url": self.channel_url,
                "name": "" if client is None else client.name,
                "connected": client is not None,
                "token_set": self._stored_token(),
            }

    def _stored_token(self) -> bool:
        """Whether the settings file holds a token a blank field would keep.

        The page reports this instead of the token a flag supplied, because the
        field's promise is about the next launch: a token typed here is written,
        and one a flag or the environment gave this launch is not.
        """
        if self.user_config is None:
            return False
        try:
            return bool(load_channel_settings(self.user_config)["token"])
        except ConfigError:
            return False

    def set_channel_token(self, token: str) -> None:
        """The token the page's control uses when it joins a service."""
        self.channel_token = token

    @staticmethod
    def _channel_token(token: str | None) -> tuple[str | None, str | None]:
        """The token a save writes, and the error that stops it.

        ``None`` keeps the stored one and ``""`` clears it, which are the two
        values the page posts for those. Any other string is trimmed of the
        whitespace a paste brings, and then has to be at least 16 characters
        with no whitespace left inside it. A string of nothing but whitespace is
        refused rather than read as a clear, so a stray keypress cannot wipe the
        stored token.
        """
        if token is None:
            return None, None
        if token == "":
            return "", None
        wanted = token.strip()
        if not valid_channel_token(wanted):
            return None, "token must be at least 16 characters with no spaces"
        return wanted, None

    def connect_channel(self, url: str, token: str | None = None) -> dict:
        """Join a channel service: take a name, then run what it holds when idle.

        The label is the workspace folder and this computer, so the phone's
        ``To`` menu names this session. A url or token the service would refuse
        comes back as an error instead of leaving the session half joined.

        ``token`` is the field the sheet typed; ``None`` joins with the token
        this launch already holds. That one is replaced only after the service
        accepts it, so a refused token is not left behind for the next try.
        """
        chosen = self.channel_token if token is None else token
        url = url.strip()
        if url == "":
            return {"ok": False, "error": "the channel url is empty"}
        if not valid_channel_url(url):
            return {
                "ok": False,
                "error": "the channel url must start with http:// or https://",
            }
        if not valid_channel_token(chosen):
            return {"ok": False, "error": "channel has no token"}
        self.disconnect_channel()
        client = ChannelClient(
            url,
            chosen,
            label=channel_label(self.workspace),
            client_id=channel_id(self.workspace),
        )
        try:
            name = client.connect()
        except ChannelError as exc:
            detail = str(exc)
            return {
                "ok": False,
                "error": f"channel failed: {detail}" if detail else "channel failed",
            }
        runner = ChannelRunner(self, client)
        with self._lock:
            self.channel_token = chosen
            self.channel = client
            self.channel_url = url
            self._runner = runner
        runner.start()
        self.notice(f"Channel {name} · {url}")
        return {"ok": True, "name": name, "url": url}

    def set_channel(self, url: str, token: str | None = None) -> dict:
        """The page's control: save the url and the token, then join or leave.

        ``token`` is the sheet's token field: ``None`` keeps the stored one,
        ``""`` clears it, and another string replaces it once its shape passes.
        An empty url leaves the service and saves the url as empty, so a launch
        without a flag or a saved url starts with the channel off.
        """
        url = url.strip()
        wanted, error = self._channel_token(token)
        if error is not None:
            return {"ok": False, "error": error}
        if url == "":
            self.disconnect_channel()
            result = {"ok": True, "name": "", "url": ""}
        else:
            result = self.connect_channel(url, wanted)
            if not result.get("ok"):
                return result
        # One write at a time: a join and a token save arrive on separate
        # handlers, and each whole-document write takes its snapshot first.
        with self._lock:
            if self.user_config is not None:
                try:
                    save_channel_settings(self.user_config, url=url, token=wanted)
                except ConfigError as exc:
                    return {"ok": False, "error": str(exc)}
            if wanted is not None:
                self.channel_token = wanted
        return result

    def save_channel_token(self, token: str) -> dict:
        """Write ``[channel] token``, keeping the url and every other key.

        The sheet's token field is write-only, so this is how a token reaches
        the file without joining anything: it is typed once, and every launch
        that reads the file can join with it. ``""`` clears the stored token,
        which is what the sheet's clear box posts; a clear also leaves the
        service, because that token is what joined it.
        """
        wanted, error = self._channel_token(token)
        if error is not None:
            return {"ok": False, "error": error}
        if wanted is None:
            wanted = self.channel_token
        if self.user_config is None:
            return {"ok": False, "error": "there is no settings file to write"}
        with self._lock:
            try:
                save_channel_settings(self.user_config, token=wanted)
            except ConfigError as exc:
                return {"ok": False, "error": str(exc)}
            self.channel_token = wanted
        if wanted == "":
            self.disconnect_channel()
            self.notice("Channel closed: the stored token was cleared.")
        return {"ok": True, "token_set": self._stored_token()}

    def disconnect_channel(self) -> None:
        """Leave the service and give the name back at once."""
        with self._lock:
            runner, self._runner = self._runner, None
            self.channel = None
        if runner is not None:
            runner.stop()

    def _follow_workspace(self) -> None:
        """Point a joined channel at the folder that is now open.

        The name is kept and its owner and label move in one step, so the phone
        never loses the session and the slot is never free for another program
        to take. A service that has forgotten the name, as a restart leaves it,
        is joined again the way a fresh launch joins. A failure to do either
        leaves the channel off rather than half moved.
        """
        with self._lock:
            client = self.channel
        if client is None:
            return
        label = channel_label(self.workspace)
        try:
            name = client.update(label, channel_id(self.workspace))
        except ChannelError:
            try:
                name = client.connect()
            except ChannelError as exc:
                detail = str(exc)
                self.notice(f"channel failed: {detail}" if detail else "channel failed")
                self.disconnect_channel()
                return
        self.notice(f"Channel {name} · {label}")

    def pwd(self) -> dict:
        """``/pwd``: the resolved workspace path, as the prompt prints it."""
        path = str(self.workspace)
        self.notice(path)
        self._reply("/pwd", path)
        return {"ok": True, "note": path}

    def help_command(self) -> dict:
        """``/help``: the built-in commands and loaded skills."""
        text = help_text(self.skills)
        self.notice(text)
        self._reply("/help", text)
        return {"ok": True, "note": text}

    def status_command(self) -> dict:
        """``/status``: the path, provider, model, and branch when there is one."""
        with self._lock:
            workspace = self.workspace
            agent = self.agent
        if agent is None:
            return {"ok": False, "error": "the session is not loaded"}
        provider = agent.provider
        lines = [str(workspace), f"{provider.name} · {provider.model}"]
        branch = _branch(workspace)
        if branch:
            lines.append(f"Branch {branch}")
        text = "\n".join(lines)
        self.notice(text)
        self._reply("/status", text)
        return {"ok": True, "note": text}

    def jobs(self, ident: str) -> dict:
        """``/jobs`` from the channel: the background commands, as the prompt prints them."""
        with self._lock:
            agent = self.agent
        if agent is None:
            return {"ok": False, "error": "the session is not loaded"}
        output = format_jobs(agent.toolbox.jobs_state(), ident or None)
        self.notice(output)
        self._reply(f"/jobs {ident}".strip(), output)
        return {"ok": True}

    def stop_command(self, ident: str) -> dict:
        """``/stop`` from the channel, reported as the prompt does."""
        result = self.stop_background(ident or None)
        command = f"/stop {ident}".strip()
        if result.get("ok"):
            stopped = list(result.get("stopped") or [])
            cleared = list(result.get("cleared") or [])
            if ident:
                status = "stopped" if ident in stopped else "cleared"
                lines = [f"{status} {ident}"]
            else:
                lines = [f"stopped {name}" for name in stopped]
                lines += [f"cleared {name}" for name in cleared]
                if not lines:
                    lines = ["background: (none)"]
            output = "\n".join(lines)
            self.notice(output)
            self._reply(command, output)
        return result

    # ------------------------------------------------------------- settings

    def set_settings(
        self,
        *,
        verbose: bool | None = None,
        thinking: bool | None = None,
        yes: bool | None = None,
    ) -> dict:
        with self._lock:
            wanted = {
                "verbose": self.verbose if verbose is None else bool(verbose),
                "thinking": self.thinking if thinking is None else bool(thinking),
                "yes": self.yes if yes is None else bool(yes),
            }
            if self.user_config is not None:
                try:
                    save_page_settings(self.user_config, **wanted)
                except ConfigError as exc:
                    return {"ok": False, "error": str(exc)}
            self.verbose = wanted["verbose"]
            self.thinking = wanted["thinking"]
            self.yes = wanted["yes"]
            return {"ok": True, **wanted}

    def set_notify(self, enabled: bool, topic: str) -> dict:
        """Write ``[notify]``.

        A blank topic on an enabled save makes a new three-word one. The field
        holds the stored topic when the sheet opens, so a blank field is a
        deliberate clear.
        """
        topic = topic.strip()
        if topic and not valid_topic(topic):
            return {
                "ok": False,
                "error": "topic must be 1 to 64 letters, digits, underscores, or dashes",
            }
        if self.user_config is None:
            return {"ok": False, "error": "there is no settings file to write"}
        with self._lock:
            if enabled and topic == "":
                topic = random_topic()
            try:
                save_notify_settings(self.user_config, enabled=enabled, topic=topic)
            except ConfigError as exc:
                return {"ok": False, "error": str(exc)}
            self.notify_enabled = enabled
            self.notify_topic = topic
            return {"ok": True, "enabled": enabled, "topic": topic}

    def send_test(self) -> dict:
        """Post the test message and wait for ntfy.sh."""
        with self._lock:
            if not self.notify_enabled:
                return {"ok": False, "error": "notification is off"}
            if not self.notify_topic:
                return {"ok": False, "error": "notification has no topic"}
            topic = self.notify_topic
            send = self.notify_send
        title, message, tag = compose("test", "")
        try:
            send(topic, title, message, tag)
        except NotifyError as exc:
            return {"ok": False, "error": f"notification failed: {exc}"}
        except Exception:
            return {"ok": False, "error": "notification failed"}
        return {"ok": True}

    def _notify(self, kind: str, text: str) -> None:
        """Start one ntfy.sh POST. The request does not wait for it."""
        with self._lock:
            if not self.notify_enabled or not self.notify_topic:
                return
            topic = self.notify_topic
            send = self.notify_send
        title, message, tag = compose(kind, text)

        def run() -> None:
            try:
                send(topic, title, message, tag)
            except NotifyError as exc:
                self._emit("notice", f"notification failed: {exc}")
            except Exception:
                self._emit("notice", "notification failed")

        threading.Thread(target=run, name="foo-ai-notify", daemon=True).start()

    def set_provider(self, name: str) -> dict:
        name = name.strip()
        if name == "":
            return {"ok": False, "error": "the provider name is empty"}
        with self._lock:
            if self.status != "idle":
                return {"ok": False, "error": "a request is running"}
            try:
                config = load_config(name, workspace=self.workspace, user_config=self.user_config)
            except ConfigError as exc:
                return {"ok": False, "error": str(exc)}
            self._apply_config(config)
            provider = config.provider
        self._emit("notice", f"Provider {provider.name} · {provider.model}")
        return {"ok": True}

    def save_provider(
        self,
        name: str,
        *,
        base_url: str,
        model: str,
        context_window: object,
        api_key: object = KEEP_KEY,
        chat_template_kwargs: object = None,
    ) -> dict:
        """Write a provider into the settings file, then use it.

        The key is write-only: the page never reads it back, and an absent
        ``api_key`` keeps the one already in the file.

        ``chat_template_kwargs`` is the local reasoning block the page edited.
        An absent one keeps the body as it is. A provider that sends no such
        block refuses one: the fields belong to the server that reads them.

        The save writes the whole body the request would send, so a body that
        comes from the launch file keeps its other keys, and a key of the block
        the sheet does not show passes through.
        """
        name = name.strip()
        if name == "":
            return {"ok": False, "error": "the provider name is empty"}
        if self.user_config is None:
            return {"ok": False, "error": "there is no settings file to write"}
        known = self._providers()
        if name not in known:
            listed = ", ".join(sorted(known))
            return {"ok": False, "error": f"unknown provider {name!r}; known providers: {listed}"}
        url = base_url.strip()
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.netloc:
            return {"ok": False, "error": "base_url must be an http or https address"}
        model = model.strip()
        if model == "":
            return {"ok": False, "error": "model is empty"}
        window = window_from_json(context_window)
        if window is None:
            return {"ok": False, "error": "context_window must be zero or a positive integer"}
        if api_key is KEEP_KEY:
            key = None
        elif isinstance(api_key, str):
            key = api_key.strip()
        else:
            return {"ok": False, "error": "api_key must be a string"}
        try:
            reasoning = reasoning_from_json(chat_template_kwargs)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        with self._lock:
            if self.status != "idle":
                return {"ok": False, "error": "a request is running"}
            try:
                current = load_config(name, workspace=self.workspace, user_config=self.user_config)
            except ConfigError as exc:
                return {"ok": False, "error": str(exc)}
            if reasoning is not None and local_reasoning(current.provider.extra_body) is None:
                return {
                    "ok": False,
                    "error": f"provider {name} sends no chat_template_kwargs; only a local provider has them",
                }
            try:
                # The body the request already sends. A table that omits
                # extra_body keeps the built-in one, so record it on the way
                # out; a table that already has one is left as written. The
                # reasoning fields are the one edit the sheet makes to it.
                body = current.provider.extra_body
                if reasoning is not None:
                    body = merge_reasoning(body, reasoning)
                write_provider_settings(
                    self.user_config,
                    name,
                    base_url=url,
                    model=model,
                    context_window=window,
                    api_key=key,
                    api=current.provider.api,
                    extra_body=body,
                    replace_extra_body=reasoning is not None,
                )
                config = load_config(name, workspace=self.workspace, user_config=self.user_config)
            except ConfigError as exc:
                return {"ok": False, "error": str(exc)}
            self._apply_config(config)
            self.providers = self._providers()
            provider = config.provider
        self._emit("notice", f"Provider {provider.name} · {provider.model} saved")
        return {"ok": True, "provider": provider_view(provider)}

    def set_workspace(self, raw: str) -> dict:
        raw = raw.strip()
        if raw == "":
            return {"ok": False, "error": "the workspace path is empty"}
        try:
            resolved = Path(raw).expanduser().resolve()
        except OSError as exc:
            return {"ok": False, "error": str(exc)}
        if not resolved.is_dir():
            return {"ok": False, "error": f"not a directory: {resolved}"}
        with self._lock:
            if self.status != "idle":
                return {"ok": False, "error": "a request is running"}
            if resolved == self.workspace:
                return {"ok": True}
            agent = self.agent
            if agent is not None:
                agent.toolbox.close_jobs()
            try:
                self._build(resolved)
            except (ConfigError, WorkspaceBusy) as exc:
                return {"ok": False, "error": str(exc)}
            # The page opens with the folder it opened last, so remember this one
            # now that it has loaded. A failed write does not undo the switch: the
            # folder is open either way, and only the next launch misses it.
            note = ""
            if self.user_config is not None:
                try:
                    save_page_workspace(self.user_config, self.workspace)
                except ConfigError as exc:
                    note = f"could not remember the workspace: {exc}"
        for line in self.skipped:
            self._emit("notice", line.strip())
        if self.note:
            self._emit("notice", self.note)
        for line in self.mcp_lines:
            self._emit("notice", line)
        if note:
            self._emit("notice", note)
        self._emit("notice", f"Workspace {self.workspace}")
        self._follow_workspace()
        return {"ok": True}

    def reset(self) -> dict:
        with self._lock:
            if self.status != "idle":
                return {"ok": False, "error": "a request is running"}
            note = self.agent.reset()
        self._emit("reset", note)
        self._reply("/reset", note)
        return {"ok": True, "note": note}

    def stop_background(self, raw_id: str | None) -> dict:
        with self._lock:
            agent = self.agent
        if agent is None:
            return {"ok": False, "error": "the session is not loaded"}
        if raw_id is not None and not isinstance(raw_id, str):
            return {"ok": False, "error": "id must be a string"}
        if raw_id is None or raw_id.strip() == "":
            results = agent.toolbox.stop_all()
            return {
                "ok": True,
                "stopped": [job_id for job_id, status in results if status == "stopped"],
                "cleared": [job_id for job_id, status in results if status == "cleared"],
            }
        result = agent.toolbox.stop_background(raw_id)
        if result.startswith("error:"):
            return {"ok": False, "error": result[len("error: "):]}
        status, _, job_id = result.partition(" ")
        return {
            "ok": True,
            "stopped": [job_id] if status == "stopped" else [],
            "cleared": [job_id] if status == "cleared" else [],
        }

    def wait(self, timeout: float | None = None) -> str:
        """Block until the running request finishes. The tests use this."""
        worker = self._worker
        if worker is not None:
            worker.join(timeout)
        return self.status
