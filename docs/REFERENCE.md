# Whole language reference

The complete construct, type, effect and diagnostic reference. The
diagnostic table in this document is **generated from
`whole/checker.py`** by `whole.docs_site.generate_w_code_table`, and
`tests/test_v07_docs.py` asserts every W code in the checker appears
here, so this reference cannot silently drift from the compiler.
Every `.whole` sample is likewise extracted and checked by tests:
`whole` blocks are complete programs that must check with 0 errors,
`whole-fragment` blocks must parse (with `expect=W0xx` asserting the
diagnostics they demonstrate).

Status: this documents the shipped language: five skins,
computed fields, views, algorithm capabilities, composite invariants,
identity sync, browser verification, SBOM and reproducible builds are
all wired into the checker/generator/runtime/CLI and covered by tests,
as are the eight money rules and consent completeness (W039–W046,
[Money rules](MONEY.md)) and the hosted operations commands
(`whole backup`, `whole backup-verify`, `whole restore`,
`whole dashboard`, `whole preflight`; [HOSTED.md](HOSTED.md)).
Honest limits remain where stated (no real browser in this
environment, sandbox payments, no public hosting).

## Grammar

```text
program := block*
block   := KIND NAME ("extends" NAME)? ("{" field* "}")?
field   := KEY ":" value
value   := STRING | "[" item ("," item)* "]" | WORD
```

- `KIND` is one of: `product`, `actor`, `entity`, `operation`,
  `journey`, `surface`, `design`, `policy`, `workflow`,
  `integration`, `consent`, `budget`, `unknown`, `logic`, `view`,
  `algorithm`, `notification`, `subscription`,
  `clock`, `adapt`.
- `NAME` is PascalCase (`Booking`, `BookHaircut`). The node id is
  `kind:Name`, for example `entity:Booking`.
- `KEY` is snake_case. Quote any string containing spaces; bare words
  and lists stay unquoted. One field per line; the closing `}` sits
  on its own line. Comments start with `#` or `//`.
- A block with no fields needs no braces: `actor Customer`.
- `extends` specialises: `actor Owner extends Barber` inherits the
  parent actor's permissions everywhere (generated UI, API, runtime).
- Repeating a key collects a list. Two `invariant:` lines on one
  entity are both kept.
- There is exactly one way to write each thing. If you are inventing
  syntax, stop: express it as a field value, or record it as an
  `unknown`.

Capability lines are expanded before parsing, so they are not part of
the grammar above:

```text
use booking
use payments@1.0.0
```

A `use <capability>` line expands a verified registry module
(booking, payments, inventory, fees, tracking, swiss today; `fees` depends
on `payments`) into the graph in every CLI command and in the LSP.
Expansion refuses collisions and unverified or tampered modules, and
your product must declare the actors the capability requires.
`python3 -m whole registry-list` shows what is verified, with its
checker/simulator evidence.

## Constructs

Required fields are enforced by the checker; the diagnostic code is
named per construct. Optional fields listed are the ones the
generator, simulator or runtime actually read.

| Construct | Required | Useful optional | Checker |
|---|---|---|---|
| `product` | `outcome`, `targets` | `non_goals` | W001, W011 |
| `actor` | the name itself | `extends` parent | W014 |
| `entity` | `fields`, `lifecycle`, `invariant`, `privacy` | repeated `invariant` | W002, W012, W016–W019, W022 |
| `operation` | `actor`, `input`, `effect`, `failure` | `requires`, `offline` | W003, W006, W012, W017 |
| `journey` | `steps`, `empty`, `error`, `offline` | — | W004, W012 |
| `design` | `palette`, `type`, `voice`, `motion` | `background`, `ink`, `accent`, `font`, `skin`, `components`, `native_override`, `component_budget`, `time_step` | W005, W013, W021 |
| `surface` | `journeys`, `design` | `actors` | W005, W008, W012, W021 |
| `policy` | — (`rule` by convention; `policy Money` is required by W006) | `rule` | W006 |
| `consent` | `actor`, `operations`, `limits` | aliases `scope`, `rule` | W009 |
| `workflow` | `trigger`, `steps`, plus a failure path | `retry`, `failure`, `compensation` | W010 |
| `integration` | `provider`, `operations` | `failure` | W015 |
| `budget` | `metric`, `limit` | — | W011, W020 at runtime |
| `unknown` | `blocks`, `question` | `safe_default` | W007 |
| `logic` | — (`input`/`output` warned if missing) | `rule` | W015 |
| `view` | `entity`, `empty` | `filter`, `group_by`, `aggregate`, `sort`, `limit`, `actor` | W026 |
| `algorithm` | `input`, `output`, `contract` | `complexity`, `implementation` | W028, W029 |

### product

The whole scope, stated first. `outcome` is the user-visible result
in one sentence. `targets` is where the graph lowers: any of `web`,
`ios`, `android`, `windows`, `server`, `agent_mcp`. Declare all
intended targets up front even where a lowering is shallow; native
targets without any `budget` node draw a W011 warning. `non_goals`
stops scope creep better than any prompt.

### actor

A role that can act. Permissions are generated from actors, so every
operation's `actor:` must name a declared actor (W003).
`extends` inherits permissions; extending an undeclared actor or
forming a cycle is W014:

```whole-fragment expect=W014
actor Owner extends Manager
actor Manager extends Owner
```

Actors are roles, not people. Per-person identity (persons holding
actor roles per product, scoped capability grants, delegation that
can never exceed the delegator, cascading revocation, owner-scoped
records) lives in the runtime identity mode,
`whole serve --require-identity`. Identity sync (v0.7) replicates persons/roles/grants/shares between
runtimes as signed envelopes; revocation is monotonic and wins over
stale grants, sessions/credentials never sync.

### entity

Data with its rules attached: typed `fields`, ordered `lifecycle`
states, at least one testable `invariant`, and `privacy` naming who
can see records. An entity no operation effect ever writes is dead
scope (W022 warning); auditing is automatic, so never hand-model an
`AuditEntry`. Derived values use repeated `computed:` lines
(`computed: "rating = elo(matches, base=1200, k=32)"`,
`count`/`sum`/`average`/`min`/`max` over related records, arithmetic
over own fields; W023-W025). Field privacy modifiers `public`,
`shared`, `private`, `owner_only` narrow record access per field.
Composite invariants (`invariant: "composite: distinct [member,
tournament] where status in [entered]; bounded fee_paid <= fee_due"`)
enforce every clause together (W027).

```whole-fragment
entity Product {
  fields: [sku: Text unique, name: Text, price: Money, stock: Quantity, slot: TimeRange, email: Email, status: Status]
  lifecycle: [active, low_stock, out_of_stock, archived]
  invariant: "sku is unique across the catalogue"
  invariant: "stock never goes below zero"
  privacy: "visible to Owner and Cashier; customers see name and price only"
}
```

### operation

