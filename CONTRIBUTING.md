# Contributing to Whole

Whole is a whole-product graph language for AI agents: one `.whole`
file declares the entire product, and the compiler refuses fragments.
Contributions that keep that promise — complete scope, honest
diagnostics, zero dependencies — are welcome.

By contributing you agree your contribution is licensed under the
Apache License, Version 2.0 (inbound = outbound; see `LICENSING.md`).
There is no CLA. A Developer Certificate of Origin (DCO) sign-off
is requested on every commit: use `git commit -s`, which adds a
`Signed-off-by: Your Name <your@email>` line certifying you have
the right to submit the work under Apache-2.0 (see `LICENSING.md`,
which recommends adopting the DCO at first public release; it may
become a hard requirement for merging, so sign off from your first
commit).

## Setup: zero dependencies

Whole is pure Python 3 (3.10+) standard library. There is nothing to
install and no virtualenv is required:

```bash
git clone https://github.com/hqmdtbmw/whole.git
cd whole
python3 -m whole --version
python3 -m whole check examples/barbershop.whole
python3 -m whole simulate examples/clinic.whole
```

Optional: `pip install -e .` gives you the `whole` CLI entry point.
Do not add runtime dependencies. A change that needs a third-party
package needs an RFC first (see `GOVERNANCE.md`) — zero-dep is a
feature: anyone, any model, any machine can run the whole toolchain.

## Running the tests

```bash
python3 -m unittest discover -s tests          # full suite
python3 -m unittest tests.test_checker         # one module
python3 tests/golden/regenerate.py --check     # golden hashes only
python3 -m whole scan-secrets .                # credential-shaped strings
python3 -m whole quality --strict              # coverage/mutation/drift gate
```

The full suite must pass before you open a PR, and your change needs
tests that fail without it. New checker rules, language constructs,
and runtime behaviour each need direct tests, including the refusal
path — Whole's value is what it refuses, so test the refusal.

## The rules that make Whole Whole

1. **Refuse fragments, never guess.** Missing scope is a diagnostic
   with a repair, not a default. If a decision is genuinely open, it
   belongs in an `unknown` node, not in a silent assumption.
2. **Diagnostics are structured, always.** Every diagnostic is
   exactly this shape (see `whole/checker.py`, `whole/parser.py`):

   ```python
   {
       "code": "W039",          # stable W-code, never reused
       "severity": "error",     # "error" blocks build; "warning" does not
       "node": "entity:Booking",  # kind:Name, or None for syntax errors
       "line": 12,              # 1-based source line, or None
       "message": "...",        # what is wrong, plainly
       "impact": "...",         # why it matters / what breaks
       "repair": "...",         # the exact fix the author should apply
   }
   ```

   A new checker rule gets the next free W-code (W000–W038 are
   taken), a row in the `AGENTS.md` rule table, docs in
   `docs/REFERENCE.md`, and tests for both the error and the
   clean-graph path. Never renumber or reuse a code: agents and
   tooling key repairs off them. `repair` must be actionable by a
   small model without guessing — name the field, the node, and the
   shape of the fix. Placeholder repairs that invite invented scope
   are bugs.
3. **One way to write each thing.** New syntax needs an RFC
   (`GOVERNANCE.md`). Prefer expressing new scope as fields on
   existing constructs over new constructs.
4. **Enforced beats prose.** If the checker accepts a declaration,
   the simulator, runtime, and generated app must enforce it — or
   the docs must say honestly that it is declarative only. Never
   claim enforcement that does not exist.
5. **Deterministic output.** Same graph in, byte-identical build
   out: no wall-clock timestamps, absolute paths, random ids, or
   dict/set hash-order leakage in generated files, SBOMs, or
   release bundles (`whole verify-reproducible` proves it).
6. **Honest limits.** Update the honest-limits documentation in the
   same PR when you discover or change a limitation. Marketing
   claims in code, docs, or benchmarks must match measured reality.
7. **Security defaults.** Tokens header-only, secrets from env or
   0600 files never committed, sandboxed file writes, rate limits
   and secure headers on every server. Run
   `python3 -m whole scan-secrets .` before pushing; it must report
   zero findings. See `SECURITY.md`.

## Golden files

`tests/golden/manifest.json` pins hashes of generated output for the
clean examples. If your change intentionally alters generated
output:

```bash
python3 tests/golden/regenerate.py          # rewrite manifest.json
python3 tests/golden/regenerate.py --check  # verify only
```

Never hand-edit the hashes. Review the regenerated diff like code:
every changed hash should be explainable by your change. A golden
change in a patch release must be a documented bug fix (see
`docs/COMPATIBILITY.md`).

## Examples and registry modules

- New examples must check with 0 errors, pass `simulate`, and pass
  `whole visual` with slop score below the error threshold. Design
  decisions are declared, never defaulted.
- Registry modules (`registry/<name>/`) are graph fragments plus a
  manifest with contracts and provenance. The gate is 0 checker
  errors and a full simulator pass; verify with
  `python3 -m whole registry-verify <name>` before proposing one.

## Commit style

- One logical change per commit; the tree stays green at each commit.
- Subject line: imperative, specific, under ~72 characters, saying
  what changed and why it matters, e.g.
  `Refuse overlapping bookings in sync conflict resolution`.
  Avoid vague subjects (`fix`, `update`, `wip`) and tool-generated
  boilerplate.
- Body (when needed): the problem, the approach, and any honest
  limit or follow-up. Reference the W-code or issue it addresses.
- Sign off with `git commit -s` (DCO requested on every commit;
  see `LICENSING.md`).
- Do not commit generated trees (`dist/`, `release/`, `docs-site/`),
  `__pycache__/`, databases, or keys — `.gitignore` covers these;
  if you had to force-add something, stop and ask in the PR.

## Pull requests

Use the PR template. In short: what changed, why, how you tested it
(exact commands), whether golden hashes or diagnostics changed, and
any honest limit. Small, reviewable PRs merge faster than sweeping
ones. Language-visible changes (syntax, checker rules, generated
output shape, compatibility) need an RFC first — see
`GOVERNANCE.md`.

## Code of conduct

Participation is governed by `CODE_OF_CONDUCT.md`. Be direct, be
kind, critique the work and not the person.
