# Crownry — second real-product proof, ecosystem extraction, language gaps (Whole v0.9 lane 5)

`examples/crownry.whole` is a fresh graph for barber-training academy
operations, authored from scope only (no existing Crownry codebase was
touched or read). It declares 8 actors (Trainee, Instructor,
LeadInstructor extends Instructor, Mentor, Sponsor, AcademyOwner,
Admin extends AcademyOwner, Visitor), 16 entities (TraineeProfile,
InstructorProfile, Cohort, CurriculumModule, TrainingSession,
AttendanceRecord, ModuleProgress, PracticalAssessment, Enrollment,
FeePayment, SponsorMandate, Certificate, ShopPartner, Placement,
MentorPairing, ToolKitLoan), 39 operations, 7 journeys, 5 surfaces,
5 policies (Money, Access, Safeguarding, AssessmentIntegrity,
PlacementConduct), 4 consents, 4 workflows, 3 budgets, 4 logic rules,
2 notifications, 1 subscription, 1 clock, 2 views and 3 unknowns with
safe defaults (payment provider, certificate accreditation, placement
stipend). Typed fields, enums, computed fields
(`completion_percent`, `balance`, `hours_percent`), composite
invariants (distinct / disjoint / bounded), a conditional effect
(attendance increments `lessons_attended` only `when presence =
present`) and set-effects (assessment score and verdict) are used
where they carry a real rule, not as decoration.

Two verified registry modules were extracted from it:

- `registry/curriculum@1.0.0` — CurriculumModule, TrainingSession,
  AttendanceRecord, ModuleProgress and their operations, generalised
  to code references (`trainee_code`, `cohort_code`,
  `instructor_code`) so the host owns its people records. Host
  declares Instructor, Trainee. Publish gate: 0 checker
  errors/warnings, simulator 41/41.
- `registry/mentorship@1.0.0` — MentorPairing, PracticalAssessment,
  Placement and their operations, likewise code-referenced. Host
  declares Admin, Instructor, Mentor, Trainee. Publish gate: 0
  checker errors/warnings, simulator 52/52.

`registry/demo3.whole` composes four modules — curriculum +
mentorship + booking + payments — into ChairReadyAcademy: 58 nodes,
0 checker diagnostics (no warnings either), simulator 110/110. The
extracted names collide with none of booking/payments/inventory/
fees/tracking/swiss, which is what makes the composition possible
without renaming.

## Measured numbers (honest count)

Counted with the benchmark module's own definitions
(`whole/benchmark.py`: authored = non-empty, non-comment lines;
generated = web app lines + pretty-printed manifests JSON lines).

| Measure | Value |
|---|---:|
| Source total lines | 816 |
| Authored lines (non-empty, non-comment) | 710 |
| Blank / comment lines | 99 / 7 |
| Source bytes | 48,065 |
| Graph nodes | 106 |
| Check | 0 errors, 3 warnings (all W007 open unknowns, each with a `safe_default`) |
| Simulate | 185/185 scenarios pass |
| Web generated (`index.html`) | 2,474 lines |
| Manifests generated (API + MCP) | 4,612 lines |
| Generated total (web + manifests) | 7,086 lines |
| Ratio generated / authored | 9.98× |
| Visual | passed, slop score 0, 0 errors, 0 warnings, ink contrast 16.0:1, accent 6.76:1 |
| Fmt | clean (`fmt --check` exit 0, idempotent) |
| curriculum gate | 0 errors, 0 warnings, simulator 41/41 |
| mentorship gate | 0 errors, 0 warnings, simulator 52/52 |
| demo3 composition | 58 nodes, 0 diagnostics, simulator 110/110 |

Caveats, plainly:

- The ratio is density, not completeness. The 7,086 generated lines
  are forms, tables, operation actions, validation, audit and
  manifests. They contain **none** of the academy-specific judgement
  (readiness, grading, placement matching, safeguarding) — see gaps
  below. A conventional build would spend most of its effort exactly
  there, and on the identity linking the graph still describes in
  prose.
- Authored lines are long prose lines (48.1 KB in 710 lines), so the
  line ratio flatters Whole compared with a byte or token count.
- The simulator proves the declared guards behave on synthetic
  records; it does not prove a real cohort can be run end to end.
  Gap 1 below was a case where the simulator's synthetic values,
  not the product rule, decided what could be declared; it is
  fixed as of v1.0.0-rc1 lane 1 (see status update next).
