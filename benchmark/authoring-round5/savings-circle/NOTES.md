# Savings circle (ajo/esusu) — blind authoring trial round 5, agent A

## Placement blocker (honest)

Intended destination `~/workspace/whole-lang/benchmark/authoring-round5/savings-circle/`
could not be created: every write under `~/workspace` fails with
`Disk quota exceeded` (verified at workspace root, `whole-lang/`, and the
target path; `df` shows the filesystem itself is not full, so this is a
quota). `product.whole` and this `NOTES.md` were therefore authored in
`/tmp/whole-r5-savings/` and need moving once quota is freed. No files were
deleted to make room. Only `~/workspace/whole-lang/AGENTS.md` was read.

## Results (exact)

- `whole check`: **0 errors, 12 warnings** (exit 0), after `whole fmt --write`.
- `whole simulate`: **196 passed, 0 failed** (exit 0), including 20 refused
  money-rule attacks (unbalanced ledger, mandate expired / over per-transaction
  / over cumulative total, pool and rotation and equals refusals).
- `whole build --out /tmp/whole-r5-build`: succeeded, 106 graph nodes,
  287,662 bytes (50,835 gzip), external mode. Output deleted immediately.
  No `dist`, no `__pycache__` (`PYTHONDONTWRITEBYTECODE=1` throughout).
- Size: **764 lines, 106 nodes** — 1 product, 4 actors, 12 entities,
  39 operations, 14 journeys, 1 design, 3 surfaces, 6 policies, 4 consents,
  2 workflows, 3 logic, 1 budget, 1 integration, 4 views, 11 unknowns.

## Repair rounds

- Round 0 (first check): 0 errors, 13 warnings. One warning was a false
  money-movement flag (W046) on `MarkCyclePayoutDue`, which moves no money.
- Round 1: renamed it `MarkCycleDue` and the cycle state `payout_due` → `due`.
  Re-check: 0 errors, 12 warnings. Then `fmt --write`, re-check (0/12),
  simulate (196/196), build to `/tmp`, delete build output.
- No error-repair rounds were needed; the money rules were declared in the
  canonical forms from the guide on first writing.

## Warnings (12, all deliberate)

- 11 × W007 open unknowns, each with a safe default and no invented figure:
  payment provider (cash only), circle terms (set per circle before joining),
  penalty terms (no penalty charged), position assignment (declared order at
  joining), payout delay limit (delay declared with reason), default after
  early payout (member remains liable), dispute authority (admin review,
  written outcome), mandate caps (member sets explicit limits), identity
  verification (cooperative verifies member), offline receipt security
  (unique code, no credit yet), budget figures (measure before launch).
- 1 × W011 qualitative budget limit ("declared before launch") — preferred
  over inventing a latency figure, per guide §21.

## What is enforced vs prose (honest gaps)

Enforced by constructs, not prose:

- Contribution equals the circle's declared fixed amount (`equals`).
- Consent mandates gate both contribution and payout: actor, scope,
  per-transaction limit, cumulative total limit over accepted usage,
  expiry against a declared date, active state (`mandate` ×2).
- Payout only to the next unpaid member in declared position order
  (`rotation`), and payout equals the cycle's treasurer-confirmed pool
  scoped to that circle (`pool` with own-records scoping) — so offline
  cash credits nobody until treasurer confirmation.
- Balanced double-entry ledger postings (`ledger`, separate debit/credit
  inputs); consent coverage on every money operation (W046 clean).
- Composite distinct: one active membership and one holder per payout
  position per circle, one cycle per circle/period, one late/missed record
  and at most one penalty ever per member/cycle. Unique receipt codes and
  references; forward-only lifecycles.

Prose-only gaps (not verified by the checker/simulator):

1. **Position swap application does not mutate `Membership.payout_position`.**
   `ApplyPositionSwap` records the applied swap, but no effect swaps the two
   membership records, so `rotation` still reads the original positions.
   Biggest single gap.
2. **Net member balance is not computed.** Views aggregate confirmed
   contributions and paid payouts separately; net position and penalties
   outstanding are `logic MemberBalance` prose. Pending receipts correctly
   never count.
3. **Identity binding is prose.** Counterpart consent, dispute withdrawal and
   own-history checks name the person in an input; actor type is enforced,
   that the caller is that person depends on runtime identity mode.
4. **Penalty amount is unbound.** No declared penalty-terms record exists to
   `equals`-bind against (terms are an unknown, safe default no penalty);
   `MarkPenaltyPaid` does not verify its receipt against a confirmed record.
5. **Ledger linkage is manual.** Posting is a separate treasurer operation;
   its amount is balanced but not bound to the receipt/payout it references.
6. **Date comparisons are prose**: delay declared before the due date,
   revised date after the original, late judged against due date + grace.
7. **Dispute resolution text is an audited input, not a stored field** on
   `Dispute`; exit-after-early-payout obligation check is prose; mandate
   `scope` is free text matched literally; contribution/membership/cycle
   references are not foreign-key enforced. No notification nodes declared
   (recipient notification is a journey step only).

## Self-score: 84/100

| Area | Score | Reasoning |
|---|---|---|
| Scope completeness | 18/20 | Every brief element modelled: fixed contributions, declared order, treasurer confirmation, offline agent cash with unique codes, late/missed + one penalty, delays with reason, consented swaps, disputes with resolution, mandate limits/expiry, balances/history views, audit. Notifications and exit-settlement mechanics thin. |
| Money enforcement | 17/20 | Equals + mandate (per-tx, cumulative, expiry) + rotation + pool + ledger all declared and attack-tested in simulation; penalty amount and ledger-to-receipt linkage remain prose. |
| Offline / consent / audit | 13/15 | Pending-until-confirmed credit gate is structural via pool/views; consent covers all money ops; receipt-code security and identity binding are unknown/prose. |
| Journeys / surfaces / design | 9/10 | 14 journeys with empty/error/offline branches, 3 actor surfaces, decided warm design with tokens; no notification declarations. |
| Unknowns honesty | 10/10 | No invented amounts, rates, limits or dates; 11 unknowns with short safe defaults; qualitative budget kept as a warning. |
| Data model / lifecycle | 7/10 | Typed fields, enums, composites, one create op per entity; but swap does not rewrite positions, net balance uncomputed, resolution unstored. |
| Check / simulate / build evidence | 10/10 | 0 errors first check, 196/196 simulate, build succeeds and was deleted; only deliberate warnings remain. |
| **Total** | **84/100** | A clean, money-enforced graph whose remaining weaknesses are named prose gaps, chiefly swap application and net balance. |
