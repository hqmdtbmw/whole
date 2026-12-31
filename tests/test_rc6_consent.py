"""rc6 consent completeness (W046): every money-moving operation must
be covered by a consent node or carry a justified consent_exemption.

Declared money movement (money: ledger/escrow/split/rotation rules)
uncovered is an error; inferred movement (pay/charge/refund/payout-
shaped name or effect, increment/decrement of a Money field) uncovered
while consent is declared elsewhere is a warning; no consent node at
all stays the W009 warning. Read-only/reporting operations and price
setting are not money movement. The cash_at_counter / payer_present
exemption requires a written justification and can never exempt
declared money movement.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole.parser import parse
from whole.checker import check, errors

ROOT = os.path.join(os.path.dirname(__file__), "..")

BASE = """
product Shop {
  outcome: "customers buy goods at the counter"
  targets: [web]
}
actor Customer
actor Cashier
actor Owner
entity Order {
  fields: [customer: Text, total: Money, paid_total: Money, status: Status]
  lifecycle: [placed, paid, fulfilled, cancelled]
  invariant: "total is locked when the order is placed"
  privacy: "visible to the customer, the Cashier, and the Owner"
}
operation PlaceOrder {
  actor: Cashier
  input: [customer: Text, total: Money]
  effect: "create Order with status placed"
  failure: "offer what is on the shelf instead"
}
journey BuyFlow {
  steps: [choose_item, PlaceOrder, receipt]
  empty: "shelf empty: show what arrives tomorrow"
  error: "order kept, retry or pay cash at the counter"
  offline: "sell now, reconcile on reconnect"
}
design ShopDesign {
  palette: "warm paper ground, ink text, one green accent"
  type: "one strong grotesque, one readable sans"
  voice: "plain and quick"
  motion: "fast and physical"
  background: "#FFFFFF"
  ink: "#111111"
  accent: "#0055CC"
}
surface CounterApp {
  journeys: [BuyFlow]
  design: ShopDesign
  actors: [Cashier]
}
policy Money {
  rule: "every payment audited; idempotent charges"
}
"""

PRODUCT = """
entity Product {
  fields: [sku: Text unique, price: Money, status: Status]
  lifecycle: [active, archived]
  invariant: "sku is unique across the catalogue"
  privacy: "visible to Owner and Cashier"
}
"""

# Consent declared for something else: the partial-coverage hole W046
# exists to close (inventory's TakePayment beside AgentRestock).
OTHER_CONSENT = """
consent RestockConsent {
  actor: Owner
  operations: [PlaceOrder]
  limits: "known skus only, revocable anytime"
}
"""

TAKE_PAYMENT = """
operation TakePayment {
  actor: Cashier
  input: [order, method]
  effect: "mark Order paid"
  failure: "PaymentFailed: keep the order, offer retry or cash"
%s}
"""

LEDGER_OP = """
operation PostLedgerEntry {
  actor: Owner
  input: [reference, debit_account, credit_account, debit_minor, credit_minor]
  effect: "create Order with status placed"
  failure: "UnbalancedEntry: refuse and show both sides"
  money: ledger debit_account=debit_account credit_account=credit_account debit_amount=debit_minor credit_amount=credit_minor
}
"""

JUSTIFIED = ('  consent_exemption: "cash_at_counter: the customer is '
             'present at the counter and hands over payment for the '
             'locked order total; no stored credential, no deferred '
             'charge, every sale audited"\n')


def diags_for(extra="", base=BASE):
    return check(parse(base + extra))


def by_code(diags, code, severity=None):
    return [d for d in diags if d["code"] == code
            and (severity is None or d["severity"] == severity)]


class TestBaseIsClean(unittest.TestCase):
    def test_base_has_no_diagnostics(self):
        self.assertEqual(diags_for(), [])


class TestInferredMovement(unittest.TestCase):
    def test_uncovered_beside_other_consent_is_w046_warning(self):
        diags = diags_for(OTHER_CONSENT + TAKE_PAYMENT % "")
        found = by_code(diags, "W046", "warning")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["node"], "operation:TakePayment")
        self.assertIn("no consent node covers it", found[0]["message"])
        self.assertEqual(errors(diags), [])

    def test_no_consent_at_all_stays_w009_warning(self):
        diags = diags_for(TAKE_PAYMENT % "")
        self.assertEqual(by_code(diags, "W046"), [])
        self.assertTrue(by_code(diags, "W009", "warning"))
        self.assertEqual(errors(diags), [])

    def test_policy_money_alone_does_not_cover(self):
        # BASE already declares policy Money (W006 satisfied); consent
        # coverage is a separate declaration.
        diags = diags_for(OTHER_CONSENT + TAKE_PAYMENT % "")
        self.assertTrue(by_code(diags, "W046", "warning"))

    def test_unknown_blocking_the_operation_does_not_cover(self):
        diags = diags_for(OTHER_CONSENT + TAKE_PAYMENT % "" + """
