# swiss 1.0.0

Verified Swiss pairing capability (Whole v0.7): the `SwissPairing`
algorithm declaration (contract: deterministic, no avoidable rematch,
score groups, bye rotation, every player paired or bye, colour
balance; complexity O(n^2)), the `Pairing` record it publishes
(composite distinct round+board) and `SwissStanding` (computed
`points = wins + draws * 0.5`).

Executable proof lives in `whole/query.py`: `swiss_pairings(players,
previous_opponents, byes)`, contract-checked by
`verify_swiss_contract` and `run_algorithm`. Simulator proof is in
`tests/test_v07_language.py`.

Use it from a product that declares `actor Arbiter`:

```text
use swiss
```

Then reference `PublishSwissPairing` in journeys. The host owns its
players/members and results; this module owns pairing publication and
standings records only.

Tournament completeness (Whole v0.8): `BracketMatch` and `PrizeShare`
records plus the `BracketTopology`, `TournamentTiebreaks` and
`PrizeSplit` logic declarations (deterministic, terminates, pure).
Executable proof lives in `whole/tournament.py` (seeded single/double
elimination with byes and advancement, Berger round robin, Buchholz /
cut-1 / Sonneborn-Berger / direct-encounter / wins standings, and
largest-remainder prize splitting in integer minor units), tested by
`tests/test_v08_tournament.py`. Declare a topology per tournament
section, e.g. `bracket: "single_elimination seeded"`,
`bracket: "double_elimination seeded bracket_reset=true"` or
`bracket: "round_robin unseeded legs=1"`.
