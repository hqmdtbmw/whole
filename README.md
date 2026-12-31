# Whole v1.0 (codename) — 1.0.0-rc7, open source

<p>
  <a href="https://github.com/hqmdtbmw/whole/actions/workflows/ci.yml"><img src="https://github.com/hqmdtbmw/whole/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/hqmdtbmw/whole/blob/HEAD/LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-blue.svg" alt="License: Apache-2.0"></a>
  <a href="https://github.com/hqmdtbmw/whole"><img src="https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-blue.svg" alt="Python 3.11 | 3.12 | 3.13"></a>
</p>

A whole-product graph language for AI agents. The program is the system:
product, actors, entities, operations, journeys, surfaces, design,
policies, consent, workflows, budgets and unknowns in one graph. The
compiler refuses fragments. Any model, even the smallest, should build
complete beautiful products because the reasoning lives in the language
and compiler.

Editions share one core: **Whole Web** (browser products), **Whole
Native** (installed products: PWA + App Intents/AppFunctions stubs +
per-target packaging checklists) and **Whole Systems** (services,
daemons, driver/kernel-module-shaped contracts ejecting to C/Rust/WAT;
see docs/SYSTEMS.md — a compiler layer, not a bootable kernel).

**Open source:** Daniel decided 31 Dec 2026 that Whole is open source.
This tree is publish-ready under Apache-2.0 (LICENSE, LICENSING.md,
CONTRIBUTING.md, GOVERNANCE.md, SECURITY.md); the public launch and
final name are still Daniel's to confirm — nothing here is published
yet. Honest status: the small-model headline claim is **unproven**
(protocol + decision pack ready, zero model runs), payments are
sandbox-only, native store binaries do not exist yet.

## Run it (Python 3, zero dependencies)

```bash
cd whole-lang
python3 -m whole check     examples/barbershop.whole
python3 -m whole simulate  examples/clinic.whole
python3 -m whole build     examples/inventory.whole --out dist/inventory
python3 -m whole native    examples/barbershop.whole --out dist/barbershop/native
python3 -m whole serve     examples/barbershop.whole --port 8765 --db whole.db
python3 -m whole mcp       # MCP server over stdio, for agents
python3 -m whole benchmark examples --out BENCHMARK.md
python3 -m whole visual    examples/barbershop.whole  # design/anti-slop checks
python3 -m whole registry-list                        # verified capabilities
python3 -m whole check     registry/demo.whole        # `use booking` + `use payments`
python3 -m whole sync      examples/barbershop.whole --db-a a.db --db-b b.db
python3 -m whole import    tests/fixtures/paws_clinic_openapi.json --out /tmp/imported.whole
python3 -m whole eject     examples/barbershop.whole --out /tmp/ejected
python3 -m whole model-benchmark briefs               # headline benchmark protocol
python3 -m whole playground                           # paste .whole: graph/diagnostics/simulate/preview
python3 -m whole demo                                 # landing + tour + playground + examples + skins + registry
python3 -m whole systems-check examples/tinyos.whole  # Whole Systems capability/safety checks
python3 -m whole systems-eject examples/tinyos.whole --out dist-systems
python3 -m whole import-format sql schema.sql --out imported.whole
python3 -m whole export-format openapi examples/barbershop.whole
python3 -m whole adapter-check adapter.json           # legacy adapter validation
python3 -m whole resilience limits                    # resource limits / errors / a11y audits
python3 -m whole compat graph.json                    # schema version + migration report
python3 -m whole docs --out docs-site                 # static docs site
python3 -m whole hosted examples/barbershop.whole     # sync + registry over HTTP
python3 -m whole repair-trial                         # scripted repair-loop evidence (no models)
python3 -m whole fmt examples/clinic.whole --check     # canonical formatting
python3 -m whole lsp                                  # language server (editors/vscode)
python3 -m whole diff old.whole new.whole              # graph diff + migration plan
python3 -m whole resolve booking payments             # dependency resolution
python3 -m whole perf --scales 1000,5000,10000        # scale benchmark (benchmark/PERF.md)
python3 -m whole serve examples/barbershop.whole --require-identity --db whole.db  # per-person identity mode
python3 -m whole check registry/demo2.whole           # inventory + payments + tracking composed
python3 -m whole build examples/school-fees.whole --out dist/school-fees
python3 -m whole build examples/logistics.whole --out dist/logistics
python3 -m whole skins-gallery --out skins.html       # every component in every skin
python3 -m whole browser-verify                       # generated apps driven (DOM harness)
python3 -m whole sbom dist/inventory --out sbom.spdx.json
python3 -m whole verify-reproducible examples/inventory.whole
python3 -m whole scan-secrets .
python3 -m whole --version
python3 -m whole doctor                          # environment diagnosis
python3 -m whole release 1.0.0-rc7 --out release     # deterministic bundle + checksums + SBOM
python3 -m whole benchmark-guard                 # regression guard vs baselines
python3 -m whole quality --strict                # coverage/mutation/drift gate
python3 -m whole build examples/clinic.whole --single-file  # legacy inline build
python3 -m whole serve examples/clinic.whole --multi-tenant --scheduler
python3 -m whole registry-verify booking         # verify one module
python3 -m whole registry-publish path/to/module # gate, then publish
python3 -m whole registry-install booking --out my-app/registry
python3 -m whole check registry/demo3.whole      # curriculum+mentorship+booking+payments
python3 scripts/dev_setup.py                          # contributor setup check (installs nothing)
python3 -m whole eject-ts examples/inventory.whole --out /tmp/ts-server  # TypeScript server skeleton
python3 -m whole migrate-sql old.whole new.whole --out /tmp/migration    # forward/rollback SQL
python3 -m whole docker examples/clinic.whole --out /tmp/docker          # Dockerfile + compose
python3 -m whole attest-demo                          # signed-release attestation demo
python3 -m whole build examples/savings-circle.whole --out dist/savings-circle
python3 -m whole build examples/farm-escrow.whole --out dist/farm-escrow
python3 -m whole ibog-export examples/inventory.whole --out bundle.json  # iBOG flagship bundle
python3 -m whole ibog-validate bundle.json
python3 -m whole ibog-import bundle.json --out imported.whole
pip install -e .                                      # gives the `whole` CLI
python3 -m unittest discover -s tests
```

