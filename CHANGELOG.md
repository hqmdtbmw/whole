# Changelog

## 1.0.0-rc7 — 2026-12-31 (release candidate 7, daybreak)

Local only in whole-lang; publishing hqmdtbmw/whole awaits Daniel's
approval tap, untouched here. Zero-dep Python stdlib.

- **Correction to the rc6 report:** rc6 was reported as "1655 tests
  green", but Muse re-ran the full suite twice on the rc6 tree and
  got 1655 tests, FAILED (failures=2, errors=1, skipped=5). The
  rc6 green claim was wrong. Root cause: W046 consent completeness
  correctly covered barbershop `Pay` with `PaymentConsent`, but
  three older tests still assumed the pre-W046 world —
  `test_native_rc3` expected no consent gates for barbershop,
  `test_interop` expected ejected Pay to succeed with no recorded
  consent (it correctly returned 403 `consent_required`), and
  `test_sync` called a `SyncNode.grant_consent` that did not exist.
  Fixes, without weakening consent/money enforcement: native test
  now expects the `PaymentConsent` gate; ejected-server test proves
  403 before grant, records consent via `POST /api/consents`, then
  pays; `SyncNode` delegates `grant_consent`/`revoke_consent` to
  its runtime. Full suite proven green twice consecutively in rc7
  (exact counts below).
- Money remaining prose enforced: cumulative mandate
  `total_limit_field` + usage history (W045), `pool` pooled-sum
  equality (W044), escrow delivered-ratio derivation
  `delivered=`/`ordered=` (inputs or hold fields, exact rational
  floored to 2dp, declared percentage cross-checked, W040), and
  own-records scoping `own_field=`/`own=`/`own_context=person` on
  escrow/deposit/equals/mandate/pool (runtime identity overrides
  caller owner). Identical in simulator, runtime and generated
  JS; partial declarations are checker errors; attack scenarios
  per form in `whole simulate`. Docs: docs/MONEY.md, AGENTS.md
  §20/§22, REFERENCE/FAQ/PAYMENTS refreshed.
- Simulator seeding: pool payouts align to the existing synthetic
  pooled sum; seeded legitimate creates freshen colliding unique
  references (duplicate-guard scenarios still attack-tested).
- Authoring round 5: same briefs, blind guide-only agents,
  84/85/84 (mean 84.3 vs 82.7 round 4), check 0 errors,
  simulate 196/196 + 149/149 + 131/131
  (benchmark/AUTHORING-TRIAL-R5.md); pre-registration re-issued
  v6. Same-model evidence, headline claim unproven.
- Flake hunt: 100-test consent/money/sync subset ×5 green,
  216-test broad subset in reverse and shuffled module order
  green; sleep/port/date audit — SSE live-push test race fixed
  with a heartbeat barrier instead of fixed sleep; remaining
  sleeps are deadline polls or deliberate slow-server fixtures.
- Disk: regenerables cleaned (release bundle latest only,
  pycache, demo index, launch GIF and dry-run/repair JSON
  regenerated or removed); tree publish-clean.
- Numbers: **1662 tests green twice consecutively** (OK
  skipped=5, 129.9s and 134.6s); 10 products, simulator
  621/621; density 10.68-30.83x mean 18.11x; quality strict
  pass (docs drift 0, mutations 72/72); release
  whole-1.0.0-rc7.tar.gz verified, 141 members, latest only.


## 1.0.0-rc6 — 2026-12-31 (release candidate 6, daybreak)

Local only in whole-lang; publishing hqmdtbmw/whole awaits Daniel's
approval tap, untouched here. Zero-dep Python stdlib. **1655 tests
green** (full discover run, exit 0); 10 products, simulator 621/621;
density 10.52-29.43x, mean 17.41x.

- Money depth 2: record-lookup deposit (requirement from stored
  terms), per-order split percentages from inputs/record fields,
  cross-entity amount equality (equals W044), escrow partial-release
  proportion caps, mandate-record gating (mandate W045) — enforced
  identically in simulator, runtime and generated JS, attacks
  refused. Round-3 products rebuilt on new forms
  (benchmark/round3-rebuilt/, sim 164/165 + 87/87 + 166/166);
  examples savings-circle 48/48, farm-escrow 77/77.
- Consent completeness W046: declared money movement uncovered =
  error, inferred uncovered beside other consent = warning,
  justified consent_exemption cash_at_counter/payer_present for
  payer-present flows. Barbershop Pay + inventory TakePayment fixed;
  every example audited.
- Authoring round 4: same harder briefs, blind guide-only agents,
  82/84/82 (mean 82.7 vs 80.7 round 3), simulate clean across all
  three (benchmark/AUTHORING-TRIAL-R4.md); pre-registration
  re-issued v5. Same-model evidence, headline claim unproven.
