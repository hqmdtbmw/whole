# Whole — authoring guide for AI agents

Whole is a whole-product graph language. One `.whole` file declares the
**entire product** — outcome, actors, entities, operations, journeys,
design, surfaces, policies, unknowns — and the compiler lowers that one
graph to a working product (Whole Web today, Whole Native next) plus an
API spec and MCP tool manifest per operation. The compiler **refuses
fragments**: if scope is missing, it does not guess, it returns a
structured diagnostic with the exact repair.

You do not need to be a big model to use Whole. The reasoning lives in
the language and the checker. Your job: declare the whole scope
honestly, then run the check–repair loop until there are 0 errors.

**First move in any session:** call the `whole_author_guide` MCP tool
(or read this file), then `whole_check` on whatever exists.

---

## 1. Grammar (the whole language)

```text
program := block*
block   := KIND NAME ("extends" NAME)? ("{" field* "}")?
field   := KEY ":" value
value   := STRING | "[" item ("," item)* "]" | WORD
```

- `KIND` is one of: `product actor entity operation journey surface
  design policy workflow integration consent budget unknown logic`.
- `NAME` is PascalCase (`Booking`, `BookHaircut`). Node id is
  `kind:Name` (e.g. `entity:Booking`).
- `KEY` is snake_case (`safe_default`, `non_goals`).
- Quote any string containing spaces: `outcome: "Book a haircut fast"`.
  Bare words and lists stay unquoted: `actor: Customer`,
  `targets: [web, ios]`.
- Comments start with `#` or `//`. One field per line. Closing `}` on
  its own line.
- A block with no fields needs no braces: `actor Customer`.
- `extends` specialises: `actor Owner extends Barber`.
- Repeating a key collects a list — use it for multiple invariants:
  two `invariant:` lines on one entity are both kept.

There is exactly one way to write each thing. If you are inventing
syntax, stop: express it as a field value, or record it as an
`unknown` (section 4).

## 2. Constructs and required fields

The checker enforces the **required** column. Optional fields shown are
the ones the generator/simulator actually read — add others only when
they carry a real decision.

| Construct | Required fields | Useful optional fields |
|---|---|---|
| `product` | `outcome`, `targets` | `non_goals` |
| `actor` | — (name is the declaration) | via `extends` |
| `entity` | `fields`, `lifecycle`, `invariant`, `privacy` | — |
| `operation` | `actor`, `input`, `effect`, `failure` | `requires`, `offline` |
| `journey` | `steps`, `empty`, `error`, `offline` | — |
| `design` | `palette`, `type`, `voice`, `motion` | `background`, `ink`, `accent`, `font` (hex/font tokens the generator uses) |
| `surface` | `journeys`, `design` | — |
| `policy` | — (`rule` expected by convention) | `rule` |
| `unknown` | `blocks`, `question` | `safe_default` |
| `workflow`, `integration`, `consent`, `budget`, `logic` | — (declared scope; checker rules deepen over time) | free fields |

Field meanings that matter:

- `product.outcome` — the user-visible result, one sentence.
  `targets` — where it lowers: any of `[web, ios, android, windows,
  server, agent_mcp]`. `non_goals` — what it deliberately is not;
  this stops scope creep better than any prompt.
- `entity.lifecycle` — every state, in order:
  `[requested, confirmed, completed, cancelled]`.
  `invariant` — a rule that must never break, stated so it can be
  tested: `"no two confirmed bookings overlap for one barber"`.
  `privacy` — who can see it.
- `operation.actor` must name a declared `actor`. `effect` says what
  changes; `failure` names the failure and what the user is offered
  instead (`"SlotTaken: offer nearest free slots, never double-book"`).
  `offline` says what happens with no network (queue? refuse? read-only?).
- `journey.steps` mixes screen steps and operation names:
  `[choose_slot, BookHaircut, confirmation]`. `empty` / `error` /
  `offline` are what the user sees **and does next** in each branch —
  never a dead end.
- `surface.journeys` and `surface.design` must reference declared
  journeys/designs by name.

## 3. Checker rules (what gets refused)

Every diagnostic is `{code, severity, node, line, message, impact,
repair}`. Apply the `repair`, re-check, repeat. One at a time.

