# Whole capability registry (local)

Verified, reusable graph fragments. A registry is just a directory;
each module is a subdirectory with an SBOM-style `manifest.json`
(name, version, author, license, dependencies, contracts, file
hashes, checker/simulator evidence, provenance hash) and a
`fragment.whole`. Full format and API: `whole/registry.py` docstring.

Shipped modules, each extracted from a proof product in `examples/`:

- `booking@1.0.0` — `Booking` entity, `BookHaircut`, `CancelBooking`
  (from `barbershop.whole`). Host declares `actor Customer`,
  `actor Barber`.
- `payments@1.0.0` — `Payment` entity, `Pay`, `policy Money`,
  `PayConsent` (from `barbershop.whole`). Host declares
  `actor Customer`.
- `inventory@1.0.0` — `Product` / `Order` entities, `AddProduct`,
  `SellItem` (decrements stock under an oversell guard),
  `ArchiveProduct`, `AgentRestock` consent, `WeeklyCount` workflow,
  `MonthlyStock` budget (from `inventory.whole`). Host declares
  `actor Owner`, `actor Cashier`. Moves no money; pair with
  `payments` to charge for an order.
- `fees@1.0.0` — `Student` / `Invoice` / `Mandate` entities,
  enrol / issue / grant-mandate / pay-instalment / remind / revoke
  operations, `InstalmentMandate` consent, `Reminders` policy and
  workflows, `InstalmentPlan` logic (from `school-fees.whole`).
  **Depends on `payments@1.0.0`** for the `Payment` entity, `Pay`
  operation and `Money` policy, which it requires but does not
  provide. Host declares `actor Parent`, `actor Bursar`,
  `actor Customer`.
- `tracking@1.0.0` — `Parcel` / `Courier` / `Delivery` entities and
  the delivery lifecycle operations (book, assign, picked up, in
  transit, out for delivery, delivered, failed, return, cancel, off
  duty), `Custody` policy, `LocationSharing` consent,
  `FailedDeliveryRetry` workflow, `AssignmentRule` logic (from
  `logistics.whole`). Host declares `actor Customer`,
  `actor Courier`, `actor Dispatcher`.

- `swiss@1.0.0` — Swiss pairing / bracket / tiebreak / prize-split
  algorithm contracts and records (from `lvnchess.whole`). Host
  declares `actor Arbiter`.
- `curriculum@1.0.0` — curriculum modules, sessions, attendance and
  trainee progress (from `crownry.whole`). Host declares
  `actor Instructor`, `actor Trainee`.
- `mentorship@1.0.0` — mentor pairing, practical assessments and
  appeals, shop placements (from `crownry.whole`). Host declares
  `actor Admin`, `actor Instructor`, `actor Mentor`, `actor Trainee`.

`demo.whole` composes booking + payments into a product;
`demo3.whole` composes curriculum + mentorship + booking + payments
(4 modules, 0 diagnostics, simulator 110/110);
`demo2.whole` composes inventory + payments + tracking into a shop
with courier delivery. Both live here rather than in `examples/`
because the benchmark auto-discovers `examples/*.whole` and an
unexpanded `use` line is not parseable Whole yet. The fees +
payments composition is exercised in `tests/test_modules_v06.py`.

## Use

```text
use booking
use payments@1.0.0
use fees
```

`use fees` alone pulls its `payments` dependency in first; naming
both still expands payments exactly once. A host node that collides
with a module node (e.g. your own `policy Money` beside `use fees`)
is refused as a collision, never silently overridden.

`expand_use(source, "registry")` splices the fragments in (dependencies
first), refusing missing modules, name collisions, unsatisfied
requirements, and any module whose hashes or checker/simulator gate
fail. Expansion happens before parsing; the parser never sees `use`.

## Publish / install / verify (Python API)

```python
from whole.registry import (expand_use, list_modules, verify_module,
                            publish_local, install)

list_modules("registry")                       # verified modules only
verify_module("booking", registry_dir="registry")
publish_local("path/to/my-module", "registry") # gate, then write
install("booking", "registry", "my-app/registry")
source = expand_use(open("app.whole").read(), "my-app/registry")
```

Publishing computes `files[]` hashes, gate evidence and the
provenance `content_hash` (sha256 of fragment + canonical manifest);
editing a published module afterwards fails verification until the
version is bumped and it is deliberately re-published.
