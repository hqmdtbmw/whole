import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole.parser import parse
from whole.checker import check, errors

ROOT = os.path.join(os.path.dirname(__file__), "..")

# A minimal whole product that checks with no diagnostics at all, so each
# test can append one fragment and attribute the new diagnostic to it.
BASE = """
product Shop {
  outcome: "customers book haircuts"
  targets: [web]
}
actor Customer
actor Barber
actor Owner extends Barber
entity Booking {
  fields: [customer, slot, status]
  lifecycle: [requested, confirmed, cancelled]
  invariant: "no overlaps"
  privacy: "customer and barber only"
}
operation Book {
  actor: Customer
  input: [slot]
  effect: "create Booking with status confirmed"
  failure: "SlotTaken: offer nearest free slots"
}
journey BookFlow {
  steps: [choose_slot, Book, confirmation]
  empty: "offer tomorrow"
  error: "keep the booking, offer retry"
  offline: "queue and reconcile"
}
design ShopDesign {
  palette: "warm cream ground, ink text, one blue accent"
  type: "one strong grotesque, one readable sans"
  voice: "direct and warm"
  motion: "fast and physical"
  background: "#FFFFFF"
  ink: "#111111"
  accent: "#0055CC"
}
surface CustomerApp {
  journeys: [BookFlow]
  design: ShopDesign
  actors: [Customer]
}
policy Money {
  rule: "every payment audited; idempotent charges"
}
"""


def load(name):
    with open(os.path.join(ROOT, "examples", name), encoding="utf-8") as f:
        return parse(f.read())


def diags_for(extra="", base=BASE):
    return check(parse(base + extra))


def by_code(diags, code, severity=None):
    return [d for d in diags if d["code"] == code
            and (severity is None or d["severity"] == severity)]


class TestExamplesStillHold(unittest.TestCase):
    def test_barbershop_zero_errors(self):
        diags = check(load("barbershop.whole"))
        self.assertEqual(errors(diags), [])
        # the open unknown is a warning, and warnings carry repairs too
        self.assertTrue(by_code(diags, "W007", "warning"))
        for d in diags:
            self.assertEqual(
                set(d), {"code", "severity", "node", "line",
                         "message", "impact", "repair"})
            self.assertTrue(d["impact"] and d["repair"])

    def test_broken_still_refused_with_superset(self):
        codes = {d["code"] for d in errors(check(load("broken.whole")))}
        self.assertTrue(
            {"W001", "W002", "W003", "W004", "W005", "W006", "W008"} <= codes)

    def test_base_is_clean(self):
        self.assertEqual(diags_for(), [])


class TestConsentW009(unittest.TestCase):
    def test_consent_missing_fields_is_error(self):
        diags = diags_for("consent PaymentConsent {\n  actor: Customer\n}\n")
        found = by_code(diags, "W009", "error")
        self.assertTrue(found)
        self.assertIn("operations/scope", found[0]["message"])
        self.assertIn("limits/rule", found[0]["message"])

    def test_consent_undeclared_actor_and_operation(self):
        diags = diags_for(
            "consent C {\n"
            "  actor: Ghost\n"
            "  operations: [Teleport]\n"
            "  limits: \"up to the locked price\"\n"
            "}\n")
        messages = " ".join(d["message"] for d in by_code(diags, "W009", "error"))
        self.assertIn("Ghost", messages)
        self.assertIn("Teleport", messages)

    def test_complete_consent_is_clean(self):
        diags = diags_for(
            "consent C {\n"
            "  actor: Customer\n"
            "  operations: [Book]\n"
            "  limits: \"revocable anytime\"\n"
            "}\n")
        self.assertEqual(by_code(diags, "W009"), [])

    def test_money_without_consent_is_warning(self):
        diags = diags_for(
            "operation Pay {\n"
            "  actor: Customer\n"
            "  input: [booking]\n"
            "  effect: \"charge the locked price\"\n"
            "  failure: \"offer retry or cash\"\n"
            "}\n")
        self.assertTrue(by_code(diags, "W009", "warning"))
        self.assertEqual(errors(diags), [])


