# Payments — provider readiness and go-live checklist (rc6)

Status, plainly: **Daniel has not chosen a provider.** The
recommendation on record is cash-only / sandbox by default, Paystack
first if a provider is chosen, Flutterwave as the alternative. The
sandbox provider remains the default everywhere; no keys exist in
this repo, no account was created, no network call to a real provider
has been made, and no real money has moved. This document is a
readiness matrix plus a go-live checklist — it is not a launch.

The Paystack and Flutterwave adapters
(`whole/payments_adapters.py`, shared primitives in
`whole/payments_base.py`, sandbox/mandates/service in
`whole/payments.py`) are complete against the documented API shapes
below and exercised **only against a local mock HTTP server on
127.0.0.1** (`tests/test_rc5_payments.py`). They are **mock-tested,
not live-verified**: the first real test-key call is still a test.

What changed by rc6 is the layer in front of any provider call.
Money movement inside a product is now gated in the language
itself: eight `money:` rule kinds (ledger, escrow, split,
rotation, deposit, equals, mandate-record gating) enforced before
any effect runs, and consent completeness (W046) checked over
every money-moving operation — see [MONEY.md](MONEY.md). That
hardens what a product may attempt; it does not choose a provider,
create an account, or move real money. **Provider choice remains
Daniel's**, and until he makes it the sandbox is the only ledger
that runs.

## Doc-shape assumptions (2026-12-31, not fetched)

Written from knowledge of the providers' public documentation as of
**2026-12-31**; no provider docs or APIs were fetched for this work.
Re-confirm every shape against current docs and a test-mode account
before go-live. Assumed shapes:

| | Paystack | Flutterwave (v3) |
|---|---|---|
| Base URL | `https://api.paystack.co` | `https://api.flutterwave.com/v3` |
| Auth | `Authorization: Bearer sk_test_… / sk_live_…` | `Authorization: Bearer FLWSECK_TEST-… / FLWSECK-…` |
| Envelope | `{status: bool, message, data}` | `{status: "success"\|"error", message, data}` |
| Amounts on wire | integer minor units (kobo) | major units as a JSON number (NGN 19.99) |
| Initialize charge | `POST /transaction/initialize` `{email, amount, currency, reference, callback_url?, metadata?, channels?}` → `data.authorization_url/access_code/reference` | `POST /payments` `{tx_ref, amount, currency, redirect_url?, customer{email,name?,phonenumber?}, meta?, customizations?}` → `data.link` |
| Verify charge | `GET /transaction/verify/{reference}` → `data.status` success/failed/abandoned/ongoing…, `amount` kobo | `GET /transactions/{id}/verify`, `GET /transactions/verify_by_reference?tx_ref=` → `data.status` successful/failed…, `amount`/`charged_amount` major, `tx_ref`, `flw_ref` |
| Refund | `POST /refund` `{transaction: reference-or-id, amount? kobo (omit = full), currency, customer_note?, merchant_note?}` → `data.status` pending/processed/failed | `POST /transactions/{numeric_id}/refund` `{amount? major, comments?}` → `data.amount_refunded`, `status` completed/… |
| Payout / transfer | `POST /transferrecipient` `{type:"nuban", name, account_number, bank_code, currency}` → `data.recipient_code`; then `POST /transfer` `{source:"balance", amount kobo, recipient, reference, reason?, currency}`; `GET /transfer/verify/{reference}` | `POST /transfers` `{account_bank, account_number, amount major, currency, reference, beneficiary_name?, narration?, callback_url?}` → `data.id`, `status` NEW/PENDING/SUCCESSFUL/FAILED; `GET /transfers/{id}` |
| Webhook auth | header `x-paystack-signature` = HMAC-SHA512 hex of the **raw body**, keyed with the secret key | header `verif-hash` equals a dashboard-configured secret hash (does **not** sign the body) |
| Currencies assumed | NGN, GHS, ZAR, KES, USD | NGN, GHS, KES, UGX, TZS, ZAR, ZMW, RWF, XOF, XAF, USD, EUR, GBP and other listed African currencies in the adapter |

Uncertain points to verify in test mode, specifically: Flutterwave
refund with an omitted amount (full refund), Flutterwave transfer
status spellings and whether `meta` is accepted on `/transfers`,
Paystack `currency` on `/transfer`, refund status spellings, webhook
event names/payload fields (`paid_at`/`created_at` presence), fee and
limit behaviour, and whether transfers need extra activation (see
checklist).

