# RFC template: changing the Whole language

Copy this file to `docs/rfcs/NNNN-short-title.md` (next free number,
zero-padded to four digits), fill in every section, and open it as a
pull request. The process around the file (who decides, what needs
an RFC, how releases work) is [GOVERNANCE.md](../GOVERNANCE.md);
this template is the shape of the proposal itself. The first RFC,
[0001](rfcs/0001-schema-1.0.md), is a worked example of the format.

## When you need an RFC

Anything that changes what `.whole` authors write or what the
toolchain guarantees:

- new, removed or renamed constructs, fields, types or effect verbs;
- new, changed or removed checker rules (`W`-codes), severities or
  diagnostic shape `{code, severity, node, line, message, impact,
  repair}`;
- changes to generated-output shape, graph JSON schema, or the
  compatibility promises in [COMPATIBILITY.md](COMPATIBILITY.md);
- new runtime dependencies (zero-dependency is a guarantee);
- registry contract or module-format changes;
- security-boundary changes (auth modes, signing, sandbox rules) and
  anything that moves a limit stated in
  [SECURITY-MODEL.md](SECURITY-MODEL.md).

Ordinary changes (bug fixes that restore documented behaviour,
docs, tests, performance, non-language features) do not need an RFC:
PR plus maintainer review, lazy consensus. When unsure, ask in an
issue first; a two-paragraph RFC that turns out unnecessary costs
less than a merged language change nobody agreed to.

## The template

Everything below the rule is the template. Keep the headings, in
this order. Sections that genuinely do not apply say why in one
sentence; they are never silently deleted, because "not applicable"
is itself a claim a reviewer should be able to check.

---

# RFC NNNN: Short title in sentence case

- **Status:** Draft <!-- Draft | Accepted | Rejected | Postponed | Superseded by RFC NNNN -->
- **Author(s):** Name (handle)
- **Created:** YYYY-MM-DD
- **Discussion:** link to the PR or issue
- **Decision:** <!-- filled in by maintainers/BDFL: date, outcome, reasons -->

## Summary

One paragraph. What changes, for whom, and what becomes possible or
safer that is not today. A reader who stops here should know whether
to keep reading.

## Motivation

The product scope that cannot be expressed or enforced today, with a
concrete `.whole` example (fenced as text if it does not yet parse;
fenced as a whole program only if it checks clean today). Name the
workaround authors use now and what it costs: a prose rule nobody
enforces, a derived-key hack, a hand-modelled entity, a guess an
agent is forced to make. Evidence beats taste: a failing test, a
benchmark gap, a worked example from a real product shape.

## Design

The proposal in enough detail that an implementer does not have to
invent the interesting parts:

- **Syntax and fields.** Exact grammar: construct/field/type names,
  value shapes, one canonical way to write it, and what the
  formatter emits. If it reuses an existing construct (the Whole
  Systems precedent: `logic` nodes with `system_role:`), say why no
  new kind is needed; new kinds are major-only in 1.x.
- **Checker rules.** Proposed `W`-codes (next free numbers, never
  reused), severity for each (error blocks build; warning never
  hides), and the diagnostic wording: `message`, `impact` and the
  exact `repair` an agent applies. A repair that inserts a
  placeholder is not a repair; say what real value replaces it.
- **Enforcement.** Where the rule is executed: checker, simulator,
  runtime `execute` path, generated web app, native stubs, systems
  eject, MCP/LSP surfaces. A rule enforced on only one surface must
  say so, and the docs must not claim more. State plainly what
  remains prose.
- **Migration.** How existing graphs read under the change:
  `whole/compat.py` migration, `whole diff` plan, deprecation
  registry entry if anything is renamed or removed, and what an
  author with a broken graph sees and does.
- **Examples.** At least one complete program using the feature,
  checked clean, and one refusal example showing the diagnostic an
  author gets when they get it wrong.

## Drawbacks and alternatives

- **Drawbacks.** What this makes worse: grammar surface, checker
  complexity, generated-output size, a new way to be wrong, a
  security boundary moved. Include the cost of teaching it to
  small models (AGENTS.md grows; every rule is authoring load).
- **Alternatives considered.** Including "do nothing" and "express
  it with existing fields", each with the concrete reason it loses.
  If an alternative is nearly as good, say what evidence would
  change the choice.

## Compatibility

- **Semver impact.** Patch, minor or major, per the table in
  [COMPATIBILITY.md](COMPATIBILITY.md). Tightening the checker so a
  previously-clean graph now errors is breaking even if the new
  rule is more correct: new scope rules land as warnings in a minor
  and may only become errors in a major.
- **Schema impact.** Graph JSON changes: optional properties may be
  added in a minor; removing/renaming/narrowing or adding a
  required key is major. The construct enum is closed in 1.x.
- **Golden files.** Which generated outputs change, and the
  regeneration (`tests/golden/regenerate.py`) reviewers will inspect
  like code. A golden change in a patch must be a documented bug
  fix.
- **Deprecation path.** If anything is removed: registry entry
  (`surface`, `since`, `remove_in` as a later major, `replacement`),
  at least one full minor cycle of warnings, identical behaviour
  until removal.
- **CLI/API/MCP impact.** Command names, flags, exit codes, JSON
  keys, tool names and argument names are stable in 1.x; additions
  are minor, removals follow deprecation.

## Security and honest limits

What this proposal does to the boundaries in
[SECURITY-MODEL.md](SECURITY-MODEL.md): new authority granted, new
input trusted, new key material, new sandbox surface, or a limit
that moves. If it touches money, identity, sync, registry or
generated code, say how consent, audit and refusal behave. State
what the feature does *not* do, in the same direct style as the
rest of the docs; an RFC that oversells its enforcement will be
sent back.

## Testing and documentation

The tests that prove it (checker, simulator, runtime, generator,
golden, docs samples), the benchmark or quality-gate impact
(`whole quality --strict`, `whole benchmark-guard`), and the docs
that land with the implementation, never after: AGENTS.md,
REFERENCE.md (the `W`-code table is generated from the checker;
add the repair entry in `whole/docs_site.py`), cookbook or tutorial
if authors need a recipe, CHANGELOG.md with honest limits.

## Unresolved questions

Stated as `unknown`s, not hidden: the exact question, what it
blocks, and the safe default that ships meanwhile. An RFC with no
unresolved questions on a language change is usually an RFC that
has not been reviewed yet; an RFC whose unresolved questions block
the whole design should be postponed, not accepted on hope.

## Decision record

Filled in when the decision is made, in the RFC file itself, so the
reasoning survives the PR thread:

- **Outcome:** Accepted / Rejected / Postponed, with date.
- **Decided by:** maintainer consensus or BDFL, per GOVERNANCE.md.
- **Reasons:** the evidence that carried it, and the strongest
  objection that was answered or accepted as a cost.
- **Implementation:** links to the PRs that landed it, or the
  conditions under which a postponed RFC should be reopened.

---

## Flow, briefly

Discussion on the RFC PR, then a maintainer/BDFL decision recorded
in the PR and in the RFC's decision record (accept, reject or
postpone, with reasons). Implementation PRs reference the RFC; docs,
tests and golden regeneration land with the implementation, never
after. Security fixes may merge and release without public
discussion first and are disclosed after the fix ships
([SECURITY.md](../SECURITY.md)); if a security fix changes the
language, the RFC follows immediately after disclosure.
