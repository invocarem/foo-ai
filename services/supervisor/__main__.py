"""Run one trusted task through the Foo CLI and verify the committed result."""

import argparse
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time

from . import dragonscale, proc, verify, workspace


def dispatch(args, run, record, seconds):
    worker = shutil.which(os.path.expanduser(args.worker))
    if not worker:
        raise ValueError(f"worker not found: {args.worker}")
    worker = str(Path(worker).absolute())
    cwd = run / "workspace"
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("GIT_", "HERMES_", "PYTHONPATH", "PYTHONHOME"))}
    env.update(GIT_AUTHOR_NAME="Foo AI", GIT_COMMITTER_NAME="Foo AI",
               GIT_AUTHOR_EMAIL="foo@localhost", GIT_COMMITTER_EMAIL="foo@localhost",
               GIT_TERMINAL_PROMPT="0")
    version = proc.run([worker, "--version"], cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if version.returncode:
        raise ValueError("worker --version failed")
    record.update(worker=worker, version=version.stdout.strip())
    cmd = [worker, "--workspace", str(cwd), "--yes", "--no-notify", "--no-show-thinking",
           "--no-verbose", "--until", args.until, "--max-seconds", str(seconds)]
    if args.max_steps:
        cmd.extend(["--max-steps", str(args.max_steps)])
    if args.launch:
        cmd.extend(["--launch", str(args.launch.expanduser().resolve(strict=True))])
    if args.provider:
        cmd.extend(["--provider", args.provider])
    cmd.extend(["--", f"Work in this repository. Commit the delivery on {record['branch']}. "
                "Only committed files will be independently checked.\n\n" + record["task"]])
    with (run / "stdout.log").open("wb") as out, (run / "stderr.log").open("wb") as err:
        with proc.spawn(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                        stdout=out, stderr=err) as child:
            try:
                record["exit"] = child.wait(timeout=seconds)
            except (KeyboardInterrupt, TimeoutError, subprocess.TimeoutExpired):
                # Let Foo stop its own separate shell sessions before group cleanup.
                child.send_signal(signal.SIGINT)
                try:
                    child.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    pass
                raise
    if record["exit"]:
        raise ValueError(f"worker exited {record['exit']}, see stderr.log")


def expired(*_):
    raise TimeoutError("job deadline reached")


def supervise(args, repo, run, task):
    record = dict(status="started", tested=False, task=task, check=args.until,
                  seconds=args.max_seconds, steps=args.max_steps, provider=args.provider,
                  local="pending", acceptance="pending")
    started = time.monotonic()
    previous = signal.signal(signal.SIGALRM, expired)
    terminate = signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        signal.setitimer(signal.ITIMER_REAL, args.max_seconds)
        workspace.prepare(repo, run, record)
        if args.scenario:
            dragonscale.snapshot(args.dragonscale, args.scenario, args.grader_python, run, record)
        else:
            verify.snapshot(args.acceptance, run)
        record["acceptance_sha256"] = verify.digest(run / "acceptance")
        (run / "run.json").write_text(json.dumps(record, indent=2))
        reserve = min(60, args.max_seconds / 5)
        seconds = int(args.max_seconds - (time.monotonic() - started) - reserve)
        if seconds < 1:
            raise TimeoutError("no worker time remaining")
        record["local"] = "running"
        dispatch(args, run, record, seconds)
        record["local"] = "passed"
        record["acceptance"] = "running"
        with (run / "verify.log").open("wb") as log:
            verify.export(run, record, log)
            verify.verify(run, record, log)
        record.update(status="tested", tested=True)
    except (KeyboardInterrupt, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        status = "failed"
        if isinstance(exc, KeyboardInterrupt):
            status = "cancelled"
        elif isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)):
            status = "timed out"
        for field in ("local", "acceptance"):
            if record[field] == "running":
                record[field] = status
            elif record[field] == "pending":
                record[field] = "skipped"
        record.update(status=status, problem=status if status != "failed" else str(exc))
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
        signal.signal(signal.SIGTERM, terminate)
        record["elapsed_seconds"] = round(time.monotonic() - started, 3)
        (run / "run.json").write_text(json.dumps(record, indent=2) + "\n")
    if record["tested"]:
        print(f"Tested commit: {record['commit']}")
        return 0
    print(record["problem"], file=sys.stderr)
    return 1


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python3 -m services.supervisor",
                                     description=__doc__, epilog=verify.WARNING, allow_abbrev=False)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--runs", type=Path, default=Path.home() / "FooRuns")
    parser.add_argument("--task", type=Path, required=True)
    parser.add_argument("--until", required=True, help="local shell check")
    checks = parser.add_mutually_exclusive_group(required=True)
    checks.add_argument("--acceptance", type=Path, help="script or directory with check.sh")
    checks.add_argument("--scenario", help="DragonScale scenario for grading the delivery")
    parser.add_argument("--dragonscale", type=Path, default=Path.home() / "code/DragonScale")
    parser.add_argument("--grader-python", type=Path, default=Path(sys.executable))
    parser.add_argument("--worker", default="foo-ai")
    parser.add_argument("--launch", type=Path)
    parser.add_argument("--provider")
    parser.add_argument("--max-steps", type=int)
    parser.add_argument("--max-seconds", type=int, default=3600)
    args = parser.parse_args(argv)
    if args.max_seconds < 2 or (args.max_steps is not None and args.max_steps < 1):
        parser.error("allow at least two seconds and a positive step budget")
    try:
        print(verify.WARNING, file=sys.stderr)
        task = args.task.expanduser().read_text().strip()
        if not task or not args.until.strip():
            raise ValueError("task and local check must be nonblank")
        repo = Path(workspace.git(args.repo.expanduser(), "rev-parse", "--show-toplevel")).resolve()
        runs = args.runs.expanduser().resolve()
        if runs.is_relative_to(repo):
            raise ValueError("runs must be outside the source checkout")
        runs.mkdir(parents=True, exist_ok=True)
        run = Path(tempfile.mkdtemp(prefix="run-", dir=runs))
        return supervise(args, repo, run, task)
    except (OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
