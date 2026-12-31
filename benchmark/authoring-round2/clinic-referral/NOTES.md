# ReferralLink — blind authoring trial notes (Whole rc4 round 2, agent B)

Read only `~/workspace/whole-lang/AGENTS.md`. No examples, docs, source, tests,
or other benchmark files were read. Wrote only in this directory.

## What was authored

`product.whole` (546 lines, 81 graph nodes): 1 product, 6 actors
(CommunityHealthWorker, DistrictCoordinator, DistrictAdministrator extends
coordinator, AmbulanceDriver, HospitalClinician, FamilyMember), 9 entities
(Patient, Referral, Hospital, Ambulance, BedRequest, DispatchAssignment,
ConsentRecord, DepositPayment, Escalation), 22 operations, 8 journeys,
1 design (skin: soft, native_override, encrypt_storage, hex tokens),
5 surfaces, 1 view (TriageQueue), 5 policies (incl. Money), 2 consent nodes,
5 workflows (offline sync, escalation, cancellation-refund, bed confirmation,
trip notification), 2 integrations (mobile money, SMS), 3 logic nodes,
2 budgets, 2 notifications, 7 unknowns with safe defaults.
Targets: [android, web, server, agent_mcp]. Audit is automatic per AGENTS.md
§13, so no audit entity was hand-modelled.

Brief coverage: offline referral creation + sync, coordinator triage, bed
confirmation before assignment, driver accept/decline/pickup/arrival, hospital
receipt, family consent record + deposit (cash offline / mobile money) with
consent cap and system-cancellation refund, involved-actors-only privacy
(policy + `private` field modifiers), escalation workflow, notifications,
audit policy.

## Repair rounds

- **Round 1 (initial check): 0 errors, 8 warnings.** 7× W007 open unknowns
  (intended, see below) + 1× W030 component budget:
  > "component bundle is 40982 bytes (css 8023 + js 32959), over the
  > 32768-byte default component budget by 8214 bytes; largest: datepicker
  > 7957, select 6449, timepicker 4746"
  Repair applied: dropped declared `components: [menu, tabs]`.
- **Round 2 (check + simulate): check still 0 errors / 8 warnings** — W030
  persisted at 36229 bytes because datepicker/select/timepicker are
  auto-detected from Date/Time fields, not from my declared components.
  Simulate: **94/97 passed, 3 failed**, all guard-interaction repeats:
  > "RegisterHospital repeat allowed (no uniqueness invariant) … Hospital.name
  > 'name-1' already exists (name is unique)"
  > "RegisterAmbulance repeat allowed … Ambulance.registration
  > 'registration-1' already exists (registration is unique)"
  > "AssignAmbulance repeat allowed … DispatchAssignment referral
  > ['referral-3'] already exists (composite distinct clause …)"
  Repairs applied: added explicit prose uniqueness invariants alongside the
  `unique` modifiers / composite invariant (`"name is unique for each
  hospital"`, `"registration is unique for each ambulance"`, `"referral is
  unique among active assignments"`), and declared `component_budget: 40000`
  on the design (see gap 5 — this is raising a cap, not shrinking the bundle).
- **Round 3 (final, after `whole fmt --write`): check 0 errors, 7 warnings**
  (all W007 justified unknowns: MobileMoneyProvider, DepositTariffAmounts,
  EscalationWindow, HospitalNetwork, PatientIdentityMatching,
  LanguagesAndLiteracy, DataRetention — each with question + safe_default).
  **Simulate 97/97 passed, 0 failed** (exit 0).
  **Visual: passed, slop_score 0**, ink/background contrast 15.41,
  accent 6.16, smallest tap target 44px; 1 warning V003 off-grid spacing
  `[10.0]` in generated CSS (not author-controllable from the graph).
  **Build: succeeded** — `dist/` with index.html, app.css, app.js,
  manifests.json, graph.json, asset-manifest.json; 81 nodes, 270664 bytes
  (53953 gzip).

Total: **2 repair rounds** after the initial check (3 checks before fmt,
plus a final verification check/simulate/visual/build after fmt).

## Confusions / expressiveness gaps (honest)

1. **Kind list vs later sections.** §1 grammar lists 14 kinds; `view`,
   `notification`, `subscription`, `clock`, `algorithm` appear only in
   §14–15 prose. I guessed `view`/`notification` fields from those snippets;
   both were accepted first try, but `notification` has no recipient field in
   the guide, so `DriverOffer` carries `consent: FamilyNotificationConsent` —
   semantically wrong (driver is not the family) and the checker did not
   catch it. No syntax given for subscription/clock fields beyond names, so
   the escalation time window is workflow-trigger prose, not a clock node.