Agents: load [AGENTS.md](AGENTS.md) before authoring `.whole`, or connect
to `python3 -m whole mcp` and use the `whole_*` tools. Graph JSON schema
for constrained generation: `schema/whole-graph.schema.json`.

## What's inside

- **Parser + graph core** — canonical form, stable IDs, tiny construct set.
- **Scope checker W000–W038** — entities need lifecycle/invariant/privacy;
  operations need actor/input/effect/failure; journeys need
  empty/error/offline; design needs palette/type/voice/motion decisions
  (defaults do not compile) plus WCAG contrast and anti-slop drift checks;
  money needs a Money policy and consent; consent/workflow/budget/
  integration/logic nodes are validated; references must resolve.
  Diagnostics are structured `{code, node, impact, repair}`.
- **General Whole Web lowering** — any graph: entities become data +
  forms/tables, operations become executable actions with validation,
  actor permission, declared failure messages, offline queue and audit;
  journeys become navigation; design tokens drive the UI. Duplicate
  guards are derived from declared invariants. Proven on three different
  product shapes with no compiler changes: barbershop, inventory/shop,
  clinic.
- **Runtime/server** — stdlib HTTP + SQLite: operation API with scoped
  actor tokens, permission checks (incl. actor inheritance), validation,
  append-only audit/event log, idempotency keys, consent grants/limits/
  revocation. `POST /api/operations/<Name>`, `GET /api/records/<Entity>`,
  `GET /api/audit`, `GET /api/graph`.
- **Agent interface** — MCP over stdio: read graph, check, diagnostics,
  propose/apply patches, simulate, build, author guide.
- **Whole Native** — installable PWA (manifest, service worker, offline
  page, icon), deep-link map, Swift App Intents and Kotlin AppFunctions
  stubs per operation, Windows/macOS/Linux/iOS/Android packaging,
  signing and store checklists.
- **Simulation twin** — generic scenarios mirror the lowering rules:
  journey branches, create/duplicate/cancel guard flow, transitions.
- **Typed semantics** — `fields: [sku: Text unique, price: Money,
  stock: Quantity, slot: TimeRange, email: Email]`; effects
  `create/move/mark/increment/decrement/set/append` (multi-clause with
  `;`, atomic); true interval-overlap, uniqueness and never-negative
  invariants enforced in checker, simulator, runtime and generated JS.
  Selling decrements stock; overselling is refused and changes nothing.
- **Local-first sync** (`whole/sync.py`) — event-log replication between
  two runtimes: Lamport-stamped events with actor/consent/audit,
  idempotent import, offline queue, deterministic conflict resolution
  (earliest create wins; overlapping double-booking loser is cancelled
  and auditable, never silently lost). Two nodes converge to identical
  state hashes. CLI: `whole sync`.
