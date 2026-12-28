"""Exercise a from-docs task offline with a scripted, known submission."""

import argparse
import base64
import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
from unittest.mock import patch

import run
from foo_ai.client import Completion


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", choices=run.TASKS)
    parser.add_argument("--defect", action="store_true", help="plant a stale DragonScale prompt hash")
    args = parser.parse_args()
    if args.defect and args.task != "dragonscale-from-docs":
        parser.error("--defect applies to dragonscale-from-docs")
    solution = io.BytesIO()
    with tarfile.open(fileobj=solution, mode="w:gz") as archive:
        if args.task == "foo-from-docs":
            for pattern in ("foo_ai/*.py", "foo_ai/skills/*/SKILL.md"):
                for path in sorted(run.FOO.glob(pattern)):
                    archive.add(path, path.relative_to(run.FOO))
        else:
            root = run.HERE / args.task / "hidden/reference"
            for path in sorted(root.rglob("*.py")):
                archive.add(path, path.relative_to(root))
    commands = ["test ! -e /app/foo_ai && test ! -e /acceptance && test ! -e hidden && "
                "test ! -e bench && test ! -e foo_ai && touch /tmp/ready"]
    encoded = base64.b64encode(solution.getvalue()).decode()
    for offset in range(0, len(encoded), 90000):
        commands.append(f"echo {encoded[offset:offset+90000]} >> /tmp/answer")
    commands.append("set -e\ntest -e /tmp/ready\nbase64 -d /tmp/answer | tar xz")
    if args.defect:
        commands[-1] += """\nsed -i 's@prompt=digest(SCENARIO / "prompt.md")@prompt="stale"@' bench/run.py"""
    commands[-1] += "\ngit add bench 2>/dev/null || git add foo_ai\ngit commit -qm implementation"
    if args.task != "foo-from-docs":
        commands[-1] += "\ngit add tests/test_submission.py && git commit -qm tests"
    replies = [Completion(tool_calls=[{
        "id": str(i), "type": "function",
        "function": {"name": "shell", "arguments": json.dumps({"command": command})},
    } for i, command in enumerate(commands)]), Completion(content="JOB COMPLETE")]
    with tempfile.TemporaryDirectory() as runs, patch.object(
        sys, "argv", ["run.py", args.task, "--runs", runs, "--max-seconds", "180"]
    ), patch.object(run.supervisor.Client, "complete", side_effect=replies):
        result = run.main()
        folder, = Path(runs).iterdir()
        record = json.loads((folder / "run.json").read_text())
        if record["local"] != "passed":
            sys.exit((folder / "run.log").read_text())
        log = (folder / "verify.log").read_text()
        print(log)
        if args.defect:
            return 0 if (result == 1 and not record["tested"] and
                         "FAIL test_repro_inputs" in log and "18/19" in log) else 1
        return 0 if result == 0 and record["tested"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
