# LvnChess — real-product proof and language gaps (Whole v0.6 lane 3)

`examples/lvnchess.whole` is a fresh graph for chess club / tournament
operations, authored from scope only (no existing LvnChess codebase was
touched or read). It declares 7 actors (Player, Coach, Arbiter extends
Coach, Parent, ClubOwner, Admin extends ClubOwner, Spectator), 10
entities (Member, Tournament, Entry, Round, Match, Rating, Payment,
Mandate, Lesson, Announcement), 23 operations, 6 journeys, 4 surfaces,
4 policies (Money, Access, Safeguarding for minors, FairPlay),
2 consent mandates, 3 workflows (result confirmation, rating
recalculation, pairing publication), 3 budgets, 3 logic rules and
3 unknowns with safe defaults (rating system, payment provider,
pairing format).

## Measured numbers (honest count)

Counted with the benchmark module's own definitions
(`whole/benchmark.py`: authored = non-empty, non-comment lines;
generated = web app lines + pretty-printed manifests JSON lines).

| Measure | Value |
|---|---:|
| Source total lines | 494 |
| Authored lines (non-empty, non-comment) | 425 |
| Blank / comment lines | 64 / 5 |
| Source bytes | 26,540 |
| Graph nodes | 70 |
| Check | 0 errors, 3 warnings (all W007 open unknowns, each with a `safe_default`) |
| Simulate | 116/116 scenarios pass |
| Web generated (`index.html`) | 795 lines |
| Manifests generated (API + MCP) | 2,142 lines |
| Generated total (web + manifests) | 2,937 lines |
| Ratio generated / authored | 6.91× |
| Native package | 46 files (PWA + iOS/Android stubs + checklists + icons) |
| Visual | passed, slop score 0, ink contrast 15.12:1, accent 8.07:1 |
| Fmt | clean (`fmt --check` exit 0, idempotent) |

Caveats, plainly:

- The ratio is density, not completeness. The 2,937 generated lines are
  forms, tables, operation actions, validation, audit and manifests.
  They contain **none** of the chess-specific computation (pairing,
  Elo, tiebreaks, clocks) — see gaps below. A conventional build would
  spend most of its effort exactly there.
- Authored lines are long prose lines (26.5 KB in 425 lines), so the
  line ratio flatters Whole compared with a byte or token count.
- Native file count includes icons and checklists; iOS/Android are
  stubs, not binaries. Native lines are therefore excluded from the
  ratio rather than padded into it.
- The 3 warnings are deliberate: `unknown RatingSystem`,
  `unknown PaymentProvider`, `unknown PairingFormat`, each blocking
  named operations with a declared safe default. They stay visible
  until Daniel answers; they are not hidden defaults.

## What the graph could NOT express

Each gap names what was written instead, the proposed construct, and a
priority (P0 = blocks a real club running a tournament on the
generated product; P1 = needed for a credible launch; P2 = later).

### 1. Swiss pairing algorithm — P0

Written instead: `logic SwissPairingRule` as prose plus a manual
`PairBoard` operation that creates one `Match` at a time. The arbiter
(or an agent) must compute the pairings outside the product; nothing
checks score groups, repeat opponents, colour balance or bye
eligibility, and "every checked-in player paired or bye" is prose in
`PublishPairings.requires`.

Proposed: an executable **algorithm capability** — a `logic` block
with typed set inputs/outputs and a declared contract (deterministic,
invariants it must satisfy: no repeat pairing, colour balance within
one, bye rotation), lowered to a verified implementation or a
registry capability, with simulator property tests generated from the
contract. Pairing is the core of the product; prose logic is a hole
exactly where correctness matters most.

### 2. Elo / rating computation — P0

Written instead: `RecalculateRatings` takes `rating_after` and
`change_points` as **inputs** — the arbiter supplies the answer.
`logic RatingRule` states the formula in prose; there are no
arithmetic expressions, no exponent, no aggregation over a member's
matches, and no K-factor parameter by section.

Proposed: **computed fields / derived entities** with a small
expression language (arithmetic, `pow`, conditional, aggregate over a
related set: sum of scores vs expected scores), so `Rating` is
derived from confirmed `Match` records and the checker can verify
types and the simulator can test known Elo examples.

### 3. Standings and tiebreaks as a derived view — P0

Written instead: standings appear only as journey steps
(`view_standings`, `publish_standing`) and `logic TiebreakRule` prose
(Buchholz, Sonneborn-Berger). There is no query/view construct: no
group-by member, sum of points, ordering by score then tiebreak, and
no guarantee the spectator board, arbiter desk and rating input all
read the same standings.

Proposed: a **computed entity / view** construct (source entities,
grouping, aggregates, ordering) that surfaces render and operations
can reference, checked like an entity.

### 4. Composite and cross-field invariants are prose only — P0

Written instead: declarative invariants the compiler does not enforce:
"a member has at most one active entry in one tournament", "a member
has at most one match in one round", "white and black are never the
same member", "entered_count never exceeds capacity",
"fee_paid never exceeds fee_due". Only single-field uniqueness,
TimeRange overlap, never-negative and sum/balance shapes execute
today. A double entry or a player paired twice in a round would pass
the generated product.

Proposed: **composite uniqueness** (`unique [member, tournament]`
scoped by lifecycle state) and **invariant expressions** over fields
(`white != black`, `entered_count <= capacity`,
`fee_paid <= fee_due`) enforced in checker, simulator, runtime and
generated JS like the existing shapes.

### 5. Unique + overlap guards do not compose (found by this lane) — P0 bug

