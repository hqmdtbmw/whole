"""rc5 money-rules enforcement: ledger/escrow/split/rotation/deposit.

Round-2 blind authoring (benchmark/AUTHORING-TRIAL-R2.md) left the
core money rules as prose. These tests prove the declared ``money:``
rules refuse attacks -- unbalanced entry, early escrow release, split
rounding theft, out-of-turn/repeat rotation payout, service without
deposit -- in the checker (W039-W043), the simulator, the runtime
(including over HTTP) and the generated web JS (Node harness), while
legitimate flows still execute and refused operations write nothing.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole.checker import check, errors
from whole.generator import manifests, web_app
from whole.money import (enforce_money, largest_remainder, minor_units,
                         parse_money_rule)
from whole.parser import parse
from whole.runtime import WholeRuntime, make_server
from whole.simulator import simulate

ROOT = os.path.join(os.path.dirname(__file__), "..")


def load_example(name):
    with open(os.path.join(ROOT, "examples", name), encoding="utf-8") as f:
        return f.read()


SAVINGS = load_example("savings-circle.whole")
FARM = load_example("farm-escrow.whole")


def codes(source):
    return [d["code"] for d in check(parse(source))]


class MinorUnitsTest(unittest.TestCase):
    def test_exact_minor_units_only(self):
        self.assertEqual(minor_units(10000), 10000)
        self.assertEqual(minor_units("10000"), 10000)
        self.assertEqual(minor_units(10000.0), 10000)
        for bad in (100.5, "100.5", "1e4", True, None, "ten", ""):
            self.assertIsNone(minor_units(bad), bad)

    def test_largest_remainder_exact_sum_and_ties(self):
        # 70/20/10 of 10001: farmer takes the leftover minor unit.
        self.assertEqual(largest_remainder(10001, [7000, 2000, 1000]),
                         [7001, 2000, 1000])
        # Equal thirds of 100: declared order breaks the tie.
        self.assertEqual(
            largest_remainder(100, [3333, 3333, 3334]), [33, 33, 34])
        for total in (1, 3, 99991, 1000003):
            parts = largest_remainder(total, [7000, 2000, 1000])
            self.assertEqual(sum(parts), total)
            self.assertTrue(all(p >= 0 for p in parts))

    def test_parse_rejects_unknown_keys_and_kinds(self):
        _rule, error = parse_money_rule(
            "ledger debit_account=a credit_account=b debit_amount=x "
            "credit_amount=y typo_key=z")
        self.assertIn("unknown key", error)
        _rule, error = parse_money_rule("interest rate=5")
        self.assertIn("unknown money rule kind", error)
        rule, error = parse_money_rule(
            "split total=amount_minor parts=[a_minor:33.33, b_minor:66.67]")
        self.assertIsNone(error)
        self.assertEqual([p["percent_bp"] for p in rule["parts"]],
                         [3333, 6667])


class CheckerMoneyTest(unittest.TestCase):
    def test_examples_check_clean(self):
        for source in (SAVINGS, FARM):
            self.assertEqual(errors(check(parse(source))), [])

    def test_w039_ledger_same_account_and_unknown_key(self):
        bad = SAVINGS.replace("credit_account=credit_account",
                              "credit_account=debit_account")
        self.assertIn("W039", codes(bad))
        bad = SAVINGS.replace("credit_amount=credit_minor",
                              "credit_amount=credit_minor bogus=1")
        self.assertIn("W039", codes(bad))

    def test_w040_escrow_release_from_every_state(self):
        bad = FARM.replace("release_from=[delivered, arbitrated]",
                           "release_from=[held, delivered, arbitrated, "
                           "released, refunded]")
        self.assertIn("W040", codes(bad))
        bad = FARM.replace("release_from=[delivered, arbitrated]",
                           "release_from=[shipped]")
        self.assertIn("W040", codes(bad))

    def test_w041_split_must_sum_to_100_and_land_somewhere(self):
        bad = FARM.replace("transporter_minor:10", "transporter_minor:9")
        self.assertIn("W041", codes(bad))
        bad = FARM.replace("farmer_minor:70", "ghost_minor:70")
        self.assertIn("W041", codes(bad))

    def test_w042_rotation_needs_one_order_source(self):
        bad = SAVINGS.replace("members_entity=Membership",
                              "order=[ada, bola] members_entity=Membership")
        self.assertIn("W042", codes(bad))
        bad = SAVINGS.replace("position_field=payout_position",
                              "position_field=seat")
        self.assertIn("W042", codes(bad))

    def test_w043_deposit_required_ambiguous(self):
        bad = FARM.replace("required=deposit_required_minor",
                           "required=deposit_required_minor "
                           "required_minor=5000")
        self.assertIn("W043", codes(bad))
        bad = FARM.replace("accepted=[confirmed]", "accepted=[promised]")
        self.assertIn("W043", codes(bad))

    def test_money_rule_requires_policy_money_w006(self):
        bad = FARM.replace("policy Money {", "policy Funds {")
        self.assertIn("W006", codes(bad))

    def test_money_rule_on_entity_is_refused(self):
        bad = SAVINGS.replace(
            "entity Circle {",
            'entity Circle {\n  money: "ledger debit_account=a '
            'credit_account=b debit_amount=x credit_amount=y"')
        self.assertIn("W039", codes(bad))

    def test_every_money_diagnostic_has_a_repair(self):
        bad = FARM.replace("transporter_minor:10", "transporter_minor:9")
        for diag in check(parse(bad)):
            if diag["code"] in ("W039", "W040", "W041", "W042", "W043"):
                self.assertTrue(diag["repair"])
                self.assertTrue(diag["impact"])


class SimulatorMoneyTest(unittest.TestCase):
    def test_examples_simulate_with_attack_scenarios(self):
        expected = {
            SAVINGS: ["unbalanced ledger entry",
                      "out-of-turn rotation payout",
                      "repeat rotation payout"],
            FARM: ["unbalanced ledger entry", "early escrow release",
                   "split rounding theft", "service without deposit",
                   "insufficient deposit"],
        }
        for source, attacks in expected.items():
            results = simulate(parse(source))
            self.assertTrue(all(r["passed"] for r in results),
                            [r for r in results if not r["passed"]])
            names = [r["scenario"] for r in results]
            for attack in attacks:
                self.assertTrue(
                    any(attack in name for name in names),
                    f"missing simulator attack scenario: {attack}")


class RuntimeSavingsTest(unittest.TestCase):
    def setUp(self):
        self.rt = WholeRuntime(parse(SAVINGS))
        self.rt.grant_consent("Treasurer", "TreasurerMandate")
        created = self.rt.execute(
            "CreateCircle", actor="Treasurer",
            inputs={"name": "Ada Circle", "contribution_minor": 5000})
        self.assertTrue(created["ok"], created)
        self.circle = created["record_id"]
        for position, member in enumerate(["ada", "bola", "chidi"], 1):
            joined = self.rt.execute(
                "JoinCircle", actor="Treasurer",
                inputs={"circle": self.circle, "member": member,
                        "payout_position": position})
            self.assertTrue(joined["ok"], joined)

    def tearDown(self):
        self.rt.close()

    def payout(self, reference, member, cycle="cycle-1"):
        return self.rt.execute(
            "ReleasePayout", actor="Treasurer",
            inputs={"reference": reference, "circle": self.circle,
                    "member": member, "cycle": cycle,
                    "amount_minor": 15000})

    def test_rotation_order_enforced_end_to_end(self):
        out_of_turn = self.payout("P0", "bola")
        self.assertFalse(out_of_turn["ok"])
        self.assertEqual(out_of_turn["error"]["code"],
                         "money_rule_violation")
        self.assertEqual(out_of_turn["error"]["invariant"]["code"],
                         "W042")
        self.assertEqual(
            out_of_turn["error"]["invariant"]["expected_recipient"],
            "ada")
        self.assertEqual(self.rt.list_records("Payout"), [])

        self.assertTrue(self.payout("P1", "ada")["ok"])
        repeat = self.payout("P2", "ada")
        self.assertFalse(repeat["ok"])
        self.assertIn("already received", repeat["error"]["message"])
        self.assertTrue(self.payout("P3", "bola")["ok"])
        self.assertTrue(self.payout("P4", "chidi")["ok"])
        complete = self.payout("P5", "ada")
        self.assertFalse(complete["ok"])
        self.assertIn("cycle", complete["error"]["message"])
        # A new cycle pays the first member again.
        self.assertTrue(self.payout("P6", "ada", cycle="cycle-2")["ok"])
        self.assertEqual(len(self.rt.list_records("Payout")), 4)

    def test_unbalanced_ledger_refused_atomically(self):
        bad = self.rt.execute(
            "PostLedgerEntry", actor="Treasurer",
            inputs={"reference": "L1", "debit_account": "member_cash",
                    "credit_account": "circle_pool",
                    "debit_minor": 10000, "credit_minor": 9999})
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["error"]["invariant"]["code"], "W039")
        self.assertIn("unbalanced", bad["error"]["message"])
        self.assertEqual(
            self.rt.list_records("LedgerEntry"), [])
        fractional = self.rt.execute(
            "PostLedgerEntry", actor="Treasurer",
            inputs={"reference": "L2", "debit_account": "member_cash",
                    "credit_account": "circle_pool",
                    "debit_minor": 100.5, "credit_minor": 100.5})
        self.assertFalse(fractional["ok"])
        good = self.rt.execute(
            "PostLedgerEntry", actor="Treasurer",
            inputs={"reference": "L3", "debit_account": "member_cash",
                    "credit_account": "circle_pool",
                    "debit_minor": 10000, "credit_minor": 10000})
        self.assertTrue(good["ok"], good)


class RuntimeFarmTest(unittest.TestCase):
    def setUp(self):
        self.rt = WholeRuntime(parse(FARM))
        self.rt.grant_consent("Buyer", "BuyerEscrowConsent")
        self.rt.grant_consent("Aggregator", "AggregatorReleaseConsent")

    def tearDown(self):
        self.rt.close()

    def fund(self, reference="H1", debit=10001, credit=10001):
        return self.rt.execute(
            "PayIntoEscrow", actor="Buyer",
            inputs={"reference": reference, "order_ref": "O1",
                    "amount_minor": 10001, "released_minor": 0,
                    "debit_account": "buyer_cash",
                    "credit_account": "escrow_hold",
                    "debit_minor": debit, "credit_minor": credit})

    def test_escrow_split_deposit_enforced_end_to_end(self):
        unbalanced = self.fund(credit=10000)
        self.assertFalse(unbalanced["ok"])
        self.assertEqual(self.rt.list_records("EscrowHold"),
                         [])
        funded = self.fund()
        self.assertTrue(funded["ok"], funded)
        hold_id = funded["record_id"]

        # Dispatch without a deposit is refused; a half deposit too;
        # two deposits summing to the requirement allow dispatch.
        dispatch = lambda ref: self.rt.execute(
            "DispatchTransporter", actor="Aggregator",
            inputs={"reference": ref, "order_ref": "O1",
                    "transporter": "tunde",
                    "deposit_required_minor": 5000})
        refused = dispatch("D1")
        self.assertFalse(refused["ok"])
        self.assertEqual(refused["error"]["invariant"]["code"], "W043")
        self.assertEqual(self.rt.list_records("Delivery"), [])
        for ref in ("DEP1", "DEP2"):
            deposit = self.rt.execute(
                "RecordDeposit", actor="Buyer",
                inputs={"reference": ref, "order_ref": "O1",
                        "amount_minor": 2500})
            self.assertTrue(deposit["ok"], deposit)
            if ref == "DEP1":
                self.assertFalse(dispatch("D2")["ok"])
        self.assertTrue(dispatch("D3")["ok"])

        release = lambda ref, farmer, transporter: self.rt.execute(
            "ReleaseEscrow", actor="Aggregator",
            inputs={"reference": ref, "escrow_hold": hold_id,
                    "amount_minor": 10001, "farmer_minor": farmer,
                    "aggregator_minor": 2000,
                    "transporter_minor": transporter,
                    "release_minor": 10001})
        # Early release: hold is still 'held', split itself is exact.
        early = release("S1", 7001, 1000)
        self.assertFalse(early["ok"])
        self.assertEqual(early["error"]["invariant"]["code"], "W040")
        self.assertIn("early release", early["error"]["message"])
        self.assertEqual(self.rt.list_records("Settlement"),
                         [])

        confirmed = self.rt.execute(
            "ConfirmDelivery", actor="Aggregator",
            inputs={"escrow_hold": hold_id})
        self.assertTrue(confirmed["ok"], confirmed)
        # Rounding theft: sum still matches, shares do not.
        theft = release("S2", 7000, 1001)
        self.assertFalse(theft["ok"])
        self.assertEqual(theft["error"]["invariant"]["code"], "W041")
        self.assertEqual(self.rt.list_records("Settlement"),
                         [])
        exact = release("S3", 7001, 1000)
        self.assertTrue(exact["ok"], exact)
        settlement = self.rt.list_records("Settlement")[0]
        data = settlement["data"]
        self.assertEqual(
            data["farmer_minor"] + data["aggregator_minor"]
            + data["transporter_minor"], 10001)

    def test_computed_split_parts_are_injected(self):
        # Parts declared only as created-entity fields are computed by
        # largest remainder and injected into the created record.
        source = FARM.replace(
            "input: [reference: Text, escrow_hold: EscrowHold, "
            "amount_minor: Money, farmer_minor: Money, "
            "aggregator_minor: Money, transporter_minor: Money, "
            "release_minor: Money]",
            "input: [reference: Text, escrow_hold: EscrowHold, "
            "amount_minor: Money, release_minor: Money]")
        self.assertEqual(errors(check(parse(source))), [])
        rt = WholeRuntime(parse(source))
        try:
            rt.grant_consent("Buyer", "BuyerEscrowConsent")
            rt.grant_consent("Aggregator", "AggregatorReleaseConsent")
            funded = rt.execute(
                "PayIntoEscrow", actor="Buyer",
                inputs={"reference": "H1", "order_ref": "O1",
                        "amount_minor": 10001, "released_minor": 0,
                        "debit_account": "buyer_cash",
                        "credit_account": "escrow_hold",
                        "debit_minor": 10001, "credit_minor": 10001})
            hold_id = funded["record_id"]
            rt.execute("ConfirmDelivery", actor="Aggregator",
                       inputs={"escrow_hold": hold_id})
            released = rt.execute(
                "ReleaseEscrow", actor="Aggregator",
                inputs={"reference": "S1", "escrow_hold": hold_id,
                        "amount_minor": 10001, "release_minor": 10001})
            self.assertTrue(released["ok"], released)
            data = rt.list_records("Settlement")[0]["data"]
            self.assertEqual(
                (data["farmer_minor"], data["aggregator_minor"],
                 data["transporter_minor"]), (7001, 2000, 1000))
        finally:
            rt.close()


class RuntimeHttpMoneyTest(unittest.TestCase):
    def setUp(self):
        self.server = make_server(parse(FARM), host="127.0.0.1", port=0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()
        self.server.runtime.grant_consent("Buyer", "BuyerEscrowConsent")
        self.server.runtime.grant_consent(
            "Aggregator", "AggregatorReleaseConsent")

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.server.runtime.close()
        self.thread.join(timeout=5)

    def post_operation(self, name, actor, inputs):
        body = json.dumps({"actor": actor, "inputs": inputs}).encode()
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/operations/{name}",
            data=body, method="POST",
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode())

    def test_money_attacks_refused_over_http(self):
        status, payload = self.post_operation(
            "PayIntoEscrow", "Buyer",
            {"reference": "H1", "order_ref": "O1", "amount_minor": 10001,
             "released_minor": 0, "debit_account": "buyer_cash",
             "credit_account": "escrow_hold", "debit_minor": 10001,
             "credit_minor": 9999})
        self.assertEqual(status, 409)
        self.assertEqual(payload["error"]["code"], "money_rule_violation")
        self.assertEqual(payload["error"]["invariant"]["code"], "W039")

        status, payload = self.post_operation(
            "DispatchTransporter", "Aggregator",
            {"reference": "D1", "order_ref": "O1",
             "transporter": "tunde", "deposit_required_minor": 5000})
        self.assertEqual(status, 409)
        self.assertEqual(payload["error"]["invariant"]["code"], "W043")


class GeneratedJsMoneyTest(unittest.TestCase):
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

    def run_js(self, source, checks):
        page = web_app(parse(source))
        script = re.search(r"<script>(.*)</script>", page, re.S).group(1)
        with tempfile.NamedTemporaryFile(
                "w", suffix=".js", delete=False) as f:
            f.write(self.HARNESS + script + checks)
            path = f.name
        try:
            proc = subprocess.run(["node", path], capture_output=True,
                                  text=True, timeout=30)
            self.assertEqual(proc.returncode, 0,
                             proc.stdout + proc.stderr)
            self.assertIn("JS-MONEY-OK", proc.stdout)
        finally:
            os.unlink(path)

    @unittest.skipUnless(shutil.which("node"), "node not available")
    def test_generated_js_rotation_and_ledger(self):
        self.run_js(SAVINGS, r"""
