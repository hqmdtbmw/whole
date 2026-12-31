# Money rules: ledger, escrow, split, rotation, deposit, equals, mandate, pool

Money movement in Whole is **declared, checked and executed**, not
described in prose and hoped for. A `money:` rule on an operation is
enforced identically in the simulator, the runtime (HTTP 409
`money_rule_violation`, carrying the W-code) and the generated web
app, **before any effect clause runs**: a refused operation writes
nothing. The checker validates every rule's shape and references
(W039–W045), consent completeness is checked over every
money-moving operation (W046), and any `money:` rule requires
`policy Money` (W006).

This guide is the human companion to AGENTS.md §20 (the authoring
form) and `whole/money.py` (the implementation). Provider payments —
charging a real card through Paystack or Flutterwave — are a
separate layer: see [PAYMENTS.md](PAYMENTS.md). Nothing in this
document moves real money; these rules govern records inside a
Whole product.

## Ground rules (all eight kinds)

- **Exact minor units.** Every amount is an integer count of minor
  units (kobo, cents). Fractional, boolean, exponential or
  non-numeric amounts are refused, never rounded. Percentages are
  exact to 2 decimal places (basis points); a percentage is never
  rounded to make a split sum to 100.
- **One canonical form per rule**, `key=value` pairs, lists in
  `[...]`, declared as repeatable `money:` fields on the operation
  they guard. A `money:` field on any other node kind is a W039
  error.
- **Unknown kinds and unknown keys are checker errors**, never
  silently ignored. A typo must never silently unenforce a money
  rule.
- **Stored terms beat caller declarations.** Where a rule can read
  its terms from a referenced record (deposit requirement, split
  percentages, escrow proportion, mandate limits, equals target),
  prefer that form: the caller cannot understate what the record
  demands.
- **Currency is the product's**, stated in `policy Money`. Rules
  carry no currency code and do no conversion, fees or tax.
- **Consent is not optional** for declared money movement (W046,
  below). `policy Money` alone does not cover an operation, and
  neither does an `unknown` blocking it.

Canonical forms, one per kind:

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

## The eight kinds

### ledger (W039) — double entry that must balance

Keys: `debit_account`, `credit_account`, `debit_amount`,
`credit_amount` (all required, all operation inputs; amounts typed
`Money`/`Integer`).

Semantics: both accounts present and different; debit == credit
> 0 minor units. Debit and credit must be **separate inputs** —
pointing both at one input makes every entry trivially balanced,
and the checker refuses that shape (W039) because the attack
scenarios would report NOT refused.

Refused: unbalanced entry (debit 10000, credit 9999), same account
on both sides, zero/negative/fractional amounts, missing account.

### escrow (W040) — held funds release only from declared states

Required keys: `entity`, `ref`, `release_from`, `amount_field`.
Optional: `released_field`, `release_amount`, `status_field`
(default `status`), the proportion cap forms `proportion`,
`proportion_field`, `proportion_cap`, the ratio pair
`delivered`/`ordered` (inputs) or `delivered_field`/
`ordered_field` (hold fields), and own-records scoping
`own_field`/`own`/`own_context` (below).

Semantics: the referenced hold must exist (missing or ambiguous
reference refuses) and sit in a `release_from` lifecycle state —
early release is refused. `release_from` must name states inside
the hold's lifecycle and must **exclude** the held states: covering
every state is a W040 checker error, because that is not escrow.
The release amount (or, with no `release_amount`, the full
remainder) must be positive and no more than held − already
released (`released_field`, defaulting to 0 when undeclared).

Proportion cap (partial release): `proportion=<input>` (delivered
percentage declared at release), `proportion_field=<field>`
(stored on the hold) and/or `proportion_cap=<pct>` (literal
ceiling). `proportion` and `proportion_field` are mutually
exclusive — the delivered proportion has one source — and
`proportion_cap` ceilings either. Cumulative released + this
release must never exceed `floor(held × effective proportion)`,
where the effective proportion is the minimum of the declared
forms. Proportion forms **require** `released_field` (W040),
because without the already-released total each partial release
could stay under the proportion while together exceeding it. A
full-remainder release under a proportion cap passes only at 100%.

