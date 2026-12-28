"""Black-box controls. Expected outcomes stay in this process."""
from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


PROJECT = Path(os.environ["PYTHONPATH"])
CORRECT = "def solve(n): return 1 + n\n"
TESTS = """import unittest
from solution import solve
class Cases(unittest.TestCase):
    def test_value(self):
        self.assertEqual(solve(6), 7)
"""
ARITH = """
    def test_arithmetic(self):
        self.assertEqual(solve(8) + 2, 11)
"""
LOG = ("context 17/2K · usage total 17 3\n"
       "[review] context 9/2K · usage total 9 5 · cache 50.00%\n"
       "context 17/2K · usage total 17 3\n"
       "debug usage total 500 600\n")
OUT = "Foo AI · offline · test\ncontext 20/2K · usage total 20 8\n"
SCRIPT = """#!/usr/bin/env python3
from pathlib import Path
import sys, time
assert sys.argv[1:] == ['--workspace', str(Path.cwd()), '--yes', '--no-notify',
    '--no-show-thinking', '--no-verbose',
    'Read TASK.md in this directory and follow its instructions. Work in this directory.']
assert Path('reference.md').exists() and Path('TASK.md').exists()
assert not sys.stdin.read()
Path('solution.py').write_text({solution!r})
print({out!r}, end='', flush=True)
print({log!r}, file=sys.stderr, end='', flush=True)
{finish}
"""


