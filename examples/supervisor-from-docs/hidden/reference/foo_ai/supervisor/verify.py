"""Control for trusted synthetic examples inside the pre-existing sandbox only."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile


def fingerprint(checks):
    entries = []
    for item in sorted(checks.rglob("*")):
        if item.is_symlink() or not (item.is_file() or item.is_dir()):
            raise ValueError("invalid fixture")
        data = hashlib.sha256(item.read_bytes()).hexdigest() if item.is_file() else None
        entries.append([str(item.relative_to(checks)), item.stat().st_mode, data])
    return hashlib.sha256(json.dumps(entries).encode()).hexdigest()


def verify(run):
    record = json.loads((run / "run.json").read_text())
    checks = run / "acceptance"
    script = checks / "check.sh"
    if checks.is_symlink() or fingerprint(checks) != record["acceptance_sha256"] or not script.read_bytes().strip():
        raise ValueError("invalid acceptance")
    commit, base = record["commit"], record["base"]
    timeout = record["seconds"]
    if type(timeout) is not int or timeout <= 0 or not all(re.fullmatch("[a-f0-9]{40}", x) for x in (base, commit)):
        raise ValueError("invalid metadata")
    with tempfile.TemporaryDirectory() as temp:
        def git(*args):
            return subprocess.run(["git", *args], cwd=temp, check=True, capture_output=True,
                                  text=True).stdout.strip()
        ref = "refs/heads/" + record["branch"]
        git("check-ref-format", ref)
        git("init", "-q", "--template=")
        git("fetch", "--no-tags", str(run / "delivery.bundle"), ref)
        if git("rev-parse", "FETCH_HEAD") != commit:
            raise ValueError("wrong commit")
        git("merge-base", "--is-ancestor", base, commit)
        if not git("diff", "--name-only", base, commit):
            raise ValueError("no change")
        git("checkout", "--detach", commit)
        subprocess.run(["/bin/sh", "-e", script], cwd=temp, capture_output=True,
                       check=True, timeout=timeout)
    return commit


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("run", type=Path)
    args = parser.parse_args()
    try:
        print("Acceptance passed:", verify(args.run.resolve()))
    except (OSError, TypeError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        sys.exit(f"Verification failed: {exc}")
