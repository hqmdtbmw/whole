# Cookbook: ten recipes that check clean

Each recipe is a complete `.whole` program, not a fragment: copy it
into the named file and run the commands under it. Every sample in
this file is extracted and verified (0 checker errors; recipe 4 has
one deliberate `W007` warning), the same convention as the
[tutorial](TUTORIAL.md). The [reference](REFERENCE.md) is the full
construct and diagnostic list; [AGENTS.md](../AGENTS.md) is the
authoring guide for agents. Commands assume the repository root and
`python3 -m whole` (a `whole` command also works after
`pip install -e .`).

## 1. Book a room without double-booking

**Problem.** Two people confirm the same room at the same time, and the loser finds out at the door.

**Pattern.** A `TimeRange` field plus an overlap invariant phrased so the checker can compile it (`no two confirmed bookings overlap for one room`). The guard is enforced in the checker, simulator, runtime and generated web app, and cancelling frees the slot. Name the scope field (`for one room`); an overlap invariant with no temporal field is error `W018`.

Save as `roombook.whole`:

```whole
product RoomBook {
  outcome: "Teams book meeting rooms without double-booking, online or offline."
  non_goals: [catering, visitor_management]
  targets: [web, agent_mcp]
}

actor Member
actor Admin extends Member

entity Booking {
  fields: [room: Text, member: Text, slot: TimeRange, status: Status]
  lifecycle: [confirmed, cancelled, completed]
  invariant: "no two confirmed bookings overlap for one room"
  privacy: "visible to all members; only the booking member or Admin can cancel"
}

operation BookRoom {
  actor: Member
  input: [room: Text, member: Text, slot: TimeRange]
  requires: "slot is free"
  effect: "create Booking with status confirmed"
  failure: "SlotTaken: offer the nearest free slots, never double-book"
  offline: "queue on device and reconcile, earliest confirmation wins"
}

operation CancelRoom {
  actor: Member
  input: [booking]
  effect: "move Booking to cancelled"
  failure: "AlreadyCompleted: explain and offer to book a new slot"
  offline: "queue the cancellation, slot frees on reconnect"
}

journey BookAndCancel {
  steps: [choose_room, choose_slot, BookRoom, confirmation, CancelRoom]
  empty: "no rooms free: offer the next free slot, never a dead end"
  error: "slot taken: show who holds it and the nearest alternatives"
  offline: "browse the cached calendar, queue the booking"
}

design RoomDesign {
  palette: "warm paper ground, ink text, one green accent; bright daylight, never dark or moody"
  type: "one strong grotesque for headlines, one readable sans for body; five sizes maximum"
  voice: "direct and warm; every label says what happens next"
  motion: "fast and physical; confirmation lands with weight, nothing floats"
  background: "#FAF7EF"
  ink: "#1A1D16"
  accent: "#2E7D4F"
  font: "Inter, system-ui, sans-serif"
  skin: editorial
  native_override: true
}

surface MemberApp {
  actors: [Member, Admin]
  journeys: [BookAndCancel]
  design: RoomDesign
}

policy Access {
  rule: "members see all bookings; only the owner or Admin cancels"
}
```

```bash
python3 -m whole check roombook.whole
python3 -m whole simulate roombook.whole
python3 -m whole build roombook.whole --out dist/roombook
```

**Honest limit.** Only the documented invariant phrasings compile (see the reference, *Invariants: enforced versus prose*). A prettier sentence about fairness is declared scope, not enforcement, and must not be claimed as a guard.

## 2. Sell stock without overselling

**Problem.** The last item is sold twice because the order and the stock decrement are separate, unguarded writes.

**Pattern.** Type `stock` as `Quantity`, state `stock never goes below zero`, and join the two writes in one atomic effect: `create Order ...; decrement Product.stock by quantity`. If any clause would break an invariant, nothing changes. A mutation naming an undeclared entity or field, or decrementing a non-numeric field, is error `W017`.

Save as `cornerstock.whole`:

