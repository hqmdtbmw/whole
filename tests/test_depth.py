import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole.depth import (BudgetTracker, check_depth_invariants,
                         check_transition, legal_transition, match_where,
                         parse_where, required_fields, run_workflow,
                         select_target, strip_where)
from whole.parser import parse
from whole.typed import parse_effects

GRAPH = parse("""
product Shop {
  outcome: "Sell goods and keep the books balanced."
  targets: [web, server]
}
actor Customer
actor Owner
entity Item {
  fields: [sku: Text unique required, stock: Quantity, price: Money]
  lifecycle: [active, discontinued]
  invariant: "stock never goes below zero"
  privacy: "owner only"
}
entity Account {
  fields: [owner: Text required, credits: Money, debits: Money, balance: Money, total: Money, amount: Money]
  lifecycle: [open, frozen, closed]
  invariant: "balance equals credits minus debits"
  invariant: "sum of amount equals total"
  privacy: "owner only"
}
entity Booking {
  fields: [customer, barber, slot, status]
  lifecycle: [requested, confirmed, completed, cancelled, no_show]
  invariant: "no two confirmed bookings overlap for one barber"
  privacy: "customer and owner"
}
operation SellItem {
  actor: Customer
  input: [sku, quantity]
  effect: "decrement Item.stock by quantity where sku = sku"
  failure: "OutOfStock: offer a substitute"
}
operation RefundBooking {
  actor: Owner
  input: [booking]
  effect: "set Booking.status to cancelled where id = booking"
  failure: "AlreadyCompleted: explain"
}
workflow NightlyClose {
  trigger: "every night at close"
  steps: [count_till, SellItem, post_ledger]
  failure: "owner is alerted, books stay open"
  retry: "2"
  compensation: [RefundBooking]
}
budget SpeedBudget {
  metric: "operation latency"
  limit: "200ms"
}
budget VolumeBudget {
  metric: "operations per day"
  limit: "3"
}
""")


def entity(name):
    return next(n for n in GRAPH["nodes"]
                if n["kind"] == "entity" and n["name"] == name)


class WhereTest(unittest.TestCase):
    def test_strip_and_parse(self):
        clause, conditions = strip_where(
            "decrement Item.stock by quantity where sku = sku")
        self.assertEqual(clause, "decrement Item.stock by quantity")
        self.assertEqual(conditions, [("sku", "sku")])
        self.assertEqual(
            parse_where("account_id = account and currency = NGN"),
            [("account_id", "account"), ("currency", "NGN")])
        self.assertEqual(strip_where("create Booking"), ("create Booking", []))
        with self.assertRaises(ValueError):
            parse_where("sku is missing")

    def test_match_and_select(self):
        records = [{"id": 1, "data": {"sku": "A1", "stock": 5}},
                   {"id": 2, "data": {"sku": "B2", "stock": 3}},
                   {"id": 3, "data": {"sku": "B2", "stock": 1}}]
        self.assertTrue(match_where(records[0], [("sku", "sku")],
                                    {"sku": "A1"}))
        self.assertFalse(match_where(records[0], [("sku", "sku")],
                                     {"sku": "B2"}))
        self.assertEqual(
            select_target(records, [("id", "booking")],
                          {"booking": 2})["id"], 2)
        self.assertIsNone(select_target(records, [("sku", "ZZ")]))
        with self.assertRaises(ValueError):
            select_target(records, [("sku", "B2")])


class InvariantDepthTest(unittest.TestCase):
    def test_balance_identity(self):
        account = entity("Account")
        ok = {"owner": "Ada", "credits": 1000, "debits": 250,
              "balance": 750, "amount": 0, "total": 0}
        self.assertEqual(check_depth_invariants(account, ok), [])
        bad = dict(ok, balance=700)
        violations = check_depth_invariants(account, bad)
        self.assertEqual([v["kind"] for v in violations], ["balance"])
        self.assertIn("750", violations[0]["message"])

    def test_sum_invariant(self):
        account = entity("Account")
        existing = [{"amount": 100}, {"amount": 50}]
        candidate = {"owner": "Ada", "credits": 0, "debits": 0,
                     "balance": 0, "amount": 25, "total": 175}
        self.assertEqual(
            check_depth_invariants(account, candidate, existing), [])
        bad = dict(candidate, total=200)
        violations = check_depth_invariants(account, bad, existing)
        self.assertTrue(any(v["field"] == "total" for v in violations))

    def test_required_fields(self):
        self.assertEqual(required_fields(entity("Item")), ["sku"])
        violations = check_depth_invariants(
            entity("Item"), {"sku": "", "stock": 1, "price": 5})
        self.assertEqual([v["kind"] for v in violations], ["required"])

    def test_transitions(self):
        booking = entity("Booking")
        self.assertTrue(legal_transition(booking, "requested",
                                         "confirmed"))
        self.assertTrue(legal_transition(booking, "confirmed",
                                         "cancelled"))
        self.assertTrue(legal_transition(booking, "confirmed",
                                         "completed"))
        self.assertFalse(legal_transition(booking, "confirmed",
                                          "requested"))
        self.assertFalse(legal_transition(booking, "cancelled",
                                          "confirmed"))
        self.assertFalse(legal_transition(booking, "completed",
                                          "confirmed"))
        self.assertFalse(legal_transition(booking, "confirmed",
                                          "banana"))
        self.assertIsNone(check_transition(booking, "requested",
                                           "confirmed"))
        self.assertEqual(
            check_transition(booking, "cancelled", "confirmed")["kind"],
            "transition")


