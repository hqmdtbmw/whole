# Whole benchmark

Authored intent vs. generated output, checker completeness and simulation, per example. Regenerate with:

```bash
python3 -m whole.benchmark examples --out BENCHMARK.md
```

Generated: 2026-12-31T10:22:15+00:00 (UTC)

| Example | Authored lines (total) | Nodes | Checker errors / warnings | Completeness | Simulator | Generated lines (web + manifests) | API endpoints | MCP tools | Ratio | Build |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| barbershop.whole | 81 (96) | 15 | 0 / 3 | 95.0% | 17/17 | 2506 (2289 + 217) | 3 | 3 | 30.94× | ok |
| broken.whole | 23 (30) | 7 | 8 / 1 | 10.7% | skipped | 0 (0 + 0) | 0 | 0 | — | refused/failed |
| clinic.whole | 101 (120) | 18 | 0 / 1 | 98.6% | 24/24 | 2733 (2431 + 302) | 4 | 4 | 27.06× | ok |
| crownry.whole | 710 (816) | 106 | 0 / 3 | 99.3% | 185/185 | 7592 (2924 + 4668) | 41 | 45 | 10.69× | ok |
| farm-escrow.whole | 183 (222) | 32 | 0 / 1 | 99.2% | 77/77 | 3169 (2038 + 1131) | 11 | 11 | 17.32× | ok |
| inventory.whole | 106 (126) | 19 | 0 / 1 | 98.7% | 22/22 | 2429 (2111 + 318) | 4 | 4 | 22.92× | ok |
| landing.whole | 43 (43) | 8 | 0 / 0 | 100.0% | 7/7 | 1990 (1915 + 75) | 1 | 1 | 46.28× | ok |
| logistics.whole | 213 (249) | 35 | 0 / 1 | 99.3% | 49/49 | 3277 (2332 + 945) | 11 | 11 | 15.38× | ok |
| lvnchess.whole | 495 (571) | 77 | 0 / 3 | 99.0% | 116/116 | 5452 (2666 + 2786) | 24 | 29 | 11.01× | ok |
| savings-circle.whole | 130 (160) | 22 | 0 / 1 | 98.9% | 48/48 | 2632 (1990 + 642) | 7 | 7 | 20.25× | ok |
| school-fees.whole | 202 (237) | 34 | 0 / 1 | 99.3% | 43/43 | 3026 (2309 + 717) | 8 | 8 | 14.98× | ok |
| tinyos.whole | 256 (302) | 34 | 0 / 0 | 100.0% | 40/40 | 2846 (2145 + 701) | 10 | 10 | 11.12× | ok |

## Per-example detail

### barbershop.whole

- Authored: 81 non-empty, non-comment lines (96 total, 2 comment, 13 blank; 3263 bytes)
- Nodes: 15 (actor×3, consent×1, design×1, entity×1, journey×1, operation×3, policy×2, product×1, surface×1, unknown×1)
- Checker: 0 error(s), 3 warning(s); codes: W007×1, W011×1, W013×1
- Completeness: 95.0%
- Simulator: 17/17
- Generated: 2506 lines (2289 web app / 114860 bytes + 217 manifest JSON / 5312 bytes); 3 manifest operation(s), 3 API endpoint(s), 3 MCP tool(s)
- Ratio (generated / authored): 30.94×
- Build: ok

### broken.whole

- Authored: 23 non-empty, non-comment lines (30 total, 1 comment, 6 blank; 436 bytes)
- Nodes: 7 (actor×1, entity×1, journey×1, operation×2, product×1, surface×1)
- Checker: 8 error(s), 1 warning(s); codes: W001×1, W002×1, W003×2, W004×1, W005×1, W006×1, W008×1, W009×1
- Completeness: 10.7%
- Simulator: skipped (checker errors)
- Generated: 0 lines (0 web app / 0 bytes + 0 manifest JSON / 0 bytes); 0 manifest operation(s), 0 API endpoint(s), 0 MCP tool(s)
- Ratio (generated / authored): —
- Build: refused/failed

### clinic.whole

- Authored: 101 non-empty, non-comment lines (120 total, 3 comment, 16 blank; 4263 bytes)
- Nodes: 18 (actor×3, budget×1, consent×1, design×1, entity×2, journey×1, operation×4, policy×1, product×1, surface×1, unknown×1, workflow×1)
- Checker: 0 error(s), 1 warning(s); codes: W007×1
- Completeness: 98.6%
- Simulator: 24/24
- Generated: 2733 lines (2431 web app / 127742 bytes + 302 manifest JSON / 7732 bytes); 4 manifest operation(s), 4 API endpoint(s), 4 MCP tool(s)
- Ratio (generated / authored): 27.06×
- Build: ok

