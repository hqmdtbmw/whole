# Whole scripted repair-loop trial

> **Scripted repair-loop evidence only: a deterministic template agent applied one repair per checker diagnostic. No models were run. This is NOT small-vs-frontier model results and does not test the headline benchmark claim in benchmark/PROTOCOL.md.**

Whole version: 0.4.0 · max rounds per case: 25

## Method

Deterministic scripted agent (whole/repair_loop.py): parse + check, repair the first error diagnostic with a template derived from its code/message (one diagnostic per round; a diagnostic bundling several missing fields inserts all of them), re-check, repeat up to 25 rounds. Field patches go through mcp_server.propose_patch, the same implementation behind whole_propose_patch. Warnings are reported, never chased. Success = 0 final errors and every simulate scenario passes. Starting points are hand-authored skeletons derived from benchmark briefs 01-03 plus examples/broken.whole; they are not model output.

## Aggregate

- Cases: 4 · succeeded (0 errors + simulate passes): 4 · stuck: 0
- Initial errors total: 53 · repair rounds total: 50 (min 8, max 16 per case)
- Diagnostic codes encountered: W001, W002, W003, W004, W005, W006, W007, W008, W009, W010, W011, W012, W013, W014, W015, W016, W017, W018, W019
- Final warnings left standing (reported, not chased): 6

## Per case

| Case | Initial errors | Rounds | Final errors | Simulate | Warnings left | Stuck |
|---|---:|---:|---:|---|---:|---|
| 01-booking-deposit-skeleton | 16 | 16 | 0 | 19/19 | 1 | no |
| 02-inventory-sales-skeleton | 15 | 12 | 0 | 22/22 | 2 | no |
| 03-school-fees-skeleton | 14 | 14 | 0 | 34/34 | 2 | no |
| examples-broken | 8 | 8 | 0 | 11/11 | 1 | no |

### 01-booking-deposit-skeleton

Brief: benchmark/briefs/01-booking-deposit.md

Derivation: Hand-authored fragment of brief 01: SlotBook actors/entities/operations named; targets, Booking lifecycle/invariant/privacy, BookSlot input/failure, journey branches, design decisions, surface design, consent operations/limits, workflow trigger/failure-path, integration purpose and the unknown's question stripped; Owner extends an undeclared Manager, PayDeposit amount typed Text against a Money field, surface references an undeclared OwnerDay journey, workflow steps an undeclared SendReminder.

Codes encountered (in repair order): W001, W002, W003, W006, W004, W005, W008, W009, W010, W014, W015, W017, W007

Warnings left standing:

- W007 unknown:PaymentProvider: open unknown PaymentProvider: What should PaymentProvider be at launch, and who decides? (placeholder: a human must replace this with the real question)

