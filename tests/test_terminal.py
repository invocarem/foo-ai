import io
import os
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

from foo_ai.cli import _interactive
from foo_ai.terminal import WorkspaceDisplay, _line, _width


class TerminalTests(unittest.TestCase):
    def test_narrow_path(self):
        for columns in range(12, 80):
            line = _line("/very/long/path/" + "界" * 16 + "/repo", "main", "Working", columns)
            self.assertLess(_width(line), columns)
            self.assertIn("repo", line)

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
