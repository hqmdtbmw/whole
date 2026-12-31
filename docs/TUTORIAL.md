# Tutorial: your first product in 15 minutes

Whole is a whole-product graph language. One `.whole` file declares the
entire product (outcome, actors, entities, operations, journeys,
design, policies, unknowns) and the compiler lowers that one graph to
a working web app, an API, agent tools, a simulation and an audit
trail. The compiler **refuses fragments**: if scope is missing it does
not guess, it returns a structured diagnostic with the exact repair.

In this tutorial you build **BookClub**: members borrow books from a
shared shelf and return them on time. Empty file to checked,
simulated, built and served product. Every code block below is
extracted and verified by `tests/test_v07_docs.py`, so what you read
is what the compiler accepts.

| Minutes | Step |
|---|---|
| 0–2 | Set up and state the outcome |
| 2–5 | Actors and the one entity |
| 5–8 | Operations with failure branches |
| 8–11 | Journeys, design, surface, policy |
| 11–13 | Check, repair, simulate |
| 13–15 | Build and serve |

You need Python 3 and this repository. Zero dependencies, nothing to
install (`pip install -e .` also works and gives you a `whole`
command; the tutorial uses `python3 -m whole` so it works either
way). Work from the repository root and create an empty
`bookclub.whole` there.

## Step 1 (0–2 min): scope first, always

Every program starts with the product: the user-visible outcome, what
it deliberately is **not**, and where it lowers to. If you cannot
state the outcome, that is an `unknown` (Step 7), not a guess.

```whole-fragment
product BookClub {
  outcome: "Members borrow books from the shared shelf and return them on time."
  non_goals: [selling_books, public_library]
  targets: [web, agent_mcp]
}

actor Member
actor Librarian extends Member
```

Rules you just used:

- One construct per block: `kind Name {`, one `key: value` per line,
  `}` alone on its line. Comments start with `#` or `//`.
- Names are PascalCase, keys are snake_case, strings with spaces are
  quoted, lists are `[a, b]`.
- `targets` can include `web`, `ios`, `android`, `windows`, `server`
  and `agent_mcp`. Declare every intended target up front; the scope
  is the contract even where a lowering is still shallow (see the
  [FAQ](FAQ.md) on native).
- `actor Librarian extends Member` means the librarian inherits every
  Member permission. Permissions are generated from actors, so an
  undeclared actor can never be permissioned.

## Step 2 (2–5 min): the entity, with its rules

An entity is not a table sketch. The checker requires four decisions:
its `fields`, its `lifecycle` (every state, in order), an `invariant`
(a rule that must never break, stated testably) and `privacy` (who can
see it). Missing any one is error `W002`.

```whole-fragment
entity Loan {
  fields: [loan_code: Text unique, member: Text, book: Text, due_on: Date, status: Status]
  lifecycle: [requested, active, returned, overdue]
  invariant: "loan_code is unique across all loans"
  invariant: "one book has at most one active loan"
  privacy: "visible to the borrowing member and the librarian"
}
```

- Typed fields (`loan_code: Text unique`, `due_on: Date`) get
  validation and invariant enforcement in the checker, simulator,
  runtime and generated web app. Untyped fields still work; they just
  get less enforcement. The full type list is in the
  [reference](REFERENCE.md).
- Repeating a key collects a list, which is how an entity carries two
  invariants. Be honest about which invariants are enforced: the
  `unique` guard is compiled to a duplicate check everywhere; the
  "one active loan" sentence is declared scope that the prose rules in
  the reference do not yet compile, so do not claim it is enforced.
- Never hand-model an audit entity. Auditing is automatic (runtime
  audit log plus a generated audit view), and an entity no operation
  writes is flagged `W022` as dead scope.

## Step 3 (5–8 min): operations, failure included

An operation is one thing an actor can do. Four fields are required:
`actor`, `input`, `effect` and `failure`. The failure branch is not
optional polish; it names the failure and what the user is offered
instead. `offline` says what happens with no network.

```whole-fragment
operation BorrowBook {
  actor: Member
  input: [loan_code: Text, member: Text, book: Text, due_on: Date]
  effect: "create Loan with status active"
  failure: "BookUnavailable: show who has it and offer to reserve next"
  offline: "queue the request and confirm on reconnect"
}

operation ReturnBook {
  actor: Librarian
  input: [loan]
  effect: "move Loan to returned"
  failure: "AlreadyReturned: show the return date, never record it twice"
  offline: "queue the return and apply it on reconnect"
}
```

