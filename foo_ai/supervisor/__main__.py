"""Run a trusted task in a private Git working directory."""

import argparse
from contextlib import redirect_stderr, redirect_stdout
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time

from foo_ai.agent import Agent
from foo_ai.cli import CliSink, DEFAULT_MAX_SECONDS, _cli_dir
from foo_ai.client import ChatError, Client
from foo_ai.config import ConfigError, load_config
from foo_ai.runner import RunStopped, run_until
from foo_ai.session import Session
from foo_ai.skill import load_skills, system_prompt, without_shell
from foo_ai.supervisor import proc
from foo_ai.supervisor.verify import WARNING, environment, execute, export, snapshot, verify
from foo_ai.tools import Toolbox


def git(directory, *args):
    result = proc.run(
        ["git", "-C", directory, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        env={"PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
             "GIT_TERMINAL_PROMPT": "0", "GIT_NO_REPLACE_OBJECTS": "1"},
    )
    if result.returncode:
        raise ValueError(result.stderr.strip())
    return result.stdout.strip()


_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")


def new_run(runs, name=None, prefix="run-"):
    """Create the run directory, ``<prefix><name>-001`` when a name is given.

    Without a name the directory keeps a random suffix. The number is one
    above the highest numbered sibling for the same name, and ``mkdir``
    settles a race between two launches of that name.
    """
    if name is None:
        runs.mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(prefix=prefix, dir=runs))
    if not _NAME.fullmatch(name):
        raise ValueError(f"task name {name!r} must be a short slug such as foo-from-docs")
    runs.mkdir(parents=True, exist_ok=True)
    sibling = re.compile(rf"{re.escape(prefix)}{re.escape(name)}-(\d+)\Z")
    highest = max((int(match.group(1)) for entry in runs.iterdir()
                   if (match := sibling.fullmatch(entry.name))), default=0)
    number = highest + 1
    while True:
        path = runs / f"{prefix}{name}-{number:03d}"
        try:
            path.mkdir()
        except FileExistsError:
            number += 1
        else:
            return path


def prepare(repo, runs, name=None):
    root = Path(git(repo, "rev-parse", "--show-toplevel")).resolve()
    if runs.is_relative_to(root):
        raise ValueError("runs directory must be outside the source checkout")
    base = git(root, "rev-parse", "--verify", "HEAD^{commit}")
    object_format = git(root, "rev-parse", "--show-object-format")
    run = new_run(runs, name)
    branch = "foo/" + run.name
    print(f"Run: {run}\nBase: {base}\nBranch: {branch}", flush=True)
    workspace = run / "workspace"
    workspace.mkdir()
    with tempfile.TemporaryDirectory(dir=run) as staging, (run / "prepare.log").open("wb") as log:
        bundle = Path(staging) / "base.bundle"
        execute(root, ["git", "bundle", "create", str(bundle), "HEAD"], log)
        # A linked worktree would need write access to the source repository's
        # common Git directory. Fetch objects without hard links or shared refs.
        git(workspace, "init", "--quiet", "--template=", "--initial-branch", branch,
            "--object-format=" + object_format)
        # Foo saves its transcript under .foo-ai. Exclude it in this private
        # repository so a source checkout without .gitignore still has a clean
        # Git status and an ordinary commit leaves the transcript out.
        exclude = workspace / ".git" / "info" / "exclude"
        exclude.parent.mkdir(parents=True, exist_ok=True)
        exclude.write_text(".foo-ai/\n")
        git(workspace, "-c", "fetch.fsckObjects=true", "fetch", "--no-tags",
            "--no-write-fetch-head", str(bundle), base)
    git(workspace, "update-ref", "HEAD", base)
    git(workspace, "read-tree", "--reset", "-u", "HEAD")
    return run, {"source": str(root), "base": base, "branch": branch}


class WorkspaceTools(Toolbox):
    def run(self, name, raw):
        result = super().run(name, raw)
        if isinstance(result, str) and result.startswith("error: path escapes the workspace:"):
            raise RunStopped(f"Blocked: {name}: {result}")
        return result


class _StepLimit:
    """One provider-call count shared by every copy of a limited client."""

    def __init__(self, remaining):
        self.remaining = remaining

    def take(self):
        if not self.remaining:
            raise RunStopped("Budget exhausted (--max-steps)")
        self.remaining -= 1


class LimitedClient(Client):
    """Include summaries, context retries and skill subagents in the call limit."""

    def __init__(self, provider, steps):
        super().__init__(provider, timeout=300)
        # run_subagent copies this client to apply a subagent's provider
        # settings; the copy keeps drawing from the same count.
        self.limit = _StepLimit(steps)

    def complete(self, messages, tools, sink):
        self.limit.take()
        return super().complete(messages, tools, sink)