```whole
product CornerStock {
  outcome: "The owner tracks stock and the cashier sells from one place, with every sale audited."
  non_goals: [marketplace, delivery]
  targets: [web, server, agent_mcp]
}

actor Owner
actor Cashier

entity Product {
  fields: [sku: Text unique, name: Text, price: Money, stock: Quantity, status: Status]
  lifecycle: [active, archived]
  invariant: "sku is unique across the catalogue"
  invariant: "stock never goes below zero"
  privacy: "visible to Owner and Cashier"
}

entity Order {
  fields: [customer: Text, product: Product, quantity: Quantity, total: Money, status: Status]
  lifecycle: [placed, fulfilled, cancelled]
  invariant: "quantity never goes below zero"
  privacy: "visible to the customer, the Cashier and the Owner"
}

operation AddProduct {
  actor: Owner
  input: [sku: Text, name: Text, price: Money, stock: Quantity]
  effect: "create Product with status active"
  failure: "DuplicateSku: a product with that sku exists, edit it instead"
  offline: "queue on device and reconcile, earliest entry wins"
}

operation SellItem {
  actor: Cashier
  input: [product: Product, quantity: Quantity, customer: Text, total: Money]
  requires: "stock covers the quantity"
  effect: "create Order with status placed; decrement Product.stock by quantity"
  failure: "OutOfStock: offer what is on the shelf, never sell air"
  offline: "sell now, reconcile stock on reconnect"
}

journey Sell {
  steps: [check_stock, SellItem, receipt, AddProduct]
  empty: "shelf empty: show what arrives tomorrow, never a dead end"
  error: "out of stock: order is not created and stock is unchanged"
  offline: "sell now, reconcile on reconnect, status shown honestly"
}

design ShopDesign {
  palette: "warm paper ground, ink text, one green accent; bright daylight, never dark or moody"
  type: "one strong grotesque for headlines, one readable sans for body; five sizes maximum"
  voice: "direct and warm; every label says what happens next"
  motion: "fast and physical; confirmation lands with weight, nothing floats"
  background: "#FAF7EF"
  ink: "#1A1D16"
  accent: "#2E7D4F"
  font: "Inter, system-ui, sans-serif"
  skin: technical
  native_override: true
}

surface CounterApp {
  actors: [Owner, Cashier]
  journeys: [Sell]
  design: ShopDesign
}

policy Access {
  rule: "actors see only their own data unless Owner"
}
```

```bash
python3 -m whole check cornerstock.whole
python3 -m whole simulate cornerstock.whole
python3 -m whole serve cornerstock.whole --port 8765 --db cornerstock.db
```

**Honest limit.** The decrement targets the product the runtime resolves from the input; use an explicit `where sku = sku` clause when several records could match, because an ambiguous `where` is refused rather than guessed.

## 3. Take money only under consent

**Problem.** An operation moves money, but nobody declared who authorised it, up to what limit, or what happens on refund.

**Pattern.** Three declarations together: `policy Money` (required by `W006` for any pay/charge/refund/payout operation), a `consent` node scoping the operation to an actor with limits and revocation (`W009` warns when a money operation has none), and a `requires` line naming the mandate. At runtime, money moves only through a mandate with per-transaction and total limits, expiry, revocation, an idempotency key and an audit entry (`whole/payments.py`).

Save as `feedesk.whole`:

