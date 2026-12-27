"""Arguments, printing, prompts, and process exit codes."""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

from foo_ai import __version__
from foo_ai.agent import Agent
from foo_ai.client import ChatError, Client
from foo_ai.channel_client import ChannelClient, TranscriptSink, channel_label, make_channel
from foo_ai.config import (
    ConfigError,
    load_channel_settings,
    load_cli_settings,
    load_config,
    load_notify_settings,
    user_config_path,
    valid_topic,
)
from foo_ai.lock import WorkspaceBusy, lock_workspace
from foo_ai.mcp import McpPool
from foo_ai.notify import Notifier
from foo_ai.runner import run_until
from foo_ai.session import Session, SessionSaveError
from foo_ai.terminal import WorkspaceDisplay
from foo_ai.skill import load_skills, match_slash, skills_banner, system_prompt
from foo_ai.tools import Toolbox, format_jobs, is_background_shell_result


DEFAULT_MAX_SECONDS = 1800


class CliSink:
    def __init__(self, show_thinking: bool, verbose: bool):
        self.show_thinking = show_thinking
        self.verbose = verbose

    def content(self, text: str) -> None:
        sys.stdout.write(text)
        sys.stdout.flush()

    def reasoning(self, text: str) -> None:
        if self.show_thinking:
            sys.stderr.write(text)
            sys.stderr.flush()

    def tool_name(self, name: str) -> None:
        if self.show_thinking:
            sys.stderr.write("\n")
            sys.stderr.flush()
        sys.stdout.write(f"\n→ {name}")
        sys.stdout.flush()

    def tool_result(self, name: str, result: str) -> None:
        if self.verbose or name in {"edit_file", "write_file"} or is_background_shell_result(result):
            sys.stdout.write("\n" + result + "\n")
        else:
            sys.stdout.write(f"\n← {name} ({len(result)} chars)\n")
        sys.stdout.flush()

    def status(self, text: str) -> None:
        sys.stderr.write(text)
        sys.stderr.flush()

    def todos(self, items: list[dict]) -> None:
        if not items:
            sys.stdout.write("\nTodos: (none)\n")
        else:
            marks = {"pending": " ", "in_progress": ">", "completed": "x"}
            lines = ["\nTodos:"]
            for item in items:
                lines.append(f" [{marks[item['status']]}] {item['content']}")
            sys.stdout.write("\n".join(lines) + "\n")
        sys.stdout.flush()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="foo-ai", allow_abbrev=False)
    parser.add_argument("prompt", nargs="*")
    parser.add_argument("--workspace", default=None)
    parser.add_argument("--until", metavar="CHECK", help="repeat a one-shot task until this shell check passes")
    parser.add_argument("--max-seconds", type=int, help=f"total time for --until (default: {DEFAULT_MAX_SECONDS})")
    parser.add_argument("--max-steps", type=int, default=None)
    thinking = parser.add_mutually_exclusive_group()
    thinking.add_argument(
        "--show-thinking",
        dest="show_thinking",
        action="store_true",
        default=None,
        help="print the model's reasoning (the [cli] thinking setting)",
    )
    thinking.add_argument(
        "--no-show-thinking",
        dest="show_thinking",
        action="store_false",
        help="print no reasoning, whatever the settings file stores",
    )
    verbose = parser.add_mutually_exclusive_group()
    verbose.add_argument(
        "--verbose",
        dest="verbose",
        action="store_true",
        default=None,
        help="print every tool result (the [cli] verbose setting)",
    )
    verbose.add_argument(
        "--no-verbose",
        dest="verbose",
        action="store_false",
        help="print only the tool result summary, whatever the settings file stores",
    )
    yes = parser.add_mutually_exclusive_group()
    yes.add_argument(
        "--yes",
        dest="yes",
        action="store_true",
        default=None,
        help="run shell commands without asking (the [cli] yes setting)",
    )
    yes.add_argument(
        "--no-yes",
        dest="yes",
        action="store_false",
        help="ask before each shell command, whatever the settings file stores",
    )
    notify = parser.add_mutually_exclusive_group()
    notify.add_argument(
        "--notify",
        dest="notify",
        action="store_true",
        default=None,
        help="post to ntfy.sh when a request finishes, fails, or waits for you "
        "(the [notify] enabled setting)",
    )
    notify.add_argument(
        "--no-notify",
        dest="notify",
        action="store_false",
        help="post nothing, whatever the settings file stores",
    )
    parser.set_defaults(notify=None)
    parser.add_argument(
        "--channel",
        default=None,
        metavar="URL",
        help="take the next interactive command from this service "
        "(else the [channel] url setting)",
    )
    parser.add_argument(
        "--channel-token",
        default=None,
        metavar="TOKEN",
        help="bearer token for --channel (else FOO_AI_CHANNEL_TOKEN, else [channel] token)",
    )
    parser.add_argument(
        "--read-timeout",
        type=float,
        default=300.0,
        metavar="SECONDS",
        help="give up on a round that sends nothing for this long; 0 waits forever (default: 300)",
    )
    parser.add_argument(
        "--launch",
        default=None,
        metavar="PATH",
        help="foo-ai.toml to read, or a directory that contains it "
        "(default: cli/foo-ai.toml under the user config directory)",
    )
    parser.add_argument(
        "--config",
        default=None,
        metavar="PATH",
        help="settings file the [cli] options, the [notify] switch and topic, "
        "and the [channel] url and token are read from "
        "(default: cli/cli.local.toml under the user config directory)",
    )
    parser.add_argument("--provider", default=None)
    parser.add_argument("--version", action="store_true")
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
    if args.version:
        print(f"Foo AI {__version__}", flush=True)
        return 0
    if args.max_steps is not None and args.max_steps <= 0:
        sys.stderr.write("max_steps must be a positive integer\n")
        return 1
    if args.until is not None and (not args.until.strip() or not " ".join(args.prompt or []).strip()):
        sys.stderr.write("--until requires a nonblank check and prompt\n")
        return 1
    if args.max_seconds is not None and (args.until is None or args.max_seconds <= 0):
        sys.stderr.write("--max-seconds requires --until and a positive integer\n")
        return 1
    if args.read_timeout < 0:
        sys.stderr.write("read_timeout must be zero or a positive number of seconds\n")
        return 1
    workspace = Path(args.workspace).expanduser().resolve() if args.workspace else Path.cwd().resolve()
    # One session per workspace. A second launch would share the transcript file
    # and the model, so it is refused here rather than left to hang on its first
    # prompt. The desktop page holds this same lock, so a folder holds one
    # session whichever program opened it. The operating system releases the
    # lock when this process exits, including after a crash, so the file left
    # behind holds nothing.
    try:
        lock = lock_workspace(workspace)
    except WorkspaceBusy as exc:
        sys.stderr.write(f"{exc}\n")
        return 1
    try:
        return _run(args, workspace)
    except SessionSaveError as exc:
        sys.stderr.write(f"{exc}\n")
        return 1
    finally:
        lock.release()