## Readiness matrix

| Capability | Sandbox (default) | Paystack adapter | Flutterwave adapter |
|---|---|---|---|
| Runs without explicit configuration | yes (local ledger) | **refuses** (`ProviderNotConfigured`) | **refuses** (`ProviderNotConfigured`) |
| Initialize hosted charge | n/a (immediate local receipt) | yes → `pending` + `authorization_url` | yes → `pending` + `authorization_url` (link) |
| Verify charge by reference | n/a | yes, expected amount/currency checked | yes (by `tx_ref` or numeric id), expected amount/currency checked |
| Refund (partial / full) | yes, capped at charge | yes / yes (omit amount) | yes / assumed (omit amount); numeric transaction id required |
| Payout / transfer | yes (local) | yes, recipient creation + transfer + verify | yes, bank-details transfer + verify by id |
| Amount handling | integer minor units | kobo integer on wire | exact Decimal major conversion, raw JSON number, floats refused |
| Currency handling | any known-exponent currency | allowlist; unsupported refused pre-flight | allowlist incl. zero-decimal (UGX/RWF/XOF/XAF); unsupported refused pre-flight |
| Reference / idempotency | reference replay + conflict | same, in-memory cache; reference sent to provider | same, in-memory cache; `tx_ref`/transfer `reference` sent |
| Error mapping | structured `PaymentError` codes | HTTP/envelope/transport → structured diagnostic (below) | same |
| Webhook verification | HMAC-SHA256 local | HMAC-SHA512 raw body | `verif-hash` compare (separate hash required) |
| Webhook replay protection | duplicate event id = idempotent no-op in `PaymentService` | dedupe + timestamp window, replay **refused** | dedupe + timestamp window, replay **refused** |
| Live-verified | n/a | **no — mock only** | **no — mock only** |

## Behaviour rules the adapters enforce

- **Explicit configuration or refusal.** Constructing an adapter with
  no arguments, with a secret but without `enabled=True`, or with
  `enabled=True` but no secret preserves the original
  `ProviderNotConfigured` refusal on charge/refund/payout/verify/
  webhook. Nothing is read from the environment implicitly.
- **Secret containment.** The secret is sent only as a Bearer header
  to the provider's allowlisted HTTPS host (or a localhost mock in
  tests). Any other base URL, plain HTTP off localhost, credentials
  in the URL, or an HTTP redirect is refused. Secrets never appear in
  receipts, errors, diagnostics or `repr`; provider error text is
  scrubbed and truncated. Secret-shaped metadata keys are refused.
  Full account numbers are never echoed in receipts (last 4 only).
- **Initialize is not settlement.** `charge()` returns `pending`.
  Fulfil only after `verify_charge(..., expected_amount_minor=…,
  expected_currency=…)` returns `succeeded`, or after a verified
  webhook **and** an API re-verify (mandatory for Flutterwave, whose
  `verif-hash` does not authenticate the body). Under
  `PaymentService`, a `pending` receipt counts against the consent
  mandate total like a succeeded one (authorization hold), so pending
  charges cannot walk around the limit; releasing a hold after a
  later failure is a deliberate reconciliation step, not automatic.
- **References are idempotency keys.** Generate one unique reference
  per payment (1–100 chars, `[A-Za-z0-9-._=]`), store it with the
  order, reuse it on every retry. Same reference + same parameters
  replays the original receipt with no second HTTP call; same
  reference + different parameters raises `idempotency_conflict`.
  Paystack/Flutterwave refund shapes have no client reference field,
  so the refund reference is a local idempotency key only.
- **Unknown outcomes are named, not retried blindly.** A timeout,
  connection failure, 5xx or malformed response on a POST maps to a
  diagnostic with `outcome_unknown: true` and a repair of "verify by
  reference before retrying". A second charge/transfer must never be
  sent to find out whether the first one landed.
- **Structured diagnostics.** Every refusal is a `PaymentError` with
  `.code` and `.diagnostic` = `{code, message, provider, operation,
  http_status, provider_code, retryable, outcome_unknown, repair}`
  (plus `retry_after` on 429). Mapping: 400/422 →
  `provider_validation_error`, 401/403 → `provider_auth_error`, 404 →
  `provider_not_found`, 409 → `provider_conflict`, 429 →
  `provider_rate_limited`, 5xx/transport → `provider_unavailable`,
  3xx → `provider_redirect_refused`, bad JSON/envelope →
  `provider_malformed_response`, amount/currency mismatch on verify →
  `provider_amount_mismatch` / `provider_currency_mismatch`.
