# fees 1.0.0

Term fees in instalments, extracted from
`examples/school-fees.whole` (SchoolFees): `Student`, `Invoice`
(paid_total bounded by total, balance never below zero) and
`Mandate` entities; `EnrolStudent`, `IssueInvoice`, `GrantMandate`,
`PayInstalment`, `SendFeeReminder` and `RevokeMandate` operations;
the `InstalmentMandate` consent (named invoice, per-charge and
total caps, revocable with immediate effect), the `Reminders`
policy, the reminder and instalment-schedule workflows, and the
`InstalmentPlan` logic.

Depends on `payments@1.0.0`: the `Payment` entity `PayInstalment`
creates, the `Pay` operation and the `Money` policy all come from
that module, so expansion pulls it in first. Refund/void authority
from the example is not in this fragment; a host that needs it
declares its own Admin operations.

Use it from a product that declares `actor Parent`,
`actor Bursar` and `actor Customer` (the payer actor payments
requires):

```text
use fees
```

Then reference `GrantMandate` / `PayInstalment` in journeys.