One thing an actor can do: `actor`, typed `input`, `effect`,
`failure` (the named failure plus what the user is offered instead),
and conventionally `offline` (queue, refuse, or read-only, decided
explicitly) and `requires` (a precondition sentence). Money-moving
operations (name or effect mentioning pay/charge/refund/payout)
require `policy Money` (W006) and should be scoped by a `consent`
node (W009 warning when none exists).

### journey

A path users walk. `steps` mixes lowercase screen steps with
PascalCase operation names, which must resolve (W012). `empty`,
`error` and `offline` branches each say what the user sees and does
next; a missing branch is W004 and a dead end is a scope bug.

### design

Decisions, not decoration; defaults do not compile (W005).
`palette` (ground, ink, one accent, the light), `type` (headline and
body faces, size discipline), `voice` (how copy speaks, including
empty/error/offline copy) and `motion` (how things move) are
required prose decisions. `background`/`ink`/`accent` hex tokens and
`font` are what the generator renders; ink/background contrast below
4.5:1 is a computed W013 error, accent below 3.0:1 and slop-default
phrasing (purple gradient, glassmorphism, Inter everywhere) are W013
warnings:

```whole-fragment expect=W013
design FadedDesign {
  palette: "pale grey ground, pale grey text, one grey accent"
  type: "one sans for everything; five sizes maximum"
  voice: "quiet; every label says what happens next"
  motion: "gentle; confirmation settles"
  background: "#EEEEEE"
  ink: "#CCCCCC"
  accent: "#BBBBBB"
  font: "Verdana, sans-serif"
}
```

Skins and components are covered in their own section below.

### surface

Wires `journeys` to a `design` for a set of `actors`. References must
resolve (W008), surface actors must be declared, and a journey using
an operation whose actor is outside the surface's actors warns
(W012), because the surface would offer an action its actors cannot
perform. Mixing skins across one product's surfaces warns (W021).

### policy

A cross-cutting rule, conventionally `rule: "..."`. `policy Money`
is load-bearing: it is what W006 requires before money may move, and
its rule should state auditing, idempotency and who may refund.

### consent

Who agreed to what, within which limits: `actor` (who grants),
`operations` (the scope, naming declared operations) and `limits`
(amount, expiry, revocation terms). Undeclared references are W009
errors. Consent completeness (W046) checks coverage over every
money-moving operation: declared `money:` movement (any rule other
than a deposit-only gate) with no covering consent node is an
error, inferred pay/charge/refund/payout movement (or increment/
decrement of a `Money` field) uncovered while consent exists
elsewhere is a warning, and with no consent node at all it stays
the W009 warning. Coverage is listing the operation in
`operations:` or naming the node on the operation with
`consent: <ConsentName>`; `policy Money` and blocking `unknown`s
never cover. The only exemption, for inferred movement only, is a
justified `consent_exemption: "cash_at_counter: <who is present,
what amount is locked, no stored credential or deferred charge>"`
(or `payer_present:`); unjustified exemptions are W046 errors and
declared movement can never be exempted. Read-only/reporting
operations and price setting are not money movement. At runtime,
money movement additionally goes through consent mandates with
per-transaction and total limits in minor units, currency, expiry
and revocation; see Payments below. If a brief demands a cap but
gives no figure, declare an `unknown` for the amount with a safe
default; never silently invent a number.

### workflow

Background process: `trigger` (or `cadence`/`schedule` for time
triggers), ordered `steps` (PascalCase steps must be declared
operations), and a failure path. No `failure`/`retry`/`compensation`
at all is a W010 error; a partial path is a warning. Workflows
execute trigger to steps with declared retries, then the
failure/compensation path; compensation steps that are declared
operations actually run.

### integration

An external system the product talks to: `provider`, `operations`
(or `purpose`), and `failure` handling (timeout, retry, what the
user sees). Missing provider/purpose is a W015 error; missing
failure handling is a warning, because provider outages must not
become product outages by surprise.

### budget

A measurable limit: `metric` plus a numeric `limit` such as
`"200ms"` or `"50MB"` (a limit with no number warns, W011).
Operation-count and latency budgets are enforced in runtime
telemetry: a blown budget surfaces as W020 (`GET /api/telemetry`).
Other metrics are reported unenforced, never faked. Generated
component size has its own byte budget: `component_budget: N` on the
design node declares a hard cap in bytes, measured exactly from the
emitted bundle (`whole.components.bundle_bytes`); exceeding a
declared cap is an error and exceeding the default 32KiB threshold
without one is a warning, both under code `W030`. The
measurement and diagnostic exist in `whole/components.py`; wiring
`W030` is wired into the checker,
so today the budget is measured evidence (`benchmark/SKINS.md`), not
yet a `whole check` refusal.

### unknown

An explicit hole: `blocks` (what it blocks) and `question` (the
exact question to ask the human) are required; `safe_default` is
what ships meanwhile. A complete unknown is a W007 warning, visible
forever until answered, and does not block the build. An unknown
missing `blocks`/`question` is an error: vague unknowns are just
hidden guesses.

### logic

A named rule with declared `input` and `output` (missing either is a
W015 warning) and conventionally a `rule`. Logic nodes are declared,
testable scope; a rule sentence alone is not enforcement. Executable algorithmic logic uses the `algorithm` construct below.


### view

A declared query over one entity: `filter`, `group_by`, `aggregate`,
`sort`, `limit`, `actor`, and an honest `empty` branch (W026). One
declaration generates a UI section, `GET /api/views/<name>` and an MCP
`view_<name>` tool, all reading the same rows.

```whole-fragment
view Standings {
  entity: Match
  filter: "status = confirmed"
  group_by: [white]
  aggregate: [count as games]
  sort: [games desc, white asc]
  actor: Spectator
  empty: "no confirmed results yet: pairings publish first"
}
```

### algorithm

A capability with a contract, not prose logic: typed `input`/`output`,
`contract` terms the output must satisfy, `complexity`, and a verified
`implementation` (W028; contract breach at run time is W029). The
`swiss` implementation is the verified registry module: score-group
pairing, no avoidable rematch, bye rotation, colour balance,
deterministic.

```whole-fragment
algorithm SwissPairing {
  input: [players, previous_opponents, byes]
  output: [pairings, bye]
  contract: [deterministic, no_rematch, score_groups, bye_rotation, every_player_paired_or_bye, colour_balance]
  complexity: "O(n^2)"
  implementation: swiss
}
```

### notification

A declared message: `channel` (in_app/email/sms/push), `actor`,
`template` with `{variables}`, `consent` terms and the triggering
`operation` (W036). Delivery is consent-checked at send time and
audited; providers plug in behind the sandbox ledger.

```whole-fragment
notification EntryConfirmed {
  channel: email
  actor: Player
  template: "Hi {full_name}, entry confirmed."
  consent: "opted in at registration"
  operation: EnterTournament
}
```

### subscription

A realtime channel over entity events (W037), served as SSE at
`GET /api/events?channel=<slug>` and consumed by generated apps via
EventSource.

