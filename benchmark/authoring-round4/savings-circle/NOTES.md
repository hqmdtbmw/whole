# Savings circle (ajo/esusu) — blind authoring trial round 4, agent A

Authored from `AGENTS.md` only. No examples, docs, source, tests, other
benchmark rounds, or README were read. Only `check|simulate|build|fmt`
were run on this product (plus a guard-syntax probe on a `/tmp` copy,
deleted after). Build output went to `/tmp` and was deleted; no
`dist/` or `__pycache__` left behind.

## What was authored

`product.whole` — 582 lines, 77 graph nodes: 1 product
(targets `[web, android, agent_mcp]`), 3 actors (`Member`,
`Treasurer extends Member`, `FieldAgent`), 10 entities, 31 operations,
6 journeys, 3 surfaces, 1 design, 3 policies, 1 consent, 1 workflow,
2 logic, 4 views, 1 budget, 10 unknowns.

Brief coverage:

- **Circle terms**: `Circle` carries `contribution_minor`,
  `cycle_length_days`, `late_penalty_minor`, `current_rotation_round`;
  composite bounded invariant (contribution > 0, cycle > 0, penalty
  >= 0, round >= 1). Lifecycle draft → open → active → closed.
- **Membership/rotation**: `Membership` with `payout_position`;
  composite distinct `[circle, payout_position]` and `[circle, member]`
  among active memberships, position >= 1. Balance is a computed field
  (`balance_minor = contributed_minor - received_minor`) plus the
  matching balance invariant; counters start via an explicit
  `InitialiseMembershipBalance` set-to-0 operation (guide §19: no
  field defaults).
- **Expected contributions**: treasurer opens one per member per
  rotation round (composite distinct `[circle, member, rotation_round]`),
  amount bound to circle terms and round bound to the circle's stored
  current round, both via `equals` money rules.
- **Offline cash collection**: `CollectCashContribution` (FieldAgent)
  creates a `CashReceipt` in `issued_offline` with a `unique`
  receipt code, amount `equals` the circle contribution; then
  `SyncCashReceipt`; credit happens only in treasurer
  `ConfirmReceipt`, which moves receipt + expected contribution to
  confirmed and increments `contributed_minor`. Rejection carries a
  written reason. Offline behaviour is declared per operation and in
  the field-agent journey/policy (no credit before confirmation,
  idempotent sync by receipt code).
- **Late/missed + one penalty**: `MarkLateContribution`,
  `MarkMissedContribution` (expected → late → missed → confirmed, so a
  late payer can still be confirmed; a confirmed contribution cannot
  move backwards to late/missed). `AssessLatePenalty` amount `equals`
  the circle's declared `late_penalty_minor`, composite distinct
  `[expected_contribution]` so only one penalty per expected
  contribution; `SettlePenalty`/`CancelPenalty` complete the lifecycle.
- **Payout**: `ReleasePayout` creates `Payout` (unique reference) and
  increments `received_minor`, guarded by rotation + ledger + mandate
  + round-equals rules (below). `DeclarePayoutDelay` is a separate
  entity with a required written `reason` and expected date, so a
  delay does not consume a rotation turn (guide §21);
  `ResolvePayoutDelay` closes it. A `PayoutWorkflow` declares
  retry/failure/compensation = declare-delay, never pay out of turn.
- **Position swap**: request → counterpart consent or decline →
  treasurer applies (two `set Membership.payout_position` clauses in
  one atomic effect). Guards declare consent-state and position-match
  preconditions (see honesty note on guards).
- **Disputes**: raise → treasurer resolves or rejects, both requiring
  a `resolution` input written onto the dispute by a set clause.
- **Views**: `MemberBalance`, `ContributionHistory` (confirmed
  receipts), `NextPayoutQueue` (active memberships in position order),
  `PayoutHistory`.
- **Consent mandates**: `ConsentMandate` entity (grantor, authorised
  actor, operation scope, circle scope, per-transaction and total
  limits, expiry, active → expired → revoked) with grant/revoke/
  mark-expired operations, plus a `MemberMoneyConsent` consent node
  covering all six money-rule operations. No cap figure was invented:
  limits are per-mandate inputs and the cap/grantor decision is an
  unknown.
- **Audit**: relied on the automatic runtime audit (guide §13); no
  hand-modelled AuditEntry entity. `policy Money` states NGN exact
  minor units (kobo), idempotent receipt codes/payout references, no
  credit before treasurer confirmation, no out-of-turn payout,
  mandate-gated movement.