- **Verified capability registry** (`registry/`) — modules are graph
  fragments + contracts + provenance hash + SBOM-style manifest; the
  gate requires 0 checker errors and full simulator pass before
  listing/install. `use booking` / `use payments` lines expand from the
  registry in any CLI command. Demo: `registry/demo.whole` (0
  diagnostics, simulator 18/18).
- **Import/eject** (`whole/interop.py`) — OpenAPI JSON → `.whole`
  (checks clean, unknowns for auth/payment decisions); graph →
  conventional readable Python server + web front-end a human team can
  own, no Whole dependency. CLI: `whole import`, `whole eject`.
- **Visual verification** (`whole/visual.py`) — static DOM/CSS analysis
  (no headless browser in this environment): contrast, spacing grid,
  type scale, overflow, tap targets, focus, labels, token drift, and a
  weighted anti-slop similarity score with named tells. Generated
  examples pass with slop score 0. CLI: `whole visual`.
- **Language depth 2 + tenancy + variants (v0.8)** — conditional
  effects/guards, Enum, DateTime/recurrence, File policy,
  notifications, realtime SSE/clocks (W031-W038); tenant isolation
  and federation contracts with dual audit; tournament brackets/
  tiebreaks/prize splits; header-only tokens, AES-GCM/WebCrypto
  envelope, CSP, authenticated health; dark/density/RTL/
  reduced-motion/print variants contrast-verified; release bundle,
  doctor and benchmark guard. See CHANGELOG 0.8.0.
- **Benchmark** — authored vs generated lines, completeness, checker and
  simulator pass for every example. See [BENCHMARK.md](BENCHMARK.md).
- **Headline benchmark protocol** (`benchmark/`) — pre-registered
  small-vs-frontier × Whole-vs-conventional protocol, 3 briefs with
  hidden checklists, automated scoring harness and a labelled dry run.
  No model runs yet; that needs real models under the protocol.
- **Security hardening** (`whole/security.py`, v0.4) — runtime tokens
  expire and can be revoked; sync events can be HMAC-signed
  (`WHOLE_SYNC_KEY` env or 0600 key file, never committed) and forged/
  unsigned imports rejected; registry modules can be signed at publish
  and verified at install; MCP `whole_apply_patch` is sandboxed to
  `WHOLE_MCP_ROOT`; HTTP servers rate-limit (429) and send secure
  headers. Attack tests cover forged sync events, revoked/expired
  tokens, tampered signed modules and path escape.
- **Payments + consent mandates** (`whole/payments.py`, v0.4) —
  provider adapter interface with a deterministic local sandbox
  ledger (no real money, no network); charge/refund/payout only
  through consent mandates (actor, operations, per-transaction/total
  limits in minor units, currency, expiry, revocation) with
  idempotency and audit; webhook-shaped callbacks HMAC-verified
  locally, duplicates idempotent, forgeries rejected.
  Paystack/Flutterwave adapters are unconfigured skeletons: no keys,
  no network calls, they refuse until a reviewed integration lands.
- **Hosted sync + registry** (`whole/hosted.py`, v0.4) — stdlib HTTP
  sync push/pull between runtimes and registry list/install over HTTP,
  bearer auth on both (`WHOLE_HOSTED_TOKEN`), optional event signing;
  two-node convergence over real HTTP is tested. CLI: `whole hosted`.
- **Language depth** (`whole/depth.py`, v0.4) — explicit mutation
  targeting (`decrement Item.stock by quantity where sku = sku`;
  ambiguous matches refused), balance/sum + required-field +
  lifecycle-transition invariants compiled to enforcement, workflow
  execution (trigger → steps → retries → failure/compensation), and
  budget enforcement in runtime telemetry (W020 when blown,
  `GET /api/telemetry`).
- **Playground + packaging** (v0.4) — `pyproject.toml` so
  `pip install -e .` gives the `whole` CLI; local web playground
  (paste `.whole`, graph, diagnostics with repairs, simulation,
  generated preview); static docs site from README/AGENTS/examples.
  CLI: `whole playground`, `whole docs`.
- **Authoring repair-loop trial** (`benchmark/REPAIR-TRIAL.md`, v0.4) —
  a deterministic scripted agent repaired 4 fragmentary starts
  (3 benchmark-brief skeletons + broken.whole) to 0 errors + passing
  simulation in 8–16 rounds each (50 total). This is
  diagnostic-usability evidence only, explicitly NOT
  small-vs-frontier model results; no models were run.

## Examples (all in `dist/<name>/` with `native/` inside)

