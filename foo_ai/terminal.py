"""Workspace context for interactive terminals only."""

import ctypes
import os
import subprocess
import sys
import unicodedata
from contextlib import contextmanager
from pathlib import Path

_ELLIPSIS = "…"


def _safe(text: str) -> str:
    return "".join(c if c.isprintable() else "?" for c in text)


def _flag(name: str) -> bool:
    """Whether an environment variable is set to a true value."""
    return os.environ.get(name, "").strip().lower() not in {"", "0", "false"}


def _branch(workspace: Path | None) -> str:
    if workspace is None:
        return ""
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
    # Leave the last column empty to avoid wrapping. Keep the state, then the
    # end of the directory.
    room = columns - 1
    if branch and _width(f" {path} | {branch} | {state}") <= room:
        return f" {path} | {branch} | {state}"
    suffix = f" | {state}"
    budget = room - 1 - _width(suffix)
    if budget < _width(_ELLIPSIS):
        return f" {state}" if _width(f" {state}") <= room else ""
    if _width(path) > budget:
        tail = ""
        remaining = budget - _width(_ELLIPSIS)
        for c in reversed(path):
            remaining -= _width(c)
            if remaining < 0:
                break
            tail = c + tail
        path = _ELLIPSIS + tail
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


def _parse_pipe_name(raw: bytes) -> str:
    """The name in a ``FILE_NAME_INFO`` buffer: a DWORD byte count, then UTF-16."""
    length = int.from_bytes(raw[:4], "little")
    return raw[4 : 4 + length].decode("utf-16-le", "replace")


def _pipe_name(handle: int) -> str:
    """The name behind a Windows pipe handle, or ``""`` when it has none."""
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetFileInformationByHandleEx.argtypes = [
        wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD,
    ]
    kernel.GetFileInformationByHandleEx.restype = wintypes.BOOL
    buffer = ctypes.create_string_buffer(2048)
    # FileNameInfo is 2.
    if not kernel.GetFileInformationByHandleEx(
        ctypes.c_void_p(handle), 2, buffer, len(buffer)
    ):
        return ""
    return _parse_pipe_name(buffer.raw)


def _is_pty_name(name: str) -> bool:
    """Whether a pipe name is the MSYS pty pair Git Bash hands out."""
    return "-pty" in name and "-master" in name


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
    return _is_pty_name(_pipe_name(handle))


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


def _vt_mode(kernel, handle) -> int | None:
    """Turn on VT processing on a console handle; return the previous mode.

    ``None`` means the handle is not a console or refuses VT processing.
    """
    mode = ctypes.c_ulong()
    if not kernel.GetConsoleMode(handle, ctypes.byref(mode)):
        return None
    if not kernel.SetConsoleMode(handle, mode.value | 0x0004):  # VT processing
        return None
    return mode.value


@contextmanager
def _virtual_terminal():
    if os.environ.get("TERM") == "dumb" or _flag("FOO_AI_SIMPLE_PROMPT"):
        yield False
        return
    if os.name != "nt":
        yield bool(os.environ.get("TERM"))
        return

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
    previous = None if handle is None else _vt_mode(kernel, handle)
    if previous is not None:
        try:
            yield True
        finally:
            kernel.SetConsoleMode(handle, previous)
        return
    # Not a Windows console: Git Bash gives a native program an MSYS pty
    # pipe, which mintty renders like any ANSI terminal.
    yield _is_pty(sys.stdout)


class WorkspaceDisplay:
    def __init__(self, workspace: Path | None):
        self.workspace = workspace
        self.path = "" if workspace is None else _safe(str(workspace))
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
                try:
                    self._clear()
                finally:
                    try:
                        print("\033[23;0t", end="", flush=True)
                    finally:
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