def _cli_dir() -> Path:
    return user_config_path().parent / "cli"


def _settings_path(config: str | None) -> Path:
    return Path(config).expanduser() if config else _cli_dir() / "cli.local.toml"


def _launch_flag(value: str | None) -> Path | None:
    """A blank flag leaves the optional launch file in the CLI directory."""
    if value is None or not value.strip():
        return None
    return Path(value)


def _run(args, workspace: Path) -> int:
    """The launch itself, in the workspace this process holds the lock for."""
    try:
        config = load_config(
            args.provider,
            directory=_cli_dir(),
            workspace=workspace,
            launch_file=_launch_flag(args.launch),
        )
    except ConfigError as exc:
        sys.stderr.write(f"{exc}\n")
        return 1
    # One read of the settings file covers the tables, so a file that cannot
    # be parsed is reported once and the launch still runs on its flags. A flag
    # named on the command line wins over the stored value either way.
    settings_path = _settings_path(args.config)
    try:
        notify_settings = load_notify_settings(settings_path)
        stored = load_cli_settings(settings_path)
        channel_settings = load_channel_settings(settings_path)
    except ConfigError as exc:
        sys.stderr.write(f"{exc}\n")
        notify_settings = None
        channel_settings = None
        stored = {"thinking": False, "verbose": False, "yes": False}
    thinking = stored["thinking"] if args.show_thinking is None else args.show_thinking
    verbose = stored["verbose"] if args.verbose is None else args.verbose
    yes = stored["yes"] if args.yes is None else args.yes
    notifier = None
    if notify_settings is not None:
        notifier = make_notifier(
            _notify_enabled(args, notify_settings), args.config, notify_settings
        )
    # A one-shot run does not read the channel, so it neither checks the URL
    # nor prints a channel line. An interactive run reports a bad URL or a
    # missing token before any MCP server starts.
    channel = None
    if not args.prompt:
        channel = make_channel(
            _channel_url(args, channel_settings),
            _channel_token(args, channel_settings),
            _channel_label(workspace),
            workspace,
        )
    pool = McpPool(config.mcp_servers)
    agent = None
    try:
        try:
            mcp_lines = pool.connect()
        except KeyboardInterrupt:
            sys.stdout.write("\n")
            sys.stdout.flush()
            return 1
        skills = load_skills(workspace)
        for line in skills.skipped:
            sys.stderr.write(line)
        session = Session(workspace, prompt=system_prompt(skills, workspace))
        note = session.load()
        if note:
            print(note, flush=True)
        print(f"Foo AI · {config.provider.name} · {config.provider.model}", flush=True)
        for line in mcp_lines:
            print(line, flush=True)
        confirmer = Confirmer(yes, notifier=notifier, channel=channel)
        sink = CliSink(thinking, verbose)
        if channel is not None:
            sink = TranscriptSink(sink)
        # A round that stops sending bytes fails instead of holding the prompt
        # forever, which is what a stalled model server leaves behind: a console
        # that takes no command, a channel that answers, and Ctrl-C twice as the
        # only way out. The page bounds the same round with its own flag.
        agent = Agent(
            provider=config.provider,
            session=session,
            toolbox=Toolbox(
                workspace,
                confirmer,
                pool,
                skills,
                asker=make_asker(notifier, channel),
                decisions=session.decisions,
                shell_dots=_write_shell_dots,
            ),
            client=Client(
                config.provider,
                timeout=None if args.read_timeout == 0 else args.read_timeout,
            ),
            sink=sink,
            max_steps=args.max_steps if args.max_steps is not None else config.max_steps,
            subagents=config.subagents,
        )
        if args.prompt:
            return _one_shot(agent, " ".join(args.prompt), notifier, args.until, args.max_seconds)
        print(f"Workspace {workspace}", flush=True)
        print("/exit to quit, /reset to clear the conversation, /resume to answer the unfinished turn, /jobs to list background commands, /stop to stop one, /pwd to print the workspace path, /status to show the provider, model and branch.", flush=True)
        banner = skills_banner(skills)
        if banner:
            print(banner, flush=True)
        return _interactive(agent, confirmer, notifier, channel, workspace)
    finally:
        if agent is not None:
            agent.toolbox.close_jobs()
        pool.close()
        if notifier is not None:
            notifier.close()


