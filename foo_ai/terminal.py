"""Workspace context for interactive terminals only."""

import os
import subprocess
import sys
import unicodedata
from contextlib import contextmanager
from pathlib import Path


def _safe(text: str) -> str:
    return "".join(c if c.isprintable() else "?" for c in text)


def _branch(workspace: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "symbolic-ref", "--short", "-q", "HEAD"],
            cwd=workspace, stdin=subprocess.DEVNULL, capture_output=True,
            timeout=1, encoding="utf-8", errors="replace",
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return _safe(result.stdout.strip()) if result.returncode == 0 else ""


def _width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def _line(path: str, branch: str, state: str, columns: int) -> str:
    # Leave the last column empty to avoid wrapping. Prefer the directory.
    room = columns - 1
    if branch and _width(f" {path} | {branch} | {state}") <= room:
        return f" {path} | {branch} | {state}"
    suffix = f" | {state}" if room >= 24 else ""
    budget = room - 1 - len(suffix)
    if _width(path) > budget:
        tail = ""
        remaining = budget - 3
        for c in reversed(path):
            remaining -= _width(c)
            if remaining < 0:
                break
            tail = c + tail
        path = "..." + tail
    return f" {path}{suffix}"


def _tty() -> bool:
    """Whether stdin and stdout are a terminal the prompt can drive.

    Git Bash hands a native ``python.exe`` MSYS pty pipes rather than a
    Windows console, so ``isatty`` is False there even though mintty is the
    terminal behind them.
    """
    if sys.stdin.isatty() and sys.stdout.isatty():
        return True
    return _is_pty(sys.stdin) and _is_pty(sys.stdout)


def _pipe_name(handle: int) -> str:
    """The name behind a Windows pipe handle, or ``""`` when it has none."""
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetFileInformationByHandleEx.argtypes = [
        wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD,
    ]
    kernel.GetFileInformationByHandleEx.restype = wintypes.BOOL
    buffer = ctypes.create_string_buffer(2048)
    # FileNameInfo is 2; the buffer starts with a DWORD byte count.
    if not kernel.GetFileInformationByHandleEx(
        ctypes.c_void_p(handle), 2, buffer, len(buffer)
    ):
        return ""
    length = ctypes.c_uint32.from_buffer(buffer).value
    return buffer.raw[4 : 4 + length].decode("utf-16-le", "replace")


def _is_pty(stream) -> bool:
    """True when a Windows stream is the MSYS pty pipe Git Bash hands out.

    A native program under mintty has no console: ``isatty`` is False and the
    console API refuses the handle. Its stdio are named pipes like
    ``\\msys-<id>-pty3-to-master-nat``, and mintty renders the escape
    sequences written to them. A plain pipe, as in ``foo-ai | cat``, carries
    no ``-pty`` part and stays excluded.
    """
    if os.name != "nt":
        return False
    import msvcrt

    try:
        handle = msvcrt.get_osfhandle(stream.fileno())
    except (OSError, ValueError):
        return False
    name = _pipe_name(handle)
    return "-pty" in name and "-master" in name


def _terminal_size():
    """The terminal size, as ``os.terminal_size``.

    A Windows console answers ``os.get_terminal_size``; the MSYS pty pipe
    does not, so ask ``stty`` over that same stdin instead.
    """
    try:
        return os.get_terminal_size(sys.stdout.fileno())
    except (OSError, ValueError):
        if not _is_pty(sys.stdout):
            raise
    try:
        result = subprocess.run(
            ["stty", "size"], stdin=sys.stdin, capture_output=True,
            timeout=2, encoding="utf-8", errors="replace",
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        raise OSError("cannot read the terminal size") from None
    parts = result.stdout.split()
    if (
        result.returncode != 0
        or len(parts) != 2
        or not all(part.isdigit() for part in parts)
    ):
        raise OSError("cannot read the terminal size")
    rows, columns = int(parts[0]), int(parts[1])
    return os.terminal_size((columns, rows))


def _console_row():
    """The Windows console cursor row inside the viewport, 1-based, or None."""
    if os.name != "nt":
        return None
    import ctypes
    import msvcrt

    class _Coord(ctypes.Structure):
        _fields_ = [("X", ctypes.c_short), ("Y", ctypes.c_short)]

    class _Window(ctypes.Structure):
        _fields_ = [
            ("Left", ctypes.c_short), ("Top", ctypes.c_short),
            ("Right", ctypes.c_short), ("Bottom", ctypes.c_short),
        ]

    class _Info(ctypes.Structure):
        _fields_ = [
            ("dwSize", _Coord), ("dwCursorPosition", _Coord),
            ("wAttributes", ctypes.c_ushort), ("srWindow", _Window),
            ("dwMaximumWindowSize", _Coord),
        ]

    try:
        handle = msvcrt.get_osfhandle(sys.stdout.fileno())
    except (OSError, ValueError):
        return None
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetConsoleScreenBufferInfo.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(_Info),
    ]
    kernel.GetConsoleScreenBufferInfo.restype = ctypes.c_int
    info = _Info()
    if not kernel.GetConsoleScreenBufferInfo(ctypes.c_void_p(handle), ctypes.byref(info)):
        return None
    return info.dwCursorPosition.Y - info.srWindow.Top + 1


