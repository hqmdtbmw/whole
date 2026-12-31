# Whole browser verification — measured evidence (v0.7 Lane 4)

Generated apps are driven, not just inspected: the full generated
page (markup + WholeUI components + app runtime script) is executed
and keyboard-navigated, with ARIA/focus assertions, for every valid
example in every skin. Implementation: `whole/browser_verify.py`;
tests: `tests/test_v07_browser.py`. Zero dependencies (Python stdlib
+ Node stdlib), local only, nothing downloaded or published.

## Environment probed (2026-12-31, this machine, check-only)

| Probe | Result |
|---|---|
| `node` | `/usr/bin/node`, v24.22.1 |
| `npm` | `npm`, 10.9.4; `npm ls` empty (global and project) |
| chromium / google-chrome / chromium-browser / chrome | **not installed** (no binary on PATH, none under `/usr/bin`) |
| firefox / firefox-esr | **not installed** |
| Playwright / Puppeteer / puppeteer-core / jsdom (Node `require.resolve`) | **none present**; no `~/.cache/ms-playwright`, no `~/.cache/puppeteer` |
| Python playwright / selenium | **not present** |

**There is no real headless browser in this environment, and none
was installed.** So the DOM-harness path below is what ran. The
real-browser path exists in code (below) but was **not exercised
here and must not be quoted as run**.

## What ran: stronger DOM harness (Node)

Each combo is built to a temp directory and read back, then the
actual emitted `index.html` is parsed in Python and executed under
Node with an improved DOM stub (`whole/browser_verify.py`): parsed
document tree, bubbling events with `preventDefault`/
`stopPropagation`, focus tracking (`focus`/`blur`/`focusin`/
`focusout`, focus history), sequential Tab/Shift+Tab order modelled
from tabindex + hidden subtrees, native button activation (Enter
clicks on keydown, Space on keyup, unless the component handled the
key), virtual timers (toast auto-dismiss, reset resync),
`localStorage`, `navigator.onLine`, console/`window.onerror`/
unhandled-rejection capture, and native `alert`/`confirm`/`prompt`
traps that fail the run if ever called.

Screen-reader-shaped assertions compute accessible name (aria-label
→ aria-labelledby → `label[for]` → wrapping label → alt → text →
title/placeholder), role (explicit, else a documented implicit-role
subset) and state (`aria-expanded/selected/checked/pressed/busy/
invalid/valuenow/valuetext/haspopup/modal/live`) from the live DOM
after each keyboard step — not from static markup.

22 checks per combo: skin marker, no native controls, script loads
with zero console errors, WholeUI API, accessible names on every
interactive element, ARIA references resolve + ids unique,
listbox/option + tablist/tab/tabpanel + menu/menuitem +
expanded/haspopup pairings, Tab order (named stops, no positive
tabindex, nothing focusable inside hidden subtrees), then per
component present: select (ArrowDown/Up, Home, End, typeahead,
Escape, Enter-choose, Tab-closes, `aria-expanded`/`aria-selected`,
change event, focus return, popover placement + return-home when
portalled), menu (arrows/Home/End/Escape/Enter-navigate), tabs
(roving tabindex, ArrowLeft/Right, Home/End, panel sync), modal
(`role=dialog`, `aria-modal`, name/description, focus trap Tab and
Shift+Tab wrap, Escape=false, Enter-on-confirm=true, focus return
to opener), datepicker (grid role/name, full-date day names,
`aria-pressed`, arrows ±1/±7 days, Home/End, PageUp/PageDown month,
Escape, Enter writes ISO value), timepicker (48 options, Home/End,
arrows, Escape, Enter, `aria-selected`), toggle (`role=switch`,
Space/Enter, `aria-checked` syncs hidden value), slider
(arrows/Shift+arrow/PageUp/PageDown/Home/End/clamp,
`aria-valuenow`/`aria-valuetext` sync), tooltip (focus shows,
`aria-describedby` wired, Escape/blur hide, no dangling reference),
table sort buttons + `aria-sort`, required-input `aria-invalid`
lifecycle, toast live region (`aria-live=polite`, `role=status`,
error `role=alert`, named dismiss, auto-dismiss), empty entity-form
submit smoke (inline message/toast, no console errors), and a final
zero-console-errors check. A component tree-shaken out of a product
is a **skip with reason**, never a pass.

Matrix: every valid example × every skin in `components.SKINS`
(read at runtime, not hardcoded — five skins at measurement:
editorial, soft, technical, brutalist, warm), skin swapped on the
design node only, plus a synthetic all-components product × every
skin so each component is exercised per skin even where examples
tree-shake it out. `examples/broken.whole` is reported skipped (no
design plan; fragmentary refusal fixture).

## Measured results (full run, ~24s wall)