def make_notifier(
    enabled: bool, config: str | None = None, settings: dict | None = None
) -> Notifier | None:
    """The phone sender for this run, or ``None`` when it stays quiet.

    ``enabled`` is the switch in force: ``--notify`` or ``--no-notify`` when
    one was named, and ``[notify] enabled`` otherwise. The topic comes from
    the CLI settings file unless --config names another file. An unreadable file
    or one with no valid topic leaves the run without notifications and prints one
    line: a notification problem never fails the request.

    ``settings`` is the ``[notify]`` table a launch already read, so the file is
    parsed once; without it the file named by ``config`` is read here.
    """
    if not enabled:
        return None
    if settings is None:
        path = _settings_path(config)
        try:
            settings = load_notify_settings(path)
        except ConfigError as exc:
            sys.stderr.write(f"{exc}\n")
            return None
    topic = settings.get("topic", "")
    if not isinstance(topic, str) or not valid_topic(topic):
        sys.stderr.write("notification has no topic\n")
        return None
    return Notifier(topic)


def make_asker(notifier: Notifier | None = None, channel: ChannelClient | None = None):
    """The ask tool's reader. A pipe returns None so the model states an assumption.

    A session joined to a channel puts its questions on the service too, so the
    phone can answer them: a phone answer covers every question at once, and a
    typed line still answers the one the prompt is showing.
    """

    def ask(questions: list[dict]) -> list[dict] | None:
        on_channel = _asks_on_channel(channel)
        if not on_channel and not sys.stdin.isatty():
            return None
        if notifier is not None:
            notifier.question(questions)
        _mark_waiting(channel, True)
        try:
            if on_channel:
                return _ask_on_channel(questions, channel, sys.stdin, sys.stdout)
            return prompt_questions(questions, sys.stdin, sys.stdout)
        finally:
            _mark_waiting(channel, False)

    return ask