unknown PaymentProvider {
  blocks: [TakePayment]
  question: "Card provider, or cash-only at launch?"
  safe_default: cash_only
}
""")
        self.assertTrue(by_code(diags, "W046", "warning"))

    def test_money_field_increment_is_inferred_movement(self):
        diags = diags_for(OTHER_CONSENT + """
operation SettleUp {
  actor: Owner
  input: [order, amount: Money]
  effect: "increment Order.paid_total by amount"
  failure: "refuse and show the honest balance"
}
""")
        found = by_code(diags, "W046", "warning")
        self.assertEqual(len(found), 1)
        self.assertIn("Order.paid_total", found[0]["message"])

    def test_effect_only_movement_is_detected(self):
        diags = diags_for(OTHER_CONSENT + """
operation Checkout {
  actor: Customer
  input: [order]
  effect: "charge the locked total and mark Order paid"
  failure: "keep the order, offer retry or cash"
}
""")
        self.assertTrue(by_code(diags, "W046", "warning"))


class TestDeclaredMovement(unittest.TestCase):
    def test_uncovered_money_rule_is_w046_error(self):
        diags = diags_for(LEDGER_OP)
        found = by_code(diags, "W046", "error")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["node"], "operation:PostLedgerEntry")
        self.assertIn("money: ledger rule", found[0]["message"])

    def test_uncovered_money_rule_errors_even_beside_other_consent(self):
        diags = diags_for(OTHER_CONSENT + LEDGER_OP)
        self.assertTrue(by_code(diags, "W046", "error"))

    def test_deposit_only_rule_is_a_gate_not_movement(self):
        diags = diags_for(OTHER_CONSENT + """
operation Dispatch {
  actor: Cashier
  input: [order, deposit_required_minor]
  effect: "move Order to fulfilled"
  failure: "DepositMissing: hold dispatch and tell the customer"
  money: deposit entity=Order ref=order reference_field=customer amount_field=total required=deposit_required_minor accepted=[paid]
}
""")
        self.assertEqual(by_code(diags, "W046"), [])


class TestCoverage(unittest.TestCase):
    def test_consent_operations_list_covers(self):
        diags = diags_for(TAKE_PAYMENT % "" + """
consent CounterConsent {
  actor: Customer
  operations: [TakePayment]
  limits: "locked order total only, revocable anytime"
}
""")
        self.assertEqual(by_code(diags, "W046"), [])
        self.assertEqual(by_code(diags, "W009"), [])

    def test_consent_covers_declared_movement(self):
        diags = diags_for(LEDGER_OP + """
consent LedgerConsent {
  actor: Owner
  operations: [PostLedgerEntry]
  limits: "balanced entries only, revocable anytime"
}
""")
        self.assertEqual(by_code(diags, "W046"), [])

    def test_operation_consent_field_naming_a_node_covers(self):
        diags = diags_for("""
