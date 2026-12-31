"""Whole v1.0.0-rc1 lane 1: bounded invariants compose with the
simulator (CROWNRY-GAPS gap 1), registry contract kinds (gap 9).

Gap 1 regression: examples/crownry.whole declares the four bounded
clauses that v0.9 had to remove (Cohort enrolled_count<=capacity,
ModuleProgress lessons_attended<=lessons_total, Enrollment
fee_paid<=fee_due, ShopPartner filled_slots<=placement_slots) and
simulates fully green, because synthetic seeding derives the cap
from the counter plus declared increment volume and a refused
create no longer poisons unrelated scenarios. Enforcement is not
weakened: a genuinely impossible bound still refuses.
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole.parser import parse, by_kind
from whole.checker import check, errors
from whole.simulator import simulate
from whole.query import composite_clauses
from whole.registry import publish_local, expand_use, verify_module

ROOT = os.path.join(os.path.dirname(__file__), "..")
CROWNRY = os.path.join(ROOT, "examples", "crownry.whole")


def scenario(results, name):
    for result in results:
        if result["scenario"] == name:
            return result
    raise AssertionError(f"scenario {name!r} not in "
                         f"{[r['scenario'] for r in results]}")


def source(body, steps):
    """Minimal check-clean graph around entity/operation blocks."""
    return f"""
product Fixture {{
  outcome: "Fixture product for bounded-invariant simulation."
  targets: [web, agent_mcp]
}}

actor Admin

{body}

journey Main {{
  steps: [{steps}]
  empty: "nothing yet: create the first record"
  error: "refused: show the guard and the next step"
  offline: "queue on device and confirm on reconnect"
}}

design FixtureDesign {{
  palette: "white ground, ink text, one green accent; bright"
  type: "serif headings, sans body"
  voice: "direct and exact"
  motion: "gentle and physical"
  background: "#FFFFFF"
  ink: "#111111"
  accent: "#1F7A44"
  font: "Georgia, serif"
}}

surface FixtureApp {{
  journeys: [Main]
  design: FixtureDesign
  actors: [Admin]
}}

policy Money {{
  rule: "every payment audited with reference and actor; idempotent by reference"
}}
"""


def simulate_source(text):
    graph = parse(text)
    assert errors(check(graph)) == [], check(graph)
    return simulate(graph)


class TestCrownryBoundedClausesRestored(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(CROWNRY, encoding="utf-8") as f:
            cls.graph = parse(f.read())
        cls.results = simulate(cls.graph)

    def test_four_bounded_clauses_declared(self):
        bounded = {}
        for entity in by_kind(self.graph, "entity"):
            bounded[entity["name"]] = {
                clause["expression"]
                for clause in composite_clauses(entity)
                if clause["kind"] == "quantity"}
        self.assertIn("enrolled_count <= capacity", bounded["Cohort"])
        self.assertIn("lessons_attended <= lessons_total",
                      bounded["ModuleProgress"])
        self.assertIn("fee_paid <= fee_due", bounded["Enrollment"])
        self.assertIn("filled_slots <= placement_slots",
                      bounded["ShopPartner"])
        # The two clauses that already survived in v0.9 stay declared.
        self.assertIn("active_trainees <= max_trainees",
                      bounded["InstructorProfile"])
        self.assertIn("booked_seats <= seats",
                      bounded["TrainingSession"])

    def test_check_zero_errors_and_simulate_fully_green(self):
        self.assertEqual(errors(check(self.graph)), [])
        self.assertEqual(len(self.results), 185)
        self.assertEqual(
            [r for r in self.results if not r["passed"]], [])

    def test_increment_into_each_restored_cap_passes(self):
        # Each of these failed in v0.9 with the clause declared:
        # the synthetic counter was seeded already at the cap.
        for name in (
                "EnrollTrainee creates Enrollment",
                "EnrollTrainee increments Cohort.enrolled_count",
                "EnrollTrainee different enrollment_reference allowed",
                "RecordLessonProgress increments "
                "ModuleProgress.lessons_attended",
                "PayTrainingFee creates FeePayment",
                "PayTrainingFee increments Enrollment.fee_paid",
                "PayTrainingFee different payment_reference allowed",
                "StartPlacement increments ShopPartner.filled_slots",
                "WithdrawEnrollment decrements Cohort.enrolled_count",
                "RefundTrainingFee decrements Enrollment.fee_paid"):
            self.assertTrue(scenario(self.results, name)["passed"], name)


class TestBoundedSeeding(unittest.TestCase):
    def test_money_pair_headroom_covers_guard_reexecutions(self):
        # PayFee re-executes for different-key and cancel-frees
        # scenarios: three increments of the synthetic amount (100)
        # against a counter seeded at 100. The derived cap must
        # cover all of them, not just the first.
        results = simulate_source(source("""
