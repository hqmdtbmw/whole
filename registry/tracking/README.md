# tracking 1.0.0

Delivery tracking extracted from `examples/logistics.whole`
(ParcelDesk): `Parcel` (unique tracking code), `Courier` (capacity
never exceeded) and `Delivery` (at most one active delivery per
parcel) entities, and the full lifecycle operations —
`BookParcel`, `RegisterCourier`, `AssignDelivery`, `MarkPickedUp`,
`MarkInTransit`, `MarkOutForDelivery`, `ConfirmDelivered`,
`MarkFailed`, `ScheduleReturn`, `CancelDelivery`, `GoOffDuty`.
Assignment and completion move `Courier.active_deliveries` up and
down; a failed attempt increments `Delivery.attempts`. Also
carries the `Custody` policy, the `LocationSharing` consent, the
`FailedDeliveryRetry` workflow and the `AssignmentRule` logic.

Use it from a product that declares `actor Customer`,
`actor Courier` and `actor Dispatcher`:

```text
use tracking
```

Then reference `BookParcel` / `ConfirmDelivered` in journeys.
Couriers handle no money in this fragment; pair with
`use payments` to charge the delivery fee.
