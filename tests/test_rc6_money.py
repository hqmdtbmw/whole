"""rc6 money depth: the five round-3 prose gaps, closed.

Round-3 blind authoring (benchmark/AUTHORING-TRIAL-R3.md) left
record-lookup deposit terms, per-order split percentages,
cross-entity amount equality, partial-release proportion caps and
mandate-record gating as prose. These tests prove the declared
forms refuse the attacks -- under-deposit against stored terms,
split percentages summing to 99.99/100.01, equality off by one
minor unit, release above the declared proportion (including
cumulatively), mandate absent/expired/over-limit/wrong-actor --
in the checker (W040-W045), the simulator, the runtime and the
generated web JS, with nothing written on refusal, while legitimate
flows execute. The round-3 products rebuilt on the new forms
(benchmark/round3-rebuilt/) check clean and simulate with every
money attack refused.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole.checker import check, errors
from whole.generator import manifests, web_app
from whole.money import enforce_money, parse_money_rule, percent_to_bp
from whole.parser import parse
from whole.runtime import WholeRuntime
from whole.simulator import simulate

ROOT = os.path.join(os.path.dirname(__file__), "..")

# One product exercising all five rc6 forms: stored-terms deposit,
# per-order split percentages from the Order record, amount equality
# with the order total, proportion-capped partial release, and
# mandate-record gating on fund/release.
SOURCE = """
product Rc6Money {
  outcome: "Buyers fund escrow for an order under a mandate; dispatch needs the stored deposit; partial release is proportion-capped and split by the order's stored percentages."
  non_goals: [lending]
  targets: [web, server, agent_mcp]
}

actor Buyer
actor Aggregator

entity Order {
  fields: [order_ref: Text unique, total_minor: Money, deposit_required_minor: Money, farmer_pct: Decimal, aggregator_pct: Decimal, transporter_pct: Decimal, status: Status]
  lifecycle: [placed, funded, delivered, released, cancelled]
  invariant: "order_ref is unique for every order"
  invariant: "total_minor never goes below zero"
  privacy: "visible to the buyer and the Aggregator"
}

entity EscrowHold {
  fields: [reference: Text unique, order_ref: Text, amount_minor: Money, released_minor: Money, status: Status]
  lifecycle: [held, delivered, released, refunded]
  invariant: "reference is unique for every escrow hold"
  invariant: "released_minor never goes below zero"
  privacy: "visible to the buyer and the Aggregator"
}

entity Delivery {
  fields: [reference: Text unique, order_ref: Text, status: Status]
  lifecycle: [assigned, delivered, failed]
  invariant: "reference is unique for every delivery"
  privacy: "visible to the buyer and the Aggregator"
}

entity Settlement {
  fields: [reference: Text unique, order_ref: Text, release_minor: Money, farmer_minor: Money, aggregator_minor: Money, transporter_minor: Money, status: Status]
  lifecycle: [pending, settled, void]
  invariant: "reference is unique for every settlement"
  privacy: "visible to all parties for their shares"
}

entity Mandate {
  fields: [mandate_ref: Text unique, grantor_ref: Text, scope: Text, per_transaction_limit_minor: Money, expires_on: Date, status: Status]
  lifecycle: [active, revoked, expired]
  invariant: "mandate_ref is unique for every mandate"
  invariant: "per_transaction_limit_minor never goes below zero"
  privacy: "visible to the grantor and the Aggregator"
}

operation PlaceOrder {
  actor: Buyer
  input: [order_ref: Text, total_minor: Money, deposit_required_minor: Money, farmer_pct: Decimal, aggregator_pct: Decimal, transporter_pct: Decimal]
  effect: "create Order with status placed"
  failure: "DuplicateOrder: that order_ref exists"
  offline: "queue the order intent and publish on reconnect"
}

operation GrantMandate {
  actor: Buyer
  input: [mandate_ref: Text, grantor_ref: Text, scope: Text, per_transaction_limit_minor: Money, expires_on: Date]
  effect: "create Mandate with status active"
  failure: "DuplicateMandate: that mandate_ref exists"
  offline: "refuse while offline; mandates are granted online"
}

