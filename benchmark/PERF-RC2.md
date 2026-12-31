# Whole performance + scale -- v1.0.0-rc2 (Lane 5)

Generated 2026-12-31T01:08:48+00:00 (UTC) by `python3 -m whole.perf --scales 1000,5000,10000 --repeats 3 --stage-profiles --baseline <rc1-before.json> --rc2-out benchmark/PERF-RC2.md`. Median of 3 repeats per stage; single machine: AMD EPYC 9D25 126-Core Processor, 4 CPUs visible, Linux-7.0.0-58-generic-x86_64-with-glibc2.39, Python 3.12.3 (CPython). Local only, stdlib only.

Synthetic shape and stage definitions are unchanged from benchmark/PERF.md (`whole.perf.synthetic_source(N)`, exactly N nodes, checker-clean, fully simulated; build = `generator.web_app` + `generator.manifests` + pretty manifest JSON, minus file I/O; simulate/build repeats start with cold generator caches).

## Stage timings after rc2 optimisation (median)

| Nodes | Source | Parse | Check | Simulate | Build | Total | Checker | Simulator | HTML | Manifests |
|---:|---:|---:|---:|---:|---:|---:|---|---|---:|---:|
| 1,000 | 252 KiB | 0.034 s | 0.089 s | 0.271 s | 0.160 s | 0.553 s | 0 err / 0 warn | 2,751/2,751 | 1681 KiB | 852 KiB |
| 5,000 | 1266 KiB | 0.142 s | 0.440 s | 1.388 s | 0.759 s | 2.729 s | 0 err / 0 warn | 13,751/13,751 | 8332 KiB | 4271 KiB |
| 10,000 | 2540 KiB | 0.284 s | 0.946 s | 2.663 s | 1.569 s | 5.462 s | 0 err / 0 warn | 27,501/27,501 | 16703 KiB | 8554 KiB |

## Before / after (rc1 as found -> rc2)

Baseline measured with the same harness, same machine, same session, immediately before the rc2 edits; the table above is after. This is the clean comparison: identical synthetic graphs and identical HTML/manifest output sizes.

| Nodes | Before total | After total | Change | Check before -> after | Simulate before -> after | Build before -> after |
|---:|---:|---:|---:|---|---|---|
| 1,000 | 0.666 s | 0.553 s | -16.9% | 0.114 s -> 0.089 s (-22.0%) | 0.317 s -> 0.271 s (-14.5%) | 0.205 s -> 0.160 s (-22.1%) |
| 5,000 | 4.198 s | 2.729 s | -35.0% | 0.604 s -> 0.440 s (-27.1%) | 1.795 s -> 1.388 s (-22.7%) | 1.659 s -> 0.759 s (-54.2%) |
| 10,000 | 9.693 s | 5.462 s | -43.7% | 1.289 s -> 0.946 s (-26.6%) | 4.407 s -> 2.663 s (-39.6%) | 3.721 s -> 1.569 s (-57.8%) |

## Vs v0.6 baseline (benchmark/PERF.md)

v0.6 after-optimisation medians were 0.566 s / 3.584 s / 9.140 s total at 1k/5k/10k nodes. rc1 as found measured slower than v0.6 at 10k on this box (HTML output had grown from ~15.5 MiB to ~16.7 MiB with rc1 features, and the box is shared -- treat the v0.6 delta as indicative, the rc1-before delta above as the measured optimisation).

| Nodes | v0.6 total | rc2 total | Change | v0.6 check | rc2 check | v0.6 simulate | rc2 simulate | v0.6 build | rc2 build |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1,000 | 0.566 s | 0.553 s | -2.2% | 0.082 s | 0.089 s | 0.267 s | 0.271 s | 0.195 s | 0.160 s |
| 5,000 | 3.584 s | 2.729 s | -23.8% | 0.507 s | 0.440 s | 1.538 s | 1.388 s | 1.399 s | 0.759 s |
| 10,000 | 9.140 s | 5.462 s | -40.2% | 1.088 s | 0.946 s | 4.135 s | 2.663 s | 3.649 s | 1.569 s |

## What was optimised (behaviour-preserving)

Hotspot evidence (cProfile, check+simulate+build at 10k nodes, rc1 as found): `typed.parse_effects` 3,500 calls with the largest tottime in both simulate and build -- it rebuilds a lower-name map of all 3,000 entities per call, and nearly every synthetic effect is distinct (`create Item{i}`), so the existing result cache almost never hit. Behind it: `typed._specs_from` / `parse_field_spec` / `canonical_type` re-derivation (field_names + field_types + field_modifiers each re-parse every field spec; canonical_type scans the ref list per non-alias type).

