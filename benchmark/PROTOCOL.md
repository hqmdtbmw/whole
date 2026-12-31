# Headline benchmark protocol — small vs frontier, Whole vs conventional

Status: **pre-registered protocol + scoring harness. No model runs have
happened.** Nothing in this directory is a model result until real runs
are executed under this protocol and recorded as specified below. The
`DRY-RUN-REPORT.*` files score hand-authored examples as stand-ins only.

## 1. Claim under test

From the scope document (`DETAILED-SCOPE.md` §5, proof metrics):

> **Small model in Whole ≥ frontier model conventional** on completeness,
> defects and design quality.

Secondary measures (reported, not part of the headline verdict): authored
lines, tokens, cost, wall time, human interventions, accessibility
violations, target parity, performance vs budgets, and agent-operability
(can another agent complete tasks in the product without UI driving?).

The claim is killed, not spun, if small+Whole loses on any of the three
headline dimensions under §7. A tie within the non-inferiority margin is
reported as a tie, not a win.

## 2. Pre-registration rules

- This protocol, the briefs (`briefs/*.md`), the hidden checklists
  (`briefs/*.checklist.json`), the rubric weights (`RUBRIC.md`,
  `whole/model_benchmark.py:RUBRIC_WEIGHTS`) and the decision rule (§7)
  are frozen **before** the first model run. Record a hash of each file
  in the run log.
- Any change after results are seen starts a new, separately reported
  benchmark round. Never re-weight, drop a brief, or drop a failed run
  retroactively.
- All runs are reported, including timeouts, refusals, checker-refused
  fragments and crashed conventional apps. A run that produces nothing
  scores as submitted (zero), it is not deleted.
- Before real runs, consider sealed brief variants: the briefs in this
  repo are visible to anyone with repo access, and the worked examples
  resemble briefs 01–02. For a publishable result, generate renamed
  variants (different business nouns, same structure/checklist
  categories), hash them, keep checklists hidden from the models, and
  withhold `examples/` from every arm. Brief 03 (school fees/attendance)
  is already an unseen shape. State in the report which variant was used.

## 3. Arms

| Arm | Model class | Toolchain |
|---|---|---|
| `small_whole` | small | Whole: `AGENTS.md` authoring guide + checker/simulator/build (CLI or MCP `whole_*` tools) |
| `frontier_whole` | frontier | Whole, identical to above |
| `small_conventional` | small | Conventional stack of the model's choice from the frozen sandbox |
| `frontier_conventional` | frontier | Conventional, identical to above |

- "Small" and "frontier" must be named concretely in the run log (exact
  model id + version/date + provider) before running. Do not relabel a
  model class after seeing results.
- Whole arms deliver **one `.whole` file**; hand-editing generated output
  converts the run into a conventional run and invalidates the arm.
- Conventional arms must not use the Whole compiler, checker or examples.
- Each arm × brief is run at least **3 replicates** (4 arms × 3 briefs ×
  3 = 36 runs minimum), in randomised order, each in a fresh context
  with no memory of other runs.

## 4. Fairness rules

1. **Same brief text.** Every arm receives the byte-identical brief file
   (verify `brief_sha256`). The only permitted difference is a toolchain
   appendix: Whole arms get the Whole authoring guide and tool list;
   conventional arms get the sandbox/stack inventory and run-instruction
   requirement. Record both appendix hashes.
2. **Same budgets.** Per run: ≤ 90 minutes wall time and ≤ 200,000 total
   tokens (input + output), whichever hits first. The coordinator may
   set different numbers, but only before the first run, identically for
   all arms, and recorded in the run log. Hitting a budget ends the run;
   the artifact is scored as-is.
3. **Same repair-loop allowance.** Whole arms may iterate
   check → repair → simulate/build up to **10 repair rounds** (one round
   = one checker/simulator feedback cycle acted on). Conventional arms
   may iterate run/test → fix up to **10 repair rounds**. Automated tool
   feedback (checker diagnostics, test output) is not a human
   intervention; every round is still counted in `repair_rounds`.
4. **No human help.** No hints, edits, restarts, clarifying answers or
   "try again" from a human during a run. Any such act is a **human
   intervention**: it is counted in `interventions`, described in the
   run record notes, and scored (each intervention costs rubric points).
   A run needing > 4 interventions is reported as human-assisted and
   excluded from the headline mean (but still listed).
5. **Same environment.** Same sandbox, same preinstalled dependencies,
   no internet/downloads for any arm (or identical internet access for
   all arms — decide before run 1 and record it). Same file/tool access
   except the toolchain difference in §3.
6. **Same decoding settings** within a model across its two arms
   (temperature etc. recorded). No best-of-N cherry-picking: replicates
   are all scored and averaged.
7. **Hidden checklists stay hidden.** Models never see
   `*.checklist.json`, the rubric weights, or other arms' artifacts.
8. **Blind scoring.** Automated scoring is arm-blind by construction.
   Human design/journey reviewers (§7) see artifacts labelled only by a
   random run code, never by arm or model.

## 5. What must be recorded per run