class WorkflowTest(unittest.TestCase):
    def test_success(self):
        seen = []
        result = run_workflow(GRAPH, "NightlyClose",
                              lambda step, inputs: seen.append(step))
        self.assertEqual(result["status"], "completed")
        self.assertEqual(seen, ["count_till", "SellItem", "post_ledger"])

    def test_retry_then_succeed(self):
        attempts = {"SellItem": 0}

        def flaky(step, inputs):
            if step == "SellItem":
                attempts[step] += 1
                if attempts[step] < 3:
                    raise RuntimeError("till offline")

        result = run_workflow(GRAPH, "NightlyClose", flaky)
        self.assertEqual(result["status"], "completed")
        entry = next(s for s in result["steps"] if s["step"] == "SellItem")
        self.assertEqual(entry["attempts"], 3)

    def test_failure_compensates(self):
        def broken(step, inputs):
            if step == "post_ledger":
                raise RuntimeError("ledger locked")

        result = run_workflow(GRAPH, "NightlyClose", broken)
        self.assertEqual(result["status"], "compensated")
        self.assertEqual(result["steps"][-1]["step"], "RefundBooking")
        self.assertEqual(result["steps"][-1]["status"], "compensated")

    def test_failure_without_compensation(self):
        graph = parse("""
product P {
  outcome: "x"
  targets: [web]
}
actor Owner
workflow Fragile {
  trigger: "daily"
  steps: [do_thing]
  failure: "alert owner"
  retry: "0"
}
""")
        result = run_workflow(
            graph, "Fragile",
            lambda step, inputs: (_ for _ in ()).throw(RuntimeError("no")))
        self.assertEqual(result["status"], "failed")


class BudgetTest(unittest.TestCase):
    def test_under_and_over(self):
        tracker = BudgetTracker(GRAPH)
        tracker.record("SellItem", latency_ms=50)
        self.assertEqual(tracker.check(), [])
        tracker.record("SellItem", latency_ms=500)
        tracker.record("SellItem", latency_ms=10)
        tracker.record("SellItem", latency_ms=10)
        diags = tracker.check()
        codes = {d["node"] for d in diags}
        self.assertEqual(codes, {"budget:SpeedBudget",
                                 "budget:VolumeBudget"})
        self.assertTrue(all(d["code"] == "W020" for d in diags))
        snap = tracker.snapshot()
        self.assertEqual(snap["total_operations"], 4)
        self.assertEqual(snap["latency_ms"]["max"], 500)