| Round | Errors before | First diagnostic | Repair applied |
|---:|---:|---|---|
| 1 | 16 | W001 product:SlotBook: product missing ['targets'] | product:SlotBook.targets := ['web', 'agent_mcp'] |
| 2 | 15 | W002 entity:Booking: entity Booking missing ['lifecycle', 'invariant', 'privacy'] | entity:Booking.lifecycle := ['active', 'completed', 'cancelled']; entity:Booking.invariant := 'every Booking record follows its declared lifecycle and is audited'; entity:Booking.privacy := 'visible only to actors with a declared need' |
| 3 | 14 | W003 operation:BookSlot: operation BookSlot missing ['input', 'failure'] | operation:BookSlot.input := ['customer: Text', 'practitioner: Text', 'slot: TimeRange', 'price: Money']; operation:BookSlot.failure := "BookSlotFailed: explain what happened, keep the user's work, offer a retry" |
| 4 | 13 | W006 operation:PayDeposit: operation PayDeposit moves money but no policy Money exists | append policy Money |
| 5 | 12 | W004 journey:Book: journey Book missing ['empty', 'error', 'offline'] branch(es) | journey:Book.empty := 'nothing here yet: say when to expect something and offer the next step'; journey:Book.error := "something failed: keep the user's work and offer a retry, never a dead end"; journey:Book.offline := 'show cached state honestly, queue changes and reconcile on reconnect' |
| 6 | 11 | W005 design:StudioDesign: design StudioDesign missing decisions ['type', 'voice', 'motion'] | design:StudioDesign.type := 'one strong grotesque for headlines, one readable sans for body; five sizes maximum'; design:StudioDesign.voice := 'direct and warm, no hype; every label says what happens next'; design:StudioDesign.motion := 'fast and physical; confirmation lands with weight, nothing floats or glows'; design:StudioDesign.background := '#FAF7EF'; design:StudioDesign.ink := '#1A1D16'; design:StudioDesign.accent := '#2E7D4F' |
| 7 | 10 | W005 surface:CustomerApp: surface CustomerApp missing ['design'] | surface:CustomerApp.design := 'StudioDesign' |
| 8 | 9 | W008 surface:CustomerApp: surface CustomerApp references unknown journey 'OwnerDay' | append complete journey OwnerDay |
| 9 | 8 | W009 consent:AgentBooking: consent AgentBooking missing ['operations/scope', 'limits/rule'] | consent:AgentBooking.operations := ['BookSlot']; consent:AgentBooking.limits := 'only within the declared scope and amount, revocable anytime by the granting actor (placeholder limits: a human must set the real cap)' |
| 10 | 7 | W010 workflow:DepositReminder: workflow DepositReminder missing ['trigger'] | workflow:DepositReminder.trigger := 'when the declared condition occurs' |
| 11 | 6 | W010 workflow:DepositReminder: workflow DepositReminder step 'SendReminder' is not a declared operation | append complete operation SendReminder |
| 12 | 5 | W010 workflow:DepositReminder: workflow DepositReminder declares no failure path (failure/retry/compensation) | declare failure/retry/compensation on workflow:DepositReminder |
| 13 | 4 | W014 actor:Owner: actor Owner extends undeclared actor 'Manager' | append actor Manager |
| 14 | 3 | W015 integration:Payments: integration Payments missing ['operations/purpose'] | integration:Payments.operations := ['sync_records']; integration:Payments.failure declared |
| 15 | 2 | W017 operation:PayDeposit: operation PayDeposit input amount: Text creates Deposit.amount: Money | retype input amount -> Money to match the created field |
| 16 | 1 | W007 unknown:PaymentProvider: unknown PaymentProvider missing ['question'] | unknown:PaymentProvider.question := 'What should PaymentProvider be at launch, and who decides? (placeholder: a human must replace this with the real question)' |

### 02-inventory-sales-skeleton

Brief: benchmark/briefs/02-inventory-sales.md

Derivation: Hand-authored fragment of brief 02: CornerStock catalogue/sale named; Order privacy, SellItem input/failure, journey offline branch, workflow failure path and budget limit stripped; duplicate actor Cashier, Product.stock typed Text under a never-negative invariant and a decrement, unknown field modifier 'indexed', consent covering undeclared RestockEverything, surface naming undeclared actor Manager, ink/background contrast ~1.16:1, no policy Money for TakePayment.

Codes encountered (in repair order): W008, W002, W003, W006, W004, W009, W010, W011, W012, W013, W016, W019

Warnings left standing:

- W015 logic:LowStockRule: logic LowStockRule missing ['output']
- W007 unknown:SupplierFeed: open unknown SupplierFeed: Does the supplier send a price list file, or is entry manual at launch?

| Round | Errors before | First diagnostic | Repair applied |
|---:|---:|---|---|
| 1 | 15 | W008 actor:Cashier: duplicate actor:Cashier | remove second actor:Cashier block |
| 2 | 14 | W002 entity:Order: entity Order missing ['privacy'] | entity:Order.privacy := 'visible only to actors with a declared need' |
| 3 | 13 | W003 operation:SellItem: operation SellItem missing ['input', 'failure'] | operation:SellItem.input := ['customer: Text', 'product: Product', 'quantity: Quantity', 'total: Money']; operation:SellItem.failure := "SellItemFailed: explain what happened, keep the user's work, offer a retry" |
| 4 | 12 | W006 operation:TakePayment: operation TakePayment moves money but no policy Money exists | append policy Money |
| 5 | 11 | W004 journey:Sell: journey Sell missing ['offline'] branch(es) | journey:Sell.offline := 'show cached state honestly, queue changes and reconcile on reconnect' |
| 6 | 10 | W009 consent:AgentRestock: consent AgentRestock operations references undeclared operation 'RestockEverything' | replace undeclared RestockEverything with existing operation AddProduct in consent:AgentRestock.operations |
| 7 | 9 | W010 workflow:WeeklyCount: workflow WeeklyCount declares no failure path (failure/retry/compensation) | declare failure/retry/compensation on workflow:WeeklyCount |
| 8 | 8 | W011 budget:MonthlyStock: budget MonthlyStock missing ['limit'] | budget:MonthlyStock.limit := '100 USD per month unless the accountable actor raises it (placeholder limit)' |
| 9 | 7 | W012 surface:CounterApp: surface CounterApp actors reference undeclared actor 'Manager' | append actor Manager |
| 10 | 6 | W013 design:ShopDesign: design ShopDesign ink/background contrast 1.16:1 is below 4.5:1 | set known-good tokens {'background': '#FAF7EF', 'ink': '#1A1D16', 'accent': '#2E7D4F'} on design:ShopDesign (diagnostic gives a ratio, not brand-appropriate values) |
| 11 | 5 | W016 entity:Product: entity Product name has unknown modifier 'indexed' | drop unknown modifier 'indexed' from entity:Product name |
| 12 | 4 | W019 entity:Product: entity Product field stock is Text but an invariant keeps it from going negative | retype entity:Product stock -> Quantity |