`Lesson` originally declared `lesson_reference: Text unique` plus the
coach-overlap invariant. Simulate then failed 2 of 115 scenarios
("different lesson_reference allowed" and "adjacent slot allowed"):
the duplicate guard and the overlap guard interfere. Workaround in
the shipped graph: `lesson_reference` lost its `unique` modifier, so
lesson references are no longer uniqueness-checked — a real
correctness loss to satisfy the simulator.

Proposed: fix guard composition semantics (unique guards key on the
unique field; overlap guards key on owner + interval; neither may
block the other's allowed case) across simulator, runtime and
generated JS, with a regression example that keeps both guards.

### 6. Conditional effects and executable guards — P1

Written instead: `requires` prose. `EnterTournament` always creates an
`entered` entry and increments `entered_count`, even when the
tournament is full — the waitlist branch exists only in the failure
text. `PayEntryFee` can increment `fee_paid` past `fee_due`.
`DisputeResult`'s "before the next round is paired" window, and
`RecordResult`'s allowed result codes (no enum type; `result_code`
is free `Text`), are unenforced.

Proposed: **guard expressions** on operations (checked, simulated,
lowered) with **conditional effect branches**
(`when entered_count < capacity: create Entry entered; otherwise:
create Entry waitlisted`), plus an **enum type**
(`result_code: Enum[white_win, draw, black_win, bye, forfeit]`).

### 7. Real-time clocks — P1

Written instead: `time_control: Text` on Tournament and prose about
clocks in `StartRound`. There is no ticking clock per board, no
increment, no flag-fall event, no live board state for spectators.

Proposed: a **timer/schedule primitive** (declared duration,
increment, expiry event that can trigger an operation such as
flag-fall) plus a realtime surface channel, so clock state is part of
the graph rather than a separate app.

### 8. Bracket / round-robin topology — P1

Written instead: `unknown PairingFormat` with Swiss as safe default.
Knockout advancement (winner of board 1 meets winner of board 2),
round-robin Berger tables and seeded brackets have no construct;
`Match` records pairings but not bracket position or advancement rule.

Proposed: the same **algorithm capability** as gap 1, with bracket
topology declared as data the capability consumes; or a dedicated
`bracket` construct if capabilities stay general.

### 9. Notifications — P1

Written instead: an `Announcement` entity and workflow steps named
`notify_opponent` / `publish_standing` as lowercase prose steps.
Nothing delivers a pairing, result or fee reminder by push, SMS or
email; there is no channel, template, delivery state or consent for
messaging a guardian.

Proposed: a **notification primitive** bound to an `integration`
(provider, purpose, failure path) and to consent, with delivery as a
tracked entity lifecycle (queued, sent, delivered, failed) that
workflows can retry.

### 10. Actor-to-record identity and guardian linking — P1

Written instead: privacy prose. `Parent` is an actor and `Member`
carries `guardian_name`/`guardian_phone` as text, but nothing declares
that this Parent is linked to that junior Member, that a Player *is*
a Member record, or that `Lesson.coach: Coach` is the signed-in
coach. Per-record privacy for minors therefore cannot be enforced
from the graph alone.

Proposed: an **identity/ownership relation** construct
(`actor Parent linked_to Member via guardian`, `actor Player is
Member`) that privacy rules and the runtime can enforce, building on
the v0.5 identity grants.

### 11. Age/section derivation and date arithmetic — P1

Written instead: `date_of_birth: Date` plus a free-text `section`.
"Junior" is never computed from age at the tournament date, so the
guardian requirement and section eligibility are prose. There is no
date arithmetic, and no `DateTime` type (round start is a `Date`,
lesson slot a `TimeRange` with no day).

Proposed: **computed fields** (gap 2) with date functions
(`age_on(date_of_birth, tournament.starts_on)`) and a `DateTime`
type.

### 12. Recurring lessons and scheduling — P2

Written instead: one `Lesson` per `TimeRange`. Weekly recurring
lessons, term calendars, round start times and reminder schedules
(`workflow` trigger prose: "check-in closes") have no recurrence or
calendar construct.

Proposed: a **schedule primitive** (recurrence rule + exceptions)
shared by lessons, rounds and workflow triggers, so triggers like
"7 days before" or "weekly" execute instead of describing.

### 13. Scoresheets, PGN and attachments — P2

Written instead: nothing. A disputed result cites "the scoresheet" in
prose; there is no file/attachment type, no game-score (PGN) field
type, and no evidence record linked to a dispute.

Proposed: a `File`/`Attachment` type with privacy inherited from the
owning entity, and domain text types left to capabilities.

### 14. Prize fund and money splitting — P2

Written instead: entry fees in, refunds out, mandate caps. Prize
money split by standings, arbiter/coach payouts from fees, and
club-versus-federation rating fees have no construct beyond another
manual `Payment`.

Proposed: computed money splits (gap 2 expressions over `Money` with
rounding rules declared) feeding payout operations under the existing
consent/mandate machinery.

### 15. Multi-club tenancy and federation export — P2

Written instead: one club, one graph. Several clubs sharing players,
inter-club leagues, and exporting results in a federation rating
format (the `RatingSystem` unknown) are out of scope of the graph.

Proposed: a **tenancy/scope** declaration on entities and an export
integration with a declared format contract; lower priority than
making one club's tournament correct.

## Priority order for the coordinator

1. Guard composition fix (gap 5) — a correctness bug with a concrete
   failing case already in hand.
2. Executable logic: algorithm capability + computed fields/views
   (gaps 1–3) — pairing, Elo and standings are the product.
3. Composite uniqueness + invariant expressions + guards/enums
   (gaps 4, 6) — stop double entries and double pairings.
4. Identity linking for minors (gap 10), notifications (gap 9),
   clocks (gap 7).
5. Brackets, date arithmetic, recurrence, attachments, prize splits,
   tenancy (gaps 8, 11–15).
