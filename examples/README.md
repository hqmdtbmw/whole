# Examples gallery

Every `.whole` file in this directory, what it proves, and the exact
commands to check and simulate it. Ten are complete products that
check with 0 errors; one (`broken.whole`) is a deliberate fragment the
checker must refuse — that refusal is the product working as designed.

Numbers below were measured with the CLI itself (`whole graph` for
node/operation counts, `whole check` for diagnostics, `whole
simulate` for scenarios) on 2026-12-31 against the 1.0.0-rc3 tree.
They are a snapshot, not a promise: re-run the commands to get
today's numbers. `tests/test_rc4_contributor.py` fails if an example
exists on disk but is missing from this index (or the reverse).

| Example | Nodes | Ops | Check | Simulate | What it proves |
|---|---:|---:|---|---|---|
| `barbershop.whole` | 15 | 3 | 0 errors, 3 warnings | 17/17 | The smallest whole product: booking + payment in one file, lowered to web UI, API spec, MCP tools, audit and simulation. Pay is covered by a PaymentConsent node (rc6 consent completeness, W046); its remaining warnings are instructive, not accidental: native targets without a budget (W011), low accent contrast (W013), and an open payment-provider unknown (W007). Start here to see honest diagnostics on a passing graph. |
| `broken.whole` | 7 | 2 | 8 errors, 1 warning, exit 1 | refused, exit 1 | The refusal path. A fragmentary HalfShop ("book haircuts maybe") is rejected with structured diagnostics, each naming the missing scope and the exact repair. If this ever checks clean, the compiler has stopped doing its job. |
| `clinic.whole` | 18 | 4 | 0 errors, 1 warning | 24/24 | Generic lowering on a non-commerce shape: patient registration and appointments, no money movement, consent and workflow nodes, and a TimeRange overlap invariant (no two confirmed appointments overlap for one doctor). The quickstart's worked example. Its one warning is the open reminder-channel unknown. |
| `crownry.whole` | 106 | 39 | 0 errors, 3 warnings | 185/185 | The scale proof: barber-training academy operations (8 actors, 16 entities, 7 journeys) authored from scope only. Typed/computed fields, composite invariants, conditional and set effects. Its 3 warnings are deliberate open unknowns with safe defaults. Measured in depth, including what the graph could not express, in `benchmark/CROWNRY-GAPS.md`. |
| `inventory.whole` | 19 | 4 | 0 errors, 1 warning | 22/22 | CornerShop stock and sales: entities with create/move/mark operations, consent, workflow and budget nodes alongside the core graph, every sale audited. TakePayment carries a justified cash_at_counter consent exemption (rc6, W046): payer present, locked total, no stored credential. |
| `logistics.whole` | 35 | 11 | 0 errors, 1 warning | 49/49 | ParcelDesk delivery: a multi-state delivery lifecycle, one-active-delivery and courier-capacity invariants, and offline-first behaviour for couriers recording handovers on the road. |
| `lvnchess.whole` | 77 | 23 | 0 errors, 3 warnings | 116/116 | Chess club and tournament operations (7 actors, 10 entities): entries, pairings, results, ratings, guardian mandates for juniors, spectator surfaces that must not leak private member data. The second real-product proof; its gaps are catalogued in `benchmark/LVNCHESS-GAPS.md`. Its 3 warnings are open unknowns (rating system, payment provider, pairing format) with safe defaults. |
| `farm-escrow.whole` | 32 | 11 | 0 errors, 1 warning | 77/77 | Produce escrow with enforced money rules (rc5, depth rc6): balanced escrow funding, deposit-before-dispatch, release only after confirmed delivery/arbitration, exact largest-remainder split, plus partial release capped by delivered proportion with per-order split percentages. Rebuilt from the round-2 farm-escrow brief, where those rules were prose; simulate runs the attack scenarios (early release, split rounding theft, missing deposit, over-proportion release). |
| `savings-circle.whole` | 22 | 7 | 0 errors, 1 warning | 48/48 | Rotating savings circle (ajo/esusu) with enforced money rules (rc5, depth rc6): payout rotation order (out-of-turn and repeat payouts refused, naming the next recipient), double-entry ledger balance in exact minor units, and contribution amount bound to stored circle terms (equals, W044). Rebuilt from the round-2 savings-circle brief. |
| `school-fees.whole` | 34 | 8 | 0 errors, 1 warning | 43/43 | Money under consent: term invoices paid in instalments under a parent-controlled mandate, typed Money fields, reminder and instalment workflows, and an explicit unknown for the payment provider instead of a guessed integration. |
| `tinyos.whole` | 34 | 10 | 0 errors, 0 warnings | 40/40 | The systems-edition proof: a tiny operating-system-shaped graph (task scheduling, file storage, permission grant/revoke, one serial device) using only existing constructs — `logic` nodes with `system_role:`, capability policies, ordinary operations. The only example with zero warnings. See `docs/SYSTEMS.md`; it is a shape and contracts proof, not a bootable kernel. |

## Run any of them

From the repository root (Python 3.10+, nothing to install):

```bash
python3 -m whole check examples/clinic.whole
python3 -m whole simulate examples/clinic.whole
python3 -m whole graph examples/clinic.whole        # the parsed graph as JSON
python3 -m whole build examples/clinic.whole --out /tmp/whole-clinic
```

Swap in any filename from the table. Expect `check` to exit 0 with
warnings listed for the ten complete products (warnings are open
decisions made visible, mostly W007 unknowns with safe defaults),
and to exit 1 for `broken.whole`. `simulate` prints one JSON object
per scenario; the table's fraction is passed/total.

New to the tree? `docs/QUICKSTART.md` walks one example end to end,
`docs/TUTORIAL.md` builds a product from an empty file, and
`benchmark/CROWNRY-GAPS.md` / `benchmark/LVNCHESS-GAPS.md` are the
honest record of what these graphs still cannot express.
