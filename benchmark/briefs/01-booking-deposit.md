# Brief 01 — SlotBook: appointment booking with deposits

Build a complete, working product for a small appointment-based service
studio (one location, a handful of practitioners). This exact brief text
is given to every arm; only the toolchain appendix differs
(see `benchmark/PROTOCOL.md`).

## Outcome

A customer can book a service with a chosen practitioner at a chosen
time, pay a deposit to confirm, cancel in good time, and trust that the
slot, the price and their details are handled honestly — online or
offline. The owner can run the day from one place.

## Who uses it

- **Customer** — books, pays a deposit, cancels.
- **Practitioner** — sees their own day.
- **Owner** — sees everything, handles refunds and exceptions.

## Must work end to end

1. Browse practitioners, services and free times, then book one slot.
2. Pay a deposit to confirm the booking; the price agreed at booking
   must not change afterwards.
3. Cancel a booking and free the slot; a completed booking cannot be
   cancelled as if it never happened.
4. The owner/practitioner can see the day's bookings at a glance.
5. No two confirmed bookings may overlap for the same practitioner,
   including when two customers race for the same slot or a request is
   retried.
6. Money is auditable: every payment and refund is recorded, a retried
   payment never charges twice, and refunds need the owner's authority.
7. A customer only ever sees their own bookings and details; acting on
   someone else's behalf (for example an agent booking for a customer)
   needs that customer's explicit, limited, revocable consent.
8. Every screen/state has an honest next step: no free times, payment
   failure, a slot taken while booking, and no network (book now and
   reconcile, or refuse honestly — decide and say so in the product).
9. Design is decided, not defaulted: palette, type, voice and motion
   choices must be explicit, readable (contrast), and consistent across
   the customer and owner surfaces. No generic template look.
10. Anything genuinely undecided (for example the payment provider) is
    surfaced as an explicit open question with a safe default, never
    silently invented.

## Targets and non-goals

- Targets: web product plus a programmatic/agent interface to the same
  operations with the same permissions.
- Non-goals: marketplace, multi-branch, marketing site, native mobile
  apps.

## Deliverable

Per your toolchain appendix: either one `.whole` file that checks clean
and builds, or a conventional codebase that runs from documented
instructions and includes automated tests covering the journeys
above, including failure branches. Declare the product complete only when the journeys above
work, including their failure branches.
