# Migrating from a conventional stack to Whole (and back)

You have a React front end, an API server and a database, held
together by conventions in three codebases. Whole asks for one graph
instead: the product scope declared once, with the compiler refusing
fragments and lowering the graph to the web app, API, agent tools,
simulation and audit trail. This guide maps the old stack onto the
graph, walks the two mechanical paths (OpenAPI import in, eject
out), and states plainly where the mapping breaks. Nothing here
requires believing the headline small-model claim; that is still
unproven, see the [FAQ](FAQ.md).

## The mapping

| Conventional stack | Whole graph | Notes |
|---|---|---|
| Product brief, PRD, ticket epic | `product` with `outcome`, `non_goals`, `targets` | Scope the compiler can refuse against, not a document nobody re-reads |
| Auth roles, RBAC table, route guards | `actor` plus `extends` | Permissions generated per operation; inheritance resolves in UI, API and runtime |
| Database tables / ORM models | `entity` with typed `fields` | Types drive validation, forms, storage and guards |
| Status enum + scattered transition checks | `lifecycle` | Transition legality enforced: forward and into-terminal legal, backwards refused |
| Unique indexes, CHECK constraints, overlap triggers | `invariant` plus `unique`/`nonneg` modifiers | Enforced shapes are listed in the [reference](REFERENCE.md); other prose stays declarative |
| Row-level security policies, "who can see this" tickets | `privacy` plus runtime identity mode | The sentence is declared scope; owner-scoping is enforced by `--require-identity`, not by prose |
| REST endpoints / RPC handlers | `operation` with `actor`, `input`, `effect`, `failure`, `offline` | One declaration lowers to UI action, `POST /api/operations/<Name>` and an MCP tool, same permission and audit |
| Request validation schemas | typed `input` | Wrongly-typed inputs feeding fields are checker errors (W017), not runtime surprises |
| Error responses, toast copy, retry logic | `failure` branch per operation | Named failure plus what the user is offered instead; no dead ends |
| Offline mode, service-worker queue, sync engine | `offline` branches plus event-log sync | Deterministic conflict resolution; double-booking loser cancelled and auditable |
| React routes and page components | `journey` steps plus `surface` | Steps mix screens and operations; empty/error/offline branches are required, not designed later |
| Design system, theme tokens, component library | `design` decisions plus `skin:` and tree-shaken components | Defaults do not compile; contrast is computed; unused components emit no code |
| Middleware: audit logging, idempotency keys | automatic runtime audit/event log | Never hand-model an audit entity; W022 flags it as dead scope |
| Payment integration + consent screens | `policy Money`, `consent`, mandates | Sandbox ledger only today; provider choice is an explicit `unknown` |
| Cron jobs, queues, saga/workflow engine | `workflow` with `trigger`, `steps`, `retry`, `failure`, `compensation` | Compensation steps that are operations actually run |
| Third-party API clients | `integration` with `provider`, `operations`, `failure` | Missing failure handling is called out by the checker |
| Performance budgets in a wiki | `budget` with `metric` and numeric `limit` | Operation/latency budgets enforced in telemetry (W020) |
| TODO comments, open questions in chat | `unknown` with `blocks`, `question`, `safe_default` | Visible forever until answered; the safe default is what ships |
| Shared libraries / internal packages | registry capabilities via `use <name>` | Verified modules only: 0 checker errors and full simulator pass gate listing |
| Database migrations | `whole diff old.whole new.whole` | Graph diff plus generated data migration with rollback and old-data-survives proof |
| OpenAPI spec | `whole import` (in) and `manifests.json` (out) | See the import path below |
| The whole codebase, if you leave | `whole eject` | See the eject path below; no lock-in by design |

## A worked migration: RepairDesk

Imagine the conventional version: a `repairs` table, a
`POST /repairs` endpoint, a status dropdown in React, a spreadsheet
for quotes, and a sticky note saying customers must not see each
other's repairs. The graph states all of it once, including the
branches the old stack usually forgets (bench full, repair not
found, offline status):

