# payments 1.0.0

Audited, idempotent payment extracted from `examples/barbershop.whole`
(`Pay` + `policy Money`) and generalised: charge a locked `amount` for
a named `reference` (a booking, an order, an invoice). Provides the
`Payment` entity, `Pay` operation, `Money` policy and `PayConsent`
consent, so a host product satisfies the money rules by using it.

Use it from a product that declares `actor Customer`:

```text
use payments
```

Then reference `Pay` in journeys.