| Example | Product | Authored lines* | Generated lines | Ratio | Simulator |
|---|---|---:|---:|---:|---:|
| barbershop | Barbershop booking | 81 | 2384 | 29.43× | 17/17 |
| inventory | CornerShop inventory/sales | 106 | 2307 | 21.76× | 22/22 |
| clinic | ClinicDesk appointments | 101 | 2611 | 25.85× | 24/24 |
| school-fees | School fees + mandates | 202 | 2904 | 14.38× | 43/43 |
| logistics | ParcelDesk delivery | 213 | 3155 | 14.81× | 49/49 |
| lvnchess | Chess club/tournaments | 495 | 5330 | 10.77× | 116/116 |
| crownry | Barber-training academy | 710 | 7470 | 10.52× | 185/185 |
| farm-escrow | Produce escrow, enforced money | 183 | 3047 | 16.65× | 77/77 |
| savings-circle | Ajo/esusu rotation, enforced money | 130 | 2510 | 19.31× | 48/48 |
| tinyos | Tiny OS-shaped systems proof | 256 | 2724 | 10.64× | 40/40 |
| broken | deliberately fragmentary | 23 | — | refused | — |

\* Non-empty, non-comment. Generated = web app + manifests. Honest
caveats in BENCHMARK.md; generated lines now include the component
system + identity UI, so ratios are not comparable with v0.5. Density,
not yet the small-vs-frontier model benchmark.

## v1.0.0-rc7 additions

- **Money remaining prose, enforced** — cumulative mandate
  `total_limit_field` over a declared usage history, `pool`
  pooled-sum equality (payout = this cycle's confirmed
  contributions), escrow delivered-ratio derivation
  (`delivered=`/`ordered=`, exact rational, floored to 2dp,
  declared percentage cross-checked), and own-records scoping
  (`own_field=`/`own=`/`own_context=person`) on money
  prerequisites; identical in simulator, runtime and generated
  web, attacks refused. See docs/MONEY.md, AGENTS.md §20/§22.
- **rc6 suite discrepancy fixed honestly** — the rc6 green report
  was wrong: three tests failed on re-run (stale consent
  assumptions after W046/barbershop Pay coverage, missing
  `SyncNode.grant_consent`). Fixed without weakening consent;
  ejected barbershop now proves 403-before-grant then paid.
- **Authoring round 5** — same briefs, blind, guide only:
  84/85/84, mean 84.3 vs round 4's 82.7, simulate clean.
  benchmark/AUTHORING-TRIAL-R5.md. Same-model evidence;
  pre-registration re-issued v6.
- **Flake hunt** — repeated/reordered subsets green; SSE live-push
  test now waits on a heartbeat barrier instead of a fixed sleep.

## v1.0.0-rc6 additions

- **Money depth 2** — record-lookup deposit (requirement read from
  stored terms), per-order split percentages from inputs/record
  fields, cross-entity amount equality (`equals`, W044), escrow
  partial-release proportion caps, mandate-record gating (`mandate`,
  W045); enforced identically in simulator, runtime and generated
  web, attacks refused. Round-3 products rebuilt on the new forms
  (benchmark/round3-rebuilt/). See docs/MONEY.md, AGENTS.md §20.
- **Consent completeness (W046)** — declared money movement with no
  covering consent node is an error; inferred money movement
  uncovered beside other consent is a warning; payer-present flows
  declare a justified `consent_exemption: "cash_at_counter: …"`.
  Barbershop Pay and inventory TakePayment fixed; all examples
  audited.
- **Authoring round 4** — same harder briefs, fresh blind agents,
  guide only: self-scores 82/84/82, mean 82.7 vs round 3's 80.7,
  simulate clean across all three. See
  benchmark/AUTHORING-TRIAL-R4.md. Same-model evidence, not
  small-vs-frontier; pre-registration re-issued v5.
- **Hosted runtime readiness** — deployment checklist/runbook
  (docs/HOSTED.md), executable backup/restore drill with signed
  manifests and corrupt-backup refusal, observability dashboard
  data + static HTML, deployment preflight. CLI: `whole backup`,
  `backup-verify`, `restore`, `dashboard`, `preflight`. Readiness,
  not a launched service; backups signed, not encrypted.
- **Final-candidate audit** — 1.0.0 gate checklist with evidence
  per gate (benchmark/FINAL-CANDIDATE-AUDIT.md); remaining gates
  are Daniel decisions and external verification, listed there.

## v1.0.0-rc5 additions

