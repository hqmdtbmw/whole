<!--
Thanks for contributing to Whole. Language-visible changes need an
RFC first (GOVERNANCE.md). Contributions are Apache-2.0,
inbound = outbound, no CLA (LICENSING.md). Please sign off commits
with `git commit -s` (DCO).
-->

## What changed

<!-- One or two sentences. Link the issue or RFC this implements. -->

## Why

<!-- The product scope, bug, or honest limit behind this change. -->

## How I tested it

<!-- Exact commands and results. At minimum the full suite: -->

```bash
python3 -m unittest discover -s tests
python3 tests/golden/regenerate.py --check
python3 -m whole scan-secrets .
```

## Checklist

- [ ] Full test suite passes; new behaviour (including refusal
      paths) has tests that fail without this change
- [ ] Zero new runtime dependencies (stdlib only), or an accepted
      RFC says otherwise
- [ ] Diagnostics, if touched, keep the exact shape
      `{code, severity, node, line, message, impact, repair}`;
      new W-codes are the next free number, never reused
- [ ] `AGENTS.md` rule table / `docs/REFERENCE.md` updated if
      language or checker behaviour changed
- [ ] Golden hashes regenerated with
      `python3 tests/golden/regenerate.py` if generated output
      changed (never hand-edited), and the diff is explained above
- [ ] Deterministic output preserved (no timestamps, absolute
      paths, or hash-order leakage in generated files)
- [ ] Honest limits updated where this change discovers or alters
      a limitation; no claim of enforcement that does not exist
- [ ] No generated trees (`dist/`, `release/`, `docs-site/`),
      databases, keys, or secrets committed; `scan-secrets` clean
- [ ] Commits signed off (`git commit -s`)

## Honest limits / follow-ups

<!-- What this does not do, what remains prose-only, what you are
     unsure about. "None" is a valid answer if true. -->
