"""Host side. Never execute workspace code or read its Git config after handoff."""

import argparse
from dataclasses import asdict
import io
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import zipfile

from foo_ai.cli import DEFAULT_MAX_SECONDS, _cli_dir
from foo_ai.client import ChatError, Client
from foo_ai.config import ConfigError, load_config
from foo_ai.supervisor.verify import export, isolated, isolation, snapshot, verify


def git(directory, *args):
    result = subprocess.run(
        ["git", "-C", directory, *args], capture_output=True, text=True,
        env={"PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
             "GIT_TERMINAL_PROMPT": "0", "GIT_NO_REPLACE_OBJECTS": "1"},
        stdin=subprocess.DEVNULL,
    )
    if result.returncode:
        raise ValueError(result.stderr.strip())
    return result.stdout.strip()


def source_mounts(root):
    """Read-only binds that let the sandbox read the source repository."""
    # A linked worktree or submodule can keep its Git directory outside the
    # working tree. Bind those paths unchanged so Git resolves them as usual.
    mounts = [("--ro-bind", root, str(root))]
    paths = []
    for name in ("--git-dir", "--git-common-dir"):
        path = Path(git(root, "rev-parse", name))
        if not path.is_absolute():
            path = root / path
        paths.append(path.resolve())
    for path in sorted(paths, key=lambda item: len(item.parts)):
        if path.is_relative_to(root):
            continue
        if any(path.is_relative_to(Path(source)) for _, source, _ in mounts):
            continue
        mounts.append(("--ro-bind", path, str(path)))
    return mounts


def prepare(repo, runs, binary):
    root = Path(git(repo, "rev-parse", "--show-toplevel")).resolve()
    if runs.is_relative_to(root):
        raise ValueError("runs directory must be outside the source checkout")
    base = git(root, "rev-parse", "--verify", "HEAD^{commit}")
    object_format = git(root, "rev-parse", "--show-object-format")
    runs.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="run-", dir=runs))
    branch = "foo/" + run.name
    print(f"Run: {run}\nBase: {base}\nBranch: {branch}", flush=True)
    workspace = run / "workspace"
    workspace.mkdir()
    with tempfile.TemporaryDirectory(dir=run) as staging, (run / "prepare.log").open("wb") as log:
        bundle = Path(staging) / "base.bundle"
        with bundle.open("xb") as output:
            # Fetching from the source would run upload-pack with the source
            # repository's own config. Export the base inside a read-only
            # sandbox and import only the bundle on the host.
            isolated(binary, source_mounts(root),
                     ["git", "-C", str(root), "bundle", "create", "-", "HEAD"],
                     log, output, cwd="/")
        # A linked worktree would need write access to the source repository's
        # common Git directory. Fetch objects without hard links or shared refs.
        git(workspace, "init", "--quiet", "--template=", "--initial-branch", branch,
            "--object-format=" + object_format)
        git(workspace, "-c", "fetch.fsckObjects=true", "fetch", "--no-tags",
            "--no-write-fetch-head", str(bundle), base)
    git(workspace, "update-ref", "HEAD", base)
    return run, {"source": str(root), "base": base, "branch": branch}


def sandbox(binary, workspace):
    return isolation(binary) + [
        "--ro-bind", str(Path(__file__).with_name("bootstrap.py").resolve()), "/bootstrap.py",
        "--bind", str(workspace), "/work", "--remount-ro", "/", "--chdir", "/",
        "/usr/bin/python3", "-IBS", "/bootstrap.py",
    ]


def serve(stream, provider, job):
    # Only the host chooses credentials, endpoint, model and request budget.
    # Rebuild tasks must not be able to read the running agent's implementation.
    package = Path(__file__).resolve().parents[1]
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        for pattern in ("*.py", "skills/*/SKILL.md", "supervisor/__init__.py", "supervisor/worker.py"):
            for path in package.glob(pattern):
                archive.write(path, path.relative_to(package.parent))
    stream.write(f"{data.tell()}\n".encode())
    stream.write(data.getbuffer())
    client = Client(provider, timeout=300)
    stream.write(json.dumps(job).encode() + b"\n")
    stream.flush()
    for index in range(job["steps"] + 1):
        line = stream.readline(64 * 1024 * 1024)
        if not line:
            return
        if index == job["steps"]:
            stream.write(b'{"error":"Budget exhausted (--max-steps)"}\n')
            stream.flush()
            return
        if not line.endswith(b"\n"):
            raise ValueError("model request exceeds 64 MiB")
        messages, tools = json.loads(line)
        try:
            reply = asdict(client.complete(messages, tools, None))
        except ChatError as exc:
            reply = {"error": str(exc)}
        stream.write(json.dumps(reply).encode() + b"\n")
        stream.flush()


