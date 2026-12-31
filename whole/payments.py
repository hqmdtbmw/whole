"""Payments + consent mandates (stdlib only, sandbox by default).

No real money moves by default. ``SandboxProvider`` is a deterministic
local ledger and remains the default provider. ``PaystackProvider`` and
``FlutterwaveProvider`` (whole/payments_adapters.py) are complete
against their documented API shapes but mock-tested only, hold no keys
in the repo, and refuse every operation with
:class:`ProviderNotConfigured` unless explicitly configured
(``enabled=True`` plus a secret supplied through a secure flow).
Daniel has not chosen a provider; the recommendation on record is
cash-only/sandbox by default, Paystack first if chosen, Flutterwave
as the alternative. See docs/PAYMENTS.md.

Consent mandates are the authority to move money: a mandate names the
granting actor, the operations allowed (charge/refund/payout), a
per-transaction limit, a total limit, a currency, an expiry and a
revocation flag. ``PaymentService`` refuses any movement without a live
mandate that covers it, is idempotent per (mandate, operation,
idempotency_key), and appends every attempt outcome to an audit log.
A ``pending`` receipt (hosted checkout initialized, transfer queued)
counts against the mandate total like a succeeded one: it is an
authorization hold, released only by a deliberate reconciliation, so
many pending charges cannot walk around the total limit. Initialize
is never settlement: fulfil only after provider verification.

Amounts are integer minor units (kobo/cents) to avoid float money.
Sandbox webhooks are HMAC-SHA256 over the canonical JSON body;
provider webhooks use each provider's own scheme plus replay
protection (whole/payments_adapters.py, whole/payments_base.py).
"""
import hashlib
import hmac
import threading
import time
import uuid

from whole.payments_adapters import FlutterwaveProvider, PaystackProvider
from whole.payments_base import (
    OPERATIONS, CURRENCY_EXPONENTS, PaymentError, PaymentProvider,
    ProviderNotConfigured, WebhookReplayGuard, canonical as _canonical,
    check_amount as _check_amount, currency_exponent, major_to_minor,
    minor_to_major, normalize_currency)

__all__ = [
    "OPERATIONS", "CURRENCY_EXPONENTS", "PaymentError",
    "ProviderNotConfigured", "PaymentProvider", "SandboxProvider",
    "PaystackProvider", "FlutterwaveProvider", "MandateStore",
    "PaymentService", "WebhookReplayGuard", "currency_exponent",
    "major_to_minor", "minor_to_major", "normalize_currency"]