- **Money-rules enforcement** — `money:` rules on operations,
  enforced identically in simulator, runtime and generated web
  before any effect runs: double-entry ledger (W039), escrow
  hold/release conditions (W040), exact largest-remainder splits
  (W041), rotation order (W042), deposit-before-service (W043).
  Attack scenarios refused in tests across all three surfaces.
  Examples savings-circle (45/45) and farm-escrow (62/62) rebuilt
  from the round-2 briefs. See AGENTS.md §20, docs/REFERENCE.md.
- **Authoring round 3** — same harder briefs, fresh blind agents,
  guide only: self-scores 82/78/82, mean 80.7 vs round 2's 76.7,
  money rules now enforced constructs with passing attacks. See
  benchmark/AUTHORING-TRIAL-R3.md. Same-model evidence, not
  small-vs-frontier; pre-registration re-issued v4.
- **Payments provider readiness** — Paystack + Flutterwave adapters
  complete against documented API shapes, mock-server tested,
  webhook signature + replay protection, refuse unless explicitly
  configured. No keys, no network, no real money; provider choice
  still Daniel's. See docs/PAYMENTS.md.
- **iBOG flagship** — integration spec (goal files
  IBOG-FLAGSHIP.md) + Whole-side bundle hook:
  `whole ibog-export|ibog-validate|ibog-import`, round-trip tested,
  consent summary surfaces money operations without consent. See
  docs/IBOG.md. iBOG software itself untouched.
- **Launch assets** — social preview image, demo GIF + storyboard,
  final announcement drafts (launch/, goal files). Nothing posted.
- **Quality** — money mutation spot-checks 28/28 killed after
  survivor tests, rc5 module coverage 85.1% combined, docs drift 0.

## v1.0.0-rc4 additions

- **First-contributor experience** — docs/QUICKSTART.md verified
  from a clean copy, examples/README.md gallery with measured
  numbers, 12 scoped good-first-issue seeds, scripts/dev_setup.py.
- **Authoring round 2** — three blind agents on harder multi-actor
  money+offline briefs scored 78/76/76 (round 1: 94-95 on easier
  briefs); struggles fed into AGENTS.md §19 and a simulator
  guard-recognition fix. See benchmark/AUTHORING-TRIAL-R2.md.
  Same-model evidence, not small-vs-frontier.
- **Interop depth** — `whole eject-ts` TypeScript server skeleton
  (+ runnable JS twin, auth/consent/effects marked STUB),
  `whole migrate-sql` forward/rollback DDL, `whole docker`
  Dockerfile/compose generation. See docs/INTEROP-RC4.md.
- **Attestation** — in-toto/SLSA-shaped SBOM attestation chain,
  signed and verified with tamper/wrong-key/expiry/replay refusal;
  `whole attest`, `whole attest-verify`, `whole attest-demo`. See docs/ATTESTATION.md.
- **Quality** — coverage-targeted tests (bootimage/formatter/doctor
  0% -> 86-98% on the bounded workload), mutation spot-check
  12/12 killed after survivor tests, docs drift 0, two real bugs
  fixed (formatter Enum fields, doctor node-version).

## v1.0.0-rc3 additions

- **Publish-ready** — GitHub private vulnerability reporting route,
  clone URL, badges, CI (Python 3.11/3.12/3.13) and release
  workflows for github.com/hqmdtbmw/whole.
- **Systems depth 2** — WASM floats/memory/imports and operation
  bodies lowered to WASM (Node-executed vs Python evaluator), C
  runtime persistence across processes, driver fault injection.
- **Native audits** — `whole native --audit`: PWA installability,
  Tauri/Electron scaffold completeness, typed App Intents /
  AppFunctions stubs with consent marking. See docs/NATIVE.md.
- **Registry readiness** — threat model
  (docs/REGISTRY-THREAT-MODEL.md), signed publish/install
  verification demo, rate/abuse limits, typosquat + rollback
  refusal. No public registry exists yet.
- **Benchmark** — pre-registration re-issued v2 with current
  hashes and a drift guard; claim still unproven, zero model runs.
- **Quality** — interchange fuzz round 2 (1,515 cases; five bugs
  found and fixed), coverage-targeted tests, accessibility fixes.

## v1.0.0-rc2 additions

- **Systems depth** — real `.wasm` binary encoder (Node-instantiated
  in tests), C runtime library compiled+run under gcc, Rust skeleton
  shape-checked (rustc absent here), boot-image-shaped artifact
  labelled NOT a bootable kernel, driver sandbox simulation.
  `whole wasm-encode|systems-runtime|systems-bootimage`.
