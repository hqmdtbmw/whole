# Whole FAQ: the honest answers

Short answers first, evidence and limits after. Where something is
unproven, undecided or gated, this page says so in those words. If a
claim elsewhere sounds stronger than this page, believe this page
and tell us.

## Can a small model really build complete products with Whole?

**Unproven.** That is the headline claim the language is designed
for (the reasoning lives in the language and compiler, so the model
only declares scope and applies repairs), and it has not been tested
with real models yet. What exists today:

- A pre-registered benchmark protocol (`benchmark/PROTOCOL.md`):
  small-versus-frontier models, Whole versus conventional stack,
  three briefs with hidden checklists and an automated scoring
  harness. No model runs have happened under it; that needs real
  models, budget and a decision to spend both.
- A scripted repair-loop trial: a deterministic agent repaired four
  fragmentary starts to 0 errors plus passing simulation in 8–16
  rounds each. That is diagnostic-usability evidence, explicitly not
  model results.
- Same-model authoring trials, four rounds deep: round 1 (easier
  briefs) self-scored about 94–95; round 2 (harder multi-actor,
  money and offline briefs) mean 76.7, with money rules prose-only;
  round 3, after money rules became enforced constructs, mean
  80.7 on the same brief difficulty (`benchmark/AUTHORING-TRIAL*.md`).
  Round 4 authors against the rc6 guide (money depth 2, consent
  completeness); no round-4 result is claimed here until it is
  recorded. All of it is same-model evidence with self-scores, not
  small-versus-frontier, and the pre-registration
  (re-issued whenever `AGENTS.md` changes, so the guide hash the
  benchmark would freeze is never stale) still awaits Daniel's
  freeze decisions before any counted run.
- Density measurements: authored versus generated lines on the
  examples (roughly 7–11x), checker and simulator passing. Density
  is not intelligence, and the benchmark file says so.

So: the mechanism is built and the diagnostics demonstrably repair
fragments; whether a small model plus Whole matches a frontier model
plus a conventional stack is an open empirical question with a
protocol waiting. Anyone quoting the claim as settled is overselling.

## Is "Whole" the final name?

**Undecided.** Whole is a codename. Name candidates with collision
findings exist in the launch decision pack, but no name has been
chosen, registered, trademark-checked to filing standard or
announced. The graph format version is `0.1` and the package version
tracks the toolchain; both can survive a rename. Do not print
merchandise.

## Is it open source or closed?

**Open source.** Daniel decided on 31 Dec 2026. The tree is
publish-ready under Apache-2.0 (see LICENSE and LICENSING.md for why
Apache-2.0 over MIT/GPL; Daniel can still switch before the first
public release). Publishing itself awaits Daniel's tap: the public
launch and the final name are still his to confirm, so there is no
public repo or package yet and nothing to download. "Publish-ready
locally" is the exact status; anyone describing Whole as already
published is ahead of the facts. Registry modules declare
Apache-2.0 in their manifests.

## Does it produce real iOS/Android/desktop binaries?

**Not yet; gated.** What Whole Native generates today: an installable
PWA (manifest, service worker, offline page, PNG icon sets including
maskable), a deep-link map, Swift App Intents and Kotlin
AppFunctions stubs per operation, store listing/screenshot-spec/
privacy-draft assets derived from the graph, Electron/Tauri desktop
scaffolds, and per-target packaging, signing and store checklists.

What it does not generate: compiled native binaries. This
environment has Node/npm only, no Java/Gradle/Swift/dotnet/Rust, so
no binary has been built, signed or submitted anywhere. The PWA is
real once hosted on HTTPS; desktop is PWA-install plus checklist.
Signing accounts, store fees and review are human gates, not
compiler features, and they remain exactly that.

## Can it take real payments?

