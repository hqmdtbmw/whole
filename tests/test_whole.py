import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole.parser import parse, ParseError
from whole.checker import check, errors
from whole.generator import web_app, manifests
from whole.simulator import simulate

ROOT = os.path.join(os.path.dirname(__file__), "..")


def load(name):
    with open(os.path.join(ROOT, "examples", name), encoding="utf-8") as f:
        return parse(f.read())


class TestWhole(unittest.TestCase):
    def test_barbershop_parses_and_checks_clean(self):
        graph = load("barbershop.whole")
        self.assertGreaterEqual(len(graph["nodes"]), 12)
        self.assertEqual(errors(check(graph)), [])

    def test_unknown_is_warning_not_error(self):
        diags = check(load("barbershop.whole"))
        self.assertTrue(any(d["code"] == "W007" and d["severity"] == "warning"
                            for d in diags))

    def test_broken_fragment_is_refused(self):
        diags = check(load("broken.whole"))
        codes = {d["code"] for d in errors(diags)}
        # missing targets, entity scope, operation scope, journey branches,
        # design decisions, money policy, unknown references
        self.assertTrue({"W001", "W002", "W003", "W004", "W005", "W006", "W008"} <= codes)
        for d in diags:
            self.assertTrue(d["impact"] and d["repair"])

    def test_web_app_generated_with_states(self):
        html = web_app(load("barbershop.whole"))
        for needle in ("Barbershop", "Book haircut", "No bookings yet",
                       "never double-booked", "offline", "Audit log"):
            self.assertIn(needle, html)

    def test_operations_become_agent_tools(self):
        m = manifests(load("barbershop.whole"))
        names = {t["name"] for t in m["mcp_tools"]}
        self.assertEqual(names, {"BookHaircut", "CancelBooking", "Pay"})
        self.assertEqual(len(m["api"]), 3)

    def test_simulation_twin_passes(self):
        results = simulate(load("barbershop.whole"))
        self.assertTrue(results and all(r["passed"] for r in results),
                        results)

    def test_parse_error_is_structured(self):
        with self.assertRaises(ParseError):
            parse("banana Split {\n}\n")


if __name__ == "__main__":
    unittest.main()
