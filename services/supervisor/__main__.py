"""Run a trusted Foo CLI task with optional independent verification."""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time

from . import dragonscale, proc, verify, workspace


def remaining(deadline):
    seconds = deadline - time.monotonic()
    if seconds < 1:
        raise TimeoutError("no worker time remaining")
    return seconds


def dispatch(args, run, record, deadline):
    worker = shutil.which(os.path.expanduser(args.worker))
    if not worker:
        raise ValueError(f"worker not found: {args.worker}")
    worker = str(Path(worker).absolute())
    cwd = run / "workspace"
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("GIT_", "HERMES_", "PYTHONPATH", "PYTHONHOME"))}
    if args.scenario and args.repo is None:
        bindir = Path(record["dragonscale"]["python"]).parent
        env["PATH"] = str(bindir) + os.pathsep + env.get("PATH", os.defpath)
    env.update(GIT_AUTHOR_NAME="Foo AI", GIT_COMMITTER_NAME="Foo AI",
               GIT_AUTHOR_EMAIL="foo@localhost", GIT_COMMITTER_EMAIL="foo@localhost",
               GIT_TERMINAL_PROMPT="0")
    version = proc.run([worker, "--version"], cwd=cwd, env=env, timeout=remaining(deadline),
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if version.returncode:
        raise ValueError("worker --version failed")
    record.update(worker=worker, version=version.stdout.strip())
    seconds = int(remaining(deadline))
    cmd = [worker, "--workspace", str(cwd), "--yes", "--no-notify", "--no-show-thinking",
           "--no-verbose", "--until", args.until, "--max-seconds", str(seconds)]
    if args.max_steps:
        cmd.extend(["--max-steps", str(args.max_steps)])
    if args.launch:
        cmd.extend(["--launch", str(args.launch.expanduser().resolve(strict=True))])
    if args.provider:
        cmd.extend(["--provider", args.provider])
    instruction = f"Work in this repository on {record['branch']}."
    if args.acceptance or args.scenario:
        instruction += " Commit the delivery. Only committed files will be independently checked."
    cmd.extend(["--", instruction + "\n\n" + record["task"]])
    with (run / "stdout.log").open("wb") as out, (run / "stderr.log").open("wb") as err:
        with proc.spawn(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                        stdout=out, stderr=err) as child:
            try:
                record["exit"] = child.wait(timeout=max(0, deadline - time.monotonic()))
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
    independent = args.acceptance is not None or args.scenario is not None
    record = dict(status="started", tested=False, task=task, check=args.until,
                  seconds=args.max_seconds, steps=args.max_steps, provider=args.provider,
                  local="pending", acceptance="pending" if independent else "not requested")
    started = time.monotonic()
    previous = signal.signal(signal.SIGALRM, expired)
    terminate = signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        signal.setitimer(signal.ITIMER_REAL, args.max_seconds)
        if args.scenario:
            dragonscale.snapshot(args.dragonscale, args.scenario, args.grader_python, run, record)
            if args.rebuild_from:
                verify.prepare_rebuild(args.rebuild_from, run, record)
            elif repo is None or task is None:
                dragonscale.prepare(run, record, use_fixture=repo is None)
            if not record["task"]:
                raise ValueError("scenario prompt must be nonblank")
        elif args.acceptance:
            verify.snapshot(args.acceptance, run)
        if repo is not None:
            workspace.prepare(repo, run, record)
        print(f"Base: {record['base']}\nBranch: {record['branch']}", flush=True)
        if independent:
            record["acceptance_sha256"] = verify.digest(run / "acceptance")
        (run / "run.json").write_text(json.dumps(record, indent=2))
        reserve = min(60, args.max_seconds / 5) if independent else 0
        record["local"] = "running"
        dispatch(args, run, record, started + args.max_seconds - reserve)
        record["local"] = "passed"
        if independent:
            record["acceptance"] = "running"
            with (run / "verify.log").open("wb") as log:
                verify.export(run, record, log)
                verify.verify(run, record, log)
            record.update(status="tested", tested=True, acceptance="passed")
        else:
            record["head"] = workspace.git(run / "workspace", "rev-parse", "HEAD")
            record["uncommitted"] = workspace.git(run / "workspace", "status", "--porcelain")
            record["status"] = "check passed"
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
    if record["status"] == "check passed":
        print(f"Local check passed. No independent verification. Workspace: {run / 'workspace'}")
        return 0
    print(record["problem"], file=sys.stderr)
    return 1


def new_run(runs, scenario):
    """Name scenario runs in order; jobs without a scenario get a random name."""
    if scenario is None:
        return Path(tempfile.mkdtemp(prefix="run-", dir=runs))
    prefix = "run-" + dragonscale.check_scenario(scenario) + "-"
    pattern = re.compile(re.escape(prefix) + r"(\d+)\Z")
    taken = [int(match.group(1)) for path in runs.iterdir()
             if (match := pattern.match(path.name))]
    number = max(taken, default=0) + 1
    while True:
        run = runs / f"{prefix}{number:03d}"
        try:
            run.mkdir()
        except FileExistsError:
            number += 1
        else:
            return run


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python3 -m services.supervisor",
                                     description=__doc__, epilog=verify.WARNING, allow_abbrev=False)
    parser.add_argument("--repo", type=Path, help="source repository (default: scenario fixture or current directory)")
    parser.add_argument("--runs", type=Path, default=Path.home() / "FooRuns")
    parser.add_argument("--task", type=Path, help="task file (defaults to scenario prompt)")
    parser.add_argument("--until", help="local shell check (defaults to scenario tests)")
    checks = parser.add_mutually_exclusive_group()
    checks.add_argument("--acceptance", type=Path, help="optional independent script or directory with check.sh")
    checks.add_argument("--scenario", help="DragonScale scenario for grading the delivery")
    parser.add_argument("--rebuild-from", type=Path, metavar="RUN",
                        help="use a tested delivery's docs in the foo-from-docs fixture")
    parser.add_argument("--dragonscale", type=Path, default=Path.home() / "code/DragonScale")
    parser.add_argument("--grader-python", type=Path, help="defaults to DragonScale .venv/bin/python, then current Python")
    parser.add_argument("--worker", default="foo-ai")
    parser.add_argument("--launch", type=Path)
    parser.add_argument("--provider")
    parser.add_argument("--max-steps", type=int)
    parser.add_argument("--max-seconds", type=int, default=3600)
    args = parser.parse_args(argv)
    if args.rebuild_from and (args.scenario != "foo-from-docs" or args.repo or args.task):
        parser.error("--rebuild-from requires --scenario foo-from-docs without --repo or --task")
    if args.scenario == "":
        parser.error("--scenario requires a scenario name")
    if args.scenario is None:
        if args.task is None or args.until is None:
            parser.error("repository jobs require --task and --until")
        args.repo = args.repo or Path.cwd()
    elif args.until is None:
        args.until = ("python3 -m unittest discover -s tests" if args.scenario == "dragonscale-from-docs"
                      else "python3 -m pytest -q")
    if args.max_seconds < 2 or (args.max_steps is not None and args.max_steps < 1):
        parser.error("allow at least two seconds and a positive step budget")
    try:
        print(verify.WARNING, file=sys.stderr)
        task = args.task.expanduser().read_text().strip() if args.task else None
        if task == "" or not args.until.strip():
            raise ValueError("task and local check must be nonblank")
        runs = args.runs.expanduser().resolve()
        repo = None
        if args.repo:
            repo = Path(workspace.git(args.repo.expanduser(), "rev-parse", "--show-toplevel")).resolve()
            if runs.is_relative_to(repo):
                raise ValueError("runs must be outside the source checkout")
        if args.scenario and runs.is_relative_to(args.dragonscale.expanduser().resolve()):
            raise ValueError("runs must be outside DragonScale")
        runs.mkdir(parents=True, exist_ok=True)
        run = new_run(runs, args.scenario)
        print(f"Run: {run}", flush=True)
        return supervise(args, repo, run, task)
    except (OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
