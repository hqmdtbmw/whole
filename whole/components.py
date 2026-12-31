"""Whole's own styling/component system: skins + components (v0.7).

Every UI element in a generated Whole Web app is styled and rendered by
Whole itself, not by the browser: dropdowns, modal/popup, date and time
pickers, tooltip, toast, menu, tabs, table, form inputs, toggle, slider,
scrollbar, focus rings and empty/error/loading states are Whole
components with Whole keyboard handling and ARIA semantics.

Authoring (on the ``design`` node)::

    design ShopDesign {
      palette: "..."  type: "..."  voice: "..."  motion: "..."
      skin: editorial
      components: [tabs, menu, tooltip]
      native_override: true
      time_step: 15
      component_budget: 32768
      background: "#EEE2B2"  ink: "#111212"  accent: "#F5C518"
      font: "Georgia, serif"
    }

- ``skin`` picks one of the built-in skins (editorial, soft,
  technical, brutalist, warm). Skins differ in shape language, type,
  spacing density and motion, not just colour.
- ``time_step`` sets the time picker minute step (one of 5, 10, 15,
  30, 60; default 30). ``component_budget`` optionally caps the
  emitted component CSS+JS bytes as a hard author-set limit (see
  ``budget_diagnostic``; without it a 32KiB warning threshold applies).
- Popover panels (select/menu/date/time listboxes and dialogs, and
  tooltips) render into a portal layer at the end of ``<body>`` and
  flip/shift at viewport edges, so no ancestor overflow or stacking
  context can clip them; they return to their field wrapper on close,
  preserving keyboard handling, ARIA wiring and focus return.
- ``components`` optionally opts extra components into the bundle
  (menu/tabs/tooltip/slider, or any component explicitly). Components
  the product actually uses are detected from the graph (enum/reference
  fields -> select, Date -> datepicker, Time/TimeRange -> timepicker,
  Boolean -> toggle, entities -> table, confirmations -> modal,
  messages -> toast, ...). Only used/declared components are emitted:
  an app that never uses a slider ships no slider CSS or JS.
- ``native_override: true`` is the guarantee mode: the generated output
  contains no browser-native select/alert/confirm/prompt/date/time
  rendering at all, scrollbars are styled by Whole, and
  ``whole visual`` fails the build (V012) if a native control slips in.
- Product design tokens (background/ink/accent/font) override the
  skin's tokens; the skin still owns shape, density, type fallback and
  motion.

A design node with none of skin/components/native_override keeps the
legacy markup and styling (the runtime's WholeUI hooks are inert
without a component bundle); the
checker warns when native_override/components appear without a skin
(the editorial skin is then the documented default).

Accessibility contract for every interactive component: full keyboard
operation (arrows/enter/escape/home/end where the pattern calls for
it), ARIA roles and states (listbox/option, dialog aria-modal,
aria-expanded/aria-haspopup, switch, slider, tab/tablist, menu),
focus trap + escape + focus return in the modal, and screen-reader
announcements for toasts (aria-live / role=alert).

Emitted CSS/JS is delimited per component with ``/*w:name*/`` /
``//w:name`` markers so the inventory and byte cost of any build can be
audited statically (see benchmark/SKINS.md). No box-shadow is used
anywhere: elevation is borders and ground contrast, which also keeps
the anti-slop score at 0. Component CSS declares no font-size (the
product type scale is untouched) and all spacing is on the 4px grid.
"""
import html
import re

from .parser import by_kind
from . import typed as _typed

# ------------------------------------------------------------------ skins

SKINS = {
    "editorial": {
        "label": "Editorial",
        "shape": "square corners, 2px ink rules, ruled sections, "
                 "uppercase letterspaced labels",
        "type": "serif display and body (Georgia)",
        "density": "roomy: 16px control padding, 48px controls",
        "motion": "160ms ease-out; things settle, nothing bounces",
        "tokens": {
            "background": "#FBF6E9", "ink": "#1C1917",
            "accent": "#9A3412", "font": "Georgia, 'Times New Roman', serif",
        },
        "vars": {
            "--w-radius": "0px", "--w-radius-lg": "0px",
            "--w-border": "2px", "--w-border-style": "solid",
            "--w-pad": "16px", "--w-pad-x": "16px", "--w-gap": "16px",
            "--w-control-h": "48px", "--w-cell-pad": "12px 16px",
            "--w-label-transform": "uppercase",
            "--w-label-spacing": "0.08em",
            "--w-heading-spacing": "-0.01em",
            "--w-motion": "160ms", "--w-ease": "ease-out",
            "--w-focus-width": "3px", "--w-focus-style": "solid",
        },
    },
    "soft": {
        "label": "Soft",
        "shape": "fully rounded pills and 28px panels, 2px borders, "
                 "sentence-case labels",
        "type": "humanist sans (Trebuchet MS / Verdana)",
        "density": "spacious: 20px padding, 52px controls, wide gaps",
        "motion": "240ms cubic-bezier(.2,.9,.3,1.2); a gentle overshoot",
        "tokens": {
            "background": "#FFF7ED", "ink": "#292524",
            "accent": "#0F766E",
            "font": "'Trebuchet MS', Verdana, Geneva, sans-serif",
        },
        "vars": {
            "--w-radius": "999px", "--w-radius-lg": "28px",
            "--w-border": "2px", "--w-border-style": "solid",
            "--w-pad": "20px", "--w-pad-x": "20px", "--w-gap": "20px",
            "--w-control-h": "52px", "--w-cell-pad": "12px 20px",
            "--w-label-transform": "none",
            "--w-label-spacing": "0",
            "--w-heading-spacing": "0",
            "--w-motion": "240ms",
            "--w-ease": "cubic-bezier(.2,.9,.3,1.2)",
            "--w-focus-width": "3px", "--w-focus-style": "solid",
        },
    },
    "technical": {
        "label": "Technical",
        "shape": "2px corners, 1px hairlines with dashed rules, "
                 "uppercase mono labels, tabular figures",
        "type": "monospace throughout (ui-monospace)",
        "density": "compact: 8px padding, 44px controls (tap floor), "
                   "tight gaps",
        "motion": "80ms linear; instant, mechanical, no easing theatre",
        "tokens": {
            "background": "#F4F4F5", "ink": "#18181B",
            "accent": "#1D4ED8",
            "font": "ui-monospace, 'SF Mono', Menlo, Consolas, monospace",
        },
        "vars": {
            "--w-radius": "2px", "--w-radius-lg": "2px",
            "--w-border": "1px", "--w-border-style": "solid",
            "--w-pad": "8px", "--w-pad-x": "12px", "--w-gap": "8px",
            "--w-control-h": "44px", "--w-cell-pad": "8px 12px",
            "--w-label-transform": "uppercase",
            "--w-label-spacing": "0.04em",
            "--w-heading-spacing": "0",
            "--w-motion": "80ms", "--w-ease": "linear",
            "--w-focus-width": "2px", "--w-focus-style": "dashed",
        },
    },
    "brutalist": {
        "label": "Brutalist",
        "shape": "hard square slabs, 4px ink borders, uppercase "
                 "headings, no rounding anywhere",
        "type": "typewriter monospace (Courier New)",
        "density": "dense blocks: 12px control padding, 48px controls, "
                   "tight 12px gaps",
        "motion": "0ms steps(1,end); no motion, state changes land "
                  "instantly",
        "tokens": {
            "background": "#FFFFFF", "ink": "#000000",
            "accent": "#0000FF",
            "font": "'Courier New', Courier, monospace",
        },
        "vars": {
            "--w-radius": "0px", "--w-radius-lg": "0px",
            "--w-border": "4px", "--w-border-style": "solid",
            "--w-pad": "12px", "--w-pad-x": "16px", "--w-gap": "12px",
            "--w-control-h": "48px", "--w-cell-pad": "12px 16px",
            "--w-label-transform": "uppercase",
            "--w-label-spacing": "0.16em",
            "--w-heading-spacing": "-0.02em",
            "--w-motion": "0ms", "--w-ease": "steps(1,end)",
            "--w-focus-width": "4px", "--w-focus-style": "solid",
        },
    },
    "warm": {
        "label": "Warm",
        "shape": "gently rounded 16px controls and 24px panels, 2px "
                 "borders, sentence-case labels",
        "type": "humanist serif (Palatino / Book Antiqua)",
        "density": "generous: 24px padding, 56px controls, wide gaps",
        "motion": "320ms cubic-bezier(.25,.8,.35,1); slow, gentle, "
                  "no overshoot",
        "tokens": {
            "background": "#FFF3E0", "ink": "#3E2723",
            "accent": "#9C4221",
            "font": "Palatino, 'Palatino Linotype', 'Book Antiqua', "
                    "Georgia, serif",
        },
        "vars": {
            "--w-radius": "16px", "--w-radius-lg": "24px",
            "--w-border": "2px", "--w-border-style": "solid",
            "--w-pad": "24px", "--w-pad-x": "24px", "--w-gap": "24px",
            "--w-control-h": "56px", "--w-cell-pad": "16px 24px",
            "--w-label-transform": "none",
            "--w-label-spacing": "0.01em",
            "--w-heading-spacing": "0.01em",
            "--w-motion": "320ms",
            "--w-ease": "cubic-bezier(.25,.8,.35,1)",
            "--w-focus-width": "3px", "--w-focus-style": "solid",
        },
    },
}
SKIN_ALIASES = {
    "soft_rounded": "soft", "soft-rounded": "soft", "rounded": "soft",
    "technical_mono": "technical", "technical-mono": "technical",
    "mono": "technical", "editorial_serif": "editorial",
    "brutal": "brutalist", "brutalist_mono": "brutalist",
    "brutalist-mono": "brutalist",
    "human": "warm", "warm_human": "warm", "warm-human": "warm",
}
# NOTE: "mono" stays an alias of technical (v0.6 authoring); the
# brutalist skin is reached as skin: brutalist (or brutal).
DEFAULT_SKIN = "editorial"

COMPONENTS = (
    "select", "modal", "datepicker", "timepicker", "tooltip", "toast",
    "menu", "tabs", "table", "input", "toggle", "slider", "scrollbar",
    "focus", "states",
)
COMPONENT_ALIASES = {
    "dropdown": "select", "popup": "modal", "dialog": "modal",
    "date": "datepicker", "date_picker": "datepicker",
    "time": "timepicker", "time_picker": "timepicker",
    "switch": "toggle", "range": "slider", "scrollbars": "scrollbar",
    "focus_ring": "focus", "focus_rings": "focus",
    "empty": "states", "error": "states", "loading": "states",
    "inputs": "input", "form": "input", "forms": "input",
}