### 03-school-fees-skeleton

Brief: benchmark/briefs/03-school-fees-attendance.md

Derivation: Hand-authored fragment of brief 03: SchoolDesk pupils/fees/attendance named; targets, Pupil lifecycle/invariant/privacy, MarkAttendance failure, journey branches, design voice/motion, consent limits, budget limit and integration purpose stripped; CreateClassGroup creates undeclared ClassGroup, Receipt declares reference twice, FeeAccount uniqueness invariant names no declared field, surface references undeclared MarkRegister journey, workflow steps undeclared FlagAbsence, no policy Money for PayInstalment.

Codes encountered (in repair order): W001, W002, W006, W003, W004, W005, W008, W009, W010, W011, W012, W015, W018, W016

Warnings left standing:

- W010 workflow:AbsenceAlert: workflow AbsenceAlert missing ['retry', 'compensation']
- W007 unknown:PaymentChannel: open unknown PaymentChannel: Bank transfer, card, or cash recorded by the Bursar at launch?

| Round | Errors before | First diagnostic | Repair applied |
|---:|---:|---|---|
| 1 | 14 | W001 product:SchoolDesk: product missing ['targets'] | product:SchoolDesk.targets := ['web', 'agent_mcp'] |
| 2 | 13 | W002 entity:Pupil: entity Pupil missing ['lifecycle', 'invariant', 'privacy'] | entity:Pupil.lifecycle := ['active', 'completed', 'cancelled']; entity:Pupil.invariant := 'every Pupil record follows its declared lifecycle and is audited'; entity:Pupil.privacy := 'visible only to actors with a declared need' |
| 3 | 12 | W006 operation:PayInstalment: operation PayInstalment moves money but no policy Money exists | append policy Money |
| 4 | 11 | W003 operation:MarkAttendance: operation MarkAttendance missing ['failure'] | operation:MarkAttendance.failure := "MarkAttendanceFailed: explain what happened, keep the user's work, offer a retry" |
| 5 | 10 | W004 journey:PayFees: journey PayFees missing ['empty', 'error', 'offline'] branch(es) | journey:PayFees.empty := 'nothing here yet: say when to expect something and offer the next step'; journey:PayFees.error := "something failed: keep the user's work and offer a retry, never a dead end"; journey:PayFees.offline := 'show cached state honestly, queue changes and reconcile on reconnect' |
| 6 | 9 | W005 design:SchoolDesign: design SchoolDesign missing decisions ['voice', 'motion'] | design:SchoolDesign.voice := 'direct and warm, no hype; every label says what happens next'; design:SchoolDesign.motion := 'fast and physical; confirmation lands with weight, nothing floats or glows' |
| 7 | 8 | W008 surface:GuardianApp: surface GuardianApp references unknown journey 'MarkRegister' | append complete journey MarkRegister |
| 8 | 7 | W009 consent:ShareChildData: consent ShareChildData missing ['limits/rule'] | consent:ShareChildData.limits := 'only within the declared scope and amount, revocable anytime by the granting actor (placeholder limits: a human must set the real cap)' |
| 9 | 6 | W010 workflow:AbsenceAlert: workflow AbsenceAlert step 'FlagAbsence' is not a declared operation | append complete operation FlagAbsence |
| 10 | 5 | W011 budget:ReminderBudget: budget ReminderBudget missing ['limit'] | budget:ReminderBudget.limit := '100 USD per month unless the accountable actor raises it (placeholder limit)' |
| 11 | 4 | W012 operation:CreateClassGroup: operation CreateClassGroup effect creates undeclared entity 'ClassGroup' | append complete entity ClassGroup |
| 12 | 3 | W015 integration:ReminderChannel: integration ReminderChannel missing ['operations/purpose'] | integration:ReminderChannel.operations := ['sync_records']; integration:ReminderChannel.failure declared |
| 13 | 2 | W018 entity:FeeAccount: entity FeeAccount uniqueness invariant 'account reference is unique' names no declared field | add reference: Text unique to entity:FeeAccount so the uniqueness invariant names a field |
| 14 | 1 | W016 entity:Receipt: entity Receipt declares 'reference' twice | deduplicate entity:Receipt.fields (keep first reference) |

