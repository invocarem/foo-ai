import unittest
from solution import solve


class Checks(unittest.TestCase):
    def test_value(self):
        self.assertEqual(solve(5), 6)

    def test_arithmetic(self):
        self.assertEqual(solve(5) + 1, 7)