- **Compatibility behaviour** — importers carry SQL constraints,
  GraphQL directives, protobuf field numbers, OpenAPI security;
  legacy adapter runtime executes over HTTP with consent, audit,
  idempotency and rollback (localhost mock proven).
- **Benchmark pilot** — `whole benchmark-pilot` dry-runs the scoring
  pipeline with a frozen pre-registration hash. Pilot only: the
  small-vs-frontier claim remains unproven, zero model runs.
- **Performance** — 10k-node pipeline 5.462s (was 9.693s rc1
  same-session, 9.140s v0.6); see benchmark/PERF-RC2.md.
- **Docs** — cookbook (10 verified recipes), architecture,
  security model, RFC process with RFC 0001 (schema 1.0).

## v1.0.0-rc1 additions

- **Open source, publish-ready** — Apache-2.0 LICENSE + LICENSING.md
  (why Apache over MIT/GPL; Daniel can switch before publishing),
  NOTICE, CONTRIBUTING, CODE_OF_CONDUCT, SECURITY, GOVERNANCE,
  issue/PR templates, .gitignore, OPEN-SOURCE-AUDIT.md (scan-secrets
  clean, publish checklist). Not yet published: final name + launch
  confirmation are Daniel's.
- **Whole Systems edition** (`whole/systems.py`, `whole
  systems-check|systems-eject`, examples/tinyos.whole sim 40/40) —
  service/daemon/driver/kernel-module/FFI contracts with capability
  bounds and safety contracts (SYS001-SYS013), eject to C (compiled
  and run in tests), Rust no_std skeleton, WAT module, FFI manifest.
  Plainly: no bootable kernel; that is a multi-year toolchain and
  hardware effort.
- **Compatibility with everything** (`whole/interchange.py`, `whole
  import-format|export-format|adapter-check`) — import SQL DDL,
  GraphQL SDL, Protocol Buffers, JSON Schema, CSV (plus OpenAPI);
  export OpenAPI, GraphQL, SQL, TypeScript types, MCP and A2A
  manifests; round-trip tested; legacy adapter construct wraps
  existing systems as consent/audit-checked operations.
- **Stability freeze** (`whole/compat.py`, `whole compat`,
  docs/COMPATIBILITY.md) — graph schema v1 frozen, pre-1.0 migration,
  CLI/API/MCP compatibility + deprecation policy, golden-file hashes
  for generated output of all 8 clean examples.
- **Crownry P0 fixed** — bounded invariants compose with increment
  effects in the simulator (bounded-aware seeding, anti-poisoning);
  all four restored caps enforce, Crownry sim 185/185.
- **Demo** — `whole demo` serves landing + guided tour + playground +
  examples + skins gallery + registry locally; honest claims only.
- **Hardening round 2** (`whole/resilience.py`, `whole resilience`) —
  chaos tests (corrupt DB, disk-full atomicity, duplicate sync
  storms, clock skew, huge inputs), resource-limit inventory,
  error-message and accessibility audits; sync event validation,
  LSP Content-Length cap, CLI source cap and runtime composite
  invariant enforcement fixed from its findings.
- **Benchmark decision pack** (goal files) — costed small-vs-frontier
  options (recommended ~$17 expected API + reviewer time is the real
  cost), pre-registration ready to freeze, blind scoring sheets.

## v0.9 additions

- **Runtime wiring** — tenancy enforced on every runtime path
  (records/operations/views/audit/sync/identity; cross-tenant is
  404-shaped), federation calls from operations (contract, consent
  both sides, dual audit, atomic by default), notifications
  delivered from operation effects through the sandbox ledger with
  consent re-checked, live SSE with replay log + `Last-Event-ID`
  resume, clock/schedule execution in runtime (`tick`/scheduler,
  idempotent per occurrence).
- **External-asset apps** — build/native emit `app.css`/`app.js`
  with SRI integrity and strict CSP (no unsafe-inline) by default;
  `--single-file` legacy mode remains; byte budgets in
  `asset-manifest.json` (external is slightly larger first-load;
  the win is CSP + caching, measured honestly).
- **Encrypted storage** — design `encrypt_storage: true` routes
  save/load through the WebCrypto envelope (PBKDF2 + AES-GCM) with
  passphrase UX, rotation and opt-in recovery key; render gated
  until unlock, plaintext DOM cleared on lock.
