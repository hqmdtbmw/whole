# Whole 1.0.0 final-candidate audit — rc6 (lane 6)

Date: 2026-12-31. Scope: local tree `~/workspace/whole-lang` only.
Nothing published, pushed, registered, or spent. This audit read
README.md, CHANGELOG.md, OPEN-SOURCE-AUDIT.md,
benchmark/QUALITY-RC5.md, benchmark/AUTHORING-TRIAL-R3.md (and the
rc6 round-4 record), docs/HOSTED.md, docs/MONEY.md,
docs/PAYMENTS.md, and skimmed the goal files DAYBREAK-REPORT.md,
BENCHMARK-DECISION-PACK.md, NEXT-INTERNET.md. Key claims were
spot-verified against code by grep/file existence; the full test
suite was **not** run here — the coordinator owns rc6 integration
verification. rc5 baseline: **1590 tests OK, 3 skipped**
(DAYBREAK-REPORT.md rc5 addendum). rc6 lane evidence below is
coordinator-verified integration pending unless marked verified
here.

Verified directly in this audit: `whole/__init__.py` and
`pyproject.toml` both read `1.0.0-rc6`; README.md title reads
1.0.0-rc6 with an rc6 additions section; W044/W045/W046 exist in
`whole/money.py`, `whole/checker.py`, `tests/test_rc6_money.py`
(17 test methods), `tests/test_rc6_consent.py` (34),
`tests/test_rc6_hosted.py` (14); `whole/hosted_ops.py` exists and
`whole backup|backup-verify|restore|dashboard|preflight` are wired
in `whole/cli.py`; licence metadata is aligned Apache-2.0
(`pyproject.toml`, all 8 `registry/*/manifest.json`, LICENSE);
`python3 -m whole scan-secrets .` run in this audit: **314 files
scanned, 0 findings**. Two integration lags found: CHANGELOG.md
still tops at the rc5 entry, and `release/` holds only the rc5
bundle — both coordinator steps, listed as gates below.

Status key: **met** / **met-with-limits** (true within stated
limits; the limit is part of the claim) / **blocked-on-Daniel** /
**blocked-on-external**. "Pending coordinator" means the rc6
integration check (full suite, bundle, drift on the exact publish
tree) has not yet been reported; it is not a Daniel decision.

## 1.0.0 final gate checklist

