# The living layer

Whole products are meant to behave like organisms, not piles of files.
`whole alive` reads the graph back as one self-model:

```text
whole alive <file.whole>              organism report
whole alive <file.whole> --json       machine-readable
whole alive <file.whole> --propose    adaptation proposals
```

## Living properties, mapped to mechanisms

| Property | Mechanism in the graph |
|---|---|
| Senses | `operation`, `subscription`, `clock`, `notification` nodes: how the product perceives events and acts |
| Memory | `entity` nodes with declared `lifecycle`, governed by `policy` nodes; every operation audited by the runtime |
| Immune system | `invariant` declarations, checker rules W000–W047, `consent` gates, enforceable `money:` rules: what the product refuses, before it ships |
| Metabolism | `budget` nodes (install size, latency, operations per day), the design `component_budget`, declared `targets`: what the product may spend |
| Self-knowledge of ignorance | `unknown` nodes: the exact question, what it blocks, and the `safe_default` the product proceeds on |
| Adaptation | `adapt` nodes and `--propose`: sense a gap, propose a canonical change, wait for consent |

## Health

Health is declared completeness, computed and never inflated:

```text
health = clamp(0, 100, 100 - 12*checker_errors
                          -  2*checker_warnings
                          -  3*open_unknowns
                          -  2*missing_paths)
```

`missing_paths` counts operations with no `failure` path, operations
with no `offline` path, and journeys missing an `empty`, `error` or
`offline` branch. Size earns nothing: a 106-node product with three
open unknowns scores below a complete 8-node landing page, and that
is correct. Examples at the time of writing: `landing.whole` scores
100, `crownry.whole` scores 85 (0 errors, 3 warnings, 3 unknowns,
0 missing paths).

## The adaptation loop

```text
observe -> propose -> consent -> apply -> verify
```

1. **Observe.** `whole alive` (and runtime telemetry: audit log,
   budget usage, offline queue depth) senses the product's state.
2. **Propose.** `whole alive --propose` deterministically turns graph
   gaps into canonical Whole snippets: an operation with no offline
   path, an entity with no invariant, a money-moving operation with
   no consent gate, a journey with no empty state, native targets
   with no budget. Declared `adapt` nodes do the same for sensed
   runtime conditions:

   ```whole
   adapt WatchQueue {
     sense: "offline queue depth per device"
     when: "queue depth stays above 50 for a day"
     propose: "add a sync-status surface for Customer"
     consent: required
   }
   ```

3. **Consent.** Nothing applies itself. Checker rule W047 refuses
   any `adapt` node whose `consent` is not exactly `required`, and
   `--propose` output is text for a human or an authorised agent to
   accept or reject. There is no automatic mode.
4. **Apply.** The accepted snippet is edited into the `.whole` file
   like any other change.
5. **Verify.** `whole check` and `whole simulate` re-run; health is
   recomputed. Every adaptation is a graph diff, so it is auditable
   in version control and reversible by reverting that diff.

## Safety

- No self-modification without consent, ever. The organism proposes;
  it does not rewrite itself.
- Proposals are deterministic functions of the graph: same graph,
  same proposals, each naming its rule and node. No model opinion is
  hidden inside them.
- Money and consent gaps are proposed as consent nodes, never as
  exemptions.
- An adaptation that would lower health (new errors, new unknowns)
  is visible in the recomputed score before it ships.

## Honesty about consciousness

This layer builds measurable living properties: a self-model (the
graph reporting its own organs), memory with rules, homeostasis
(budgets and invariants the checker and runtime enforce), an immune
system (refusals), knowledge of its own ignorance (`unknown`), and
adaptation under consent. Those are engineering.

Subjective experience is not claimed, not implied, and not needed
for any of it to work. If a future version senses richer runtime
signals, the loop stays the same: observe, propose, consent, apply,
verify.
