"""Run one of Foo AI's local rebuild tasks or recheck an existing submission."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
FOO = HERE.parent
sys.path.insert(0, str(FOO))
from foo_ai.supervisor import __main__ as supervisor
from foo_ai.supervisor import verify

TASKS = {
    "foo-from-docs": ("foo_ai/__main__.py", 1),
    "dragonscale-from-docs": ("bench/run.py tests/test_submission.py", 2),
    "supervisor-from-docs": ("foo_ai/supervisor/verify.py tests/test_submission.py", 2),
}


def materials(name, checks):
    scenario = HERE / name
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache")
    shutil.copytree(scenario / "fixture", checks / "fixture", ignore=ignore)
    if name == "foo-from-docs":
        for doc in ("package", "agent-loop", "tools", "skills", "mcp", "context", "session", "provider"):
            shutil.copyfile(FOO / "docs" / f"{doc}.md", checks / "fixture/docs" / f"{doc}.md")
        shutil.copytree(FOO / "foo_ai/skills", checks / "fixture/skills", ignore=ignore)
    for file in ("check.sh", "grade.py", "DragonScale-LICENSE"):
        shutil.copyfile(HERE / file, checks / file)
    shutil.copyfile(scenario / "hidden/checks.py", checks / "checks.py")
    (checks / "name").write_text(name)
    shutil.copyfile(scenario / "prompt.md", checks / "fixture/TASK.md")


def live(args, checks, starter):
    shutil.copytree(checks / "fixture", starter)
    files, commits = TASKS[args.task]
    local = f"""python3 -B -m unittest discover -s tests &&
git ls-files --error-unmatch {files} &&
test "$(git rev-list --first-parent --count HEAD)" -ge {commits + 1} &&
test -z "$(git status --porcelain)" """
    git = supervisor.git
    git(starter, "init", "-q", "--template=", "-b", "main")
    git(starter, "add", "-f", ".")
    git(starter, "-c", "user.name=Fixture", "-c", "user.email=fixture@localhost",
        "commit", "-qm", f"Import {args.task} public fixture")
    options = ["--repo", str(starter), "--task", str(starter / "TASK.md"),
               "--runs", str(args.runs), "--until", local, "--acceptance", str(checks),
               "--max-steps", str(args.max_steps), "--max-seconds", str(args.max_seconds)]
    if args.launch:
        options += ["--launch", args.launch]
    if args.provider:
        options += ["--provider", args.provider]
    return supervisor.main(options)


def replay(args, checks):
    binary = shutil.which("bwrap", path=os.defpath)
    if not binary:
        raise ValueError("Bubblewrap is required")
    source = args.replay.expanduser().resolve(strict=True)
    run = Path(tempfile.mkdtemp(prefix="regrade-", dir=args.runs))
    print(f"Regrade: {run}", flush=True)
    started = time.monotonic()
    record = dict(source=str(source), seconds=args.max_seconds, tested=False,
                  check="historical submission", local="not rerun", acceptance="pending",
                  acceptance_sha256=verify.snapshot(checks, run))
    with (run / "verify.log").open("wb") as log:
        def git(*args):
            return verify.isolated(binary, [("--ro-bind", source, "/work")],
                                   ["git", *args], log, timeout=30)
        try:
            record["branch"] = git("symbolic-ref", "--short", "HEAD")
            record["base"] = git("rev-list", "--first-parent", "--max-parents=0", "HEAD")
            verify.export(binary, run, record, log, workspace=source, timeout=args.max_seconds)
            verify.verify(binary, run, record, log, timeout=args.max_seconds)
            record.update(status="tested", tested=True, acceptance="passed")
        except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
            record.update(status="failed", acceptance="failed", problem=str(exc))
            raise
        finally:
            record["elapsed_seconds"] = round(time.monotonic() - started, 3)
            (run / "run.json").write_text(json.dumps(record, indent=2) + "\n")
            if "branch" in record and "base" in record:
                supervisor.report(run, record)
    print((run / "report.txt").read_text())
    print("\n".join((run / "verify.log").read_text().splitlines()[-2:]))
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", choices=TASKS)
    parser.add_argument("--runs", type=Path, default=Path.home() / "FooRuns")
    parser.add_argument("--replay", type=Path, metavar="SAVED_SANDBOX")
    parser.add_argument("--launch")
    parser.add_argument("--provider")
    parser.add_argument("--max-seconds", type=int, default=7200)
    parser.add_argument("--max-steps", type=int, default=400)
    args = parser.parse_args()
    if args.max_seconds <= 0 or args.max_steps <= 0:
        parser.error("budgets must be positive")
    args.runs = args.runs.expanduser().resolve()
    args.runs.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as temp:
        checks = Path(temp) / "checks"
        materials(args.task, checks)
        if args.replay:
            return replay(args, checks)
        return live(args, checks, Path(temp) / "starter")


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        sys.exit(str(exc))