**No. Sandbox only.** Payments run through consent mandates (actor,
allowed charge/refund/payout, per-transaction and total limits in
minor units, currency, expiry, revocation) with idempotency and
audit, against a deterministic local sandbox ledger. No real money
moves and no network calls are made. The Paystack and Flutterwave
adapters are complete against the documented API shapes and
**mock-tested only** (local mock server, no test-key or live call
has ever been made); they refuse (`ProviderNotConfigured`) unless
explicitly configured with a secret supplied through a secure flow,
and **provider choice is still Daniel's** — recommendation on
record is cash-only/sandbox by default, Paystack first if a
provider is chosen. Webhook handling verifies signatures
(Paystack HMAC-SHA512 over the raw body; Flutterwave `verif-hash`,
which does not sign the body, so API re-verify is mandatory),
refuses replays, and maps unknown outcomes to "verify by reference
before retrying" rather than blind retries. All of that proves the
adapter and mandate logic against a mock, not a provider
integration. The go-live checklist, including the test-key
verification steps that still have to happen, is in
[PAYMENTS.md](PAYMENTS.md). Declare the provider choice as an
unknown with a safe default, exactly as the barbershop example does.

## How is money enforced inside a product?

By declared `money:` rules on the operation they guard, enforced
identically in the simulator, the runtime (409
`money_rule_violation`) and the generated web app, before any
effect runs — a refused operation writes nothing. Seven kinds,
exact minor units only, percentages exact to 2dp:

- `ledger` (W039): debit == credit > 0, distinct accounts.
- `escrow` (W040): release only from declared delivered/arbitrated
  states, never above held − already released, with partial-release
  proportion caps (declared, stored, or literal ceiling).
- `split` (W041): percentages — literal, input, or per-order stored
  terms — sum to exactly 100; largest-remainder allocation;
  rounding theft refused to the minor unit.
- `rotation` (W042): ajo/esusu payout to the next unpaid member in
  order for the cycle; out-of-turn, repeat and completed-cycle
  payouts refused naming the expected recipient.
- `deposit` (W043): accepted deposits sum to the requirement,
  preferring stored terms read from the referenced record (a
  stored requirement of 0 is how emergency terms pass).
- `equals` (W044): the amount equals a referenced record's field
  to the exact minor unit.
- `mandate` (W045): a mandate record must exist, be active, name
  the actor, cover the operation, and authorise the amount up to
  its per-transaction limit, unexpired against a declared date.

Consent completeness (W046) sits over all of it: declared money
movement with no covering `consent` node is a checker error;
inferred pay/charge/refund/payout movement uncovered while consent
exists elsewhere is a warning; the only exemption is a justified
`consent_exemption` (`cash_at_counter:`/`payer_present:`) for
inferred movement, and it can never exempt declared `money:`
movement. `policy Money` alone never covers an operation.
`whole simulate` runs crafted attack scenarios per rule
(unbalanced entry, early/over-proportion release, 99.99 split,
out-of-turn payout, under-terms deposit, off-by-one equality,
expired/over-limit mandate) and reports each refused or NOT
refused. The full guide, including the honest remaining prose
gaps (`released_minor` bookkeeping proof, general state
preconditions), is [MONEY.md](MONEY.md). Since rc7 cumulative
mandate totals, pooled-sum equality, delivered-ratio derivation
and own-records scoping are enforced constructs.

## What does the checker actually enforce, and what is prose?

Enforced: required scope per construct, reference resolution, typed
fields and effect targeting, uniqueness/overlap/never-negative/
balance/required-field invariants in their documented phrasings,
lifecycle transition legality, design contrast (computed), skin/
component validity, money-requires-policy, the eight money rules
and consent completeness above, consent/workflow/budget/
integration structure. The full table is generated from the checker
in the [reference](REFERENCE.md).

Prose-only, declared but not verified: price-lock sentences, derived
states such as `low_stock` from a stock level, privacy sentences
(owner-scoping is enforced by runtime identity mode, not by the
sentence), read-operation scoping, the money gaps listed in
[MONEY.md](MONEY.md), and any invariant whose shape the
reference does not list as enforced. A clean check means the scope
is complete and consistent; it does not mean every English sentence
in the file is compiled. The `W022` dead-entity warning exists
because a clean check must never overstate completeness.

## Why does it refuse my fragment instead of just building something?