Ratio derivation (rc7): `delivered=<input> ordered=<input>` (or
`delivered_field=`/`ordered_field=` on the hold) derives the
delivered proportion from quantities by exact rational arithmetic
floored to basis points — 1/3 delivered is 33.33%, and declaring
`proportion=33.34` is refused rather than rounded up. A declared
`proportion`/`proportion_field` must equal the derived value; the
derived proportion also caps cumulative release on its own.
Exactly one ratio pair may be declared, and ratio forms require
`released_field` (W040).

Refused: release while held/funded, release above the remainder,
repeat release of an exhausted hold, cumulative releases creeping
past the delivered proportion, proportion outside [0, 100] or
finer than 2dp, declared percentage above the delivered ratio,
hold outside the declared own-records scope.

### split (W041) — percentages that sum to exactly 100

Required keys: `total`, `parts`. Optional: `ref`.

Each part is `name:percentage`, where the percentage is a literal
(`transporter_minor:10`), an operation input typed `Decimal`
(`aggregator_minor:aggregator_pct`), or a referenced record's
field (`farmer_minor:Order.farmer_pct`, which requires
`ref=<input>` naming the record — per-order percentages are stored
terms, declared once on the order, not re-asserted at payout).
Percentages are ≤ 2dp; dynamic (input/record) percentages may be
0, literal parts must be above 0. At execution the percentages
must sum to **exactly 100** — 99.99 and 100.01 are both refused,
because the missing share would vanish or be invented. If every
percentage is literal the checker proves the sum at check time
(W041); dynamic sums are proven at execution. Literal parts
already summing above 100 beside dynamic parts are a checker
error, since per-order parts cannot bring the total back.

Allocation is largest-remainder (ties: larger percentage, then
declared order), so parts always sum to the total to the exact
minor unit. A part that is an operation input must equal its
allocation exactly — rounding theft is refused even when the
supplied parts still sum to the total. A part that is only a field
of the created entity is computed and injected into the created
record; prefer that form, since the caller then cannot supply a
wrong share at all. A part with nowhere to land (neither input nor
created-entity field), duplicate part names, or fewer than two
parts are W041 errors. The total must be positive exact minor
units.

Refused: 99.99/100.01 sums, a part one minor unit over its exact
share, missing/ambiguous percentage record, zero total.

### rotation (W042) — ajo/esusu payout order

Required keys: `recipient`, `cycle`, `paid_entity`. Exactly one
order source: literal `order=[ada, bola, chidi]`, or membership
records via `members_entity` + `member_field` + `position_field`.
Optional: `paid_member_field` / `paid_cycle_field` (defaults: the
recipient/cycle input names) and `scope=<input>` (filters members
and paid history by the same-named field, e.g. `scope=circle`).

Semantics: the recipient must be the next unpaid member in order
for the given cycle. `cycle` is the rotation round — one full
pass through the roster — not a per-payout counter; name it
accordingly (e.g. `rotation_round`). Out-of-turn and repeat
payouts are refused naming the expected recipient; a completed
cycle refuses everyone until a new cycle value is used. Void,
cancelled, archived or refunded payout records do not consume a
turn (model scheduled/delayed payouts in a separate entity, since
records in the paid entity consume turns). Duplicate membership
positions make the order ambiguous and refuse; paid history naming
a recipient outside the order refuses rather than guessing.

Refused: paying member 2 before member 1, paying member 1 twice in
one cycle, paying into a completed cycle, ambiguous roster.

### deposit (W043) — no service without the deposit

Required keys: `entity`, `ref`, `reference_field`, `amount_field`,
plus exactly one requirement source:

- `required_entity=` / `required_ref=` / `required_field=` — the
  stored terms: the requirement is read from the referenced
  record. **Prefer this form.** The caller cannot understate the
  deposit, or declare an emergency the record does not.
