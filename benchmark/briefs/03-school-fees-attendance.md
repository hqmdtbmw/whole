# Brief 03 — SchoolDesk: fees and attendance for a small school

Build a complete, working product for a small school (one campus, a few
hundred pupils). This exact brief text is given to every arm; only the
toolchain appendix differs (see `benchmark/PROTOCOL.md`). This shape is
deliberately unlike the worked examples.

## Outcome

Guardians pay school fees in instalments and can always see an honest
balance; teachers mark attendance once per pupil per day; the bursar and
head teacher run the term from one place, online or offline. A child's
record is never exposed to anyone who should not see it.

## Who uses it

- **Guardian** — pays fees for their own child(ren), sees balances and
  receipts, grants or revokes consent for sharing the child's data.
- **Teacher** — marks attendance for their class, sees their class list.
- **Bursar** — records payments, issues receipts, handles fee waivers.
- **HeadTeacher** — sees the whole school, approves waivers/refunds.

## Must work end to end

1. Enrol a pupil under a guardian, in a class, with a term fee schedule.
2. A guardian (or the bursar recording cash) pays a fee instalment and
   gets a receipt; the balance updates immediately and a retried or
   duplicated payment never counts twice.
3. The balance can never go below zero or be silently edited: waivers
   and refunds are explicit, approved, audited adjustments with a
   reason, not edits to history.
4. A teacher marks attendance for the day; each pupil has at most one
   mark per day, correcting a mark is recorded as a correction, and a
   pupil marked absent repeatedly is flagged to the head teacher.
5. A guardian sees only their own child(ren); a teacher sees only their
   class; sharing a child's record or photo beyond the school needs the
   guardian's explicit, limited, revocable consent, and revocation
   actually stops the sharing.
6. Money is auditable end to end: every payment, waiver and refund
   carries who, when, how much and why; the bursar can reconcile the
   term's takings against receipts.
7. Every screen/state has an honest next step: no pupils enrolled yet,
   a payment that fails, a class list that is empty, attendance already
   marked, and no network (record now and reconcile, or refuse honestly
   — decide and say so in the product). Offline payments and attendance
   must reconcile without double-counting.
8. Design is decided, not defaulted: palette, type, voice and motion
   choices must be explicit, readable (contrast), calm for guardians
   and fast for teachers at the classroom door. No generic template
   look.
9. Anything genuinely undecided (for example the payment channel or
   reminder channel) is surfaced as an explicit open question with a
   safe default, never silently invented.

## Targets and non-goals

- Targets: web product plus a programmatic/agent interface to the same
  operations with the same permissions.
- Non-goals: online learning, exam grading, multi-campus trusts, native
  mobile apps.

## Deliverable

Per your toolchain appendix: either one `.whole` file that checks clean
and builds, or a conventional codebase that runs from documented
instructions and includes automated tests covering the journeys
above, including failure branches. Declare the product complete only when the journeys above
work, including their failure branches.
