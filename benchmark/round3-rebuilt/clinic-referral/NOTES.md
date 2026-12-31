# Clinic referral — round-3 rebuild for rc6 money depth

Copy of `benchmark/authoring-round3/clinic-referral/product.whole`
(original untouched as evidence), upgraded to the rc6 money forms.
Not a blind authoring run: a rebuild proving the round-3 prose gaps
close. Self-score is the rebuilder's own.

## Final exact numbers

- `check`: **0 errors, 3 warnings** (the same 3 open unknowns).
- `simulate`: **87/87 scenarios passed**, including **7/7 money
  attack scenarios refused** (round 3: 83/83, 3 attacks).
- 455 lines, 67 nodes (round 3: 446 lines, 66 nodes; the extra node
  is a BillingConsent covering the declared split).

## Prose gaps closed

- **Deposit gate is data-bound to the referral record** —
  DispatchAmbulance no longer takes dispatcher-declared `urgency`
  or `deposit_required_minor` inputs (and the guard that trusted
  them is gone). The rule reads the stored terms:
  `deposit entity=ReferralDeposit ref=referral_reference
  reference_field=referral_reference amount_field=amount_minor
  required_entity=Referral required_ref=referral_reference
  required_field=deposit_required_minor accepted=[confirmed]`.
  A routine referral cannot be declared "emergency" at dispatch,
  and the required amount cannot be understated: deposits one
  minor unit under the stored requirement, and a missing referral
  record, are refused. An emergency referral stores
  `deposit_required_minor = 0` at creation and dispatch passes with
  no deposit — payment still never blocks an emergency.
- **Per-bill split percentages** — IssueBill declares
  `clinic_pct`/`hospital_pct`/`ambulance_pct` per bill
  (`parts=[clinic_minor:clinic_pct, ...]`); percentages summing to
  99.99 or 100.01 are refused, allocation stays exact
  largest-remainder. The unknown now asks only for the default
  percentages (safe_default 20/50/30).

## Still prose (honest)

- Bill total tied to a declared referral fee, and deposit netted
  against the final bill (no cross-record arithmetic form).
- State preconditions beyond lifecycle order (dispatch only from
  accepted, no cancel after delivery).
- Ambulance availability maintained by dispatch/driver operations;
  assigned-driver scoping; family notification consent.

## Self-score

**86/100** (round 3: 78). The round's biggest hole — a deposit gate
trusting declared inputs — is closed against stored terms, and
billing percentages are per-bill with exact-sum enforcement; docked
for state preconditions and stale availability.
