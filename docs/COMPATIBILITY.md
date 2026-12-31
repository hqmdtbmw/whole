# Compatibility policy (Whole 1.x)

Whole 1.0 freezes three surfaces: the graph schema, the CLI, and the
agent/Python APIs. This document is the promise that goes with the
freeze: what may change in a patch, a minor and a major release, how
deprecations work, and how pre-1.0 graphs keep reading. The mechanism
is `whole/compat.py` (stdlib only); this file is the policy it
enforces.

## Versions

- The toolchain version is semantic: `MAJOR.MINOR.PATCH`
  (`whole --version`).
- The graph schema version is separate and frozen at **`1.0`** for
  the whole 1.x line (`whole.compat.SCHEMA_VERSION`,
  `schema/whole-graph.schema.json`, `$id`
  `urn:whole:graph-schema:1.0`).
- Pre-1.0 graphs carry no `schema_version` and either no `version`
  field or the legacy wire value `"0.1"` that the parser still emits.
  Both shapes read forever within 1.x.

## Graph schema freeze

`schema/whole-graph.schema.json` is the frozen contract for the
canonical graph JSON. Within 1.x:

- `schema_version`, when present, is the const `"1.0"` and is
  authoritative. Its **absence** means a pre-1.0 graph and must be
  accepted; it is therefore not a required key.
- The legacy wire field `version` stays pinned at `"0.1"` for the
  whole 1.x line, so consumers written before 1.0 keep reading
  migrated graphs. New readers key off `schema_version` first.
- `required` stays `["version", "nodes"]`; node `required` stays
  `["id", "kind", "name", "extends", "fields", "line"]`.
- The construct (`kind`) enum is closed in 1.x. New constructs are a
  major-release change, because a 1.x reader cannot scope-check a
  construct it has never heard of.
- The schema may only **gain optional properties** in a minor
  release. Removing or renaming a property, narrowing a type or
  pattern, or adding a required key is a major change. (The 1.0
  freeze itself only loosened one thing: the node `id` pattern now
  covers the `view`/`algorithm`/`notification`/`subscription`/`clock`
  kinds that the enum already allowed.)
- Unknown optional keys in a graph are preserved by migration and
  ignored by 1.x readers, with a `COMPAT020`/`COMPAT026` warning from
  `validate_compatibility`. That is what makes 1.x minor additions
  safe to carry through an older 1.x toolchain.
- A graph declaring a future major schema (for example `2.0`) is
  refused with a structured `COMPAT012` error, never read on a guess.

### Migrating a graph

```python
from whole.compat import detect_version, migrate_graph, validate_compatibility

detect_version(graph)            # "0.1" for pre-1.0, "1.0" after migration
validate_compatibility(graph)    # [] when current; warnings/errors otherwise
migrated = migrate_graph(graph)  # new dict; input never mutated; idempotent
```

`detect_version` also accepts graph JSON text and `.whole` source
(source may declare `# whole-schema: 1.0` as a comment pragma; no
pragma means pre-1.0). `migrate_graph` adds `schema_version: "1.0"`,
keeps `version: "0.1"`, and normalises the known legacy shapes:
missing `extends`/`fields`/`line`/`id` are derived, the `inputs`/
`outputs` field aliases fold to `input`/`output`, scalar values for
list fields are wrapped, and non-string scalars render as their
Whole text form. It refuses, with diagnostics, anything it would
have to guess: unknown kinds, nodes with no derivable identity, and
unsupported schema majors. Downgrades are not offered.

## Semantic versioning rules

| Change | Patch | Minor | Major |
|---|---|---|---|
| Bug fix that makes output match the documented contract | yes | | |
| New CLI command, flag, MCP tool, or optional argument | | yes | |
| New optional graph/schema property; new checker warning | | yes | |
| New construct kind; new required field | | | yes |
| Removing/renaming a command, flag, tool, API name or field | | | yes (after deprecation) |
| Changing a diagnostic code's meaning, or an exit code | | | yes |
| Changing generated output for the same graph (see golden files) | only as a documented bug fix | yes, with regenerated golden hashes | yes |
| Tightening the checker so a previously-clean graph now errors | | | yes |

A checker change that turns a warning into an error, or adds an
error for a shape 1.x accepted, is breaking even if the new rule is
"more correct". New scope rules land as warnings in a minor and may
only become errors in a major.

## CLI compatibility

Stable in 1.x: command names (`check`, `graph`, `simulate`,
`build`, `native`, `serve`, `mcp`, `visual`, `eject`, `import`,
`sync`, `registry-list`, `registry-verify`, `registry-publish`,
`registry-install`, `fmt`, `lsp`, `diff`, `resolve`, `doctor`,
`--version`, and the rest of the `whole --help` surface), their
flags, exit codes (0 success, 1 refusal/failure), and the keys of
JSON printed to stdout. Human-readable stderr text may be reworded
in a minor; scripts must key off exit codes and JSON, not prose.
Additions (new commands, new flags, new JSON keys) are minor.
Removals and renames follow the deprecation policy below. Legacy
flags such as `--single-file`, `--allow-body-tokens` and
`--allow-test-authenticator` keep working throughout 1.x; retiring
one starts with a registry entry, not a silent removal.

