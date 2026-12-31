# Whole benchmark pilot (rc2) — dry scoring-pipeline shake-out

> **PILOT — NOT HEADLINE RESULTS. No models were run, no arms were tested, no human reviewers scored anything, and nothing here supports or refutes the small-vs-frontier claim. Stand-ins only; see benchmark/PROTOCOL.md for the real round.**

Generated: 2026-12-31T01:51:46+00:00 (UTC) by `python3 -m whole.benchmark_pilot run`. Packet seed: `whole-rc2-pilot-v1`.

This pilot shakes out the scoring pipeline end to end using stand-ins already in the repo (authoring-trial artifacts, the scripted repair loop, a hand-authored fragment, scripted reviewer sheets). It is the free/honest precursor the decision pack recommends before any paid round: it proves ingestion, automated scoring, blind packet construction, reviewer-sheet aggregation, intervention counting and the freeze hash work. It proves nothing about any model.

## 1. Freeze snapshot (pre-registration inputs)

> **PILOT — NOT HEADLINE RESULTS. No models were run, no arms were tested, no human reviewers scored anything, and nothing here supports or refutes the small-vs-frontier claim. Stand-ins only; see benchmark/PROTOCOL.md for the real round.**

Combined SHA-256 over protocol + rubric + briefs (text and hidden checklists) + AGENTS.md + reviewer instructions + run-record example + scoring harness + this pilot module + pre-registration (+ scoring sheets when beside it), computed as: sha256 over sorted (label NUL byte-length NUL raw-bytes NUL) per file. Any edit to any listed file changes this hash (tested: `tests/test_rc2_benchmark_pilot.py`).

**Combined freeze hash: `f3f7c7c296615ef05a88cd71f60e947ca2e5fdd27c75ef131a295246608090ce`**

| File | Bytes | SHA-256 |
|---|---:|---|
| `AGENTS.md` | 35716 | `303287cc1cabed3977632d52169044a05903fbd04af70ca64f9af747bf03b6fc` |
| `BENCHMARK-PREREGISTRATION.md (goal files, outside repo)` | 16383 | `c317ca5e1ae4533ab53ec33e4f0d82649eacd768fe84ade7bf31304889a0b9ed` |
| `BENCHMARK-SCORING-SHEETS.md (goal files, outside repo)` | 8313 | `afe506a10bd8e58b1f5493928243c363543759a0fd8a58955ae8140cb1c6566e` |
| `benchmark/PROTOCOL.md` | 10783 | `0542811663e5fbbe111a538b38ce0d32dfb35b4f12f82c850ec39fcd07f6dcb3` |
| `benchmark/REVIEWER-INSTRUCTIONS.md` | 10326 | `2b78a21b411c5bea89d29670bdfa2ea6c87429b7fd40f3fc86bba5afa91309a1` |
| `benchmark/RUBRIC.md` | 6723 | `1606fd3cde8d7f37704d249c312fc1b64abc3a6a7d07784a238205db4a0cb178` |
| `benchmark/briefs/01-booking-deposit.checklist.json` | 8660 | `73e2e45fa531d80c1d6aee057889b41c23f2ca0b83bbca11500d89fb8c19bfa6` |
| `benchmark/briefs/01-booking-deposit.md` | 2757 | `30b9617e5606a72eca67cc61130f5786e3c1c0fed7c036626ec4bfcfac57e030` |
| `benchmark/briefs/02-inventory-sales.checklist.json` | 8916 | `a081e984a3721ed3d67e3762b94b01150341102e8fe17eb5fa40a2e9ce49eabc` |
| `benchmark/briefs/02-inventory-sales.md` | 2808 | `38dc80fe6cf09e48c2aba09b8fc199b885620165b310b545f2d9c7e17231aa1b` |
| `benchmark/briefs/03-school-fees-attendance.checklist.json` | 9149 | `8e75949ca956843db9b5027fc94d633cd6f28c0e40d6af2f47bacb8032fd7ad4` |
| `benchmark/briefs/03-school-fees-attendance.md` | 3355 | `8044ce2420a93d044cbac07db4d091868047c21e938ca7dabe9a83584bdbf07e` |
| `benchmark/run-record.example.json` | 841 | `a0eba83dfcaa81c5c930e7a08a989180723ad3ba4d15477f2d8a490a1a867759` |
| `whole/benchmark_pilot.py` | 56814 | `bf29a649a355aacee4e8969b6fdd7b8900bd43cd19699d31914864e604268ddf` |
| `whole/model_benchmark.py` | 47015 | `6262847c04921884040fc20ee5bdc84bccbb6cf0679b63a6a08a8bb18b84adc3` |

Honest status: this is a pilot snapshot, **not** the official freeze. The pre-registration itself is still marked DRAFT with TBD model/budget/reviewer slots and no Daniel sign-off; the official freeze happens only after those decisions, with hashes re-verified and a freeze timestamp (pre-registration section 7).