Effects use a small verb grammar: `create`, `move`, `mark`, `cancel`,
`increment`, `decrement`, `set`, `append`, with `;` joining clauses
that apply atomically. `create Loan with status active` and
`move Loan to returned` are the two shapes BookClub needs. An effect
naming an undeclared entity is refused (`W012`/`W017`), because that
entity would have no fields, lifecycle or privacy rules.

## Step 4 (8–11 min): journeys, design, surface, policy

A journey is a path a user actually walks: `steps` mixing screen
steps (lowercase) and operation names (PascalCase, which must
resolve), plus `empty`, `error` and `offline` branches. Each branch
says what the user sees **and does next**; never a dead end. A
missing branch is `W004`.

Design is decisions, not decoration, and defaults do not compile
(`W005`): `palette`, `type`, `voice` and `motion` are required, and
the hex tokens plus `font` are what the generator actually renders.
Ink-on-background contrast below 4.5:1 is an error (`W013`), computed,
not eyeballed. `skin:` picks a built-in shape/type/density/motion
system (five skins: `editorial`, `soft`, `technical`, `brutalist`
and `warm`; the `W021` diagnostic always lists the valid names). `native_override: true` guarantees Whole
renders every control itself instead of browser-native
select/date/dialog rendering.

```whole-fragment
journey Borrow {
  steps: [browse_shelf, BorrowBook, confirmation]
  empty: "shelf empty: show when books are due back, offer reserve"
  error: "book unavailable: offer the next return date, never a dead end"
  offline: "browse the cached shelf, queue the borrow request"
}

journey Return {
  steps: [find_loan, ReturnBook, confirmation]
  empty: "no active loans: say so plainly and link back to the shelf"
  error: "loan not found: search by loan code, never guess"
  offline: "queue the return, status shown honestly until reconnect"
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
  skin: soft
  native_override: true
}

surface MemberApp {
  actors: [Member, Librarian]
  journeys: [Borrow, Return]
  design: ShelfDesign
}

policy Access {
  rule: "members see only their own loans unless Librarian"
}
```

A `surface` wires journeys to a design for a set of actors. If a
journey uses an operation whose actor is not on the surface, the
checker warns (`W012`): the surface would offer an action its actors
cannot perform. Policies carry cross-cutting rules; a money-moving
operation additionally requires `policy Money` (`W006`) and should
have a `consent` node (`W009`), neither of which BookClub needs
because no money moves.

## Step 5 (11–13 min): the complete file, check, simulate

Assemble Steps 1–4 into `bookclub.whole`. This is the whole program,
exactly as the docs tests extract, check, simulate and build it:

```whole
product BookClub {
  outcome: "Members borrow books from the shared shelf and return them on time."
  non_goals: [selling_books, public_library]
  targets: [web, agent_mcp]
}

actor Member
actor Librarian extends Member

entity Loan {
  fields: [loan_code: Text unique, member: Text, book: Text, due_on: Date, status: Status]
  lifecycle: [requested, active, returned, overdue]
  invariant: "loan_code is unique across all loans"
  invariant: "one book has at most one active loan"
  privacy: "visible to the borrowing member and the librarian"
}

operation BorrowBook {
  actor: Member
  input: [loan_code: Text, member: Text, book: Text, due_on: Date]
  effect: "create Loan with status active"
  failure: "BookUnavailable: show who has it and offer to reserve next"
  offline: "queue the request and confirm on reconnect"
}

operation ReturnBook {
  actor: Librarian
  input: [loan]
  effect: "move Loan to returned"
  failure: "AlreadyReturned: show the return date, never record it twice"
  offline: "queue the return and apply it on reconnect"
}

journey Borrow {
  steps: [browse_shelf, BorrowBook, confirmation]
  empty: "shelf empty: show when books are due back, offer reserve"
  error: "book unavailable: offer the next return date, never a dead end"
  offline: "browse the cached shelf, queue the borrow request"
}

journey Return {
  steps: [find_loan, ReturnBook, confirmation]
  empty: "no active loans: say so plainly and link back to the shelf"
  error: "loan not found: search by loan code, never guess"
  offline: "queue the return, status shown honestly until reconnect"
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
  skin: soft
  native_override: true
}

surface MemberApp {
  actors: [Member, Librarian]
  journeys: [Borrow, Return]
  design: ShelfDesign
}

policy Access {
  rule: "members see only their own loans unless Librarian"
}
```

Now the loop that replaces "prompt and hope":

```bash
python3 -m whole check bookclub.whole
python3 -m whole simulate bookclub.whole
python3 -m whole visual bookclub.whole
```

