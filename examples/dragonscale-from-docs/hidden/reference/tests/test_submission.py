import unittest
from bench.run import USAGE


class Usage(unittest.TestCase):
    def test_ignore_echo(self):
        self.assertIsNone(USAGE.fullmatch("echo context 10/20 · usage total 10 1"))

    def test_child(self):
        match = USAGE.fullmatch("[explore] context 10/20 · usage total 10 1")
        self.assertEqual(match.groups(), ("10", "1"))