- Hosted runtime readiness: docs/HOSTED.md deployment runbook,
  whole/hosted_ops.py backup/restore drill (signed manifests,
  corrupt refusal, destroy-restore verified), observability
  dashboard payload + static HTML, deployment preflight; CLI
  backup/backup-verify/restore/dashboard/preflight. Readiness, not
  a launched service; backups signed, not encrypted.
- Docs: docs/MONEY.md money-rules guide, PAYMENTS go-live refresh,
  FAQ/REFERENCE refresh, drift 0; docs site guides now include
  money/payments/hosted/ibog.
- Final-candidate audit: benchmark/FINAL-CANDIDATE-AUDIT.md, 16-gate
  1.0.0 checklist with evidence; remaining gates are Daniel
  decisions (publish tap, benchmark spend/reviewers, payment
  provider, native accounts, maintainer key, public registry).
- Quality: quality --strict pass (coverage subset 35.2%, checker
  mutations 72/72, docs drift 0, benchmark ok), scan-secrets 315
  files 0 findings, benchmark baselines regenerated deliberately.

## 1.0.0-rc5 — 2026-12-31 (release candidate 5, daybreak)

Local only in whole-lang; publishing hqmdtbmw/whole handled
separately from the frozen snapshot, untouched here. Zero-dep
Python stdlib.

- Money-rules enforcement: whole/money.py, repeatable `money:`
  operation rules (ledger W039, escrow W040, split W041, rotation
  W042, deposit W043) enforced pre-effect in simulator, runtime
  (409 money_rule_violation) and generated JS; exact minor units,
  largest-remainder splits, computed split injection. Examples
  savings-circle + farm-escrow rebuilt from round-2 briefs
  (simulate 45/45, 62/62); 10 products, simulator 603/603.
- Authoring round 3: same harder briefs, blind guide-only agents,
  82/78/82 (mean 80.7 vs 76.7 round 2), repair rounds 2-4;
  AGENTS.md §20-§21; pre-registration re-issued v4.
- Payments: Paystack/Flutterwave adapters complete vs documented
  shapes, localhost mock tests, webhook replay protection,
  refuse-unless-configured; docs/PAYMENTS.md go-live checklist.
  Mock-tested only, not live-verified; no keys/network/money.
- iBOG flagship spec + bundle hook (whole ibog-export/validate/
  import), docs/IBOG.md; iBOG software untouched.
- Launch assets: launch/social-preview.png, launch/demo.gif +
  storyboard, announcement drafts updated to rc5 numbers.
- Quality: money mutants 28/28, rc5 coverage 85.1% combined
  (benchmark/QUALITY-RC5.md), docs drift 0.

## 1.0.0-rc4 — 2026-12-31 (release candidate 4, daybreak)

Local only in whole-lang; publishing hqmdtbmw/whole handled
separately from the frozen snapshot, untouched here. Zero-dep
Python stdlib.

- First-contributor experience: docs/QUICKSTART.md verified from a
  clean copy (commands + timings recorded), examples/README.md
  gallery with CLI-measured numbers, 12 scoped good-first-issue
  seeds, scripts/dev_setup.py (installs nothing).
- Agent authoring round 2: three blind agents, harder multi-actor
  money+offline briefs, self-scores 78/76/76 (round 1: 94-95 on
  easier briefs), check 0 errors, simulate 131/131 + 97/97 +
  84/84 after coordinator simulator fix (composite distinct /
  unique modifiers recognised as duplicate guards; different-key
  target seeding; create+decrement repeat stock top-up).
  Struggles fed into AGENTS.md §19; benchmark pre-registration
  re-issued v3 (AGENTS.md hash updated, 14 artefacts, drift guard
  green). Same-model evidence, headline claim still unproven.
- Interop depth: `whole eject-ts` TypeScript server skeleton +
  runnable JS twin (node --check + live curl verified; auth/
  consent/effects marked STUB, tsc not run), `whole migrate-sql`
  forward/rollback DDL (SQLite subset applied in tests),
  `whole docker` Dockerfile/compose generation (image not built).
- Security: in-toto/SLSA-shaped SBOM attestation chain
  (whole/attestation.py), Ed25519/HMAC signing reusing existing
  crypto, verify with tamper/wrong-key/expiry/replay/caps refusal,
  signed-release demo; `whole attest`, `whole attest-verify`,
  `whole attest-demo`. Not DSSE, no transparency log, no SLSA
  level claimed.
- Quality: coverage-targeted tests (bootimage 0->97.9%, formatter
  0->92.1%, doctor 0->86.0% bounded workload), mutation spot-check
  7/12 killed by existing tests, 12/12 after survivor tests, docs
  drift 0 (55 CLI commands), formatter Enum-field corruption and
  doctor node-version bugs fixed. Docs site 31 pages.

## 1.0.0-rc3 — 2026-12-31 (release candidate 3, publish authorised)

Daniel authorised publishing Whole open source as
github.com/hqmdtbmw/whole; publishing handled separately from a
frozen rc2 snapshot. This tree: local only, zero-dep Python stdlib.

