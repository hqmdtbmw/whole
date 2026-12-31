"""rc5 payments provider readiness: Paystack + Flutterwave adapters
exercised ONLY against a local mock HTTP server on 127.0.0.1 shaped
like the documented provider APIs. No real keys, no network beyond
localhost, no real money. Mock secrets below are fake test strings.
"""
import hashlib
import hmac
import json
import threading
import time
import unittest
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from whole.payments import (FlutterwaveProvider, PaymentError,
                            PaymentService, PaystackProvider,
                            ProviderNotConfigured, SandboxProvider,
                            WebhookReplayGuard, major_to_minor,
                            minor_to_major)

PAYSTACK_SECRET = "sk_test_mock_only_not_a_real_key"
FLUTTER_SECRET = "FLWSECK_TEST-mock-only-not-a-real-key"
FLUTTER_HASH = "mock-verif-hash-not-a-real-secret"
NOW = [1_800_000_000.0]  # fixed clock for webhook windows


class MockProvider:
    """Localhost-only stand-in for a provider API."""

    def __init__(self):
        self.requests = []
        self.routes = {}
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def handle_error(self, request, client_address):
                pass  # timeout test deliberately hangs up

            def _handle(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                record = {
                    "method": self.command, "path": self.path,
                    "headers": dict(self.headers), "raw": raw,
                    "json": json.loads(raw) if raw else None}
                outer.requests.append(record)
                key = (self.command, urlparse(self.path).path)
                route = outer.routes.get(key)
                if route is None:
                    status, payload, headers = 404, {
                        "status": False, "message": "no mock route"}, {}
                elif isinstance(route, list):
                    status, payload, headers = route.pop(0)(record) \
                        if callable(route[0]) else route.pop(0)
                elif callable(route):
                    status, payload, headers = route(record)
                else:
                    status, payload, headers = route
                body = payload if isinstance(payload, bytes) else \
                    json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = _handle
            do_POST = _handle

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(
            target=lambda: self.server.serve_forever(poll_interval=0.02),
                                       daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def count(self, method, path):
        return sum(1 for r in self.requests
                   if r["method"] == method
                   and urlparse(r["path"]).path == path)

    def last(self, method, path):
        matches = [r for r in self.requests if r["method"] == method
                   and urlparse(r["path"]).path == path]
        return matches[-1]


class AdapterTestCase(unittest.TestCase):
    def setUp(self):
        NOW[0] = 1_800_000_000.0
        self.mock = MockProvider()
        self.addCleanup(self.mock.close)

    def paystack(self, **kw):
        kw.setdefault("enabled", True)
        kw.setdefault("base_url", self.mock.base_url)
        kw.setdefault("clock", lambda: NOW[0])
        return PaystackProvider(PAYSTACK_SECRET, **kw)

    def flutterwave(self, **kw):
        kw.setdefault("enabled", True)
        kw.setdefault("base_url", self.mock.base_url)
        kw.setdefault("clock", lambda: NOW[0])
        kw.setdefault("webhook_secret_hash", FLUTTER_HASH)
        return FlutterwaveProvider(FLUTTER_SECRET, **kw)


class UnconfiguredTest(AdapterTestCase):
    def test_no_args_secret_only_and_enabled_without_secret_refuse(self):
        candidates = [
            PaystackProvider(), FlutterwaveProvider(),
            PaystackProvider(PAYSTACK_SECRET),          # not enabled
            FlutterwaveProvider(FLUTTER_SECRET),        # not enabled
            PaystackProvider(enabled=True),             # no secret
            FlutterwaveProvider(enabled=True)]
        for provider in candidates:
            self.assertFalse(provider.configured)
            for call in (
                    lambda p=provider: p.charge(
                        reference="r1", amount_minor=100, currency="NGN",
                        payer="a@example.com"),
                    lambda p=provider: p.refund(
                        reference="r2", charge_reference="r1",
                        amount_minor=100, currency="NGN"),
                    lambda p=provider: p.payout(
                        reference="r3", amount_minor=100, currency="NGN",
                        payee="x"),
                    lambda p=provider: p.verify_webhook(b"{}", "sig"),
                    lambda p=provider: p.handle_webhook(b"{}", {})):
                with self.assertRaises(ProviderNotConfigured) as ctx:
                    call()
                self.assertEqual(ctx.exception.code,
                                 "provider_not_configured")
                self.assertEqual(
                    ctx.exception.diagnostic["provider"], provider.name)
        self.assertEqual(self.mock.requests, [])

    def test_sandbox_remains_default(self):
        self.assertIsInstance(PaymentService().provider, SandboxProvider)

    def test_config_validation_and_secret_redaction(self):
        with self.assertRaises(PaymentError) as ctx:
            PaystackProvider("not-a-paystack-key", enabled=True,
                             base_url=self.mock.base_url)
        self.assertEqual(ctx.exception.code, "invalid_provider_config")
        for bad_url in ("https://evil.example.com",
                        "http://api.paystack.co",
                        "https://api.paystack.co.evil.example.com"):
            with self.assertRaises(PaymentError):
                PaystackProvider(PAYSTACK_SECRET, enabled=True,
                                 base_url=bad_url)
        provider = self.paystack()
        self.assertTrue(provider.configured)
        self.assertEqual(provider.environment, "test")
        self.assertNotIn(PAYSTACK_SECRET, repr(provider))
        live = FlutterwaveProvider("FLWSECK-mock-only", enabled=True,
                                   base_url=self.mock.base_url)
        self.assertEqual(live.environment, "live")
        self.assertNotIn("FLWSECK-mock-only", repr(live))


class MoneyConversionTest(unittest.TestCase):
    def test_minor_major_exact(self):
        self.assertEqual(minor_to_major(1999, "NGN"), Decimal("19.99"))
        self.assertEqual(minor_to_major(10000, "ngn"), Decimal("100.00"))
        self.assertEqual(minor_to_major(500, "UGX"), Decimal("500"))
        self.assertEqual(major_to_minor("19.99", "NGN"), 1999)
        self.assertEqual(major_to_minor(Decimal("0.01"), "USD"), 1)
        self.assertEqual(major_to_minor(100, "JPY"), 100)

    def test_float_excess_precision_and_unknown_currency_refused(self):
        for bad in (19.99, "1.001", "100.5", 0, -5, "abc", True):
            currency = "JPY" if bad == "100.5" else "NGN"
            with self.assertRaises(PaymentError):
                major_to_minor(bad, currency)
        with self.assertRaises(PaymentError):
            minor_to_major(100, "XXX")
        with self.assertRaises(PaymentError):
            minor_to_major(10.5, "NGN")


class PaystackChargeTest(AdapterTestCase):
    def setUp(self):
        super().setUp()
        self.mock.routes[("POST", "/transaction/initialize")] = (
            200, {"status": True, "message": "Authorization URL created",
                  "data": {"authorization_url":
                           "https://checkout.paystack.com/mock",
                           "access_code": "mockaccess",
                           "reference": "order-1"}}, {})

    def test_initialize_shape_pending_and_idempotent_replay(self):
        provider = self.paystack()
        receipt = provider.charge(
            reference="order-1", amount_minor=250_00, currency="NGN",
            payer="customer@example.com",
            metadata={"order_id": "o1",
                      "callback_url": "https://shop.example.com/done"})
        self.assertEqual(receipt["status"], "pending")  # not settled
        self.assertEqual(receipt["authorization_url"],
                         "https://checkout.paystack.com/mock")
        request = self.mock.last("POST", "/transaction/initialize")
        self.assertEqual(request["headers"]["Authorization"],
                         f"Bearer {PAYSTACK_SECRET}")
        self.assertEqual(request["json"], {
            "email": "customer@example.com", "amount": 25000,
            "currency": "NGN", "reference": "order-1",
            "callback_url": "https://shop.example.com/done",
            "metadata": {"order_id": "o1"}})
        self.assertNotIn(PAYSTACK_SECRET, json.dumps(receipt))
        replay = provider.charge(
            reference="order-1", amount_minor=250_00, currency="NGN",
            payer="customer@example.com")
        self.assertTrue(replay["replayed"])
        self.assertEqual(self.mock.count("POST",
                                         "/transaction/initialize"), 1)
        with self.assertRaises(PaymentError) as ctx:
            provider.charge(reference="order-1", amount_minor=999,
                            currency="NGN",
                            payer="customer@example.com")
        self.assertEqual(ctx.exception.code, "idempotency_conflict")

    def test_verify_status_mapping_and_expected_checks(self):
        provider = self.paystack()
        for raw, expected in (("success", "succeeded"),
                              ("failed", "failed"),
                              ("abandoned", "failed"),
                              ("ongoing", "pending")):
            self.mock.routes[("GET", "/transaction/verify/order-1")] = (
                200, {"status": True, "message": "ok", "data": {
                    "id": 42, "reference": "order-1", "amount": 25000,
                    "currency": "NGN", "status": raw,
                    "gateway_response": "Successful", "channel": "card",
                    "customer": {"email": "customer@example.com"}}}, {})
            receipt = provider.verify_charge(
                "order-1", expected_amount_minor=250_00,
                expected_currency="NGN")
            self.assertEqual(receipt["status"], expected)
            self.assertEqual(receipt["amount_minor"], 25000)
        with self.assertRaises(PaymentError) as ctx:
            provider.verify_charge("order-1", expected_amount_minor=1)
        self.assertEqual(ctx.exception.code, "provider_amount_mismatch")
        with self.assertRaises(PaymentError) as ctx:
            provider.verify_charge("order-1", expected_currency="USD")
        self.assertEqual(ctx.exception.code, "provider_currency_mismatch")

    def test_unsupported_currency_and_bad_inputs_never_hit_network(self):
        provider = self.paystack()
        for call in (
                lambda: provider.charge(
                    reference="x1", amount_minor=100, currency="EUR",
                    payer="a@example.com"),
                lambda: provider.charge(
                    reference="bad ref!", amount_minor=100,
                    currency="NGN", payer="a@example.com"),
                lambda: provider.charge(
                    reference="x2", amount_minor=100, currency="NGN",
                    payer="not-an-email"),
                lambda: provider.charge(
                    reference="x3", amount_minor=100, currency="NGN",
                    payer="a@example.com",
                    metadata={"api_key": "nope"})):
            with self.assertRaises(PaymentError):
                call()
        self.assertEqual(self.mock.requests, [])
        # "shipping" contains "pin" but is not secret-shaped.
        self.mock.routes[("POST", "/transaction/initialize")] = (
            200, {"status": True, "message": "ok", "data": {
                "authorization_url": "https://checkout.example.com/x",
                "access_code": "mock", "reference": "ship-1"}}, {})
        provider.charge(reference="ship-1", amount_minor=100,
                        currency="NGN", payer="a@example.com",
                        metadata={"shipping_id": "s1"})


class PaystackRefundTransferTest(AdapterTestCase):
    def test_refund_shape_partial_and_full(self):
        self.mock.routes[("POST", "/refund")] = (
            200, {"status": True, "message": "Refund has been queued",
                  "data": {"id": 7, "amount": 10000, "currency": "NGN",
                           "status": "pending"}}, {})
        provider = self.paystack()
        receipt = provider.refund(reference="refund-1",
                                  charge_reference="order-1",
                                  amount_minor=100_00, currency="NGN")
        self.assertEqual(receipt["status"], "pending")
        self.assertEqual(self.mock.last("POST", "/refund")["json"], {
            "transaction": "order-1", "currency": "NGN",
            "amount": 10000})
        provider.refund(reference="refund-2", charge_reference="order-1",
                        amount_minor=None, currency="NGN")
        self.assertNotIn("amount",
                         self.mock.last("POST", "/refund")["json"])

    def test_recipient_transfer_and_verify_shapes(self):
        self.mock.routes[("POST", "/transferrecipient")] = (
            201, {"status": True, "message": "Transfer recipient created",
                  "data": {"recipient_code": "RCP_mock123"}}, {})
        self.mock.routes[("POST", "/transfer")] = (
            200, {"status": True, "message": "Transfer has been queued",
                  "data": {"id": 9, "reference": "payout-1",
                           "amount": 50000, "currency": "NGN",
                           "status": "pending",
                           "transfer_code": "TRF_mock"}}, {})
        self.mock.routes[("GET", "/transfer/verify/payout-1")] = (
            200, {"status": True, "message": "ok", "data": {
                "id": 9, "reference": "payout-1", "amount": 50000,
                "currency": "NGN", "status": "success",
                "transfer_code": "TRF_mock"}}, {})
        provider = self.paystack()
        receipt = provider.payout(
            reference="payout-1", amount_minor=500_00, currency="NGN",
            payee={"name": "Ada Barber", "account_number": "0123456789",
                   "bank_code": "058"},
            metadata={"reason": "weekly payout"})
        self.assertEqual(receipt["status"], "pending")
        self.assertEqual(
            self.mock.last("POST", "/transferrecipient")["json"], {
                "type": "nuban", "name": "Ada Barber",
                "account_number": "0123456789", "bank_code": "058",
                "currency": "NGN"})
        self.assertEqual(self.mock.last("POST", "/transfer")["json"], {
            "source": "balance", "amount": 50000,
            "recipient": "RCP_mock123", "reference": "payout-1",
            "currency": "NGN", "reason": "weekly payout"})
        self.assertNotIn("0123456789", json.dumps(receipt))
        verified = provider.verify_transfer("payout-1")
        self.assertEqual(verified["status"], "succeeded")
        with self.assertRaises(PaymentError) as ctx:
            provider.payout(reference="payout-2", amount_minor=100,
                            currency="NGN", payee="Ada")
        self.assertEqual(ctx.exception.code, "invalid_payee")


class FlutterwaveChargeTest(AdapterTestCase):
    def setUp(self):
        super().setUp()
        self.mock.routes[("POST", "/payments")] = (
            200, {"status": "success", "message": "Hosted Link",
                  "data": {"link": "https://checkout.flutterwave.com/"
                                   "mock"}}, {})

    def test_initialize_major_amount_exact_number_and_replay(self):
        provider = self.flutterwave()
        receipt = provider.charge(
            reference="order-9", amount_minor=1999, currency="NGN",
            payer={"email": "customer@example.com", "name": "Customer"},
            metadata={"redirect_url": "https://shop.example.com/done"})
        self.assertEqual(receipt["status"], "pending")
        request = self.mock.last("POST", "/payments")
        self.assertEqual(request["headers"]["Authorization"],
                         f"Bearer {FLUTTER_SECRET}")
        self.assertIn(b'"amount":19.99', request["raw"])  # raw number
        self.assertEqual(request["json"]["amount"], 19.99)
        self.assertEqual(request["json"]["tx_ref"], "order-9")
        self.assertEqual(request["json"]["customer"],
                         {"email": "customer@example.com",
                          "name": "Customer"})
        replay = provider.charge(
            reference="order-9", amount_minor=1999, currency="NGN",
            payer="customer@example.com")
        self.assertTrue(replay["replayed"])
        self.assertEqual(self.mock.count("POST", "/payments"), 1)

    def test_verify_by_reference_and_id(self):
        provider = self.flutterwave()
        body = {"status": "success", "message": "ok", "data": {
            "id": 12345, "tx_ref": "order-9", "flw_ref": "FLW-MOCK",
            "amount": 19.99, "charged_amount": 20.49, "currency": "NGN",
            "status": "successful",
            "customer": {"email": "customer@example.com"}}}
        self.mock.routes[("GET", "/transactions/verify_by_reference")] = \
            (200, body, {})
        self.mock.routes[("GET", "/transactions/12345/verify")] = \
            (200, body, {})
        receipt = provider.verify_charge(
            "order-9", expected_amount_minor=1999,
            expected_currency="NGN")
        self.assertEqual(receipt["status"], "succeeded")
        self.assertEqual(receipt["amount_minor"], 1999)
        self.assertEqual(receipt["charged_amount_minor"], 2049)
        self.assertEqual(receipt["provider_id"], 12345)
        by_id = provider.verify_charge(transaction_id=12345)
        self.assertEqual(by_id["reference"], "order-9")
        with self.assertRaises(PaymentError) as ctx:
            provider.verify_charge("order-9", expected_amount_minor=2000)
        self.assertEqual(ctx.exception.code, "provider_amount_mismatch")

    def test_zero_decimal_currency_and_eur_supported(self):
        provider = self.flutterwave()
        provider.charge(reference="ugx-1", amount_minor=500,
                        currency="UGX", payer="a@example.com")
        self.assertIn(b'"amount":500',
                      self.mock.last("POST", "/payments")["raw"])
        provider.charge(reference="eur-1", amount_minor=1234,
                        currency="EUR", payer="a@example.com")
        self.assertEqual(self.mock.last("POST", "/payments")
                         ["json"]["currency"], "EUR")


class FlutterwaveRefundTransferTest(AdapterTestCase):
    def test_refund_needs_numeric_id_and_major_shape(self):
        provider = self.flutterwave()
        with self.assertRaises(PaymentError) as ctx:
            provider.refund(reference="refund-1",
                            charge_reference="order-9",
                            amount_minor=500, currency="NGN")
        self.assertEqual(ctx.exception.code, "invalid_reference")
        self.assertIn("verify_charge",
                      ctx.exception.diagnostic["repair"])
        self.assertEqual(self.mock.requests, [])
        self.mock.routes[("POST", "/transactions/12345/refund")] = (
            200, {"status": "success", "message": "Refund initiated",
                  "data": {"id": 55, "tx_id": 12345,
                           "amount_refunded": 5.00,
                           "status": "completed"}}, {})
        receipt = provider.refund(reference="refund-1",
                                  charge_reference=12345,
                                  amount_minor=500, currency="NGN")
        self.assertEqual(receipt["status"], "succeeded")
        self.assertEqual(receipt["amount_minor"], 500)
        self.assertIn(b'"amount":5.00',
                      self.mock.last("POST",
                                     "/transactions/12345/refund")["raw"])

    def test_transfer_and_verify_shapes(self):
        self.mock.routes[("POST", "/transfers")] = (
            200, {"status": "success", "message": "Transfer Queued",
                  "data": {"id": 777, "reference": "payout-9",
                           "amount": 500, "currency": "NGN",
                           "status": "NEW"}}, {})
        self.mock.routes[("GET", "/transfers/777")] = (
            200, {"status": "success", "message": "ok", "data": {
                "id": 777, "reference": "payout-9", "amount": 500,
                "currency": "NGN", "status": "SUCCESSFUL"}}, {})
        provider = self.flutterwave()
        receipt = provider.payout(
            reference="payout-9", amount_minor=500_00, currency="NGN",
            payee={"bank_code": "044", "account_number": "0123456789",
                   "name": "Ada Barber"},
            metadata={"narration": "weekly payout"})
        self.assertEqual(receipt["status"], "pending")
        self.assertEqual(receipt["provider_id"], 777)
        body = self.mock.last("POST", "/transfers")["json"]
        self.assertEqual(body["account_bank"], "044")
        self.assertEqual(body["amount"], 500)
        self.assertEqual(body["reference"], "payout-9")
        self.assertNotIn("0123456789", json.dumps(receipt))
        verified = provider.verify_transfer(777)
        self.assertEqual(verified["status"], "succeeded")
        self.assertEqual(verified["amount_minor"], 50000)
        with self.assertRaises(PaymentError):
            provider.payout(reference="payout-10", amount_minor=100,
                            currency="NGN", payee="Ada")


class ErrorMappingTest(AdapterTestCase):
    def test_http_errors_map_to_structured_diagnostics(self):
        cases = [(400, "provider_validation_error", False),
                 (401, "provider_auth_error", False),
                 (404, "provider_not_found", False),
                 (409, "provider_conflict", False),
                 (422, "provider_validation_error", False),
                 (429, "provider_rate_limited", True),
                 (500, "provider_unavailable", True)]
        for http_status, code, retryable in cases:
            self.mock.routes[("POST", "/transaction/initialize")] = (
                http_status,
                {"status": False,
                 "message": f"mock failure {PAYSTACK_SECRET}"},
                {"Retry-After": "30"} if http_status == 429 else {})
            provider = self.paystack()
            with self.assertRaises(PaymentError) as ctx:
                provider.charge(reference=f"err-{http_status}",
                                amount_minor=100, currency="NGN",
                                payer="a@example.com")
            err = ctx.exception
            self.assertEqual(err.code, code, http_status)
            self.assertEqual(err.diagnostic["http_status"], http_status)
            self.assertEqual(err.diagnostic["provider"], "paystack")
            self.assertEqual(err.diagnostic["operation"], "charge")
            self.assertEqual(err.diagnostic["retryable"], retryable)
            self.assertNotIn(PAYSTACK_SECRET, str(err))
            self.assertNotIn(PAYSTACK_SECRET,
                             json.dumps(err.diagnostic))
            if http_status == 429:
                self.assertEqual(err.diagnostic["retry_after"], "30")
            if http_status == 500:
                self.assertTrue(err.diagnostic["outcome_unknown"])

    def test_envelope_failure_malformed_and_redirect(self):
        provider = self.paystack()
        self.mock.routes[("POST", "/transaction/initialize")] = (
            200, {"status": False, "message": "Invalid amount"}, {})
        with self.assertRaises(PaymentError) as ctx:
            provider.charge(reference="env-1", amount_minor=100,
                            currency="NGN", payer="a@example.com")
        self.assertEqual(ctx.exception.code, "provider_validation_error")
        self.mock.routes[("POST", "/transaction/initialize")] = (
            200, b"<html>not json</html>", {})
        with self.assertRaises(PaymentError) as ctx:
            provider.charge(reference="env-2", amount_minor=100,
                            currency="NGN", payer="a@example.com")
        self.assertEqual(ctx.exception.code,
                         "provider_malformed_response")
        self.assertTrue(ctx.exception.diagnostic["outcome_unknown"])
        self.mock.routes[("GET", "/transaction/verify/env-3")] = (
            302, {"status": False, "message": "redirect"},
            {"Location": "https://evil.example.com/"})
        with self.assertRaises(PaymentError) as ctx:
            provider.verify_charge("env-3")
        self.assertEqual(ctx.exception.code,
                         "provider_redirect_refused")

    def test_flutterwave_envelope_failure(self):
        self.mock.routes[("POST", "/payments")] = (
            200, {"status": "error", "message": "Invalid currency",
                  "data": None}, {})
        with self.assertRaises(PaymentError) as ctx:
            self.flutterwave().charge(
                reference="fw-err", amount_minor=100, currency="NGN",
                payer="a@example.com")
        self.assertEqual(ctx.exception.code, "provider_validation_error")
        self.assertEqual(ctx.exception.diagnostic["provider"],
                         "flutterwave")

    def test_timeout_outcome_unknown_for_post(self):
        def slow(record):
            time.sleep(0.4)
            return 200, {"status": True, "message": "late", "data": {
                "reference": "slow-1"}}, {}
        self.mock.routes[("POST", "/transaction/initialize")] = slow
        provider = self.paystack(timeout=0.05)
        with self.assertRaises(PaymentError) as ctx:
            provider.charge(reference="slow-1", amount_minor=100,
                            currency="NGN", payer="a@example.com")
        self.assertEqual(ctx.exception.code, "provider_unavailable")
        self.assertTrue(ctx.exception.diagnostic["outcome_unknown"])
        self.assertIn("verify", ctx.exception.diagnostic["repair"])


class WebhookTest(AdapterTestCase):
    def paystack_event(self, event_id=1, paid_at=None, reference="order-1",
                       status="success"):
        payload = {"event": "charge.success", "data": {
            "id": event_id, "reference": reference, "amount": 25000,
            "currency": "NGN", "status": status,
            "paid_at": paid_at}}
        raw = json.dumps(payload).encode()
        signature = hmac.new(PAYSTACK_SECRET.encode(), raw,
                             hashlib.sha512).hexdigest()
        return raw, {"x-paystack-signature": signature}

    def test_paystack_hmac_sha512_valid_tampered_and_replay_refused(self):
        provider = self.paystack()
        from datetime import datetime, timezone
        paid_at = datetime.fromtimestamp(
            NOW[0], tz=timezone.utc).isoformat()
        raw, headers = self.paystack_event(paid_at=paid_at)
        self.assertTrue(provider.verify_webhook(
            raw, headers["x-paystack-signature"]))
        event = provider.handle_webhook(raw, headers)
        self.assertEqual(event["status"], "succeeded")
        self.assertEqual(event["amount_minor"], 25000)
        self.assertFalse(event["duplicate"])
        with self.assertRaises(PaymentError) as ctx:  # replay refused
            provider.handle_webhook(raw, headers)
        self.assertEqual(ctx.exception.code, "webhook_replay")
        tampered = raw.replace(b"25000", b"99999")
        with self.assertRaises(PaymentError) as ctx:
            provider.handle_webhook(tampered, headers)
        self.assertEqual(ctx.exception.code, "webhook_signature_invalid")
        with self.assertRaises(PaymentError):
            provider.handle_webhook(raw, {})  # missing signature

    def test_paystack_stale_timestamp_refused_fresh_event_ok(self):
        from datetime import datetime, timezone
        provider = self.paystack(webhook_tolerance_seconds=300)
        stale = datetime.fromtimestamp(
            NOW[0] - 3600, tz=timezone.utc).isoformat()
        raw, headers = self.paystack_event(event_id=2, paid_at=stale)
        with self.assertRaises(PaymentError) as ctx:
            provider.handle_webhook(raw, headers)
        self.assertEqual(ctx.exception.code,
                         "webhook_timestamp_out_of_window")
        fresh = datetime.fromtimestamp(
            NOW[0], tz=timezone.utc).isoformat()
        raw, headers = self.paystack_event(event_id=3, paid_at=fresh)
        self.assertEqual(provider.handle_webhook(raw, headers)["status"],
                         "succeeded")

    def flutter_event(self, event_id=1, created_at=None):
        payload = {"event": "charge.completed", "data": {
            "id": event_id, "tx_ref": "order-9", "amount": 19.99,
            "currency": "NGN", "status": "successful",
            "created_at": created_at}}
        return json.dumps(payload).encode(), {"verif-hash": FLUTTER_HASH}

    def test_flutterwave_verif_hash_replay_and_stale(self):
        from datetime import datetime, timezone
        provider = self.flutterwave()
        fresh = datetime.fromtimestamp(
            NOW[0], tz=timezone.utc).isoformat()
        raw, headers = self.flutter_event(created_at=fresh)
        self.assertTrue(provider.verify_webhook(raw, FLUTTER_HASH))
        self.assertFalse(provider.verify_webhook(raw, "wrong-hash"))
        event = provider.handle_webhook(raw, headers)
        self.assertEqual(event["amount_minor"], 1999)
        self.assertTrue(event["requires_api_verification"])
        with self.assertRaises(PaymentError) as ctx:
            provider.handle_webhook(raw, headers)
        self.assertEqual(ctx.exception.code, "webhook_replay")
        with self.assertRaises(PaymentError) as ctx:
            provider.handle_webhook(raw, {"verif-hash": "wrong"})
        self.assertEqual(ctx.exception.code, "webhook_signature_invalid")
        stale = datetime.fromtimestamp(
            NOW[0] - 86400, tz=timezone.utc).isoformat()
        raw, headers = self.flutter_event(event_id=2, created_at=stale)
        with self.assertRaises(PaymentError) as ctx:
            provider.handle_webhook(raw, headers)
        self.assertEqual(ctx.exception.code,
                         "webhook_timestamp_out_of_window")

    def test_flutterwave_webhook_without_hash_refused(self):
        provider = self.flutterwave(webhook_secret_hash=None)
        with self.assertRaises(PaymentError) as ctx:
            provider.verify_webhook(b"{}", "anything")
        self.assertEqual(ctx.exception.code, "webhook_not_configured")

    def test_replay_guard_shared_store_and_fail_closed(self):
        store = {}
        first = WebhookReplayGuard(clock=lambda: NOW[0], store=store)
        second = WebhookReplayGuard(clock=lambda: NOW[0], store=store)
        first.check_and_record("evt-1", timestamp=NOW[0])
        with self.assertRaises(PaymentError) as ctx:
            second.check_and_record("evt-1", timestamp=NOW[0])
        self.assertEqual(ctx.exception.code, "webhook_replay")
        tiny = WebhookReplayGuard(clock=lambda: NOW[0], max_entries=1)
        tiny.check_and_record("a")
        with self.assertRaises(PaymentError) as ctx:
            tiny.check_and_record("b")
        self.assertEqual(ctx.exception.code, "webhook_replay_store_full")


class MandateIntegrationTest(AdapterTestCase):
    def test_pending_initialize_counts_against_mandate(self):
        self.mock.routes[("POST", "/transaction/initialize")] = (
            200, {"status": True, "message": "ok", "data": {
                "authorization_url": "https://checkout.example.com/x",
                "access_code": "mock",
                "reference": "ignored-by-service"}}, {})
        service = PaymentService(provider=self.paystack(),
                                 clock=lambda: NOW[0])
        mandate = service.mandates.grant(
            actor="Owner", operations=["charge"],
            per_transaction_limit_minor=500_00,
            total_limit_minor=500_00, currency="NGN")
        # The service generates its own reference; the mock echoes a
        # different one, so use a route that echoes the request ref.
        def echo(record):
            return 200, {"status": True, "message": "ok", "data": {
                "authorization_url": "https://checkout.example.com/x",
                "access_code": "mock",
                "reference": record["json"]["reference"]}}, {}
        self.mock.routes[("POST", "/transaction/initialize")] = echo
        receipt = service.charge(
            mandate_id=mandate["id"], actor="Owner",
            amount_minor=500_00, payer="customer@example.com",
            idempotency_key="k1")
        self.assertEqual(receipt["status"], "pending")
        self.assertEqual(service.mandates.get(mandate["id"])
                         ["spent_minor"], 500_00)
        with self.assertRaises(PaymentError) as ctx:
            service.charge(mandate_id=mandate["id"], actor="Owner",
                           amount_minor=1_00,
                           payer="customer@example.com",
                           idempotency_key="k2")
        self.assertEqual(ctx.exception.code, "mandate_limit_exceeded")


if __name__ == "__main__":
    unittest.main()
