# mentorship 1.0.0

Mentorship and practical assessment capability, extracted from
`examples/crownry.whole` (barber-training operations) and generalised
to any supervised practice: `MentorPairing` (one active pairing per
trainee + mentor, sessions counted), `PracticalAssessment` (typed
verdict enum, optional evidence photo under trainee consent, pass and
retry recorded with the score set, appeal and second-assessor
resolution), and `Placement` (offer, accept, start, logged hours with
computed `hours_percent`, mentor-signed completion). Plus
`AssessmentIntegrity` and `PlacementConduct` policies,
`EvidencePhotoConsent` and `PlacementSharingConsent` consents,
`AssessmentAppeal` and `PlacementMatching` workflows, and the
`PlacementMatchingRule` logic.

Use it from a product that declares `actor Admin`,
`actor Instructor`, `actor Mentor` and `actor Trainee`:

```text
use mentorship
```

The host owns its trainee, host-shop and assessor records; this
module references them by code (`trainee_code`, `shop_code`,
`assessor_code`) and owns pairings, assessments and placements only.
It declares no curriculum and moves no money; pair it with
`curriculum` for modules, sessions and progress, and with `payments`
to charge fees.

Evidence is recorded in `manifest.json` at publish time by
`whole.registry.publish_local`: the fragment wrapped in the synthetic
registry host checks with 0 errors and every simulator scenario
passes, or publishing refuses. Verify any time with
`python3 -m whole registry-verify mentorship --registry registry`.
