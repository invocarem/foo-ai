"""Prepare a private Git repository without shared refs or hard links."""

import os
from pathlib import Path
import subprocess
import tempfile

from . import proc


def environment(temp):
    return dict(PATH=os.defpath, HOME=str(temp), TMPDIR=str(temp), LANG="C.UTF-8",
                GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
                GIT_NO_REPLACE_OBJECTS="1", GIT_TERMINAL_PROMPT="0")


def execute(directory, args, log, output=subprocess.PIPE, timeout=None, *, env=None):
    result = proc.run(args, cwd=directory, env=env or environment(Path(log.name).parent),
                      stdout=output, stderr=log, timeout=timeout)
    if result.returncode:
        raise ValueError(f"{args[0]} exited {result.returncode}, see {log.name}")
    if result.stdout is not None:
        return result.stdout.decode("utf-8", "replace").rstrip()


def git(directory, *args):
    result = proc.run(
        ["git", "-C", directory, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        env={"PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
             "GIT_TERMINAL_PROMPT": "0", "GIT_NO_REPLACE_OBJECTS": "1"},
    )
    if result.returncode:
        raise ValueError(result.stderr.strip())
    return result.stdout.strip()


def prepare(root, run, record):
    base = git(root, "rev-parse", "--verify", "HEAD^{commit}")
    object_format = git(root, "rev-parse", "--show-object-format")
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
    record.update(source=str(root), base=base, branch=branch)

