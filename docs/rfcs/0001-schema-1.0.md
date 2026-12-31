# RFC 0001: Ratify graph schema 1.0 as-is

- **Status:** Accepted (ratification; no schema change)
- **Author(s):** Whole contributors
- **Created:** 2026-12-31
- **Discussion:** the 1.0.0 release-candidate line; policy text in
  [COMPATIBILITY.md](../COMPATIBILITY.md), mechanism in
  `whole/compat.py`
- **Decision:** see *Decision record* below

## Summary

The canonical graph JSON schema is ratified at version `1.0`
exactly as it shipped in the release-candidate line
(`schema/whole-graph.schema.json`, `$id`
`urn:whole:graph-schema:1.0`, `whole.compat.SCHEMA_VERSION`). This
RFC changes nothing in the schema, the parser, the checker or any
lowering. It exists so the freeze is a recorded decision with
reasons, made through the same process future language changes
must use ([RFC template](../RFC-TEMPLATE.md),
[GOVERNANCE.md](../../GOVERNANCE.md)), instead of an accident of
whatever the code happened to emit when 1.0 was declared.

## Motivation

Whole's promise to authors, agents and downstream tools is that one
graph is the whole product and every surface lowers from it. That
promise is only as stable as the graph format: generated apps,
manifests, registry fragments, sync envelopes, interchange exports,
golden files and third-party readers all key off the canonical
graph JSON. Pre-1.0, the format could move whenever a lane needed
it to, and it did: constructs were added (`view`, `algorithm`,
`notification`, `subscription`, `clock`), field aliases appeared
(`inputs`/`outputs`), and the wire carried only a legacy
`version: "0.1"` with no authoritative schema marker.

At 1.0 that freedom ends, deliberately. Without a ratified freeze,
every future change is an argument about whether it is breaking;
with one, the argument is settled in advance by
[COMPATIBILITY.md](../COMPATIBILITY.md) and this record: what may
change in a patch, a minor and a major, how deprecations work, and
how pre-1.0 graphs keep reading for the whole 1.x line. The
alternative (keep the format informal and version the toolchain
only) would make the graph a private implementation detail, which
contradicts the interchange and agent-tooling surfaces built on it.

## Design

The schema as ratified, with no changes:

- **Identity.** `schema_version`, when present, is the const
  `"1.0"` and is authoritative. Its absence means a pre-1.0 graph
  and must be accepted; it is therefore not a required key. The
  legacy wire field `version` stays pinned at `"0.1"` for the whole
  1.x line so consumers written before 1.0 keep reading migrated
  graphs. New readers key off `schema_version` first. Source may
  declare `# whole-schema: 1.0` as a comment pragma; no pragma
  means pre-1.0.
- **Shape.** Top-level `required` is `["version", "nodes"]`; node
  `required` is `["id", "kind", "name", "extends", "fields",
  "line"]`. Node ids are `kind:Name`; the id pattern covers every
  kind in the enum, including the v0.7/v0.8 additions (the freeze
  loosened exactly this one pattern, and nothing else).
- **Closed construct enum.** `kind` is one of `product`, `actor`,
  `entity`, `operation`, `journey`, `surface`, `design`, `policy`,
  `workflow`, `integration`, `consent`, `budget`, `unknown`,
  `logic`, `view`, `algorithm`, `notification`, `subscription`,
  `clock`. A 1.x reader cannot scope-check a construct it has
  never heard of, so new constructs are a major-release change.
  New capability inside 1.x reuses existing constructs, as Whole
  Systems does with `logic` nodes carrying `system_role:`.
- **Additive-only minors.** Within 1.x the schema may only gain
  optional properties in a minor release. Removing or renaming a
  property, narrowing a type or pattern, or adding a required key
  is a major change. Unknown optional keys are preserved by
  migration and ignored by 1.x readers, with a
  `COMPAT020`/`COMPAT026` warning from `validate_compatibility`;
  that is what makes minor additions safe to carry through an
  older 1.x toolchain.
- **Refusal over guessing.** A graph declaring a future major
  schema (for example `2.0`) is refused with a structured
  `COMPAT012` error, never read on a guess. Migration
  (`whole.compat.migrate_graph`) is idempotent, never mutates its
  input, normalises the known legacy shapes (derived
  `extends`/`fields`/`line`/`id`, `inputs`/`outputs` aliases folded
  to `input`/`output`, scalar values for list fields wrapped,
  non-string scalars rendered as their Whole text form), and
  refuses anything it would have to guess: unknown kinds, nodes
  with no derivable identity, unsupported schema majors.
  Downgrades are not offered.
- **Checker tightening is breaking.** A checker change that turns
  a warning into an error, or errors on a shape 1.x accepted, is a
  major change even if the new rule is more correct. New scope
  rules land as warnings in a minor and may only become errors in
  a major. Diagnostic codes keep their meaning; the diagnostic
  shape `{code, severity, node, line, message, impact, repair}`
  is stable in 1.x.
- **Deprecations.** Nothing is deprecated by announcement alone. A
  name is deprecated when registered in `whole/compat.py` with
  `surface`, `since`, `remove_in` (a later major) and
  `replacement`; every use warns with a structured diagnostic, the
  name keeps working identically until removal, and at
  `remove_in` the diagnostic becomes an error (`DEP002`). The
  registry starts empty at 1.0: every pre-1.0 name that shipped
  keeps working in 1.x.