2. **Single-actor operations vs on-behalf-of.** Cash deposit is recorded
   offline *by the health worker* but paid *by the family*. One `actor:` per
   operation plus §13's "prefer one create operation per entity" forced
   `PayTransportDeposit` actor = FamilyMember with the health-worker recording
   relegated to offline prose. No delegation/on-behalf-of syntax in the guide.
3. **Cyclic lifecycles are unwalkable.** §11: forward moves and moves into
   terminal states are legal; backwards moves refused. Ambulance
   available→assigned→available, hospital accepting→full→accepting, referral
   assigned→triaged after a driver decline are all cycles. I therefore never
   move Ambulance/Hospital/Patient status in any operation — their lifecycles
   are declared but largely unwalked, and neither checker nor simulator flags
   unwalked lifecycle states.
4. **Time and enums avoided.** `requested_at`/`offered_at` are `Time` (no
   date) because `DateTime` appears in §15 but not in the W016 type list in
   §3; escalation-window arithmetic and consent expiry are prose. Urgency and
   payment method are free `Text` because `Enum[...]` is only shown for
   `result:` fields — a typo'd urgency compiles.
5. **W030 repair misleads.** "Drop declared-but-unused components" did not
   fix it; the weight is auto-detected datepicker/select/timepicker pulled in
   by typed Date/Time fields, which the guide never warns about. Declaring
   `component_budget: 40000` silences it by raising the cap — on low-end rural
   phones the 36 KB component bundle (270 KB total build) is a real cost I
   accepted rather than solved.
6. **Simulator contradicts itself on uniqueness.** Scenario text says "entity
   invariant declares no uniqueness/non-overlap, so repeats are legitimate"
   in the same breath as failing the repeat for a `unique` field / composite
   clause. Fix required redundant prose uniqueness invariants duplicating
   enforcement already declared two other ways.
7. **Privacy/safeguarding is mostly prose.** `private` modifiers exist, but
   "visible only to involved actors", "driver sees limited fields until
   pickup", "hospitals see summary only for routed referrals" have no
   per-actor field-visibility syntax; §13 admits privacy prose is not
   enforced. Likewise the consent cap (`ConsentRecord.max_amount`) is not
   enforceably linked to `PayTransportDeposit.amount`, partial deposits are
   unmodelled, and `RefundDeposit` jumps confirmed→refunded, skipping the
   declared `refund_pending` state that its own failure branch references —
   no operation moves a deposit into `refund_pending` or `confirmed`.
8. **Workflow compensation contradiction unchecked.** §11 says compensation
   operations actually run, so `EscalationWorkflow` compensation
   `[CancelReferral, RefundDeposit]` could auto-cancel and refund on
   escalation failure — directly contradicting my own Escalation policy
   ("escalation never cancels a referral by itself"). Checker sees no
   contradiction. Workflow steps also span actors (coordinator + hospital,
   driver + hospital) with no actor/condition syntax; triggers are prose.
9. **Guards not expressible from the guide.** `guard:` is mentioned in §15
   with no expression syntax or example, so I did not risk it: nothing
   enforces beds_available ≥ beds_requested (ConfirmBedAvailability *sets*
   beds_available from input instead of reserving/decrementing), ambulance
   actually available at assignment, or bed confirmed before AssignAmbulance
   (ordering lives only in the journey).
10. **Offline conflicts are prose only.** Two coordinators assigning, or a
    driver accepting offline after reassignment, are covered in
    failure/offline text; there is no version/conflict-resolution syntax in
    the guide. Notification templates have no variables, recipient, or
    language fields.
11. **Budget numbers are invented.** Native targets require a budget (W011),
    the brief gives no figures, and there is no unknown-for-budget pattern,
    so `operation latency 2000ms` and `operations per day 5000` are guesses
    dressed as decisions. The deposit tariff, by contrast, is an honest
    unknown per §13.

## Self-score: 76/100

- Brief coverage and graph completeness: strong — every brief element has a
  named node, journey branch, workflow, or policy; 0 errors, 97/97 simulate,
  build and visual pass, warnings are only justified unknowns.
- Deducted for semantic holes the checker cannot see: wrong notification
  consent (gap 1), unwalked cyclic lifecycles (3), prose-only privacy and
  consent-cap enforcement (7), workflow compensation contradicting policy
  (8), missing guards (9), invented budget numbers (11), and raising the
  component budget instead of shrinking the bundle (5).
- The language carried a fresh agent to a clean, building, simulating graph
  in 2 repair rounds from the guide alone; the remaining risk is exactly the
  prose-only layer, where the graph *reads* complete but is not enforced.