- **Webhook replay protection.** `handle_webhook(raw_body, headers)`
  verifies first (Paystack: HMAC-SHA512 over the exact raw bytes —
  pass the untouched request body, never re-serialized JSON;
  Flutterwave: constant-time `verif-hash` compare, refusing entirely
  if no hash is configured), then dedupes on
  provider:event:provider-id-or-reference:status and refuses a second
  delivery with `webhook_replay`. If the payload carries a timestamp
  (`paid_at`/`created_at`) outside the tolerance window (default
  300 s, configurable, `None` disables only the timestamp check), the
  delivery is refused as `webhook_timestamp_out_of_window`. Note the
  trade-off: a legitimately delayed provider retry can fall outside
  the window — the repair is always API verification, and the
  endpoint should ack duplicates (HTTP 200) to stop provider retries
  while not applying them again. `PaymentService.handle_webhook` is
  the sandbox-shaped path; real provider webhooks go through the
  adapter's `handle_webhook`.

## Language-layer gating (before any provider call)

Three gates now sit in the graph, ahead of the adapter layer.
None of them is a provider integration; together they mean a
product cannot even attempt a charge its own declared scope
forbids.

- **Consent completeness (W046).** Every money-moving operation
  must be covered by a `consent` node (actor, operations, limits)
  or carry a justified `consent_exemption`
  (`cash_at_counter:`/`payer_present:` with who is present, what
  amount is locked, and that no stored credential or deferred
  charge is used). Declared `money:` movement uncovered is a
  checker error; inferred pay/charge/refund/payout movement
  uncovered beside other consent is a warning; with no consent
  node at all it stays the W009 warning. `policy Money` alone
  never covers an operation. Details: [MONEY.md](MONEY.md).
- **Mandate-record gating (`money: "mandate ..."`, W045).** An
  operation can require a mandate record that exists, is in an
  active state, names the actor, covers the operation (or `*`),
  matches an optional scope, authorises the amount up to a
  per-transaction limit field, and is unexpired against a declared
  `today` date. Absent, revoked, wrong-actor, out-of-scope,
  over-limit and expired mandates refuse before any effect — and
  therefore before any provider call a future integration would
  make. With `total_limit_field=` plus a declared usage history
  the language rule also caps cumulative usage at the mandate's
  total limit (rc7); the sandbox `PaymentService` mandate layer
  tracks totals including pending holds.
- **Amount binding (`equals`, W044; stored-terms `deposit`, W043;
  per-order `split`, W041; escrow proportion caps, W040).** The
  amount charged can be bound to stored terms (order total, fixed
  contribution) to the exact minor unit, so the figure handed to
  an adapter is the figure the record demands, not a caller
  assertion. Verify-charge amount/currency checks in the adapters
  are the second line, not the only one.

## Honest limits

- Mock-tested only. No test-mode or live provider call has been made;
  response fields, statuses, fees, limits and error texts may differ.
- The idempotency cache and the default webhook replay store are
  **in-memory**: they do not survive restarts and are not shared
  between processes. Production needs the reference persisted with
  the order (unique constraint) and a shared replay store
  (`WebhookReplayGuard(store=…)` accepts a mapping; back it with a
  database). Provider reference uniqueness is only a second line.
- No settlement/reconciliation, dispute/chargeback, subscription,
  split-payment, virtual-account or card-tokenization support.
- Refund caps (refund ≤ charge − prior refunds) are enforced by the
  sandbox; with a real provider the provider is the authority and the
  adapter surfaces its refusal — Whole does not yet track provider
  refund totals locally.
- A Paystack payout from raw bank details creates a transfer
  recipient first; if the transfer then fails, an orphan recipient
  exists at the provider (harmless, cached in-process to avoid
  duplicates).
- Timestamps in webhook payloads are provider event times, not a
  signed send time (Paystack signs them as part of the body;
  Flutterwave does not sign the body at all).

## What Daniel must supply to go live (checklist only)

