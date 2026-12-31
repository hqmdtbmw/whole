# Savings circle (ajo/esusu) — blind authoring round 3, agent A

Authored from `AGENTS.md` only; no examples, docs, source, tests or other
benchmark files were read. Iterated with `python3 -m whole check|simulate|build`.

## What was authored

- `product.whole`: **528 lines, 72 nodes** — 1 product, 3 actors
  (Member; FieldAgent extends Member; Treasurer extends FieldAgent, so the
  treasurer inherits collection and member operations), 10 entities
  (Circle, Membership, Contribution, CashReceipt, Penalty, Payout,
  PayoutDelay, SwapRequest, Dispute, ConsentMandate), 31 operations,
  6 journeys, 4 views (MemberBalances, NextPayoutQueue, ContributionHistory,
  PayoutHistory), 1 design (warm skin, native_override, hex tokens),
  3 surfaces, 4 policies (Money, Access, Offline, Audit), 1 consent node,
  2 workflows, 2 logic nodes, 1 budget, 3 unknowns.
- Targets `[web, android, agent_mcp]` (offline-first field agent app).
- Brief coverage: fixed `contribution_amount` + `cycle_length_days` +
  declared `penalty_amount` per Circle; members join with a
  `payout_position`; rotation payout in position order; treasurer opens
  expected contributions and confirms receipts before any credit; field
  agent collects cash offline issuing a unique receipt code, syncs later;
  late/missed marking, one declared penalty, declared payout delay;
  swap = request + counterpart consent/decline + treasurer application
  (set-clauses exchange both positions); disputes raised by members,
  treasurer resolves/rejects with a written resolution set on the record;
  balance (computed `total_contributed - total_received`), history and
  next-payout views; consent mandate entity (limits, expiry, revoke,
  expire) plus a consent node; audit via policy + automatic audit log
  (no hand-modelled AuditEntry, per guide §13).

## Repair rounds and final numbers

- **Initial check:** 6 errors, 7 warnings. Errors: views used as PascalCase
  journey steps (W012 ×6). Warnings: surface actor-coverage gaps ×2,
  W030 component budget (36,327 > 32,768 bytes; timepicker from a
  `DateTime` field), W011 qualitative budget limit, 3 open unknowns.
- **Repair round 1:** view steps became lowercase UI steps
  (`balance_view`, `next_payout_view`, …); Treasurer added to MemberApp /
  FieldAgentApp actor lists (multi-actor journeys); `collected_at: DateTime`
  became `collected_on: Date`, dropping the timepicker and the W030 warning.
  Result: **0 errors, 4 warnings**.
- **First simulate:** 138/141 passed. Failures: both ledger attack scenarios
  "attack was NOT refused" because `debit_amount` and `credit_amount` pointed
  at the same input (`amount` / `amount_minor`), so the attack could not
  unbalance them; plus the rotation guard-interaction failure below.
- **Repair round 2:** ledger rules now use the guide's canonical separate
  `debit_minor` / `credit_minor` inputs on ConfirmReceipt and ReleasePayout;
  policy Money states they must each equal the amount being recorded.
- **Final check:** `0 error(s), 4 warning(s)`, exit 0. Warnings are the
  3 open unknowns (PaymentRail, MandateCapFigure, PerformanceBudget — all
  with short safe_defaults) and the qualitative budget limit (W011), kept
  deliberately rather than inventing a latency figure (guide §19).
- **Final simulate:** **140/141 scenarios passed**, exit 1 on the one
  failure: "ReleasePayout different circle allowed — rotation has fewer
  than two members in order; payout refused until the roster is declared."
  This is the guide §13 guard-composition case: the composite distinct
  invariant on Payout generates a vary-the-circle scenario, and the scoped
  rotation rule correctly refuses a payout in a circle with no roster.
  I kept both enforcements and report the failure rather than dropping the
  one-payout-per-cycle / no-repeat composite or un-scoping the rotation to
  make the simulator green. All money-rule attack scenarios pass:
  unbalanced ledger refused (×2), out-of-turn rotation refused naming the
  expected recipient, repeat rotation payout refused.
- **Build:** succeeds, 72 graph nodes, `index.html, app.css, app.js,
  manifests.json, graph.json, asset-manifest.json`, 246,663 bytes
  (42,074 gzip), mode=external. (Built to /tmp only, as proof.)

## Enforced vs prose money rules

Enforced (checker/simulator/runtime, per guide §13/§20):

- **Rotation order, no repeats:** `money: rotation recipient=member
  cycle=rotation_round paid_entity=Payout members_entity=Membership
  member_field=member position_field=payout_position scope=circle` on
  ReleasePayout. Out-of-turn and repeat payouts refused; attack scenarios pass.
- **Balanced ledger:** `money: ledger …` on ConfirmReceipt and
  ReleasePayout — debit/credit accounts differ, amounts equal and > 0,
  exact minor units.
- **One payout per cycle, no repeat per rotation:** composite distinct
  `[circle, cycle]` and `[circle, member, rotation_round]` on Payout
  (this is what interacts with the simulator scenario above).
