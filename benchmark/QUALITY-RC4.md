# Whole quality — rc4 lane 6 (coverage, mutation, docs drift)

Local only, stdlib only, Python 3.12.3. Owned outputs:
`tests/test_rc4_quality.py` (30 tests) and this file. Two minimal bug
fixes in existing modules were exposed by the new tests (below);
one trivial docs fix in `docs/REFERENCE.md`. No other existing file
was edited by this lane; concurrent lanes added
`whole/attestation.py` / `whole/interop_rc4.py` / `docs/QUICKSTART.md`
during the run, which is why the module count moved 64 → 66 between
the before and after coverage runs.

## 1. Coverage (bounded subset workload, not the full suite)

Method: `whole.quality.measure_coverage` (`sys.monitoring` LINE
events, denominator = executable lines from code objects, docstrings
excluded) in a fresh process, over **every** `whole/*.py`. Workload:
parse + check all 9 examples; simulate + CLI `build` (to a temp dir)
the 8 error-free ones (`broken.whole`: 8 errors, refused);
`whole.quality.default_workload()` targeted calls (one runtime
execution, primitives/query/depth calls). This is a floor the
examples reach, **not** full-suite coverage — modules the examples
never import read 0.0% here even though their own test files cover
them.

Before (64 modules): **6631/47051 = 14.1%**, 41 modules at 0.0%.
Weakest non-zero: federation 9.8% (104/1056), quality 10.0%
(71/710), tenancy 13.9%, identity 14.9%, security 17.5%, runtime
18.9% (646/3426). Strongest: generator 87.5%, components 87.0%,
parser 84.2%. Largest 0.0% modules: interchange (2406 executable),
lsp (1746), wasm_encode (1438), resilience (1346), evolution (1217),
interop (1213).

Targeted: three of the weakest *reachable* 0.0% modules — pure,
local, edge branches the existing suites miss. After = same workload
plus `tests.test_rc4_quality` in a fresh process (workload alone
after the bug fixes still measured 0.0% for all three):

| Module | Before | After | Missed lines after |
|---|---:|---:|---|
| whole/bootimage.py | 0/95 = 0.0% | 93/95 = 97.9% | 164–165 (defensive self-check) |
| whole/formatter.py | 0/219 = 0.0% | 223/242 = 92.1% | main() write-success/write-error paths (covered by tests/test_formatter_lsp.py), `__main__` |
| whole/doctor.py | 0/231 = 0.0% | 202/235 = 86.0% | package-import failure, real-tree success paths (covered by tests/test_v08_release.py), `__main__` |

Denominators grew by the bug fixes (formatter +23 executable lines,
doctor +4). Whole-tree after: 9008/48737 = 18.5% over 66 modules
(33 still 0.0% under this workload); that delta also includes the
concurrent lanes' new modules, so only the three rows above are
cleanly attributable to this lane's tests.

### Bugs the new tests exposed (fixed minimally, reported)

1. **formatter corrupted `Enum[...]` typed fields.**
   `format_source` on `fields: [result: Enum[win, draw, loss]
   optional, ...]` produced `fields: ["result: Enum[win", draw,
   "loss] optional", ...]` — re-parsing changed `field_types`.
   Cause: list values split on every comma; typed-item regex did not
   allow `Enum[...]` types. Fix in `whole/formatter.py`:
   bracket/quote-aware `_split_list_items`, `Enum[...]` in
   `_TYPED_ITEM_RE`, canonical comma spacing inside the type.
   Regression tests: `test_enum_typed_field_round_trips`,
   `test_format_value_list_edges` (also pins quoted-comma items).
2. **doctor reported unparseable Node version as ok.** A `node`
   whose `--version` prints `hello` gave
   `{"status": "ok", "detail": "Node hello at ..."}`. Fix in
   `whole/doctor.py`: no `vMAJOR.MINOR.PATCH` match → `warn` with a
   reinstall fix. Regression test:
   `test_node_unparseable_version_warns`.

## 2. Mutation spot-checks (hand mutations, temp copy only)

12 single-change mutations in rc2/rc3 modules, each applied to a
throwaway copy of the tree (real tree never mutated; each mutation
asserted to match exactly once). Relevant existing tests per module:
wasm/driver/c_runtime → `tests.test_rc2_systems` +
`tests.test_systems_rc3` classes; interchange_behaviour →
`tests.test_rc2_compat` + `tests.test_fuzz_interchange_rc3`.

