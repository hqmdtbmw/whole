# Clinic referral + ambulance network — authoring round 5, agent B (blind)

Source read: only `~/workspace/whole-lang/AGENTS.md`. No examples, docs,
source, tests, README or benchmark files were read.

## Results (exact)

- `whole check product.whole` → **0 errors, 11 warnings** (exit 0).
- `whole simulate product.whole` → **149/149 scenarios passed**, including
  every crafted money-rule attack: mandate absent / over per-transaction
  limit / wrong actor / wrong operation scope / expired / cumulative total
  exceeded (for both RecordDeposit and SettleReferralFees); dispatch with
  no deposit, insufficient deposit, one minor unit under the stored terms,
  and missing terms record; settlement amount one minor unit off the stored
  fee total and missing terms record; split rounding theft and percentages
  summing to 99.99 / 100.01.
- `whole build product.whole --out /tmp/...` → built from 87 graph nodes
  (256472 bytes, 44886 gzip, external mode); output deleted afterwards.
  No dist, no pycache (`PYTHONDONTWRITEBYTECODE=1` throughout).
- `whole fmt` applied (canonical form).
- Size: **606 lines, 87 nodes** — 1 product, 7 actors, 7 entities,
  29 operations, 9 journeys, 4 surfaces, 1 design, 4 policies, 2 consent,
  2 workflows, 3 logic, 6 views, 2 notifications, 1 budget, 9 unknowns.

## Repair rounds

1. First check: 0 errors already (10 warnings). First simulate: 146/149 —
   RecordDeposit create/set-kind scenarios failed. The `kind` enum field on
   ReferralPayment was redundant (status `confirmed` = deposit, `settled`
   = fee settlement already distinguishes them) and the set-clause broke
   when the mandate gate refused creation. Removed `kind` and both
   set-clauses → 149/149.
2. Self-review round (not checker-driven): added unknown
   `DepositCreditAgainstFee` (see gaps) and re-ran fmt/check/simulate:
   0 errors, 11 warnings, 149/149.

## Warnings (11, all classified)

- 9 × W007 open unknowns, intentional, each with a safe default:
  PaymentProvider, Currency, DepositPolicy, FeeTermsAuthority, RefundRoute,
  OfflineSyncConflict, AmbulanceAssignmentRule, PerformanceBudget,
  DepositCreditAgainstFee. No figures were invented for any of them.