class SandboxProvider(PaymentProvider):
    """Deterministic local ledger. No network, no real money.

    Test declines (documented, deterministic): a payer/payee identifier
    containing ``decline`` fails; amounts ending in 13 minor units fail
    with ``sandbox_decline``. Everything else succeeds. References are
    idempotent: replaying a reference returns the original receipt.
    Refunds cannot exceed the original charge minus prior refunds.
    Webhooks are HMAC-signed with ``webhook_secret`` (local only).
    """

    name = "sandbox"

    def __init__(self, webhook_secret=b"whole-sandbox-webhook-secret"):
        if isinstance(webhook_secret, str):
            webhook_secret = webhook_secret.encode("utf-8")
        self._webhook_secret = webhook_secret
        self._lock = threading.Lock()
        self._receipts = {}          # reference -> receipt
        self._refunded = {}          # charge_reference -> minor refunded
        self.ledger = []             # append-only receipts, in order

    def _declines(self, party, amount_minor):
        return "decline" in str(party or "").lower() \
            or amount_minor % 100 == 13

    def _record(self, receipt):
        self._receipts[receipt["reference"]] = receipt
        self.ledger.append(receipt)
        return dict(receipt)

    def _replay(self, reference, operation, amount_minor, currency):
        existing = self._receipts.get(reference)
        if existing is None:
            return None
        if (existing["operation"] != operation
                or existing["amount_minor"] != amount_minor
                or existing["currency"] != currency):
            raise PaymentError(
                "idempotency_conflict",
                f"reference {reference!r} was already used for a "
                "different payment")
        replay = dict(existing)
        replay["replayed"] = True
        return replay

    def charge(self, *, reference, amount_minor, currency, payer,
               metadata=None):
        currency = _check_amount(amount_minor, currency)
        with self._lock:
            replay = self._replay(reference, "charge", amount_minor,
                                   currency)
            if replay:
                return replay
            failed = self._declines(payer, amount_minor)
            return self._record({
                "reference": reference, "operation": "charge",
                "amount_minor": amount_minor, "currency": currency,
                "payer": payer, "provider": self.name,
                "status": "failed" if failed else "succeeded",
                "failure_code": "sandbox_decline" if failed else None,
                "metadata": dict(metadata or {}),
                "created_at": time.time(), "replayed": False})

    def refund(self, *, reference, charge_reference, amount_minor,
               currency, metadata=None):
        currency = _check_amount(amount_minor, currency)
        with self._lock:
            replay = self._replay(reference, "refund", amount_minor,
                                   currency)
            if replay:
                return replay
            charge = self._receipts.get(charge_reference)
            if charge is None or charge["operation"] != "charge" \
                    or charge["status"] != "succeeded":
                raise PaymentError(
                    "unknown_charge",
                    f"no succeeded charge {charge_reference!r} to refund")
            if charge["currency"] != currency:
                raise PaymentError("currency_mismatch",
                                   "refund currency must match the charge")
            already = self._refunded.get(charge_reference, 0)
            if already + amount_minor > charge["amount_minor"]:
                raise PaymentError(
                    "refund_exceeds_charge",
                    f"refund {amount_minor} + prior {already} exceeds "
                    f"charge {charge['amount_minor']}")
            self._refunded[charge_reference] = already + amount_minor
            return self._record({
                "reference": reference, "operation": "refund",
                "charge_reference": charge_reference,
                "amount_minor": amount_minor, "currency": currency,
                "provider": self.name, "status": "succeeded",
                "failure_code": None,
                "metadata": dict(metadata or {}),
                "created_at": time.time(), "replayed": False})

    def payout(self, *, reference, amount_minor, currency, payee,
               metadata=None):
        currency = _check_amount(amount_minor, currency)
        with self._lock:
            replay = self._replay(reference, "payout", amount_minor,
                                   currency)
            if replay:
                return replay
            failed = self._declines(payee, amount_minor)
            return self._record({
                "reference": reference, "operation": "payout",
                "amount_minor": amount_minor, "currency": currency,
                "payee": payee, "provider": self.name,
                "status": "failed" if failed else "succeeded",
                "failure_code": "sandbox_decline" if failed else None,
                "metadata": dict(metadata or {}),
                "created_at": time.time(), "replayed": False})

    def sign_webhook(self, payload) -> str:
        """Local test helper: the signature a real provider would send."""
        return hmac.new(self._webhook_secret, _canonical(payload),
                        hashlib.sha256).hexdigest()

    def verify_webhook(self, payload, signature) -> bool:
        if not signature or not isinstance(signature, str):
            return False
        return hmac.compare_digest(signature, self.sign_webhook(payload))


# -- consent mandates -----------------------------------------------------------

