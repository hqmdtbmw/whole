# Whole README demo GIF: storyboard, script, and generated asset

Status: local asset only. Nothing published. The GIF below was
generated with the Python standard library only (hand-drawn stroke
font frames plus a pure-Python GIF/LZW encoder in
`launch/make_launch_assets.py`). It is a synthetic terminal-card
animation, not a screen recording. Every command shown was run
against the rc4 tree on 31 Dec 2026 and the output lines are verified
summaries of real output, not verbatim JSON dumps. That distinction
is stated here and must stay true: if a number changes at rc5,
regenerate instead of editing the GIF by hand.

## Asset

- File: `launch/demo.gif`
- Size: 960 x 540 px, 18 frames, 194,941 bytes at rc4, loops forever
- sha256 at rc4:
  `d1ae291bc689ed82dff6747de69d247fe1986f68b7ef7bce7df112d866e5ea13`
- Loop length: 24.3 seconds. Title 1.9 s, each command scene 0.8 s
  (command only) plus 1.7 s (command and output), closing card 2.4 s.
- Suggested README placement, once Daniel approves publishing:
  `![Whole demo: a fragment is refused, a whole product checks,
  simulates, builds, and ejects](launch/demo.gif)` directly under the
  opening paragraph. Do not add it to README before that approval;
  this lane does not edit README.

## Scene by scene

All commands run from the repository root. Exit codes are the rc4
results observed when this storyboard was verified.

### Scene 0, title card (1.9 s)

- On screen: `Whole` wordmark, `THE PROGRAM IS THE WHOLE SYSTEM.`,
  node-graph motif.
- Caption strip: "The compiler refuses fragments."

### Scene 1, refusal (0.8 s + 1.7 s)

- Command: `python3 -m whole check examples/broken.whole`
- Verified: exit 1, `8 error(s), 1 warning(s)`, first diagnostic
  W001 product missing targets with repair "Add ['targets'] to
  product HalfShop."
- On screen output: the error count, W001 summary, repair summary,
  `exit 1 - refused, by design`.
- Caption: "A fragment does not compile."

### Scene 2, clean check (0.8 s + 1.7 s)

- Command: `python3 -m whole check examples/barbershop.whole`
- Verified: exit 0, `0 error(s), 4 warning(s)`. Warnings include the
  open PaymentProvider unknown and a money-without-consent warning.
- On screen output: `0 error(s), 4 warning(s)`, warnings named,
  open unknown stays visible. The warnings are shown, not hidden.
- Caption: "Whole scope, checked clean."

### Scene 3, simulate (0.8 s + 1.7 s)

- Command: `python3 -m whole simulate examples/barbershop.whole`
- Verified: exit 0, 17 scenarios, all passed (BENCHMARK.md records
  barbershop simulator 17/17; total across 10 products 603/603).
- On screen output: `17/17 scenarios passed`, empty/error/offline
  branches, double-booking refused.
- Caption: "Simulation before build."

### Scene 4, build (0.8 s + 1.7 s)

- Command:
  `python3 -m whole build examples/inventory.whole --out /tmp/whole-demo-build`
- Verified: exit 0, "Built /tmp/whole-demo-build/ (index.html,
  app.css, app.js, manifests.json, graph.json, asset-manifest.json)
  from 19 graph nodes; 88734 bytes (22641 gzip), mode=external."
  Byte count is rc4-specific, so the GIF omits it.
- On screen output: built from 19 graph nodes, the file list.
- Caption: "One graph becomes the product."

### Scene 5, registry (0.8 s + 1.7 s)

- Command: `python3 -m whole registry-list`
- Verified: exit 0, 8 verified modules: booking, curriculum, fees,
  inventory, mentorship, payments, swiss, tracking.
  `python3 -m whole doctor` also reports 8/8 modules verified.
- On screen output: `8 verified modules` and the names.
- Caption: "Capabilities pass the gate first."

### Scene 6, visual check (0.8 s + 1.7 s)

- Command: `python3 -m whole visual examples/barbershop.whole`
- Verified: exit 0, `slop_score: 0`, `passed: true`, 1 warning
  (accent/background contrast 1.25:1). The warning is shown in the
  GIF, because hiding it would be the slop this command exists to
  catch.
