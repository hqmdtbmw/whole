# Benchmark rubric — weights, formulas, heuristics, limits

Pre-registered scoring for the headline benchmark (`PROTOCOL.md`).
Implemented in `whole/model_benchmark.py`; this document and the code
must agree. Changing weights after seeing model results invalidates the
comparison.

## Weights (100 points)

| Dimension | Weight | Why |
|---|---:|---|
| Completeness | 30 | The claim is about finished products: hidden-checklist coverage + structural completeness |
| Defects | 25 | Checker/simulator evidence (Whole) or defect proxies (conventional) |
| Branches & failure | 10 | Empty/error/offline and failure paths are where fragments hide |
| Money, consent & audit | 10 | Money policy, idempotency, consent, audit, scoped access |
| Design decisions | 10 | Decided palette/type/voice/motion + tokens; blind human rating also required |
| Interventions | 10 | Human help is a cost the claim must not hide |
| Authored economy | 5 | Lines matter least, and only in proportion to completeness |

Completeness (30) + defects (25) + interventions (10) outweigh authored
lines (5) by design: **a tiny fragment must never beat a complete
product on economy.**

Totals are renormalised over scored dimensions. Without a run record,
interventions cannot be scored: that dimension is excluded, the total is
renormalised to 100 and flagged **provisional** — never silently assumed
to be zero interventions.

## Dimension formulas

### Completeness (30)
`0.6 × hidden-checklist coverage + 0.4 × structural completeness`
(checklist term dropped when no brief is supplied).

- Checklist coverage: fraction of hidden items passed. An item passes
  when **any** of its signals for that submission kind appears in the
  corpus (Whole: source + graph node/field text; conventional: source
  files), case-insensitive substring or `re:<regex>`. Categories:
  journeys, branches, invariants, money/consent, design, operations.
- Whole structural completeness: the published node-level formula from
  `whole/benchmark.py` (clean nodes minus 0.25 per warning, over nodes +
  global errors).
- Conventional structural completeness ("breadth"): fraction of
  {auth, validation, error handling, offline, audit, tests, persistence,
  empty state, money/idempotency, consent/privacy} presence heuristics
  that hit.

### Defects (25)
- Whole: `1 − min(0.9, 0.18×checker errors) − min(0.2, 0.03×warnings)
  − 0.4×(1 − simulator pass rate)`; a checker-refused graph also loses
  0.1 (behaviour unverifiable); an unparseable file scores 0.
- Conventional (proxy — the submission is **never executed**):
  `0.35×tests + 0.25×error handling + 0.25×validation
  + 0.15×(no placeholders) − min(0.6, 0.2×Python syntax errors)
  − min(0.2, 0.02×placeholder hits)`, where placeholders are
  TODO/FIXME/placeholder/lorem ipsum/coming soon/not implemented.
  Python files are syntax-checked with `compile()` only.

### Branches & failure (10)
- Whole: `0.6×journeys with empty+error+offline + 0.25×operations with
  failure + 0.15×operations with offline`.
- Conventional: mean of {empty-state, error-handling, offline} presence.

### Money, consent & audit (10)
`0.35×money policy/idempotency + 0.25×consent + 0.20×audit
+ 0.20×scoped access/privacy`, evidenced by declared policy/consent
nodes and entity privacy (Whole) or presence heuristics (conventional).

### Design decisions (10)
- Whole: `0.5×palette/type/voice/motion declared + 0.3×background/ink/
  accent/font tokens + 0.2×surface wired to journeys+design
  − 0.1×W013 design warnings`. If a lane-5 visual scoring module
  (`whole.visual*` with a recognisable scoring callable) is importable,
  its 0–1 score is blended in at 30%; otherwise design is scored from
  declared decisions alone. The harness never depends on that module.
- Conventional: `0.3×design tokens/CSS + 0.3×accessibility markers
  + 0.2×responsive markers + 0.2×run instructions`.
- Automated design scoring never replaces the blind human design rating
  required by `PROTOCOL.md` §7.

### Interventions (10)
From the run record: `max(0, 1 − 0.2 × interventions)`. Zero human
interventions = full points; five or more = zero. Automated checker/
test feedback is not an intervention (it is counted as repair rounds).

### Authored economy (5)
Log scale on authored lines (Whole: non-empty non-comment lines;
conventional: non-empty code lines): ≤ 20 lines → 1.0, 2000+ → 0,
**multiplied by the completeness fraction** so fragments earn ~nothing.

## Conventional presence heuristics

Regexes over the lowercased source corpus (skipping `.git`,
`node_modules`, `dist`, `build`, caches, venvs, binaries and files
> 1 MB). Exact patterns live in
`whole/model_benchmark.py:CONVENTIONAL_HEURISTICS` and are published so
every arm can see what is measured:

`auth` (login/password/session/token/role…), `validation`
(validate/required/schema/zod/pydantic…), `error_handling`
(try/catch/except/error state…), `offline` (offline/service
worker/localStorage/queue/sync…), `audit` (audit/activity log…),
`tests` (assert/describe/test_… or test files present),
`money_idempotency` (idempot*/transaction/refund/payment…),
`consent_privacy` (consent/privacy/revoke…), `persistence`
(sqlite/database/fetch/api…), `empty_state` (no results/nothing yet…),
`design_tokens` (CSS variables/palette/font-family…), `accessibility`
(aria-/alt=/label/contrast…), `responsive` (@media/viewport…),
`run_instructions` (usage/how to run/install…).

## Honest limits

- **Presence ≠ working.** A conventional app can mention "offline" and
  "audit" without implementing either; a Whole graph can declare an
  invariant the lowering only approximates. Checklist/keyword coverage
  is a comparability proxy. The headline verdict additionally requires
  blind journey walkthroughs on the running product (`PROTOCOL.md` §7).
- **Gaming.** Publishing the heuristics invites keyword stuffing; the
  hidden checklist (never shown to models) and blind human review are
  the counterweights. Suspected stuffing is reported, not silently
  rescored.
- **Asymmetry.** Whole defects come from a real checker/simulator;
  conventional defects are proxies because executing untrusted
  submissions in the scorer would be unsafe and stack-dependent. This
  asymmetry is itself part of what Whole claims to provide (machine-
  checkable scope), but it means automated defect scores alone cannot
  settle the claim — hence §7.
- **Design.** Declared tokens and CSS markers measure decidedness, not
  beauty. Blind human rating decides design quality.
- **Economy.** Lines measure authored size, not effort, tokens or cost;
  those are recorded per run and reported separately.
