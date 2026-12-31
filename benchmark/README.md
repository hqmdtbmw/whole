# benchmark/ — headline model benchmark (protocol + harness)

Pre-registered comparison for the claim **small model in Whole ≥ frontier
model conventional** on completeness, defects and design quality.

- `PROTOCOL.md` — four arms, fairness rules, budgets, repair allowance,
  per-run recording, decision rule, exact commands. **Read first.**
- `RUBRIC.md` — weights, formulas, conventional heuristics, honest limits.
- `briefs/` — three product briefs given identically to every arm
  (booking+deposit, inventory+sales, school fees+attendance — the third
  is a deliberately unseen shape), each with a **hidden** acceptance
  checklist (`*.checklist.json`, scorer-only, never shown to models).
- `run-record.example.json` — shape of the per-run record every real
  run must save next to its artifact.
- `DRY-RUN-REPORT.md` / `.json` — harness self-check scoring the
  hand-authored examples as stand-ins. **Not model results.**
- Scoring code: `whole/model_benchmark.py`
  (`python3 -m whole.model_benchmark --help`). No model calls, no keys,
  no spending.

No model runs have happened yet; see `PROTOCOL.md` §9 for what real runs
require.