operation FundEscrow {
  actor: Buyer
  input: [reference: Text, order_ref: Text, amount_minor: Money, released_minor: Money, mandate_ref: Text, grantor_ref: Text, today: Date]
  effect: "create EscrowHold with status held"
  failure: "FundingRefused: amount must equal the order total under an active mandate"
  offline: "refuse while offline; funding is never queued"
  money: "equals amount=amount_minor entity=Order ref=order_ref field=total_minor"
  money: "mandate entity=Mandate ref=mandate_ref actor=grantor_ref amount=amount_minor operation=pay_into_escrow actor_field=grantor_ref operation_field=scope limit_field=per_transaction_limit_minor expires_field=expires_on today=today active=[active]"
}

operation Dispatch {
  actor: Aggregator
  input: [reference: Text, order_ref: Text]
  effect: "create Delivery with status assigned"
  failure: "DepositMissing: held deposits must cover the order's stored deposit requirement"
  offline: "refuse while offline until held deposits can be verified"
  money: "deposit entity=EscrowHold ref=order_ref reference_field=order_ref amount_field=amount_minor required_entity=Order required_ref=order_ref required_field=deposit_required_minor accepted=[held, delivered]"
}

operation ConfirmDelivery {
  actor: Aggregator
  input: [escrow_hold: EscrowHold]
  effect: "move EscrowHold to delivered"
  failure: "HoldNotFound: show held escrows and pick the right one"
  offline: "queue confirmation; release waits for sync"
}

operation ReleasePartial {
  actor: Aggregator
  input: [reference: Text, escrow_hold: EscrowHold, order_ref: Text, release_minor: Money, delivered_pct: Decimal, mandate_ref: Text, grantor_ref: Text, today: Date]
  effect: "create Settlement with status settled"
  failure: "ReleaseRefused: cumulative release is capped at the delivered proportion and split by the order's stored percentages under an active mandate"
  offline: "refuse while offline; release is never queued"
  money: "escrow entity=EscrowHold ref=escrow_hold release_from=[delivered] amount_field=amount_minor released_field=released_minor release_amount=release_minor proportion=delivered_pct"
  money: "split total=release_minor ref=order_ref parts=[farmer_minor:Order.farmer_pct, aggregator_minor:Order.aggregator_pct, transporter_minor:Order.transporter_pct]"
  money: "mandate entity=Mandate ref=mandate_ref actor=grantor_ref amount=release_minor operation=release_escrow actor_field=grantor_ref operation_field=scope limit_field=per_transaction_limit_minor expires_field=expires_on today=today active=[active]"
}

journey EscrowFlow {
  steps: [PlaceOrder, GrantMandate, FundEscrow, Dispatch, ConfirmDelivery, ReleasePartial, receipt]
  empty: "no orders yet: place an order with its split percentages"
  error: "refused money operations name the stored terms, proportion cap or mandate that blocked them"
  offline: "funding and release refuse offline; orders queue honestly"
}

design MoneyDesign {
  palette: "warm paper ground, deep ink text, one marigold accent"
  type: "strong grotesque headings, tabular amounts"
  voice: "direct and exact; amounts and caps first"
  motion: "confirmation stamps in once"
  background: "#FAF3E3"
  ink: "#1C1A12"
  accent: "#8A5A00"
  font: "Georgia, 'Times New Roman', serif"
  skin: warm
}

surface BuyerApp {
  journeys: [EscrowFlow]
  design: MoneyDesign
  actors: [Buyer, Aggregator]
}

policy Money {
  rule: "every funding, dispatch and release audited; amounts are exact minor units; stored order terms govern deposits, equality and split percentages; partial release is proportion-capped; mandates gate money movement"
}

policy Access {
  rule: "each actor sees only their orders, holds and settlements"
}

consent BuyerMandateConsent {
  actor: Buyer
  operations: [FundEscrow, ReleasePartial]
  limits: "per-transaction limit and expiry on the mandate record; revocable any time"
}

