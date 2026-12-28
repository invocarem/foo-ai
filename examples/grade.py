"""Run the local, read-only tests against the delivered package in an offline sandbox."""

from contextlib import ExitStack
import inspect
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import traceback

ROOT = Path(__file__).parent
NAME = (ROOT / "name").read_text()
PACKAGE, COUNT, COMMITS = {
    "foo-from-docs": ("foo_ai", 41, 1),
    "dragonscale-from-docs": ("bench", 19, 2),
    "supervisor-from-docs": ("foo_ai", 8, 2),
}[NAME]


def hidden(project):
    os.environ["PYTHONPATH"] = str(project)
    module = runpy.run_path(str(ROOT / "checks.py"))
    tests = {key: fn for key, fn in module.items() if key.startswith("test_")}
    if len(tests) != COUNT:
        sys.exit(f"Expected {COUNT} independent checks, found {len(tests)}")
    passed = 0
    for name, test in tests.items():
        try:
            with ExitStack() as stack:
                tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
                args = {}
                for arg in inspect.signature(test).parameters:
                    if arg == "foo":
                        args[arg] = stack.enter_context(module["foo"](tmp))
                    elif arg == "trial":
                        args[arg] = module["trial"](tmp)
                    elif arg == "tmp_path":
                        args[arg] = tmp
                test(**args)
        except Exception:
            print("FAIL", name, flush=True)
            traceback.print_exc()
        else:
            print("PASS", name, flush=True)
            passed += 1
    print(f"Independent controls passed: {passed}/{COUNT}", flush=True)
    return passed


def suite(project, pattern):
    code = """
import sys, unittest
tests = unittest.defaultTestLoader.discover('tests', pattern=sys.argv[1])
result = unittest.TextTestRunner().run(tests)
sys.exit(0 if result.testsRun and result.wasSuccessful() and not result.skipped else 1)
"""
    return subprocess.run([sys.executable, "-BS", "-c", code, pattern],
                          cwd=project, timeout=120).returncode == 0


def grade():
    commits = subprocess.check_output(["git", "rev-list", "--first-parent", "HEAD"], text=True).splitlines()
    if len(commits) <= COMMITS:
        sys.exit(f"Expected {COMMITS} work commits after the starter.")
    subprocess.run(["git", "diff", "--exit-code", commits[-1], "HEAD", "--", "docs", "examples",
                    "scenarios", "skills", "reference.md", "tests/test_contract.py", "TASK.md",
                    ".gitignore"], check=True)
    with tempfile.TemporaryDirectory() as temp:
        project = Path(temp) / "submission"
        shutil.copytree(ROOT / "fixture", project)
        package = Path(PACKAGE)
        if package.is_symlink() or any(path.is_symlink() for path in package.rglob("*")):
            sys.exit("Package symlinks are not accepted.")
        shutil.copytree(package, project / PACKAGE)
        independent = hidden(project)
        public = suite(project, "test_contract.py")
        submitted = True
        if NAME != "foo-from-docs":
            shutil.copyfile("tests/test_submission.py", project / "tests/test_submission.py")
            submitted = suite(project, "test_submission.py")
        ok = independent == COUNT and public and submitted
        if NAME == "dragonscale-from-docs":
            score = independent * 5 + 3 * submitted + 2
            print(f"Score: {score}/100")
        elif NAME == "foo-from-docs":
            print(f"Score: {round(90 * independent / COUNT, 2) + 10 * public}/100")
        print(f"{NAME} {'PASS' if ok else 'FAIL'}", flush=True)
        return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(grade())