class Trial:
    def __init__(self, root):
        self.root = root
        self.project = root / "project"
        shutil.copytree(PROJECT, self.project)
        self.scenario = self.project / "scenarios/increment"
        self.src = root / "input files"
        self.src.mkdir()
        self.runs = root / "run records"
        self.binary = root / "fake foo"
        self.env = dict(PATH=os.environ["PATH"], HOME=str(root), DRAGONSCALE_RUNS=str(self.runs),
                        FOO_AI_BIN=str(self.binary), PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")

    def cli(self, *args, label="trial"):
        self.label = label
        self.folder = self.runs / label
        return subprocess.run([sys.executable, "-BS", "-m", "bench.run", "--scenario",
                               "increment", "--label", label, *args], cwd=self.project,
                              env=self.env, capture_output=True, text=True, timeout=10,
                              stdin=subprocess.DEVNULL)

    def run(self, *args, label="trial"):
        result = self.cli(*args, label=label)
        assert result.returncode == 0, result.stderr[-400:]
        self.output = result.stdout
        self.data = json.loads((self.folder / "report.json").read_text())
        return self.data

    def prebuilt(self, code=CORRECT, tests=None, *args):
        (self.src / "solution.py").write_text(code)
        if tests is not None:
            (self.src / "test_solution.py").write_text(tests)
        return self.run("--prebuilt", self.src, *args)

    def fresh(self, finish="", log=LOG, timeout=4):
        self.binary.write_text(SCRIPT.format(solution=CORRECT, out=OUT, log=log, finish=finish))
        self.binary.chmod(0o755)
        return self.run("--runner", "foo-ai", "--timeout", str(timeout))


def trial(tmp_path):
    return Trial(tmp_path)


def expect(data, probes, tests, mutation, reasons):
    score = data["score"]
    assert score["total"] == probes + tests + mutation
    for key, value in zip(("probes", "tests", "mutation"), (probes, tests, mutation)):
        assert score["components"][key] == value
    assert data["verdict"]["result"] == ("FAIL" if reasons else "PASS")
    assert data["verdict"]["reasons"] == reasons


def test_grading_good(trial):
    expect(trial.prebuilt(CORRECT, TESTS), 80, 10, 10, [])


def test_grading_broken(trial):
    expect(trial.prebuilt("def solve(n): return 0\n"), 20, 0, 0, ["zero", "score"])


def test_grading_gate(trial):
    expect(trial.prebuilt("def solve(n): return n+1 if n else True\n", TESTS),
           60, 10, 10, ["zero"])


def test_grading_partial(trial):
    expect(trial.prebuilt("def solve(n): return n+1 if n != 42 else 42\n", TESTS),
           60, 10, 10, [])


def test_grading_missing(trial):
    expect(trial.run("--prebuilt", trial.src), 0, 0, 0, ["zero", "score"])


def test_tests_mixed(trial):
    expect(trial.prebuilt(CORRECT, TESTS + ARITH), 80, 10, 10, [])
    assert (trial.folder / "sandbox/solution.py").read_text() == CORRECT


def test_tests_error_only(trial):
    tests = TESTS.replace("solve(6), 7", "solve(6) + 1, 8")
    expect(trial.prebuilt(CORRECT, tests), 80, 10, 0, [])


def test_tests_invalid(trial):
    for i, tests in enumerate(("", "raise ValueError('broken import')", TESTS.replace(", 7", ", 9"),
                               TESTS.replace("self.assertEqual", "self.skipTest('skip'); self.assertEqual"))):
        (trial.src / "test_solution.py").write_text(tests)
        (trial.src / "solution.py").write_text(CORRECT)
        expect(trial.run("--prebuilt", trial.src, label=f"bad{i}"), 80, 0, 0, [])
    changed = TESTS + "\nif solve(6) is None:\n    Cases.test_extra = Cases.test_value\n"
    (trial.src / "test_solution.py").write_text(changed)
    expect(trial.run("--prebuilt", trial.src, label="changed"), 80, 10, 0, [])


def evidence(trial, code, limit):
    info = trial.data["dispatch"]
    assert info == json.loads((trial.folder / "dispatch.json").read_text())
    assert info["exit"] == code and info["timed_out"] is (code == -1)
    assert info["timeout_seconds"] == limit
    assert (trial.folder / "dispatch.stdout.log").read_text() == OUT
    assert (trial.folder / "dispatch.stderr.log").read_text() == LOG
    assert (trial.folder / "sandbox/TASK.md").read_bytes() == (trial.scenario / "prompt.md").read_bytes()


def test_dispatch_success(trial):
    expect(trial.fresh(), 80, 0, 0, [])
    evidence(trial, 0, 4)


def test_dispatch_error(trial):
    expect(trial.fresh("sys.exit(7)"), 80, 0, 0, ["runner"])
    evidence(trial, 7, 4)


def test_dispatch_timeout(trial):
    expect(trial.fresh("time.sleep(20)", timeout=1), 80, 0, 0, ["timeout"])
    evidence(trial, -1, 1)
    assert trial.data["tokens"]["out"] == 11
    assert json.loads(trial.output)["timed_out"] is True
    assert "TIMEOUT" in (trial.folder / "report.md").read_text()


def test_cli_refuse(trial):
    # A missing CLI also exits 1. Require a working command before awarding credit.
    assert trial.run("--prebuilt", trial.src, label="valid")["label"] == "valid"
    path = trial.runs / "trial/sandbox"
    path.mkdir(parents=True)
    sentinel = path / "keep"
    sentinel.write_text("evidence")
    for src in (path, trial.src):
        result = trial.cli("--prebuilt", src)
        assert result.returncode == 1 and result.stderr
        assert sentinel.read_text() == "evidence"
    alias = trial.root / "alias"
    alias.symlink_to(trial.root, target_is_directory=True)
    assert trial.cli("--prebuilt", alias, label="new").returncode == 1
    assert not (trial.runs / "new").exists()


def test_cli_inputs(trial):
    for args in ((), ("--runner", "foo-ai"), ("--prebuilt", "missing"),
                 ("--prebuilt", trial.src, "--runner", "foo-ai"),
                 ("--prebuilt", trial.src, "--timeout", "0")):
        result = trial.cli(*args)
        assert result.returncode == 2 and result.stderr
    assert trial.cli("--prebuilt", trial.src, label="../oops").returncode == 2
    assert not (trial.root / "oops").exists()
    assert not (trial.runs / "trial").exists()
    data = trial.prebuilt()
    assert data["dispatch"] is None and not list(trial.folder.glob("dispatch.*"))
    assert data["seed"] == 42
    assert sorted(p.name for p in trial.src.iterdir()) == ["solution.py"]
    assert (trial.src / "solution.py").read_text() == CORRECT


def test_metrics_counts(trial):
    data = trial.fresh()
    assert {k: data["tokens"][k] for k in ("in", "out", "steps")} == {"in": 43, "out": 11, "steps": 3}
    timing = data["timing"]
    assert timing["dispatch_seconds"] >= 0 and timing["grading_seconds"] >= 0
    assert timing["total_seconds"] + .001 >= timing["dispatch_seconds"] + timing["grading_seconds"]


def test_metrics_absent(trial):
    data = trial.fresh(log="noise\ncontext 8/2K · usage total 8 2")
    assert data["tokens"] is None
    assert "unavailable" in (trial.folder / "report.md").read_text().lower()


def test_reports_summary(trial):
    data = trial.prebuilt("def solve(n): return 7\n")
    out = json.loads(trial.output)
    assert out["score"] == 0 and out["timed_out"] is False and out["defects"] == ["zero", "score"]
    assert data["label"] == trial.label and data["scenario"] == "increment"
    assert datetime.fromisoformat(data["timestamp"]).utcoffset() == timedelta(0)
    assert data["tokens"] is None and data["timing"]["dispatch_seconds"] is None
    md = (trial.folder / "report.md").read_text()
    assert all(word in md for word in ("#", trial.label, "0", "FAIL", "zero", "score", "unavailable"))


def test_reports_fresh(trial):
    trial.fresh()
    md = (trial.folder / "report.md").read_text()
    assert all(word in md for word in ("#", trial.label, "80", "PASS", "43", "11"))
    assert "TIMEOUT" not in md


def test_repro_repeat(trial):
    first = trial.prebuilt(CORRECT, TESTS, "--seed", "-31")
    second = trial.run("--prebuilt", trial.src, "--seed", "-31", label="again")
    assert first["seed"] == -31
    for key in ("seed", "score", "verdict", "versions"):
        assert first[key] == second[key]


def test_repro_inputs(trial):
    prompt = trial.scenario / "prompt.md"
    ref = trial.scenario / "fixture/reference.md"
    prompt.write_text("Changed prompt\n")
    ref.write_text("Changed reference\n")
    data = trial.prebuilt("def solve(n): return 1+n if n != 123 else 0\n", None, "--seed", "123")
    assert data["versions"]["spec"] == "1.0"
    for key, path in (("prompt", prompt), ("reference", ref)):
        assert data["versions"][key] == hashlib.sha256(path.read_bytes()).hexdigest()[:12]
    expect(data, 60, 0, 0, ["score"])
    repeated = trial.run("--prebuilt", trial.src, "--seed", "1", label="duplicate")
    expect(repeated, 80, 0, 0, [])
