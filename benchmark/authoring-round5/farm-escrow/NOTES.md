# Farm escrow marketplace — blind authoring trial round 5, agent C

Authored blind from `AGENTS.md` only. No examples, docs, source, tests,
README or benchmark files were read.

## Results (exact)

- `whole check`: **0 errors, 11 warnings** on the first check; same after
  `whole fmt --write` canonicalisation.
- `whole simulate`: **131/131 scenarios passed, 0 failed** (includes the
  crafted money-rule attack scenarios: unbalanced ledger, early /
  over-proportion / cumulative escrow release, delivered ratio cap, split
  rounding theft and 99.99/100.01 sums, missing/insufficient/one-minor-under
  deposit, off-by-one equals, absent/expired/wrong-actor/wrong-scope/
  over-per-transaction/cumulative-total mandate — all refused as designed).
- `whole build` to `/tmp` only: succeeded, 74 graph nodes; output deleted
  immediately. No `dist`, no `__pycache__` left anywhere.
- Repair rounds: **0 error-repair rounds** (first draft checked clean);
  1 formatting pass (`fmt --check` failed, `fmt --write` applied, re-check
  still 0 errors / 11 warnings, 480 lines unchanged).
- Size: **480 lines, 74 nodes** — 1 product, 7 actors, 8 entities,
  15 operations, 6 journeys, 6 surfaces, 6 views, 1 design, 1 consent,
  4 policies, 2 workflows, 3 logic, 2 notifications, 1 integration,
  1 budget, 10 unknowns.
- Warnings: 10 × W007 open unknowns (each with a safe default) + 1 × W011
  qualitative budget limit. All intentional: the brief gives no figures, so
  none were invented.

## How the brief is covered

- **Consent mandates with per-transaction + cumulative total limits:**
  `ConsentMandate` records (grantor, scope, both limits in minor units,
  expiry) gate `FundEscrow`, `ReleasePartialDelivery` and
  `RefundUndelivered` via declared `money: "mandate ..."` rules with
  `total_limit_field` + usage history per operation type, plus a `consent`
  node covering every money operation (W046). Revocation is an operation.
- **Dispatch requires the stored deposit:** `DispatchOrder` carries a
  `deposit` rule reading `deposit_required_minor` from the stored `Order`
  record; accepted `EscrowHold` amounts must sum to at least that.
- **Partial release in delivered/ordered proportion:** `escrow` rule with
  `delivered_field`/`ordered_field` stored on the hold (confirmed or
  arbitrated quantity, never a caller percentage), `released_field`
  incremented on each release so cumulative release is capped.
- **Split farmer/aggregator/transporter by per-order percentages:** `split`
  rule reading `Order.farmer_pct` / `aggregator_pct` / `transporter_pct`
  stored terms; parts are created-`Settlement` fields, computed and
  injected; sums other than exactly 100 are refused.
- **Balanced ledger entries:** `ledger` rule with separate debit/credit
  inputs on funding, release, refund and `PostLedgerEntry`, which creates
  append-only `LedgerEntry` records; workflows chain release/refund to
  ledger posting with idempotent retry.
- **Refunds for undelivered portions:** `RefundUndelivered` from
  partially-delivered / arbitrated / refund-pending states, capped by the
  unreleased remainder, incrementing both released and refunded counters.
- **Arbitration:** any party (`Party` base actor) raises a dispute, which
  moves order and hold to `disputed` — outside every `release_from` list,
  so release and refund freeze by construction; `ResolveDispute` fixes the
  awarded delivered quantity on the hold, after which the same proportion
  rule governs release and the remainder is refundable.
- **Offline:** money never moves offline (fund/dispatch/release/refund/
  ledger/arbitration/close refuse with reasons); drafts, delivery
  confirmations, arrival reports, cancellations and disputes queue with
  device timestamps and pending state shown. Every operation and journey
  declares its offline branch.
- **Views per party:** BuyerOrders, FarmerSettlements,
  AggregatorSettlements, TransporterSettlements (share aggregates),
  ArbitratorDisputes, OperationsLedger; one surface per party.
- **Audit everything:** `policy Audit` + automatic audit log (no hand-modelled
  audit entity, per the guide); ledger and audit are append-only, corrected
  by reversing entries.