- The 3 warnings are deliberate: `unknown PaymentProvider`,
  `unknown CertificateAccreditation`, `unknown PlacementStipend`,
  each blocking named operations with a declared safe default. They
  stay visible until Daniel answers; they are not hidden defaults.

## Status update — v1.0.0-rc1 lane 1

Gap 1 (P0) is fixed and the four removed bounded clauses are
restored in `examples/crownry.whole`:
`bounded enrolled_count <= capacity` (Cohort),
`bounded lessons_attended <= lessons_total` (ModuleProgress),
`bounded fee_paid <= fee_due` (Enrollment, merged into its
existing composite distinct line; the fee_paid never-negative
prose is kept) and `bounded filled_slots <= placement_slots`
(ShopPartner). Each restoration replaced the prose invariant
line-for-line, so authored lines (710) and graph nodes (106) are
unchanged. No redundant `distinct [cohort_code]` clause was
present to remove; Cohort uniqueness is the `unique` field
modifier plus prose, as before.

The fix is in `whole/simulator.py` only. Synthetic seeding now
respects declared bounded pairs: the cap side is derived upward
from the counter plus the total increment volume the graph
declares against that counter (create operations budgeted four
successful executions for their guard-composition re-runs —
main, different-key, adjacent-slot, cancel-frees — other
operations once; strict `<`, reversed `>=` and literal-ceiling /
literal-floor forms seed likewise). And a guard failure no longer
poisons unrelated scenarios: when a mutation/move target record
is missing because an upstream create was refused, the simulator
seeds a synthetic target (bounded-adjusted, unique/distinct
fields freshened and time ranges shifted clear of the guard
scenarios) so the scenario is judged on its own guards.
Enforcement is not weakened: a genuinely impossible bound still
refuses its own scenario. Regression tests:
`tests/test_v10_crownry.py` (10 tests).

Re-measured after the restoration, same definitions as the table
above: source 816 lines / 48,092 bytes, authored 710, nodes 106,
check 0 errors with the same 3 W007 open-unknown warnings,
simulate 185/185, web generated 2,474 lines, manifests 4,668
lines, generated total 7,142 lines, ratio 10.06×, visual passed
(slop score 0, ink contrast 16.0:1, accent 6.76:1), fmt clean.
The v0.9 table above stands as the historical measurement
(9.98× on 7,086 generated lines); the manifest growth is the
restored composite clauses flowing into the generated manifests.

Gap 9 (registry contract kinds) was already fixed in v0.9:
`whole/registry.py`'s contract kinds include `view`,
`notification`, `subscription`, `clock` and `algorithm`.
Verified end to end in this lane: a fragment carrying all five
kinds publishes through the gate, verifies, expands into a host,
checks with 0 errors and simulates green (test in
`tests/test_v10_crownry.py`). The extracted curriculum/mentorship
modules were not re-cut to reclaim their dropped views and
notifications; that is packaging work for whoever next versions
those modules, not a language gap.

Gap 12 (`Quantity positive` + computed denominator check) was
not done in this lane: registering a field modifier needs
`whole/typed.py` and the checker, outside this lane's ownership,
and a denominator warning without the modifier would break
Crownry's zero-warning contract. It remains open below. The
other P1/P2 gaps (2–8, 10, 11, 13) are likewise still open;
none was small and safe within this lane's files.

One further honest limit found while fixing gap 1: composite
clauses are enforced by the checker, simulator and generated
web manifests, but the server runtime's preflight
(`whole/depth.py` `check_depth_invariants`, called from
`whole/runtime.py`) does not yet call
`whole.query.enforce_composite`, so a bounded clause does not
refuse a violating operation over HTTP today. Wiring it in is a
small, well-defined follow-up for the runtime lane; it was not
smuggled into this lane because it changes runtime behaviour for
every product with composite invariants.

## What the graph could NOT express

Each gap names what was written instead, the proposed construct, and
a priority (P0 = blocks a real academy running a cohort on the
generated product; P1 = needed for a credible launch; P2 = later).

### 1. Bounded composite invariants do not compose with increment effects in the simulator — P0 bug (found by this lane; FIXED v1.0.0-rc1 lane 1, see status update above)

