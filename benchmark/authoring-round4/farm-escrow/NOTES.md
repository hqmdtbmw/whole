# Farm escrow — blind authoring trial round 4, agent C

Authored from `AGENTS.md` only. No examples, docs, source, tests, other
benchmark rounds or README were read. Only `check|simulate|build|fmt` were
run on my own product; build output went to `/tmp` and was deleted.

## What I authored

`product.whole` — 438 lines, 65 graph nodes: 1 product, 6 actors (Farmer,
Buyer, Aggregator, Transporter, Arbitrator, PlatformOperator), 8 entities
(ProduceLot, Order, EscrowHold, Shipment, Dispute, Mandate, Settlement,
LedgerEntry), 20 operations, 7 journeys, 5 surfaces, 1 design, 4 policies,
1 workflow, 3 consent nodes, 1 logic node, 3 views, 5 unknowns.
Targets `[web, android, server, agent_mcp]` as briefed.

Flow: farmer lists a lot → buyer places an order storing total and the
farmer/aggregator/transporter split percentages on that order → buyer pays
into escrow (amount bound to stored total, mandate-gated) → aggregator
assigns a transporter only against the funded escrow → pickup/location
tracking → buyer confirms full or partial delivery (delivered proportion
stored on the hold) → release splits exact to the minor unit, capped by
that proportion, remainder stays held → quality dispute moves the hold to
`disputed`, arbitrator decision moves it to `arbitrated_release` or
`arbitrated_refund`, and only the matching money path opens → balanced
ledger entries, automatic audit, offline queueing for non-money actions
and offline refusal for money movement. Views: EscrowStatus,
FarmerEarnings (sum of `farmer_minor` grouped by farmer), PendingDeliveries.

Undecided figures are unknowns, never invented: PaymentProvider (incl.
currency), SplitPercentages (who sets them / starting values),
MandateLimits (default limit/expiry), ArbitratorAppointment,
PerformanceBudget. Each has a short safe_default.

## Repair rounds

- **Round 1 — first check: 4 errors, 8 warnings.** 4× W046 (PayIntoEscrow,
  ReleaseEscrow, RefundEscrow, PostLedgerEntry had `money:` rules but no
  covering consent node — my omission, the guide states this plainly),
  W009 (DecideDisputeRefund inferred as money movement), W010 (workflow
  missing compensation), W011 (android target, no budget), 5× W007 (open
  unknowns, deliberate).
- **Round 2 — repairs applied:** added BuyerEscrowConsent,
  FarmerRefundConsent, PlatformLedgerConsent; declared workflow
  compensation; renamed DecideDisputeRefund → DecideDisputeReturn so an
  arbitration decision is not misread as the refund itself.
  Check: **0 errors, 6 warnings**. Simulate: **123/123 passed**.