The toolchain version (semantic, `whole --version`) and the graph
schema version are tracked separately; this RFC freezes the
second, not the first. CLI command names, flags, exit codes and
stdout JSON keys, the stable Python API surface, and the MCP tool
names/arguments/result keys are frozen alongside it, as listed in
[COMPATIBILITY.md](../COMPATIBILITY.md).

## Drawbacks and alternatives

- **Drawback: the legacy wart is permanent in 1.x.** Carrying both
  `version: "0.1"` and `schema_version: "1.0"` is ugly, and every
  new reader must learn which one is authoritative. Accepted,
  because breaking pre-1.0 readers to tidy a field name is exactly
  the kind of change a freeze exists to prevent. A 2.0 schema may
  drop it.
- **Drawback: no new constructs until 2.0.** Genuinely new product
  shapes must be expressed with existing kinds and fields, or wait.
  Accepted, with the Whole Systems precedent showing the pressure
  valve: declared fields on existing constructs plus a validation
  pass (`SYS0xx`) can carry a whole edition without touching the
  enum.
- **Alternative: freeze at a cleaned-up schema instead of as-is.**
  Rejected. A cleanup at the freeze boundary would invalidate
  every graph, golden file and registry fragment produced during
  the release candidates, for cosmetic gain, and would teach
  authors that "frozen" means "frozen after one more edit".
- **Alternative: no schema version, toolchain semver only.**
  Rejected. Graphs outlive toolchains (registry fragments, sync
  envelopes, exported manifests, archived products); readers need
  to know what they are holding without guessing from a release
  number.
- **Alternative: do nothing and let the format drift.** Rejected.
  Drift is how a whole-product contract becomes a fragment again,
  one unrecorded field at a time.

## Compatibility

- **Semver impact:** none. This RFC ratifies the shipped schema;
  it is the baseline future changes are measured against.
- **Schema impact:** none. `schema/whole-graph.schema.json` is
  unchanged by this RFC.
- **Golden files:** unchanged. Generated output for the clean
  examples stays pinned by SHA-256 in `tests/golden/manifest.json`;
  regeneration remains an intentional, reviewed act.
- **Deprecation path:** the registry starts empty; the policy in
  [COMPATIBILITY.md](../COMPATIBILITY.md) governs the first entry.
  One integration note is recorded there honestly: the registry is
  not yet called from `whole/cli.py` / `whole/mcp_server.py`, and
  wiring it is one `check_deprecated` call per dispatch site when
  the first deprecation is registered.
- **CLI/API/MCP impact:** none beyond the freeze already documented
  in [COMPATIBILITY.md](../COMPATIBILITY.md).

## Security and honest limits

A frozen, closed schema is a security control: readers refuse
unknown kinds and future majors instead of improvising, migration
refuses what it would have to guess, and unknown optional keys are
preserved-but-ignored with a warning rather than silently acted
on. The freeze does not make graphs safe by itself: scope safety
(money/consent, actors, invariants) is the checker's job, runtime
safety is the runtime's, and both keep their documented limits in
[SECURITY-MODEL.md](../SECURITY-MODEL.md). Ratifying the schema
also does not ratify any claim beyond it: native binaries, real
payments and the small-model benchmark remain exactly as proven
or unproven as their own documents state.

## Testing and documentation

Already in place and unchanged by this RFC: `whole/compat.py`
(detect, migrate, validate, deprecation registry) with its tests,
`tests/test_v10_compat.py` asserting golden generated output, the
docs-drift tests keeping REFERENCE.md's diagnostic table generated
from the checker, and [COMPATIBILITY.md](../COMPATIBILITY.md) as
the policy text this RFC ratifies. Future schema changes cite this
RFC, state their semver class against it, and land with migration,
tests, golden regeneration and changelog entry together.

## Unresolved questions

- **Project name.** Whole is a codename; the final name is the
  BDFL's decision at public launch. It blocks nothing in the
  schema: the `$id` URN and `schema_version` value do not change
  if the name does, and renaming either would itself be a major
  change under this RFC.
- **First deprecation wiring.** The deprecation registry is not yet
  called from CLI/MCP dispatch. Safe default: nothing is
  deprecated, so there is nothing to warn about; wiring lands with
  the first registered deprecation, in a minor release.
- **Schema 2.0 contents.** Deliberately unscoped. Safe default:
  1.x additive-only rules hold until a 2.0 RFC argues otherwise
  with evidence.

## Decision record

- **Outcome:** Accepted as a ratification, 2026-12-31, for the
  1.0.0 release-candidate line: graph schema `1.0` is frozen as
  shipped, under the compatibility policy in
  [COMPATIBILITY.md](../COMPATIBILITY.md).
- **Decided by:** the release process in
  [GOVERNANCE.md](../../GOVERNANCE.md); final say on breaking
  language changes rests with the BDFL, and no breaking change is
  made here.
- **Reasons:** downstream surfaces (generated apps, registry,
  sync, interchange, agent tools, golden files) need a stable
  contract more than the format needs tidying; the additive-only
  minor rule plus the closed construct enum give 1.x room to grow
  without breaking readers; refusal-over-guessing keeps the
  freeze honest at the edges.
- **Implementation:** already landed before this record
  (`schema/whole-graph.schema.json`, `whole/compat.py`,
  `docs/COMPATIBILITY.md`, golden pinning). This RFC is the
  decision record for that work, and the template example for the
  next change that needs one.
