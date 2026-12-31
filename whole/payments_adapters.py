"""Paystack + Flutterwave adapters (rc5 provider readiness, stdlib only).

Mock-tested only: these adapters have been exercised against a local
mock HTTP server shaped like the providers' public documentation
(see docs/PAYMENTS.md for the doc-shape assumptions and their date).
They have NOT been live-verified, hold no keys in the repo, and
refuse to run without explicit configuration: ``enabled=True`` plus a
secret supplied by the caller through a secure flow. Daniel has not
chosen a provider; the sandbox/cash-only default is unchanged, and
constructing either adapter with no arguments (or with a secret but
without ``enabled=True``) preserves the old
:class:`ProviderNotConfigured` refusal on every operation.

Safety rails:
- The secret is only ever sent as a Bearer header to the provider's
  own HTTPS host (allowlisted) or to a localhost mock. Any other
  base URL, plain HTTP off localhost, or a redirect is refused, so a
  misconfiguration cannot leak the secret to a third party.
- Secrets never appear in receipts, errors, diagnostics or reprs;
  provider error text is scrubbed before it is surfaced.
- References are idempotency keys: replaying a reference with the
  same parameters returns the original receipt without a second HTTP
  call; reusing it with different parameters is a conflict. The
  cache is in-memory (see docs/PAYMENTS.md honest limits); provider
  reference uniqueness is the second line of defence.
- Hosted-checkout initialize returns ``pending``. Fulfilment must
  wait for ``verify_charge`` (amount + currency checked) or a
  signature-verified webhook, and even then re-verifying through the
  API is the recommended settlement check.
"""
import hashlib
import hmac
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from decimal import Decimal

from whole.payments_base import (
    PaymentError, PaymentProvider, ProviderNotConfigured,
    WebhookReplayGuard, canonical, check_amount, major_to_minor,
    minor_to_major, normalize_currency, parse_timestamp, scrub_secret,
    secrets_equal, validate_email, validate_reference)

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
_SECRET_METADATA_KEYS = ("secret", "password", "token", "api_key",
                         "apikey", "authorization", "pin", "otp")
_MAX_RESPONSE_BYTES = 1_000_000