- Publish blockers fixed: SECURITY/CODE_OF_CONDUCT placeholder
  contacts replaced with GitHub private vulnerability reporting,
  CONTRIBUTING clone URL, README badges, CI workflow (3.11/3.12/
  3.13) + draft release workflow, issue-template contact links.
- Benchmark pre-registration re-issued v2 (AGENTS.md hash updated,
  14 artefacts, drift guard in code+tests), reviewer brief;
  no model runs, no spend, claim unproven.
- Systems depth 2: WASM f32/f64, linear memory, host imports,
  operation arithmetic/guard lowering to WASM (280 generated cases
  Node vs Python evaluator), C runtime save/load persistence
  (corrupt state refused, live state untouched), driver sandbox
  fault injection (timeout/oversized/capability/repeated failure).
- Native depth: Tauri/Electron scaffold audit + fixes (build.rs,
  capabilities, packaging), PWA installability audit (PNG icons
  merged into manifest/precache), typed App Intents/AppFunctions
  stubs with consent marking; all 8 examples pass all audits;
  `whole native --audit`; docs/NATIVE.md.
- Registry/hosted: public-registry threat model, signed
  publish/install/SBOM verification demo with tamper/wrong-key/
  rollback rejection, per-client rate limits + payload caps,
  typosquat warnings; no public registry yet.
- Quality: interchange fuzz round 2 (1,515 seeded cases; five bugs
  found and fixed by coordinator: JSON Schema depth/cycle,
  OpenAPI allOf cycle, IX099 fail-closed, GraphQL quadratic regex,
  NUL path), coverage-targeted tests (subset+new tests 47.2%),
  accessibility fixes (playground/docs/demo surfaces clean,
  runtime fallback landmark).

## 1.0.0-rc2 — 2026-12-31 (release candidate 2, open source decided)

Local only: nothing published/pushed/signed up/spent/contacted/
registered/downloaded, zero-dep Python stdlib. Publish-ready, not
published: final name and public launch confirmation are Daniel's.

- Systems depth: real WASM binary encoder (`whole wasm-encode`,
  Node-instantiated in tests, capability-gate dispatch), C runtime
  library (capability table, priority scheduler, in-memory store;
  gcc-compiled and run in tests), Rust runtime skeleton
  (shape-checked only, rustc absent here), boot-image-shaped
  artifact labelled NOT a bootable kernel (`whole
  systems-bootimage`), driver capability sandbox simulation.
- Compatibility behaviour: SQL CHECK/DEFAULT/FK actions, GraphQL
  directives, protobuf field numbers/reserved preserved in manifest
  with round-trip export, OpenAPI security to consent/policy;
  legacy adapter runtime over HTTP with consent/audit/idempotency/
  rollback proven against a localhost mock; exporter conformance.
- Name/launch prep (goal files): collision search kills the rc1
  coined shortlist (Sistemia/Operia/Consentia all collide; Whole
  Platform exists), six new candidates ranked, announcement drafts
  and 90-day maintainer playbook. Nothing registered.
- Benchmark pilot (`whole benchmark-pilot`): dry scoring pipeline,
  blind packet, reviewer sheets, intervention counting, freeze
  hash 1362eef2... Pilot only, NOT headline results; preregistration
  AGENTS.md recorded-hash mismatch flagged for re-issue.
- Performance: 10k-node pipeline 9.693s -> 5.462s same-session
  (-43.7%; -40.2% vs v0.6 baseline), memory bounds, concurrent
  runtime soak exact (benchmark/PERF-RC2.md).
- Docs/community: COOKBOOK (10 verified recipes), ARCHITECTURE,
  SECURITY-MODEL, RFC template + RFC 0001 schema 1.0; docs site
  rebuilt with new pages.

## 1.0.0-rc1 — 2026-12-31 (release candidate, open source decided)

Daniel decided: **open source**, and the mandate is the Linux of the
next twenty generations — build anything including an operating
system, compatible with everything that already exists, the
agent-native next internet. Local only: nothing
published/pushed/signed up/spent/contacted/registered/downloaded,
zero-dep Python stdlib. Publish-ready, not published: final name and
public launch confirmation are Daniel's.

- Open-source release pack: Apache-2.0 LICENSE, LICENSING.md (MIT vs
  Apache-2.0 vs GPL; patent grant + adoption; switchable before
  publishing), NOTICE, CONTRIBUTING, CODE_OF_CONDUCT, SECURITY,
  GOVERNANCE, issue/PR templates, .gitignore, OPEN-SOURCE-AUDIT.md
  (scan-secrets clean; licence metadata aligned to Apache-2.0 across
  pyproject, registry manifests with provenance recomputed, SBOM,
  VS Code extension; private-path scrub in benchmark reports).
