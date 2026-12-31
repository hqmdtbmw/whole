# Savings circle — round-3 rebuild for rc6 money depth

Copy of `benchmark/authoring-round3/savings-circle/product.whole`
(original untouched as evidence), upgraded to the rc6 money forms.
Not a blind authoring run: a rebuild proving the round-3 prose gaps
close. Self-score is the rebuilder's own.

## Final exact numbers

- `check`: **0 errors, 4 warnings** (3 open unknowns + qualitative
  budget W011, as round 3).
- `simulate`: **164/165 scenarios passed**, including **21/21 money
  attack scenarios refused**. The one failure is the same
  guard-composition scenario round 3 kept deliberately
  (`ReleasePayout different circle allowed`: scoped rotation
  correctly refuses a payout in a roster-less circle).
- 539 lines, 72 nodes (round 3: 528 lines, 72 nodes, 140/141).

## Prose gaps closed

- **Contribution amount equals the circle's fixed amount** —
  `equals amount=amount entity=Circle ref=circle
  field=contribution_amount` on OpenContribution and CollectCash;
  off-by-one minor unit and missing circle record refused.
- **Penalty amount equals the declared penalty** — same `equals`
  form against `Circle.penalty_amount` on AssessPenalty.
- **Ledger tied to the recorded amount** — ConfirmReceipt debit,
  credit and credited amount each `equals` the CashReceipt amount,
  closing the round-3 "separate inputs untie the ledger" hole.
- **Mandate-record gating** — ReleasePayout carries
  `mandate entity=ConsentMandate ref=mandate actor=member
  amount=amount_minor operation=ReleasePayout actor_field=member
  operation_field=scope limit_field=per_transaction_limit
  expires_field=expires_on today=today active=[granted]
  scope=circle scope_field=circle`. Absent, revoked/expired,
  wrong-member, wrong-scope, wrong-circle and over-limit mandates
  are refused before anything is written.

## Still prose (honest)

- Payout amount equals the pooled contributions (a sum over records,
  not one stored field — no aggregate-equality form yet).
- Mandate `total_limit` cumulative usage across payouts (the
  per-transaction limit is enforced; cumulative spend is not).
- PayoutDelay actually blocking ReleasePayout; swap eligibility
  (both unpaid); counterpart identity on ConsentSwap; separation of
  duties (treasurer confirming their own collection); state
  preconditions beyond lifecycle order.

## Self-score

**88/100** (round 3: 82). Every amount the brief fixes is now bound
to stored terms and the payout is mandate-gated, with attack
scenarios proving refusal; docked for the pooled-total and
cumulative-mandate gaps and the kept guard-composition failure.
