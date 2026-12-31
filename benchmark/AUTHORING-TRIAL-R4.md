# Agent authoring trial, round 4 (rc6)

Three fresh blind agents, same harder briefs as rounds 2–3 (savings
circle, clinic referral, farm escrow; briefs reconstructed from the
round-2/3 coverage record), brief + `AGENTS.md` only — now including
the rc6 money-depth constructs (§20: record-lookup deposit, per-order
split percentages, `equals` W044, escrow proportion caps, `mandate`
W045) and consent completeness (W046). Same-model evidence, **not**
small-vs-frontier; self-scores are the agents' own, coordinator
verified check/simulate numbers.

| Brief | Lines | Nodes | Check | Simulate | Repair rounds | Self-score | Round 3 |
|---|---|---|---|---|---|---|---|
| savings-circle | 582 | 77 | 0 errors, 11 warnings | 184/184 | 0 checker (+1 self-audit) | 82 | 82 |
| clinic-referral | 451 | 68 | 0 errors, 7 warnings | 95/95 | 1 | 84 | 78 |
| farm-escrow | 438 | 65 | 0 errors, 6 warnings | 134/134 | 4 | 82 | 82 |

Mean self-score **82.7**, up from round 3's **80.7** (+2.0) and round
2's 76.7 on the same brief difficulty. All three simulate perfectly
(round 3 savings kept one guard-composition failure; round 4 has
none). Money attacks refused across all three: deposit
missing/insufficient/one-minor-unit-under stored terms, `equals`
off-by-one, split sums 99.99/100.01 and rounding theft, release above
and cumulatively above delivered proportion, mandate
absent/expired/over-limit/wrong-actor/wrong-scope, early
release/refund, unbalanced ledger, out-of-turn/repeat rotation.

What changed: the round-3 prose list is now mostly constructs —
amount equality against stored terms, per-order split percentages,
partial-release proportion caps and mandate-record gating are all
declared and attack-tested by blind authors from the guide alone.
Clinic gained most (+6): its deposit gate no longer trusts dispatcher
urgency/amount.

Still prose (honest, convergent across agents): pooled-sum equality
(payout = sum of contributions), cumulative mandate `total_limit`,
state preconditions beyond forward-only lifecycle, actor-identity
binding (counterpart personally consents), guard evaluation declared
but not attack-proven in simulation, field defaults / set-after-create
targeting (initialisation hole), emergency⇒deposit-0 link, split-sum
enforced at release not placement. Warnings are deliberate open
unknowns plus qualitative-budget W011 — no figures invented.

Verdict: enforcement depth moved the score again and simulate is now
clean across the board; the remaining gaps are named precisely.
Headline small-vs-frontier claim remains unproven until real model
runs under the pre-registration (re-issued v5 for the rc6 guide).