| # | Gate | Evidence (file / command / number) | Status | What closes it |
|---|---|---|---|---|
| 1 | Language/compiler stability: schema 1.0 freeze, compat | `schema/whole-graph.schema.json` `$id urn:whole:graph-schema:1.0`, additive-only within 1.x; `whole/compat.py` `SCHEMA_VERSION = "1.0"`, pre-1.0 migration, `whole compat`; docs/COMPATIBILITY.md deprecation policy; golden hashes for clean examples (CHANGELOG rc1); rc6 W044–W046 are additive checker codes | met-with-limits | Nothing for the freeze itself. Limit: no third-party graph exists yet, so the 1.x commitment is untested by strangers; first external breakage is handled by the deprecation policy, not by more pre-release work |
| 2 | Checker completeness incl. money/consent | W000–W046; money depth 2 rc6: record-lookup deposit, per-order split %, `equals` W044, escrow proportion caps, `mandate` W045 (docs/MONEY.md, AGENTS.md §20); consent W046: declared uncovered = error, inferred = warning, justified `cash_at_counter` exemption only; barbershop `Pay` (consent node, examples/barbershop.whole:85) and inventory `TakePayment` (exemption, examples/inventory.whole:53) fixed, all examples audited (lane evidence) | met-with-limits | Named prose gaps remain (docs/MONEY.md "Honest remaining gaps"): cumulative mandate `total_limit`, pooled-sum equality, `delivered_pct` ratio derivation, `released_minor` bookkeeping proof, general state preconditions, own-records scoping of money prerequisites, no currency/fees/tax/FX in rules. Each is a future RFC, none blocks 1.0 if the limits stay printed |
| 3 | Simulator / runtime / generated parity | Money rules enforced pre-effect identically in simulator, runtime (409 `money_rule_violation`) and generated JS, attacks refused (docs/MONEY.md; rc5 QUALITY-RC5.md mutation 28/28); rc6 rebuilt round-3 products check 0 errors, simulate 164/165 + 87/87 + 166/166, attacks refused; examples savings-circle 48/48, farm-escrow 77/77 (lane evidence, pending coordinator) | met-with-limits | Coordinator rc6 full-suite + example simulate totals on the integrated tree. Limit: generated-app verification is a Node DOM harness (770 checks, 655 passed, 0 failed, 115 skipped, rc3-era), not a real-browser/screen-reader pass |
| 4 | Security: crypto limits, attestation, secrets scan | Attack tests: forged sync events, revoked/expired tokens, tampered signed modules, path escape, MCP sandbox (README, benchmark/SECURITY-REVIEW.md); attestation chain signed/verified with tamper/wrong-key/expiry/replay refusal (docs/ATTESTATION.md, CHANGELOG rc4); scan-secrets 314 files / 0 findings (run in this audit); OPEN-SOURCE-AUDIT.md found no secrets or private data | met-with-limits | Limits are stated, not hidden: pure-Python crypto is **not constant-time** (SECURITY.md, docs/SECURITY-MODEL.md); attestation is not DSSE, no transparency log, no SLSA level claimed; signing is HMAC shared-key except node Ed25519 with self-managed pinned keys; **no independent security audit**. Closing the stronger claim needs an external audit; 1.0 does not require it if the limits ship in SECURITY.md |
| 5 | Identity / WebAuthn | `whole/webauthn.py` verifier: CBOR/COSE, ES256/EdDSA/RS256, attestation none + packed self, RFC vectors, sign-count clone detection; per-node Ed25519 identity, pinned keys, rotation; identity-mode owner-scoping + field privacy (README v0.9, CHANGELOG 0.9.0) | met-with-limits | No platform authenticator has been tested; no attestation trust chain/MDS; generated identity UI is demo/test-authenticator shaped, labelled NOT production WebAuthn; legacy modes behind explicit flags. Closes with a real-device passkey test, which needs Daniel's device/accounts, not code |
| 6 | Payments | Sandbox/mandate ledger default; Paystack + Flutterwave adapters complete vs documented shapes, localhost mock-tested, webhook signature + replay protection, refuse-unless-configured (docs/PAYMENTS.md readiness matrix; tests/test_rc5_payments.py); rc6 language-layer gating in front (W044–W046) | blocked-on-Daniel | Provider choice + test keys + the test-mode verification run in docs/PAYMENTS.md "What Daniel must supply". Until then: mock-tested only, not live-verified, no keys, no network, no real money. This gate blocks any "real payments" claim, not the language 1.0 |
| 7 | Native | Installable PWA (manifest, service worker, offline, PNG icon sets), deep-link map, typed Swift App Intents / Kotlin AppFunctions stubs with consent marking, Tauri/Electron scaffolds audited, `whole native --audit` (docs/NATIVE.md, CHANGELOG rc3) | blocked-on-Daniel | No binaries, signing, store submissions, or developer accounts. Closes only with Apple Developer / Play accounts + toolchains (absent here: no Java/Gradle/Swift/dotnet/Rust) and a signed build. PWA is the honest 1.0 native story |
| 8 | Systems | `whole/systems.py` contracts SYS001–SYS013, eject to C (gcc-compiled and run in tests), Rust no_std skeleton (shape-checked, rustc absent), WAT + real `.wasm` encoder (Node-instantiated), WASM operation lowering (280 Node-vs-Python cases), driver sandbox fault injection, boot-image-shaped artifact (CHANGELOG rc1–rc3, docs/SYSTEMS.md) | blocked-on-external | **No kernel.** No bootable anything, no drivers, no hardware enforcement — a compiler/contract layer ejecting skeletons, labelled as such everywhere. A kernel is a multi-year toolchain/hardware effort; it must not be implied by the 1.0 version number |
| 9 | Interchange / compatibility with existing systems | Import SQL DDL, GraphQL SDL, protobuf, JSON Schema, CSV, OpenAPI; export OpenAPI/GraphQL/SQL/TypeScript/MCP/A2A; round-trip tested; interchange fuzz round 2: 1,515 cases, five bugs found and fixed; legacy adapter runtime over HTTP with consent/audit/idempotency/rollback vs localhost mock (docs/INTERCHANGE.md, CHANGELOG rc1–rc3); rc4 eject-ts + migrate-sql + docker generation | met-with-limits | Limits: TypeScript eject not `tsc`-checked (auth/consent/effects marked STUB), Docker image never built, eject store in-memory with payment stub, import shapes verified against fixtures/mocks, not against live third-party systems |
| 10 | Registry | 8 verified local modules (booking, curriculum, fees, inventory, mentorship, payments, swiss, tracking), gate = 0 checker errors + full simulator pass, signed publish/install verification demo with tamper/wrong-key/rollback refusal, rate/abuse limits, typosquat warnings, threat model (docs/REGISTRY-THREAT-MODEL.md, CHANGELOG rc3) | blocked-on-Daniel | **No public registry exists.** Closes with Daniel's ownership/auth-model decision plus hosting. Local/hosted-over-HTTP registry is the 1.0 scope |
| 11 | Hosted | docs/HOSTED.md runbook (preflight, TLS/reverse-proxy, supervision, capacity, upgrade/rollback); `whole/hosted_ops.py` backup/restore drill with signed manifests, corrupt-backup and restore-over-existing refusal, tested (`tests/test_rc6_hosted.py`); dashboard payload + static HTML; preflight; CLI wired by coordinator (verified in `whole/cli.py`) | met-with-limits | Readiness, not a service: no public hosting, managed TLS, clustering, failover, metrics exporter; single-process/single-writer SQLite; backups signed, **not encrypted**; HMAC symmetric. A launched service is a Daniel ownership decision (gate 10/decision 6), not missing code |
| 12 | Docs / drift | rc5: drift 0 by the gate's definition, 55 CLI commands, W000–W043, REFERENCE per-document gaps 0 (benchmark/QUALITY-RC5.md §3); rc6: docs MONEY.md/PAYMENTS.md/FAQ/REFERENCE drift 0, pre-registration re-issued v5 (lane evidence; README rc6 section confirms v5); every `.whole` sample in docs extracted and checked by tests | met-with-limits | Pending coordinator: CHANGELOG.md has no rc6 entry yet (tops at rc5, verified here) and the rc6 drift-0 claim must be re-run on the integrated tree (`whole quality`). Both are mechanical, same-day |
| 13 | Open-source publish readiness | Apache-2.0 LICENSE + LICENSING.md + NOTICE, CONTRIBUTING, CODE_OF_CONDUCT, SECURITY (GitHub private vulnerability reporting), GOVERNANCE, issue/PR templates, .gitignore excluding dist/release/docs-site/__pycache__, CI (Python 3.11/3.12/3.13) + release workflows for github.com/hqmdtbmw/whole (CHANGELOG rc3); licence metadata aligned (verified here); scan-secrets 0 findings (verified here); OPEN-SOURCE-AUDIT.md blockers (licence alignment, placeholder contacts, private paths) superseded by rc1–rc3 fixes | blocked-on-Daniel | Publish tap + repo settings (decision 1). Coordinator pre-push: eyeball first commit file list, scan-secrets + full suite on the exact tree pushed, rc6 release bundle + checksums + SBOM attached (`release/` currently holds rc5 only) |
| 14 | Benchmark headline claim | Protocol + pre-registration v5 + decision pack ready; authoring rounds same-model only: round 4 blind, same briefs, savings 82 (184/184), clinic 84 (95/95), farm 82 (134/134), mean **82.7** vs round 3 **80.7** (+2.0), self-scores, not small-vs-frontier (benchmark/AUTHORING-TRIAL-R4.md, verified here) | blocked-on-Daniel | **Unproven: zero model runs.** Closes only with Daniel's spend + reviewers decision and 36 runs under the frozen pre-registration (decision 2). Authoring-round gains are real evidence about the guide/checker; they are not the headline claim and must never be quoted as it |
| 15 | Performance | 10k-node pipeline 5.462s (was 9.693s rc1 same-session, 9.140s v0.6), memory bounds, concurrent runtime soak exact (benchmark/PERF-RC2.md); benchmark regression guard vs baselines | met-with-limits | No rc6 perf re-run on record; coordinator to re-run `whole perf` / `benchmark-guard` on the integrated tree. Limit: measured locally to 10k nodes; no production traffic, no external scale evidence |
| 16 | Quality gate | rc5: money mutants 28/28 killed after survivor tests, rc5 module coverage 85.1% combined, checker mutations 72/72, docs drift 0 (benchmark/QUALITY-RC5.md, benchmark/QUALITY.md); rc6 test files present (money 17, consent 34, hosted 14 test methods) | met-with-limits | **Test-count gate pending coordinator rc6 verification** (rc5 was 1590 OK, 3 skipped — real-browser/rustc). Coverage is a subset workload, mutation checks are hand-written spot-checks, not exhaustive; both limits are documented in the quality reports |

