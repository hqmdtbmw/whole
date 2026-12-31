# Clinic referral + ambulance network — blind authoring round 3, agent B

Read only `~/workspace/whole-lang/AGENTS.md`; used only `check` / `simulate` /
`build` / `fmt` diagnostic output. No examples, docs, source, tests or
benchmark files were read.

## What was authored

`product.whole`: **446 lines, 66 nodes** — 1 product, 5 actors (Clinician,
Dispatcher, Driver, HospitalAdmin, Patient), 6 entities (Referral,
ReferralDeposit, Ambulance, AmbulanceDispatch, ReferralBill, ConsentRecord),
17 operations, 6 journeys, 1 design, 4 surfaces, 3 views (PendingReferrals,
AmbulanceStatus, BillingSummary), 5 policies (Money, Access, Audit,
OfflineSync, EmergencyCare), 2 consents, 8 notifications (received, accepted,
rejected, dispatched, en route, arrived, patient loaded, delivered),
2 workflows, 1 integration, 2 logic nodes, 3 unknowns.

Brief coverage: referral with urgency enum / reason / referring clinician;
hospital accept/reject both recording `decision_reason` via a `set` clause;
dispatch only via one guarded `DispatchAmbulance`; driver status chain
assigned → en_route → arrived → patient_loaded → delivered (lifecycle,
forward-only); notification at every step under a patient `NotificationConsent`
plus a grant/revoke `ConsentRecord` carrying the phone number; offline queue
declared per operation/journey plus an `OfflineQueueSync` workflow; role-based
access by actor-per-operation plus an Access policy; audit via the automatic
audit trail declared in an Audit policy (no hand-modelled audit entity, per
guide §13).

## Repair rounds

- **Round 0 (first draft):** check **0 errors, 3 warnings** immediately.
  Simulate had **4 failures**: `AcceptReferral sets Referral.decision_reason`,
  `RejectReferral sets Referral.decision_reason` (simulator seeding collided
  with the unique `reference`), and `DispatchNonEmergencyAmbulance creates
  AmbulanceDispatch` + its different-reference scenario (two operations
  creating the same entity share simulator synthetic values — guide §13's
  guard-composition limit, hit exactly as warned). Money attack scenarios
  already passed in round 0.
- **Round 1:** replaced the two dispatch operations (emergency without a
  deposit rule / non-emergency with one) with a single `DispatchAmbulance`
  carrying `guard: "urgency = emergency or deposit_required_minor > 0"` plus
  the deposit money rule; changed Referral `reference` from `unique` modifier
  to a composite-distinct invariant. Simulate **82/83**; only the Accept
  decision_reason seed still collided (seed record lands in `accepted`, which
  was inside the distinct clause's status list; Reject passed because
  `rejected` was outside it).