```whole
product FeeDesk {
  outcome: "Parents pay term fees and get a receipt; every charge is consented and audited."
  non_goals: [loans, payroll]
  targets: [web, server, agent_mcp]
}

actor Parent
actor Bursar

entity Invoice {
  fields: [reference: Text unique, parent: Text, amount: Money, status: Status]
  lifecycle: [issued, paid, void]
  invariant: "reference is unique across all invoices"
  invariant: "amount never goes below zero"
  privacy: "visible to the paying parent and the Bursar"
}

operation IssueInvoice {
  actor: Bursar
  input: [reference: Text, parent: Text, amount: Money]
  effect: "create Invoice with status issued"
  failure: "DuplicateReference: open the existing invoice instead"
  offline: "queue issuance, reference is confirmed on reconnect"
}

operation PayFee {
  actor: Parent
  input: [invoice, method]
  requires: "an active mandate covers this invoice and amount"
  effect: "charge the invoice amount and mark Invoice paid"
  failure: "PaymentFailed: invoice stays issued, offer retry or cash at the desk"
  offline: "never charge offline; queue the intent and charge on reconnect"
}

journey Pay {
  steps: [open_invoice, PayFee, receipt]
  empty: "no invoice due: say so plainly and show the last receipt"
  error: "payment failed: invoice unchanged, retry or pay cash"
  offline: "show the invoice from cache, charge only on reconnect"
}

design FeeDesign {
  palette: "warm paper ground, ink text, one amber accent; bright daylight, never dark or moody"
  type: "one strong grotesque for headlines, one readable sans for body; five sizes maximum"
  voice: "direct and warm; every label says what happens next"
  motion: "fast and physical; confirmation lands with weight, nothing floats"
  background: "#FAF7EF"
  ink: "#1A1D16"
  accent: "#8A6100"
  font: "Inter, system-ui, sans-serif"
  skin: warm
  native_override: true
}

surface ParentApp {
  actors: [Parent, Bursar]
  journeys: [Pay]
  design: FeeDesign
}

policy Money {
  rule: "every payment audited; idempotent charges; refunds need Bursar and go to the original method"
}

consent FeeMandate {
  actor: Parent
  operations: [PayFee]
  limits: "named invoice only, per-charge and total caps in minor units, expires at term end, revocable anytime"
  revocable: "Parent can revoke in the app or at the desk, revocation is audited"
}
```

```bash
python3 -m whole check feedesk.whole
python3 -m whole simulate feedesk.whole
python3 -m whole build feedesk.whole --out dist/feedesk
```

**Honest limit.** Payments are sandbox only: the bundled provider is a local deterministic ledger and the Paystack/Flutterwave adapters are unconfigured skeletons with no keys and no network. No real money moves until a human chooses a provider and a reviewed integration lands; declare that choice as an `unknown` (recipe 4), never invent it.

## 4. Record an undecided decision instead of guessing

**Problem.** The brief does not say how payment happens, and an agent that silently picks a provider has invented product scope.

**Pattern.** An `unknown` node: what it `blocks`, the exact `question` to ask the human verbatim, and the `safe_default` that ships meanwhile. A complete unknown is a warning (`W007`), visible until answered; it does not block the build. An unknown missing `blocks` or `question` is an error, because a vague unknown is just a hidden guess. This recipe therefore checks with **0 errors and 1 warning**, on purpose.

Save as `trimbook.whole`:

```whole
product TrimBook {
  outcome: "Customers book haircuts and pay at the shop; the owner runs the day from one place."
  non_goals: [marketplace, multi_branch]
  targets: [web, agent_mcp]
}

actor Customer
actor Barber

entity Booking {
  fields: [customer: Text, barber: Text, slot: TimeRange, price: Money, status: Status]
  lifecycle: [confirmed, completed, cancelled]
  invariant: "no two confirmed bookings overlap for one barber"
  privacy: "visible to the customer, the assigned barber and the owner"
}

operation BookHaircut {
  actor: Customer
  input: [customer: Text, barber: Text, slot: TimeRange, price: Money]
  effect: "create Booking with status confirmed"
  failure: "SlotTaken: offer nearest free slots, never double-book"
  offline: "queue on device and reconcile, earliest confirmation wins"
}

journey Book {
  steps: [choose_barber, choose_slot, BookHaircut, confirmation]
  empty: "no slots today: offer tomorrow first, never a dead end"
  error: "slot taken: offer the nearest free slot"
  offline: "book now, confirm on reconnect"
}

design TrimDesign {
  palette: "warm paper ground, ink text, one amber accent; bright daylight, never dark or moody"
  type: "one strong grotesque for headlines, one readable sans for body; five sizes maximum"
  voice: "direct and warm; every label says what happens next"
  motion: "fast and physical; confirmation lands with weight, nothing floats"
  background: "#FAF7EF"
  ink: "#1A1D16"
  accent: "#8A6100"
  font: "Inter, system-ui, sans-serif"
  skin: editorial
  native_override: true
}

surface CustomerApp {
  actors: [Customer, Barber]
  journeys: [Book]
  design: TrimDesign
}

policy Access {
  rule: "customers see only their own bookings"
}

unknown PaymentProvider {
  blocks: [BookHaircut]
  question: "Paystack, Flutterwave, or cash-only at launch?"
  safe_default: cash_only
}
```