- `generator.parse_effect`: on a cache miss, pass `typed.parse_effects` only the declared entities whose lower name appears as an identifier token in the effect (resolved through a once-built lower-name map; a sentinel preserves 'declared but none mentioned' vs 'none declared'). parse_effects only looks up tokens captured from the effect, so clauses are identical -- pinned by equivalence tests in `tests/test_rc2_perf.py`.
- `generator._typed_specs` / checker `_specs_typed`: one `_specs_from` pass per node yields names + canonical types + modifiers, shared across manifests/_config/entity and operation sections and the checker's W016-W019 pass (which also reuses entity types/names in the operation pass instead of re-deriving them).
- Memoised `canonical_type` (plain and ref forms), `humanize` and `plural` in the generator, and `canonical_type` per `check()` call in the checker; `guard_keys` accepts pre-derived field names. All caches bounded, cleared wholesale past their caps; perf repeats clear them between runs (cold-cache, one-shot CLI).
- No semantics changed: checker diagnostics, generated HTML/manifest bytes and simulator results are unchanged on the synthetic graphs (same output sizes above), and the existing checker/generator/typed/perf/runtime test modules stay green.

## Hotspots after (cProfile, check+simulate+build at 10,000 nodes, 20.996 s profiled)

| Function | Calls | Cumulative | Share |
|---|---:|---:|---:|
| `pipeline (perf.py:355)` | 1 | 20.996 s | 100.0% |
| `simulate (simulator.py:56)` | 1 | 9.932 s | 47.3% |
| `invariant_specs (typed.py:341)` | 21,000 | 7.571 s | 36.1% |
| `try_execute (simulator.py:447)` | 15,500 | 7.139 s | 34.0% |
| `_build (perf.py:302)` | 1 | 6.930 s | 33.0% |
| `check_invariants (typed.py:417)` | 12,000 | 6.488 s | 30.9% |
| `_specs_from (typed.py:120)` | 133,000 | 6.361 s | 30.3% |
| `parse_field_spec (typed.py:107)` | 898,000 | 4.660 s | 22.2% |
| `web_app (generator.py:1302)` | 1 | 4.153 s | 19.8% |
| `check (checker.py:221)` | 1 | 4.107 s | 19.6% |
| `field_types (typed.py:146)` | 39,000 | 3.670 s | 17.5% |
| `<method 'join' of 'str' objects> (~:0)` | 380,120 | 3.190 s | 15.2% |
| `canonical_type (typed.py:88)` | 333,529 | 3.133 s | 14.9% |
| `_named_fields (typed.py:333)` | 48,000 | 2.826 s | 13.5% |
| `dumps (__init__.py:183)` | 3 | 2.285 s | 10.9% |

Hotspots before (same profile, rc1 as found, 33.289 s profiled): `simulate (simulator.py:56)` 47.2%; `_build (perf.py:285)` 34.7%; `_specs_from (typed.py:120)` 25.7%; `invariant_specs (typed.py:341)` 25.3%; `try_execute (simulator.py:447)` 23.2%; `web_app (generator.py:1147)` 22.7%; `check_invariants (typed.py:417)` 20.9%.

## Per-stage hotspots after (cProfile tottime at 10,000 nodes)

### check (4.019 s profiled)

| Function | Calls | Tottime | Cumulative |
|---|---:|---:|---:|
| `canonical_type (typed.py:88)` | 42,506 | 0.492 s | 0.985 s |
| `<method 'lower' of 'str' objects> (~:0)` | 3,009,498 | 0.447 s | 0.447 s |
| `parse_field_spec (typed.py:107)` | 144,500 | 0.399 s | 0.738 s |
| `_specs_from (typed.py:120)` | 21,500 | 0.189 s | 1.001 s |
| `<method 'get' of 'dict' objects> (~:0)` | 663,928 | 0.148 s | 0.148 s |
| `_named_fields (typed.py:333)` | 12,000 | 0.138 s | 0.652 s |
| `check (checker.py:221)` | 1 | 0.125 s | 4.018 s |
| `<method 'search' of 're.Pattern' objects> (~:0)` | 138,001 | 0.125 s | 0.125 s |

### simulate (9.658 s profiled)

| Function | Calls | Tottime | Cumulative |
|---|---:|---:|---:|
| `parse_field_spec (typed.py:107)` | 569,500 | 1.527 s | 2.870 s |
| `_specs_from (typed.py:120)` | 83,500 | 0.761 s | 3.908 s |
| `canonical_type (typed.py:88)` | 268,000 | 0.684 s | 1.561 s |
| `<method 'strip' of 'str' objects> (~:0)` | 2,046,500 | 0.436 s | 0.436 s |
| `<method 'match' of 're.Pattern' objects> (~:0)` | 626,500 | 0.412 s | 0.412 s |
| `_named_fields (typed.py:333)` | 30,000 | 0.347 s | 1.700 s |
| `<method 'split' of 'str' objects> (~:0)` | 1,349,000 | 0.344 s | 0.344 s |
| `<method 'lower' of 'str' objects> (~:0)` | 1,607,500 | 0.339 s | 0.339 s |