### Hashes recorded inside the pre-registration, re-checked

| Recorded path | Status |
|---|---|
| `benchmark/PROTOCOL.md` | match |
| `benchmark/RUBRIC.md` | match |
| `benchmark/REVIEWER-INSTRUCTIONS.md` | match |
| `benchmark/briefs/01-booking-deposit.md` | match |
| `benchmark/briefs/01-booking-deposit.checklist.json` | match |
| `benchmark/briefs/02-inventory-sales.md` | match |
| `benchmark/briefs/02-inventory-sales.checklist.json` | match |
| `benchmark/briefs/03-school-fees-attendance.md` | match |
| `benchmark/briefs/03-school-fees-attendance.checklist.json` | match |
| `whole-lang/AGENTS.md` | match |
| `benchmark/run-record.example.json` | match |
| `whole/model_benchmark.py` | match |
| `whole/benchmark_pilot.py` | match |
| `BENCHMARK-SCORING-SHEETS.md` | match |

All recorded hashes still match the files on disk.

## 2. Stand-in submissions ingested + automated scoring

> **PILOT — NOT HEADLINE RESULTS. No models were run, no arms were tested, no human reviewers scored anything, and nothing here supports or refutes the small-vs-frontier claim. Stand-ins only; see benchmark/PROTOCOL.md for the real round.**

Automated rubric only (`whole.model_benchmark`, weights in `benchmark/RUBRIC.md`). Interventions come from each stand-in's log (automated repair rounds are not human interventions). No arm, no model id: pilot submissions are structurally incapable of entering a headline mean.

| Stand-in | Brief | Total /100 | Completeness /30 | Defects /25 | Design /10 | Interventions /10 | Checklist | Checker err/warn | Simulator | Human interventions | Repair rounds |
|---|---|---:|---:|---:|---:|---:|---|---|---|---:|---:|
| authoring-trial artifact, brief 01-booking-deposit | 01-booking-deposit | 95.6 | 29.1 | 24.2 | 10.0 | 10.0 | 21/22 | 0/1 | 66/66 | 0 | 3 |
| authoring-trial artifact, brief 02-inventory-sales | 02-inventory-sales | 93.9 | 29.8 | 22.0 | 10.0 | 10.0 | 22/22 | 0/4 | 68/68 | 0 | 0 |
| authoring-trial artifact, brief 03-school-fees-attendance | 03-school-fees-attendance | 93.4 | 29.8 | 22.0 | 10.0 | 10.0 | 22/22 | 0/4 | 134/134 | 0 | 9 |
| scripted repair-loop output (brief-01 skeleton, 16 initial errors -> 0) | 01-booking-deposit | 94.8 | 28.2 | 24.2 | 9.2 | 10.0 | 20/22 | 0/1 | 19/19 | 0 | 16 |
| examples/broken.whole fragment (discrimination check) | 01-booking-deposit | 16.6 | 4.6 | 0.0 | 0.0 | 10.0 | 4/22 | 8/1 | skipped (checker errors) | 0 | 0 |

Reading this table: the authoring-trial artifacts were authored by frontier-class agents given only brief + `AGENTS.md` (see `benchmark/AUTHORING-TRIAL.md`); the repair-loop output is a deterministic template agent fixing a hand-authored skeleton; `broken.whole` is a fragment included to prove discrimination (a refused fragment scores far below a complete graph and is reported, not dropped). Two cautions: (1) totals here include the interventions dimension (10/10 at zero human help), so they are not directly comparable to the provisional, interventions-unscored totals in `AUTHORING-TRIAL.md` / `DRY-RUN-REPORT.md`; (2) the repair-loop stand-in scoring near the authoring artifacts is itself evidence for RUBRIC.md's honest limit — template placeholder prose can hit checklist signals and pass the simulator without being a real product (presence is not working), which is exactly why blind human journey review gates any headline verdict. None of these numbers is a model result and no small-vs-frontier comparison exists in this pilot.

## 3. Intervention counting

> **PILOT — NOT HEADLINE RESULTS. No models were run, no arms were tested, no human reviewers scored anything, and nothing here supports or refutes the small-vs-frontier claim. Stand-ins only; see benchmark/PROTOCOL.md for the real round.**

Rule (PROTOCOL.md section 4.3-4.4): checker/simulator/test feedback counts as repair rounds, never as human interventions; hints, edits, restarts, clarifying answers and try-again prompts count as interventions (each costs rubric points); more than 4 = human-assisted, listed but excluded from any headline mean. Unknown log event types are rejected rather than guessed.

Synthetic counting demo (not a run): log checker_feedback, simulator_feedback, hint, clarifying_answer, test_output -> 2 intervention(s), 3 repair round(s), human-assisted: False. A synthetic log of 5 hints -> human-assisted: True.

## 4. Blind-review packet (reviewer view)