def supervise(command, run, provider, job):
    env = dict(PATH=os.defpath, HOME="/tmp", LANG="C.UTF-8",
               GIT_AUTHOR_NAME="Foo AI", GIT_COMMITTER_NAME="Foo AI",
               GIT_AUTHOR_EMAIL="foo@localhost", GIT_COMMITTER_EMAIL="foo@localhost")
    with (run / "run.log").open("wb") as log:
        host, child = socket.socketpair()
        with host, child, subprocess.Popen(command, stdin=child, stdout=log,
                                           stderr=log, env=env) as process:
            child.close()
            try:
                with host.makefile("rwb") as stream:
                    serve(stream, provider, job)
                host.close()
                return process.wait()
            finally:
                if process.poll() is None:
                    process.kill()


class Deadline(BaseException):
    pass


def expired(*_):
    raise Deadline("wall clock budget exhausted")


def report(run, record):
    lines = [
        f"Branch: {record['branch']}", f"Base: {record['base']}",
        f"Commit: {record.get('commit', 'not captured')}",
        f"Result: {record['status']}", f"Elapsed: {record['elapsed_seconds']} seconds",
        f"Local check ({record['local']}): {record['check']}",
        f"Acceptance (acceptance/check.sh): {record['acceptance']}",
        f"Problem: {record.get('problem', 'none reported')}",
        "", "Committed changes:", record.get("changes", "not available"),
        "", "Uncommitted files excluded from delivery:",
        record.get("uncommitted", "not inspected") or "none",
    ]
    (run / "report.txt").write_text("\n".join(lines) + "\n")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m foo_ai.supervisor", allow_abbrev=False)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--runs", type=Path, default=Path.home() / "FooRuns")
    parser.add_argument("--task", type=Path, required=True, help="text file containing the goal")
    parser.add_argument("--until", required=True, help="shell check inside the sandbox")
    parser.add_argument("--acceptance", type=Path, help="independent shell script or directory with check.sh")
    parser.add_argument("--max-steps", type=int)
    parser.add_argument("--max-seconds", type=int, default=DEFAULT_MAX_SECONDS)
    parser.add_argument("--no-shell", action="store_true", help="deny model shell commands")
    parser.add_argument("--launch", type=Path)
    parser.add_argument("--provider")
    args = parser.parse_args(argv)
    try:
        binary = shutil.which("bwrap", path=os.defpath)
        if not binary or sys.platform != "linux":
            raise ValueError("Linux with Bubblewrap (bwrap) is required")
        prompt = args.task.expanduser().read_text(encoding="utf-8").strip()
        if not prompt or not args.until.strip():
            raise ValueError("task and check must be nonblank")
        config = load_config(args.provider, directory=_cli_dir(), launch_file=args.launch)
        steps = config.max_steps if args.max_steps is None else args.max_steps
        if steps <= 0 or args.max_seconds <= 0:
            raise ValueError("budgets must be positive")
        provider = config.provider
        job = dict(prompt=prompt, shell=not args.no_shell, check=args.until, steps=steps, seconds=args.max_seconds,
                   model=provider.model, vision=provider.vision, context_window=provider.context_window)
        started = time.monotonic()
        run, metadata = prepare(args.repo.expanduser().resolve(), args.runs.expanduser().resolve(), binary)
        record = run / "run.json"
        metadata.update(job, provider=provider.name, status="started", tested=False,
                        local="pending", acceptance="not requested")
        previous = signal.signal(signal.SIGALRM, expired)
        try:
            if args.acceptance:
                metadata["acceptance"] = "pending"
                metadata["acceptance_sha256"] = snapshot(args.acceptance, run)
                job["delivery_branch"] = metadata["branch"]
            record.write_text(json.dumps(metadata, indent=2) + "\n")
            signal.setitimer(signal.ITIMER_REAL, args.max_seconds)
            code = supervise(sandbox(binary, run / "workspace"), run, provider, job)
            metadata["local"] = "failed" if code else "passed"
            if code:
                raise ValueError(f"sandbox or task failed, see {run / 'run.log'}")
            if args.acceptance:
                with (run / "verify.log").open("wb") as log:
                    export(binary, run, metadata, log)
                    metadata["acceptance"] = "running"
                    verify(binary, run, metadata, log)
                metadata.update(acceptance="passed", tested=True, status="tested")
            else:
                metadata["status"] = "check passed"
        except (Deadline, subprocess.TimeoutExpired, OSError, ValueError, KeyboardInterrupt) as exc:
            metadata["problem"] = str(exc) or "interrupted"
            metadata["tested"] = False
            for field in ("local", "acceptance"):
                if metadata[field] == "pending":
                    metadata[field] = "not completed"
            metadata["status"] = "failed"
            if isinstance(exc, (Deadline, subprocess.TimeoutExpired)):
                metadata["status"] = "timed out"
            elif isinstance(exc, KeyboardInterrupt):
                metadata["status"] = "interrupted"
            if metadata["acceptance"] == "running":
                metadata["acceptance"] = "failed"
            raise
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)
            metadata["elapsed_seconds"] = round(time.monotonic() - started, 3)
            record.write_text(json.dumps(metadata, indent=2) + "\n")
            report(run, metadata)
        print(f"Tested commit: {metadata['commit']}" if metadata["tested"] else "Local check passed")
        return 0
    except (ConfigError, OSError, ValueError, OverflowError, Deadline, subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
        print(f"Blocked: {exc or 'interrupted'}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