def _asks_on_channel(channel: ChannelClient | None) -> bool:
    """Whether this session can put its questions on a channel service."""
    return channel is not None and getattr(channel, "publish_ask", None) is not None


def _ask_on_channel(questions, channel, stdin, stdout) -> list[dict] | None:
    """Publish the questions, then take the answer from the phone or from here.

    A publish the service refuses leaves the prompt as it was, so a channel that
    is down does not take the question away from the terminal. A session fed by
    a pipe has no terminal to type at, so there the phone is the only answer.
    The question is taken back either way, so the page stops showing it.
    """
    typed = stdin.isatty()
    if not channel.publish_ask(questions):
        if not typed:
            return None
        return prompt_questions(
            questions, stdin, stdout, read_line=_typed_reader(channel)
        )
    try:
        return prompt_questions(
            questions,
            stdin,
            stdout,
            phone=lambda: channel.wait_for_answer(1, typed=typed),
        )
    finally:
        channel.clear_ask()


def _typed_reader(channel):
    """Read one line the way ``readline`` would, through the channel's reader.

    A session joined to a channel has one reader of standard input: the
    client's thread, which holds the stream's lock while a read waits. A prompt
    in the main thread that called ``readline`` itself would wait on that lock
    forever, and Ctrl-C cannot break that wait, so the approval bar and a
    refused ``ask`` publish take their line from the client instead. End of the
    keyboard reads as an empty line, as ``readline`` returns at end of file.
    ``None`` when the channel keeps no keyboard of its own, which is what a
    stand-in passes, so the caller falls back to ``stdin``.
    """
    if getattr(channel, "typed_line", None) is None:
        return None

    def read_line() -> str:
        line = channel.typed_line()
        return "" if line is None else line + "\n"

    return read_line


def prompt_questions(questions: list[dict], stdin, stdout, phone=None, read_line=None) -> list[dict]:
    """Print numbered choices and read one answer line per question.

    ``phone`` is the channel's reader, when the session is joined to a service:
    an answer from the phone covers every question at once, and a typed line
    still answers the one the prompt is showing. ``read_line`` is where a typed
    line comes from when no phone is involved: the channel's reader when one
    holds the keyboard, else ``stdin``. EOF dismisses the whole batch and
    returns ``[]``. A blank line leaves that question unanswered.
    """
    reader = stdin.readline if read_line is None else read_line
    answers: list[dict] = []
    for question in questions:
        stdout.write(f"\n? {question['header']}\n")
        stdout.write(question["question"] + "\n")
        for index, option in enumerate(question["options"], start=1):
            line = f"  {index}. {option['label']}"
            description = option.get("description") or ""
            if description:
                line += f" - {description}"
            stdout.write(line + "\n")
        count = len(question["options"])
        prompt = _choice_prompt(count, question["multiSelect"])
        if phone is not None:
            stdout.write("Answer on the phone, or " + prompt[0].lower() + prompt[1:])
        else:
            stdout.write(prompt)
        stdout.flush()
        while True:
            if phone is None:
                line = reader()
            else:
                kind, value = phone()
                if kind == "phone":
                    stdout.write("\nanswered on the phone\n")
                    stdout.flush()
                    return value
                if kind == "eof":
                    stdout.write("\n")
                    stdout.flush()
                    return []
                if kind == "none":
                    continue
                line = value + "\n"
            if line == "":
                stdout.write("\n")
                stdout.flush()
                return []
            picked, custom, error = _parse_choice(line, count, question["multiSelect"])
            if error:
                stdout.write(error + "\n")
                stdout.write(prompt)
                stdout.flush()
                continue
            if custom is not None:
                labels = [custom]
            else:
                labels = [question["options"][number - 1]["label"] for number in picked]
            answers.append({"id": question["id"], "selected": labels})
            break
    return answers


