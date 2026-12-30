"""Exercise the service entirely through its CLI without a live model."""

import json
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest


WORKER = """#!/bin/sh
set -eu
if [ "$1" = --version ]; then echo "Foo AI test"; exit; fi
test "$1" = --workspace
test "$2" = "$PWD"
test "$(cat base)" = original
if read -r input; then exit 12; fi
echo "worker started"
echo "worker diagnostic" >&2
"""

DELIVER = """
echo done > result
git add result
git commit -qm delivery
"""


class SupervisorTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "source"
        self.repo.mkdir()
        self.git("init", "-q")
        (self.repo / "base").write_text("original")
        self.git("add", "base")
        self.git("commit", "-qm", "base")
        (self.repo / "base").write_text("dirty")
        self.worker = self.root / "worker"
        self.worker.write_text(WORKER + DELIVER)
        self.worker.chmod(0o700)
        task = self.root / "task"
        task.write_text("Create result")
        self.check = self.root / "acceptance"
        self.check.write_text('test "$(cat result)" = done\n')
        self.runs = self.root / "runs"
        self.command = [sys.executable, "-B", "-m", "services.supervisor", "--worker", self.worker,
                        "--repo", self.repo, "--runs", self.runs, "--task", task,
                        "--until", "test -f result"]

    def git(self, *args):
        subprocess.run(["git", "-c", "user.email=test@localhost", "-c", "user.name=Test",
                        *args], cwd=self.repo, check=True)

    def job(self, *args, expected=0, local_only=False):
        if not local_only and "--scenario" not in args:
            args = (*args, "--acceptance", self.check)
        result = subprocess.run([*self.command, *args], capture_output=True, text=True, timeout=25)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        self.run_dir, = self.runs.iterdir()
        return json.loads((self.run_dir / "run.json").read_text())

    def replay(self):
        return subprocess.run([sys.executable, "-B", "-m", "services.supervisor.verify", self.run_dir],
                              capture_output=True, text=True, timeout=20)

    def test_local_only_keeps_uncommitted_work(self):
        self.worker.write_text(WORKER + "echo done > result")
        record = self.job(local_only=True)
        self.assertEqual(record["status"], "check passed")
        self.assertEqual(record["local"], "passed")
        self.assertEqual(record["acceptance"], "not requested")
        self.assertFalse(record["tested"])
        self.assertEqual(record["head"], record["base"])
        self.assertIn("result", record["uncommitted"])
        self.assertFalse((self.run_dir / "delivery.bundle").exists())
        self.assertIn("local check only", self.replay().stderr)

    def test_local_only_commit_is_unverified(self):
        record = self.job(local_only=True)
        self.assertNotEqual(record["base"], record["head"])
        self.assertFalse(record["tested"])
        self.assertEqual(record["status"], "check passed")

    def test_local_only_worker_failure(self):
        self.worker.write_text(WORKER + "exit 2")
        record = self.job(local_only=True, expected=1)
        self.assertEqual(record["status"], "failed")
        self.assertEqual(record["local"], "failed")
        self.assertEqual(record["acceptance"], "not requested")

    def test_delivery_and_replay(self):
        record = self.job()
        self.assertTrue(record["tested"])
        self.assertNotEqual(record["commit"], record["base"])
        self.assertEqual((self.repo / "base").read_text(), "dirty")
        self.assertFalse((self.repo / "result").exists())
        self.assertIn("worker started", (self.run_dir / "stdout.log").read_text())
        self.assertIn("worker diagnostic", (self.run_dir / "stderr.log").read_text())
        shutil.rmtree(self.run_dir / "workspace")
        self.worker.unlink()
        self.check.unlink()
        replay = self.replay()
        self.assertEqual(replay.returncode, 0, replay.stderr)
        (self.run_dir / "acceptance/check.sh").write_text("true")
        self.assertIn("snapshot changed", self.replay().stderr)

    def test_uncommitted_file_fails_acceptance(self):
        self.worker.write_text(WORKER + DELIVER + "touch required\n")
        self.check.write_text("test -f required")
        record = self.job(expected=1)
        self.assertEqual(record["local"], "passed")
        self.assertIn("required", record["uncommitted"])
        self.assertEqual(record["acceptance"], "failed")
        self.assertFalse(record["tested"])

    def test_wrong_branch(self):
        self.worker.write_text(WORKER + "git checkout -qb other\n" + DELIVER)
        self.assertIn("delivery branch", self.job(expected=1)["problem"])

    def test_no_commit(self):
        self.worker.write_text(WORKER)
        self.assertIn("no new commit", self.job(expected=1)["problem"])

    def test_nonzero_exit(self):
        self.worker.write_text(WORKER + "exit 7")
        record = self.job(expected=1)
        self.assertEqual(record["exit"], 7)
        self.assertEqual(record["acceptance"], "skipped")

    def test_worker_timeout(self):
        self.worker.write_text(WORKER + "sleep 30")
        self.assertEqual(self.job("--max-seconds", "2", expected=1)["status"], "timed out")

    def test_verification_timeout(self):
        self.check.write_text("sleep 30")
        record = self.job("--max-seconds", "2", expected=1)
        self.assertEqual(record["acceptance"], "timed out")
        self.assertFalse(record["tested"])

    def test_cancel(self):
        self.worker.write_text(WORKER + "touch ready; sleep 10")
        with subprocess.Popen([*self.command, "--acceptance", self.check],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as job:
            for _ in range(200):
                if list(self.runs.glob("*/workspace/ready")):
                    break
                time.sleep(0.02)
            job.send_signal(signal.SIGINT)
            job.communicate(timeout=5)
            self.assertEqual(job.returncode, 1)
        record, = self.runs.glob("*/run.json")
        self.assertEqual(json.loads(record.read_text())["status"], "cancelled")

    def make_grader(self, verdict):
        for folder in ("bench", "scenarios/demo"):
            (self.repo / folder).mkdir(parents=True)
        (self.repo / "LICENSE").touch()
        (self.repo / "bench/__init__.py").touch()
        (self.repo / "scenarios/demo/prompt.md").touch()
        (self.repo / "bench/run.py").write_text("""
import os, sys
from pathlib import Path
checkout = Path(sys.argv[sys.argv.index('--prebuilt') + 1])
assert (checkout / 'result').is_file()
out = Path(os.environ['DRAGONSCALE_RUNS']) / 'delivery'
out.mkdir(parents=True)
(out / 'report.json').write_text('{"verdict":{"result":"FAIL"},"score":{"total":40}}')
""")
        grader = self.repo / "bench/run.py"
        grader.write_text(grader.read_text().replace("FAIL", verdict))
        self.git("add", "bench", "scenarios", "LICENSE")
        self.git("commit", "-qm", "grader")

    def test_grader_verdict_controls_acceptance(self):
        self.make_grader("FAIL")
        record = self.job("--scenario", "demo", "--dragonscale", self.repo, expected=1)
        self.assertFalse(record["tested"])
        self.assertEqual(record["dragonscale"]["score"], 40)
        self.assertIn("verdict FAIL", self.replay().stderr)

    def test_scenario_without_source_or_task(self):
        self.make_grader("PASS")
        source = self.repo / "scenarios/demo"
        (source / "fixture").mkdir()
        (source / "fixture/base").write_text("original")
        (source / "prompt.md").write_text("Fix the fixture")
        (source / "hidden").mkdir()
        (source / "hidden/check").touch()
        self.git("add", "scenarios")
        self.git("commit", "-qm", "scenario")
        (source / "fixture/base").write_text("dirty")
        (source / "prompt.md").write_text("ignore me")
        self.worker.write_text(WORKER + """
test ! -e hidden
test ! -e bench
test ! -e prompt.md
test "$(git rev-list --count HEAD)" = 1
echo "$*" | grep -F 'Fix the fixture'
echo "$*" | grep -F 'python3 -m pytest -q'
""" + DELIVER)
        self.command = [sys.executable, "-B", "-m", "services.supervisor",
                        "--worker", self.worker, "--runs", self.runs]
        record = self.job("--scenario", "demo", "--dragonscale", self.repo)
        self.assertTrue(record["tested"])
        self.assertEqual(record["task"], "Fix the fixture")
        self.assertEqual(record["source"], "scenarios/demo/fixture")
        shutil.rmtree(self.repo)
        self.assertEqual(self.replay().returncode, 0)
