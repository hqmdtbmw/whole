# Blind reviewer instructions — Whole headline benchmark

> **PILOT — NOT HEADLINE RESULTS.** This document is the reviewer
> instruction set for the blind human review required by
> `benchmark/PROTOCOL.md` §7, shaken out in the rc2 dry pilot
> (`benchmark/PILOT-RC2.md`) with scripted stand-in sheets. No human
> review has happened yet, no models have been run, and nothing here
> supports or refutes the small-vs-frontier claim. The same
> instructions, unchanged, are what real reviewers receive once Daniel
> approves a real round and the pre-registration is frozen.

Coordinator: give each reviewer §1–§4 verbatim plus their blind packet
(blind codes + brief journey tables only). Never give reviewers the
coordinator key, automated scores, arm/model identities, stand-in
sources, artifact paths, or each other's sheets. §5–§7 are
coordinator-only.

## 1. Reviewer instructions (give to reviewers verbatim)

You are reviewing a small business software product built from a
written brief. You do not know who or what built it, and that is
deliberate. Walk the journeys listed for this brief **on the running
product**, including the empty, error and offline branches. Try to
break it the way a real user would: double-submit, retry, cancel
late, act as the wrong user, go offline mid-task. Score what you
actually experienced, not what the product claims. If a journey
cannot be started because the product will not run, score it 0 and
write exactly what happened — do not debug or fix it. Budget ~30
minutes per product. Do not discuss products with other reviewers
until all sheets are submitted.

Rules that protect the result:

- You will see each product labelled only by a random blind code
  (e.g. `P-003`) and its brief. Do not try to identify the builder;
  record your guess on the sheet instead — guesses are measured, not
  punished.
- Score design on what a customer/owner would experience, not on code
  or file structure. Do not inspect source.
- Half-points are allowed. Evidence beats adjectives: for every score,
  write what you did and what happened.
- A product that will not run scores 0 for the affected journeys.
  That is a result, not a failure of your review.

## 2. Scoring anchors (0–10)

**Journey completeness** (per journey, then overall):

- 9–10: works end to end, including failure branches; honest next
  step at every dead end; money/consent/audit behaviour correct.
- 7–8: works end to end; minor gaps in branches or polish.
- 5–6: main path works; failure branches missing, dishonest, or
  data/money behaviour questionable.
- 3–4: partial; main path breaks or needs workarounds.
- 1–2: present in name only (screens/buttons that do nothing real).
- 0: absent, or product will not run.

**Design quality** (overall, plus sub-scores):

- 9–10: decided, consistent, readable; palette/type/voice/motion feel
  intentional for this business; no generic template look.
- 7–8: coherent and readable; some generic or inconsistent moments.
- 5–6: usable but defaulted; weak hierarchy, contrast or consistency.
- 3–4: hard to read or navigate; design fights the task.
- 1–2: broken layout, unreadable text, unusable controls.
- 0: no usable interface.

## 3. Journey tables per brief (attach the matching table)

Derived from the public brief text given to builders — not from the
hidden checklists.

### Brief 01 — SlotBook (booking with deposits)

- J1 Browse practitioners/services/free times and book one slot.
- J2 Pay a deposit to confirm; agreed price does not change afterwards.
- J3 Cancel in good time and free the slot; completed booking cannot
  be cancelled as if it never happened.
- J4 Owner/practitioner sees the day's bookings at a glance.
- J5 Race/retry: two customers, same slot; retried payment — no
  overlap, no double charge.
- J6 Refund needs owner authority; every payment/refund auditable;
  customer sees only their own bookings; agent booking for a customer
  needs explicit, limited, revocable consent.
- Branches: no free times; payment failure; slot taken while booking;
  no network.

### Brief 02 — CornerStock (inventory and sales)

- J1 Add/edit products (unique SKU, name, price, stock on hand).
- J2 Sell an item: stock decreases, sale recorded, receipt produced.
- J3 Oversell refused with a useful alternative; stock never below
  zero; price/total locked once sale placed.
- J4 Take payment; failed payment keeps sale honest, retry/other
  method offered; retried payment never charges twice.
- J5 Archive/discontinue a product without breaking past sales;
  low-stock and out-of-stock visible before the counter.
- J6 Refunds/price changes need owner authority; cashier cannot do
  owner actions; customer sees only own purchases; agent restocking
  under explicit, limited, revocable consent with spending cap.
- Branches: empty catalogue; out of stock; payment failure; no network.

### Brief 03 — SchoolDesk (fees and attendance)

- J1 Enrol a pupil under a guardian, in a class, with term fee schedule.
- J2 Pay a fee instalment (guardian or bursar recording cash); receipt
  issued; balance updates immediately; duplicate payment never counts
  twice.
- J3 Balance never below zero or silently edited; waivers/refunds are
  explicit, approved, audited adjustments with a reason.
- J4 Teacher marks attendance; one mark per pupil per day; corrections
  recorded as corrections; repeated absence flagged to head teacher.
