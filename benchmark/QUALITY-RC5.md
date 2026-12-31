# Whole quality — rc5 lane 6 (money mutation, coverage, docs drift)

Local only, stdlib only, Python 3.12.3. Owned outputs:
`tests/test_rc5_quality.py` (16 tests), `scripts/mutation_rc5_money.py`,
`scripts/coverage_rc5.py`, this file, and one stale-claim fix in
`docs/REFERENCE.md` (§3). No other existing file was edited by this
lane; `AGENTS.md`, README, CHANGELOG, version strings and benchmark
preregistration were deliberately left to the coordinator/authoring
round. The rc5 sources under test (`whole/money.py`,
`whole/payments_adapters.py`, `whole/payments_base.py`,
`whole/ibog_hook.py` and their test files) did not change during the
run, so every number below is from one consistent snapshot.

## 1. Mutation spot-checks on whole/money.py

Method: 28 hand-written single-change mutants
(`scripts/mutation_rc5_money.py`), each an exact string replacement
asserted to match exactly once in `whole/money.py`, applied only
inside a throwaway copy of the tree (real tree never mutated;
`PYTHONDONTWRITEBYTECODE=1`, baseline verified green in the copy
before mutating). A mutant is killed when the suite fails against
it. Reproduce:

```bash
python3 scripts/mutation_rc5_money.py                 # existing tests only
python3 scripts/mutation_rc5_money.py --with-quality  # + new quality tests
```

Score: **16/28 killed by `tests.test_rc5_money` (22 tests) alone;
28/28 with `tests.test_rc5_quality` added.** The 12 survivors were
all boundary cases the attack-scenario tests never reached (zero
amounts, one missing account, partial escrow release, unaccepted
deposit state, …); each is now pinned by a named test in
`TestMutationSurvivors` with a positive control where the boundary
has a legitimate side.

| ID | Mutant | test_rc5_money | + test_rc5_quality |
|---|---|---|---|
| M01 | ledger: drop distinct-account check | **survived** | killed |
| M02 | ledger: balance comparison flipped (!= to ==) | killed | killed |
| M03 | ledger: zero amounts allowed (<=0 to <0) | **survived** | killed |
| M04 | ledger: missing-account check or->and | **survived** | killed |
| M05 | split: largest-remainder leftover off by one | killed | killed |
| M06 | split: largest-remainder order inverted | killed | killed |
| M07 | split: remainder tie-break percent inverted | **survived** | killed |
| M08 | minor_units: bool accepted as amount | killed | killed |
| M09 | minor_units: fractional float truncated | killed | killed |
| M10 | minor_units: negative digit-string rejected | **survived** | killed |
| M11 | escrow: release bound > to >= (full release refused) | killed | killed |
| M12 | escrow: remaining = held + released (sign flip) | **survived** | killed |
| M13 | escrow: release_from membership flipped | killed | killed |
| M14 | escrow: zero release amount allowed | **survived** | killed |
| M15 | split: supplied-part comparison flipped | killed | killed |
| M16 | split: zero total allowed | **survived** | killed |
| M17 | rotation: membership order inverted | killed | killed |
| M18 | rotation: next-recipient search flipped | killed | killed |
| M19 | rotation: void payout consumes the turn | killed | killed |
| M20 | rotation: duplicate-position check dropped | **survived** | killed |
| M21 | rotation: unknown-paid-recipient check dropped | **survived** | killed |
| M22 | deposit: threshold >= weakened to > | killed | killed |
| M23 | deposit: accepted-states filter dropped | **survived** | killed |
| M24 | deposit: zero-amount deposit treated as corrupt | **survived** | killed |
| M25 | checker W041: split sum !=100 weakened to >100 | killed | killed |
| M26 | checker W040: release_from covers-all >= to > | killed | killed |
| M27 | parser: unknown money keys silently accepted | killed | killed |
| M28 | checker W042: order-source exclusivity flipped | killed | killed |

Notes on survivors worth knowing:

- M12 is the sharpest: every existing escrow test released from a
  hold with `released_minor = 0`, where held+released and
  held−released agree. The killing test releases against a partially
  released hold (held 10001, released 4000: 6002 refused naming the
  6001 remaining, 6001 allowed).
- M01: same-account was pinned at checker level (same input named
  twice, W039) but not at enforcement level (two inputs, same value).
- M07: existing largest-remainder cases never tied on remainder with
  different percentages. Pinned: total 2 at 25/75 allocates [0, 2]
  in either declared order.
- M23/M24: deposits in existing tests were always `confirmed` and
  positive; an unaccepted-state deposit counting toward the
  threshold, and a zero-amount record poisoning the sum, were both
  unpinned.

Limits: hand mutants, not an exhaustive mutation tool; they cover
the enforcement comparisons and checker gates of money.py, not every
line (e.g. diagnostic message text, `_find_ref` ambiguity branches).
Killing is by suite failure, including crashes. The generated-JS
mirror of these rules is exercised by test_rc5_money's Node harness
but was not itself mutated.

## 2. Coverage of the rc5 modules under their test files