| ID | Mutation | Existing tests | + test_rc4_quality |
|---|---|---|---|
| W1 | wasm_encode `encode_u32` mask `0x7F→0x3F` | killed | killed |
| W2 | wasm_encode `encode_sleb` sign bit `0x40→0x20` | killed | killed |
| W3 | wasm_encode dispatch div-by-zero sentinel `-2147483648→-2147483647` | killed | killed |
| D1 | driver_sandbox KiB `1024→1000` | killed | killed |
| D2 | driver_sandbox io bound `port<=hi → port<hi` | killed | killed |
| D3 | driver_sandbox circuit `>=threshold → >threshold` | killed | killed |
| I1 | interchange_behaviour `_singular` `ies→y` becomes `ies→ie` | **survived** | killed |
| I2 | interchange_behaviour `_clean` truncate `limit-1→limit` | **survived** | killed |
| I3 | interchange_behaviour `_pascal` digit prefix `Imported` dropped | **survived** | killed |
| C1 | c_runtime capability bit `1<<i → 1<<(i+1)` | killed | killed |
| C2 | c_runtime `_c_string` quote escaping dropped | **survived** | killed |
| C3 | c_runtime `validate_rust_skeleton` `std::` check disabled | **survived** | killed |

Score: **7/12 killed by existing tests; 12/12 with the new tests.**
Killing tests are in `TestMutationSurvivors`. Notes on survivors:

- I1/I3: the public SQL-import route is masked by the base
  importer's provenance names (`Category`, `Imported2FaToken` come
  from `whole/interchange.py`), so `_singular`/`_pascal` are only
  fallbacks — pinned directly, with the public behaviour also
  asserted. First attempt (public assertion only) still survived;
  that is recorded here rather than hidden.
- C3: the existing validator test replaced `#![no_std]` with
  `use std::vec::Vec;`, which trips the missing-required-item check
  and masks the `std::` check. New test appends a `std::` use while
  keeping all required items and asserts the exact problem list.
- I2/C2: no public route reaches the mutated line with a
  distinguishing input; `_clean`/`_c_string` pinned directly.

## 3. Docs drift

Checks run: `whole.quality.docs_drift()` (49 CLI commands, 39
W-codes W000–W038, 8 registry modules, version strings); reverse
direction (codes/commands mentioned in docs but not in code);
`docs_site.extract_whole_samples` over all `docs/*.md` + AGENTS.md +
README.md, parse + check each sample as its fence promises;
generated W-code table verbatim in REFERENCE.md.

- **Drift count: 0** by the quality gate's definition (every
  command/code/module mentioned in at least one of README/AGENTS/
  REFERENCE; versions agree: package/pyproject `1.0.0-rc3`).
- REFERENCE.md W-codes == checker codes exactly (39/39, no phantom
  codes either direction; same for AGENTS.md and README.md).
- Doc samples: **30/30 pass** (12 ```whole with 0 checker errors,
  18 ```whole-fragment producing their `expect=` codes) across
  COOKBOOK (9), REFERENCE (11), TUTORIAL (7), MIGRATION (2), FAQ (1).
- Per-document gaps (informational): README missing 4 commands
  (graph, release-verify, systems-runtime, systems-bootimage),
  AGENTS missing 4 (graph, eject, sync, model-benchmark),
  REFERENCE missing **22** — fixed trivially by listing the
  remaining commands in REFERENCE's CLI section; REFERENCE gaps now
  0 for commands and codes, pinned by `TestDocsDriftPins`.
- No phantom commands: `whole X` tokens in AGENTS/REFERENCE that are
  not CLI commands are prose (`whole scope`, `whole language`,
  `old.whole new.whole`), verified by inspection.

## Verification

- `python3 -m unittest tests.test_rc4_quality` — 30 tests, OK.
- Regression: `tests.test_formatter_lsp tests.test_v07_docs
  tests.test_rc2_systems.TestBootImage tests.test_v08_release.DoctorTest
  tests.test_rc4_quality` — 94 tests, OK.
- Mutation runs executed only in `/tmp` copies; the real tree was
  never mutated.
