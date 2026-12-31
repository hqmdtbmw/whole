# Good first issues (seed list)

Concrete starting points for a first contribution, each grounded in a
gap this repository already documents about itself — mainly
`benchmark/CROWNRY-GAPS.md`, `benchmark/LVNCHESS-GAPS.md`, the
honest-limits notes in `CHANGELOG.md`, and `docs/FAQ.md`. Nothing here
is invented busywork: every item names the documented hole it closes.

How to use this list:

- Pick one, open an issue quoting its `GFI-nn` id, and say you are
  taking it. Maintainers turn the seed into a tracked issue.
- Items marked **RFC first** propose new syntax or a new checker rule;
  per `GOVERNANCE.md` and `CONTRIBUTING.md` they need a short RFC
  (`docs/RFC-TEMPLATE.md`) agreed before code. The smallest slice in
  each such item is sized so the RFC stays short.
- Every change needs tests that fail without it, including the
  refusal path, and the full suite green:
  `python3 -m unittest discover -s tests`. Zero runtime
  dependencies, always. New checker rules take the next free W-code
  and update `AGENTS.md` + `docs/REFERENCE.md` in the same PR.
- "Acceptance test" is the minimum bar, not the whole test plan.

## GFI-01: Refresh the stale sections of docs/FAQ.md

- **Source:** `docs/FAQ.md` still has a "What is coming in v0.7"
  section and lists only seven examples (crownry and tinyos are
  missing); the tree is at 1.0.0-rc3 and several "coming" items
  (computed fields, views, identity sync, SBOM/reproducible builds)
  have landed. The FAQ's own rule is that it is the honest page, so
  staleness there is a correctness bug.
- **Scope:** Audit every FAQ claim against the current tree and
  `CHANGELOG.md`; rewrite or delete what no longer holds; keep every
  limit that is still true (sandbox payments, no native binaries,
  static visual checks, unproven headline claim) stated just as
  plainly. No code changes.
- **Files:** `docs/FAQ.md` (check claims against `CHANGELOG.md`,
  `examples/README.md`, `docs/NATIVE.md`).
- **Acceptance test:** Every example on disk is named; no section
  describes a landed feature as future work; each surviving limit
  can be pointed at in code or changelog. A reviewer can verify
  each edited claim with one grep or CLI command, cited in the PR.

## GFI-02: Re-cut registry/curriculum and registry/mentorship with their views and notifications

- **Source:** `benchmark/CROWNRY-GAPS.md` gap 9 status update: the
  registry contract kinds now include `view`, `notification`,
  `subscription`, `clock` and `algorithm`, but the extracted
  curriculum/mentorship modules were never re-cut to reclaim the
  views/notifications they originally dropped (`CohortProgress`,
  `PlacementBoard`, `SessionReminder`, `AssessmentResult`). Called
  out there as "packaging work for whoever next versions those
  modules".
- **Scope:** Add the dropped view/notification nodes back to the two
  fragments, generalised to the modules' code references like the
  rest of each fragment, bump each module version, recompute
  provenance through the normal publish gate. Hosts must not need
  new declarations beyond what the fragments already require.
- **Files:** `registry/curriculum/fragment.whole`,
  `registry/curriculum/manifest.json`, `registry/mentorship/`
  (same two), `registry/demo3.whole` if composition changes,
  `tests/test_registry.py` / `tests/test_registry_rc3.py`.
- **Acceptance test:** Both modules pass the publish gate (0 checker
  errors/warnings, simulator green); `registry/demo3.whole` still
  checks with 0 diagnostics and simulates green; a new test asserts
  the reclaimed view/notification nodes survive expansion into a
  host graph.

## GFI-03: `Quantity positive` modifier and computed-field denominator safety — RFC first

- **Source:** `benchmark/CROWNRY-GAPS.md` gap 12 (still open):
  `completion_percent = lessons_attended * 100 / lessons_total` is
  accepted with no guarantee `lessons_total` is positive; a zero
  denominator is a runtime surprise the graph could have refused.
- **Scope:** Smallest slice: register a `positive` field modifier for
  `Quantity` in the typed layer, enforce it where `unique`/`nonneg`
  are enforced, and make computed-field checking warn (or refuse,
  per the RFC) when a denominator field carries no positivity
  guarantee. Do not change Crownry's zero-warning contract without
  also declaring the modifier in the example.
- **Files:** `whole/typed.py`, `whole/checker.py`,
  `whole/simulator.py`, `docs/REFERENCE.md`, `AGENTS.md` rule table
  if a W-code is added, `tests/test_typed.py`.
- **Acceptance test:** A fixture dividing by an unguarded `Quantity`
  is flagged with a repair naming the modifier; the same fixture
  with `Quantity positive` checks clean; creating a record with a
  zero/negative value in a `positive` field is refused in simulator
  and runtime paths the modifier covers.

## GFI-04: Wire `age_on` into computed fields / guards, with a safeguarding fixture

