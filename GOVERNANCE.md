# Governance

Whole is young. This document describes how decisions are made now,
and how that changes as contributors arrive. It is deliberately
simple; process should grow only when the community needs it.

## Roles

### Benevolent Dictator for Life (BDFL) — initially

**Daniel Innocent** (founder; HeyTek Global Limited) is the BDFL:
final say on the language design, the roadmap, releases, licensing,
and the project name. In practice the BDFL should rarely need to
overrule anyone — the checker rules, RFCs, and honest-limits culture
exist so most decisions make themselves — but when a decision is
stuck or existential (licence, name, breaking language change), the
BDFL decides and records why.

The BDFL role is a starting point, not a permanent constitution. As
maintainers (below) take real ownership of areas, decision rights
move with the work, and this document gets updated to match reality.

### Maintainers

Maintainers review and merge pull requests, triage issues, shepherd
RFCs, and cut releases in their areas. The path to maintainer:

1. **Contributor** — merged PRs, helpful reviews, good issue reports.
2. **Trusted contributor** — a track record in an area (checker,
   runtime, generator, docs, registry); invited to review PRs there.
3. **Maintainer** — nominated by an existing maintainer (or the
   BDFL), confirmed by the BDFL while the project is small. A
   maintainer needs: sustained quality contributions, sound
   judgement on refusals/diagnostics (the heart of Whole), and
   agreement to the Code of Conduct and security process.

Maintainers are listed in this file once appointed. Until then, the
BDFL is the sole maintainer — which is also why response times are
best-effort, not an SLA.

### Contributors

Anyone who opens an issue or PR. Contributions are inbound =
outbound under Apache-2.0, no CLA (see `LICENSING.md`); DCO sign-off
is recommended and may become required at first public release.

## Decision-making

- **Ordinary changes** (bug fixes, docs, tests, performance,
  non-language features): PR + maintainer review. Lazy consensus —
  if no maintainer objects within a reasonable window, it merges.
- **Language changes** (below): RFC process.
- **Licence, name/trademark, governance, Code of Conduct changes:**
  BDFL decision, announced with reasoning before taking effect.
  Licence changes never apply retroactively to released versions.
- **Security fixes:** maintainers may merge and release without
  public discussion first; disclose after the fix ships
  (`SECURITY.md`).

Disagreements are settled by evidence where possible: a failing
test, a benchmark, a checker diagnostic, a worked example. "The
compiler refuses fragments" is the tiebreaker for design taste —
when in doubt, refuse and explain, do not guess.

## RFC process for language changes

Anything that changes what `.whole` authors write or what the
toolchain guarantees needs an RFC before implementation:

- new/removed constructs, fields, types, or effect verbs;
- new, changed, or removed checker rules (W-codes) or diagnostic
  shape;
- changes to generated output shape, graph JSON schema, or
  compatibility promises (`docs/COMPATIBILITY.md`);
- new runtime dependencies (zero-dep is a guarantee, not a habit);
- registry contract or module-format changes.

An RFC is a Markdown file proposed by PR, living in `docs/rfcs/`
as `NNNN-short-title.md` (template: `docs/RFC-TEMPLATE.md`;
first RFC: `docs/rfcs/0001-schema-1.0.md`)
containing:

1. **Summary** — one paragraph.
2. **Motivation** — the product scope that cannot be expressed or
   enforced today, with a concrete `.whole` example.
3. **Design** — syntax/fields, checker rules with proposed W-codes,
   diagnostic `{code, severity, node, line, message, impact,
   repair}` wording, simulator/runtime/generated-app enforcement,
   and migration for existing graphs.
4. **Drawbacks and alternatives** — including "do nothing" and
   "express it with existing fields".
5. **Compatibility** — semver impact, golden-file impact, deprecation
   path if anything is removed.
6. **Unresolved questions** — stated as `unknown`s, not hidden.

Flow: discussion on the RFC PR → maintainer/BDFL decision recorded
in the PR (accept / reject / postpone, with reasons) → implementation
PRs referencing the RFC → docs (`AGENTS.md`, `docs/REFERENCE.md`),
tests, and golden regeneration land with the implementation, never
after. Small fixes that restore documented behaviour do not need an
RFC; when unsure, ask in an issue first.

## Release process

1. **Versioning:** semantic versioning for the toolchain. Pre-1.0,
   minor releases may break; from 1.0.0, breaking language or
   generated-output changes require a major bump and a migration
   note (`docs/COMPATIBILITY.md`). Graph format version is tracked
   separately in the schema.
2. **Changelog:** every release updates `CHANGELOG.md` with what
   changed, honest limits, and any golden/diagnostic changes.
3. **Gates, all green before tagging:**
   `python3 -m unittest discover -s tests`,
   `python3 tests/golden/regenerate.py --check`,
   `python3 -m whole scan-secrets .` (zero findings),
   `python3 -m whole quality --strict`,
   `python3 -m whole benchmark-guard`,
   examples check + simulate clean.
4. **Bundle:** `python3 -m whole release <version> --out release`
   produces the deterministic tarball + SHA256SUMS + SBOM +
   manifest; verify with `whole release-verify`. Generated trees
   (`dist/`, `docs-site/`) are rebuilt, never hand-edited.
5. **Publish:** tag, publish the bundle and checksums, update
   `SECURITY.md` supported versions, announce with honest limits
   up front. (Repository, package index, and announcement channels
   are TBD by Daniel at first public release — see
   `OPEN-SOURCE-AUDIT.md`.)

## Amending this document

Governance changes follow the decision rules above: BDFL-approved,
announced with reasoning, and recorded here. As the maintainer team
grows, expect this file to gain a maintainer list, area ownership,
and eventually a steering model — written down when it becomes
true, not before.