def normalize_skin(name):
    """Canonical skin name or None."""
    if name is None:
        return None
    key = str(name).strip().lower()
    if key in SKINS:
        return key
    return SKIN_ALIASES.get(key)


def normalize_component(name):
    """Canonical component name or None."""
    if name is None:
        return None
    key = str(name).strip().lower()
    if key in COMPONENTS:
        return key
    return COMPONENT_ALIASES.get(key)


def _list(value):
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _truthy(value):
    return value is True or str(value).strip().lower() == "true"


def _falsy(value):
    return value is False or str(value).strip().lower() == "false"


# ------------------------------------------------------- time step/budget

TIME_STEPS = (5, 10, 15, 30, 60)
DEFAULT_TIME_STEP = 30
TIME_STEP_FIELDS = ("time_step", "timepicker_step", "time_step_minutes")
# Warning threshold for emitted component CSS+JS when the author has
# not declared component_budget. 32KiB: every v0.6 example bundle is
# far below it; only an everything-declared bundle crosses it.
DEFAULT_COMPONENT_BUDGET_BYTES = 32768


def normalize_time_step(value):
    """Canonical minute step (int in TIME_STEPS) or None.

    Accepts 15, "15", "15m", "15min", "15 minutes" (the parser hands
    design fields over as strings). Anything else is invalid, never
    silently rounded to a nearby step.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value in TIME_STEPS else None
    m = re.fullmatch(r"\s*(\d+)\s*(m|min|mins|minute|minutes)?\s*",
                     str(value).strip().lower())
    if not m:
        return None
    step = int(m.group(1))
    return step if step in TIME_STEPS else None


def declared_time_step(fields):
    """Raw declared time-step value from design fields, or None."""
    for key in TIME_STEP_FIELDS:
        if key in fields:
            return fields[key]
    return None


def time_step_error(fields):
    """Checker-facing validation: None if valid/absent, else message.

    Integration point: checker W021 (skin/component system) should
    raise an error with this message when it is not None; generation
    falls back to DEFAULT_TIME_STEP so an unchecked build still runs.
    """
    raw = declared_time_step(fields)
    if raw is None or normalize_time_step(raw) is not None:
        return None
    return (f"time_step {raw!r} is not a supported minute step; "
            f"use one of {', '.join(str(s) for s in TIME_STEPS)} "
            f"(default {DEFAULT_TIME_STEP})")


def normalize_component_budget(value):
    """Positive byte budget (int) or None. Accepts 20000 / "20000"."""
    if value is None or isinstance(value, bool):
        return None
    try:
        budget = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return budget if budget > 0 else None


def component_budget_error(fields):
    """Checker-facing validation for component_budget (W021)."""
    raw = fields.get("component_budget")
    if raw is None or normalize_component_budget(raw) is not None:
        return None
    return (f"component_budget {raw!r} is not a positive byte count; "
            f"write e.g. component_budget: "
            f"{DEFAULT_COMPONENT_BUDGET_BYTES}")


# ------------------------------------------------------------------- plan

def _field_kinds(graph):
    """(name, type_name) for every entity field and operation input."""
    entity_names = [e["name"] for e in by_kind(graph, "entity")]
    pairs = []
    for e in by_kind(graph, "entity"):
        types = _typed.field_types(e, entity_names)
        pairs += [(f, types.get(f)) for f in _typed.field_names(e)]
    for op in by_kind(graph, "operation"):
        types = _typed.input_types(op, entity_names)
        pairs += [(i, types.get(i)) for i in _typed.input_names(op)]
    return pairs


def used_components(graph, declared=(), native_override=False):
    """Components this product actually uses, from the graph alone.

    Core chrome (select for the actor picker and enum/reference fields,
    modal for confirmations, toast for messages, input, focus, states)
    is always used once the component system is active; the rest are
    field-driven or explicitly declared, and everything else is
    tree-shaken out of the bundle.
    """
    used = {"select", "modal", "toast", "input", "focus", "states"}
    if by_kind(graph, "entity"):
        used.add("table")
    entity_names = {e["name"].lower() for e in by_kind(graph, "entity")}
    for name, type_name in _field_kinds(graph):
        canon = _typed.canonical_type(type_name) if type_name else None
        low = name.lower()
        if canon in ("Date", "DateTime") or low == "day" or \
                low == "date" or low.endswith("_date") or \
                low.startswith("date_"):
            used.add("datepicker")
        if canon in ("Time", "TimeRange", "DateTime") or \
                low in ("time", "slot") or low.endswith("_time"):
            used.add("timepicker")
        if canon == "Boolean":
            used.add("toggle")
        if any(w in low for w in ("percent", "percentage", "volume",
                                  "brightness")):
            used.add("slider")
        if low in entity_names or low in ("status", "state"):
            used.add("select")
    if native_override:
        used.add("scrollbar")
    for name in declared:
        canon = normalize_component(name)
        if canon:
            used.add(canon)
    return used


def plan(graph):
    """Component plan for a graph, or None for legacy output.

    Active when the (first) design node declares skin, components or
    native_override. Unknown skins fall back to the default skin here;
    the checker is what refuses them (W021), generation never guesses
    silently in a checked build.
    """
    designs = by_kind(graph, "design")
    if not designs:
        return None
    fields = designs[0]["fields"]
    if not any(k in fields for k in ("skin", "components",
                                     "native_override", "time_step",
                                     "timepicker_step",
                                     "component_budget")):
        return None
    skin = normalize_skin(fields.get("skin")) or DEFAULT_SKIN
    declared = [str(c) for c in _list(fields.get("components"))]
    native = _truthy(fields.get("native_override"))
    return {
        "design": designs[0],
        "skin": skin,
        "skin_declared": fields.get("skin"),
        "declared": declared,
        "native_override": native,
        "used": used_components(graph, declared, native),
        "time_step": normalize_time_step(declared_time_step(fields))
                     or DEFAULT_TIME_STEP,
        "time_step_declared": declared_time_step(fields),
        "component_budget": normalize_component_budget(
            fields.get("component_budget")),
        "component_budget_declared": fields.get("component_budget"),
    }


# ----------------------------------------------------------------- tokens

_COLOR_RE = re.compile(r"^(#[0-9a-fA-F]{3,8}|[a-zA-Z]{3,20})$")
_FONT_RE = re.compile(r"^[\w\s,'\"-]+$")


def _luminance(hexv):
    h = hexv.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    try:
        rgb = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    except (ValueError, IndexError):
        return 0.0
    rgb = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
           for c in rgb]
    return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]


def contrast(a, b):
    la, lb = _luminance(a), _luminance(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def resolve_tokens(graph, tokens):
    """Product tokens override skin tokens; skin fills the gaps.

    ``tokens`` is the generator's token dict (with legacy defaults).
    A token the design node actually declares (and that is a valid
    colour/font) wins; anything missing or invalid falls back to the
    skin, never to a generic default. Legacy graphs (no plan) pass
    through untouched.
    """
    p = plan(graph)
    if p is None:
        return tokens
    skin_tokens = SKINS[p["skin"]]["tokens"]
    fields = p["design"]["fields"]
    out = dict(tokens)
    for key, field in (("bg", "background"), ("ink", "ink"),
                       ("accent", "accent")):
        declared = str(fields.get(field, "")).strip()
        out[key] = declared if _COLOR_RE.match(declared) \
            else skin_tokens[field]
    font = str(fields.get("font", "")).strip()
    out["font"] = font if _FONT_RE.match(font) else skin_tokens["font"]
    out["on_accent"] = out["ink"] \
        if contrast(out["ink"], out["accent"]) >= \
        contrast("#FFFFFF", out["accent"]) else "#FFFFFF"
    out["skin"] = p["skin"]
    return out


# -------------------------------------------------------------------- CSS

_SKIN_EXTRA_CSS = {
    'brutalist': """
h1,h2,h3{text-transform:uppercase}
label{font-weight:700}
section{border-color:var(--ink)}
.w-pop{padding:4px}
button:active{transform:translate(4px,4px)}
""",
    'warm': """
h1,h2,h3{font-weight:600}
.w-pop{padding:12px}
button:active{transform:translateY(2px)}
""",
}


def _skin_css(skin):
    vars_ = SKINS[skin]["vars"]
    root = ":root{" + "".join(f"{k}:{v};" for k, v in vars_.items()) + "}"
    return root + _SKIN_CSS.replace("__CONTROL_H__",
                                    vars_["--w-control-h"]) +         _SKIN_EXTRA_CSS.get(skin, "")


_SKIN_CSS = """
body{font-variant-numeric:tabular-nums}
h1,h2,h3{letter-spacing:var(--w-heading-spacing)}
section{background:#FFFFFF;background:color-mix(in srgb,var(--bg) 45%,white);
border-width:var(--w-border);border-style:var(--w-border-style);
border-radius:var(--w-radius-lg);padding:var(--w-pad)}
article{border-top-width:var(--w-border)}
label{text-transform:var(--w-label-transform);
letter-spacing:var(--w-label-spacing)}
nav a{border-width:var(--w-border);border-radius:var(--w-radius);
padding:var(--w-pad);min-height:44px;display:inline-flex;align-items:center}
button{border-width:var(--w-border);border-style:var(--w-border-style);
border-radius:var(--w-radius);padding:var(--w-pad);
min-height:__CONTROL_H__;
transition:background-color var(--w-motion) var(--w-ease),
transform var(--w-motion) var(--w-ease)}
button:active{transform:translateY(1px)}
button.small{padding:8px 16px;min-height:44px}
.w-field{position:relative;margin:0 0 var(--w-gap)}
.w-field label{margin:0 0 4px}
.w-pop{position:absolute;left:0;right:0;top:calc(100% + 4px);z-index:40;
background:#FFFFFF;background:color-mix(in srgb,var(--bg) 30%,white);
color:var(--ink);border:var(--w-border) var(--w-border-style) var(--ink);
border-radius:var(--w-radius-lg);padding:8px;margin:0;list-style:none;
max-height:288px;overflow:auto}
.w-portal{position:fixed;inset:0;z-index:65;pointer-events:none}
.w-portal>.w-pop{position:fixed;right:auto;pointer-events:auto}
[hidden]{display:none!important}
@media (prefers-reduced-motion:reduce){
*{transition:none!important;animation:none!important}}
"""


_CSS = {
    "select": """
