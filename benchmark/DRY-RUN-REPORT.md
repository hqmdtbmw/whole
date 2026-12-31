# Whole model benchmark — DRY RUN

> **DRY RUN — NOT MODEL RESULTS.** Existing hand-authored examples (and, where present, their generated output) were scored as stand-in submissions only to prove the harness runs and discriminates. No model was run, no arm was tested, and nothing here supports or refutes the headline claim. See `benchmark/PROTOCOL.md` for the real runs.

Generated: 2026-12-30T22:58:02+00:00 (UTC)

## Rubric (pre-registered, 100 points)

| Dimension | Weight |
|---|---:|
| completeness | 30 |
| defects | 25 |
| branches_failure | 10 |
| money_consent_audit | 10 |
| design_decisions | 10 |
| interventions | 10 |
| authored_economy | 5 |

Completeness (30), defects (25) and interventions (10) outweigh authored lines (5, gated by completeness). Totals are renormalised over scored dimensions; a missing run record leaves interventions unscored and the total provisional, never assumed zero.

## Results

| Submission | Kind | Brief | Arm | Total /100 | Completeness /30 | Defects /25 | Design /10 | Interventions /10 | Authored lines |
|---|---|---|---|---:|---:|---:|---:|---:|---:|
| `examples/barbershop.whole` | whole | 01-booking-deposit | — | 89.2 (provisional) | 28.3 | 22.0 | 9.0 | — | 68 |
| `dist/barbershop` | conventional | 01-booking-deposit | — | 75.3 (provisional) | 28.8 | 8.0 | 10.0 | — | 768 |
| `examples/broken.whole` | whole | 01-booking-deposit | — | 7.3 (provisional) | 4.6 | 0.0 | 0.0 | — | 23 |
| `examples/clinic.whole` | whole | 01-booking-deposit | — | 93.1 (provisional) | 26.6 | 24.2 | 10.0 | — | 94 |
| `dist/clinic` | conventional | 01-booking-deposit | — | 66.3 (provisional) | 24.3 | 8.0 | 10.0 | — | 802 |
| `examples/inventory.whole` | whole | 02-inventory-sales | — | 97.0 (provisional) | 29.8 | 24.2 | 10.0 | — | 99 |
| `dist/inventory` | conventional | 02-inventory-sales | — | 75.3 (provisional) | 28.8 | 8.0 | 10.0 | — | 802 |

## Per-submission detail

### `examples/barbershop.whole` (whole)

- completeness: 28.3/30 (fraction 0.94)
- defects: 22.0/25 (fraction 0.88)
- branches_failure: 10.0/10 (fraction 1.00)
- money_consent_audit: 7.5/10 (fraction 0.75)
- design_decisions: 9.0/10 (fraction 0.90)
- interventions: not scored
- authored_economy: 3.5/5 (fraction 0.69)
- Checker: 0 error(s), 4 warning(s); codes {'W007': 1, 'W009': 1, 'W011': 1, 'W013': 1}
- Structural completeness: 92.9%
- Simulator: 15/15
- Hidden checklist: 21/22 (95%); missed: m_consent_agent
- Run record: no run record supplied

### `dist/barbershop` (conventional)

- completeness: 28.8/30 (fraction 0.96)
- defects: 8.0/25 (fraction 0.32)
- branches_failure: 10.0/10 (fraction 1.00)
- money_consent_audit: 10.0/10 (fraction 1.00)
- design_decisions: 10.0/10 (fraction 1.00)
- interventions: not scored
- authored_economy: 1.0/5 (fraction 0.20)
- Files: 13, code lines 768, test files 0, Python syntax errors 0, placeholder hits 9
- Heuristic presence: auth, validation, error_handling, offline, audit, money_idempotency, consent_privacy, persistence, empty_state, design_tokens, accessibility, responsive, run_instructions
- Heuristic absence: tests
- Defects basis: heuristic proxy; submission not executed.
- Hidden checklist: 22/22 (100%); missed: none
- Run record: no run record supplied

### `examples/broken.whole` (whole)

- completeness: 4.6/30 (fraction 0.15)
- defects: 0.0/25 (fraction 0.00)
- branches_failure: 1.2/10 (fraction 0.12)
- money_consent_audit: 0.0/10 (fraction 0.00)
- design_decisions: 0.0/10 (fraction 0.00)
- interventions: not scored
- authored_economy: 0.7/5 (fraction 0.15)
- Checker: 8 error(s), 1 warning(s); codes {'W001': 1, 'W002': 1, 'W003': 2, 'W004': 1, 'W005': 1, 'W006': 1, 'W008': 1, 'W009': 1}
- Structural completeness: 10.7%
- Simulator: skipped (checker errors)
- Hidden checklist: 4/22 (18%); missed: j_cancel_booking, j_owner_day_view, b_empty_no_times, b_offline_branch, b_never_dead_end, i_no_overlap, i_price_locked, i_booking_lifecycle, i_privacy_scope, m_money_policy, m_idempotent_charge, m_refund_authority, m_consent_agent, d_palette_decision, d_type_voice_motion, d_design_tokens, o_open_unknown, o_agent_interface
- Run record: no run record supplied