save("Membership", [
  {_id: "m1", circle: "c1", member: "ada", payout_position: "1", status: "active"},
  {_id: "m2", circle: "c1", member: "bola", payout_position: "2", status: "active"},
  {_id: "m3", circle: "c1", member: "chidi", payout_position: "3", status: "active"}]);
actor = "Treasurer";
const payout = (ref, member) => runOperation(opByName("ReleasePayout"),
  {reference: ref, circle: "c1", member: member, cycle: "cycle-1",
   amount_minor: "15000"});
payout("P0", "bola");            // out of turn: refused
if (records("Payout").length !== 0) throw new Error("out-of-turn paid");
payout("P1", "ada");
if (records("Payout").length !== 1) throw new Error("first payout refused");
payout("P2", "ada");             // repeat: refused
if (records("Payout").length !== 1) throw new Error("repeat paid");
payout("P3", "bola");
if (records("Payout").length !== 2) throw new Error("second payout refused");
runOperation(opByName("PostLedgerEntry"),
  {reference: "L1", debit_account: "cash", credit_account: "pool",
   debit_minor: "10000", credit_minor: "9999"});
if (records("LedgerEntry").length !== 0)
  throw new Error("unbalanced entry posted");
runOperation(opByName("PostLedgerEntry"),
  {reference: "L2", debit_account: "cash", credit_account: "pool",
   debit_minor: "10000", credit_minor: "10000"});
