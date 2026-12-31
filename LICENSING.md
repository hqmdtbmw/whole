# Licensing — why Apache-2.0

Whole is prepared for release under the **Apache License, Version 2.0**
(see `LICENSE` and `NOTICE`). Copyright 2026 Daniel Innocent /
HeyTek Global Limited.

> **Status: publish-ready locally, not yet published.** Nothing in this
> repository has been pushed or released publicly at the time of
> writing. Until the first public release, Daniel can switch the
> licence freely — no contributor or user rights have attached yet.
> After a public Apache-2.0 release, that release stays Apache-2.0
> forever (the grant is irrevocable for copies already received),
> although future versions could be offered under different terms.

## The three candidates, honestly compared

| | MIT | Apache-2.0 | GPL (v3) |
|---|---|---|---|
| Use, modify, redistribute, sell | Yes | Yes | Yes, with conditions |
| Keep your changes / product closed-source | Yes | Yes | **No** — derivative works distributed to others must be GPL with source |
| Explicit patent grant from contributors | No (silent) | **Yes**, for claims necessarily infringed by their contributions | Yes, plus broader patent retaliation terms |
| Patent litigation retaliation (sue over the work, lose your patent licence) | No | Yes (§3) | Yes |
| Attribution / notice preservation | Keep copyright + licence notice | Keep licence, NOTICE file, mark changed files | Keep notices, provide source + licence |
| Trademark grant | Silent | Explicitly **none** (§6) | Explicitly none |
| Compatibility | Combines with almost anything, incl. GPL | Combines with GPLv3, not GPLv2-only | Copyleft: cannot combine into permissive/closed codebases |
| Length / legal review friction | Shortest; some companies still ask about patents | Longer, but the standard corporate-approved permissive licence | Longest; many companies ban or heavily review it |
| Adoption signal for a language/toolchain | Maximally permissive, minimal protection | Permissive **and** enterprise-safe | Protects openness, deters commercial embedding |

## Why Apache-2.0 for Whole

1. **Patent grant.** Whole is a language and compiler — exactly the
   kind of work where a contributor (or a company employing one)
   could later claim a patent over a language mechanism. Apache-2.0
   §3 grants every user a patent licence for claims necessarily
   infringed by each contribution, and terminates that grant for
   anyone who sues claiming the work infringes. MIT is silent on
   patents, which leaves that risk open and makes some adopters'
   legal teams hesitate.
2. **Adoption.** The goal is that any model, team, or company can
   build products with Whole, including closed commercial products.
   Apache-2.0 permits that outright, like MIT, so it costs no
   adoption — while GPL copyleft would forbid shipping a closed
   product built on a modified Whole and would scare off exactly
   the commercial users a language needs. (Note: code Whole
   *generates* for your product is your product; see below.)
3. **Trademark clarity.** §6 grants no trademark rights, so the
   Whole name (once final) stays Daniel's / HeyTek's to protect,
   even though the code is free. MIT is silent here too.
4. **Standard, reviewed text.** Apache-2.0 is the default permissive
   licence of large foundations and companies; procurement and
   legal review is a known quantity, unlike a bespoke licence.

GPL was rejected not on ideology but on fit: Whole wins by being
embedded everywhere, including inside proprietary products and agent
stacks. Copyleft would tax that embedding. If Daniel later wants a
copyleft or dual-licence strategy, that decision must happen
**before** the first public release, or apply only to future
versions (existing Apache-2.0 copies remain Apache-2.0).

## Generated output

Products you build with Whole are yours. The compiler/runtime code
copied into a generated app remains under Apache-2.0 (keep the
licence and NOTICE notices that ship with it); your `.whole` source,
your product logic, and your modifications to your own product are
not claimed by this licence. Apache-2.0 does not force your product
open.

## Contributions: inbound = outbound, no CLA yet

- Contributions are accepted under the same terms they are
  distributed: **inbound = outbound**. Per Apache-2.0 §5, anything
  intentionally submitted for inclusion is under Apache-2.0 unless
  the contributor explicitly states otherwise. There is **no
  Contributor Licence Agreement (CLA)** and no copyright assignment:
  contributors keep their copyright and licence their contribution
  under Apache-2.0. That keeps the barrier to a first PR at zero.
- **Recommendation: adopt the Developer Certificate of Origin
  (DCO)** before or at first public release. Each commit carries a
  `Signed-off-by: Name <email>` line (`git commit -s`) certifying
  the contributor has the right to submit the work under the
  project licence. It is lightweight (no legal paperwork, no
  assignment), widely understood (Linux kernel model), and creates
  a clean provenance record. A CLA should only be considered if a
  future dual-licensing/relicensing strategy genuinely requires
  relicensing rights — and it would need Daniel's explicit decision,
  because CLAs measurably reduce casual contributions.
- Registry modules (`registry/*/manifest.json`) currently declare
  `"license": "MIT"`. Before publishing, those manifests, the SBOM
  `licenseConcluded` values, `pyproject.toml`, and
  `editors/vscode/package.json` must be aligned to Apache-2.0 (or
  the modules deliberately kept MIT and documented as such — MIT
  code can be included in an Apache-2.0 work with its notice kept).
  See `OPEN-SOURCE-AUDIT.md`.

## Switching before publishing

Because nothing is public yet, Daniel can still choose MIT (simpler,
no patent grant), GPL (copyleft), dual licensing, or Apache-2.0 as
prepared here. The cost of switching rises sharply after the first
public release and after outside contributions land, so the final
licence, final name, and DCO decision belong on the publish
checklist in `OPEN-SOURCE-AUDIT.md` — decided once, before the repo
goes public.

*This document explains the project's licensing choice; it is not
legal advice. The licence text in `LICENSE` is the binding terms.*
