"""Behavior checks for the Foo AI specification."""

from __future__ import annotations

import base64
import errno
import http.client
import io
import json
import os
import select
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from foo_ai import __version__
from foo_ai.runner import run_until
from foo_ai.agent import Agent, _context_length_error
from foo_ai.cli import Confirmer, build_parser, main
from foo_ai.channel_client import TranscriptSink
from foo_ai.client import (
    TemporaryProviderError,
    ChatError,
    Client,
    Completion,
    _chat_messages,
    _chat_payload,
    _normalize_calls,
    _responses_input,
    _responses_payload,
)
from foo_ai.config import (
    ConfigError,
    Provider,
    completions_url,
    responses_url,
    known_providers,
    load_cli_settings,
    load_config,
    load_notify_settings,
    load_page_settings,
    load_page_workspace,
    merge_reasoning,
    save_notify_settings,
    save_page_settings,
    save_page_workspace,
    user_config_path,
    write_provider_settings,
)
from foo_ai.context import Context, TODO_NUDGE_PREFIX, _compress, transcript_chars
from foo_ai.mcp import McpPool, advertise_name, render_tool_result
from foo_ai.notify import Notifier, NotifyError
from foo_ai.prompt import SYSTEM_PROMPT
from foo_ai.session import Session, SessionSaveError
from foo_ai.skill import (
    ChildSink,
    RestrictedToolbox,
    command_allowed,
    load_skills,
    skills_banner,
    system_prompt,
    without_shell,
)
from foo_ai.tools import TOOL_SCHEMAS, Toolbox, format_jobs, parse_arguments
from foo_ai.usage import compact, format_usage_line, parse_usage

ECHO_MCP = Path(__file__).with_name("echo_mcp.py")

# Every launch reads its [cli] options and [notify] topic from the user's
# settings file, so a test run keeps them out of the developer's own file.
ISOLATED_CONFIG = tempfile.TemporaryDirectory(prefix="foo-ai-tests-")


def clean_env(extra: dict | None = None) -> dict:
    env = os.environ.copy()
    for key in list(env):
        if key.startswith("FOO_AI_"):
            del env[key]
    env["PYTHONPATH"] = str(ROOT)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    env["FOO_AI_CONFIG_DIR"] = ISOLATED_CONFIG.name
    if extra:
        env.update(extra)
    return env


def run_cli(
    args: list[str],
    cwd: Path,
    stdin: str | None = None,
    env: dict | None = None,
    timeout: float | None = None,
):
    return subprocess.run(
        [sys.executable, "-m", "foo_ai", *args],
        cwd=cwd,
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=clean_env(env),
        timeout=timeout,
    )


class Sink:
    def __init__(self):
        self.contents: list[str] = []
        self.reasonings: list[str] = []
        self.names: list[str] = []
        self.results: list[tuple[str, str]] = []
        self.statuses: list[str] = []

    def content(self, text: str) -> None:
        self.contents.append(text)

    def reasoning(self, text: str) -> None:
        self.reasonings.append(text)

    def tool_name(self, name: str) -> None:
        self.names.append(name)

    def tool_result(self, name: str, result: str) -> None:
        self.results.append((name, result))

    def status(self, text: str) -> None:
        self.statuses.append(text)


class ScriptedClient:
    def __init__(self, rounds):
        self.rounds = list(rounds)
        self.seen = []

    def complete(self, messages, tools, sink):
        self.seen.append({"messages": json.loads(json.dumps(messages)), "tools": tools, "sink": sink})
        item = self.rounds.pop(0)
        if isinstance(item, Exception):
            raise item
        if sink is not None and item.content:
            sink.content(item.content)
        for call in item.tool_calls:
            name = call["function"]["name"]
            if sink is not None and name:
                sink.tool_name(name)
        return item


def answer(text: str, usage: dict | None = None) -> Completion:
    return Completion(content=text, reasoning_content="", tool_calls=[], usage=usage)


def tool_call(name: str, arguments: str, call_id: str = "call_0") -> Completion:
    return Completion(
        content="",
        reasoning_content="thinking",
        tool_calls=[
            {
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": arguments},
            }
        ],
    )


class HttpScript(threading.Thread):
    def __init__(self, reply):
        super().__init__(daemon=True)
        self.reply = reply
        self.requests = []
        self._server = None
        self.ready = threading.Event()

    def run(self):
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                body = json.loads(raw.decode("utf-8"))
                parent.requests.append(
                    {
                        "path": self.path,
                        "headers": {key.lower(): value for key, value in self.headers.items()},
                        "body": body,
                    }
                )
                status, content_type, payload = parent.reply(body, parent.requests)
                data = payload if isinstance(payload, bytes) else payload.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, fmt, *args):
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        self.ready.set()
        self._server.serve_forever()

    def start_and_port(self) -> int:
        self.start()
        if not self.ready.wait(5):
            raise RuntimeError("test server did not start")
        return self.port

    def stop(self):
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()


def sse(*events: str) -> bytes:
    lines = []
    for event in events:
        lines.append(f"data: {event}")
    lines.append("data: [DONE]")
    lines.append("")
    return ("\n".join(lines)).encode("utf-8")