unknown PaymentProvider {
  blocks: [FundEscrow]
  question: "Which provider holds escrow funds?"
  safe_default: "manual bank transfer"
}
"""


def codes(source):
    return [d["code"] for d in check(parse(source))]


class ParseAndPercentTest(unittest.TestCase):
    def test_percent_to_bp_exact_only(self):
        self.assertEqual(percent_to_bp(70), 7000)
        self.assertEqual(percent_to_bp(62.5), 6250)
        self.assertEqual(percent_to_bp("33.33"), 3333)
        self.assertEqual(percent_to_bp(0), 0)
        for bad in (33.333, "33.333", -1, -0.5, True, None, "1e2", "x"):
            self.assertIsNone(percent_to_bp(bad), bad)

    def test_parse_new_forms_and_unknown_keys(self):
        rule, error = parse_money_rule(
            "split total=t ref=o parts=[a_minor:Order.farmer_pct, "
            "b_minor:b_pct, c_minor:10]")
        self.assertIsNone(error)
        self.assertEqual(rule["parts"][0]["percent_entity"], "Order")
        self.assertEqual(rule["parts"][1]["percent_input"], "b_pct")
        self.assertEqual(rule["parts"][2]["percent_bp"], 1000)
        _rule, error = parse_money_rule(
            "mandate entity=M ref=m actor=g amount=a bogus=1")
        self.assertIn("unknown key", error)
        _rule, error = parse_money_rule(
            "equals amount=a entity=Order ref=o field=total_minor "
            "bogus=1")
        self.assertIn("unknown key", error)
        _rule, error = parse_money_rule("split total=t parts=[a_minor:1e2]")
        self.assertIn("not a percentage", error)


class CheckerRc6Test(unittest.TestCase):
    def test_fixture_checks_clean(self):
        self.assertEqual(errors(check(parse(SOURCE))), [])

    def test_w044_equals_unresolved_field(self):
        bad = SOURCE.replace("field=total_minor", "field=ghost_minor")
        self.assertIn("W044", codes(bad))

    def test_w045_mandate_expiry_needs_today_and_active_states(self):
        bad = SOURCE.replace(" expires_field=expires_on today=today",
                             " expires_field=expires_on", 1)
        self.assertIn("W045", codes(bad))
        bad = SOURCE.replace("active=[active]", "active=[granted]", 1)
        self.assertIn("W045", codes(bad))

    def test_w043_deposit_two_requirement_sources(self):
        bad = SOURCE.replace(
            "required_entity=Order required_ref=order_ref "
            "required_field=deposit_required_minor",
            "required_entity=Order required_ref=order_ref "
            "required_field=deposit_required_minor required_minor=5000")
        self.assertIn("W043", codes(bad))
        bad = SOURCE.replace(" required_field=deposit_required_minor", "")
        self.assertIn("W043", codes(bad))

    def test_w041_record_split_needs_ref(self):
        bad = SOURCE.replace("split total=release_minor ref=order_ref",
                             "split total=release_minor")
        self.assertIn("W041", codes(bad))

    def test_w040_proportion_needs_released_field(self):
        bad = SOURCE.replace(" released_field=released_minor", "")
        self.assertIn("W040", codes(bad))


class EnforceDirectTest(unittest.TestCase):
    def test_deposit_zero_stored_terms_pass(self):
        # Emergency terms: stored requirement 0 passes with no deposit.
        op = {"name": "Dispatch", "fields": {"money": [
            "deposit entity=Deposit ref=b reference_field=b "
            "amount_field=amount_minor required_entity=Booking "
            "required_ref=b required_field=deposit_required_minor "
            "accepted=[confirmed]"]}}
        violations, _ = enforce_money(
            op, {"b": "b1"},
            {"Booking": [{"_id": "b1", "deposit_required_minor": 0}],
             "Deposit": []})
        self.assertEqual(violations, [])
        violations, _ = enforce_money(
            op, {"b": "b1"},
            {"Booking": [{"_id": "b1", "deposit_required_minor": 5000}],
             "Deposit": [{"b": "b1", "amount_minor": 4999,
                          "status": "confirmed"}]})
        self.assertEqual(violations[0]["code"], "W043")
        self.assertEqual(violations[0]["required_minor"], 5000)

    def test_split_dynamic_zero_and_sum_refusals(self):
        op = {"name": "Release", "fields": {"money": [
            "split total=t parts=[a_minor:a_pct, b_minor:b_pct, "
            "c_minor:c_pct]"]}}
        violations, computed = enforce_money(
            op, {"t": 10001, "a_pct": 70, "b_pct": 30, "c_pct": 0}, {})
        self.assertEqual(violations, [])
        self.assertEqual(computed["c_minor"], 0)
        for pcts in ((70, 29.99, 0), (70, 30.01, 0)):
            violations, _ = enforce_money(
                op, {"t": 10001, "a_pct": pcts[0], "b_pct": pcts[1],
                     "c_pct": pcts[2]}, {})
            self.assertEqual(violations[0]["code"], "W041", pcts)

    def test_mandate_wildcard_scope(self):
        op = {"name": "Anything", "fields": {"money": [
            "mandate entity=Mandate ref=m actor=g amount=a"]}}
        records = {"Mandate": [{"_id": "m1", "status": "active",
                                "actor": "g1", "operation": "*",
                                "limit_minor": 10000}]}
        violations, _ = enforce_money(
            op, {"m": "m1", "g": "g1", "a": 5000}, records)
        self.assertEqual(violations, [])


class RuntimeRc6Test(unittest.TestCase):
    def setUp(self):
        self.rt = WholeRuntime(parse(SOURCE))
        self.rt.grant_consent("Buyer", "BuyerMandateConsent")
        self.rt.grant_consent("Aggregator", "BuyerMandateConsent")
        placed = self.rt.execute(
            "PlaceOrder", actor="Buyer",
            inputs={"order_ref": "O1", "total_minor": 100000,
                    "deposit_required_minor": 40000,
                    "farmer_pct": 62.5, "aggregator_pct": 27.5,
                    "transporter_pct": 10})
        self.assertTrue(placed["ok"], placed)
        for ref, scope, limit, expires in (
                ("M-PAY", "pay_into_escrow", 100000, "2026-12-31"),
                ("M-REL", "release_escrow", 50000, "2026-12-31"),
                ("M-OLD", "release_escrow", 50000, "2025-12-31")):
            granted = self.rt.execute(
                "GrantMandate", actor="Buyer",
                inputs={"mandate_ref": ref, "grantor_ref": "buyer-1",
                        "scope": scope,
                        "per_transaction_limit_minor": limit,
                        "expires_on": expires})
            self.assertTrue(granted["ok"], granted)

    def tearDown(self):
        self.rt.close()

    def fund(self, reference="H1", amount=100000, mandate="M-PAY",
             grantor="buyer-1"):
        return self.rt.execute(
            "FundEscrow", actor="Buyer",
            inputs={"reference": reference, "order_ref": "O1",
                    "amount_minor": amount, "released_minor": 0,
                    "mandate_ref": mandate, "grantor_ref": grantor,
                    "today": "2026-06-01"})

    def test_equality_and_mandate_gate_funding_atomically(self):
        off_by_one = self.fund(amount=99999)
        self.assertFalse(off_by_one["ok"])
        self.assertEqual(off_by_one["error"]["invariant"]["code"],
                         "W044")
        self.assertEqual(self.rt.list_records("EscrowHold"), [])

        wrong_actor = self.fund(grantor="someone-else")
        self.assertFalse(wrong_actor["ok"])
        self.assertEqual(wrong_actor["error"]["invariant"]["code"],
                         "W045")
        absent = self.fund(mandate="M-GHOST")
        self.assertFalse(absent["ok"])
        self.assertEqual(absent["error"]["invariant"]["code"], "W045")
        self.assertEqual(self.rt.list_records("EscrowHold"), [])

        funded = self.fund()
        self.assertTrue(funded["ok"], funded)
        self.hold_id = funded["record_id"]

    def test_stored_terms_deposit_and_proportion_release(self):
        # Dispatch before funding: stored requirement 40000, held 0.
        refused = self.rt.execute(
            "Dispatch", actor="Aggregator",
            inputs={"reference": "D1", "order_ref": "O1"})
        self.assertFalse(refused["ok"])
        self.assertEqual(refused["error"]["invariant"]["code"], "W043")
        self.assertEqual(self.rt.list_records("Delivery"), [])

        funded = self.fund()
        self.assertTrue(funded["ok"], funded)
        hold_id = funded["record_id"]
        dispatched = self.rt.execute(
            "Dispatch", actor="Aggregator",
            inputs={"reference": "D2", "order_ref": "O1"})
        self.assertTrue(dispatched["ok"], dispatched)
        confirmed = self.rt.execute(
            "ConfirmDelivery", actor="Aggregator",
            inputs={"escrow_hold": hold_id})
        self.assertTrue(confirmed["ok"], confirmed)

        def release(reference, amount, pct=40, mandate="M-REL",
                    grantor="buyer-1"):
            return self.rt.execute(
                "ReleasePartial", actor="Aggregator",
                inputs={"reference": reference, "escrow_hold": hold_id,
                        "order_ref": "O1", "release_minor": amount,
                        "delivered_pct": pct, "mandate_ref": mandate,
                        "grantor_ref": grantor, "today": "2026-06-01"})

        # 40% of 100000 held caps cumulative release at 40000.
        above = release("S1", 40001)
        self.assertFalse(above["ok"])
        self.assertEqual(above["error"]["invariant"]["code"], "W040")
        self.assertIn("proportion", above["error"]["message"])
        expired = release("S2", 40000, mandate="M-OLD")
        self.assertFalse(expired["ok"])
        self.assertEqual(expired["error"]["invariant"]["code"], "W045")
        self.assertIn("expired", expired["error"]["message"])
        over_limit = release("S3", 50001, pct=100)
        self.assertFalse(over_limit["ok"])
        self.assertEqual(over_limit["error"]["invariant"]["code"],
                         "W045")
        self.assertEqual(self.rt.list_records("Settlement"), [])

        exact = release("S4", 40000)
        self.assertTrue(exact["ok"], exact)
        data = self.rt.list_records("Settlement")[0]["data"]
        # Stored per-order percentages 62.5/27.5/10 of 40000, exact.
        self.assertEqual(
            (data["farmer_minor"], data["aggregator_minor"],
             data["transporter_minor"]), (25000, 11000, 4000))


class SimulatorRebuiltTest(unittest.TestCase):
    def load(self, path):
        with open(os.path.join(ROOT, path), encoding="utf-8") as f:
            return f.read()

    def test_rebuilt_products_check_and_simulate(self):
        expected = {
            "savings-circle": (164, 165),
            "clinic-referral": (87, 87),
            "farm-escrow": (166, 166),
        }
        for name, (passed, total) in expected.items():
            graph = parse(self.load(
                f"benchmark/round3-rebuilt/{name}/product.whole"))
            self.assertEqual(errors(check(graph)), [], name)
            results = simulate(graph)
            self.assertEqual(
                (sum(r["passed"] for r in results), len(results)),
                (passed, total), name)
            attacks = [r for r in results
                       if "money rule attack refused" in r["scenario"]]
            self.assertTrue(attacks, name)
            self.assertTrue(all(r["passed"] for r in attacks),
                            [r for r in attacks if not r["passed"]])
        # The one savings failure is the kept round-3
        # guard-composition scenario, not a money refusal.
        graph = parse(self.load(
            "benchmark/round3-rebuilt/savings-circle/product.whole"))
        failures = [r["scenario"] for r in simulate(graph)
                    if not r["passed"]]
        self.assertEqual(
            failures, ["ReleasePayout different circle allowed"])

    def test_examples_simulate_with_new_attacks(self):
        for name, labels in (
                ("savings-circle.whole",
                 ["amount one minor unit off the stored terms"]),
                ("farm-escrow.whole",
                 ["escrow release above the declared proportion",
                  "cumulative escrow release above the declared "
                  "proportion",
                  "split percentages summing to 99.99",
                  "split percentages summing to 100.01"])):
            results = simulate(parse(self.load(f"examples/{name}")))
            self.assertTrue(all(r["passed"] for r in results),
                            [r for r in results if not r["passed"]])
            names = [r["scenario"] for r in results]
            for label in labels:
                self.assertTrue(any(label in n for n in names),
                                f"{name}: missing attack {label}")


class GeneratedJsRc6Test(unittest.TestCase):
    HARNESS = r"""
