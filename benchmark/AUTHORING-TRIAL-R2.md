# Agent authoring trial, round 2 (rc4)

Three fresh blind agents, brief + `AGENTS.md` only (no examples,
docs or source), harder briefs than round 1: multi-actor, money,
offline-first. Same-model evidence — **not** small-vs-frontier
results, and self-scores are the agents' own, coordinator-verified
only for check/simulate numbers.

| Brief | Lines | Nodes | Check | Simulate (as authored) | Simulate (after rc4 fix) | Repair rounds | Self-score |
|---|---|---|---|---|---|---|---|
| savings-circle (ajo/esusu rotation) | 572 | 81 | 0 errors, 6 unknown warnings | 131/131 | 131/131 | 6 | 78 |
| clinic-referral (referral + ambulance) | 546 | 81 | 0 errors, 7 unknown warnings | 97/97 | 97/97 | 2 | 76 |
| farm-escrow (produce escrow) | 494 | 75 | 0 errors, 7 unknown warnings | 81/83 | 84/84 | 3 | 76 |

Mean self-score **76.7**, down from round 1's 94–95 on easier
briefs. That drop is the honest signal: briefs with real money
rules (rotation, escrow splits, deposits) expose prose-only
enforcement a clean check cannot see. Products and full agent
notes: `benchmark/authoring-round2/*/`.

## What the agents struggled with (fed back)

Guide (`AGENTS.md` §19): view/notification/subscription/clock kinds
missing from §1's list; notification has no recipient field; no
field defaults (ledger-init workaround); W030 auto-detected
component costs and the raise-the-cap smell; invented budget
numbers under native-target pressure; `guard:` unevaluable-skip
honesty; forward-only lifecycle vs cycles, unreachable states and
unset fields unflagged; Enum/DateTime valid in fields; unknown
safe_defaults render in UI and are visual-checked.

Simulator (coordinator fix, rc4): composite `distinct` clauses and
`unique` field modifiers are now recognised as duplicate guards
without a prose uniqueness invariant (only when every distinct
field is an operation input); the different-key scenario seeds
move/mutation targets for freshened references; create+decrement
repeats top stock back up so repeat-legitimacy is tested, not
exhaustion. Farm-escrow went 81/83 → 84/84; examples unchanged
(496/496).

Still open (language gaps, not guide gaps): price snapshot /
field-from-related-record assignment, fee-split arithmetic,
partial settlement, on-behalf-of operations, bulk/time operations,
ownership guards, member-scoped views, workflow compensation
inputs, consent-coverage opacity. These are good-first-issue and
RFC material, listed in `.github/GOOD_FIRST_ISSUES.md` where
suitable.

## Verdict

A fresh agent can still author a complete, checking, simulating,
building multi-actor money product from the guide alone in 2–6
repair rounds. It cannot yet make the core money rules enforced
rather than prose. Round 1's 90s were brief difficulty, not proof;
the headline small-vs-frontier claim remains unproven until real
model runs under the pre-registration.