```bash
python3 -m whole check trimbook.whole   # expect 0 errors, 1 warning (W007)
```

**Honest limit.** `blocks` surfaces the question; it does not stop the build. If the safe default is not actually safe to ship, do not declare one, and treat the warning as a release gate in your own process.

## 5. Reuse a verified capability instead of re-declaring it

**Problem.** Booking and payments scope is re-invented in every product, slightly wrong each time.

**Pattern.** A top-level `use booking` or `use payments@1.0.0` line expands a verified registry module before parsing. Your product must declare the actors the capability requires (`Customer`, `Barber` here), expansion refuses name collisions and unverified or tampered modules, and modules are gated on 0 checker errors plus a full simulator pass before listing. `python3 -m whole registry-list` shows the eight modules (booking, curriculum, fees, inventory, mentorship, payments, swiss, tracking); `use fees` pulls payments in as a dependency.

This sample is fenced as text, not `whole`, for an honest reason: `use` lines are expanded by the CLI/registry layer before the parser runs, so the raw text is not yet a parseable program. The expanded graph is what checks clean, and the command below proves it. The same program ships as `registry/demo.whole`.

Save as `trimbook-registry.whole`:

```text
product TrimBook {
  outcome: "Customers book and pay for haircuts; the owner runs the shop from one place, online or offline."
  non_goals: [marketplace, multi_branch]
  targets: [web, agent_mcp]
}

actor Customer
actor Barber
actor Owner extends Barber

use booking
use payments@1.0.0

journey BookAndPay {
  steps: [choose_barber, choose_service, choose_slot, BookHaircut, Pay, confirmation]
  empty: "no slots today: offer tomorrow first, never a dead end"
  error: "payment failed: booking kept, retry or pay cash at the shop"
  offline: "book now, pay on reconnect, status shown honestly"
}

design TrimDesign {
  palette: "warm cream ground, ink text, one yellow accent; bright daylight, never dark or moody"
  type: "one strong grotesque for headlines, one readable sans for body; five sizes maximum"
  voice: "direct, warm, no hype; every label says what happens next"
  motion: "fast and physical; confirmation lands with weight, nothing floats or glows"
  background: "#EEE2B2"
  ink: "#111212"
  accent: "#8A6100"
  font: "Inter, system-ui, sans-serif"
}

surface CustomerApp {
  journeys: [BookAndPay]
  design: TrimDesign
}

policy Access {
  rule: "actors see only their own data unless Owner"
}
```

```bash
python3 -m whole registry-list
python3 -m whole registry-verify booking
python3 -m whole check trimbook-registry.whole
python3 -m whole simulate trimbook-registry.whole
```

**Honest limit.** There is no public registry service; modules are local directories with an SBOM-style manifest and provenance hash, signing is HMAC with a shared key rather than public-key identity, and hosted registry install does not auto-fetch dependencies.

## 6. Derive standings; never hand-input a computed value

**Problem.** Points typed by hand drift from results, and a standings screen built as a fake read operation has no actor, empty branch or audit shape.

**Pattern.** Declare the derived field typed in `fields:`, then derive it with a `computed:` line (`points = won * 3`; `count`/`sum`/`average`/`min`/`max` and `elo(...)` over related records also compile). Unknown dependencies, cycles and type mismatches are `W023`-`W025`. Read scope is a `view`: one declaration generates the UI section, `GET /api/views/standings` and an MCP `view_standings` tool (invalid views are `W026`).

Save as `leaguedesk.whole`:

