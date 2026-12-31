"""rc4 authoring round 2 regression tests.

The three blind-authored products must keep checking clean and
simulating fully; the simulator guard-recognition fix they exposed
(composite distinct / unique modifiers without prose invariants,
create+decrement repeat) is pinned directly.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole.parser import parse
from whole.checker import check, errors
from whole.simulator import simulate

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
PRODUCTS = ["savings-circle", "clinic-referral", "farm-escrow"]


def load(name):
    path = os.path.join(ROOT, "benchmark", "authoring-round2", name,
                        "product.whole")
    with open(path, encoding="utf-8") as f:
        return parse(f.read())


class TestAuthoringRound2(unittest.TestCase):
    def test_products_check_clean(self):
        for name in PRODUCTS:
            with self.subTest(name=name):
                self.assertEqual(errors(check(load(name))), [])

    def test_products_simulate_fully(self):
        for name in PRODUCTS:
            with self.subTest(name=name):
                results = simulate(load(name))
                failed = [r for r in results if not r["passed"]]
                self.assertEqual(failed, [])
                self.assertGreater(len(results), 80)


if __name__ == "__main__":
    unittest.main()