### examples-broken

Brief: (none)

Derivation: examples/broken.whole exactly as shipped in the repo (deliberately fragmentary HalfShop).

Codes encountered (in repair order): W001, W002, W003, W006, W004, W005, W008

Warnings left standing:

- W009 operation:Pay: operation Pay moves money but no consent node exists

| Round | Errors before | First diagnostic | Repair applied |
|---:|---:|---|---|
| 1 | 8 | W001 product:HalfShop: product missing ['targets'] | product:HalfShop.targets := ['web', 'agent_mcp'] |
| 2 | 7 | W002 entity:Booking: entity Booking missing ['lifecycle', 'invariant', 'privacy'] | entity:Booking.lifecycle := ['active', 'completed', 'cancelled']; entity:Booking.invariant := 'every Booking record follows its declared lifecycle and is audited'; entity:Booking.privacy := 'visible only to actors with a declared need' |
| 3 | 6 | W003 operation:BookHaircut: operation BookHaircut missing ['input', 'failure'] | operation:BookHaircut.input := ['customer: Text', 'slot: TimeRange']; operation:BookHaircut.failure := "BookHaircutFailed: explain what happened, keep the user's work, offer a retry" |
| 4 | 5 | W003 operation:Pay: operation Pay actor 'Ghost' is not declared | append actor Ghost (diagnostic's add-or-fix: scripted agent always adds) |
| 5 | 4 | W006 operation:Pay: operation Pay moves money but no policy Money exists | append policy Money |
| 6 | 3 | W004 journey:Book: journey Book missing ['empty', 'error', 'offline'] branch(es) | journey:Book.empty := 'nothing here yet: say when to expect something and offer the next step'; journey:Book.error := "something failed: keep the user's work and offer a retry, never a dead end"; journey:Book.offline := 'show cached state honestly, queue changes and reconcile on reconnect' |
| 7 | 2 | W005 surface:App: surface App missing ['design'] | surface:App.design := 'AppDesign' |
| 8 | 1 | W008 surface:App: surface App references unknown journey 'MissingJourney' | append complete journey MissingJourney |

## What this does and does not prove

- It proves the diagnostics are mechanically actionable: a deterministic template agent with no understanding reached 0 errors and a passing simulation from fragmentary starts, using only each diagnostic's code/message/repair.
- It does NOT prove a small model can do this (no model was run), does NOT test the headline claim, and does NOT prove the repaired products are correct: template repairs insert generic placeholders, so domain rules omitted from a skeleton (overlap, consent caps, real questions) are filled with filler the checker accepts. Clean is structural, not semantic.
- One repair can clear several diagnostics when they share a root cause: in the inventory case, retyping Product.stock from Text to Quantity cleared the final 4 errors at once (one W019 plus three W017s), so 15 initial errors took 12 rounds.
- Rounds per case exceed PROTOCOL.md's 10-round model allowance for the most fragmentary starts when repairing one diagnostic per round; see recommendations.

## Recommended AGENTS.md / diagnostic improvements

1. **Finding:** Bundled missing-field diagnostics are the loop's best feature: one W002/W004 naming every missing field repairs in one round. But a fragmentary start still needs more rounds than PROTOCOL.md's 10-round allowance if the agent fixes one diagnostic per round (see rounds per case).
   **Recommendation:** AGENTS.md section 4.6, add: 'Independent diagnostics on different nodes may be repaired in the same round; re-check after the batch. One diagnostic per round is the fallback when repairs interact.' Or raise the PROTOCOL repair allowance before any model run -- decide before run 1, not after.

2. **Finding:** Add-or-fix diagnostics (W003 undeclared actor, W008 unknown journey/design, W012/W014 undeclared references) give no way to choose: the scripted agent always adds the missing node, so a typo'd actor 'Ghost' becomes a real actor and an undeclared journey becomes a generic stub journey with invented branches.
   **Recommendation:** AGENTS.md section 8, add: 'Before adding a node for an undeclared reference, check the spelling against declared names and the brief: a near-miss is a typo to fix, not a node to create. A stub you create to satisfy a reference must be filled with the real scope in the same session, never left generic.'

3. **Finding:** Template repairs reach 0 errors with generic placeholders (audit-only invariant, placeholder consent limits, placeholder budget limit, generic unknown question, ProviderToConfirm). The checker cannot tell a real domain rule ('no two bookings overlap for one practitioner') from filler, so 'checks clean' overstates completeness.
   **Recommendation:** AGENTS.md section 4.6, add: 'A repair that inserts a placeholder (generic invariant, invented limit, invented question) is not done: replace it with the brief's actual rule, or record an unknown. Never present a placeholder-filled graph as complete.' Consider a checker warning for invariant/limits text containing 'placeholder'.

4. **Finding:** W013 contrast error reports the ratio but no target values; the scripted agent overwrote the whole token set with known-good colours, silently discarding the product's brand decision.
   **Recommendation:** Checker W013 repair, extend to: 'Darken ink or lighten background until the contrast ratio reaches at least 4.5:1 (e.g. ink #1A1D16 on background #FAF7EF is >12:1); keep the product's hue family -- do not replace the palette wholesale.'

5. **Finding:** W016 unknown type and W019 non-numeric field are repaired by guessing the type from the field name (amount -> Money, stock -> Quantity). The diagnostics list the vocabulary but do not say which type the field's role implies.
   **Recommendation:** AGENTS.md section 10, add: 'Type by role: money amounts (price, amount, balance, total) are Money; countable stock/quantity is Quantity; a never-negative invariant implies Quantity or Money. If the role is genuinely unclear, record an unknown instead of guessing.'

6. **Finding:** W018 uniqueness invariant naming no field: the scripted agent extracted the noun before 'is unique' and added that field. When no noun can be extracted it must rewrite the invariant, which changes the declared rule -- the diagnostic does not warn about that.
   **Recommendation:** Checker W018 repair, extend to: 'Name the field, e.g. invariant: "sku is unique", or mark it: sku: Text unique. If the invariant meant a field that does not exist yet, add the field; do not rewrite the invariant to name a different field.'

7. **Finding:** Warnings are correctly never chased (open unknowns, partial workflow resilience, logic without output, money without consent in broken.whole), but nothing in AGENTS.md tells an agent which warnings are acceptable to ship with versus fix-before-build.
   **Recommendation:** AGENTS.md section 3, add: 'Warnings do not block build, but classify each before shipping: open unknown = ask the human; money without consent / partial workflow failure path = fix now; design-token and coverage warnings = fix or explicitly accept with the human.'

8. **Finding:** An effect with two create clauses ('create Pupil ...; create ClassGroup ...') checks clean after repair but simulate reports the first create as failed ('record created with status active', passed=False): simulator try_execute overwrites created_rec per clause and the scenario checks membership in the first entity's store. Found while building this trial; reproduced in tests/test_repair_loop.py.
   **Recommendation:** Simulator: return the record created for the scenario's entity (or one scenario per create clause). Until multi-create is supported end to end, AGENTS.md section 10 add: 'One create per operation; additional clauses are mutations (increment/decrement/set/append) or move/mark.'

9. **Finding:** W000 syntax errors (other than an unclosed block) have no mechanical repair and stop the loop immediately; the diagnostic repair text is only 'Fix the syntax; one canonical form per construct.'
   **Recommendation:** Parser diagnostics: include the expected form for the specific failure, e.g. 'expected key: value inside entity Booking; fields are snake_case, one per line' and 'unknown construct X; valid: ...' already does this -- extend the same specificity to every ParseError.

## Reproduce

```bash
cd whole-lang
python3 -m whole.repair_loop   # rewrites benchmark/REPAIR-TRIAL.{json,md}
python3 -m unittest tests.test_repair_loop -v
```