- Whole Systems edition (`whole/systems.py`, docs/SYSTEMS.md,
  examples/tinyos.whole 34 nodes, check 0/0, simulator 40/40):
  service/daemon/driver/kernel-module/FFI contracts, capability
  bounds + safety contracts SYS001-SYS013, eject to C (compiled+run
  in tests), Rust no_std skeleton, WAT module, FFI manifest. No
  bootable kernel claim: multi-year toolchain/hardware effort.
- Compatibility layer (`whole/interchange.py`, docs/INTERCHANGE.md):
  import SQL DDL/GraphQL SDL/Protobuf/JSON Schema/CSV, export
  OpenAPI/GraphQL/SQL/TypeScript/MCP/A2A, round-trip tested, legacy
  adapter construct (consent/audit, ADAPT001-012, no-network stub).
- Stability freeze (`whole/compat.py`, docs/COMPATIBILITY.md): graph
  schema v1 frozen, pre-1.0 migration, CLI/API/MCP compatibility and
  deprecation policy, golden hashes for 8 clean examples.
- Crownry P0 fixed: bounded invariants compose with increments in
  the simulator; four restored caps enforce; Crownry 185/185,
  10.06x. Runtime now enforces composite invariants over HTTP too.
- Demo (`whole demo`): landing + tour + playground + examples +
  skins + registry, honest claims, accessibility-checked.
- Hardening round 2 (`whole/resilience.py`): chaos tests, limits
  inventory, error/a11y audits; sync event type/range/clock-poison
  validation, LSP Content-Length cap, CLI 4MiB source cap.
- Benchmark decision pack + pre-registration + blind scoring sheets
  in goal files (recommended pairing ~$17 expected API cost;
  reviewer time is the real cost; no model runs yet).
- Next-internet manifesto in goal files (NEXT-INTERNET.md).
- Examples rebuilt web+native (8 products, simulator 496/496),
  BENCHMARK + baselines regenerated, docs site + demo landing
  rebuilt, release bundle 1.0.0-rc1 verified.

## 0.9.0 — 2026-12-31 (overnight end-to-end build, round 8)

Wiring everything end to end. Local only, nothing
published/pushed/signed up/spent/contacted/registered/downloaded,
zero-dep Python stdlib.

- Runtime wiring (`whole/runtime.py`, `sync.py`): tenancy enforced
  on every path (records/operations/views/audit/sync/identity,
  cross-tenant 404-shaped, `X-Whole-Tenant` header, serve
  `--multi-tenant/--require-tenant`); federation calls from
  operations (contract, consent both sides, dual audit, atomic by
  default); notifications delivered from operation effects through
  the sandbox ledger with consent re-checked at delivery; live SSE
  push with bounded replay log + `Last-Event-ID` resume; clock/
  schedule execution (`tick`, `--scheduler`, idempotent per
  occurrence).
- External-asset generated apps (`whole/assets.py`): build/native/
  MCP/runtime emit `app.css`/`app.js` with SRI integrity and strict
  CSP (no unsafe-inline) by default, `--single-file` legacy mode,
  `--hashed-assets`, byte budgets in `asset-manifest.json`, PWA
  precache + content-hashed cache name. External is ~160B raw
  larger first-load on barbershop; win is CSP + caching.
- Encrypted storage (`whole/storage_js.py`, identity UI): design
  `encrypt_storage: true` routes save/load through the WebCrypto
  envelope (PBKDF2-SHA256 + AES-GCM, Python-compatible), passphrase
  set/unlock/change/lock + opt-in recovery key, plaintext migration,
  corrupt-part isolation, render gated until unlock, plaintext DOM
  cleared on lock. Node DOM-harness verified.
- Production-shaped identity (`whole/webauthn.py`,
  `node_identity.py`): CBOR/COSE parsing, ES256/EdDSA/RS256
  verification, attestation none + packed self, RFC 8949/8032
  vectors, sign-count clone detection; per-node Ed25519 identity
  with pinned keys, signed sync/registry envelopes, rotation
  statements; legacy test-authenticator/body-token modes behind
  explicit flags with warnings. Pure-Python crypto is not
  constant-time; no platform authenticator tested; no attestation
  trust chain/MDS.
- Crownry proof + ecosystem: barber-training graph (106 nodes,
  710 authored lines, simulator 185/185, visual slop 0, 9.98x),
  curriculum + mentorship registry modules (8 total), demo3
  composing 4 modules (0 diagnostics, simulator 110/110), registry
  fragments may carry view/algorithm/notification/subscription/
  clock kinds, gaps in `benchmark/CROWNRY-GAPS.md`.
- Quality gate (`whole/quality.py`, `whole quality --strict`):
  coverage via sys.monitoring on a bounded workload, checker
  mutation spot-checks, docs drift, benchmark guard. Coordinator
  fixed all 5 mutation survivors (W032 handles exhaustiveness,
  W033 declared temporal values, W035 file-policy shape, W038
  tiebreaks/prize_split without bracket) — 72/72 killed.