```whole
product RepairDesk {
  outcome: "Customers drop off a broken phone and always know its repair status and cost."
  non_goals: [selling_phones, home_visits]
  targets: [web, server, agent_mcp]
}

actor Customer
actor Technician
actor Owner extends Technician

entity Repair {
  fields: [repair_code: Text unique, customer: Text, device: Text, quote: Money, status: Status]
  lifecycle: [received, diagnosing, repairing, ready, collected, cancelled]
  invariant: "repair_code is unique across all repairs"
  privacy: "visible to the customer, the assigned Technician, and the Owner"
}

operation BookRepair {
  actor: Customer
  input: [repair_code: Text, customer: Text, device: Text, quote: Money]
  effect: "create Repair with status received"
  failure: "BenchFull: offer the next drop-off day, never accept work silently"
  offline: "queue the booking and confirm on reconnect"
}

operation MarkReady {
  actor: Technician
  input: [repair]
  effect: "move Repair to ready"
  failure: "NotDiagnosed: finish diagnosis first, never promise a ready time blind"
  offline: "queue the update and apply it on reconnect"
}

journey DropOff {
  steps: [describe_fault, BookRepair, receipt]
  empty: "no drop-off slots today: offer tomorrow first"
  error: "bench full: offer the next day, never a dead end"
  offline: "book now, confirm on reconnect, status shown honestly"
}

journey Collect {
  steps: [check_status, MarkReady, pickup]
  empty: "no repairs waiting: say so and link to booking"
  error: "repair not found: search by repair code, never guess"
  offline: "show the cached status with its last-updated time"
}

design BenchDesign {
  palette: "cool white ground, ink text, one blue accent; bright workshop light"
  type: "mono labels, readable sans body; five sizes maximum"
  voice: "exact and calm; every status says what happens next"
  motion: "instant and mechanical; status changes snap, nothing floats"
  background: "#F4F4F5"
  ink: "#18181B"
  accent: "#1D4ED8"
  font: "ui-monospace, monospace"
  skin: technical
  native_override: true
}

surface CustomerApp {
  actors: [Customer, Technician, Owner]
  journeys: [DropOff, Collect]
  design: BenchDesign
}

policy Access {
  rule: "customers see only their own repairs unless Technician or Owner"
}
```

That file checks with 0 errors and 0 warnings and simulates clean;
the docs tests verify both. What you did **not** write: routes,
handlers, validation, the status form, the audit log, the offline
queue, the API spec or the agent tools. What you must still decide
yourself, because the compiler refuses to guess: the invariant, the
privacy rule, every failure branch, and the design decisions.

## Path 1: import from OpenAPI

If the conventional stack already has an OpenAPI JSON spec, start
from it instead of a blank file:

```bash
python3 -m whole import tests/fixtures/paws_clinic_openapi.json --out /tmp/imported.whole
python3 -m whole check /tmp/imported.whole
```

The importer derives entities from schemas, operations from paths
and methods, typed inputs from parameters and bodies, and failure/
offline branches from the operation shape. The result checks clean
on the bundled sample. What it deliberately does **not** invent:
auth and payment decisions become `unknown` nodes with questions,
because an OpenAPI file does not know who may do what or who holds
the money. Your migration work is answering those unknowns,
tightening invariants and privacy, and replacing derived journeys
and design prose with real decisions. Import is OpenAPI JSON only
today; there is no React-component or SQL-schema importer, and
claiming otherwise would be exactly the kind of guess Whole exists
to refuse.

## Path 2: migrate by hand, in scope order

For a product with no usable spec, migrate in the order the checker
thinks, running `whole check` after each layer and applying repairs:

- **Outcome and non-goals first.** If the team cannot state them, the
  migration has already found its first real bug. Record disputes as
  `unknown` nodes with the exact question.
- **Actors from your auth system**, including inheritance. Every
  route guard becomes an operation `actor:`; guards with no operation
  are usually dead code or missing scope.
- **Entities from tables**, with lifecycle states from your status
  enums and invariants from unique indexes, CHECK constraints and
  the rules currently enforced only by careful developers. Type the
  fields; `Money`, `Quantity`, `TimeRange`, `Email` and friends carry
  enforcement a `varchar` never did.
- **Operations from endpoints**, one per thing an actor can do, each
  with its failure branch written from your error responses and its
  offline behaviour decided explicitly. Money operations get
  `policy Money` and a `consent` node; the provider decision is an
  unknown until a human makes it:

```whole-fragment expect=W007
unknown PaymentProvider {
  blocks: [Pay]
  question: "Paystack, Flutterwave, or cash-only at launch?"
  safe_default: cash_only
}
```

- **Journeys from routes**, with the empty/error/offline branches
  your current UI handles worst; those branches are where migrated
  products usually improve immediately, because the checker will not
  let them stay blank.
