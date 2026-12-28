import io
from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import patch


class ControlTests(unittest.TestCase):
    def test_setup_failure_shows_temporary_log(self):
        def blocked():
            folder = Path(sys.argv[sys.argv.index("--runs") + 1]) / "run-test"
            folder.mkdir()
            (folder / "prepare.log").write_text("git: bundle failed\n")
            return 1

        examples = Path(__file__).resolve().parents[1] / "examples"
        with patch.object(sys, "path", [str(examples), *sys.path]), \
             patch.object(sys, "argv", ["control.py", "supervisor-from-docs"]), \
             patch("sys.stderr", new_callable=io.StringIO) as errors:
            control = runpy.run_path(str(examples / "control.py"))
            with patch.object(control["run"], "main", blocked):
                self.assertEqual(control["main"](), 1)
            self.assertIn("git: bundle failed", errors.getvalue())

            with patch.object(control["run"], "main", return_value=1):
                self.assertEqual(control["main"](), 1)