operation TakePayment {
  actor: Cashier
  input: [order, method]
  effect: "mark Order paid"
  failure: "keep the order, offer retry or cash"
  consent: CounterConsent
}
consent CounterConsent {
  actor: Customer
  operations: [PlaceOrder]
  limits: "locked order total only, revocable anytime"
}
""")
        self.assertEqual(by_code(diags, "W046"), [])

    def test_op_consent_naming_convention_covers(self):
        diags = diags_for(TAKE_PAYMENT % "" + """
consent TakePaymentConsent {
  actor: Customer
  operations: [PlaceOrder]
  limits: "locked order total only, revocable anytime"
}
""")
        self.assertEqual(by_code(diags, "W046"), [])

    def test_operation_consent_naming_nothing_declared_does_not_cover(self):
        diags = diags_for(OTHER_CONSENT + """
operation TakePayment {
  actor: Cashier
  input: [order, method]
  effect: "mark Order paid"
  failure: "keep the order, offer retry or cash"
  consent: GhostConsent
}
""")
        self.assertTrue(by_code(diags, "W046", "warning"))


class TestReadOnlyAndPriceSetting(unittest.TestCase):
    def assert_not_flagged(self, extra):
        diags = diags_for(OTHER_CONSENT + extra)
        self.assertEqual(by_code(diags, "W046"), [], diags)
        self.assertEqual(by_code(diags, "W009"), [], diags)

    def test_view_payments_is_not_movement(self):
        self.assert_not_flagged("""
operation ViewPayments {
  actor: Owner
  input: [order]
  effect: "show every payment, refund and receipt for the order"
  failure: "show the last reconciled list, labelled honestly"
}
""")

    def test_export_billing_report_is_not_movement(self):
        self.assert_not_flagged("""
operation ExportBillingReport {
  actor: Owner
  input: [month]
  effect: "create Order with status placed"
  failure: "offer the previous month export instead"
}
""")

    def test_request_refund_is_not_movement(self):
        self.assert_not_flagged("""
operation RequestRefund {
  actor: Customer
  input: [order, reason]
  effect: "create Order with status placed"
  failure: "explain and offer to contact the Owner"
}
""")

    def test_declare_payout_delay_is_not_movement(self):
        self.assert_not_flagged("""
operation DeclarePayoutDelay {
  actor: Owner
  input: [order, reason]
  effect: "move Order to cancelled"
  failure: "explain and offer the original date"
}
""")

    def test_send_payment_reminder_is_not_movement(self):
        self.assert_not_flagged("""
operation SendPaymentReminder {
  actor: Cashier
  input: [order]
  effect: "record a reminder against the order for the customer"
  failure: "queue the reminder and say so honestly"
}
""")

    def test_reporting_name_with_charging_effect_is_movement(self):
        diags = diags_for(OTHER_CONSENT + """
operation ReportAndCharge {
  actor: Owner
  input: [order]
  effect: "charge the locked total and create Order with status paid"
  failure: "keep the order, offer retry or cash"
}
""")
        self.assertTrue(by_code(diags, "W046", "warning"))

    def test_money_typed_input_alone_is_price_setting(self):
        self.assert_not_flagged(PRODUCT + """
operation AddProduct {
  actor: Owner
  input: [sku: Text, price: Money]
  effect: "create Product with status active"
  failure: "DuplicateSku: edit the existing product instead"
}
""")

    def test_set_money_field_is_price_setting(self):
        self.assert_not_flagged(PRODUCT + """