```whole
product LeagueDesk {
  outcome: "Clubs record match results and everyone sees standings that are always derived, never hand-edited."
  non_goals: [betting, transfers]
  targets: [web, agent_mcp]
}

actor Secretary
actor Spectator

entity Team {
  fields: [code: Text unique, name: Text, played: Quantity, won: Quantity, points: Quantity, status: Status]
  lifecycle: [active, withdrawn]
  invariant: "code is unique across all teams"
  invariant: "points never goes below zero"
  computed: "points = won * 3"
  privacy: "standings are public; contact details are not stored here"
}

entity Match {
  fields: [reference: Text unique, home: Text, away: Text, status: Status]
  lifecycle: [scheduled, confirmed, disputed]
  invariant: "reference is unique across all matches"
  privacy: "visible to everyone once confirmed"
}

operation RegisterTeam {
  actor: Secretary
  input: [code: Text, name: Text, played: Quantity, won: Quantity]
  effect: "create Team with status active"
  failure: "DuplicateCode: open the existing team instead"
  offline: "queue registration, confirm on reconnect"
}

operation RecordResult {
  actor: Secretary
  input: [reference: Text, home: Text, away: Text]
  effect: "create Match with status confirmed"
  failure: "DuplicateReference: the result is already recorded, correct it openly"
  offline: "record on device, publish on reconnect"
}

journey Publish {
  steps: [enter_result, RecordResult, standings]
  empty: "no confirmed results yet: say so and show the fixture list"
  error: "duplicate result: show the recorded result, never record twice"
  offline: "results queue on device, standings show their age"
}

design LeagueDesign {
  palette: "warm paper ground, ink text, one green accent; bright daylight, never dark or moody"
  type: "one strong grotesque for headlines, one readable sans for body; five sizes maximum"
  voice: "direct and warm; every label says what happens next"
  motion: "fast and physical; confirmation lands with weight, nothing floats"
  background: "#FAF7EF"
  ink: "#1A1D16"
  accent: "#2E7D4F"
  font: "Inter, system-ui, sans-serif"
  skin: technical
  native_override: true
}

surface PublicApp {
  actors: [Secretary, Spectator]
  journeys: [Publish]
  design: LeagueDesign
}

policy Access {
  rule: "only Secretary records results; Spectator reads standings"
}

view Standings {
  entity: Match
  filter: "status = confirmed"
  group_by: [home]
  aggregate: [count as games]
  sort: [games desc, home asc]
  actor: Spectator
  empty: "no confirmed results yet: fixtures publish first"
}
```

```bash
python3 -m whole check leaguedesk.whole
python3 -m whole simulate leaguedesk.whole
python3 -m whole build leaguedesk.whole --out dist/leaguedesk
```

**Honest limit.** A view reads one entity with declared filter/group/aggregate/sort; it is not a general query language or a join engine. If the read needs more, declare the shape honestly or record an `unknown`.

## 7. Give a multi-step process a failure path

**Problem.** A delivery fails and the process just stops: nobody retries, nobody compensates, the parcel vanishes from the board.

**Pattern.** A `workflow` node with `trigger`, `steps` (PascalCase steps must resolve to declared operations), `retry`, `failure` and `compensation`. Missing trigger/steps, an unresolved step or no failure path at all is error `W010`; a partial failure/retry/compensation story warns. Declared compensation operations actually run (`whole/depth.py`).

Save as `parceldesk.whole`:

