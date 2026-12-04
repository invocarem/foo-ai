"""One process at a time, through a lock file the operating system releases.

Two programs use this: the console program holds ``cli.lock`` in the workspace,
and the desktop page holds ``gui.lock`` in the settings directory. The lock is
an operating-system lock on one byte of the file, so it ends when the process
ends, including a crash. A lock file left on disk is not a lock.
"""

from __future__ import annotations

import os
from pathlib import Path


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