def supervise(run, provider, job):
    workspace = run / "workspace"
    skills = load_skills(workspace)
    if not job["shell"]:
        skills = without_shell(skills)
    prompt = system_prompt(skills, workspace) + (
        "\nUnattended run. Work only in the assigned repository. "
        "Use ask to report a blocker if additional permission is needed."
    )
    if "delivery_branch" in job:
        prompt += (
            f" Commit your changes, tests and documentation on {job['delivery_branch']} "
            "before finishing. Only the committed files will be checked independently."
        )
    if not job["shell"]:
        prompt += " Shell commands are disabled."
    session = Session(workspace, prompt=prompt)
    with tempfile.TemporaryDirectory(dir=run) as temp, (run / "run.log").open("w") as log, \
            redirect_stdout(log), redirect_stderr(log):
        env = dict(environment(temp), GIT_AUTHOR_NAME="Foo AI", GIT_COMMITTER_NAME="Foo AI",
                   GIT_AUTHOR_EMAIL="foo@localhost", GIT_COMMITTER_EMAIL="foo@localhost")
        tools = WorkspaceTools(workspace, lambda _: job["shell"], skills=skills,
                               decisions=session.decisions, shell_env=env)
        agent = Agent(provider, session, tools, LimitedClient(provider, job["steps"]),
                      CliSink(False, True), job["steps"], subagents=job["subagents"])
        try:
            run_until(agent, job["prompt"], job["check"], job["seconds"])
        except ChatError as exc:
            print(exc, file=sys.stderr)
            if str(exc) == "Budget exhausted (--max-seconds)":
                raise Deadline(str(exc)) from exc
            raise ValueError(f"{str(exc).removeprefix('Blocked: ')}, see {run / 'run.log'}") from exc
        print("Check passed")


class Deadline(BaseException):
    pass


def expired(*_):
    raise Deadline("wall clock budget exhausted")


def subagent_record(subagents):
    """The launch file's ``[subagents]`` settings as ``run.json`` records them."""
    return {
        name: {key: value for key, value in
               (("reasoning_effort", item.reasoning_effort), ("max_steps", item.max_steps))
               if value is not None}
        for name, item in sorted(subagents.items())
    }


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
    parser = argparse.ArgumentParser(prog="python -m foo_ai.supervisor", allow_abbrev=False, epilog=WARNING)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--runs", type=Path, default=Path.home() / "FooRuns")
    parser.add_argument("--name", help="task name for the run directory, run-<name>-001")
    parser.add_argument("--task", type=Path, required=True, help="text file containing the goal")
    parser.add_argument("--until", required=True, help="shell check in the private workspace")
    parser.add_argument("--acceptance", type=Path, help="independent shell script or directory with check.sh")
    parser.add_argument("--max-steps", type=int)
    parser.add_argument("--max-seconds", type=int, default=DEFAULT_MAX_SECONDS)
    parser.add_argument("--no-shell", action="store_true", help="deny model shell commands")
    parser.add_argument("--launch", type=Path)
    parser.add_argument("--provider")
    args = parser.parse_args(argv)
    try:
        print(WARNING, file=sys.stderr)
        prompt = args.task.expanduser().read_text(encoding="utf-8").strip()
        if not prompt or not args.until.strip():
            raise ValueError("task and check must be nonblank")
        config = load_config(args.provider, directory=_cli_dir(), launch_file=args.launch)
        steps = config.max_steps if args.max_steps is None else args.max_steps
        if steps <= 0 or args.max_seconds <= 0:
            raise ValueError("budgets must be positive")
        provider = config.provider
        job = dict(prompt=prompt, shell=not args.no_shell, check=args.until, steps=steps, seconds=args.max_seconds,
                   model=provider.model, vision=provider.vision, context_window=provider.context_window,
                   subagents=config.subagents)
        started = time.monotonic()
        run, metadata = prepare(args.repo.expanduser().resolve(), args.runs.expanduser().resolve(), args.name)
        record = run / "run.json"
        metadata.update({key: value for key, value in job.items() if key != "subagents"},
                        provider=provider.name, status="started", tested=False,
                        local="pending", acceptance="not requested")
        if job["subagents"]:
            metadata["subagents"] = subagent_record(job["subagents"])
        previous = signal.signal(signal.SIGALRM, expired)
        try:
            if args.acceptance:
                metadata["acceptance"] = "pending"
                metadata["acceptance_sha256"] = snapshot(args.acceptance, run)
                job["delivery_branch"] = metadata["branch"]
            record.write_text(json.dumps(metadata, indent=2) + "\n")
            # run_until owns SIGALRM during dispatch. Verification gets the remainder.
            end = time.monotonic() + args.max_seconds
            metadata["local"] = "failed"
            supervise(run, provider, job)
            metadata["local"] = "passed"
            if args.acceptance:
                remaining = end - time.monotonic()
                if remaining <= 0:
                    raise Deadline("wall clock budget exhausted")
                signal.setitimer(signal.ITIMER_REAL, remaining)
                with (run / "verify.log").open("wb") as log:
                    export(run, metadata, log)
                    metadata["acceptance"] = "running"
                    verify(run, metadata, log)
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