class MandateStore:
    """Consent mandates: who approved what money movement, within limits."""

    def __init__(self, clock=time.time):
        self._clock = clock
        self._lock = threading.Lock()
        self._mandates = {}

    def grant(self, *, actor, operations, per_transaction_limit_minor,
              total_limit_minor, currency="NGN", ttl_seconds=None,
              purpose=""):
        ops = [op for op in operations if op in OPERATIONS]
        if not ops or len(ops) != len(list(operations)):
            raise PaymentError(
                "invalid_mandate",
                f"operations must be a non-empty subset of {OPERATIONS}")
        currency = _check_amount(per_transaction_limit_minor, currency)
        _check_amount(total_limit_minor, currency)
        if per_transaction_limit_minor > total_limit_minor:
            raise PaymentError(
                "invalid_mandate",
                "per-transaction limit cannot exceed the total limit")
        mandate = {
            "id": "mandate-" + uuid.uuid4().hex[:16],
            "actor": actor, "operations": ops,
            "per_transaction_limit_minor": per_transaction_limit_minor,
            "total_limit_minor": total_limit_minor,
            "currency": currency, "purpose": purpose,
            "spent_minor": 0, "revoked": False,
            "created_at": self._clock(),
            "expires_at": None if ttl_seconds is None
            else self._clock() + ttl_seconds,
        }
        with self._lock:
            self._mandates[mandate["id"]] = mandate
        return dict(mandate)

    def get(self, mandate_id):
        with self._lock:
            mandate = self._mandates.get(mandate_id)
            return dict(mandate) if mandate else None

    def revoke(self, mandate_id):
        with self._lock:
            mandate = self._mandates.get(mandate_id)
            if mandate is None or mandate["revoked"]:
                return False
            mandate["revoked"] = True
            return True

    def authorise(self, mandate_id, operation, amount_minor, currency):
        """Return the mandate if it covers this movement, else raise."""
        currency = _check_amount(amount_minor, currency)
        with self._lock:
            mandate = self._mandates.get(mandate_id)
            if mandate is None:
                raise PaymentError("mandate_required",
                                   "no such consent mandate")
            if mandate["revoked"]:
                raise PaymentError("mandate_revoked",
                                   "consent mandate was revoked")
            if mandate["expires_at"] is not None \
                    and self._clock() >= mandate["expires_at"]:
                raise PaymentError("mandate_expired",
                                   "consent mandate has expired")
            if operation not in mandate["operations"]:
                raise PaymentError(
                    "mandate_scope",
                    f"mandate does not allow {operation!r}; allowed: "
                    f"{mandate['operations']}")
            if currency != mandate["currency"]:
                raise PaymentError(
                    "mandate_currency",
                    f"mandate is in {mandate['currency']}, not {currency}")
            if amount_minor > mandate["per_transaction_limit_minor"]:
                raise PaymentError(
                    "mandate_limit_exceeded",
                    f"{amount_minor} exceeds per-transaction limit "
                    f"{mandate['per_transaction_limit_minor']}")
            if mandate["spent_minor"] + amount_minor \
                    > mandate["total_limit_minor"]:
                raise PaymentError(
                    "mandate_limit_exceeded",
                    f"total limit {mandate['total_limit_minor']} would "
                    f"be exceeded (spent {mandate['spent_minor']})")
            return dict(mandate)

    def record_spend(self, mandate_id, amount_minor):
        with self._lock:
            mandate = self._mandates[mandate_id]
            mandate["spent_minor"] += amount_minor
            return dict(mandate)


# -- service --------------------------------------------------------------------

