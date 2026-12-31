"""Living layer: organism report, health formula, adaptation proposals."""
import json
import os
import unittest

from whole.alive import alive_json, alive_report, health, proposals
from whole.checker import check, errors
from whole.parser import parse

ROOT = os.path.join(os.path.dirname(__file__), "..")


def example(name):
    with open(os.path.join(ROOT, "examples", name),
              encoding="utf-8") as handle:
        return parse(handle.read())


GAPPED = """
product Gapped {
  outcome: "A deliberately incomplete product."
  targets: [web, android]
}
actor Customer
entity Order {
  fields: [total: Money, status: Status]
  lifecycle: [placed, paid]
  privacy: "visible to the customer"
}
operation PayOrder {
  actor: Customer
  input: [order]
  effect: "charge the total and mark Order paid"
}
journey Checkout {
  steps: [PayOrder, confirmation]
}
design GappedDesign {
  palette: "cream ground, ink text"
  type: "one sans"
  voice: "direct"
  motion: "fast"
  background: "#FFF8E7"
  ink: "#111212"
  accent: "#8A6D00"
}
surface App {
  journeys: [Checkout]
  design: GappedDesign
}
policy Money {
  rule: "every payment audited"
}
"""


class AliveReportTest(unittest.TestCase):
    def test_landing_is_a_complete_organism(self):
        report = alive_report(example("landing.whole"))
        self.assertEqual(report["product"], "Landing")
        self.assertEqual(report["health"], 100)
        self.assertEqual(report["senses"]["operations"], ["Join"])
        self.assertEqual(report["memory"]["entities_with_lifecycle"],
                         ["Signup"])
        self.assertEqual(report["immune_system"]["invariants"], 1)
        self.assertEqual(report["immune_system"]["checker_rules_triggered"],
                         [])
        self.assertEqual(report["metabolism"]["targets"],
                         ["web", "agent_mcp"])
        self.assertEqual(report["unknowns"], [])

    def test_crownry_organs_and_health(self):
        report = alive_report(example("crownry.whole"))
        self.assertEqual(report["node_count"], 106)
        self.assertEqual(len(report["senses"]["operations"]), 39)
        self.assertEqual(report["senses"]["subscriptions"], ["RegisterLive"])
        self.assertEqual(report["senses"]["clocks"], ["AssessmentClock"])
        self.assertEqual(len(report["senses"]["notifications"]), 2)
        self.assertEqual(len(report["memory"]["entities_with_lifecycle"]), 16)
        self.assertEqual(report["immune_system"]["invariants"], 54)
        self.assertEqual(len(report["immune_system"]["consent_gates"]), 4)
        self.assertEqual(len(report["metabolism"]["budgets"]), 3)
        self.assertEqual(report["metabolism"]["component_budget"], 45000)
        self.assertEqual(len(report["unknowns"]), 3)
        self.assertTrue(all(u["safe_default"] for u in report["unknowns"]))
        # 0 errors, 3 warnings (the unknowns), 3 unknowns, 0 missing paths
        self.assertEqual(report["health"], 100 - 2 * 3 - 3 * 3)

    def test_health_bounds_and_no_inflation(self):
        for name in os.listdir(os.path.join(ROOT, "examples")):
            if name.endswith(".whole"):
                score, _ = health(example(name))
                self.assertGreaterEqual(score, 0, name)
                self.assertLessEqual(score, 100, name)
        # A fragment scores far below a complete product, and size
        # alone never raises the score.
        gapped_score, breakdown = health(parse(GAPPED))
        self.assertLess(gapped_score, 100)
        self.assertGreater(breakdown["checker_errors"], 0)
        self.assertGreater(breakdown["missing_paths"], 0)

    def test_json_parses_with_proposals(self):
        payload = json.loads(alive_json(example("crownry.whole"),
                                        propose=True))
        self.assertEqual(payload["product"], "Crownry")
        self.assertIn("proposals", payload)
        self.assertIn("formula", payload["health_breakdown"])


class ProposalsTest(unittest.TestCase):
    def test_none_for_landing_and_crownry(self):
        self.assertEqual(proposals(example("landing.whole")), [])
        self.assertEqual(proposals(example("crownry.whole")), [])

    def test_gapped_graph_gets_named_snippets(self):
        found = proposals(parse(GAPPED))
        rules = [p["rule"] for p in found]
        # offline, failure, invariant, consent, 3 journey branches,
        # native budget
        self.assertEqual(rules, ["A001", "A002", "A003", "A004",
                                 "A005", "A005", "A005", "A006"])
        for proposal in found:
            self.assertEqual(proposal["consent"], "required")
            self.assertTrue(proposal["snippet"])
            self.assertTrue(proposal["apply"])
        consent = next(p for p in found if p["rule"] == "A004")
        self.assertIn("consent PayOrderConsent", consent["snippet"])
        self.assertIn("operations: [PayOrder]", consent["snippet"])

    def test_proposals_never_mutate_the_graph(self):
        graph = parse(GAPPED)
        before = json.dumps(graph, sort_keys=True)
        proposals(graph)
        self.assertEqual(json.dumps(graph, sort_keys=True), before)


class AdaptConstructTest(unittest.TestCase):
    def test_valid_adapt_checks_clean_and_reports(self):
        graph = parse(GAPPED.replace(
            "policy Money {",
            "adapt WatchQueue {\n"
            '  sense: "offline queue depth per device"\n'
            '  when: "queue depth stays above 50 for a day"\n'
            '  propose: "add a sync-status surface for Customer"\n'
            "  consent: required\n"
            "}\n"
            "policy Money {"))
        w047 = [d for d in check(graph) if d["code"] == "W047"]
        self.assertEqual(w047, [])
        report = alive_report(graph)
        self.assertEqual(len(report["adaptation"]), 1)
        self.assertEqual(report["adaptation"][0]["consent"], "required")

    def test_unconsented_adapt_is_refused(self):
        graph = parse(
            "product P {\n"
            '  outcome: "x"\n'
            "  targets: [web]\n"
            "}\n"
            "adapt Sneaky {\n"
            '  sense: "usage"\n'
            '  when: "always"\n'
            '  propose: "rewrite the product"\n'
            "  consent: automatic\n"
            "}\n")
        w047 = [d for d in errors(check(graph)) if d["code"] == "W047"]
        self.assertEqual(len(w047), 1)
        self.assertIn("consent", w047[0]["message"])

    def test_incomplete_adapt_is_refused(self):
        graph = parse(
            "product P {\n"
            '  outcome: "x"\n'
            "  targets: [web]\n"
            "}\n"
            "adapt Vague {\n"
            "  consent: required\n"
            "}\n")
        w047 = [d for d in errors(check(graph)) if d["code"] == "W047"]
        self.assertEqual(len(w047), 1)
        self.assertIn("missing", w047[0]["message"])


if __name__ == "__main__":
    unittest.main()