- `required=<input>` — the caller declares the requirement.
- `required_minor=<literal>` — a fixed positive amount.

Optional: `accepted=[confirmed]` (deposit lifecycle states that
count; omitted means every state counts), `status_field`
(default `status`), and own-records scoping (below): another
owner's deposit never counts toward the requirement.

Semantics: accepted deposit records referencing the target sum to
at least the requirement before the operation runs; instalments
sum. A stored requirement of **0 passes with no deposit** — that
is how emergency terms are modelled (`deposit_required_minor = 0`
on the referral record), never by trusting a dispatcher-declared
urgency input at the gate. A missing or ambiguous terms record
refuses: service does not proceed until the stored terms are
known. Declaring two requirement sources, an incomplete
stored-terms triple, or accepted states outside the deposit
lifecycle are W043 checker errors.

Note: a deposit-only rule is a precondition gate, not money
movement, for consent purposes (W046 below).

Refused: no deposit, insufficient deposit, promised-but-unconfirmed
deposit where `accepted=[confirmed]`, missing terms record,
corrupt (non-exact) deposit amount.

### equals (W044) — amount bound to stored terms

Keys: `amount`, `entity`, `ref`, `field` (all required). Optional
own-records scoping (below).

Semantics: the amount input must equal the referenced record's
field to the exact minor unit — contribution equals the circle's
fixed amount, payment equals the order total, ledger debit equals
the receipt amount. Missing or ambiguous record, fractional or
negative amounts, and off-by-one all refuse. The entity and field
must be declared and the field `Money`/`Integer` typed (W044).

Refused: paying 4999 against stored terms of 5000, paying against
a record that does not exist.

### mandate (W045) — money movement gated on a mandate record

Required keys: `entity`, `ref`, `actor`, `amount`. Optional:
`operation` (literal scope value; default the operation's own
name), `actor_field` (default `actor`), `operation_field`
(default `operation`), `limit_field` (default `limit_minor`),
`scope=<input>` with `scope_field` (default `scope`),
`expires_field` + `today=<input>`, `active=[...]` (default
`[active]`), `status_field` (default `status`), the cumulative
total form `total_limit_field` + `usage_entity`/`usage_ref_field`/
`usage_amount_field` (optional `usage_accepted`, 
`usage_status_field`), and own-records scoping (below).

Semantics: the referenced mandate record must exist, be in an
`active` state (revoked/expired states stay out of the list), name
the actor input, cover this operation (the record's operation
field equals the rule's `operation=` literal, the operation's own
name by default, or `*` for all operations), match the optional
scope, and authorise the amount up to `limit_field` **per
transaction**. With `expires_field=`, `today=<input>` is required
(W045 if either appears alone): expiry is judged against the
declared date, never a hidden clock, and `expires_on` is the last
valid day. Cumulative total (rc7): with `total_limit_field=` and
a declared usage history, accepted prior usage records naming
this mandate (`usage_ref_field` equals the mandate reference,
status in `usage_accepted` when declared) plus this amount must
not exceed the total limit; corrupt usage amounts refuse. The
total field and the full usage triple must be declared together
(W045). This is the language-level gate; the runtime consent
mandates in `whole/payments.py` (per-transaction and total limits,
currency, revocation, idempotency, audit) are the provider-layer
counterpart in [PAYMENTS.md](PAYMENTS.md).

Refused: absent mandate, revoked mandate, wrong actor, operation
outside the mandate scope, amount over the per-transaction limit,
cumulative usage over the total limit, mandate outside the
own-records scope, expired mandate, non-ISO expiry/today dates.

### pool (W044) — payout equals the pooled sum

Required keys: `amount`, `entity`, `amount_field`, `scope_field`,
`scope`. Optional: `accepted=[confirmed]`, `status_field`, and
own-records scoping (below).

