# Clinic referral + ambulance network — authoring round 4, agent B

Blind trial: authored from `AGENTS.md` only. No examples, docs, source,
tests, other benchmark rounds, or README were read.

## What was authored

`product.whole` (451 lines, 68 graph nodes per build output), targets
`[web, android, agent_mcp]`.

- Actors: `Clinician`, `Dispatcher`, `Driver`, `HospitalAdmin`, `Patient`
  (role-based access via operation actors + `policy Access`).
- Entities (typed fields, lifecycles, invariants, privacy):
  `Referral` (urgency `Enum[emergency, urgent, routine]`, reason, patient
  details with `private` modifiers, decision reason, stored terms
  `deposit_required_minor` / `bill_amount_minor`),
  `ReferralDeposit`, `AmbulanceTrip`
  (`assigned → en_route → arrived → patient_loaded → delivered`),
  `ReferralBill`, `BillPayment`, `PaymentMandate`, `NotificationConsent`.
- Operations (15): `CreateReferral`; `AcceptReferral` / `RejectReferral`
  (both record `decision_reason` via set-clause; accept also stores the
  deposit and bill terms on the referral); `PayDeposit`;
  `DispatchAmbulance`; driver chain `MarkEnRoute`, `MarkArrived`,
  `MarkPatientLoaded`, `MarkDelivered` (also moves the referral to
  delivered); `IssueBill` (after delivery, moves referral to billed);
  `PayBill`; `GrantNotificationConsent` / `RevokeNotificationConsent`;
  `GrantPaymentMandate` / `RevokePaymentMandate`. Every operation declares
  failure and offline behaviour: clinician/hospital/dispatcher/driver
  actions queue on device and sync in order; money confirmations refuse
  offline (intent queues only, never a confirmed deposit/payment offline).
- Notifications at every step: 12 `notification` nodes (created, accepted,
  rejected, deposit confirmed, dispatched, en route, arrived, loaded,
  delivered, bill issued, bill paid, consent granted), each bound to
  `consent PatientNotificationConsent` and its triggering operation.
- Views: `PendingReferrals` (filter `status = created`, HospitalAdmin),
  `AmbulanceStatus` (all trips, Dispatcher), `BillingSummary`
  (`count as bills`, `sum(amount_minor) as total_billed_minor`,
  `sum(amount_paid_minor) as total_paid_minor`, HospitalAdmin).
- 6 journeys with empty/error/offline branches, 4 surfaces (clinician,
  hospital, dispatch+driver, patient), one design (`skin: technical`,
  `native_override: true`, contrast-safe ink/accent), policies Money /
  Access / Audit / OfflineSync, a `logic DepositRequirement` node, and a
  qualitative budget. Audit trail is the platform audit log + generated
  audit view per the guide — no hand-modelled AuditEntry entity.
