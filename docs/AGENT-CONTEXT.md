# Whole for agents with small context

Whole is written for AI agents first, including agents with very little
context memory. The product may grow without bound. What an agent must
hold in its head to do one job must not.

## The three commands

```bash
whole context product.whole
# Compact map: counts, checker status, one line per node (kind + name).

whole context product.whole --node PayTrainingFee
# That one operation in canonical Whole form, plus only its direct
# dependencies: its actor, the entities it touches, the consent that
# gates it, the unknown that blocks it. Nothing else loads.

whole context product.whole --node PayTrainingFee --budget 2000
# Same slice capped at 2,000 characters. Anything dropped is named,
# with the exact command that fetches it. Never silently dropped.

whole context product.whole --json        # machine-readable map
whole context product.whole --node Join --json
```

Measured on the largest example in this repo, Crownry (106 nodes):

| What the agent loads | Characters |
|---|---:|
| The whole product file | 48,092 |
| `whole context` map of all 106 nodes | 2,889 |
| One operation slice (`PayTrainingFee` + dependencies) | 2,563 |

An agent editing one operation holds about 5% of the product, and the
map it orients from stays a few thousand characters no matter how many
lines the product file grows to: one short line per node, never the
node bodies.

Converting out is one command, as always: `whole build` (HTML/CSS/JS),
`whole native`, `whole eject` (conventional code a human team owns),
`whole export-format openapi|graphql|sql|typescript|mcp|a2a`.

## What agents struggle with in human code, and Whole's answer

**Context limits.** Human codebases spread one feature across dozens of
files; an agent must load most of them to change one behaviour safely,
and small models cannot. Whole keeps one product in one graph, and
`whole context` slices it: map to orient, node slice to edit, budget to
cap. The agent never holds the whole file.

**Scattered files.** In a conventional stack the same rule lives in a
migration, a validator, a form, an API handler and a test, and they
drift. In Whole each rule is declared once, on the node it governs, and
every surface (web, native, API, MCP tool) is lowered from that one
declaration.

**Implicit side effects.** Human code hides what a function changes:
globals, caches, queues, other services. A Whole operation declares its
`effect`, its `failure` path and its `offline` behaviour in the node
itself. The slice an agent loads states what changes.

**Ambiguous names.** Human code reuses names across layers and relies on
imports and convention to disambiguate. Whole has one namespace of
PascalCase node names with typed ids (`entity:Enrollment`,
`operation:PayTrainingFee`), one canonical form per construct, and no
aliases. A name in a slice is the node.

**Hidden state.** Lifecycles, invariants and privacy are usually spread
across schema, code and tribal knowledge. In Whole they are fields on
the entity: every state in order, the rules that must never break, who
may see it. Loading the entity loads its state rules.

**Config sprawl.** Environment files, feature flags and platform config
decide behaviour far from the code. Whole declares targets, design,
policies, budgets and unknowns in the same graph. An undecided thing is
an `unknown` node with a question and a safe default, visible in the
map, not a surprise at deploy time.

**Vague errors.** Human toolchains answer with stack traces and prose.
Whole diagnostics are structured: code, node, line, impact, and the
exact repair. The check–repair loop is a small, bounded task a small
model can finish.

**Non-local reasoning.** The hardest agent failures come from effects
three files away: consent checked in one place, money rules in another,
design drift in a third. Whole moves those checks into the compiler:
consent completeness, money rules, contrast and scope completeness are
checked over the whole graph, so the agent reasons locally and the
compiler reasons globally.

## Honest limits

- A slice shows direct dependencies only. Behaviour that emerges from
  chains of operations still needs the simulator (`whole simulate`),
  not just reading.
- Prose fields (`effect`, `invariant`) are checked for presence and,
  where a construct exists, enforced; free prose that no construct
  covers is still prose, and the checker says so rather than pretending.
- `--budget` never truncates the target node itself, and the omission
  note naming what was dropped can exceed a very small budget. The
  alternative, silent dropping, is worse.
- Whole is a new language with no model training data. Canonical form,
  the authoring guide (`AGENTS.md`), structured diagnostics and these
  context slices are the mitigation; the small-model-versus-frontier
  benchmark remains unproven until real model runs happen.
- Generated output for a tiny page is heavier than hand-written HTML:
  authoring is compressed, shipped runtime size is not yet, at that
  scale. See `BENCHMARK.md`.