- **Unique receipt codes:** `receipt_code: Text unique` on CashReceipt;
  duplicate collection refused in simulation.
- **Credit only after treasurer confirmation:** structural — CollectCash
  creates only a CashReceipt (`issued_offline` → `synced`); the
  Contribution move to `confirmed` and the `total_contributed` increment
  exist only in treasurer-actor ConfirmReceipt. Lifecycle legality stops
  backwards moves (e.g. confirmed → late).
- **Penalty once:** composite distinct `[circle, member, cycle]` on
  Penalty across assessed/disputed/paid/waived; duplicate assessment
  refused in simulation. Bounded `penalties_paid <= penalties_assessed`.
- **One contribution per member per cycle:** composite distinct on
  Contribution. **One member / one position per circle:** composite
  distinct `[circle, member]` and `[circle, payout_position]` on Membership.
- **Never-negative money fields** on Circle, Membership, Contribution,
  CashReceipt, Penalty, Payout, ConsentMandate; typed Money/Integer/Date
  fields; computed balance; actor permissions (only Treasurer confirms,
  pays out, applies swaps, resolves disputes; only Member grants/revokes
  mandates and raises disputes); consent node covering the money
  operations with limits/expiry/revocation stated as a rule (no invented
  figure, per guide §13).

Prose only (stated in invariants/policies/logic, not verified):

- Contribution amount equals the circle's fixed `contribution_amount`,
  penalty amount equals declared `penalty_amount`, payout amount equals
  the pooled contributions — no cross-entity arithmetic or effect
  arithmetic exists to enforce these; ledger `debit_minor/credit_minor`
  equalling the recorded amount is likewise policy prose.
- Mandate limits/expiry actually gating a specific payout: the mandate
  entity + consent node declare scope/limits/expiry/revocation, but no
  construct binds ReleasePayout to a live ConsentMandate record.
- Swap eligibility (both unpaid this rotation), counterpart identity on
  ConsentSwap (any Member actor can run it; identity-mode owner-scoping
  is the runtime answer, prose here), and separation of duties
  (treasurer confirming a receipt they collected themselves).
- A declared PayoutDelay actually blocking ReleasePayout; dispute
  resolution being non-empty (the set-clause records it, emptiness is
  not checked); receipt amount matching the expected contribution;
  fixed terms not changing after activation (no edit operation exists,
  which helps); `current_cycle` advancement and membership
  completion/suspension have no operations — lifecycle states
  `completed/suspended/exited` on Membership and `disputed` on Penalty
  are declared but unreachable by an operation.

## Where I struggled / guide unclear

- **Rotation `cycle` semantics:** the guide's `cycle=cycle` reads like the
  per-payout cycle, but the semantics (completed cycle refuses until a new
  cycle value) mean it is the rotation round. I named the input/field
  `rotation_round` and kept a separate per-payout `cycle`. One sentence in
  §20 saying "cycle here is the rotation round, constant across positions"
  would remove the guess.
- **Scheduled/delayed payout vs paid history:** unclear whether a
  non-void, non-paid Payout record consumes a rotation turn, so I avoided
  a scheduled Payout state entirely (Payout is created `paid`; delay is a
  separate PayoutDelay entity). The guide could state which statuses count.
- **Views in journeys:** §14 introduces views but nothing says a view name
  is not a valid journey step; learned from W012. Lowercase UI steps lose
  the link to the declared view.
- **Multi-actor journeys vs surface coverage:** a journey spanning member
  request → treasurer application warns on any single-actor surface;
  adding Treasurer to MemberApp actors is a workaround, not a model of
  "member sees status, treasurer acts".
- **Ledger same-input trap:** pointing debit and credit at one amount is
  structurally balanced yet fails the attack scenario; the canonical
  separate-inputs form passes but unties the ledger from the recorded
  amount. Guide could note this trade-off.
- **Consent node vs mandate entity:** brief demanded mandate
  limits/expiry/revocation as product behaviour; guide gives the consent
  node (declaration) and runtime mandates, but no record-level construct,
  so I modelled both and they can drift.
- **`guard:` syntax** is mentioned (W031) with no grammar example, and
  unevaluable guards skip — I avoided guards entirely rather than write
  decoration that looks enforced.
- **Budget vs invented numbers:** android target wants a budget; brief
  gives no figure; qualitative limit + unknown is honest but leaves a
  permanent W011 warning.

## Self-score: 82/100

Completeness against the brief is high (every named flow has operations,
journeys, views, offline behaviour and failure branches; check 0 errors;
build succeeds) and the core money rules — rotation, ledger, receipt
uniqueness, confirm-before-credit, penalty-once — are enforced constructs
with passing attack scenarios, not prose. Deductions: simulate is 140/141
not fully green (guard interaction kept deliberately); amount-equality
rules (fixed contribution, pooled payout, penalty figure) and mandate
gating are prose; counterpart identity, delay-blocking and separation of
duties are prose; a few declared lifecycle states have no operation;
collection time-of-day was sacrificed to the component budget.