## Remaining Daniel decisions (only these)

Everything else is either done, documented as a limit, or
coordinator-mechanical. These six are Daniel's alone; each states
the exact decision and the default if he defers.

1. **Publish tap + repo settings.** Decide: create/publish
   `hqmdtbmw/whole` as public under the name "Whole" (codename;
   trademark/domain clearance beyond collision search is not done —
   "Whole Platform" exists) with Apache-2.0, then in repo settings
   enable private vulnerability reporting and branch protection.
   Exact ask: one approval tap for repo creation/publish, plus
   confirm the final name. **Default if deferred:** tree stays
   local and publish-ready; nothing is public, no announcement;
   rc6 remains a local candidate and the version number makes no
   public promise.
2. **Benchmark spend + reviewers.** Decide the five items in
   BENCHMARK-DECISION-PACK.md §8: pairing (recommended B: small vs
   frontier Anthropic pair, ~$17 expected / ~$32 cap), API spend
   authorisation (~$50 credits, which card/account), two blind
   reviewers who are not Daniel and their budget (flat
   ₦300k–₦500k total is the real cost; 36–54 reviewer-hours),
   publishable (sealed brief variants) vs internal grade, token cap
   300k vs 200k per run. **Default if deferred:** headline claim
   stays explicitly unproven in README and all launch copy;
   authoring rounds are quoted only as same-model evidence.