```whole-fragment
subscription StandingsLive {
  channel: standings
  entity: Match
  events: [created, confirmed]
  actor: Spectator
  empty: "no confirmed results yet"
}
```

### clock

A declared timer: `duration`, `increment`, expiry operation (W037).

```whole-fragment
clock BoardClock {
  duration: "10m"
  increment: "5s"
  expiry: FlagFall
}
```

### adapt

A declared adaptation loop (living layer, [LIVING.md](LIVING.md)):
what the product senses, when it fires, and the exact change it
proposes. `consent` must be exactly `required` (W047): adaptations
are proposals until a human or authorised agent consents; there is
no automatic self-modification mode. `whole alive --propose` also
derives proposals deterministically from graph gaps.

```whole-fragment
adapt WatchQueue {
  sense: "offline queue depth per device"
  when: "queue depth stays above 50 for a day"
  propose: "add a sync-status surface for Customer"
  consent: required
}
```

## Types and modifiers

Entity `fields:` and operation `input:` items may carry a type and
modifiers: `sku: Text unique`. Untyped items still work everywhere;
typed items get validation, input controls and invariant enforcement
in the checker, simulator, runtime and generated JS. Unknown types,
duplicate fields and unknown modifiers are W016 errors; a `status`
field typed as something other than `Status` warns.

| Type | Meaning | Aliases |
|---|---|---|
| `Text` | free text | `String`, `Str` |
| `Money` | an amount of money (minor-unit safe in mandates) | — |
| `Quantity` | countable amount, never below zero by type | `Qty` |
| `Integer` | whole number | `Int` |
| `Decimal` | fractional number | `Float`, `Number` |
| `Boolean` | true/false, rendered as the Whole toggle | `Bool` |
| `Date` | calendar date, rendered as the Whole date picker | — |
| `Time` | time of day, rendered as the Whole time picker | — |
| `DateTime` | date and time | `Datetime`, `Timestamp` |
| `TimeRange` | an interval; overlap is half-open, so 10:00–11:00 and 11:00–12:00 do not overlap | `Interval`, `Slot` |
| `Duration` | a length of time, never below zero by type | — |
| `Email` | validated email address | — |
| `Phone` | validated phone number | — |
| `Url` | validated URL | `URL`, `URI` |
| `Id` | an identifier | `ID`, `UUID`, `Uuid` |
| `Status` | lifecycle state | `State` |
| `Enum` | one of declared values: `Enum[white_win, draw, black_win]` (W032) | — |
| `File` | attachment metadata under a declared file policy (W035) | `Attachment` |
| `List<T>` | a list of `T`, where `T` is any type in this table | — |

A declared entity or actor name is also a valid type, meaning a
reference to that node (`product: Product`). Capitalised field/input
names that resolve to nothing warn (W012): they may be external
types, or a typo.

Modifiers: `unique` (duplicate values are refused everywhere),
`required`, `optional` (a trailing `?` also means optional),
`nonneg` and `non_negative`, field privacy `public`/`shared`/`private`/
`owner_only`, and `computed` (derived field; canonical derivation is
the entity `computed:` line). Type by role: price/amount/balance/
total are `Money`, countable stock/quantity is `Quantity`. If the
role is genuinely unclear, record an `unknown` instead of guessing.

## Effects

The effect grammar is small and executable:

| Clause | Meaning |
|---|---|
| `create <Entity> with status <state>` | create a record in a lifecycle state |
| `move <Entity> to <state>` | lifecycle transition (legality enforced) |
| `mark <Entity> <state-or-flag>` | set a status/flag on a record |
| `cancel <Entity>` | move to the cancelled state |
| `increment <Entity>.<field> by <input-or-number>` | numeric increase |
| `decrement <Entity>.<field> by <input-or-number>` | numeric decrease; oversell is refused and changes nothing |
| `set <Entity>.<field> to <input-or-literal>` | assign a field |
| `append <input-or-literal> to <Entity>.<field>` | append to a text/list field |

Clauses join with `;` and apply **atomically**: if any clause
violates an invariant, nothing changes. One `create` per operation;
further clauses are mutations or move/mark. Mutation and move
clauses may name their record explicitly with a `where` clause
(`decrement Item.stock by quantity where sku = sku`, conditions
joined with `and`, values are input names or literals). A `where`
matching several records is refused as ambiguous; narrow it, never
rely on a guessed target. Without a `where`, targeting is heuristic
(input named after the entity, then field/id match). Targeting an
undeclared entity/field, incrementing a non-numeric field, or feeding
a wrongly-typed input is W017.

```whole-fragment expect=W003,W012,W016,W017
operation SellItem {
  actor: Cashier
  input: [product: Product, quantity: Quantity, customer: Text]
  effect: "create Order with status placed; decrement Product.stock by quantity"
  failure: "OutOfStock: offer the nearest alternative, never oversell"
  offline: "queue the sale and reconcile, stock checked on reconnect"
}
```

That fragment is refused as a program (no product, undeclared actor
and entities) and that is the point: in a complete graph the same
effect sells by decrementing stock atomically, and an oversell
changes nothing. A `read ...` effect records an audited event; read
scoping prose is not enforcement.

## Invariants: enforced versus prose

Stating an invariant is required (W002); whether it is compiled to
enforcement depends on its shape. This table is the honest boundary.

| Invariant shape | Enforced? |
|---|---|
| `unique` modifier, or uniqueness naming a declared field | Yes: duplicate guard in checker, simulator, runtime, generated JS |
| Overlap (`"no two confirmed bookings overlap for one barber"`) with a `TimeRange`/`Time` field and a named scope | Yes: true interval-overlap refusal; unnamed scope guards every record (W018 warning) |
| Never-negative (`"stock never goes below zero"`) naming a numeric field | Yes (W019 checks the field exists and is numeric) |
| Balance/sum identities (`"balance equals credits minus debits"`, `"total is sum of amount"`) | Yes, in the runtime |
| Required-field completeness (`required` modifiers, `"all fields required"` respecting `optional`) | Yes |
| Lifecycle transition legality | Yes: forward moves and moves into a terminal state are legal; backwards and out-of-terminal moves are refused |
| Composite uniqueness (`"one attendance record per pupil per day"`) | Not directly: declare a derived key field (`register_key: Text unique`) and set it from the combination. Computed fields are the v0.7 lane for this |
| Price-lock sentences, derived states (`low_stock` from stock level), `"sees only their own"` privacy prose | No: declarative scope. Owner-scoping is enforced by runtime identity mode, not by the sentence |

Guard composition limit, honestly: a `unique` field plus an overlap
invariant on the same entity can make simulator scenarios fail each
other's guards, and two operations creating the same entity share
simulator state. Prefer one create operation per entity; if simulate
fails only on guard interaction, say so in an `unknown` or comment
rather than silently dropping enforcement.

## Skins, components, native override