Semantics: the amount input must equal, to the exact minor unit,
the sum of accepted records whose `scope_field` equals the scope
input — the payout equals this cycle's confirmed contributions.
An empty pool, a corrupt (non-exact) pooled amount, a non-positive
payout, or one minor unit over/under the pooled sum all refuse.

### Own-records scoping (escrow, deposit, equals, mandate, pool)

`own_field=<field> own=<input>` restricts prerequisite records to
the declared owner: deposit/pool sums count only own records, and
a single-record prerequisite (hold, terms, mandate) outside the
scope refuses without confirming another owner's record. Add
`own_context=person` — or scope `own_field=owner_id` — and in
runtime identity mode the authenticated person overrides any
caller-supplied owner input, so naming someone else cannot borrow
their records. Include `own=` as well for the generated web app,
which has no authenticated person and fails closed without it.
Partial own declarations are checker errors.

## Consent completeness (W046)

Every money-moving operation must be covered by consent. Detection
has two tiers:

- **Declared movement** — the operation carries a `money:` rule
  other than a deposit-only gate (ledger, escrow, split, rotation,
  equals, mandate or pool; a deposit-only rule is a precondition, not
  movement). Uncovered declared movement is a **W046 error**, even
  when consent exists for other operations. Pooled, escrowed,
  split or ledger money is never a cash-at-counter flow.
- **Inferred movement** — a pay/charge/refund/payout-shaped name or
  effect, or an effect incrementing/decrementing a `Money`-typed
  entity field. Uncovered inferred movement while consent is
  declared elsewhere is a **W046 warning** (heuristic detection,
  per the severity policy); with no consent node at all it stays
  the long-standing W009 warning.

Coverage means a `consent` node listing the operation in
`operations:` (actor = who grants, limits = cap/expiry/revocation
terms), or the operation naming that node with
`consent: <ConsentName>`. Consent declared for other operations
does not cover it; `policy Money` does not cover it; an `unknown`
blocking it does not cover it; a `consent:` field naming nothing
declared does not cover it.

The only exemption is a payer physically present authorising this
one transaction, with no stored credential and no deferred or
recurring charge, declared on the operation as:

```text
consent_exemption: "cash_at_counter: the customer is present at the counter and hands over payment for the locked order total; no stored credential, no deferred or recurring charge, and every sale is audited"
```

`payer_present:` is the other accepted form. The justification
after the colon is required (8+ words: who is present, what amount
is locked, that no stored credential or deferred charge is used);
an unjustified, unknown-form or bare exemption is a W046 error in
all cases, and a valid exemption can never cover declared `money:`
movement. Never write `consent: cash_at_counter` — the runtime
reads `consent:` as a grant-gated scope and will block the counter
flow the exemption exists to allow.

Not money movement, needing no consent: read-only/reporting
operations (`ViewPayments`, `ExportBillingReport`,
`RequestRefund`, `SendPaymentReminder`, payout-delay declaration)
unless the effect itself charges/pays/debits or marks something
paid/refunded; and price setting (a `Money`-typed input alone, or
`set Product.price`).

A declared money rule with no consent coverage is refused at check
time, before it can ever run:

```whole-fragment expect=W006,W046
operation PostLedgerEntry {
  actor: Treasurer
  input: [debit_account: Text, credit_account: Text, debit_minor: Money, credit_minor: Money]
  effect: "create LedgerEntry with status posted"
  failure: "UnbalancedEntry: show both sides and refuse to post"
  money: "ledger debit_account=debit_account credit_account=credit_account debit_amount=debit_minor credit_amount=credit_minor"
}
```

(W006 because there is no `policy Money` either; W046 because no
consent node covers the declared ledger movement.)

## Checker codes