entity Account {
  fields: [account_code: Text unique, fee_due: Money, fee_paid: Money, status: Status]
  lifecycle: [open, settled, cancelled]
  invariant: "account_code is unique for every account"
  invariant: "fee_paid never goes below zero"
  invariant: "composite: bounded fee_paid <= fee_due"
  privacy: "visible to Admin"
}
entity Receipt {
  fields: [receipt_code: Text unique, account: Account, amount: Money, status: Status]
  lifecycle: [confirmed, void]
  invariant: "receipt_code is unique for every receipt"
  privacy: "visible to Admin"
}
operation OpenAccount {
  actor: Admin
  input: [account_code: Text, fee_due: Money, fee_paid: Money]
  effect: "create Account with status open"
  failure: "DuplicateAccount: open the existing account"
  offline: "queue and confirm on reconnect"
}
operation PayFee {
  actor: Admin
  input: [receipt_code: Text, account: Account, amount: Money, account_code: Text]
  effect: "create Receipt with status confirmed; increment Account.fee_paid by amount where account_code = account_code"
  failure: "PaymentFailed: balance unchanged, offer retry"
  offline: "never charge offline; queue the intent"
}
""", "OpenAccount, PayFee"))
        self.assertEqual([r for r in results if not r["passed"]], [])
        for name in ("PayFee creates Receipt",
                     "PayFee increments Account.fee_paid",
                     "PayFee different receipt_code allowed",
                     "cancel-like transition frees Receipt guard"):
            self.assertTrue(scenario(results, name)["passed"], name)

    def test_adjacent_slot_reexecution_counts_in_volume(self):
        # CreateSession re-executes four times successfully (main,
        # different-key, adjacent-slot, cancel-frees), incrementing
        # Room.booked each time. Seeding must budget all four.
        results = simulate_source(source("""
entity Room {
  fields: [room_code: Text unique, capacity: Quantity, booked: Quantity, status: Status]
  lifecycle: [open, closed]
  invariant: "room_code is unique for every room"
  invariant: "composite: bounded booked <= capacity"
  privacy: "visible to Admin"
}
entity Session {
  fields: [session_code: Text unique, instructor: Text, slot: TimeRange, room_code: Text, status: Status]
  lifecycle: [scheduled, completed, cancelled]
  invariant: "session_code is unique for every session"
  invariant: "no two scheduled sessions overlap for one instructor"
  invariant: "composite: distinct [session_code]; disjoint slot for instructor"
  privacy: "visible to Admin"
}
operation OpenRoom {
  actor: Admin
  input: [room_code: Text, capacity: Quantity, booked: Quantity]
  effect: "create Room with status open"
  failure: "DuplicateRoom: open the existing room"
  offline: "queue and confirm on reconnect"
}
operation ScheduleSession {
  actor: Admin
  input: [session_code: Text, instructor: Text, slot: TimeRange, room_code: Text]
  effect: "create Session with status scheduled; increment Room.booked by 1 where room_code = room_code"
  failure: "SlotTaken: offer the nearest free slot"
  offline: "hold the slot on device, confirm on reconnect"
}
""", "OpenRoom, ScheduleSession"))
        self.assertEqual([r for r in results if not r["passed"]], [])
        for name in ("ScheduleSession creates Session",
                     "ScheduleSession increments Room.booked",
                     "ScheduleSession different session_code allowed",
                     "ScheduleSession adjacent slot allowed",
                     "cancel-like transition frees Session guard"):
            self.assertTrue(scenario(results, name)["passed"], name)

    def test_strict_and_reversed_bounded_forms_seed(self):
        results = simulate_source(source("""
entity Shelf {
  fields: [shelf_code: Text unique, capacity: Quantity, filled: Quantity, status: Status]
  lifecycle: [open, closed]
  invariant: "shelf_code is unique for every shelf"
  invariant: "composite: bounded filled < capacity"
  privacy: "visible to Admin"
}
entity Crate {
  fields: [crate_code: Text unique, capacity: Quantity, filled: Quantity, status: Status]
  lifecycle: [open, closed]
  invariant: "crate_code is unique for every crate"
  invariant: "composite: bounded capacity >= filled"
  privacy: "visible to Admin"
}
operation OpenShelf {
  actor: Admin
  input: [shelf_code: Text, capacity: Quantity, filled: Quantity]
  effect: "create Shelf with status open"
  failure: "DuplicateShelf: open the existing shelf"
  offline: "queue and confirm on reconnect"
}
operation FillShelf {
  actor: Admin
  input: [shelf: Shelf, shelf_code: Text]
  effect: "increment Shelf.filled by 1 where shelf_code = shelf_code"
  failure: "ShelfFull: use the next shelf"
  offline: "queue and confirm on reconnect"
}
operation OpenCrate {
  actor: Admin
  input: [crate_code: Text, capacity: Quantity, filled: Quantity]
  effect: "create Crate with status open"
  failure: "DuplicateCrate: open the existing crate"
  offline: "queue and confirm on reconnect"
}
operation FillCrate {
  actor: Admin
  input: [crate: Crate, crate_code: Text]
  effect: "increment Crate.filled by 1 where crate_code = crate_code"
  failure: "CrateFull: use the next crate"
  offline: "queue and confirm on reconnect"
}
""", "OpenShelf, FillShelf, OpenCrate, FillCrate"))
        self.assertEqual([r for r in results if not r["passed"]], [])

    def test_literal_ceiling_seeds_counter_below_it(self):
        results = simulate_source(source("""
