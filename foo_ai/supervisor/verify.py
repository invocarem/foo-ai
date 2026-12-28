"""Independent checks for one commit. No model or agent workspace is needed for replay."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def isolation(binary):
    command = [
        binary, "--unshare-all", "--unshare-user", "--disable-userns", "--die-with-parent",
        "--new-session", "--cap-drop", "ALL", "--ro-bind", "/usr", "/usr",
    ]
    for path in ("/bin", "/lib", "/lib64", "/sbin"):
        if Path(path).exists():
            command.extend(["--ro-bind", path, path])
    return command + ["--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp"]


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
    fingerprint = digest(target)
    script = target / "check.sh"
    if not script.is_file() or not script.read_bytes().strip():
        raise ValueError("acceptance requires a nonblank check.sh")
    return fingerprint


def isolated(binary, mounts, args, log, output=subprocess.PIPE, timeout=None, cwd="/work"):
    command = isolation(binary)
    for flag, source, destination in mounts:
        command.extend([flag, str(source), destination])
    command.extend(["--remount-ro", "/", "--chdir", cwd, *args])
    proc = subprocess.run(command, env=dict(PATH=os.defpath, HOME="/tmp", LANG="C.UTF-8",
                                          GIT_NO_REPLACE_OBJECTS="1", GIT_OPTIONAL_LOCKS="0"),
                          stdin=subprocess.DEVNULL, stdout=output, stderr=log, timeout=timeout)
    if proc.returncode:
        raise ValueError(f"{args[0]} exited {proc.returncode}, see {log.name}")
    if proc.stdout is not None:
        return proc.stdout.decode("utf-8", "replace").rstrip()


def export(binary, run, record, log, *, workspace=None, timeout=None):
    # Even read-only Git operations can consult repository-controlled config.
    mounts = [("--ro-bind", workspace or run / "workspace", "/work")]

    def git(*args, output=subprocess.PIPE):
        return isolated(binary, mounts, ["git", *args], log, output, timeout=timeout)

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
git -c fetch.fsckObjects=true fetch -q --no-tags /delivery.bundle "refs/heads/$2"
actual=$(git rev-parse --verify 'FETCH_HEAD^{commit}')
test "$actual" = "$3" || { echo "Bundle does not match recorded commit" >&2; exit 1; }
git merge-base --is-ancestor "$4" "$3"
git update-ref HEAD "$3"
git read-tree --reset -u HEAD
dirty=$(git status --porcelain)
test -z "$dirty"
git diff --stat --no-ext-diff "$4" "$3"
"""


def verify(binary, run, record, log, timeout=None):
    if digest(run / "acceptance") != record["acceptance_sha256"]:
        raise ValueError("acceptance snapshot changed")
    if record["commit"] == record["base"]:
        raise ValueError("no new commit on the delivery branch")
    with tempfile.TemporaryDirectory(dir=run) as checkout:
        work = ("--bind", checkout, "/work")
        mounts = [work, ("--ro-bind", run / "delivery.bundle", "/delivery.bundle")]
        fmt = "sha256" if len(record["base"]) == 64 else "sha1"
        record["changes"] = isolated(binary, mounts, [
            "/bin/sh", "-ec", CHECKOUT, "checkout", fmt, record["branch"],
            record["commit"], record["base"],
        ], log, timeout=timeout)
        if not record["changes"]:
            raise ValueError("delivery has no changes from the base")
        mounts = [work, ("--ro-bind", run / "acceptance", "/acceptance")]
        isolated(binary, mounts, ["/bin/sh", "-e", "/acceptance/check.sh"], log, log, timeout=timeout)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    args = parser.parse_args(argv)
    try:
        run = args.run.expanduser().resolve()
        record = json.loads((run / "run.json").read_text())
        binary = shutil.which("bwrap", path=os.defpath)
        if not binary:
            raise ValueError("Bubblewrap is required")
        with tempfile.NamedTemporaryFile(dir=run, prefix="replay-", delete=False) as log:
            print(f"Log: {log.name}", flush=True)
            verify(binary, run, record, log, timeout=record["seconds"])
        print(f"Acceptance passed: {record['commit']}")
        return 0
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
        print(f"Verification failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
