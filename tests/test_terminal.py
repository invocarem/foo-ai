import ctypes
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from foo_ai.cli import _interactive
from foo_ai.terminal import (
    WorkspaceDisplay,
    _branch,
    _flag,
    _is_pty_name,
    _line,
    _parse_pipe_name,
    _safe,
    _virtual_terminal,
    _vt_mode,
    _width,
)


class TerminalTests(unittest.TestCase):
    def test_narrow_path(self):
        path = "/very/long/path/" + "界" * 16 + "/repo"
        for columns in range(12, 80):
            line = _line(path, "main", "Working", columns)
            self.assertLess(_width(line), columns)
            self.assertIn("Working", line)
        self.assertIn("repo", _line(path, "main", "Working", 20))

    def test_truncation_uses_an_ellipsis(self):
        line = _line("/very/long/path/" + "界" * 16 + "/repo", "main", "Working", 40)
        self.assertIn("…", line)
        self.assertNotIn("...", line)
        self.assertIn("repo", line)

    def test_line_keeps_the_branch_when_it_fits(self):
        self.assertEqual(_line("/w/repo", "main", "Ready", 40), " /w/repo | main | Ready")
        self.assertEqual(_line("/w/repo", "main", "Ready", 20), " /w/repo | Ready")

    def test_line_keeps_the_state_when_narrow(self):
        self.assertEqual(_line("/a/very/long/path", "main", "Working", 12), " Working")
        self.assertEqual(_line("/a/very/long/path", "main", "Working", 13), " … | Working")
        self.assertEqual(_line("/a/very/long/path", "main", "Working", 4), "")

    def test_safe_replaces_non_printable_characters(self):
        self.assertEqual(_safe("a\x1b[31mb\nc"), "a?[31mb?c")

    def test_simple_prompt_flag_values(self):
        for value in ("1", "yes", "true", "TRUE", " 1 "):
            with patch.dict(os.environ, FOO_AI_SIMPLE_PROMPT=value):
                self.assertTrue(_flag("FOO_AI_SIMPLE_PROMPT"), value)
        for value in ("", "0", "false", "FALSE", " false "):
            with patch.dict(os.environ, FOO_AI_SIMPLE_PROMPT=value):
                self.assertFalse(_flag("FOO_AI_SIMPLE_PROMPT"), value)
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(_flag("FOO_AI_SIMPLE_PROMPT"))

    def test_dumb_terminal_uses_the_simple_prompt(self):
        with patch.dict(os.environ, TERM="dumb"), patch(
            "sys.stdin.isatty", return_value=True
        ), patch("sys.stdout", io.StringIO()) as out:
            out.isatty = lambda: True
            display = WorkspaceDisplay(Path("project"))
            with display.session():
                self.assertEqual(display.prompt(), "\n[project]\n> ")
            self.assertEqual(out.getvalue(), "")

    def test_branch_without_a_workspace(self):
        self.assertEqual(_branch(None), "")

    def test_branch_when_git_fails(self):
        with patch("foo_ai.terminal.subprocess.run", side_effect=OSError("no git")):
            self.assertEqual(_branch(Path(".")), "")
        with patch(
            "foo_ai.terminal.subprocess.run",
            side_effect=subprocess.TimeoutExpired("git", 1),
        ):
            self.assertEqual(_branch(Path(".")), "")
        with patch(
            "foo_ai.terminal.subprocess.run", return_value=Mock(stdout="", returncode=1)
        ):
            self.assertEqual(_branch(Path(".")), "")

    def test_branch_sanitizes_git_output(self):
        with patch(
            "foo_ai.terminal.subprocess.run",
            return_value=Mock(stdout="fe\x1bature\n", returncode=0),
        ):
            self.assertEqual(_branch(Path(".")), "fe?ature")

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_branch_reads_git(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
            subprocess.run(
                ["git", "init", "-q"], cwd=workspace, check=True, capture_output=True
            )
            subprocess.run(
                git + ["commit", "-q", "--allow-empty", "-m", "init"],
                cwd=workspace, check=True, capture_output=True,
            )
            subprocess.run(
                ["git", "checkout", "-q", "-b", "feature"],
                cwd=workspace, check=True, capture_output=True,
            )
            self.assertEqual(_branch(workspace), "feature")
            subprocess.run(
                ["git", "checkout", "-q", "--detach"],
                cwd=workspace, check=True, capture_output=True,
            )
            self.assertEqual(_branch(workspace), "")

    def test_pty_pipe_names(self):
        self.assertTrue(_is_pty_name("\\msys-1234-pty3-to-master-nat"))
        self.assertTrue(_is_pty_name("\\msys-1234-pty3-from-master-nat"))
        self.assertFalse(_is_pty_name("\\pipe\\foo"))
        self.assertFalse(_is_pty_name("\\msys-1234-something"))
        self.assertFalse(_is_pty_name(""))

    def test_pipe_name_parsing(self):
        name = "\\msys-1234-pty3-to-master-nat"
        encoded = name.encode("utf-16-le")
        raw = len(encoded).to_bytes(4, "little") + encoded + b"\0" * 16
        self.assertEqual(_parse_pipe_name(raw), name)
        self.assertEqual(_parse_pipe_name(b"\0\0\0\0"), "")

    def test_vt_mode_enables_processing_and_returns_the_previous_mode(self):
        class Kernel:
            def __init__(self, mode=0x0001, set_ok=True):
                self.mode = mode
                self.set_ok = set_ok
                self.set = []

            def GetConsoleMode(self, handle, pointer):
                ctypes.cast(pointer, ctypes.POINTER(ctypes.c_ulong)).contents.value = self.mode
                return 1

            def SetConsoleMode(self, handle, value):
                self.set.append(value)
                return 1 if self.set_ok else 0

        kernel = Kernel()
        self.assertEqual(_vt_mode(kernel, None), 0x0001)
        self.assertEqual(kernel.set, [0x0005])
        self.assertIsNone(_vt_mode(Kernel(set_ok=False), None))
        self.assertIsNone(_vt_mode(Kernel(mode=0, set_ok=False), None))

    def test_windows_console_mode_is_restored(self):
        def get_mode(handle, pointer):
            ctypes.cast(pointer, ctypes.POINTER(ctypes.c_ulong)).contents.value = 0x0001
            return 1

        set_calls = []

        def set_mode(handle, value):
            set_calls.append(value)
            return 1

        kernel = SimpleNamespace(
            GetConsoleMode=Mock(side_effect=get_mode),
            SetConsoleMode=Mock(side_effect=set_mode),
        )
        msvcrt = SimpleNamespace(get_osfhandle=lambda fd: 7)
        with patch.dict(os.environ, {"TERM": "xterm"}, clear=True), patch(
            "os.name", "nt"
        ), patch.dict(sys.modules, {"msvcrt": msvcrt}), patch.object(
            ctypes, "WinDLL", return_value=kernel, create=True
        ):
            with _virtual_terminal() as enabled:
                self.assertTrue(enabled)
                self.assertEqual(set_calls, [0x0005])
            self.assertEqual(set_calls, [0x0005, 0x0001])

    def test_windows_pty_pipe_enables_the_display(self):
        name = "\\msys-1234-pty3-to-master-nat"
        encoded = name.encode("utf-16-le")
        info = len(encoded).to_bytes(4, "little") + encoded

        def get_info(handle, kind, buffer, size):
            ctypes.memmove(buffer, info, len(info))
            return 1

        kernel = SimpleNamespace(
            GetConsoleMode=Mock(return_value=0),
            SetConsoleMode=Mock(side_effect=AssertionError("no console mode to set")),
            GetFileInformationByHandleEx=Mock(side_effect=get_info),
        )
        out = io.StringIO()
        out.fileno = lambda: 1
        msvcrt = SimpleNamespace(get_osfhandle=lambda fd: 7)
        with patch.dict(os.environ, {"TERM": "xterm"}, clear=True), patch(
            "os.name", "nt"
        ), patch.dict(sys.modules, {"msvcrt": msvcrt}), patch.object(
            ctypes, "WinDLL", return_value=kernel, create=True
        ), patch("sys.stdout", out):
            with _virtual_terminal() as enabled:
                self.assertTrue(enabled)
        kernel.SetConsoleMode.assert_not_called()

    def test_display_sanitizes_the_path_and_title(self):
        workspace = Path("projects/re\x1bpo")
        with patch("foo_ai.terminal._tty", return_value=True), patch(
            "foo_ai.terminal._virtual_terminal", return_value=nullcontext(True)
        ):
            display = WorkspaceDisplay(workspace)
            self.assertEqual(display.path, _safe(str(workspace)))
            self.assertNotIn("\x1b", display.path)
            out = io.StringIO()
            with patch("sys.stdout", out):
                with display.session():
                    pass
        self.assertIn("\033]0;Foo AI - re?po\007", out.getvalue())

    def test_show_clears_the_old_row_on_resize(self):
        display = WorkspaceDisplay(Path("projects/repo"))
        display.interactive = True
        display.enabled = True
        out = io.StringIO()
        out.fileno = lambda: 1
        with patch("sys.stdout", out), patch(
            "foo_ai.terminal._console_row", return_value=None
        ), patch("os.get_terminal_size", return_value=(80, 24)):
            display.show("Working")
            out.seek(0)
            out.truncate(0)
            with patch("os.get_terminal_size", return_value=(100, 30)):
                display.show("Working")
        text = out.getvalue()
        self.assertIn("\0337\033[r\033[24;1H\033[2K\0338", text)
        self.assertIn("\033[1;29r", text)
        self.assertIn("\033[30;1H", text)
        self.assertEqual(display.rows, 30)

    def test_a_size_failure_clears_the_row(self):
        display = WorkspaceDisplay(Path("projects/repo"))
        display.interactive = True
        display.enabled = True
        display.rows = 24
        out = io.StringIO()
        out.fileno = lambda: 1
        with patch("sys.stdout", out), patch(
            "os.get_terminal_size", side_effect=OSError("not a console")
        ), patch("foo_ai.terminal._is_pty", return_value=False):
            display.show("Working")
        self.assertIn("\0337\033[r\033[24;1H\033[2K\0338", out.getvalue())
        self.assertEqual(display.rows, 0)

    def test_session_restores_the_title_when_clearing_fails(self):
        with patch("foo_ai.terminal._tty", return_value=True), patch(
            "foo_ai.terminal._virtual_terminal", return_value=nullcontext(True)
        ):
            display = WorkspaceDisplay(Path("project"))
            out = io.StringIO()
            with patch("sys.stdout", out), patch.object(
                WorkspaceDisplay, "_clear", side_effect=OSError("broken pipe")
            ):
                with self.assertRaises(OSError):
                    with display.session():
                        pass
        self.assertFalse(display.enabled)
        self.assertIn("\033[23;0t", out.getvalue())

    def test_current_branch_reads_git_when_the_display_is_off(self):
        with patch("foo_ai.terminal._tty", return_value=False), patch(
            "foo_ai.terminal._branch", return_value="main"
        ) as branch:
            display = WorkspaceDisplay(Path("project"))
            self.assertEqual(display.current_branch(), "main")
            branch.assert_called_once_with(Path("project"))

    def test_current_branch_uses_the_drawn_branch(self):
        display = WorkspaceDisplay(Path("project"))
        display.rows = 24
        display.branch = "feature"
        with patch("foo_ai.terminal._branch") as branch:
            self.assertEqual(display.current_branch(), "feature")
            branch.assert_not_called()

    def test_status_commands_with_the_simple_prompt(self):
        workspace = Path("projects/repo").resolve()
        agent = Mock()
        agent.provider.name = "home"
        agent.provider.model = "example-model"
        agent.toolbox.skills = {}
        channel = Mock()
        channel.read.side_effect = ["/pwd", "/status", EOFError]
        out = io.StringIO()
        with patch.dict(os.environ, FOO_AI_SIMPLE_PROMPT="1"), patch(
            "sys.stdin.isatty", return_value=True
        ), patch("sys.stdout", out), patch(
            "foo_ai.terminal._branch", return_value="feature"
        ):
            out.isatty = lambda: True
            self.assertEqual(_interactive(agent, Mock(), None, channel, workspace), 0)
        text = out.getvalue()
        self.assertEqual(text.count(str(workspace) + "\n"), 2)
        self.assertIn("home · example-model\n", text)
        self.assertIn("Branch feature\n", text)
        self.assertNotIn("\033[", text)

    def test_interrupt_during_the_working_display_returns_to_the_prompt(self):
        class FakeDisplay:
            def __init__(self, workspace):
                self.path = str(workspace)

            def session(self):
                return nullcontext()

            def prompt(self):
                return "\n> "

            def show(self, state):
                if state == "Working":
                    raise KeyboardInterrupt

            def current_branch(self):
                return ""

        workspace = Path("projects/repo")
        agent = Mock()
        agent.toolbox.skills = {}
        agent.sink = None
        channel = Mock()
        channel.read.side_effect = ["hello", EOFError]
        out = io.StringIO()
        with patch("foo_ai.cli.WorkspaceDisplay", FakeDisplay), patch("sys.stdout", out):
            self.assertEqual(_interactive(agent, Mock(), None, channel, workspace), 0)
        agent.ask.assert_not_called()
        self.assertIn("\nInterrupted.\n", out.getvalue())
        channel.publish.assert_any_call("user", "hello")

    def test_interrupt_during_the_working_display_on_a_slash(self):
        class FakeDisplay:
            def __init__(self, workspace):
                self.path = str(workspace)

            def session(self):
                return nullcontext()

            def prompt(self):
                return "\n> "

            def show(self, state):
                if state == "Working":
                    raise KeyboardInterrupt

            def current_branch(self):
                return ""

        workspace = Path("projects/repo")
        agent = Mock()
        agent.toolbox.skills = SimpleNamespace(
            get=lambda name: object() if name == "review" else None
        )
        agent.sink = None
        channel = Mock()
        channel.read.side_effect = ["/review", EOFError]
        out = io.StringIO()
        with patch("foo_ai.cli.WorkspaceDisplay", FakeDisplay), patch("sys.stdout", out):
            self.assertEqual(_interactive(agent, Mock(), None, channel, workspace), 0)
        agent.run_slash.assert_not_called()
        self.assertIn("\nInterrupted.\n", out.getvalue())
        channel.publish.assert_any_call("user", "/review")

    def test_simple_and_redirected(self):
        with patch("sys.stdin.isatty", return_value=True), patch("sys.stdout", io.StringIO()) as out:
            display = WorkspaceDisplay(Path("project"))
            with display.session():
                self.assertEqual(display.prompt(), "\n> ")
            out.isatty = lambda: True
            with patch.dict(os.environ, FOO_AI_SIMPLE_PROMPT="1"):
                display = WorkspaceDisplay(Path("project"))
                with display.session():
                    self.assertEqual(display.prompt(), "\n[project]\n> ")
            self.assertEqual(out.getvalue(), "")

    def test_git_bash_pty_counts_as_a_terminal(self):
        with patch("sys.stdin.isatty", return_value=False), patch(
            "sys.stdout.isatty", return_value=False
        ), patch("foo_ai.terminal._is_pty", return_value=True):
            display = WorkspaceDisplay(Path("project"))
        self.assertTrue(display.interactive)

    @patch("os.get_terminal_size", side_effect=OSError("not a console"))
    @patch("foo_ai.terminal._is_pty", return_value=True)
    @patch("foo_ai.terminal.subprocess.run", return_value=Mock(stdout="16 60\n", returncode=0))
    def test_git_bash_size_comes_from_stty(self, run, pty, size):
        display = WorkspaceDisplay(Path("projects/repo"))
        display.interactive = True
        display.enabled = True
        out = io.StringIO()
        out.fileno = lambda: 1
        with patch("sys.stdout", out):
            display.show("Working")
        self.assertEqual(run.call_args.args[0], ["stty", "size"])
        self.assertEqual(display.rows, 16)
        self.assertIn("\033[1;15r", out.getvalue())
        self.assertIn("\033[16;1H", out.getvalue())

    def test_pty_without_a_size_keeps_the_simple_prompt(self):
        display = WorkspaceDisplay(Path("project"))
        display.interactive = True
        display.enabled = True
        out = io.StringIO()
        out.fileno = lambda: 1
        with patch("sys.stdout", out), patch(
            "os.get_terminal_size", side_effect=OSError("not a console")
        ), patch("foo_ai.terminal._is_pty", return_value=True), patch(
            "foo_ai.terminal.subprocess.run", side_effect=OSError("no stty")
        ):
            self.assertEqual(display.prompt(), "\n[project]\n> ")
        self.assertEqual(out.getvalue(), "")

    @patch("os.get_terminal_size", return_value=(80, 24))
    def test_console_input_on_the_reserved_row_scrolls_the_region(self, size):
        display = WorkspaceDisplay(Path("projects/repo"))
        display.interactive = True
        display.enabled = True
        display.rows = 24
        out = io.StringIO()
        out.fileno = lambda: 1
        with patch("sys.stdout", out), patch(
            "foo_ai.terminal._console_row", return_value=24
        ):
            display.show("Working")
        self.assertIn("\033[23;1H\n\0337\033[1;23r", out.getvalue())

    @patch("os.get_terminal_size", return_value=(80, 24))
    def test_console_input_inside_the_region_leaves_the_cursor(self, size):
        display = WorkspaceDisplay(Path("projects/repo"))
        display.interactive = True
        display.enabled = True
        display.rows = 24
        out = io.StringIO()
        out.fileno = lambda: 1
        with patch("sys.stdout", out), patch(
            "foo_ai.terminal._console_row", return_value=23
        ):
            display.show("Working")
        self.assertNotIn("\033[23;1H\n", out.getvalue())
        self.assertIn("\0337\033[1;23r", out.getvalue())

    @patch("foo_ai.terminal._virtual_terminal", return_value=nullcontext(True))
    @patch("foo_ai.terminal._branch", return_value="feature")
    @patch("os.get_terminal_size", return_value=(80, 24))
    def test_session(self, size, branch, vt):
        workspace = Path("projects/repo").resolve()
        agent = Mock()
        agent.provider.model = "example-model"
        channel = Mock()
        channel.read.side_effect = ["/pwd", "/status", "hello", EOFError]
        agent.toolbox.skills = {}
        with patch("sys.stdin.isatty", return_value=True), patch("sys.stdout", io.StringIO()) as out:
            out.isatty = lambda: True
            out.fileno = lambda: 1
            self.assertEqual(_interactive(agent, Mock(), None, channel, workspace), 0)
        agent.ask.assert_called_once_with("hello")
        branch.assert_called_with(workspace)
        text = out.getvalue()
        self.assertIn("Foo AI - repo", text)
        self.assertIn("\033[1;23r", text)
        self.assertIn("\033[24;1H", text)
        self.assertIn("Ready", text)
        self.assertIn("Working", text)
        self.assertIn("Branch feature", text)
        self.assertIn("example-model", text)
        self.assertEqual(text.count(str(workspace) + "\n"), 2)
        self.assertIn("\033[r", text)
        self.assertTrue(text.endswith("\033[23;0t"))