entity Score {
  fields: [score_code: Text unique, points: Quantity, status: Status]
  lifecycle: [open, closed]
  invariant: "score_code is unique for every score"
  invariant: "composite: bounded points <= 10"
  privacy: "visible to Admin"
}
operation OpenScore {
  actor: Admin
  input: [score_code: Text, points: Quantity]
  effect: "create Score with status open"
  failure: "DuplicateScore: open the existing score"
  offline: "queue and confirm on reconnect"
}
operation AddPoint {
  actor: Admin
  input: [score: Score, score_code: Text]
  effect: "increment Score.points by 1 where score_code = score_code"
  failure: "ScoreFull: the cap stands"
  offline: "queue and confirm on reconnect"
}
""", "OpenScore, AddPoint"))
        self.assertEqual([r for r in results if not r["passed"]], [])

    def test_genuine_overflow_still_refused(self):
        # Seeding must not mask a real violation: no seed value can
        # make +999 fit under a literal cap of 10.
        results = simulate_source(source("""
entity Score {
  fields: [score_code: Text unique, points: Quantity, status: Status]
  lifecycle: [open, closed]
  invariant: "score_code is unique for every score"
  invariant: "composite: bounded points <= 10"
  privacy: "visible to Admin"
}
operation OpenScore {
  actor: Admin
  input: [score_code: Text, points: Quantity]
  effect: "create Score with status open"
  failure: "DuplicateScore: open the existing score"
  offline: "queue and confirm on reconnect"
}
operation AddMany {
  actor: Admin
  input: [score: Score, score_code: Text]
  effect: "increment Score.points by 999 where score_code = score_code"
  failure: "ScoreFull: the cap stands"
  offline: "queue and confirm on reconnect"
}
""", "OpenScore, AddMany"))
        refused = scenario(results, "AddMany increments Score.points")
        self.assertFalse(refused["passed"])
        self.assertIn("points <= 10", refused["detail"])


class TestGuardFailureDoesNotPoison(unittest.TestCase):
    def test_refused_create_does_not_block_unrelated_scenarios(self):
        # The cohort cap is deliberately impossible (literal 0), so
        # EnrollTrainee is refused and no Enrollment is created.
        # Payment and withdrawal scenarios must still be judged on
        # their own guards instead of failing "no Enrollment record".
        results = simulate_source(source("""
entity Cohort {
  fields: [cohort_code: Text unique, enrolled_count: Quantity, status: Status]
  lifecycle: [enrolling, completed, cancelled]
  invariant: "cohort_code is unique for every cohort"
  invariant: "composite: bounded enrolled_count <= 0"
  privacy: "visible to Admin"
}
entity Enrollment {
  fields: [enrollment_reference: Text unique, cohort: Cohort, fee_due: Money, fee_paid: Money, status: Status]
  lifecycle: [enrolled, completed, withdrawn]
  invariant: "enrollment_reference is unique for every enrollment"
  invariant: "fee_paid never goes below zero"
  invariant: "composite: bounded fee_paid <= fee_due"
  privacy: "visible to Admin"
}
entity Receipt {
  fields: [receipt_code: Text unique, enrollment: Enrollment, amount: Money, status: Status]
  lifecycle: [confirmed, void]
  invariant: "receipt_code is unique for every receipt"
  privacy: "visible to Admin"
}
operation CreateCohort {
  actor: Admin
  input: [cohort_code: Text, enrolled_count: Quantity]
  effect: "create Cohort with status enrolling"
  failure: "DuplicateCohort: open the existing cohort"
  offline: "queue and confirm on reconnect"
}
operation EnrollTrainee {
  actor: Admin
  input: [enrollment_reference: Text, cohort: Cohort, fee_due: Money, fee_paid: Money, cohort_code: Text]
  effect: "create Enrollment with status enrolled; increment Cohort.enrolled_count by 1 where cohort_code = cohort_code"
  failure: "CohortFull: offer the waitlist"
  offline: "queue and confirm on reconnect"
}
operation PayFee {
  actor: Admin
  input: [receipt_code: Text, enrollment: Enrollment, amount: Money, enrollment_reference: Text]
  effect: "create Receipt with status confirmed; increment Enrollment.fee_paid by amount where enrollment_reference = enrollment_reference"
  failure: "PaymentFailed: balance unchanged, offer retry"
  offline: "never charge offline; queue the intent"
}
operation WithdrawEnrollment {
  actor: Admin
  input: [enrollment: Enrollment, enrollment_reference: Text]
  effect: "move Enrollment to withdrawn where enrollment_reference = enrollment_reference"
  failure: "AlreadyWithdrawn: the withdrawal stands"
  offline: "queue and confirm on reconnect"
}
""", "CreateCohort, EnrollTrainee, PayFee, WithdrawEnrollment"))
        # Enforcement retained: the impossible cap still refuses.
        self.assertFalse(
            scenario(results, "EnrollTrainee creates Enrollment")["passed"])
        self.assertFalse(scenario(
            results,
            "EnrollTrainee increments Cohort.enrolled_count")["passed"])
        # No poisoning: unrelated scenarios pass on their own guards.
        for name in ("PayFee creates Receipt",
                     "PayFee increments Enrollment.fee_paid",
                     "WithdrawEnrollment moves Enrollment to withdrawn"):
            self.assertTrue(scenario(results, name)["passed"], name)


class TestRegistryContractKinds(unittest.TestCase):
    """Gap 9: fragments may carry view/notification/subscription/
    clock/algorithm kinds through publish, verify and expansion."""

    def test_fragment_with_read_realtime_kinds_publishes_and_expands(self):
        fragment = """