35 combos, 770 checks: **655 passed, 0 failed, 115 skipped**
(coordinator re-run after the table-sort fix below; the lane's first
run was 620/35/115, every failure the same single defect). Zero
console errors on every combo.

| Example (× 5 skins) | Checks | Pass | Fail | Skip |
|---|---:|---:|---:|---:|
| barbershop.whole | 110 | 95 | 0 | 15 |
| clinic.whole | 110 | 95 | 0 | 15 |
| inventory.whole | 110 | 85 | 0 | 25 |
| logistics.whole | 110 | 90 | 0 | 20 |
| lvnchess.whole | 110 | 95 | 0 | 15 |
| school-fees.whole | 110 | 85 | 0 | 25 |
| synthetic all-components | 110 | 110 | 0 | 0 |

Per skin the totals are identical (154 checks, 131 pass, 0 fail,
23 skip each): behaviour is skin-independent and the harness drops
`<style>`, so this verifies the skin marker and component behaviour
per skin, **not** skin visuals (contrast/tap-target/slop remain
`whole visual` static evidence). Skips are tree-shaken components
(e.g. inventory has no tabs/datepicker/timepicker/toggle/slider).

## Defect found and fixed: table sort buttons never reached the user

`table_sort_buttons_and_aria_sort` fails on all 35 combos: no
`.w-sort` buttons exist in the rendered table. Mechanism, verified
in source: `WholeUI.init(document)` runs at the end of the component
bundle and `initTable` adds sort buttons to the static `<th>`s; the
app runtime then runs `renderAll()` → `renderEntity()`, which does
`headRow.textContent = ""` and recreates plain `<th>`s — wiping the
sort buttons before first paint completes. The v0.6 DOM-stub tests
hand-built their DOM and never tested table sort, so the
integration order was invisible. Fix belongs to generator/components
(outside this lane's ownership): re-run table init after
`renderAll()` (init is already idempotent per table via `wInit`, so
that guard needs revisiting), or stop rewriting the head row, or
render sort buttons in `renderEntity`. The test suite pins exactly
this failure as known and passes unchanged once fixed; `run()`
Coordinator fix (v0.7 integration): `initTable` is now idempotent
per header cell and `renderAll()` re-runs `WholeUI.init(document)`
after rendering, so sort buttons survive re-renders. Re-run:
655 passed, 0 failed; `whole browser-verify` exits 0.

## Real-browser path (code present, not run here)

When a Chromium/Chrome/Firefox binary is already installed,
`run()` additionally drives each page in it: temp copy with an
injected error collector + native-DOM driver (select open/Escape,
tabs ArrowRight, menu open, modal Escape + focus return, toast live
region), `--headless --dump-dom`, results parsed from the rendered
DOM. A browser failure is a failed check, never silently downgraded
to a harness pass. This path is untested in this environment
because no browser exists here; first run on a machine with one
should be treated as its verification.

## Integration point (coordinator wires CLI; cli.py untouched here)

```python
from whole.browser_verify import run, format_report
result = run()                                   # all examples x all skins
result = run(examples=["inventory.whole"], skins=["soft"])
print(format_report(result))
return 0 if result["passed"] else 1
```

`run(root=None, examples=None, skins=None, include_synthetic=True,
timeout=30, real_browser=True, workers=4)` returns a
JSON-serialisable dict `{method, environment, passed, totals,
combos: [{example, skin, source, components, passed, checks:
[{name, component, status, detail}], console_errors,
duration_ms}], skipped_examples, limits}`; `run_browser_verify` is
an alias. `python3 -m whole.browser_verify [--json] [example ...]`
works today without CLI wiring.

## Honest limits

- **The DOM harness is not a real browser and not a screen reader.**
  No layout, painting, hit-testing, scrolling, viewport-edge
  popover flipping as rendered, trusted input, browser
  accessibility tree, or NVDA/JAWS/VoiceOver/TalkBack behaviour is
  exercised. Focus and Tab order are modelled from the DOM, not
  observed from a browser.
- Accessible name/role/state use a documented subset of the
  accName/ARIA rules implemented in the harness; edge cases
  (name-from-content prohibitions, presentational children,
  `aria-owns`, shadow DOM) are not modelled.
- `getBoundingClientRect` is a fixed stub (200×44 at origin,
  1024×768 viewport): pointer geometry (slider drag, tooltip and
  popover placement coordinates) is only smoke-tested; placement
  *state* (`data-placement`, portal return-home) is asserted.
- Timers are virtual and deterministic; real-time animation,
  transition and debounce behaviour is not verified.
- `<style>` is dropped: skin visuals, focus-ring rendering,
  contrast and tap targets are not re-verified here (see
  `benchmark/SKINS.md` / `whole visual`).
- One keyboard path per component is driven (the documented ARIA
  pattern), not every permutation; pointer-only paths are
  click-smoke-tested where they share handlers.
