"""rc7 money remaining prose: cumulative mandate total_limit,
pooled-sum equality, delivered_pct ratio derivation, own-records
scoping -- enforced in checker, simulator, runtime, generated JS.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole.checker import check
from whole.generator import web_app
from whole.money import enforce_money, parse_money_rule, ratio_bp
from whole.parser import parse
from whole.runtime import WholeRuntime
from whole.simulator import simulate

SOURCE = """
product Rc7Money {
  outcome: "Members pool confirmed contributions per cycle; payout equals the pool, releases follow the delivered ratio, mandates cap cumulative totals, and only own records count."
  non_goals: [lending]
  targets: [web, server, agent_mcp]
}
actor Member
actor Treasurer
entity Contribution {
  fields: [reference: Text unique, cycle: Text, owner_ref: Text, amount_minor: Money, status: Status]
  lifecycle: [pending, confirmed, void]
  invariant: "reference is unique for every contribution"
  invariant: "amount_minor never goes below zero"
  privacy: "visible to the owner and Treasurer"
}
entity Payout {
  fields: [reference: Text unique, cycle: Text, amount_minor: Money, status: Status]
  lifecycle: [pending, paid, void]
  invariant: "reference is unique for every payout"
  invariant: "amount_minor never goes below zero"
  privacy: "visible to all members"
}
entity Mandate {
  fields: [mandate_ref: Text unique, grantor_ref: Text, owner_ref: Text, scope: Text, per_transaction_limit_minor: Money, total_limit_minor: Money, expires_on: Date, status: Status]
  lifecycle: [active, revoked, expired]
  invariant: "mandate_ref is unique for every mandate"
  invariant: "total_limit_minor never goes below zero"
  privacy: "visible to the grantor and Treasurer"
}
entity Settlement {
  fields: [settlement_ref: Text unique, mandate_ref: Text, release_minor: Money, status: Status]
  lifecycle: [pending, settled, void]
  invariant: "settlement_ref is unique for every settlement"
  invariant: "release_minor never goes below zero"
  privacy: "visible to the grantor and Treasurer"
}
entity EscrowHold {
  fields: [reference: Text unique, owner_ref: Text, amount_minor: Money, released_minor: Money, status: Status]
  lifecycle: [held, delivered, released, refunded]
  invariant: "reference is unique for every escrow hold"
  invariant: "released_minor never goes below zero"
  privacy: "visible to the owner and Treasurer"
}
operation RecordContribution {
  actor: Member
  input: [reference: Text, cycle: Text, owner_ref: Text, amount_minor: Money]
  effect: "create Contribution with status confirmed"
  failure: "DuplicateContribution: that reference exists"
  offline: "queue the receipt and confirm on reconnect"
}
operation GrantMandate {
  actor: Member
  input: [mandate_ref: Text, grantor_ref: Text, owner_ref: Text, scope: Text, per_transaction_limit_minor: Money, total_limit_minor: Money, expires_on: Date]
  effect: "create Mandate with status active"
  failure: "DuplicateMandate: that mandate_ref exists"
  offline: "refuse while offline; mandates are granted online"
}
operation ReleasePayout {
  actor: Treasurer
  input: [reference: Text, cycle: Text, amount_minor: Money, owner_ref: Text, mandate_ref: Text, grantor_ref: Text, today: Date]
  effect: "create Payout with status paid"
  failure: "PayoutRefused: payout must equal the confirmed pool under a mandate within its cumulative total"
  offline: "refuse while offline; pooled money never moves stale"
  money: "pool amount=amount_minor entity=Contribution amount_field=amount_minor scope_field=cycle scope=cycle accepted=[confirmed] own_field=owner_ref own=owner_ref"
  money: "mandate entity=Mandate ref=mandate_ref actor=grantor_ref amount=amount_minor operation=release_payout actor_field=grantor_ref operation_field=scope limit_field=per_transaction_limit_minor total_limit_field=total_limit_minor usage_entity=Settlement usage_ref_field=mandate_ref usage_amount_field=release_minor usage_accepted=[settled] expires_field=expires_on today=today active=[active] own_field=owner_ref own=owner_ref"
}
operation RecordSettlement {
  actor: Treasurer
  input: [settlement_ref: Text, mandate_ref: Text, release_minor: Money]
  effect: "create Settlement with status settled"
  failure: "DuplicateSettlement: that reference exists"
  offline: "refuse while offline"
}
operation FundHold {
  actor: Member
  input: [reference: Text, owner_ref: Text, amount_minor: Money, released_minor: Money]
  effect: "create EscrowHold with status delivered"
  failure: "DuplicateHold: that reference exists"
  offline: "refuse while offline"
}
operation ReleasePartial {
  actor: Treasurer
  input: [settlement_ref: Text, escrow_hold: EscrowHold, owner_ref: Text, release_minor: Money, delivered_pct: Decimal, delivered_kg: Quantity, ordered_kg: Quantity]
  effect: "create Settlement with status settled"
  failure: "ReleaseRefused: delivered_pct must equal the delivered ratio and cumulative release stays under it"
  offline: "refuse while offline"
  money: "escrow entity=EscrowHold ref=escrow_hold release_from=[delivered] amount_field=amount_minor released_field=released_minor release_amount=release_minor proportion=delivered_pct delivered=delivered_kg ordered=ordered_kg own_field=owner_ref own=owner_ref"
}
journey PoolFlow {
  steps: [RecordContribution, GrantMandate, ReleasePayout, receipt]
  empty: "no contributions yet: record the first confirmed contribution"
  error: "refused payouts name the pool, mandate total or ratio that blocked them"
  offline: "payouts refuse offline; contributions queue honestly"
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
surface MemberApp {
  journeys: [PoolFlow]
  design: MoneyDesign
  actors: [Member, Treasurer]
}
policy Money {
  rule: "exact minor units; payout equals the confirmed own pool; mandate cumulative totals cap usage; delivered percentage is derived from quantities"
}
policy Access {
  rule: "members see only their own records unless Treasurer"
}
consent MemberMoneyConsent {
  actor: Member
  operations: [ReleasePayout, ReleasePartial]
  limits: "per-transaction and cumulative total limits on the mandate record; revocable any time"
}
unknown PaymentProvider {
  blocks: [ReleasePayout]
  question: "Which provider moves pooled payouts?"
  safe_default: "manual bank transfer"
}
"""


def errors(source):
    return [d for d in check(parse(source)) if d["severity"] == "error"]


class CheckerTest(unittest.TestCase):
    def test_source_checks_clean_and_simulates(self):
        self.assertEqual(errors(SOURCE), [])
        results = simulate(parse(SOURCE))
        self.assertTrue(all(r["passed"] for r in results),
                        [r for r in results if not r["passed"]])
        names = [r["scenario"] for r in results]
        for label in ("pool payout one minor unit above the pooled sum",
                      "mandate cumulative total_limit exceeded",
                      "delivered_pct above the delivered ratio",
                      "another owner's records do not fill the pool",
                      "mandate outside own-records scope",
                      "escrow hold outside own-records scope"):
            self.assertTrue(any(label in n for n in names), label)

    def test_partial_declarations_are_errors(self):
        bad = SOURCE.replace(
            "usage_entity=Settlement usage_ref_field=mandate_ref "
            "usage_amount_field=release_minor "
            "usage_accepted=[settled] ", "")
        self.assertTrue(any(d["code"] == "W045" for d in errors(bad)))
        bad = SOURCE.replace("delivered=delivered_kg ordered=ordered_kg",
                             "delivered=delivered_kg")
        self.assertTrue(any(d["code"] == "W040" for d in errors(bad)))
        bad = SOURCE.replace("own_field=owner_ref own=owner_ref",
                             "own_field=owner_ref", 1)
        self.assertTrue(any(d["code"] == "W044" for d in errors(bad)))

    def test_ratio_bp_exact_floor(self):
        self.assertEqual(ratio_bp(1, 3), 3333)
        self.assertEqual(ratio_bp("2.5", "10"), 2500)
        self.assertEqual(ratio_bp(40, 100), 4000)
        for bad in ((1, 0), (-1, 10), ("x", 10), (True, 10)):
            self.assertIsNone(ratio_bp(*bad), bad)
        _rule, error = parse_money_rule(
            "pool amount=a entity=C amount_field=m scope_field=c "
            "scope=c accepted=[confirmed] bogus=1")
        self.assertIn("unknown key", error)


class RuntimeTest(unittest.TestCase):
    def setUp(self):
        self.rt = WholeRuntime(parse(SOURCE))
        self.rt.grant_consent("Treasurer", "MemberMoneyConsent")
        for ref, owner, amount in (("C1", "owner-1", 10000),
                                   ("C2", "owner-1", 20000),
                                   ("C3", "someone-else", 70000)):
            result = self.rt.execute(
                "RecordContribution", actor="Member",
                inputs={"reference": ref, "cycle": "cycle-1",
                        "owner_ref": owner, "amount_minor": amount})
            self.assertTrue(result["ok"], result)
        result = self.rt.execute(
            "GrantMandate", actor="Member",
            inputs={"mandate_ref": "M1", "grantor_ref": "owner-1",
                    "owner_ref": "owner-1", "scope": "release_payout",
                    "per_transaction_limit_minor": 100000,
                    "total_limit_minor": 35000,
                    "expires_on": "2026-12-31"})
        self.assertTrue(result["ok"], result)

    def tearDown(self):
        self.rt.close()

    def payout(self, amount, owner="owner-1", ref="P1"):
        return self.rt.execute(
            "ReleasePayout", actor="Treasurer",
            inputs={"reference": ref, "cycle": "cycle-1",
                    "amount_minor": amount, "owner_ref": owner,
                    "mandate_ref": "M1", "grantor_ref": "owner-1",
                    "today": "2026-06-01"})

    def test_pool_own_scope_and_cumulative_total(self):
        self.assertFalse(self.payout(100000)["ok"])  # incl. other's pool
        self.assertFalse(self.payout(30001)["ok"])   # one minor unit over
        self.assertTrue(self.payout(30000)["ok"])    # exact own pool
        self.rt.execute("RecordSettlement", actor="Treasurer",
                        inputs={"settlement_ref": "S0", "mandate_ref": "M1",
                                "release_minor": 8000})
        refused = self.payout(30000, ref="P2")
        self.assertFalse(refused["ok"])  # 8000 used + 30000 > 35000
        self.assertIn("cumulative total", str(refused))
        self.assertFalse(self.payout(30000, owner="someone-else",
                                     ref="P3")["ok"])

    def test_delivered_ratio_cross_check(self):
        self.rt.execute("FundHold", actor="Member",
                        inputs={"reference": "H1",
                                "owner_ref": "owner-1",
                                "amount_minor": 100000,
                                "released_minor": 0})
        hold = self.rt.list_records("EscrowHold")[0]["id"]

        def release(pct, delivered, ordered=100, amount=40000, ref="S1"):
            return self.rt.execute(
                "ReleasePartial", actor="Treasurer",
                inputs={"settlement_ref": ref, "escrow_hold": hold,
                        "owner_ref": "owner-1",
                        "release_minor": amount,
                        "delivered_pct": pct,
                        "delivered_kg": delivered,
                        "ordered_kg": ordered})
        self.assertFalse(release(40, 30)["ok"])  # ratio 30, declared 40
        # 1/3 delivered is 33.33 floored; declaring 33.34 rounds up.
        self.assertFalse(release("33.34", 1, ordered=3, amount=1000,
                                 ref="S2")["ok"])
        self.assertTrue(release(40, 40, ref="S3")["ok"])


class OwnContextTest(unittest.TestCase):
    def test_person_context_overrides_caller_owner(self):
        op = {"name": "Pay", "fields": {"money": [
            "equals amount=a entity=Order ref=o field=total "
            "own_field=owner_id own=owner_ref own_context=person"]}}
        violations, _ = enforce_money(
            op, {"a": 500, "o": "o1", "owner_ref": "person-2"},
            {"Order": [{"_id": "o1", "total": 500,
                        "owner_id": "person-2"}]},
            context={"person_id": "person-1"})
        self.assertTrue(violations)
        violations, _ = enforce_money(
            op, {"a": 500, "o": "o1", "owner_ref": "spoof"},
            {"Order": [{"_id": "o1", "total": 500,
                        "owner_id": "person-1"}]},
            context={"person_id": "person-1"})
        self.assertEqual(violations, [])


class GeneratedJsTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node not available")
    def test_generated_js_rc7_attacks_refused(self):
        from tests.test_rc6_money import GeneratedJsRc6Test
        page = web_app(parse(SOURCE))
        script = re.search(r"<script>(.*)</script>", page, re.S).group(1)
        checks = r"""
save("Contribution", [
  {_id: "c1", reference: "C1", cycle: "cycle-1", owner_ref: "owner-1",
   amount_minor: "10000", status: "confirmed"},
  {_id: "c2", reference: "C2", cycle: "cycle-1", owner_ref: "owner-1",
   amount_minor: "20000", status: "confirmed"},
  {_id: "c3", reference: "C3", cycle: "cycle-1",
   owner_ref: "someone-else", amount_minor: "70000",
   status: "confirmed"}]);
save("Mandate", [{_id: "m1", mandate_ref: "M1",
  grantor_ref: "owner-1", owner_ref: "owner-1",
  scope: "release_payout", per_transaction_limit_minor: "100000",
  total_limit_minor: "35000", expires_on: "2026-12-31",
  status: "active"}]);
save("Settlement", [{_id: "s0", settlement_ref: "S0", mandate_ref: "M1",
  release_minor: "8000", status: "settled"}]);
save("EscrowHold", [{_id: "h1", reference: "H1",
  owner_ref: "owner-1", amount_minor: "100000",
  released_minor: "0", status: "delivered"}]);
actor = "Treasurer";
const payout = (ref, amount, owner) =>
  runOperation(opByName("ReleasePayout"),
    {reference: ref, cycle: "cycle-1", amount_minor: amount,
     owner_ref: owner, mandate_ref: "M1", grantor_ref: "owner-1",
     today: "2026-06-01"});
payout("P0", "100000", "owner-1");
payout("P1", "30000", "owner-1");
if (records("Payout").length !== 0)
  throw new Error("pool/cumulative attack paid");
save("Settlement", []);
payout("P2", "30001", "owner-1");
if (records("Payout").length !== 0) throw new Error("over-pool paid");
payout("P3", "30000", "owner-1");
if (records("Payout").length !== 1) throw new Error("exact pool refused");
const release = (ref, pct, delivered) =>
  runOperation(opByName("ReleasePartial"),
    {settlement_ref: ref, escrow_hold: "h1", owner_ref: "owner-1",
     release_minor: "40000", delivered_pct: pct,
     delivered_kg: delivered, ordered_kg: "100"});
release("S1", "40", "30");
if (records("Settlement").length !== 0)
  throw new Error("ratio attack released");
release("S2", "40", "40");
if (records("Settlement").length !== 1)
  throw new Error("exact ratio refused");
console.log("JS-RC7-MONEY-OK");
"""
        with tempfile.NamedTemporaryFile(
                "w", suffix=".js", delete=False) as f:
            f.write(GeneratedJsRc6Test.HARNESS + script + checks)
            path = f.name
        try:
            proc = subprocess.run(["node", path], capture_output=True,
                                  text=True, timeout=30)
            self.assertEqual(proc.returncode, 0,
                             proc.stdout + proc.stderr)
            self.assertIn("JS-RC7-MONEY-OK", proc.stdout)
        finally:
            os.unlink(path)


if __name__ == "__main__":
    unittest.main()