- **Unknowns (10, all with short safe_defaults)**: payout pool
  formula, mandate grantor/caps, penalty destination, cycle anchor,
  swap cutoff, member exit/default, contribution channels, dispute
  appeal/conflict, offline receipt trust, budget figures. No figures
  invented anywhere; the budget limit is qualitative on purpose
  (guide §21), which leaves the one non-unknown warning.

## Repair rounds (counts)

- **Round 0 (first draft)**: `check` → **0 errors, 11 warnings**
  (10× W007 open unknowns, 1× W011 qualitative budget). No checker
  repairs were needed. `simulate` → **185/185 passed, 0 failed**
  (54/54 money-rule scenarios).
- **Round 1 (self-audit hardening, not diagnostic-driven)**: probed
  `guard:` on a `/tmp` copy — a deliberately invalid guard produced
  W031 with a repair naming the grammar (comparisons, and/or/not,
  arithmetic, field/input references, literals), confirming the
  syntax; then added 29 guards (state preconditions such as
  apply-swap only from `consented`, confirm only a `synced` receipt,
  cross-record matching receipt↔expected↔membership↔circle,
  `round_increment = 1`), trimmed unreachable `cancelled` states from
  Payout/PayoutDelay/PositionSwapRequest lifecycles, and put
  `InitialiseMembershipBalance` into the join journey.
  `check` → **0 errors, 11 warnings**; `simulate` → **184/184
  passed, 0 failed**.
- **Round 2**: `fmt --write` then `fmt --check` → both exit 0.
  Final `check`/`simulate`/`build` below; build output deleted.

## Final numbers (verbatim)

```text
check:    0 error(s), 11 warning(s)   [10x W007 open unknowns, 1x W011 qualitative budget]
simulate: 184/184 passed, 0 failed
          money rule scenarios: 54/54 passed
          (equals 27, mandate 18, ledger 6, rotation 3; 38 attack scenarios refused)
build:    Built /tmp/whole-build-savings/ (index.html, app.css, app.js, manifests.json, graph.json, asset-manifest.json) from 77 graph nodes; 273479 bytes (45815 gzip), mode=external.
fmt:      --write exit 0, --check exit 0
```

No remaining simulate failures. The 11 warnings are all deliberate:
10 declared unknowns the brief does not decide, and the qualitative
budget limit (inventing a latency figure would be worse, per §21).

## Money rules: enforced vs prose

Enforced by construct (16 `money:` declarations; simulator attack
scenarios refused: off-by-one equality, missing terms record,
unbalanced ledger, out-of-turn/repeat rotation, absent/over-limit/
wrong-actor/wrong-operation/expired mandate):

- **Contribution amount bound to circle terms** — `equals` on
  OpenExpectedContribution, CollectCashContribution, and
  ConfirmReceipt (both debit-side `amount_minor` and credit-side
  `credit_minor` bound, so the ledger cannot balance at a different
  figure). Penalty amount `equals` the declared `late_penalty_minor`;
  settlement amount `equals` the assessed charge.
- **Rotation order, no repeats within a round** — `rotation` rule on
  ReleasePayout (membership records sorted by `payout_position`,
  scoped by circle, cycle = rotation round), plus `equals` binding
  the payout/expected round to the circle's stored
  `current_rotation_round`, so a caller cannot invent a fresh cycle
  value on the payout operation itself.
- **Balanced ledger** — `ledger` rule on ConfirmReceipt,
  SettlePenalty, ReleasePayout with separate debit/credit inputs
  (guide §21: never the same input both sides).
- **Mandate gating** — `mandate` rule on ConfirmReceipt,
  SettlePenalty, ReleasePayout: active state, authorised actor,
  operation scope, circle scope, per-transaction limit, expiry judged
  against a declared `today` input. Consent node covers all six
  money-rule operations (W046 clean, no exemption claimed).
- **Uniqueness/composite guards** — receipt code and payout reference
  `unique`; one active membership per position and per member per
  circle; one expected contribution per member per round; one penalty
  per expected contribution; bounded terms/positions/limits.
- **Balance identity** — computed field + balance invariant;
  counters move only in ConfirmReceipt (contributed) and
  ReleasePayout (received). Penalty settlement deliberately does not
  touch the balance until the penalty-destination unknown is answered.
- **Lifecycle legality** — confirmed contributions/receipts cannot
  move backwards to late/missed/rejected-from-confirmed paths the
  ordering forbids; delays are a separate entity and never consume a
  rotation turn.