`check` prints diagnostics as JSON plus a count line. BookClub
reports `0 error(s), 0 warning(s)` and an empty list. Every diagnostic
is structured `{code, severity, node, line, message, impact, repair}`:
apply the `repair`, re-check, repeat. Errors block simulate/build;
warnings never block, but never hide them from the human either.

`simulate` runs synthetic scenarios against the same rules the
generator uses: journey branches, create/duplicate guards, lifecycle
transitions. BookClub passes 12/12. A failing scenario is a scope
bug, not a test bug: fix the graph.

`visual` statically verifies the generated surface: contrast, spacing
grid, type scale, tap targets, labels, token drift and an anti-slop
score. BookClub passes with slop score 0. This is static CSS
analysis, not a real-browser or screen-reader pass; the v0.7 lane is
adding browser verification, and until it lands, treat `visual` as a
floor, not a proof of beauty.

Break it on purpose once, so refusal is familiar. Delete the
`invariant` and `privacy` lines from `Loan` and the `offline` line
from `Borrow`, and the checker refuses with `W002` and `W004`, each
naming the node and the exact repair. That refusal is the product
working: the alternative is an agent inventing your data rules.

```whole-fragment expect=W002,W004
entity Loan {
  fields: [loan_code: Text unique, member: Text, book: Text, due_on: Date, status: Status]
  lifecycle: [requested, active, returned, overdue]
}

journey Borrow {
  steps: [browse_shelf, BorrowBook, confirmation]
  empty: "shelf empty: show when books are due back, offer reserve"
  error: "book unavailable: offer the next return date, never a dead end"
}
```

## Step 6 (13–15 min): build and serve

```bash
python3 -m whole build bookclub.whole --out dist/bookclub
python3 -m whole serve bookclub.whole --port 8765 --db bookclub.db
```

`build` emits three files: `index.html` (the whole web app, Whole
components tree-shaken to what this product uses, no external
assets), `manifests.json` (the API spec and the MCP tool manifest:
every operation is simultaneously a human action and an agent tool,
with the same actor permission, validation and audit) and
`graph.json` (the canonical graph). It refuses on checker errors and
writes nothing.

`serve` runs the stdlib HTTP + SQLite runtime: operation API with
actor permission checks, validation, append-only audit/event log,
idempotency keys and consent handling. Open the printed local address
in a browser, or drive the API directly:

```bash
curl localhost:8765/api/graph
curl localhost:8765/api/records/Loan
curl localhost:8765/api/audit
```

Honest boundary: the default serve mode mints role-scoped actor
tokens and is local-dev grade. Do not expose the token endpoint to an
untrusted network. Per-person identity mode
(`--require-identity`, with capability grants, delegation/revocation
and owner-scoped records) is the stricter path; the
[FAQ](FAQ.md) and [reference](REFERENCE.md) state exactly what is and
is not enforced.

## Step 7 (optional): unknowns, capabilities, next steps

Anything undecided becomes an explicit hole, never a silent guess:

```whole-fragment expect=W007
unknown RenewalLimit {
  blocks: [BorrowBook]
  question: "How many times may a member renew before the book must come back?"
  safe_default: one_renewal
}
```

A complete unknown is a warning (`W007`), visible forever until
answered; it does not block the build, and `safe_default` is what
ships meanwhile. Ask the human the `question` verbatim.

From here:

- **Reuse verified capabilities** instead of re-declaring them: a
  top-level `use booking` or `use payments@1.0.0` line expands from
  the local registry (`python3 -m whole registry-list`) before
  parsing. Your product must declare the actors the capability
  requires. See `registry/demo.whole`.
- **Read the examples**: `examples/barbershop.whole` (booking +
  payments + an open unknown), `inventory.whole` (typed stock,
  oversell refused), `clinic.whole`, `school-fees.whole`,
  `logistics.whole`, `lvnchess.whole`, and `broken.whole` for what
  refusal looks like at scale.
- **Format and edit**: `python3 -m whole fmt bookclub.whole --write`
  for canonical form, `python3 -m whole lsp` for editor diagnostics,
  hover, completion, definition, symbols, rename and code actions.
- **Agents**: `python3 -m whole mcp` exposes check/diagnostics/
  patch/simulate/build tools; load `AGENTS.md` first.
- **Coming from a conventional stack**: the
  [migration guide](MIGRATION.md) maps React + API + database onto
  the graph, including the import and eject paths.
- **Every construct and diagnostic**: the
  [reference](REFERENCE.md), whose W-code table is generated from the
  checker itself so it cannot drift.