Whole renders every control itself. On the `design` node, `skin:`
selects a shape/type/density/motion system (not a colour swap),
`components:` opts extra components in, and `native_override: true`
guarantees no browser-native select/alert/confirm/prompt/date/time
rendering and styled scrollbars (`whole visual` fails V012
otherwise). Product `background`/`ink`/`accent`/`font` tokens
override skin tokens; the skin keeps shape, density, type fallback
and motion. Unknown skin/component names and non-boolean
`native_override` are W021 errors; mixing skins across surfaces, or
declaring components/native_override with no skin, warns (the
`editorial` skin is the documented default).

Shipped skins (measured evidence in `benchmark/SKINS.md`):

| Skin | Shape | Type | Density | Motion |
|---|---|---|---|---|
| `editorial` | square corners, 2px ink rules, uppercase letterspaced labels | serif display and body | roomy, 48px controls | 160ms ease-out; things settle |
| `soft` | fully rounded pills, 28px panels, sentence-case labels | humanist sans | spacious, 52px controls | 240ms with a gentle overshoot |
| `technical` | 2px corners, hairlines, uppercase mono labels, tabular figures | monospace throughout | compact, 44px tap floor | 80ms linear; instant, mechanical |
| `brutalist` | hard square slabs, 4px ink borders, uppercase headings, no rounding | typewriter monospace (Courier New) | dense blocks, 48px controls | 0ms; no motion, state lands instantly |
| `warm` | gently rounded 16px controls, 24px panels, sentence-case labels | humanist serif (Palatino) | generous, 56px controls | 320ms gentle ease, no overshoot |

All five skins differ pairwise in shape, density, motion, type stack
and label treatment, asserted in tests, and every skin's token pairs
pass the contrast floors. Aliases: `mono` for technical, `brutal`/
`brutalist-mono` for brutalist, `human`/`warm-human` for warm; the
W021 repair text listing valid names is the authority. The skins
gallery shows every component live in every skin, no external
assets: `python3 -m whole.skins_gallery --out skins.html` (a
first-class CLI command is a pending coordinator step). Two more
design fields ride along: `component_budget: N` (byte budget, see
the budget construct) and `time_step: 15` (time-picker minute step;
5, 10, 15, 30 or 60, default 30).

Components are tree-shaken per product: used components are detected
from the graph, declared ones are emitted because the author opted
in, and unused ones emit no CSS/JS. The built-in set is `select`,
`modal`, `datepicker`, `timepicker`, `tooltip`, `toast`, `menu`,
`tabs`, `table`, `input`, `toggle`, `slider`, `scrollbar`, `focus`
and `states`, all keyboard-operable with ARIA roles, exercised
through a Node DOM stub in tests, including the popover portal with
viewport-edge flip/shift placement. That is static plus DOM-stub
evidence, not a real-browser or screen-reader pass; browser
verification is a v0.7 lane.

```whole-fragment
design ShopDesign {
  palette: "warm cream ground, ink text, one yellow accent; bright daylight"
  type: "one strong grotesque for headlines, one readable sans for body; five sizes maximum"
  voice: "direct, warm, no hype; every label says what happens next"
  motion: "fast and physical; confirmation lands with weight"
  background: "#EEE2B2"
  ink: "#111212"
  accent: "#8A6100"
  font: "Inter, system-ui, sans-serif"
  skin: editorial
  components: [menu, tabs, tooltip]
  native_override: true
}
```

## Money, consent and payments

Three layers, do not conflate them:

- **Graph layer**: money operations require `policy Money` (W006)
  and consent coverage (W046: declared `money:` movement uncovered
  is an error; inferred movement uncovered beside other consent is
  a warning; no consent node at all stays the W009 warning). The
  eight `money:` rules (W039–W045) gate amounts and state inside
  the product; see [MONEY.md](MONEY.md).
- **Mandate layer**: charge/refund/payout execute only through
  consent mandates (actor, allowed operations, per-transaction and
  total limits in minor units, currency, expiry, revocation) with
  idempotency keys and audit.
- **Provider layer**: a deterministic local sandbox ledger, and the
  default everywhere. No real money has moved and no provider has
  been chosen. The Paystack/Flutterwave adapters
  (`whole/payments_adapters.py`) are complete against the documented
  API shapes and mock-tested against a local server only — not
  live-verified — and refuse (`ProviderNotConfigured`) unless
  explicitly configured with `enabled=True` and a secret supplied
  through a secure flow. Readiness matrix, behaviour rules and the
  go-live checklist: `docs/PAYMENTS.md`. Sandbox webhook-shaped
  callbacks are HMAC-verified locally; duplicates are idempotent,
  forgeries rejected.

A complete money graph that checks with 0 errors and 0 warnings:

```whole
product TicketDesk {
  outcome: "Neighbours buy tickets for the hall show and get a receipt they can trust."
  non_goals: [resale_market, seat_maps]
  targets: [web, server, agent_mcp]
}

actor Buyer
actor Seller extends Buyer

entity Ticket {
  fields: [ticket_code: Text unique, buyer: Text, show: Text, price: Money, status: Status]
  lifecycle: [reserved, paid, used, refunded]
  invariant: "ticket_code is unique across all tickets"
  privacy: "visible to the buyer and the Seller"
}

operation ReserveTicket {
  actor: Buyer
  input: [ticket_code: Text, buyer: Text, show: Text, price: Money]
  effect: "create Ticket with status reserved"
  failure: "SoldOut: offer the next show, never oversell the hall"
  offline: "queue the reservation and confirm on reconnect"
}

operation PayForTicket {
  actor: Buyer
  input: [ticket]
  effect: "mark Ticket paid"
  failure: "PaymentFailed: keep the reservation, offer retry or cash at the door"
  offline: "reserve now, pay on reconnect"
}

journey BuyTicket {
  steps: [choose_show, ReserveTicket, PayForTicket, receipt]
  empty: "no shows listed: show the next hall date, never a blank page"
  error: "payment failed: reservation kept, retry or pay cash"
  offline: "reserve now, pay on reconnect, status shown honestly"
}

design HallDesign {
  palette: "warm paper ground, ink text, one red accent; bright hall daylight"
  type: "strong grotesque headlines, readable sans body; five sizes maximum"
  voice: "plain and neighbourly; every label says what happens next"
  motion: "fast and physical; the receipt lands with weight"
  background: "#FBF3E4"
  ink: "#201612"
  accent: "#B3261E"
  font: "Verdana, sans-serif"
  skin: editorial
  native_override: true
}

surface BuyerApp {
  actors: [Buyer, Seller]
  journeys: [BuyTicket]
  design: HallDesign
}

policy Money {
  rule: "every payment audited; idempotent charges; refunds need Seller"
}

consent TicketPayment {
  actor: Buyer
  operations: [PayForTicket]
  limits: "up to the ticket price per charge; revocable any time before the show"
}
```

Note what this does **not** do: `mark Ticket paid` records the state
change under the Money policy and consent scope; it does not move
real money. That stays sandbox-only until a provider is chosen.

