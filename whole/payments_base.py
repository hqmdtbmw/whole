"""Shared payment primitives: errors, money conversion, replay guard.

Stdlib only. Amounts inside Whole are always integer minor units
(kobo/cents). Conversion to/from a provider's major-unit amount goes
through :class:`decimal.Decimal` and is exact: floats are refused so
binary floating point can never invent or lose a kobo.
"""
import hashlib
import hmac
import json
import re
import threading
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

OPERATIONS = ("charge", "refund", "payout")

# ISO 4217 minor-unit exponents for the currencies the adapters may
# meet. An unknown currency is refused rather than guessed at 2.
CURRENCY_EXPONENTS = {
    "NGN": 2, "GHS": 2, "KES": 2, "ZAR": 2, "USD": 2, "EUR": 2,
    "GBP": 2, "TZS": 2, "ZMW": 2, "MWK": 2, "MZN": 2, "AOA": 2,
    "EGP": 2, "MAD": 2, "SLL": 2, "ETB": 2, "ZWL": 2, "BWP": 2,
    "MUR": 2, "SCR": 2, "GMD": 2, "LRD": 2, "CDF": 2, "DJF": 0,
    "UGX": 0, "RWF": 0, "XOF": 0, "XAF": 0, "JPY": 0, "KRW": 0,
    "VND": 0, "CLP": 0, "ISK": 0, "KMF": 0, "PYG": 0, "VUV": 0,
}

_REFERENCE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9\-._=]{0,99}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class PaymentError(Exception):
    """Structured payment refusal: code + human message + diagnostic.

    ``diagnostic`` is a plain dict safe to log/return to an agent:
    {code, message, provider, operation, http_status, provider_code,
    retryable, outcome_unknown, repair}. It must never contain a
    secret; adapters scrub provider messages before putting them here.
    """

    def __init__(self, code, message, diagnostic=None):
        self.code = code
        self.diagnostic = {"code": code, "message": message}
        if diagnostic:
            self.diagnostic.update(diagnostic)
            self.diagnostic["code"] = code
            self.diagnostic["message"] = message
        super().__init__(f"{code}: {message}")


class ProviderNotConfigured(PaymentError):
    def __init__(self, provider):
        super().__init__(
            "provider_not_configured",
            f"{provider} adapter is not configured: it refuses to run "
            "without explicit configuration (enabled=True plus a secret "
            "supplied through a secure flow). No keys are stored in the "
            "repo, no network call was made, no real money moved. The "
            "sandbox/cash-only default remains until a human chooses a "
            "provider.",
            diagnostic={"provider": provider, "retryable": False,
                        "outcome_unknown": False,
                        "repair": "choose a provider, supply its secret "
                                  "via a secure flow, and construct the "
                                  "adapter with enabled=True"})


def canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, default=str).encode("utf-8")


def normalize_currency(currency):
    if not isinstance(currency, str):
        raise PaymentError("invalid_currency",
                           "currency must be a 3-letter code, e.g. NGN")
    code = currency.strip().upper()
    if len(code) != 3 or not code.isalpha():
        raise PaymentError("invalid_currency",
                           "currency must be a 3-letter code, e.g. NGN")
    if code not in CURRENCY_EXPONENTS:
        raise PaymentError(
            "invalid_currency",
            f"currency {code} has no known minor-unit exponent; "
            "refusing to guess",
            diagnostic={"repair": "use a supported currency or add its "
                                  "ISO 4217 exponent deliberately"})
    return code


def check_amount(amount_minor, currency):
    """Validate integer minor units; return the normalized currency."""
    code = normalize_currency(currency)
    if isinstance(amount_minor, bool) or not isinstance(amount_minor, int):
        raise PaymentError(
            "invalid_amount",
            "amount_minor must be an integer of minor units (kobo/cents)")
    if amount_minor <= 0:
        raise PaymentError("invalid_amount", "amount_minor must be > 0")
    return code


def currency_exponent(currency):
    return CURRENCY_EXPONENTS[normalize_currency(currency)]


def minor_to_major(amount_minor, currency):
    """Exact Decimal major amount, e.g. 1999 kobo -> Decimal('19.99')."""
    code = check_amount(amount_minor, currency)
    exp = CURRENCY_EXPONENTS[code]
    return (Decimal(amount_minor) / (Decimal(10) ** exp)).quantize(
        Decimal(1).scaleb(-exp))


def major_to_minor(amount, currency):
    """Exact integer minor units from a Decimal/str/int major amount.

    Floats and amounts with more precision than the currency allows
    (e.g. NGN 1.001, JPY 100.5) are refused, never rounded.
    """
    code = normalize_currency(currency)
    if isinstance(amount, bool) or isinstance(amount, float):
        raise PaymentError(
            "invalid_amount",
            "major amount must be Decimal/str/int, never float")
    try:
        value = amount if isinstance(amount, Decimal) else Decimal(
            str(amount).strip())
    except (InvalidOperation, ValueError, AttributeError):
        raise PaymentError("invalid_amount",
                           f"unparseable major amount {amount!r}")
    if not value.is_finite() or value <= 0:
        raise PaymentError("invalid_amount", "amount must be > 0")
    exp = CURRENCY_EXPONENTS[code]
    scaled = value * (Decimal(10) ** exp)
    if scaled != scaled.to_integral_value():
        raise PaymentError(
            "invalid_amount",
            f"{value} {code} has more precision than {exp} decimal "
            "places; refusing to round money")
    return int(scaled)