class PackageTests(unittest.TestCase):
    def test_version_and_prompt(self):
        self.assertIsNone(build_parser().get_default("max_steps"))
        self.assertIsNone(build_parser().get_default("launch"))
        self.assertEqual(build_parser().get_default("read_timeout"), 300.0)
        self.assertEqual(__version__, "0.1.0")
        self.assertFalse(SYSTEM_PROMPT.endswith("\n"))
        self.assertTrue(SYSTEM_PROMPT.startswith("You are Foo AI, a coding agent.\n"))
        self.assertIn("Use write_file only to create files.", SYSTEM_PROMPT)

    def test_cli_version_and_unknown_flag(self):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with mock.patch("sys.stdout", stdout), mock.patch("sys.stderr", stderr):
            code = main(["--version"])
        self.assertEqual(code, 0)
        self.assertEqual(stdout.getvalue(), f"Foo AI {__version__}\n")
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "foo-ai.toml").write_text("this is not toml {\n", encoding="utf-8")
            result = run_cli(["--version"], Path(directory))
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, f"Foo AI {__version__}\n")
        result = run_cli(["--not-a-flag"], Path(tempfile.mkdtemp()))
        self.assertEqual(result.returncode, 2)
        result = run_cli(["--max-steps", "0"], Path(tempfile.mkdtemp()))
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stderr, "max_steps must be a positive integer\n")
        result = run_cli(["--read-timeout", "-1"], Path(tempfile.mkdtemp()))
        self.assertEqual(result.returncode, 1)
        self.assertEqual(
            result.stderr, "read_timeout must be zero or a positive number of seconds\n"
        )

    def test_explicit_launch_dot_reads_foo_ai_toml_in_the_current_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "foo-ai.toml").write_text(
                '[providers.home]\nmodel = "from-here"\n',
                encoding="utf-8",
            )
            result = run_cli(["--launch", "."], Path(directory), stdin="/exit\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Foo AI · home · from-here\n", result.stdout)

    def test_launch_flag_reads_the_named_file_or_directory(self):
        with tempfile.TemporaryDirectory() as workspace, tempfile.TemporaryDirectory() as launch:
            (Path(workspace) / "foo-ai.toml").write_text(
                '[providers.home]\nmodel = "from-here"\n',
                encoding="utf-8",
            )
            (Path(launch) / "foo-ai.toml").write_text(
                '[providers.home]\nmodel = "from-launch"\n',
                encoding="utf-8",
            )
            named = run_cli(
                ["--launch", str(Path(launch) / "foo-ai.toml")],
                Path(workspace),
                stdin="/exit\n",
            )
            folder = run_cli(["--launch", launch], Path(workspace), stdin="/exit\n")
            with tempfile.TemporaryDirectory() as elsewhere:
                apart = run_cli(
                    ["--launch", str(Path(launch) / "foo-ai.toml"), "--workspace", workspace],
                    Path(elsewhere),
                    stdin="/exit\n",
                )
        self.assertEqual(named.returncode, 0, named.stderr)
        self.assertIn("Foo AI · home · from-launch\n", named.stdout)
        self.assertIn(f"Workspace {Path(workspace).resolve()}", named.stdout)
        self.assertEqual(folder.returncode, 0, folder.stderr)
        self.assertIn("Foo AI · home · from-launch\n", folder.stdout)
        self.assertEqual(apart.returncode, 0, apart.stderr)
        self.assertIn("Foo AI · home · from-launch\n", apart.stdout)
        self.assertIn(f"Workspace {Path(workspace).resolve()}", apart.stdout)

    def test_a_named_launch_file_that_cannot_be_read_exits_before_banner(self):
        with tempfile.TemporaryDirectory() as workspace, tempfile.TemporaryDirectory() as launch:
            missing = Path(launch) / "foo-ai.toml"
            result = run_cli(["--launch", str(missing)], Path(workspace), stdin="")
            self.assertEqual(result.returncode, 1)
            self.assertTrue(result.stderr.startswith(f"cannot read {missing}: "))
            self.assertNotIn("Foo AI", result.stdout)
            empty = run_cli(["--launch", launch], Path(workspace), stdin="")
        self.assertEqual(empty.returncode, 1)
        self.assertTrue(empty.stderr.startswith(f"cannot read {missing}: "))
        self.assertNotIn("Foo AI", empty.stdout)

    def test_a_relative_launch_path_is_from_the_current_directory(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "launch").mkdir()
            (Path(root) / "launch" / "foo-ai.toml").write_text(
                '[providers.home]\nmodel = "from-relative"\n',
                encoding="utf-8",
            )
            (Path(root) / "ws").mkdir()
            result = run_cli(
                ["--launch", "../launch/foo-ai.toml"],
                Path(root) / "ws",
                stdin="/exit\n",
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Foo AI · home · from-relative\n", result.stdout)

    def test_the_workspace_does_not_name_the_launch_file(self):
        with tempfile.TemporaryDirectory() as workspace, tempfile.TemporaryDirectory() as here:
            (Path(workspace) / "foo-ai.toml").write_text(
                '[providers.home]\nmodel = "from-workspace"\n',
                encoding="utf-8",
            )
            result = run_cli(["--workspace", workspace], Path(here), stdin="/exit\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Foo AI · home · DeepSeek-V4.1-Flash-1017\n", result.stdout)
        self.assertNotIn("from-workspace", result.stdout)

    def test_a_launch_file_that_cannot_be_parsed_exits_before_banner(self):
        with tempfile.TemporaryDirectory() as workspace, tempfile.TemporaryDirectory() as launch:
            broken = Path(launch) / "foo-ai.toml"
            broken.write_text("this is not toml {\n", encoding="utf-8")
            result = run_cli(["--launch", str(broken)], Path(workspace), stdin="")
        self.assertEqual(result.returncode, 1)
        self.assertTrue(result.stderr.startswith(f"{broken}: "))
        self.assertNotIn("Foo AI", result.stdout)

    def test_cli_defaults_are_separate_from_workspace_and_desktop(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as cwd:
            root, workspace = Path(directory), Path(cwd)
            env = {"FOO_AI_CONFIG_DIR": directory}
            (workspace / "foo-ai.toml").write_text("invalid toml", encoding="utf-8")
            (root / "foo-ai.toml").write_text("invalid toml", encoding="utf-8")
            cli = root / "cli"
            absent = run_cli([], workspace, stdin="/exit\n", env=env)
            self.assertEqual(absent.returncode, 0, absent.stderr)
            self.assertIn("Foo AI · home · DeepSeek-V4.1-Flash-1017", absent.stdout)
            self.assertEqual(absent.stderr, "")
            self.assertFalse(cli.exists())

            cli.mkdir()
            launch = cli / "foo-ai.toml"
            settings = cli / "cli.local.toml"
            launch.write_text('[providers.home]\nmodel = "personal"\n', encoding="utf-8")
            settings.write_text("[notify]\nenabled = true\n", encoding="utf-8")
            before = (launch.read_bytes(), settings.read_bytes())
            for args in ([], ["--launch", ""], ["--launch", "   "]):
                result = run_cli(args, workspace, stdin="/exit\n", env=env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("Foo AI · home · personal", result.stdout)
                self.assertIn("notification has no topic", result.stderr)
            override = workspace / "custom.toml"
            override.write_text('[providers.home]\nmodel = "custom"\n', encoding="utf-8")
            result = run_cli(["--launch", "custom.toml", "--config", "custom.toml"],
                             workspace, stdin="/exit\n", env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Foo AI · home · custom", result.stdout)
            self.assertEqual(result.stderr, "")
            self.assertEqual(before, (launch.read_bytes(), settings.read_bytes()))

    def test_the_launch_flag_drops_a_blank_value(self):
        from foo_ai.cli import _launch_flag

        self.assertIsNone(_launch_flag(None))
        self.assertIsNone(_launch_flag(""))
        self.assertIsNone(_launch_flag("   "))
        self.assertEqual(_launch_flag("../providers.toml"), Path("../providers.toml"))

    def test_workspace_config_error_exits_before_banner(self):
        with tempfile.TemporaryDirectory() as launch, tempfile.TemporaryDirectory() as workspace:
            (Path(workspace) / ".foo-ai.toml").write_text("[mcp.bad]\nenabled = true\n", encoding="utf-8")
            result = run_cli(["--workspace", workspace], Path(launch))
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stderr, "mcp bad: command is required\n")
        self.assertNotIn("Foo AI", result.stdout)

    def test_interactive_exit_and_reset(self):
        with tempfile.TemporaryDirectory() as directory:
            result = run_cli([], Path(directory), stdin="/reset\n/exit\n")
        self.assertEqual(result.returncode, 0)
        self.assertIn("Foo AI · home · DeepSeek-V4.1-Flash-1017\n", result.stdout)
        self.assertIn("Workspace ", result.stdout)
        self.assertIn(
            "/exit to quit, /reset to clear the conversation, /resume to answer the unfinished turn, /jobs to list background commands, /stop to stop one, /pwd to print the workspace path, /status to show the provider, model and branch.\n",
            result.stdout,
        )
        self.assertIn("Skills: /explore, /review.\n", result.stdout)
        self.assertIn("\n> ", result.stdout)
        self.assertIn("Conversation cleared.\n", result.stdout)

    def test_cli_prints_successful_background_results_in_full(self):
        from foo_ai.cli import CliSink

        stdout = io.StringIO()
        sink = CliSink(False, False)
        with mock.patch("sys.stdout", stdout):
            sink.tool_result("shell", "started bg-1\ncmd")
            sink.tool_result("shell", "stopped bg-1")
            sink.tool_result("shell", "done\n[exit 0]")
            sink.tool_result("shell", "error: no background command bg-9")
        output = stdout.getvalue()
        self.assertIn("started bg-1\ncmd", output)
        self.assertIn("stopped bg-1", output)
        self.assertEqual(output.count("← shell"), 2)
        self.assertNotIn("error: no background command bg-9", output)


class LockTests(unittest.TestCase):
    """One launch per workspace: a second one stops instead of hanging."""

    def start_cli(self, workspace: Path):
        """Start the interactive CLI and wait until it is ready for a prompt."""
        child = subprocess.Popen(
            [sys.executable, "-m", "foo_ai"],
            cwd=workspace,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=clean_env(),
        )
        while True:
            line = child.stdout.readline()
            if line == "" or line.startswith("Workspace "):
                break
        if child.poll() is not None:
            self.fail(child.communicate()[1])
        return child

    @staticmethod
    def stop_cli(child) -> None:
        if child.poll() is None:
            child.terminate()
        try:
            child.communicate(timeout=15)
        except subprocess.TimeoutExpired:  # pragma: no cover - defensive
            child.kill()
            child.communicate()

    def test_a_second_acquire_is_refused_until_the_first_releases(self):
        from foo_ai.lock import FileLock

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".foo-ai" / "launch.lock"
            first = FileLock(path)
            second = FileLock(path)
            self.assertTrue(first.acquire())
            try:
                self.assertFalse(second.acquire())
            finally:
                first.release()
            self.assertTrue(second.acquire())
            second.release()
            self.assertTrue(path.is_file())

    def test_a_lock_file_that_cannot_be_opened_exits_one(self):
        stderr = io.StringIO()
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch("foo_ai.lock.FileLock.acquire", side_effect=OSError("denied")), mock.patch(
                "sys.stderr", stderr
            ):
                code = main(["--workspace", directory])
        self.assertEqual(code, 1)
        self.assertEqual(stderr.getvalue(), "cannot lock the workspace: denied\n")

    def test_a_workspace_another_program_holds_exits_one(self):
        from foo_ai.lock import lock_workspace

        stderr = io.StringIO()
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory).resolve()
            held = lock_workspace(workspace)
            try:
                with mock.patch("sys.stderr", stderr):
                    code = main(["--workspace", str(workspace)])
            finally:
                held.release()
        self.assertEqual(code, 1)
        self.assertEqual(stderr.getvalue(), f"Foo AI is already running in {workspace}\n")

    def test_a_second_launch_in_the_workspace_exits_one(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            child = self.start_cli(workspace)
            try:
                self.assertTrue((workspace / ".foo-ai" / "launch.lock").is_file())
                second = run_cli([], workspace, stdin="")
            finally:
                self.stop_cli(child)
        self.assertEqual(second.returncode, 1, second.stderr)
        self.assertEqual(
            second.stderr,
            f"Foo AI is already running in {workspace.resolve()}\n",
        )
        self.assertNotIn("Foo AI ·", second.stdout)
        self.assertNotIn("\n> ", second.stdout)

    def test_another_workspace_still_starts(self):
        with tempfile.TemporaryDirectory() as running, tempfile.TemporaryDirectory() as other:
            child = self.start_cli(Path(running))
            try:
                result = run_cli([], Path(other), stdin="/exit\n")
            finally:
                self.stop_cli(child)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Workspace ", result.stdout)
        self.assertIn("\n> ", result.stdout)


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self._env = os.environ.copy()
        for key in list(os.environ):
            if key.startswith("FOO_AI_"):
                del os.environ[key]

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env)

    def test_a_named_launch_file_replaces_the_directory_file(self):
        with tempfile.TemporaryDirectory() as current, tempfile.TemporaryDirectory() as launch:
            here = Path(current)
            (here / "foo-ai.toml").write_text(
                '[providers.home]\nmodel = "from-here"\nmax_steps = 40\n',
                encoding="utf-8",
            )
            named = Path(launch) / "providers.toml"
            named.write_text(
                '[providers.home]\nmodel = "from-launch"\nmax_steps = 50\n'
                '[mcp.demo]\nenabled = true\ncommand = "python"\n',
                encoding="utf-8",
            )
            workspace = here / "repo"
            workspace.mkdir()
            (workspace / ".foo-ai.toml").write_text("max_steps = 80\n", encoding="utf-8")
            config = load_config(directory=here, launch_file=named, workspace=workspace)
            with self.assertRaises(ConfigError) as caught:
                load_config(launch_file=here / "missing.toml")
        self.assertEqual(config.provider.model, "from-launch")
        self.assertEqual(config.max_steps, 80)
        self.assertEqual([server.name for server in config.mcp_servers], ["demo"])
        self.assertTrue(str(caught.exception).startswith("cannot read "))

    def test_a_launch_directory_stands_for_the_file_inside_it(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "foo-ai.toml").write_text(
                '[providers.home]\nmodel = "from-folder"\n',
                encoding="utf-8",
            )
            config = load_config(launch_file=folder)
            empty = folder / "empty"
            empty.mkdir()
            missing = empty / "foo-ai.toml"
            with self.assertRaises(ConfigError) as no_file:
                load_config(launch_file=empty)
            nested = folder / "nested"
            (nested / "foo-ai.toml").mkdir(parents=True)
            with self.assertRaises(ConfigError) as not_a_file:
                load_config(launch_file=nested)
            broken = folder / "broken"
            broken.mkdir()
            (broken / "foo-ai.toml").write_text("this is not toml {\n", encoding="utf-8")
            with self.assertRaises(ConfigError) as parse_error:
                load_config(launch_file=broken)
        self.assertEqual(config.provider.model, "from-folder")
        self.assertTrue(str(no_file.exception).startswith(f"cannot read {missing}: "))
        self.assertTrue(
            str(not_a_file.exception).startswith(f"cannot read {nested / 'foo-ai.toml'}: ")
        )
        self.assertTrue(str(parse_error.exception).startswith(f"{broken / 'foo-ai.toml'}: "))

    def test_a_launch_path_expands_a_tilde(self):
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / "foo-ai.toml"
            file.write_text('[providers.home]\nmodel = "from-home"\n', encoding="utf-8")
            with mock.patch("pathlib.Path.expanduser", return_value=file):
                config = load_config(launch_file=Path("~/foo-ai.toml"))
        self.assertEqual(config.provider.model, "from-home")

    def test_the_launch_file_names_itself_in_its_errors(self):
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / "providers.toml"
            file.write_text("this is not toml {\n", encoding="utf-8")
            with self.assertRaises(ConfigError) as caught:
                load_config(launch_file=file)
            self.assertTrue(str(caught.exception).startswith(f"{file}: "))
            for text, message in {
                "mcp = []\n": "mcp must be a table of servers, for example [mcp.whitaker]",
                "providers = []\n": "providers must be a table",
                "max_steps = 0\n": "max_steps must be a positive integer",
            }.items():
                file.write_text(text, encoding="utf-8")
                with self.assertRaises(ConfigError) as caught:
                    load_config(launch_file=file)
                self.assertEqual(str(caught.exception), f"{file}: {message}")

    def test_unknown_provider_is_sorted(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "foo-ai.toml").write_text('default_provider = "nope"\n', encoding="utf-8")
            with self.assertRaises(ConfigError) as caught:
                load_config(directory=path)
        self.assertEqual(
            str(caught.exception),
            "unknown provider 'nope'; known providers: deepseek-flash_1, home",
        )

    def test_file_env_and_context_window(self):
        text = """
default_provider = "local"

[providers.local]
base_url = "http://127.0.0.1:9/v1"
model = "custom-model"
context_window = "1_000_000"
api_key = "secret"

[providers.blank]
context_window = true

[providers.neg]
context_window = -4

[providers.frac]
context_window = 10.9
"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "foo-ai.toml").write_text(text, encoding="utf-8")
            config = load_config(directory=path)
            self.assertEqual(config.provider.name, "local")
            self.assertEqual(config.provider.model, "custom-model")
            self.assertEqual(config.provider.context_window, 1_000_000)
            self.assertEqual(config.provider.api_key, "secret")
            self.assertEqual(
                config.provider.extra_body,
                {"chat_template_kwargs": {"reasoning_effort": "max", "thinking": True}},
            )
            os.environ["FOO_AI_MODEL"] = "override-model"
            os.environ["FOO_AI_BASE_URL"] = "http://127.0.0.1:9/v1"
            os.environ["FOO_AI_API_KEY"] = ""
            os.environ["FOO_AI_PROVIDER"] = "deepseek-flash_1"
            selected = load_config(directory=path)
            self.assertEqual(selected.provider.name, "deepseek-flash_1")
            self.assertEqual(selected.provider.model, "override-model")
            self.assertEqual(selected.provider.api_key, "")
            self.assertEqual(selected.provider.extra_body, {})
            flagged = load_config("home", directory=path)
            self.assertEqual(flagged.provider.name, "home")
            catalog = load_config("blank", directory=path)
            self.assertEqual(catalog.provider.context_window, 0)
            self.assertEqual(load_config("neg", directory=path).provider.context_window, 0)
            self.assertEqual(load_config("frac", directory=path).provider.context_window, 10)

    def test_legacy_provider_and_mcp_table(self):
        text = """
[providers.home]
model = "from-table"

[provider]
name = "legacy"
model = "from-legacy"

[mcp.skip]
enabled = 1
args = [true]

[mcp.off]
enabled = false

[mcp.demo]
enabled = true
command = "python"
args = "server.py"
timeout_seconds = 60.9

[mcp.demo.env]
PYTHONUNBUFFERED = "1"
"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "foo-ai.toml").write_text(text, encoding="utf-8")
            config = load_config(directory=path)
        self.assertEqual(config.provider.name, "legacy")
        self.assertEqual(config.provider.model, "from-legacy")
        self.assertEqual(len(config.mcp_servers), 1)
        server = config.mcp_servers[0]
        self.assertEqual(server.name, "demo")
        self.assertEqual(server.args, ["server.py"])
        self.assertEqual(server.timeout, 60)
        self.assertEqual(server.env, {"PYTHONUNBUFFERED": "1"})

    def test_mcp_config_errors(self):
        cases = {
            "[mcp.bad]\nenabled = true\ncommand = 1\n": "mcp bad: command is required",
            "[mcp.bad]\nenabled = true\ncommand = \"x\"\nargs = [true]\n": "mcp bad: args must be an array of strings",
            "[mcp.bad]\nenabled = true\ncommand = \"x\"\ntimeout_seconds = 0\n": "mcp bad: timeout_seconds must be a positive number of seconds",
            "[mcp.bad]\nenabled = true\ncommand = \"x\"\ntimeout_seconds = true\n": "mcp bad: timeout_seconds must be a positive number of seconds",
            "[mcp.bad]\nenabled = true\ncommand = \"x\"\nenv = \"nope\"\n": "mcp bad: env must be a table of strings",
            "mcp = {bad = \"x\"}\n": "mcp bad: expected a table with command and args",
        }
        for text, message in cases.items():
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory)
                (path / "foo-ai.toml").write_text(text, encoding="utf-8")
                with self.assertRaises(ConfigError) as caught:
                    load_config(directory=path)
            self.assertEqual(str(caught.exception), message)

    def test_workspace_mcp_overlay(self):
        launch = """
default_provider = "home"

[providers.home]
model = "from-launch"

[mcp.whitaker]
enabled = false
command = "docker"
args = ["exec", "-i", "whitaker-mcp", "python"]
timeout_seconds = 120

[mcp.demo]
enabled = true
command = "python"
args = ["demo.py"]

[mcp.demo.env]
KEEP = "1"

[mcp.broken]
enabled = true
command = "python"
args = [true]
"""
        overlay = """
default_provider = "deepseek-flash_1"

[providers.home]
model = "from-workspace"

[mcp.whitaker]
enabled = true

[mcp.demo.env]
ADDED = "3"

[mcp.broken]
enabled = false

[mcp.extra]
enabled = true
command = "python"
args = ["extra.py"]
timeout_seconds = 15

[mcp.skip]
enabled = 1
args = [true]
"""
        with tempfile.TemporaryDirectory() as launch_dir, tempfile.TemporaryDirectory() as workspace_dir:
            launch_path = Path(launch_dir)
            workspace = Path(workspace_dir)
            (launch_path / "foo-ai.toml").write_text(
                '[mcp.demo]\nenabled = true\ncommand = "python"\nargs = ["demo.py"]\n',
                encoding="utf-8",
            )
            untouched = load_config(directory=launch_path, workspace=workspace)
            self.assertEqual([server.name for server in untouched.mcp_servers], ["demo"])
            (launch_path / "foo-ai.toml").write_text(launch, encoding="utf-8")
            (workspace / ".foo-ai.toml").write_text(overlay, encoding="utf-8")
            config = load_config(directory=launch_path, workspace=workspace)
        self.assertEqual(config.provider.name, "home")
        self.assertEqual(config.provider.model, "from-launch")
        self.assertEqual([server.name for server in config.mcp_servers], ["whitaker", "demo", "extra"])
        whitaker = config.mcp_servers[0]
        self.assertEqual(whitaker.command, "docker")
        self.assertEqual(whitaker.args, ["exec", "-i", "whitaker-mcp", "python"])
        self.assertEqual(whitaker.timeout, 120)
        self.assertEqual(config.mcp_servers[1].env, {"ADDED": "3"})
        self.assertEqual(config.mcp_servers[2].args, ["extra.py"])
        self.assertEqual(config.mcp_servers[2].timeout, 15)

    def test_workspace_mcp_overlay_errors(self):
        with tempfile.TemporaryDirectory() as launch_dir, tempfile.TemporaryDirectory() as workspace_dir:
            launch_path = Path(launch_dir)
            workspace = Path(workspace_dir)
            (launch_path / "foo-ai.toml").write_text('default_provider = "home"\n', encoding="utf-8")
            (workspace / ".foo-ai.toml").write_text("this is not toml {\n", encoding="utf-8")
            with self.assertRaises(ConfigError) as caught:
                load_config(directory=launch_path, workspace=workspace)
            self.assertTrue(str(caught.exception).startswith(".foo-ai.toml: "))
            (workspace / ".foo-ai.toml").write_text("mcp = []\n", encoding="utf-8")
            with self.assertRaises(ConfigError) as caught:
                load_config(directory=launch_path, workspace=workspace)
            self.assertEqual(
                str(caught.exception),
                ".foo-ai.toml: mcp must be a table of servers, for example [mcp.whitaker]",
            )
            (workspace / ".foo-ai.toml").write_text("[mcp.whitaker]\nenabled = true\n", encoding="utf-8")
            with self.assertRaises(ConfigError) as caught:
                load_config(directory=launch_path, workspace=workspace)
            self.assertEqual(str(caught.exception), "mcp whitaker: command is required")

    def test_max_steps_from_files(self):
        with tempfile.TemporaryDirectory() as launch_dir, tempfile.TemporaryDirectory() as workspace_dir:
            launch = Path(launch_dir)
            workspace = Path(workspace_dir)
            self.assertEqual(load_config(directory=launch, workspace=workspace).max_steps, 200)
            (launch / "foo-ai.toml").write_text("max_steps = 50\n", encoding="utf-8")
            self.assertEqual(load_config(directory=launch, workspace=workspace).max_steps, 50)
            (workspace / ".foo-ai.toml").write_text("max_steps = 80\n", encoding="utf-8")
            self.assertEqual(load_config(directory=launch, workspace=workspace).max_steps, 80)
            (workspace / ".foo-ai.toml").write_text("max_steps = 0\n", encoding="utf-8")
            with self.assertRaises(ConfigError) as caught:
                load_config(directory=launch, workspace=workspace)
            self.assertEqual(str(caught.exception), ".foo-ai.toml: max_steps must be a positive integer")
            (launch / "foo-ai.toml").write_text("max_steps = true\n", encoding="utf-8")
            with self.assertRaises(ConfigError) as caught:
                load_config(directory=launch)
            self.assertEqual(
                str(caught.exception),
                f"{launch / 'foo-ai.toml'}: max_steps must be a positive integer",
            )

    def test_completions_url(self):
        self.assertEqual(
            completions_url("https://api.deepseek.com/v1"),
            "https://api.deepseek.com/v1/chat/completions",
        )
        self.assertEqual(
            completions_url("http://127.0.0.1:8100/v1/"),
            "http://127.0.0.1:8100/v1/chat/completions",
        )
        self.assertEqual(
            completions_url("http://127.0.0.1:8100/v1/chat/completions"),
            "http://127.0.0.1:8100/v1/chat/completions",
        )
        self.assertEqual(
            completions_url("http://127.0.0.1:8100/v1/chat/completions/"),
            "http://127.0.0.1:8100/v1/chat/completions",
        )

    def test_responses_api_is_opt_in(self):
        text = """
default_provider = "openai"

[providers.openai]
base_url = "https://api.openai.com/v1"
model = "gpt-6.2-sol"
api = "responses"

[providers.openai.extra_body]
reasoning_effort = "high"
"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            file = path / "foo-ai.toml"
            file.write_text(text, encoding="utf-8")
            config = load_config(directory=path)
            self.assertEqual(config.provider.api, "responses")
            self.assertEqual(config.provider.extra_body, {"reasoning_effort": "high"})
            file.write_text('default_provider = "home"\n[providers.home]\napi = "sockets"\n', encoding="utf-8")
            with self.assertRaises(ConfigError) as caught:
                load_config(directory=path)
            self.assertEqual(str(caught.exception), f'{file}: api must be "chat" or "responses"')
        self.assertEqual(responses_url("https://api.openai.com/v1"), "https://api.openai.com/v1/responses")
        self.assertEqual(responses_url("https://api.openai.com/v1/"), "https://api.openai.com/v1/responses")
        self.assertEqual(
            responses_url("https://api.openai.com/v1/responses"),
            "https://api.openai.com/v1/responses",
        )
        self.assertEqual(
            responses_url("https://api.openai.com/v1/chat/completions"),
            "https://api.openai.com/v1/responses",
        )
        self.assertEqual(
            responses_url("https://api.openai.com/v1/chat/completions/"),
            "https://api.openai.com/v1/responses",
        )


class SettingsFileTests(unittest.TestCase):
    """The file the desktop page writes: where it sits, what it overrides, how it is written."""

    def test_the_path_follows_the_environment(self):
        with tempfile.TemporaryDirectory() as folder:
            with mock.patch.dict(os.environ, {"FOO_AI_CONFIG_DIR": folder}):
                self.assertEqual(user_config_path(), Path(folder) / "foo-ai.toml")

    def test_the_page_settings_override_the_launch_file(self):
        with tempfile.TemporaryDirectory() as folder:
            launch = Path(folder)
            (launch / "foo-ai.toml").write_text(
                'default_provider = "home"\n[providers.home]\nmodel = "from-launch"\n',
                encoding="utf-8",
                newline="\n",
            )
            settings = launch / "settings.toml"
            settings.write_text(
                'default_provider = "home"\n'
                '[providers.home]\nbase_url = "http://127.0.0.1:9/v1"\nmodel = "from-page"\n',
                encoding="utf-8",
                newline="\n",
            )
            config = load_config(directory=launch, user_config=settings)
        self.assertEqual(config.provider.name, "home")
        self.assertEqual(config.provider.model, "from-page")
        self.assertEqual(config.provider.base_url, "http://127.0.0.1:9/v1")

    def test_a_provider_the_page_does_not_name_still_comes_from_the_launch_file(self):
        with tempfile.TemporaryDirectory() as folder:
            launch = Path(folder)
            (launch / "foo-ai.toml").write_text(
                '[providers.deepseek-flash_1]\nmodel = "from-launch"\n',
                encoding="utf-8",
                newline="\n",
            )
            settings = launch / "settings.toml"
            settings.write_text(
                '[providers.home]\nmodel = "from-page"\n', encoding="utf-8", newline="\n"
            )
            deepseek = load_config("deepseek-flash_1", directory=launch, user_config=settings)
            home = load_config("home", directory=launch, user_config=settings)
        self.assertEqual(deepseek.provider.model, "from-launch")
        self.assertEqual(home.provider.model, "from-page")

    def test_the_cli_does_not_read_the_page_settings(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            page = home / "page-settings"
            page.mkdir()
            (page / "foo-ai.toml").write_text(
                'default_provider = "deepseek-flash_1"\n'
                '[providers.deepseek-flash_1]\nmodel = "from-page"\n',
                encoding="utf-8",
                newline="\n",
            )
            with mock.patch.dict(os.environ, {"FOO_AI_CONFIG_DIR": str(page)}):
                config = load_config(directory=home)
        self.assertEqual(config.provider.name, "home")
        self.assertEqual(config.provider.model, "DeepSeek-V4.1-Flash-1017")

    def test_a_missing_settings_file_changes_nothing(self):
        with tempfile.TemporaryDirectory() as folder:
            config = load_config(directory=Path(folder), user_config=Path(folder) / "nothing.toml")
        self.assertEqual(config.provider.name, "home")
        self.assertEqual(config.provider.model, "DeepSeek-V4.1-Flash-1017")

    def test_the_settings_file_carries_no_mcp_servers_and_no_budget(self):
        with tempfile.TemporaryDirectory() as folder:
            settings = Path(folder) / "settings.toml"
            settings.write_text(
                'max_steps = 7\n[mcp.demo]\nenabled = true\ncommand = "python"\n',
                encoding="utf-8",
                newline="\n",
            )
            config = load_config(directory=Path(folder), user_config=settings)
        self.assertEqual(config.mcp_servers, [])
        self.assertEqual(config.max_steps, 200)

    def test_a_broken_settings_file_names_the_file(self):
        with tempfile.TemporaryDirectory() as folder:
            settings = Path(folder) / "settings.toml"
            settings.write_text("providers = 3\n", encoding="utf-8", newline="\n")
            with self.assertRaises(ConfigError) as caught:
                load_config(directory=Path(folder), user_config=settings)
        self.assertIn(str(settings), str(caught.exception))
        self.assertIn("providers must be a table", str(caught.exception))

    def test_the_settings_file_names_the_providers_it_adds(self):
        with tempfile.TemporaryDirectory() as folder:
            settings = Path(folder) / "settings.toml"
            settings.write_text('[providers.work]\nmodel = "m"\n', encoding="utf-8", newline="\n")
            self.assertEqual(
                known_providers(Path(folder), user_config=settings),
                ["deepseek-flash_1", "home", "work"],
            )

    def test_writing_a_provider_round_trips(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "nested" / "foo-ai.toml"
            write_provider_settings(
                path,
                "deepseek-flash_1",
                base_url="https://api.deepseek.com/v1",
                model="deepseek-flash",
                context_window=128_000,
                api_key="sk-test",
            )
            text = path.read_text(encoding="utf-8")
            config = load_config(directory=Path(folder), user_config=path)
        self.assertEqual(tomllib.loads(text)["default_provider"], "deepseek-flash_1")
        self.assertEqual(config.provider.name, "deepseek-flash_1")
        self.assertEqual(config.provider.base_url, "https://api.deepseek.com/v1")
        self.assertEqual(config.provider.model, "deepseek-flash")
        self.assertEqual(config.provider.context_window, 128_000)
        self.assertEqual(config.provider.api_key, "sk-test")
        self.assertNotIn("extra_body", tomllib.loads(text)["providers"]["deepseek-flash_1"])

    def test_writing_home_records_the_thinking_flags_the_request_sends(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "foo-ai.toml"
            write_provider_settings(
                path,
                "home",
                base_url="http://100.109.56.33:8100/v1",
                model="DeepSeek-V4.1-Flash-1017",
                context_window=1_000_000,
                extra_body={"chat_template_kwargs": {"reasoning_effort": "max", "thinking": True}},
            )
            saved = tomllib.loads(path.read_text(encoding="utf-8"))
            write_provider_settings(
                path,
                "home",
                base_url="http://100.109.56.33:8100/v1",
                model="DeepSeek-V4.1-Flash-1017",
                context_window=1_000_000,
                extra_body={"chat_template_kwargs": {"reasoning_effort": "low", "thinking": False}},
            )
            kept = tomllib.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(
            saved["providers"]["home"]["extra_body"],
            {"chat_template_kwargs": {"reasoning_effort": "max", "thinking": True}},
        )
        self.assertEqual(kept["providers"]["home"]["extra_body"], saved["providers"]["home"]["extra_body"])

    def test_merge_reasoning_edits_only_the_two_fields_the_sheet_shows(self):
        body = {
            "temperature": 0.2,
            "chat_template_kwargs": {
                "reasoning_effort": "max",
                "thinking": True,
                "enable_thinking": False,
            },
        }
        merged = merge_reasoning(body, {"reasoning_effort": "low", "thinking": False})
        self.assertEqual(
            merged,
            {
                "temperature": 0.2,
                "chat_template_kwargs": {
                    "reasoning_effort": "low",
                    "thinking": False,
                    "enable_thinking": False,
                },
            },
        )
        # The caller's body is left as it was.
        self.assertEqual(body["chat_template_kwargs"]["reasoning_effort"], "max")

    def test_merge_reasoning_drops_a_blank_effort(self):
        body = {"chat_template_kwargs": {"reasoning_effort": "max", "thinking": True}}
        merged = merge_reasoning(body, {"reasoning_effort": "", "thinking": True})
        self.assertEqual(merged, {"chat_template_kwargs": {"thinking": True}})
        only_thinking = merge_reasoning({}, {"thinking": False})
        self.assertEqual(only_thinking, {"chat_template_kwargs": {"thinking": False}})

    def test_writing_the_edited_body_replaces_the_stored_one(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "foo-ai.toml"
            path.write_text(
                "[providers.home.extra_body]\n"
                'stream_options = { include_usage = true }\n\n'
                "[providers.home.extra_body.chat_template_kwargs]\n"
                "thinking = true\n",
                encoding="utf-8",
                newline="\n",
            )
            write_provider_settings(
                path,
                "home",
                base_url="http://127.0.0.1:9/v1",
                model="m",
                context_window=1000,
                extra_body={
                    "stream_options": {"include_usage": True},
                    "chat_template_kwargs": {"reasoning_effort": "low", "thinking": False},
                },
                replace_extra_body=True,
            )
            saved = tomllib.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(
            saved["providers"]["home"]["extra_body"],
            {
                "stream_options": {"include_usage": True},
                "chat_template_kwargs": {"reasoning_effort": "low", "thinking": False},
            },
        )

    def test_writing_keeps_the_other_tables_and_the_stored_key(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "foo-ai.toml"
            path.write_text(
                'default_provider = "home"\n\n'
                '[providers.home]\nmodel = "kept"\napi_key = "kept-key"\n\n'
                "[providers.home.extra_body.chat_template_kwargs]\nthinking = true\n",
                encoding="utf-8",
                newline="\n",
            )
            write_provider_settings(
                path,
                "home",
                base_url="http://127.0.0.1:9/v1",
                model="changed",
                context_window=0,
            )
            kept = tomllib.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(kept["providers"]["home"]["api_key"], "kept-key")
            self.assertEqual(
                kept["providers"]["home"]["extra_body"],
                {"chat_template_kwargs": {"thinking": True}},
            )
            write_provider_settings(
                path,
                "home",
                base_url="http://127.0.0.1:9/v1",
                model="changed",
                context_window=0,
                api_key="",
            )
            cleared = tomllib.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(cleared["default_provider"], "home")
        self.assertEqual(cleared["providers"]["home"]["model"], "changed")
        self.assertEqual(cleared["providers"]["home"]["api_key"], "")

    def test_the_page_options_round_trip(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "foo-ai.toml"
            save_page_settings(path, thinking=True, verbose=False, yes=True)
            self.assertEqual(
                load_page_settings(path),
                {"thinking": True, "verbose": False, "yes": True},
            )
            write_provider_settings(
                path,
                "home",
                base_url="http://127.0.0.1:9/v1",
                model="m",
                context_window=1,
            )
            kept = tomllib.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(kept["page"], {"thinking": True, "verbose": False, "yes": True})
            self.assertEqual(kept["providers"]["home"]["model"], "m")
            save_page_settings(path, thinking=False, verbose=True, yes=False)
            self.assertEqual(
                load_page_settings(path),
                {"thinking": False, "verbose": True, "yes": False},
            )
            saved = tomllib.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(saved["providers"]["home"]["model"], "m")

    def test_the_notification_settings_round_trip(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "foo-ai.toml"
            save_notify_settings(path, enabled=True, topic="foo-desk")
            self.assertEqual(load_notify_settings(path), {"enabled": True, "topic": "foo-desk"})
            save_page_settings(path, thinking=True, verbose=False, yes=False)
            kept = tomllib.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(kept["notify"], {"enabled": True, "topic": "foo-desk"})
            self.assertTrue(kept["page"]["thinking"])
            save_notify_settings(path, enabled=False, topic="foo-desk")
            self.assertEqual(
                load_notify_settings(path), {"enabled": False, "topic": "foo-desk"}
            )
            self.assertTrue(load_page_settings(path)["thinking"])

    def test_a_value_the_file_cannot_encode_is_refused_without_a_temp_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "foo-ai.toml"
            with self.assertRaises(ConfigError) as caught:
                save_notify_settings(path, enabled=True, topic=chr(0xD800) + "a" * 20)
            self.assertIn("cannot write", str(caught.exception))
            self.assertFalse(path.exists())
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_a_broken_notification_table_does_not_stop_a_launch(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "foo-ai.toml"
            path.write_text(
                '[notify]\nenabled = "yes"\ntopic = "has space"\nextra = "keep"\n',
                encoding="utf-8",
                newline="\n",
            )
            self.assertEqual(load_notify_settings(path), {"enabled": False, "topic": ""})
            save_notify_settings(path, enabled=True, topic="foo-desk")
            kept = tomllib.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(kept["notify"]["extra"], "keep")
            self.assertEqual(kept["notify"]["topic"], "foo-desk")
            path.write_text("notify = true\n", encoding="utf-8", newline="\n")
            with self.assertRaises(ConfigError) as caught:
                load_notify_settings(path)
            self.assertIn(str(path), str(caught.exception))
            self.assertIn("notify must be a table", str(caught.exception))
        self.assertEqual(load_notify_settings(None), {"enabled": False, "topic": ""})

    def test_a_missing_settings_file_leaves_the_options_off(self):
        with tempfile.TemporaryDirectory() as folder:
            missing = Path(folder) / "nothing.toml"
            self.assertEqual(
                load_page_settings(missing),
                {"thinking": False, "verbose": False, "yes": False},
            )
        self.assertEqual(load_page_settings(None)["thinking"], False)

    def test_a_non_boolean_option_stays_off(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "foo-ai.toml"
            path.write_text(
                '[page]\nthinking = "yes"\nverbose = 1\nyes = true\n',
                encoding="utf-8",
                newline="\n",
            )
            self.assertEqual(
                load_page_settings(path),
                {"thinking": False, "verbose": False, "yes": True},
            )

    def test_a_page_that_is_not_a_table_names_the_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "foo-ai.toml"
            path.write_text("page = 3\n", encoding="utf-8", newline="\n")
            with self.assertRaises(ConfigError) as caught:
                load_page_settings(path)
        self.assertIn(str(path), str(caught.exception))
        self.assertIn("page must be a table", str(caught.exception))

    def test_the_cli_options_are_read_beside_the_page_and_kept(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "foo-ai.toml"
            path.write_text(
                "[cli]\nthinking = true\nverbose = false\nyes = true\n",
                encoding="utf-8",
                newline="\n",
            )
            self.assertEqual(
                load_cli_settings(path),
                {"thinking": True, "verbose": False, "yes": True},
            )
            self.assertEqual(
                load_page_settings(path),
                {"thinking": False, "verbose": False, "yes": False},
            )
            save_page_settings(path, thinking=True, verbose=True, yes=False)
            save_notify_settings(path, enabled=True, topic="foo-desk")
            kept = tomllib.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(kept["cli"], {"thinking": True, "verbose": False, "yes": True})
            self.assertEqual(
                load_cli_settings(path),
                {"thinking": True, "verbose": False, "yes": True},
            )
        self.assertEqual(
            load_cli_settings(None), {"thinking": False, "verbose": False, "yes": False}
        )

    def test_a_cli_may_spell_show_thinking(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "foo-ai.toml"
            path.write_text(
                '[cli]\nshow-thinking = true\nverbose = "yes"\nyes = 1\n',
                encoding="utf-8",
                newline="\n",
            )
            self.assertEqual(
                load_cli_settings(path),
                {"thinking": True, "verbose": False, "yes": False},
            )
            path.write_text(
                "[cli]\nthinking = false\nshow-thinking = true\n",
                encoding="utf-8",
                newline="\n",
            )
            self.assertFalse(load_cli_settings(path)["thinking"])

    def test_a_cli_that_is_not_a_table_names_the_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "foo-ai.toml"
            path.write_text("cli = true\n", encoding="utf-8", newline="\n")
            with self.assertRaises(ConfigError) as caught:
                load_cli_settings(path)
        self.assertIn(str(path), str(caught.exception))
        self.assertIn("cli must be a table", str(caught.exception))

    def test_the_page_workspace_round_trips_beside_the_providers(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "foo-ai.toml"
            workspace = Path(folder) / "project"
            workspace.mkdir()
            self.assertIsNone(load_page_workspace(path))
            save_page_workspace(path, workspace)
            self.assertEqual(load_page_workspace(path), workspace)
            write_provider_settings(
                path,
                "home",
                base_url="http://127.0.0.1:9/v1",
                model="m",
                context_window=1,
            )
            save_page_settings(path, thinking=True, verbose=False, yes=True)
            self.assertEqual(load_page_workspace(path), workspace)
            kept = tomllib.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(Path(kept["workspace"]), workspace)
            self.assertEqual(kept["default_provider"], "home")
            self.assertEqual(kept["page"], {"thinking": True, "verbose": False, "yes": True})

    def test_a_workspace_value_that_is_not_a_folder_name_reads_as_none(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "foo-ai.toml"
            self.assertIsNone(load_page_workspace(None))
            for text in ('workspace = "   "\n', "workspace = 7\n", 'workspace = ""\n'):
                path.write_text(text, encoding="utf-8", newline="\n")
                self.assertIsNone(load_page_workspace(path), text)

    def test_a_quote_and_a_newline_in_a_value_round_trip(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "foo-ai.toml"
            write_provider_settings(
                path,
                "home",
                base_url='https://api.example.com/v1?q="x"',
                model='line\n"two"',
                context_window=1,
            )
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data["providers"]["home"]["base_url"], 'https://api.example.com/v1?q="x"')
        self.assertEqual(data["providers"]["home"]["model"], 'line\n"two"')


class UsageTests(unittest.TestCase):
    def test_sample_lines(self):
        usage = parse_usage(
            {
                "prompt_tokens": 178100,
                "completion_tokens": 624,
                "prompt_cache_hit_tokens": 175641,
                "prompt_cache_miss_tokens": 2459,
                "completion_tokens_details": {"reasoning_tokens": 10},
            }
        )
        self.assertEqual(
            format_usage_line(usage, 1_000_000),
            "context 178.1K/1M · usage total 178100 624 · cache 98.62%",
        )
        details = parse_usage(
            {
                "prompt_tokens": 1000,
                "completion_tokens": 10,
                "prompt_tokens_details": {"cached_tokens": 600},
            }
        )
        self.assertEqual(
            format_usage_line(details, 0),
            "context 1K · usage total 1000 10 · cache 60.00%",
        )
        self.assertIsNone(format_usage_line(parse_usage({"prompt_tokens": True, "completion_tokens": False}), 100))
        self.assertEqual(parse_usage({"prompt_tokens": 10.9, "completion_tokens": " 12 "}).prompt, 10)
        self.assertEqual(parse_usage({"prompt_tokens": 10.9, "completion_tokens": " 12 "}).completion, 12)
        self.assertEqual(parse_usage({"prompt_tokens": -5, "input_tokens": 3}).prompt, 3)
        responses = parse_usage(
            {
                "input_tokens": 20,
                "output_tokens": 5,
                "input_tokens_details": {"cached_tokens": 4},
            }
        )
        self.assertEqual(responses.prompt, 20)
        self.assertEqual(responses.completion, 5)
        self.assertEqual(responses.hit, 4)
        self.assertEqual(responses.miss, 16)
        self.assertEqual(compact(0), "0")
        self.assertEqual(compact(999), "999")
        self.assertEqual(compact(142000), "142K")
        self.assertEqual(compact(178100), "178.1K")
        self.assertEqual(compact(1_000_000), "1M")
        self.assertEqual(compact(1_500_000), "1.5M")


class VisionTests(unittest.TestCase):
    png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    url = "data:image/png;base64," + png

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.box = Toolbox(self.root, None)
        self.path = self.root / "shot.png"
        self.path.write_bytes(base64.b64decode(self.png))

    def test_opt_in_and_skill_permissions(self):
        self.assertFalse(load_config(directory=self.root).provider.vision)
        self.assertNotIn("view_image", [s["function"]["name"] for s in self.box.schemas()])
        self.assertIn("error:", self.box.run("view_image", {"path": "shot.png"}))
        file = self.root / "foo-ai.toml"
        file.write_text('[providers.home]\nvision = "false"\n')
        with self.assertRaises(ConfigError):
            load_config(directory=self.root)
        file.write_text("[providers.home]\nvision = true\n")
        self.assertTrue(load_config(directory=self.root).provider.vision)
        child = RestrictedToolbox(self.box, ("view_image",), ())
        self.assertEqual(child.schemas(), [])
        child.vision = True
        self.assertEqual([s["function"]["name"] for s in child.schemas()], ["view_image"])
        self.assertIn("unknown tool", child.run("read_file", {}))

    def test_agent_replay_and_resume(self):
        provider = load_config(directory=self.root).provider
        provider.vision = True
        first = tool_call("view_image", '{"path":"shot.png"}')
        first.tool_calls.extend(tool_call("list_dir", "{}", "second").tool_calls)
        client = ScriptedClient([first, answer("done")])
        session, sink = Session(self.root), Sink()
        agent = Agent(provider, session, self.box, client, sink, 3)
        self.assertEqual(agent.ask("compare", images=[self.url]), "done")
        messages = client.seen[1]["messages"]
        self.assertEqual(messages[-2]["images"], [self.url])
        self.assertIn("1x1", sink.results[0][1])
        self.assertNotIn(self.png, str(sink.results))
        self.assertNotIn(self.png, session.path.read_text(encoding="utf-8"))
        self.assertEqual(transcript_chars([{"images": [self.url]}]), 4096)
        for build, key, kind, expected in [
            (_chat_payload, "messages", "image_url", {"url": self.url}),
            (_responses_payload, "input", "input_image", self.url),
        ]:
            items = build(provider, messages, None)[key]
            for item in (items[1], items[-1]):
                self.assertEqual(item["role"], "user")
                self.assertEqual(item["content"][1], {"type": kind, "image_url": expected})
            self.assertNotIn("images", items[-3])
            self.assertEqual(items[-2].get("call_id", items[-2].get("tool_call_id")), "second")
            provider.vision = False
            self.assertNotIn(self.png, str(build(provider, messages, None)))
            provider.vision = True
        session.load()
        self.assertNotIn(self.png, str(session.messages))
        self.assertIn("omitted on resume", session.messages[-3]["content"])

    def test_bounds_and_detection(self):
        self.box.vision = True
        args = {"path": "shot.png"}
        self.assertIn("view_image", self.box.run("read_file", args))
        self.assertIn("escapes", self.box.run("view_image", {"path": "../shot.png"}))
        data = self.path.read_bytes()
        self.path.write_bytes(data[:16] + (40_000_001).to_bytes(4) + data[20:])
        self.assertIn("pixels", self.box.run("view_image", args))
        self.path.write_bytes(b"x" * ((3 << 20) + 1))
        self.assertIn("3 MiB", self.box.run("view_image", args))
        self.path.write_bytes(b"not an image")
        self.assertIn("invalid", self.box.run("view_image", args))

    def test_image_headers_without_extension(self):
        self.box.vision = True
        # Small container fixtures exercise header parsing without a pixel decoder.
        for mime, data in [
            ("gif", b"GIF89a\x03\0\x02\0\0\0\0;"),
            ("jpeg", b"\xff\xd8\xff\xe0\0\x04xx\xff\xc0\0\x0b\x08\0\x02\0\x03\x01\x01\x11\0\xff\xd9"),
            ("webp", b"RIFF\x16\0\0\0WEBPVP8X\x0a\0\0\0\0\0\0\0\x02\0\0\x01\0\0"),
            ("webp", b"RIFF\x16\0\0\0WEBPVP8 \x0a\0\0\0\0\0\0\x9d\x01\x2a\x03\0\x02\0"),
            ("webp", b"RIFF\x12\0\0\0WEBPVP8L\x05\0\0\0\x2f\x02\x40\0\0\0"),
        ]:
            with self.subTest(data=data):
                (self.root / "sample").write_bytes(data)
                result = self.box.run("view_image", {"path": "sample"})
                self.assertEqual(result.content, f"[image: image/{mime}, 3x2] sample")
                self.assertEqual(base64.b64decode(result.images[0].split(",")[1]), data)

    def test_mcp_image_blocks(self):
        result = {"content": [{"type": "image", "data": self.png}, {"type": "image", "data": "!"}]}
        self.assertEqual(render_tool_result(result), "[image]\n[image]")
        self.assertEqual(render_tool_result(result, vision=True).images, [self.url])

    def test_payload_builders_ignore_non_object_messages(self):
        messages = ["not a message", {"role": "user", "content": "hi"}]
        self.assertEqual(_chat_messages(messages, vision=True), messages)
        self.assertEqual(
            _responses_input(messages, store=False, vision=True),
            [{"role": "user", "content": "hi"}],
        )

    def test_save_omits_images_with_non_text_content(self):
        session = Session(self.root)
        session.messages.append({"role": "assistant", "content": None, "images": [self.url]})
        session.save()
        saved = [json.loads(line) for line in session.path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(saved[-1]["content"], "\n[Image data omitted on resume.]")
        self.assertNotIn("images", saved[-1])


class ToolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tmp.name).resolve()
        self.box = Toolbox(self.workspace, confirm=lambda command: True)

    def tearDown(self):
        self.box.close_jobs()
        self.tmp.cleanup()

    def test_schemas_match_the_spec(self):
        names = [item["function"]["name"] for item in TOOL_SCHEMAS]
        self.assertEqual(
            list(names),
            ["read_file", "list_dir", "glob", "grep", "write_file", "edit_file", "shell", "todo_write", "ask"],
        )
        self.assertNotIn("required", TOOL_SCHEMAS[1]["function"]["parameters"])
        self.assertEqual(TOOL_SCHEMAS[0]["function"]["parameters"]["required"], ["path"])
        self.assertNotIn("required", TOOL_SCHEMAS[6]["function"]["parameters"])
        self.assertEqual(
            list(TOOL_SCHEMAS[6]["function"]["parameters"]["properties"]),
            ["command", "background", "read", "wait", "id"],
        )

    def test_argument_errors(self):
        self.assertEqual(
            self.box.run("read_file", "not-json"),
            "error: arguments are not JSON (Expecting value: line 1 column 1 (char 0))",
        )
        self.assertEqual(
            self.box.run("read_file", "[1]"),
            "error: arguments are not JSON (arguments must be a JSON object: line 1 column 1 (char 0))",
        )
        self.assertEqual(self.box.run("missing", "{}"), "error: unknown tool 'missing'")
        self.assertEqual(parse_arguments("[1]", mcp=True), "error: arguments must be a JSON object")
        self.assertEqual(parse_arguments("", mcp=False), {})

    def test_read_list_grep_write_edit(self):
        (self.workspace / "sub").mkdir()
        (self.workspace / "sub" / "b.txt").write_bytes(b"B\n")
        (self.workspace / "C").write_text("c\n", encoding="utf-8", newline="\n")
        (self.workspace / ".git").mkdir()
        (self.workspace / ".git" / "hidden.txt").write_text("secret\n", encoding="utf-8")
        (self.workspace / ".foo-ai").mkdir()
        (self.workspace / ".foo-ai" / "session.jsonl").write_text("secret\n", encoding="utf-8")
        listing = self.box.run("list_dir", {"path": "."})
        self.assertEqual(listing.splitlines()[0], ".foo-ai/")
        self.assertIn(".git/", listing.splitlines())
        self.assertLess(listing.splitlines().index(".git/"), listing.splitlines().index("C"))
        written = self.box.run("write_file", {"path": "a.txt", "content": "hello\n"})
        self.assertEqual(
            written,
            "wrote a.txt (6 bytes)\n--- a/a.txt\n+++ b/a.txt\n@@ -0,0 +1 @@\n+hello",
        )
        self.assertEqual((self.workspace / "a.txt").read_bytes(), b"hello\n")
        again = self.box.run("write_file", {"path": "a.txt", "content": "nope"})
        self.assertEqual(again, "error: file exists; use edit_file to change it")
        self.assertEqual((self.workspace / "a.txt").read_bytes(), b"hello\n")
        read = self.box.run("read_file", {"path": "a.txt"})
        self.assertEqual(read, "1|hello\n[1 lines shown, 1 total]")
        edited = self.box.run(
            "edit_file",
            {"path": "a.txt", "old_string": "hello", "new_string": "hello world"},
        )
        self.assertEqual(
            edited,
            "edited a.txt\n--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-hello\n+hello world",
        )
        crlf = self.workspace / "crlf.txt"
        crlf.write_bytes(b"hello\r\nworld\r\n")
        self.box.run(
            "edit_file",
            {"path": "crlf.txt", "old_string": "hello\nworld", "new_string": "hello\nthere"},
        )
        self.assertEqual(crlf.read_bytes(), b"hello\r\nthere\r\n")
        self.assertEqual(
            self.box.run("edit_file", {"path": "a.txt", "old_string": "missing", "new_string": "x"}),
            "error: old_string not found",
        )
        self.assertEqual(
            self.box.run("edit_file", {"path": "a.txt", "old_string": "hello", "new_string": "hello"}),
            "error: old_string and new_string are the same",
        )
        self.assertTrue(self.box.run("grep", {"pattern": "secret"}).startswith("[no matches]"))
        found = self.box.run("grep", {"pattern": "hello", "path": "a.txt"})
        self.assertIn("a.txt:1:hello world", found.replace("\\", "/"))
        self.assertEqual(self.box.run("grep", {"pattern": ""}), "error: pattern is required")
        self.assertTrue(self.box.run("grep", {"pattern": "["}).startswith("error: "))
        escaped = self.box.run("read_file", {"path": "../outside.txt"})
        self.assertTrue(escaped.startswith("error: path escapes the workspace:"))

    def test_read_window_and_truncation(self):
        lines = "\n".join(f"line-{index}" for index in range(1, 6)) + "\n"
        (self.workspace / "many.txt").write_text(lines, encoding="utf-8", newline="\n")
        window = self.box.run("read_file", {"path": "many.txt", "offset": 2, "limit": 2})
        self.assertEqual(window, "2|line-2\n3|line-3\n[2 lines shown, 5 total]")
        self.assertEqual(
            self.box.run("read_file", {"path": "many.txt", "offset": 0, "limit": 0}),
            self.box.run("read_file", {"path": "many.txt"}),
        )
        long = self.box.run("read_file", {"path": "many.txt", "limit": 5000})
        self.assertIn("[5 lines shown, 5 total]", long)
        (self.workspace / "huge.txt").write_text("x" * 25000, encoding="utf-8", newline="\n")
        capped = self.box.run("read_file", {"path": "huge.txt"})
        self.assertTrue(capped.endswith("\n…[truncated]"))
        self.assertEqual(len(capped.split("\n…[truncated]")[0]), 20000)
        empty = self.workspace / "empty.txt"
        empty.write_text("", encoding="utf-8")
        self.assertEqual(self.box.run("read_file", {"path": "empty.txt"}), "[empty file, 0 total]")
        self.assertEqual(self.box.run("read_file", {"path": "missing.txt"}), "error: not a file: missing.txt")
        self.assertEqual(self.box.run("grep", {"pattern": "z", "path": "missing.txt"}), "error: missing.txt")

    def test_glob_matches_files(self):
        (self.workspace / "src").mkdir()
        (self.workspace / "src" / "b.py").write_text("b\n", encoding="utf-8", newline="\n")
        (self.workspace / "src" / "a.py").write_text("a\n", encoding="utf-8", newline="\n")
        (self.workspace / "src" / "a.txt").write_text("t\n", encoding="utf-8", newline="\n")
        (self.workspace / "src" / "sub").mkdir()
        (self.workspace / "src" / "sub" / "c.py").write_text("c\n", encoding="utf-8", newline="\n")
        (self.workspace / "A.txt").write_text("A\n", encoding="utf-8", newline="\n")
        (self.workspace / "b.txt").write_text("b\n", encoding="utf-8", newline="\n")
        (self.workspace / ".gitignore").write_text("*\n", encoding="utf-8", newline="\n")
        (self.workspace / ".git").mkdir()
        (self.workspace / ".git" / "hidden.txt").write_text("secret\n", encoding="utf-8", newline="\n")
        (self.workspace / ".foo-ai").mkdir()
        (self.workspace / ".foo-ai" / "session.jsonl").write_text("secret\n", encoding="utf-8", newline="\n")
        (self.workspace / "pkg").mkdir()
        (self.workspace / "file1.txt").write_text("1\n", encoding="utf-8", newline="\n")
        (self.workspace / "file10.txt").write_text("10\n", encoding="utf-8", newline="\n")
        (self.workspace / "a.c").write_text("c\n", encoding="utf-8", newline="\n")
        (self.workspace / "a.h").write_text("h\n", encoding="utf-8", newline="\n")
        (self.workspace / "a.py").write_text("py\n", encoding="utf-8", newline="\n")

        self.assertEqual(self.box.run("glob", {"pattern": ""}), "error: pattern is required")
        self.assertEqual(self.box.run("glob", {"pattern": "/etc/passwd"}), "error: pattern must be relative")
        self.assertEqual(self.box.run("glob", {"pattern": "C:/Windows"}), "error: pattern must be relative")
        self.assertEqual(self.box.run("glob", {"pattern": "../secret"}), "error: pattern must not contain '..'")
        self.assertEqual(self.box.run("glob", {"pattern": "*.py", "path": "a.py"}), "error: not a directory: a.py")
        self.assertEqual(self.box.run("glob", {"pattern": "*.py", "path": "missing"}), "error: not a directory: missing")
        self.assertTrue(self.box.run("glob", {"pattern": "*.py", "path": "../"}).startswith("error: path escapes the workspace:"))

        top_py = self.box.run("glob", {"pattern": "*.py"})
        self.assertEqual(top_py, "a.py")
        self.assertEqual(self.box.run("glob", {"pattern": "**/*.py"}), "a.py\nsrc/a.py\nsrc/b.py\nsrc/sub/c.py")
        self.assertEqual(self.box.run("glob", {"pattern": "src/*"}), "src/a.py\nsrc/a.txt\nsrc/b.py")
        self.assertEqual(self.box.run("glob", {"pattern": "src\\*.py"}), "src/a.py\nsrc/b.py")
        self.assertEqual(self.box.run("glob", {"pattern": "src//a.py"}), "src/a.py")
        self.assertEqual(self.box.run("glob", {"pattern": "*.txt", "path": "src"}), "src/a.txt")
        self.assertEqual(self.box.run("glob", {"pattern": "pkg"}), "[no matches]")
        self.assertEqual(self.box.run("glob", {"pattern": "*.[ch]"}), "a.c\na.h")
        self.assertEqual(self.box.run("glob", {"pattern": "file?.txt"}), "file1.txt")
        self.assertEqual(self.box.run("glob", {"pattern": "[!a].py"}), "src/b.py\nsrc/sub/c.py")
        self.assertEqual(self.box.run("glob", {"pattern": "[!a].c"}), "[no matches]")
        self.assertNotIn("src/a.txt", self.box.run("glob", {"pattern": "*.txt"}))
        listed = self.box.run("glob", {"pattern": "*.txt"})
        self.assertEqual(listed.splitlines()[:2], ["A.txt", "b.txt"])
        self.assertNotIn(".git/hidden.txt", self.box.run("glob", {"pattern": "**/*"}))
        self.assertNotIn(".foo-ai/session.jsonl", self.box.run("glob", {"pattern": "**/*"}))
        self.assertIn(".gitignore", self.box.run("glob", {"pattern": "*"}).splitlines())

        (self.workspace / "a.py").unlink()
        self.assertEqual(
            self.box.run("glob", {"pattern": "*.py"}),
            "src/a.py\nsrc/b.py\nsrc/sub/c.py",
        )

    def test_glob_match_limit_and_outside_symlink(self):
        for index in range(201):
            (self.workspace / f"f{index:03}.txt").write_text("x\n", encoding="utf-8", newline="\n")
        limited = self.box.run("glob", {"pattern": "*.txt"})
        self.assertTrue(limited.endswith("\n…[match limit reached]"))
        self.assertEqual(len(limited.splitlines()) - 1, 200)
        self.assertIn("f000.txt", limited)
        self.assertNotIn("f200.txt", limited)

        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        target = Path(outside.name) / "secret.txt"
        target.write_text("secret\n", encoding="utf-8", newline="\n")
        try:
            os.symlink(target, self.workspace / "link.txt")
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available here")
        result = self.box.run("glob", {"pattern": "link.txt"})
        self.assertEqual(result, "[no matches]")

    def test_grep_match_limit_and_skips(self):
        text = "\n".join(["hit"] * 60) + "\n"
        (self.workspace / "hits.txt").write_text(text, encoding="utf-8", newline="\n")
        result = self.box.run("grep", {"pattern": "hit", "path": "hits.txt"})
        self.assertEqual(result.count("\n"), 50)
        self.assertTrue(result.endswith("\n…[match limit reached]"))
        self.assertEqual(len(result.splitlines()) - 1, 50)

    def test_grep_skips_symlinks_that_leave_the_workspace(self):
        (self.workspace / "inside.txt").write_text("needle\n", encoding="utf-8", newline="\n")
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        target = Path(outside.name) / "secret.txt"
        target.write_text("needle\n", encoding="utf-8", newline="\n")
        try:
            os.symlink(target, self.workspace / "link.txt")
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available here")
        result = self.box.run("grep", {"pattern": "needle"})
        self.assertIn("inside.txt:1:needle", result.replace("\\", "/"))
        self.assertNotIn("link.txt", result)

    def test_edit_file_checks_the_path_before_the_strings(self):
        self.assertEqual(
            self.box.run("edit_file", {"path": "missing.txt", "old_string": "", "new_string": "x"}),
            "error: not a file: missing.txt",
        )

    def test_shell_runs_and_times_out(self):
        script = self.workspace / "say.py"
        script.write_text("print(123)\n", encoding="utf-8", newline="\n")
        command = f"\"{sys.executable}\" \"{script}\""
        result = self.box.run("shell", {"command": command})
        self.assertIn("123", result)
        self.assertTrue(result.endswith("\n[exit 0]"))
        with mock.patch("foo_ai.tools.SHELL_TIMEOUT_SECONDS", 1):
            slow = self.box.run(
                "shell",
                {"command": f"\"{sys.executable}\" -c \"import time, sys; print('out', flush=True); print('err', file=sys.stderr, flush=True); time.sleep(30)\""},
            )
        self.assertIn("timed out after 1 seconds", slow)
        self.assertTrue(slow.endswith("out\nerr"), slow)
        self.assertIn("background", slow)
        denied = Toolbox(self.workspace, confirm=lambda command: False)
        self.assertEqual(denied.run("shell", {"command": "echo hi"}), "error: command not approved")
        self.assertEqual(self.box.run("shell", {"command": "  "}), "error: command is required")

    def test_shell_runs_when_id_is_null_or_blank(self):
        script = self.workspace / "say.py"
        script.write_text("print(123)\n", encoding="utf-8", newline="\n")
        command = f"\"{sys.executable}\" \"{script}\""
        calls = (
            {"command": command, "background": False, "id": None},
            {"command": command, "id": ""},
            {"command": command, "id": "  "},
            json.dumps({"command": command, "background": False, "id": None}),
        )
        for raw in calls:
            result = self.box.run("shell", raw)
            self.assertIn("123", result)
            self.assertTrue(result.endswith("\n[exit 0]"))
        self.assertEqual(self.box.run("shell", {"id": None}), "error: command is required")
        self.assertEqual(
            self.box.run("shell", {"id": 1, "command": command}),
            "error: id is required",
        )

    def test_a_foreground_command_cannot_read_the_prompt(self):
        """The command's standard input is empty, and it has no terminal to open."""
        result = self.box.run(
            "shell",
            {
                "command": f"\"{sys.executable}\" -c "
                "\"import sys; print(repr(sys.stdin.read()), end='')\""
            },
        )
        self.assertEqual(result, "''\n[exit 0]")

    def test_a_foreground_command_is_started_like_a_background_one(self):
        seen: dict = {}
        real = subprocess.Popen

        def spy(*args, **kwargs):
            if not seen:
                seen.update(kwargs)
            return real(*args, **kwargs)

        with mock.patch("foo_ai.tools.subprocess.Popen", side_effect=spy):
            self.assertEqual(self.box.run("shell", {"command": "echo hi"}), "hi\n[exit 0]")
        self.assertEqual(seen.get("stdin"), subprocess.DEVNULL)
        self.assertTrue(seen.get("close_fds"))
        if os.name == "nt":
            self.assertEqual(seen.get("creationflags"), subprocess.CREATE_NEW_PROCESS_GROUP)
        else:
            self.assertTrue(seen.get("start_new_session"))

    @unittest.skipIf(os.name == "nt", "process groups are POSIX-only")
    def test_a_timed_out_command_stops_its_whole_group(self):
        marker = self.workspace / "child.pid"
        command = f"sh -c 'sleep 30 & echo $! > {marker}; wait'"
        with mock.patch("foo_ai.tools.SHELL_TIMEOUT_SECONDS", 1):
            result = self.box.run("shell", {"command": command})
        self.assertIn("timed out after 1 seconds", result)
        pid = int(marker.read_text(encoding="utf-8").strip())
        deadline = time.time() + 5
        while time.time() < deadline:
            try:
                os.kill(pid, 0)
            except OSError:
                break
            time.sleep(0.05)
        else:
            self.fail(f"the command's child {pid} outlived the timeout")

    def test_shell_wait_dots_fill_on_exit_and_on_the_limit(self):
        fast_dots: list[str] = []
        fast = Toolbox(self.workspace, confirm=lambda command: True, shell_dots=fast_dots.append)
        script = self.workspace / "say.py"
        script.write_text("print(123)\n", encoding="utf-8", newline="\n")
        command = f"\"{sys.executable}\" \"{script}\""
        result = fast.run("shell", {"command": command})
        self.assertIn("123", result)
        self.assertEqual("".join(fast_dots), "\n..........\n")
        slow_dots: list[str] = []
        slow = Toolbox(self.workspace, confirm=lambda command: True, shell_dots=slow_dots.append)
        with mock.patch("foo_ai.tools.SHELL_TIMEOUT_SECONDS", 0.4):
            timed = slow.run(
                "shell",
                {"command": f"\"{sys.executable}\" -c \"import time; time.sleep(30)\""},
            )
        self.assertIn("timed out after 0.4 seconds", timed)
        self.assertEqual("".join(slow_dots), "\n..........\n")
        self.assertGreater(len(slow_dots), 1)

    def test_shell_background_lifecycle_and_jobs_text(self):
        script = self.workspace / "bg.py"
        script.write_text(
            "import time\nprint('ready', end='', flush=True)\ntime.sleep(30)\n",
            encoding="utf-8",
            newline="\n",
        )
        command = f'"{sys.executable}" "{script}"'
        started = self.box.run("shell", {"command": command, "background": True})
        self.assertEqual(started, f"started bg-1\n{command}")
        deadline = time.time() + 5
        while time.time() < deadline:
            state = self.box.jobs_state()
            if state and "ready" in state[0]["output"]:
                break
            time.sleep(0.05)
        state = self.box.jobs_state()
        self.assertEqual(len(state), 1)
        self.assertEqual(state[0]["id"], "bg-1")
        self.assertEqual(state[0]["status"], "running")
        self.assertEqual(state[0]["command"], command)
        self.assertIn("ready", state[0]["output"])
        self.assertIn("bg-1 running\n", format_jobs(state))
        self.assertIn("ready", format_jobs(state, "bg-1"))
        self.box.confirm = lambda command: self.fail("unexpected confirmation")
        self.assertEqual(self.box.run("shell", {"read": " bg-1 "}), format_jobs(state, "bg-1"))
        self.assertEqual(self.box.run("shell", {"read": "bg-1", "wait": 1}), format_jobs(state, "bg-1"))
        for bad in ({"id": "bg-1"}, {"background": False}, {"command": "echo wrong"},
                    {"wait": True}, {"wait": -1}, {"wait": 121}, {"wait": 0.5}, {"read": ""}):
            self.assertTrue(self.box.run("shell", {"read": "bg-1", **bad}).startswith("error:"))
        self.assertEqual(self.box.run("shell", {"wait": 1, "command": "echo wrong"}), "error: wait requires read")
        self.assertEqual(self.box.run("shell", {"id": "bg-1"}), "stopped bg-1")
        self.assertEqual(self.box.jobs_state(), [])
        self.assertEqual(format_jobs([], None), "background: (none)")
        self.assertEqual(format_jobs([], "bg-1"), "error: no background command bg-1")

    def test_shell_background_exit_and_validation_order(self):
        script = self.workspace / "quick.py"
        script.write_text("print(123)\n", encoding="utf-8", newline="\n")
        command = f'"{sys.executable}" "{script}"'
        started = self.box.run("shell", {"command": command, "background": True})
        self.assertTrue(started.startswith("started bg-1\n"))
        deadline = time.time() + 5
        while time.time() < deadline:
            state = self.box.jobs_state()
            if state and state[0]["status"] == "exited":
                break
            time.sleep(0.05)
        state = self.box.jobs_state()
        self.assertEqual(state[0]["status"], "exited")
        self.assertEqual(state[0]["exit"], 0)
        self.assertIn("123", state[0]["output"])
        self.assertIn("bg-1 exited 0\n", format_jobs(state))
        self.assertEqual(self.box.run("shell", {"id": "bg-1"}), "cleared bg-1")
        self.assertEqual(self.box.jobs_state(), [])
        self.assertEqual(self.box.run("shell", {}), "error: command is required")
        self.assertEqual(self.box.run("shell", {"id": "  "}), "error: command is required")
        self.assertEqual(self.box.run("shell", {"id": 1, "command": command}), "error: id is required")
        self.assertEqual(
            self.box.run("shell", {"command": "x", "background": "yes"}),
            "error: background must be a boolean",
        )
        self.assertTrue(self.box.run("shell", {"command": command, "background": True}).startswith("started bg-2\n"))
        result = self.box.run("shell", {"id": "bg-2", "command": "x", "background": "yes"})
        self.assertEqual(result, "error: use id alone to stop a job")
        self.assertIn(self.box.run("shell", {"id": "bg-2"}), {"stopped bg-2", "cleared bg-2"})
        self.assertEqual(self.box.jobs_state(), [])

    def test_background_wait_returns_final_tail(self):
        command = f'"{sys.executable}" -c "import sys; print(7 * 123); print(9876, file=sys.stderr); sys.exit(7)"'
        self.box.start_background(command)
        result = self.box.run("shell", {"read": "bg-1", "wait": 5})
        self.assertTrue(result.startswith("bg-1 exited 7"), result)
        self.assertIn("861", result)
        self.assertIn("9876", result)
        self.assertEqual(self.box.run("shell", {"read": "bg-1"}), result)
        self.assertEqual(self.box.run("shell", {"read": "bg-9"}), "error: no background command bg-9")
        self.box.start_background(f'"{sys.executable}" -c "print(20001 * str(1), 4321)"')
        result = self.box.run("shell", {"read": "bg-2", "wait": 5})
        self.assertLessEqual(len(result), 20000)
        self.assertTrue(result.startswith("bg-2 exited 0"))
        self.assertTrue(result.endswith("4321"))

    def test_shell_background_limit_and_close(self):
        script = self.workspace / "sleep.py"
        script.write_text("import time\ntime.sleep(30)\n", encoding="utf-8", newline="\n")
        command = f'"{sys.executable}" "{script}"'
        confirmed = []
        box = Toolbox(self.workspace, lambda value: confirmed.append(value) or True)
        self.addCleanup(box.close_jobs)
        for number in range(1, 6):
            self.assertTrue(
                box.run("shell", {"command": command, "background": True}).startswith(
                    f"started bg-{number}\n"
                )
            )
        self.assertEqual(
            box.run("shell", {"command": command, "background": True}),
            "error: too many background commands; stop one first",
        )
        self.assertEqual(len(confirmed), 5)
        self.assertEqual(len(box.jobs_state()), 5)
        box.close_jobs()
        self.assertEqual(box.jobs_state(), [])

    def test_todo_write_replaces_the_list(self):
        written = self.box.run(
            "todo_write",
            {
                "todos": [
                    {"content": "  inspect  ", "status": "completed", "note": "ignored"},
                    {"content": "ship", "status": "in_progress"},
                ]
            },
        )
        self.assertEqual(
            json.loads(written),
            {
                "todos": [
                    {"content": "inspect", "status": "completed"},
                    {"content": "ship", "status": "in_progress"},
                ],
                "counts": {"total": 2, "pending": 0, "in_progress": 1, "completed": 1},
            },
        )
        self.assertEqual(self.box.todos[0]["content"], "inspect")
        invalid = self.box.run("todo_write", {"todos": [{"content": "ship", "status": "later"}]})
        self.assertEqual(
            invalid,
            "error: todos[0].status 'later' is invalid; use pending, in_progress, or completed",
        )
        self.assertEqual(len(self.box.todos), 2)
        duplicate = self.box.run(
            "todo_write",
            {"todos": [{"content": "ship", "status": "pending"}, {"content": " ship ", "status": "completed"}]},
        )
        self.assertIn("duplicates todos[0].content 'ship'", duplicate)
        self.assertEqual(self.box.run("todo_write", {}), "error: todos is required")
        self.assertEqual(self.box.run("todo_write", {"todos": "no"}), "error: todos must be an array")
        cleared = json.loads(self.box.run("todo_write", {"todos": []}))
        self.assertEqual(cleared["todos"], [])
        self.assertEqual(cleared["counts"]["total"], 0)
        self.assertEqual(self.box.todos, [])
        from foo_ai.tools import latest_todos

        listed = json.dumps({"todos": [{"content": "ship", "status": "pending"}]})
        self.assertEqual(
            latest_todos(
                [
                    {"role": "tool", "name": "todo_write", "content": listed},
                    {"role": "tool", "name": "todo_write", "content": "error: todos must be an array"},
                ]
            ),
            [{"content": "ship", "status": "pending"}],
        )
        self.assertEqual(latest_todos([{"role": "tool", "name": "todo_write", "content": '{"todos": []}'}]), [])
        self.assertIsNone(latest_todos([]))

    def test_ask_choices_and_fallback(self):
        from foo_ai.tools import ASK_DISMISSED, ASK_NO_USER

        payload = {
            "questions": [
                {
                    "header": " Library ",
                    "question": " Which library? ",
                    "options": [
                        {"label": " requests ", "description": " small "},
                        {"label": "httpx"},
                    ],
                }
            ]
        }
        self.assertEqual(self.box.run("ask", payload), ASK_NO_USER)
        self.assertFalse((self.workspace / ".foo-ai" / "decisions.json").exists())
        seen = []

        def asker(questions):
            seen.append(questions)
            return [{"id": "q1", "selected": ["requests", "httpx"]}]

        dismissed = Toolbox(self.workspace, confirm=lambda command: True, asker=lambda questions: [])
        self.assertEqual(dismissed.run("ask", payload), ASK_DISMISSED)
        self.assertFalse((self.workspace / ".foo-ai" / "decisions.json").exists())
        box = Toolbox(self.workspace, confirm=lambda command: True, asker=asker)
        answered = box.run("ask", payload)
        self.assertTrue(answered.startswith("The user answered:\n- Library: requests\n\ndecision_id: dec-"))
        decision_id = answered.split("decision_id: ", 1)[1]
        self.assertEqual(seen[0][0]["header"], "Library")
        self.assertEqual(seen[0][0]["question"], "Which library?")
        self.assertEqual(seen[0][0]["options"][0]["description"], "small")
        self.assertFalse(seen[0][0]["multiSelect"])
        self.assertEqual(box.run("ask", payload), (
            f"Host reused accepted decision {decision_id} for the same ambiguity. "
            "The user already chose: The user answered:\n- Library: requests. "
            f"Continue with that decision; to reopen it, cite decision_id {decision_id} and supply new_evidence."
        ))
        self.assertEqual(len(seen), 1)
        box.asker = lambda questions: [{"id": "q1", "selected": ["httpx"]}]
        reopened = box.run("ask", {**payload, "decision_id": decision_id, "new_evidence": "httpx is installed"})
        self.assertTrue(reopened.startswith("The user answered:\n- Library: httpx\n\ndecision_id: " + decision_id))
        self.assertIn(
            "unknown decision_id 'dec-nope'",
            box.run("ask", {**payload, "decision_id": "dec-nope"}),
        )
        own = Toolbox(self.workspace, confirm=lambda command: True, asker=lambda questions: [
            {"id": "q1", "selected": ["  use sqlalchemy  "]},
        ])
        custom = own.run(
            "ask",
            {
                "questions": [
                    {
                        "header": "Library",
                        "question": "Which other library?",
                        "options": [{"label": "requests"}, {"label": "httpx"}],
                    }
                ]
            },
        )
        self.assertTrue(custom.startswith("The user answered:\n- Library: use sqlalchemy\n\ndecision_id: "))
        self.assertEqual(box.run("ask", {}), "error: questions is required")
        self.assertEqual(
            box.run(
                "ask",
                {"questions": [{"header": "H", "question": "Q", "options": [{"label": "only"}]}]},
            ),
            "error: questions[0].options must contain 2 to 4 items",
        )
        both = {
            "questions": [
                {
                    "header": "Extras",
                    "question": "Which extras?",
                    "multiSelect": True,
                    "options": [{"label": "tests"}, {"label": "docs"}],
                }
            ]
        }
        box.asker = lambda questions: [{"id": "q1", "selected": ["docs", "tests", "docs"]}]
        extras = box.run("ask", both)
        self.assertTrue(extras.startswith("The user answered:\n- Extras: docs, tests\n\ndecision_id: dec-"))

    def test_a_blank_decision_id_asks_instead_of_failing(self):
        payload = {
            "questions": [
                {
                    "header": "Library",
                    "question": "Which library?",
                    "options": [{"label": "requests"}, {"label": "httpx"}],
                }
            ]
        }
        seen = []

        def asker(questions):
            seen.append(questions)
            return [
                {"id": question["id"], "selected": [question["options"][0]["label"]]}
                for question in questions
            ]

        box = Toolbox(self.workspace, confirm=lambda command: True, asker=asker)
        answered = box.run("ask", {**payload, "decision_id": ""})
        self.assertTrue(answered.startswith("The user answered:\n- Library: requests\n\ndecision_id: dec-"))
        self.assertEqual(len(seen), 1)
        decision_id = answered.split("decision_id: ", 1)[1]
        self.assertTrue(
            box.run("ask", {**payload, "decision_id": ""}).startswith(
                f"Host reused accepted decision {decision_id} for the same ambiguity."
            )
        )
        scope = {
            "questions": [
                {
                    "header": "Scope",
                    "question": "Which scope?",
                    "options": [{"label": "one"}, {"label": "two"}],
                }
            ]
        }
        self.assertTrue(
            box.run("ask", {**scope, "decision_id": "   "}).startswith("The user answered:\n- Scope: one")
        )
        self.assertEqual(len(seen), 2)
        self.assertEqual(box.run("ask", {**payload, "decision_id": 7}), "error: decision_id must be a string")

    def test_an_unwritable_decision_file_keeps_the_answer(self):
        payload = {
            "questions": [
                {
                    "header": "Library",
                    "question": "Which library?",
                    "options": [{"label": "requests"}, {"label": "httpx"}],
                }
            ]
        }
        store = self.workspace / ".foo-ai" / "decisions.json"
        store.mkdir(parents=True)
        box = Toolbox(
            self.workspace,
            confirm=lambda command: True,
            asker=lambda questions: [{"id": "q1", "selected": ["requests"]}],
        )
        answered = box.run("ask", payload)
        self.assertTrue(answered.startswith("The user answered:\n- Library: requests\n\ndecision_id: dec-"))
        decision_id = answered.split("decision_id: ", 1)[1]
        self.assertEqual(box.decisions.get(decision_id)["answer"], "The user answered:\n- Library: requests")
        self.assertFalse((self.workspace / ".foo-ai" / "decisions.json.tmp").exists())
        self.assertTrue(store.is_dir())
        self.assertTrue(
            box.run("ask", payload).startswith(f"Host reused accepted decision {decision_id} for the same ambiguity.")
        )


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tmp.name).resolve()
        self.session = Session(self.workspace)

    def tearDown(self):
        self.tmp.cleanup()

    def test_save_retries_a_windows_reader_lock(self):
        self.session.add_user("test")
        self.session.save()
        self.session.add_tool("call_0", "shell", "done")
        denied = PermissionError("access denied")
        denied.winerror = 5
        replace = Path.replace
        attempts = []

        def locked_once(source, destination):
            attempts.append(source)
            if len(attempts) == 1:
                raise denied
            return replace(source, destination)

        with mock.patch.object(Path, "replace", locked_once):
            self.session.save()
        self.assertEqual(len(attempts), 2)
        self.assertEqual(json.loads(self.session.path.read_bytes().splitlines()[-1])["content"], "done")

    def test_persistent_windows_lock_preserves_both_transcripts(self):
        self.session.add_user("first")
        self.session.save()
        original = self.session.path.read_bytes()
        self.session.add_user("second")
        denied = PermissionError("sharing violation")
        denied.winerror = 32
        with mock.patch.object(Path, "replace", side_effect=denied), mock.patch("foo_ai.session.time.sleep"):
            with self.assertRaisesRegex(SessionSaveError, "session.jsonl.tmp"):
                self.session.save()
        self.assertEqual(self.session.path.read_bytes(), original)
        temporary = self.session.directory / "session.jsonl.tmp"
        self.assertEqual(json.loads(temporary.read_bytes().splitlines()[-1])["content"], "second")

    def test_round_trip_repair_and_reset(self):
        self.assertIsNone(self.session.load())
        self.session.add_user("café")
        self.session.add_assistant(
            "",
            "We need to read the file.",
            [
                {
                    "id": "call_0",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": "{\"path\": \"a.py\"}"},
                }
            ],
        )
        self.session.save()
        raw = self.session.path.read_bytes()
        self.assertNotIn(b"\r\n", raw)
        self.assertIn("café".encode(), raw)
        text = raw.decode("utf-8")
        stored = [json.loads(line) for line in text.splitlines()]
        self.assertEqual(stored[1]["content"], "café")
        self.assertIsNone(stored[2]["content"])
        self.assertEqual(stored[2]["reasoning_content"], "We need to read the file.")
        reloaded = Session(self.workspace)
        note = reloaded.load()
        self.assertEqual(note, "Resumed .foo-ai/session.jsonl (3 messages).")
        self.assertEqual(reloaded.messages[-1]["content"], "error: interrupted before the tool result was saved")
        self.assertEqual(self.session.path.read_text(encoding="utf-8"), text)
        reloaded.decisions.remember("dec-a", "dec-a", "The user answered:\n- Library: httpx")
        again = Session(self.workspace)
        again.load()
        self.assertEqual(again.decisions.get("dec-a")["answer"], "The user answered:\n- Library: httpx")
        with mock.patch("foo_ai.session.time.strftime", return_value="20261123-140000"):
            cleared = reloaded.reset()
        self.assertEqual(cleared, "Conversation cleared. Archived .foo-ai/session-20261123-140000.jsonl.")
        self.assertFalse(reloaded.path.exists())
        archive = self.workspace / ".foo-ai" / "session-20261123-140000.jsonl"
        self.assertTrue(archive.is_file())
        reloaded.add_user("again")
        reloaded.save()
        with mock.patch("foo_ai.session.time.strftime", return_value="20261123-140000"):
            second = reloaded.reset()
        self.assertIn("session-20261123-140000-2.jsonl", second)

    def test_round_trip_keeps_the_output_items(self):
        output = [
            {"type": "reasoning", "id": "rs_1", "encrypted_content": "blob", "summary": []},
            {"type": "function_call", "call_id": "call_0", "name": "read_file", "arguments": "{}"},
        ]
        self.session.add_user("hi")
        self.session.add_assistant(
            "",
            "",
            [{"id": "call_0", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}],
            output,
        )
        self.session.add_tool("call_0", "read_file", "body")
        self.session.save()
        reloaded = Session(self.workspace)
        reloaded.load()
        self.assertEqual(reloaded.messages[2]["output"], output)
        self.assertNotIn("output", reloaded.messages[1])

    def test_broken_and_system_replacement(self):
        directory = self.workspace / ".foo-ai"
        directory.mkdir()
        path = directory / "session.jsonl"
        path.write_text('{"role":"system","content":"old","extra":1}\nnot json\n', encoding="utf-8")
        (directory / "session.jsonl.broken").write_text("previous\n", encoding="utf-8")
        note = self.session.load()
        self.assertEqual(note, "Session file was unreadable and was renamed to .foo-ai/session.jsonl.broken.")
        self.assertFalse(path.exists())
        self.assertIn("not json", (directory / "session.jsonl.broken").read_text(encoding="utf-8"))
        (directory / "decisions.json").write_text('{"decisions": []}\n', encoding="utf-8")
        path.write_text("not json\n", encoding="utf-8")
        self.assertIn("unreadable", Session(self.workspace).load())
        self.assertFalse((directory / "decisions.json").exists())
        path.write_text(
            json.dumps({"extra": 1, "content": "old", "role": "system"}) + "\n"
            + json.dumps({"content": "hi", "role": "user"}) + "\n",
            encoding="utf-8",
        )
        fresh = Session(self.workspace)
        note = fresh.load()
        self.assertEqual(note, "Resumed .foo-ai/session.jsonl (1 messages).")
        self.assertEqual(fresh.messages[0], {"role": "system", "content": SYSTEM_PROMPT})
        empty = directory / "session.jsonl"
        empty.write_text("\n\n", encoding="utf-8")
        quiet = Session(self.workspace)
        self.assertIsNone(quiet.load())
        self.assertFalse(empty.exists())


