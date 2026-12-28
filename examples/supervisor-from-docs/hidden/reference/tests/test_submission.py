import subprocess
import sys
import unittest


class Check(unittest.TestCase):
    def test_bad_arguments(self):
        result = subprocess.run([sys.executable, "-m", "foo_ai.supervisor.verify"], capture_output=True)
        self.assertEqual(result.returncode, 2)