```whole
product ParcelDesk {
  outcome: "Dispatchers assign parcels and couriers confirm delivery, with failed attempts retried, never lost."
  non_goals: [warehousing, international_shipping]
  targets: [web, server, agent_mcp]
}

actor Dispatcher
actor Courier

entity Parcel {
  fields: [tracking: Text unique, courier: Text, status: Status]
  lifecycle: [assigned, out_for_delivery, delivered, failed, returned]
  invariant: "tracking is unique across all parcels"
  privacy: "visible to Dispatcher, the assigned Courier and the customer"
}

operation AssignParcel {
  actor: Dispatcher
  input: [tracking: Text, courier: Text]
  effect: "create Parcel with status assigned"
  failure: "DuplicateTracking: open the existing parcel instead"
  offline: "queue assignment, courier sees it on reconnect"
}

operation MarkOutForDelivery {
  actor: Courier
  input: [parcel]
  effect: "move Parcel to out_for_delivery"
  failure: "NotAssigned: show who holds it, never take another courier parcel"
  offline: "mark on device, sync on reconnect"
}

operation ConfirmDelivered {
  actor: Courier
  input: [parcel]
  effect: "move Parcel to delivered"
  failure: "AlreadyDelivered: show the delivery record, never record twice"
  offline: "confirm on device with time kept, sync on reconnect"
}

journey Deliver {
  steps: [assign, AssignParcel, MarkOutForDelivery, ConfirmDelivered, receipt]
  empty: "no parcels assigned: show the next dispatch window"
  error: "delivery failed: parcel stays tracked and the retry workflow starts"
  offline: "custody records queue in order, never reordered"
}

design ParcelDesign {
  palette: "warm paper ground, ink text, one amber accent; bright daylight, never dark or moody"
  type: "one strong grotesque for headlines, one readable sans for body; five sizes maximum"
  voice: "direct and warm; every label says what happens next"
  motion: "fast and physical; confirmation lands with weight, nothing floats"
  background: "#FAF7EF"
  ink: "#1A1D16"
  accent: "#8A6100"
  font: "Inter, system-ui, sans-serif"
  skin: soft
  native_override: true
}

surface DispatchApp {
  actors: [Dispatcher, Courier]
  journeys: [Deliver]
  design: ParcelDesign
}

policy Access {
  rule: "couriers see only parcels assigned to them"
}

workflow FailedDeliveryRetry {
  trigger: "a delivery is marked failed"
  steps: [notify_customer, MarkOutForDelivery, ConfirmDelivered]
  retry: "one more attempt in the next agreed window, then the return path starts"
  failure: "customer unreachable after the retry: hold at the depot and escalate to Dispatcher"
  compensation: [AssignParcel]
}
```

```bash
python3 -m whole check parceldesk.whole
python3 -m whole simulate parceldesk.whole
```

**Honest limit.** Lowercase steps are human/UI steps and are not executed; only declared operations run. Do not write a workflow whose real work hides in lowercase prose.

## 8. Notify only with consent; stream only declared events

**Problem.** Every publish blasts every member, and a live feed quietly exposes records nobody declared public.

**Pattern.** A `notification` node declares `channel`, `actor`, `template`, `consent` terms and the triggering `operation` (`W036`); delivery re-checks consent at send time, is default-deny, and is audited. A `subscription` node declares the realtime channel, entity, events and actor (`W037`), served as SSE at `GET /api/events` with replay. Template variables must resolve.

Save as `clubnotice.whole`:

```whole
product ClubNotice {
  outcome: "Members hear about confirmed fixtures only if they opted in, and spectators follow results live."
  non_goals: [marketing_blasts, social_feed]
  targets: [web, server, agent_mcp]
}

actor Secretary
actor Member
actor Spectator

entity Fixture {
  fields: [reference: Text unique, title: Text, status: Status]
  lifecycle: [draft, confirmed, played, cancelled]
  invariant: "reference is unique across all fixtures"
  privacy: "confirmed fixtures are visible to members and spectators"
}

operation PublishFixture {
  actor: Secretary
  input: [reference: Text, title: Text]
  effect: "create Fixture with status confirmed"
  failure: "DuplicateReference: open the existing fixture instead"
  offline: "draft offline, publish and notify only on reconnect"
}

journey Follow {
  steps: [open_fixtures, PublishFixture, fixture_list]
  empty: "no confirmed fixtures yet: say so and show when the next list lands"
  error: "publish failed: fixture stays draft and nobody is notified"
  offline: "cached fixtures show their age, live updates resume on reconnect"
}

design ClubDesign {
  palette: "warm paper ground, ink text, one green accent; bright daylight, never dark or moody"
  type: "one strong grotesque for headlines, one readable sans for body; five sizes maximum"
  voice: "direct and warm; every label says what happens next"
  motion: "fast and physical; confirmation lands with weight, nothing floats"
  background: "#FAF7EF"
  ink: "#1A1D16"
  accent: "#2E7D4F"
  font: "Inter, system-ui, sans-serif"
  skin: soft
  native_override: true
}

surface MemberApp {
  actors: [Secretary, Member, Spectator]
  journeys: [Follow]
  design: ClubDesign
}

policy Access {
  rule: "only Secretary publishes; members control their own notification consent"
}

notification FixtureConfirmed {
  channel: email
  actor: Member
  subject: "Fixture confirmed: {title}"
  template: "Hi {full_name}, fixture {title} is confirmed."
  consent: "opted in at registration, revocable anytime"
  operation: PublishFixture
}

subscription FixturesLive {
  channel: fixtures
  entity: Fixture
  events: [created, confirmed]
  actor: Spectator
  empty: "no confirmed fixtures yet"
}
```

