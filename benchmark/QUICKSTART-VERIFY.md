# Quickstart verification (clean copy)

`docs/QUICKSTART.md` was verified by following it exactly — same
commands, same order — from a clean copy of the tree, not from the
working checkout. This file is the record; re-run it whenever the
quickstart, the CLI surface, or the clinic/broken examples change.

## Method

- Date: 2026-12-31 02:07 UTC. Machine: Linux 7.0.0-58-generic
  x86_64, Python 3.12.3, Node v24.22.1, gcc 13.3.0.
- Copy: the working tree copied to `/tmp/whole-quickstart-clean`
  (7.2 MB) excluding top-level `dist/`, `release/`, every
  `__pycache__/`, and `.git/`. Nothing was installed; no network
  was used. (A nested `benchmark/authoring-round2/.../dist`
  fixture directory is content, not build output, and was copied.)
- Timings are single-run wall clock on that machine, first run in
  the clean copy (so they include bytecode compilation). They are
  honest observations, not benchmarks: expect variance, and much
  slower numbers on weaker hardware. The point is the order of
  magnitude — seconds, not minutes.

## Exact commands and results

| # | Command (exactly as in QUICKSTART.md) | Exit | Wall | Result |
|---|---|---:|---:|---|
| 1 | `python3 --version` | 0 | 0.00s | `Python 3.12.3` |
| 2 | `python3 scripts/dev_setup.py` | 0 | 0.43s | All five checks `[PASS]` (python, node, gcc, smoke-check 0 errors/1 warning, smoke-simulate 24/24), ending `Result: PASS` |
| 3 | `python3 -m whole --version` | 0 | 0.06s | `whole 1.0.0-rc3` |
| 4 | `python3 -m whole check examples/clinic.whole` | 0 | 0.10s | 1 diagnostic: `W007` warning (open unknown `ReminderChannel`); stderr summary `0 error(s), 1 warning(s)` |
| 5 | `python3 -m whole simulate examples/clinic.whole` | 0 | 0.10s | JSON scenario list, 24/24 `"passed": true` |
| 6 | `python3 -m whole check examples/broken.whole; echo "exit: $?"` | 1 (from `check`) | 0.09s | 9 diagnostics: 8 errors (`W001, W002, W003, W003, W006, W004, W005, W008`) + 1 warning (`W009`); stderr `8 error(s), 1 warning(s)` |
| 7 | `python3 -m whole build examples/clinic.whole --out /tmp/whole-quickstart-clinic` | 0 | 0.32s | `Built /tmp/whole-quickstart-clinic/ (...) from 18 graph nodes; 105449 bytes (25224 gzip), mode=external.` plus the same W007 warning on stderr |
| 8 | `ls /tmp/whole-quickstart-clinic` | 0 | 0.00s | Exactly six files: `app.css`, `app.js`, `asset-manifest.json`, `graph.json`, `index.html`, `manifests.json` |
| 9 | `python3 -m unittest tests.test_checker tests.test_rc4_contributor` | 0 | 0.42s | `Ran 45 tests in 0.300s` … `OK` |

Total wall time for steps 1–9: about 1.5 seconds of command time.
Reading the page and looking at the output is the rest of the
"about five minutes" the quickstart promises.

## What this does not prove

- It does not run the full test suite (the quickstart names it as
  the pre-PR gate; this record covers the targeted subset the
  quickstart tells a newcomer to run).
- It does not open the generated `index.html` in a browser; the
  build output was verified as files, and generated-app behaviour
  is covered by the test suite's own harnesses.
- One machine, one Python version. CI covers Python 3.11–3.13
  (`.github/workflows/ci.yml`); the 3.10 floor in `pyproject.toml`
  was not exercised here.