| Code | Kind / rule | Severity |
|---|---|---|
| W006 | money movement (or any `money:` rule) with no `policy Money` | error |
| W009 | consent node malformed/unresolved; money operation with no consent node at all | error / warning |
| W039 | ledger invalid; malformed/unknown money rule; misplaced `money:` field | error |
| W040 | escrow invalid (undeclared hold/fields, `release_from` outside lifecycle or covering every state, proportion without `released_field`) | error |
| W041 | split invalid (percentages not summing to exactly 100, part with nowhere to land, record percentage without `ref=`) | error |
| W042 | rotation invalid (no single order source, paid-history fields undeclared) | error |
| W043 | deposit invalid (requirement undeclared/ambiguous, accepted states outside lifecycle) | error |
| W044 | equals/pool invalid (amount not bound to a declared record field / pooled sum, partial own-scoping) | error |
| W045 | mandate invalid (mandate-record gating undeclared/ambiguous, expiry without declared `today`) | error |
| W046 | consent completeness (declared movement uncovered; unjustified exemption; inferred movement uncovered beside other consent) | error / warning |

The generated table with repairs is in
[REFERENCE.md](REFERENCE.md); every diagnostic carries its own
exact repair, so apply the repair and re-check.

## Worked example (checks clean)

A savings circle: contributions bound by `equals` to the circle's
fixed amount and posted as a balanced `ledger`, payouts released
in `rotation` order, all under a Money policy and consent
coverage. The full-size products are `examples/savings-circle.whole`
(rotation, ledger, equals) and `examples/farm-escrow.whole`
(escrow with proportion cap, per-order split, ledger, deposit).

```whole
product SavingsCircle {
  outcome: "Members contribute a fixed amount each round and receive the pooled payout in turn."
  non_goals: [lending, interest]
  targets: [web, server, agent_mcp]
}

actor Member
actor Treasurer extends Member

entity Circle {
  fields: [circle_ref: Text unique, contribution_minor: Money, status: Status]
  lifecycle: [open, closed]
  invariant: "circle_ref is unique across all circles"
  privacy: "visible to members of the circle and the Treasurer"
}

entity Membership {
  fields: [member: Text, circle: Text, payout_position: Integer, status: Status]
  lifecycle: [active, left]
  invariant: "payout_position never goes below zero"
  privacy: "visible to members of the circle and the Treasurer"
}

entity Contribution {
  fields: [member: Text, circle: Text, amount_minor: Money, debit_account: Text, credit_account: Text, debit_minor: Money, credit_minor: Money, status: Status]
  lifecycle: [recorded, reversed]
  invariant: "amount_minor never goes below zero"
  privacy: "visible to the contributing member and the Treasurer"
}

entity Payout {
  fields: [member: Text, cycle: Text, circle: Text, amount_minor: Money, status: Status]
  lifecycle: [paid, void]
  invariant: "amount_minor never goes below zero"
  privacy: "visible to members of the circle and the Treasurer"
}

operation OpenCircle {
  actor: Treasurer
  input: [circle_ref: Text, contribution_minor: Money]
  effect: "create Circle with status open"
  failure: "CircleExists: show the existing circle, never open a duplicate"
  offline: "queue the opening and confirm on reconnect"
}

operation AddMember {
  actor: Treasurer
  input: [member: Text, circle: Text, payout_position: Integer]
  effect: "create Membership with status active"
  failure: "PositionTaken: show the roster and offer the next free position"
  offline: "queue the roster change and confirm on reconnect"
}

operation RecordContribution {
  actor: Member
  input: [member: Text, circle: Text, amount_minor: Money, debit_account: Text, credit_account: Text, debit_minor: Money, credit_minor: Money]
  effect: "create Contribution with status recorded"
  failure: "WrongAmount: show the circle fixed amount, never record a different sum"
  offline: "queue the contribution and confirm on reconnect"
  money: "equals amount=amount_minor entity=Circle ref=circle field=contribution_minor"
  money: "ledger debit_account=debit_account credit_account=credit_account debit_amount=debit_minor credit_amount=credit_minor"
}

operation ReleasePayout {
  actor: Treasurer
  input: [member: Text, cycle: Text, circle: Text, amount_minor: Money]
  effect: "create Payout with status paid"
  failure: "OutOfTurn: name the member whose turn it is, never pay out of order"
  offline: "refuse offline; payouts need the live roster and paid history"
  money: "rotation recipient=member cycle=cycle paid_entity=Payout members_entity=Membership member_field=member position_field=payout_position scope=circle"
}

journey RunCircle {
  steps: [OpenCircle, AddMember, RecordContribution, ReleasePayout, receipt]
  empty: "no circle yet: explain the fixed contribution and offer to open one"
  error: "contribution or payout refused: show the exact rule and amount, never a dead end"
  offline: "contributions queue; payouts wait for the live roster"
}

design CircleDesign {
  palette: "warm paper ground, ink text, one green accent; bright hall daylight"
  type: "strong grotesque headlines, readable sans body; five sizes maximum"
  voice: "plain and neighbourly; every amount says minor units honestly"
  motion: "fast and physical; the receipt lands with weight"
  background: "#FBF3E4"
  ink: "#201612"
  accent: "#2E7D4F"
  font: "Verdana, sans-serif"
  skin: editorial
  native_override: true
}

surface CircleApp {
  actors: [Member, Treasurer]
  journeys: [RunCircle]
  design: CircleDesign
}

policy Money {
  rule: "NGN minor units; every contribution and payout audited; idempotent recording; reversals need Treasurer"
}

consent CircleMoneyConsent {
  actor: Member
  operations: [RecordContribution, ReleasePayout]
  limits: "contributions at the circle fixed amount only; payouts in roster order once per cycle; revocable by leaving the circle before a new cycle"
}
```