### `examples/clinic.whole` (whole)

- completeness: 26.6/30 (fraction 0.89)
- defects: 24.2/25 (fraction 0.97)
- branches_failure: 10.0/10 (fraction 1.00)
- money_consent_audit: 10.0/10 (fraction 1.00)
- design_decisions: 10.0/10 (fraction 1.00)
- interventions: not scored
- authored_economy: 2.9/5 (fraction 0.59)
- Checker: 0 error(s), 1 warning(s); codes {'W007': 1}
- Structural completeness: 98.6%
- Simulator: 22/22
- Hidden checklist: 18/22 (82%); missed: i_price_locked, m_money_policy, m_idempotent_charge, m_refund_authority
- Run record: no run record supplied

### `dist/clinic` (conventional)

- completeness: 24.3/30 (fraction 0.81)
- defects: 8.0/25 (fraction 0.32)
- branches_failure: 10.0/10 (fraction 1.00)
- money_consent_audit: 6.5/10 (fraction 0.65)
- design_decisions: 10.0/10 (fraction 1.00)
- interventions: not scored
- authored_economy: 0.8/5 (fraction 0.16)
- Files: 13, code lines 802, test files 0, Python syntax errors 0, placeholder hits 9
- Heuristic presence: auth, validation, error_handling, offline, audit, consent_privacy, persistence, empty_state, design_tokens, accessibility, responsive, run_instructions
- Heuristic absence: tests, money_idempotency
- Defects basis: heuristic proxy; submission not executed.
- Hidden checklist: 18/22 (82%); missed: i_price_locked, m_money_policy, m_idempotent_charge, m_refund_authority
- Run record: no run record supplied

### `examples/inventory.whole` (whole)

- completeness: 29.8/30 (fraction 0.99)
- defects: 24.2/25 (fraction 0.97)
- branches_failure: 10.0/10 (fraction 1.00)
- money_consent_audit: 10.0/10 (fraction 1.00)
- design_decisions: 10.0/10 (fraction 1.00)
- interventions: not scored
- authored_economy: 3.2/5 (fraction 0.65)
- Checker: 0 error(s), 1 warning(s); codes {'W007': 1}
- Structural completeness: 98.7%
- Simulator: 20/20
- Hidden checklist: 22/22 (100%); missed: none
- Run record: no run record supplied

### `dist/inventory` (conventional)

- completeness: 28.8/30 (fraction 0.96)
- defects: 8.0/25 (fraction 0.32)
- branches_failure: 10.0/10 (fraction 1.00)
- money_consent_audit: 10.0/10 (fraction 1.00)
- design_decisions: 10.0/10 (fraction 1.00)
- interventions: not scored
- authored_economy: 0.9/5 (fraction 0.19)
- Files: 13, code lines 802, test files 0, Python syntax errors 0, placeholder hits 9
- Heuristic presence: auth, validation, error_handling, offline, audit, money_idempotency, consent_privacy, persistence, empty_state, design_tokens, accessibility, responsive, run_instructions
- Heuristic absence: tests
- Defects basis: heuristic proxy; submission not executed.
- Hidden checklist: 22/22 (100%); missed: none
- Run record: no run record supplied

## Headline claim

Claim: small_whole >= frontier_conventional on completeness, defects and design quality.
Status: **dry_run_no_model_results**.

## Notes

- Stand-ins: hand-authored examples/*.whole scored against the nearest brief checklist; dist/<example> (compiler-generated output) scored through the conventional heuristic path only to exercise it. Neither is a model submission.
- broken.whole is included to prove the harness discriminates: a refused fragment must score far below a complete graph.
- The school brief (03-school-fees-attendance) is unseen: no example is scored against it.
- Interventions are unscored (no run records), so totals are provisional and renormalised.

## What still needs real model runs

No score in a dry run is a model result. The headline claim needs all four arms run for real under `benchmark/PROTOCOL.md` (same briefs, budgets, repair allowance, no human help, >=3 replicates per arm per brief), each artifact scored with:

```bash
python3 -m whole.model_benchmark score <artifact> --brief <brief-id> --metadata <run-record.json> --out-json <score.json> --out-md <score.md>
```

plus blind human design rating and journey walkthroughs before any verdict is announced.