- **Source:** `benchmark/CROWNRY-GAPS.md` gap 4 and
  `benchmark/LVNCHESS-GAPS.md` gap 11: "under eighteen" is prose in
  both graphs. The `age_on` primitive now exists
  (`whole/primitives.py`, tested in `tests/test_v08_language.py`)
  but no example or computed field uses it, so the safeguarding
  rule is still unenforced end to end.
- **Scope:** Verify whether computed fields and guard expressions
  can already call `age_on`; wire whichever path cannot, then add a
  small fixture graph (not a rewrite of crownry/lvnchess) where
  enrolment of an under-18 without a named sponsor is refused by an
  enforced guard, not prose. Document the pattern in
  `docs/COOKBOOK.md` if it works.
- **Files:** `whole/primitives.py`, `whole/checker.py`,
  `whole/simulator.py` (only as needed), `tests/fixtures/`,
  `docs/COOKBOOK.md`.
- **Acceptance test:** Fixture checks with 0 errors; simulator
  scenario "under-18 without sponsor refused" and "under-18 with
  sponsor allowed" both pass; leap-day birthdate boundary covered.

## GFI-05: Cross-entity guard slice: `score >= module.pass_mark` — RFC first

- **Source:** `benchmark/CROWNRY-GAPS.md` gap 2 (P0): guard
  expressions cover single-record conditions only, so
  `PassAssessment` cannot check `score >=
  CurriculumModule.pass_mark`, and readiness/graduation rules are
  prose. This is the core-rules hole; take only the smallest slice.