- On screen output: slop score 0 passed, 1 contrast warning named.
- Caption: "Design defaults do not compile."

### Scene 7, eject (0.8 s + 1.7 s)

- Command:
  `python3 -m whole eject examples/barbershop.whole --out /tmp/whole-eject`
- Verified: exit 0, "Ejected Barbershop to /tmp/whole-eject/: 7
  files a human team can own." Files include README.md, domain.py,
  server.py, static assets, whole-graph.json.
- On screen output: ejected 7 files, no Whole dependency.
- Caption: "No lock-in. Eject any time."

### Scene 8, honest benchmark status (0.8 s + 1.7 s)

- Command: `python3 -m whole model-benchmark briefs`
- Verified: exit 0, three briefs listed (01-booking-deposit,
  02-inventory-sales, 03-school-fees-attendance), each with 22 hidden
  checklist items. Zero model runs have happened. The headline
  small-model claim is unproven, and the GIF says so on screen.
- On screen output: 3 briefs hidden checklists, headline claim
  UNPROVEN, zero model runs so far.
- Caption: "We publish the result win or lose."

### Scene 9, closing card (2.4 s)

- On screen: `Open source.` / `APACHE-2.0` /
  `github.com/hqmdtbmw/whole`.
- Caption: "Break it in public."

## Commands verified for this storyboard

Run from `~/workspace/whole-lang` on the rc4 tree, 31 Dec 2026:

| Command | Exit | Key output |
|---|---:|---|
| `python3 -m whole --version` | 0 | `whole 1.0.0-rc5` |
| `python3 -m whole check examples/broken.whole` | 1 | 8 errors, 1 warning, repairs attached |
| `python3 -m whole check examples/barbershop.whole` | 0 | 0 errors, 4 warnings |
| `python3 -m whole simulate examples/barbershop.whole` | 0 | 17 scenarios passed |
| `python3 -m whole build examples/inventory.whole --out /tmp/whole-demo-build` | 0 | built from 19 nodes |
| `python3 -m whole registry-list` | 0 | 8 verified modules |
| `python3 -m whole visual examples/barbershop.whole` | 0 | slop_score 0, passed, 1 warning |
| `python3 -m whole eject examples/barbershop.whole --out /tmp/whole-eject` | 0 | 7 files ejected |
| `python3 -m whole model-benchmark briefs` | 0 | 3 briefs, 22 hidden items each |
| `python3 -m whole doctor` | 0 | ok, 9 ok, 8/8 modules verified |

## Regenerate the GIF

1. Update `STATS` and any changed output lines in `SCENES` in
   `launch/make_launch_assets.py`. comments mark the slots.
2. Run `python3 launch/make_launch_assets.py` from the repo root.
3. Verify: `file launch/demo.gif` should report GIF 89a 960x540.
   The generator prints frame count, byte size, and loop length.
4. Watch the full loop once at README width before publishing.

## Recording a real terminal version instead (optional, later)

If Daniel prefers a real screen recording over the synthetic cards:

1. Use a clean clone, Python 3.11 or newer, terminal at 960 x 540 or
   larger, font size 18 or above, dark background, no personal paths
   or notifications on screen.
2. Run the eight commands above in order, pausing 1 to 2 seconds
   after each output. Pipe long JSON through `head -n 20` only if
   the truncation is visible on screen; never fake output.
3. Record with a tool already on the machine (for example OBS or
   `ffmpeg` x11grab on Linux). Nothing needs downloading for the
   storyboard itself.
4. Convert to GIF at 960 px wide, 10 fps or less, and keep it under
   2 MB so the README stays fast. Add the caption lines from this
   storyboard as burned-in text or as the alt text.
5. Keep scene 8. A demo that hides the unproven headline is not a
   Whole demo.

## Alt text for the GIF

> Animated terminal demo of Whole. A fragmentary example is refused
> with 8 errors and repairs. A complete barbershop product checks
> clean, simulates 17 of 17 scenarios, builds a web app from one
> graph, lists 8 verified registry modules, passes the design check
> with one named contrast warning, and ejects to 7 files with no
> Whole dependency. The final scene states the small-model headline
> claim is unproven with zero model runs so far.