### build (7.293 s profiled)

| Function | Calls | Tottime | Cumulative |
|---|---:|---:|---:|
| `_iterencode_dict (encoder.py:334)` | 3,435,060 | 1.215 s | 1.964 s |
| `parse_field_spec (typed.py:107)` | 184,000 | 0.580 s | 1.086 s |
| `_iterencode_list (encoder.py:278)` | 1,398,010 | 0.435 s | 1.673 s |
| `escape (__init__.py:12)` | 350,996 | 0.365 s | 0.686 s |
| `<method 'replace' of 'str' objects> (~:0)` | 1,761,002 | 0.336 s | 0.336 s |
| `_iterencode (encoder.py:414)` | 1,094,036 | 0.260 s | 2.225 s |
| `_specs_from (typed.py:120)` | 28,000 | 0.257 s | 1.466 s |
| `_field_control (generator.py:534)` | 39,500 | 0.227 s | 1.019 s |

## Memory bounds (tracemalloc peak)

| Nodes | Parse peak | Check peak | Simulate peak | Build peak | Whole pipeline peak (retaining outputs) |
|---:|---:|---:|---:|---:|---:|
| 1,000 | 2.3 MiB | 0.4 MiB | 1.9 MiB | 9.3 MiB | 12.1 MiB |
| 5,000 | 11.7 MiB | 2.3 MiB | 9.9 MiB | 46.9 MiB | 60.7 MiB |
| 10,000 | 23.4 MiB | 3.3 MiB | 19.8 MiB | 93.9 MiB | 121.8 MiB |

Parse peak includes the graph; check/simulate/build peaks are stage allocations on top of the pre-parsed graph. The pipeline peak traces parse+check+simulate+build retaining graph, diagnostics, simulation results, HTML, manifests and manifest JSON -- the one-shot-process upper bound. Tracemalloc counts Python allocations only, not RSS.

## Concurrent runtime soak (exact audit accounting)

- 16 writer threads x 50 creates over 8 entities + 2 concurrent audit/record readers (120 reads, errors: []) = 800 calls in 1.389 s (576 calls/s): 720 succeeded, 80 refused (expected 80 deliberate duplicates). Audit rows 800 = fresh executions, ok rows 720 = successes, sequence contiguous: True, idempotency keys unique: True. Retry storm: 16 threads, one key -> 1 fresh + 15 replayed; final audit rows 801 = calls + 1. Records per entity exact: True ({0: 91, 1: 90, 2: 90, 3: 90, 4: 90, 5: 90, 6: 90, 7: 90}). Integrity ok: True.

## Runtime load smoke (v0.6 harness, unchanged)

- **WholeRuntime.execute**: 8 threads x 25 = 200 calls, 200 succeeded in 0.636 s (314 calls/s); audit rows = successes, sequence contiguous, keys unique; retry storm 1 fresh + 15 replayed. Integrity ok: True.
- **HTTP POST /api/operations/CreateItem0**: 8 threads x 10 = 80 calls, 80 succeeded in 0.725 s (110 calls/s); audit rows = successes, sequence contiguous, keys unique; retry storm 1 fresh + 11 replayed. Integrity ok: True.

## Methodology and limits

- Single shared machine, single process, CPython; medians of 3. Small deltas (<10%) are noise; the headline deltas are far above that, but absolute seconds will differ on another box or under load. Machine variance is exactly why the rc1-before run (same session) is the primary comparison and v0.6 is secondary.
- Synthetic shape is regular (see PERF.md): uniform fields, shallow inheritance, one create per entity. Distinct-effect graphs are where candidate-reduced parse_effect wins most; graphs whose effects repeat verbatim already hit the old result cache and gain less.
- cProfile inflates absolute times several-fold; use shares/ranking, compare stages by unprofiled medians.
- Memory peaks are tracemalloc Python allocations, not RSS; the pipeline peak retains all outputs, which a real `whole build` need not (it can drop simulation results and diagnostics), so it is an upper bound.
- Soak/load calls serialise on the runtime's single lock by design (in-memory SQLite); calls/s is a one-process floor and a correctness check, not a throughput claim. HTTP rate limiter (600/min/IP) bounds larger HTTP runs.
- Remaining hotspot: `typed.invariant_specs` / `check_invariants` re-derivation inside the simulator (per simulated operation) and `query.language_manifests` in build -- both outside this lane's edit ownership (typed.py/simulator.py/query.py). Caching invariant specs per entity there is the next lever.
- Tests: `tests/test_rc2_perf.py` pins parse_effect equivalence, memory-bound structure, soak exactness at small scale, and report rendering; 5k/10k numbers come only from running this script.