- Examples rebuilt external+native (381 dist files, 7 products,
  simulator 456/456), BENCHMARK + baselines regenerated, docs site
  rebuilt, release bundle 0.9.0 verified (101 members). Full suite: 1024 tests OK, 1 skipped (real-browser path).


## 0.8.0 — 2026-12-31 (overnight end-to-end build, round 7)

Closing remaining gaps. Local only, nothing
published/pushed/signed up/spent/contacted/registered/downloaded,
zero-dep Python stdlib.

- Language depth 2 (`whole/primitives.py`, `notifications.py`,
  `realtime.py`, checker W031-W037, parser kinds
  notification/subscription/clock): conditional effects
  (`when`/`unless`) + executable guards with safe expression
  evaluator; `Enum[...]` type with exhaustive handling; DateTime +
  date arithmetic; recurring schedules with exceptions;
  File/attachment policy + content-addressed local store;
  notifications primitive (channels, templates, consent re-checked
  at delivery, sandbox ledger + audit); realtime subscriptions,
  in-memory broker, SSE formatting, clock/timer declarations.
  Runtime serves `GET /api/events` SSE for declared channels;
  generated apps subscribe via EventSource.
- Multi-tenancy/federation (`whole/tenancy.py`, `federation.py`):
  tenant-scoped records/roles/identity/sync with isolation attack
  tests (cross-tenant read/write/list/sync/identity bleed refused,
  fail-closed); cross-product operation calls through registry
  contracts — typed validation, consent checked both sides, dual
  audit, in-process + HTTP transports, no internal leakage.
- Tournament completeness (`whole/tournament.py`, W038): seeded
  single/double-elimination brackets with byes and advancement,
  Berger round-robin, Buchholz/cut-1/Sonneborn-Berger/direct
  encounter tiebreaks, prize splitting in integer minor units
  (largest remainder, total exact). Swiss registry module extended
  (BracketMatch/PrizeShare, simulator 30/30, version held 1.0.0);
  LvnChess declares bracket/tiebreak/prize logic, Enum result_code,
  notification, subscription, clock (77 nodes, simulator 116/116).
- Security debt (`whole/app_crypto.py`): header-only tokens by
  default (body tokens only via explicit legacy
  `--allow-body-tokens`); pure-Python AES-GCM proven against
  FIPS-197/NIST vectors + WebCrypto JS envelope cross-verified both
  ways via Node (reference only — not constant-time, documented);
  CSP generation (strict external mode has no unsafe-inline;
  generated apps ship inline-mode CSP meta); `/health` detail only
  when authenticated (runtime + hosted).
- Component/visual depth (`whole/visual_variants.py`, V013-V017):
  dark variants for all 5 skins (every text pair >=4.5:1 both
  modes, measured), density variants with 40px tap floor, RTL
  logical-property conversion (full bundle converts clean),
  reduced-motion CSS/JS, print stylesheet; design syntax
  `dark:`/`density:`/`rtl:`; gallery variant sections; examples
  declare variants and pass visual slop 0.
- Release engineering (`whole/release.py`, `doctor.py`):
  deterministic release bundle (tarball + SHA256SUMS + SBOM +
  manifest, byte-identical, tamper/traversal verification),
  v0.7->v0.8 upgrade migration proof via evolution, `whole
  --version`, `whole doctor` (9 checks), benchmark regression
  guard with committed baselines (`whole benchmark-guard`).
- Examples rebuilt web+native (296 dist files + gallery),
  simulator 271/271, BENCHMARK.md + baselines regenerated.

## 0.7.0 — 2026-12-31 (overnight end-to-end build, round 6)

Closing the documented gaps. Local only, nothing
published/pushed/signed up/spent/contacted/registered, zero-dep
Python stdlib.

- Language (`whole/query.py`, checker W023–W029, parser kinds
  `view`/`algorithm`): computed/derived fields with dependency, cycle
  and type checking (elo/count/sum/average/min/max/arithmetic);
  view/query construct generating UI section + API endpoint + MCP
  tool; composite invariants enforced clause-by-clause; simulator
  unique+overlap guard composition fixed (LvnChess Lesson keeps both
  guards); algorithm capability with contracts, Swiss pairing as
  verified registry module (registry now 6 modules). LvnChess uses
  computed rating/games, composite invariants, Standings view and
  SwissPairing algorithm (72 nodes, simulator 116/116). MCP gains
  `whole_views` and `whole_algorithm`; runtime serves
  `GET /api/views/<name>`.
- Identity completion (`whole/identity_sync.py`, `identity_ui.py`):
  signed identity sync between runtimes (LWW + monotonic revocation +
  tombstones, convergence both directions, forged rejected, expired
  grants cannot resurrect/widen, sessions/credentials never sync);
  generated web identity UI in every build (sign-in-shaped, demo
  authenticator labelled NOT production WebAuthn, capability-aware
  operation visibility); field-level privacy modifiers
  (`public`/`shared`/`private`/`owner_only`) enforced in runtime
  record reads/search.