Prose only / not proven (honest list):

- **Payout pool amount** — no pooled-sum construct exists (guide §21
  says so); the pool formula is a `logic` node + unknown with
  safe_default "confirmed contributions only". The payout amount is
  ledger-balanced and mandate-capped, but nothing proves it equals
  the confirmed pool.
- **Mandate cumulative total limit** — stored and bounded
  (>= per-transaction limit) but cumulative usage is not enforced
  (guide §20 says so).
- **Guards** — 29 `guard:` expressions declare state preconditions
  and cross-record matching, and an invalid guard is a W031 error,
  but simulate produced no guard attack scenarios and its count did
  not change when guards were added. Per guide §19 (unevaluable
  guards skip), I cannot prove from the tools allowed here that
  record-field guards evaluate at runtime; treat them as
  declared-not-proven, i.e. prose-plus. Without them, e.g.
  requested → applied swap is a legal forward lifecycle move.
- **Actor-identity binding** — roles are enforced, but "the
  counterpart personally consents", "grantor revokes only their own
  mandate", "treasurer does not confirm their own receipt", and
  "member joins as themselves" are privacy/policy prose (identity
  mode territory), not constructs I could declare.
- **Advancing the rotation round** — increment-by-1 is guarded and
  the round is bound into expected/payout operations, but "only
  after everyone has received" is failure-text prose; a treasurer
  could advance early (audited, but not refused by a construct).
- **NextPayoutQueue view** — shows active members in position order;
  the view filter cannot exclude members already paid this round, so
  it is the queue order, not a computed "next". The rotation rule
  enforces the true next recipient at payout time.
- **View/privacy scoping** — balance/history views filter by status
  only; per-member scoping is privacy prose.
- **Dates** — due dates are treasurer-supplied; nothing derives them
  from `cycle_length_days`, and late marking is a treasurer action,
  not a clock. Cycle semantics are an unknown.
- **Offline trust** — unique codes + treasurer confirmation are
  structural; forged codes, lost devices, sync conflicts, and
  unsynced-age limits are policy prose + unknown.
- Swap cutoff, member exit/default (especially after an early
  payout), penalty destination, non-cash channels, dispute appeal
  when the treasurer is the subject, and budget figures are unknowns
  with safe defaults, not rules.

## Struggles with the guide

- §1's kind list omits `view` (found in §14/§19); `guard:` has no
  worked example anywhere — I had to probe W031 with a deliberately
  invalid guard to learn the grammar, and still cannot tell whether
  record-field guards evaluate or skip.
- No documented state-precondition construct: lifecycle is
  forward-only, so branch states (declined/rejected) can never all be
  terminal in one ordering. I ordered states by legal operation paths
  and trimmed unreachable `cancelled` states, but the graph alone
  does not refuse requested → applied.
- Mandate semantics are ambiguous in the §20 example
  (`actor=grantor_ref actor_field=grantor_ref`): who grants vs who is
  authorised had to be modelled by guesswork (grantor + authorised
  actor fields) and pushed into an unknown.
- Minor-unit fields: the guide's money examples use `*_minor` inputs
  without stating the type; I chose `Integer` over `Money` for exact
  minor units and got no diagnostic either way, so I cannot tell if
  that choice is the intended one.
- Balance counters need a dedicated initialise operation (§19),
  which reads awkwardly as a treasurer step in the join journey;
  the computed-field syntax, by contrast, worked first try.
- Native target demands a budget node, but the brief gives no
  figures; §21's qualitative-budget advice was the only honest route
  and leaves a permanent W011.
- Whether `equals`-only operations (open expected, collect, assess)
  need consent coverage was unclear; I covered all six money-rule
  operations in the consent node to be safe (no W046 either way was
  tested).

## Self-score: 82/100

Every brief item is present and the core money rules (amount bound
to terms, rotation order, balanced ledger, mandate gating) are
enforced constructs with 38 simulator attack scenarios refused,
check/simulate/build/fmt all clean, and no figures invented.
Deductions: the payout pool total and cumulative mandate limit are
prose (partly the language's stated limits, partly mine to flag),
guard enforcement is unproven from the allowed tools, actor-identity
binding and view scoping are prose, the queue view is order-not-next,
and ten real cooperative decisions remain open unknowns — correctly
declared, but the product cannot truly run a circle until the pool
formula, mandate grantor, and exit/default questions are answered.