@contextmanager
def _virtual_terminal():
    if os.environ.get("TERM") == "dumb" or os.environ.get("FOO_AI_SIMPLE_PROMPT"):
        yield False
        return
    if os.name != "nt":
        yield bool(os.environ.get("TERM"))
        return

    import ctypes
    import msvcrt

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetConsoleMode.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    kernel.GetConsoleMode.restype = ctypes.c_int
    kernel.SetConsoleMode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    kernel.SetConsoleMode.restype = ctypes.c_int
    try:
        handle = ctypes.c_void_p(msvcrt.get_osfhandle(sys.stdout.fileno()))
    except (OSError, ValueError):
        handle = None
    mode = ctypes.c_ulong()
    if handle is not None and kernel.GetConsoleMode(handle, ctypes.byref(mode)):
        if not kernel.SetConsoleMode(handle, mode.value | 0x0004):  # VT processing
            yield False
            return
        try:
            yield True
        finally:
            kernel.SetConsoleMode(handle, mode.value)
        return
    # Not a Windows console: Git Bash gives a native program an MSYS pty
    # pipe, which mintty renders like any ANSI terminal.
    yield _is_pty(sys.stdout)


class WorkspaceDisplay:
    def __init__(self, workspace: Path | None):
        self.workspace = workspace
        self.path = _safe(str(workspace))
        self.interactive = workspace is not None and _tty()
        self.enabled = False
        self.rows = 0
        self.branch = ""

    @contextmanager
    def session(self):
        if not self.interactive:
            yield
            return
        with _virtual_terminal() as self.enabled:
            if not self.enabled:
                yield
                return
            name = _safe(self.workspace.name or self.path)
            try:
                # Push the title on terminals that support the xterm title stack.
                print(f"\033[22;0t\033]0;Foo AI - {name}\007", end="", flush=True)
                yield
            finally:
                self._clear()
                print("\033[23;0t", end="", flush=True)
                self.enabled = False

    def _clear(self):
        if self.rows:
            print(f"\0337\033[r\033[{self.rows};1H\033[2K\0338", end="", flush=True)
            self.rows = 0

    def _reseat(self, rows: int):
        """Put the cursor back on the bottom margin after console input.

        A Windows console echoes typed characters through its own buffer
        rather than the escape parser, so the newline that ends a line typed
        on the bottom margin leaves the cursor on the reserved row. One line
        feed from the bottom margin scrolls the region and returns it there.
        """
        row = _console_row()
        if row is None or row < rows:
            return
        print(f"\033[{rows - 1};1H\n", end="", flush=True)

    def show(self, state: str):
        if not self.enabled:
            return
        try:
            columns, rows = _terminal_size()
        except (OSError, ValueError):
            self._clear()
            return
        if rows != self.rows or columns < 12:
            self._clear()
        if rows < 4 or columns < 12:
            return
        if self.rows:
            self._reseat(rows)
        if state == "Ready":
            self.branch = _branch(self.workspace)
        line = _line(self.path, self.branch, state, columns)
        # Make space before reserving the bottom row. Restore the cursor so
        # streaming output and native line editing can continue normally.
        space = "" if self.rows else "\n\033[A"
        self.rows = rows
        print(
            f"{space}\0337\033[1;{rows-1}r\033[{rows};1H\033[2K\033[7m{line}\033[0m\0338",
            end="", flush=True,
        )

    def prompt(self) -> str:
        self.show("Ready")
        if self.interactive and not self.rows:
            return f"\n[{self.path}]\n> "
        return "\n> "

    def current_branch(self) -> str:
        return self.branch if self.rows else _branch(self.workspace)
