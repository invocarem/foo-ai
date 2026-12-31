"""Exercise the service entirely through its CLI without a live model."""

from contextlib import redirect_stderr, redirect_stdout
import argparse
import io
import json
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from foo_ai.client import ChatError, Client, Completion
from services.reviewer import __main__ as reviewer
from services.supervisor import __main__ as supervisor
from services.supervisor.workspace import git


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

    def test_private_git_preserves_source_and_excludes_session(self):
        (self.repo / "private").write_text("local only")
        (self.repo / "staged").write_text("pending")
        self.git("add", "staged")
        base = git(self.repo, "rev-parse", "HEAD")
        refs = git(self.repo, "show-ref", "--head")
        status = git(self.repo, "status", "--porcelain")
        self.worker.write_text(WORKER + """
test ! -e private
test ! -e staged
test -z "$(git remote)"
test -d .git
test ! -e .git/objects/info/alternates
mkdir .foo-ai
echo session > .foo-ai/transcript
git add -A
test -z "$(git status --porcelain)"
""" + DELIVER)
        record = self.job()
        workspace = self.run_dir / "workspace"
        self.assertEqual(record["base"], base)
        self.assertEqual(git(workspace, "rev-parse", "HEAD^"), base)
        self.assertEqual(git(workspace, "branch", "--show-current"), record["branch"])
        self.assertEqual(git(self.repo, "show-ref", "--head"), refs)
        self.assertEqual(git(self.repo, "status", "--porcelain"), status)
        self.assertEqual((self.repo / "base").read_text(), "dirty")
        self.assertEqual((self.repo / "private").read_text(), "local only")
        self.assertEqual((self.repo / "staged").read_text(), "pending")

    def test_reject_runs_inside_source(self):
        runs = self.repo / "runs"
        result = subprocess.run([*self.command, "--runs", runs], capture_output=True, text=True)
        self.assertIn("outside the source checkout", result.stderr)
        self.assertFalse(runs.exists())

    def test_scenario_run_directories_count_up(self):
        self.runs.mkdir(parents=True)
        (self.runs / "run-demo-001").mkdir()
        (self.runs / "run-demo-004").mkdir()
        (self.runs / "run-other-002").mkdir()
        (self.runs / "run-demo").mkdir()
        self.assertEqual(supervisor.new_run(self.runs, "demo").name, "run-demo-005")
        self.assertEqual(supervisor.new_run(self.runs, "other").name, "run-other-003")
        self.assertEqual(supervisor.new_run(self.runs, "fresh").name, "run-fresh-001")
        self.assertRegex(supervisor.new_run(self.runs, None).name, r"^run-[a-z0-9_]{8}$")
        with self.assertRaisesRegex(ValueError, "expected a scenario name"):
            supervisor.new_run(self.runs, "../escape")

    def test_delivery_and_replay(self):
        record = self.job()
        self.assertTrue(record["tested"])
        self.assertEqual(record["acceptance"], "passed")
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

    def test_version_probe_counts_against_worker_deadline(self):
        args = argparse.Namespace(worker=str(self.worker), scenario=None)
        (self.root / "workspace").mkdir()
        with patch.object(supervisor.time, "monotonic", side_effect=[10, 14.5]), \
                patch.object(supervisor.proc, "run", return_value=subprocess.CompletedProcess([], 0, "v1")) as probe, \
                patch.object(supervisor.proc, "spawn") as spawn:
            with self.assertRaisesRegex(TimeoutError, "no worker time"):
                supervisor.dispatch(args, self.root, {}, deadline=15)
        self.assertEqual(probe.call_args.kwargs["timeout"], 5)
        spawn.assert_not_called()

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
        self.assertEqual(self.run_dir.name, "run-demo-001")
        self.assertEqual(record["branch"], "foo/run-demo-001")
        shutil.rmtree(self.repo)
        self.assertEqual(self.replay().returncode, 0)

    def test_scenario_runs_share_one_counter(self):
        self.make_grader("PASS")
        source = self.repo / "scenarios/demo"
        (source / "fixture").mkdir()
        (source / "fixture/base").write_text("original")
        (source / "prompt.md").write_text("Fix the fixture")
        self.git("add", "scenarios")
        self.git("commit", "-qm", "scenario")
        self.worker.write_text(WORKER + DELIVER)
        command = [sys.executable, "-B", "-m", "services.supervisor", "--worker", self.worker,
                   "--runs", self.runs, "--scenario", "demo", "--dragonscale", self.repo]
        for _ in range(2):
            result = subprocess.run(command, capture_output=True, text=True, timeout=25)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(sorted(path.name for path in self.runs.iterdir()),
                         ["run-demo-001", "run-demo-002"])
        for name in ("run-demo-001", "run-demo-002"):
            record = json.loads((self.runs / name / "run.json").read_text())
            self.assertEqual(record["branch"], "foo/" + name)

    def rebuild(self, extra="", expected=0):
        self.worker.write_text(WORKER + """
mkdir docs
echo delivered > docs/README.md
git add docs
""" + DELIVER + "echo dirty > docs/README.md\n")
        delivery = self.job()
        source = self.run_dir
        self.make_grader("PASS")
        scenario = self.repo / "scenarios/foo-from-docs"
        (scenario / "fixture/docs").mkdir(parents=True)
        (scenario / "fixture/docs/README.md").write_text("old fixture")
        (scenario / "fixture/base").write_text("original")
        (scenario / "prompt.md").write_text("Rebuild Foo")
        self.git("add", "scenarios")
        self.git("commit", "-qm", "fixture")
        self.worker.write_text(WORKER + """
test "$(cat docs/README.md)" = delivered
test ! -e result
""" + extra + DELIVER)
        self.runs = self.root / "rebuilds"
        self.command = [sys.executable, "-B", "-m", "services.supervisor",
                        "--worker", self.worker, "--runs", self.runs]
        record = self.job("--scenario", "foo-from-docs", "--rebuild-from", source,
                          "--dragonscale", self.repo, expected=expected)
        self.assertEqual(record["rebuild"]["commit"], delivery["commit"])
        return record

    def test_rebuild_from_committed_docs_and_replay(self):
        record = self.rebuild()
        self.assertTrue(record["tested"])
        self.assertEqual(record["rebuild"]["docs_tree"], git(self.run_dir / "workspace", "rev-parse", "HEAD:docs"))
        shutil.rmtree(self.root / "runs")
        shutil.rmtree(self.repo)
        self.assertEqual(self.replay().returncode, 0)

    def test_rebuild_cannot_change_specification(self):
        record = self.rebuild("echo edited > docs/README.md; git add docs\n", expected=1)
        self.assertFalse(record["tested"])
        self.assertIn("changed the delivered documentation", record["problem"])

    def run_review(self, responses, expected=0):
        launch = self.root / "launch.toml"
        launch.write_text("max_steps = 3\n")
        output = io.StringIO()
        with patch.object(Client, "complete", side_effect=responses) as complete, \
                redirect_stderr(output), redirect_stdout(output):
            code = reviewer.main([str(self.run_dir), "--launch", str(launch), "--provider", "home"])
        self.assertEqual(code, expected, output.getvalue())
        return complete

    def test_reviewer_uses_committed_diff_and_builtin_skill(self):
        self.worker.write_text(WORKER + """
mkdir -p .foo-ai/skills/review
printf '%s\n' --- 'name: review' 'description: override' 'run: inline' --- override > .foo-ai/skills/review/SKILL.md
echo invalid > .foo-ai.toml
git add -f .foo-ai/skills/review/SKILL.md .foo-ai.toml
""" + DELIVER + "echo leftover > result\n")
        record = self.job()
        shutil.rmtree(self.run_dir / "workspace")
        original = (self.run_dir / "run.json").read_bytes()
        calls = self.run_review([Completion(tool_calls=[
            dict(id="1", type="function", function=dict(name="read_file", arguments='{"path":"result"}')),
            dict(id="2", type="function", function=dict(name="shell", arguments='{"command":"git status"}')),
        ]), Completion(content="Verdict: request changes")])
        messages, tools, _ = calls.call_args_list[0].args
        self.assertEqual({t["function"]["name"] for t in tools}, {"read_file", "list_dir", "grep"})
        self.assertIn("read-only code reviewer", messages[0]["content"])
        for text in ("Create result", "+done", record["base"], record["commit"]):
            self.assertIn(text, messages[1]["content"])
        results = calls.call_args.args[0]
        self.assertIn("done", results[-2]["content"])
        self.assertIn("unknown tool", results[-1]["content"])
        report = json.loads((self.run_dir / "review.json").read_text())
        self.assertEqual(report["commit"], record["commit"])
        self.assertEqual(report["review"], "Verdict: request changes")
        self.assertTrue(report["tested"])
        self.assertIn("result", report["uncommitted"])
        self.assertEqual(original, (self.run_dir / "run.json").read_bytes())

    def test_reviewer_rejects_local_only(self):
        self.job(local_only=True)
        self.run_review([], expected=1).assert_not_called()
        self.assertFalse((self.run_dir / "review.json").exists())

    def test_reviewer_rejects_mismatched_commit(self):
        record = self.job()
        record["commit"] = "1" * len(record["commit"])
        (self.run_dir / "run.json").write_text(json.dumps(record))
        self.run_review([], expected=1).assert_not_called()

    def test_reviewer_preserves_failed_acceptance_and_prior_review(self):
        self.check.write_text("exit 1")
        self.job(expected=1)
        self.run_review([Completion(content="Review findings")])
        path = self.run_dir / "review.json"
        original = path.read_bytes()
        report = json.loads(original)
        self.assertFalse(report["tested"])
        self.assertEqual(report["acceptance"], "failed")
        self.run_review([ChatError("offline")], expected=1)
        self.run_review([Completion()], expected=1)
        self.assertEqual(original, path.read_bytes())
