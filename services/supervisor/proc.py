"""Linux process-group guards adapted from DragonScale bench/proc.py (7fa50de).

Copyright (c) 2026 The DragonScale Authors. See DragonScale-LICENSE.
Each Git or verification command runs in its own process group, the whole
group is stopped on exit, interruption or timeout, and the kernel takes a
child down when this process dies first.
"""

import atexit
from contextlib import contextmanager, suppress
import ctypes
import os
import signal
import subprocess
import sys
import threading

PR_SET_PDEATHSIG = 1
_POSIX = os.name == "posix"


def _load_libc():
    if not sys.platform.startswith("linux"):
        return None
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        return libc if hasattr(libc, "prctl") else None
    except OSError:  # pragma: no cover - best effort
        return None


# Loaded in the parent: a dlopen() in the child hook can deadlock.
_LIBC = _load_libc()

_LIVE: set[int] = set()
_LIVE_LOCK = threading.Lock()


def kill_group(pgid):
    """Signal a whole process group, or just the pid off POSIX. Never raises."""
    with suppress(ProcessLookupError, PermissionError, OSError):
        if _POSIX:
            os.killpg(pgid, signal.SIGKILL)
        else:
            os.kill(pgid, signal.SIGKILL)


@atexit.register
def _reap_live_groups():
    with _LIVE_LOCK:
        groups = list(_LIVE)
        _LIVE.clear()
    for pgid in groups:
        kill_group(pgid)


def _child_hook(parent_pid):
    """preexec (runs in the child): die with the parent, even on parent SIGKILL."""

    def hook():
        if _LIBC is not None:
            _LIBC.prctl(PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0)
        # The parent can die between fork() and prctl(); don't linger then.
        if os.getppid() != parent_pid:
            os._exit(1)

    return hook


def _guarded(kwargs):
    if _POSIX:
        kwargs["start_new_session"] = True
        # preexec_fn is only fork-safe while this process is single-threaded;
        # threaded callers still get the session and group kill.
        if _LIBC is not None and threading.active_count() == 1:
            kwargs["preexec_fn"] = _child_hook(os.getpid())
    return kwargs


@contextmanager
def spawn(command, **kwargs):
    """Own one process group. Leaving the block stops any helper it left behind."""
    with subprocess.Popen(command, **_guarded(kwargs)) as child:
        with _LIVE_LOCK:
            _LIVE.add(child.pid)
        try:
            yield child
        finally:
            with _LIVE_LOCK:
                _LIVE.discard(child.pid)
            kill_group(child.pid)


def run(command, *, timeout=None, **kwargs):
    """Run a noninteractive command and preserve captured output on timeout."""
    with spawn(command, stdin=subprocess.DEVNULL, **kwargs) as child:
        try:
            out, err = child.communicate(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            kill_group(child.pid)
            with suppress(subprocess.TimeoutExpired, OSError, ValueError):
                exc.stdout, exc.stderr = child.communicate(timeout=5)
            raise
        return subprocess.CompletedProcess(command, child.returncode, out, err)
