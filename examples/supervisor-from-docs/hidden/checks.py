"""Independent, synthetic bundles for the offline verifier exercise."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys


def git(path, *args):
    return subprocess.check_output(["git", "-c", "user.name=Control",
        "-c", "user.email=control@localhost", *args], cwd=path, text=True).strip()


def build(tmp, script="true", *, empty=False):
    source = tmp / "agent"
    source.mkdir()
    run = tmp / "saved run"
    run.mkdir()
    git(source, "init", "-q", "-b", "foo/delivery")
    git(source, "commit", "--allow-empty", "-qm", "base")
    base = git(source, "rev-parse", "HEAD")
    if not empty:
        (source / "feature").write_text("v2")
        git(source, "add", "feature")
    git(source, "commit", "--allow-empty", "-qm", "ready")
    commit = git(source, "rev-parse", "HEAD")
    git(source, "bundle", "create", str(run / "delivery.bundle"), "refs/heads/foo/delivery")
    checks = run / "acceptance"
    (checks / "data").mkdir(parents=True)
    (checks / "data/expected").write_text("v2")
    (checks / "check.sh").write_text(script + "\n")
    entries = []
    for item in sorted(checks.rglob("*")):
        digest = hashlib.sha256(item.read_bytes()).hexdigest() if item.is_file() else None
        entries.append([str(item.relative_to(checks)), item.stat().st_mode, digest])
    record = dict(base=base, commit=commit, branch="foo/delivery", seconds=1,
                  acceptance_sha256=hashlib.sha256(json.dumps(entries).encode()).hexdigest())
    (run / "run.json").write_text(json.dumps(record))
    return run, record


def verify(run, *, passed=False):
    result = subprocess.run([sys.executable, "-BS", "-m", "foo_ai.supervisor.verify", str(run)],
                            cwd=os.environ["PYTHONPATH"], capture_output=True, text=True, timeout=6)
    if passed:
        assert result.returncode == 0, result.stderr
        commit = json.loads((run / "run.json").read_text())["commit"]
        assert result.stdout == f"Acceptance passed: {commit}\n"
    else:
        assert result.returncode == 1 and not result.stdout, result
        assert result.stderr.startswith("Verification failed:") and "Traceback" not in result.stderr


def test_repeat(tmp_path):
    run, _ = build(tmp_path, 'test -z "$(git status --porcelain)"\n'
                   'cmp feature "$(dirname "$0")/data/expected"\ntouch output\necho noise')
    before = {p: p.read_bytes() for p in run.rglob("*") if p.is_file()}
    verify(run, passed=True)
    verify(run, passed=True)
    assert before == {p: p.read_bytes() for p in run.rglob("*") if p.is_file()}


def test_uncommitted(tmp_path):
    run, _ = build(tmp_path, "test -f missing")
    (run / "workspace").mkdir()
    (run / "workspace/missing").touch()
    verify(run)


def test_fingerprint(tmp_path):
    run, _ = build(tmp_path)
    (run / "acceptance/data/expected").write_text("changed")
    verify(run)


def test_branch(tmp_path):
    run, record = build(tmp_path)
    record["branch"] = "foo/elsewhere"
    (run / "run.json").write_text(json.dumps(record))
    verify(run)


def test_commit(tmp_path):
    run, record = build(tmp_path)
    record["commit"] = "f" * 40
    (run / "run.json").write_text(json.dumps(record))
    verify(run)


def test_empty(tmp_path):
    run, _ = build(tmp_path, empty=True)
    verify(run)


def test_timeout(tmp_path):
    run, _ = build(tmp_path, "sleep 3")
    verify(run)


def test_stop_on_error(tmp_path):
    run, _ = build(tmp_path, "false\ntrue")
    verify(run)