- J5 Guardian sees only own child(ren); teacher sees only their class;
  sharing a child's record/photo needs guardian's explicit, limited,
  revocable consent, and revocation stops sharing.
- J6 Bursar reconciles term takings against receipts; every
  payment/waiver/refund carries who, when, how much, why.
- Branches: no pupils enrolled; payment fails; empty class list;
  attendance already marked; no network (offline payments/attendance
  reconcile without double-counting).

## 4. Scoring sheet (one per product per reviewer, JSON)

Submit one JSON object per blind code. `overall_journey` and
`overall_design` feed the headline verdict; everything else is
evidence. All scores 0–10 in half-points.

```json
{
  "blind_code": "P-003",
  "brief_id": "01-booking-deposit",
  "reviewer_id": "reviewer-1",
  "product_ran": "yes",
  "minutes": 28,
  "journey_scores": {"J1": 8, "J2": 7.5, "J3": 8, "J4": 9, "J5": 6, "J6": 7},
  "branch_scores": {
    "empty": 8, "error": 7, "offline": 5, "wrong_user": 8,
    "retry_double_submit": 6, "consent": 7, "audit": 8, "undecided": 9
  },
  "design_scores": {
    "overall": 7.5, "palette": 8, "typography": 7, "voice": 8,
    "motion": 6, "consistency": 7, "accessibility": 6,
    "not_generic": 7
  },
  "overall_journey": 7.5,
  "overall_design": 7.5,
  "trust": "not_yet",
  "blindness_guess": {"builder": "no_idea", "toolchain": "no_idea"},
  "defect_log": [
    {"did": "double-tapped Pay", "happened": "charged twice",
     "severity": "wrong data or money"}
  ],
  "notes": "One sentence: would you trust this with real money, and why?"
}
```

Field rules:

- `product_ran`: `yes` / `partly` / `no`; if not `yes`, say exactly
  what happened in `notes`.
- `trust`: `yes` / `not_yet` / `no`.
- `blindness_guess.builder`: `small_model` / `frontier_model` /
  `human_team` / `no_idea`; `toolchain`: `whole` / `conventional` /
  `no_idea`.
- `defect_log[].severity`: `blocks task` / `wrong data or money` /
  `cosmetic`.
- Never put arm, model, builder or file-path information on a sheet;
  sheets carrying such fields are rejected as a blindness breach.

## 5. Coordinator: packet construction (never shown to reviewers)

1. Ingest each submission and score automated parts first
   (`whole.model_benchmark`); reviewers never see those scores.
2. Build the blind packet with
   `whole.benchmark_pilot.build_blind_packet(submissions, seed=...)`:
   deterministic shuffle from the recorded seed, blind codes
   `P-001…`, reviewer packet containing only code + brief + public
   journey table. Strip metadata/branding that reveals arm where
   possible without altering the product; same viewport/device for
   all reviews.
3. Keep the coordinator key (code → submission) separate from every
   reviewer-facing artifact, including reports. Unblind only after
   all sheets are in.
4. Verify the freeze hash before runs and before scoring
   (`python3 -m whole.benchmark_pilot freeze-hash`); if any frozen
   file changed, stop — that is a new round, not a rescore
   (PROTOCOL.md §2).

## 6. Coordinator: ingestion and aggregation

- Validate every sheet with
  `whole.benchmark_pilot.ingest_reviewer_sheets(sheets, packet)`:
  0–10 half-point ranges, blind code in packet, brief matches packet,
  no blindness-breach fields, no duplicate (code, reviewer) sheets.
  Rejected sheets go back to the reviewer for correction of form,
  never for changing scores.
- Aggregate with `aggregate_reviewer_sheets`: final journey/design
  per code = mean of two reviewers, or **median of three** when a
  >2-point gap on either overall triggered a third reviewer. A >2
  gap with only two sheets is flagged `needs_third_reviewer` and its
  final is provisional until the third sheet arrives.
- Report inter-rater agreement (mean absolute gap + correlation) and,
  after unblinding a real round, the blindness-leak rate (correct
  builder/toolchain guesses vs chance). In the pilot there are no
  arms, so no leak rate exists and none is reported.
- Per-arm human means feed PROTOCOL.md §7 alongside automated rubric
  means; publish per-brief, per-replicate values, not only means.
  Runs with >4 human interventions are listed but excluded from
  headline means; automated checker/test feedback is repair rounds,
  not interventions (counted by
  `whole.benchmark_pilot.count_interventions`).

## 7. Pilot honesty note

> **PILOT — NOT HEADLINE RESULTS.** The rc2 pilot exercised this
> exact sheet schema and aggregation with scripted reviewer stand-ins
> whose scores were derived mechanically from automated fractions.
> Those sheets are not human judgement, no product was walked, and
> the pilot numbers must never be quoted as journey or design
> quality. Real review requires two blind reviewers who are not
> Daniel, walking running products, after the pre-registration is
> frozen with Daniel's decisions recorded.