Written instead: four bounded clauses were removed to get a green
simulation — `bounded enrolled_count <= capacity` (Cohort),
`bounded lessons_attended <= lessons_total` (ModuleProgress),
`bounded fee_paid <= fee_due` (Enrollment) and
`bounded filled_slots <= placement_slots` (ShopPartner) now stand as
prose invariants ("enrolled_count never exceeds capacity"), which
the compiler does not enforce. With the clauses declared, simulate
failed 10 scenarios: the simulator seeds the bounded pair with
synthetic values (capacity 2, enrolled_count already 2) so the
legitimate increment in `EnrollTrainee` overflows the cap, and the
failure cascades into payment and withdrawal scenarios that never
touch capacity. A redundant `distinct [cohort_code]` clause on
Cohort likewise broke the "different enrollment_reference allowed"
scenario. Bounded clauses survive only where no operation increments
into the cap (`InstructorProfile.active_trainees <= max_trainees`,
`TrainingSession.booked_seats <= seats`) — exactly backwards from
where enforcement matters most: overselling a cohort, overpaying a
fee and overfilling a shop are the real rules.

Proposed: simulator seeding that respects declared bounded pairs
(seed the counter below the cap, or derive the cap from the counter),
plus guard-composition semantics where one entity's guard failure
does not poison unrelated scenarios. Regression example: this graph
with the four clauses restored, simulating green.

### 2. Cross-entity and aggregate prerequisites are prose — P0

Written instead: `requires` prose. `StartModuleProgress` cannot
check that earlier-sequence modules are passed; `ScheduleAssessment`
cannot check `ModuleProgress.lessons_attended >= lessons_total`;
`PassAssessment` cannot check `score >= CurriculumModule.pass_mark`
(the score and verdict are set, the comparison is not enforced);
`IssueCertificate` and `GraduateTrainee` cannot check that *every*
published module on the track is passed; `PayTrainingFee` cannot
check `amount <= Enrollment.balance`. Guard expressions (W031)
cover single-record conditions; none of these are single-record.

Proposed: guard expressions over related records with quantifiers
(`all modules where sequence < this.sequence are passed`,
`score >= module.pass_mark`), checked, simulated and lowered like
the existing guards.

### 3. Actor-to-record identity and sponsor/mentor linking — P1

Written instead: privacy prose. `Trainee` the actor is not declared
to *be* a `TraineeProfile`; a `Sponsor` is linked to a trainee only
by `sponsor_name`/`sponsor_phone` text; a mentor is a `mentor_name`
string on Placement and MentorPairing, not the signed-in `Mentor`.
Per-record privacy for minors therefore cannot be enforced from the
graph alone (same hole as LvnChess gap 10, still open).

Proposed: an identity/ownership relation construct
(`actor Sponsor linked_to TraineeProfile via sponsor`,
`actor Trainee is TraineeProfile`) that privacy rules and the
runtime can enforce.

### 4. Age derivation and safeguarding dates — P1