Method: existing tooling — `whole.quality.measure_coverage`
(`sys.monitoring` LINE events; denominator = executable lines from
code objects, docstrings excluded) — driven by
`scripts/coverage_rc5.py`, one fresh subprocess per measurement so
import-time lines count and nothing is pre-imported. The workload is
exactly the named suites run to completion (a red suite aborts the
measurement); 0 skipped in every run. Note the `whole quality`
gate's own coverage workload measures only its 8 core modules, so it
says nothing about the rc5 modules — hence this script.

| Module | Suite(s) | Covered |
|---|---|---:|
| whole/money.py | test_rc5_money (22 tests) | 451/631 = **71.5%** |
| whole/money.py | + test_rc5_quality (38 tests) | 482/631 = **76.4%** |
| whole/payments_adapters.py | test_rc5_payments (25 tests) | 870/993 = **87.6%** |
| whole/payments_base.py | test_rc5_payments | 181/206 = **87.9%** |
| whole/ibog_hook.py | test_rc5_ibog (23 tests) | 515/577 = **89.3%** |
| all four combined | all four suites (86 tests) | 2048/2407 = **85.1%** |

Combined equals the per-module numbers exactly: no rc5 suite covers
another lane's module beyond what its own suite reaches (the quality
suite's docs pins import the payments/ibog modules but add no lines
there beyond their own suites).

What the missed lines are (from the script's missed-line lists):
money.py's 149 missed lines are concentrated in checker diagnostic
branches — the `need_input`/`need_field`/`need_entity` error paths
and per-kind W039–W043 repair messages for malformed declarations
the examples never make — plus a few enforcement edges (ambiguous
escrow reference, corrupt held/released amounts, rotation scope
filtering). payments_adapters' 123 missed lines are mostly
provider-error/edge branches (metadata and callback-url validation,
malformed-envelope handling, some refund/transfer/webhook error
paths); ibog_hook's 62 are validate/import refusal branches and CLI
error exits. Line coverage only — no branch coverage — and these
are per-suite floors, not whole-suite coverage: other test files
(e.g. test_payments.py for the sandbox) exercise some of the same
code and are not counted here.

## 3. Docs drift

Checks run: `whole.quality.docs_drift()`; the existing suites
`tests.test_v07_docs` (generated W-table verbatim, doc samples),
`tests.test_v09_quality`, `tests.test_rc4_quality` — 58 tests, OK;
reverse direction (codes mentioned in docs but not in code);
claim-by-claim verification of `docs/PAYMENTS.md` and `docs/IBOG.md`
against the modules (constructor signatures, error-code names,
webhook tolerance default 300s, reference regex, bundle format,
public function names, example money-without-consent claims
recomputed from the bundles); and the quality gate itself
(`python3 -m whole quality --out /tmp/... --skip-benchmark`:
checker mutations 72/72 killed, docs drift 0).

- **Drift by the gate's definition: 0.** 55 CLI commands, 44 W-codes
  (W000–W043), registry modules all mentioned in at least one of
  README/AGENTS/REFERENCE. REFERENCE per-document gaps: **0** for
  both commands and codes; no phantom codes in REFERENCE or AGENTS.
  The W039–W043 rows are present in REFERENCE's generated table and
  its money-rules section matches the implementation (canonical
  forms, tie-breaks, void/cancelled rotation, scope filter, limits).
- **One stale claim found and fixed** in `docs/REFERENCE.md`: the
  provider layer called the Paystack/Flutterwave adapters
  "unconfigured skeletons that refuse until a human chooses a
  provider and a reviewed integration lands". They are complete,
  mock-tested, and refuse unless explicitly configured. The bullet
  now says so and points at `docs/PAYMENTS.md`. Pinned by
  `TestDocsDriftRc5.test_reference_money_section_matches_code`.
- `docs/PAYMENTS.md` and `docs/IBOG.md`: no drift found. Every
  checkable claim verified above held, including IBOG's statement
  that CLI wiring (`whole ibog-export|…`) is still a coordinator
  step — `whole/cli.py` has no ibog commands. A consistency pin
  (`test_ibog_doc_matches_hook`) fails if the wiring lands without
  the doc caveat being removed, or vice versa.
- **Coordinator-owned gaps, reported not fixed:** README mentions
  none of W039–W043 (per-document gap; gate still clean because
  AGENTS/REFERENCE carry them), and version strings still read
  1.0.0-rc4 (`whole/__init__.py`, `pyproject.toml`) ahead of the rc5
  bump. `docs/IBOG.md` is not linked from REFERENCE or README.

## Verification

- `python3 -m unittest tests.test_rc5_quality` — 16 tests, OK.
- Regression: `tests.test_rc5_money tests.test_rc5_quality
  tests.test_rc5_payments tests.test_rc5_ibog tests.test_payments
  tests.test_v07_docs tests.test_v09_quality tests.test_rc4_quality`
  — **151 tests, OK**.
- Mutation runs executed only in temp copies; the real tree was
  never mutated. Coverage and gate runs wrote only to `/tmp`.