class TestWorkflowW010(unittest.TestCase):
    def test_workflow_missing_trigger_and_steps_is_error(self):
        diags = diags_for("workflow Reminder {\n  failure: \"log it\"\n}\n")
        self.assertTrue(by_code(diags, "W010", "error"))

    def test_workflow_bad_pascal_step_is_error(self):
        diags = diags_for(
            "workflow Reminder {\n"
            "  trigger: \"booking confirmed\"\n"
            "  steps: [Book, TeleportCustomer]\n"
            "  failure: \"log and alert owner\"\n"
            "  retry: \"twice with backoff\"\n"
            "  compensation: \"release the slot\"\n"
            "}\n")
        found = by_code(diags, "W010", "error")
        self.assertTrue(any("TeleportCustomer" in d["message"] for d in found))

    def test_workflow_cadence_counts_as_trigger(self):
        diags = diags_for(
            "workflow W {\n"
            "  cadence: \"every Monday morning\"\n"
            "  steps: [count_shelves, Book]\n"
            "  failure: \"log and alert owner\"\n"
            "  retry: \"next morning\"\n"
            "  compensation: \"none needed, counts are read-only\"\n"
            "}\n")
        self.assertEqual(by_code(diags, "W010"), [])

    def test_workflow_no_failure_path_is_error_partial_is_warning(self):
        none_declared = diags_for(
            "workflow W {\n  trigger: \"x\"\n  steps: [Book]\n}\n")
        self.assertTrue(by_code(none_declared, "W010", "error"))
        partial = diags_for(
            "workflow W {\n"
            "  trigger: \"x\"\n  steps: [Book]\n"
            "  failure: \"log and alert owner\"\n"
            "}\n")
        self.assertTrue(by_code(partial, "W010", "warning"))
        self.assertEqual(errors(partial), [])


class TestBudgetW011(unittest.TestCase):
    def test_budget_missing_limit_is_error(self):
        diags = diags_for("budget Size {\n  metric: \"install size\"\n}\n")
        self.assertTrue(by_code(diags, "W011", "error"))

    def test_budget_non_numeric_limit_is_warning(self):
        diags = diags_for(
            "budget Size {\n"
            "  metric: \"install size\"\n"
            "  limit: \"keep it small\"\n"
            "}\n")
        self.assertTrue(by_code(diags, "W011", "warning"))
        self.assertEqual(errors(diags), [])

    def test_native_targets_without_budget_is_warning(self):
        base = BASE.replace("targets: [web]", "targets: [web, ios, android]")
        diags = diags_for(base=base)
        self.assertTrue(by_code(diags, "W011", "warning"))
        self.assertEqual(errors(diags), [])
        with_budget = diags_for(
            "budget Size {\n  metric: \"install size\"\n  limit: \"50MB\"\n}\n",
            base=base)
        self.assertEqual(by_code(with_budget, "W011"), [])


class TestReferencesW012(unittest.TestCase):
    def test_effect_create_undeclared_entity_is_error(self):
        diags = diags_for(
            "operation Launch {\n"
            "  actor: Customer\n"
            "  input: [slot]\n"
            "  effect: \"create Spaceship and move Booking to confirmed\"\n"
            "  failure: \"explain\"\n"
            "}\n")
        found = by_code(diags, "W012", "error")
        self.assertTrue(any("Spaceship" in d["message"] for d in found))

    def test_journey_pascal_step_unresolved_is_error_lowercase_ok(self):
        diags = diags_for(
            "journey Weird {\n"
            "  steps: [choose_slot, FlyToMoon, confirmation]\n"
            "  empty: \"x\"\n  error: \"x\"\n  offline: \"x\"\n"
            "}\n")
        found = by_code(diags, "W012", "error")
        self.assertTrue(any("FlyToMoon" in d["message"] for d in found))
        self.assertFalse(any("choose_slot" in d["message"] for d in found))

    def test_entity_field_capitalized_undeclared_is_warning(self):
        diags = diags_for(
            "entity Note {\n"
            "  fields: [text, Spaceship]\n"
            "  lifecycle: [draft, sent]\n"
            "  invariant: \"text is never empty\"\n"
            "  privacy: \"author only\"\n"
            "}\n")
        self.assertTrue(by_code(diags, "W012", "warning"))
        self.assertEqual(errors(diags), [])

    def test_surface_actors_validated_and_coverage_warned(self):
        unknown_actor = diags_for(
            "surface GhostApp {\n"
            "  journeys: [BookFlow]\n"
            "  design: ShopDesign\n"
            "  actors: [Ghost]\n"
            "}\n")
        self.assertTrue(by_code(unknown_actor, "W012", "error"))

        # BookFlow runs Book (actor Customer); a Barber-only surface
        # offering it is a coverage warning, not an error.
        wrong_actor = diags_for(
            "surface BarberApp {\n"
            "  journeys: [BookFlow]\n"
            "  design: ShopDesign\n"
            "  actors: [Barber]\n"
            "}\n")
        self.assertTrue(by_code(wrong_actor, "W012", "warning"))
        self.assertEqual(errors(wrong_actor), [])