def _choice_prompt(count: int, multi: bool) -> str:
    if multi:
        return f"Choose any [1-{count}], comma-separated, or type your own answer: "
    return f"Choose one [1-{count}], or type your own answer: "


def _choice_error(count: int, multi: bool) -> str:
    if multi:
        return f"Enter numbers from 1 to {count}, separated by commas."
    return f"Enter a number from 1 to {count}."


def _parse_choice(line: str, count: int, multi: bool) -> tuple[list[int], str | None, str | None]:
    """Return ``(numbers, custom, error)``. A non-numeric line is the user's own answer."""
    text = line.strip()
    if text == "":
        return [], None, None
    parts = [part for part in re.split(r"[\s,]+", text) if part]
    if not parts or any(not part.isdigit() for part in parts):
        return [], text, None
    numbers: list[int] = []
    for part in parts:
        number = int(part)
        if number < 1 or number > count:
            return [], None, _choice_error(count, multi)
        if number not in numbers:
            numbers.append(number)
    if not numbers:
        return [], None, _choice_error(count, multi)
    if not multi and len(numbers) != 1:
        return [], None, f"Enter one number from 1 to {count}."
    return numbers, None, None


class Confirmer:
    """Ask before a shell command; ``a`` approves the rest of the request."""

    def __init__(
        self,
        yes: bool,
        stdin=None,
        stdout=None,
        notifier: Notifier | None = None,
        channel: ChannelClient | None = None,
    ):
        self.yes = yes
        self.auto = False
        self.stdin = sys.stdin if stdin is None else stdin
        self.stdout = sys.stdout if stdout is None else stdout
        self.notifier = notifier
        self.channel = channel

    def reset(self) -> None:
        """Forget an ``a`` answer at the start of a new request."""
        self.auto = False

    def _readline(self) -> str:
        """One answer line, from the channel's reader when it holds the keyboard."""
        reader = _typed_reader(self.channel)
        return self.stdin.readline() if reader is None else reader()

    def __call__(self, command: str) -> bool:
        out = self.stdout
        out.write(f"\n$ {command}")
        out.flush()
        if self.yes or self.auto:
            return True
        if not self.stdin.isatty():
            out.write("\nSkipped: pass --yes to run shell commands.\n")
            out.flush()
            return False
        if self.notifier is not None:
            self.notifier.approval(command)
        _mark_waiting(self.channel, True)
        try:
            out.write("\n[y/N/a] ")
            out.flush()
            answer = self._readline()
        finally:
            _mark_waiting(self.channel, False)
        if answer == "":
            out.write("\n")
            out.flush()
            return False
        answer = answer.strip().lower()
        if answer in {"a", "all"}:
            self.auto = True
            out.write("Auto-approve on for the rest of this request.\n")
            out.flush()
            return True
        return answer in {"y", "yes"}


def _write_shell_dots(text: str) -> None:
    """Foreground shell progress: up to ten dots, flushed as they are printed."""
    sys.stdout.write(text)
    sys.stdout.flush()