.w-select-btn{width:100%;display:flex;justify-content:space-between;
align-items:center;gap:8px;background:#FFFFFF;color:var(--ink);
font:inherit;font-weight:600;text-align:left;cursor:pointer;margin:0}
.w-caret{flex:none}
.w-listbox .w-option{padding:12px 16px;min-height:44px;display:flex;
align-items:center;cursor:pointer;border-radius:var(--w-radius)}
.w-listbox .w-option[aria-selected="true"]{background:var(--accent);
color:var(--on-accent);font-weight:700}
.w-listbox .w-option:focus{outline:var(--w-focus-width)
var(--w-focus-style) var(--ink);outline-offset:-2px}
""",
    "modal": """
.w-modal-back{position:fixed;inset:0;z-index:70;
background:rgba(17,18,18,0.56);display:flex;align-items:center;
justify-content:center;padding:16px}
.w-modal{background:#FFFFFF;
background:color-mix(in srgb,var(--bg) 25%,white);color:var(--ink);
border:var(--w-border) var(--w-border-style) var(--ink);
border-radius:var(--w-radius-lg);padding:24px;max-width:480px;width:100%;
animation:w-in var(--w-motion) var(--w-ease)}
.w-modal h2{margin:0 0 8px}
.w-modal-actions{display:flex;gap:8px;justify-content:flex-end;
margin:16px 0 0;flex-wrap:wrap}
.w-modal-actions button{width:auto;margin:0}
.w-btn-quiet{background:#FFFFFF;color:var(--ink)}
@keyframes w-in{from{opacity:0;transform:translateY(8px)}
to{opacity:1;transform:none}}
""",
    "datepicker": """
.w-date-btn,.w-time-btn{width:100%;display:flex;
justify-content:space-between;align-items:center;gap:8px;
background:#FFFFFF;color:var(--ink);font:inherit;font-weight:600;
text-align:left;cursor:pointer;margin:0}
.w-date-pop{padding:12px}
.w-date-head{display:flex;justify-content:space-between;
align-items:center;gap:8px;margin:0 0 8px}
.w-date-head button{width:auto;margin:0;padding:8px 16px;min-height:44px;
background:#FFFFFF;color:var(--ink)}
.w-date-title{font-weight:800;text-transform:var(--w-label-transform);
letter-spacing:var(--w-label-spacing)}
.w-date-week,.w-date-grid{display:grid;grid-template-columns:repeat(7,1fr);
gap:4px}
.w-date-week span{text-align:center;padding:4px;font-weight:700}
.w-day{margin:0;padding:8px 4px;min-height:44px;background:#FFFFFF;
color:var(--ink);font:inherit;cursor:pointer}
.w-day[aria-pressed="true"]{background:var(--accent);
color:var(--on-accent);font-weight:800}
.w-day[aria-current="date"]{border-style:dashed}
.w-day-blank{padding:8px 4px}
.w-pair{display:grid;grid-template-columns:1fr 1fr;gap:8px}
""",
    "timepicker": """
.w-time-btn{width:100%;display:flex;justify-content:space-between;
align-items:center;gap:8px;background:#FFFFFF;color:var(--ink);
font:inherit;font-weight:600;text-align:left;cursor:pointer;margin:0}
.w-pair{display:grid;grid-template-columns:1fr 1fr;gap:8px}
""",
    "tooltip": """
.w-tooltip{position:fixed;z-index:80;max-width:280px;background:var(--ink);
color:var(--bg);border-radius:var(--w-radius);padding:8px 12px;
pointer-events:none;animation:w-in var(--w-motion) var(--w-ease)}
""",
    "toast": """
.w-toasts{position:fixed;right:16px;bottom:16px;z-index:60;display:grid;
gap:8px;max-width:360px;width:calc(100% - 32px)}
.w-toast{display:flex;justify-content:space-between;align-items:center;
gap:8px;background:var(--ink);color:var(--bg);
border:var(--w-border) var(--w-border-style) var(--ink);
border-radius:var(--w-radius-lg);padding:12px 16px;
animation:w-in var(--w-motion) var(--w-ease)}
.w-toast-error{background:#9C1C1C;color:#FFFFFF}
.w-toast-close{width:auto;margin:0;padding:8px 12px;min-height:44px;
background:transparent;color:inherit;border-color:currentColor}
""",
    "menu": """
.w-menu-wrap{position:relative;display:inline-block;margin:0 0 8px}
.w-menu-btn{width:auto;margin:0;background:#FFFFFF;color:var(--ink)}
.w-menu-pop{left:auto;right:0;min-width:240px}
.w-menu-item{display:flex;width:100%;align-items:center;gap:8px;margin:0;
padding:12px 16px;min-height:44px;background:transparent;color:var(--ink);
border:none;border-radius:var(--w-radius);font:inherit;font-weight:600;
text-align:left;cursor:pointer}
.w-menu-item:focus{outline:var(--w-focus-width) var(--w-focus-style)
var(--ink);outline-offset:-2px}
""",
    "tabs": """
.w-tablist{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 16px}
.w-tab{width:auto;margin:0;background:#FFFFFF;color:var(--ink);
font:inherit;font-weight:700;cursor:pointer}
.w-tab[aria-selected="true"]{background:var(--accent);
color:var(--on-accent)}
""",
    "table": """
.w-table-wrap{overflow-x:auto}
.w-table th{position:sticky;top:0;
background:color-mix(in srgb,var(--bg) 60%,white);
text-transform:var(--w-label-transform);
letter-spacing:var(--w-label-spacing);padding:var(--w-cell-pad)}
.w-table td{padding:var(--w-cell-pad)}
.w-table tbody tr:hover{outline:var(--w-border) var(--w-border-style)
var(--accent);outline-offset:-2px}
.w-sort{width:auto;margin:0;padding:8px;min-height:44px;background:none;
color:inherit;border:none;font:inherit;font-weight:800;cursor:pointer;
text-transform:inherit;letter-spacing:inherit}
""",
    "input": """
input,textarea{border-width:var(--w-border);
border-style:var(--w-border-style);border-radius:var(--w-radius);
padding:var(--w-pad);min-height:44px;font:inherit}
input[aria-invalid="true"],textarea[aria-invalid="true"]{
border-color:#9C1C1C;border-style:dashed}
input:disabled,textarea:disabled{opacity:0.55}
""",
    "toggle": """
.w-toggle{display:inline-flex;align-items:center;gap:12px;width:auto;
margin:0;background:#FFFFFF;color:var(--ink);font:inherit;font-weight:700;
cursor:pointer}
.w-toggle-track{flex:none;width:56px;height:32px;border:var(--w-border)
var(--w-border-style) var(--ink);border-radius:999px;background:#FFFFFF;
display:inline-flex;align-items:center;padding:0 4px}
.w-toggle-knob{width:20px;height:20px;border-radius:999px;
background:var(--ink);
transition:transform var(--w-motion) var(--w-ease)}
.w-toggle[aria-checked="true"] .w-toggle-track{background:var(--accent)}
.w-toggle[aria-checked="true"] .w-toggle-knob{
transform:translateX(24px);background:var(--on-accent)}
""",
    "slider": """
.w-slider{display:flex;align-items:center;gap:12px;min-height:44px;
padding:8px 0;cursor:pointer}
.w-slider-track{position:relative;flex:1;height:8px;background:#FFFFFF;
border:var(--w-border) var(--w-border-style) var(--ink);
border-radius:999px}
.w-slider-fill{position:absolute;left:0;top:0;bottom:0;
background:var(--accent);border-radius:999px}
.w-slider-thumb{position:absolute;top:50%;width:24px;height:24px;
border-radius:999px;background:#FFFFFF;
border:var(--w-border) var(--w-border-style) var(--ink);
transform:translate(-50%,-50%)}
.w-slider-value{font-weight:800;min-width:48px;text-align:right}
""",
    "scrollbar": """
html{scrollbar-width:thin;scrollbar-color:var(--accent) var(--bg)}
::-webkit-scrollbar{width:12px;height:12px}
::-webkit-scrollbar-track{background:var(--bg)}
::-webkit-scrollbar-thumb{background:var(--accent);
border:2px solid var(--bg);border-radius:999px}
.w-pop,.w-table-wrap,.scroll{scrollbar-width:thin;
scrollbar-color:var(--accent) transparent}
""",
    "focus": """
:focus-visible{outline:var(--w-focus-width) var(--w-focus-style)
var(--ink);outline-offset:2px}
.w-skip{position:absolute;left:16px;top:-64px;z-index:90;
background:var(--ink);color:var(--bg);padding:12px 16px;min-height:44px;
border-radius:var(--w-radius);font-weight:700}
.w-skip:focus{top:16px}
""",
    "states": """
.w-state{border:var(--w-border) dashed var(--ink);
border-radius:var(--w-radius-lg);padding:16px}
.w-empty{margin:12px 0}
.msg.w-state{border:none;padding:0}
.msg.error{color:#9C1C1C}
.w-loading{position:relative;opacity:0.75}
button.w-loading{pointer-events:none}
.w-spinner{display:inline-block;width:16px;height:16px;flex:none;
border:3px solid currentColor;border-top-color:transparent;
border-radius:999px;animation:w-spin 700ms linear infinite;
vertical-align:-4px;margin:0 8px 0 0}
@keyframes w-spin{to{transform:rotate(360deg)}}
@keyframes w-in{from{opacity:0;transform:translateY(8px)}
to{opacity:1;transform:none}}
""",
}


def css(p):
    """Skin base + tree-shaken component CSS, marker-delimited."""
    parts = [f"/*w:skin:{p['skin']}*/", _skin_css(p["skin"]),
             "/*/w:skin*/"]
    for name in COMPONENTS:
        if name in p["used"]:
            parts += [f"/*w:{name}*/", _CSS[name], f"/*/w:{name}*/"]
    return "\n".join(parts)


# --------------------------------------------------------------------- JS
# Written against a narrow DOM surface (querySelector(All) with single
# compound selectors, classList, dataset, addEventListener, focus) so
# the behaviour tests can drive it with a Node DOM stub.

_JS_HEAD = r"""
"use strict";
var WholeUI = (function () {
var doc = document;
var api = {};
var inits = [];
var resyncs = [];
var uid = 0;
function qsa(root, sel) {
  return Array.prototype.slice.call(root.querySelectorAll(sel));
}
function qs(root, sel) {
  return root.querySelector ? root.querySelector(sel) : null;
}
function on(el, ev, fn) { el.addEventListener(ev, fn); }
function make(tag, cls, text) {
  var el = doc.createElement(tag);
  if (cls) el.className = cls;
  if (text != null) el.textContent = text;
  return el;
}
function fire(el, name) {
  var ev;
  if (typeof Event === "function") ev = new Event(name, {bubbles: true});
  else ev = {type: name, bubbles: true};
  el.dispatchEvent(ev);
}
var openPops = [];
// ---- popover portal + viewport-edge flip/shift (v0.7): panels move
// into a fixed portal layer while open, return home on close ----
var portalEl = null;
function portal() {
  if (!portalEl || portalEl.parentNode !== doc.body) {
    portalEl = make("div", "w-portal");
    portalEl.setAttribute("data-w-portal", "");
    if (doc.body && doc.body.appendChild) doc.body.appendChild(portalEl);
  }
  return portalEl;
}
function viewport() {
  var de = doc.documentElement || {};
  return {
    width: (typeof window !== "undefined" && window.innerWidth) ||
      de.clientWidth || 1024,
    height: (typeof window !== "undefined" && window.innerHeight) ||
      de.clientHeight || 768
  };
}
// Pure placement: flip below/above when the preferred side cannot
// fit (else roomier side, height-capped), shift inside an 8px
// margin. align: stretch=at least trigger width, end=right-aligned.
function placeRect(trigger, size, view, align) {
  var gap = 4, margin = 8;
  var width = size.width || 0;
  if (align === "stretch")
    width = Math.max(width, trigger.width || 0);
  width = Math.min(width, Math.max(0, view.width - margin * 2));
  var left = align === "end"
    ? (trigger.right || 0) - width : (trigger.left || 0);
  left = Math.max(margin, Math.min(left, view.width - width - margin));
  var below = view.height - margin - ((trigger.bottom || 0) + gap);
  var above = (trigger.top || 0) - gap - margin;
  var height = size.height || 0;
  var flipped = below < height && (above >= height || above > below);
  var room = flipped ? above : below;
  var top = flipped
    ? (trigger.top || 0) - gap - Math.min(height, Math.max(room, 0))
    : (trigger.bottom || 0) + gap;
  top = Math.max(margin, top);
  return {left: Math.round(left), top: Math.round(top),
          width: Math.round(width),
          maxHeight: Math.max(0, Math.floor(room)),
          placement: flipped ? "above" : "below", flipped: flipped};
}
api.placeRect = placeRect;
function rectOf(el) {
  var r = (el && el.getBoundingClientRect)
    ? el.getBoundingClientRect() : {};
  var left = r.left || 0, top = r.top || 0;
  var width = r.width || 0, height = r.height || 0;
  return {left: left, top: top, width: width, height: height,
          right: r.right != null ? r.right : left + width,
          bottom: r.bottom != null ? r.bottom : top + height};
}
function placePop(pop, trigger, align) {
  if (!pop._wHome && pop.parentNode)
    pop._wHome = {parent: pop.parentNode, next: pop.nextSibling || null};
  var layer = portal();
  if (layer && pop.parentNode !== layer) layer.appendChild(pop);
  var placed = placeRect(rectOf(trigger), rectOf(pop), viewport(),
                         align);
  pop.style.left = placed.left + "px";
  pop.style.top = placed.top + "px";
  if (align === "stretch") pop.style.width = placed.width + "px";
  if (placed.maxHeight > 0)
    pop.style.maxHeight = placed.maxHeight + "px";
  pop.dataset.placement = placed.placement;
  return placed;
}
function unplacePop(pop) {
  var home = pop._wHome;
  if (home && home.parent && pop.parentNode !== home.parent) {
    if (home.next && home.next.parentNode === home.parent)
      home.parent.insertBefore(pop, home.next);
    else home.parent.appendChild(pop);
  }
  pop.style.left = ""; pop.style.top = "";
  pop.style.width = ""; pop.style.maxHeight = "";
}
api.portal = portal;
function registerPop(pop, trigger, close, align) {
  placePop(pop, trigger, align || "stretch");
  openPops.push({pop: pop, trigger: trigger, align: align || "stretch",
    close: function (returnFocus) {
      close(returnFocus);
      unplacePop(pop);
    }});
}
if (typeof window !== "undefined" && window.addEventListener) {
  ["resize", "scroll"].forEach(function (eventName) {
    window.addEventListener(eventName, function () {
      openPops.forEach(function (entry) {
        if (!entry.pop.hidden)
          placePop(entry.pop, entry.trigger, entry.align);
      });
    }, true);
  });
}
function closePops(except) {
  openPops.slice().forEach(function (entry) {
    if (entry.pop !== except) entry.close(false);
  });
  openPops = openPops.filter(function (entry) {
    return entry.pop === except;
  });
}
function inside(el, target) {
  var node = target;
  while (node) { if (node === el) return true; node = node.parentNode; }
  return false;
}
on(doc, "click", function (event) {
  var keep = null;
  openPops.forEach(function (entry) {
    if (inside(entry.pop, event.target) ||
        inside(entry.trigger, event.target)) keep = entry.pop;
  });
  closePops(keep);
});
api.closePops = closePops;
api.toast = function () {};
api.confirmDialog = function () { return Promise.resolve(true); };
api.setLoading = function () {};
api.markLoaded = function () {};
api.setRecordOptions = function () {};
api.init = function (root) {
  root = root || doc;
  inits.forEach(function (fn) { fn(root); });
  qsa(root, "form").forEach(function (form) {
    if (form.dataset.wReset) return;
    form.dataset.wReset = "1";
    on(form, "reset", function () {
      setTimeout(function () {
        resyncs.forEach(function (fn) { fn(root); });
      }, 0);
    });
  });
};
"""

_JS = {}

_JS["select"] = r"""
// ---- select: Whole dropdown (listbox pattern) ----
function selectOptions(wrap) {
  // The listbox lives in the portal while open; query it directly.
  return wrap._wList ? qsa(wrap._wList, ".w-option")
                     : qsa(wrap, ".w-option");
}
function selectSet(wrap, value, label, announce) {
  var btn = qs(wrap, ".w-select-btn");
  var hidden = qs(wrap, "[data-w-value]");
  var span = qs(wrap, ".w-select-value");
  if (hidden) hidden.value = value;
  btn.value = value;
  btn.dataset.value = value;
  if (span) span.textContent = label;
  selectOptions(wrap).forEach(function (opt) {
    opt.setAttribute("aria-selected",
      opt.dataset.value === value ? "true" : "false");
  });
  if (announce) {
    fire(btn, "change");
    if (hidden) fire(hidden, "change");
  }
}
function initSelect(root) {
  qsa(root, "[data-w-select]").forEach(function (wrap) {
    if (wrap.dataset.wInit) return;
    wrap.dataset.wInit = "1";
    var btn = qs(wrap, ".w-select-btn");
    var list = qs(wrap, ".w-listbox");
    wrap._wList = list;
    var hidden = qs(wrap, "[data-w-value]");
    var initial = hidden ? hidden.value : (btn.dataset.value || "");
    var match = selectOptions(wrap).filter(function (opt) {
      return opt.dataset.value === initial;
    })[0];
    if (match) selectSet(wrap, initial, match.textContent, false);
    else btn.value = initial;
    function isOpen() { return !list.hidden; }
    function open(focusLast) {
      closePops(list);
      list.hidden = false;
      btn.setAttribute("aria-expanded", "true");
      registerPop(list, btn, close);
      var opts = selectOptions(wrap);
      var current = opts.filter(function (opt) {
        return opt.getAttribute("aria-selected") === "true";
      })[0] || (focusLast ? opts[opts.length - 1] : opts[0]);
      if (current) current.focus();
    }
    function close(returnFocus) {
      if (list.hidden) return;
      list.hidden = true;
      btn.setAttribute("aria-expanded", "false");
      unplacePop(list);
      if (returnFocus) btn.focus();
    }
    function choose(opt) {
      selectSet(wrap, opt.dataset.value, opt.textContent, true);
      close(true);
    }
    on(btn, "click", function () { isOpen() ? close(true) : open(false); });
    on(btn, "keydown", function (event) {
      if (event.key === "ArrowDown" || event.key === "Enter" ||
          event.key === " ") {
        event.preventDefault(); open(false);
      } else if (event.key === "ArrowUp") {
        event.preventDefault(); open(true);
      } else if (event.key === "Escape" && isOpen()) {
        event.preventDefault(); close(true);
      }
    });
    on(list, "click", function (event) {
      var node = event.target;
      while (node && !(node.classList &&
             node.classList.contains("w-option"))) node = node.parentNode;
      if (node) choose(node);
    });
    on(list, "keydown", function (event) {
      var opts = selectOptions(wrap);
      var index = opts.indexOf(doc.activeElement);
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        var next = event.key === "ArrowDown" ? index + 1 : index - 1;
        opts[(next + opts.length) % opts.length].focus();
      } else if (event.key === "Home") {
        event.preventDefault(); if (opts[0]) opts[0].focus();
      } else if (event.key === "End") {
        event.preventDefault();
        if (opts.length) opts[opts.length - 1].focus();
      } else if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        if (index >= 0) choose(opts[index]);
      } else if (event.key === "Escape") {
        event.preventDefault(); close(true);
      } else if (event.key === "Tab") {
        close(false);
      } else if (event.key.length === 1) {
        var start = index + 1;
        for (var i = 0; i < opts.length; i++) {
          var opt = opts[(start + i) % opts.length];
          if (opt.textContent.toLowerCase()
              .indexOf(event.key.toLowerCase()) === 0) {
            opt.focus(); break;
          }
        }
      }
    });
  });
}
inits.push(initSelect);
resyncs.push(function (root) {
  qsa(root, "[data-w-select]").forEach(function (wrap) {
    var hidden = qs(wrap, "[data-w-value]");
    if (!hidden) return;
    var match = selectOptions(wrap).filter(function (opt) {
      return opt.dataset.value === hidden.value;
    })[0];
    if (match) selectSet(wrap, hidden.value, match.textContent, false);
  });
});
api.setRecordOptions = function (entity, rows, summaryFn) {
  qsa(doc, "[data-record-select]").forEach(function (wrap) {
    if (wrap.dataset.recordSelect !== entity.name) return;
    var list = wrap._wList || qs(wrap, ".w-listbox");
    var btn = qs(wrap, ".w-select-btn");
    var keep = btn.value || "";
    var placeholder = rows.length
      ? "Choose " + entity.name.toLowerCase() + "…"
      : "No " + entity.name.toLowerCase() +
        " records yet — add one first";
    list.textContent = "";
    var first = make("li", "w-option", placeholder);
    first.setAttribute("role", "option");
    first.dataset.value = "";
    first.setAttribute("aria-selected", keep ? "false" : "true");
    first.setAttribute("tabindex", "-1");
    list.appendChild(first);
    rows.forEach(function (rec) {
      var label = summaryFn(entity, rec) +
        (rec.status ? " (" + rec.status + ")" : "");
      var opt = make("li", "w-option", label);
      opt.setAttribute("role", "option");
      opt.dataset.value = rec._id;
      opt.setAttribute("aria-selected",
        rec._id === keep ? "true" : "false");
      opt.setAttribute("tabindex", "-1");
      list.appendChild(opt);
    });
    var stillThere = rows.some(function (rec) { return rec._id === keep; });
    if (keep && !stillThere) selectSet(wrap, "", placeholder, false);
    else if (!keep) selectSet(wrap, "", placeholder, false);
  });
};
"""

_JS["modal"] = r"""
// ---- modal: Whole dialog, focus trap, escape, focus return ----
api.confirmDialog = function (opts) {
  opts = opts || {};
  return new Promise(function (resolve) {
    var opener = doc.activeElement;
    uid += 1;
    var back = make("div", "w-modal-back");
    var dialog = make("div", "w-modal");
    dialog.setAttribute("role", "dialog");
    dialog.setAttribute("aria-modal", "true");
    dialog.setAttribute("aria-labelledby", "w-modal-title-" + uid);
    dialog.setAttribute("aria-describedby", "w-modal-body-" + uid);
    var title = make("h2", "", opts.title || "Are you sure?");
    title.id = "w-modal-title-" + uid;
    var body = make("p", "", opts.body || "");
    body.id = "w-modal-body-" + uid;
    var actions = make("div", "w-modal-actions");
    var cancel = make("button", "w-btn-quiet", opts.cancelLabel || "Cancel");
    cancel.type = "button";
    var confirm = make("button", "", opts.confirmLabel || "Confirm");
    confirm.type = "button";
    actions.appendChild(cancel);
    actions.appendChild(confirm);
    dialog.appendChild(title);
    dialog.appendChild(body);
    dialog.appendChild(actions);
    back.appendChild(dialog);
    doc.body.appendChild(back);
    var done = false;
    function finish(value) {
      if (done) return;
      done = true;
      if (back.parentNode) back.parentNode.removeChild(back);
      if (opener && opener.focus) opener.focus();
      resolve(value);
    }
    on(cancel, "click", function () { finish(false); });
    on(confirm, "click", function () { finish(true); });
    on(back, "click", function (event) {
      if (event.target === back) finish(false);
    });
    on(dialog, "keydown", function (event) {
      if (event.key === "Escape") {
        event.preventDefault(); finish(false);
      } else if (event.key === "Tab") {
        var focusables = [cancel, confirm];
        var index = focusables.indexOf(doc.activeElement);
        event.preventDefault();
        var next = event.shiftKey ? index - 1 : index + 1;
        focusables[(next + focusables.length) % focusables.length].focus();
      }
    });
    cancel.focus();
  });
};
"""

_JS["datepicker"] = r"""
// ---- datepicker: Whole calendar dialog ----
var W_MONTHS = ["January", "February", "March", "April", "May", "June",
  "July", "August", "September", "October", "November", "December"];
function wIso(year, month, day) {
  function pad(n) { return (n < 10 ? "0" : "") + n; }
  return year + "-" + pad(month + 1) + "-" + pad(day);
}
function wParseIso(value) {
  var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value || "");
  return m ? {year: +m[1], month: +m[2] - 1, day: +m[3]} : null;
}
function initDatepicker(root) {
  qsa(root, "[data-w-datepicker]").forEach(function (wrap) {
    if (wrap.dataset.wInit) return;
    wrap.dataset.wInit = "1";
    var btn = qs(wrap, ".w-date-btn");
    var pop = qs(wrap, ".w-date-pop");
    var hidden = qs(wrap, "[data-w-value]");
    var label = qs(wrap, ".w-date-value");
    var today = new Date();
    var view = wParseIso(hidden.value) ||
      {year: today.getFullYear(), month: today.getMonth(),
       day: today.getDate()};
    function showLabel() {
      var parsed = wParseIso(hidden.value);
      label.textContent = parsed
        ? parsed.day + " " + W_MONTHS[parsed.month] + " " + parsed.year
        : (wrap.dataset.placeholder || "Choose date");
    }
    showLabel();
    function render(focusDay) {
      pop.textContent = "";
      var head = make("div", "w-date-head");
      var prev = make("button", "", "‹");
      prev.type = "button";
      prev.setAttribute("aria-label", "Previous month");
      var title = make("span", "w-date-title",
        W_MONTHS[view.month] + " " + view.year);
      title.setAttribute("aria-live", "polite");
      var next = make("button", "", "›");
      next.type = "button";
      next.setAttribute("aria-label", "Next month");
      head.appendChild(prev); head.appendChild(title);
      head.appendChild(next);
      pop.appendChild(head);
      var week = make("div", "w-date-week");
      ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"].forEach(function (d) {
        week.appendChild(make("span", "", d));
      });
      week.setAttribute("aria-hidden", "true");
      pop.appendChild(week);
      var grid = make("div", "w-date-grid");
      grid.setAttribute("role", "grid");
      grid.setAttribute("aria-label",
        W_MONTHS[view.month] + " " + view.year);
      var first = new Date(view.year, view.month, 1);
      var blanks = (first.getDay() + 6) % 7;
      var days = new Date(view.year, view.month + 1, 0).getDate();
      var i, cell;
      for (i = 0; i < blanks; i++)
        grid.appendChild(make("span", "w-day-blank", ""));
      for (i = 1; i <= days; i++) {
        cell = make("button", "w-day", String(i));
        cell.type = "button";
        cell.dataset.date = wIso(view.year, view.month, i);
        cell.setAttribute("aria-label",
          i + " " + W_MONTHS[view.month] + " " + view.year);
        cell.setAttribute("aria-pressed",
          hidden.value === cell.dataset.date ? "true" : "false");
        if (view.year === today.getFullYear() &&
            view.month === today.getMonth() && i === today.getDate())
          cell.setAttribute("aria-current", "date");
        grid.appendChild(cell);
      }
      pop.appendChild(grid);
      on(prev, "click", function () { moveMonth(-1, true); });
      on(next, "click", function () { moveMonth(1, true); });
      if (focusDay) {
        var target = qsa(grid, ".w-day").filter(function (d) {
          return +d.dataset.date.slice(8) === focusDay;
        })[0] || qs(grid, ".w-day");
        if (target) target.focus();
      }
    }
    function moveMonth(delta, keepFocus) {
      view.month += delta;
      if (view.month < 0) { view.month = 11; view.year -= 1; }
      if (view.month > 11) { view.month = 0; view.year += 1; }
      var days = new Date(view.year, view.month + 1, 0).getDate();
      view.day = Math.min(view.day, days);
      render(keepFocus ? view.day : null);
    }
    function open() {
      closePops(pop);
      var parsed = wParseIso(hidden.value);
      if (parsed) view = parsed;
      pop.hidden = false;
      btn.setAttribute("aria-expanded", "true");
      registerPop(pop, btn, close);
      render(view.day);
    }
    function close(returnFocus) {
      if (pop.hidden) return;
      pop.hidden = true;
      btn.setAttribute("aria-expanded", "false");
      unplacePop(pop);
      if (returnFocus) btn.focus();
    }
    function choose(iso) {
      hidden.value = iso;
      showLabel();
      fire(btn, "change");
      fire(hidden, "change");
      close(true);
    }
    on(btn, "click", function () { pop.hidden ? open() : close(true); });
    on(btn, "keydown", function (event) {
      if (event.key === "ArrowDown" || event.key === "Enter" ||
          event.key === " ") {
        event.preventDefault(); open();
      } else if (event.key === "Escape" && !pop.hidden) {
        event.preventDefault(); close(true);
      }
    });
    on(pop, "click", function (event) {
      var node = event.target;
      if (node.classList && node.classList.contains("w-day"))
        choose(node.dataset.date);
    });
    on(pop, "keydown", function (event) {
      var node = doc.activeElement;
      if (!node || !node.classList ||
          !node.classList.contains("w-day")) {
        if (event.key === "Escape") { event.preventDefault(); close(true); }
        return;
      }
      var parsed = wParseIso(node.dataset.date);
      var date = new Date(parsed.year, parsed.month, parsed.day);
      var handled = true;
      if (event.key === "ArrowRight") date.setDate(date.getDate() + 1);
      else if (event.key === "ArrowLeft") date.setDate(date.getDate() - 1);
      else if (event.key === "ArrowDown") date.setDate(date.getDate() + 7);
      else if (event.key === "ArrowUp") date.setDate(date.getDate() - 7);
      else if (event.key === "Home")
        date.setDate(date.getDate() - ((date.getDay() + 6) % 7));
      else if (event.key === "End")
        date.setDate(date.getDate() + (6 - (date.getDay() + 6) % 7));
      else if (event.key === "PageDown")
        moveMonth(event.shiftKey ? 12 : 1, true);
      else if (event.key === "PageUp")
        moveMonth(event.shiftKey ? -12 : -1, true);
      else if (event.key === "Enter" || event.key === " ")
        choose(node.dataset.date);
      else if (event.key === "Escape") close(true);
      else if (event.key === "Tab") { close(false); handled = false; }
      else handled = false;
      if (handled) event.preventDefault();
      if (["ArrowRight", "ArrowLeft", "ArrowDown", "ArrowUp",
           "Home", "End"].indexOf(event.key) >= 0) {
        view = {year: date.getFullYear(), month: date.getMonth(),
                day: date.getDate()};
        render(view.day);
      }
    });
    wrap._wResync = showLabel;
  });
}
inits.push(initDatepicker);
resyncs.push(function (root) {
  qsa(root, "[data-w-datepicker]").forEach(function (wrap) {
    if (wrap._wResync) wrap._wResync();
  });
});
"""

_JS["timepicker"] = r"""
// ---- timepicker: Whole time listbox; pairs combine into one value ----
function initTimepicker(root) {
  qsa(root, "[data-w-timepicker]").forEach(function (wrap) {
    if (wrap.dataset.wInit) return;
    wrap.dataset.wInit = "1";
    var btn = qs(wrap, ".w-time-btn");
    var list = qs(wrap, ".w-listbox");
    var hidden = qs(wrap, "[data-w-value]");
    var label = qs(wrap, ".w-time-value");
    var step = +(wrap.dataset.step ||
      (typeof W_TIME_STEP !== "undefined" ? W_TIME_STEP : 30));
    if ([5, 10, 15, 30, 60].indexOf(step) < 0) step = 30;
    list.textContent = "";
    for (var mins = 0; mins < 24 * 60; mins += step) {
      var hh = Math.floor(mins / 60), mm = mins % 60;
      var value = (hh < 10 ? "0" : "") + hh + ":" +
        (mm < 10 ? "0" : "") + mm;
      var opt = make("li", "w-option", value);
      opt.setAttribute("role", "option");
      opt.dataset.value = value;
      opt.setAttribute("aria-selected",
        hidden.value === value ? "true" : "false");
      opt.setAttribute("tabindex", "-1");
      list.appendChild(opt);
    }
    function showLabel() {
      label.textContent = hidden.value ||
        (wrap.dataset.placeholder || "Choose time");
    }
    showLabel();
    function options() { return qsa(list, ".w-option"); }
    function open() {
      closePops(list);
      list.hidden = false;
      btn.setAttribute("aria-expanded", "true");
      registerPop(list, btn, close);
      var opts = options();
      var current = opts.filter(function (opt) {
        return opt.dataset.value === hidden.value;
      })[0] || opts[0];
      if (current) current.focus();
    }
    function close(returnFocus) {
      if (list.hidden) return;
      list.hidden = true;
      btn.setAttribute("aria-expanded", "false");
      unplacePop(list);
      if (returnFocus) btn.focus();
    }
    function choose(opt) {
      hidden.value = opt.dataset.value;
      options().forEach(function (o) {
        o.setAttribute("aria-selected", o === opt ? "true" : "false");
      });
      showLabel();
      fire(btn, "change");
      fire(hidden, "change");
      close(true);
    }
    on(btn, "click", function () { list.hidden ? open() : close(true); });
    on(btn, "keydown", function (event) {
      if (event.key === "ArrowDown" || event.key === "Enter" ||
          event.key === " ") {
        event.preventDefault(); open();
      } else if (event.key === "Escape" && !list.hidden) {
        event.preventDefault(); close(true);
      }
    });
    on(list, "click", function (event) {
      var node = event.target;
      if (node.classList && node.classList.contains("w-option"))
        choose(node);
    });
    on(list, "keydown", function (event) {
      var opts = options();
      var index = opts.indexOf(doc.activeElement);
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        var next = event.key === "ArrowDown" ? index + 1 : index - 1;
        opts[(next + opts.length) % opts.length].focus();
      } else if (event.key === "Home") {
        event.preventDefault(); opts[0].focus();
      } else if (event.key === "End") {
        event.preventDefault(); opts[opts.length - 1].focus();
      } else if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        if (index >= 0) choose(opts[index]);
      } else if (event.key === "Escape") {
        event.preventDefault(); close(true);
      } else if (event.key === "Tab") {
        close(false);
      }
    });
    wrap._wResync = showLabel;
  });
  // Pairs (TimeRange start-end, DateTime date+time) write one value.
  qsa(root, "[data-w-pair]").forEach(function (pair) {
    if (pair.dataset.wInit) return;
    pair.dataset.wInit = "1";
    var combined = qs(pair, "[data-w-combined]");
    var parts = qsa(pair, "[data-w-part]");
    function sync() {
      var values = parts.map(function (part) {
        var hidden = qs(part, "[data-w-value]");
        return hidden ? hidden.value : "";
      });
      combined.value = values.every(Boolean)
        ? values.join(pair.dataset.wPair === "datetime" ? "T" : "-")
        : "";
      fire(combined, "change");
    }
    parts.forEach(function (part) {
      var hidden = qs(part, "[data-w-value]");
      if (hidden) on(hidden, "change", sync);
    });
  });
}
inits.push(initTimepicker);
resyncs.push(function (root) {
  qsa(root, "[data-w-timepicker]").forEach(function (wrap) {
    if (wrap._wResync) wrap._wResync();
  });
});
"""

_JS["tooltip"] = r"""
// ---- tooltip ----
function initTooltip(root) {
  qsa(root, "[data-w-tooltip]").forEach(function (el) {
    if (el.dataset.wTip) return;
    el.dataset.wTip = "1";
    var bubble = null;
    function show() {
      if (bubble) return;
      uid += 1;
      bubble = make("div", "w-tooltip", el.dataset.wTooltip);
      bubble.id = "w-tooltip-" + uid;
      bubble.setAttribute("role", "tooltip");
      portal().appendChild(bubble);
      el.setAttribute("aria-describedby", bubble.id);
      var placed = placeRect(rectOf(el), rectOf(bubble), viewport(),
                             "start");
      bubble.style.left = placed.left + "px";
      bubble.style.top = placed.top + "px";
      bubble.dataset.placement = placed.placement;
    }
    function hide() {
      if (!bubble) return;
      if (bubble.parentNode) bubble.parentNode.removeChild(bubble);
      bubble = null;
      el.removeAttribute("aria-describedby");
    }
    on(el, "mouseenter", show);
    on(el, "mouseleave", hide);
    on(el, "focus", show);
    on(el, "blur", hide);
    on(el, "keydown", function (event) {
      if (event.key === "Escape") hide();
    });
  });
}
inits.push(initTooltip);
"""

_JS["toast"] = r"""
// ---- toast: announced, dismissible, never a native dialog ----
api.toast = function (message, isError) {
  if (!doc.body || !doc.body.appendChild) return null;
  var region = qs(doc, ".w-toasts");
  if (!region) {
    region = make("div", "w-toasts");
    region.setAttribute("aria-live", "polite");
    region.setAttribute("role", "status");
    doc.body.appendChild(region);
  }
  var item = make("div", "w-toast" + (isError ? " w-toast-error" : ""));
  if (isError) item.setAttribute("role", "alert");
  item.appendChild(make("span", "", message));
  var close = make("button", "w-toast-close", "×");
  close.type = "button";
  close.setAttribute("aria-label", "Dismiss notification");
  item.appendChild(close);
  region.appendChild(item);
  function dismiss() {
    if (item.parentNode) item.parentNode.removeChild(item);
  }
  on(close, "click", dismiss);
  setTimeout(dismiss, 6000);
  return item;
};
"""

_JS["menu"] = r"""
// ---- menu ----
function initMenu(root) {
  qsa(root, "[data-w-menu]").forEach(function (wrap) {
    if (wrap.dataset.wInit) return;
    wrap.dataset.wInit = "1";
    var btn = qs(wrap, ".w-menu-btn");
    var list = qs(wrap, ".w-menu-pop");
    function items() { return qsa(list, ".w-menu-item"); }
    function open() {
      closePops(list);
      list.hidden = false;
      btn.setAttribute("aria-expanded", "true");
      registerPop(list, btn, close, "end");
      var first = items()[0];
      if (first) first.focus();
    }
    function close(returnFocus) {
      if (list.hidden) return;
      list.hidden = true;
      btn.setAttribute("aria-expanded", "false");
      unplacePop(list);
      if (returnFocus) btn.focus();
    }
    on(btn, "click", function () { list.hidden ? open() : close(true); });
    on(btn, "keydown", function (event) {
      if (event.key === "ArrowDown" || event.key === "Enter" ||
          event.key === " ") {
        event.preventDefault(); open();
      } else if (event.key === "Escape" && !list.hidden) {
        event.preventDefault(); close(true);
      }
    });
    on(list, "click", function (event) {
      var node = event.target;
      if (node.classList && node.classList.contains("w-menu-item")) {
        close(false);
        if (node.dataset.href) location.hash = node.dataset.href;
      }
    });
    on(list, "keydown", function (event) {
      var listItems = items();
      var index = listItems.indexOf(doc.activeElement);
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        var next = event.key === "ArrowDown" ? index + 1 : index - 1;
        listItems[(next + listItems.length) % listItems.length].focus();
      } else if (event.key === "Home") {
        event.preventDefault(); listItems[0].focus();
      } else if (event.key === "End") {
        event.preventDefault();
        listItems[listItems.length - 1].focus();
      } else if (event.key === "Escape") {
        event.preventDefault(); close(true);
      } else if (event.key === "Tab") {
        close(false);
      }
    });
  });
}
inits.push(initMenu);
"""

_JS["tabs"] = r"""
// ---- tabs ----
function initTabs(root) {
  qsa(root, "[data-w-tabs]").forEach(function (wrap) {
    if (wrap.dataset.wInit) return;
    wrap.dataset.wInit = "1";
    var tabs = qsa(wrap, ".w-tab");
    function panel(tab) {
      return doc.getElementById(tab.getAttribute("aria-controls"));
    }
    function activate(tab, focus) {
      tabs.forEach(function (other) {
        var selected = other === tab;
        other.setAttribute("aria-selected", selected ? "true" : "false");
        other.setAttribute("tabindex", selected ? "0" : "-1");
        var target = panel(other);
        if (target) target.hidden = !selected;
      });
      if (focus) tab.focus();
    }
    tabs.forEach(function (tab, index) {
      on(tab, "click", function () { activate(tab, false); });
      on(tab, "keydown", function (event) {
        var next = null;
        if (event.key === "ArrowRight") next = tabs[(index + 1) % tabs.length];
        else if (event.key === "ArrowLeft")
          next = tabs[(index - 1 + tabs.length) % tabs.length];
        else if (event.key === "Home") next = tabs[0];
        else if (event.key === "End") next = tabs[tabs.length - 1];
        if (next) { event.preventDefault(); activate(next, true); }
      });
    });
    var fromHash = tabs.filter(function (tab) {
      return "#" + tab.getAttribute("aria-controls") === location.hash;
    })[0];
    activate(fromHash || tabs[0], false);
    on(doc, "click", function (event) {
      var node = event.target;
      var href = node.getAttribute && node.getAttribute("href");
      if (!href || href.charAt(0) !== "#") return;
      var match = tabs.filter(function (tab) {
        return tab.getAttribute("aria-controls") === href.slice(1);
      })[0];
      if (match) activate(match, false);
    });
  });
}
inits.push(initTabs);
"""

_JS["table"] = r"""
// ---- table: sortable headers ----
function initTable(root) {
  qsa(root, ".w-table").forEach(function (table) {
    table.dataset.wInit = "1";
    qsa(table, "th").forEach(function (th, column) {
      if (qs(th, ".w-sort")) return;  // re-init after re-render is safe
      if (th.textContent.trim() === "Actions") return;
      var label = th.textContent.trim();
      var button = make("button", "w-sort", label + " ↕");
      button.type = "button";
      button.setAttribute("aria-label", "Sort by " + label);
      th.textContent = "";
      th.appendChild(button);
      on(button, "click", function () {
        var tbody = qs(table, "tbody");
        if (!tbody) return;
        var rows = qsa(tbody, "tr");
        var ascending = th.getAttribute("aria-sort") !== "ascending";
        qsa(table, "th").forEach(function (other) {
          other.removeAttribute("aria-sort");
        });
        th.setAttribute("aria-sort", ascending ? "ascending" : "descending");
        rows.sort(function (a, b) {
          var av = a.children[column] ? a.children[column].textContent : "";
          var bv = b.children[column] ? b.children[column].textContent : "";
          var numeric = parseFloat(av) - parseFloat(bv);
          var cmp = isNaN(numeric) ? av.localeCompare(bv) : numeric;
          return ascending ? cmp : -cmp;
        });
        rows.forEach(function (row) { tbody.appendChild(row); });
      });
    });
  });
}
inits.push(initTable);
"""

_JS["input"] = r"""
// ---- input: honest invalid state, cleared as soon as it is fixed ----
function initInput(root) {
  qsa(root, "[data-w-input]").forEach(function (el) {
    if (el.dataset.wInit) return;
    el.dataset.wInit = "1";
    on(el, "blur", function () {
      if (el.getAttribute("aria-required") === "true" &&
          !el.value.trim())
        el.setAttribute("aria-invalid", "true");
    });
    on(el, "input", function () {
      if (el.value.trim()) el.removeAttribute("aria-invalid");
    });
  });
}
inits.push(initInput);
"""

_JS["toggle"] = r"""
// ---- toggle: switch pattern ----
function initToggle(root) {
  qsa(root, "[data-w-toggle]").forEach(function (wrap) {
    if (wrap.dataset.wInit) return;
    wrap.dataset.wInit = "1";
    var btn = qs(wrap, ".w-toggle");
    var hidden = qs(wrap, "[data-w-value]");
    var label = qs(wrap, ".w-toggle-label");
    function show() {
      var onState = hidden.value === "true";
      btn.setAttribute("aria-checked", onState ? "true" : "false");
      if (label) label.textContent = onState ? "On" : "Off";
    }
    show();
    on(btn, "click", function () {
      hidden.value = hidden.value === "true" ? "false" : "true";
      show();
      fire(btn, "change");
      fire(hidden, "change");
    });
    wrap._wResync = show;
  });
}
inits.push(initToggle);
resyncs.push(function (root) {
  qsa(root, "[data-w-toggle]").forEach(function (wrap) {
    if (wrap._wResync) wrap._wResync();
  });
});
"""

_JS["slider"] = r"""
// ---- slider: Whole track/thumb, slider pattern, no native range ----
function initSlider(root) {
  qsa(root, "[data-w-slider]").forEach(function (wrap) {
    if (wrap.dataset.wInit) return;
    wrap.dataset.wInit = "1";
    var control = qs(wrap, ".w-slider");
    var hidden = qs(wrap, "[data-w-value]");
    var fill = qs(wrap, ".w-slider-fill");
    var thumb = qs(wrap, ".w-slider-thumb");
    var readout = qs(wrap, ".w-slider-value");
    var min = +(control.getAttribute("aria-valuemin") || 0);
    var max = +(control.getAttribute("aria-valuemax") || 100);
    function show(announce) {
      var value = Math.max(min, Math.min(max, +hidden.value || min));
      hidden.value = String(value);
      var pct = max === min ? 0 : (value - min) / (max - min) * 100;
      if (fill) fill.style.width = pct + "%";
      if (thumb) thumb.style.left = pct + "%";
      if (readout) readout.textContent = value + "%";
      control.setAttribute("aria-valuenow", String(value));
      control.setAttribute("aria-valuetext", value + " percent");
      if (announce) {
        fire(control, "change");
        fire(hidden, "change");
      }
    }
    show(false);
    function set(value) { hidden.value = String(value); show(true); }
    on(control, "keydown", function (event) {
      var value = +hidden.value || min;
      var step = event.shiftKey ? 10 : 1;
      if (event.key === "ArrowRight" || event.key === "ArrowUp")
        set(value + step);
      else if (event.key === "ArrowLeft" || event.key === "ArrowDown")
        set(value - step);
      else if (event.key === "Home") set(min);
      else if (event.key === "End") set(max);
      else if (event.key === "PageUp") set(value + 10);
      else if (event.key === "PageDown") set(value - 10);
      else return;
      event.preventDefault();
    });
    on(control, "pointerdown", function (event) {
      if (!control.getBoundingClientRect) return;
      var rect = control.getBoundingClientRect();
      if (!rect.width) return;
      var ratio = (event.clientX - rect.left) / rect.width;
      set(Math.round(min + ratio * (max - min)));
    });
    wrap._wResync = function () { show(false); };
  });
}
inits.push(initSlider);
resyncs.push(function (root) {
  qsa(root, "[data-w-slider]").forEach(function (wrap) {
    if (wrap._wResync) wrap._wResync();
  });
});
"""

_JS["scrollbar"] = ""
_JS["focus"] = ""

_JS["states"] = r"""
// ---- states: loading/busy and loaded markers ----
api.setLoading = function (form, loading) {
  if (!form) return;
  var button = qs(form, "[type=\"submit\"]") || qs(form, "button");
  if (!button || !button.classList) return;
  if (loading) {
    button.classList.add("w-loading");
    button.setAttribute("aria-busy", "true");
    if (!qs(button, ".w-spinner"))
      button.insertBefore(make("span", "w-spinner"), button.firstChild);
  } else {
    button.classList.remove("w-loading");
    button.removeAttribute("aria-busy");
    var spinner = qs(button, ".w-spinner");
    if (spinner && spinner.parentNode)
      spinner.parentNode.removeChild(spinner);
  }
};
api.markLoaded = function (entityName) {
  var el = doc.getElementById("empty-" + entityName);
  if (el && el.classList) el.classList.remove("w-loading");
};
"""

_JS_TAIL = r"""
return api;
})();
WholeUI.init(document);
"""


def _time_step_js(step):
    """Config line emitted inside the timepicker chunk (non-default
    steps only, so default bundles pay zero bytes for the option)."""
    return f"var W_TIME_STEP = {step};\n"


def js(p):
    """Core + tree-shaken component JS, marker-delimited."""
    parts = ["//w:core", _JS_HEAD, "// /w:core"]
    step = p.get("time_step", DEFAULT_TIME_STEP)
    for name in COMPONENTS:
        if name in p["used"] and _JS[name]:
            chunk = _JS[name]
            if name == "timepicker" and step != DEFAULT_TIME_STEP:
                chunk = _time_step_js(step) + chunk
            parts += [f"//w:{name}", chunk, f"// /w:{name}"]
    parts += ["//w:core-tail", _JS_TAIL, "// /w:core-tail"]
    return "\n".join(parts)


# ------------------------------------------------------- sizes/inventory

def _full_plan(skin):
    return {"skin": skin, "used": set(COMPONENTS),
            "native_override": True, "declared": []}


def component_sizes(skin=DEFAULT_SKIN, time_step=DEFAULT_TIME_STEP):
    """{component: (css_bytes, js_bytes)} plus 'skin' and 'core' rows.

    Measured on the exact marker-delimited chunks a build emits, so
    tree-shaking claims are arithmetic, not adjectives. A non-default
    time_step adds its config line to the timepicker JS row.
    """
    sizes = {"skin": (len(_skin_css(skin).encode()), 0),
             "core": (0, len((_JS_HEAD + _JS_TAIL).encode()))}
    for name in COMPONENTS:
        js_bytes = len(_JS[name].encode())
        if name == "timepicker" and time_step != DEFAULT_TIME_STEP:
            js_bytes += len(_time_step_js(time_step).encode())
        sizes[name] = (len(_CSS[name].encode()), js_bytes)
    return sizes


def bundle_bytes(plan=None, *, skin=None, used=None,
                 time_step=None):
    """Exact emitted component bytes for a plan (or skin + used set).

    Returns {skin, used, excluded, components: {name: {css, js,
    total}}, skin_bytes, core_bytes, css, js, total}. ``total`` is
    skin base + core + every used component: the number a byte
    budget governs. Excluded (tree-shaken) components contribute 0.
    """
    if plan is not None:
        skin = skin or plan["skin"]
        used = plan["used"] if used is None else used
        if time_step is None:
            time_step = plan.get("time_step", DEFAULT_TIME_STEP)
    skin = normalize_skin(skin) or DEFAULT_SKIN
    used = {normalize_component(u) or u for u in (used or ())}
    used &= set(COMPONENTS)
    sizes = component_sizes(skin, time_step or DEFAULT_TIME_STEP)
    components = {}
    for name in COMPONENTS:
        if name in used:
            css_b, js_b = sizes[name]
            components[name] = {"css": css_b, "js": js_b,
                                "total": css_b + js_b}
    skin_bytes = sizes["skin"][0]
    core_bytes = sizes["core"][1]
    css_total = skin_bytes + sum(c["css"] for c in components.values())
    js_total = core_bytes + sum(c["js"] for c in components.values())
    return {
        "skin": skin,
        "used": sorted(used),
        "excluded": [n for n in COMPONENTS if n not in used],
        "components": components,
        "skin_bytes": skin_bytes,
        "core_bytes": core_bytes,
        "css": css_total,
        "js": js_total,
        "total": css_total + js_total,
    }


def budget_diagnostic(plan, budget=None):
    """W030 byte-budget diagnostic dict, or None when within budget.

    Signature for checker wiring: ``budget_diagnostic(plan)`` where
    plan is ``components.plan(graph)``; the checker wraps the dict
    with its node/line plumbing. Severity rationale: exceeding the
    default 32KiB threshold is a *warning* — component bytes are a
    legitimate product tradeoff and declared components are explicit
    author intent, so refusing the build would punish rich products
    and break existing ones. When the author declares
    ``component_budget: N`` on the design node they have set a hard
    cap themselves, so exceeding *that* is an *error*.
    """
    if plan is None:
        return None
    declared = plan.get("component_budget")
    limit = budget or declared or DEFAULT_COMPONENT_BUDGET_BYTES
    report = bundle_bytes(plan)
    if report["total"] <= limit:
        return None
    largest = sorted(report["components"].items(),
                     key=lambda kv: -kv[1]["total"])[:3]
    kind = ("declared component_budget" if declared and not budget
            else "default component budget")
    return {
        "code": "W030",
        "severity": "error" if (declared and not budget) else "warning",
        "message": (f"component bundle is {report['total']} bytes "
                    f"(css {report['css']} + js {report['js']}), "
                    f"over the {limit}-byte {kind} "
                    f"by {report['total'] - limit} bytes; largest: "
                    + ", ".join(f"{n} {c['total']}"
                                for n, c in largest)),
        "impact": ["every surface ships this CSS/JS; unused or "
                   "declared-but-unneeded components are pure weight "
                   "on first load"],
        "repair": ("Drop declared-but-unused components from "
                   "components: [...] (used ones are detected and "
                   "tree-shaken automatically), or raise/declare "
                   "component_budget on the design node if the "
                   "weight is intended."),
        "total": report["total"],
        "budget": limit,
        "over_by": report["total"] - limit,
        "largest": [(n, c["total"]) for n, c in largest],
        "report": report,
    }


def inventory(page):
    """Component inventory of a generated page, from its markers."""
    found = set(re.findall(r"/\*w:([a-z]+)\*/", page))
    found |= set(re.findall(r"//w:([a-z]+)\b", page))
    found.discard("core")
    found.discard("skin")
    return sorted(found & set(COMPONENTS))


def skin_of(page):
    m = re.search(r"/\*w:skin:([a-z]+)\*/", page)
    return m.group(1) if m else None


_NATIVE_PATTERNS = (
    ("native <select>", re.compile(r"<select[\s>]", re.I)),
    ("native alert()", re.compile(r"(?<![\w.])alert\s*\(")),
    ("native confirm()", re.compile(r"(?<![\w.])confirm\s*\(")),
    ("native prompt()", re.compile(r"(?<![\w.])prompt\s*\(")),
    ("native date/time input",
     re.compile(r'(?<![\w-])type\s*=\s*"(?:date|time|datetime-local|month|week)"',
                re.I)),
)


def native_violations(page):
    """Native-control renderings present in a page (static audit)."""
    return [label for label, pattern in _NATIVE_PATTERNS
            if pattern.search(page)]


# ----------------------------------------------------------------- markup

def _esc(value):
    return html.escape(str(value), quote=True)


def _label(fid, label):
    return f'<label id="{fid}-label" for="{fid}">{html.escape(label)}</label>'


def select_markup(fid, label, options, *, placeholder=None, value="",
                  hidden_attrs="", wrap_attrs="", button_id=None):
    """Whole dropdown. options: [(value, label)]."""
    bid = button_id or fid
    shown = next((text for val, text in options if val == value),
                 placeholder or (options[0][1] if options else "Choose"))
    items = "".join(
        f'<li class="w-option" role="option" id="{fid}-opt-{i}" '
        f'data-value="{_esc(val)}" '
        f'aria-selected="{"true" if val == value else "false"}" '
        f'tabindex="-1">{html.escape(text)}</li>'
        for i, (val, text) in enumerate(options))
    hidden = (f'<input type="hidden" data-w-value value="{_esc(value)}" '
              f'{hidden_attrs}>' if hidden_attrs is not None else "")
    return (
        f'<div class="w-field" data-w-select data-w-component="select" '
        f'{wrap_attrs}>{_label(bid, label)}'
        f'<button type="button" class="w-select-btn" id="{bid}" '
        f'aria-haspopup="listbox" aria-expanded="false" '
        f'aria-labelledby="{bid}-label {bid}-value" '
        f'data-value="{_esc(value)}">'
        f'<span class="w-select-value" id="{bid}-value">'
        f'{html.escape(shown)}</span>'
        f'<span class="w-caret" aria-hidden="true">▾</span></button>'
        f'{hidden}'
        f'<ul class="w-pop w-listbox" role="listbox" id="{fid}-list" '
        f'aria-labelledby="{bid}-label" hidden>{items}</ul></div>')


def actor_markup(actors):
    """Actor picker as a Whole dropdown; id="actor" on the button so
    the generator runtime reads .value / change exactly as before."""
    options = [(name, name) for name in actors]
    return select_markup("actor", "Acting as", options,
                         value=actors[0] if actors else "",
                         hidden_attrs=None, button_id="actor")


def _date_markup(fid, label, hidden_attrs, part=None):
    part_attr = f' data-w-part="{part}"' if part else ""
    return (
        f'<div class="w-field" data-w-datepicker '
        f'data-w-component="datepicker" data-placeholder="Choose date"'
        f'{part_attr}>{_label(fid, label)}'
        f'<button type="button" class="w-date-btn" id="{fid}" '
        f'aria-haspopup="dialog" aria-expanded="false" '
        f'aria-labelledby="{fid}-label {fid}-value">'
        f'<span class="w-date-value" id="{fid}-value">Choose date</span>'
        f'<span class="w-caret" aria-hidden="true">▾</span></button>'
        f'<input type="hidden" data-w-value value="" {hidden_attrs}>'
        f'<div class="w-pop w-date-pop" role="dialog" '
        f'aria-label="Choose date" id="{fid}-pop" hidden></div></div>')


def _time_markup(fid, label, hidden_attrs, part=None, step=None):
    part_attr = f' data-w-part="{part}"' if part else ""
    # data-step only when a step is explicitly requested for this
    # control; otherwise the bundle-level W_TIME_STEP (design
    # time_step) or the 30-minute default applies in JS.
    step_attr = ""
    if step is not None:
        canon = normalize_time_step(step) or DEFAULT_TIME_STEP
        step_attr = f' data-step="{canon}"'
    return (
        f'<div class="w-field" data-w-timepicker '
        f'data-w-component="timepicker" data-placeholder="Choose time"'
        f'{step_attr}{part_attr}>{_label(fid, label)}'
        f'<button type="button" class="w-time-btn" id="{fid}" '
        f'aria-haspopup="listbox" aria-expanded="false" '
        f'aria-labelledby="{fid}-label {fid}-value">'
        f'<span class="w-time-value" id="{fid}-value">Choose time</span>'
        f'<span class="w-caret" aria-hidden="true">▾</span></button>'
        f'<input type="hidden" data-w-value value="" {hidden_attrs}>'
        f'<ul class="w-pop w-listbox" role="listbox" id="{fid}-list" '
        f'aria-labelledby="{fid}-label" hidden></ul></div>')


def field_markup(owner, field, label, *, kind, options=None,
                 placeholder=None, input_type="text", extra_attrs="",
                 hidden_attrs="", time_step=None):
    """One labelled Whole control for a declared field/input.

    kind: record | enum | boolean | date | time | datetime |
    timerange | slider | input. The value always lands in a hidden
    input carrying data-input, so form collection is unchanged.
    """
    fid = f"{owner}-{field}"
    if kind in ("record", "enum"):
        wrap = ""
        if kind == "record" and placeholder:
            wrap = f'data-record-select="{_esc(placeholder)}"'
            options = [("", f"Choose {placeholder.lower()}…")]
        return select_markup(fid, label, options or [],
                             placeholder=(f"Choose {placeholder.lower()}…"
                                          if placeholder else None),
                             hidden_attrs=hidden_attrs, wrap_attrs=wrap)
    if kind == "boolean":
        return (
            f'<div class="w-field" data-w-toggle '
            f'data-w-component="toggle">{_label(fid, label)}'
            f'<button type="button" class="w-toggle" id="{fid}" '
            f'role="switch" aria-checked="false" '
            f'aria-labelledby="{fid}-label">'
            f'<span class="w-toggle-track" aria-hidden="true">'
            f'<span class="w-toggle-knob"></span></span>'
            f'<span class="w-toggle-label">Off</span></button>'
            f'<input type="hidden" data-w-value value="false" '
            f'{hidden_attrs}></div>')
    if kind == "date":
        return _date_markup(fid, label, hidden_attrs)
    if kind == "time":
        return _time_markup(fid, label, hidden_attrs, step=time_step)
    if kind in ("datetime", "timerange"):
        first = _date_markup(fid + "-date", label + " date", "",
                             part="date") if kind == "datetime" else \
            _time_markup(fid + "-start", label + " start", "",
                         part="start", step=time_step)
        second = _time_markup(
            fid + ("-time" if kind == "datetime" else "-end"),
            label + (" time" if kind == "datetime" else " end"), "",
            part="time" if kind == "datetime" else "end",
            step=time_step)
        return (
            f'<div class="w-field" data-w-pair="{kind}">'
            f'<span id="{fid}-label">{html.escape(label)}</span>'
            f'<div class="w-pair">{first}{second}</div>'
            f'<input type="hidden" data-w-combined value="" '
            f'{hidden_attrs}></div>')
    if kind == "slider":
        return (
            f'<div class="w-field" data-w-slider '
            f'data-w-component="slider">{_label(fid, label)}'
            f'<div class="w-slider" id="{fid}" role="slider" tabindex="0" '
            f'aria-labelledby="{fid}-label" aria-valuemin="0" '
            f'aria-valuemax="100" aria-valuenow="0" '
            f'aria-valuetext="0 percent">'
            f'<span class="w-slider-track">'
            f'<span class="w-slider-fill"></span>'
            f'<span class="w-slider-thumb"></span></span>'
            f'<span class="w-slider-value">0%</span></div>'
            f'<input type="hidden" data-w-value value="0" '
            f'{hidden_attrs}></div>')
    return (
        f'<div class="w-field" data-w-component="input">'
        f'{_label(fid, label)}'
        f'<input id="{fid}" data-w-input type="{_esc(input_type)}" '
        f'{extra_attrs} {hidden_attrs}></div>')


def menu_markup(links):
    """Header menu of section links. links: [(href, label)]."""
    items = "".join(
        f'<li><button type="button" class="w-menu-item" role="menuitem" '
        f'data-href="{_esc(href)}" tabindex="-1">'
        f'{html.escape(label)}</button></li>'
        for href, label in links)
    return (
        '<div class="w-menu-wrap" data-w-menu data-w-component="menu">'
        '<button type="button" class="w-menu-btn" id="w-menu-btn" '
        'aria-haspopup="menu" aria-expanded="false">Sections ▾</button>'
        '<ul class="w-pop w-menu-pop" role="menu" '
        'aria-labelledby="w-menu-btn" hidden>' + items + '</ul></div>')


def tabs_markup(tabs):
    """Tab bar over page sections. tabs: [(panel_id, label)]."""
    buttons = "".join(
        f'<button type="button" class="w-tab" role="tab" '
        f'id="tab-{_esc(panel)}" aria-controls="{_esc(panel)}" '
        f'aria-selected="{"true" if i == 0 else "false"}" '
        f'tabindex="{"0" if i == 0 else "-1"}">{html.escape(label)}'
        f'</button>'
        for i, (panel, label) in enumerate(tabs))
    return (f'<div class="w-tablist" data-w-tabs data-w-component="tabs" '
            f'role="tablist" aria-label="Product sections">{buttons}</div>')
