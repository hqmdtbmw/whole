# inventory 1.0.0

Stock control extracted from `examples/inventory.whole` (CornerShop):
the `Product` catalogue (unique sku, stock never below zero), the
`Order` entity (total locked at placement), and `AddProduct` /
`SellItem` / `ArchiveProduct`. `SellItem` decrements
`Product.stock` by the sold quantity under the oversell guard
"stock covers the quantity" — it refuses with `OutOfStock` rather
than selling air. Also carries the `AgentRestock` consent, the
`WeeklyCount` workflow and the `MonthlyStock` budget.

Use it from a product that declares `actor Owner` and
`actor Cashier`:

```text
use inventory
```

Then reference `SellItem` / `AddProduct` in journeys. This module
moves no money itself; pair with `use payments` to charge for an
order (the example's `TakePayment` is superseded by payments' `Pay`
plus its `Money` policy).