if (records("LedgerEntry").length !== 1)
  throw new Error("balanced entry refused");
console.log("JS-MONEY-OK");
""")

    @unittest.skipUnless(shutil.which("node"), "node not available")
    def test_generated_js_escrow_split_deposit(self):
        self.run_js(FARM, r"""
save("EscrowHold", [{_id: "h1", reference: "H1", order_ref: "O1",
  amount_minor: "10001", released_minor: "0", status: "held"}]);
actor = "Aggregator";
const release = (ref, farmer, transporter) =>
  runOperation(opByName("ReleaseEscrow"),
    {reference: ref, escrow_hold: "h1", amount_minor: "10001",
     farmer_minor: farmer, aggregator_minor: "2000",
     transporter_minor: transporter, release_minor: "10001"});
release("S1", "7001", "1000");   // early release: refused
if (records("Settlement").length !== 0) throw new Error("early release");
const holds = records("EscrowHold"); holds[0].status = "delivered";
save("EscrowHold", holds);
release("S2", "7000", "1001");   // rounding theft: refused
if (records("Settlement").length !== 0) throw new Error("split theft");
release("S3", "7001", "1000");   // exact: allowed
if (records("Settlement").length !== 1) throw new Error("exact refused");
const dispatch = ref => runOperation(opByName("DispatchTransporter"),
  {reference: ref, order_ref: "O1", transporter: "tunde",
   deposit_required_minor: "5000"});