### Money rules: ledger, escrow, split, rotation, deposit, equals, mandate, pool

Declared as repeatable `money:` fields on the operation they guard
and enforced before any effect clause runs — in the simulator, the
runtime (409 `money_rule_violation`, invariant code W039–W045) and
the generated web app — so a refused operation writes nothing. All
amounts are exact minor units; fractional money is refused, never
rounded; percentages are exact to 2dp. A `money:` rule requires
`policy Money` (W006) and consent coverage (W046, see the consent
construct), and unknown kinds/keys are checker errors, never
silently ignored. Full guide: [MONEY.md](MONEY.md).

```text
money: "ledger debit_account=debit_account credit_account=credit_account debit_amount=debit_minor credit_amount=credit_minor"
money: "escrow entity=EscrowHold ref=escrow_hold release_from=[delivered, arbitrated] amount_field=amount_minor released_field=released_minor release_amount=release_minor proportion=delivered_pct"
money: "split total=release_minor ref=order_ref parts=[farmer_minor:Order.farmer_pct, aggregator_minor:aggregator_pct, transporter_minor:10]"
money: "rotation recipient=member cycle=cycle paid_entity=Payout members_entity=Membership member_field=member position_field=payout_position scope=circle"
money: "deposit entity=Deposit ref=order_ref reference_field=order_ref amount_field=amount_minor required_entity=Order required_ref=order_ref required_field=deposit_required_minor accepted=[confirmed]"
money: "equals amount=amount_minor entity=Circle ref=circle field=contribution_minor"
money: "mandate entity=Mandate ref=mandate_ref actor=grantor_ref amount=release_minor operation=release_escrow actor_field=grantor_ref operation_field=scope limit_field=per_transaction_limit_minor total_limit_field=total_limit_minor usage_entity=Settlement usage_ref_field=mandate_ref usage_amount_field=release_minor usage_accepted=[settled] expires_field=expires_on today=today active=[active]"
money: "pool amount=payout_minor entity=Contribution amount_field=amount_minor scope_field=cycle scope=cycle accepted=[confirmed] own_field=owner_ref own=owner_ref"
```

- **ledger** (W039): distinct debit/credit accounts (separate
  inputs), debit == credit > 0 minor units; unbalanced entries
  refused.
- **escrow** (W040): hold must exist and sit in a `release_from`
  lifecycle state (early release refused; `release_from` may not
  cover every state); release (or full remainder) positive and
  ≤ held − already released. Proportion cap forms
  `proportion=<input>`, `proportion_field=<field>` (mutually
  exclusive) and/or `proportion_cap=<pct>`: cumulative released +
  this release ≤ floor(held × effective proportion); proportion
  forms require `released_field`. Ratio form
  `delivered=<input> ordered=<input>` (or `delivered_field=`/
  `ordered_field=`) derives the proportion by exact rational
  arithmetic floored to 2dp; a declared proportion that disagrees
  is refused and the derived proportion caps release.
- **split** (W041): each percentage is a literal, a `Decimal`
  input, or a referenced record's field (`Order.farmer_pct` plus
  `ref=<input>`; per-order stored terms). Percentages (≤2dp,
  dynamic may be 0) sum to exactly 100 at execution (99.99/100.01
  refused); largest-remainder allocation (ties: larger percentage,
  then declared order) sums to the total exactly. Input parts must
  match their allocation to the minor unit (rounding theft
  refused); created-entity-field parts are computed and injected.
- **rotation** (W042): recipient is the next unpaid member in order
  (`order=[...]` or membership records by `position_field`) for the
  cycle; out-of-turn/repeat payouts refused naming the expected
  recipient; completed cycles refuse until a new cycle value;
  void/cancelled payouts do not consume a turn; `scope=` filters by
  the same-named field.
- **deposit** (W043): accepted deposits referencing the target sum
  to at least the requirement, declared exactly one way:
  `required_minor=<literal>`, `required=<input>`, or stored terms
  `required_entity=/required_ref=/required_field=` read from the
  referenced record (prefer stored terms). A required amount of 0
  passes with no deposit (emergency terms); instalments sum;
  missing terms record refuses.
- **equals** (W044): the amount input equals the referenced
  record's field to the exact minor unit; missing/ambiguous record
  or off-by-one refuses.
- **mandate** (W045): the referenced mandate record must exist, be
  in an `active=[...]` state, name the actor input, cover the
  operation (`operation=` literal, the operation's own name, or
  `*`), match optional `scope=`, and authorise the amount up to
  `limit_field` per transaction; `expires_field=` + `today=<input>`
  refuses expired mandates against the declared date. Cumulative
  total: `total_limit_field=` plus usage history
  `usage_entity=/usage_ref_field=/usage_amount_field=`
  (`usage_accepted=`, `usage_status_field=`) caps accepted prior
  usage plus this amount at the total limit.
- **pool** (W044): amount equals the sum of accepted records in
  the declared scope to the minor unit; empty/corrupt pools refuse.
- **own-records scoping**: `own_field=<field> own=<input>` on
  escrow/deposit/equals/mandate/pool restricts prerequisites to
  that owner (sums count only own records); `own_context=person`
  or `own_field=owner_id` binds runtime identity over caller input.

Worked products: `examples/savings-circle.whole` (rotation, ledger,
equals) and `examples/farm-escrow.whole` (escrow + proportion,
per-order split, ledger, deposit). Limits: enforcement is on the
operation path (direct record add/edit can still write history, as
with other invariants); money prerequisite records are owner-filtered only where the
rule declares own-records scoping; amounts are minor units of the product
currency stated in `policy Money`, rules carry no currency code;
`released_minor` bookkeeping proof and general state
preconditions remain prose (see [MONEY.md](MONEY.md)).

## Diagnostics

Every diagnostic is `{code, severity, node, line, message, impact,
repair}`. Severity policy: clear structural breaks and unresolved
references are errors; ambiguous or judgement-call rules are
warnings. Errors block `simulate`/`build` and the MCP build tool;
warnings never block generation but are always reported with a
repair. Classify each warning before shipping: open unknown means
ask the human; money without consent or a partial workflow failure
path means fix now; design-token and coverage warnings mean fix or
explicitly accept with the human. Before adding a node for any
undeclared reference, check the spelling against declared names: a
near-miss is a typo to fix, not a node to create, and a stub created
to satisfy a reference must be filled with real scope in the same
session, never left generic. A repair that inserts a placeholder is
not done.

The table below is generated from `whole/checker.py`; do not edit it
by hand. Regenerate it with
`whole.docs_site.refresh_reference_w_table` (the docs site build does
this automatically, and tests fail if this copy is stale).

<!-- BEGIN GENERATED W-CODE TABLE (whole.docs_site) -->