### crownry.whole

- Authored: 710 non-empty, non-comment lines (816 total, 7 comment, 99 blank; 48092 bytes)
- Nodes: 106 (actor×8, budget×3, clock×1, consent×4, design×1, entity×16, journey×7, logic×4, notification×2, operation×39, policy×5, product×1, subscription×1, surface×5, unknown×3, view×2, workflow×4)
- Checker: 0 error(s), 3 warning(s); codes: W007×3
- Completeness: 99.3%
- Simulator: 185/185
- Generated: 7592 lines (2924 web app / 370430 bytes + 4668 manifest JSON / 138170 bytes); 45 manifest operation(s), 41 API endpoint(s), 45 MCP tool(s)
- Ratio (generated / authored): 10.69×
- Build: ok

### farm-escrow.whole

- Authored: 183 non-empty, non-comment lines (222 total, 11 comment, 28 blank; 11075 bytes)
- Nodes: 32 (actor×5, consent×2, design×1, entity×7, journey×1, operation×11, policy×2, product×1, surface×1, unknown×1)
- Checker: 0 error(s), 1 warning(s); codes: W007×1
- Completeness: 99.2%
- Simulator: 77/77
- Generated: 3169 lines (2038 web app / 147217 bytes + 1131 manifest JSON / 30603 bytes); 11 manifest operation(s), 11 API endpoint(s), 11 MCP tool(s)
- Ratio (generated / authored): 17.32×
- Build: ok

### inventory.whole

- Authored: 106 non-empty, non-comment lines (126 total, 3 comment, 17 blank; 4403 bytes)
- Nodes: 19 (actor×3, budget×1, consent×1, design×1, entity×2, journey×1, operation×4, policy×2, product×1, surface×1, unknown×1, workflow×1)
- Checker: 0 error(s), 1 warning(s); codes: W007×1
- Completeness: 98.7%
- Simulator: 22/22
- Generated: 2429 lines (2111 web app / 111019 bytes + 318 manifest JSON / 7648 bytes); 4 manifest operation(s), 4 API endpoint(s), 4 MCP tool(s)
- Ratio (generated / authored): 22.92×
- Build: ok

### landing.whole

- Authored: 43 non-empty, non-comment lines (43 total, 0 comment, 0 blank; 1217 bytes)
- Nodes: 8 (actor×1, design×1, entity×1, journey×1, operation×1, policy×1, product×1, surface×1)
- Checker: 0 error(s), 0 warning(s); codes: none
- Completeness: 100.0%
- Simulator: 7/7
- Generated: 1990 lines (1915 web app / 86788 bytes + 75 manifest JSON / 1636 bytes); 1 manifest operation(s), 1 API endpoint(s), 1 MCP tool(s)
- Ratio (generated / authored): 46.28×
- Build: ok

### logistics.whole

- Authored: 213 non-empty, non-comment lines (249 total, 3 comment, 33 blank; 11403 bytes)
- Nodes: 35 (actor×3, budget×2, consent×1, design×1, entity×3, journey×3, logic×1, operation×11, policy×3, product×1, surface×3, unknown×1, workflow×2)
- Checker: 0 error(s), 1 warning(s); codes: W007×1
- Completeness: 99.3%
- Simulator: 49/49
- Generated: 3277 lines (2332 web app / 156881 bytes + 945 manifest JSON / 26085 bytes); 11 manifest operation(s), 11 API endpoint(s), 11 MCP tool(s)
- Ratio (generated / authored): 15.38×
- Build: ok

### lvnchess.whole

- Authored: 495 non-empty, non-comment lines (571 total, 5 comment, 71 blank; 29216 bytes)
- Nodes: 77 (actor×7, algorithm×1, budget×3, clock×1, consent×2, design×1, entity×10, journey×6, logic×5, notification×1, operation×23, policy×4, product×1, subscription×1, surface×4, unknown×3, view×1, workflow×3)
- Checker: 0 error(s), 3 warning(s); codes: W007×3
- Completeness: 99.0%
- Simulator: 116/116
- Generated: 5452 lines (2666 web app / 263311 bytes + 2786 manifest JSON / 77609 bytes); 29 manifest operation(s), 24 API endpoint(s), 29 MCP tool(s)
- Ratio (generated / authored): 11.01×
- Build: ok

### savings-circle.whole