class TestDesignW013(unittest.TestCase):
    def test_contrast_failure_is_error_with_ratio(self):
        diags = diags_for(
            "design Pale {\n"
            "  palette: \"pale on paler\"\n"
            "  type: \"one grotesque\"\n"
            "  voice: \"direct\"\n"
            "  motion: \"fast\"\n"
            "  background: \"#FFFFFF\"\n"
            "  ink: \"#EEEEEE\"\n"
            "  accent: \"#0055CC\"\n"
            "}\n")
        found = by_code(diags, "W013", "error")
        self.assertTrue(found)
        self.assertIn(":1", found[0]["message"])
        self.assertIn("4.5:1", found[0]["message"])

    def test_slop_phrasing_is_warning(self):
        diags = diags_for(
            "design Slop {\n"
            "  palette: \"purple gradient with glassmorphism cards\"\n"
            "  type: \"Inter everywhere\"\n"
            "  voice: \"direct\"\n"
            "  motion: \"fast\"\n"
            "  background: \"#FFFFFF\"\n"
            "  ink: \"#111111\"\n"
            "  accent: \"#0055CC\"\n"
            "}\n")
        found = by_code(diags, "W013", "warning")
        self.assertGreaterEqual(len(found), 3)
        self.assertEqual(errors(diags), [])

    def test_missing_tokens_and_weak_accent_are_warnings(self):
        no_tokens = diags_for(
            "design Bare {\n"
            "  palette: \"cream and ink\"\n"
            "  type: \"one grotesque\"\n"
            "  voice: \"direct\"\n"
            "  motion: \"fast\"\n"
            "}\n")
        self.assertTrue(by_code(no_tokens, "W013", "warning"))
        self.assertEqual(errors(no_tokens), [])

        weak_accent = diags_for(
            "design Sunny {\n"
            "  palette: \"cream, ink, yellow\"\n"
            "  type: \"one grotesque\"\n"
            "  voice: \"direct\"\n"
            "  motion: \"fast\"\n"
            "  background: \"#EEE2B2\"\n"
            "  ink: \"#111212\"\n"
            "  accent: \"#F5C518\"\n"
            "}\n")
        self.assertTrue(by_code(weak_accent, "W013", "warning"))
        self.assertEqual(errors(weak_accent), [])


class TestExtendsW014(unittest.TestCase):
    def test_extends_undeclared_is_error(self):
        diags = diags_for("actor Manager extends Ghost\n")
        self.assertTrue(by_code(diags, "W014", "error"))

    def test_extends_cycle_is_error(self):
        diags = diags_for("actor A extends B\nactor B extends A\n")
        found = by_code(diags, "W014", "error")
        self.assertEqual(len(found), 1)
        self.assertIn("cycle", found[0]["message"])

    def test_extends_self_cycle_is_error(self):
        diags = diags_for("actor Loop extends Loop\n")
        self.assertTrue(by_code(diags, "W014", "error"))


class TestIntegrationLogicW015(unittest.TestCase):
    def test_integration_missing_core_is_error_failure_is_warning(self):
        diags = diags_for("integration Payments {\n  purpose: \"take money\"\n}\n")
        self.assertTrue(by_code(diags, "W015", "error"))
        self.assertTrue(by_code(diags, "W015", "warning"))

        complete = diags_for(
            "integration Payments {\n"
            "  provider: \"Paystack\"\n"
            "  operations: [charge, refund]\n"
            "  failure: \"timeout after 10s, queue and retry\"\n"
            "}\n")
        self.assertEqual(by_code(complete, "W015"), [])

    def test_logic_missing_input_output_is_warning(self):
        diags = diags_for("logic Pricing {\n  rule: \"locked at confirmation\"\n}\n")
        self.assertTrue(by_code(diags, "W015", "warning"))
        self.assertEqual(errors(diags), [])


if __name__ == "__main__":
    unittest.main()