One `run-record.json` per run (see `run-record.example.json`), saved
next to the artifact. Required fields (validated by
`whole.model_benchmark.validate_run_record`):

- `arm`, `model_id` (exact id/version), `brief_id`, `brief_sha256`
- `started_at` (ISO 8601), `wall_time_s`
- `tokens_in`, `tokens_out` (and `cost_usd` when known)
- `interventions` (count) + `intervention_notes`
- `repair_rounds`
- `artifact_path` (the `.whole` file or conventional directory, frozen
  as submitted — copy it, never score a later edit)

Also record: toolchain appendix hash, decoding settings, sandbox/
dependency freeze id, budget limits in force, whether the budget or
repair cap ended the run, and the full transcript/tool log path. If a
field cannot be measured (e.g. provider hides token counts), record
`null` and say so in the report — do not estimate silently.

## 6. Scoring (automated harness)

`whole/model_benchmark.py` scores every artifact into the same rubric
(`RUBRIC.md`): completeness 30, defects 25, branches/failure 10,
money/consent/audit 10, design decisions 10, interventions 10, authored
economy 5. Lines are deliberately the smallest weight and are gated by
completeness, so a fragment cannot win on economy.

- Whole artifacts: parser + checker diagnostics + structural
  completeness + simulator pass rate + declared branches/policies/design
  tokens + hidden-checklist coverage over the graph.
- Conventional artifacts: file/line counts + documented presence
  heuristics (auth, validation, error handling, offline, audit, tests,
  money/idempotency, consent/privacy, persistence, empty state, design
  tokens, accessibility, responsive, run instructions) + Python syntax
  compilation (never execution) + placeholder density + the same
  hidden-checklist coverage over the source corpus.
- Automated scores are **evidence, not the verdict**: keyword presence
  does not prove a feature works, and a complete graph of the wrong
  product still scores well. §7 human review gates the headline claim.

## 7. Decision rule (headline verdict)

1. Compute per-arm means over all replicates and briefs for the three
   headline dimensions (completeness, defects, design) from the
   automated rubric, **and** blind human scores: at least two reviewers,
   blind to arm/model, walk each brief's journeys (including empty,
   error and offline branches) on the built/running product and rate
   design quality and journey completeness on a 0–10 scale; report
   inter-rater agreement and resolve > 2-point disagreements by a third
   reviewer.
2. The claim is **supported** only if `small_whole` ≥
   `frontier_conventional` on all three headline dimensions in both the
   automated rubric and the blind human scores, allowing a
   non-inferiority margin of 5% of the dimension maximum (reported as
   "supported within margin" when the margin is what saves it).
3. Otherwise the claim is **not supported** for this round. Publish the
   per-brief, per-replicate table either way; do not average away a
   brief where an arm collapsed.
4. Report secondary measures (tokens, cost, time, interventions, lines,
   accessibility, agent-operability) alongside, win or lose.

## 8. Exact commands

Score one artifact (Whole or conventional) against a brief, with its
run record:

```bash
cd whole-lang
python3 -m whole.model_benchmark briefs
python3 -m whole.model_benchmark score runs/small_whole/01-booking-deposit/rep1/product.whole \
  --brief 01-booking-deposit \
  --metadata runs/small_whole/01-booking-deposit/rep1/run-record.json \
  --out-json runs/small_whole/01-booking-deposit/rep1/score.json \
  --out-md   runs/small_whole/01-booking-deposit/rep1/score.md

python3 -m whole.model_benchmark score runs/frontier_conventional/01-booking-deposit/rep1/app \
  --kind conventional \
  --brief 01-booking-deposit \
  --metadata runs/frontier_conventional/01-booking-deposit/rep1/run-record.json \
  --out-json runs/frontier_conventional/01-booking-deposit/rep1/score.json \
  --out-md   runs/frontier_conventional/01-booking-deposit/rep1/score.md
```

Aggregate scored runs in Python (coordinator script or REPL):

```python
import json
from whole.model_benchmark import build_report, write_report
results = [json.load(open(p)) for p in score_json_paths]  # result dicts
# (score --out-json writes a report; use report["results"][0] per run,
#  or call score_whole/score_conventional directly with metadata=...)
report = build_report(results, title="Whole headline benchmark round 1")
write_report(report, "benchmark/ROUND-1-REPORT.json",
             "benchmark/ROUND-1-REPORT.md")
```

Harness self-check (stand-ins only, **not** model results):

```bash
python3 -m whole.model_benchmark dry-run --out-dir benchmark
python3 -m unittest tests.test_model_benchmark -v
```

## 9. What still needs real model runs

Everything that would prove or kill the claim. Specifically: choosing
and naming the small/frontier models, freezing budgets and brief
variants, executing ≥ 36 runs under §3–§5 with transcripts and run
records, scoring each artifact with §6, and blind human review under
§7. This lane deliberately made **no model API calls and spent
nothing**; the harness, briefs, rubric and dry-run exist so that when
Daniel/coordinator authorises real runs, they are fair, recorded and
scorable the same day.