- Components: popover portal + viewport-edge flip/shift with focus
  return; configurable time-picker minute step; two new skins
  brutalist + warm (five total, contrast-verified, examples declare
  all five); skins gallery (`whole skins-gallery`, every component
  in every skin); component byte budget checker W030 (declared
  `component_budget` = error, default 32KiB threshold = warning);
  table sort buttons survive re-render (found by browser-verify).
- Browser verification (`whole/browser_verify.py`,
  `benchmark/BROWSER-VERIFY.md`): environment probed — node only, no
  Chromium/Firefox/Playwright, nothing downloaded; stronger Node DOM
  harness drives generated apps (keyboard/ARIA/accessible-name
  assertions) across 35 combos: 770 checks, 655 passed, 0 failed,
  115 skipped. Real-browser path exists in code, not run here.
- Docs (`docs/TUTORIAL|REFERENCE|MIGRATION|FAQ.md`): tutorial,
  reference with W-code table generated from checker.py (cannot
  drift; test-enforced), migration guide, FAQ; every docs `.whole`
  sample extracted and checked by tests; docs site includes guides.
- Hardening (`whole/hardening.py`, `benchmark/SECURITY-REVIEW.md`):
  review + fixes with attack tests (MCP sandbox escapes, hosted
  traversal/payload caps, Content-Length/origin/host/rate-limit
  guards incl. runtime, audit redaction, bounded limiter/token
  stores, weak-key floor); SPDX SBOM (`whole sbom`),
  reproducible builds proven byte-identical
  (`whole verify-reproducible`), secrets scan clean
  (`whole scan-secrets`).
- Examples rebuilt web+native (294 dist files, 6 products, simulator
  271/271 total); BENCHMARK.md regenerated (generated lines include
  component system + identity UI; ratios not comparable with v0.5).

## 0.6.0 — 2026-12-31 (overnight end-to-end build, round 5)

Integration hardening + Daniel's component-system requirement. Local
only, nothing published/pushed/signed up/spent/contacted/registered.

- Skins + component system (`whole/components.py`): three built-in
  skins (editorial/soft/technical — distinct shape/type/density/
  motion), 15 tree-shaken Whole components (select, modal, date/time
  pickers, tooltip, toast, menu, tabs, table, input, toggle, slider,
  scrollbar, focus, states), `skin:`/`components:`/`native_override:`
  design syntax, product tokens override skin tokens, checker W021
  (unknown skin/component, mixed skins), visual V012 native-override
  audit, examples skinned, `benchmark/SKINS.md` measured evidence.
  Keyboard/ARIA behaviour exercised in Node DOM-stub tests.
- Identity wired into runtime: persisted identity store in SQLite,
  per-person auth + capability grants/delegation/revocation enforced
  over HTTP, owner-scoped record privacy (fail closed), identity-
  stamped audit, attack tests through real HTTP. CLI
  `whole serve --require-identity`.
- LSP completeness: registry `use` expansion in diagnostics/hover/
  definition, workspace symbols, rename with prepare, code actions
  applying checker repairs; VS Code providers + registryDir setting;
  CLI `whole lsp --registry`.
- LvnChess real-product proof: 70-node graph, check 0 errors,
  simulator 116/116, visual slop 0; `benchmark/LVNCHESS-GAPS.md`
  lists 15 language gaps with proposed constructs.
- Performance: synthetic 1k/5k/10k-node harness (`whole perf`,
  `benchmark/PERF.md`); pipeline 41.6s → 9.1s at 10k nodes (−78%)
  via lookup/caching optimisations; concurrent runtime/HTTP load
  smoke with audit integrity and idempotent retry storms.
- Modules library: inventory, fees (depends on payments), tracking
  verified modules join booking/payments; `registry/demo2.whole`
  composes three modules, 0 diagnostics, simulator 71/71.
- Agent authoring trial (`benchmark/AUTHORING-TRIAL.md`): three fresh
  agents given only a brief + AGENTS.md authored complete products
  (scores 94.08–95.09, simulator 268/268 total). Same-model evidence,
  NOT small-vs-frontier. Struggles fed back into AGENTS.md §12–13 and
  new checker W022 (dead-entity completeness warning).
- Examples rebuilt web+native (294 dist files); benchmark regenerated
  (generated lines now include the component system).

## 0.5.0 — 2026-12-31 (overnight end-to-end build, round 4)

Six lanes + coordinator integration, local only, nothing published,
pushed, signed up, spent or contacted. Zero-dependency Python stdlib.
442 tests green (288 baseline + 154 new).

- **Identity** (`whole/identity.py`, 37 tests): persons, per-product
  actor roles, scoped capability grants, non-escalating delegation with
  cascading revocation, audit identity, per-record owner-scoped privacy
  + sharing, passkey-shaped challenge flow (HMAC test authenticator,
  explicitly not production WebAuthn), JSON state export/import.