class PaymentService:
    """Mandate-gated, idempotent, audited money movement over a provider."""

    def __init__(self, provider=None, mandates=None, clock=time.time):
        self.provider = provider or SandboxProvider()
        self.mandates = mandates or MandateStore(clock=clock)
        self._clock = clock
        self._lock = threading.Lock()
        self._by_key = {}        # (mandate, op, idempotency_key) -> receipt
        self._payments = {}      # reference -> receipt (+ mandate/actor)
        self._webhook_events = set()
        self.audit = []

    def _audit(self, event, **fields):
        entry = {"event": event, "at": self._clock(), **fields}
        self.audit.append(entry)
        return entry

    def _execute(self, operation, *, mandate_id, actor, amount_minor,
                 currency, idempotency_key, call, extra=None):
        currency = normalize_currency(currency)
        if not idempotency_key:
            raise PaymentError(
                "idempotency_key_required",
                "money movement requires an idempotency_key")
        key = (mandate_id, operation, idempotency_key)
        with self._lock:
            existing = self._by_key.get(key)
            if existing is not None:
                if existing["amount_minor"] != amount_minor \
                        or existing["currency"] != currency:
                    raise PaymentError(
                        "idempotency_conflict",
                        "idempotency_key reused for a different amount")
                replay = dict(existing)
                replay["replayed"] = True
                return replay
            mandate = self.mandates.authorise(
                mandate_id, operation, amount_minor, currency)
            if mandate["actor"] != actor:
                raise PaymentError(
                    "mandate_actor_mismatch",
                    f"mandate belongs to {mandate['actor']!r}, "
                    f"not {actor!r}")
            reference = f"{operation}-{uuid.uuid4().hex[:20]}"
            receipt = call(reference)
            receipt = dict(receipt)
            receipt.update({"mandate_id": mandate_id, "actor": actor,
                            "idempotency_key": idempotency_key,
                            **(extra or {})})
            if receipt["status"] in ("succeeded", "pending"):
                self.mandates.record_spend(mandate_id, amount_minor)
            self._by_key[key] = receipt
            self._payments[reference] = receipt
            self._audit(f"payment.{operation}", reference=reference,
                        mandate_id=mandate_id, actor=actor,
                        amount_minor=amount_minor, currency=currency,
                        status=receipt["status"])
            return dict(receipt)

    def charge(self, *, mandate_id, actor, amount_minor, currency="NGN",
               payer, idempotency_key, metadata=None):
        return self._execute(
            "charge", mandate_id=mandate_id, actor=actor,
            amount_minor=amount_minor, currency=currency,
            idempotency_key=idempotency_key,
            call=lambda ref: self.provider.charge(
                reference=ref, amount_minor=amount_minor,
                currency=currency, payer=payer, metadata=metadata),
            extra={"payer": payer})

    def refund(self, *, mandate_id, actor, charge_reference, amount_minor,
               currency="NGN", idempotency_key, metadata=None):
        return self._execute(
            "refund", mandate_id=mandate_id, actor=actor,
            amount_minor=amount_minor, currency=currency,
            idempotency_key=idempotency_key,
            call=lambda ref: self.provider.refund(
                reference=ref, charge_reference=charge_reference,
                amount_minor=amount_minor, currency=currency,
                metadata=metadata),
            extra={"charge_reference": charge_reference})

    def payout(self, *, mandate_id, actor, amount_minor, currency="NGN",
               payee, idempotency_key, metadata=None):
        return self._execute(
            "payout", mandate_id=mandate_id, actor=actor,
            amount_minor=amount_minor, currency=currency,
            idempotency_key=idempotency_key,
            call=lambda ref: self.provider.payout(
                reference=ref, amount_minor=amount_minor,
                currency=currency, payee=payee, metadata=metadata),
            extra={"payee": payee})

    def get(self, reference):
        receipt = self._payments.get(reference)
        return dict(receipt) if receipt else None

    def handle_webhook(self, payload, signature):
        """Verify a provider-shaped callback locally and apply it once.

        Payload: {event_id, type, reference, status}. Forged signatures
        are rejected; a duplicate event_id is an idempotent no-op.
        """
        if not isinstance(payload, dict) \
                or not payload.get("event_id") \
                or not payload.get("reference"):
            raise PaymentError("invalid_webhook",
                               "webhook needs event_id and reference")
        if not self.provider.verify_webhook(payload, signature):
            self._audit("webhook.rejected", event_id=payload["event_id"],
                        reason="bad_signature")
            raise PaymentError("webhook_signature_invalid",
                               "webhook signature does not verify")
        with self._lock:
            if payload["event_id"] in self._webhook_events:
                return {"ok": True, "duplicate": True,
                        "event_id": payload["event_id"]}
            self._webhook_events.add(payload["event_id"])
            receipt = self._payments.get(payload["reference"])
            status = payload.get("status")
            if receipt is not None and status in (
                    "succeeded", "failed", "pending", "refunded"):
                receipt["status"] = status
                receipt["webhook_status"] = status
            self._audit("webhook.applied", event_id=payload["event_id"],
                        reference=payload["reference"], status=status)
            return {"ok": True, "duplicate": False,
                    "event_id": payload["event_id"],
                    "reference": payload["reference"], "status": status}
