# Agent authoring trial, round 3 (rc5)

Three fresh blind agents, same harder briefs as round 2 (savings
circle, clinic referral, farm escrow; briefs reconstructed from the
round-2 coverage record), brief + `AGENTS.md` only — now including
the rc5 money constructs (§20). Same-model evidence, **not**
small-vs-frontier; self-scores are the agents' own.

| Brief | Lines | Nodes | Check | Simulate | Repair rounds | Self-score | Round 2 |
|---|---|---|---|---|---|---|---|
| savings-circle | 528 | 72 | 0 errors, 4 warnings | 140/141 | 2 | 82 | 78 |
| clinic-referral | 446 | 66 | 0 errors, 3 warnings | 83/83 | 4 | 78 | 76 |
| farm-escrow | 548 | 78 | 0 errors, 5 warnings | 131/131 | 3 | 82 | 76 |

Mean self-score **80.7**, up from round 2's **76.7** (+4.0) on the
same brief difficulty; repair rounds 2–4 vs 2–6. The one simulate
failure (savings-circle) is a guard-composition scenario where
scoped rotation correctly refuses a payout in a roster-less circle;
the agent kept both enforcements rather than weakening either.

What changed: core money rules are now enforced constructs with
passing attack scenarios in all three products — rotation order and
no-repeats, balanced ledger, escrow release only from
delivered/arbitrated states, exact largest-remainder splits,
deposit-before-dispatch/assignment. Round 2's central gap
(prose-only money) is closed for these five rule shapes.

Still prose (honest): amount equality against stored terms/records
(no cross-entity arithmetic or record-lookup deposit form),
per-order split percentages (rule literals only), partial-release
proportion caps, mandate records gating operations, state
preconditions ("only from state X"), own-records scoping. Guide
lessons fed into AGENTS.md §21; pre-registration re-issued for the
changed guide.

Verdict: money enforcement moved the score and, more importantly,
moved the failure mode — what remains unenforced is now named
precisely. Headline small-vs-frontier claim remains unproven until
real model runs under the pre-registration.