operation ChangePrice {
  actor: Owner
  input: [sku: Text, price: Money]
  effect: "set Product.price to price where sku = sku"
  failure: "ProductNotFound: show the catalogue search instead"
}
""")


class TestExemption(unittest.TestCase):
    def test_justified_cash_at_counter_is_clean(self):
        diags = diags_for(OTHER_CONSENT + TAKE_PAYMENT % JUSTIFIED)
        self.assertEqual(by_code(diags, "W046"), [])
        self.assertEqual(by_code(diags, "W009"), [])
        self.assertEqual(errors(diags), [])

    def test_justified_payer_present_is_clean_without_any_consent(self):
        diags = diags_for(TAKE_PAYMENT % (
            '  consent_exemption: "payer_present: the customer presents '
            'their card in person for this single locked total; the '
            'card is never stored or charged again later"\n'))
        self.assertEqual(by_code(diags, "W046"), [])
        self.assertEqual(by_code(diags, "W009"), [])

    def test_bare_form_without_justification_is_error(self):
        diags = diags_for(OTHER_CONSENT + TAKE_PAYMENT %
                          '  consent_exemption: cash_at_counter\n')
        found = by_code(diags, "W046", "error")
        self.assertEqual(len(found), 1)
        self.assertIn("justification", found[0]["message"])

    def test_short_justification_is_error(self):
        diags = diags_for(OTHER_CONSENT + TAKE_PAYMENT %
                          '  consent_exemption: "cash_at_counter: trust me"\n')
        self.assertTrue(by_code(diags, "W046", "error"))

    def test_unknown_form_is_error(self):
        diags = diags_for(OTHER_CONSENT + TAKE_PAYMENT % (
            '  consent_exemption: "internal_only: the team moves this '
            'money between our own accounts whenever it needs to"\n'))
        found = by_code(diags, "W046", "error")
        self.assertEqual(len(found), 1)
        self.assertIn("unknown exemption form", found[0]["message"])

    def test_unjustified_exemption_errors_even_with_no_consent(self):
        diags = diags_for(TAKE_PAYMENT %
                          '  consent_exemption: cash_at_counter\n')
        self.assertTrue(by_code(diags, "W046", "error"))
        self.assertEqual(by_code(diags, "W009"), [])

    def test_exemption_cannot_exempt_declared_movement(self):
        diags = diags_for(LEDGER_OP.replace(
            "  money: ledger",
            JUSTIFIED + "  money: ledger"))
        found = by_code(diags, "W046", "error")
        self.assertEqual(len(found), 1)
        self.assertIn("cannot substitute", found[0]["message"])


class TestDiagnosticShape(unittest.TestCase):
    def test_w046_is_structured_with_repair(self):
        diags = diags_for(OTHER_CONSENT + TAKE_PAYMENT % "")
        found = by_code(diags, "W046")
        self.assertEqual(len(found), 1)
        diag = found[0]
        self.assertEqual(
            set(diag), {"code", "severity", "node", "line",
                        "message", "impact", "repair"})
        self.assertIsInstance(diag["line"], int)
        self.assertTrue(diag["impact"])
        self.assertIn("consent", diag["repair"])
        self.assertIn("TakePayment", diag["repair"])
        self.assertIn("consent_exemption", diag["repair"])


class TestExamplesAudit(unittest.TestCase):
    def load(self, name):
        with open(os.path.join(ROOT, "examples", name),
                  encoding="utf-8") as f:
            return parse(f.read())

    def test_barbershop_pay_carries_consent(self):
        diags = check(self.load("barbershop.whole"))
        self.assertEqual(errors(diags), [])
        self.assertEqual(by_code(diags, "W046"), [])
        self.assertEqual(by_code(diags, "W009"), [])

    def test_inventory_take_payment_carries_justified_exemption(self):
        diags = check(self.load("inventory.whole"))
        self.assertEqual(errors(diags), [])
        self.assertEqual(by_code(diags, "W046"), [])
        self.assertEqual(by_code(diags, "W009"), [])

    def test_other_examples_have_no_consent_gap(self):
        # farm-escrow/savings-circle are the money lane's examples this
        # wave; broken.whole is refused on purpose. Every other example
        # must be W046-clean.
        for name in ("clinic.whole", "crownry.whole", "logistics.whole",
                     "lvnchess.whole", "school-fees.whole", "tinyos.whole"):
            with self.subTest(name=name):
                diags = check(self.load(name))
                self.assertEqual(errors(diags), [])
                self.assertEqual(by_code(diags, "W046"), [])


if __name__ == "__main__":
    unittest.main()