def _dumps(body):
    """JSON with Decimal emitted as an exact raw number (19.99, not
    19.989999... and not the string "19.99")."""
    sentinel = "__whole_decimal_%s__" % uuid.uuid4().hex

    def convert(obj):
        if isinstance(obj, Decimal):
            return sentinel + format(obj, "f")
        if isinstance(obj, dict):
            return {k: convert(v) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            return [convert(v) for v in obj]
        return obj

    text = json.dumps(convert(body), separators=(",", ":"),
                      ensure_ascii=False)
    return re.sub(r'"%s(-?[0-9]+(?:\.[0-9]+)?)"' % sentinel,
                  r"\1", text).encode("utf-8")


def _check_metadata(metadata, provider):
    if metadata is None:
        return {}
    if not isinstance(metadata, dict):
        raise PaymentError("invalid_metadata", "metadata must be a dict",
                           diagnostic={"provider": provider})
    for key in metadata:
        lowered = str(key).lower()
        segments = set(re.split(r"[^a-z0-9]+", lowered)) - {""}
        if segments & set(_SECRET_METADATA_KEYS) \
                or lowered.replace("-", "_") in _SECRET_METADATA_KEYS:
            raise PaymentError(
                "invalid_metadata",
                f"metadata key {key!r} looks secret-shaped; secrets "
                "must never be sent as payment metadata",
                diagnostic={"provider": provider, "retryable": False,
                            "outcome_unknown": False})
    try:
        encoded = json.dumps(metadata)
    except (TypeError, ValueError):
        raise PaymentError("invalid_metadata",
                           "metadata must be JSON-serializable",
                           diagnostic={"provider": provider})
    if len(encoded) > 4096:
        raise PaymentError("invalid_metadata",
                           "metadata is too large (4 KiB cap)",
                           diagnostic={"provider": provider})
    return dict(metadata)


def _check_callback_url(url, provider):
    if url is None:
        return None
    parsed = urllib.parse.urlparse(str(url))
    if parsed.scheme == "https" and parsed.netloc:
        return str(url)
    if parsed.scheme == "http" and parsed.hostname in _LOCAL_HOSTS:
        return str(url)
    raise PaymentError(
        "invalid_callback_url",
        "callback/redirect URL must be https (http only on localhost)",
        diagnostic={"provider": provider, "retryable": False,
                    "outcome_unknown": False})


def _party_email(payer, provider):
    if isinstance(payer, dict):
        email = validate_email(payer.get("email"), provider)
        party = {"email": email}
        for field in ("name", "phonenumber", "phone"):
            if payer.get(field):
                party[field] = str(payer[field])
        return party
    return {"email": validate_email(payer, provider)}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # never follow: a redirect could leak the Bearer


class _HttpProvider(PaymentProvider):
    """Shared explicit-config, transport, error-mapping and
    idempotency machinery for the two provider adapters."""

    default_base_url = ""
    allowed_hosts = frozenset()
    supported_currencies = frozenset()
    secret_prefixes = ()          # ((prefix, environment), ...)

    def __init__(self, secret_key=None, *, enabled=False, base_url=None,
                 timeout=15.0, clock=time.time,
                 webhook_tolerance_seconds=300, replay_guard=None):
        self._secret = secret_key or None
        self._enabled = bool(enabled)
        self._timeout = timeout
        self._clock = clock
        self.environment = None
        self._base_url = (base_url or self.default_base_url).rstrip("/")
        self._replay_guard = replay_guard or WebhookReplayGuard(
            clock=clock, tolerance_seconds=webhook_tolerance_seconds)
        self._lock = threading.Lock()
        self._by_reference = {}   # reference -> (fingerprint, receipt)
        self._reference_locks = {}
        self._recipients = {}     # fingerprint -> recipient_code
        if self._enabled and self._secret:
            self._validate_config()

    # -- configuration -------------------------------------------------
    @property
    def configured(self):
        return bool(self._enabled and self._secret)

    def __repr__(self):
        return (f"<{type(self).__name__} configured={self.configured} "
                f"environment={self.environment!r} "
                f"base_url={self._base_url!r}>")

    def _validate_config(self):
        for prefix, environment in self.secret_prefixes:
            if str(self._secret).startswith(prefix):
                self.environment = environment
                break
        else:
            raise PaymentError(
                "invalid_provider_config",
                f"{self.name} secret does not have a recognized "
                "test/live prefix; refusing to guess which "
                "environment it belongs to",
                diagnostic={"provider": self.name, "retryable": False,
                            "outcome_unknown": False,
                            "repair": "supply the provider secret key "
                                      "through a secure flow"})
        parsed = urllib.parse.urlparse(self._base_url)
        if parsed.username or parsed.password:
            raise self._bad_base_url()
        host = parsed.hostname or ""
        if host in _LOCAL_HOSTS:
            if parsed.scheme not in ("http", "https"):
                raise self._bad_base_url()
        elif host in self.allowed_hosts:
            if parsed.scheme != "https":
                raise self._bad_base_url()
        else:
            raise self._bad_base_url()

    def _bad_base_url(self):
        return PaymentError(
            "invalid_provider_config",
            f"base_url for {self.name} must be the provider's HTTPS "
            "API host or a localhost mock; refusing to send the "
            "secret anywhere else",
            diagnostic={"provider": self.name, "retryable": False,
                        "outcome_unknown": False})

    def _require_configured(self):
        if not self.configured:
            raise ProviderNotConfigured(self.name)

    def _currency(self, currency, operation):
        code = normalize_currency(currency)
        if code not in self.supported_currencies:
            raise PaymentError(
                "unsupported_currency",
                f"{self.name} adapter does not support {code}; "
                f"supported: {sorted(self.supported_currencies)}",
                diagnostic={"provider": self.name,
                            "operation": operation, "retryable": False,
                            "outcome_unknown": False,
                            "repair": "charge in a supported currency "
                                      "or choose the other provider"})
        return code

    # -- idempotency ---------------------------------------------------
    def _idempotent(self, reference, fingerprint_obj, call):
        fingerprint = hashlib.sha256(canonical(fingerprint_obj)).hexdigest()
        with self._lock:
            ref_lock = self._reference_locks.setdefault(
                reference, threading.Lock())
        # Serialize only same-reference calls: a slow provider call
        # for one payment must not block unrelated payments, and a
        # concurrent replay of the same reference waits, then replays.
        with ref_lock:
            with self._lock:
                existing = self._by_reference.get(reference)
            if existing is not None:
                old_fingerprint, receipt = existing
                if old_fingerprint != fingerprint:
                    raise PaymentError(
                        "idempotency_conflict",
                        f"reference {reference!r} was already used "
                        "for a different payment",
                        diagnostic={"provider": self.name,
                                    "retryable": False,
                                    "outcome_unknown": False,
                                    "repair": "generate a fresh "
                                              "reference"})
                replay = dict(receipt)
                replay["replayed"] = True
                return replay
            receipt = call()
            with self._lock:
                self._by_reference[reference] = (fingerprint,
                                                 dict(receipt))
            return receipt

    # -- transport -----------------------------------------------------
    def _request(self, method, path, operation, body=None):
        self._require_configured()
        url = self._base_url + path
        data = _dumps(body) if body is not None else None
        request = urllib.request.Request(url, data=data, method=method)
        request.add_header("Authorization", f"Bearer {self._secret}")
        request.add_header("Accept", "application/json")
        request.add_header("User-Agent", "Whole payments adapter (rc5)")
        if data is not None:
            request.add_header("Content-Type", "application/json")
        opener = urllib.request.build_opener(_NoRedirect)
        try:
            with opener.open(request, timeout=self._timeout) as response:
                status = response.status
                raw = response.read(_MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            raw = exc.read(_MAX_RESPONSE_BYTES + 1)
            raise self._http_error(exc.code, raw, operation, method,
                                   exc.headers)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            unknown = method != "GET"
            raise PaymentError(
                "provider_unavailable",
                f"{self.name} request did not complete "
                f"({type(exc).__name__}); "
                + ("the payment outcome is UNKNOWN - verify by "
                   "reference before any retry, never blindly resend"
                   if unknown else "safe to retry the read"),
                diagnostic={"provider": self.name,
                            "operation": operation, "retryable": True,
                            "outcome_unknown": unknown,
                            "repair": "verify by reference first"
                                      if unknown else "retry"})
        if len(raw) > _MAX_RESPONSE_BYTES:
            raise self._malformed(operation, "response too large")
        payload = self._parse_json(raw, operation)
        if not self._envelope_ok(payload):
            raise self._envelope_error(payload, operation, status, method)
        return payload

    def _parse_json(self, raw, operation):
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise self._malformed(operation, "response is not JSON")
        if not isinstance(payload, dict):
            raise self._malformed(operation, "response is not an object")
        return payload

    def _malformed(self, operation, detail):
        return PaymentError(
            "provider_malformed_response",
            f"{self.name} returned a malformed response ({detail}); "
            "treating the outcome as unknown",
            diagnostic={"provider": self.name, "operation": operation,
                        "retryable": False, "outcome_unknown": True,
                        "repair": "verify by reference through the "
                                  "provider API/dashboard"})

    def _envelope_ok(self, payload):  # provider-specific
        raise NotImplementedError

    def _provider_message(self, payload):
        if isinstance(payload, dict):
            message = payload.get("message") or payload.get("error") \
                or ""
            data = payload.get("data")
            if not message and isinstance(data, dict):
                message = data.get("message") or ""
            return scrub_secret(message, self._secret)
        return ""

    def _map_status(self, http_status, operation, method, payload=None,
                    headers=None):
        message = self._provider_message(payload or {})
        provider_code = None
        if isinstance(payload, dict):
            provider_code = scrub_secret(
                payload.get("code") or payload.get("error_code") or "",
                self._secret) or None
        if http_status in (400, 422):
            code, retryable = "provider_validation_error", False
        elif http_status in (401, 403):
            code, retryable = "provider_auth_error", False
        elif http_status == 404:
            code, retryable = "provider_not_found", False
        elif http_status == 409:
            code, retryable = "provider_conflict", False
        elif http_status == 429:
            code, retryable = "provider_rate_limited", True
        elif http_status >= 500:
            code, retryable = "provider_unavailable", True
        elif 300 <= http_status < 400:
            code, retryable = "provider_redirect_refused", False
        else:
            code, retryable = "provider_error", False
        unknown = method != "GET" and http_status >= 500
        diagnostic = {"provider": self.name, "operation": operation,
                      "http_status": http_status,
                      "provider_code": provider_code,
                      "retryable": retryable, "outcome_unknown": unknown,
                      "repair": ("verify by reference before retrying"
                                 if unknown else
                                 "fix the request/configuration; do not "
                                 "retry unchanged" if not retryable
                                 else "retry with backoff, same "
                                      "reference")}
        if headers is not None and headers.get("Retry-After"):
            diagnostic["retry_after"] = scrub_secret(
                headers.get("Retry-After"), self._secret)
        detail = f": {message}" if message else ""
        return PaymentError(
            code, f"{self.name} {operation} failed "
            f"(HTTP {http_status}){detail}", diagnostic=diagnostic)

    def _http_error(self, http_status, raw, operation, method, headers):
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            payload = {}
        return self._map_status(http_status, operation, method,
                                payload if isinstance(payload, dict)
                                else {}, headers)

    def _envelope_error(self, payload, operation, http_status, method):
        # HTTP 2xx but the provider envelope says failure.
        return self._map_status(400 if http_status < 400 else http_status,
                                operation, method, payload)

    def _receipt(self, *, reference, operation, amount_minor, currency,
                 status, raw_status=None, provider_reference=None,
                 provider_id=None, authorization_url=None,
                 failure_code=None, metadata=None, extra=None):
        receipt = {
            "reference": reference, "operation": operation,
            "amount_minor": amount_minor, "currency": currency,
            "status": status, "raw_status": raw_status,
            "provider": self.name,
            "provider_reference": provider_reference,
            "provider_id": provider_id,
            "authorization_url": authorization_url,
            "failure_code": failure_code,
            "metadata": dict(metadata or {}),
            "created_at": self._clock(), "replayed": False}
        if extra:
            receipt.update(extra)
        return receipt

    def _check_expected(self, operation, reference, amount_minor,
                        currency, expected_amount_minor,
                        expected_currency):
        if expected_amount_minor is not None \
                and amount_minor != expected_amount_minor:
            raise PaymentError(
                "provider_amount_mismatch",
                f"verified amount {amount_minor} does not match "
                f"expected {expected_amount_minor} for {reference!r}; "
                "do not fulfil",
                diagnostic={"provider": self.name,
                            "operation": operation, "retryable": False,
                            "outcome_unknown": False,
                            "repair": "investigate before fulfilment; "
                                      "refund if the customer overpaid"})
        if expected_currency is not None and currency != normalize_currency(
                expected_currency):
            raise PaymentError(
                "provider_currency_mismatch",
                f"verified currency {currency} does not match "
                f"expected {expected_currency} for {reference!r}; "
                "do not fulfil",
                diagnostic={"provider": self.name,
                            "operation": operation, "retryable": False,
                            "outcome_unknown": False})

    @staticmethod
    def _headers_lower(headers):
        if not headers:
            return {}
        return {str(k).lower(): v for k, v in dict(headers).items()}

    @staticmethod
    def _raw_body_bytes(raw_body):
        if isinstance(raw_body, bytes):
            return raw_body
        if isinstance(raw_body, str):
            return raw_body.encode("utf-8")
        if isinstance(raw_body, dict):
            # Convenience for local tests only: a real provider signs
            # the exact raw bytes it sent, so production handlers must
            # pass the untouched request body.
            return canonical(raw_body)
        raise PaymentError("invalid_webhook",
                           "webhook body must be raw bytes/str/dict")


# -- Paystack -----------------------------------------------------------------

class PaystackProvider(_HttpProvider):
    """Paystack adapter. Amounts are kobo (minor units) on the wire.

    Doc-shape assumptions (docs/PAYMENTS.md, 2026-12-31): base
    https://api.paystack.co, Bearer secret, envelope
    {status: bool, message, data}, POST /transaction/initialize,
    GET /transaction/verify/{reference}, POST /refund,
    POST /transferrecipient, POST /transfer,
    GET /transfer/verify/{reference}, webhook header
    x-paystack-signature = HMAC-SHA512(raw body, secret key).
    """

    name = "paystack"
    default_base_url = "https://api.paystack.co"
    allowed_hosts = frozenset({"api.paystack.co"})
    supported_currencies = frozenset({"NGN", "GHS", "ZAR", "KES", "USD"})
    secret_prefixes = (("sk_test_", "test"), ("sk_live_", "live"))

    def _envelope_ok(self, payload):
        return payload.get("status") is True

    def initialize_charge(self, *, reference, amount_minor,
                          currency="NGN", email, callback_url=None,
                          metadata=None, channels=None):
        self._require_configured()
        reference = validate_reference(reference, self.name)
        currency = self._currency(currency, "charge")
        check_amount(amount_minor, currency)
        email = validate_email(email, self.name)
        metadata = _check_metadata(metadata, self.name)
        callback_url = _check_callback_url(callback_url, self.name)
        body = {"email": email, "amount": amount_minor,
                "currency": currency, "reference": reference}
        if callback_url:
            body["callback_url"] = callback_url
        if metadata:
            body["metadata"] = metadata
        if channels:
            body["channels"] = list(channels)

        def call():
            payload = self._request("POST", "/transaction/initialize",
                                    "charge", body)
            data = payload.get("data") or {}
            if data.get("reference") not in (None, reference):
                raise self._malformed(
                    "charge", "initialize returned another reference")
            return self._receipt(
                reference=reference, operation="charge",
                amount_minor=amount_minor, currency=currency,
                status="pending", raw_status="initialized",
                provider_reference=data.get("reference", reference),
                authorization_url=data.get("authorization_url"),
                metadata=metadata,
                extra={"payer": email,
                       "access_code": data.get("access_code")})

        return self._idempotent(
            reference,
            {"op": "charge", "amount_minor": amount_minor,
             "currency": currency, "email": email}, call)

    def charge(self, *, reference, amount_minor, currency="NGN", payer,
               metadata=None):
        self._require_configured()
        metadata = _check_metadata(metadata, self.name)
        party = _party_email(payer, self.name)
        return self.initialize_charge(
            reference=reference, amount_minor=amount_minor,
            currency=currency, email=party["email"],
            callback_url=metadata.pop("callback_url", None),
            channels=metadata.pop("channels", None), metadata=metadata)

    def verify_charge(self, reference, *, expected_amount_minor=None,
                      expected_currency=None):
        self._require_configured()
        reference = validate_reference(reference, self.name)
        payload = self._request(
            "GET", "/transaction/verify/"
            + urllib.parse.quote(reference, safe=""), "verify_charge")
        data = payload.get("data") or {}
        if data.get("reference") not in (None, reference):
            raise self._malformed("verify_charge",
                                  "verify returned another reference")
        currency = self._currency(data.get("currency") or "NGN",
                                  "verify_charge")
        amount_minor = data.get("amount")
        if isinstance(amount_minor, bool) \
                or not isinstance(amount_minor, int):
            raise self._malformed("verify_charge",
                                  "verify amount is not integer kobo")
        self._check_expected("verify_charge", reference, amount_minor,
                             currency, expected_amount_minor,
                             expected_currency)
        raw_status = str(data.get("status") or "").lower()
        status = {"success": "succeeded", "failed": "failed",
                  "abandoned": "failed", "reversed": "failed"}.get(
                      raw_status, "pending")
        customer = data.get("customer") or {}
        return self._receipt(
            reference=reference, operation="charge",
            amount_minor=amount_minor, currency=currency, status=status,
            raw_status=raw_status, provider_reference=reference,
            provider_id=data.get("id"),
            failure_code=None if status == "succeeded" else
            scrub_secret(data.get("gateway_response") or raw_status,
                         self._secret),
            extra={"payer": customer.get("email"),
                   "channel": data.get("channel"),
                   "paid_at": data.get("paid_at")})

    verify_transaction = verify_charge

    def refund(self, *, reference, charge_reference, amount_minor=None,
               currency="NGN", metadata=None):
        """Refund a charge. ``amount_minor=None`` = full refund (the
        amount field is omitted). Our ``reference`` is a local
        idempotency key: the documented refund shape has no client
        reference field, so it is not sent."""
        self._require_configured()
        reference = validate_reference(reference, self.name)
        if not charge_reference:
            raise PaymentError("invalid_reference",
                               "charge_reference is required to refund",
                               diagnostic={"provider": self.name})
        currency = self._currency(currency, "refund")
        if amount_minor is not None:
            check_amount(amount_minor, currency)
        metadata = _check_metadata(metadata, self.name)
        body = {"transaction": charge_reference, "currency": currency}
        if amount_minor is not None:
            body["amount"] = amount_minor
        for field in ("customer_note", "merchant_note"):
            if metadata.get(field):
                body[field] = str(metadata[field])

        def call():
            payload = self._request("POST", "/refund", "refund", body)
            data = payload.get("data") or {}
            raw_status = str(data.get("status") or "pending").lower()
            status = {"processed": "succeeded", "success": "succeeded",
                      "failed": "failed"}.get(raw_status, "pending")
            refunded = data.get("amount", amount_minor)
            return self._receipt(
                reference=reference, operation="refund",
                amount_minor=refunded, currency=currency, status=status,
                raw_status=raw_status, provider_id=data.get("id"),
                metadata=metadata,
                extra={"charge_reference": charge_reference})

        return self._idempotent(
            reference,
            {"op": "refund", "charge_reference": str(charge_reference),
             "amount_minor": amount_minor, "currency": currency}, call)

    def create_transfer_recipient(self, *, name, account_number,
                                  bank_code, currency="NGN",
                                  recipient_type="nuban",
                                  description=None):
        self._require_configured()
        currency = self._currency(currency, "payout")
        account = str(account_number or "").strip()
        if not account.isdigit() or not (6 <= len(account) <= 20):
            raise PaymentError(
                "invalid_payee",
                "account_number must be 6-20 digits",
                diagnostic={"provider": self.name, "retryable": False,
                            "outcome_unknown": False})
        if not name or not bank_code:
            raise PaymentError(
                "invalid_payee",
                "recipient name and bank_code are required",
                diagnostic={"provider": self.name, "retryable": False,
                            "outcome_unknown": False})
        fingerprint = hashlib.sha256(canonical(
            {"name": str(name), "account": account,
             "bank": str(bank_code), "currency": currency,
             "type": recipient_type})).hexdigest()
        with self._lock:
            cached = self._recipients.get(fingerprint)
        if cached:
            return {"recipient_code": cached, "provider": self.name,
                    "currency": currency, "account_last4": account[-4:],
                    "replayed": True}
        body = {"type": recipient_type, "name": str(name),
                "account_number": account, "bank_code": str(bank_code),
                "currency": currency}
        if description:
            body["description"] = str(description)
        payload = self._request("POST", "/transferrecipient", "payout",
                                body)
        data = payload.get("data") or {}
        code = data.get("recipient_code")
        if not code:
            raise self._malformed("payout",
                                  "recipient response has no "
                                  "recipient_code")
        with self._lock:
            self._recipients[fingerprint] = code
        return {"recipient_code": code, "provider": self.name,
                "currency": currency, "account_last4": account[-4:],
                "replayed": False}

    def transfer(self, *, reference, amount_minor, currency="NGN",
                 recipient_code, reason=None, metadata=None):
        self._require_configured()
        reference = validate_reference(reference, self.name)
        currency = self._currency(currency, "payout")
        check_amount(amount_minor, currency)
        if not recipient_code:
            raise PaymentError(
                "invalid_payee", "recipient_code is required; create "
                "a transfer recipient first",
                diagnostic={"provider": self.name, "retryable": False,
                            "outcome_unknown": False,
                            "repair": "call create_transfer_recipient "
                                      "or pass payee bank details"})
        metadata = _check_metadata(metadata, self.name)
        body = {"source": "balance", "amount": amount_minor,
                "recipient": recipient_code, "reference": reference,
                "currency": currency}
        if reason:
            body["reason"] = str(reason)

        def call():
            payload = self._request("POST", "/transfer", "payout", body)
            data = payload.get("data") or {}
            raw_status = str(data.get("status") or "pending").lower()
            status = {"success": "succeeded", "failed": "failed",
                      "reversed": "failed"}.get(raw_status, "pending")
            return self._receipt(
                reference=reference, operation="payout",
                amount_minor=data.get("amount", amount_minor),
                currency=currency, status=status, raw_status=raw_status,
                provider_reference=data.get("reference", reference),
                provider_id=data.get("id"),
                metadata=metadata,
                extra={"recipient_code": recipient_code,
                       "transfer_code": data.get("transfer_code")})

        return self._idempotent(
            reference,
            {"op": "payout", "amount_minor": amount_minor,
             "currency": currency, "recipient": str(recipient_code)},
            call)

    def payout(self, *, reference, amount_minor, currency="NGN", payee,
               metadata=None):
        self._require_configured()
        metadata = _check_metadata(metadata, self.name)
        reason = metadata.pop("reason", None)
        if isinstance(payee, dict):
            recipient_code = payee.get("recipient_code")
            if not recipient_code:
                recipient = self.create_transfer_recipient(
                    name=payee.get("name") or payee.get("beneficiary_name"),
                    account_number=payee.get("account_number"),
                    bank_code=payee.get("bank_code")
                    or payee.get("account_bank"),
                    currency=currency,
                    recipient_type=payee.get("type", "nuban"))
                recipient_code = recipient["recipient_code"]
        elif isinstance(payee, str) and payee.startswith("RCP_"):
            recipient_code = payee
        else:
            raise PaymentError(
                "invalid_payee",
                "Paystack payout needs a recipient_code (RCP_...) or "
                "payee bank details {name, account_number, bank_code}",
                diagnostic={"provider": self.name, "retryable": False,
                            "outcome_unknown": False,
                            "repair": "pass bank details or create a "
                                      "transfer recipient first"})
        return self.transfer(reference=reference,
                             amount_minor=amount_minor, currency=currency,
                             recipient_code=recipient_code, reason=reason,
                             metadata=metadata)

    def verify_transfer(self, reference):
        self._require_configured()
        reference = validate_reference(reference, self.name)
        payload = self._request(
            "GET", "/transfer/verify/"
            + urllib.parse.quote(reference, safe=""), "verify_transfer")
        data = payload.get("data") or {}
        currency = self._currency(data.get("currency") or "NGN",
                                  "verify_transfer")
        if isinstance(data.get("amount"), bool) \
                or not isinstance(data.get("amount"), int):
            raise self._malformed("verify_transfer",
                                  "transfer amount is not integer kobo")
        raw_status = str(data.get("status") or "").lower()
        status = {"success": "succeeded", "failed": "failed",
                  "reversed": "failed"}.get(raw_status, "pending")
        return self._receipt(
            reference=reference, operation="payout",
            amount_minor=data["amount"], currency=currency,
            status=status, raw_status=raw_status,
            provider_reference=data.get("reference", reference),
            provider_id=data.get("id"),
            extra={"transfer_code": data.get("transfer_code")})

    # -- webhooks ------------------------------------------------------
    def verify_webhook(self, payload, signature):
        """HMAC-SHA512 hex of the raw body, keyed with the secret.
        ``payload`` should be the exact raw request bytes."""
        self._require_configured()
        if not signature or not isinstance(signature, str):
            return False
        expected = hmac.new(self._secret.encode("utf-8"),
                            self._raw_body_bytes(payload),
                            hashlib.sha512).hexdigest()
        return hmac.compare_digest(signature.strip().lower(), expected)

    def handle_webhook(self, raw_body, headers):
        """Verify, dedupe (replay refused) and normalize one webhook.
        Returns the normalized event; raises PaymentError on a bad
        signature, a replay, or a stale timestamp."""
        self._require_configured()
        signature = self._headers_lower(headers).get(
            "x-paystack-signature")
        if not self.verify_webhook(raw_body, signature):
            raise PaymentError(
                "webhook_signature_invalid",
                "Paystack webhook signature does not verify; refusing",
                diagnostic={"provider": self.name, "retryable": False,
                            "outcome_unknown": False})
        try:
            payload = json.loads(self._raw_body_bytes(raw_body)
                                 .decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise PaymentError("invalid_webhook",
                               "webhook body is not JSON",
                               diagnostic={"provider": self.name})
        if not isinstance(payload, dict) \
                or not isinstance(payload.get("data"), dict):
            raise PaymentError("invalid_webhook",
                               "webhook payload has no data object",
                               diagnostic={"provider": self.name})
        data = payload["data"]
        event = str(payload.get("event") or "")
        reference = data.get("reference")
        status_raw = str(data.get("status") or "").lower()
        status = {"success": "succeeded", "failed": "failed",
                  "abandoned": "failed", "reversed": "failed",
                  "processed": "succeeded"}.get(status_raw, "pending")
        if event.endswith(".success") and status == "pending":
            status = "succeeded"
        if event.endswith(".failed"):
            status = "failed"
        amount = data.get("amount")
        currency = data.get("currency")
        timestamp = parse_timestamp(
            data.get("paid_at") or data.get("created_at")
            or data.get("transferred_at"))
        self._replay_guard.check_and_record(
            f"paystack:{event}:{data.get('id') or reference}:"
            f"{status_raw}", timestamp=timestamp, provider=self.name)
        return {"provider": self.name, "event": event,
                "reference": reference, "provider_id": data.get("id"),
                "status": status, "raw_status": status_raw,
                "amount_minor": amount if isinstance(amount, int)
                and not isinstance(amount, bool) else None,
                "currency": normalize_currency(currency)
                if currency else None,
                "duplicate": False}


# -- Flutterwave --------------------------------------------------------------

class FlutterwaveProvider(_HttpProvider):
    """Flutterwave (v3) adapter. Amounts are MAJOR units on the wire
    (NGN 19.99, not 1999); conversion from Whole minor units is exact
    Decimal and emitted as a raw JSON number.

    Doc-shape assumptions (docs/PAYMENTS.md, 2026-12-31): base
    https://api.flutterwave.com/v3, Bearer secret, envelope
    {status: "success", message, data}, POST /payments {tx_ref,
    amount, currency, redirect_url, customer, meta},
    GET /transactions/{id}/verify and
    GET /transactions/verify_by_reference?tx_ref=,
    POST /transactions/{id}/refund, POST /transfers,
    GET /transfers/{id}, webhook header verif-hash equal to the
    dashboard-configured secret hash. That hash does not sign the
    body, so a webhook alone never settles a payment here: always
    verify_charge through the API before fulfilment.
    """

    name = "flutterwave"
    default_base_url = "https://api.flutterwave.com/v3"
    allowed_hosts = frozenset({"api.flutterwave.com"})
    supported_currencies = frozenset({
        "NGN", "GHS", "KES", "UGX", "TZS", "ZAR", "ZMW", "RWF",
        "XOF", "XAF", "USD", "EUR", "GBP", "MWK", "MZN", "AOA",
        "EGP", "MAD", "SLL", "ETB", "ZWL", "BWP", "MUR", "GMD",
        "LRD", "CDF"})
    secret_prefixes = (("FLWSECK_TEST", "test"), ("FLWSECK-", "live"),
                       ("FLWSECK", "live"))

    def __init__(self, secret_key=None, *, webhook_secret_hash=None,
                 **kwargs):
        # The verif-hash is a separate dashboard secret, never the
        # API secret key and never stored in the repo.
        self._webhook_secret_hash = webhook_secret_hash or None
        super().__init__(secret_key, **kwargs)

    def _envelope_ok(self, payload):
        return str(payload.get("status") or "").lower() == "success"

    def initialize_charge(self, *, reference, amount_minor,
                          currency="NGN", email, name=None,
                          phonenumber=None, redirect_url=None,
                          metadata=None, customizations=None):
        self._require_configured()
        reference = validate_reference(reference, self.name)
        currency = self._currency(currency, "charge")
        check_amount(amount_minor, currency)
        email = validate_email(email, self.name)
        metadata = _check_metadata(metadata, self.name)
        redirect_url = _check_callback_url(redirect_url, self.name)
        customer = {"email": email}
        if name:
            customer["name"] = str(name)
        if phonenumber:
            customer["phonenumber"] = str(phonenumber)
        body = {"tx_ref": reference,
                "amount": minor_to_major(amount_minor, currency),
                "currency": currency, "customer": customer}
        if redirect_url:
            body["redirect_url"] = redirect_url
        if metadata:
            body["meta"] = metadata
        if customizations:
            body["customizations"] = dict(customizations)

        def call():
            payload = self._request("POST", "/payments", "charge", body)
            data = payload.get("data") or {}
            return self._receipt(
                reference=reference, operation="charge",
                amount_minor=amount_minor, currency=currency,
                status="pending", raw_status="initialized",
                provider_reference=reference,
                authorization_url=data.get("link"),
                metadata=metadata, extra={"payer": email})

        return self._idempotent(
            reference,
            {"op": "charge", "amount_minor": amount_minor,
             "currency": currency, "email": email}, call)

    def charge(self, *, reference, amount_minor, currency="NGN", payer,
               metadata=None):
        self._require_configured()
        metadata = _check_metadata(metadata, self.name)
        party = _party_email(payer, self.name)
        return self.initialize_charge(
            reference=reference, amount_minor=amount_minor,
            currency=currency, email=party["email"],
            name=party.get("name"),
            phonenumber=party.get("phonenumber") or party.get("phone"),
            redirect_url=metadata.pop("redirect_url", None)
            or metadata.pop("callback_url", None),
            customizations=metadata.pop("customizations", None),
            metadata=metadata)

    def verify_charge(self, reference=None, *, transaction_id=None,
                      expected_amount_minor=None,
                      expected_currency=None):
        self._require_configured()
        if transaction_id is not None:
            if isinstance(transaction_id, bool) or not str(
                    transaction_id).isdigit():
                raise PaymentError(
                    "invalid_reference",
                    "transaction_id must be the numeric provider id",
                    diagnostic={"provider": self.name})
            path = f"/transactions/{transaction_id}/verify"
        elif reference:
            reference = validate_reference(reference, self.name)
            path = "/transactions/verify_by_reference?tx_ref=" \
                + urllib.parse.quote(reference, safe="")
        else:
            raise PaymentError(
                "invalid_reference",
                "verify_charge needs a reference or transaction_id",
                diagnostic={"provider": self.name})
        payload = self._request("GET", path, "verify_charge")
        data = payload.get("data") or {}
        tx_ref = data.get("tx_ref")
        if reference and tx_ref not in (None, reference):
            raise self._malformed("verify_charge",
                                  "verify returned another tx_ref")
        currency = self._currency(data.get("currency") or "NGN",
                                  "verify_charge")
        if data.get("amount") is None:
            raise self._malformed("verify_charge",
                                  "verify response has no amount")
        # Provider amounts arrive as JSON numbers; go through str()
        # so 19.99 stays exactly 19.99, never binary float dust.
        amount_minor = major_to_minor(str(data["amount"]), currency)
        self._check_expected("verify_charge", tx_ref or reference,
                             amount_minor, currency,
                             expected_amount_minor, expected_currency)
        raw_status = str(data.get("status") or "").lower()
        status = {"successful": "succeeded", "success": "succeeded",
                  "failed": "failed", "cancelled": "failed",
                  "canceled": "failed"}.get(raw_status, "pending")
        customer = data.get("customer") or {}
        extra = {"payer": customer.get("email"),
                 "flw_ref": data.get("flw_ref")}
        if data.get("charged_amount") is not None:
            extra["charged_amount_minor"] = major_to_minor(
                str(data["charged_amount"]), currency)
        return self._receipt(
            reference=tx_ref or reference, operation="charge",
            amount_minor=amount_minor, currency=currency, status=status,
            raw_status=raw_status, provider_reference=tx_ref,
            provider_id=data.get("id"),
            failure_code=None if status == "succeeded" else raw_status,
            extra=extra)

    verify_transaction = verify_charge

    def refund(self, *, reference, charge_reference, amount_minor=None,
               currency="NGN", metadata=None):
        """Refund by numeric provider transaction id. A tx_ref alone
        is refused with a repair (verify first to learn the id): the
        documented refund shape is /transactions/{id}/refund. Our
        ``reference`` is a local idempotency key, not sent."""
        self._require_configured()
        reference = validate_reference(reference, self.name)
        metadata = _check_metadata(metadata, self.name)
        transaction_id = metadata.pop("transaction_id", None) \
            or charge_reference
        if isinstance(transaction_id, bool) or not str(
                transaction_id).isdigit():
            raise PaymentError(
                "invalid_reference",
                "Flutterwave refund needs the numeric provider "
                "transaction id, not only the tx_ref",
                diagnostic={"provider": self.name, "retryable": False,
                            "outcome_unknown": False,
                            "repair": "verify_charge(reference) first "
                                      "and pass its provider_id as "
                                      "charge_reference"})
        currency = self._currency(currency, "refund")
        if amount_minor is not None:
            check_amount(amount_minor, currency)
        body = {}
        if amount_minor is not None:
            body["amount"] = minor_to_major(amount_minor, currency)
        if metadata.get("comments"):
            body["comments"] = str(metadata["comments"])

        def call():
            payload = self._request(
                "POST", f"/transactions/{transaction_id}/refund",
                "refund", body)
            data = payload.get("data") or {}
            raw_status = str(data.get("status") or "pending").lower()
            status = {"completed": "succeeded",
                      "successful": "succeeded",
                      "success": "succeeded",
                      "failed": "failed"}.get(raw_status, "pending")
            refunded_major = data.get("amount_refunded",
                                      data.get("amount"))
            refunded = major_to_minor(str(refunded_major), currency) \
                if refunded_major is not None else amount_minor
            return self._receipt(
                reference=reference, operation="refund",
                amount_minor=refunded, currency=currency, status=status,
                raw_status=raw_status, provider_id=data.get("id"),
                metadata=metadata,
                extra={"charge_reference": charge_reference,
                       "transaction_id": int(transaction_id)})

        return self._idempotent(
            reference,
            {"op": "refund", "transaction_id": str(transaction_id),
             "amount_minor": amount_minor, "currency": currency}, call)

    def transfer(self, *, reference, amount_minor, currency="NGN",
                 account_bank, account_number, beneficiary_name=None,
                 narration=None, callback_url=None, metadata=None):
        self._require_configured()
        reference = validate_reference(reference, self.name)
        currency = self._currency(currency, "payout")
        check_amount(amount_minor, currency)
        account = str(account_number or "").strip()
        if not account.isdigit() or not (6 <= len(account) <= 20):
            raise PaymentError(
                "invalid_payee", "account_number must be 6-20 digits",
                diagnostic={"provider": self.name, "retryable": False,
                            "outcome_unknown": False})
        if not account_bank:
            raise PaymentError(
                "invalid_payee", "account_bank (bank code) is required",
                diagnostic={"provider": self.name, "retryable": False,
                            "outcome_unknown": False})
        metadata = _check_metadata(metadata, self.name)
        callback_url = _check_callback_url(callback_url, self.name)
        body = {"account_bank": str(account_bank),
                "account_number": account,
                "amount": minor_to_major(amount_minor, currency),
                "currency": currency, "reference": reference}
        if beneficiary_name:
            body["beneficiary_name"] = str(beneficiary_name)
        if narration:
            body["narration"] = str(narration)
        if callback_url:
            body["callback_url"] = callback_url
        if metadata:
            body["meta"] = metadata

        def call():
            payload = self._request("POST", "/transfers", "payout", body)
            data = payload.get("data") or {}
            raw_status = str(data.get("status") or "pending").lower()
            status = {"successful": "succeeded", "success": "succeeded",
                      "failed": "failed"}.get(raw_status, "pending")
            return self._receipt(
                reference=reference, operation="payout",
                amount_minor=amount_minor, currency=currency,
                status=status, raw_status=raw_status,
                provider_reference=data.get("reference", reference),
                provider_id=data.get("id"), metadata=metadata,
                extra={"account_last4": account[-4:],
                       "bank_code": str(account_bank)})

        return self._idempotent(
            reference,
            {"op": "payout", "amount_minor": amount_minor,
             "currency": currency, "bank": str(account_bank),
             "account_last4": account[-4:],
             "account_hash": hashlib.sha256(
                 account.encode()).hexdigest()}, call)

    def payout(self, *, reference, amount_minor, currency="NGN", payee,
               metadata=None):
        self._require_configured()
        metadata = _check_metadata(metadata, self.name)
        if not isinstance(payee, dict):
            raise PaymentError(
                "invalid_payee",
                "Flutterwave payout needs payee bank details "
                "{account_bank/bank_code, account_number, "
                "beneficiary_name/name}",
                diagnostic={"provider": self.name, "retryable": False,
                            "outcome_unknown": False,
                            "repair": "pass bank details; a bare "
                                      "payee name cannot be paid"})
        return self.transfer(
            reference=reference, amount_minor=amount_minor,
            currency=currency,
            account_bank=payee.get("account_bank")
            or payee.get("bank_code"),
            account_number=payee.get("account_number"),
            beneficiary_name=payee.get("beneficiary_name")
            or payee.get("name"),
            narration=metadata.pop("narration", None)
            or metadata.pop("reason", None),
            callback_url=metadata.pop("callback_url", None),
            metadata=metadata)

    def verify_transfer(self, transfer_id):
        self._require_configured()
        if isinstance(transfer_id, bool) or not str(
                transfer_id).isdigit():
            raise PaymentError(
                "invalid_reference",
                "verify_transfer needs the numeric provider transfer "
                "id from the payout receipt",
                diagnostic={"provider": self.name, "retryable": False,
                            "outcome_unknown": False})
        payload = self._request("GET", f"/transfers/{transfer_id}",
                                "verify_transfer")
        data = payload.get("data") or {}
        currency = self._currency(data.get("currency") or "NGN",
                                  "verify_transfer")
        raw_status = str(data.get("status") or "").lower()
        status = {"successful": "succeeded", "success": "succeeded",
                  "failed": "failed"}.get(raw_status, "pending")
        if data.get("amount") is None:
            raise self._malformed("verify_transfer",
                                  "transfer response has no amount")
        amount_minor = major_to_minor(str(data["amount"]), currency)
        return self._receipt(
            reference=data.get("reference"), operation="payout",
            amount_minor=amount_minor, currency=currency, status=status,
            raw_status=raw_status,
            provider_reference=data.get("reference"),
            provider_id=data.get("id"))

    # -- webhooks ------------------------------------------------------
    def verify_webhook(self, payload, signature):
        """Compare the verif-hash header to the dashboard secret hash.
        This does not sign the body; see the class docstring."""
        self._require_configured()
        if not self._webhook_secret_hash:
            raise PaymentError(
                "webhook_not_configured",
                "Flutterwave webhook secret hash is not configured; "
                "refusing to trust any webhook",
                diagnostic={"provider": self.name, "retryable": False,
                            "outcome_unknown": False,
                            "repair": "set the secret hash in the "
                                      "provider dashboard and supply "
                                      "it through a secure flow"})
        return secrets_equal(signature, self._webhook_secret_hash)

    def handle_webhook(self, raw_body, headers):
        self._require_configured()
        signature = self._headers_lower(headers).get("verif-hash")
        if not self.verify_webhook(raw_body, signature):
            raise PaymentError(
                "webhook_signature_invalid",
                "Flutterwave verif-hash does not match; refusing",
                diagnostic={"provider": self.name, "retryable": False,
                            "outcome_unknown": False})
        try:
            payload = json.loads(self._raw_body_bytes(raw_body)
                                 .decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise PaymentError("invalid_webhook",
                               "webhook body is not JSON",
                               diagnostic={"provider": self.name})
        if not isinstance(payload, dict) \
                or not isinstance(payload.get("data"), dict):
            raise PaymentError("invalid_webhook",
                               "webhook payload has no data object",
                               diagnostic={"provider": self.name})
        data = payload["data"]
        event = str(payload.get("event") or payload.get("event.type")
                    or "")
        reference = data.get("tx_ref") or data.get("reference")
        status_raw = str(data.get("status") or "").lower()
        status = {"successful": "succeeded", "success": "succeeded",
                  "failed": "failed", "cancelled": "failed"}.get(
                      status_raw, "pending")
        currency = data.get("currency")
        amount_minor = None
        if data.get("amount") is not None and currency:
            amount_minor = major_to_minor(str(data["amount"]),
                                          normalize_currency(currency))
        timestamp = parse_timestamp(data.get("created_at")
                                    or payload.get("created_at"))
        self._replay_guard.check_and_record(
            f"flutterwave:{event}:{data.get('id') or reference}:"
            f"{status_raw}", timestamp=timestamp, provider=self.name)
        return {"provider": self.name, "event": event,
                "reference": reference, "provider_id": data.get("id"),
                "status": status, "raw_status": status_raw,
                "amount_minor": amount_minor,
                "currency": normalize_currency(currency)
                if currency else None,
                "duplicate": False,
                "requires_api_verification": True}
