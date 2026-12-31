# Architecture: how Whole is put together

This is the map for contributors and for anyone deciding whether to
trust the toolchain with a product. It describes the code as it is in
the 1.0.0 release-candidate line: 58 Python modules under `whole/`,
standard library only, zero dependencies, local only. Nothing in the
toolchain publishes, uploads or contacts a network on its own; the
servers it can start (`serve`, `hosted`, `playground`, `demo`) bind
locally by default and serve what you point them at.

The one-sentence version: **one `.whole` file declares the whole
product as a graph; every surface (web app, API, agent tools, native
stubs, systems skeletons, simulation, audit) is a lowering of that
same graph, and the checker refuses to lower a fragment.**

## Design principles (and where they bite)

1. **Scope first, defaults never.** Missing outcome, invariant,
   failure branch, offline branch or design decision is a structured
   diagnostic `{code, severity, node, line, message, impact,
   repair}`, not a guess. Undecided things are `unknown` nodes with a
   question and a safe default. This is why the checker
   (`whole/checker.py`, codes `W000`-`W038`) is the heart of the
   system and why diagnostics carry an exact repair: the intended
   author is often a small model applying one repair at a time.
2. **One graph, many lowerings.** An operation declaration is
   simultaneously the human UI action, the API endpoint and the MCP
   tool, with the same actor permission, validation, consent,
   idempotency and audit. There is no second place where those rules
   are re-implemented by hand; where a lowering cannot enforce a
   rule, the docs say so (see *Honest limits* below and
   [SECURITY-MODEL.md](SECURITY-MODEL.md)).
3. **Enforced beats prose, and prose is labelled.** Typed fields,
   documented invariant phrasings, effect clauses, lifecycle
   legality, consent limits and actor permissions are compiled and
   enforced. Price-lock sentences, privacy prose and derived-state
   descriptions are declared scope only. The reference
   ([REFERENCE.md](REFERENCE.md), *Invariants: enforced versus
   prose*) is the contract; claiming a prose rule is enforced is a
   bug in the claim, not a feature.
4. **Zero dependencies is a guarantee, not a habit.** Parser,
   checker, generator, runtime (HTTP + SQLite), LSP, MCP server,
   crypto reference implementations and release tooling are all
   stdlib Python. Adding a runtime dependency is an RFC-level change
   ([GOVERNANCE.md](../GOVERNANCE.md)). The cost is real and stated:
   pure-Python crypto is not constant-time (see the security model).
5. **Deterministic output.** Generation is byte-stable for the same
   graph, generated output for the clean examples is golden-pinned
   by SHA-256 (`tests/golden/`), and release bundles are
   reproducible (sorted members, pinned timestamps). A diff is a
   real change, never noise.
6. **Refuse, explain, repair.** Ambiguous `where` clauses, unknown
   schema majors, unverified registry modules, contract-violating
   algorithm output and blown component budgets are refused with a
   diagnostic. The compiler would rather stop than guess.

## The pipeline

```text
.whole source
  |  use <capability> lines expanded first (whole/registry.py,
  |  verified modules only; collisions and tampering refused)
  v
whole/parser.py        text -> canonical graph JSON (the IR)
  v
whole/checker.py       scope rules W000-W038 -> diagnostics with repairs
  |                    (errors block simulate/build; warnings never hide)
  +--> whole/simulator.py    synthetic scenarios against the same rules
  +--> whole/generator.py    Whole Web app + API spec + MCP manifest
  +--> whole/native.py       PWA + deep links + Swift/Kotlin stubs + checklists
  +--> whole/systems.py      SYS0xx validation + C/Rust/WAT/FFI skeletons
  +--> whole/runtime.py      HTTP + SQLite server executing operations
  +--> whole/interchange.py  export to OpenAPI/GraphQL/SQL/TypeScript/MCP/A2A
  +--> whole/docs_site.py    this documentation, samples test-checked
```

The canonical graph JSON is the intermediate representation and the
frozen contract: schema `1.0` (`schema/whole-graph.schema.json`,
`whole/compat.py`, [COMPATIBILITY.md](COMPATIBILITY.md),
[RFC 0001](rfcs/0001-schema-1.0.md)). The legacy wire field
`version: "0.1"` is preserved for pre-1.0 readers;
`schema_version: "1.0"` is authoritative when present, and its
absence means a pre-1.0 graph that must still read. The construct
(`kind`) enum is closed in 1.x: `product`, `actor`, `entity`,
`operation`, `journey`, `surface`, `design`, `policy`, `workflow`,
`integration`, `consent`, `budget`, `unknown`, `logic`, `view`,
`algorithm`, `notification`, `subscription`, `clock`. New constructs
are a major-release change, which is why Whole Systems reuses
`logic` nodes with `system_role:` instead of adding kinds.