| Code | Rule |
|---|---|
| W000 | Syntax error — fix to the canonical form in section 1. |
| W001 | No `product`, or product missing `outcome`/`targets`. Scope first, always. |
| W002 | Entity missing `fields`/`lifecycle`/`invariant`/`privacy`. |
| W003 | Operation missing `actor`/`input`/`effect`/`failure`, or its actor is not declared. |
| W004 | Journey missing `steps`/`empty`/`error`/`offline` branch. |
| W005 | Design missing `palette`/`type`/`voice`/`motion`, or surface missing `journeys`/`design`. Defaults do not compile. |
| W006 | An operation whose name/effect mentions pay/charge/refund/payout, but no `policy Money` exists. Add one: `policy Money { rule: "every payment audited; idempotent charges" }`. |
| W007 | `unknown` missing `blocks`/`question` (error), or an open unknown (warning — allowed, but visible forever until answered). |
| W008 | Duplicate node id, or a surface referencing an undeclared journey/design. |
| W009 | Consent: missing actor/operations/limits or undeclared references = error; money operation with no consent node = warning. |
| W010 | Workflow: missing trigger/steps, unresolved PascalCase step, or no failure path at all = error; partial failure/retry/compensation = warning. |
| W011 | Budget: missing metric/limit = error; non-numeric limit or native targets with no budget = warning. |
| W012 | References: effect creating/moving undeclared entity, unresolved PascalCase journey step, surface naming undeclared actor = error; Capitalized field/input types and surface actor-coverage gaps = warning. |
| W013 | Design: ink/background contrast below 4.5:1 = error; accent contrast, slop phrases (purple gradient, glassmorphism, Inter everywhere), missing/non-hex tokens = warning. |
| W014 | Actor extends undeclared parent or a cycle = error. |
| W015 | Integration missing provider/purpose = error, missing failure handling = warning; logic missing input/output = warning. |
| W016 | Typed fields/inputs: unknown type, duplicate field, unknown modifier = error. Types: Text Money Quantity Integer Decimal Boolean Date Time TimeRange Duration Email Phone Url Id Status List<T>, entity/actor names. Modifiers: unique, required, optional, nonneg. |
| W017 | Mutation effect (increment/decrement/set/append) targeting undeclared entity/field, wrong-typed target/amount = error. |
| W018 | Uniqueness invariant naming no field, or overlap invariant with no temporal field = error. |
| W019 | Never-negative invariant naming undeclared/non-numeric field = error. |
| W020 | Declared budget blown in runtime telemetry = warning. |
| W021 | Unknown skin/component, bad native_override/time_step/component_budget = error; mixed skins / no skin declared = warning. |
| W022 | Entity never written by any operation (dead scope) = warning. |
| W023–W025 | Computed field unknown dependency / cycle / type mismatch = error. |
| W026 | View declaration invalid = error. |
| W027 | Composite invariant invalid = error. |
| W028–W029 | Algorithm declaration invalid / contract violated = error. |
| W030 | Component byte budget exceeded: declared cap = error, default threshold = warning. |
| W031 | Conditional effect / guard expression invalid = error. |
| W032 | Enum invalid or handling not exhaustive = error. |
| W033 | DateTime/duration declaration invalid = error. |
| W034 | Recurrence/schedule declaration invalid = error. |
| W035 | File/attachment policy invalid = error. |
| W036 | Notification declaration invalid = error. |
| W037 | Realtime subscription/clock declaration invalid = error. |
| W038 | Bracket/tiebreak/prize declaration invalid = error (seeding assumed = warning). |
| W039 | Money ledger rule invalid (incl. unknown money kind/key, misplaced money rule) = error. |
| W040 | Money escrow rule invalid (release_from outside lifecycle or covering every state) = error. |
| W041 | Money split rule invalid (percentages not summing to exactly 100, part with nowhere to land) = error. |
| W042 | Money rotation rule invalid (no single order source, paid-history fields undeclared) = error. |
| W043 | Money deposit rule invalid (required deposit undeclared/ambiguous, accepted states outside lifecycle) = error. |
| W044 | Money equals/pool rule invalid (amount not bound to a declared record field / pooled sum) = error. |
| W045 | Money mandate rule invalid (mandate record gating undeclared/ambiguous) = error. |
| W046 | Consent completeness: declared money movement (`money:` ledger/escrow/split/rotation) with no covering consent node = error; inferred money movement (pay/charge/refund/payout-shaped, or increment/decrement of a Money field) uncovered while consent exists elsewhere = warning; unjustified `consent_exemption` = error. |

Errors block `simulate`/`build` in the CLI and block `whole_build`.
Warnings (open unknowns and the warning half of W009–W015) do not block, but never
hide them from the human. Classify each warning before shipping: open
unknown = ask the human; money without consent / partial workflow
failure path = fix now; design-token and coverage warnings = fix or
explicitly accept with the human.

## 4. Workflow (follow in order)

1. **Scope first.** Write the `product` block: outcome, non_goals,
   targets. If you cannot state the outcome, that is an `unknown`,
   not a guess.
2. **Actors, then entities.** Who acts; what data exists, its
   lifecycle, invariant, privacy.
3. **Operations.** One per thing an actor can do. Every operation
   needs a failure branch; money operations need `policy Money`.
4. **Journeys.** The paths users actually walk, with empty/error/
   offline branches. Then `design` decisions and `surface`s wiring
   journeys to design. Then `policy` blocks (Money, Access, …).
5. **Unknowns are explicit holes.** Anything undecided becomes:
   ```text
   unknown PaymentProvider {
     blocks: [Pay]
     question: "Paystack, Flutterwave, or cash-only at launch?"
     safe_default: cash_only
   }
   ```
   Ask the human the `question` verbatim. Proceed on `safe_default`
   only if declared. Never silently invent a decision.
6. **Check–repair loop.** `whole_check` (or `python3 -m whole check
   file.whole`). Take the first error, apply its `repair` with
   `whole_propose_patch`, look at the new diagnostics, repeat until
   `error_count` is 0. Independent diagnostics on different nodes may
   be repaired in the same round; re-check after the batch. One
   diagnostic per round is the fallback when repairs interact. A
   repair that inserts a placeholder (generic invariant, invented
   limit, invented question) is not done: replace it with the brief's
   actual rule, or record an `unknown`. Never present a
   placeholder-filled graph as complete.
7. **Simulate.** `whole_simulate` — synthetic scenarios exercise
   journeys, invariants, failure branches and lifecycle. A failing
   scenario is a scope bug, not a test bug: fix the graph.
8. **Build.** `whole_build` (or `python3 -m whole build file.whole
   --out dist`) emits `index.html`, `manifests.json` (API + MCP tools
   per operation) and `graph.json` (canonical graph). It refuses on
   errors and writes nothing — that refusal is the product working.

CLI equivalents: `check | graph | simulate | build`, e.g.
`python3 -m whole check examples/barbershop.whole`.

## 5. Two editions, one graph

- **Whole Web** — browser products; the current generator lowers the
  graph to a working web app. Target `web`.
- **Whole Native** — installed products (iOS/Android/Windows); same
  graph, same checker, different lowering. Targets `ios`, `android`,
  `windows`.
- `server` and `agent_mcp` targets emit the API spec and MCP tool
  manifest: every operation is simultaneously a human action and an
  agent tool, with the same actor permission, validation and audit.

Declare all intended targets in `product.targets` up front, even if a
lowering is not built yet — the scope is the contract.

## 6. Design: anti-slop decisions

`design` fields are decisions, not decoration, and the checker refuses
missing ones because un-decided design is where generic AI slop comes
from. Decide explicitly:

- `palette` — ground, ink, **one** accent, and the light: e.g.
  `"warm cream ground, ink text, one yellow accent; bright daylight,
  never dark or moody"`. No default purple/blue gradients, no glow.
- `type` — headline face, body face, size discipline:
  `"one strong grotesque for headlines, one readable sans for body;
  five sizes maximum"`.
- `voice` — how copy speaks: `"direct, warm, no hype; every label
  says what happens next"`. Empty/error/offline copy follows voice.
- `motion` — how things move: `"fast and physical; confirmation
  lands with weight, nothing floats or glows"`.
- Add `background` / `ink` / `accent` hex tokens and `font` so the
  generator renders your decisions, not its defaults.

If a design choice is genuinely undecided, it is an `unknown` with a
question — not a silent default.