def _one_shot(
    agent: Agent, text: str, notifier: Notifier | None = None,
    until: str | None = None, seconds: int | None = None,
) -> int:
    try:
        if until is None:
            agent.ask(text)
        else:
            run_until(agent, text, until, seconds or DEFAULT_MAX_SECONDS)
            print("\nCheck passed", flush=True)
    except ChatError as exc:
        sys.stderr.write(f"{exc}\n")
        if notifier is not None:
            notifier.error(str(exc))
        return 1
    except KeyboardInterrupt as exc:
        sys.stderr.write("\n")
        message = str(exc)
        if message:
            sys.stderr.write(message + "\n")
        return 1
    if notifier is not None:
        notifier.ready(text)
    if text.strip():
        sys.stdout.write("\n")
        sys.stdout.flush()
    return 0


def _mark_busy(channel: ChannelClient | None, busy: bool) -> None:
    """The page shows Foo working while a turn holds the prompt."""
    mark = None if channel is None else getattr(channel, "mark_busy", None)
    if mark is not None:
        mark(busy)


def _mark_waiting(channel: ChannelClient | None, waiting: bool) -> None:
    """The page says Foo needs you while an approval or a question holds the turn."""
    mark = None if channel is None else getattr(channel, "mark_waiting", None)
    if mark is not None:
        mark(waiting)


def _publish(channel: ChannelClient | None, role: str, text: str) -> None:
    """Post one transcript line. A missing channel posts nothing."""
    publish = None if channel is None else getattr(channel, "publish", None)
    if publish is None:
        return
    publish(role, text)


def _reply(channel: ChannelClient | None, command: str, text: str) -> None:
    """Post a local command and its reply, the way the desktop page does."""
    _publish(channel, "user", command)
    _publish(channel, "assistant", text)


def _flush_output(agent: Agent, channel: ChannelClient | None) -> None:
    """Post the answer text collected during the turn."""
    take = getattr(getattr(agent, "sink", None), "take_output", None)
    if channel is None or take is None:
        return
    text = take()
    if text:
        channel.publish("assistant", text)


def _notify_enabled(args, settings: dict | None) -> bool:
    """The phone switch: the flag, then the settings file's ``enabled``."""
    if args.notify is not None:
        return bool(args.notify)
    if settings is None:
        return False
    return settings.get("enabled") is True


def _channel_url(args, settings: dict | None) -> str | None:
    """The channel url: the flag, then the settings file.

    ``None`` means neither names one, which leaves the channel off without a
    word. A saved url that is empty or only spaces counts as absent.
    """
    if args.channel is not None:
        return args.channel
    if settings is None:
        return None
    url = settings.get("url", "")
    return url if isinstance(url, str) and url.strip() else None


def _channel_token(args, settings: dict | None) -> str:
    """The bearer token: the flag, then the environment, then the settings file."""
    if args.channel_token is not None:
        return args.channel_token
    env = os.environ.get("FOO_AI_CHANNEL_TOKEN", "")
    if isinstance(env, str) and env.strip():
        return env.strip()
    if settings is None:
        return ""
    token = settings.get("token", "")
    return token if isinstance(token, str) else ""


def _channel_label(workspace: Path) -> str:
    """What the page shows beside the name: the workspace folder and this computer."""
    return channel_label(workspace)


def _release_channel(channel: ChannelClient | None) -> None:
    """Give the name back when the session ends, so the slot is free at once."""
    release = None if channel is None else getattr(channel, "release", None)
    if release is not None:
        release()


def _interactive(
    agent: Agent,
    confirmer: Confirmer,
    notifier: Notifier | None = None,
    channel: ChannelClient | None = None,
    workspace: Path | None = None,
) -> int:
    """The prompt, with the channel name given back however the session ends."""
    try:
        display = WorkspaceDisplay(workspace)
        with display.session():
            return _prompt_loop(agent, confirmer, display, notifier, channel)
    finally:
        _release_channel(channel)


