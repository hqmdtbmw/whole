# Quickstart: first contribution in about five minutes

Whole is pure Python 3 (3.10+) standard library. There is nothing to
install, no virtualenv to create, and no account to sign up for. If
you have a checkout and Python, you have the whole toolchain.

Every command below was run exactly as written from a clean copy of
the tree (no `dist/`, no `release/`, no caches) and the results
recorded in `benchmark/QUICKSTART-VERIFY.md`. If your output differs
in substance — not just timings or versions — that is a bug worth
reporting.

## 1. Check your machine (installs nothing)

From the repository root:

```bash
python3 --version
python3 scripts/dev_setup.py
```

Expect `Python 3.10` or newer, then a structured report ending in
`Result: PASS`. The script checks your Python version, reports
whether the optional tools (Node, gcc — only some test lanes need
them) are present, and smoke-tests the toolchain by checking and
simulating `examples/clinic.whole`. It installs nothing and touches
no network. Add `--json` if you want the same report as JSON.

## 2. Check a whole product

```bash
python3 -m whole --version
python3 -m whole check examples/clinic.whole
```

`check` prints diagnostics as JSON on stdout and a summary on
stderr. For clinic, expect exit code 0 and exactly one warning:
`W007`, an open unknown (SMS, WhatsApp, or a printed slip for
reminders?). A warning is an unmade decision made visible, not a
failure; errors are what block a build. Zero errors means the
declared scope is complete and consistent.

## 3. Simulate it

```bash
python3 -m whole simulate examples/clinic.whole
```

Expect a JSON list of scenarios, every one `"passed": true`
(24/24 at the time of writing). The simulator exercises the
declared operations and guards on synthetic records — including the
refusals, like double-booking a doctor — before any app exists.

## 4. Watch it refuse a fragment

This is the point of the language, so see it early:

```bash
python3 -m whole check examples/broken.whole; echo "exit: $?"
```

Expect exit 1 and a list of errors (8 at the time of writing), each
with a `code`, a plain-language `message`, the `impact`, and the
exact `repair`. Whole does not guess missing scope; it names it.
Fixing a graph is applying repairs until errors reach zero — try
editing a copy of `broken.whole` if you want the feel of it.

## 5. Build the app

```bash
python3 -m whole build examples/clinic.whole --out /tmp/whole-quickstart-clinic
ls /tmp/whole-quickstart-clinic
```

Expect a `Built ... from 18 graph nodes` line and six files:
`index.html`, `app.css`, `app.js`, `manifests.json`, `graph.json`,
`asset-manifest.json`. Open `index.html` in a browser to use the
generated clinic app; it runs from the files alone.

## 6. Run a targeted test subset

The full suite is the pre-PR gate (`CONTRIBUTING.md`), but for a
first look, run the checker tests plus the contributor-experience
tests that guard this page:

```bash
python3 -m unittest tests.test_checker tests.test_rc4_contributor
```

Expect `OK`. Then, before opening a PR, the full suite:

```bash
python3 -m unittest discover -s tests
```

## Where to go next

- `examples/README.md` — every example, what it proves, and its
  measured node/operation counts.
- `docs/TUTORIAL.md` — build your own product from an empty file.
- `AGENTS.md` — the authoring guide (also what AI agents read).
- `.github/GOOD_FIRST_ISSUES.md` — concrete first contributions,
  each grounded in a gap the repo documents about itself.
- `CONTRIBUTING.md` — the rules that make Whole Whole: refuse
  fragments, structured diagnostics, zero dependencies, honest
  limits.