- Authored: 130 non-empty, non-comment lines (160 total, 9 comment, 21 blank; 7605 bytes)
- Nodes: 22 (actor×2, consent×1, design×1, entity×5, journey×1, operation×7, policy×2, product×1, surface×1, unknown×1)
- Checker: 0 error(s), 1 warning(s); codes: W007×1
- Completeness: 98.9%
- Simulator: 48/48
- Generated: 2632 lines (1990 web app / 127118 bytes + 642 manifest JSON / 17315 bytes); 7 manifest operation(s), 7 API endpoint(s), 7 MCP tool(s)
- Ratio (generated / authored): 20.25×
- Build: ok

### school-fees.whole

- Authored: 202 non-empty, non-comment lines (237 total, 3 comment, 32 blank; 11096 bytes)
- Nodes: 34 (actor×3, budget×2, consent×2, design×1, entity×4, journey×3, logic×1, operation×8, policy×3, product×1, surface×3, unknown×1, workflow×2)
- Checker: 0 error(s), 1 warning(s); codes: W007×1
- Completeness: 99.3%
- Simulator: 43/43
- Generated: 3026 lines (2309 web app / 152250 bytes + 717 manifest JSON / 19474 bytes); 8 manifest operation(s), 8 API endpoint(s), 8 MCP tool(s)
- Ratio (generated / authored): 14.98×
- Build: ok

### tinyos.whole

- Authored: 256 non-empty, non-comment lines (302 total, 14 comment, 32 blank; 10869 bytes)
- Nodes: 34 (actor×4, budget×1, design×1, entity×4, journey×1, logic×8, operation×10, policy×2, product×1, surface×1, workflow×1)
- Checker: 0 error(s), 0 warning(s); codes: none
- Completeness: 100.0%
- Simulator: 40/40
- Generated: 2846 lines (2145 web app / 123382 bytes + 701 manifest JSON / 17406 bytes); 10 manifest operation(s), 10 API endpoint(s), 10 MCP tool(s)
- Ratio (generated / authored): 11.12×
- Build: ok

## Summary

- Examples: 12 (11 built, 1 refused/failed)
- Authored lines (all examples): 2543; generated lines (built only): 37652
- Mean completeness: 91.5%
- Mean ratio (built examples only): 20.72×
- Simulator: 628/628 scenarios passed (checker-clean examples only)

## Methodology

- Examples are discovered dynamically: every `*.whole` file in the examples directory, sorted by filename. Rerunning after adding an example regenerates this report with the new row; no list is hard-coded.
- Authored lines count non-empty, non-comment (`#` / `//`) source lines; total lines are shown alongside. Authored lines measure declared intent, not effort or quality.
- Completeness formula: a node is clean when no error-severity diagnostic is attached to it; global errors (no node) each add one failed unit to the denominator; warnings deduct 0.25 units. `completeness = 100 * max(0, clean_nodes - 0.25 * warnings) / (total_nodes + global_errors)`, and 0 for unparseable files. One missing field makes the whole node unclean; severity beyond error/warning is not weighted.
- Generated lines = web app lines + pretty-printed manifest JSON lines (API spec + MCP tools). Ratio = generated lines / authored lines. Files the checker refuses are not simulated or generated, so they earn no density credit (ratio shown as —).
- Simulator runs only on checker-clean graphs; its pass count is reported per example, never merged into the ratio.

## Honest caveats

- Generated lines include runtime/template code (HTML/CSS/JS scaffolding, state handling, audit log) and pretty-printed JSON formatting. A line ratio is a density signal, not proof the generated product is complete, correct or beautiful; the same template counted against a tiny input inflates the ratio, and minified output would deflate it without changing the product.
- Authored lines measure intent declared in the graph. They do not count the compiler/generator code that makes the density possible, nor the human or model effort of deciding the scope.
- Completeness is node-level and checker-relative: it says how much of the declared graph satisfies the current scope rules, not whether the scope itself is the right product. A complete graph of the wrong product still scores 100%.
- This is not a frontier-vs-small-model result yet. Nothing here shows that a small model can author these graphs, or that Whole beats a conventional stack in a model's hands. The next benchmark is the model comparison pre-registered in the scope document (`../goals/agent-native-whole-system-programming-language/files/`): same product briefs, small vs. frontier models, with and without Whole, scored on checker/simulator pass and finished-product quality — not lines alone.
- Examples are hand-authored proofs, currently few and small. Numbers will move as the generator generalises beyond the booking shape and as more examples (inventory, clinic, …) land; rerun this harness at integration rather than quoting stale figures.
