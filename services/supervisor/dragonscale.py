"""Grade a delivered checkout using a snapshot of an external DragonScale repo."""

import json
from pathlib import Path
import re
import shutil
import sys
import tarfile
import tempfile

from .workspace import execute, git, initialize


def check_scenario(scenario):
    if not re.fullmatch("[a-zA-Z0-9_-]+", scenario):
        raise ValueError("expected a scenario name")
    return scenario


def snapshot(repo, scenario, python, run, record):
    scenario = check_scenario(scenario)
    repo = repo.expanduser().resolve()
    if python is None:
        venv = repo / ".venv/bin/python"
        python = venv if venv.is_file() else Path(sys.executable)
    revision = git(repo, "rev-parse", "--verify", "HEAD^{commit}")
    checks = run / "acceptance"
    checks.mkdir()
    with (checks / "grader.tar").open("wb") as archive, (run / "prepare.log").open("ab") as log:
        execute(repo, ["git", "archive", revision, "LICENSE", "bench", "scenarios/" + scenario],
                log, archive)
    # Preserve a virtual environment's interpreter symlink.
    record["dragonscale"] = dict(revision=revision, scenario=scenario,
                                 python=str(python.expanduser().absolute()))


def prepare(run, record, *, use_fixture, docs=None):
    """Pin the fixture and grader together, optionally replacing the specification."""
    config = record["dragonscale"]
    scenario = config["scenario"]
    with tempfile.TemporaryDirectory(dir=run) as temp:
        root = Path(temp)
        with tarfile.open(run / "acceptance/grader.tar") as archive:
            archive.extractall(root, filter="data")
        source = root / "scenarios" / scenario
        if record["task"] is None:
            record["task"] = (source / "prompt.md").read_text().strip()
        if not use_fixture:
            return
        workspace = run / "workspace"
        (source / "fixture").rename(workspace)
        if docs is not None:
            target = workspace / "docs"
            for path in target.rglob("*.md"):
                relative = path.relative_to(target)
                if not (docs / relative).is_file():
                    raise ValueError(f"missing delivered specification: docs/{relative}")
            shutil.rmtree(target)
            shutil.copytree(docs, target)
        if scenario == "vision-diagram":
            # Match bench.run's default seed and layout.
            with (run / "prepare.log").open("ab") as log, (workspace / "diagram.png").open("wb") as out:
                execute(root, [config["python"], "-c",
                               "import sys; from bench.diagram import render; "
                               "sys.stdout.buffer.write(render(42, 0))"], log, out)
    branch = "foo/" + run.name
    initialize(workspace, branch)
    git(workspace, "add", "-f", ".")
    git(workspace, "-c", "user.name=Supervisor", "-c", "user.email=supervisor@localhost",
        "commit", "-qm", f"DragonScale {scenario} fixture at {config['revision']}")
    if docs is not None:
        record["rebuild"]["docs_tree"] = git(workspace, "rev-parse", "HEAD:docs")
    record.update(source=f"scenarios/{scenario}/fixture", branch=branch,
                  base=git(workspace, "rev-parse", "HEAD"))


def grade(checkout, checks, record, log, env, timeout):
    config = record["dragonscale"]
    if "rebuild" in record and git(checkout, "rev-parse", "HEAD:docs") != record["rebuild"]["docs_tree"]:
        raise ValueError("rebuild changed the delivered documentation")
    with tarfile.open(checks / "grader.tar") as archive:
        archive.extractall(checks, filter="data")
    env["DRAGONSCALE_RUNS"] = str(checks / "runs")
    execute(checks, [config["python"], "-m", "bench.run", "--scenario", config["scenario"],
                     "--label", "delivery", "--prebuilt", str(checkout)],
            log, log, timeout, env=env)
    result = checks / "runs" / "delivery" / "report.json"
    saved = Path(log.name).with_suffix(".dragonscale.json")
    shutil.copyfile(result, saved)
    report = json.loads(saved.read_text())
    verdict = report["verdict"]["result"]
    config.update(verdict=verdict, score=report.get("score", {}).get("total"))
    if verdict != "PASS":
        raise ValueError(f"DragonScale verdict {verdict}, see {saved}")