const store = {};
global.localStorage = {
  getItem: k => (k in store ? store[k] : null),
  setItem: (k, v) => { store[k] = String(v); },
};
const el = () => ({ style: {}, textContent: "", className: "", value: "",
  dataset: {}, addEventListener() {}, querySelectorAll: () => [],
  closest: () => ({ querySelector: () => el() }),
  appendChild() {}, reset() {} });
global.document = {
  getElementById: () => el(),
  querySelectorAll: () => [],
  createElement: () => el(),
  addEventListener() {},
};
global.navigator = { onLine: true };
global.addEventListener = () => {};
"""

    @unittest.skipUnless(shutil.which("node"), "node not available")
    def test_generated_js_rc6_attacks_refused(self):
        page = web_app(parse(SOURCE))
        script = re.search(r"<script>(.*)</script>", page, re.S).group(1)
        checks = r"""
save("Order", [{_id: "o1", order_ref: "O1", total_minor: "100000",
  deposit_required_minor: "40000", farmer_pct: "62.5",
  aggregator_pct: "27.5", transporter_pct: "10", status: "placed"}]);
save("Mandate", [
  {_id: "m1", mandate_ref: "M-PAY", grantor_ref: "buyer-1",
   scope: "pay_into_escrow", per_transaction_limit_minor: "100000",
   expires_on: "2026-12-31", status: "active"},
  {_id: "m2", mandate_ref: "M-REL", grantor_ref: "buyer-1",
   scope: "release_escrow", per_transaction_limit_minor: "50000",
   expires_on: "2026-12-31", status: "active"},
  {_id: "m3", mandate_ref: "M-OLD", grantor_ref: "buyer-1",
   scope: "release_escrow", per_transaction_limit_minor: "50000",
   expires_on: "2025-12-31", status: "active"}]);