| Code | Severity | Meaning (from checker.py) | Repair |
|---|---|---|---|
| `W000` | error | parse error (raised by the parser, not here) | Fix the syntax to the canonical form: one `kind Name {` block, one `key: value` per line, `}` alone on its line. |
| `W001` | error | product missing, or missing outcome/targets | Add `product Name { outcome: "..." targets: [web] }` and fill in both fields; scope first, always. |
| `W002` | error | entity missing fields/lifecycle/invariant/privacy | Declare the missing `fields`/`lifecycle`/`invariant`/`privacy` on the entity; state the invariant testably, not as prose filler. |
| `W003` | error | operation missing actor/input/effect/failure, or operation actor not declared | Declare the missing `actor`/`input`/`effect`/`failure`, and make `actor:` name a declared `actor` (add `actor Name` or fix the spelling). |
| `W004` | error | journey missing steps/empty/error/offline branches | Declare the missing `steps`/`empty`/`error`/`offline` branch: what the user sees and does next, never a dead end. |
| `W005` | error | design missing palette/type/voice/motion, or surface missing journeys/design | Decide the missing design fields (`palette`/`type`/`voice`/`motion`) explicitly, or wire the surface with `journeys:` and `design:`; defaults do not compile. |
| `W006` | error | money-moving operation but no policy Money | Add `policy Money { rule: "every payment audited; idempotent charges" }` (refunds and who may issue them belong in the rule too). |
| `W007` | error/warning | unknown missing blocks/question (error); a fully declared open unknown (warning) | Declare `blocks:` and the exact `question:` to ask the human; a complete unknown is a warning until answered, and `safe_default:` is what ships meanwhile. |
| `W008` | error | duplicate node, or surface referencing an unknown journey/design | Rename or merge the duplicate node, or declare the referenced journey/design (check spelling first: a near-miss is a typo, not a new node). |
| `W009` | error/warning | consent missing actor, operations/scope, or limits/rule, or referencing an undeclared actor/operation (error); money-moving operation with no consent node at all (warning: consent recommended, a Money policy may already govern it) | Declare `actor:`, `operations:` and `limits:` on the consent node with names that resolve; for the warning, add a consent node scoping the money operation. |
| `W010` | error/warning | workflow missing trigger (cadence/schedule count as a time trigger)/steps, a PascalCase step referencing an undeclared operation, or no failure path at all -- none of failure/retry/compensation (error); some but not all of failure/retry/compensation declared (warning: resilience depth, not structure) | Declare `trigger:` and `steps:` naming declared operations, plus `failure:`, `retry:` and `compensation:` so a failed step has a defined outcome. |
| `W011` | error/warning | budget missing metric/limit (error); limit with no number in it, or native targets (ios/android/windows) with no budget node (warning: an undeclared/unenforceable budget is a risk, not a broken reference) | Declare `metric:` and a numeric `limit:` (for example `"200ms"` or `"50MB"`); native targets need at least one budget node. |
| `W012` | error/warning | unresolved references: effect 'create/move <Entity>' targeting an undeclared entity, PascalCase journey step that is not an operation, surface actors naming an undeclared actor (error); entity field / operation input naming a Capitalized undeclared entity/actor, or a surface whose journeys use operations by actors outside the surface's declared actors (warning: these may be external types or an intentionally shared / read-only surface) | Declare the referenced entity/operation/actor or fix the name; lowercase steps and inputs are plain UI steps/values, PascalCase must resolve. |
| `W013` | error/warning | design ink/background contrast below 4.5:1 (error, ratio computed); accent/background below 3.0:1, slop-default phrasing in palette/type ('purple gradient', 'glassmorphism', 'inter everywhere'), missing background/ink/accent tokens, or a token that is not a hex colour (warning: accent may be decorative, prose may still guide a human, but tokens drive the UI) | Give `background:`/`ink:`/`accent:` hex tokens reaching 4.5:1 ink-on-background (3.0:1 for accent), and replace slop-default palette/type phrasing with a specific decision. |
| `W014` | error | actor extends an undeclared actor, or an extends cycle (inheritance must resolve) | Declare the parent actor or fix the `extends` name; break any extends cycle so permission inheritance resolves. |
| `W015` | error/warning | integration missing provider/system or operations/purpose (error: the integration is a fragment); integration missing failure handling, or logic missing input/output (warning: failure may be handled by a workflow, logic may be a declarative rule) | Declare the integration's `provider:`/`operations:` and its `failure:` handling; declare `input:`/`output:` on logic nodes. |
| `W016` | error/warning | typed fields: unknown type name, duplicate field, unknown modifier (error); status field typed as something other than Status (warning) | Use a known type (see the type table), remove the duplicate field, drop the unknown modifier, and type `status` fields as `Status`. |
| `W017` | error | effect misuse: increment/decrement/set/append/ mark/cancel targeting an undeclared entity or field, increment/decrement on a non-numeric field, append to a numeric field, amount/value expression that is neither an input nor a literal, input type conflicting with the field type it feeds | Target a declared entity and field, increment/decrement only numeric fields, and make the amount an input or a literal of a matching type. |
| `W018` | error/warning | invariant declaration that cannot be enforced: uniqueness naming no declared field, overlap with no TimeRange/Time/slot field (error); overlap scope naming no field (warning: guard applies to every record) | Name the unique field (`sku: Text unique`) or give the overlap invariant a `TimeRange`/`Time` field plus its scope field (for example `for one barber`). |
| `W019` | error | never-negative invariant naming an undeclared or non-numeric field | Name the field in the invariant (`"stock never goes below zero"`) and type it `Quantity` (or another numeric type). |
| `W020` | warning | declared budget blown in runtime telemetry | Raise the declared budget limit, reduce operation count/latency, or record why the blown budget is acceptable; telemetry never fakes enforcement. |
| `W021` | error/warning | skin/component system: unknown skin or component name, or a native_override value that is not true/false (error); mixing skins across the surfaces of one product, or native_override / components declared with no skin (warning: the editorial skin is the documented default) | Use a built-in skin/component name exactly as the diagnostic lists them, write `native_override: true` or `false`, declare the skin explicitly, and pick one skin per product. |
| `W022` | warning | completeness: an entity no operation effect ever writes (dead scope -- e.g. a hand-modelled AuditEntry; auditing is automatic, see AGENTS.md) | Add an operation whose effect writes the entity, or delete the entity; auditing is automatic, so never hand-model an `AuditEntry`. |
| `W023` | error | computed field unknown/malformed dependency | Fix the computed expression to depend only on declared fields/relations (count/sum/average/min/max/elo or arithmetic over own fields). |
| `W024` | error | computed field dependency cycle | Break the computed-field dependency cycle: derive from stored fields or another entity, not in a loop. |
| `W025` | error | computed field type mismatch | Change the computed field's declared type to match its expression, or change the expression to produce the declared type. |
| `W026` | error | view declaration invalid | Declare the view's entity (resolving), actor, filter fields, group_by/aggregate/sort columns and empty branch honestly. |
| `W027` | error | composite invariant invalid | Write composite clauses as distinct/disjoint/bounded/balanced over declared fields; every clause must be enforceable. |
| `W028` | error | algorithm declaration invalid | Declare algorithm input/output/contract/complexity and a verified implementation name (for example swiss). |
| `W029` | error | algorithm output violates its contract | The algorithm output broke its contract: fix the implementation or inputs; never ship a contract-violating result. |
| `W030` | error/warning | component byte budget exceeded (error when a component_budget is declared on the design node, warning at the default threshold) | Drop declared-but-unused components, or raise/declare component_budget on the design node if the weight is intended. |
| `W031` | error | conditional effect / guard expression invalid | Write conditional clauses as '<effect> [where ...] [when/unless <expr>]' and guards as safe comparisons over inputs/fields. |
| `W032` | error | enum type invalid or handling not exhaustive | Declare Enum[value, value] with unique snake_case values and handle every case. |
| `W033` | error | DateTime/duration declaration invalid | Use ISO DateTime values and durations like 14d, 2h 30m or P14D. |
| `W034` | error | recurrence/schedule declaration invalid | Use daily/weekly:Mon,Wed/monthly:15/every:2w with optional '; except ...' exceptions. |
| `W035` | error | file/attachment policy invalid | Declare a file policy the store can enforce: max_size and allowed types. |
| `W036` | error | notification declaration invalid (channel/ template/consent) | Declare channel, template, actor and consent on the notification; template variables must resolve. |
| `W037` | error | realtime subscription/clock declaration invalid | Declare subscription channel/entity/events/actor that resolve, and clocks with duration/increment/expiry. |
| `W038` | error/warning | bracket/tiebreak/prize declaration invalid (warning: seeding assumed) | Declare bracket as single_elimination/double_elimination/round_robin seeded or unseeded, tiebreaks from the known list, prize percentages summing to 100. |
| `W039` | error | money ledger rule invalid: malformed/unknown money rule, unresolved account/amount inputs, or debit and credit naming one account | Write the ledger rule canonically (money: "ledger debit_account=... credit_account=... debit_amount=... credit_amount=...") with two distinct account inputs and Money minor-unit amount inputs; unknown money kinds/keys are refused, never ignored. |
| `W040` | error | money escrow rule invalid: undeclared hold entity/fields, release_from outside the lifecycle, or release allowed from every state | Declare the escrow hold entity and amount_field, and release_from naming only the delivered/arbitrated lifecycle states (never every state, or the hold could release immediately). |
| `W041` | error | money split rule invalid: percentages not summing to exactly 100, or a part with nowhere to land (not an input or created-entity field) | Make split percentages sum to exactly 100 (2dp allowed) and give every part somewhere to land: an operation input (validated to the minor unit) or a field of the created entity (computed and injected). |
| `W042` | error | money rotation rule invalid: no single order source, or paid-history fields undeclared | Declare exactly one rotation order source (order=[...] or members_entity with member_field/position_field) and paid-history fields on the paid entity for recipient and cycle. |
| `W043` | error | money deposit rule invalid: required deposit undeclared/ambiguous, or accepted states outside the deposit lifecycle | Declare exactly one required deposit (required=<input> or required_minor=<minor units>) and accepted states inside the deposit entity lifecycle. |
| `W044` | error | money equals rule invalid: amount not bound to a declared record field (cross-entity amount equality against stored terms) | Bind the amount to stored terms canonically (money: "equals amount=<Money input> entity=<Entity> ref=<input> field=<Money field>") so it must equal the referenced record's field to the exact minor unit; declare the entity and field it reads. |
| `W045` | error | money mandate rule invalid: mandate-record gating undeclared/ambiguous (actor, scope, limit, expiry judged against declared today) | Gate the operation on a declared mandate record (money: "mandate entity=<Mandate> ref=<input> actor=<input> amount=<Money input> ...") with actor/operation/limit fields on that entity, active states inside its lifecycle, and expires_field= paired with today=<Date input> so expiry is judged against a declared date, never a hidden clock. |
| `W046` | error/warning | consent completeness: an operation that moves money but no consent node covers it. Declared money movement (a money: ledger/escrow/split/ rotation rule) uncovered is an error, as is a consent_exemption that is not a justified cash_at_counter/payer_present declaration or that tries to exempt declared money movement; inferred money movement (pay/charge/refund/ payout-shaped name or effect, or increment/ decrement of a Money-typed field) uncovered while consent is declared elsewhere is a warning. No consent node at all stays the W009 warning. Read-only/reporting operations are not money-moving. | Cover the money-moving operation with a consent node listing it in operations: (actor = who grants, limits = cap/expiry/revocation), or name that node on the operation with consent: <ConsentName>; declared money: movement always needs a consent node, and only inferred movement may instead carry a justified consent_exemption: "cash_at_counter: <who is present, what amount is locked, no stored credential or deferred charge>" (or payer_present:). |
| `W047` | error | adapt node incomplete or unconsented: an adaptation loop must declare sense, when and propose, and consent must be exactly "required" -- the organism proposes, it never self-modifies without consent | Complete the adapt node (sense: what it observes, when: the trigger condition, propose: the exact change it proposes) and set consent: required. Adaptations are proposals until a human or authorised agent consents; there is no automatic self-modification mode. See docs/LIVING.md. |

