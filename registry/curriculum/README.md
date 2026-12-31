# curriculum 1.0.0

Curriculum progress capability, extracted from
`examples/crownry.whole` (barber-training operations) and generalised
to any taught skill: `CurriculumModule` records published in sequence
with a stated pass mark, `TrainingSession` scheduling that never
double-books an instructor (composite disjoint slot, bounded seats),
an `AttendanceRecord` register that marks each trainee once per
session (composite distinct trainee + session), and `ModuleProgress`
with computed `completion_percent = lessons_attended * 100 /
lessons_total`. Operations: create/publish module, schedule/complete/
cancel session, mark attendance, start progress, record lesson
progress. Plus the `ProgressIntegrity` policy, `RegisterClose`
workflow, `RegisterLatency` budget and `ReadinessRule` logic.

Use it from a product that declares `actor Instructor` and
`actor Trainee`:

```text
use curriculum
```

The host owns its trainee, cohort and instructor records; this module
references them by code (`trainee_code`, `cohort_code`,
`instructor_code`) and owns modules, sessions, the register and
progress only. It moves no money and records no assessment verdict;
pair it with `mentorship` for practical assessment and placements,
and with `payments` to charge fees.

Evidence is recorded in `manifest.json` at publish time by
`whole.registry.publish_local`: the fragment wrapped in the synthetic
registry host checks with 0 errors and every simulator scenario
passes, or publishing refuses. Verify any time with
`python3 -m whole registry-verify curriculum --registry registry`.