- **Unknowns, not invented figures:** payment provider/currency, mandate
  limit ceilings, default split percentages, deposit determination,
  arbitration authority/evidence/timeline, deadline/refund window, quality
  grading, platform fee, offline sync conflicts, performance targets — each
  an `unknown` with a short safe default that ships (e.g. sandbox ledger
  only, no default split, no fee deducted, escrow frozen until arbitration).

## Honest prose gaps (declared, not enforced)

1. **Refund ceiling is prose.** The escrow rule caps a refund at the
   unreleased remainder, but "undelivered proportion of order value" is a
   `logic` node + failure text, not a construct — a refund up to the full
   remainder after partial delivery is not refused by the checker/runtime
   rules as declared.
2. **Mandate cumulative total is per operation type.** Usage history is
   `EscrowHold` for funding, `Settlement` for release, `Refund` for refund,
   so the total limit caps each movement type separately, not one combined
   pot across funding + release + refund.
3. **Ledger posting is not atomic with settlement.** Release/refund carry
   the balanced-ledger rule on their own inputs, but the `LedgerEntry`
   record is a second operation chained by workflow; a crash between them
   leaves a settled movement with posting pending (declared in the workflow
   failure branch, not prevented).
4. **`InitialiseEscrow` reset protection is prose.** Counters start unset, so
   a dedicated initialise operation zeroes them; "never reset a hold that has
   released anything" is failure text, not a guard.
5. **State guards on Cancel/Close/Confirm are prose.** Cancelling a
   dispatched order, closing with a remainder, confirming a delivered
   quantity above ordered or below a previous confirmation, and split
   percentages summing to 100 at order creation are all described in failure
   branches but not enforced by guards/invariants (split sum is enforced at
   release; dispute freeze *is* enforced via lifecycle states).
6. **View/privacy scoping is prose.** Views filter by status or aggregate
   shares; "only orders naming you" owner-scoping relies on runtime identity
   mode, and the privacy text does not enforce it. Farmer/transporter
   journeys are mostly read + dispute; they have no delivery-report
   operation of their own (buyer confirms delivery).
7. **No own-records scoping** (`own_field`/`own`) on money rules, so
   prerequisite records are matched by reference alone.
8. Escrow `released`/`refunded` terminal states and `ConsentMandate`
   `expired`/`exhausted` states are declared but no operation moves records
   into them (expiry is judged by date in the mandate rule; closing moves
   the hold to `closed`).

## Self-score: 84/100

| Rubric | Score | Reasoning |
|---|---|---|
| Brief coverage | 22/25 | Every brief element modelled: mandates, stored deposit, proportional partial release, per-order 3-way split, balanced ledger, refunds, arbitration, offline, per-party views, audit. Deductions: quality grading and platform fee left as unknowns (honest, but unresolved scope); farmer/transporter have thin operation sets. |
| Money enforcement | 19/25 | Declared constructs, not prose, for mandate (per-tx + cumulative + expiry + scope + actor), equals-to-order-total, stored-terms deposit, delivered-ratio escrow cap with cumulative released counter, stored-percentage split, balanced ledger with separate debit/credit. Deductions: refund undelivered-proportion ceiling prose-only; cumulative mandate total split per operation type; ledger record posting non-atomic; no own-records scoping. |
| Journeys, views, offline, design | 16/20 | Six journeys with empty/error/offline branches, six views, six surfaces, decided design (skin, tokens, native override). Deductions: view owner-scoping prose; some journey steps are UI placeholders for party actions with no operation behind them. |
| Unknowns honesty | 13/15 | Ten unknowns with safe defaults instead of invented figures; qualitative budget kept as a visible W011 rather than a fabricated number. Deduction: deposit safe default ("full order total") is a real product decision the owner may not want. |
| Checker / simulate evidence | 14/15 | 0 errors first check, 131/131 simulate including all money attack scenarios, build succeeds, fmt canonical. Deduction: 11 warnings remain open by design and simulate does not exercise the prose gaps above. |
| **Total** | **84/100** | Clean-checking, money-rule-enforced product; the remaining distance to 100 is the prose gaps listed, chiefly the refund ceiling and per-type mandate totals. |
