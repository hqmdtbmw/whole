# booking 1.0.0

Slot booking extracted from `examples/barbershop.whole`: the `Booking`
entity (overlap invariant, price locked at confirmation) plus
`BookHaircut` / `CancelBooking`.

Use it from a product that declares `actor Customer` and
`actor Barber`:

```text
use booking
```

Then reference `BookHaircut` / `CancelBooking` in journeys. Pair with
`use payments` to charge for a booking.