> **PILOT — NOT HEADLINE RESULTS. No models were run, no arms were tested, no human reviewers scored anything, and nothing here supports or refutes the small-vs-frontier claim. Stand-ins only; see benchmark/PROTOCOL.md for the real round.**

Anonymised and shuffled deterministically from the packet seed: same seed + same submissions always produce this order and these codes. The reviewer packet contains only blind code, brief and the public journey table — no arm, model, stand-in source, artifact path or automated score. The coordinator key mapping codes back to submissions is deliberately **not** printed in this report and must never reach reviewers.

| Review order | Blind code | Brief |
|---:|---|---|
| 1 | `P-001` | 01-booking-deposit |
| 2 | `P-002` | 01-booking-deposit |
| 3 | `P-003` | 03-school-fees-attendance |
| 4 | `P-004` | 02-inventory-sales |
| 5 | `P-005` | 01-booking-deposit |

Packet id: `pilot-packet-a741548968a8`. Full reviewer packet rendering: `whole.benchmark_pilot.render_blind_packet_md`. Reviewer instructions: `benchmark/REVIEWER-INSTRUCTIONS.md`.

## 5. Reviewer-sheet ingestion + aggregation (scripted sheets)

> **PILOT — NOT HEADLINE RESULTS. No models were run, no arms were tested, no human reviewers scored anything, and nothing here supports or refutes the small-vs-frontier claim. Stand-ins only; see benchmark/PROTOCOL.md for the real round.**

Scripted reviewer stand-ins submitted 11 sheet(s); 0 rejected. These scores are synthetic (derived mechanically from automated fractions) purely to exercise ingestion and aggregation — no human walked any product, so they say nothing about journey or design quality. One code deliberately carries a >2-point journey gap to exercise the third-reviewer rule (final = median of three).

| Blind code | Brief | Journey scores | Design scores | Final journey | Final design | Rule |
|---|---|---|---|---:|---:|---|
| `P-001` | 01-booking-deposit | [9.5, 6.0, 9.0] | [10.0, 9.5, 9.5] | 9.0 | 9.5 | median of three (third reviewer) |
| `P-002` | 01-booking-deposit | [9.5, 9.0] | [9.0, 9.0] | 9.25 | 9.0 | mean of two |
| `P-003` | 03-school-fees-attendance | [10.0, 9.5] | [10.0, 9.5] | 9.75 | 9.75 | mean of two |
| `P-004` | 02-inventory-sales | [10.0, 9.5] | [10.0, 9.5] | 9.75 | 9.75 | mean of two |
| `P-005` | 01-booking-deposit | [1.5, 1.0] | [0.0, 0.0] | 1.25 | 0.0 | mean of two |

Inter-rater (scripted sheets): codes with 2+ reviewers: 5; mean absolute gap journey 1.1, design 0.3; correlation journey 0.9335, design 0.9989. Blindness guesses: {'builder': {'no_idea': 11}, 'toolchain': {'no_idea': 11}} — Pilot: no arms exist, so guesses cannot be scored correct/incorrect and no leak rate is reported. A real round reports guess accuracy vs chance after unblinding.

## 6. What this pilot does and does not establish

> **PILOT — NOT HEADLINE RESULTS. No models were run, no arms were tested, no human reviewers scored anything, and nothing here supports or refutes the small-vs-frontier claim. Stand-ins only; see benchmark/PROTOCOL.md for the real round.**

Exercised end to end: submission ingestion with artifact hashing; automated rubric scoring incl. hidden-checklist coverage, checker/simulator evidence and the interventions dimension; deterministic anonymised blind packet; reviewer sheet validation (ranges, half-points, packet membership, blindness-breach fields, duplicates); aggregation (mean of two, median of three after a >2 gap, inter-rater gaps/correlation, guess counting); intervention vs repair-round counting incl. the human-assisted threshold; freeze hash + tamper sensitivity; pre-registration recorded-hash re-check.

Not established, still required for any headline claim: Daniel's five decisions (pairing, spend, reviewers, publishable-vs-internal, token cap); official freeze with sign-off; toolchain appendices and (for publishable) sealed brief variants hashed and withheld; named small/frontier models; 36 real runs under PROTOCOL.md budgets with run records and transcripts; two blind human reviewers walking running products; unblinding only after all sheets are in. Automated scores remain evidence, not the verdict (RUBRIC.md honest limits).

## Reproduce

```bash
cd whole-lang
python3 -m whole.benchmark_pilot run --out benchmark/PILOT-RC2.md
python3 -m whole.benchmark_pilot freeze-hash
python3 -m unittest tests.test_rc2_benchmark_pilot -v
```

> **PILOT — NOT HEADLINE RESULTS. No models were run, no arms were tested, no human reviewers scored anything, and nothing here supports or refutes the small-vs-frontier claim. Stand-ins only; see benchmark/PROTOCOL.md for the real round.**
