"""rc5 lane 6 quality: mutation survivors + docs-drift pins.

Mutation spot-checks (scripts/mutation_rc5_money.py) applied 28
single-change mutants to whole/money.py in a throwaway tree copy.
tests/test_rc5_money.py killed 16/28; the 12 survivors are killed by
TestMutationSurvivors below, one test per mutant id (M01, M03, M04,
M07, M10, M12, M14, M16, M20, M21, M23, M24). Each test pins the
exact boundary the mutant moved, with a positive control where the
boundary has a legitimate side. Full table: benchmark/QUALITY-RC5.md.

Docs pins keep docs/REFERENCE.md (W039-W043 table, no stale
"unconfigured skeletons" provider claim), docs/PAYMENTS.md and
docs/IBOG.md consistent with the code they describe.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole import ibog_hook, quality
from whole.money import enforce_money, largest_remainder, minor_units

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def op(rule):
    return {"name": "Op", "fields": {"money": [rule]}}


LEDGER = ("ledger debit_account=debit_account "
          "credit_account=credit_account debit_amount=debit_minor "
          "credit_amount=credit_minor")
ESCROW = ("escrow entity=EscrowHold ref=escrow_hold "
          "release_from=[delivered] amount_field=amount_minor "
          "released_field=released_minor release_amount=release_minor")
DEPOSIT = ("deposit entity=Deposit ref=booking "
           "reference_field=booking amount_field=amount_minor "
           "required_minor=5000 accepted=[confirmed]")


def escrow_records(held=10001, released=0, status="delivered"):
    return {"EscrowHold": [{"_id": "h1", "status": status,
                            "amount_minor": held,
                            "released_minor": released}]}


class TestMutationSurvivors(unittest.TestCase):
    def test_m01_ledger_same_account_refused_at_runtime(self):
        violations, _ = enforce_money(
            op(LEDGER),
            {"debit_account": "cash", "credit_account": "cash",
             "debit_minor": 100, "credit_minor": 100}, {})
        self.assertEqual([v["code"] for v in violations], ["W039"])
        self.assertIn("same account", violations[0]["message"])

    def test_m03_ledger_zero_amounts_refused(self):
        violations, _ = enforce_money(
            op(LEDGER),
            {"debit_account": "cash", "credit_account": "pool",
             "debit_minor": 0, "credit_minor": 0}, {})
        self.assertEqual([v["code"] for v in violations], ["W039"])
        self.assertIn("positive", violations[0]["message"])

    def test_m04_ledger_one_missing_account_refused(self):
        for inputs in (
                {"debit_account": "", "credit_account": "pool"},
                {"debit_account": "cash", "credit_account": None}):
            violations, _ = enforce_money(
                op(LEDGER),
                {**inputs, "debit_minor": 100, "credit_minor": 100},
                {})
            self.assertEqual([v["code"] for v in violations],
                             ["W039"], inputs)

    def test_m07_largest_remainder_tie_goes_to_larger_percent(self):
        # Equal remainders (5000 each), leftover 1: the 75% part wins
        # the tie whichever order the parts are declared in.
        self.assertEqual(largest_remainder(2, [2500, 7500]), [0, 2])
        self.assertEqual(largest_remainder(2, [7500, 2500]), [2, 0])

    def test_m10_minor_units_negative_digit_string(self):
        self.assertEqual(minor_units("-5000"), -5000)
        # ...and a negative ledger amount in string form (generated
        # web form values) is refused as non-positive, not misparsed.
        violations, _ = enforce_money(
            op(LEDGER),
            {"debit_account": "cash", "credit_account": "pool",
             "debit_minor": "-100", "credit_minor": "-100"}, {})
        self.assertEqual([v["code"] for v in violations], ["W039"])

    def test_m12_escrow_remaining_subtracts_already_released(self):
        records = escrow_records(held=10001, released=4000)
        over, _ = enforce_money(
            op(ESCROW), {"escrow_hold": "h1", "release_minor": 6002},
            records)
        self.assertEqual([v["code"] for v in over], ["W040"])
        self.assertIn("6001", over[0]["message"])
        exact, _ = enforce_money(
            op(ESCROW), {"escrow_hold": "h1", "release_minor": 6001},
            records)
        self.assertEqual(exact, [])

    def test_m14_escrow_zero_release_refused(self):
        violations, _ = enforce_money(
            op(ESCROW), {"escrow_hold": "h1", "release_minor": 0},
            escrow_records())
        self.assertEqual([v["code"] for v in violations], ["W040"])

    def test_m16_split_zero_total_refused(self):
        violations, _ = enforce_money(
            op("split total=amount_minor "
               "parts=[a_minor:70, b_minor:30]"),
            {"amount_minor": 0, "a_minor": 0, "b_minor": 0}, {})
        self.assertEqual([v["code"] for v in violations], ["W041"])

    def test_m20_rotation_duplicate_position_refused(self):
        rule = ("rotation recipient=member cycle=cycle "
                "paid_entity=Payout members_entity=Membership "
                "member_field=member position_field=payout_position")
        records = {"Membership": [
            {"member": "ada", "payout_position": 1},
            {"member": "bola", "payout_position": 1},
            {"member": "chidi", "payout_position": 2}],
            "Payout": []}
        violations, _ = enforce_money(
            op(rule), {"member": "ada", "cycle": "c1"}, records)
        self.assertEqual([v["code"] for v in violations], ["W042"])
        self.assertIn("ambiguous", violations[0]["message"])

    def test_m21_rotation_unknown_paid_recipient_refused(self):
        rule = ("rotation recipient=member cycle=cycle "
                "paid_entity=Payout order=[ada, bola]")
        records = {"Payout": [{"member": "zainab", "cycle": "c1",
                               "status": "paid"}]}
        violations, _ = enforce_money(
            op(rule), {"member": "ada", "cycle": "c1"}, records)
        self.assertEqual([v["code"] for v in violations], ["W042"])
        self.assertIn("outside the order", violations[0]["message"])

    def test_m23_deposit_unaccepted_state_does_not_count(self):
        promised = {"Deposit": [{"booking": "b1", "amount_minor": 5000,
                                 "status": "promised"}]}
        violations, _ = enforce_money(
            op(DEPOSIT), {"booking": "b1"}, promised)
        self.assertEqual([v["code"] for v in violations], ["W043"])
        self.assertEqual(violations[0]["recorded_minor"], 0)
        confirmed = {"Deposit": [{"booking": "b1",
                                  "amount_minor": 5000,
                                  "status": "confirmed"}]}
        violations, _ = enforce_money(
            op(DEPOSIT), {"booking": "b1"}, confirmed)
        self.assertEqual(violations, [])

    def test_m24_deposit_zero_amount_record_is_not_corrupt(self):
        records = {"Deposit": [
            {"booking": "b1", "amount_minor": 0, "status": "confirmed"},
            {"booking": "b1", "amount_minor": 5000,
             "status": "confirmed"}]}
        violations, _ = enforce_money(
            op(DEPOSIT), {"booking": "b1"}, records)
        self.assertEqual(violations, [])


def read_doc(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


class TestDocsDriftRc5(unittest.TestCase):
    def test_quality_docs_drift_clean_and_reference_complete(self):
        report = quality.docs_drift(ROOT)
        self.assertTrue(report["ok"], report["drift"])
        for code in ("W039", "W040", "W041", "W042", "W043"):
            self.assertIn(code, report["inventory"]["w_codes"])
        gaps = report["per_doc_gaps"]
        self.assertEqual(gaps["w_codes"]["docs/REFERENCE.md"], [])
        self.assertEqual(
            gaps["cli_commands"]["docs/REFERENCE.md"], [])

    def test_reference_money_section_matches_code(self):
        reference = read_doc("docs", "REFERENCE.md")
        for code in ("W039", "W040", "W041", "W042", "W043"):
            self.assertIn(f"| `{code}` |", reference)
        # rc5 adapters are complete and mock-tested, not skeletons;
        # the provider layer must not claim otherwise.
        self.assertNotIn("unconfigured\n  skeletons", reference)
        self.assertNotIn("skeletons that refuse", reference)
        self.assertIn("docs/PAYMENTS.md", reference)

    def test_payments_doc_matches_adapters(self):
        payments = read_doc("docs", "PAYMENTS.md")
        self.assertIn("mock-tested", payments)
        self.assertIn("ProviderNotConfigured", payments)
        # The documented import path and constructor actually work,
        # and an unconfigured adapter refuses (no network touched).
        from whole.payments import (FlutterwaveProvider,
                                    PaystackProvider,
                                    ProviderNotConfigured)
        for cls in (PaystackProvider, FlutterwaveProvider):
            with self.assertRaises(ProviderNotConfigured):
                cls().charge(reference="order-123", amount_minor=25000,
                             currency="NGN",
                             payer="customer@example.com")

    def test_ibog_doc_matches_hook(self):
        ibog = read_doc("docs", "IBOG.md")
        self.assertIn(ibog_hook.BUNDLE_FORMAT, ibog)
        for name in ("export_bundle", "validate_bundle",
                     "import_bundle", "export_file", "import_file"):
            self.assertIn(name, ibog)
            self.assertTrue(callable(getattr(ibog_hook, name)), name)
        # CLI wiring claim and cli.py must agree, whichever way the
        # coordinator lands it: wired commands <=> no "coordinator
        # step" caveat left in the doc.
        cli = read_doc("whole", "cli.py")
        wired = "ibog-export" in cli
        caveat = "coordinator step" in ibog
        self.assertEqual(wired, not caveat)


if __name__ == "__main__":
    unittest.main()