def _run_turn(
    agent: Agent,
    display: WorkspaceDisplay,
    notifier: Notifier | None,
    channel: ChannelClient | None,
    shown: str,
    call,
) -> tuple[object, str, bool]:
    """Run one turn at the prompt: the user line, Working, Ctrl-C, a provider error.

    Returns the call's value, the error text, and whether Ctrl-C interrupted it.
    """
    _mark_busy(channel, True)
    _publish(channel, "user", shown)
    outcome = None
    failed = ""
    interrupted = False
    try:
        display.show("Working")
        outcome = call()
    except ChatError as exc:
        sys.stderr.write(f"\n{exc}\n")
        if notifier is not None:
            notifier.error(str(exc))
        failed = str(exc)
    except KeyboardInterrupt:
        sys.stdout.write("\nInterrupted.\n")
        sys.stdout.flush()
        interrupted = True
    finally:
        _flush_output(agent, channel)
        _mark_busy(channel, False)
    return outcome, failed, interrupted


def _settle(
    notifier: Notifier | None,
    channel: ChannelClient | None,
    detail: str,
    failed: str,
    interrupted: bool,
) -> None:
    """Report how the turn ended: the channel error, the ready notice, the newline."""
    if interrupted:
        return
    if failed:
        _publish(channel, "error", failed)
        return
    if notifier is not None:
        notifier.ready(detail)
    sys.stdout.write("\n")
    sys.stdout.flush()


def _prompt_loop(
    agent: Agent,
    confirmer: Confirmer,
    display: WorkspaceDisplay,
    notifier: Notifier | None = None,
    channel: ChannelClient | None = None,
) -> int:
    while True:
        try:
            prompt = display.prompt()
            line = input(prompt) if channel is None else channel.read(prompt)
        except EOFError:
            sys.stdout.write("\n")
            sys.stdout.flush()
            return 0
        except KeyboardInterrupt:
            sys.stdout.write("\n")
            sys.stdout.flush()
            return 0
        command = line.strip()
        if command == "":
            continue
        if command in {"/exit", "/quit"}:
            agent.toolbox.close_jobs()
            return 0
        confirmer.reset()
        if command in {"/pwd", "/status"}:
            lines = [display.path]
            if command == "/status":
                lines.append(f"{agent.provider.name} · {agent.provider.model}")
                branch = display.current_branch()
                if branch:
                    lines.append(f"Branch {branch}")
            text = "\n".join(lines)
            print(text, flush=True)
            _reply(channel, command, text)
            continue
        if command == "/reset":
            note = agent.reset()
            print(note, flush=True)
            _reply(channel, "/reset", note)
            continue
        if command == "/resume":
            if not agent.pending():
                print("Nothing to resume.", flush=True)
                continue
            _, failed, interrupted = _run_turn(
                agent, display, notifier, channel, "/resume", agent.resume
            )
            _settle(notifier, channel, "/resume", failed, interrupted)
            continue
        if command == "/jobs" or command.startswith("/jobs "):
            ident = command[len("/jobs"):].strip()
            output = format_jobs(agent.toolbox.jobs_state(), ident or None)
            print(output, flush=True)
            _reply(channel, f"/jobs {ident}".strip(), output)
            continue
        if command == "/stop" or command.startswith("/stop "):
            ident = command[len("/stop"):].strip()
            if ident:
                output = agent.toolbox.stop_background(ident)
            else:
                results = agent.toolbox.stop_all()
                if not results:
                    output = "background: (none)"
                else:
                    output = "\n".join(f"{state} {job_id}" for job_id, state in results)
            print(output, flush=True)
            _reply(channel, f"/stop {ident}".strip(), output)
            continue
        matched = match_slash(command, agent.toolbox.skills)
        if matched is not None:
            name, arguments = matched
            outcome, failed, interrupted = _run_turn(
                agent,
                display,
                notifier,
                channel,
                command,
                lambda: agent.run_slash(command, name, arguments),
            )
            # A subagent skill with no arguments is refused without a notice.
            if not interrupted and not failed and outcome is None:
                continue
            _settle(notifier, channel, command, failed, interrupted)
            continue
        _, failed, interrupted = _run_turn(
            agent, display, notifier, channel, command, lambda: agent.ask(line)
        )
        _settle(notifier, channel, line, failed, interrupted)
