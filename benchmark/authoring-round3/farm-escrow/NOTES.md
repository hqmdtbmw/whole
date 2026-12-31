# Blind authoring trial round 3, agent C — farm escrow

Read only `~/workspace/whole-lang/AGENTS.md`; used only CLI diagnostic output.
No examples, docs, source, tests or benchmark files were read.

## What was authored

`product.whole`: 548 lines, 78 nodes — 1 product, 5 actors (Farmer,
Aggregator, Transporter, Arbitrator, Buyer), 11 entities (ProduceLot, Order,
EscrowHold, Shipment, Dispute, ArbitrationDecision, EscrowRelease,
PartialRelease, Refund, LedgerEntry, Mandate), 21 operations, 8 journeys,
1 design (warm skin, native_override), 5 surfaces (one per role), 6 policies
(Money, Access, Audit, OfflineSync, QualityDispute, PartialDelivery),
4 consent nodes, 4 workflows, 2 logic nodes, 1 integration, 2 notifications,
3 views (EscrowStatus, FarmerEarningsView, PendingDeliveries), 4 unknowns.
Targets web, android, server, agent_mcp.

## Repair rounds

1. First draft check: **0 errors, 11 warnings** (6× W012 surface
   actor-coverage, W011 no budget for android, 4× W007 open unknowns).
2. Split the shared DisputeAndArbitration journey into per-role journeys
   (BuyerRaisesDispute, ArbitratorDecides, AggregatorSettlesDispute) and
   removed PlaceOrder from the buyer journey: **0 errors, 5 warnings**.
   Simulate: **130/131** — one failure, `MarkPartialDelivery sets
   Order.delivered_quantity_kg` collided with Order's unique order_ref guard
   in the simulator.
3. Removed that set-clause (delivered quantity is recorded on PartialRelease
   instead) and tried `sum amount_minor as held_minor` view aggregates:
   **2 errors** (W026 aggregate does not parse).
4. `sum(amount_minor) as held_minor` form: **0 errors, 5 warnings**;
   simulate **131/131 passed, 0 failed**; build to a temp dir succeeded
   (index.html, app.css, app.js, manifests.json, graph.json,
   asset-manifest.json).

Final warnings, classified: 4 open unknowns (payment provider/currency,
split percentages, consent limit figures, performance budget — all with
safe_defaults, questions for the human) and W011 (android target, no budget
node; deliberately not inventing a figure, covered by the PerformanceBudget
unknown).

## Money rules: enforced vs prose

Enforced via `money:` fields (simulator attack scenarios all refused):

- **Escrow gating**: ReleaseEscrow only from Order states
  `[delivered, arbitrated]`; ReleasePartialEscrow only from
  `[partially_delivered, arbitrated]`; RefundEscrow only from
  `[arbitrated, cancelled]`. A dispute moves Order to `disputed`, which is
  in no release_from list, so quality disputes hold release until
  DecideArbitration moves it to `arbitrated`. Release amount positive and
  ≤ total_minor − released_minor, exact minor units.
- **Split**: `split total=release_minor parts=[farmer_minor:70,
  aggregator_minor:20, transporter_minor:10]` on both release operations;
  parts are fields of the created record, computed by largest remainder, so
  they sum to the total exactly (rounding-theft attack refused in simulate).
- **Deposit before dispatch**: AssignTransporter requires accepted EscrowHold
  deposits for the order summing to at least the order total
  (`accepted=[held]`); missing/insufficient deposit attacks refused. This is
  what makes "buyer pays into escrow, held, not released to farmer" bite
  before a transporter moves.
- **Ledger**: balanced debit=credit>0 on different accounts enforced on
  PayIntoEscrow, both releases, RefundEscrow and PostLedgerEntry
  (unbalanced-entry attacks refused).
- Also enforced: typed Money/Quantity/Enum fields, unique refs, composite
  distinct (one active escrow/dispute/shipment/mandate per order/scope),
  never-negative invariants, forward-only lifecycle, actor permissions,
  consent nodes covering every money operation (no W009 warning).

Prose only, and why:

- **Partial-release proportion**: release_minor = floor(total × delivered ÷
  ordered) is a `logic` node + `requires:` text. No effect arithmetic exists
  to compute or check it; the escrow rule only caps it at the unreleased
  remainder. A wrong-but-under-cap partial amount would pass.
- **Order total snapshot** (quantity × lot price) and **pay amount equals
  order total**: `requires:` prose. Underpayment is caught later by the
  deposit rule at assignment; overpayment is not caught anywhere.
- **released_minor bookkeeping**: no effect increments Order/EscrowHold
  released_minor after a release, so the escrow rule's remainder maths reads
  a stale zero. Repeat release is instead gated by the lifecycle move
  (released / partially_released are in no release_from list). Consequence:
  after an arbitrated partial award via ReleaseEscrow the order is
  `released`, and RefundEscrow (from arbitrated/cancelled only) can no
  longer return the remainder — a real hole.
- **Consent limits/expiry/revocation**: consent nodes state limits as rules
  (no figures in the brief, so an unknown carries the question) and a
  Mandate entity models grant/revoke/expiry, but only for the Buyer actor;
  farmer/transporter/aggregator mandates are consent-node prose. Nothing in
  the graph ties a specific mandate's remaining total to a release.
- **Split percentages per order**: the split rule takes literal percentages,
  so "declared percentages" shipped as the 70/20/10 safe_default with an
  unknown asking whether they vary per lot/order. Per-order declaration is
  not expressible in the rule as documented.
- **Offline sync**: queue/sign/idempotency/conflict rules are operation
  `offline:` text, policy and a workflow; no construct enforces signing or
  ordering. Money operations refuse offline rather than queue.
- **Role access beyond actor-per-operation** (own lots/orders only) and
  privacy text are prose; field-level `private` modifiers are used where
  available.
- FarmerEarningsView sums EscrowRelease.farmer_minor only; PartialRelease
  earnings are not in that view (one entity per view).

## Struggles / guide gaps

- View aggregate syntax: guide shows only `count as games`; `sum field as x`
  fails W026, `sum(field) as x` works. One repair round spent guessing.
- A `set` clause combined with move clauses on a unique-guarded entity made
  the simulator fail that operation (unique collision on the target record);
  guide's guard-composition warning is about create operations, not this.
- Which entity the escrow rule should reference (Order vs EscrowHold) is a
  real modelling fork: referencing Order ties release to delivery state
  directly; the guide's example references EscrowHold with delivered/
  arbitrated states, implying the hold mirrors delivery. I chose Order and
  kept EscrowHold for the deposit rule; both readings seem defensible and
  the guide does not say which is canonical.
- No documented way to increment released_minor by the release amount, or to
  express per-order split percentages, or a proportion-of-total release cap.
  These are the three places the brief's money rules outrun the constructs.
- Buyer cannot place an order directly (one actor per operation; aggregator
  places, buyer pays/confirms/disputes). Brief said "aggregator/buyer places
  order"; a second create-Order operation was avoided per the guide's
  guard-interaction lesson.

## Honest self-score: 82/100

Check-clean and simulate-clean with the core escrow/split/deposit/ledger
rules genuinely enforced and attack-tested by the simulator. Docked for the
prose partial-proportion formula, stale released_minor with the
arbitrated-remainder refund hole, fixed rather than per-order split
percentages, buyer-only mandate operations, and earnings view missing
partial releases.
