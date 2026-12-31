"""Independent checks for one commit. No model or agent workspace is needed for replay."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from . import dragonscale
from .workspace import environment, execute


WARNING = "Trusted tasks only. Commands run with your account permissions and network access."


def digest(directory):
    entries = []
    for path in sorted(directory.rglob("*")):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError("acceptance checks must contain only regular files and directories")
        checksum = None
        if path.is_file():
            with path.open("rb") as data:
                checksum = hashlib.file_digest(data, "sha256").hexdigest()
        entries.append((str(path.relative_to(directory)), path.stat().st_mode, checksum))
    return hashlib.sha256(json.dumps(entries).encode()).hexdigest()


def snapshot(source, run):
    source = source.expanduser().resolve(strict=True)
    target = run / "acceptance"
    if source.is_dir():
        if run.is_relative_to(source):
            raise ValueError("acceptance directory must not contain the runs directory")
        shutil.copytree(source, target, symlinks=True)
    elif source.is_file():
        target.mkdir()
        shutil.copyfile(source, target / "check.sh")
    else:
        raise ValueError("expected an acceptance script or directory")
    if (target / "check.sh").is_symlink():
        raise ValueError("check.sh must be a regular file")
    script = target / "check.sh"
    if not script.is_file() or not script.read_bytes().strip():
        raise ValueError("acceptance requires a nonblank check.sh")


def export(run, record, log):
    def git(*args, output=subprocess.PIPE):
        return execute(run / "workspace", ["git", *args], log, output)

    ref = "refs/heads/" + record["branch"]
    if git("symbolic-ref", "HEAD") != ref:
        raise ValueError("agent left the delivery branch")
    commit = git("rev-parse", "--verify", "HEAD^{commit}")
    record["commit"] = commit
    if commit == record["base"]:
        raise ValueError("no new commit on the delivery branch")
    record["uncommitted"] = git("status", "--porcelain", "--", ".", ":(exclude).foo-ai")
    with (run / "delivery.bundle").open("xb") as bundle:
        git("bundle", "create", "-", ref, output=bundle)


# Import only Git objects and the named ref. Never inherit local config,
# hooks, index, untracked files, replacement refs, or the agent's environment.
CHECKOUT = """
git init -q --template= --object-format="$1" --initial-branch="$2"
git -c fetch.fsckObjects=true fetch -q --no-tags "$5" "refs/heads/$2"
actual=$(git rev-parse --verify 'FETCH_HEAD^{commit}')
test "$actual" = "$3" || { echo "Bundle does not match recorded commit" >&2; exit 1; }
git merge-base --is-ancestor "$4" "$3"
git update-ref HEAD "$3"
git read-tree --reset -u HEAD
dirty=$(git status --porcelain)
test -z "$dirty"
git diff --stat --no-ext-diff "$4" "$3"
"""


def checkout_delivery(run, record, root, log, timeout=None):
    """Restore only the recorded branch and verify both ends of the diff."""
    if record["commit"] == record["base"]:
        raise ValueError("no new commit on the delivery branch")
    checkout = root / "checkout"
    checkout.mkdir()
    fmt = "sha256" if len(record["base"]) == 64 else "sha1"
    changes = execute(checkout, [
        "/bin/sh", "-ec", CHECKOUT, "checkout", fmt, record["branch"],
        record["commit"], record["base"], str(run / "delivery.bundle"),
    ], log, timeout=timeout, env=environment(root))
    if not changes:
        raise ValueError("delivery has no changes from the base")
    return checkout, changes


def prepare_rebuild(source, run, record):
    """Read the tested commit from its bundle, never the worker's live files."""
    source = source.expanduser().resolve(strict=True)
    delivery = json.loads((source / "run.json").read_text())
    # Earlier versions left acceptance at "running" even after setting tested.
    if (not isinstance(delivery, dict) or delivery.get("tested") is not True
            or delivery.get("status") != "tested" or delivery.get("acceptance") not in ("passed", "running")):
        raise ValueError("rebuild requires a tested delivery")
    with tempfile.TemporaryDirectory(dir=run) as temp, (run / "prepare.log").open("ab") as log:
        checkout, _ = checkout_delivery(source, delivery, Path(temp), log)
        docs = checkout / "docs"
        if docs.is_symlink() or not docs.is_dir():
            raise ValueError("delivery requires a docs directory")
        digest(docs)  # Reject symlinks before copying from the delivery.
        record["rebuild"] = {"commit": delivery["commit"]}
        dragonscale.prepare(run, record, use_fixture=True, docs=docs)


def verify(run, record, log, timeout=None):
    if digest(run / "acceptance") != record["acceptance_sha256"]:
        raise ValueError("acceptance snapshot changed")
    with tempfile.TemporaryDirectory(dir=run) as temp:
        root = Path(temp)
        checkout, record["changes"] = checkout_delivery(run, record, root, log, timeout)
        checks = root / "acceptance"
        shutil.copytree(run / "acceptance", checks, symlinks=True)
        if digest(checks) != record["acceptance_sha256"]:
            raise ValueError("acceptance snapshot changed")
        env = dict(environment(root), ACCEPTANCE=str(checks))
        if "dragonscale" in record:
            return dragonscale.grade(checkout, checks, record, log, env, timeout)
        execute(checkout, ["/bin/sh", "-e", str(checks / "check.sh")], log, log, timeout, env=env)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, epilog=WARNING)
    parser.add_argument("run", type=Path)
    args = parser.parse_args(argv)
    try:
        run = args.run.expanduser().resolve()
        record = json.loads((run / "run.json").read_text())
        if record.get("acceptance") == "not requested":
            raise ValueError("local check only, no independent acceptance check to replay")
        print(WARNING, file=sys.stderr)
        with tempfile.NamedTemporaryFile(dir=run, prefix="replay-", delete=False) as log:
            print(f"Log: {log.name}", flush=True)
            verify(run, record, log, timeout=record["seconds"])
        print(f"Acceptance passed: {record['commit']}")
        return 0
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
        print(f"Verification failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
