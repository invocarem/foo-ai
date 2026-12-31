"""Exercise the supervisor's process lifecycle without a provider."""

import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from services.supervisor import proc, verify


def alive(pid):
    """True while pid exists and is not a reaped-or-pending zombie."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return False
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


def gone(pid, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if not alive(pid):
            return True
        time.sleep(0.05)
    return not alive(pid)


def read_pid(path, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if path.is_file() and path.read_text().strip():
            return int(path.read_text().strip())
        time.sleep(0.05)
    raise AssertionError(f"no pid written to {path}")


# A child that leaves a spinning grandchild behind and then hangs itself.
SPAWN_AND_HANG = """
import os, subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "while True: pass"])
with open(sys.argv[1], "w") as fh:
    fh.write(f"{os.getpid()} {child.pid}")
time.sleep(300)
"""


@unittest.skipUnless(sys.platform == "linux", "Linux supervisor")
class ProcessTests(unittest.TestCase):
    def test_timeout_keeps_output(self):
        command = [sys.executable, "-c", "print('ready', flush=True); import time; time.sleep(30)"]
        with self.assertRaises(subprocess.TimeoutExpired) as caught:
            proc.run(command, stdout=subprocess.PIPE, timeout=1)
        self.assertEqual(caught.exception.stdout, b"ready\n")

    def test_timeout_kills_the_whole_process_group(self):
        with tempfile.TemporaryDirectory() as temp:
            pidfile = Path(temp) / "pids"
            with self.assertRaises(subprocess.TimeoutExpired):
                proc.run([sys.executable, "-c", SPAWN_AND_HANG, str(pidfile)], timeout=1.5)
            leader, grandchild = (int(pid) for pid in pidfile.read_text().split())
            self.addCleanup(proc.kill_group, leader)
            self.assertTrue(gone(grandchild), f"grandchild {grandchild} survived the timeout")

    def test_child_dies_when_runner_is_killed(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temp:
            pidfile = Path(temp) / "worker.pid"
            worker = (
                "import os, pathlib, time; "
                f"pathlib.Path({str(pidfile)!r}).write_text(str(os.getpid())); "
                "time.sleep(300)"
            )
            runner = (
                f"import sys; sys.path.insert(0, {str(root)!r}); "
                "from services.supervisor import proc; "
                f"proc.run([sys.executable, '-c', {worker!r}])"
            )
            with subprocess.Popen([sys.executable, "-c", runner], stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as harness:
                try:
                    worker_pid = read_pid(pidfile)
                    self.addCleanup(proc.kill_group, worker_pid)
                    self.assertTrue(alive(worker_pid))
                    harness.kill()  # SIGKILL: no atexit or cleanup handler runs
                finally:
                    if harness.poll() is None:
                        harness.kill()
                harness.wait(timeout=10)
            self.assertTrue(gone(worker_pid), f"worker {worker_pid} outlived its killed runner")

    def test_cleanup_after_exit_and_interrupt(self):
        # The helper holds a pipe open. EOF proves that it was stopped too.
        for interrupt in (False, True):
            with self.subTest(interrupt=interrupt):
                reader, writer = os.pipe()
                script = """
import subprocess, sys, time
subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(15)'],
                 pass_fds=(int(sys.argv[1]),))
print('ready', flush=True)
if sys.argv[2] == 'True':
    time.sleep(15)
"""
                command = [sys.executable, "-c", script, str(writer), str(interrupt)]
                with os.fdopen(reader, "rb") as pipe, os.fdopen(writer, "wb") as output:
                    try:
                        with proc.spawn(command, stdout=subprocess.PIPE, pass_fds=(writer,)) as child:
                            output.close()
                            self.assertEqual(child.stdout.readline(), b"ready\n")
                            if interrupt:
                                raise KeyboardInterrupt()
                            self.assertEqual(child.wait(timeout=3), 0)
                    except KeyboardInterrupt:
                        self.assertTrue(interrupt)
                    self.assertTrue(select.select([pipe], [], [], 3)[0])
                    self.assertEqual(pipe.read(), b"")

    def test_failed_check_is_reported_once(self):
        with tempfile.NamedTemporaryFile() as log, patch.object(proc, "run") as launch:
            launch.return_value = subprocess.CompletedProcess([], 1)
            with self.assertRaisesRegex(ValueError, "git exited 1"):
                verify.execute(".", ["git", "status"], log, timeout=5)
            launch.assert_called_once()
            self.assertEqual(launch.call_args.args[0], ["git", "status"])
            self.assertEqual(launch.call_args.kwargs["timeout"], 5)