- 6 unknowns, no invented figures: stored-terms amounts (and whether
  emergency deposit is always zero), payment provider + currency, mandate
  default limits/expiry, notification provider / no-smartphone fallback,
  offline queue retention + conflict resolver, latency/volume budget
  figure. Safe defaults are short human phrases (e.g. "sandbox only, no
  real money", "patient sets limit and expiry").

## Repair rounds

- Round 0 (first check): `0 error(s), 9 warning(s)` — 2× W046
  (`GrantPaymentMandate` / `RevokePaymentMandate` flagged as money-shaped
  with no covering consent), 1× W011 (qualitative budget limit),
  6× W007 (open unknowns).
- Round 1 (one repair): added `GrantPaymentMandate` and
  `RevokePaymentMandate` to `PatientMoneyConsent.operations`.
  Result: `0 error(s), 7 warning(s)`.
- Simulate (first run, no changes needed): 95/95 passed, 0 failed.
- `whole fmt --write`, then re-verified: fmt `--check` clean,
  check still `0 error(s), 7 warning(s)`, simulate still 95/95.
- Build to `/tmp` succeeded and was deleted; no dist/`__pycache__` left.

Remaining 7 warnings are deliberate: 6 open unknowns (undecided figures
the brief does not give) and 1 qualitative budget limit (W011), which the
guide (§21) prefers over an invented latency figure.

## Final numbers (verbatim)

Check (stderr summary):

```text
0 error(s), 7 warning(s)
```

Warnings verbatim (from simulate stderr; same set as check):

```text
warning W011 budget:AppResponsiveness: budget AppResponsiveness limit 'responsive on low-end android, figure undecided' has no number in it
warning W007 unknown:StoredTermsAmounts: open unknown StoredTermsAmounts: What deposit and bill amounts apply per urgency and hospital, and is the emergency deposit always zero?
warning W007 unknown:PaymentProviderAndCurrency: open unknown PaymentProviderAndCurrency: Which payment provider and currency handle deposits and bill payments at launch?
warning W007 unknown:MandateDefaults: open unknown MandateDefaults: What default per-transaction limit, total limit, and expiry period should a patient mandate carry?
warning W007 unknown:NotificationChannel: open unknown NotificationChannel: Which provider sends sms, push, and voice notifications, and what reaches a patient with no smartphone?
warning W007 unknown:OfflineQueueRetention: open unknown OfflineQueueRetention: How long may queued offline actions be retained, and who resolves a decision conflict found on sync?
warning W007 unknown:LatencyBudgetFigure: open unknown LatencyBudgetFigure: What operation latency and daily volume budget must the android app meet?
```

Simulate: 95 scenarios, 95 `"passed": true`, 0 `"passed": false`
(95/95), exit 0. Money attack scenarios all refused, including verbatim:

```text
deposit-before-service refused: 0 minor units of accepted deposit recorded for 'target-1', 5000 required
deposit-before-service refused: 4999 minor units of accepted deposit recorded for 'target-1', 5000 required
amount 5001 minor units does not equal the stored terms Referral.deposit_required_minor = 5000 minor units; refused to the exact minor unit
amount 5001 minor units does not equal the stored terms Referral.bill_amount_minor = 5000 minor units; refused to the exact minor unit
amount 5001 minor units does not equal the stored terms ReferralBill.amount_minor = 5000 minor units; refused to the exact minor unit
mandate expired on 2025-12-31 (today 2026-01-01); operation refused
amount 10001 minor units exceeds the mandate per-transaction limit 10000 minor units; operation refused
```

Build (output to `/tmp`, deleted after):

```text
Built /tmp/clinic-dist/ (index.html, app.css, app.js, manifests.json, graph.json, asset-manifest.json) from 68 graph nodes; 177164 bytes (35056 gzip), mode=external.
```

## Money rules: enforced vs prose

Enforced (constructs, simulator attack-tested):

- Deposit-before-dispatch from stored terms: `DispatchAmbulance` carries
  `money: "deposit entity=ReferralDeposit ref=referral_reference
  reference_field=referral_reference amount_field=amount_minor
  required_entity=Referral required_ref=referral_reference
  required_field=deposit_required_minor accepted=[confirmed]"`. The
  dispatcher cannot declare urgency or amount at the gate; emergency
  terms store `deposit_required_minor = 0` and pass with no deposit.
- Deposit amount equality: `PayDeposit` `equals` against
  `Referral.deposit_required_minor`.
- Bill amount equality: `IssueBill` `equals` against
  `Referral.bill_amount_minor` (stored at acceptance).
- Payment amount equality: `PayBill` `equals` against
  `ReferralBill.amount_minor`.
- Mandate gating: `PayBill` `mandate` rule — mandate record must exist,
  be `active`, belong to the paying patient (`actor_field`), cover
  `pay_bill` (`operation_field=scope`), be within
  `per_transaction_limit_minor`, and be unexpired against the declared
  `today` input. Grant/revoke are real operations moving the mandate
  record `active → revoked`.
- Consent coverage (W046 clean): `PatientMoneyConsent` covers
  `PayDeposit`, `PayBill`, `GrantPaymentMandate`, `RevokePaymentMandate`;
  `policy Money` present (W006).
- Supporting enforcement: `nonneg` money fields + never-negative
  invariants; composite distinct (one active trip per referral, one
  issued/paid bill per referral, one granted notification consent per
  patient+channel); composite bounded `amount_paid_minor <= amount_minor`;
  unique references; forward-only lifecycles (driver chain order);
  enum urgency/channel.

Prose only (declared, not machine-enforced — not claimed otherwise):

- Emergency ⇒ stored deposit 0 and non-emergency ⇒ positive deposit.
  This lives in `AcceptReferral.requires` and `logic DepositRequirement`.
  The guide gives no construct binding the urgency enum to the terms
  amount, so a hospital admin could store 0 for a routine referral (or a
  positive deposit for an emergency) and the deposit gate would honour
  the stored figure. This is the biggest remaining hole.
- State preconditions beyond forward-only lifecycle: accepted-before-
  dispatch, delivered-before-billing, decide-once. Forward moves can skip
  states (e.g. created → dispatched), so these are `requires:` prose; the
  guide documents no record-state guard form, and an unevaluable `guard:`
  skips rather than enforces, so none was faked.
- Mandate cumulative `total_limit_minor` is stored but not enforced
  (guide §20: cumulative total usage not yet enforced).
- Deposit instalments: the deposit rule sums confirmed deposits, but
  `PayDeposit`'s `equals` forces each payment to the full stored amount,
  so in practice the deposit is a single full payment; true instalments
  would need the equals rule dropped, weakening amount binding.
- Notification recipient/channel binding: `notification` nodes have no
  recipient field (guide §19) and declare `channel: sms`, while consent
  is granted per channel (`sms`/`push`/`voice_call`); nothing binds the
  granted channel to the node's channel, and the recipient is only the
  patient named on the referral/operation. Consent re-check at delivery
  is platform behaviour per the guide.
- Offline queue/sync, audit trail, and per-record role scoping
  (e.g. only the assigned driver moving a trip — `driver_reference` is
  not checked against the acting driver) are policy/offline prose plus
  platform actor permissions and automatic audit.
- `AmbulanceStatus` view is unfiltered (all trips): the guide documents
  only `status = x` filters, no in-list form, so no filter was invented.

## Struggles with the guide

- §1's kind list omits `view` and `notification`; they only appear in
  §14–15/§19. An author stopping at §1 would fake views as read
  operations.
- Several forms had to be assembled from fragments and guessed:
  set-clause syntax (`set Referral.decision_reason = decision_reason
  where referral_reference = referral_reference`), view
  filter/aggregate/actor/empty shape, notification field values
  (`channel: sms` bare word). All were accepted first try, but the guide
  never shows one complete view/notification/set example together.
- W046 false positive: `GrantPaymentMandate`/`RevokePaymentMandate` are
  consent management, not money movement, but the pay-shaped name check
  flags them; the repair (list them under a consent) is easy but
  semantically muddy.
- No construct or worked form for: urgency→terms binding, record-state
  preconditions, cumulative mandate limits, notification
  recipient/channel binding, view in-list filters. Each forced prose.
- Native target wants a budget node, but the brief gives no figure;
  §21's "qualitative budget leaves a permanent W011" resolved it, at the
  cost of a warning that looks like sloppiness in the count.

## Self-score: 84/100

Full brief coverage (referral + decision reasons, deposit-gated dispatch
with emergency bypass via stored terms, five-step driver chain,
consent-gated notifications at every step, bill/payment bound to stored
terms under an expiring mandate, offline queueing, five roles, audit
policy, three views, web+android+agent_mcp), check 0 errors, simulate
95/95 with every money attack refused, and no invented figures.
Deductions: the emergency/terms link and state preconditions are prose
(-8), notification channel/recipient and driver-identity binding are
unbound (-4), cumulative mandate limit and instalment deposits are
unresolved (-4). A clean check here is real for the money gates, but the
clinical state machine around them is still partly prose.