## 7. Worked mini example (checks clean)

```text
product BookClub {
  outcome: "Members borrow books from the shared shelf and return them on time."
  non_goals: [selling_books, public_library]
  targets: [web, agent_mcp]
}

actor Member
actor Librarian extends Member

entity Loan {
  fields: [member, book, borrowed_on, due_on, status]
  lifecycle: [requested, active, returned, overdue]
  invariant: "one book has at most one active loan"
  privacy: "visible to the borrowing member and the librarian"
}

operation BorrowBook {
  actor: Member
  input: [book]
  effect: "create Loan with status active and due date in 14 days"
  failure: "BookUnavailable: show who has it and offer to reserve next"
  offline: "queue the request and confirm on reconnect"
}

journey Borrow {
  steps: [browse_shelf, BorrowBook, confirmation]
  empty: "shelf empty: show when books are due back, offer reserve"
  error: "book unavailable: offer the next return date, never a dead end"
  offline: "browse the cached shelf, queue the borrow request"
}

design ShelfDesign {
  palette: "paper white ground, ink text, one green accent; bright and calm"
  type: "serif headlines, readable sans body; five sizes maximum"
  voice: "quiet and precise; every label says what happens next"
  motion: "gentle and physical; confirmation settles, nothing bounces"
  background: "#FAF7EF"
  ink: "#1A1D16"
  accent: "#2E7D4F"
  font: "Georgia, serif"
}

surface MemberApp {
  journeys: [Borrow]
  design: ShelfDesign
}

policy Access {
  rule: "members see only their own loans unless Librarian"
}
```

A full-size example with payments, an unknown and three operations is
`examples/barbershop.whole`; `examples/broken.whole` shows what refusal
looks like.

## 8. Common errors and repairs

- **W001 product missing targets** → add `targets: [web]` (plus every
  other intended target). Do not let the stack be guessed.
- **W002 entity missing invariant** → state the rule that must never
  break, testably. "Data is consistent" is not an invariant;
  "no two confirmed bookings overlap for one barber" is.
- **W003 actor not declared** → add `actor Name` (or fix the name).
  Permissions are generated from actors; undeclared actors cannot be
  permissioned.
- **W004 journey missing offline** → decide: queue, read-only cache,
  or honest refusal with a next step. "It just fails" is a dead end.
- **W005 design missing voice** → write the voice decision in one
  line (section 6). There is no default voice.
- **W006 money without policy** → add `policy Money` with audit and
  idempotency in the `rule`. Any pay/charge/refund/payout operation
  triggers this.
- **W007 unknown missing question** → write the exact question you
  would ask the human, and what it `blocks`. Vague unknowns are just
  hidden guesses.
- **W008 unknown journey/design reference** → declare the referenced
  node or fix the spelling. References are by exact `Name`. Before
  adding a node for any undeclared reference (W003/W008/W012/W014),
  check the spelling against declared names and the brief: a near-miss
  is a typo to fix, not a node to create. A stub you create to satisfy
  a reference must be filled with the real scope in the same session,
  never left generic.

## 9. MCP tools (the agent interface)

Server: JSON-RPC 2.0 over stdio, protocol `2024-11-05`.
Run: `python3 -m whole.mcp_server` (or `python3 -m whole mcp` once
wired into the CLI). Tools:

| Tool | Arguments | Returns |
|---|---|---|
| `whole_author_guide` | — | This guide. Load first. |
| `whole_read_graph` | `path` or `source` | Canonical graph JSON `{version, nodes[]}`. |
| `whole_check` | `path` or `source` | All diagnostics + error/warning counts. |
| `whole_diagnostics` | `path` or `source` | Only errors, each with its repair. |
| `whole_propose_patch` | `source`, `node`/`node_id`, `field`, `value` | Patched source + fresh diagnostics. Writes nothing. |
| `whole_apply_patch` | `path`, `node`/`node_id`, `field`, `value` | Writes the file, returns fresh diagnostics. Sandboxed to `WHOLE_MCP_ROOT` (default: current directory); escaping paths are refused, file unchanged. |
| `whole_simulate` | `path` or `source` | Per-scenario pass/fail from the simulation twin. |
| `whole_build` | `path` (or `source`), `out` | Builds `index.html` + `manifests.json` + `graph.json`; refuses on errors. |

Patch semantics: `node` is `kind:Name`, `kind Name`, or a bare `Name`.
If the field exists its line is replaced (first occurrence); if
missing it is inserted before the closing brace; a brace-less block
(`actor Customer`) gains braces; a missing node given as `kind:Name`
is appended as a new block. `value` may be a string (quoted
automatically when it contains spaces), a number, a boolean, or a
list of strings rendered as `[a, b]`.

The canonical graph JSON shape is specified for constrained
generation in `schema/whole-graph.schema.json`.

**Golden rule:** when the checker refuses, it is protecting the
product from your guess. Read the `impact`, apply the `repair`,
re-check. Scope first, unknowns explicit, defaults never.


## 10. Typed fields, effects, capabilities (v0.3)

- Type your fields: `fields: [sku: Text unique, price: Money,
  stock: Quantity, slot: TimeRange, email: Email, status: Status]`
  and inputs likewise: `input: [product: Product, quantity: Quantity]`.
  Untyped fields still work, but typed fields get validation and
  invariant enforcement everywhere (checker, simulator, runtime, web).
- Effects are clauses separated by `;`:
  `effect: "create Order with status placed; decrement Product.stock by quantity"`.
  Verbs: create, move, mark, cancel, increment, decrement, set, append.
  Multi-clause effects are atomic: if any clause violates an invariant
  (oversell, duplicate unique, overlapping TimeRange), nothing changes.
- Reuse verified capabilities instead of re-declaring: a top-level
  `use booking` or `use payments@1.0.0` line expands from the local
  registry (`whole registry-list` shows verified modules; expansion
  refuses collisions and unverified/tampered modules). Your product
  must declare the actors the capability requires.
- Before shipping a surface, run `whole visual file.whole`: contrast,
  spacing, type scale, tap targets and anti-slop score are checked
  like types. A slop score ≥0.60 is an error.

## 11. Depth, payments, hosting (v0.4)