actor = "Buyer";
const fund = (ref, amount, grantor) =>
  runOperation(opByName("FundEscrow"),
    {reference: ref, order_ref: "O1", amount_minor: amount,
     released_minor: "0", mandate_ref: "M-PAY", grantor_ref: grantor,
     today: "2026-06-01"});
fund("H0", "99999", "buyer-1");        // equality off by one: refused
if (records("EscrowHold").length !== 0) throw new Error("off-by-one funded");
fund("H0b", "100000", "someone-else"); // wrong mandate actor: refused
if (records("EscrowHold").length !== 0) throw new Error("wrong actor funded");
fund("H1", "100000", "buyer-1");
if (records("EscrowHold").length !== 1) throw new Error("funding refused");
actor = "Aggregator";
runOperation(opByName("Dispatch"), {reference: "D1", order_ref: "O1"});
if (records("Delivery").length !== 1) throw new Error("dispatch refused");
// Under-deposit against stored terms: shrink the hold below 40000.
const holds = records("EscrowHold");
holds[0].amount_minor = "39999"; holds[0].status = "delivered";
save("EscrowHold", holds);
runOperation(opByName("Dispatch"), {reference: "D2", order_ref: "O1"});
if (records("Delivery").length !== 1)
  throw new Error("dispatch under stored deposit terms");