class DepthSpecTest(unittest.TestCase):
    """Shapes named in the v0.4 lane spec."""

    def test_set_equals_where_feeds_parse_effects(self):
        clause, conditions = strip_where(
            "set Booking.status = cancelled where id = booking")
        self.assertEqual(clause, "set Booking.status to cancelled")
        self.assertEqual(conditions, [("id", "booking")])
        parsed = parse_effects(clause, ["Booking"])
        self.assertEqual(parsed[0]["verb"], "set")
        self.assertEqual(parsed[0]["expr"], "cancelled")
        # parse_where also accepts the full clause / where-prefixed forms
        self.assertEqual(
            parse_where("decrement Item.stock by quantity where sku = sku"),
            [("sku", "sku")])
        self.assertEqual(parse_where("where sku = sku and stock = 5"),
                         [("sku", "sku"), ("stock", "5")])
        self.assertTrue(match_where({"sku": "A", "stock": 5},
                                    [("stock", "5")]))
        self.assertFalse(match_where({"sku": "A"}, [("missing", "x")]))

    def test_sum_list_plural_and_total_is_sum(self):
        graph = parse("""
product P {
  outcome: "x"
  targets: [web]
}
actor Owner
entity Order {
  fields: [payment: Money, payments: List<Money>, amount: Money, total: Money, subtotal: Money, tax: Money]
  lifecycle: [placed, paid, cancelled]
  invariant: "sum of payments equals total"
  invariant: "total equals subtotal plus tax"
  privacy: "owner"
}
entity Ledger {
  fields: [amount: Money, total: Money]
  lifecycle: [open, closed]
  invariant: "total is sum of amount"
  privacy: "owner"
}
""")
        order = next(n for n in graph["nodes"] if n["name"] == "Order")
        ok = {"payments": [30, 70], "total": 100, "subtotal": 90,
              "tax": 10, "payment": 0, "amount": 0}
        self.assertEqual(check_depth_invariants(order, ok), [])
        bad = dict(ok, payments=[30, 60])
        self.assertTrue(check_depth_invariants(order, bad))
        ledger = next(n for n in graph["nodes"] if n["name"] == "Ledger")
        existing = [{"amount": 40}, {"amount": 60}]
        self.assertEqual(check_depth_invariants(
            ledger, {"amount": 0, "total": 100}, existing), [])
        self.assertTrue(check_depth_invariants(
            ledger, {"amount": 0, "total": 90}, existing))
        # all_records_by_entity fallback when no existing records given
        self.assertEqual(check_depth_invariants(
            ledger, {"amount": 0, "total": 100}, (),
            all_records_by_entity={"Ledger": existing}), [])

    def test_required_all_prose_and_transition_inference(self):
        graph = parse("""
product P {
  outcome: "x"
  targets: [web]
}
actor Owner
entity Booking {
  fields: [customer: Text, note: Text optional, status: Status]
  lifecycle: [requested, confirmed, completed, cancelled, no_show]
  invariant: "all fields required"
  privacy: "owner"
}
""")
        booking = next(n for n in graph["nodes"] if n["name"] == "Booking")
        violations = check_depth_invariants(
            booking, {"customer": "  ", "status": "confirmed"})
        self.assertEqual([v["field"] for v in violations], ["customer"])
        # previous status inferred from existing record with same id
        violations = check_depth_invariants(
            booking,
            {"id": 7, "customer": "Ada", "status": "requested"},
            [{"id": 7, "customer": "Ada", "status": "cancelled"}])
        self.assertIn("transition", [v["kind"] for v in violations])
        self.assertTrue(legal_transition(booking, None, "requested"))
        self.assertFalse(legal_transition(booking, "no_show", "confirmed"))

    def test_workflow_failure_steps_and_retry_precedence(self):
        graph = parse("""
product P {
  outcome: "x"
  targets: [web]
}
actor Owner
operation AlertOwner {
  actor: Owner
  input: [note]
  effect: "create Booking"
  failure: "retry later"
}
entity Booking {
  fields: [customer, status]
  lifecycle: [requested, cancelled]
  invariant: "customer is named"
  privacy: "owner"
}
workflow Fragile {
  trigger: "daily"
  steps: [do_thing]
  failure: [AlertOwner]
  retry: "1"
}
""")
        calls = []

        def broken(step, inputs):
            calls.append(step)
            if step == "do_thing":
                raise RuntimeError("no")

        result = run_workflow(graph, "Fragile", broken, max_retries=5)
        # declared retry (1) wins over max_retries: 2 attempts, then the
        # declared failure step runs and the workflow is compensated
        self.assertEqual(calls, ["do_thing", "do_thing", "AlertOwner"])
        self.assertEqual(result["status"], "compensated")
        self.assertEqual(result["failure_steps"][0]["step"], "AlertOwner")
        with self.assertRaises(ValueError):
            run_workflow(graph, "Nope", broken)

    def test_budget_plain_dicts_p95_and_unsupported(self):
        tracker = BudgetTracker([
            {"name": "Ops", "metric": "operation_count", "limit": 2},
            {"name": "Lat", "measure": "p95 latency_ms", "max": "100ms"},
            {"name": "Stock", "metric": "stock purchases per month",
             "limit": "500000 NGN per month"},
        ])
        tracker.record("A", latency_ms=10)
        self.assertEqual(tracker.check(), [])
        diags = tracker.record("A", latency_ms=500)
        # p95 of [10, 500] is 500 -> blown error; ops at limit -> warning
        by_node = {d["node"]: d["severity"] for d in diags}
        self.assertEqual(by_node, {"budget:Lat": "error",
                                   "budget:Ops": "warning"})
        tracker.record("A", latency_ms=10)
        diags = tracker.check()
        self.assertTrue(all(d["code"] == "W020" for d in diags))
        self.assertIn("error", [d["severity"] for d in diags])
        snap = tracker.snapshot()
        stock = next(b for b in snap["budgets"] if b["name"] == "Stock")
        self.assertTrue(stock["unsupported"])
        self.assertFalse(stock["blown"])


if __name__ == "__main__":
    unittest.main()