entity Widget {
  fields: [widget_code: Text unique, name: Text, status: Status]
  lifecycle: [active, retired]
  invariant: "widget_code is unique for every widget"
  privacy: "visible to Admin"
}
operation MakeWidget {
  actor: Admin
  input: [widget_code: Text, name: Text]
  effect: "create Widget with status active"
  failure: "DuplicateWidget: open the existing widget"
  offline: "queue and confirm on reconnect"
}
view WidgetBoard {
  entity: Widget
  filter: "status = active"
  group_by: [status]
  aggregate: ["count as widgets"]
  sort: ["widgets desc"]
  actor: Admin
  empty: "no widgets yet"
}
notification WidgetMade {
  actor: Admin
  channel: email
  consent: "opted in"
  operation: MakeWidget
  subject: "Widget made"
  template: "Hi {name}, widget made."
}
subscription WidgetLive {
  actor: Admin
  channel: widgets
  empty: "no widgets yet"
  entity: Widget
  events: [created]
}
clock WidgetClock {
  duration: "45m"
  expiry: TimeUp
}
algorithm WidgetPairing {
  input: [widgets]
  output: [pairs]
  contract: [deterministic, no_rematch]
  complexity: "O(n^2)"
  implementation: swiss
}
"""
        manifest = {
            "name": "widgetboard", "version": "1.0.0",
            "description": "gap 9 probe", "author": "test",
            "license": "MIT", "schema": "whole-capability/1",
            "dependencies": [],
            "contracts": {
                "provides": {
                    "entities": ["Widget"],
                    "operations": ["MakeWidget"],
                    "views": ["WidgetBoard"],
                    "notifications": ["WidgetMade"],
                    "subscriptions": ["WidgetLive"],
                    "clocks": ["WidgetClock"],
                    "algorithms": ["WidgetPairing"],
                },
                "requires": {"actors": ["Admin"]},
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            module_dir = os.path.join(tmp, "mod")
            registry_dir = os.path.join(tmp, "registry")
            os.makedirs(module_dir)
            os.makedirs(registry_dir)
            with open(os.path.join(module_dir, "fragment.whole"),
                      "w", encoding="utf-8") as f:
                f.write(fragment)
            with open(os.path.join(module_dir, "manifest.json"),
                      "w", encoding="utf-8") as f:
                json.dump(manifest, f)
            published = publish_local(module_dir, registry_dir)
            self.assertEqual(published["evidence"]["checker"]["errors"], 0)
            self.assertTrue(verify_module(
                "widgetboard", registry_dir=registry_dir)["ok"])
            host = source("", "MakeWidget").replace(
                "actor Admin", "actor Admin\n\nuse widgetboard")
            expanded = expand_use(host, registry_dir)
            for declaration in ("view WidgetBoard",
                                "notification WidgetMade",
                                "subscription WidgetLive",
                                "clock WidgetClock",
                                "algorithm WidgetPairing"):
                self.assertIn(declaration, expanded)
            graph = parse(expanded)
            self.assertEqual(errors(check(graph)), [])
            results = simulate(graph)
            self.assertEqual(
                [r for r in results if not r["passed"]], [])


if __name__ == "__main__":
    unittest.main()