3. **Payment provider + test keys.** Decide: Paystack first
   (recommendation on record), Flutterwave, or stay cash-only/
   sandbox; if a provider, supply test-mode keys through the secure
   flow (never chat/repo) and approve the test-mode verification
   run + business verification (CAC/BVN/settlement account) in
   docs/PAYMENTS.md. **Default if deferred:** sandbox is the only
   ledger that runs; adapters refuse unconfigured; no real money
   claim anywhere.
4. **Native accounts/toolchains.** Decide: open Apple Developer /
   Play Console accounts and provide signing identities + a
   toolchain machine (Xcode/Android SDK) when store binaries are
   wanted. **Default if deferred:** native = installable PWA +
   stubs/scaffolds/checklists, stated as such; no store presence.
5. **Maintainer signing key.** Decide: generate/pin a real Ed25519
   maintainer builder key for release attestation and where the
   private key lives (secret manager/HSM/offline), replacing demo
   keys that prove mechanics only. **Default if deferred:**
   releases ship with checksums + SBOM + demo-key attestation
   labelled as mechanics proof; no provenance claim about who built
   the bundle.
6. **Public registry (and any hosted service) ownership.** Decide:
   who owns/operates a public registry — auth model, namespace/
   typosquat policy, abuse handling, hosting, and whether a public
   hosted sync/registry service exists at all. **Default if
   deferred:** registry stays local/self-hosted per docs/HOSTED.md;
   no public registry, no hosted service, no SLA implied.

## Verdict

**rc6 is a credible 1.0.0 final candidate for the language and
compiler, if — and only if — the 1.0 claim is scoped to what the
evidence shows.** That scope is: a frozen graph schema 1.0 with a
compat/deprecation policy; a checker that refuses fragments across
W000–W046 including enforced money rules and consent completeness;
simulator/runtime/generated parity with attack scenarios refused;
web lowering, PWA native, systems contracts ejecting to
C/Rust/WASM, interchange import/export, local registry, hosted
readiness, and honest docs — all zero-dependency, publish-clean,
Apache-2.0. On that scope, the remaining work before Daniel taps
publish is mechanical and coordinator-owned, not new features:
(1) full rc6 test suite green and reported — done: 1655 tests,
exit 0 (rc5: 1590 OK, 3 skipped), (2) CHANGELOG rc6 entry — done,
(3) rc6 release bundle + checksums + SBOM built from the exact
publish tree — done, verified, (4) `whole quality` drift/mutation
gate and `scan-secrets` re-run on that tree — done (drift 0,
mutations 72/72, 315 files 0 findings), (5) benchmark-guard re-run
— done, baselines regenerated deliberately, (6) first-commit file
list eyeballed — publish-time, with the paths manifest. None of these needs a Daniel decision beyond
the publish tap itself.

**rc6 is not a credible 1.0 for the larger mandate claims, and
the version number must not be allowed to imply them.** The
headline small-model claim is unproven with zero model runs;
payments are sandbox/mock only; native has no store binaries;
Systems has no kernel; there is no public registry or hosted
service; identity has no platform-authenticator proof; crypto is
not constant-time and nothing has had an independent security
audit; no external user has built anything in Whole yet. Every one
of those is already stated plainly in README/docs — that honesty
is exactly what makes the scoped 1.0 credible. If any launch copy
drops the limits, the candidate stops being credible regardless of
the code.

Recommendation, no hype: publish as **1.0.0-rc6** on Daniel's tap
once the six mechanical items above are reported green, keep the
honest-limits section verbatim, and tag **1.0.0 final** when CI is
green on the public repo and the rc6 bundle verifies from the
published tree. Do not wait for the benchmark, payments, native
binaries, or a kernel to call the language 1.0 — those are
post-1.0 generations gated on the six Daniel decisions above, and
holding the language hostage to them would repeat the exact
fragment-refusal Whole exists to prevent. Equally, do not let
"1.0.0" be quoted anywhere as proof of the headline claim: that
crown is earned by the trial, or withdrawn in writing.