dispatch("D1");                  // no deposit: refused
if (records("Delivery").length !== 0) throw new Error("dispatch no deposit");
save("Deposit", [{_id: "dep1", reference: "DEP1", order_ref: "O1",
  amount_minor: "5000", status: "confirmed"}]);
dispatch("D2");
if (records("Delivery").length !== 1) throw new Error("dispatch refused");
console.log("JS-MONEY-OK");
""")


class ManifestMoneyTest(unittest.TestCase):
    def test_manifests_carry_money_rules(self):
        tools = {t["name"]: t
                 for t in manifests(parse(FARM))["mcp_tools"]}
        kinds = [r["kind"] for r in tools["ReleaseEscrow"]["money_rules"]]
        self.assertEqual(kinds, ["escrow", "split"])
        api = {a["operation"]: a for a in manifests(parse(FARM))["api"]}
        self.assertEqual(
            api["DispatchTransporter"]["money_rules"][0]["kind"],
            "deposit")

    def test_enforce_money_direct(self):
        op = {"name": "ReleasePayout", "fields": {"money": [
            "rotation recipient=member cycle=cycle paid_entity=Payout "
            "order=[ada, bola]"]}}
        violations, _ = enforce_money(
            op, {"member": "bola", "cycle": "c1"}, {"Payout": []})
        self.assertEqual(violations[0]["code"], "W042")
        violations, _ = enforce_money(
            op, {"member": "ada", "cycle": "c1"}, {"Payout": []})
        self.assertEqual(violations, [])


if __name__ == "__main__":
    unittest.main()