<!-- END GENERATED W-CODE TABLE -->

Two code families live outside the checker table. `W020` is the
runtime budget diagnostic: error when a declared budget is blown in
telemetry, warning at a threshold, reported by `GET /api/telemetry`.
`V001`–`V012` are the visual verifier's codes (`whole visual`):
contrast, spacing, type scale, overflow, tap targets, focus, labels,
token drift, anti-slop similarity (a score of 0.60 or more is an
error) and the V012 native-override audit. Registry, evolution and
import failures carry their own structured codes in their modules;
the shape is the same `{code, message, impact, repair}` discipline.

## CLI, runtime API and agent interface

```bash
python3 -m whole check     examples/barbershop.whole
python3 -m whole graph     examples/barbershop.whole
python3 -m whole simulate  examples/clinic.whole
python3 -m whole build     examples/inventory.whole --out dist/inventory
python3 -m whole native    examples/barbershop.whole --out dist/barbershop/native
python3 -m whole serve     examples/barbershop.whole --port 8765 --db whole.db
python3 -m whole serve     examples/barbershop.whole --require-identity --db whole.db
python3 -m whole visual    examples/barbershop.whole
python3 -m whole fmt       examples/clinic.whole --check
python3 -m whole lsp
python3 -m whole mcp
python3 -m whole playground
python3 -m whole docs --out docs-site
python3 -m whole registry-list
python3 -m whole registry-verify booking
python3 -m whole registry-publish path/to/module
python3 -m whole registry-install booking --out my-app/registry
python3 -m whole quality --strict
python3 -m whole build     examples/clinic.whole --single-file
python3 -m whole serve     examples/clinic.whole --multi-tenant --scheduler
python3 -m whole resolve   booking payments
python3 -m whole import    tests/fixtures/paws_clinic_openapi.json --out /tmp/imported.whole
python3 -m whole eject     examples/barbershop.whole --out /tmp/ejected
python3 -m whole diff      old.whole new.whole
python3 -m whole sync      examples/barbershop.whole --db-a a.db --db-b b.db
python3 -m whole hosted    examples/barbershop.whole
python3 -m whole preflight --db whole.db --registry registry
python3 -m whole backup    --db whole.db --registry registry --out backups/2026-12-31
python3 -m whole backup-verify backups/2026-12-31 --require-signature
python3 -m whole restore   backups/2026-12-31 --dest restored
python3 -m whole dashboard examples/barbershop.whole --db whole.db --html dashboard.html
python3 -m whole benchmark examples --out BENCHMARK.md
python3 -m whole perf --scales 1000,5000,10000
```