- **Round 3 — self-hardening (not checker-driven):** added
  CorrectOrderSplit (repair path if stored percentages don't sum to 100),
  CancelOrder, RevokeFarmerMandate, an OrderTotal logic node, wider
  PendingDeliveries filter, unfiltered EscrowStatus view — plus two
  attempts that failed simulation: a second Mandate create operation for
  farmers, and initialising `disbursed_minor`/`releasable_pct` with
  set-clauses after the create in PayIntoEscrow.
  Check: 0 errors, 6 warnings. Simulate: **135/141, 6 failures**
  (2× GrantFarmerMandate duplicate `mandate_ref` from shared synthetic
  values, exactly the §13 guard-interaction warning; 4× "no EscrowHold
  record to set disbursed_minor" — a set clause cannot target the record
  created in the same operation).
- **Round 4 — reverted both failed attempts;** mandate creation became a
  single operator-recorded `RecordMandate` (grantor named on the record,
  consent evidenced) so a farmer's refund mandate is never created by the
  buyer, and buyer/farmer each keep their own revoke operation.
  Check: 0 errors, 6 warnings. Simulate: **134/134 passed**.
- **Round 5 — `fmt --write`, final verification** (numbers below).

## Final numbers (verbatim)

- `python3 -m whole check …` → exit 0, stderr: `0 error(s), 6 warning(s)`.
  Warnings: 5× W007 open unknowns (deliberate, listed above) + 1× W011
  `product FarmEscrow targets ['android'] but no budget node exists`
  (deliberate: no figure was briefed, PerformanceBudget unknown declares
  the question instead of inventing one, per §19/§21).
- `python3 -m whole simulate …` → exit 0. **134 scenarios, 134 passed,
  0 failed.** Of those, 38 are money-rule scenarios, 38 passed, including
  **29 attack scenarios refused** (off-by-one payment, missing stored
  terms, absent/over-limit/wrong-actor/wrong-scope/expired mandates on
  pay, release and refund, assignment with no/insufficient/one-minor-unit
  -short escrow deposit, early release, release above and cumulatively
  above the delivered proportion, split rounding theft, split percentages
  summing to 99.99 and 100.01, early refund, unbalanced ledger entry).
- `python3 -m whole build … --out /tmp/farm-escrow-build` → exit 0:
  `Built /tmp/farm-escrow-build/ (index.html, app.css, app.js,
  manifests.json, graph.json, asset-manifest.json) from 65 graph nodes;
  216365 bytes (40397 gzip), mode=external.` Output deleted afterwards;
  no `dist/` or `__pycache__` left behind.

## Enforced vs prose (money)

Enforced by declared constructs (9 `money:` rules, all attack-tested in
simulate):

- Payment = stored order total to the minor unit: `equals` on
  PayIntoEscrow against `Order.total_minor`.
- Transporter only after escrow funded: `deposit` on AssignTransporter,
  required amount read from stored `Order.total_minor`, accepted deposit
  is an EscrowHold in `held` referencing the order.
- Release only from delivered/partially-delivered/arbitrated-release
  states, positive, ≤ held − already disbursed: `escrow` on ReleaseEscrow.
- Partial release capped cumulatively by the delivered proportion stored
  on the hold: `proportion_field=releasable_pct` + `released_field`.
- Per-order split percentages stored on the Order, must sum to exactly
  100 at release, largest-remainder allocation exact to the minor unit,
  parts injected into the created Settlement: `split` with
  `Order.farmer_pct` etc.
- Refund only after an arbitrator refund decision and only from funds
  still held (≤ held − disbursed): `escrow release_from=[arbitrated_refund]`
  on RefundEscrow. Release and refund paths are mutually exclusive by
  lifecycle state, so the arbitrator's decision is enforced, not prose.
- Mandate gating on pay/release/refund: `mandate` rules checking active
  state, grantor, operation scope, per-transaction limit and expiry
  against a declared `today`. Plus W046 consent-node coverage for every
  declared money movement.
- Balanced ledger: `ledger` rule (separate debit/credit inputs, accounts
  must differ, debit = credit > 0).
- Composite bound `disbursed_minor <= amount_minor` on EscrowHold;
  lifecycle forward-only transitions (a settled hold cannot be disputed,
  a decided dispute cannot be re-decided).

Prose only (honest list):

- Order total derivation (lot price × quantity snapshot) is a `logic`
  node; nothing computes it, so a wrong stored total is only caught by
  the buyer refusing to pay it.
- `disbursed_minor` and `releasable_pct` are caller inputs at funding
  (no field defaults; set-after-create cannot target the new record).
  A nonzero initial `disbursed_minor` can strand funds; initial
  `releasable_pct` is harmless only because release states gate it and
  delivery confirmation overwrites it.
- The delivered proportion itself is buyer-declared at confirmation;
  the farmer's protection is the dispute path, not measurement.
- Split percentages summing to 100 is enforced at release, not at order
  placement (CorrectOrderSplit is the repair path; its "only before
  release" lock is prose).
- SettleEscrow's "fully disbursed" precondition and CancelOrder's "only
  before funding" restriction are failure-branch prose; I did not use
  `guard:` because the guide does not show what record context a guard
  expression can read, and an unevaluable guard skips.
- Mandate cumulative/total limits (guide: not yet enforced); mandate
  recording trusts the operator to have evidenced grantor consent.
- Settlement recipient identity (`farmer_ref`) is free text, not bound to
  `Order.farmer`; earnings view groups by that text.
- Ledger posting is a separate operation sequenced by workflow, not
  atomic with release; privacy/owner-scoping text is prose (runtime
  identity mode aside); offline queueing semantics are declared, not
  simulated.

## Struggles with the guide

- Consent coverage is stated in §11/§20 but easy to miss on first pass
  because §2's table and §13's field reference present consent as scope
  declaration; the W046 repair text fixed it in one round, which is the
  system working.
- One-create-operation-per-entity vs two grantor roles: there is no
  guide pattern for "buyer grants own mandate, farmer grants own
  mandate" without tripping shared synthetic values in simulate.
- No field defaults + set-after-create not targeting the new record
  leaves counter initialisation as a caller input — the guide's §19
  advice (explicit create input) is exactly the hole for money counters.
- `guard:` expression context (can it read the target record's fields?)
  is not shown, so state preconditions beyond lifecycle/money rules
  stayed prose rather than guessed syntax.
- View filter grammar beyond `status = x` is not documented; 
  `status in [assigned, picked_up, in_transit]` and a filterless view
  were guesses the checker accepted.
- Workflow compensation semantics: naming PostLedgerEntry as compensation
  (a reversing entry) is a stretch the checker accepts without asking
  whether it undoes the right thing.
- Operation-name money inference (W009/W046) forces euphemisms like
  DecideDisputeReturn for decisions that move no money themselves.

## Self-score: 82/100

Full brief coverage with every money rule the guide offers actually
declared and attack-tested (9 rules, 29 refused attacks, 134/134
simulate, clean build, unknowns instead of invented figures). Docked for
the funding-time counter-input hole, operator-recorded mandates,
prose-only state preconditions (settle/cancel/split-lock), non-atomic
ledger sequencing, free-text settlement recipient, and basic views.
Nothing was weakened to make simulate pass; the two hardening attempts
that failed were reverted and are reported above.