Because guessing is the failure mode Whole exists to remove. A
fragment like this is refused with named diagnostics and repairs,
not completed by invention:

```whole-fragment expect=W001,W002,W003,W004,W005,W006,W008,W009
product HalfShop {
  outcome: "book haircuts maybe"
}

actor Customer

entity Booking {
  fields: [customer, slot]
}

operation BookHaircut {
  actor: Customer
  effect: "create Booking"
}

operation Pay {
  actor: Ghost
  input: [booking]
  effect: "charge card"
  failure: "shrug"
}

journey Book {
  steps: [BookHaircut]
}

surface App {
  journeys: [Book, MissingJourney]
}
```

Missing targets, entity rules, operation inputs, journey branches, a
money policy, a declared actor and a real journey are each called
out (the `W001`–`W009` family). Errors block build and simulate;
warnings (open unknowns, coverage and design-token judgement calls)
never block but are always reported. If a decision is genuinely
unmade, the honest move is an `unknown` with the exact question and a
safe default, not a placeholder the checker cannot distinguish from
a decision.

## Is the generated UI actually good, or AI slop with a compiler?

Design decisions are required fields, defaults do not compile, and
the known slop defaults (purple gradient, glassmorphism, Inter
everywhere) are flagged by name. Skins are distinct shape/type/
density/motion systems, components are Whole-rendered and
tree-shaken, contrast and tap targets are checked, and the examples
pass the visual verifier with slop score 0. Honest limits: visual
verification is static CSS analysis plus Node DOM-stub component
tests, not a real-browser or screen-reader pass; popovers render in
a portal with viewport flip/shift, but placement is measured on open
and resize/scroll, not continuously; the time picker offers stepped
options (configurable 5-60 minutes), not free-text entry. Five
skins, a live skins gallery and the component byte budget
(checker code `W030`: declared cap = error, default threshold =
warning) are wired, and `whole browser-verify` drives generated
apps keyboard/ARIA in a DOM harness. That harness is not a real
browser or a screen-reader pass, so treat the visual score as a
floor, not a guarantee.

## How does identity and privacy work? Is auth production-grade?

Two modes, labelled honestly. Default serve mode mints role-scoped
actor tokens with expiry and revocation; it is local-dev grade and
the token endpoint must stay on localhost or be disabled. Identity
mode (`--require-identity`) enforces per-person actor roles,
capability grants scoped by operation/entity/amount/expiry,
delegation that can never exceed the delegator's scope with
cascading revocation, owner-scoped record privacy with per-record
sharing, and identity-stamped audit, all over HTTP with attack tests.
Real WebAuthn verification exists (CBOR/COSE, ES256/EdDSA/RS256,
attestation none + packed self) plus per-node Ed25519 identity,
but the pure-Python crypto is not constant-time and no platform
authenticator has been tested; the legacy HMAC test authenticator
needs an explicit flag and is explicitly **not** production
WebAuthn. Privacy rules in the graph are declared and displayed;
per-record enforcement comes from identity mode, and even there,
money prerequisite records are not owner-filtered (see
[MONEY.md](MONEY.md)). Identity sync replicates persons, roles,
grants and shares between runtimes as signed envelopes with
revocation winning over stale grants; sessions and credentials
never sync.

## What about sync, offline and conflicts?

Event-log replication between runtimes: Lamport-stamped events with
actor/consent/audit metadata, idempotent import, offline queue, and
deterministic conflict resolution (earliest create wins; an
overlapping double-booking loser is cancelled and auditable, never
silently lost). Two nodes converge to identical state hashes, over
the CLI and over hosted HTTP with bearer auth. Signing is opt-in
HMAC with a shared key, not public-key identity; without keys, peers
are trusted. Only uniqueness/overlap-shaped invariants are repaired
by conflict resolution; other conflicts converge deterministically
but are not semantically healed, and the docs should not imply
otherwise.

## Am I locked in?