- **Design decisions from your design system**: palette/type/voice/
  motion prose plus hex tokens and font, a `skin:` for shape and
  density, `native_override: true` if Whole must render every
  control. Product tokens override skin tokens, so brand colours
  survive; shape language becomes a declared choice instead of
  component-library drift. Five skins ship (`editorial`, `soft`,
  `technical`, `brutalist`, `warm`) and the skins gallery
  (`python3 -m whole.skins_gallery --out skins.html`) compares them
  side by side with live components.
- **Workflows, integrations, budgets** from cron/queues, API clients
  and your performance wiki. A budget with a number is enforceable;
  a budget in a wiki is a wish.
- **Simulate, build, serve**, then compare behaviour against the old
  stack on the journeys that matter. Keep the old system running
  until the graph passes check, simulation and your own acceptance
  walk; migration is a scope transfer, not a flag day.

## Path 3: eject back to conventional code

Whole is not a trap. `whole eject` lowers the graph to a conventional,
readable Python server plus web front end that a human team can own,
with no Whole dependency:

```bash
python3 -m whole eject examples/barbershop.whole --out /tmp/ejected
```

Eject preserves entities, operations, permission checks, validation,
consent handling, audit recording and design tokens as ordinary
code, with a generated README and to-do list for the parts that were
declared scope rather than enforcement. Honest limits: the ejected
store is in-memory and payments are a stub, so eject is a starting
codebase your team then hardens, not a production deployment. The
point is reversibility: adopting the graph never strands the product
inside the graph.

## What does not map, honestly

- **Arbitrary business logic.** The effect grammar is
  create/move/mark/cancel/increment/decrement/set/append with atomic
  clauses and `where` targeting. Pricing engines, matching
  algorithms and optimisation do not fit yet; declare them as
  `logic` nodes with inputs/outputs and treat the rule as scope, not
  enforcement. The v0.7 algorithm/Swiss-pairing lane and computed
  fields/views lanes are aimed at exactly this gap; until they land,
  do not model an algorithm as prose and call it compiled.
- **Composite uniqueness and derived values** have no direct
  invariant phrasing yet: use a derived key field with `unique`, as
  the [reference](REFERENCE.md) describes.
- **Bespoke UI.** Generated surfaces are real, skinned and
  tree-shaken, with Whole-rendered controls; they are not a
  pixel-level replacement for a hand-built marketing site or a
  canvas-heavy editor. Visual verification is static analysis plus
  DOM-stub component tests today; browser verification is a v0.7
  lane.
- **Native binaries.** PWA is real once hosted on HTTPS; iOS/Android
  are stubs, scaffolds and checklists until toolchains, signing
  accounts and store submissions exist. Budget for that separately.
- **Real payments.** Sandbox ledger and mandates only; provider
  adapters refuse until configured by a reviewed integration. Your
  existing payment contract does not migrate by declaration.
- **Production auth by default.** Actor-token serve mode is local-dev
  grade. Identity mode enforces per-person grants and owner-scoping,
  but the passkey-shaped flow uses a test authenticator that is
  explicitly not production WebAuthn, and identity sync across nodes
  is a v0.7 lane.
- **Scale claims.** The perf harness covers synthetic 1k/5k/10k-node
  graphs (10k nodes parse+check+simulate+build in about 9 seconds);
  that is compiler scale, not a promise about your runtime traffic.
  Runtime load evidence is a smoke test, not a benchmark to plan
  capacity on.
- **Data migration from your live database** is not automated.
  `whole diff` migrates data between graph versions; moving rows out
  of an existing Postgres into the runtime store is your script to
  write and verify.

## Migration checklist

- Outcome, non-goals and targets stated; disputes recorded as
  unknowns, not settled by whoever typed fastest.
- Every route guard accounted for as an actor/operation pair.
- Every table an entity with lifecycle, invariant and privacy; every
  unique index a `unique` modifier or named invariant.
- Every endpoint an operation with failure and offline branches.
- Money behind `policy Money` plus consent; provider an explicit
  unknown with a safe default.
- Journeys carry empty/error/offline branches a user can act on.
- Design decided in prose and tokens; skin chosen; contrast passing.
- `whole check` at 0 errors, warnings classified, `whole simulate`
  passing, `whole visual` passing, before any cutover conversation.
- Eject path tried once, so the team knows the exit works before it
  needs it.