- 1 × W011 qualitative budget limit ("to be set with the rural clinic
  pilot"). Accepted over inventing a latency number; permanent until the
  pilot sets one.
- 1 × W030 component bundle 36224 bytes vs 32768 default (datepicker,
  select, timepicker auto-detected from Date/DateTime/Enum fields plus
  `native_override: true`). Accepted explicitly; the cap was not raised
  to silence it. Date/time pickers are load-bearing for transport
  timestamps, so this is a real trade-off for rural connections.

## What is enforced (constructs, not prose)

- **Deposit gate on stored terms**: `DispatchAmbulance` carries a `deposit`
  money rule reading `deposit_required_minor` from the Referral record;
  confirmed deposit records (instalments sum) must reach it. Emergency
  referrals store zero on the record, so dispatch passes with no deposit;
  the dispatcher cannot declare urgency or a lower requirement at the gate.
- **Per-referral fee split**: `SettleReferralFees` carries a `split` rule
  over stored `Referral.clinic_pct / hospital_pct / ambulance_pct`, parts
  computed and injected into `clinic_minor / hospital_minor /
  ambulance_minor`; percentages must sum to exactly 100, allocation is
  largest-remainder to the minor unit.
- **Amount bound to stored terms**: `equals` binds the settlement amount to
  `Referral.fee_total_minor` exactly.
- **Consent mandates gate all money movement**: both RecordDeposit and
  SettleReferralFees carry a `mandate` rule against a ConsentMandate record
  — active state, patient match, operation scope, per-transaction limit,
  expiry judged against a declared `today`, and a cumulative total limit
  whose usage history is the unified ReferralPayment ledger
  (`usage_accepted=[confirmed, settled]`), so deposits and settlements
  count against the same cumulative total. Consent node
  `PatientMoneyConsent` covers RecordDeposit, DispatchAmbulance and
  SettleReferralFees (W046 clean).
- Typed fields, unique references, never-negative money fields, enum
  urgency/category/availability, forward-only lifecycles (every declared
  state is reachable by an operation), coordinator views, notification
  consent, audit policy (auditing is automatic; no hand-modelled audit
  entity).

## Honest prose gaps (declared, not enforced)

- **Emergency zero is stored, not forced at creation.** CreateReferral takes
  `deposit_required_minor` as an input; the invariant/policy/logic say
  emergency referrals store zero, but no construct forces
  `urgency = emergency ⇒ deposit_required_minor = 0`. A clinic storing a
  positive requirement on an emergency referral would block dispatch at the
  deposit gate. This is the sharpest safety gap.
- **Deposit credit against the fee is undecided** (unknown
  DepositCreditAgainstFee): settlement binds to the full fee total, so if
  the deposit is meant as an advance, the patient double-pays until the
  policy is agreed and modelled.
- **No deposit overpayment cap** and no referral-state guard on
  RecordDeposit (a deposit can be recorded against a draft/declined/
  cancelled referral, or above the requirement).
- **Lifecycle is forward-only, not an exact transition table**: settlement
  can run before completion, dispatch before acceptance, states can be
  skipped. Sequence discipline is prose in journeys/workflows.
- **Referential/state checks are prose**: suspended clinic/hospital,
  out-of-service ambulance, hospital matching the referral, and crew
  assignment are not enforced; refs are free text. Ambulance availability
  is not auto-updated by dispatch/completion (manual
  SetAmbulanceAvailability).
- **Identity binding is prose**: mandate matching compares the
  `patient_ref` input, not an authenticated person (no own-context
  scoping declared); own-record privacy relies on identity mode.
- **Percentages sum and mandate sanity are late-checked**: split sum is
  enforced at settlement, not creation; per-transaction ≤ total limit and
  expiry after grant date are not enforced at grant; mandate `operation`
  scope is free text, so patients need separate mandates for
  `record_deposit` and `settle_fees` (or `*`) and the UI must explain that.
- **Disputes**: only patients raise them (clinic/hospital disputes not
  modelled); a dispute does not freeze settlement;
  ReverseSettlementRecord has no enforced resolved-dispute precondition
  and moves no actual refund money (unknown RefundRoute); voiding a
  deposit removes it from the deposit sum and cumulative usage, though the
  audit trail keeps it.
- **Offline behaviour is declared prose**: queueing, sync order and
  conflict handling have no construct; offline emergency dispatch is
  recorded after the fact, so the deposit gate applies at recording time,
  not at the roadside. Notification SMS provider/failure/retry undeclared.
- **OutstandingDeposits view** sums stored requirements for accepted
  referrals; it does not subtract confirmed deposits, so coordinators see
  gross due, not shortfall.

## Self-score: 85/100

- Scope, actors, entities, lifecycles: 18/20 — whole network modelled,
  every state reachable; deducted for free-text refs and no Patient entity.
- Money-rule enforcement: 23/25 — deposit-on-stored-terms, stored-percentage
  split, equals, and mandate with cumulative total all attack-tested and
  passing; deducted for emergency-zero-at-creation and deposit-credit gaps.
- Consent: 9/10 — mandate records + consent coverage complete; deducted
  for identity binding being prose.
- Journeys, offline, surfaces, views, design: 13/15 — rural offline
  behaviour per operation and journey, six coordinator/dispatcher views;
  deducted for W030 bundle weight and gross-not-net deposit view.
- Disputes, audit, workflows, notifications: 8/10 — full dispute lifecycle
  and audit policy; deducted for no settlement freeze and refund route
  being an unknown.
- Unknowns and honesty: 9/10 — nine unknowns with safe defaults, no
  invented figures, qualitative budget kept; deducted because several
  unknowns block launch-critical money paths.
- Check/simulate/build evidence: 5/5 — 0 errors, 149/149, build verified
  and deleted, one genuine repair round.