- **Registry dependencies + evolution** (`whole/evolution.py`, 44 tests):
  semver range resolution, transitive closure, conflict/cycle/missing
  structured errors (EV001-EV008), hosted fetch installing dependencies
  first; graph diff, field rename detection + explicit hints, generated
  migration (dict + SQLite, idempotent, rollback snapshot), verify proof.
  Coordinator: registry manifests may declare ranges; hosted
  `GET /registry/modules/<name>?version=`; CLI `whole resolve`, `whole diff`.
- **Editor tooling** (`whole/formatter.py`, `whole/lsp.py`,
  `editors/vscode/`, 40 tests): canonical idempotent formatter preserving
  comments and `use` lines; LSP over stdio (diagnostics/hover/completion/
  definition/symbols/formatting, UTF-16 positions); VS Code grammar +
  zero-dependency LSP client skeleton. CLI `whole fmt`, `whole lsp`.
  Examples formatted canonically.
- **Proof products + fuzzing** (17 tests): school-fees (34 nodes,
  simulate 43/43) and logistics (35 nodes, simulate 49/49), both 0 checker
  errors, visual slop 0; 840 seeded mutation cases. Coordinator fixed the
  fuzz-found bugs: checker crash on list-valued actor, type-corrupt graph
  crashes, simulator resurrecting cancelled records, depth treating
  `failed` as terminal even when the lifecycle continues past it.
- **Native depth** (`whole/native_assets.py`, 16 tests, wired into
  `whole native`): toolchain probe (this env: node 24/npm only),
  per-platform honest assessment, stdlib PNG icon sets incl. maskable,
  store listing/screenshot-spec/privacy-draft generation, Electron/Tauri
  scaffolds (syntax-checked with node; no binary built, nothing downloaded).
- **Launch readiness pack** (goal files/): LAUNCH-DECISIONS.md,
  DEMO-SCRIPT.md, PITCH.md. Nothing registered or filed.
- Examples rebuilt web+native incl. school-fees/logistics (245 dist
  files); BENCHMARK.md regenerated: 5 built products, density 6.78-11.12x,
  simulator 17/17+22/22+24/24+43/43+49/49; docs site 11 pages.

## 0.4.0 — 2026-12-31 (overnight end-to-end build, round 3)

Six lanes, integrated and verified (288 tests green). Four lane workers
hit inference rate limits; the coordinator built those lanes directly.
Local only: nothing published, pushed, signed up, spent or contacted.

- **Security hardening** (`whole/security.py`): token expiry +
  revocation (runtime + TokenStore), HMAC sync-event signing with
  forged/unsigned import rejection, registry manifest signing at
  publish / verification at install, MCP `whole_apply_patch` path
  sandbox (`WHOLE_MCP_ROOT`), runtime rate limits + secure headers.
  Key handling documented: env or 0600 key file, never committed.
  Attack tests: forged sync event, revoked/expired token, tampered
  signed module, path escape.
- **Payments + consent mandates** (`whole/payments.py`): provider
  adapter interface, deterministic local sandbox ledger (no real
  money, no network), charge/refund/payout through consent mandates
  with per-transaction/total limits, expiry, revocation, idempotency
  and audit; HMAC-verified webhook-shaped callbacks (duplicate-safe,
  forgery rejected); Paystack/Flutterwave unconfigured skeletons, no
  keys, no network in tests.
- **Hosted sync + registry** (`whole/hosted.py`): stdlib HTTP sync
  push/pull and registry list/install with bearer auth and optional
  event signing; two-node convergence over real HTTP in tests.
  CLI: `whole hosted`.
- **Language depth** (`whole/depth.py`): `where`-clause mutation
  targeting (ambiguous matches refused), balance/sum + required-field
  + lifecycle-transition invariants enforced in the runtime, workflow
  execution with retries and failure/compensation paths, budget
  enforcement in runtime telemetry (W020, `GET /api/telemetry`).
- **Playground + packaging**: `pyproject.toml` (`pip install -e .`
  gives `whole`), local web playground (graph, diagnostics/repairs,
  simulation, generated preview; verified over HTTP), static docs
  site from README/AGENTS/examples. CLI: `whole playground`,
  `whole docs`.
- **Authoring repair-loop trial** (`whole/repair_loop.py`,
  `benchmark/REPAIR-TRIAL.md`): scripted deterministic repair loop
  took 4 fragmentary starts to 0 errors + passing simulation in
  8–16 rounds (50 total). Explicitly NOT small-vs-frontier model
  results; no models run. AGENTS.md updated from its recommendations.
- Examples rebuilt (web + native, 51 files), BENCHMARK.md regenerated:
  density 8.83–11.12×, simulator 17/17, 22/22, 24/24, broken refused.

