# Farm escrow — round-3 rebuild for rc6 money depth

Copy of `benchmark/authoring-round3/farm-escrow/product.whole`
(original untouched as evidence), upgraded to the rc6 money forms.
Not a blind authoring run: a rebuild proving the round-3 prose gaps
close. Self-score is the rebuilder's own.

## Final exact numbers

- `check`: **0 errors, 4 warnings** (3 open unknowns + W011 android
  budget; the SplitPercentages unknown is gone — per-order
  declaration answers it structurally).
- `simulate`: **166/166 scenarios passed**, including **42/42 money
  attack scenarios refused** (round 3: 131/131, 12 attacks).
- 554 lines, 77 nodes (round 3: 548 lines, 78 nodes).

## Prose gaps closed

- **Per-order split percentages** — Order carries stored
  `farmer_pct`/`aggregator_pct`/`transporter_pct` declared at
  PlaceOrder; both releases split by
  `parts=[farmer_minor:Order.farmer_pct, ...]` with
  `ref=order_ref`. Stored percentages summing to 99.99/100.01 are
  refused; largest-remainder exactness preserved.
- **Partial-release proportion cap** — ReleasePartialEscrow carries
  `proportion=delivered_pct` on its escrow rule: cumulative
  released + this release never exceeds floor(total x delivered%),
  one minor unit above the cap refused, including the cumulative
  second-release attack.
- **Pay amount equals order total** — `equals amount=amount_minor
  entity=Order ref=order_ref field=total_minor` on PayIntoEscrow;
  overpayment is now refused, not just underpayment caught later.
- **Deposit-before-dispatch against stored terms** —
  AssignTransporter drops its caller-declared `total_minor` input;
  the deposit rule reads `required_entity=Order
  required_field=total_minor`.
- **Mandate-record gating** — PayIntoEscrow, ReleaseEscrow,
  ReleasePartialEscrow and RefundEscrow each carry a `mandate`
  rule against the Mandate entity (grantor, operation scope enum,
  per-transaction limit, expiry vs a declared `today`). Absent,
  expired, over-limit, wrong-grantor and wrong-scope mandates are
  refused with nothing written.

## Still prose (honest)

- `delivered_pct` itself is declared from delivered/ordered
  quantities; the ratio is not cross-checked against the quantity
  fields (no arithmetic form), though the cap it sets is enforced
  cumulatively.
- `released_minor` bookkeeping: no effect increments it after a
  release, so repeat release still also relies on lifecycle moves;
  an arbitrated partial award through ReleaseEscrow has no
  proportion cap (the partial operation does).
- Mandate `total_limit` cumulative usage; order total snapshot
  (quantity x lot price); own-records scoping; offline sync
  enforcement.

## Self-score

**90/100** (round 3: 82). All five rc6 money shapes that this brief
needs are enforced constructs with refused attacks; docked for the
declared delivered percentage, released-minor bookkeeping and
cumulative mandate limit.