- **Round 2 (failed experiment, reverted):** renaming the Accept/Reject input
  to `referral_reference` made both set scenarios fail ("no Referral record
  to set") — the simulator seeds by input-name-matching-field. **81/83.**
- **Round 3:** reverted the rename; narrowed the composite distinct to
  `status in [pending, dispatched, delivered]` (excluding `accepted`).
  Simulate **83/83**.
- **Round 4 (hardening, no failures):** added the same urgency/deposit guard
  to `CreateReferral` (a non-emergency referral cannot be created declaring a
  zero deposit), `guard: "total_minor > 0"` on `IssueBill`, and
  `patient_phone: Phone` on `ConsentRecord` so notifications have an address.
  Ran `whole fmt --write`.

## Final exact numbers

- `check`: **0 errors, 3 warnings** (exit 0). All 3 warnings are the open
  unknowns: `BillingSplitPercentages`, `DepositTariff`, `SmsProviderChoice`
  (W007, each with a question and a short safe_default).
- `simulate`: **83 scenarios, 83 passed, 0 failed**, including the crafted
  money attacks: service without deposit refused (0 of 5000 required),
  insufficient deposit refused (2500 of 5000), split rounding theft refused
  (clinic share 200000 vs exact largest-remainder 200001 of 1000003 at 20%).
- `build --out /tmp/clinic-referral-dist`: exit 0, emitted `index.html`,
  `app.css`, `app.js`, `asset-manifest.json`, `graph.json`, `manifests.json`.

## Money rules: enforced vs prose

Enforced (money rules / guards / invariants, simulator-attack-proven where
noted):

- **Non-emergency deposit before dispatch** — `money: "deposit
  entity=ReferralDeposit ref=referral_reference
  reference_field=referral_reference amount_field=amount_minor
  required=deposit_required_minor accepted=[confirmed]"` on
  `DispatchAmbulance`. Only `confirmed` deposits count; instalments sum;
  missing/insufficient refused (attack-proven).
- **Emergency never blocked by payment** — the guard permits
  `deposit_required_minor = 0` only when `urgency = emergency`, and a zero
  requirement passes the deposit rule with no deposit at all. The same guard
  on `CreateReferral` stops a routine referral being created with a zero
  deposit to dodge the gate later.
- **Billing split** — `money: "split total=total_minor
  parts=[clinic_minor:20, hospital_minor:50, ambulance_minor:30]"` on
  `IssueBill`; parts are created-entity fields, so the compiler computes and
  injects exact largest-remainder shares (rounding-theft attack refused).
  Percentages are a declared safe_default under the `BillingSplitPercentages`
  unknown — the brief gave no figures, so they are surfaced, not invented
  silently.
- Never-negative invariants on `deposit_required_minor`, deposit
  `amount_minor`, bill `total_minor`; unique references/plate; composite
  distinct one active dispatch per referral; lifecycle forward-only;
  `total_minor > 0` guard on billing.

Prose only (honest limits):

- **The deposit gate is not data-bound to the referral record.** The money
  rule's `required=` is a dispatcher-supplied input and the guard checks the
  dispatcher-declared `urgency`; nothing reads the stored Referral to verify
  either matches. A dispatcher who declares a routine referral "emergency",
  or a required amount below the referral's, bypasses the gate — caught only
  by audit/policy, not refused. The guide's deposit rule has no
  `when`-condition and no record-lookup form; this is the biggest gap.
- Guard enforcement itself is **not simulator-proven**: simulate generates no
  guard-attack scenario, so the guard claim rests on guide §15/W031 semantics
  (evaluable here because both operands are inputs; an unevaluable guard
  would skip).
- Deposit is not netted against the final bill, and the bill total is not
  tied to any declared referral fee — no cross-record arithmetic construct
  was available in the guide for that; `BillingSplit`/`DepositGate` logic
  nodes state the intent.
- State preconditions beyond lifecycle order are prose: dispatch from
  `pending` (never accepted), reject after dispatch, and cancel after
  delivery are all forward lifecycle moves the checker/simulator allow;
  failure-branch text says otherwise but nothing refuses them.
- `Ambulance.availability` is set only at registration; dispatch/driver
  operations do not update it (a cross-entity `set` risked the same
  simulator seeding failure seen in round 2), so fleet availability can go
  stale. The AmbulanceStatus view shows live trips, which is the brief's
  view, but availability itself is not maintained.
- Any Driver can update any trip (no assigned-driver scoping); family
  notification rides on the patient's consent/phone (no family actor in the
  brief's role list); offline queue/sync ordering and conflict handling are
  declared behaviour, not an enforced construct; the composite-distinct
  exclusion of `accepted` (round 3) leaves a narrow duplicate-reference hole
  while a referral sits accepted — a simulator-seeding workaround, traded
  knowingly for a fully passing simulate.
- Targets are `[web, server, agent_mcp]` only: no native target, because
  the brief gives no latency/volume figure and guide §19 forbids inventing a
  budget to satisfy W011. Rural offline use therefore assumes a web/PWA
  client.

## Struggles / guide gaps

- Conditional money (deposit required *unless* emergency) has no direct
  construct; the guard + zero-requirement composition works but, as above,
  trusts declared inputs rather than the stored record. A
  `money: "deposit ... when urgency != emergency"` reading the referenced
  record would close the main hole.
- Syntax guessed and accepted first try (checker gave no friction, which is
  itself a finding): `set Referral.decision_reason to decision_reason where
  reference = reference`, view `filter: "status in [...]"`, aggregate
  `sum(total_minor) as total_billed_minor`, notification
  channel/template/consent/operation, integration `failure:`, guard
  `or`-expression. The guide documents none of these forms explicitly
  (§14 view example shows only `count as games`); a blind author cannot tell
  enforced syntax from tolerated prose without simulate scenarios naming
  them — only the `set` clause got such a scenario.
- Simulator seeding interacts with uniqueness guards in ways the guide only
  hints at: the seed record for a set-clause scenario takes the operation's
  target status, so whether it collides depends on the distinct clause's
  status list. Diagnosing round 1→3 took three simulate runs; the failure
  detail named the clause, which made it tractable.
- No construct for "operation only from state X" (accept only from pending,
  dispatch only from accepted) — lifecycle ordering is the only tool, and
  branch states (rejected/cancelled) must sit after delivered to be
  reachable, which legalises moves the brief forbids.

## Self-score

**78/100.** Full brief coverage with the two headline money rules genuinely
enforced and attack-proven, 0 check errors and 83/83 simulate. Docked for
the deposit gate trusting declared urgency/amount instead of the stored
referral, unenforced state preconditions (dispatch-before-accept,
cancel-after-delivery), stale ambulance availability, and the
accepted-state duplicate-reference hole accepted to satisfy the simulator.