- **Production-shaped identity** — WebAuthn verifier (CBOR/COSE
  parsing, ES256/EdDSA/RS256, attestation none + packed self, RFC
  test vectors) and per-node Ed25519 identity with pinned keys and
  rotation statements; legacy test-authenticator/body-token modes
  behind explicit flags with warnings. Pure-Python crypto is not
  constant-time; no platform authenticator tested yet.
- **Crownry proof + ecosystem** — barber-training graph (106 nodes,
  simulator 185/185, slop 0), curriculum + mentorship modules
  (8 total), demo3 composing 4 modules clean, gaps in
  `benchmark/CROWNRY-GAPS.md`.
- **Quality gate** — `whole quality`: coverage (subset workload),
  checker mutation spot-checks (72/72 killed after fixing the 5
  survivors), docs drift, benchmark guard; `benchmark/QUALITY.md`.

## Honest limits

- Invariant prose enforcement covers uniqueness, non-overlap,
  never-negative, balance/sum, required-field and transition shapes;
  other prose stays declarative. Mutation targeting has explicit
  `where` clauses; without one, identification is still heuristic
  (input named after the entity, then field/id match).
- Runtime auth is local-dev grade: role-scoped tokens with expiry and
  revocation, but no per-person identity; the token-minting endpoint
  must stay on localhost or be disabled. Payments are sandbox/mandate
  logic only — no real money, provider choice still Daniel's. Sync
  signing and hosted bearer auth are opt-in via env keys; without
  them, peers are trusted as before. Only uniqueness/overlap-shaped
  invariants are repaired by sync conflict resolution.
- Native: PWA is real once hosted on HTTPS (SVG icon only; some stores
  want PNG sets). iOS/Android are stubs + checklists — no binaries,
  signing, accounts or store submissions. Desktop is PWA-install +
  checklist.
- Privacy: per-record owner-scoping plus field-level modifiers
  (`private`/`owner_only`/`shared`) enforced in identity mode; the
  generated identity UI is demo/test-authenticator shaped, NOT
  production WebAuthn, and capability hiding is display-only (runtime
  re-checks).
- Registry can be hosted over HTTP locally, but there is no public
  registry service; signing is HMAC with a shared key, not public-key
  identity. Hosted registry install does not auto-fetch dependencies.
  Visual checks are static CSS estimates, not measured layout. Import
  is OpenAPI JSON only; eject store is in-memory with a payment stub.
  The repair-loop trial is scripted evidence about diagnostics, not
  model performance. The small-vs-frontier headline claim is unproven
  until real model runs happen under `benchmark/PROTOCOL.md`.

## Docs

- [docs/TUTORIAL.md](docs/TUTORIAL.md) — first product in 15 minutes
- [docs/REFERENCE.md](docs/REFERENCE.md) — language reference (W table generated from checker)
- [docs/MIGRATION.md](docs/MIGRATION.md) — from conventional stack, and back out
- [docs/FAQ.md](docs/FAQ.md) — honest answers
- [docs/AGENT-CONTEXT.md](docs/AGENT-CONTEXT.md) — `whole context`: map and node slices sized for small agent context windows
- [docs/LIVING.md](docs/LIVING.md) — `whole alive`: the product as an organism, health score, consent-gated adaptation proposals
- [AGENTS.md](AGENTS.md) — authoring guide for any agent
- [BENCHMARK.md](BENCHMARK.md) — measured density + caveats
- [CHANGELOG.md](CHANGELOG.md)
- Founding spec + detailed scope:
  `../goals/agent-native-whole-system-programming-language/files/`


## v0.5 additions

- **Identity** (`whole/identity.py`): per-person identity, person→actor
  roles per product, capability grants scoped by operation/entity/amount/
  expiry, delegation that can never exceed the delegator's scope (revocation
  cascades), audit identity stamping, per-record owner-scoped privacy with
  sharing grants, and a passkey/WebAuthn-shaped challenge flow. The test
  authenticator is HMAC-based and labelled NOT production WebAuthn.
- **Evolution** (`whole/evolution.py`): dependency resolution with semver
  ranges/pins, transitive closure, conflict/cycle detection, hosted fetch
  (`whole resolve`); graph diff + generated data migration (field
  add/remove/rename, lifecycle remap) with rollback and old-data-survives
  proof (`whole diff`). Registry manifests may now declare version ranges;
  hosted registry supports `?version=`.
- **Editor tooling**: canonical formatter (`whole fmt`, idempotent,
  comment-preserving), LSP server (`whole lsp`: diagnostics, hover,
  completion, definition, symbols, formatting) and a VS Code extension
  skeleton in `editors/vscode/`.