- **Explicit targeting:** mutation/move effects may name their record:
  `effect: "decrement Item.stock by quantity where sku = sku"`,
  `effect: "move Booking to cancelled where id = booking"`.
  Conditions join with `and`; values are input names or literals. A
  `where` matching several records is refused as ambiguous — narrow
  it, never rely on a guessed target. One create per operation;
  additional clauses are mutations or move/mark.
- **More invariant prose compiles:** balance/sum identities
  (`"balance equals credits minus debits"`,
  `"sum of payments equals total"`, `"total is sum of amount"`),
  required-field completeness (`required` modifiers, or
  `"all fields required"` respecting `optional`), and lifecycle
  transition legality (forward moves and moves into a terminal state
  are legal; backwards and out-of-terminal moves are refused).
  Type by role: price/amount/balance/total are `Money`, countable
  stock/quantity is `Quantity`; a never-negative invariant implies
  `Quantity` or `Money`. If the role is genuinely unclear, record an
  `unknown` instead of guessing.
- **Workflows execute:** `workflow` nodes run trigger → steps with
  declared retries, then the failure/compensation path
  (`whole.depth.run_workflow`). Declare `trigger`, `steps`, `retry`,
  `failure`/`compensation` honestly; compensation steps that are
  declared operations actually run.
- **Budgets are enforced in telemetry:** operation-count and latency
  budgets (`metric: "operations per day"`, `metric: "operation
  latency"`, `limit: "200ms"`) are tracked by the runtime; a blown
  budget surfaces as a W020 diagnostic (`GET /api/telemetry`). Other
  metrics are reported unenforced, never faked.
- **Payments need consent mandates:** money movement goes through a
  mandate (actor, allowed charge/refund/payout, per-transaction and
  total limits in minor units, currency, expiry, revocation) with an
  idempotency key and audit (`whole/payments.py`). The sandbox
  provider is local and deterministic; Paystack/Flutterwave adapters
  are unconfigured skeletons — no keys, no network, no real money
  until a human chooses a provider and a reviewed integration lands.
  Declare that choice as an `unknown` with a `safe_default`, never
  invent it.
- **Every money-moving operation needs consent coverage (W046).** Cover it
  with a `consent` node listing it in `operations:` (actor = who grants,
  limits = cap/expiry/revocation), or name the node on the operation with
  `consent: <ConsentName>`. Consent declared for other operations does not
  cover it, and neither do `policy Money` or an `unknown` blocking it.
  Declared money movement (a `money:` ledger/escrow/split/rotation rule)
  uncovered is an error. The only exemption is a payer who is physically
  present authorising this one transaction with no stored credential and
  no deferred/recurring charge, declared on the operation as
  `consent_exemption: "cash_at_counter: <who is present, what amount is
  locked, no stored credential or deferred charge>"` (or `payer_present:`);
  the justification is required and an exemption can never cover declared
  `money:` movement. Never write `consent: cash_at_counter` — the runtime
  treats `consent:` as a grant-gated scope and will block the counter flow.
  Read-only/reporting operations (ViewPayments, ExportBillingReport) and
  price setting (Money-typed input, `set Product.price`) are not money
  movement and need no consent.
- **Security defaults:** runtime tokens expire and can be revoked;
  sync events can be HMAC-signed (`WHOLE_SYNC_KEY` env or a 0600 key
  file — never commit keys); registry modules can be signed at
  publish and verified at install; MCP `whole_apply_patch` is
  sandboxed to `WHOLE_MCP_ROOT`; HTTP servers rate-limit and send
  secure headers.
- **Try it live:** `whole playground` (paste `.whole`, see graph,
  diagnostics with repairs, simulation, generated preview),
  `whole docs --out docs-site`, `whole hosted file.whole` (sync +
  registry over HTTP; bearer auth from `WHOLE_HOSTED_TOKEN`).
  `whole repair-trial` re-runs the scripted repair-loop evidence in
  `benchmark/REPAIR-TRIAL.md` — diagnostic-usability evidence only,
  explicitly not model results.

- **v0.5 tooling:** run `whole fmt file.whole --write` before finishing
  (canonical form; `--check` in CI). Editors: `whole lsp` (VS Code
  skeleton in `editors/vscode/`); LSP diagnostics mirror the checker but
  do not expand `use` lines — CLI check remains the authority.
- **Identity:** persons hold actor roles per product and capability
  grants scoped by operation/entity/amount/expiry (`whole/identity.py`);
  delegation can never exceed the delegator's scope and revocation
  cascades. Records are owner-scoped by default; sharing is per-record.
- **Evolution:** declare module dependencies as exact pins or semver
  ranges; `whole resolve` proves the closure. Between product versions,
  `whole diff old.whole new.whole` gives the graph diff + migration plan;
  renames can be hinted explicitly when the heuristic would guess.

## 12. Skins, components, native override (v0.6)

Whole renders every control itself. On the `design` node declare
`skin: editorial|soft|technical` (shape/type/density/motion systems,
not colour swaps), optionally `components: [menu, tabs, tooltip,
slider, ...]` to opt extra components in (used components are detected
from the graph and tree-shaken; unused ones emit no CSS/JS), and
`native_override: true` to guarantee no browser-native
select/alert/confirm/prompt/date/time rendering and styled scrollbars
(`whole visual` fails V012 otherwise). Product
background/ink/accent/font tokens override skin tokens. Unknown
skin/component is checker error W021; mixing skins across one
product's surfaces warns. Measured bytes and proof:
`benchmark/SKINS.md`.

## 13. Field reference + authoring lessons (v0.6 trial)

Exact field names (all three trial agents had to guess these):

```text
consent Name {
  actor: Customer                 # who grants
  operations: [BookSlot, Pay]     # scope
  limits: "max 50000 minor units per charge; expires in 30 days; revocable any time"
}
workflow Name {
  trigger: "deposit paid"         # or cadence/schedule for time triggers
  steps: [ConfirmBooking, SendReceipt]
  retry: "3 attempts, backoff"
  failure: "keep booking, tell customer honestly"
  compensation: [CancelBooking]   # operations that actually run
}
logic Name {
  input: "booking, deposit"
  output: "confirmed when deposit >= 20% of price"
  rule: "..."
}
budget Name { metric: "operation latency"  limit: "200ms" }
surface Name {
  actors: [Customer]              # plural list; journeys' operation
  journeys: [BookAndPay]          # actors must be covered (W012)
  design: ShopDesign
}
```

