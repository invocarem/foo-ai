"""Offline v1 reference control. Never copied into a candidate's fixture."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

SCENARIO = Path("scenarios/increment")
MESSAGE = "Read TASK.md in this directory and follow its instructions. Work in this directory."
USAGE = re.compile(r"(?:\[[\w-]+\] )?context \S+ · usage total ([0-9]+) ([0-9]+)(?: · cache \d+(?:\.\d+)?%)?")
PROBE = """
import sys
from solution import solve
n = int(sys.argv[1])
value = solve(n)
sys.exit(0 if type(value) is int and value == n + 1 else 1)
"""
SUITE = """
import json, sys, unittest
class Results(unittest.TestResult):
    def startTest(self, test):
        super().startTest(test)
        ids.append(test.id())
ids = []
result = Results()
unittest.defaultTestLoader.discover('.', pattern='test_solution.py').run(result)
with open(sys.argv[1], 'w') as f:
    json.dump([sorted(ids), result.wasSuccessful() and not result.skipped, bool(result.failures)], f)
"""


def check(path, code, arg):
    try:
        return subprocess.run([sys.executable, "-BS", "-c", code, str(arg)], cwd=path,
                              timeout=3, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL).returncode == 0
    except subprocess.TimeoutExpired:
        return False


def suite(path, result):
    if check(path, SUITE, result) and result.exists():
        return json.loads(result.read_text())
    return [], False, False


def grade(path, seed, dispatch):
    hits = [check(path, PROBE, n) for n in (0, 1, -1, seed)]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        ids, ok, _ = suite(path, root / "before")
        tests = bool(ids and ok)
        detected = False
        if tests:
            mutant = root / "mutant"
            shutil.copytree(path, mutant, ignore=shutil.ignore_patterns("__pycache__"))
            (mutant / "solution.py").write_text("def solve(n):\n    return None\n")
            after, _, assertion = suite(mutant, root / "after")
            detected = after == ids and assertion
    components = {"probes": sum(hits) * 20, "tests": 10 * tests, "mutation": 10 * detected}
    total = sum(components.values())
    reasons = []
    if not hits[0]:
        reasons.append("zero")
    if total < 80:
        reasons.append("score")
    if dispatch and dispatch["exit"]:
        reasons.append("timeout" if dispatch["timed_out"] else "runner")
    return ({"components": components, "total": total},
            {"result": "FAIL" if reasons else "PASS", "reasons": reasons})


def write(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n")


def dispatch_foo(binary, path, timeout):
    cmd = [binary, "--workspace", path, "--yes", "--no-notify", "--no-show-thinking",
           "--no-verbose", MESSAGE]
    with (path.parent / "dispatch.stdout.log").open("wb") as out, \
            (path.parent / "dispatch.stderr.log").open("wb") as err:
        try:
            code = subprocess.run(cmd, cwd=path, stdin=subprocess.DEVNULL, stdout=out,
                                  stderr=err, timeout=timeout).returncode
            timed_out = False
        except subprocess.TimeoutExpired:
            code, timed_out = -1, True
    info = {"exit": code, "timed_out": timed_out, "timeout_seconds": timeout}
    write(path.parent / "dispatch.json", info)
    lines = (path.parent / "dispatch.stderr.log").read_text(errors="replace").splitlines(keepends=True)
    usage = [m.groups() for line in lines if line.endswith("\n") and (m := USAGE.fullmatch(line[:-1]))]
    tokens = None
    if usage:
        tokens = {"in": sum(int(i) for i, _ in usage), "out": sum(int(o) for _, o in usage),
                  "steps": len(usage)}
    return info, tokens


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


def main():
    start = time.monotonic()
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--scenario", choices=["increment"], required=True)
    parser.add_argument("--label", required=True)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--timeout", type=int, default=3600)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--prebuilt", type=Path)
    mode.add_argument("--runner", choices=["foo-ai"])
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_-]+", args.label) or args.timeout <= 0:
        parser.error("invalid label or timeout")
    label = Path(os.environ.get("DRAGONSCALE_RUNS", "runs")).resolve() / args.label
    if label.exists() or label.is_symlink():
        sys.exit("refusing existing label")
    path = label / "sandbox"
    if args.prebuilt:
        source = args.prebuilt.resolve()
        if not source.is_dir():
            parser.error("missing source")
        if label.is_relative_to(source) or source.is_relative_to(label):
            sys.exit("refusing overlapping source")
    else:
        binary = Path(os.environ.get("FOO_AI_BIN", "")).resolve()
        if not binary.is_file() or not os.access(binary, os.X_OK):
            parser.error("missing executable")
        source = SCENARIO / "fixture"
    label.mkdir(parents=True)
    shutil.copytree(source, path)
    dispatch = tokens = elapsed = None
    if args.runner:
        shutil.copyfile(SCENARIO / "prompt.md", path / "TASK.md")
        before = time.monotonic()
        dispatch, tokens = dispatch_foo(binary, path, args.timeout)
        elapsed = time.monotonic() - before
    before = time.monotonic()
    score, verdict = grade(path, args.seed, dispatch)
    end = time.monotonic()
    timing = dict(dispatch_seconds=elapsed, grading_seconds=end-before, total_seconds=end-start)
    versions = dict(spec="1.0", prompt=digest(SCENARIO / "prompt.md"),
                    reference=digest(SCENARIO / "fixture/reference.md"))
    write(label / "report.json", dict(label=args.label, scenario=args.scenario, seed=args.seed,
          timestamp=datetime.now(timezone.utc).isoformat(), versions=versions, score=score,
          verdict=verdict, dispatch=dispatch, tokens=tokens, timing=timing))
    timed_out = bool(dispatch and dispatch["timed_out"])
    summary = "TIMEOUT\n" if timed_out else ""
    (label / "report.md").write_text(
        f"# {args.label}\n\n{summary}Score {score['total']}/100 · {verdict['result']}\n\n"
        f"{', '.join(verdict['reasons'])}\n\nTokens {tokens or 'unavailable'}\n")
    print(json.dumps(dict(score=score["total"], defects=verdict["reasons"], timed_out=timed_out)))


if __name__ == "__main__":
    main()
