"""Public smoke tests. Execute from the rebuild project root."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class Contract(unittest.TestCase):
    def setUp(self):
        runs = tempfile.TemporaryDirectory()
        self.addCleanup(runs.cleanup)
        self.root = Path(runs.name)
        self.env = dict(os.environ, DRAGONSCALE_RUNS=runs.name,
                        FOO_AI_BIN=str(Path("examples/foo-ai").resolve()))
        self.env.pop("DEMO_STALL", None)

    def cli(self, *args):
        return subprocess.run([sys.executable, "-BS", "-m", "bench.run", "--scenario",
                               "increment", "--label", "trial", *args], env=self.env,
                              capture_output=True, text=True, timeout=12)

    def test_prebuilt(self):
        result = self.cli("--prebuilt", "examples/good")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["score"], 100)
        report = json.loads((self.root / "trial/report.json").read_text())
        self.assertEqual(report["verdict"]["result"], "PASS")
        self.assertIsNone(report["dispatch"])

    def test_runner(self):
        result = self.cli("--runner", "foo-ai")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads((self.root / "trial/report.json").read_text())
        self.assertEqual(report["score"]["total"], 80)
        self.assertEqual(report["tokens"]["in"], 19)

    def test_refusal(self):
        path = self.root / "trial/sandbox"
        path.mkdir(parents=True)
        (path / "keep").write_text("evidence")
        self.assertEqual(self.cli("--prebuilt", str(path)).returncode, 1)
        self.assertEqual((path / "keep").read_text(), "evidence")
