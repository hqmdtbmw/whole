import unittest

from whole.payments import (FlutterwaveProvider, MandateStore,
                            PaymentError, PaymentService,
                            PaystackProvider, ProviderNotConfigured,
                            SandboxProvider)


def service_with_mandate(**mandate_kw):
    clock = [1000.0]
    svc = PaymentService(clock=lambda: clock[0])
    kw = dict(actor="Owner", operations=["charge", "refund", "payout"],
              per_transaction_limit_minor=500_00,
              total_limit_minor=1000_00, currency="NGN")
    kw.update(mandate_kw)
    mandate = svc.mandates.grant(**kw)
    return svc, mandate, clock


class SandboxProviderTest(unittest.TestCase):
    def test_charge_idempotent_and_decline(self):
        p = SandboxProvider()
        r = p.charge(reference="r1", amount_minor=100_00, currency="NGN",
                     payer="customer-1")
        self.assertEqual(r["status"], "succeeded")
        replay = p.charge(reference="r1", amount_minor=100_00,
                          currency="NGN", payer="customer-1")
        self.assertTrue(replay["replayed"])
        self.assertEqual(len(p.ledger), 1)
        declined = p.charge(reference="r2", amount_minor=100_13,
                            currency="NGN", payer="customer-2")
        self.assertEqual(declined["status"], "failed")
        with self.assertRaises(PaymentError):
            p.charge(reference="r1", amount_minor=999, currency="NGN",
                     payer="customer-1")

    def test_refund_cap_and_unknown_charge(self):
        p = SandboxProvider()
        p.charge(reference="c1", amount_minor=100_00, currency="NGN",
                 payer="a")
        p.refund(reference="f1", charge_reference="c1",
                 amount_minor=60_00, currency="NGN")
        with self.assertRaises(PaymentError) as ctx:
            p.refund(reference="f2", charge_reference="c1",
                     amount_minor=50_00, currency="NGN")
        self.assertEqual(ctx.exception.code, "refund_exceeds_charge")
        with self.assertRaises(PaymentError):
            p.refund(reference="f3", charge_reference="nope",
                     amount_minor=1, currency="NGN")


class MandateServiceTest(unittest.TestCase):
    def test_charge_requires_live_covering_mandate(self):
        svc, mandate, _ = service_with_mandate()
        ok = svc.charge(mandate_id=mandate["id"], actor="Owner",
                        amount_minor=200_00, payer="cust",
                        idempotency_key="k1")
        self.assertEqual(ok["status"], "succeeded")
        self.assertEqual(svc.mandates.get(mandate["id"])["spent_minor"],
                         200_00)
        # Idempotent replay does not double-spend.
        replay = svc.charge(mandate_id=mandate["id"], actor="Owner",
                            amount_minor=200_00, payer="cust",
                            idempotency_key="k1")
        self.assertTrue(replay["replayed"])
        self.assertEqual(svc.mandates.get(mandate["id"])["spent_minor"],
                         200_00)
        # Per-transaction limit.
        with self.assertRaises(PaymentError) as ctx:
            svc.charge(mandate_id=mandate["id"], actor="Owner",
                       amount_minor=600_00, payer="cust",
                       idempotency_key="k2")
        self.assertEqual(ctx.exception.code, "mandate_limit_exceeded")
        # Wrong actor, missing key, unknown mandate.
        with self.assertRaises(PaymentError):
            svc.charge(mandate_id=mandate["id"], actor="Customer",
                       amount_minor=1_00, payer="cust",
                       idempotency_key="k3")
        with self.assertRaises(PaymentError):
            svc.charge(mandate_id=mandate["id"], actor="Owner",
                       amount_minor=1_00, payer="cust",
                       idempotency_key="")
        with self.assertRaises(PaymentError):
            svc.charge(mandate_id="mandate-nope", actor="Owner",
                       amount_minor=1_00, payer="cust",
                       idempotency_key="k4")

    def test_total_limit_expiry_revocation_scope(self):
        svc, mandate, clock = service_with_mandate(ttl_seconds=60)
        svc.payout(mandate_id=mandate["id"], actor="Owner",
                   amount_minor=500_00, payee="barber",
                   idempotency_key="p1")
        svc.payout(mandate_id=mandate["id"], actor="Owner",
                   amount_minor=500_00, payee="barber",
                   idempotency_key="p2")
        with self.assertRaises(PaymentError):  # total limit reached
            svc.payout(mandate_id=mandate["id"], actor="Owner",
                       amount_minor=1_00, payee="barber",
                       idempotency_key="p3")
        clock[0] += 61
        with self.assertRaises(PaymentError) as ctx:
            svc.payout(mandate_id=mandate["id"], actor="Owner",
                       amount_minor=1_00, payee="barber",
                       idempotency_key="p4")
        self.assertEqual(ctx.exception.code, "mandate_expired")

        svc2, m2, _ = service_with_mandate(operations=["charge"])
        with self.assertRaises(PaymentError) as ctx:
            svc2.payout(mandate_id=m2["id"], actor="Owner",
                        amount_minor=1_00, payee="x", idempotency_key="x1")
        self.assertEqual(ctx.exception.code, "mandate_scope")
        self.assertTrue(svc2.mandates.revoke(m2["id"]))
        with self.assertRaises(PaymentError) as ctx:
            svc2.charge(mandate_id=m2["id"], actor="Owner",
                        amount_minor=1_00, payer="x", idempotency_key="x2")
        self.assertEqual(ctx.exception.code, "mandate_revoked")

    def test_refund_through_mandate_and_audit(self):
        svc, mandate, _ = service_with_mandate()
        charge = svc.charge(mandate_id=mandate["id"], actor="Owner",
                            amount_minor=300_00, payer="cust",
                            idempotency_key="c1")
        refund = svc.refund(mandate_id=mandate["id"], actor="Owner",
                            charge_reference=charge["reference"],
                            amount_minor=100_00, idempotency_key="f1")
        self.assertEqual(refund["status"], "succeeded")
        events = [e["event"] for e in svc.audit]
        self.assertEqual(events, ["payment.charge", "payment.refund"])


class WebhookTest(unittest.TestCase):
    def test_verified_duplicate_and_forged(self):
        svc, mandate, _ = service_with_mandate()
        charge = svc.charge(mandate_id=mandate["id"], actor="Owner",
                            amount_minor=100_00, payer="cust",
                            idempotency_key="c1")
        payload = {"event_id": "evt-1", "type": "charge.success",
                   "reference": charge["reference"], "status": "succeeded"}
        sig = svc.provider.sign_webhook(payload)
        applied = svc.handle_webhook(payload, sig)
        self.assertFalse(applied["duplicate"])
        again = svc.handle_webhook(payload, sig)
        self.assertTrue(again["duplicate"])
        forged = dict(payload, event_id="evt-2", status="failed")
        with self.assertRaises(PaymentError) as ctx:
            svc.handle_webhook(forged, sig)  # sig was for other payload
        self.assertEqual(ctx.exception.code, "webhook_signature_invalid")
        self.assertEqual(svc.get(charge["reference"])["status"],
                         "succeeded")


class UnconfiguredProviderTest(unittest.TestCase):
    def test_skeletons_refuse_without_keys_or_network(self):
        for provider in (PaystackProvider(), FlutterwaveProvider()):
            self.assertFalse(provider.configured)
            with self.assertRaises(ProviderNotConfigured):
                provider.charge(reference="r", amount_minor=100,
                                currency="NGN", payer="x")
            with self.assertRaises(ProviderNotConfigured):
                provider.verify_webhook({}, "sig")


if __name__ == "__main__":
    unittest.main()