- **Scope:** RFC for guard expressions over one related record
  (field comparison against a referenced entity's field), then
  checker + simulator enforcement for that shape only. Quantifiers
  over sets ("every published module passed") are explicitly out of
  scope for this issue.
- **Files:** `docs/rfcs/` (new RFC), `whole/checker.py`,
  `whole/simulator.py`, `whole/query.py`, `docs/REFERENCE.md`,
  `AGENTS.md`, `tests/test_checker.py`.
- **Acceptance test:** Fixture operation with the related-record
  guard is refused in simulation when the score is below the pass
  mark and allowed at/above it; an unresolvable relation is a
  checker error with a repair, never a silent pass.

## GFI-06: Actor-to-record identity linking declaration — RFC first

- **Source:** `benchmark/CROWNRY-GAPS.md` gap 3 and
  `benchmark/LVNCHESS-GAPS.md` gap 10: a `Sponsor`/`Parent` is
  linked to a trainee/member only by name/phone text, and nothing
  declares that the `Trainee` actor *is* a `TraineeProfile`, so
  per-record privacy for minors cannot be enforced from the graph.
- **Scope:** RFC for an identity/ownership relation
  (`actor Sponsor linked_to TraineeProfile via sponsor`,
  `actor Trainee is TraineeProfile`), then the checker-validation
  slice only: declaration parses, references resolve, contradictions
  (linking via a non-existent field, two `is` claims on one entity)
  are refused. Runtime enforcement is a follow-up issue.
- **Files:** `docs/rfcs/` (new RFC), `whole/parser.py`,
  `whole/checker.py`, `docs/REFERENCE.md`, `AGENTS.md`,
  `tests/test_identity.py`.
- **Acceptance test:** Valid linking declarations check clean;
  each contradiction shape is a structured diagnostic with a
  repair; existing examples check with unchanged diagnostics.

## GFI-07: Credential-lookup public read (certificate verification) — RFC first

- **Source:** `benchmark/CROWNRY-GAPS.md` gap 5: certificate
  verification by unguessable code is a prose journey; there is no
  declared public lookup keyed by a presented credential, and no
  anti-enumeration/rate-limit declaration for it. "The most
  trust-bearing surface of the product is the least declared."
- **Scope:** RFC for a credential-lookup read construct (present
  code, receive exactly the declared public fields, rate-limited,
  audited), then checker validation: a lookup must declare its
  public field set, rate limit and audit behaviour, and must refuse
  to expose fields the entity's privacy rule does not name public.
- **Files:** `docs/rfcs/` (new RFC), `whole/checker.py`,
  `docs/REFERENCE.md`, `AGENTS.md`, `tests/test_checker.py`.
- **Acceptance test:** A lookup declaring a private field is
  refused with a repair; a lookup missing rate-limit/audit
  declarations is refused; a well-formed lookup checks clean.
  Runtime serving of the lookup is a follow-up.

## GFI-08: Timetable series expansion in the simulator

- **Source:** `benchmark/CROWNRY-GAPS.md` gap 6 and
  `benchmark/LVNCHESS-GAPS.md` gap 12: recurrence declarations
  exist but nothing generates the session records, detects series
  collisions, or moves a series when one session cancels; a cohort
  timetable is one hand-created `TrainingSession` at a time.
- **Scope:** Simulator-only slice: expand a declared weekly series
  (fixed weekday/time, N weeks, exception dates as data) into
  session records and run the existing overlap invariants over the
  expansion. No new syntax if the existing recurrence declaration
  can carry it; if it cannot, stop and write the RFC instead.
- **Files:** `whole/simulator.py`, `whole/checker.py` (only if a
  diagnostic is needed), `tests/test_runtime.py` or a new
  `tests/test_series.py`, `docs/REFERENCE.md`.
- **Acceptance test:** A 12-week Tue/Thu fixture expands to exactly
  the expected sessions minus exceptions; a colliding series is
  refused by the overlap invariant; expansion is deterministic
  (same graph, byte-identical scenario list).

## GFI-09: Idempotent increment effects keyed by a source record — RFC first

- **Source:** `benchmark/CROWNRY-GAPS.md` gap 8: attendance and
  progress are counted by two operations with nothing linking the
  progress increment to the attendance record that justifies it;
  re-running `RecordLessonProgress` counts a lesson twice.
- **Scope:** RFC for `increment ... once per <Entity>` (or the
  computed-aggregate alternative the gap names), then simulator +
  runtime enforcement for the increment shape: replaying the same
  source record is a no-op or a refusal, never a double count.
- **Files:** `docs/rfcs/` (new RFC), `whole/typed.py`,
  `whole/simulator.py`, `whole/runtime.py`, `docs/REFERENCE.md`,
  `AGENTS.md`, `tests/test_typed.py`.
- **Acceptance test:** Fixture increments once per attendance
  record; a second execution keyed by the same record does not
  change the counter and is reported honestly; a different source
  record increments normally.

## GFI-10: File-policy declaration bound to consent — RFC first

- **Source:** `benchmark/CROWNRY-GAPS.md` gap 11:
  `evidence_photo: File optional` plus consent prose; retention
  period, size/type limits and deletion on consent withdrawal are
  not declared in a form the compiler enforces.
- **Scope:** RFC for a file-policy declaration (retention, max
  size, allowed types, delete-on-revocation) bound to a consent
  node, then checker validation: a `File` field covered by a
  consent must carry a policy, and a policy naming an undeclared
  consent is refused. Storage enforcement is a follow-up.
- **Files:** `docs/rfcs/` (new RFC), `whole/checker.py`,
  `whole/typed.py`, `docs/REFERENCE.md`, `AGENTS.md`,
  `tests/test_checker.py`.
- **Acceptance test:** `File` field with consent but no policy is
  flagged with a repair naming the missing declarations; complete
  policy checks clean; policy referencing a missing consent errors.

## GFI-11: Durable store option for `whole eject`

- **Source:** `docs/FAQ.md` ("Am I locked in?") and
  `whole/interop.py`: ejected code is "an in-memory store and a
  payment stub: a codebase to harden, not a deployment". The
  payment stub is a human provider decision; the in-memory store
  is not.
- **Scope:** Give the ejected server an optional SQLite-backed
  store (stdlib `sqlite3`, keeping the ejected code dependency-
  free) behind the same `Store` interface, selected by an
  environment variable or flag in the ejected code, with the
  in-memory default unchanged. Update the eject README text the
  generator emits so the limit statement stays honest.
- **Files:** `whole/interop.py`, `tests/test_interop.py`,
  `docs/MIGRATION.md`.
- **Acceptance test:** Eject the clinic example; run the ejected
  server with the durable store; create a record, restart the
  server, record is still there; default in-memory behaviour and
  golden hashes unchanged unless the emitted-text change is
  explained in the PR.

## GFI-12: Instalment schedule generation from declared terms

- **Source:** `benchmark/CROWNRY-GAPS.md` gap 10 (and the
  school-fees example's prose workflows): no construct generates
  instalment dates from `fee_due`, term end and mandate caps, and
  nothing schedules the charges the runtime mandate machinery
  could execute.
- **Scope:** Smallest slice: a deterministic schedule computation
  (total, instalment count, first date, interval, mandate cap)
  exposed where computed fields/workflow triggers can consume it,
  with remainder handling declared (last instalment absorbs the
  rounding remainder, never a silent overcharge). If consuming it
  needs new syntax, that part is RFC-first; the computation and
  its tests are not.
- **Files:** `whole/primitives.py` or `whole/payments.py`,
  `tests/test_payments.py`, `docs/COOKBOOK.md`.
- **Acceptance test:** Schedules sum exactly to the total for
  awkward amounts (e.g. 100001 minor units over 3 instalments);
  no instalment exceeds the mandate cap or the cap breach is
  refused with a diagnostic; dates are deterministic across runs
  and month boundaries (including February).

## Not good first issues (so nobody wastes a weekend)

- The headline small-model benchmark: needs real model runs, budget
  and a human spend decision (`docs/FAQ.md`). Protocol work is
  welcome; claiming results is not.
- Real payment-provider integration and native store binaries:
  gated on human provider/account decisions, sandbox/stubs are
  deliberate (`docs/FAQ.md`, `docs/NATIVE.md`).
- A bootable kernel: multi-year toolchain/hardware effort; the
  systems edition is contracts and shapes (`docs/SYSTEMS.md`).
- Renaming the language: undecided and the maintainer's call.