## Layer by layer

### Front end: parse, format, check

- `whole/parser.py` — the tiny grammar: `kind Name [extends Name]
  { key: value ... }`, one field per line, one way to write each
  thing, so constrained generation can enforce it. Syntax errors are
  `W000` diagnostics with line numbers. `use` lines are *not*
  parser syntax; they are expanded before parsing (see Registry).
- `whole/formatter.py` — `whole fmt`, the canonical form, so agents
  and humans stop diffing over whitespace.
- `whole/checker.py` — the scope checker. Its module docstring is
  the single source for the diagnostic table:
  `whole/docs_site.py` generates the REFERENCE.md `W`-code table
  from it and raises if a code has no documented repair, and
  `tests/test_v07_docs.py` asserts the docs cannot drift from the
  checker. Severity policy: clear structural breaks and unresolved
  references are errors; judgement calls are warnings. Warnings
  never block generation and are always reported with a repair.
- `whole/typed.py`, `whole/depth.py`, `whole/query.py`,
  `whole/primitives.py`, `whole/tournament.py` — the shared
  semantics the checker, simulator, runtime and generator all read:
  field types and modifiers, effect clauses (`create`, `move`,
  `mark`, `cancel`, `increment`, `decrement`, `set`, `append`,
  joined atomically with `;`, targeted with `where`, conditioned
  with `when`/`unless`), invariant compilation (unique, overlap,
  never-negative, balance/sum, composite, lifecycle legality),
  computed fields, views, algorithm contracts (including the
  verified Swiss pairing implementation), enums, temporal values,
  recurrence, file policy, notifications, subscriptions, clocks,
  brackets/tiebreaks/prize splits. Keeping semantics in shared
  modules is what makes "the same rules everywhere" true instead of
  aspirational; a rule that exists in only one surface is a bug.

### Simulation twin

`whole/simulator.py` derives synthetic scenarios from the graph:
journey branches, create/duplicate/overlap guards, adjacent-slot
allowance, cancel-frees-the-guard, oversell refusal, lifecycle
transitions. A failing scenario is treated as a scope bug, not a
test bug. `whole/repair_loop.py` is the scripted stand-in for a
small model following AGENTS.md (parse, take the first error, apply
its repair, re-check); it is diagnostic-usability evidence only,
explicitly not model results. The headline small-model claim is
scored by the pre-registered protocol in `benchmark/` and
`whole/model_benchmark.py`, and remains unproven until that runs.

### Lowerings

- **Whole Web** (`whole/generator.py`, `whole/components.py`,
  `whole/visual_variants.py`, `whole/assets.py`,
  `whole/storage_js.py`, `whole/identity_ui.py`): entities become
  data sections and forms, operations become executable actions with
  validation, actor permission, failure and offline queue, journeys
  become navigation, design tokens and one of five skins
  (editorial, soft, technical, brutalist, warm) become the UI.
  Whole renders every control itself (dropdowns, pickers, dialogs,
  scrollbars) and tree-shakes components to what the product uses,
  under a declared or default byte budget (`W030`). Builds emit
  external `app.css`/`app.js` with SRI hashes and a strict CSP by
  default; `--single-file` is the legacy inline mode.
  `encrypt_storage: true` wires record storage through a WebCrypto
  envelope (PBKDF2 + AES-GCM) with passphrase unlock/lock UX.
  The actor selector in a generated app is a role switch; real
  enforcement is the runtime API.
- **Manifests** (`whole/generator.py`): `manifests.json` carries the
  API spec and the MCP tool manifest per operation, plus
  `graph.json`, the canonical graph. `whole build` refuses on
  checker errors and writes nothing.
- **Whole Native** (`whole/native.py`, `whole/native_assets.py`):
  installable PWA (manifest, service worker, offline page, PNG icon
  sets including maskable), deep-link map, Swift App Intents and
  Kotlin AppFunctions *stubs* per operation, store
  listing/screenshot/privacy drafts, Electron/Tauri desktop
  scaffolds, and per-target packaging/signing/store checklists.
  No native binary is compiled, signed or submitted by this code;
  those steps need each platform's toolchain, a developer account,
  fees and review, and the checklists say exactly which.
- **Whole Systems** (`whole/systems.py`, [SYSTEMS.md](SYSTEMS.md)):
  `logic` nodes with `system_role:
  service|daemon|driver|kernel_module|ffi`, declared capabilities
  and bounds, safety contracts for kernel modules, restart policy
  for daemons; operations opt in with `capabilities:` +
  `component:`. A second validation pass (`SYS0xx`, same diagnostic
  shape) plus skeleton ejectors for C, Rust (`no_std`-shaped), WAT
  and FFI declarations. It describes and ejects skeletons for a
  system such as `examples/tinyos.whole`; it is not a bootable
  kernel and no skeleton has been booted.