Honest limits: payments sandbox-only (provider choice still open);
signing is shared-key HMAC, opt-in; hosted registry install does not
auto-fetch dependencies; native iOS/Android still stubs + checklists;
visual checks static; headline small-model claim unproven until real
model runs. See README.

## 0.3.0 — 2026-12-31 (overnight end-to-end build, round 2)

Six parallel lanes, integrated and verified (231 tests green):

- **Typed semantics** (`whole/typed.py`): typed fields/inputs (Money,
  Quantity, TimeRange, Email, Phone, …; `unique`/`nonneg` modifiers),
  effect grammar `increment/decrement/set/append` + multi-clause atomic
  effects, true interval-overlap / uniqueness / never-negative invariant
  enforcement in checker (W016–W019), simulator, runtime and generated
  JS. Inventory SellItem now decrements stock; oversell refused.
- **Local-first sync** (`whole/sync.py`): event-log replication between
  two runtimes, Lamport stamps, actor/consent/audit metadata, idempotent
  import, offline queue, deterministic conflict resolution incl.
  overlapping TimeRange double-bookings. CLI: `whole sync`.
- **Verified registry** (`whole/registry.py`, `registry/`): capability
  modules (booking, payments) with contracts, provenance hash,
  SBOM-style manifest; checker+simulator gate before listing/install;
  `use <capability>` expansion in every CLI command. Demo checks with
  0 diagnostics, simulator 18/18.
- **Import/eject** (`whole/interop.py`): OpenAPI JSON → `.whole`
  (0 checker errors on sample); graph → conventional readable server +
  web code with no Whole dependency. CLI: `whole import`, `whole eject`.
- **Visual verification** (`whole/visual.py`): contrast/spacing/type/
  overflow/tap-target/focus/label checks + anti-slop similarity score
  (static DOM/CSS; no headless browser available). Generated examples
  pass, slop 0. Generator spacing/tap-target/button-contrast fixed in
  integration. CLI: `whole visual`.
- **Headline benchmark protocol** (`whole/model_benchmark.py`,
  `benchmark/`): pre-registered 4-arm small/frontier × Whole/conventional
  protocol, 3 briefs + hidden checklists, automated scoring, labelled
  dry run (examples 89–97, broken 7.3). No model APIs called.
- Examples rebuilt (web + native), BENCHMARK.md regenerated: density
  8.8–11.1×, simulator 17/17, 22/22, 24/24.

Honest limits: sync peers trusted (no signatures); registry local-only,
hash not signing; visual checks static estimates; import JSON-only;
eject in-memory + payment stub; headline small-model claim unproven
until real model runs. See README.

## 0.2.0 — 2026-12-30 (overnight end-to-end build)

Six parallel lanes, integrated and verified (108 tests green):

- **General lowering**: booking template replaced with generic generation
  from any graph (entities→data/forms/tables, operations→executable
  actions with validation/permission/failure/offline/audit,
  journeys→navigation, design tokens→UI, invariant-derived duplicate
  guards). New examples: `inventory.whole` (CornerShop),
  `clinic.whole` (ClinicDesk); barbershop unchanged and working.
  Simulator generalised to mirror the lowering rules.
- **Runtime/server** (`whole/runtime.py`): stdlib HTTP + SQLite operation
  API, scoped actor tokens, permission + inheritance, validation,
  append-only audit/event log, idempotency keys, consent
  grants/limits/revocation. CLI: `whole serve`.
- **Agent interface** (`whole/mcp_server.py`): MCP over stdio with
  read/check/diagnostics/propose-patch/apply-patch/simulate/build/
  author-guide tools. `AGENTS.md` authoring guide for any agent;
  `schema/whole-graph.schema.json` for constrained generation.
  CLI: `whole mcp`.
- **Whole Native** (`whole/native.py`): installable PWA (manifest,
  service worker, offline page, icon), deep-link map, Swift App Intents
  + Kotlin AppFunctions stubs, per-target packaging/signing/store
  checklists. CLI: `whole native`.
- **Checker depth**: W009–W015 (consent, workflow, budget, references,
  design contrast/anti-slop drift, extends cycles, integration/logic).
- **Benchmark** (`whole/benchmark.py`, `BENCHMARK.md`): authored vs
  generated lines, completeness, checker/simulator pass per example.
  CLI: `whole benchmark`.
- Examples built into `dist/{barbershop,inventory,clinic}/` incl.
  `native/` packages (51 files).

Honest limits: effect grammar is create/move/mark; runtime auth is
local-dev grade; no real payments/sync; native iOS/Android are stubs +
checklists, desktop is PWA-install + checklist. See README.

## 0.1.0 — 2026-12-30

First proof: parser + graph core, scope checker W001–W008,
booking-shaped web generator, MCP/API manifests, simulator, CLI
(check/graph/build/simulate), 7 tests. 82-line barbershop example built
a working booking app; broken example refused with structured repairs.

