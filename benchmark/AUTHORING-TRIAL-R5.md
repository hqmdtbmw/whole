# Agent authoring trial, round 5 (rc7)

Three fresh blind agents, same harder briefs as rounds 2–4 (savings
circle, clinic referral, farm escrow), brief + `AGENTS.md` only —
now including the rc7 money constructs (§20: cumulative mandate
`total_limit_field` + usage history, `pool` pooled-sum equality,
escrow delivered-ratio derivation, own-records scoping). Same-model
evidence, **not** small-vs-frontier; self-scores are the agents'
own, coordinator verified check/simulate numbers from the files in
`benchmark/authoring-round5/`.

| Brief | Lines | Nodes | Check | Simulate | Repair rounds | Self-score | Round 4 |
|---|---|---|---|---|---|---|---|
| savings-circle | 764 | 106 | 0 errors, 12 warnings | 196/196 | 0 error (+1 warning fix) | 84 | 82 |
| clinic-referral | 606 | 87 | 0 errors, 11 warnings | 149/149 | 1 simulate fix | 85 | 84 |
| farm-escrow | 480 | 74 | 0 errors, 11 warnings | 131/131 | 0 | 84 | 82 |

Mean self-score **84.3**, up from round 4's **82.7** (+1.6),
round 3's 80.7 and round 2's 76.7 on the same brief difficulty.
All three check with 0 errors on the first check and simulate
perfectly. The rc7 constructs were used from the guide alone:
savings payout is a `pool` equality over treasurer-confirmed
contributions with own-records scoping; mandates in all three
carry cumulative total limits over accepted usage history; farm
partial release derives delivered % from delivered/ordered
quantities and cross-checks the declared percentage.

Honest delta notes: briefs were reconstructed from the round-2/3
coverage record each round, so wording is not byte-identical
across rounds; scores are self-assessed, not blind-judged. The
direction is consistent (enforcement depth moves the score), the
exact delta is indicative, not a controlled measurement.

Still prose (honest, convergent across agents): position-swap
application not mutating membership positions; emergency ⇒
deposit-0 not forced at creation; refund ceiling at the
undelivered proportion; mandate cumulative total per movement
type rather than one combined pot; identity binding of
counterpart consent (own-scoping declared in savings, omitted in
clinic/farm); state preconditions beyond forward-only lifecycle;
split-sum enforced at settlement/release, not creation; ledger
posting atomicity with settlement. Warnings are deliberate open
unknowns plus qualitative-budget W011 — no figures invented.

Verdict: the round-4 prose list (pooled-sum, cumulative total,
ratio, own-scoping) is now constructs used blind from the guide;
the remaining gaps are named precisely. Headline
small-vs-frontier claim remains unproven until real model runs
under the pre-registration (re-issued v6 for the rc7 guide).