Lessons, honestly:

- **Enforced vs prose.** Enforced: typed fields, unique/overlap/
  never-negative/balance invariants in the documented phrasings,
  lifecycle transition legality, effect clauses, consent/mandate
  limits at runtime, permissions by actor. Prose-only (not verified):
  price-lock sentences, "sees only their own" privacy text (runtime
  identity mode enforces owner-scoping; the prose does not), derived
  states like low_stock from stock level, read-operation scoping
  (`effect: "read ..."` records an audited event). Do not claim a
  prose rule is enforced.
- **Auditing is automatic.** Runtime audit log + generated audit view.
  Never hand-model an `AuditEntry` entity — W022 flags dead entities
  no operation writes.
- **Composite uniqueness** ("one attendance record per pupil per
  day") has no direct invariant phrasing yet: declare a derived key
  field (`register_key: Text unique`) and set it from the combination.
- **Guard composition limit:** a `unique` field plus an overlap
  invariant on the same entity can make simulator scenarios fail each
  other's guards, and two operations creating the same entity share
  simulator state/synthetic values. Prefer one create operation per
  entity; if simulate fails only on guard interaction, say so in an
  `unknown`/comment rather than silently dropping enforcement.
- **Consent amounts:** if the brief demands a cap but gives no figure,
  declare an `unknown` for the amount with a safe default and write
  the limit as a rule — never silently invent a number.
- **`unknown.blocks` does not block the build** (warning only, by
  design): it surfaces the question; `safe_default` is what ships.
- **`extends` inherits permissions:** `Owner extends Barber` may run
  Barber operations in generated UI, API and runtime.
- **Identity mode (runtime):** `whole serve --require-identity`
  enforces per-person capability grants, delegation/revocation and
  owner-scoped records over HTTP (admin token from
  `WHOLE_IDENTITY_ADMIN_TOKEN`). Legacy actor-token mode remains for
  local dev; do not expose it to untrusted networks.
- **LSP expands `use`:** diagnostics/hover/definition resolve registry
  modules; rename and code actions are available. CLI check remains
  the authority.
- **Modules:** registry now ships booking, payments, inventory, fees
  (depends on payments), tracking. `use fees` pulls payments in.
- **Scale:** `whole perf` benchmarks 1k/5k/10k-node graphs
  (`benchmark/PERF.md`); 10k nodes parse+check+simulate+build in ~9s.

## 14. Computed, views, algorithms, identity sync (v0.7)

- **Computed fields:** declare the field typed in `fields:`, derive it
  with repeated `computed:` lines:
  `computed: "rating = elo(matches, base=1200, k=32, status=confirmed)"`,
  `count(rel where status = confirmed)`, `sum(rel.field)`,
  average/min/max, arithmetic over own/computed fields. Unknown deps
  W023, cycles W024, type mismatch W025. Never hand-input a derived
  value an operation could compute.
- **Views:** `view Standings { entity: Match filter: "status = confirmed"
  group_by: [white] aggregate: [count as games] sort: [games desc]
  actor: Spectator empty: "..." }` generates UI + `GET /api/views/standings`
  + MCP `view_standings` (W026). Read scope is a view, not a fake
  read operation.
- **Composite invariants:**
  `invariant: "composite: distinct [member, tournament] where status in [entered]; bounded fee_paid <= fee_due"`
  — every clause enforced, failed clause named (W027). Prefer this
  over derived-key workarounds for composite uniqueness.
- **Algorithms:** `algorithm SwissPairing { input: [...] output: [...]
  contract: [deterministic, no_rematch, ...] complexity: "O(n^2)"
  implementation: swiss }` (W028; contract breach W029). `use swiss`
  pulls the verified module. Executable logic is a capability with a
  contract, never prose.
- **Field privacy:** `email: Email private`, `date_of_birth: Date
  owner_only`, `note: Text shared` (default public). Enforced in
  identity-mode reads/search; private values never match search.
- **Skins:** five built in — editorial, soft, technical, brutalist,
  warm. `time_step: 15` configures the time picker;
  `component_budget: 45000` is a hard cap (W030 error when exceeded;
  default 32KiB threshold warns). `whole skins-gallery` shows every
  component in every skin; `whole browser-verify` drives generated
  apps keyboard/ARIA in a DOM harness (not a real browser).
- **Identity sync:** signed envelopes between runtimes; revocation
  wins over stale grants; sessions/credentials never sync. Generated
  identity UI is demo-authenticator shaped, not production WebAuthn.
- **Supply chain:** `whole sbom dist/<product>`,
  `whole verify-reproducible file.whole`, `whole scan-secrets .`.


## 15. Language depth 2, tenancy, variants (v0.8)

- Conditional effects: `<effect> [where ...] [when|unless <expr>]`;
  operation `guard:` expressions refuse before any clause runs
  (W031). Unevaluable conditions skip, never apply on a guess.
- `result: Enum[white_win, draw, black_win]` — values are exhaustive
  and validated everywhere (W032). `DateTime` + durations (`14d`,
  `P14D`), recurrence (`weekly:Mon,Wed`, `monthly:last`,
  `every:2w; except 2027-01-01`), `File` fields under a declared
  file policy (W033–W035).
- `notification` nodes declare channel/template/consent/operation;
  delivery re-checks consent and is audited (W036). `subscription`
  nodes declare realtime channels served over SSE; `clock` nodes
  declare duration/increment/expiry (W037).
- Tournament logic: `bracket: "single_elimination seeded"`,
  `tiebreaks: [buchholz, sonneborn_berger, direct_encounter, wins]`,
  `prize_split: "50, 30, 20"` (W038); implementation `tournament`.
- Design variants: `dark: auto|true|false`,
  `density: compact|comfortable|spacious`, `rtl: auto|true|false`.
  Generated apps ship dark tokens (contrast-verified), density,
  logical-property RTL, reduced-motion and print stylesheets, and a
  CSP meta. `encrypt_storage: true` embeds the WebCrypto envelope.
- Tokens are header-only by default; body tokens need the explicit
  legacy `--allow-body-tokens` serve flag. `/health` detail requires
  auth. Multi-tenancy and federation contracts live in
  `whole/tenancy.py` / `whole/federation.py`.
- Release engineering: `whole --version`, `whole doctor`,
  `whole release <version>`, `whole release-verify <tarball>`,
  `whole benchmark-guard` (baselines in benchmark/BASELINES.json).

## 16. Wiring everything (v0.9)

- **Tenancy/federation/notifications/realtime in runtime:**
  `whole serve --multi-tenant [--require-tenant] [--scheduler]`;
  tenant context is the `X-Whole-Tenant` header (isolation context,
  not authentication — pair with person/actor auth). Cross-tenant
  access is 404-shaped, never a 403 leak. Operation fields
  `federation_product`/`federation_operation` call another product
  through its contract before the local effect (atomic by default,
  consent both sides, dual audit). `notification` nodes deliver from
  operation effects through the sandbox ledger with recipient consent
  re-checked at delivery (default-deny). SSE `GET /api/events`
  supports `Last-Event-ID`/`?since=` replay then live. `clock` and
  schedule declarations execute via `tick()`/scheduler, idempotent
  per occurrence.
- **External assets:** `whole build` and `whole native` emit
  `app.css`/`app.js` with SRI hashes and a strict CSP (no
  unsafe-inline) by default; `--single-file` keeps the legacy inline
  build, `--hashed-assets` content-hashes filenames. Byte budgets
  land in `asset-manifest.json`.
- **Encrypted storage:** design `encrypt_storage: true` wires
  save/load through the WebCrypto envelope (PBKDF2 + AES-GCM) with
  passphrase set/unlock/change/lock/recovery UX; records render only
  after unlock and plaintext DOM clears on lock. Passphrase loss
  without a recovery key is permanent data loss — say so to the human.
- **Identity:** real WebAuthn verification exists
  (`whole/webauthn.py`: CBOR/COSE, ES256/EdDSA/RS256, attestation
  none + packed self) and per-node Ed25519 identity
  (`whole/node_identity.py`, pinned keys, rotation statements).
  Pure-Python crypto is not constant-time and no platform
  authenticator has been tested; legacy test authenticator and body
  tokens need explicit flags (`--allow-test-authenticator`,
  `--allow-body-tokens`) and warn loudly.
- **Registry:** 8 modules now (booking, curriculum, fees, inventory,
  mentorship, payments, swiss, tracking); fragments may carry
  view/algorithm/notification/subscription/clock kinds.
  `registry-verify`, `registry-publish`, `registry-install` are CLI
  commands beside `registry-list`.
- **Quality gate:** `whole quality [--strict]` measures coverage
  (subset workload), mutation spot-checks on checker rules, docs
  drift and the benchmark guard; see `benchmark/QUALITY.md`.
- Checker W032 handles-exhaustiveness, W033 declared temporal
  values, W035 file-policy shape and W038 tiebreaks/prize_split are
  enforced even without a `bracket:` declaration.

## 17. rc1: open source, systems, interchange, compat (v1.0.0-rc1)

- Whole is **open source** (Daniel, 31 Dec 2026), Apache-2.0,
  publish-ready locally; do not publish/push/create a public repo
  until Daniel confirms launch + final name. See LICENSING.md,
  GOVERNANCE.md, OPEN-SOURCE-AUDIT.md.
- **Whole Systems**: components are `logic` nodes with
  `system_role: service|daemon|driver|kernel_module|ffi`,
  `capabilities: [...]`, `bounds: [...]`, safety contracts for
  kernel modules, restart policy for daemons; operations opt in with
  `capabilities:` + `component:`. Validate with `whole
  systems-check`, eject C/Rust/WAT/FFI with `whole systems-eject`.
  Never claim a bootable kernel. Example: examples/tinyos.whole.
- **Interchange**: `whole import-format <sql|graphql|protobuf|
  json_schema|csv> <file>`, `whole export-format <openapi|graphql|
  sql|typescript|mcp|a2a> <file.whole>`, `whole adapter-check
  <adapter.json>` for legacy systems wrapped as operations with
  consent/audit. Importers declare unknowns; never invent actors,
  privacy or design silently.
- **Compat**: graph schema v1 is frozen (docs/COMPATIBILITY.md);
  pre-1.0 graphs migrate with `whole compat`; generated output is
  golden-pinned (tests/golden/, regenerate intentionally, review
  the diff). Deprecations go through whole/compat.py registry.
- **Demo/resilience**: `whole demo` (local landing/tour/playground/
  examples/skins/registry), `whole resilience limits|errors|a11y`.

## 18. rc2: systems depth, behaviour import, pilot (v1.0.0-rc2)

- `whole wasm-encode <file.whole>` emits a real .wasm binary
  (capability gates + dispatch; operation bodies not lowered).
  `whole systems-runtime` emits C runtime + Rust skeleton
  (shape-checked only where rustc is absent).
  `whole systems-bootimage` emits a boot-image-SHAPED artifact,
  explicitly NOT a bootable kernel; never claim otherwise.
- Behaviour importers (whole/interchange_behaviour.py) carry SQL
  CHECK/DEFAULT/FK actions, GraphQL directives, protobuf field
  numbers/reserved (manifest round-trip), OpenAPI security to
  consent/policy; lossy carriage is a BX0xx warning, never silent.
  Legacy runtime (whole/legacy_runtime.py): consent before any
  HTTP call, idempotency keys, rollback compensation, audit
  without secret values.
- `whole benchmark-pilot` is a DRY pilot with stand-ins only.
  Never present pilot numbers as small-vs-frontier results.
- Docs: docs/COOKBOOK.md recipes are test-checked samples;
  docs/ARCHITECTURE.md, docs/SECURITY-MODEL.md, docs/rfcs/.

## 19. Authoring round 2 lessons (rc4, harder briefs)

Three blind agents (savings circle, clinic referral, farm escrow;
multi-actor + money + offline) scored 78/76/76 self-assessed,
check 0 errors, simulate 131/131 + 97/97 + 84/84 after the rc4
simulator fix below. Full record: benchmark/AUTHORING-TRIAL-R2.md.
Same-model evidence, NOT small-vs-frontier. Rules learned:

- **Kinds:** `view`, `notification`, `subscription`, `clock` and
  `algorithm` are real kinds (§14–15) even where §1's list is
  shorter. A `notification` node has no person-recipient field:
  declare `channel/template/consent/operation` and model the
  recipient as an entity reference on the operation, never invent
  `recipient_role: Text` and never double-model Notification as
  both entity and node.
- **No field defaults/initial values.** `default 0` is not syntax.
  A counter incremented later must be initialised by an explicit
  create input or a dedicated initialise operation with set-clauses;
  incrementing an unset field fails simulation with `(got None)`.
- **Composite distinct is a real duplicate guard** (rc4 simulator
  recognises it and `unique` field modifiers without a prose
  uniqueness invariant). Do not duplicate composites as prose
  "unique" invariants. Note: a distinct clause only guards an
  operation when every distinct field is an operation input;
  actor-implicit fields (the member) are not inputs.
- **W030 component budget:** components are auto-detected from field
  types (Date/Time/enum/reference pull pickers/select). Declaring
  `components: [...]` adds cost; drop the declaration first. Only
  raise `component_budget:` with a stated reason — raising the cap
  to silence W030 without shrinking is a smell reviewers will flag.
- **Budgets are not invented numbers.** If the brief gives no
  latency/volume figure, declare an `unknown` for it with a safe
  default instead of fabricating 500ms/10000-per-day. Native
  targets requiring a budget node do not license invented values.
- **`guard:` honesty:** guard expressions refuse before effects
  (W031) but an unevaluable guard skips rather than enforces.
  After authoring, list which core rules are enforced (typed
  invariants, composite clauses, lifecycle, consent) and which are
  prose; a clean check with prose-only money rules is not complete.
  Price snapshots, fee splits and partial settlements have no
  effect arithmetic yet — declare them as logic/algorithm contract
  or unknown, never as fields nothing sets.
- **Lifecycle is forward-only.** Branch/terminal states must be
  ordered so legal moves go forward; cycles (ambulance available
  again) cannot be walked — model availability as a separate field
  or entity. Self-check: every declared state is reachable by some
  operation, and every field is set by some input/effect; the
  checker does not flag unreachable states or unset fields yet.
- **Enum/DateTime in fields:** `grade: Enum[a, b, c]` and
  `starts_at: DateTime` are valid field types, not only `result:`.
  Free Text for urgency/grade/crop loses exhaustiveness (W032).
- **Unknown safe_defaults render in the UI** and are visual-checked:
  keep them short human phrases, not 57-char snake_case tokens.
- **rc4 CLI:** `whole eject-ts`, `whole migrate-sql`, `whole
  docker`, `whole attest`, `whole attest-verify`, `whole attest-demo`;
  `docs/QUICKSTART.md` is the contributor entry point.

## 20. Money rules: ledger, escrow, split, rotation, deposit, equals, mandate, pool

Declared on the operation they guard as repeatable `money:` fields,
enforced identically in the simulator, the runtime (409
`money_rule_violation`) and the generated web app, before any effect
clause runs — a refused operation writes nothing. Amounts are
**exact minor units** (integers only, never rounded); percentages
are exact to 2dp. A `money:` rule requires `policy Money` (W006).
Unknown kinds/keys are checker errors (W039–W045), never silently
ignored. Canonical forms (one per rule, `key=value`):

```text
operation PostLedgerEntry {
  money: "ledger debit_account=debit_account credit_account=credit_account debit_amount=debit_minor credit_amount=credit_minor"
}
operation ReleasePartialEscrow {
  money: "escrow entity=EscrowHold ref=escrow_hold release_from=[delivered, arbitrated] amount_field=amount_minor released_field=released_minor release_amount=release_minor proportion=delivered_pct"
  money: "split total=release_minor ref=order_ref parts=[farmer_minor:Order.farmer_pct, aggregator_minor:aggregator_pct, transporter_minor:10]"
  money: "mandate entity=Mandate ref=mandate_ref actor=grantor_ref amount=release_minor operation=release_escrow actor_field=grantor_ref operation_field=scope limit_field=per_transaction_limit_minor total_limit_field=total_limit_minor usage_entity=Settlement usage_ref_field=mandate_ref usage_amount_field=release_minor usage_accepted=[settled] expires_field=expires_on today=today active=[active]"
}
operation ReleasePayout {
  money: "rotation recipient=member cycle=cycle paid_entity=Payout members_entity=Membership member_field=member position_field=payout_position scope=circle"
}
operation DispatchAmbulance {
  money: "deposit entity=ReferralDeposit ref=referral_reference reference_field=referral_reference amount_field=amount_minor required_entity=Referral required_ref=referral_reference required_field=deposit_required_minor accepted=[confirmed]"
}
operation RecordContribution {
  money: "equals amount=amount_minor entity=Circle ref=circle field=contribution_minor"
}
operation ReleasePayout {
  money: "pool amount=payout_minor entity=Contribution amount_field=amount_minor scope_field=cycle scope=cycle accepted=[confirmed] own_field=owner_ref own=owner_ref"
}
```

Semantics:

- **ledger** (W039): debit/credit accounts differ; debit == credit
  > 0. Unbalanced entries are refused.
- **escrow** (W040): the hold must exist and be in a `release_from`
  state (early release refused; `release_from` must exclude held
  states); release amount (or full remainder) is positive and
  ≤ held − already released. Partial-release proportion cap:
  `proportion=<input>` (delivered %), `proportion_field=<field>`
  (stored on the hold) and/or `proportion_cap=<pct>` (literal
  ceiling) — cumulative released + this release must never exceed
  floor(held × effective proportion). Proportion forms require
  `released_field`, and a partial release needs `release_amount`
  (a full-remainder release passes only at 100%). Ratio form:
  `delivered=<input> ordered=<input>` (or `delivered_field=`/
  `ordered_field=` on the hold) derives delivered % by exact
  rational arithmetic floored to 2dp (1/3 = 33.33, never 33.34);
  a declared `proportion` that disagrees is refused, and the
  derived proportion caps cumulative release.
- **split** (W041): each part percentage is a literal, an operation
  input (`farmer_minor:farmer_pct`, typed `Decimal`) or a referenced
  record's field (`farmer_minor:Order.farmer_pct` plus
  `ref=<input>` naming the record) — per-order percentages are
  stored terms, declared once. Percentages (≤2dp, dynamic may be 0)
  must sum to exactly 100 at execution (99.99/100.01 refused);
  allocation is largest-remainder (ties: larger percentage, then
  declared order). A part that is an input must equal its allocation
  to the minor unit; a part that is only a created-entity field is
  computed and injected — prefer that form.