class ContextTests(unittest.TestCase):
    def test_compression_summary_and_discard(self):
        with tempfile.TemporaryDirectory() as directory:
            session = Session(Path(directory))
            session.add_user("x" * 40000)
            session.add_assistant(
                "",
                "",
                [{"id": "call_0", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}],
            )
            session.add_tool("call_0", "read_file", "y" * 40000)
            session.add_user("latest")
            session.save()
            context = Context()
            sink = Sink()
            client = ScriptedClient([answer("Renamed the function.")])
            context.fit(session, 10_000, client, sink)
            self.assertTrue(any("Compressed old tool results." in line for line in sink.statuses))
            self.assertTrue(any("Summarizing earlier turns." in line for line in sink.statuses))
            self.assertEqual(session.messages[1]["content"], "Earlier conversation, summarized:\nRenamed the function.")
            self.assertEqual(session.messages[-1]["content"], "latest")
            self.assertIsNone(client.seen[0]["tools"])
            self.assertEqual(context.ratio, 0.25)

    def test_summary_failure_discards_above_the_hard_ceiling(self):
        with tempfile.TemporaryDirectory() as directory:
            session = Session(Path(directory))
            session.add_user("x" * 40000)
            session.add_user("latest")
            context = Context()
            sink = Sink()
            client = ScriptedClient([ChatError("boom")])
            context.fit(session, 10_000, client, sink)
            self.assertTrue(any("Summary skipped: boom" in line for line in sink.statuses))
            self.assertTrue(any("Discarded earlier turns." in line for line in sink.statuses))
            self.assertEqual(session.messages[1]["content"], "Earlier turns were removed to fit the context window.")
            self.assertEqual(session.messages[-1]["content"], "latest")

    def test_below_hard_ceiling_keeps_the_transcript(self):
        with tempfile.TemporaryDirectory() as directory:
            session = Session(Path(directory))
            session.add_user("x" * 35000)
            session.add_user("latest")
            context = Context()
            sink = Sink()
            client = ScriptedClient([ChatError("boom")])
            context.fit(session, 10_000, client, sink)
            self.assertFalse(any("Discarded" in line for line in sink.statuses))
            self.assertEqual(session.messages[1]["content"], "x" * 35000)

    def test_ratio_bounds(self):
        context = Context()
        messages = [{"role": "user", "content": "x" * 10000}]
        context.observe(messages, {"prompt_tokens": 510})
        self.assertAlmostEqual(context.ratio, 0.051)
        context.ratio = 0.25
        context.observe(messages, {"prompt_tokens": 500})
        self.assertEqual(context.ratio, 0.25)
        context.observe(messages, {"prompt_tokens": 20000})
        self.assertEqual(context.ratio, 0.25)
        context.observe([], {"prompt_tokens": 10})
        self.assertEqual(context.ratio, 0.25)
        self.assertGreater(transcript_chars(messages), 0)

    def test_character_size_counts_encrypted_reasoning(self):
        turn = {
            "role": "assistant",
            "content": "Done.",
            "reasoning_content": "think",
            "output": [
                {"type": "message", "content": [{"type": "output_text", "text": "Done."}]},
                {"type": "reasoning", "summary": [{"type": "summary_text", "text": "think"}]},
            ],
        }
        self.assertEqual(transcript_chars([turn]), len("Done.") + len("think"))
        turn["output"][1]["encrypted_content"] = "x" * 100
        self.assertEqual(transcript_chars([turn]), len("Done.") + len("think") + 100)

    def test_compression_slices_and_boundary(self):
        with tempfile.TemporaryDirectory() as directory:
            session = Session(Path(directory))
            session.add_user("go")
            session.add_assistant(
                "",
                "",
                [{"id": "call_0", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}],
            )
            session.add_tool("call_0", "read_file", "y" * 8192)
            context = Context()
            sink = Sink()
            client = ScriptedClient([])
            context.fit(session, 2_900, client, sink)
            self.assertEqual(session.messages[3]["content"], "y" * 8192)
            self.assertEqual(sink.statuses, [])
            self.assertEqual(client.seen, [])
            session.messages[3]["content"] = "y" * 8193
            context.fit(session, 2_900, client, sink)
            self.assertEqual(
                session.messages[3]["content"],
                "y" * 4096 + "[... tool result middle pruned ...]" + "y" * 1024,
            )
            self.assertEqual(sink.statuses, ["\nCompressed old tool results.\n"])

    def test_compression_leaves_other_messages_alone(self):
        messages = [
            {"role": "user", "content": "u" * 9000},
            {"role": "assistant", "content": "a" * 9000, "reasoning_content": "r" * 9000},
            {"role": "tool", "name": "read_file", "content": "t" * 9000},
        ]
        self.assertTrue(_compress(messages))
        self.assertEqual(messages[0]["content"], "u" * 9000)
        self.assertEqual(messages[1]["content"], "a" * 9000)
        self.assertEqual(messages[1]["reasoning_content"], "r" * 9000)
        self.assertEqual(messages[2]["content"], "t" * 4096 + "[... tool result middle pruned ...]" + "t" * 1024)
        self.assertFalse(_compress(messages))

    def test_tail_walk_back_and_tool_group(self):
        context = Context()
        messages = [
            {"role": "system", "content": "s" * 1200},
            {"role": "user", "content": "u" * 6000},
            {
                "role": "assistant",
                "content": "",
                "reasoning_content": "",
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {"name": "read_file", "arguments": "a" * 6000},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "c1", "name": "read_file", "content": "r" * 1000},
            {"role": "user", "content": "latest"},
            {"role": "assistant", "content": "done", "reasoning_content": ""},
        ]
        prefix, tail = context._prefix_and_tail(messages, 1600)
        self.assertEqual([m["role"] for m in prefix], ["user"])
        self.assertEqual([m["role"] for m in tail], ["assistant", "tool", "user", "assistant"])

    def test_empty_prefix_and_small_prefix_do_not_summarize(self):
        with tempfile.TemporaryDirectory() as directory:
            session = Session(Path(directory))
            session.add_user("x" * 36000)
            session.save()
            context = Context()
            sink = Sink()
            client = ScriptedClient([])
            context.fit(session, 10_000, client, sink)
            self.assertEqual(client.seen, [])
            self.assertFalse(any("Summarizing" in line for line in sink.statuses))
        with tempfile.TemporaryDirectory() as directory:
            session = Session(Path(directory))
            session.add_user("x" * 1000)
            session.add_assistant("ok", "", [])
            session.add_user("y" * 30000)
            session.save()
            context = Context()
            sink = Sink()
            client = ScriptedClient([])
            context.fit(session, 10_000, client, sink)
            self.assertEqual(client.seen, [])
            self.assertFalse(any("Summarizing" in line for line in sink.statuses))

    def test_summary_truncates_and_handles_empty_reply(self):
        with tempfile.TemporaryDirectory() as directory:
            session = Session(Path(directory))
            session.add_user("x" * 40000)
            session.add_assistant("ok", "", [])
            session.add_user("latest")
            session.save()
            context = Context()
            sink = Sink()
            client = ScriptedClient([answer("z" * 9000)])
            context.fit(session, 10_000, client, sink)
            self.assertEqual(
                session.messages[1]["content"],
                "Earlier conversation, summarized:\n" + "z" * 8000 + "\n…[summary truncated]",
            )
        with tempfile.TemporaryDirectory() as directory:
            session = Session(Path(directory))
            session.add_user("x" * 40000)
            session.add_assistant("ok", "", [])
            session.add_user("latest")
            session.save()
            context = Context()
            sink = Sink()
            client = ScriptedClient([answer("   ")])
            context.fit(session, 10_000, client, sink)
            self.assertEqual(
                session.messages[1]["content"],
                "Earlier conversation, summarized:\nEarlier turns were removed to fit the context window.",
            )

    def test_summary_source_is_capped_by_the_window(self):
        with tempfile.TemporaryDirectory() as directory:
            session = Session(Path(directory))
            session.add_user("x" * 10000)
            session.add_assistant("ok", "", [])
            session.add_user("latest")
            session.save()
            context = Context()
            sink = Sink()
            client = ScriptedClient([answer("ok")])
            context.fit(session, 2_000, client, sink)
            source = client.seen[0]["messages"][1]["content"]
            self.assertEqual(len(source), 5408 + len("\n…[truncated]"))
            self.assertTrue(source.endswith("\n…[truncated]"))

    def test_summary_never_grows_the_prefix(self):
        with tempfile.TemporaryDirectory() as directory:
            session = Session(Path(directory))
            session.add_user("x" * 2000)
            session.add_assistant("ok", "", [])
            session.add_user("y" * 30000)
            session.save()
            context = Context()
            sink = Sink()
            client = ScriptedClient([answer("z" * 8000)])
            before = transcript_chars(session.messages)
            context.fit(session, 10_000, client, sink)
            self.assertLessEqual(transcript_chars(session.messages), before)
            self.assertTrue(session.messages[1]["content"].endswith("\n…[summary truncated]"))

    def test_discard_groups_tool_calls_with_results(self):
        with tempfile.TemporaryDirectory() as directory:
            session = Session(Path(directory))
            session.add_user("x" * 40000)
            calls = [
                {"id": f"c{i}", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}
                for i in range(10)
            ]
            session.add_assistant("", "", calls)
            for i in range(10):
                session.add_tool(f"c{i}", "read_file", "y" * 40000)
            session.add_user("latest")
            session.save()
            context = Context()
            sink = Sink()
            client = ScriptedClient([ChatError("boom")])
            context.fit(session, 10_000, client, sink)
            self.assertEqual([m["role"] for m in session.messages], ["system", "user", "user"])
            self.assertEqual(
                session.messages[1]["content"],
                "Earlier turns were removed to fit the context window.",
            )
            self.assertEqual(session.messages[2]["content"], "latest")

    def test_discard_drops_old_turns_when_the_live_turn_is_over_trigger(self):
        with tempfile.TemporaryDirectory() as directory:
            session = Session(Path(directory))
            session.add_user("x" * 4000)
            session.add_assistant("old", "", [])
            session.add_user("y" * 36000)
            session.save()
            context = Context()
            sink = Sink()
            client = ScriptedClient([ChatError("boom")])
            context.fit(session, 10_000, client, sink)
            self.assertEqual([m["role"] for m in session.messages], ["system", "user", "assistant", "user"])
            self.assertEqual(
                session.messages[1]["content"],
                "Earlier turns were removed to fit the context window.",
            )
            self.assertEqual(session.messages[-1]["content"], "y" * 36000)
            self.assertTrue(any("Discarded earlier turns." in line for line in sink.statuses))

    def test_live_turn_over_window_is_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            session = Session(Path(directory))
            session.add_user("x" * 40000)
            session.save()
            context = Context()
            sink = Sink()
            client = ScriptedClient([])
            context.fit(session, 10_000, client, sink)
            self.assertEqual(client.seen, [])
            self.assertTrue(
                any("The latest turn alone exceeds the context window." in line for line in sink.statuses)
            )
            self.assertEqual(session.messages[1]["content"], "x" * 40000)

    def test_nudge_is_not_the_protected_suffix(self):
        with tempfile.TemporaryDirectory() as directory:
            session = Session(Path(directory))
            session.add_user("x" * 40000)
            session.add_assistant("old", "", [])
            session.add_user("please refactor the parser " + "detail " * 4400)
            session.add_assistant("working", "", [])
            session.add_user(TODO_NUDGE_PREFIX + " Continue the work.\n- [in_progress] parser")
            session.add_assistant("done", "", [])
            session.save()
            context = Context()
            sink = Sink()
            client = ScriptedClient([ChatError("boom")])
            context.fit(session, 10_000, client, sink)
            self.assertEqual(
                session.messages[1]["content"],
                "Earlier turns were removed to fit the context window.",
            )
            self.assertTrue(session.messages[3]["content"].startswith("please refactor the parser"))
            self.assertTrue(session.messages[5]["content"].startswith(TODO_NUDGE_PREFIX))

    def test_ratio_is_learned_and_summary_does_not_update_it(self):
        context = Context()
        context.observe([{"role": "user", "content": "x" * 10000}], {"prompt_tokens": 1000})
        self.assertAlmostEqual(context.ratio, 0.1)
        with tempfile.TemporaryDirectory() as directory:
            session = Session(Path(directory))
            session.add_user("x" * 100000)
            session.add_assistant("ok", "", [])
            session.add_user("latest")
            session.save()
            sink = Sink()
            client = ScriptedClient(
                [Completion(content="summary", reasoning_content="", tool_calls=[], usage={"prompt_tokens": 99999})]
            )
            context.fit(session, 10_000, client, sink)
            self.assertAlmostEqual(context.ratio, 0.1)

    def test_transcript_chars_counts_images_and_tool_calls(self):
        self.assertEqual(
            transcript_chars([{"role": "user", "content": "hi", "images": ["a", "b"]}]),
            2 + 4096 * 2,
        )
        self.assertEqual(
            transcript_chars(
                [
                    {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [{"function": {"name": "read_file", "arguments": "{}"}}],
                    }
                ]
            ),
            len("read_file") + 2,
        )
        self.assertEqual(
            transcript_chars([{"role": "tool", "name": "read_file", "content": "ok"}]),
            2 + len("read_file"),
        )
        self.assertEqual(transcript_chars([{"role": "user", "content": None}]), 0)

    def test_window_zero_disables_maintenance(self):
        with tempfile.TemporaryDirectory() as directory:
            session = Session(Path(directory))
            session.add_user("x" * 40000)
            session.save()
            context = Context()
            sink = Sink()
            client = ScriptedClient([])
            context.fit(session, 0, client, sink)
            self.assertEqual(sink.statuses, [])
            self.assertEqual(client.seen, [])
            self.assertEqual(session.messages[1]["content"], "x" * 40000)

    def test_agent_fits_before_each_step(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory).resolve()
            session = Session(workspace)
            session.add_user("x" * 40000)
            session.add_assistant("ok", "", [])
            session.save()
            sink = Sink()
            client = ScriptedClient([answer("summary"), answer("done")])
            provider = Provider("home", "http://127.0.0.1:9/v1", "test", 10_000, "", {})
            agent = Agent(
                provider=provider,
                session=session,
                toolbox=Toolbox(workspace, confirm=lambda command: True, decisions=session.decisions),
                client=client,
                sink=sink,
                max_steps=4,
            )
            self.assertEqual(agent.ask("latest"), "done")
            self.assertTrue(any("Summarizing earlier turns." in line for line in sink.statuses))
            stored = [
                json.loads(line)
                for line in (workspace / ".foo-ai" / "session.jsonl").read_text(encoding="utf-8").splitlines()
            ]
            self.assertEqual(stored[1]["content"], "Earlier conversation, summarized:\nsummary")
            self.assertEqual(stored[-1]["content"], "done")

    def test_summary_retries_temporary_failures(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory).resolve()
            session = Session(workspace)
            session.add_user("x" * 40000)
            session.add_assistant("ok", "", [])
            session.save()
            sink = Sink()
            client = ScriptedClient(
                [TemporaryProviderError("offline"), answer("summary"), answer("done")]
            )
            provider = Provider("home", "http://127.0.0.1:9/v1", "test", 10_000, "", {})
            agent = Agent(
                provider=provider,
                session=session,
                toolbox=Toolbox(workspace, confirm=lambda command: True, decisions=session.decisions),
                client=client,
                sink=sink,
                max_steps=4,
            )
            with mock.patch("foo_ai.recovery.sleep") as wait:
                self.assertEqual(agent.ask("latest"), "done")
            self.assertEqual([call.args[0] for call in wait.call_args_list], [1])
            self.assertTrue(
                any("Connection interrupted. Retrying this request in 1s" in line for line in sink.statuses)
            )
            self.assertTrue(any("Provider recovered." in line for line in sink.statuses))
            self.assertEqual(len(client.seen), 3)
            self.assertEqual(session.messages[1]["content"], "Earlier conversation, summarized:\nsummary")

    @unittest.skipUnless(os.name == "posix", "requires interval timers")
    def test_summary_retry_spends_a_checked_run_step(self):
        for steps, calls, failure in [(2, 3, None), (1, 1, "Budget exhausted (--max-steps)")]:
            with self.subTest(steps=steps), tempfile.TemporaryDirectory() as directory:
                workspace = Path(directory).resolve()
                session = Session(workspace)
                session.add_user("x" * 40000)
                session.add_assistant("ok", "", [])
                session.save()
                sink = Sink()
                client = ScriptedClient(
                    [TemporaryProviderError("offline"), answer("summary"), answer("done")]
                )
                provider = Provider("home", "http://127.0.0.1:9/v1", "test", 10_000, "", {})
                agent = Agent(
                    provider=provider,
                    session=session,
                    toolbox=Toolbox(workspace, confirm=lambda command: True, decisions=session.decisions),
                    client=client,
                    sink=sink,
                    max_steps=steps,
                )
                with mock.patch("foo_ai.recovery.sleep"):
                    if failure is None:
                        run_until(agent, "latest", "true", 5)
                    else:
                        with self.assertRaises(ChatError) as caught:
                            run_until(agent, "latest", "true", 5)
                        self.assertEqual(str(caught.exception), failure)
                self.assertEqual(len(client.seen), calls)

    def test_agent_retries_once_after_a_context_length_error(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory).resolve()
            session = Session(workspace)
            session.add_user("x" * 1000)
            session.add_assistant("old", "", [])
            session.save()
            sink = Sink()
            client = ScriptedClient(
                [ChatError("This model's maximum context length is 10000 tokens"), answer("done")]
            )
            provider = Provider("home", "http://127.0.0.1:9/v1", "test", 10_000, "", {})
            agent = Agent(
                provider=provider,
                session=session,
                toolbox=Toolbox(workspace, confirm=lambda command: True, decisions=session.decisions),
                client=client,
                sink=sink,
                max_steps=4,
            )
            self.assertEqual(agent.ask("y" * 30000), "done")
            self.assertEqual(len(client.seen), 2)
            self.assertTrue(any("Discarded earlier turns." in line for line in sink.statuses))
            stored = [
                json.loads(line)
                for line in (workspace / ".foo-ai" / "session.jsonl").read_text(encoding="utf-8").splitlines()
            ]
            self.assertEqual(stored[1]["content"], "Earlier turns were removed to fit the context window.")

    def test_agent_does_not_retry_other_errors(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory).resolve()
            session = Session(workspace)
            session.add_user("x" * 1000)
            session.add_assistant("old", "", [])
            session.save()
            sink = Sink()
            client = ScriptedClient([ChatError("HTTP 400 from http://x: bad request")])
            provider = Provider("home", "http://127.0.0.1:9/v1", "test", 10_000, "", {})
            agent = Agent(
                provider=provider,
                session=session,
                toolbox=Toolbox(workspace, confirm=lambda command: True, decisions=session.decisions),
                client=client,
                sink=sink,
                max_steps=4,
            )
            with self.assertRaises(ChatError):
                agent.ask("y" * 30000)
            self.assertEqual(len(client.seen), 1)