```bash
python3 -m whole check clubnotice.whole
python3 -m whole serve clubnotice.whole --port 8765 --db clubnotice.db --scheduler
```

**Honest limit.** Delivery runs through the sandbox ledger; no real email/SMS/push provider is configured. The consent and audit shape is real, the transport is not, until a reviewed provider integration lands.

## 9. Design the offline branch and the budget up front

**Problem.** Offline is treated as an error toast, and nobody declares how much load or latency the product may use until it melts.

**Pattern.** Every journey and operation declares its `offline` branch: what queues, in what order, and what the user sees meanwhile (missing branches are `W004`). Sync is event-log replication with idempotent import and deterministic conflict resolution; a double-booking loser is cancelled and auditable, never silently lost. `budget` nodes declare metric and limit (`W011`); operation-count and latency budgets are tracked in runtime telemetry and a blown budget surfaces as `W020`.

Save as `fieldlog.whole`:

```whole
product FieldLog {
  outcome: "Field officers record inspections offline and sync them in order when signal returns."
  non_goals: [real_time_tracking, public_map]
  targets: [web, android, server, agent_mcp]
}

actor Officer
actor Supervisor extends Officer

entity Inspection {
  fields: [reference: Text unique, site: Text, note: Text, status: Status]
  lifecycle: [recorded, synced, reviewed]
  invariant: "reference is unique across all inspections"
  privacy: "visible to the recording Officer and Supervisor"
}

operation RecordInspection {
  actor: Officer
  input: [reference: Text, site: Text, note: Text]
  effect: "create Inspection with status recorded"
  failure: "DuplicateReference: open the existing inspection, never record twice"
  offline: "record on device in order, sync on reconnect, conflicts flagged not overwritten"
}

operation ReviewInspection {
  actor: Supervisor
  input: [inspection]
  effect: "move Inspection to reviewed"
  failure: "NotSynced: wait for sync, never review a partial record"
  offline: "review is online-only; queued records stay visibly unreviewed"
}

journey Inspect {
  steps: [open_site, RecordInspection, sync_status, ReviewInspection]
  empty: "no inspections yet: show assigned sites and how to start"
  error: "sync conflict: both records kept and Supervisor decides"
  offline: "record offline, queue shown honestly until reconnect"
}

design FieldDesign {
  palette: "warm paper ground, ink text, one green accent; bright daylight, never dark or moody"
  type: "one strong grotesque for headlines, one readable sans for body; five sizes maximum"
  voice: "direct and warm; every label says what happens next"
  motion: "fast and physical; confirmation lands with weight, nothing floats"
  background: "#FAF7EF"
  ink: "#1A1D16"
  accent: "#2E7D4F"
  font: "Inter, system-ui, sans-serif"
  skin: brutalist
  native_override: true
}

surface OfficerApp {
  actors: [Officer, Supervisor]
  journeys: [Inspect]
  design: FieldDesign
}

policy Access {
  rule: "officers see their own inspections unless Supervisor"
}

budget SyncLatency {
  metric: "operation latency"
  limit: "500ms"
}

budget DailyVolume {
  metric: "operations per day"
  limit: "20000"
}
```

```bash
python3 -m whole check fieldlog.whole
python3 -m whole simulate fieldlog.whole
python3 -m whole serve fieldlog.whole --port 8765 --db fieldlog.db
```

**Honest limit.** Only uniqueness/overlap-shaped invariants are repaired by sync conflict resolution, and budgets other than operation count/latency are reported unenforced, never faked. Sync signing is opt-in HMAC; without keys, peers are trusted (see `SECURITY-MODEL.md`).