def validate_reference(reference, provider="provider"):
    if not isinstance(reference, str) \
            or not _REFERENCE_RE.match(reference):
        raise PaymentError(
            "invalid_reference",
            "reference must be 1-100 chars of [A-Za-z0-9-._=] starting "
            "alphanumeric; it is the idempotency key, so generate it "
            "once per payment and reuse it on retry",
            diagnostic={"provider": provider, "retryable": False,
                        "outcome_unknown": False,
                        "repair": "generate a fresh unique reference "
                                  "for this payment"})
    return reference


def validate_email(email, provider="provider"):
    if not isinstance(email, str) or not _EMAIL_RE.match(email.strip()):
        raise PaymentError(
            "invalid_payer",
            "payer email is required and must look like an email "
            "address for hosted checkout",
            diagnostic={"provider": provider, "retryable": False,
                        "outcome_unknown": False,
                        "repair": "pass payer as an email string or "
                                  "{'email': ..., 'name': ...}"})
    return email.strip()


class PaymentProvider:
    """Adapter interface. Implementations return receipt dicts:
    {reference, operation, amount_minor, currency, status, provider}.
    Status is one of succeeded/failed/pending/refunded. A hosted
    checkout *initialize* is ``pending`` until verified/webhooked;
    it is never ``succeeded`` on the strength of initialization."""

    name = "abstract"

    def charge(self, *, reference, amount_minor, currency, payer,
               metadata=None):
        raise NotImplementedError

    def refund(self, *, reference, charge_reference, amount_minor,
               currency, metadata=None):
        raise NotImplementedError

    def payout(self, *, reference, amount_minor, currency, payee,
               metadata=None):
        raise NotImplementedError

    def verify_webhook(self, payload, signature):
        raise NotImplementedError


def parse_timestamp(value):
    """Epoch seconds from an epoch number or ISO-8601 string, else None."""
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        # Milliseconds since epoch would be ~1e12; normalize those.
        return value / 1000.0 if value > 1e11 else float(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return parse_timestamp(float(text))
        except ValueError:
            pass
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    return None


class WebhookReplayGuard:
    """Dedupe + timestamp-window replay protection for webhooks.

    First delivery of an event key is recorded and allowed; a second
    delivery of the same key is *refused* with ``webhook_replay``
    (the caller may ack it to the provider to stop retries, but must
    not apply it again). If the payload carries a timestamp and it is
    outside ``tolerance_seconds`` of the local clock, the delivery is
    refused as stale/future-dated. ``tolerance_seconds=None`` disables
    only the timestamp check; dedupe always applies.

    The default store is in-memory: it does not survive a restart and
    is not shared between processes. Production must pass a shared
    persistent ``store`` mapping (key-hash -> seen-at epoch) or wrap
    this guard with a database unique constraint on the event key.
    Keys are stored SHA-256 hashed so references are not kept raw.
    """

    def __init__(self, clock=time.time, tolerance_seconds=300,
                 retention_seconds=7 * 24 * 3600, max_entries=10000,
                 store=None):
        self._clock = clock
        self.tolerance_seconds = tolerance_seconds
        self.retention_seconds = retention_seconds
        self.max_entries = max_entries
        self._store = {} if store is None else store
        self._lock = threading.Lock()

    def check_and_record(self, event_key, timestamp=None, provider=None):
        if not event_key:
            raise PaymentError(
                "invalid_webhook", "webhook has no event id/reference "
                "to dedupe on; refusing to apply it",
                diagnostic={"provider": provider, "retryable": False,
                            "outcome_unknown": False})
        now = self._clock()
        if timestamp is not None and self.tolerance_seconds is not None:
            if abs(now - timestamp) > self.tolerance_seconds:
                raise PaymentError(
                    "webhook_timestamp_out_of_window",
                    "webhook timestamp is outside the accepted window; "
                    "treating as a replay or a badly delayed delivery "
                    "and refusing to apply it",
                    diagnostic={"provider": provider, "retryable": False,
                                "outcome_unknown": False,
                                "repair": "verify the payment through "
                                          "the provider API instead of "
                                          "trusting this delivery"})
        digest = hashlib.sha256(str(event_key).encode("utf-8")).hexdigest()
        with self._lock:
            self._prune(now)
            if digest in self._store:
                raise PaymentError(
                    "webhook_replay",
                    "this webhook event was already applied; replay "
                    "refused",
                    diagnostic={"provider": provider, "retryable": False,
                                "outcome_unknown": False,
                                "repair": "ack the duplicate to stop "
                                          "provider retries; do not "
                                          "apply it again"})
            if len(self._store) >= self.max_entries:
                raise PaymentError(
                    "webhook_replay_store_full",
                    "replay store is full of unexpired events; failing "
                    "closed rather than forgetting recent events",
                    diagnostic={"provider": provider, "retryable": True,
                                "outcome_unknown": False,
                                "repair": "use a persistent replay "
                                          "store with retention"})
            self._store[digest] = now
        return True

    def _prune(self, now):
        if self.retention_seconds is None:
            return
        expired = [k for k, seen in self._store.items()
                   if now - seen > self.retention_seconds]
        for key in expired:
            del self._store[key]


def scrub_secret(text, secret):
    """Remove a secret value from provider-supplied text before use."""
    if not text:
        return text
    cleaned = str(text)
    if secret:
        cleaned = cleaned.replace(str(secret), "[redacted]")
    return cleaned[:300]


def secrets_equal(a, b):
    if not a or not b or not isinstance(a, str) or not isinstance(b, str):
        return False
    return hmac.compare_digest(a, b)