class AgentTests(unittest.TestCase):
    def _agent(self, rounds, max_steps=16, yes=True):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        workspace = Path(tmp.name).resolve()
        session = Session(workspace)
        sink = Sink()
        client = ScriptedClient(rounds)
        provider = Provider("home", "http://127.0.0.1:9/v1", "test", 1_000_000, "", {})
        agent = Agent(
            provider=provider,
            session=session,
            toolbox=Toolbox(workspace, confirm=lambda command: yes, decisions=session.decisions),
            client=client,
            sink=sink,
            max_steps=max_steps,
        )
        return agent, session, sink, client, workspace

    @unittest.skipUnless(os.name == "posix", "requires interval timers")
    def test_until_retries_and_checks_last_tool_round(self):
        agent, _, _, client, workspace = self._agent([
            answer("done"),
            tool_call("edit_file", "{}"),
            tool_call("write_file", '{"path":"result","content":"ok"}'),
        ], max_steps=3)
        run_until(agent, "fix it", "test -f result || { echo missing; exit 7; }", 5)
        feedback = client.seen[1]["messages"][-1]["content"]
        self.assertIn("exit 7", feedback)
        self.assertIn("missing", feedback)
        self.assertEqual((workspace / "result").read_text(), "ok")
        self.assertEqual(len(client.seen), 3)

    @unittest.skipUnless(os.name == "posix", "requires interval timers")
    def test_until_keeps_original_request_after_context_eviction(self):
        task = "Fix the parser. Preserve UTF-8 input and keep the public API unchanged."
        agent, _, sink, client, _ = self._agent([
            answer("done"),
            ChatError("context_length_exceeded"),
            answer("revised"),
            tool_call("write_file", '{"path":"result","content":"ok"}'),
        ], max_steps=3)
        run_until(agent, task, "test -f result || { echo missing; exit 7; }", 5)

        self.assertIn("Discarded earlier turns.", "".join(sink.statuses))
        for request in client.seen[2:]:
            retry = request["messages"][-1]["content"]
            self.assertEqual(retry.count(task), 1)
            self.assertEqual(retry.count("failed (exit 7)"), 1)
            self.assertTrue(retry.endswith("missing"))

    @unittest.skipUnless(os.name == "posix", "requires interval timers")
    def test_until_stops_children_of_a_passing_check(self):
        agent, _, _, _, workspace = self._agent([answer("done")])
        # The child inherits the writer. EOF proves it exited even if it is
        # still waiting to be reaped, which a PID existence check can't tell.
        fifo = workspace / "lifetime"
        os.mkfifo(fifo)
        with os.fdopen(os.open(fifo, os.O_RDONLY | os.O_NONBLOCK), "rb") as reader:
            check = "exec > lifetime; sleep 10 & echo $! > child.pid; exit 0"
            run_until(agent, "test", check, 5)
            if not select.select([reader], [], [], 1)[0]:
                pid = int((workspace / "child.pid").read_text())
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                self.fail("the check's child outlived a successful --until run")
            self.assertEqual(reader.read(), b"")

    @unittest.skipUnless(os.name == "posix", "requires interval timers")
    def test_until_deadline_interrupts_background_wait_and_stops_job(self):
        agent, _, _, _, _ = self._agent([
            tool_call("shell", '{"command":"sleep 30","background":true}'),
            tool_call("shell", '{"read":"bg-1","wait":120}'),
        ])
        with self.assertRaisesRegex(ChatError, "max-seconds"):
            run_until(agent, "test", "true", 0.5)
        self.assertEqual(agent.toolbox.jobs_state(), [])

    @unittest.skipUnless(os.name == "posix", "requires interval timers")
    def test_until_limits_and_blockers(self):
        for rounds, check, reason in [
            ([answer("a"), answer("b")], "false", "max-steps"),
            ([answer("a")], "sleep 10", "max-seconds"),
            ([ChatError("HTTP 500")], "true", "Blocked.*500"),
            ([tool_call("shell", '{"command":"pwd"}')], "true", "Blocked.*shell"),
        ]:
            with self.subTest(reason=reason):
                agent, _, _, client, _ = self._agent(rounds, max_steps=2, yes=False)
                start = time.monotonic()
                with self.assertRaisesRegex(ChatError, reason):
                    run_until(agent, "fix it", check, 0.2)
                self.assertLess(time.monotonic() - start, 3)
                self.assertEqual(len(client.seen), len(rounds))

    @unittest.skipUnless(os.name == "posix", "requires interval timers")
    def test_until_blocks_unanswered_ask(self):
        raw = json.dumps({"questions": [{"header": "Library", "question": "Which library?",
                           "options": [{"label": "requests"}, {"label": "httpx"}]}]})
        for response in (None, []):
            agent, _, _, _, _ = self._agent([tool_call("ask", raw)])
            agent.toolbox.asker = lambda questions: response
            with self.assertRaisesRegex(ChatError, "Blocked: ask"):
                run_until(agent, "choose", "true", 5)

    def test_until_requires_prompt_check_and_valid_limits(self):
        for args in (["--until", "true"], ["--until", " ", "task"],
                     ["--max-seconds", "3", "task"],
                     ["--until", "true", "--max-seconds", "0", "task"]):
            with mock.patch("sys.stderr", io.StringIO()):
                self.assertEqual(main(args), 1)

    def test_rate_and_output_limits_preserve_history(self):
        for error in (
            "HTTP 429 from http://x: per-minute token limit exceeded",
            "HTTP 429 from http://x: too many tokens per minute",
            "HTTP 429 from http://x: rate exceeded for maximum context length",
            "Maximum number of tokens for output exceeded",
        ):
            with self.subTest(error=error):
                agent, session, sink, client, workspace = self._agent([ChatError(error)])
                agent.provider.context_window = 10_000
                session.add_user("x" * 24_000)
                session.add_assistant("old", "", [])
                with self.assertRaises(ChatError) as caught:
                    agent.ask("latest")
                self.assertEqual(str(caught.exception), error)
                self.assertEqual(len(client.seen), 1)
                saved = Session(workspace)
                saved.load()
                self.assertEqual(saved.messages, client.seen[0]["messages"])

    def test_context_rejection_below_half_window_retries_with_less_history(self):
        agent, session, sink, client, workspace = self._agent(
            [ChatError("context_length_exceeded"), answer("done")]
        )
        session.add_user("x" * 16_000)
        session.add_assistant("old", "", [])
        self.assertEqual(agent.ask("latest"), "done")
        self.assertEqual(len(client.seen), 2)
        first, retry = [call["messages"] for call in client.seen]
        self.assertLess(transcript_chars(retry), transcript_chars(first))
        self.assertEqual(retry[-1], first[-1])

    def test_context_rejection_does_not_replace_short_history_with_a_longer_marker(self):
        agent, session, sink, client, workspace = self._agent([ChatError("context_length_exceeded")])
        session.add_user("hi")
        session.add_assistant("hello", "", [])
        with self.assertRaises(ChatError):
            agent.ask("latest")
        self.assertEqual(len(client.seen), 1)
        self.assertEqual(session.messages, client.seen[0]["messages"])

    def test_context_length_hints(self):
        for text in (
            "This model's maximum context length is 10000 tokens",
            "context_length_exceeded",
            "context length exceeded",
            "input length exceeds the context length",
            "prompt is too long: 210000 tokens > 200000 maximum",
            "too many tokens in the prompt",
        ):
            self.assertTrue(_context_length_error(ChatError(text)), text)
        for text in (
            "HTTP 429 from http://x: per-minute token limit exceeded",
            "HTTP 429 from http://x: too many tokens per minute",
            "HTTP 429 from http://x: rate exceeded for maximum context length",
            "Maximum number of tokens for output exceeded",
        ):
            self.assertFalse(_context_length_error(ChatError(text)), text)

    def test_resume_answers_the_unfinished_turn(self):
        agent, session, sink, client, workspace = self._agent(
            [ChatError("cannot reach http://127.0.0.1:9/v1: refused"), answer("done")]
        )
        with self.assertRaises(ChatError):
            agent.ask("fix it")
        self.assertTrue(agent.pending())
        self.assertEqual(agent.resume(), "done")
        self.assertFalse(agent.pending())
        self.assertEqual(
            [message["role"] for message in client.seen[1]["messages"]],
            ["system", "user"],
        )
        self.assertEqual(client.seen[1]["messages"][-1]["content"], "fix it")
        stored = Session(workspace)
        stored.load()
        self.assertEqual(
            [message["role"] for message in stored.messages],
            ["system", "user", "assistant"],
        )
        self.assertEqual(stored.messages[-1]["content"], "done")
        self.assertIsNone(agent.resume())
        self.assertEqual(len(client.seen), 2)

    def test_resume_repairs_an_unpaired_tool_call_first(self):
        agent, session, sink, client, workspace = self._agent([answer("done")])
        session.add_user("read both")
        session.add_assistant(
            "",
            "",
            [
                {
                    "id": "call_0",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": "{}"},
                },
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": "{}"},
                },
            ],
        )
        session.add_tool("call_0", "read_file", "first result")
        self.assertEqual(agent.resume(), "done")
        sent = client.seen[0]["messages"]
        self.assertEqual(sent[-2]["role"], "tool")
        self.assertEqual(sent[-2]["content"], "first result")
        self.assertEqual(sent[-1]["role"], "tool")
        self.assertEqual(sent[-1]["tool_call_id"], "call_1")
        self.assertEqual(sent[-1]["content"], "error: interrupted before the tool result was saved")

    def test_a_dismissed_ask_is_not_an_unfinished_turn(self):
        from foo_ai.tools import ASK_DISMISSED, ASK_SKIPPED

        agent, session, sink, client, workspace = self._agent([answer("should not run")])
        session.add_user("pick")
        session.add_assistant(
            "",
            "",
            [
                {
                    "id": "call_0",
                    "type": "function",
                    "function": {"name": "ask", "arguments": "{}"},
                },
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": "{}"},
                },
            ],
        )
        session.add_tool("call_0", "ask", ASK_DISMISSED)
        session.add_tool("call_1", "read_file", ASK_SKIPPED)
        self.assertFalse(agent.pending())
        self.assertIsNone(agent.resume())
        self.assertEqual(client.seen, [])
        # The dismissal alone, with no skipped result after it.
        session.messages.pop()
        self.assertFalse(agent.pending())
        self.assertIsNone(agent.resume())
        self.assertEqual(client.seen, [])

    def test_resume_takes_the_step_budget_and_the_closing_round(self):
        agent, session, sink, client, workspace = self._agent(
            [tool_call("read_file", '{"path": "note.txt"}'), answer("final")], max_steps=1
        )
        (workspace / "note.txt").write_text("hello\n", encoding="utf-8", newline="\n")
        session.add_user("read it")
        self.assertEqual(agent.resume(), "final")
        self.assertIsNone(client.seen[1]["tools"])
        self.assertFalse(agent.pending())
        agent, session, sink, client, workspace = self._agent(
            [
                tool_call("read_file", '{"path": "note.txt"}'),
                tool_call("read_file", '{"path": "note.txt"}'),
            ],
            max_steps=1,
        )
        (workspace / "note.txt").write_text("hello\n", encoding="utf-8", newline="\n")
        session.add_user("read it")
        self.assertEqual(
            agent.resume(), "Stopped: tool-call limit reached before a final answer."
        )
        # A stopped turn still owes an answer, so the command can be given again.
        self.assertTrue(agent.pending())

    def test_resume_continues_after_a_tool_round(self):
        agent, session, sink, client, workspace = self._agent(
            [
                tool_call("read_file", '{"path": "note.txt"}'),
                ChatError("HTTP 503 from http://x: busy"),
                answer("read one line"),
            ]
        )
        (workspace / "note.txt").write_text("hello\n", encoding="utf-8", newline="\n")
        with self.assertRaises(ChatError):
            agent.ask("read it")
        self.assertEqual(session.messages[-1]["role"], "tool")
        self.assertEqual(agent.resume(), "read one line")
        self.assertEqual(client.seen[2]["messages"][-1]["role"], "tool")
        self.assertEqual(session.messages[-1]["content"], "read one line")

    def test_resume_needs_an_unfinished_turn(self):
        agent, session, sink, client, workspace = self._agent([answer("done")])
        self.assertFalse(agent.pending())
        self.assertIsNone(agent.resume())
        self.assertEqual(client.seen, [])
        self.assertEqual(agent.ask("hi"), "done")
        self.assertFalse(agent.pending())
        self.assertIsNone(agent.resume())
        self.assertEqual(len(client.seen), 1)

    def test_resume_keeps_the_task_list_of_the_interrupted_request(self):
        agent, session, sink, client, workspace = self._agent(
            [answer("one"), answer("two"), answer("three")], max_steps=3
        )
        session.add_user("ship it")
        agent.toolbox.todos = [{"content": "ship", "status": "in_progress"}]
        self.assertEqual(agent.resume(), "three")
        self.assertEqual(agent.toolbox.todos, [{"content": "ship", "status": "in_progress"}])
        self.assertTrue(
            client.seen[1]["messages"][-1]["content"].startswith("[todo] Your task list")
        )

    def test_empty_limit_and_tool_round(self):
        agent, session, sink, client, workspace = self._agent([])
        self.assertEqual(agent.ask("   "), "")
        self.assertFalse((workspace / ".foo-ai" / "session.jsonl").exists())
        agent, session, sink, client, workspace = self._agent([], max_steps=0)
        self.assertEqual(agent.ask("hello"), "Stopped: tool-call limit reached before a final answer.")
        self.assertEqual(sink.contents, ["Stopped: tool-call limit reached before a final answer."])
        stored = [json.loads(line) for line in (workspace / ".foo-ai" / "session.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([item["role"] for item in stored], ["system", "user"])
        agent, session, sink, client, workspace = self._agent(
            [
                tool_call("read_file", "{\"path\": \"note.txt\"}"),
                answer("Done.", {"prompt_tokens": 20, "completion_tokens": 2}),
            ]
        )
        (workspace / "note.txt").write_text("hello\n", encoding="utf-8", newline="\n")
        self.assertEqual(agent.ask("read it"), "Done.")
        self.assertEqual(sink.names, ["read_file"])
        self.assertEqual(client.seen[0]["tools"], client.seen[1]["tools"])
        self.assertTrue(client.seen[0]["tools"])
        self.assertIn("1|hello", sink.results[0][1])
        self.assertTrue(any("context " in line for line in sink.statuses))

    def test_transient_http_failures_honor_retry_after_and_keep_body(self):
        agent, _, sink, _, _ = self._agent([])
        agent.client = Client(agent.provider)
        url = agent.provider.base_url
        response = io.BytesIO(b'{"choices":[{"message":{"content":"done"}}]}')
        response.headers = {"Content-Type": "application/json"}
        replies = [
            urllib.error.HTTPError(url, 429, "busy", {"Retry-After": "3"}, io.BytesIO()),
            urllib.error.HTTPError(url, 503, "busy", {}, io.BytesIO()),
            response,
        ]
        with mock.patch("urllib.request.urlopen", side_effect=replies) as send, mock.patch(
            "foo_ai.recovery.sleep"
        ) as wait:
            self.assertEqual(agent.ask("go"), "done")
        self.assertEqual(wait.call_args_list, [mock.call(3), mock.call(2)])
        self.assertEqual(len({call.args[0].data for call in send.call_args_list}), 1)
        self.assertIn("HTTP 429", sink.statuses[0])

    def test_retry_after_cannot_extend_recovery_window(self):
        agent, _, _, client, _ = self._agent([TemporaryProviderError("busy", 120)])
        with mock.patch("foo_ai.recovery.sleep") as wait:
            with self.assertRaisesRegex(ChatError, "busy"):
                agent.ask("go")
        wait.assert_not_called()
        self.assertEqual(len(client.seen), 1)

    def test_interrupt_while_waiting_leaves_turn_for_manual_resume(self):
        agent, _, _, client, _ = self._agent([TemporaryProviderError("offline"), answer("ok")])
        with mock.patch("foo_ai.recovery.sleep", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                agent.ask("go")
        self.assertTrue(agent.pending())
        self.assertEqual(len(client.seen), 1)
        self.assertEqual(agent.resume(), "ok")

    def test_recovery_preserves_tools_todos_and_exact_request(self):
        todos = [{"content": "check", "status": "completed"}]
        agent, session, sink, client, _ = self._agent([
            tool_call("todo_write", json.dumps({"todos": todos})),
            TemporaryProviderError("offline"), TemporaryProviderError("busy", 5), answer("ok"),
        ])
        with mock.patch("foo_ai.recovery.sleep") as wait:
            self.assertEqual(agent.ask("work"), "ok")
        self.assertEqual(wait.call_args_list, [mock.call(1), mock.call(5)])
        self.assertEqual(client.seen[1]["messages"], client.seen[3]["messages"])
        self.assertEqual(agent.toolbox.todos, todos)
        self.assertEqual(len(sink.results), 1)
        self.assertEqual(len(sink.statuses), 2)
        self.assertEqual([m["role"] for m in session.messages],
                         ["system", "user", "assistant", "tool", "assistant"])

    def test_recovery_limits_and_manual_resume(self):
        agent, _, sink, client, _ = self._agent([TemporaryProviderError("offline")] * 6 + [answer("ok")])
        with mock.patch("foo_ai.recovery.sleep") as wait:
            with self.assertRaisesRegex(ChatError, "offline"):
                agent.ask("work")
        self.assertEqual(wait.call_count, 5)
        self.assertEqual(len(sink.statuses), 1)
        self.assertTrue(agent.pending())
        self.assertEqual(agent.resume(), "ok")
        self.assertEqual(client.seen[0]["messages"], client.seen[-1]["messages"])

    def test_recovery_window_includes_delayed_wakeup(self):
        agent, _, _, client, _ = self._agent([TemporaryProviderError("offline"), answer("unused")])
        with mock.patch("foo_ai.recovery.sleep"), mock.patch("foo_ai.recovery.monotonic", side_effect=[0, 0, 61]):
            with self.assertRaisesRegex(ChatError, "offline"):
                agent.ask("work")
        self.assertEqual(len(client.seen), 1)

    def test_unsupported_retry_after_leaves_the_error_for_manual_handling(self):
        for header in ("Wed, 21 Oct 2015 07:28:00 GMT", "0.5", "1000000000"):
            with self.subTest(header=header):
                agent, _, _, _, _ = self._agent([])
                agent.client = Client(agent.provider)
                url = agent.provider.base_url
                error = urllib.error.HTTPError(url, 503, "busy", {"Retry-After": header}, io.BytesIO())
                with mock.patch("urllib.request.urlopen", side_effect=[error]) as send, mock.patch(
                    "foo_ai.recovery.sleep"
                ) as wait:
                    with self.assertRaises(ChatError) as caught:
                        agent.ask("go")
                self.assertNotIsInstance(caught.exception, TemporaryProviderError)
                self.assertIn("HTTP 503", str(caught.exception))
                self.assertEqual(len(send.call_args_list), 1)
                wait.assert_not_called()

    def test_responses_stream_without_a_terminal_event_is_retried(self):
        responses = []
        for events in (
            [{"type": "response.output_text.delta", "delta": "Half"}],
            [
                {"type": "response.output_text.delta", "delta": "Done."},
                {
                    "type": "response.completed",
                    "response": {
                        "output": [
                            {
                                "type": "message",
                                "role": "assistant",
                                "content": [{"type": "output_text", "text": "Done."}],
                            }
                        ]
                    },
                },
            ],
        ):
            body = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
            response = io.BytesIO(body.encode("utf-8"))
            response.headers = {"Content-Type": "text/event-stream"}
            responses.append(response)
        provider = Provider("openai", "http://127.0.0.1:9/v1", "m", 1_000_000, "", {}, "responses")
        agent, session, sink, _, _ = self._agent([])
        agent.provider = provider
        agent.client = Client(provider)
        with mock.patch.object(agent.client, "_open", side_effect=responses) as opened, mock.patch(
            "foo_ai.recovery.sleep"
        ) as wait:
            self.assertEqual(agent.ask("work"), "Done.")
        self.assertEqual(opened.call_count, 2)
        self.assertEqual([call.args[0] for call in wait.call_args_list], [1])
        self.assertEqual(len(sink.statuses), 2)
        self.assertEqual(session.messages[-1]["content"], "Done.")
        self.assertNotIn("Half", json.dumps(session.messages))

    def test_incomplete_stream_never_dispatches_a_partial_tool_call(self):
        agent, session, sink, _, _ = self._agent([])
        agent.client = Client(agent.provider)
        agent.sink = TranscriptSink(sink)
        fragment = {"content": "partial", "tool_calls": tool_call("shell", '{"command":"echo x"}').tool_calls}
        responses = []
        for delta, end in [(fragment, b""), ({"content": "done"}, b"data: [DONE]\n\n")]:
            raw = "data: " + json.dumps({"choices": [{"delta": delta}]}) + "\n\n"
            response = io.BytesIO(raw.encode() + end)
            response.headers = {"Content-Type": "text/event-stream"}
            responses.append(response)
        with mock.patch.object(agent.client, "_open", side_effect=responses), mock.patch(
            "foo_ai.recovery.sleep"
        ):
            self.assertEqual(agent.ask("work"), "done")
        self.assertEqual(agent.sink.take_output(), "done")
        self.assertEqual(sink.results, [])
        self.assertNotIn("partial", str(session.messages))

    def test_dsml_retries_without_replaying_or_executing_text(self):
        markup = '<｜DSML｜ calls>\n<｜DSML｜ invoke name="read">\n</｜DSML｜ invoke>\n</｜DSML｜ calls>'
        agent, session, sink, client, _ = self._agent([
            answer(markup), tool_call("read_file", '{"path":"missing"}'), answer("done"),
        ])
        self.assertEqual(agent.ask("check"), "done")
        self.assertEqual(sink.contents, ["done"])
        self.assertEqual([name for name, _ in sink.results], ["read_file"])
        self.assertIn("No tool ran", client.seen[1]["messages"][-1]["content"])
        self.assertEqual(client.seen[0]["tools"], client.seen[1]["tools"])
        self.assertNotIn("DSML", str(session.messages))
        self.assertNotIn("No tool ran", str(session.messages))

    def test_dsml_retry_is_bounded_and_respects_steps(self):
        markup = '  <｜DSML｜ calls>\n<｜DSML｜ invoke name="shell">'
        for steps, count in [(1, 1), (3, 3)]:
            agent, session, sink, client, _ = self._agent([answer(markup)] * count, max_steps=steps)
            with self.assertRaisesRegex(ChatError, "DSML"):
                agent.ask("check")
            self.assertEqual(len(client.seen), count)
            self.assertEqual(sink.contents, [])
            self.assertTrue(agent.pending())

    def test_repeated_dsml_does_not_stop_a_turn_with_steps_left(self):
        markup = '<｜DSML｜ calls>\n<｜DSML｜ invoke name="read">'
        agent, _, sink, _, _ = self._agent([answer(markup), answer(markup), answer("done")])
        self.assertEqual(agent.ask("check"), "done")
        self.assertEqual(sink.contents, ["done"])

    def test_split_dsml_stream_and_normal_angle_brackets(self):
        def stream(*pieces):
            body = sse(*(json.dumps({"choices": [{"delta": {"content": p}}]}) for p in pieces))
            response = io.BytesIO(body)
            response.headers = {"Content-Type": "text/event-stream"}
            return response

        agent, _, sink, _, _ = self._agent([])
        agent.client = Client(agent.provider)
        replies = [
            stream("  <", "｜DS", "ML｜ calls>", '<｜DSML｜ invoke name="read">', "</｜DSML｜ calls>"),
            stream("<", "div>", "ok</div>"),
        ]
        with mock.patch.object(agent.client, "_open", side_effect=replies):
            self.assertEqual(agent.ask("check"), "<div>ok</div>")
        self.assertEqual(sink.contents, ["<div>", "ok</div>"])

    def test_deepseek_job_rounds_and_dsml_recovery_switch_back_to_streaming(self):
        agent, session, sink, _, _ = self._agent([])
        agent.provider.model = "DeepSeek-V4.1-Flash-1214"
        agent.provider.extra_body = {"stream_options": {"include_usage": True}}
        agent.client = Client(agent.provider)
        modes = []

        def reply(url, payload):
            modes.append(payload["stream"])
            self.assertEqual("stream_options" in payload, payload["stream"])
            self.assertNotIn("tool_choice", payload)
            action = [
                '{"command":"task","background":true}',
                '{"command":"other"}',
                'leak',
                '{"read":"bg-1"}',
                '{"id":"bg-1"}',
                '{"command":"done"}',
                'finish',
            ][len(modes) - 1]
            if action == "leak":
                message = {"content": '<｜DSML｜ calls>\n<｜DSML｜ invoke name="read">'}
            elif action == "finish":
                message = {"content": "done"}
            else:
                message = {"tool_calls": tool_call("shell", action).tool_calls}
            response = io.BytesIO(json.dumps({"choices": [{"message": message}]}).encode())
            response.headers = {"Content-Type": "application/json"}
            return response

        with mock.patch.object(agent.client, "_open", side_effect=reply), \
                mock.patch.object(agent.toolbox, "run", return_value="ok") as run:
            self.assertEqual(agent.ask("test"), "done")
        self.assertEqual(modes, [True, False, True, False, False, False, True])
        self.assertEqual(run.call_count, 5)
        self.assertEqual(sink.contents, ["done"])
        self.assertNotIn("DSML", str(session.messages))

    def test_dsml_in_code_is_answer_text(self):
        text = '```\n<｜DSML｜ calls>\n<｜DSML｜ invoke name="read">\n```'
        agent, _, sink, _, _ = self._agent([answer(text)])
        self.assertEqual(agent.ask("show markup"), text)
        self.assertEqual(sink.contents, [text])

    def test_closing_round_after_the_step_limit(self):
        agent, session, sink, client, workspace = self._agent(
            [
                tool_call("read_file", "{\"path\": \"note.txt\"}"),
                answer("Reviewed.", {"prompt_tokens": 30, "completion_tokens": 4}),
            ],
            max_steps=1,
        )
        (workspace / "note.txt").write_text("hello\n", encoding="utf-8", newline="\n")
        self.assertEqual(agent.ask("review"), "Reviewed.")
        self.assertIsNone(client.seen[1]["tools"])
        self.assertEqual(session.messages[-1]["content"], "Reviewed.")
        self.assertNotIn("tool_calls", session.messages[-1])
        agent, session, sink, client, workspace = self._agent(
            [tool_call("read_file", "{\"path\": \"note.txt\"}"), tool_call("read_file", "{\"path\": \"note.txt\"}")],
            max_steps=1,
        )
        self.assertEqual(agent.ask("review"), "Stopped: tool-call limit reached before a final answer.")
        self.assertIsNone(client.seen[1]["tools"])
        stored = [json.loads(line) for line in (workspace / ".foo-ai" / "session.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(stored[-1]["role"], "tool")

    def test_a_round_stores_the_output_items(self):
        first = Completion(
            content="",
            reasoning_content="thinking",
            tool_calls=[
                {
                    "id": "call_0",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": "{\"path\": \"note.txt\"}"},
                }
            ],
            output=[
                {"type": "reasoning", "encrypted_content": "blob", "summary": []},
                {
                    "type": "function_call",
                    "call_id": "call_0",
                    "name": "read_file",
                    "arguments": "{\"path\": \"note.txt\"}",
                },
            ],
        )
        agent, session, sink, client, workspace = self._agent([first, answer("Done.")])
        (workspace / "note.txt").write_text("hello\n", encoding="utf-8", newline="\n")
        self.assertEqual(agent.ask("read it"), "Done.")
        self.assertEqual(session.messages[2]["output"], first.output)
        self.assertEqual(client.seen[1]["messages"][2]["output"], first.output)

    def test_closing_round_drops_output_with_the_calls_it_discards(self):
        closing = Completion(
            content="Half done.",
            reasoning_content="thinking",
            tool_calls=[
                {"id": "call_1", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}
            ],
            output=[
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "Half done."}],
                },
                {"type": "function_call", "call_id": "call_1", "name": "read_file", "arguments": "{}"},
            ],
        )
        agent, session, sink, client, workspace = self._agent(
            [tool_call("read_file", "{\"path\": \"note.txt\"}"), closing],
            max_steps=1,
        )
        (workspace / "note.txt").write_text("hello\n", encoding="utf-8", newline="\n")
        self.assertEqual(agent.ask("review"), "Half done.")
        self.assertNotIn("tool_calls", session.messages[-1])
        self.assertNotIn("output", session.messages[-1])

    @unittest.skipUnless(os.name == "posix", "requires interval timers")
    def test_until_keeps_last_budgeted_answer_with_open_todos(self):
        pending = json.dumps({"todos": [{"content": "ship", "status": "pending"}]})
        agent, session, _, client, _ = self._agent(
            [tool_call("todo_write", pending), answer("Still pending."), answer("Extra round.")],
            max_steps=2,
        )
        run_until(agent, "ship it", "true", 5)
        self.assertEqual(len(client.seen), 2)
        self.assertEqual(session.messages[-1]["content"], "Still pending.")

    def test_open_todos_are_continued_then_cleared(self):
        from foo_ai.agent import todo_nudge

        pending = json.dumps({"todos": [{"content": "ship", "status": "in_progress"}]})
        done = json.dumps({"todos": [{"content": "ship", "status": "completed"}]})
        agent, session, sink, client, workspace = self._agent(
            [
                tool_call("todo_write", pending),
                answer("not yet"),
                tool_call("todo_write", done),
                answer("Done."),
                answer("next"),
            ]
        )
        lists = []
        sink.todos = lists.append
        self.assertEqual(agent.ask("ship it"), "Done.")
        notes = [
            message["content"]
            for message in session.messages
            if message["role"] == "user" and str(message["content"]).startswith("[todo]")
        ]
        self.assertEqual(notes, [todo_nudge([{"content": "ship", "status": "in_progress"}])])
        self.assertEqual(lists[-1], [{"content": "ship", "status": "completed"}])
        self.assertEqual(agent.ask("another"), "next")
        self.assertEqual(agent.toolbox.todos, [])
        self.assertEqual(lists[-1], [])
        self.assertEqual(client.seen[-1]["messages"][-1]["content"], "another")

    def test_two_nudges_let_the_answer_stand(self):
        pending = json.dumps({"todos": [{"content": "ship", "status": "pending"}]})
        agent, session, sink, client, workspace = self._agent(
            [
                tool_call("todo_write", pending),
                answer("one"),
                answer("two"),
                answer("three"),
                answer("unused"),
            ]
        )
        self.assertEqual(agent.ask("ship it"), "three")
        self.assertEqual(len(client.rounds), 1)
        notes = [
            message
            for message in session.messages
            if message["role"] == "user" and str(message["content"]).startswith("[todo]")
        ]
        self.assertEqual(len(notes), 2)

    def test_dismissed_ask_stops_and_an_answer_continues(self):
        from foo_ai.tools import ASK_DISMISSED, ASK_NO_USER

        raw = json.dumps(
            {
                "questions": [
                    {
                        "header": "Library",
                        "question": "Which library?",
                        "options": [{"label": "requests"}, {"label": "httpx"}],
                    }
                ]
            }
        )
        agent, session, sink, client, workspace = self._agent(
            [tool_call("ask", raw), answer("should not run")]
        )
        agent.toolbox.asker = lambda questions: []
        self.assertEqual(agent.ask("pick"), ASK_DISMISSED)
        self.assertEqual(len(client.rounds), 1)
        self.assertEqual(session.messages[-1]["content"], ASK_DISMISSED)
        agent, session, sink, client, workspace = self._agent(
            [tool_call("ask", raw), answer("Using httpx.")]
        )
        self.assertEqual(agent.ask("pick"), "Using httpx.")
        self.assertEqual(session.messages[-2]["content"], ASK_NO_USER)
        agent, session, sink, client, workspace = self._agent(
            [tool_call("ask", raw), answer("Using httpx.")]
        )
        agent.toolbox.asker = lambda questions: [{"id": "q1", "selected": ["httpx"]}]
        self.assertEqual(agent.ask("pick"), "Using httpx.")
        self.assertTrue(
            session.messages[-2]["content"].startswith("The user answered:\n- Library: httpx\n\ndecision_id: dec-")
        )

    def test_dismiss_skips_tools_that_follow_and_keeps_those_before(self):
        from foo_ai.tools import ASK_DISMISSED, ASK_SKIPPED

        raw = json.dumps(
            {
                "questions": [
                    {
                        "header": "Library",
                        "question": "Which library?",
                        "options": [{"label": "requests"}, {"label": "httpx"}],
                    }
                ]
            }
        )
        agent, session, sink, client, workspace = self._agent(
            [
                Completion(
                    content="",
                    reasoning_content="",
                    tool_calls=[
                        {
                            "id": "call_0",
                            "type": "function",
                            "function": {
                                "name": "write_file",
                                "arguments": json.dumps({"path": "kept.txt", "content": "yes"}),
                            },
                        },
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "ask", "arguments": raw},
                        },
                        {
                            "id": "call_2",
                            "type": "function",
                            "function": {
                                "name": "write_file",
                                "arguments": json.dumps({"path": "skipped.txt", "content": "no"}),
                            },
                        },
                    ],
                ),
                answer("should not run"),
            ]
        )
        agent.toolbox.asker = lambda questions: []
        self.assertEqual(agent.ask("pick"), ASK_DISMISSED)
        self.assertEqual((workspace / "kept.txt").read_text(encoding="utf-8"), "yes")
        self.assertFalse((workspace / "skipped.txt").exists())
        self.assertEqual(session.messages[-1]["name"], "write_file")
        self.assertEqual(session.messages[-1]["content"], ASK_SKIPPED)
        self.assertEqual(len(client.rounds), 1)

    def test_an_answered_ask_does_not_nudge_open_todos(self):
        pending = json.dumps({"todos": [{"content": "ship", "status": "in_progress"}]})
        raw = json.dumps(
            {
                "questions": [
                    {
                        "header": "Library",
                        "question": "Which library?",
                        "options": [{"label": "requests"}, {"label": "httpx"}],
                    }
                ]
            }
        )
        agent, session, sink, client, workspace = self._agent(
            [
                tool_call("todo_write", pending),
                tool_call("ask", raw),
                answer("Stopping to check with you."),
                answer("unused"),
            ]
        )
        agent.toolbox.asker = lambda questions: [{"id": "q1", "selected": ["httpx"]}]
        self.assertEqual(agent.ask("ship it"), "Stopping to check with you.")
        notes = [
            message
            for message in session.messages
            if message["role"] == "user" and str(message["content"]).startswith("[todo]")
        ]
        self.assertEqual(notes, [])
        self.assertEqual(len(client.rounds), 1)

    def test_prompt_questions_and_hub_answer(self):
        from foo_ai.cli import make_asker, prompt_questions
        from foo_ai.gui.hub import Hub

        questions = [
            {
                "id": "q1",
                "header": "Library",
                "question": "Which library?",
                "multiSelect": False,
                "options": [
                    {"label": "requests", "description": "small"},
                    {"label": "httpx", "description": ""},
                ],
            },
            {
                "id": "q2",
                "header": "Extras",
                "question": "Which extras?",
                "multiSelect": True,
                "options": [
                    {"label": "tests", "description": ""},
                    {"label": "docs", "description": "guides"},
                ],
            },
        ]
        stdout = io.StringIO()
        answers = prompt_questions(questions, io.StringIO("9\n2\n1, 2\n"), stdout)
        self.assertEqual(
            answers,
            [
                {"id": "q1", "selected": ["httpx"]},
                {"id": "q2", "selected": ["tests", "docs"]},
            ],
        )
        self.assertIn("? Library\n", stdout.getvalue())
        self.assertIn("  1. requests - small\n", stdout.getvalue())
        self.assertIn("Enter a number from 1 to 2.", stdout.getvalue())
        self.assertIn("or type your own answer:", stdout.getvalue())
        self.assertEqual(prompt_questions(questions[:1], io.StringIO(""), io.StringIO()), [])
        own = prompt_questions(questions[:1], io.StringIO("use sqlalchemy\n"), io.StringIO())
        self.assertEqual(own, [{"id": "q1", "selected": ["use sqlalchemy"]}])
        with mock.patch("sys.stdin.isatty", return_value=False):
            self.assertIsNone(make_asker()(questions))

        hub = Hub(Path("."))
        self.assertEqual(hub.answer([]), {"ok": False, "error": "no question is waiting for an answer"})
        pending = {"questions": [{"id": "q1"}], "event": threading.Event(), "answers": None}
        hub._question = pending
        hub._todos = [{"content": "ship", "status": "pending"}]
        self.assertEqual(hub.state()["todos"], [{"content": "ship", "status": "pending"}])
        self.assertEqual(hub.events_after(0)["question"], [{"id": "q1"}])
        self.assertEqual(hub.answer([{"id": "q1", "selected": ["requests"]}]), {"ok": True})
        self.assertEqual(pending["answers"], [{"id": "q1", "selected": ["requests"]}])
        self.assertTrue(pending["event"].is_set())

    def test_provider_error_does_not_save_a_partial_answer(self):
        class Partial(ChatError):
            pass

        agent, session, sink, client, workspace = self._agent([ChatError("HTTP 500 from http://x: boom")])

        def fail(messages, tools, sink):
            if sink is not None:
                sink.content("partial")
            raise ChatError("HTTP 500 from http://x: boom")

        client.complete = fail
        with self.assertRaises(ChatError):
            agent.ask("hello")
        text = (workspace / ".foo-ai" / "session.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("partial", text)
        self.assertEqual(json.loads(text.splitlines()[-1])["role"], "user")

    def test_repair_is_saved_before_the_new_user_message(self):
        agent, session, sink, client, workspace = self._agent([answer("ok")])
        session.messages.append(
            {
                "role": "assistant",
                "content": None,
                "reasoning_content": "",
                "tool_calls": [
                    {"id": "call_0", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}
                ],
            }
        )
        saves = []
        original = session.save

        def wrapped():
            original()
            saves.append(json.loads(json.dumps(session.messages)))

        session.save = wrapped
        agent.ask("continue")
        self.assertEqual(saves[0][-1]["content"], "error: interrupted before the tool result was saved")
        self.assertNotIn("continue", json.dumps(saves[0]))
        self.assertEqual(saves[1][-1]["content"], "continue")


class ClientTests(unittest.TestCase):
    def test_stream_tools_usage_and_errors(self):
        def reply(body, requests):
            if len(requests) == 1:
                self.assertEqual(body["model"], "DeepSeek-V4.1-Flash-1017")
                self.assertTrue(body["stream"])
                self.assertEqual(body["stream_options"], {"include_usage": True})
                self.assertEqual(
                    body["chat_template_kwargs"],
                    {"reasoning_effort": "max", "thinking": True},
                )
                self.assertEqual(len(body["tools"]), 9)
                payload = sse(
                    json.dumps({"choices": [{"delta": {"reasoning_content": "think "}}]}),
                    json.dumps({"choices": [{"delta": {"content": "Hi"}}]}),
                    json.dumps(
                        {
                            "choices": [
                                {
                                    "delta": {
                                        "tool_calls": [
                                            {"index": 1, "id": "a", "function": {"name": "read"}},
                                            {"index": 0, "function": {"name": "list_", "arguments": "{\"path\":"}},
                                        ]
                                    }
                                }
                            ]
                        }
                    ),
                    json.dumps(
                        {
                            "choices": [
                                {
                                    "delta": {
                                        "tool_calls": [
                                            {"index": 1, "function": {"name": "_file", "arguments": 1}},
                                            {"index": 0, "function": {"arguments": "\\\"a\\\"}"}},
                                        ]
                                    }
                                }
                            ]
                        }
                    ),
                    json.dumps(
                        {
                            "choices": [],
                            "usage": {"prompt_tokens": 178100, "completion_tokens": 624},
                        }
                    ),
                )
                return 200, "text/event-stream", payload
            return 500, "text/plain", "x" * 2500

        server = HttpScript(reply)
        port = server.start_and_port()
        self.addCleanup(server.stop)
        provider = Provider(
            "home",
            f"http://127.0.0.1:{port}/v1",
            "DeepSeek-V4.1-Flash-1017",
            1_000_000,
            "",
            {"chat_template_kwargs": {"reasoning_effort": "max", "thinking": True}},
        )
        sink = Sink()
        completion = Client(provider).complete([{"role": "user", "content": "hi"}], TOOL_SCHEMAS, sink)
        self.assertEqual(completion.content, "Hi")
        self.assertEqual(completion.reasoning_content, "think ")
        self.assertEqual([call["function"]["name"] for call in completion.tool_calls], ["read_file", "list_"])
        self.assertEqual(completion.tool_calls[0]["id"], "a")
        self.assertEqual(completion.tool_calls[0]["function"]["arguments"], "1")
        self.assertEqual(sink.names, ["read", "list_"])
        self.assertEqual(completion.usage["prompt_tokens"], 178100)
        with self.assertRaises(ChatError) as caught:
            Client(provider).complete([{"role": "user", "content": "hi"}], None, sink)
        self.assertIn("HTTP 500 from ", str(caught.exception))
        self.assertEqual(len(str(caught.exception).split(": ", 1)[1]), 2000)
        self.assertNotIn("tools", server.requests[1]["body"])
        self.assertNotIn("authorization", server.requests[0]["headers"])

    def test_json_body_and_connection_error(self):
        def reply(body, requests):
            return (
                200,
                "application/json",
                json.dumps(
                    {
                        "choices": [
                            {
                                "message": {
                                    "content": "Done.",
                                    "tool_calls": [
                                        {"type": "function", "function": {"name": "shell", "arguments": "{\"command\": \"echo\"}"}}
                                    ],
                                }
                            }
                        ],
                        "usage": {"prompt_tokens": 4, "completion_tokens": 1},
                    }
                ),
            )

        server = HttpScript(reply)
        port = server.start_and_port()
        self.addCleanup(server.stop)
        provider = Provider(
            "home",
            f"http://127.0.0.1:{port}/v1/",
            "DeepSeek-V4.1-Flash-1017",
            1_000_000,
            "secret",
            {},
        )
        completion = Client(provider).complete([{"role": "user", "content": "hi"}], None, None)
        self.assertEqual(completion.content, "Done.")
        self.assertEqual(completion.tool_calls[0]["id"], "call_0")
        self.assertEqual(server.requests[0]["path"], "/v1/chat/completions")
        self.assertEqual(server.requests[0]["headers"]["authorization"], "Bearer secret")
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        closed = sock.getsockname()[1]
        sock.close()
        provider.base_url = f"http://127.0.0.1:{closed}/v1"
        with self.assertRaises(ChatError) as caught:
            Client(provider).complete([], None, None)
        self.assertIn(f"cannot reach http://127.0.0.1:{closed}/v1/chat/completions:", str(caught.exception))

    def test_json_body_reaches_the_sink(self):
        def reply(body, requests):
            return (
                200,
                "application/json",
                json.dumps(
                    {
                        "choices": [
                            {
                                "message": {
                                    "content": "Done.",
                                    "reasoning_content": "because",
                                    "tool_calls": [
                                        {"type": "function", "function": {"name": "shell", "arguments": "{}"}}
                                    ],
                                }
                            }
                        ],
                        "usage": {"prompt_tokens": 4, "completion_tokens": 1},
                    }
                ),
            )

        server = HttpScript(reply)
        port = server.start_and_port()
        self.addCleanup(server.stop)
        provider = Provider("home", f"http://127.0.0.1:{port}/v1", "m", 1_000_000, "", {})
        sink = Sink()
        completion = Client(provider).complete([{"role": "user", "content": "hi"}], None, sink)
        self.assertEqual(completion.content, "Done.")
        self.assertEqual(sink.contents, ["Done."])
        self.assertEqual(sink.reasonings, ["because"])
        self.assertEqual(sink.names, ["shell"])

    def test_stream_read_error_becomes_a_chat_error(self):
        def reply(body, requests):
            return 200, "text/event-stream", sse(json.dumps({"choices": [{"delta": {"content": "Hi"}}]}))

        server = HttpScript(reply)
        port = server.start_and_port()
        self.addCleanup(server.stop)
        provider = Provider("home", f"http://127.0.0.1:{port}/v1", "m", 1_000_000, "", {})
        with mock.patch("foo_ai.client._read_sse", side_effect=ConnectionResetError("reset")):
            with self.assertRaises(ChatError) as caught:
                Client(provider).complete([{"role": "user", "content": "hi"}], None, None)
        self.assertIn("cannot reach ", str(caught.exception))
        self.assertIn("reset", str(caught.exception))

    def test_connection_errors_classify_temporary_failures(self):
        provider = Provider("home", "http://127.0.0.1:9/v1", "m", 1_000_000, "", {})
        client = Client(provider)
        cases = [
            (ConnectionRefusedError(111, "refused"), True),
            (TimeoutError("timed out"), True),
            (OSError(errno.ENETUNREACH, "network unreachable"), True),
            (socket.gaierror(socket.EAI_AGAIN, "try again"), True),
            (http.client.IncompleteRead(b"data: {}\n"), True),
            (ssl.SSLEOFError(8, "EOF occurred"), True),
            (socket.gaierror(socket.EAI_NONAME, "name or service not known"), False),
            (ssl.SSLCertVerificationError(1, "certificate verify failed"), False),
            (ssl.SSLError(1, "wrong version number"), False),
        ]
        for reason, temporary in cases:
            with self.subTest(reason=reason):
                wrapped = urllib.error.URLError(reason)
                with mock.patch("urllib.request.urlopen", side_effect=wrapped):
                    with self.assertRaises(ChatError) as caught:
                        client.complete([{"role": "user", "content": "hi"}], None, None)
                self.assertEqual(
                    isinstance(caught.exception, TemporaryProviderError), temporary
                )
                self.assertTrue(
                    str(caught.exception).startswith(
                        "cannot reach http://127.0.0.1:9/v1/chat/completions: "
                    )
                )
        with mock.patch("urllib.request.urlopen", side_effect=TimeoutError("timed out")):
            with self.assertRaises(TemporaryProviderError):
                client.complete([{"role": "user", "content": "hi"}], None, None)

    def test_incomplete_stream_read_is_a_temporary_failure(self):
        class Cut(io.BytesIO):
            def readline(self, *args):
                raise http.client.IncompleteRead(b"data: {}\n")

        response = Cut()
        response.headers = {"Content-Type": "text/event-stream"}
        client = Client(Provider("home", "http://127.0.0.1:9/v1", "m", 1_000_000, "", {}))
        with mock.patch.object(client, "_open", return_value=response):
            with self.assertRaises(TemporaryProviderError) as caught:
                client.complete([{"role": "user", "content": "hi"}], None, None)
        self.assertIn("cannot reach http://127.0.0.1:9/v1/chat/completions: ", str(caught.exception))

    def test_empty_stream_is_a_temporary_failure(self):
        response = io.BytesIO(b"")
        response.headers = {"Content-Type": "text/event-stream"}
        client = Client(Provider("home", "http://127.0.0.1:9/v1", "m", 1_000_000, "", {}))
        with mock.patch.object(client, "_open", return_value=response):
            with self.assertRaises(TemporaryProviderError) as caught:
                client.complete([{"role": "user", "content": "hi"}], None, None)
        self.assertEqual(
            str(caught.exception), "server closed the stream without a completed response"
        )

    def test_responses_sends_effort_with_tools_and_replays_output(self):
        def reply(body, requests):
            if len(requests) == 1:
                self.assertEqual(body["model"], "gpt-6.2-sol")
                self.assertTrue(body["stream"])
                self.assertFalse(body["store"])
                self.assertEqual(body["reasoning"], {"effort": "high", "summary": "auto"})
                self.assertEqual(body["include"], ["reasoning.encrypted_content"])
                self.assertNotIn("reasoning_effort", body)
                self.assertNotIn("stream_options", body)
                self.assertNotIn("chat_template_kwargs", body)
                self.assertEqual(body["tools"], [{"type": "function", "name": "read_file", "parameters": {"type": "object"}}])
                self.assertEqual(
                    body["input"],
                    [
                        {"role": "system", "content": "sys"},
                        {"role": "user", "content": "hi"},
                        {"type": "reasoning", "id": "rs_0", "encrypted_content": "prior"},
                        {"type": "function_call", "call_id": "call_0", "name": "read_file", "arguments": "{}"},
                        {"type": "function_call_output", "call_id": "call_0", "output": "body"},
                    ],
                )
                output = [
                    {
                        "type": "reasoning",
                        "id": "rs_1",
                        "encrypted_content": "secret",
                        "summary": [{"type": "summary_text", "text": "think"}],
                    },
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": "Hi"}],
                    },
                    {
                        "type": "function_call",
                        "call_id": "call_1",
                        "name": "read_file",
                        "arguments": "{\"path\": \"a\"}",
                        "status": "completed",
                    },
                ]
                payload = sse(
                    json.dumps({"type": "response.reasoning_summary_text.delta", "delta": "think"}),
                    json.dumps({"type": "response.output_text.delta", "delta": "Hi"}),
                    json.dumps(
                        {
                            "type": "response.output_item.added",
                            "output_index": 2,
                            "item": {"type": "function_call", "name": "read_file", "call_id": "call_1"},
                        }
                    ),
                    json.dumps(
                        {
                            "type": "response.completed",
                            "response": {
                                "output": output,
                                "usage": {
                                    "input_tokens": 20,
                                    "output_tokens": 5,
                                    "input_tokens_details": {"cached_tokens": 4},
                                },
                            },
                        }
                    ),
                )
                return 200, "text/event-stream", payload
            self.assertEqual(body["input"][-4]["encrypted_content"], "secret")
            self.assertEqual(body["input"][-1]["call_id"], "call_1")
            return (
                200,
                "application/json",
                json.dumps(
                    {
                        "output": [
                            {
                                "type": "message",
                                "content": [{"type": "output_text", "text": "Done."}],
                            }
                        ],
                        "usage": {"input_tokens": 3, "output_tokens": 1},
                    }
                ),
            )

        server = HttpScript(reply)
        port = server.start_and_port()
        self.addCleanup(server.stop)
        provider = Provider(
            "openai",
            f"http://127.0.0.1:{port}/v1",
            "gpt-6.2-sol",
            1_050_000,
            "secret",
            {"reasoning_effort": "high", "chat_template_kwargs": {"thinking": True}},
            "responses",
        )
        messages = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "hi"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {"id": "call_0", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}
                ],
                "output": [
                    {"type": "reasoning", "id": "rs_old", "summary": []},
                    {"type": "reasoning", "id": "rs_0", "encrypted_content": "prior"},
                    {"type": "function_call", "call_id": "call_0", "name": "read_file", "arguments": "{}"},
                ],
            },
            {"role": "tool", "tool_call_id": "call_0", "name": "read_file", "content": "body"},
        ]
        sink = Sink()
        completion = Client(provider).complete(
            messages,
            [{"type": "function", "function": {"name": "read_file", "parameters": {"type": "object"}}}],
            sink,
        )
        self.assertEqual(server.requests[0]["path"], "/v1/responses")
        self.assertEqual(server.requests[0]["headers"]["authorization"], "Bearer secret")
        self.assertEqual(completion.content, "Hi")
        self.assertEqual(completion.reasoning_content, "think")
        self.assertEqual(completion.tool_calls[0]["id"], "call_1")
        self.assertEqual(completion.tool_calls[0]["function"]["arguments"], "{\"path\": \"a\"}")
        self.assertEqual(completion.output[0]["encrypted_content"], "secret")
        self.assertEqual(sink.contents, ["Hi"])
        self.assertEqual(sink.reasonings, ["think"])
        self.assertEqual(sink.names, ["read_file"])
        self.assertEqual(completion.usage["input_tokens"], 20)
        messages.extend([
            {"role": "assistant", "output": completion.output},
            {"role": "tool", "tool_call_id": "call_1", "content": "file data"},
        ])
        again = Client(provider).complete(messages, None, sink)
        self.assertEqual(again.content, "Done.")
        self.assertNotIn("tools", server.requests[1]["body"])
        self.assertEqual(sink.contents, ["Hi", "Done."])

    def test_chat_request_omits_responses_output(self):
        def reply(body, requests):
            self.assertNotIn("output", body["messages"][1])
            self.assertEqual(body["messages"][1]["content"], "kept")
            return 200, "application/json", json.dumps(
                {"choices": [{"message": {"content": "ok"}}]}
            )

        server = HttpScript(reply)
        port = server.start_and_port()
        self.addCleanup(server.stop)
        provider = Provider("home", f"http://127.0.0.1:{port}/v1", "m", 1_000_000, "", {})
        Client(provider).complete(
            [
                {"role": "user", "content": "hi"},
                {"role": "assistant", "content": "kept", "output": [{"type": "reasoning"}]},
            ],
            None,
            None,
        )
        self.assertEqual(server.requests[0]["path"], "/v1/chat/completions")

    def test_responses_payload_include_and_store(self):
        provider = Provider(
            "openai",
            "https://api.openai.com/v1",
            "gpt-6.2-sol",
            1_050_000,
            "k",
            {"include": ["reasoning.summary"]},
            "responses",
        )
        body = _responses_payload(provider, [{"role": "user", "content": "hi"}], None)
        self.assertEqual(body["include"], ["reasoning.summary", "reasoning.encrypted_content"])
        provider = Provider(
            "openai",
            "https://api.openai.com/v1",
            "gpt-6.2-sol",
            1_050_000,
            "k",
            {"include": "reasoning.summary"},
            "responses",
        )
        body = _responses_payload(provider, [{"role": "user", "content": "hi"}], None)
        self.assertEqual(body["include"], ["reasoning.encrypted_content"])
        output = [
            {"type": "reasoning", "id": "rs_1", "summary": []},
            {"type": "function_call", "call_id": "call_0", "name": "read_file", "arguments": "{}"},
        ]
        provider = Provider(
            "openai", "https://api.openai.com/v1", "gpt-6.2-sol", 1_050_000, "k", {"store": True}, "responses"
        )
        body = _responses_payload(provider, [{"role": "assistant", "output": output}], None)
        self.assertTrue(body["store"])
        self.assertNotIn("include", body)
        self.assertEqual(body["input"], output)

    def test_responses_stream_keeps_arguments_and_announces_once(self):
        def reply(body, requests):
            payload = sse(
                json.dumps(
                    {
                        "type": "response.output_item.added",
                        "output_index": 0,
                        "item": {"type": "function_call", "name": "read_file"},
                    }
                ),
                json.dumps(
                    {
                        "type": "response.function_call_arguments.done",
                        "output_index": 0,
                        "arguments": "{\"path\": \"a\"}",
                    }
                ),
                json.dumps(
                    {
                        "type": "response.output_item.done",
                        "output_index": 0,
                        "item": {"type": "function_call", "name": "read_file", "arguments": ""},
                    }
                ),
                json.dumps(
                    {
                        "type": "response.completed",
                        "response": {
                            "output": [{"type": "function_call", "name": "read_file", "arguments": ""}]
                        },
                    }
                ),
            )
            return 200, "text/event-stream", payload

        server = HttpScript(reply)
        port = server.start_and_port()
        self.addCleanup(server.stop)
        provider = Provider("openai", f"http://127.0.0.1:{port}/v1", "gpt-6.2-sol", 1_050_000, "", {}, "responses")
        sink = Sink()
        completion = Client(provider).complete([{"role": "user", "content": "hi"}], None, sink)
        self.assertEqual(sink.names, ["read_file"])
        self.assertEqual(completion.tool_calls[0]["function"]["arguments"], "{\"path\": \"a\"}")
        self.assertEqual(completion.output[0]["call_id"], "call_0")

    def test_responses_stream_does_not_announce_an_incomplete_call(self):
        call = {
            "type": "function_call",
            "call_id": "call_0",
            "name": "shell",
            "arguments": "{\"command\": \"partial\"}",
            "status": "incomplete",
        }

        def reply(body, requests):
            return 200, "text/event-stream", sse(
                json.dumps(
                    {
                        "type": "response.output_item.added",
                        "output_index": 0,
                        "item": {"type": "function_call", "call_id": "call_0", "name": "shell"},
                    }
                ),
                json.dumps({"type": "response.output_item.done", "output_index": 0, "item": call}),
                json.dumps({"type": "response.incomplete", "response": {"output": [call]}}),
            )

        server = HttpScript(reply)
        port = server.start_and_port()
        self.addCleanup(server.stop)
        provider = Provider("openai", f"http://127.0.0.1:{port}/v1", "m", 1_000_000, "", {}, "responses")
        sink = Sink()
        completion = Client(provider).complete([{"role": "user", "content": "hi"}], None, sink)
        self.assertEqual(completion.tool_calls, [])
        self.assertEqual(completion.output, [call])
        self.assertEqual(sink.names, [])

    def test_responses_only_dispatches_finished_function_calls(self):
        output = [
            {
                "type": "function_call",
                "call_id": "call_incomplete",
                "name": "shell",
                "arguments": "{\"command\": \"partial\"}",
                "status": "incomplete",
            },
            {
                "type": "function_call",
                "call_id": "call_running",
                "name": "shell",
                "arguments": "{\"command\": \"running\"}",
                "status": "in_progress",
            },
            {
                "type": "function_call",
                "call_id": "call_done",
                "name": "shell",
                "arguments": "{\"command\": \"done\"}",
                "status": "completed",
            },
            {
                "type": "function_call",
                "call_id": "call_compatible",
                "name": "shell",
                "arguments": "{\"command\": \"compatible\"}",
            },
        ]

        def reply(body, requests):
            return 200, "application/json", json.dumps({"output": output})

        server = HttpScript(reply)
        port = server.start_and_port()
        self.addCleanup(server.stop)
        provider = Provider("openai", f"http://127.0.0.1:{port}/v1", "m", 1_000_000, "", {}, "responses")
        completion = Client(provider).complete([{"role": "user", "content": "hi"}], None, None)
        self.assertEqual(
            [call["id"] for call in completion.tool_calls],
            ["call_done", "call_compatible"],
        )
        self.assertEqual(completion.output, output)

    def test_responses_followup_omits_an_unfinished_function_call(self):
        completed = {
            "type": "function_call",
            "call_id": "call_done",
            "name": "read_file",
            "arguments": "{\"path\": \"a\"}",
            "status": "completed",
        }
        incomplete = {
            "type": "function_call",
            "call_id": "call_partial",
            "name": "shell",
            "arguments": "{\"command\": \"partial\"}",
            "status": "incomplete",
        }

        def reply(body, requests):
            if len(requests) == 1:
                return 200, "application/json", json.dumps({"output": [completed, incomplete]})
            self.assertEqual(
                body["input"],
                [
                    {"role": "user", "content": "hi"},
                    completed,
                    {"type": "function_call_output", "call_id": "call_done", "output": "file data"},
                ],
            )
            return 200, "application/json", json.dumps(
                {
                    "output": [
                        {
                            "type": "message",
                            "role": "assistant",
                            "content": [{"type": "output_text", "text": "Done."}],
                        }
                    ]
                }
            )

        server = HttpScript(reply)
        port = server.start_and_port()
        self.addCleanup(server.stop)
        provider = Provider("openai", f"http://127.0.0.1:{port}/v1", "m", 1_000_000, "", {}, "responses")
        messages = [{"role": "user", "content": "hi"}]
        first = Client(provider).complete(messages, None, None)
        self.assertEqual([call["id"] for call in first.tool_calls], ["call_done"])
        messages.extend(
            [
                {"role": "assistant", "tool_calls": first.tool_calls, "output": first.output},
                {"role": "tool", "tool_call_id": "call_done", "content": "file data"},
            ]
        )
        second = Client(provider).complete(messages, None, None)
        self.assertEqual(second.content, "Done.")

    def test_responses_resume_omits_an_orphaned_tool_result(self):
        completed = {
            "type": "function_call",
            "call_id": "call_done",
            "name": "read_file",
            "arguments": "{\"path\": \"a\"}",
            "status": "completed",
        }
        incomplete = {
            "type": "function_call",
            "call_id": "call_partial",
            "name": "shell",
            "arguments": "{\"command\": \"partial\"}",
            "status": "incomplete",
        }
        transcript = [
            {"role": "user", "content": "hi"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_done",
                        "type": "function",
                        "function": {"name": "read_file", "arguments": "{\"path\": \"a\"}"},
                    },
                    {
                        "id": "call_partial",
                        "type": "function",
                        "function": {"name": "shell", "arguments": "{\"command\": \"partial\"}"},
                    },
                ],
                "output": [completed, incomplete],
            },
            {"role": "tool", "tool_call_id": "call_done", "name": "read_file", "content": "file data"},
            {"role": "tool", "tool_call_id": "call_partial", "name": "shell", "content": "partial data"},
        ]

        def reply(body, requests):
            self.assertEqual(
                body["input"],
                [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": "hi"},
                    completed,
                    {"type": "function_call_output", "call_id": "call_done", "output": "file data"},
                ],
            )
            return 200, "application/json", json.dumps(
                {
                    "output": [
                        {
                            "type": "message",
                            "role": "assistant",
                            "content": [{"type": "output_text", "text": "Done."}],
                        }
                    ]
                }
            )

        server = HttpScript(reply)
        port = server.start_and_port()
        self.addCleanup(server.stop)
        provider = Provider("openai", f"http://127.0.0.1:{port}/v1", "m", 1_000_000, "", {}, "responses")
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            session_dir = workspace / ".foo-ai"
            session_dir.mkdir()
            (session_dir / "session.jsonl").write_text(
                "\n".join(json.dumps(message) for message in transcript) + "\n",
                encoding="utf-8",
            )
            session = Session(workspace)
            self.assertIsNotNone(session.load())
            completion = Client(provider).complete(session.messages, None, None)
        self.assertEqual(completion.content, "Done.")

    def test_responses_resume_omits_a_result_for_a_reused_fallback_id(self):
        first_call = {
            "type": "function_call",
            "call_id": "call_0",
            "name": "read_file",
            "arguments": "{\"path\": \"a\"}",
            "status": "completed",
        }
        second_call = {
            "type": "function_call",
            "call_id": "call_0",
            "name": "shell",
            "arguments": "{\"command\": \"partial\"}",
            "status": "incomplete",
        }
        transcript = [
            {"role": "user", "content": "hi"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_0",
                        "type": "function",
                        "function": {"name": "read_file", "arguments": "{\"path\": \"a\"}"},
                    }
                ],
                "output": [first_call],
            },
            {"role": "tool", "tool_call_id": "call_0", "name": "read_file", "content": "file data"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_0",
                        "type": "function",
                        "function": {"name": "shell", "arguments": "{\"command\": \"partial\"}"},
                    }
                ],
                "output": [second_call],
            },
            {"role": "tool", "tool_call_id": "call_0", "name": "shell", "content": "partial data"},
            {"role": "user", "content": "again"},
        ]

        def reply(body, requests):
            self.assertEqual(
                body["input"],
                [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": "hi"},
                    first_call,
                    {"type": "function_call_output", "call_id": "call_0", "output": "file data"},
                    {"role": "user", "content": "again"},
                ],
            )
            return 200, "application/json", json.dumps(
                {
                    "output": [
                        {
                            "type": "message",
                            "role": "assistant",
                            "content": [{"type": "output_text", "text": "Done."}],
                        }
                    ]
                }
            )

        server = HttpScript(reply)
        port = server.start_and_port()
        self.addCleanup(server.stop)
        provider = Provider("openai", f"http://127.0.0.1:{port}/v1", "m", 1_000_000, "", {}, "responses")
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            session_dir = workspace / ".foo-ai"
            session_dir.mkdir()
            (session_dir / "session.jsonl").write_text(
                "\n".join(json.dumps(message) for message in transcript) + "\n",
                encoding="utf-8",
            )
            session = Session(workspace)
            self.assertIsNotNone(session.load())
            completion = Client(provider).complete(session.messages, None, None)
        self.assertEqual(completion.content, "Done.")

    def test_responses_stream_requires_a_terminal_event(self):
        for ending in ("", "data: [DONE]\n\n"):
            with self.subTest(done=bool(ending)):
                def reply(body, requests, ending=ending):
                    event = json.dumps({"type": "response.output_text.delta", "delta": "Half"})
                    return 200, "text/event-stream", f"data: {event}\n\n{ending}".encode("utf-8")

                server = HttpScript(reply)
                port = server.start_and_port()
                self.addCleanup(server.stop)
                provider = Provider(
                    "openai", f"http://127.0.0.1:{port}/v1", "m", 1_000_000, "", {}, "responses"
                )
                sink = Sink()
                with self.assertRaises(ChatError) as caught:
                    Client(provider).complete([{"role": "user", "content": "hi"}], None, sink)
                self.assertEqual(str(caught.exception), "server closed the stream without a completed response")
                self.assertEqual(sink.contents, ["Half"])

    def test_responses_refusals_are_returned_as_content(self):
        refusal = "I cannot help with that."
        output = [
            {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "refusal", "refusal": refusal}],
            }
        ]

        def reply(body, requests):
            if len(requests) == 1:
                return 200, "text/event-stream", sse(
                    json.dumps({"type": "response.refusal.delta", "delta": refusal}),
                    json.dumps({"type": "response.completed", "response": {"output": output}}),
                )
            return 200, "application/json", json.dumps({"output": output})

        server = HttpScript(reply)
        port = server.start_and_port()
        self.addCleanup(server.stop)
        provider = Provider("openai", f"http://127.0.0.1:{port}/v1", "m", 1_000_000, "", {}, "responses")
        sink = Sink()
        streamed = Client(provider).complete([{"role": "user", "content": "hi"}], None, sink)
        final = Client(provider).complete([{"role": "user", "content": "hi"}], None, sink)
        self.assertEqual(streamed.content, refusal)
        self.assertEqual(final.content, refusal)
        self.assertEqual(sink.contents, [refusal, refusal])

    def test_responses_error_events(self):
        cases = [
            ({"type": "error", "code": "bad", "message": "boom"}, "boom"),
            ({"type": "response.failed", "response": {"error": {"message": "failed"}}}, "failed"),
            ({"error": {"message": "top"}}, "top"),
            ({"type": "response.completed", "response": {"error": {"message": "bad"}}}, "bad"),
        ]
        for event, expected in cases:
            def reply(body, requests, event=event):
                return 200, "text/event-stream", sse(json.dumps(event))

            server = HttpScript(reply)
            port = server.start_and_port()
            self.addCleanup(server.stop)
            provider = Provider("openai", f"http://127.0.0.1:{port}/v1", "m", 1_000_000, "", {}, "responses")
            with self.assertRaises(ChatError) as caught:
                Client(provider).complete([{"role": "user", "content": "hi"}], None, None)
            self.assertEqual(str(caught.exception), expected)

    def test_responses_incomplete_round_keeps_output(self):
        output = [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Half"}]}]

        def reply(body, requests):
            payload = sse(
                json.dumps(
                    {
                        "type": "response.incomplete",
                        "response": {
                            "output": output,
                            "usage": {"input_tokens": 3, "output_tokens": 1},
                            "incomplete_details": {"reason": "max_output_tokens"},
                        },
                    }
                )
            )
            return 200, "text/event-stream", payload

        server = HttpScript(reply)
        port = server.start_and_port()
        self.addCleanup(server.stop)
        provider = Provider("openai", f"http://127.0.0.1:{port}/v1", "m", 1_000_000, "", {}, "responses")
        sink = Sink()
        completion = Client(provider).complete([{"role": "user", "content": "hi"}], None, sink)
        self.assertEqual(completion.content, "Half")
        self.assertEqual(completion.output, output)
        self.assertEqual(completion.usage["output_tokens"], 1)
        self.assertEqual(sink.contents, ["Half"])

    def test_fallback_ids_count_kept_calls(self):
        calls = _normalize_calls([None, {"function": {"name": "shell", "arguments": "{}"}}])
        self.assertEqual([call["id"] for call in calls], ["call_0"])


class McpTests(unittest.TestCase):
    def _pool(self, mode: str, name: str = "demo", **extra) -> McpPool:
        command = sys.executable
        args = ["-u", str(ECHO_MCP)]
        env = clean_env({"FOO_MCP_MODE": mode})
        from foo_ai.config import McpSpec

        spec = McpSpec(name=name, command=command, args=args, timeout=5, cwd=None, env=env)
        if extra.get("blank"):
            spec.command = " "
        pool = McpPool([spec])
        self.addCleanup(pool.close)
        return pool

    def test_connect_call_and_names(self):
        pool = self._pool("echo")
        lines = pool.connect()
        self.assertEqual(lines, ["mcp demo: echo"])
        self.assertEqual(pool.connect(), lines)
        self.assertEqual(len(pool.servers), 1)
        schema = pool.schemas()[0]["function"]
        self.assertEqual(schema["name"], "mcp__demo__echo")
        self.assertEqual(schema["description"], "[demo] Echo.")
        self.assertNotIn("$schema", schema["parameters"])
        self.assertEqual(pool.call("mcp__demo__echo", {"text": "ave"}), "ave")
        parts = pool.call("mcp__demo__echo", json.dumps({"kind": "parts"}))
        self.assertEqual(parts, "a\n[image]\nbody")
        self.assertEqual(pool.call("mcp__demo__echo", json.dumps({"kind": "error"})), "error: nope")
        self.assertEqual(pool.call("mcp__demo__echo", json.dumps({"kind": "empty"})), "[empty tool result]")
        self.assertEqual(pool.call("mcp__demo__echo", json.dumps({"kind": "fail-empty"})), "error: tool failed")
        self.assertEqual(pool.call("mcp__demo__echo", "[1]"), "error: arguments must be a JSON object")
        self.assertEqual(advertise_name("a b", "c/d"), "mcp__a_b__c_d")
        long_tool = "t" * 80
        advertised = advertise_name("server", long_tool)
        self.assertLessEqual(len(advertised), 64)
        self.assertRegex(advertised, r"^[A-Za-z0-9_-]+$")
        other = advertise_name("server", "t" * 79 + "u")
        self.assertNotEqual(advertised, other)

    def test_pages_collision_and_failures(self):
        pages = self._pool("pages", name="demo")
        self.assertEqual(pages.connect(), ["mcp demo: one, two"])
        empty = self._pool("empty", name="demo")
        self.assertEqual(empty.connect(), ["mcp demo: connected, no tools"])
        collide = self._pool("collide", name="demo")
        self.assertEqual(collide.connect(), ["mcp demo: a b"])
        missing = self._pool("echo", name="demo", blank=True)
        self.assertEqual(missing.connect(), ["mcp demo: unavailable (command is required)"])
        dead = self._pool("exit", name="other")
        line = dead.connect()[0]
        self.assertTrue(line.startswith("mcp other: unavailable ("))
        self.assertIn("exit 3", line)
        gone = McpPool(
            [
                __import__("foo_ai.config", fromlist=["McpSpec"]).McpSpec(
                    name="nope",
                    command="definitely-not-a-real-foo-ai-command",
                    args=[],
                    timeout=5,
                    cwd=None,
                    env=None,
                )
            ]
        )
        self.addCleanup(gone.close)
        self.assertIn("cannot start definitely-not-a-real-foo-ai-command", gone.connect()[0])

    def test_render_resource_without_text(self):
        self.assertEqual(
            render_tool_result({"content": [{"type": "resource", "resource": {"uri": "file://a"}}]}),
            "[resource file://a]",
        )


class CliConfirmationTests(unittest.TestCase):
    class Tty(io.StringIO):
        def isatty(self) -> bool:
            return True

    def test_a_approves_the_rest_of_the_request(self):
        stdin = self.Tty("a\nn\n")
        stdout = io.StringIO()
        confirm = Confirmer(False, stdin, stdout)
        self.assertTrue(confirm("one"))
        self.assertTrue(confirm("two"))
        confirm.reset()
        self.assertFalse(confirm("three"))
        output = stdout.getvalue()
        self.assertIn("\n$ one\n[y/N/a] ", output)
        self.assertEqual(output.count("[y/N/a]"), 2)
        self.assertEqual(output.count("Auto-approve on for the rest of this request.\n"), 1)

    def test_all_is_accepted_in_any_case(self):
        stdin = self.Tty("ALL\n")
        stdout = io.StringIO()
        confirm = Confirmer(False, stdin, stdout)
        self.assertTrue(confirm("one"))
        self.assertTrue(confirm("two"))
        self.assertEqual(stdin.tell(), len("ALL\n"))
        self.assertEqual(stdout.getvalue().count("[y/N/a]"), 1)

    def test_yes_never_reads_or_prompts(self):
        stdin = self.Tty("")
        stdout = io.StringIO()
        confirm = Confirmer(True, stdin, stdout)
        self.assertTrue(confirm("one"))
        self.assertTrue(confirm("two"))
        self.assertEqual(stdin.tell(), 0)
        self.assertNotIn("[y/N/a]", stdout.getvalue())

    def test_non_tty_skips_and_does_not_read(self):
        stdin = io.StringIO("a\n")
        stdout = io.StringIO()
        confirm = Confirmer(False, stdin, stdout)
        self.assertFalse(confirm("one"))
        self.assertEqual(stdin.tell(), 0)
        self.assertIn("Skipped: pass --yes to run shell commands.\n", stdout.getvalue())
        self.assertNotIn("[y/N/a]", stdout.getvalue())

    def test_eof_and_other_answers_deny(self):
        for text in ("", "n\n", "maybe\n"):
            with self.subTest(text=text):
                stdin = self.Tty(text)
                stdout = io.StringIO()
                confirm = Confirmer(False, stdin, stdout)
                self.assertFalse(confirm("one"))
                self.assertNotIn("Auto-approve", stdout.getvalue())
                if text == "":
                    self.assertTrue(stdout.getvalue().endswith("[y/N/a] \n"))

    def test_an_approval_reads_the_keyboard_through_the_channel_reader(self):
        """A second reader would wait on the lock the channel's thread holds.

        The channel's thread is the run's one reader of standard input, so the
        approval bar must ask it for the line. Reading the stream here instead
        would wait forever, with Ctrl-C unable to break the wait.
        """
        from types import SimpleNamespace

        class Unreadable(self.Tty):
            def readline(self, *args):
                raise AssertionError("the approval read the stream the reader holds")

        def channel(line):
            return SimpleNamespace(
                typed_line=lambda: line, mark_waiting=lambda waiting: None
            )

        stdout = io.StringIO()
        self.assertTrue(Confirmer(False, Unreadable(""), stdout, channel=channel("y"))("ls"))
        self.assertIn("\n$ ls\n[y/N/a] ", stdout.getvalue())
        self.assertFalse(Confirmer(False, Unreadable(""), io.StringIO(), channel=channel(None))("ls"))
        self.assertFalse(Confirmer(False, Unreadable(""), io.StringIO(), channel=channel("n"))("ls"))

    def test_interactive_resets_auto_between_requests(self):
        from types import SimpleNamespace
        from foo_ai.cli import _interactive

        class FakeAgent:
            def __init__(self, confirm):
                self.toolbox = SimpleNamespace(skills={}, close_jobs=lambda: None)
                self.confirm = confirm
                self.asked = []

            def ask(self, text):
                self.asked.append((text, self.confirm("cmd")))

            def reset(self):
                return "Conversation cleared."

            def run_slash(self, command, name, arguments):
                raise AssertionError("no slash command was sent")

        stdin = self.Tty("a\nn\n")
        stdout = io.StringIO()
        confirm = Confirmer(False, stdin, stdout)
        agent = FakeAgent(confirm)
        with mock.patch("builtins.input", side_effect=["one", "two", "/exit"]):
            with mock.patch("sys.stdout", stdout):
                code = _interactive(agent, confirm)
        self.assertEqual(code, 0)
        self.assertEqual(agent.asked, [("one", True), ("two", False)])
        self.assertEqual(stdout.getvalue().count("Auto-approve on"), 1)

    def test_jobs_and_stop_commands(self):
        from types import SimpleNamespace
        from foo_ai.cli import _interactive

        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            script = workspace / "sleep.py"
            script.write_text(
                "import time\nprint('ready', flush=True)\ntime.sleep(30)\n",
                encoding="utf-8",
                newline="\n",
            )
            command = f'"{sys.executable}" "{script}"'
            toolbox = Toolbox(workspace, lambda value: True)
            self.addCleanup(toolbox.close_jobs)
            self.assertTrue(
                toolbox.run("shell", {"command": command, "background": True}).startswith(
                    "started bg-1\n"
                )
            )
            agent = SimpleNamespace(
                toolbox=toolbox,
                ask=lambda text: (_ for _ in ()).throw(AssertionError(text)),
                reset=lambda: "Conversation cleared.",
                run_slash=lambda *args: (_ for _ in ()).throw(AssertionError(args)),
            )
            stdin = io.StringIO("/jobs\n/stop\n/exit\n")
            stdout = io.StringIO()
            confirmer = Confirmer(True, stdin, stdout)
            with mock.patch("builtins.input", side_effect=["/jobs", "/stop", "/exit"]):
                with mock.patch("sys.stdout", stdout):
                    code = _interactive(agent, confirmer)
            output = stdout.getvalue()
            self.assertEqual(code, 0)
            self.assertIn("bg-1 running\n", output)
            self.assertIn(command, output)
            self.assertIn("stopped bg-1\n", output)
            self.assertEqual(toolbox.jobs_state(), [])


class CliOptionTests(unittest.TestCase):
    """The turn options a launch reads from [cli], and the flags that override them."""

    def test_the_flags_start_unnamed(self):
        args = build_parser().parse_args([])
        self.assertIsNone(args.show_thinking)
        self.assertIsNone(args.verbose)
        self.assertIsNone(args.yes)

    def test_each_option_has_a_flag_either_way(self):
        parser = build_parser()
        on = parser.parse_args(["--show-thinking", "--verbose", "--yes"])
        self.assertEqual((on.show_thinking, on.verbose, on.yes), (True, True, True))
        off = parser.parse_args(["--no-show-thinking", "--no-verbose", "--no-yes"])
        self.assertEqual((off.show_thinking, off.verbose, off.yes), (False, False, False))

    def test_naming_both_sides_of_one_option_is_an_error(self):
        parser = build_parser()
        for pair in (
            ["--show-thinking", "--no-show-thinking"],
            ["--verbose", "--no-verbose"],
            ["--yes", "--no-yes"],
        ):
            with self.subTest(pair=pair):
                with mock.patch("sys.stderr", io.StringIO()):
                    with self.assertRaises(SystemExit) as caught:
                        parser.parse_args(pair)
                self.assertEqual(caught.exception.code, 2)


class CliNotifyTests(unittest.TestCase):
    """The console program's four phone moments, and the flag that turns them on."""

    class Recorder:
        """A notifier stand-in that records the moment and its text."""

        def __init__(self):
            self.calls = []

        def ready(self, text):
            self.calls.append(("ready", text))

        def error(self, text):
            self.calls.append(("error", text))

        def approval(self, command):
            self.calls.append(("approval", command))

        def question(self, questions):
            self.calls.append(("question", [item["question"] for item in questions]))

    class Tty(io.StringIO):
        def isatty(self) -> bool:
            return True

    def test_notify_flags_and_the_default(self):
        parser = build_parser()
        self.assertIsNone(parser.parse_args([]).notify)
        self.assertTrue(parser.parse_args(["--notify"]).notify)
        self.assertFalse(parser.parse_args(["--no-notify"]).notify)
        self.assertIsNone(parser.parse_args([]).config)
        self.assertEqual(parser.parse_args(["--config", "page.toml"]).config, "page.toml")
        with mock.patch("sys.stderr", io.StringIO()):
            with self.assertRaises(SystemExit) as caught:
                parser.parse_args(["--notify", "--no-notify"])
        self.assertEqual(caught.exception.code, 2)

    def test_the_notify_switch_is_the_flag_then_the_settings_file(self):
        from foo_ai.cli import _notify_enabled

        parser = build_parser()
        stored = {"enabled": True, "topic": "foo-abc"}
        self.assertTrue(_notify_enabled(parser.parse_args([]), stored))
        self.assertFalse(
            _notify_enabled(parser.parse_args([]), {"enabled": False, "topic": "foo-abc"})
        )
        self.assertFalse(_notify_enabled(parser.parse_args([]), None))
        self.assertFalse(_notify_enabled(parser.parse_args(["--no-notify"]), stored))
        self.assertTrue(
            _notify_enabled(
                parser.parse_args(["--notify"]), {"enabled": False, "topic": "foo-abc"}
            )
        )

    def test_make_notifier_is_off_without_the_flag(self):
        from foo_ai.cli import make_notifier

        self.assertIsNone(make_notifier(False))

    def test_make_notifier_reads_the_stored_topic(self):
        from foo_ai.cli import make_notifier

        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "cli").mkdir()
            (Path(directory) / "cli" / "cli.local.toml").write_text(
                '[notify]\nenabled = true\ntopic = "foo-quiet-otter-lantern"\n',
                encoding="utf-8",
                newline="\n",
            )
            with mock.patch.dict(os.environ, {"FOO_AI_CONFIG_DIR": directory}):
                notifier = make_notifier(True)
        self.assertIsNotNone(notifier)
        self.assertEqual(notifier.topic, "foo-quiet-otter-lantern")

    def test_make_notifier_reads_the_named_config(self):
        from foo_ai.cli import make_notifier

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "page.toml"
            path.write_text('[notify]\ntopic = "foo-abc"\n', encoding="utf-8", newline="\n")
            notifier = make_notifier(True, str(path))
        self.assertIsNotNone(notifier)
        self.assertEqual(notifier.topic, "foo-abc")

    def test_make_notifier_without_a_topic_prints_one_line(self):
        from foo_ai.cli import make_notifier

        stderr = io.StringIO()
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "cli").mkdir()
            (Path(directory) / "cli" / "cli.local.toml").write_text(
                "[notify]\nenabled = true\n", encoding="utf-8", newline="\n"
            )
            with mock.patch.dict(os.environ, {"FOO_AI_CONFIG_DIR": directory}), mock.patch(
                "sys.stderr", stderr
            ):
                self.assertIsNone(make_notifier(True))
        self.assertEqual(stderr.getvalue(), "notification has no topic\n")

    def test_make_notifier_with_a_broken_settings_file_prints_the_error(self):
        from foo_ai.cli import make_notifier

        stderr = io.StringIO()
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "cli").mkdir()
            (Path(directory) / "cli" / "cli.local.toml").write_text("this is not toml {\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"FOO_AI_CONFIG_DIR": directory}), mock.patch(
                "sys.stderr", stderr
            ):
                self.assertIsNone(make_notifier(True))
        self.assertIn("cli.local.toml", stderr.getvalue())

    def test_confirmer_notifies_only_when_it_waits(self):
        recorder = self.Recorder()
        self.assertTrue(
            Confirmer(True, self.Tty(""), io.StringIO(), notifier=recorder)("one")
        )
        self.assertFalse(
            Confirmer(False, io.StringIO("a\n"), io.StringIO(), notifier=recorder)("two")
        )
        self.assertEqual(recorder.calls, [])
        confirm = Confirmer(False, self.Tty("a\ny\n"), io.StringIO(), notifier=recorder)
        self.assertTrue(confirm("three"))
        self.assertTrue(confirm("four"))
        self.assertEqual(recorder.calls, [("approval", "three")])

    def test_asker_notifies_only_on_a_terminal(self):
        from foo_ai.cli import make_asker

        recorder = self.Recorder()
        questions = [
            {
                "id": "q1",
                "header": "Library",
                "question": "Which one?",
                "options": [{"label": "a"}, {"label": "b"}],
                "multiSelect": False,
            }
        ]
        with mock.patch("sys.stdin", io.StringIO("")):
            self.assertIsNone(make_asker(recorder)(questions))
        self.assertEqual(recorder.calls, [])
        stdout = io.StringIO()
        with mock.patch("sys.stdin", self.Tty("1\n")), mock.patch("sys.stdout", stdout):
            answers = make_asker(recorder)(questions)
        self.assertEqual(answers, [{"id": "q1", "selected": ["a"]}])
        self.assertEqual(recorder.calls, [("question", ["Which one?"])])

    def test_confirmer_marks_the_channel_waiting_around_the_prompt(self):
        from types import SimpleNamespace

        marks: list[bool] = []
        channel = SimpleNamespace(mark_waiting=marks.append)
        self.assertTrue(
            Confirmer(True, self.Tty(""), io.StringIO(), channel=channel)("one")
        )
        self.assertEqual(marks, [])
        confirm = Confirmer(False, self.Tty("y\n"), io.StringIO(), channel=channel)
        self.assertTrue(confirm("two"))
        self.assertEqual(marks, [True, False])

    def test_asker_marks_the_channel_waiting_around_the_questions(self):
        from types import SimpleNamespace
        from foo_ai.cli import make_asker

        marks: list[bool] = []
        channel = SimpleNamespace(mark_waiting=marks.append)
        questions = [
            {
                "id": "q1",
                "header": "Library",
                "question": "Which one?",
                "options": [{"label": "a"}, {"label": "b"}],
                "multiSelect": False,
            }
        ]
        stdout = io.StringIO()
        with mock.patch("sys.stdin", self.Tty("1\n")), mock.patch("sys.stdout", stdout):
            answers = make_asker(None, channel)(questions)
        self.assertEqual(answers, [{"id": "q1", "selected": ["a"]}])
        self.assertEqual(marks, [True, False])

    def test_asker_puts_the_question_on_the_channel_and_takes_the_phone_answer(self):
        from foo_ai.cli import make_asker

        class Channel:
            def __init__(self, answer):
                self.answer = answer
                self.published = None
                self.cleared = 0
                self.marks = []
                self.typed = []

            def mark_waiting(self, waiting):
                self.marks.append(waiting)

            def publish_ask(self, questions):
                self.published = questions
                return True

            def clear_ask(self):
                self.cleared += 1

            def wait_for_answer(self, wait=1, typed=True):
                self.typed.append(typed)
                return self.answer

        questions = [
            {
                "id": "q1",
                "header": "Library",
                "question": "Which one?",
                "options": [{"label": "a"}, {"label": "b"}],
                "multiSelect": False,
            }
        ]
        answers = [{"id": "q1", "selected": ["b"]}]
        channel = Channel(("phone", answers))
        stdout = io.StringIO()
        with mock.patch("sys.stdin", self.Tty("")), mock.patch("sys.stdout", stdout):
            found = make_asker(None, channel)(questions)
        self.assertEqual(found, answers)
        self.assertEqual(channel.published, questions)
        self.assertEqual(channel.marks, [True, False])
        self.assertEqual(channel.cleared, 1)
        self.assertEqual(channel.typed, [True])
        self.assertIn("Answer on the phone, or choose one [1-2]", stdout.getvalue())
        self.assertIn("answered on the phone", stdout.getvalue())

        dismissed = Channel(("phone", []))
        with mock.patch("sys.stdin", self.Tty("")), mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(make_asker(None, dismissed)(questions), [])

    def test_asker_takes_a_typed_line_when_the_phone_stays_quiet(self):
        from foo_ai.cli import make_asker

        class Channel:
            def __init__(self):
                self.cleared = 0
                self.typed = []

            def mark_waiting(self, waiting):
                return

            def publish_ask(self, questions):
                return True

            def clear_ask(self):
                self.cleared += 1

            def wait_for_answer(self, wait=1, typed=True):
                self.typed.append(typed)
                return ("typed", "2")

        channel = Channel()
        questions = [
            {
                "id": "q1",
                "header": "Library",
                "question": "Which one?",
                "options": [{"label": "a"}, {"label": "b"}],
                "multiSelect": False,
            }
        ]
        with mock.patch("sys.stdin", self.Tty("")), mock.patch("sys.stdout", io.StringIO()):
            found = make_asker(None, channel)(questions)
        self.assertEqual(found, [{"id": "q1", "selected": ["b"]}])
        self.assertEqual(channel.cleared, 1)
        self.assertEqual(channel.typed, [True])

    def test_a_pipe_waits_on_the_phone_when_the_channel_is_on(self):
        from foo_ai.cli import make_asker

        class Channel:
            def __init__(self, answer):
                self.answer = answer
                self.published = None
                self.typed = []

            def mark_waiting(self, waiting):
                return

            def publish_ask(self, questions):
                self.published = questions
                return True

            def clear_ask(self):
                return

            def wait_for_answer(self, wait=1, typed=True):
                self.typed.append(typed)
                return self.answer

        questions = [
            {
                "id": "q1",
                "header": "Library",
                "question": "Which one?",
                "options": [{"label": "a"}, {"label": "b"}],
                "multiSelect": False,
            }
        ]
        answers = [{"id": "q1", "selected": ["a"]}]
        channel = Channel(("phone", answers))
        with mock.patch("sys.stdin", io.StringIO("")), mock.patch("sys.stdout", io.StringIO()):
            found = make_asker(None, channel)(questions)
        self.assertEqual(found, answers)
        self.assertEqual(channel.published, questions)
        self.assertEqual(channel.typed, [False])

    def test_a_refused_publish_leaves_the_question_at_the_prompt(self):
        from foo_ai.cli import make_asker

        class Refused:
            def __init__(self):
                self.cleared = 0
                self.typed = []

            def mark_waiting(self, waiting):
                return

            def publish_ask(self, questions):
                return False

            def clear_ask(self):
                self.cleared += 1

            def wait_for_answer(self, wait=1, typed=True):
                self.typed.append(typed)
                return ("phone", [])

        channel = Refused()
        questions = [
            {
                "id": "q1",
                "header": "Library",
                "question": "Which one?",
                "options": [{"label": "a"}, {"label": "b"}],
                "multiSelect": False,
            }
        ]
        with mock.patch("sys.stdin", self.Tty("1\n")), mock.patch("sys.stdout", io.StringIO()):
            found = make_asker(None, channel)(questions)
        self.assertEqual(found, [{"id": "q1", "selected": ["a"]}])
        self.assertEqual(channel.cleared, 0)
        self.assertEqual(channel.typed, [])
        with mock.patch("sys.stdin", io.StringIO("")), mock.patch("sys.stdout", io.StringIO()):
            self.assertIsNone(make_asker(None, channel)(questions))

    def test_a_refused_publish_reads_the_answer_through_the_channel_reader(self):
        """The fallback prompt asks the channel's reader, not the stream."""
        from foo_ai.cli import make_asker

        class Unreadable(self.Tty):
            def readline(self, *args):
                raise AssertionError("the question read the stream the reader holds")

        class Refused:
            def __init__(self):
                self.reads = 0

            def mark_waiting(self, waiting):
                return

            def publish_ask(self, questions):
                return False

            def clear_ask(self):
                return

            def typed_line(self):
                self.reads += 1
                return "1"

        questions = [
            {
                "id": "q1",
                "header": "Library",
                "question": "Which one?",
                "options": [{"label": "a"}, {"label": "b"}],
                "multiSelect": False,
            }
        ]
        channel = Refused()
        stdout = io.StringIO()
        with mock.patch("sys.stdin", Unreadable("")), mock.patch("sys.stdout", stdout):
            found = make_asker(None, channel)(questions)
        self.assertEqual(found, [{"id": "q1", "selected": ["a"]}])
        self.assertEqual(channel.reads, 1)
        self.assertIn("Choose one [1-2]", stdout.getvalue())

    def test_one_shot_notifies_ready_and_error(self):
        from foo_ai.cli import _one_shot

        recorder = self.Recorder()

        class FakeAgent:
            def __init__(self, failure=None):
                self.failure = failure

            def ask(self, text):
                if self.failure is not None:
                    raise ChatError(self.failure)
                return "ok"

        with mock.patch("sys.stdout", io.StringIO()), mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(_one_shot(FakeAgent(), "hi", recorder), 0)
            self.assertEqual(_one_shot(FakeAgent("no server"), "hi", recorder), 1)
        self.assertEqual(recorder.calls, [("ready", "hi"), ("error", "no server")])

    def test_interactive_notifies_ready_error_and_a_slash(self):
        from types import SimpleNamespace
        from foo_ai.cli import _interactive

        recorder = self.Recorder()

        class FakeAgent:
            def __init__(self):
                self.toolbox = SimpleNamespace(
                    skills={"review": object()}, close_jobs=lambda: None
                )
                self.unfinished = False

            def ask(self, text):
                if text == "bad":
                    self.unfinished = True
                    raise ChatError("no server")
                self.unfinished = False

            def pending(self):
                return self.unfinished

            def resume(self):
                self.unfinished = False
                return "done"

            def run_slash(self, command, name, arguments):
                return "done" if arguments else None

            def reset(self):
                return "Conversation cleared."

        lines = ["one", "bad", "/resume", "/resume", "/review x", "/review", "/exit"]
        stdout = io.StringIO()
        with mock.patch("builtins.input", side_effect=lines):
            with mock.patch("sys.stdout", stdout), mock.patch("sys.stderr", io.StringIO()):
                code = _interactive(FakeAgent(), Confirmer(True, io.StringIO(""), io.StringIO()), recorder)
        self.assertEqual(code, 0)
        self.assertEqual(
            recorder.calls,
            [
                ("ready", "one"),
                ("error", "no server"),
                ("ready", "/resume"),
                ("ready", "/review x"),
            ],
        )
        self.assertIn("Nothing to resume.\n", stdout.getvalue())

    def test_an_interrupted_turn_prints_and_sends_nothing(self):
        from types import SimpleNamespace
        from foo_ai.cli import _interactive

        recorder = self.Recorder()

        class FakeAgent:
            def __init__(self):
                self.toolbox = SimpleNamespace(skills={}, close_jobs=lambda: None)

            def ask(self, text):
                raise KeyboardInterrupt()

        stdout = io.StringIO()
        with mock.patch("builtins.input", side_effect=["one", "/exit"]):
            with mock.patch("sys.stdout", stdout):
                code = _interactive(
                    FakeAgent(),
                    Confirmer(True, io.StringIO(""), io.StringIO()),
                    recorder,
                )
        self.assertEqual(code, 0)
        self.assertIn("\nInterrupted.\n", stdout.getvalue())
        self.assertEqual(recorder.calls, [])

    def test_resume_posts_its_line_and_answer_to_a_channel(self):
        from types import SimpleNamespace
        from foo_ai.cli import _interactive

        recorder = self.Recorder()

        class FakeAgent:
            def __init__(self):
                self.toolbox = SimpleNamespace(skills={}, close_jobs=lambda: None)
                self.sink = SimpleNamespace(take_output=lambda: "the answer", verbose=False)

            def pending(self):
                return True

            def resume(self):
                return "the answer"

        class Channel:
            def __init__(self, lines):
                self.lines = list(lines)
                self.published = []
                self.marks = []

            def read(self, prompt):
                return self.lines.pop(0)

            def publish(self, role, text):
                self.published.append((role, text))

            def mark_busy(self, busy):
                self.marks.append(busy)

        channel = Channel(["/resume", "/exit"])
        with mock.patch("sys.stdout", io.StringIO()):
            code = _interactive(
                FakeAgent(),
                Confirmer(True, io.StringIO(""), io.StringIO()),
                recorder,
                channel=channel,
            )
        self.assertEqual(code, 0)
        self.assertEqual(channel.published, [("user", "/resume"), ("assistant", "the answer")])
        self.assertEqual(channel.marks, [True, False])
        self.assertEqual(recorder.calls, [("ready", "/resume")])

    def test_notifier_posts_the_page_messages(self):
        sent = []
        notifier = Notifier("foo-abc", send=lambda *args: sent.append(args))
        notifier.ready("summarize the parser")
        notifier.error("  no\nserver ")
        notifier.approval("pytest -q")
        notifier.question(
            [
                {"id": "q1", "question": "Which one?"},
                {"id": "q2", "question": "  "},
                {"id": "q3", "question": "Now?"},
            ]
        )
        notifier.close()
        self.assertEqual(
            sorted(sent),
            sorted(
                [
                    ("foo-abc", "Foo AI is ready", "summarize the parser", "white_check_mark"),
                    ("foo-abc", "Foo AI hit an error", "no server", "warning"),
                    ("foo-abc", "Foo AI needs approval", "pytest -q", "hourglass_flowing_sand"),
                    ("foo-abc", "Foo AI has a question", "Which one? · Now?", "question"),
                ]
            ),
        )

    def test_notifier_failure_writes_one_line(self):
        def refuse(*args):
            raise NotifyError("HTTP 500")

        def explode(*args):
            raise RuntimeError("boom")

        stderr = io.StringIO()
        with mock.patch("sys.stderr", stderr):
            notifier = Notifier("foo-abc", send=refuse)
            notifier.ready("hi")
            notifier.close()
            self.assertEqual(stderr.getvalue(), "notification failed: HTTP 500\n")
            stderr.seek(0)
            stderr.truncate()
            notifier = Notifier("foo-abc", send=explode)
            notifier.ready("hi")
            notifier.close()
            self.assertEqual(stderr.getvalue(), "notification failed\n")

    def test_notify_flag_posts_the_ready_message(self):
        def reply(body, requests):
            return 200, "text/event-stream", sse(
                json.dumps({"choices": [{"delta": {"content": "Done."}}]})
            )

        server = HttpScript(reply)
        port = server.start_and_port()
        self.addCleanup(server.stop)
        sent = []
        stdout = io.StringIO()
        stderr = io.StringIO()
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as empty:
            settings = Path(directory) / "page.toml"
            settings.write_text(
                '[notify]\nenabled = true\ntopic = "foo-abc"\n',
                encoding="utf-8",
                newline="\n",
            )
            launch = Path(directory) / "launch.toml"
            launch.write_text('default_provider = "home"\n', encoding="utf-8", newline="\n")
            env = {
                "FOO_AI_CONFIG_DIR": empty,
                "FOO_AI_BASE_URL": f"http://127.0.0.1:{port}/v1",
                "FOO_AI_MODEL": "test-model",
            }
            with mock.patch.dict(os.environ, env), mock.patch(
                "foo_ai.notify.post_ntfy", side_effect=lambda *args: sent.append(args)
            ), mock.patch("sys.stdout", stdout), mock.patch("sys.stderr", stderr):
                code = main(
                    [
                        "--notify",
                        "--config",
                        str(settings),
                        "--launch",
                        str(launch),
                        "--workspace",
                        directory,
                        "hi",
                    ]
                )
        self.assertEqual(code, 0, stderr.getvalue())
        self.assertEqual(sent, [("foo-abc", "Foo AI is ready", "hi", "white_check_mark")])

    def test_a_stored_enabled_posts_without_the_flag(self):
        def reply(body, requests):
            return 200, "text/event-stream", sse(
                json.dumps({"choices": [{"delta": {"content": "Done."}}]})
            )

        def run(flags: list[str]) -> list[tuple]:
            """One launch in its own workspace, and what it sent to ntfy.sh."""
            server = HttpScript(reply)
            port = server.start_and_port()
            self.addCleanup(server.stop)
            sent: list[tuple] = []
            stdout = io.StringIO()
            stderr = io.StringIO()
            with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as empty:
                settings = Path(directory) / "cli.local.toml"
                settings.write_text(
                    '[notify]\nenabled = true\ntopic = "foo-abc"\n',
                    encoding="utf-8",
                    newline="\n",
                )
                launch = Path(directory) / "launch.toml"
                launch.write_text('default_provider = "home"\n', encoding="utf-8", newline="\n")
                env = {
                    "FOO_AI_CONFIG_DIR": empty,
                    "FOO_AI_BASE_URL": f"http://127.0.0.1:{port}/v1",
                    "FOO_AI_MODEL": "test-model",
                }
                with mock.patch.dict(os.environ, env), mock.patch(
                    "foo_ai.notify.post_ntfy", side_effect=lambda *args: sent.append(args)
                ), mock.patch("sys.stdout", stdout), mock.patch("sys.stderr", stderr):
                    code = main(
                        [
                            *flags,
                            "--config",
                            str(settings),
                            "--launch",
                            str(launch),
                            "--workspace",
                            directory,
                            "hi",
                        ]
                    )
            self.assertEqual(code, 0, stderr.getvalue())
            return sent

        self.assertEqual(
            run([]), [("foo-abc", "Foo AI is ready", "hi", "white_check_mark")]
        )
        self.assertEqual(run(["--no-notify"]), [])


class CliIntegrationTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "posix", "requires interval timers")
    def test_until_exit_codes(self):
        def reply(body, requests):
            return 200, "text/event-stream", sse(json.dumps({"choices": [{"delta": {"content": "Done"}}]}))

        server = HttpScript(reply)
        port = server.start_and_port()
        self.addCleanup(server.stop)
        for check, code, message in [("true", 0, "Check passed"), ("false", 1, "Budget exhausted")]:
            with tempfile.TemporaryDirectory() as directory:
                result = run_cli(
                    ["--until", check, "--max-steps", "1", "--max-seconds", "5", "task"],
                    Path(directory),
                    env={"FOO_AI_BASE_URL": f"http://127.0.0.1:{port}/v1", "FOO_AI_MODEL": "test-model"},
                )
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertIn(message, result.stdout + result.stderr)


    def test_one_shot_answer_tools_and_provider_error(self):
        state = {"calls": 0}

        def reply(body, requests):
            state["calls"] += 1
            if state["calls"] == 1:
                payload = sse(
                    json.dumps(
                        {
                            "choices": [
                                {
                                    "delta": {
                                        "tool_calls": [
                                            {
                                                "index": 0,
                                                "id": "call_0",
                                                "function": {
                                                    "name": "write_file",
                                                    "arguments": json.dumps({"path": "a.txt", "content": "hello\n"}),
                                                },
                                            }
                                        ]
                                    }
                                }
                            ],
                            "usage": {
                                "prompt_tokens": 178100,
                                "completion_tokens": 624,
                                "prompt_cache_hit_tokens": 175641,
                                "prompt_cache_miss_tokens": 2459,
                            },
                        }
                    )
                )
                return 200, "text/event-stream", payload
            payload = sse(
                json.dumps({"choices": [{"delta": {"content": "Done."}}], "usage": {"prompt_tokens": 10, "completion_tokens": 1}})
            )
            return 200, "text/event-stream", payload

        server = HttpScript(reply)
        port = server.start_and_port()
        self.addCleanup(server.stop)
        with tempfile.TemporaryDirectory() as directory:
            result = run_cli(
                ["--yes", "create a file"],
                Path(directory),
                env={"FOO_AI_BASE_URL": f"http://127.0.0.1:{port}/v1", "FOO_AI_MODEL": "test-model"},
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Foo AI · home · test-model\n", result.stdout)
            self.assertNotIn("Workspace ", result.stdout)
            self.assertIn("\n→ write_file", result.stdout)
            self.assertIn("wrote a.txt (6 bytes)", result.stdout)
            self.assertIn("Done.\n", result.stdout)
            self.assertIn("context 178.1K/1M · usage total 178100 624 · cache 98.62%", result.stderr)
            self.assertEqual((Path(directory) / "a.txt").read_bytes(), b"hello\n")
            stored = (Path(directory) / ".foo-ai" / "session.jsonl").read_text(encoding="utf-8")
            self.assertIn('"name": "write_file"', stored)
            self.assertIn('"content": "Done."', stored)
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        closed = sock.getsockname()[1]
        sock.close()
        with tempfile.TemporaryDirectory() as directory:
            failed = run_cli(
                ["say hi"],
                Path(directory),
                env={"FOO_AI_BASE_URL": f"http://127.0.0.1:{closed}/v1"},
            )
        self.assertEqual(failed.returncode, 1)
        self.assertIn("cannot reach ", failed.stderr)
        self.assertNotIn("\n\n", failed.stdout[-2:])

    def test_a_stalled_round_ends_and_the_prompt_returns(self):
        """A stream that stops sending bytes fails, so the next line still runs."""
        stall = threading.Event()

        class Stalling(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                self.rfile.read(length)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                try:
                    self.wfile.write(
                        b'data: {"choices": [{"delta": {"reasoning_content": "thinking"}}]}\n\n'
                    )
                    self.wfile.flush()
                except OSError:
                    return
                stall.wait(60)

            def log_message(self, fmt, *args):
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Stalling)
        threading.Thread(target=server.serve_forever, daemon=True).start()

        def finish():
            stall.set()
            server.shutdown()
            server.server_close()

        self.addCleanup(finish)
        port = server.server_address[1]
        with tempfile.TemporaryDirectory() as directory:
            started = time.monotonic()
            result = run_cli(
                ["--read-timeout", "0.5"],
                Path(directory),
                stdin="hi\n/exit\n",
                env={"FOO_AI_BASE_URL": f"http://127.0.0.1:{port}/v1"},
                timeout=60,
            )
            elapsed = time.monotonic() - started
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("cannot reach ", result.stderr)
        self.assertIn("timed out", result.stderr)
        self.assertNotIn("Interrupted.", result.stdout)
        self.assertLess(elapsed, 40)

    @unittest.skipUnless(os.name == "posix", "uses select on a pipe")
    def test_stopped_server_returns_during_an_unattended_request(self):
        received = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                received.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"choices":[{"message":{"content":"back online"}}]}')

            def log_message(self, *args):
                pass

        with tempfile.TemporaryDirectory() as directory, ThreadingHTTPServer(
            ("127.0.0.1", 0), Handler, bind_and_activate=False
        ) as server:
            # Reserve a port with no listener until the CLI reports a real refusal.
            server.server_bind()
            url = f"http://127.0.0.1:{server.server_port}/v1"
            with subprocess.Popen(
                [sys.executable, "-B", "-m", "foo_ai", "--until", "true", "--max-steps", "3",
                 "--max-seconds", "12", "work"], cwd=directory,
                env=clean_env({"FOO_AI_BASE_URL": url}), stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            ) as child:
                try:
                    errors = b""
                    while b"Retrying" not in errors:
                        self.assertTrue(select.select([child.stderr], [], [], 5)[0])
                        part = os.read(child.stderr.fileno(), 4096)
                        self.assertTrue(part, errors)
                        errors += part
                    server.server_activate()
                    server.timeout = 6
                    server.handle_request()
                    stdout, stderr = child.communicate(timeout=8)
                finally:
                    if child.poll() is None:
                        child.kill()
            self.assertEqual(child.returncode, 0, stderr)
            self.assertIn(b"back online", stdout)
            self.assertIn(b"Check passed", stdout)
            self.assertIn(b"Provider recovered.", stderr)
            self.assertEqual(len(received), 1)
            rows = (Path(directory) / ".foo-ai/session.jsonl").read_text().splitlines()
            self.assertEqual([json.loads(row)["role"] for row in rows], ["system", "user", "assistant"])

    def test_resume_answers_the_message_a_failed_round_left_behind(self):
        def reply(body, requests):
            if len(requests) == 1:
                return 401, "text/plain", "authorization required"
            return 200, "text/event-stream", sse(
                json.dumps({"choices": [{"delta": {"content": "Hi again."}}]})
            )

        server = HttpScript(reply)
        port = server.start_and_port()
        self.addCleanup(server.stop)
        with tempfile.TemporaryDirectory() as directory:
            result = run_cli(
                [],
                Path(directory),
                stdin="hi\n/resume\n/exit\n",
                env={
                    "FOO_AI_BASE_URL": f"http://127.0.0.1:{port}/v1",
                    "FOO_AI_MODEL": "test-model",
                },
            )
            stored = [
                json.loads(line)
                for line in (Path(directory) / ".foo-ai" / "session.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()
            ]
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("HTTP 401", result.stderr)
        self.assertIn("Hi again.\n", result.stdout)
        self.assertIn("Workspace ", result.stdout)
        resumed = server.requests[1]["body"]["messages"]
        self.assertEqual([message["role"] for message in resumed], ["system", "user"])
        self.assertEqual(resumed[-1]["content"], "hi")
        self.assertEqual(
            [message["role"] for message in stored], ["system", "user", "assistant"]
        )
        self.assertEqual(stored[-1]["content"], "Hi again.")

    def test_resume_with_nothing_to_answer_prints_a_line(self):
        with tempfile.TemporaryDirectory() as directory:
            result = run_cli([], Path(directory), stdin="/resume\n/exit\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count("Nothing to resume.\n"), 1)

    def test_a_zero_read_timeout_waits_and_still_answers(self):
        def reply(body, requests):
            return 200, "text/event-stream", sse(
                json.dumps({"choices": [{"delta": {"content": "Hi"}}]})
            )

        server = HttpScript(reply)
        port = server.start_and_port()
        self.addCleanup(server.stop)
        with tempfile.TemporaryDirectory() as directory:
            result = run_cli(
                ["--read-timeout", "0", "say hi"],
                Path(directory),
                env={"FOO_AI_BASE_URL": f"http://127.0.0.1:{port}/v1"},
                timeout=60,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Hi", result.stdout)
        self.assertNotIn("cannot reach ", result.stderr)

    def test_shell_is_skipped_when_stdin_is_not_a_terminal(self):
        def reply(body, requests):
            if len(requests) == 1:
                payload = sse(
                    json.dumps(
                        {
                            "choices": [
                                {
                                    "delta": {
                                        "tool_calls": [
                                            {
                                                "index": 0,
                                                "id": "call_0",
                                                "function": {
                                                    "name": "shell",
                                                    "arguments": json.dumps(
                                                        {
                                                            "command": f"\"{sys.executable}\" -c \"open('ran.txt','w').write('x')\""
                                                        }
                                                    ),
                                                },
                                            }
                                        ]
                                    }
                                }
                            ]
                        }
                    )
                )
                return 200, "text/event-stream", payload
            return 200, "text/event-stream", sse(json.dumps({"choices": [{"delta": {"content": "skipped"}}]}))

        server = HttpScript(reply)
        port = server.start_and_port()
        self.addCleanup(server.stop)
        with tempfile.TemporaryDirectory() as directory:
            result = run_cli(
                ["run it"],
                Path(directory),
                stdin="",
                env={"FOO_AI_BASE_URL": f"http://127.0.0.1:{port}/v1"},
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Skipped: pass --yes to run shell commands.", result.stdout)
            self.assertIn("← shell (", result.stdout)
            self.assertFalse((Path(directory) / "ran.txt").exists())
            self.assertIn("skipped\n", result.stdout)

    def test_cli_yes_setting_runs_the_shell_and_no_yes_overrides(self):
        command = f"\"{sys.executable}\" -c \"open('ran.txt','w').write('x')\""

        def reply(body, requests):
            if len(requests) == 1:
                payload = sse(
                    json.dumps(
                        {
                            "choices": [
                                {
                                    "delta": {
                                        "tool_calls": [
                                            {
                                                "index": 0,
                                                "id": "call_0",
                                                "function": {
                                                    "name": "shell",
                                                    "arguments": json.dumps({"command": command}),
                                                },
                                            }
                                        ]
                                    }
                                }
                            ]
                        }
                    )
                )
                return 200, "text/event-stream", payload
            return 200, "text/event-stream", sse(
                json.dumps({"choices": [{"delta": {"content": "ran"}}]})
            )

        def start() -> dict:
            """A fresh server, so each run counts its own requests."""
            server = HttpScript(reply)
            port = server.start_and_port()
            self.addCleanup(server.stop)
            return {"FOO_AI_BASE_URL": f"http://127.0.0.1:{port}/v1"}

        with tempfile.TemporaryDirectory() as directory:
            settings = Path(directory) / "page.toml"
            settings.write_text("[cli]\nyes = true\n", encoding="utf-8", newline="\n")
            allowed = Path(directory) / "allowed"
            allowed.mkdir()
            ran = run_cli(["--config", str(settings), "run it"], allowed, stdin="", env=start())
            self.assertEqual(ran.returncode, 0, ran.stderr)
            self.assertTrue((allowed / "ran.txt").is_file())
            self.assertIn("ran\n", ran.stdout)
            denied = Path(directory) / "denied"
            denied.mkdir()
            asked = run_cli(
                ["--config", str(settings), "--no-yes", "run it"], denied, stdin="", env=start()
            )
            self.assertEqual(asked.returncode, 0, asked.stderr)
            self.assertIn("Skipped: pass --yes to run shell commands.", asked.stdout)
            self.assertFalse((denied / "ran.txt").exists())

    def test_cli_thinking_and_verbose_settings_reach_the_run(self):
        def reply(body, requests):
            if len(requests) == 1:
                payload = sse(
                    json.dumps({"choices": [{"delta": {"reasoning_content": "weigh it"}}]}),
                    json.dumps(
                        {
                            "choices": [
                                {
                                    "delta": {
                                        "tool_calls": [
                                            {
                                                "index": 0,
                                                "id": "call_0",
                                                "function": {
                                                    "name": "read_file",
                                                    "arguments": json.dumps({"path": "note.txt"}),
                                                },
                                            }
                                        ]
                                    }
                                }
                            ]
                        }
                    ),
                )
                return 200, "text/event-stream", payload
            return 200, "text/event-stream", sse(
                json.dumps({"choices": [{"delta": {"content": "read"}}]})
            )

        def start() -> dict:
            """A fresh server, so each run counts its own requests."""
            server = HttpScript(reply)
            port = server.start_and_port()
            self.addCleanup(server.stop)
            return {"FOO_AI_BASE_URL": f"http://127.0.0.1:{port}/v1"}

        with tempfile.TemporaryDirectory() as directory:
            settings = Path(directory) / "page.toml"
            settings.write_text(
                "[cli]\nthinking = true\nverbose = true\n", encoding="utf-8", newline="\n"
            )
            loud = Path(directory) / "loud"
            loud.mkdir()
            (loud / "note.txt").write_text("alpha\n", encoding="utf-8", newline="\n")
            shown = run_cli(["--config", str(settings), "read it"], loud, stdin="", env=start())
            self.assertEqual(shown.returncode, 0, shown.stderr)
            self.assertIn("weigh it", shown.stderr)
            self.assertIn("1|alpha", shown.stdout)
            quiet = Path(directory) / "quiet"
            quiet.mkdir()
            (quiet / "note.txt").write_text("alpha\n", encoding="utf-8", newline="\n")
            hidden = run_cli(
                ["--config", str(settings), "--no-show-thinking", "--no-verbose", "read it"],
                quiet,
                stdin="",
                env=start(),
            )
            self.assertEqual(hidden.returncode, 0, hidden.stderr)
            self.assertNotIn("weigh it", hidden.stderr)
            self.assertIn("← read_file (", hidden.stdout)
            self.assertNotIn("1|alpha", hidden.stdout)

    def test_a_broken_settings_file_prints_one_line_and_still_runs(self):
        def reply(body, requests):
            return 200, "text/event-stream", sse(
                json.dumps({"choices": [{"delta": {"content": "ok"}}]})
            )

        server = HttpScript(reply)
        port = server.start_and_port()
        self.addCleanup(server.stop)
        stdout = io.StringIO()
        stderr = io.StringIO()
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as named:
            settings = Path(named) / "page.toml"
            settings.write_text("this is not toml {\n", encoding="utf-8")
            launch = Path(directory) / "launch.toml"
            launch.write_text('default_provider = "home"\n', encoding="utf-8")
            env = {
                "FOO_AI_BASE_URL": f"http://127.0.0.1:{port}/v1",
                "FOO_AI_CONFIG_DIR": directory,
            }
            with mock.patch.dict(os.environ, env), mock.patch(
                "sys.stdout", stdout
            ), mock.patch("sys.stderr", stderr):
                code = main(
                    [
                        "--notify",
                        "--config",
                        str(settings),
                        "--launch",
                        str(launch),
                        "--workspace",
                        directory,
                        "hi",
                    ]
                )
        self.assertEqual(code, 0, stderr.getvalue())
        self.assertEqual(stderr.getvalue().count("page.toml"), 1)
        self.assertNotIn("notification has no topic", stderr.getvalue())
        self.assertIn("ok\n", stdout.getvalue())


class SkillTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tmp.name).resolve()

    def tearDown(self):
        self.tmp.cleanup()

    def _write_skill(self, name: str, text: str) -> None:
        directory = self.workspace / ".foo-ai" / "skills" / name
        directory.mkdir(parents=True)
        (directory / "SKILL.md").write_text(text, encoding="utf-8", newline="\n")

    def _agent(self, rounds, catalog=None, max_steps=8):
        catalog = load_skills(self.workspace) if catalog is None else catalog
        session = Session(self.workspace, prompt=system_prompt(catalog, self.workspace))
        sink = Sink()
        client = ScriptedClient(rounds)
        provider = Provider("home", "http://127.0.0.1:9/v1", "test", 1_000_000, "", {})
        toolbox = Toolbox(self.workspace, confirm=lambda command: True, skills=catalog)
        agent = Agent(
            provider=provider,
            session=session,
            toolbox=toolbox,
            client=client,
            sink=sink,
            max_steps=max_steps,
        )
        return agent, session, sink, client, catalog

    @unittest.skipUnless(os.name == "posix", "requires interval timers")
    def test_until_shares_skill_budget_and_propagates_provider_failure(self):
        for reply, reason in [(answer("reviewed"), "max-steps"), (ChatError("offline"), "offline")]:
            agent, _, _, client, _ = self._agent([
                tool_call("run_skill", '{"name":"review","arguments":"focus"}'), reply,
            ], max_steps=2)
            with self.assertRaisesRegex(ChatError, reason):
                run_until(agent, "review", "false", 5)
            self.assertEqual(len(client.seen), 2)

    @unittest.skipUnless(os.name == "posix", "requires interval timers")
    def test_until_skips_closing_round_at_child_limit(self):
        launch = self.workspace / "foo-ai.toml"
        launch.write_text("[subagents.review]\nmax_steps = 1\n", encoding="utf-8")
        agent, _, _, client, _ = self._agent([
            tool_call("run_skill", '{"name":"review","arguments":"focus"}'),
            tool_call("list_dir", "{}"), answer("done"),
        ], max_steps=3)
        agent.subagents = load_config("home", launch_file=launch).subagents
        run_until(agent, "review", "true", 5)
        self.assertEqual(len(client.seen), 3)
        self.assertIsNotNone(client.seen[-1]["tools"])
        self.assertIn("tool-call limit reached", client.seen[-1]["messages"][-1]["content"])

    def test_builtin_review_and_project_override(self):
        catalog = load_skills(self.workspace)
        self.assertEqual([skill.name for skill in catalog.entries], ["explore", "review"])
        explore = catalog.get("explore")
        self.assertEqual(explore.run, "subagent")
        self.assertEqual(explore.tools, ("read_file", "list_dir", "glob", "grep"))
        self.assertEqual(explore.shell, ())
        self.assertEqual(explore.task, "")
        self.assertTrue(explore.body.startswith("You are a read-only exploration subagent."))
        review = catalog.get("review")
        self.assertEqual(review.run, "subagent")
        self.assertEqual(review.tools, ("read_file", "list_dir", "grep", "shell"))
        self.assertEqual(review.shell, ("git status", "git diff", "git log", "git show"))
        self.assertEqual(review.task, "Review the uncommitted changes.")
        self.assertTrue(review.body.startswith("You are a read-only code reviewer."))
        prompt = system_prompt(catalog, self.workspace)
        self.assertFalse(prompt.endswith("\n"))
        self.assertIn(f"\n\nWorkspace: {self.workspace}\nTool paths are relative to that directory. The shell starts there.", prompt)
        self.assertIn(
            "\n\nSkills:\n- explore (subagent): Investigate repository structure or behavior in a read-only subagent.\n- review (subagent): Review the working tree for correctness, security, and missing tests.",
            prompt,
        )
        self.assertEqual(
            [item["function"]["name"] for item in Toolbox(self.workspace, lambda command: True, skills=catalog).schemas()],
            [
                "read_file",
                "list_dir",
                "glob",
                "grep",
                "write_file",
                "edit_file",
                "shell",
                "todo_write",
                "ask",
                "run_skill",
            ],
        )
        self._write_skill(
            "review",
            "---\nname: review\ndescription: Project review.\nrun: inline\n---\n\nProject body.\n",
        )
        self._write_skill(
            "check",
            "---\nname: check\ndescription: Check a module.\nrun: inline\n---\n\nCheck it.\n",
        )
        self._write_skill("Nope", "---\nname: Nope\n---\n\nHi.\n")
        self._write_skill("note", "hello\n")
        replaced = load_skills(self.workspace)
        self.assertEqual([skill.name for skill in replaced.entries], ["check", "explore", "review"])
        self.assertEqual(replaced.get("review").description, "Project review.")
        self.assertEqual(replaced.get("review").body, "Project body.")
        self.assertEqual(replaced.get("check").run, "inline")
        self.assertEqual(
            replaced.skipped,
            [
                "Skill skipped: .foo-ai/skills/Nope/SKILL.md: invalid skill name\n",
                "Skill skipped: .foo-ai/skills/note/SKILL.md: frontmatter is missing\n",
            ],
        )
        self.assertEqual(skills_banner(replaced), "Skills: /check, /explore, /review.")

    def test_without_shell_removes_skill_shell_tools(self):
        self._write_skill(
            "touchy",
            "---\nname: touchy\ndescription: Touch files.\nrun: subagent\ntools: shell, read_file\n"
            "shell:\n  - touch\n---\n\nTouch it.\n",
        )
        original = load_skills(self.workspace)
        catalog = without_shell(original)
        self.assertEqual(catalog.get("review").tools, ("read_file", "list_dir", "grep"))
        self.assertEqual(catalog.get("review").shell, ())
        self.assertEqual(catalog.get("touchy").tools, ("read_file",))
        self.assertEqual(catalog.get("touchy").shell, ())
        self.assertEqual(original.get("review").shell, ("git status", "git diff", "git log", "git show"))
        self.assertEqual([skill.name for skill in catalog.entries],
                         [skill.name for skill in original.entries])

    def test_subagent_shell_is_denied_without_the_shell_tool(self):
        catalog = without_shell(load_skills(self.workspace))
        agent, _, _, client, _ = self._agent(
            [
                tool_call("run_skill", '{"name":"review","arguments":"focus"}'),
                tool_call("shell", '{"command":"git status"}'),
                answer("verdict"),
                answer("done"),
            ],
            catalog=catalog,
        )
        self.assertEqual(agent.ask("please"), "done")
        self.assertEqual(
            [item["function"]["name"] for item in client.seen[1]["tools"]],
            ["read_file", "list_dir", "grep"],
        )
        self.assertEqual(client.seen[2]["messages"][-1]["content"], "error: unknown tool 'shell'")

    def test_skipped_reasons_and_shell_guard(self):
        self._write_skill(
            "badsh",
            "---\nname: badsh\ndescription: Bad.\nrun: subagent\ntools: shell\nshell:\n  - git status | head\n---\n\nBody.\n",
        )
        catalog = load_skills(self.workspace)
        self.assertIn(
            "Skill skipped: .foo-ai/skills/badsh/SKILL.md: shell prefix contains a forbidden character\n",
            catalog.skipped,
        )
        self.assertTrue(command_allowed("git diff --stat", ("git diff",)))
        self.assertFalse(command_allowed("git difftool", ("git diff",)))
        self.assertFalse(command_allowed("git status && echo hi", ("git status",)))
        script = self.workspace / "say.py"
        script.write_text("print(123)\n", encoding="utf-8", newline="\n")
        command = f'"{sys.executable}" "{script}"'
        prefix = f'"{sys.executable}"'

        def confirm(value: str) -> bool:
            raise AssertionError(value)

        box = RestrictedToolbox(Toolbox(self.workspace, confirm), ("shell",), (prefix,))
        for fields in ({"read": "bg-1"}, {"wait": 1}):
            self.assertEqual(box.run("shell", {"command": command, **fields}),
                             "error: read and wait are not allowed for this skill")
        self.assertIn("123", box.run("shell", {"command": command}))
        self.assertEqual(box.run("shell", {"command": "echo hi"}), "error: command is not allowed for this skill")
        self.assertEqual(
            box.run("shell", {"command": command, "background": True}),
            "error: background is not allowed for this skill",
        )
        self.assertEqual(
            box.run("shell", {"id": "bg-1"}),
            "error: id is not allowed for this skill",
        )
        self.assertEqual(
            box.run("shell", {"id": "bg-1", "command": command, "background": True}),
            "error: id is not allowed for this skill",
        )
        self.assertEqual(
            box.run("shell", {"id": 1, "command": command}),
            "error: id is not allowed for this skill",
        )
        self.assertIn("123", box.run("shell", {"command": command, "id": None}))
        self.assertIn("123", box.run("shell", json.dumps({"command": command, "id": ""})))
        self.assertEqual(
            box.run("shell", {"command": command, "background": "yes"}),
            "error: background must be a boolean",
        )
        self.assertIn("123", box.run("shell", {"command": command, "background": False}))
        self.assertEqual(box.run("edit_file", {}), "error: unknown tool 'edit_file'")

    def test_slash_commands_are_reserved(self):
        names = ("stop", "jobs", "pwd", "status", "resume")
        for name in names:
            self._write_skill(
                name,
                f"---\nname: {name}\ndescription: Reserved.\nrun: inline\n---\n\nBody.\n",
            )
        catalog = load_skills(self.workspace)
        self.assertEqual([skill.name for skill in catalog.entries], ["explore", "review"])
        for name in names:
            self.assertIn(
                f"Skill skipped: .foo-ai/skills/{name}/SKILL.md: name is reserved\n",
                catalog.skipped,
            )

    def test_resume_keeps_a_literal_slash_prompt_after_restart(self):
        agent, _, _, _, _ = self._agent([ChatError("offline")])
        with self.assertRaises(ChatError):
            agent.ask("/review focus")
        agent, session, _, client, _ = self._agent([answer("done")])
        session.load()
        self.assertEqual(agent.resume(), "done")
        self.assertEqual(client.seen[0]["messages"][-1], {"role": "user", "content": "/review focus"})
        self.assertEqual(client.seen[0]["tools"], agent.toolbox.schemas())

    def test_resume_does_not_fall_back_to_parent_when_skill_disappears(self):
        self._write_skill("scan", "---\nname: scan\ndescription: Scan.\nrun: subagent\n---\n\nLook.\n")
        agent, _, _, _, _ = self._agent([ChatError("offline")])
        with self.assertRaises(ChatError):
            agent.run_slash("/scan here", "scan", "here")
        (self.workspace / ".foo-ai/skills/scan/SKILL.md").unlink()
        agent, session, _, client, _ = self._agent([])
        session.load()
        with self.assertRaisesRegex(ChatError, "scan"):
            agent.resume()
        self.assertTrue(agent.pending())
        self.assertEqual(client.seen, [])

    def test_resume_runs_a_failed_subagent_slash_again(self):
        agent, session, sink, client, catalog = self._agent(
            [ChatError("cannot reach http://127.0.0.1:9/v1: refused"), answer("verdict")]
        )
        with self.assertRaises(ChatError):
            agent.run_slash("/review focus", "review", "focus")
        session.load()
        plain = {"role": "user", "content": "/review focus"}
        self.assertEqual(_chat_messages(session.messages)[-1], plain)
        self.assertEqual(_responses_input(session.messages, store=False)[-1], plain)
        self.assertTrue(agent.pending())
        self.assertEqual(agent.resume(), "verdict")
        child = client.seen[1]
        self.assertEqual(child["tools"], client.seen[0]["tools"])
        self.assertEqual(child["messages"][1], {"role": "user", "content": "focus"})
        self.assertEqual(
            [message["role"] for message in session.messages],
            ["system", "user", "assistant"],
        )
        self.assertEqual(session.messages[-1]["content"], "verdict")
        self.assertFalse(agent.pending())
        self.assertIn("verdict", sink.contents)

    def test_child_effort_and_round_limit_are_local_to_the_skill(self):
        launch = self.workspace / "foo-ai.toml"
        launch.write_text(
            '[subagents.review]\nreasoning_effort = "high"\nmax_steps = 1\n'
            '[subagents.explore]\nreasoning_effort = "default"\n',
            encoding="utf-8",
        )
        config = load_config("home", launch_file=launch)
        agent, _, _, _, _ = self._agent([])
        agent.provider = config.provider
        agent.client = Client(config.provider, timeout=17)
        agent.subagents = config.subagents
        replies = iter([
            tool_call("run_skill", '{"name":"review","arguments":"focus"}'),
            tool_call("list_dir", "{}"), answer("verdict"), answer("done"), answer("found"),
        ])
        requests = []

        def complete(client, messages, tools, sink):
            self.assertEqual(client.timeout, 17)
            requests.append(_chat_payload(client.provider, messages, tools))
            return next(replies)

        with mock.patch.object(Client, "complete", complete):
            self.assertEqual(agent.ask("check"), "done")
            self.assertEqual(agent.run_slash("/explore files", "explore", "files"), "found")
        blocks = [item["chat_template_kwargs"] for item in requests]
        self.assertEqual([b.get("reasoning_effort") for b in blocks],
                         ["max", "high", "high", "max", None])
        self.assertTrue(all(b["thinking"] for b in blocks))
        self.assertNotIn("reasoning_effort", blocks[-1])
        self.assertNotIn("tools", requests[2])
        self.assertIn("tools", requests[3])
        self.assertIs(agent.client.provider, config.provider)

    def test_subagent_provider_formats_and_validation(self):
        launch = self.workspace / "foo-ai.toml"
        for bad in ["max_steps = 0", "max_steps = true", 'reasoning_effort = " "', "steps = 2"]:
            launch.write_text(f"[subagents.review]\n{bad}\n", encoding="utf-8")
            with self.assertRaisesRegex(ConfigError, "subagents.review"):
                load_config("home", launch_file=launch)
        launch.write_text(
            '[subagents.review]\nreasoning_effort = "high"\n'
            '[subagents.explore]\nreasoning_effort = "default"\n',
            encoding="utf-8",
        )
        settings = load_config("home", launch_file=launch).subagents
        provider = Provider("cloud", "http://example", "test", 1000, "", {"reasoning_effort": "max"})
        review = settings["review"].provider_for(provider)
        self.assertEqual(_chat_payload(review, [], None)["reasoning_effort"], "high")
        provider.api = "responses"
        provider.extra_body["reasoning"] = {"effort": "medium", "summary": "detailed"}
        review = settings["review"].provider_for(provider)
        explore = settings["explore"].provider_for(provider)
        self.assertEqual(_responses_payload(review, [], None)["reasoning"],
                         {"effort": "high", "summary": "detailed"})
        self.assertEqual(_responses_payload(explore, [], None)["reasoning"], {"summary": "detailed"})
        self.assertEqual(_responses_payload(provider, [], None)["reasoning"]["effort"], "max")

    def test_subagent_stays_out_of_the_parent_session(self):
        agent, session, sink, client, catalog = self._agent(
            [
                tool_call("run_skill", json.dumps({"name": "review", "arguments": "focus"})),
                answer("verdict", {"prompt_tokens": 10, "completion_tokens": 2}),
                answer("done"),
            ]
        )
        agent.context.ratio = 0.5
        self.assertEqual(agent.ask("please"), "done")
        self.assertEqual(agent.context.ratio, 0.5)
        child = client.seen[1]
        self.assertTrue(child["messages"][0]["content"].startswith("You are a read-only code reviewer."))
        self.assertEqual(child["messages"][1], {"role": "user", "content": "focus"})
        self.assertEqual(len(child["messages"]), 2)
        self.assertEqual(
            [item["function"]["name"] for item in child["tools"]],
            ["read_file", "list_dir", "grep", "shell"],
        )
        self.assertIn("\n[review] context ", "".join(sink.statuses))
        stored = (self.workspace / ".foo-ai" / "session.jsonl").read_text(encoding="utf-8")
        self.assertIn("verdict", stored)
        self.assertNotIn("You are a read-only code reviewer.", stored)
        self.assertEqual(
            [json.loads(line)["role"] for line in stored.splitlines()],
            ["system", "user", "assistant", "tool", "assistant"],
        )
        self.assertIn(
            "Skills:\n- explore (subagent): Investigate repository structure or behavior in a read-only subagent.\n- review (subagent):",
            session.messages[0]["content"],
        )

    def test_subagent_retries_temporary_failures_through_the_parent(self):
        agent, _, sink, client, _ = self._agent(
            [
                tool_call("run_skill", json.dumps({"name": "review", "arguments": "focus"})),
                TemporaryProviderError("offline"),
                answer("verdict"),
                answer("done"),
            ]
        )
        with mock.patch("foo_ai.recovery.sleep") as wait:
            self.assertEqual(agent.ask("please"), "done")
        self.assertEqual([call.args[0] for call in wait.call_args_list], [1])
        self.assertEqual(len(client.seen), 4)
        self.assertIn(
            "\n[review] Connection interrupted. Retrying this request in 1s with backoff.",
            "".join(sink.statuses),
        )
        self.assertIn("[review] Provider recovered.", "".join(sink.statuses))
        self.assertEqual(sink.results[0][1], "verdict")

    def test_sink_retry_waits_delegate_and_fall_back_to_recovery(self):
        delays = []

        class Waiter:
            def wait_retry(self, delay):
                delays.append(delay)

        TranscriptSink(ChildSink(Waiter(), "review", False)).wait_retry(3)
        self.assertEqual(delays, [3])
        with mock.patch("foo_ai.recovery.sleep") as sleep:
            TranscriptSink(Sink()).wait_retry(4)
            ChildSink(None, "review", False).wait_retry(5)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [4, 5])

    def test_inline_unknown_and_required_arguments(self):
        self._write_skill(
            "check",
            "---\nname: check\ndescription: Check a module.\nrun: inline\n---\n\nCheck it.\n",
        )
        agent, session, sink, client, catalog = self._agent(
            [
                tool_call("run_skill", json.dumps({"name": "check", "arguments": "the parser"})),
                answer("done"),
            ]
        )
        self.assertEqual(agent.ask("please"), "done")
        self.assertEqual(len(client.seen), 2)
        self.assertEqual(sink.results[0][1], "Check it.\n\nArguments:\nthe parser")
        box = agent.toolbox
        self.assertEqual(box.run("run_skill", json.dumps({"name": "missing"})), "error: unknown skill 'missing'")
        self.assertEqual(box.run("run_skill", json.dumps({"name": "review"})), "error: arguments are required for subagent skill 'review'")
        self.assertEqual(
            box.run("run_skill", json.dumps({"name": "review", "arguments": 1})),
            "error: arguments must be a string",
        )

    def test_child_error_verbose_trace_and_step_cap(self):
        agent, session, sink, client, catalog = self._agent(
            [
                tool_call("run_skill", json.dumps({"name": "review", "arguments": "focus"})),
                ChatError("HTTP 500 from http://x: boom"),
                answer("continued"),
            ]
        )
        self.assertEqual(agent.ask("please"), "continued")
        self.assertEqual(sink.results[0][1], "error: HTTP 500 from http://x: boom")
        (self.workspace / "note.txt").write_text("hello\n", encoding="utf-8", newline="\n")
        agent, session, sink, client, catalog = self._agent(
            [
                tool_call("run_skill", json.dumps({"name": "review", "arguments": "focus"})),
                tool_call("read_file", json.dumps({"path": "note.txt"})),
                answer("verdict"),
                answer("done"),
            ]
        )
        sink.verbose = True
        self.assertEqual(agent.ask("please"), "done")
        printed = "".join(sink.contents)
        self.assertIn("\n[review] → read_file", printed)
        self.assertIn("\n[review] 1|hello\n[1 lines shown, 1 total]\n", printed)
        agent, session, sink, client, catalog = self._agent(
            [
                tool_call("run_skill", json.dumps({"name": "review", "arguments": "focus"})),
                tool_call("read_file", json.dumps({"path": "note.txt"})),
                answer("verdict"),
                answer("done"),
            ],
            max_steps=1,
        )
        self.assertEqual(agent.ask("please"), "done")
        self.assertEqual(sink.results[0][1], "verdict")
        self.assertIsNone(client.seen[2]["tools"])

    def test_slash_review_and_resume_prompt(self):
        bare, session, sink, client, catalog = self._agent([])
        self.assertIsNone(bare.run_slash("/explore", "explore", ""))
        self.assertEqual(sink.statuses, ["error: arguments are required for subagent skill 'explore'\n"])
        self.assertEqual(len(session.messages), 1)
        agent, session, sink, client, catalog = self._agent([answer("Looks good.")])
        self.assertEqual(agent.run_slash("/review", "review", ""), "Looks good.")
        self.assertEqual(sink.contents, ["Looks good."])
        self.assertEqual(session.messages[1]["content"], "/review")
        self.assertEqual(session.messages[2]["content"], "Looks good.")
        self.assertEqual(session.messages[2]["reasoning_content"], "")
        self.assertNotIn("tool_calls", session.messages[2])
        self.assertEqual(client.seen[0]["messages"][1]["content"], "Review the uncommitted changes.")
        self._write_skill(
            "scan",
            "---\nname: scan\ndescription: Scan.\nrun: subagent\n---\n\nLook.\n",
        )
        self._write_skill(
            "find",
            "---\nname: find\ndescription: Find.\nrun: subagent\ntools: grep, glob\n---\n\nFind.\n",
        )
        loaded = load_skills(self.workspace)
        self.assertEqual(loaded.get("scan").tools, ("read_file", "list_dir", "glob", "grep"))
        self.assertEqual(loaded.get("find").tools, ("glob", "grep"))
        agent, session, sink, client, catalog = self._agent([])
        self.assertIsNone(agent.run_slash("/scan", "scan", ""))
        self.assertEqual(sink.statuses, ["error: arguments are required for subagent skill 'scan'\n"])
        self.assertEqual(len(session.messages), 1)
        session.add_user("hi")
        session.save()
        fresh = Session(self.workspace, prompt="custom prompt")
        self.assertEqual(fresh.load(), "Resumed .foo-ai/session.jsonl (1 messages).")
        self.assertEqual(fresh.messages[0]["content"], "custom prompt")
        fresh.reset()
        self.assertEqual(fresh.messages[0]["content"], "custom prompt")

    def test_cli_slash_is_interactive_only(self):
        captured = {}

        def reply(body, requests):
            captured.setdefault("bodies", []).append(body)
            payload = sse(json.dumps({"choices": [{"delta": {"content": "Looks good."}}]}))
            return 200, "text/event-stream", payload

        server = HttpScript(reply)
        port = server.start_and_port()
        self.addCleanup(server.stop)
        env = {"FOO_AI_BASE_URL": f"http://127.0.0.1:{port}/v1", "FOO_AI_MODEL": "test-model"}
        interactive = run_cli([], self.workspace, stdin="/review\n/exit\n", env=env)
        self.assertEqual(interactive.returncode, 0, interactive.stderr)
        self.assertIn("Looks good.", interactive.stdout)
        self.assertIn("Skills: /explore, /review.\n", interactive.stdout)
        child = captured["bodies"][0]
        self.assertTrue(child["messages"][0]["content"].startswith("You are a read-only code reviewer."))
        self.assertEqual(child["messages"][1]["content"], "Review the uncommitted changes.")
        self.assertEqual(
            [item["function"]["name"] for item in child["tools"]],
            ["read_file", "list_dir", "grep", "shell"],
        )
        stored = (self.workspace / ".foo-ai" / "session.jsonl").read_text(encoding="utf-8")
        self.assertIn('"content": "/review"', stored)
        self.assertNotIn("You are a read-only code reviewer.", stored)
        one_shot = run_cli(["/review"], self.workspace, env=env)
        self.assertEqual(one_shot.returncode, 0, one_shot.stderr)
        parent = captured["bodies"][1]
        self.assertTrue(parent["messages"][0]["content"].startswith("You are Foo AI"))
        self.assertIn(f"Workspace: {self.workspace}", parent["messages"][0]["content"])
        self.assertEqual(parent["messages"][-1]["content"], "/review")


if __name__ == "__main__":
    unittest.main()
