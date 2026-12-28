"""Public sample of the supervisor's delivery format."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


def git(root, *args):
    return subprocess.check_output([
        "git", "-c", "user.name=Example", "-c", "user.email=test@localhost", *args
    ], cwd=root, text=True).strip()


def example(run, commit_file=True):
    run.mkdir()
    project = run / "workspace"
    project.mkdir()
    git(project, "init", "-q", "-b", "foo/example")
    git(project, "commit", "-qm", "base", "--allow-empty")
    base = git(project, "rev-parse", "HEAD")
    (project / "required").write_text("ready")
    if commit_file:
        git(project, "add", "required")
    (project / "README").write_text("change")
    git(project, "add", "README")
    git(project, "commit", "-qm", "delivery")
    commit = git(project, "rev-parse", "HEAD")
    git(project, "bundle", "create", str(run / "delivery.bundle"), "refs/heads/foo/example")
    checks = run / "acceptance"
    checks.mkdir()
    script = checks / "check.sh"
    script.write_text('test "$(cat required)" = ready\n')
    entries = [["check.sh", script.stat().st_mode, hashlib.sha256(script.read_bytes()).hexdigest()]]
    record = dict(branch="foo/example", commit=commit, base=base, seconds=5,
                  acceptance_sha256=hashlib.sha256(json.dumps(entries).encode()).hexdigest())
    (run / "run.json").write_text(json.dumps(record))
    return commit


class Contract(unittest.TestCase):
    def verify(self, run):
        return subprocess.run([sys.executable, "-BS", "-m", "foo_ai.supervisor.verify", run],
                              text=True, capture_output=True, timeout=10)

    def test_pass(self):
        with tempfile.TemporaryDirectory() as temp:
            run = Path(temp) / "one run"
            commit = example(run)
            result = self.verify(run)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, f"Acceptance passed: {commit}\n")

    def test_uncommitted(self):
        with tempfile.TemporaryDirectory() as temp:
            run = Path(temp) / "one run"
            example(run, False)
            result = self.verify(run)
            self.assertEqual(result.returncode, 1)
            self.assertTrue(result.stderr.startswith("Verification failed:"))