## Python API compatibility

Stable in 1.x (import path, name, call shape, return shape):

- `whole.parser.parse(source)`, `by_kind`, `by_name`, `KINDS`,
  `ParseError.diagnostic()`
- `whole.checker.check(graph)`, `errors(diagnostics)` and the
  diagnostic dict shape `{code, severity, node, line, message,
  impact, repair}`; diagnostic codes keep their meaning
- `whole.generator.web_app(graph)`, `manifests(graph)`
- `whole.simulator.simulate(graph)`
- `whole.compat` in full: `SCHEMA_VERSION`, `detect_version`,
  `migrate_graph`, `validate_compatibility`, `compatibility_report`,
  `is_compatible`, `assert_compatible`, `CompatError`, the
  deprecation registry (`register_deprecated`, `check_deprecated`,
  `deprecated`, `DEPRECATIONS`) and `WholeDeprecationWarning`

Everything else under `whole/` is internal and may change in a
minor release. If you depend on an internal name, say so in an issue
before it moves; promoting a name to this list is a minor change.

## MCP compatibility

Stable in 1.x: the tool names (`whole_author_guide`,
`whole_read_graph`, `whole_check`, `whole_diagnostics`,
`whole_propose_patch`, `whole_apply_patch`, `whole_simulate`,
`whole_build`, `whole_views`, `whole_algorithm`), their argument
names, and the keys of their JSON results. New tools and new
optional arguments are minor additions. The protocol version
(`2024-11-05`) changes only when the MCP specification requires it,
and then additively where the spec allows. Renaming or removing a
tool follows the deprecation policy: the old name keeps dispatching,
with a deprecation diagnostic, until the next major.

## Deprecation policy

Nothing is deprecated by announcement alone; a name is deprecated
when it is registered in `whole/compat.py`'s registry with all of:

- `surface`: `"cli"`, `"api"` or `"mcp"` -- where users touch it;
- `since`: the minor release that announces the deprecation;
- `remove_in`: the earliest release that may remove it, which must
  be a later **major** release;
- `replacement`: the name to use instead, or an explicit `None`
  when there is none (the diagnostic then says so plainly).

```python
from whole.compat import register_deprecated, check_deprecated

register_deprecated("--old-flag", surface="cli", since="1.2.0",
                    remove_in="2.0.0", replacement="--new-flag")
diag = check_deprecated("--old-flag", surface="cli")
# emits DeprecationWarning; diag is the structured diagnostic:
# {"code": "DEP001", "severity": "warning", "surface": "cli",
#  "name": "--old-flag", "since": "1.2.0", "remove_in": "2.0.0",
#  "replacement": "--new-flag", "message": ..., "impact": [...],
#  "repair": "Use --new-flag instead."}
```

Rules:

1. Deprecate in a minor, remove no earlier than the next major, and
   give at least one full minor cycle of warnings.
2. Every use of a deprecated name warns (`DeprecationWarning`) and
   produces the structured diagnostic above; once the running
   version reaches `remove_in` the diagnostic severity becomes
   `error` (`DEP002`) so release tooling can refuse to ship it.
3. The deprecated name keeps working, identically, until removal.
   Behaviour changes are not deprecations; they are breaking changes.
4. Python API names use the `@deprecated(...)` decorator from
   `whole.compat`, which registers the name and warns on each call.
5. The registry starts empty at 1.0: nothing is deprecated, and
   every pre-1.0 name that shipped keeps working in 1.x.

Integration note: the registry is deliberately not yet called from
`whole/cli.py` / `whole/mcp_server.py`. Wiring it is one
`check_deprecated(name, surface=...)` call at each dispatch site,
plus surfacing the returned diagnostic; until a first deprecation is
registered there is nothing to warn about.

## Golden generated output

Generated output for the 8 clean examples is pinned by SHA-256 in
`tests/golden/manifest.json` (web app + manifests, plus the example
source hash) and asserted by `tests/test_v10_compat.py`. Generation
is deterministic, so a mismatch is a real change, not noise. After
an intentional example or generator change -- including the crownry
example or generator seeding changing in another lane -- regenerate
and review the diff like code:

```bash
python3 tests/golden/regenerate.py          # rewrite manifest.json
python3 tests/golden/regenerate.py --check  # verify only
```

Never hand-edit the hashes. A golden change in a patch release must
be a documented bug fix; otherwise it waits for a minor.
