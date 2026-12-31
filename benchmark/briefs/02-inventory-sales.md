# Brief 02 — CornerStock: inventory and sales for a small shop

Build a complete, working product for a small retail shop (one location).
This exact brief text is given to every arm; only the toolchain appendix
differs (see `benchmark/PROTOCOL.md`).

## Outcome

The owner tracks stock and the cashier sells from one place, online or
offline, with every sale and payment audited and stock that never lies.

## Who uses it

- **Owner** — manages the catalogue, prices, stock and refunds.
- **Cashier** — sells items and takes payment.
- **Customer** — receives a receipt; sees only their own purchases.

## Must work end to end

1. Add and edit products (unique SKU, name, price, stock on hand).
2. Sell an item: stock decreases, an order/sale is recorded, and a
   receipt is produced. Selling more than is on the shelf must be
   refused with a useful alternative, never sell air.
3. Take payment for a sale; a failed payment keeps the sale honest and
   offers a retry or another method. A retried payment never charges
   twice.
4. Stock never goes below zero and a product's price/total is locked
   once a sale is placed. Low-stock and out-of-stock states are visible
   before they become a problem at the counter.
5. Archive/discontinue a product without breaking past sales history.
6. Money is auditable: every sale, payment and refund is recorded;
   refunds and price changes need the owner's authority.
7. Access is scoped: cashiers cannot do owner-only actions, customers
   see only their own purchases, and any agent acting for the owner
   (for example restocking) works under explicit, limited, revocable
   consent with a spending cap.
8. Every screen/state has an honest next step: empty catalogue, item
   out of stock, payment failure, and no network (sell now and
   reconcile, or refuse honestly — decide and say so in the product).
9. Design is decided, not defaulted: palette, type, voice and motion
   choices must be explicit, readable (contrast), and consistent across
   counter and owner surfaces. No generic template look.
10. Anything genuinely undecided (for example whether a supplier feed
    exists) is surfaced as an explicit open question with a safe
    default, never silently invented.

## Targets and non-goals

- Targets: web product plus a programmatic/agent interface to the same
  operations with the same permissions.
- Non-goals: marketplace, multi-branch, delivery logistics, native
  mobile apps.

## Deliverable

Per your toolchain appendix: either one `.whole` file that checks clean
and builds, or a conventional codebase that runs from documented
instructions and includes automated tests covering the journeys
above, including failure branches. Declare the product complete only when the journeys above
work, including their failure branches.