## 10. Declare a systems component with capabilities and bounds

**Problem.** A daemon or driver is described in prose, so its privileges, bounds and restart behaviour are whatever the implementation felt like.

**Pattern.** Whole Systems adds no new constructs: a component is a `logic` node with `system_role: service|daemon|driver|kernel_module|ffi`, declared `capabilities` and `bounds`, a `restart_policy` for daemons and a `safety_contract` for kernel modules; operations opt in with `capabilities:` and `component:`. `whole systems-check` runs the `SYS0xx` validation pass and `whole systems-eject` emits C/Rust/WAT/FFI skeletons. See `docs/SYSTEMS.md` and `examples/tinyos.whole`.

Save as `tinyservice.whole`:

```whole
product TinyService {
  outcome: "A log service component runs inside declared capabilities and bounds, with its operations checked like any product."
  non_goals: [bootable_kernel_claim, hardware_support_matrix]
  targets: [systems, web]
}

actor Operator
actor Kernel

entity LogEntry {
  fields: [path: Text, size_bytes: Quantity, status: Status]
  lifecycle: [open, closed, rotated]
  invariant: "size_bytes never goes below zero"
  privacy: "visible to Operator and Kernel"
}

operation WriteLog {
  actor: Kernel
  input: [path: Text, size_bytes: Quantity]
  effect: "create LogEntry with status open"
  failure: "DiskFull: refuse the write, keep the old log intact, report free space"
  offline: "the log is local; writes never wait on a network"
  capabilities: [filesystem, time]
  component: LogDaemon
}

operation RotateLog {
  actor: Operator
  input: [path: Text]
  effect: "move LogEntry to rotated"
  failure: "LogMissing: start a fresh log and record the gap, never invent history"
  offline: "rotation is local and recorded in the log itself"
  capabilities: [filesystem]
  component: LogDaemon
}

journey RunLog {
  steps: [boot, WriteLog, RotateLog, ready_prompt]
  empty: "no log entries yet: show the idle prompt and the log path"
  error: "a component failed to start: name it, keep the console alive, offer restart"
  offline: "no network exists here; the local console is the whole surface"
}

design ConsoleDesign {
  palette: "warm paper ground, ink text, one green accent; bright daylight, never dark or moody"
  type: "one strong grotesque for headlines, one readable sans for body; five sizes maximum"
  voice: "direct and warm; every label says what happens next"
  motion: "fast and physical; confirmation lands with weight, nothing floats"
  background: "#FAF7EF"
  ink: "#1A1D16"
  accent: "#2E7D4F"
  font: "Inter, system-ui, sans-serif"
  skin: technical
  native_override: true
}

surface OperatorConsole {
  actors: [Operator, Kernel]
  journeys: [RunLog]
  design: ConsoleDesign
}

policy CapabilityPolicy {
  rule: "a component may use only the capabilities it declares, inside its declared bounds; anything else is refused and logged"
}

logic LogDaemon {
  input: [message: Text]
  output: [logged: Boolean]
  bounds: ["filesystem:/tinyservice/log", "memory:64MiB"]
  capabilities: [filesystem, time, memory]
  entry: "appends component log lines and rotates the log file when it fills"
  operations: [WriteLog, RotateLog]
  privilege: user
  restart_policy: on_failure
  system_role: daemon
}
```

```bash
python3 -m whole check tinyservice.whole
python3 -m whole systems-check tinyservice.whole
python3 -m whole systems-eject tinyservice.whole --out dist/tinyservice
```

**Honest limit.** This describes and ejects skeletons for a system; it is not a bootable kernel and no ejected skeleton has been booted. Never claim otherwise.

## Where next

- [Tutorial](TUTORIAL.md) builds one product end to end in 15 minutes.
- [Reference](REFERENCE.md) lists every construct, type and `W`-code.
- [Architecture](ARCHITECTURE.md) explains how the compiler is put
  together; [security model](SECURITY-MODEL.md) states what is and
  is not protected.
- `examples/` holds full-size products (barbershop, clinic,
  inventory, logistics, school-fees, lvnchess, crownry, tinyos) and
  `broken.whole` for what refusal looks like at scale.