holds[0].amount_minor = "100000";
save("EscrowHold", holds);
const holdId = holds[0]._id;
const release = (ref, amount, mandate) =>
  runOperation(opByName("ReleasePartial"),
    {reference: ref, escrow_hold: holdId, order_ref: "O1",
     release_minor: amount, delivered_pct: "40",
     mandate_ref: mandate, grantor_ref: "buyer-1",
     today: "2026-06-01"});
release("S1", "40001", "M-REL");       // above proportion: refused
if (records("Settlement").length !== 0) throw new Error("over-proportion");
release("S2", "40000", "M-OLD");       // expired mandate: refused
if (records("Settlement").length !== 0) throw new Error("expired mandate");
release("S3", "50001", "M-REL");       // over mandate limit: refused
if (records("Settlement").length !== 0) throw new Error("over limit");
// Stored split percentages summing to 99.99: refused.
const orders = records("Order"); orders[0].transporter_pct = "9.99";
save("Order", orders);
release("S4", "40000", "M-REL");
if (records("Settlement").length !== 0) throw new Error("99.99 split");
orders[0].transporter_pct = "10.01";
save("Order", orders);
release("S5", "40000", "M-REL");       // 100.01: refused
if (records("Settlement").length !== 0) throw new Error("100.01 split");
orders[0].transporter_pct = "10";
save("Order", orders);
release("S6", "40000", "M-REL");       // exact: allowed, shares computed
if (records("Settlement").length !== 1) throw new Error("exact refused");
const settled = records("Settlement")[0];
if (Number(settled.farmer_minor) !== 25000 ||
    Number(settled.aggregator_minor) !== 11000 ||
    Number(settled.transporter_minor) !== 4000)
  throw new Error("split shares wrong: " + JSON.stringify(settled));
console.log("JS-RC6-MONEY-OK");
"""
        with tempfile.NamedTemporaryFile(
                "w", suffix=".js", delete=False) as f:
            f.write(self.HARNESS + script + checks)
            path = f.name
        try:
            proc = subprocess.run(["node", path], capture_output=True,
                                  text=True, timeout=30)
            self.assertEqual(proc.returncode, 0,
                             proc.stdout + proc.stderr)
            self.assertIn("JS-RC6-MONEY-OK", proc.stdout)
        finally:
            os.unlink(path)

    def test_manifests_carry_new_rule_kinds(self):
        tools = {t["name"]: t
                 for t in manifests(parse(SOURCE))["mcp_tools"]}
        kinds = [r["kind"] for r in tools["ReleasePartial"]["money_rules"]]
        self.assertEqual(kinds, ["escrow", "split", "mandate"])
        kinds = [r["kind"] for r in tools["FundEscrow"]["money_rules"]]
        self.assertEqual(kinds, ["equals", "mandate"])


if __name__ == "__main__":
    unittest.main()