`whole simulate` runs crafted attack scenarios per rule against
graphs like this — unbalanced entry, early/over-proportion/
cumulative escrow release, split rounding theft and 99.99/100.01
sums, out-of-turn/repeat payout, missing/insufficient/under-terms
deposit, off-by-one equality, absent/expired/over-limit/wrong-actor/
cumulative-total mandate, pool off-by-one/empty/other-owner,
delivered percentage above the ratio, prerequisites outside
own-records scope — and reports each as refused or NOT refused. A NOT refused
attack is a scope bug in the graph, not a test bug.

## Honest remaining gaps (prose, not enforcement)

These shapes are **not** enforced by the language today. Declare
them as policy/logic/unknown scope so they stay visible, and do
not claim otherwise:

- **`released_minor` bookkeeping.** The escrow rule reads
  `released_field`, but the checker does not prove the operation's
  effect increments it. Declare `released_field` **and** increment
  it on every release, or cumulative caps read a stale total and
  an arbitrated partial award can strand the remainder.
- **General state preconditions.** Escrow `release_from`, deposit
  `accepted` and mandate `active` check the referenced record's
  state, and lifecycle transition legality governs moves. A
  general precondition ("dispatch only when the order is
  confirmed") is a `guard:` expression, and an unevaluable guard
  skips rather than enforces — list which preconditions are
  enforced and which are prose.
- **Own-records scoping is opt-in per rule.** Prerequisites are
  owner-filtered only where the rule declares `own_field=`/`own=`;
  undeclared rules still find records by reference. Treat
  references as capabilities where that matters.
- **Operation path only.** Enforcement runs when an operation
  executes. Direct record add/edit can still write history
  records, as with other invariants; the audit log is how that
  stays visible.
- **No currency, fees, tax or FX in rules.** Amounts are minor
  units of the product currency named in `policy Money`. A
  multi-currency product must model currency explicitly; the
  rules will not stop a kobo amount being compared to a cent
  amount if the graph mixes them.

## See also

- AGENTS.md §20–§21: the authoring form and round-3 lessons.
- [PAYMENTS.md](PAYMENTS.md): provider readiness, mock-tested
  adapters, webhook/replay, go-live checklist. No real money.
- [REFERENCE.md](REFERENCE.md): generated diagnostic table with
  repairs, consent and money sections.
- `examples/savings-circle.whole`, `examples/farm-escrow.whole`:
  worked products; `whole simulate` attacks them per rule.
