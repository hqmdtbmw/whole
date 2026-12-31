# Ajo Circle — blind authoring trial notes (Whole rc4 round 2, agent A)

Authored from `AGENTS.md` only. No examples, docs, source, tests or other
benchmark files were read. Only CLI diagnostic output was used.

## What was authored

`product.whole` (572 lines, 81 graph nodes): 1 product, 3 actors
(Member, Treasurer extends Member, FieldAgent), 10 entities (Circle,
Membership, Cycle, Contribution, OfflineCollection, Payout, Penalty,
SwapRequest, Dispute, Mandate), 30 operations, 8 journeys, 1 design
(skin `warm`, native_override), 3 surfaces, 3 views (MemberBalance,
ContributionHistory, NextPayout), 6 policies (Money, Access, Audit,
Penalty, OfflineSync, Rotation), 3 consent mandates, 4 workflows
(CyclePayout, LateContribution, OfflineSyncFlow, SwapFlow), 2 logic
nodes, 1 budget, 6 unknowns.

Brief coverage: fixed contribution + cycle length on Circle; rotation
payout by payout_position; treasurer records contributions;
field-agent offline cash with unique receipt codes, sync, then
treasurer confirmation before credit; late/missed -> declared penalty
once, payout can delay; swap needs requester + counterpart consent +
treasurer application; disputes raised by members, resolved by
treasurer with written resolution; member balance (computed
credits - debits), history and next payout views; money movement
under consent mandates with per-transaction/total limits, expiry and
revocation; audit policy (runtime audit is automatic per guide).

## Repair rounds: 6

Counting each check/simulate -> fix cycle after the first draft.
The first draft already had **0 errors**; no round was an
error-repair round except round 3, which I caused myself.

- Initial check: **0 errors, 7 warnings** (6x W007 open unknowns +
  1x W030). Initial simulate: **112/124 passed, 12 failed**.
- Round 1 (check): W030 component bundle. Dropped declared
  `components: [tabs, menu, tooltip]`; used components are detected
  anyway. -> 0 errors, 6 warnings (all justified unknowns).
- Round 2 (simulate): added prose uniqueness invariants beside the
  composite invariants on Circle/Cycle/Contribution/Payout, and tried
  initialising the ledger in the create effect
  (`create Membership with status active and credits 0 and debits 0`).
  -> simulate 116/124; remaining 8 failures all
  `Membership.credits/debits has no numeric value to increment (got None)`.
  The create-effect prose was silently ignored — no diagnostic.
- Round 3 (simulate, failed experiment): tried a default modifier
  `credits: Money nonneg default 0`. Checker: **8 errors**
  (6x W017, 2x W023). Reverted in round 4.
- Round 4 (simulate): reverted defaults; tried set-clauses inside
  JoinCircle (`create Membership...; set Membership.credits to 0; ...`).
  -> check 0/6, simulate 121/126, 5 failed (JoinCircle set clauses +
  AssessPenalty repeat hitting its composite guard).
- Round 5 (simulate): added a dedicated `InitializeMembershipLedger`
  operation (treasurer sets credits/debits to 0 where id = membership)
  and a prose uniqueness invariant on Penalty.
  -> check 0 errors / 6 warnings, simulate **129/129**.
- Round 6 (self-review, no diagnostic): several entity fields were
  never set by any operation input (Cycle.pooled_amount,
  Contribution.circle/recorded_on, Penalty.assessed_on,
  Membership.joined_on, Payout.paid_on, OfflineCollection.synced_on,
  Circle.next_payout_on). Added inputs/set-clauses; ReleasePayout now
  also moves Cycle to paid_out. Checker had flagged none of these.
  -> check 0/6, simulate **131/131**.

Plus `whole fmt --write` once (file was "not formatted"), re-verified
check/simulate unchanged after it and after round 6.

## Final numbers

- `check`: **0 errors, 6 warnings**, all W007 open unknowns with
  safe_defaults: PaymentProvider, MandateLimitDefaults,
  PayoutDelayRule, PenaltyCap, MemberExitAfterPayout,
  IdentityVerification. No figures were invented for mandate limits
  or penalty caps; limits are declared per circle / per member.
- `simulate`: **131/131 scenarios passed, 0 failed** (exit 0).
- `visual`: passed, slop_score 0, ink/background contrast 16.56,
  accent/background 6.75, skin warm, native_override true.
- `build`: succeeded, 81 graph nodes, 273640 bytes (45169 gzip),
  emitted index.html, app.css, app.js, manifests.json, graph.json,
  asset-manifest.json. Build output was deleted afterwards so the
  trial directory holds only product.whole + NOTES.md.

## Where the guide / diagnostics confused me, or the language could not express it

1. **No default/initial field values (biggest gap).** A ledger field
   that starts at zero cannot be declared. Simulate said, 8 times:
   `"Membership.credits is now None; Membership.credits has no numeric value to increment (got None)"`.
   The guide documents no default syntax. `credits 0` inside a create
   effect was silently ignored. A guessed modifier produced the
   confusing W017: `"operation ConfirmContribution effect increments Membership.credits, which is not a declared field of Membership"` with repair listing
   `'credits: Money nonneg default 0'` as if it were a field name —
   the parser mangled the field instead of reporting an unknown
   modifier (W016 exists for that). Set-clauses in the creating
   operation failed simulate with `"no Membership record to set credits"`,
   despite multi-clause effects being described as atomic. Workaround
   shipped: an extra treasurer operation `InitializeMembershipLedger`
   that a real product would not need as a separate step, and which
   prose alone prevents from resetting a live balance.