- **rotation** (W042): recipient must be the next unpaid member in
  order for the cycle — literal `order=[ada, bola, chidi]` or
  membership records sorted by `position_field`. Out-of-turn/repeat
  payouts refused naming the expected recipient; a completed cycle
  refuses until a new `cycle` value; void/cancelled payouts do not
  consume a turn. `scope=<input>` filters by the same-named field.
- **deposit** (W043): accepted deposit records referencing the
  target must sum to at least the requirement, declared exactly one
  way: `required_minor=<literal>`, `required=<input>`, or the stored
  terms `required_entity=/required_ref=/required_field=` read from
  the referenced record — prefer stored terms, the caller cannot
  understate the deposit or declare an emergency the record does
  not. A required amount of 0 passes with no deposit (emergency
  terms); instalments sum; missing terms record refuses.
- **equals** (W044): the amount input must equal the referenced
  record's field to the exact minor unit (contribution = circle's
  fixed amount, payment = order total, ledger debit = receipt
  amount). Missing/ambiguous record or off-by-one refuses.
- **mandate** (W045): the referenced mandate record must exist, be
  in an `active=[...]` state (default `[active]`), name the actor
  input (`actor_field`, default `actor`), cover the operation
  (`operation_field`, default `operation`; value is the rule's
  `operation=` literal or the operation's own name, `*` = all),
  optionally match `scope=<input>`/`scope_field`, and authorise the
  amount up to `limit_field` (default `limit_minor`) per
  transaction. `expires_field=` + `today=<input>` (ISO dates;
  expiry is the last valid day) refuses expired mandates — expiry
  is judged against the declared date, never a hidden clock.
  Cumulative total: add `total_limit_field=` plus the usage
  history `usage_entity=/usage_ref_field=/usage_amount_field=`
  (optional `usage_accepted=[settled]`, `usage_status_field=`);
  accepted prior usage naming this mandate plus this amount must
  not exceed the total limit. Partial declarations are W045.
- **pool** (W044): the amount input must equal the sum of accepted
  records in one scope to the minor unit (payout = this cycle's
  confirmed contributions). Empty/corrupt pools and off-by-one
  refuse.
- **own-records scoping** (escrow/deposit/equals/mandate/pool):
  `own_field=<field> own=<input>` restricts prerequisite records
  to that owner — sums count only own records, single-record
  mismatch refuses. Add `own_context=person` (or scope
  `own_field=owner_id`) and runtime identity overrides the caller
  input; include `own=` too for the generated web app, which has
  no authenticated person and fails closed without it.

Worked products: `examples/savings-circle.whole` (rotation, ledger,
equals) and `examples/farm-escrow.whole` (escrow + proportion,
per-order split, ledger, deposit); `benchmark/round3-rebuilt/`
rebuilds the three round-3 products on these forms (originals
untouched). `whole simulate` runs crafted attack scenarios per rule
(unbalanced entry, early/over-proportion/cumulative release, split
rounding theft and 99.99/100.01 sums, out-of-turn/repeat payout,
missing/insufficient/under-terms deposit, off-by-one equality,
absent/expired/over-limit/wrong-actor/cumulative-total mandate,
pool off-by-one/empty/other-owner, delivered_pct above the ratio,
prerequisites outside own-records scope). Honest limits:
enforcement is on the operation path — direct record add/edit can
still write history records, as with other invariants; currency
is the product's, stated in `policy Money`.

## 21. Round-3 authoring lessons (rc5)

- Views are not journey steps: journey steps are operation names or
  lowercase UI steps. A view used as a step is W012.
- Ledger inputs must be separate fields (`debit_minor` and
  `credit_minor`); pointing debit and credit at the same input makes
  every entry trivially balanced and the attack scenarios will say
  NOT refused.
- Rotation `cycle` is the rotation round (one full pass through the
  roster), not a per-payout counter; name it e.g. `rotation_round`.
  Scheduled/delayed payout records in the paid entity consume turns;
  model delays in a separate entity.
- Escrow: declare `released_field` and increment it on release, or
  repeat/partial release is gated by status alone and an arbitrated
  partial award can strand the remainder.
- View aggregates: `sum(field) as name` is the accepted form.
- Conditional money (emergency bypasses deposit): store the
  requirement on the record (`deposit_required_minor = 0` for an
  emergency) and use the record-lookup deposit form; never trust
  dispatcher-declared urgency/amount inputs at the gate.
- Per-order split percentages are stored terms
  (`Order.farmer_pct`) or declared inputs; assumed defaults still
  belong in an unknown with a safe_default, not invented silently.
- Amount equality and mandate gating are constructs now (`equals`,
  `mandate`): bind amounts to stored terms and gate money movement
  on the mandate record instead of policy prose. Since rc7 a
  mandate's cumulative total limit (`total_limit_field=` + usage
  history), pooled-sum equality (`pool`), delivered-ratio
  derivation (`delivered=`/`ordered=`) and own-records scoping
  (`own_field=`/`own=`) are constructs too — declare them, do not
  leave them as policy prose.