- **Visual verification** (`whole/visual.py`,
  `whole/browser_verify.py`, `whole/skins_gallery.py`): static
  DOM/CSS analysis (contrast, spacing, type scale, tap targets,
  labels, token drift, anti-slop score) plus, when a browser is
  already installed, a DOM-harness drive of generated apps. Nothing
  is ever installed. This is a floor, not a proof of beauty or a
  screen-reader pass.

### Runtime: one execution path

`whole/runtime.py` is a stdlib HTTP server over SQLite. Every
surface executes through `WholeRuntime.execute`, so permission,
validation, consent, idempotency and audit are identical whether
the caller is a human browser, an API client or an agent. The store
is an append-only audit/event log plus records; operation effects
apply atomically, so an invariant violation changes nothing.
Around that core:

- `whole/identity.py` — per-person identity: persons hold actor
  roles per product and capability grants scoped by
  operation/entity/amount/expiry; delegation can never exceed the
  delegator's scope and revocation cascades. Records are
  owner-scoped by default; sharing is per-record; field privacy
  modifiers (`private`, `owner_only`, `shared`) are enforced in
  identity-mode reads and search. `whole serve --require-identity`
  is the strict path; the default actor-token mode is local-dev
  grade (see the security model).
- `whole/tenancy.py` — tenant isolation that fails closed: an
  untagged record belongs to no tenant and is refused, cross-tenant
  access is 404-shaped, never a 403 leak. The `X-Whole-Tenant`
  header is an isolation context, not authentication.
- `whole/federation.py` — cross-product calls only through declared
  contracts (typed inputs/outputs, consent both sides, dual audit,
  atomic by default); a callee failure never carries its internals
  across the boundary.
- `whole/notifications.py`, `whole/realtime.py` — declared
  notifications delivered through a sandbox ledger with recipient
  consent re-checked at delivery (default-deny), and declared
  subscriptions served as SSE with `Last-Event-ID` replay; clocks
  and schedules execute via tick/scheduler, idempotent per
  occurrence.
- `whole/payments.py` — consent mandates are the authority to move
  money (actor, allowed operations, per-transaction and total
  limits in minor units, currency, expiry, revocation) with
  idempotency keys and audit. The provider is a local sandbox;
  Paystack/Flutterwave adapters are unconfigured skeletons. No real
  money moves.
- `whole/resilience.py` — a guard layer so corrupt/locked/read-only
  databases and disk failures come back as structured diagnostics
  instead of tracebacks or silent state poisoning.
  `whole/hardening.py` adds SBOM generation, reproducible-build
  verification and a secrets scan.

### Sync, registry, evolution

- `whole/sync.py` — local-first event-log replication between
  runtimes with Lamport stamps, idempotent import, offline queue
  and deterministic conflict resolution (earliest create wins; an
  overlapping double-booking loser is cancelled and auditable,
  never silently lost). Signing is opt-in HMAC with a shared key.
  `whole/identity_sync.py` replicates identity state in signed
  envelopes where revocation wins over stale grants; sessions and
  credentials never sync. `whole/hosted.py` serves sync + registry
  over HTTP with bearer auth from the environment.
- `whole/registry.py` — verified capability modules: a directory
  with an SBOM-style `manifest.json` and a `fragment.whole` (blocks,
  but no `product`, no `unknown`), provenance-hashed and gated on 0
  checker errors plus a full simulator pass before listing or
  install. Eight modules ship (booking, curriculum, fees,
  inventory, mentorship, payments, swiss, tracking); `use fees`
  pulls payments in. Expansion refuses collisions and
  unverified/tampered modules. There is no public registry service.
- `whole/evolution.py` — dependency resolution (exact pins and
  semver ranges, closure proven by `whole resolve`), graph diff
  with a migration plan (`whole diff`), and explicit rename hints
  where the heuristic would otherwise guess.

### Agent and editor surfaces

- `whole/mcp_server.py` — JSON-RPC 2.0 over stdio (MCP protocol
  `2024-11-05`): `whole_author_guide`, `whole_read_graph`,
  `whole_check`, `whole_diagnostics`, `whole_propose_patch`,
  `whole_apply_patch` (sandboxed to `WHOLE_MCP_ROOT`; escaping paths
  are refused, file unchanged), `whole_simulate`, `whole_build`,
  `whole_views`, `whole_algorithm`. Tool names, argument names and
  result keys are stable in 1.x ([COMPATIBILITY.md](COMPATIBILITY.md)).