2. **Simulator does not recognise composite/unique-field guards as
   uniqueness.** First simulate failed repeats with the
   self-contradictory: `"entity invariant declares no uniqueness/non-overlap, so repeats are legitimate; Circle.name 'name-1' already exists (name is unique)"`
   (same shape for Cycle, Contribution, Payout, later Penalty).
   Section 14 says prefer composite invariants, but the simulator
   only recognised the prose phrasing (`"receipt_code is unique..."` on
   OfflineCollection worked first time). I had to duplicate every
   composite guard as a prose "unique" invariant. The guide never
   says both are needed.
3. **W030 vs the components advice.** Section 12 invites opting
   components in; doing so warned:
   `"component bundle is 37717 bytes (css 8066 + js 29651), over the 32768-byte default component budget by 4949 bytes; largest: datepicker 7957, select 6449, modal 2854"`.
   The largest components were auto-detected, not the ones I declared,
   and the guide gives no per-component costs to budget with. The
   repair text itself was clear and dropping the declaration fixed it.
4. **Core rules are prose, not enforced.** `guard:` and conditional
   effects are named in section 15 with no worked example of the
   expression language (what names are in scope? comparisons against
   another entity's field?), so I did not risk them. Result: "release
   payout only when all contributions are confirmed", "swap only
   future positions", "exit only if payout not yet received",
   "movement within mandate limits" live in failure/policy/logic
   prose. Logic nodes are prose input/output; the only documented
   algorithm implementations are swiss/tournament, so rotation
   recipient selection is not executable. A checker-clean graph
   therefore overstates how much is actually enforced.
5. **Bulk creation is impossible.** One create per operation means
   opening a cycle cannot generate an expected contribution per
   member. Modelled instead as Record -> Confirm, with late/missed
   as moves on the recorded row. "Expected but not yet recorded"
   members are invisible until the treasurer records them.
6. **Lifecycle is a single line, and unreachable states are not
   flagged.** Branching (declined/expired/cancelled after applied;
   waived vs confirmed vs reversed) must be flattened into one order
   where forward moves are legal, so e.g. SwapRequest
   applied -> declined is "legal". Many declared states are reached
   by no operation (Circle paused/dissolved, Payout
   awaiting_consent/approved/failed/cancelled, Penalty
   assessed/disputed, Dispute under_review/rejected/escalated,
   Mandate granted/expired, OfflineCollection recorded/rejected/
   duplicate, Membership invited/completed). Neither checker nor
   simulator complained. My lifecycle lists are partly aspirational.
7. **Unset fields are not flagged** (see round 6). Actor-implicit
   fields (Membership.member, Circle.created_by, Dispute.raised_by,
   Mandate.member, SwapRequest.requester,
   OfflineCollection.field_agent) are assumed filled from the actor;
   the guide never says so.
8. **Views cannot be member-scoped.** The view example shows only
   `filter: "status = confirmed"` style equality. MemberBalance /
   ContributionHistory / NextPayout therefore list everyone's
   records as far as the declaration says; "my balance" scoping is
   privacy prose. ContributionHistory has no filter at all (history
   must include late/missed) and that passed without comment.
9. **Kind list inconsistency.** Section 1 lists 13 kinds; sections
   14-15 use view/algorithm/notification/subscription/clock. Views
   worked. Notification and recurrence have field names only in
   prose (`channel/template/consent/operation`), no example, so I
   skipped payout reminders and cycle recurrence; workflow triggers
   are prose strings instead.
10. **Consent node vs Mandate entity duplication.** The guide does
    not say whether a `consent` node alone creates runtime mandate
    records, so I modelled both: consent nodes with rule-based
    limits plus a Mandate entity with Grant/Revoke operations.
    Nothing links the consent limit text to the Mandate amounts.
11. **Simulator weak spots.** ApplySwap "passed" with
    `"Membership.payout_position is now 1"` for both set clauses —
    identical synthetic values, so it never proved positions actually
    exchange. Repeat scenarios use identical synthetic values, which
    is what made correct guards look like failures in item 2.
12. **Money/currency/budget thinness.** Circle has no currency field
    (only Mandate.currency: Text); minor units are mentioned only in
    the consent example. The budget `200ms` is copied from the guide
    example — arbitrary for an offline-first product; sync-queue or
    storage budgets are not in the enforced metric vocabulary.
13. **Audit export is prose.** Audit is automatic per the guide, but
    there is no documented audit view/export declaration, so "export
    the circle audit trail" exists only in policy text.

## Honest self-score: 78/100

Full brief coverage with 0 errors, 131/131 simulate, visual and
build passing, unknowns declared instead of invented figures, and
offline/money/consent paths thought through per operation. Deducted
for: core money/rotation rules enforced only as prose (-8);
unreachable lifecycle states and flattened branching (-4);
member-scoping of views and privacy prose-only (-3); the
InitializeMembershipLedger workaround step (-2); no notifications
or recurrence (-2); actor-implicit/unset-field assumptions and
consent/Mandate duplication (-3). The graph is a complete,
checkable scope contract; it is not yet proof the generated product
enforces the cooperative's rules.