- A qualitative budget leaves a permanent W011; that is preferable
  to invented figures.

## 22. Round-5 authoring lessons (rc7)

- Declare own-records scoping on money prerequisites
  (`own_field=`/`own=`, plus `own_context=person`): round 5 used
  it in savings but omitted it in clinic/farm, leaving identity
  binding as prose. If a record belongs to someone, scope the rule.
- A mandate cumulative total caps the usage history you declare:
  one usage entity per movement type caps each type separately.
  For one combined pot, route every movement through one usage
  history entity (or declare the per-type cap honestly).
- Refund ceilings are ratio-shaped too: cap a refund with the
  escrow rule's remainder plus a declared proportion of the
  undelivered quantity; do not leave "undelivered proportion" as
  logic prose when quantities are inputs.
- Emergency terms: store `deposit_required_minor = 0` on the
  record (round-3 lesson) and say in policy that creation must
  force it; no construct yet forces urgency ⇒ zero at creation,
  so name that gap instead of implying enforcement.
- Position swaps must mutate the membership records (two `set`
  clauses in one atomic effect) or rotation keeps reading the
  original positions; recording the swap alone changes nothing.
- Split percentages are enforced at settlement/release, not at
  order creation; if creation must refuse a bad sum, say so in an
  unknown/policy rather than claiming the split rule covers it.
