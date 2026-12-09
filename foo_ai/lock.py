"""One session at a time, through a lock file the operating system releases.

Both programs use this. The console program and the desktop page hold
``launch.lock`` in the workspace, so one folder holds one session whichever
program opened it. The page also holds ``gui.lock`` in the settings directory,
so one settings directory serves one page. The lock is an operating-system lock
on one byte of the file, so it ends when the process ends, including a crash. A
lock file left on disk is not a lock.
"""

from __future__ import annotations

import os
from pathlib import Path

LAUNCH_LOCK = "launch.lock"


class WorkspaceBusy(Exception):
    """The workspace's launch lock is held, or its file cannot be opened."""


class FileLock:
    """An exclusive lock on one file, held for as long as this object is open."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._handle = None

    def acquire(self) -> bool:
        """Take the lock without waiting. ``False`` means another process holds it.

        The file is created, and its directory with it, when either is missing.
        An ``OSError`` means the file could not be opened, not that it is held.
        """
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = _open_lock(self.path)
        try:
            _try_lock(handle)
        except OSError:
            handle.close()
            return False
        self._handle = handle
        return True

    def release(self) -> None:
        """Let the lock go. The file stays, unlocked, for the next launch."""
        handle = self._handle
        self._handle = None
        if handle is not None:
            handle.close()


def lock_workspace(workspace: Path) -> FileLock:
    """Take ``<workspace>/.foo-ai/launch.lock``, or raise ``WorkspaceBusy``.

    The message is the line both programs print, so a folder that already holds
    a session says the same thing whichever program asked: the console program
    writes it on standard error and exits 1, and the page writes it there too,
    or answers a refused workspace switch with it.
    """
    lock = FileLock(Path(workspace) / ".foo-ai" / LAUNCH_LOCK)
    try:
        held = lock.acquire()
    except OSError as exc:
        raise WorkspaceBusy(f"cannot lock the workspace: {exc}") from None
    if not held:
        raise WorkspaceBusy(f"Foo AI is already running in {workspace}")
    return lock


def _open_lock(path: Path):
    try:
        return path.open("r+b")
    except FileNotFoundError:
        return path.open("w+b")


def _try_lock(handle) -> None:
    """Take a non-blocking exclusive lock, or raise ``OSError`` when it is held."""
    if os.name == "nt":
        import msvcrt

        # Windows will not lock a region past the end of an empty file, so the
        # lock file always has one byte before the region is claimed.
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        return
    import fcntl

    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