- **Two more proof products**: `examples/school-fees.whole` (mandates,
  workflows, typed Money; simulate 43/43) and `examples/logistics.whole`
  (delivery lifecycle, courier offline, sync-shaped conflicts; simulate
  49/49), both check 0 errors and visual slop 0. Seeded fuzzing: 840
  mutation cases assert parser/checker never crash and diagnostics stay
  structured; the crashes fuzzing found are fixed.
- **Native depth** (`whole/native_assets.py`, wired into `whole native`):
  toolchain probe with honest per-platform assessment, stdlib PNG icon
  sets (incl. maskable), store listing/screenshot-spec/privacy-draft
  assets derived from the graph, Electron/Tauri desktop scaffolds.
  This environment has node/npm only — no Java/Gradle/Swift/dotnet/Rust —
  so no native binary was built; signing/store submission remain
  account/toolchain-gated.
- **Launch readiness pack** (goal files): LAUNCH-DECISIONS.md (name
  candidates with collision findings, open-vs-closed recommendation,
  Paystack vs Flutterwave for Nigeria), DEMO-SCRIPT.md (5-minute demo,
  commands verified), PITCH.md (one page, honest numbers).

## v0.6 additions

- **Own styling/component system** (`whole/components.py`,
  `benchmark/SKINS.md`): Whole renders every control itself — select,
  modal, date/time pickers, tooltip, toast, menu, tabs, table, input,
  toggle, slider, scrollbar, focus, states — tree-shaken per product.
  Selectable skins (shape/type/density/motion systems, not colour
  swaps), product tokens override skin tokens, `native_override: true`
  guarantees no browser-native select/dialog/date/time rendering
  (visual V012), checker W021. Daniel's requirement: pick a default
  styling, override the browser, look genuine and unique, stay light.
- **Identity in runtime, LSP completeness, LvnChess proof** (70→72
  nodes, simulator 116/116, `benchmark/LVNCHESS-GAPS.md`), **perf**
  10k nodes 41.6s→9.1s (`benchmark/PERF.md`), modules
  inventory/fees/tracking, authoring trial scores 94–95 same-model
  (`benchmark/AUTHORING-TRIAL.md`, NOT small-vs-frontier).

## v0.7 additions

- **Language gaps closed** (`whole/query.py`, checker W023–W029):
  computed/derived fields (`computed: "rating = elo(matches, ...)"`,
  count/sum/average/min/max, arithmetic; dependency/cycle/type
  checking), `view` construct (filter/group/aggregate/sort → UI
  section + `GET /api/views/<name>` + MCP `view_<name>`), composite
  invariants enforced clause-by-clause, simulator unique+overlap
  guard composition fixed, `algorithm` capability with contracts —
  Swiss pairing as verified registry module `swiss` (8 modules total: booking, curriculum, fees, inventory, mentorship, payments, swiss, tracking),
  MCP `whole_views`/`whole_algorithm` tools.
- **Identity completion**: signed identity sync between runtimes
  (revocation monotonic, tombstones, expired grants cannot resurrect,
  sessions/credentials never sync), generated web identity UI
  (capability-aware operation visibility, demo authenticator labelled),
  field-level privacy enforcement in runtime reads.
- **Component depth**: popover portal + viewport-edge flip/shift,
  configurable time-picker step, two new skins (brutalist/mono,
  warm/human — five total, contrast-verified), skins gallery
  (`whole skins-gallery`), component byte budget checker W030.
- **Browser verification** (`whole browser-verify`,
  `benchmark/BROWSER-VERIFY.md`): no real browser exists in this
  environment (probed, nothing downloaded), so generated apps are
  driven in a stronger Node DOM harness: 35 combos (6 examples +
  synthetic × 5 skins), 770 checks, 655 passed, 0 failed, 115 skipped
  (tree-shaken). It found and we fixed table sort buttons being wiped
  by re-render. Not a real browser/screen-reader pass.
- **Docs/onboarding** (`docs/`): tutorial, reference with generated
  W-code table, migration guide, FAQ; every `.whole` sample in docs is
  extracted and checked by tests; docs site rebuilt with guides.
- **Hardening** (`benchmark/SECURITY-REVIEW.md`): security review with
  attack tests — MCP arbitrary-file-read/build-escape fixed, hosted
  registry traversal/payload caps, Content-Length/origin/rate-limit
  guards across servers incl. runtime, audit input redaction;
  dependency-free SPDX SBOM (`whole sbom`), reproducible-build
  verification (`whole verify-reproducible`, byte-identical),
  secrets scan (`whole scan-secrets`, 0 findings).