Written instead: `date_of_birth: Date` plus prose ("a trainee under
eighteen is enrolled only with a named sponsor"). "Under eighteen"
is never computed, at enrolment or as the trainee ages through the
cohort; there is no date arithmetic and no `age_on` computed
function. Certificate expiry, mandate expiry sweeps and appeal
windows ("within seven days") are likewise prose.

Proposed: computed fields with date functions
(`age_on(date_of_birth, cohort.starts_on)`) and date arithmetic in
guards.

### 5. Certificate verification as a public read — P1

Written instead: a Visitor journey of prose steps
(`enter_verification_code`, `view_certificate_result`) and a unique
`verification_code`. There is no declared public lookup operation or
view keyed by an unguessable code, no anti-enumeration/rate-limit
declaration for it, and views filter by status, not by a presented
credential. The most trust-bearing surface of the product is the
least declared.

Proposed: a credential-lookup read construct (present code, receive
exactly the declared public fields, rate-limited, audited) or views
parameterised by a presented key.

### 6. Recurring timetable and session series — P1

Written instead: one `TrainingSession` per `TimeRange`, created one
at a time. A cohort timetable (same module, Tue/Thu, twelve weeks,
room and instructor fixed, exceptions for holidays) has no series
construct the graph can expand; recurrence declarations (W034)
exist but nothing generates the session records, detects series
collisions, or moves a series when one session cancels.

Proposed: a schedule/series primitive that expands a recurrence
into session records under the existing overlap invariants, with
exceptions as data.

### 7. Placement matching and grading are prose logic — P1

Written instead: `logic PlacementMatchingRule` and
`logic CertificateGradeRule` with deterministic/terminates/pure
contracts and no executable implementation; `OfferPlacement` takes
the matched shop as an input and `IssueCertificate` takes the grade
as an input — the operator supplies the answer, as with Elo before
computed fields. The algorithm capability currently covers
swiss/tournament shapes only.

Proposed: the algorithm capability generalised to declared matching
and aggregation contracts (stable matching by stated preferences;
weighted grade from module scores) with simulator property tests
generated from the contract.

### 8. Attendance-to-progress double counting — P1

Written instead: two operations count the same lesson —
`MarkAttendance` conditionally increments
`TraineeProfile.lessons_attended`, and `RecordLessonProgress`
increments `ModuleProgress.lessons_attended` — with nothing linking
the second increment to the attendance record that justifies it.
Re-running `RecordLessonProgress` counts a lesson twice; the
composite distinct on AttendanceRecord does not protect progress.

Proposed: idempotent effects keyed by a declared source record
(`increment ... once per AttendanceRecord`), or deriving progress
counts as computed aggregates over attendance instead of increments.

### 9. Registry fragments cannot carry views, notifications, subscriptions or clocks — P1 (found by this lane; FIXED in v0.9, verified v1.0.0-rc1 lane 1, see status update above)

Written instead: the extracted modules dropped `CohortProgress` /
`PlacementBoard` views, `SessionReminder` / `AssessmentResult`
notifications, the `RegisterLive` subscription and the
`AssessmentClock`, because `whole/registry.py`'s contract kinds
(`_PLURAL`) have no entries for `view`, `notification`,
`subscription`, `clock` or `algorithm` — a fragment containing one
fails manifest validation. The ecosystem therefore cannot yet ship
the read/realtime surface of a capability, only its records and
operations; demo3 composes behaviour but not the register board.

Proposed: extend the registry contract kinds to every node kind the
checker accepts, with host-wrap handling for each.

### 10. Instalment dates and mandate execution — P2

Written instead: `logic FeeInstalmentRule` prose and a workflow
trigger ("an enrollment is confirmed with a balance still owed").
No construct generates instalment dates from `fee_due`, cohort end
and mandate caps, and nothing in the graph schedules the charges;
the runtime mandate machinery exists, the graph cannot declare the
schedule it should execute.

Proposed: computed schedules (date arithmetic over Money splits)
feeding workflow triggers.

### 11. Evidence-photo file policy and consent withdrawal — P2

Written instead: `evidence_photo: File optional` plus
`EvidencePhotoConsent` prose. Retention period, size/type limits,
and deletion on consent withdrawal are not declared in a form the
compiler enforces; the photo is of the trainee's work, and nothing
stops a photo of the trainee.

Proposed: a file-policy declaration bound to consent (retention,
limits, deletion on revocation) checked like W035 intends.

### 12. Computed-field denominator safety — P2 (still open; needs typed/checker modifier registration, outside v1.0.0-rc1 lane 1 ownership)

Written instead: `completion_percent = lessons_attended * 100 /
lessons_total` and `hours_percent` likewise, with no declared
guarantee that `lessons_total` / `required_hours` are positive. The
checker accepts the division; a zero denominator is a runtime
surprise the graph could have refused.

Proposed: positivity as a field modifier (`Quantity positive`) that
computed-field checking can rely on.

### 13. Offline register conflicts and multi-branch tenancy — P2

Written instead: offline prose per operation. Two instructors
marking the same session offline, or a trainee logging placement
hours while the mentor completes the placement, have no declared
merge rule beyond the composite-distinct guard refusing the second
record. Several academy branches sharing instructors and partner
shops are out of scope of one graph.

Proposed: declared conflict/merge policy per entity, and the
tenancy/scope declaration already proposed for LvnChess.

## Priority order for the coordinator

1. ~~Bounded-invariant simulator seeding / guard composition
   (gap 1)~~ — done v1.0.0-rc1 lane 1; the four restored clauses
   are the regression test.
2. Cross-entity aggregate guards (gap 2) — readiness, pass marks and
   graduation are the product's core rules and are all prose today.
3. ~~Registry contract kinds for views/notifications/subscriptions/
   clocks (gap 9)~~ — done in v0.9, verified v1.0.0-rc1 lane 1.
   Remaining packaging: re-cut curriculum/mentorship to reclaim
   their dropped views/notifications when those modules next
   version. Plus the runtime composite-enforcement wiring noted
   in the status update.
4. Identity linking for minors (gap 3), age/date computation
   (gap 4), certificate credential lookup (gap 5).
5. Timetable series, executable matching/grading, idempotent
   progress counting (gaps 6–8), then instalment schedules, file
   policy, denominator safety, offline merge/tenancy (gaps 10–13).