- `whole/lsp.py` — LSP over stdio: diagnostics mirroring the
  checker (including `use` expansion), hover, completion,
  definition, symbols, rename, code actions. CLI check remains the
  authority. A VS Code skeleton lives in `editors/vscode/`.
- `whole/playground.py`, `whole/demo.py`, `whole/docs_site.py` —
  local playground (paste `.whole`, see graph/diagnostics/
  simulation/preview), the demo server (landing, tour, examples,
  skins, registry), and this docs site. The docs renderer is a
  deliberately small, safe markdown subset with everything escaped
  first and no external assets; doc samples are extracted and
  test-checked so the guides cannot show code the compiler refuses.

### Interchange: the doors to the existing world

`whole/interop.py` imports OpenAPI and ejects conventional code;
`whole/interchange.py` imports SQL DDL, GraphQL SDL, Protobuf, JSON
Schema and CSV, exports OpenAPI, GraphQL, SQL, TypeScript, MCP and
A2A shapes, and validates legacy-system adapters wrapped as
operations with consent and audit ([INTERCHANGE.md](INTERCHANGE.md)).
Importers declare `unknown`s for what the source format cannot say
(actors, privacy, design); they never invent scope silently. Eject
is the anti-lock-in proof: the graph is yours, and conventional code
is a lowering like any other, with the migration guide stating
exactly what each direction preserves.

### Compatibility, quality, release

- `whole/compat.py` — schema versioning, migration of pre-1.0
  graphs (idempotent, input never mutated, refuses what it would
  have to guess), and the deprecation registry (empty at 1.0;
  deprecate in a minor, remove no earlier than the next major).
- `whole/quality.py` — the quality gate: coverage over a bounded
  subset workload, mutation spot-checks on checker rules, docs
  drift and the benchmark guard. `whole/perf.py` benchmarks
  1k/5k/10k-node graphs; `whole/doctor.py` diagnoses the
  environment without crashing.
- `whole/release.py` — deterministic release bundles (tarball +
  SHA256SUMS + SBOM + manifest), release verification, and the
  benchmark regression guard against `benchmark/BASELINES.json`.
  Nothing here publishes; publishing is a human decision
  ([GOVERNANCE.md](../GOVERNANCE.md)).

## Where to change what

| Change | Start in | Must also update |
|---|---|---|
| New checker rule | `whole/checker.py` docstring table + rule | `W_REPAIRS` in `whole/docs_site.py`, REFERENCE.md table (generated), tests, AGENTS.md |
| New type/effect/invariant phrasing | `whole/typed.py` / `whole/depth.py` / `whole/query.py` | checker, simulator, runtime and generator read the same module; add tests per surface |
| Generated web UI | `whole/generator.py`, `whole/components.py` | golden hashes (`tests/golden/regenerate.py`, review the diff), visual checks |
| Runtime behaviour | `whole/runtime.py` `execute` path | identity/tenancy/federation wrappers, audit shape, security model if a boundary moves |
| New construct/field/type | RFC first ([RFC-TEMPLATE.md](RFC-TEMPLATE.md)) | schema, parser, checker, every lowering, docs, golden files; constructs are major-only in 1.x |
| Registry module | `registry/<name>/` manifest + fragment | 0 checker errors, full simulator pass, provenance hash |
| Docs | `docs/*.md` | samples must check clean; the W table is generated, never hand-edited |

Language changes go through the RFC process in
[GOVERNANCE.md](../GOVERNANCE.md); small fixes that restore
documented behaviour do not need one.

## Honest limits of this architecture

- **Native is stubs plus a real PWA.** No native binary has been
  built in this environment (no Java/Gradle/Swift/dotnet/Rust
  toolchain here); signing and store submission are
  account/toolchain-gated.
- **Payments and notifications are sandbox-shaped.** Mandate,
  consent and audit logic is real; providers are not configured and
  no real money or message moves.
- **Crypto is reference-grade.** Pure-Python AES-GCM, Ed25519 and
  WebAuthn verification are proven against published test vectors
  and are not constant-time, not side-channel hardened and not
  independently audited. No platform authenticator has been tested.
- **Systems output is skeletons.** No bootable kernel, no booted
  skeleton, no hardware support matrix.
- **The small-model claim is unproven.** The harness and protocol
  exist; the headline result does not, yet. The benchmark reports
  say what was actually measured.
- **Scale is measured, not promised.** 10k-node graphs
  parse+check+simulate+build in roughly 9 seconds on the benchmark
  machine (`benchmark/PERF.md`); beyond that, measure before
  believing.
- **One process, one SQLite file.** The runtime is a single stdlib
  HTTP server; tenancy and federation are isolation and contract
  layers inside that shape, not a distributed database.

Where this document and the code disagree, the code and its tests
win, and this document is the bug. Report it like one.
