# Agent authoring trial — same-model evidence (NOT small-vs-frontier)

Three fresh agents were each given **only** one benchmark brief
(`benchmark/briefs/*.md`) and `AGENTS.md` — no examples, no compiler
source, no hidden checklists — and authored a complete `.whole` product,
iterating only through the CLI (`check` / `simulate` / `build` /
`visual`). Submissions are in `benchmark/authoring/`.

**Honest label:** these agents run the same frontier-class model as the
coordinator. This proves the guide + diagnostics are sufficient for an
agent to author complete products first-shot-ish; it does **not** prove
the headline claim (small model in Whole ≥ frontier conventional). That
still needs real model runs under `benchmark/PROTOCOL.md`.

## Results (scored with `whole.model_benchmark.score_whole`)

| Brief | Authored lines* | Nodes | Check | Simulate | Checklist | Score |
|---|---:|---:|---|---|---|---:|
| 01 booking-deposit | 244 | 42 | 0 err / 1 warn | 66/66 | 21/22 | 95.09 |
| 02 inventory-sales | 283 | 47 | 0 err / 3 warn | 68/68 | 22/22 | 94.08 |
| 03 school-fees-attendance | 473 | 78 | 0 err / 2 warn | 134/134 | 22/22 | 94.43 |

\*Non-empty, non-comment lines (scorer counting). All warnings are
declared open unknowns (W007) — except that W022 (added in v0.6 from
this trial) now also flags the dead `AuditEntry`/`Term` entities two
agents hand-modelled. All three builds succeeded; visual passed with
slop score 0. Repair rounds: 3, 0, and 9 respectively. Brief 02 checked
clean on the first attempt.

## What the agents struggled with (fed back into AGENTS.md §13)

1. **Undocumented field names** — consent `actor/operations/limits`,
   workflow `trigger/steps/retry/failure/compensation`, logic
   `input/output`, surface `actors: [...]` were inferred from checker
   table prose. Now documented explicitly.
2. **Completeness illusion** — 0 errors while rules lived only in prose
   (price-lock, customer scoping, low-stock derivation), dead entities
   (`AuditEntry` nothing writes), unreachable lifecycle states. W022
   dead-entity warning added; AGENTS.md now lists enforced vs prose.
3. **Guard composition** — unique-field + overlap guards break each
   other's simulator scenarios; two operations creating the same entity
   collide on synthetic values; input name/order sensitivity. Documented
   as known simulator limits with workarounds; proper fix is next phase.
4. **Composite uniqueness** — "one record per pupil per day" has no
   direct phrasing; derived unique key fields are the pattern. Documented.
5. **No read/query operation, no derived-value binding** — read effects
   are audited events; totals/prices are caller inputs. Language gaps,
   recorded in `benchmark/LVNCHESS-GAPS.md` style; proposed constructs
   are next-phase work.
6. **Consent limits tension** — briefs demand caps without amounts;
   agents invented numbers. AGENTS.md now says: declare the amount as an
   `unknown` with a safe default and state the cap as a limit rule, never
   silently invent a figure.

Net: check–repair loops were fast and diagnostics precise where they
existed. The friction was concentrated in simulate (failures carry no
repair field) and in silent acceptance of guessed fields. Both are
recorded honestly rather than scored away.