No, by design, in both directions. `whole import` turns an OpenAPI
JSON spec into a graph (auth/payment decisions become unknowns for a
human, because the spec does not know them). `whole eject` turns a
graph into conventional readable Python server plus web front end
with no Whole dependency, at the honest depth of an in-memory store
and a payment stub: a codebase to harden, not a deployment. The
graph itself is plain text with a published JSON schema, and the
canonical form is formatter-enforced. See the
[migration guide](MIGRATION.md).

## Is there hosted Whole I can sign up for?

**No public hosting exists.** No hosted service to sign up for, no
public registry, no managed TLS, no clustering or SLA. What exists
is readiness for running it yourself: `whole hosted` (sync +
registry over HTTP) and `whole serve` (the product runtime) are a
single-process, stdlib-only Python server over one SQLite file
plus a registry directory, and rc6 adds the operations layer as
CLI commands — `whole preflight` (deployment checklist, secrets
reported by presence/length only, never values), `whole backup`
(consistent SQLite snapshot + registry copy + signed manifest),
`whole backup-verify` (checksum/integrity/signature verification),
`whole restore` (verify-first, refuses corrupt backups and
non-empty destinations) and `whole dashboard` (audit-derived
request/error/refusal counts, budget status, sync lag, as JSON and
static HTML you serve behind your own auth). The servers are plain
HTTP: TLS termination, the reverse proxy, supervision, backup
storage and encryption are the deployer's, and backups are
checksummed/signed but **not encrypted**. One process, one writer;
horizontal scale does not exist and this page will not pretend
otherwise. The runbook is [HOSTED.md](HOSTED.md).

## What should I not rely on yet?

Anything this page calls unproven, gated, sandbox, mock-tested or
prose. Concretely: the small-model headline claim (unproven, no
counted runs), native binaries (gated on toolchains/accounts),
real payments (sandbox only, provider undecided, adapters
mock-tested), public hosting (does not exist), the final name
(undecided, a codename), and the money/identity prose gaps named
in [MONEY.md](MONEY.md). Features that were once roadmap —
computed fields, views, algorithm capabilities, identity sync,
browser verification (DOM harness), SBOM and reproducible builds,
five skins with the `W030` component byte budget — have landed
with checker rules and tests; the [reference](REFERENCE.md) is
the authority on what is shipped syntax today. If a decision of
yours depends on something not in the reference, record it as an
unknown with a safe default rather than building on an
announcement.

## What does it cost, and what do I need to run it?

Python 3, zero dependencies, local files. `pip install -e .` gives
the `whole` CLI; `python3 -m whole` works without installing. There
is no account, no hosted service you must use, and no telemetry
phoning home in the toolchain. Hosted sync/registry is a local
stdlib HTTP server you run yourself, with `whole preflight`,
`whole backup`, `whole backup-verify`, `whole restore` and
`whole dashboard` for operating it (see [HOSTED.md](HOSTED.md)).
Anything that would cost money
(store accounts, signing, a payment provider, model runs for the
headline benchmark) is a human decision that has not been taken, and
the toolchain will not take it for you.

## Where do I start?

- [Tutorial](TUTORIAL.md): a complete product in 15 minutes, empty
  file to served app.
- [Reference](REFERENCE.md): every construct, type, effect and
  diagnostic, generated from the checker.
- [Migration](MIGRATION.md): from React + API + database, and back
  out via eject.
- [Money rules](MONEY.md): the eight `money:` kinds, consent
  completeness, attack examples and honest prose gaps.
- [Payments](PAYMENTS.md): provider readiness and the go-live
  checklist. Sandbox only; provider choice is Daniel's.
- [Hosted](HOSTED.md): running sync/registry/runtime yourself,
  backup/restore drill, dashboard, preflight.
- `examples/`: barbershop, inventory, clinic, school-fees,
  logistics, lvnchess, crownry, tinyos, savings-circle and
  farm-escrow (the money worked products), and `broken.whole` for
  refusal at scale. See examples/README.md for the gallery and
  QUICKSTART.md for the 5-minute path.
- `AGENTS.md`: the authoring guide if an AI agent is writing the
  graph, which is rather the point.