The runtime (`whole serve`, stdlib HTTP + SQLite) exposes
`POST /api/operations/<Name>`, `GET /api/records/<Entity>`,
`GET /api/operations`, `GET /api/audit`, `GET /api/graph`,
`GET /api/telemetry`, consent grant/revoke endpoints, and in identity
mode the `/api/identity/*` family (persons, roles, grants,
delegation, shares, challenge/session). Operation execution enforces
actor permission including inheritance, validation, declared failure
messages, idempotency keys and append-only audit. Default
actor-token mode is local-dev grade: tokens expire and can be
revoked, but the minting endpoint must stay on localhost or be
disabled; `--require-identity` is the per-person path.

Hosted operations (`whole/hosted_ops.py`, runbook
[HOSTED.md](HOSTED.md); no public hosting exists — these operate a
server you run yourself): `whole preflight` is the deployment
checklist (secrets by presence/length only, never values),
`whole backup` snapshots the SQLite database plus registry into a
manifest-signed backup directory, `whole backup-verify` verifies
checksums/integrity/signature, `whole restore` restores a verified
backup (refusing corrupt backups and non-empty destinations), and
`whole dashboard` emits audit-derived request/error/refusal counts,
budget status and sync lag as JSON plus optional static HTML.

Further commands, each documented in its own module:
`whole model-benchmark`, `whole repair-trial`, `whole skins-gallery`,
`whole browser-verify`, `whole scan-secrets`, `whole release`,
`whole release-verify`, `whole benchmark-guard`, `whole demo`,
`whole systems-check`, `whole systems-eject`, `whole import-format`,
`whole export-format`, `whole adapter-check`, `whole resilience`,
`whole compat`, `whole wasm-encode`, `whole systems-runtime`,
`whole systems-bootimage`, `whole benchmark-pilot`, `whole doctor`
(environment diagnosis, never crashes), `whole eject-ts`
(TypeScript server skeleton), `whole migrate-sql` (forward/rollback
DDL), `whole docker` (Dockerfile/compose), `whole attest`,
`whole attest-verify`, `whole attest-demo` (SBOM attestation chain,
docs/ATTESTATION.md) and `whole --version`.

The MCP server (`whole mcp`, JSON-RPC 2.0 over stdio) exposes
`whole_author_guide`, `whole_read_graph`, `whole_check`,
`whole_diagnostics`, `whole_propose_patch`, `whole_apply_patch`
(sandboxed to `WHOLE_MCP_ROOT`), `whole_simulate` and `whole_build`.
The canonical graph JSON shape for constrained generation is
`schema/whole-graph.schema.json`. Graph diff plus generated data
migration (field add/remove/rename, lifecycle remap, rollback,
old-data-survives proof) is `whole diff`; module dependency
resolution with semver ranges is `whole resolve`.

## Wiring (v0.9)

Runtime tenancy (header context, cross-tenant 404), federation calls
from operations (contract + consent both sides + dual audit),
notifications delivered from effects through the sandbox ledger,
SSE replay/resume (`Last-Event-ID`), clock/schedule execution,
external-asset builds with strict CSP and SRI (`--single-file`
legacy), encrypted storage via WebCrypto envelope when the design
declares `encrypt_storage: true`, WebAuthn verification
(CBOR/COSE, ES256/EdDSA/RS256) plus per-node Ed25519 identity, and
the `whole quality` gate (coverage/mutation/drift/benchmark guard).
Registry modules: booking, curriculum, fees, inventory, mentorship,
payments, swiss, tracking.

## Lowerings and their honest depth

- **Whole Web**: any graph lowers to a working web app (entities to
  data plus forms/tables, operations to executable actions with
  validation, permission, failure, offline queue and audit, journeys
  to navigation, design tokens and skin to UI). Proven on several
  product shapes with no compiler changes. The actor selector in a
  generated app is a role switch; real enforcement is the runtime
  API.
- **Whole Native**: installable PWA (manifest, service worker,
  offline page, PNG icon sets including maskable), deep-link map,
  Swift App Intents and Kotlin AppFunctions stubs per operation,
  store listing/screenshot/privacy drafts, Electron/Tauri desktop
  scaffolds, and per-target packaging/signing/store checklists. No
  native binary has been built in this environment (no
  Java/Gradle/Swift/dotnet/Rust toolchain here); signing and store
  submission are account/toolchain-gated. The PWA is real once
  hosted on HTTPS.
- **Server and agent_mcp**: API spec plus MCP tool manifest per
  operation, same permissions and audit as the human surface.
- **Sync**: event-log replication between runtimes with Lamport
  stamps, idempotent import, offline queue and deterministic conflict
  resolution (earliest create wins; an overlapping double-booking
  loser is cancelled and auditable, never silently lost). Signing is
  opt-in HMAC with a shared key, not public-key identity; without
  keys, peers are trusted. Only uniqueness/overlap-shaped invariants
  are repaired by conflict resolution. Identity sync across nodes is signed and
  revocation-monotonic (v0.7).
- **Registry**: modules are graph fragments plus contracts,
  provenance hash and an SBOM-style manifest, gated on 0 checker
  errors and a full simulator pass before listing/install. There is
  no public registry service; hosted registry install does not
  auto-fetch dependencies. Product-level SBOM (`whole sbom`) and reproducible-build
  verification (`whole verify-reproducible`) landed in v0.7.
- **Import/eject**: OpenAPI JSON in, conventional code out; see the
  [migration guide](MIGRATION.md) for exactly what each preserves.

## Further reading

- [Tutorial](TUTORIAL.md): first product in 15 minutes.
- [Migration](MIGRATION.md): from React + API + database to Whole,
  and back out again.
- [FAQ](FAQ.md): the small-model claim, native, payments, naming and
  open-versus-closed, answered without overselling.
- `AGENTS.md`: the authoring guide for AI agents, including field
  reference and authoring-trial lessons.
- `benchmark/SKINS.md`, `BENCHMARK.md`, `benchmark/PERF.md`: measured
  evidence with caveats.

CLI: `whole ibog-export <file.whole>`, `whole ibog-validate <bundle.json>`, `whole ibog-import <bundle.json>` — iBOG flagship bundle boundary, see docs/IBOG.md.