Nothing below has been done or started. Each item is Daniel's to
supply/decide; keys must come through a secure flow (secret manager /
environment injection at deploy time), **never** pasted into chat,
committed to the repo, or stored in Whole files.

- [ ] **Choose the provider** (recommendation on record: Paystack
      first, Flutterwave alternative; or stay cash-only/sandbox).
      Record the choice by resolving the `PaymentProvider` unknown in
      the product graph, not by editing code defaults.
- [ ] **Provider account + business verification**: registered
      business details (e.g. CAC registration for HeyTek), BVN/NIN
      and director ID as the provider requires, settlement bank
      account in the business name, business address, website/app URL
      with terms, refund and privacy pages. Expect compliance review
      before live keys/settlement are enabled.
- [ ] **Test-mode keys first**, supplied via the secure flow (never
      pasted into chat or committed), then a test-mode verification
      run checking every assumed shape above against reality, in
      this order, recording each result before moving on:
      1. Initialize a charge; confirm the envelope, the
         authorization URL/link field, and that the receipt is
         `pending` (initialize is not settlement).
      2. Pay with the provider's test card/instrument; verify by
         reference with expected amount/currency; confirm the
         success status spelling and the amount field (kobo integer
         vs major-unit number) match the matrix.
      3. Verify a deliberately wrong expected amount and currency;
         both must refuse (`provider_amount_mismatch` /
         `provider_currency_mismatch`), never settle.
      4. Partial refund, then full refund (including the
         omitted-amount form); confirm refund status spellings.
         Flutterwave: confirm the numeric transaction id
         requirement.
      5. Payout/transfer to a test bank account, then verify by
         reference/id; confirm status spellings, transfer
         activation requirements (OTP/PIN/IP whitelist), limits
         and fees actually charged.
      6. Webhook: register the test endpoint, trigger each event
         type, confirm signature verification on the raw body
         (Paystack) / `verif-hash` (Flutterwave), event names and
         timestamp fields; redeliver the same event and confirm
         replay refusal plus a 200 ack that does not re-apply it;
         deliver a forged signature and confirm refusal.
      7. Failure shapes: declined card, abandoned checkout,
         invalid reference, rate limit — confirm each maps to the
         structured diagnostic in the behaviour rules, with no
         secret or full account number in any error or receipt.
      Only after that evidence is reviewed: live keys, kept
      separate from test keys, injected at deploy time only,
      rotated if ever exposed.
- [ ] **Webhook endpoint**: a public HTTPS URL that passes the raw
      request body and headers to `handle_webhook`, acks duplicates
      with 200 without re-applying, and persists replay dedupe.
      Register it in the provider dashboard; for Flutterwave also set
      the secret hash there and supply it via the secure flow
      (`webhook_secret_hash=`). For Paystack no extra secret is
      needed (HMAC uses the secret key).
- [ ] **Transfer/payout activation**: confirm whether payouts need
      extra enablement — e.g. Paystack transfer OTP settings /
      IP whitelisting, Flutterwave transfer PIN/whitelist — plus
      balance funding, per-transfer and daily limits, and fees.
      Decide who may approve payouts under a consent mandate.
- [ ] **Money policy**: currencies to accept, who bears fees,
      refund policy and approval, mandate limits per actor, and the
      reconciliation routine (daily provider report vs Whole audit
      log; pending-hold release; unknown-outcome queue).
- [ ] **Go-live gate**: test-mode evidence reviewed, live keys
      injected at deploy time only, first live transaction small and
      watched end to end, rollback = flip back to sandbox/cash-only
      (adapter construction is the only switch; the default never
      changes silently).

## Using the adapters (once configured deliberately)

```python
from whole.payments import PaystackProvider  # or FlutterwaveProvider

provider = PaystackProvider(secret_from_secure_flow, enabled=True)
receipt = provider.charge(reference="order-123", amount_minor=250_00,
                          currency="NGN", payer="customer@example.com")
# receipt["status"] == "pending"; send the customer to
# receipt["authorization_url"], then settle only on:
verified = provider.verify_charge(
    "order-123", expected_amount_minor=250_00, expected_currency="NGN")
assert verified["status"] == "succeeded"  # before fulfilment
```

Tests: `python3 -m unittest tests.test_rc5_payments tests.test_payments`
(localhost mock only); language-layer gating:
`python3 -m unittest tests.test_rc6_money tests.test_rc6_consent`.
