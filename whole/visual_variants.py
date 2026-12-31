"""Whole v0.8 visual variants: dark mode, density, RTL, reduced
motion and print for the five built-in skins (Lane 5).

Pure, zero-dependency helpers. This module owns *variant derivation
and checking*; it does not emit a product bundle by itself. The
coordinator wires it into components/gallery/visual/generator (see
``COORDINATOR_WIRING`` at the bottom for the exact contract).

Authoring syntax proposed for the ``design`` node::

    design ShopDesign {
      skin: editorial
      dark: auto            # auto | true | false  (default auto)
      density: compact      # compact | comfortable | spacious
      rtl: auto             # auto | true | false  (auto = follow lang)
      # direction: rtl      # explicit alternative to rtl: true
    }

Dark derivation (programmatic, hue-preserving): surfaces invert in
HSL lightness (clamped to a dark band, saturation capped so a cream
ground becomes a tinted near-black, not a saturated brown), ink
inverts into a light band, and the accent keeps its hue/saturation
while its lightness moves the *minimum* distance needed for every
checked pair to reach WCAG 4.5:1. ``on_accent`` is the background
itself when that passes (it must, by symmetry, once accent/background
passes), so accent buttons read as ground-coloured text on the
accent. Explicit per-skin overrides (``DARK_OVERRIDES``) exist only
where derivation would destroy identity -- brutalist is pure
black/white/blue, and a derived #121212 ground with a desaturated
blue is no longer brutalist. Overrides are re-verified like derived
tokens; nothing ships on trust.

Contrast contract, both modes, every skin: ink, muted, accent, error
and focus against background *and* surface, plus on_accent/accent
and on_error/error, all >= 4.5:1. The one documented exception is
``border``: a non-text UI boundary under WCAG 1.4.11, held to
>= 3:1 against background/surface instead of 4.5:1.

Density: compact/comfortable/spacious multipliers over the skin's
own spacing vars, snapped to the 4px grid, with a hard 40px tap
floor in compact (comfort/spacious keep the skin's >=44px controls).
Component CSS declares no font-size, so density emits a
``--w-font-scale`` var for the generator's type scale to consume.

RTL: ``convert_rtl`` rewrites physical inline-axis CSS to logical
properties (margin-left -> margin-inline-start, text-align:left ->
start, asymmetric 4-value shorthands -> block/inline pairs, corner
radii -> logical corners). ``find_physical_properties`` audits what
remains, honouring an allowlist for intentionally physical rules.

Checker diagnostics (visual.py shape, next free codes after V012):
V013 dark contrast, V014 density tap floor, V015 RTL physical
properties, V016 reduced-motion guard, V017 print stylesheet.
"""
import colorsys
import html
import re

from . import components as _comp

__all__ = [
    "CONTRAST_MIN", "BORDER_CONTRAST_MIN", "TAP_FLOOR_PX",
    "DARK_OVERRIDES", "DENSITIES", "RTL_ALLOWLIST", "RTL_LANGUAGES",
    "parse_color", "relative_luminance", "contrast_ratio", "contrast",
    "light_tokens", "dark_tokens", "derive_dark_tokens", "skin_tokens",
    "contrast_pairs", "contrast_report", "all_contrast_reports",
    "dark_css", "normalize_dark", "dark_error",
    "normalize_density", "density_error", "density_vars",
    "apply_density", "density_css",
    "convert_rtl", "find_physical_properties", "rtl_css",
    "direction_for_language", "normalize_rtl", "rtl_error",
    "reduced_motion_css", "reduced_motion_js",
    "has_reduced_motion_guard", "unguarded_motion",
    "print_css", "has_print_stylesheet", "print_gaps",
    "check_dark_contrast", "check_density", "check_rtl",
    "check_reduced_motion", "check_print", "check_visual_variants",
    "parse_variant_fields", "variant_css", "gallery_variant_sections",
    "COORDINATOR_WIRING",
]

CONTRAST_MIN = 4.5          # WCAG AA normal text
BORDER_CONTRAST_MIN = 3.0   # WCAG 1.4.11 non-text (documented exception)
TAP_FLOOR_PX = 40           # compact-density hard floor
TAP_GUIDANCE_PX = 44        # platform guidance (warning below this)

_NAMED = {"white": "#FFFFFF", "black": "#000000"}


# ---------------------------------------------------------------- colour

def parse_color(value):
    """'#rgb'/'#rrggbb'/'white'/'black' -> (r, g, b) floats 0..1.

    Raises ValueError on anything else: variant derivation never
    guesses a colour it cannot parse.
    """
    if not isinstance(value, str):
        raise ValueError(f"not a colour: {value!r}")
    text = _NAMED.get(value.strip().lower(), value.strip())
    m = re.fullmatch(r"#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})", text)
    if not m:
        raise ValueError(f"not a hex colour: {value!r}")
    h = m.group(1)
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))


def _hex(rgb):
    return "#%02X%02X%02X" % tuple(
        max(0, min(255, round(c * 255))) for c in rgb)


def relative_luminance(value):
    """WCAG relative luminance (same math as visual.py _contrast)."""
    def lin(c):
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (lin(c) for c in parse_color(value))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(a, b):
    la, lb = relative_luminance(a), relative_luminance(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


contrast = contrast_ratio


def _hls(value):
    return colorsys.rgb_to_hls(*parse_color(value))


def _from_hls(h, l, s):
    return _hex(colorsys.hls_to_rgb(h % 1.0, max(0.0, min(1.0, l)),
                                     max(0.0, min(1.0, s))))


def _mix(a, b, t):
    """t=0 -> a, t=1 -> b, in sRGB space (matches color-mix srgb)."""
    ra, rb = parse_color(a), parse_color(b)
    return _hex(tuple(ra[i] + (rb[i] - ra[i]) * t for i in range(3)))


def _fit_lightness(value, grounds, minimum=CONTRAST_MIN,
                   sat_floor=0.0, sat_cap=1.0):
    """Move ``value``'s lightness the least distance (hue kept) until
    it reaches ``minimum`` against every ground. Returns hex.

    Candidates are scanned in order of distance from the original
    lightness, so an accent that already passes on a dark ground is
    returned unchanged -- identity first, adjustment only as needed.
    """
    if all(contrast_ratio(value, g) >= minimum for g in grounds):
        return _hex(parse_color(value))  # identity: already passes
    h, l0, s0 = _hls(value)
    s = min(sat_cap, max(sat_floor, s0))
    steps = sorted(range(0, 1001, 5),
                   key=lambda n: abs(n / 1000 - l0))
    for n in steps:
        cand = _from_hls(h, n / 1000, s)
        if all(contrast_ratio(cand, g) >= minimum + 0.05
               for g in grounds):
            return cand
    raise ValueError(
        f"no lightness of {value} reaches {minimum}:1 on {grounds}")


def _on_color(fill, preferred):
    """Text colour on ``fill``: preferred if it passes, else the
    better of black/white (one of them always passes 4.5:1)."""
    if contrast_ratio(preferred, fill) >= CONTRAST_MIN:
        return preferred
    return max(("#FFFFFF", "#000000"),
               key=lambda c: contrast_ratio(c, fill))


# ------------------------------------------------------------ dark tokens

# Explicit overrides, applied after derivation and re-verified.
# Only where derivation destroys identity; each entry says why.
DARK_OVERRIDES = {
    "brutalist": {
        # Derivation gives a #121212 ground and a saturation-capped
        # blue; brutalist is pure black/white/#0000FF slabs. Keep the
        # pure ground/ink and lift blue to full-saturation #8080FF
        # (8.59:1-class identity, passes on black both ways).
        "background": "#000000",
        "ink": "#FFFFFF",
        "accent": "#8080FF",
        "surface": "#000000",
    },
}


def _complete_tokens(base, mode):
    """Fill surface/muted/border/focus/error/on_* around bg/ink/accent.

    ``base`` carries background/ink/accent/font. Every filled token
    is fitted against the grounds it will sit on, in both modes, so
    the contrast contract holds by construction -- and is still
    verified by contrast_pairs()/tests, not trusted.
    """
    bg, ink, accent = base["background"], base["ink"], base["accent"]
    surface = base.get("surface")
    if surface is None:
        if mode == "dark":
            h, l, s = _hls(bg)
            surface = _from_hls(h, min(l + 0.045, 0.20), min(s, 0.30))
        else:
            # Matches components.py section/popover color-mix ground.
            surface = _mix(bg, "#FFFFFF", 0.55)
    grounds = [bg, surface]
    # Accent may need fitting against surface even when bg passes
    # (light accent on a light surface, dark accent vice versa).
    accent = _fit_lightness(accent, grounds)
    # Muted: ink walked toward the ground as far as 4.5:1 allows.
    muted = None
    for t in (0.45, 0.40, 0.35, 0.30, 0.25, 0.20, 0.15, 0.10, 0.0):
        cand = _mix(ink, bg, t)
        if all(contrast_ratio(cand, g) >= CONTRAST_MIN + 0.05
               for g in grounds):
            muted = cand
            break
    if muted is None:  # pragma: no cover - ink itself passes by then
        muted = ink
    # Border: non-text boundary, fitted to the 3:1 exception floor.
    border = _fit_lightness(_mix(ink, bg, 0.55), grounds,
                            minimum=BORDER_CONTRAST_MIN)
    error_seed = "#F87171" if mode == "dark" else "#9C1C1C"
    error = _fit_lightness(error_seed, grounds)
    return {
        "background": bg,
        "surface": surface,
        "ink": ink,
        "muted": muted,
        "accent": accent,
        "on_accent": _on_color(accent, bg if mode == "dark"
                                   else "#FFFFFF"),
        "border": border,
        "focus": accent,
        "error": error,
        "on_error": _on_color(error, bg if mode == "dark"
                                  else "#FFFFFF"),
        "font": base.get("font", ""),
        "mode": mode,
    }


def derive_dark_tokens(tokens):
    """Derive a dark token set from any light {background, ink,
    accent, font} set (skin or product tokens). Hue identity is
    kept; lightness inverts into clamped bands."""
    if _hls(tokens["background"])[1] < 0.5:
        # Already a dark ground: complete it, do not invert it
        # back to light.
        return _complete_tokens(
            {"background": tokens["background"],
             "ink": tokens["ink"], "accent": tokens["accent"],
             "font": tokens.get("font", "")}, "dark")
    bg_h, bg_l, bg_s = _hls(tokens["background"])
    ink_h, ink_l, ink_s = _hls(tokens["ink"])
    background = _from_hls(bg_h, min(0.13, max(0.07, 1 - bg_l)),
                           min(bg_s, 0.45))
    ink = _from_hls(ink_h, min(0.96, max(0.88, 1 - ink_l)),
                    min(ink_s, 0.30))
    return _complete_tokens(
        {"background": background, "ink": ink,
         "accent": tokens["accent"], "font": tokens.get("font", "")},
        "dark")


def _skin(name):
    canon = _comp.normalize_skin(name)
    if canon is None:
        raise ValueError(
            f"unknown skin {name!r}; built-in skins: "
            + ", ".join(sorted(_comp.SKINS)))
    return canon


def light_tokens(skin):
    """The skin's light tokens, completed with surface/muted/etc."""
    canon = _skin(skin)
    return _complete_tokens(dict(_comp.SKINS[canon]["tokens"]), "light")


def dark_tokens(skin):
    """The skin's dark tokens: derived, plus documented overrides."""
    canon = _skin(skin)
    derived = derive_dark_tokens(_comp.SKINS[canon]["tokens"])
    override = DARK_OVERRIDES.get(canon)
    if not override:
        return derived
    merged = {**derived, **override}
    # Re-complete around the override so muted/border/error/on_*
    # are fitted to the overridden grounds, not the derived ones.
    return _complete_tokens(
        {"background": merged["background"], "ink": merged["ink"],
         "accent": merged["accent"], "surface": merged["surface"],
         "font": merged["font"]}, "dark")


def skin_tokens(skin, mode="light"):
    if mode not in ("light", "dark"):
        raise ValueError(f"mode must be light|dark, got {mode!r}")
    return light_tokens(skin) if mode == "light" else dark_tokens(skin)


# (foreground, background, minimum, kind) -- kind "text" is held to
# 4.5:1; "non-text" is the documented WCAG 1.4.11 exception at 3:1.
_PAIRS = (
    ("ink", "background", CONTRAST_MIN, "text"),
    ("ink", "surface", CONTRAST_MIN, "text"),
    ("muted", "background", CONTRAST_MIN, "text"),
    ("muted", "surface", CONTRAST_MIN, "text"),
    ("accent", "background", CONTRAST_MIN, "text"),
    ("accent", "surface", CONTRAST_MIN, "text"),
    ("on_accent", "accent", CONTRAST_MIN, "text"),
    ("error", "background", CONTRAST_MIN, "text"),
    ("error", "surface", CONTRAST_MIN, "text"),
    ("on_error", "error", CONTRAST_MIN, "text"),
    ("focus", "background", CONTRAST_MIN, "text"),
    ("focus", "surface", CONTRAST_MIN, "text"),
    ("border", "background", BORDER_CONTRAST_MIN, "non-text"),
    ("border", "surface", BORDER_CONTRAST_MIN, "non-text"),
)


def contrast_pairs(tokens):
    """Every checked pair for a completed token set, with ratios."""
    out = []
    for fg, bg, minimum, kind in _PAIRS:
        ratio = contrast_ratio(tokens[fg], tokens[bg])
        out.append({
            "pair": f"{fg}/{bg}", "foreground": tokens[fg],
            "background": tokens[bg], "ratio": round(ratio, 2),
            "minimum": minimum, "kind": kind,
            "passed": ratio >= minimum,
        })
    return out


def contrast_report(skin):
    """{skin, light: {tokens, pairs, passed}, dark: {...}}."""
    canon = _skin(skin)
    report = {"skin": canon}
    for mode in ("light", "dark"):
        tokens = skin_tokens(canon, mode)
        pairs = contrast_pairs(tokens)
        report[mode] = {"tokens": tokens, "pairs": pairs,
                        "passed": all(p["passed"] for p in pairs)}
    report["passed"] = report["light"]["passed"] and \
        report["dark"]["passed"]
    return report


def all_contrast_reports():
    return {skin: contrast_report(skin) for skin in _comp.SKINS}


_TOKEN_VARS = (
    ("background", "--bg"), ("surface", "--surface"), ("ink", "--ink"),
    ("muted", "--muted"), ("accent", "--accent"),
    ("on_accent", "--on-accent"), ("border", "--border"),
    ("focus", "--focus"), ("error", "--error"),
    ("on_error", "--on-error"),
)


def _token_decls(tokens):
    return "".join(f"{var}:{tokens[key]};" for key, var in _TOKEN_VARS)


def dark_css(skin=None, tokens=None, mode="auto", light=None):
    """Dark token CSS. mode auto: prefers-color-scheme media query
    plus a [data-theme=dark] explicit override (and light reset);
    mode always: dark tokens on :root unconditionally."""
    if tokens is None:
        if skin is None:
            raise ValueError("dark_css needs a skin or dark tokens")
        tokens = dark_tokens(skin)
        if light is None:
            light = light_tokens(skin)
    decls = _token_decls(tokens) + "color-scheme:dark;"
    if mode == "always":
        return f"/*w:variant:dark*/\n:root{{{decls}}}\n/*/w:variant:dark*/"
    if mode != "auto":
        raise ValueError(f"dark mode must be auto|always, got {mode!r}")
    return (
        "/*w:variant:dark*/\n"
        f"@media (prefers-color-scheme:dark){{:root{{{decls}}}}}\n"
        f':root[data-theme="dark"]{{{decls}}}\n'
        + (f':root[data-theme="light"]{{{_token_decls(light)}'
           'color-scheme:light}\n' if light else
           ':root[data-theme="light"]{color-scheme:light}\n') +
        "/*/w:variant:dark*/")


_DARK_VALUES = {
    "auto": "auto", "system": "auto", "true": "always",
    "always": "always", "dark": "always", "false": "never",
    "never": "never", "light": "never", "off": "never", "no": "never",
    "yes": "always",
}


def normalize_dark(value):
    """'auto' | 'always' | 'never' | None (invalid). Booleans map
    True->always, False->never; absent is the caller's default."""
    if isinstance(value, bool):
        return "always" if value else "never"
    if value is None:
        return None
    return _DARK_VALUES.get(str(value).strip().lower())


def dark_error(fields):
    """Checker-facing validation (W021-style): None or message."""
    if "dark" not in fields:
        return None
    if normalize_dark(fields["dark"]) is not None:
        return None
    return (f"dark {fields['dark']!r} is not a dark-mode setting; "
            "use dark: auto, dark: true or dark: false")


# ---------------------------------------------------------------- density

DENSITIES = {
    # spacing/font/control multipliers over the skin's own vars.
    # Compact's control multiplier would take technical (44px) to
    # 38.5px; the 40px floor in apply_density is what stops it.
    "compact": {"spacing": 0.75, "font": 0.9375, "control": 0.875,
                "label": "Compact"},
    "comfortable": {"spacing": 1.0, "font": 1.0, "control": 1.0,
                    "label": "Comfortable"},
    "spacious": {"spacing": 1.25, "font": 1.0625, "control": 1.125,
                 "label": "Spacious"},
}
_DENSITY_ALIASES = {
    "dense": "compact", "tight": "compact", "small": "compact",
    "default": "comfortable", "normal": "comfortable",
    "regular": "comfortable", "medium": "comfortable",
    "roomy": "spacious", "large": "spacious", "relaxed": "spacious",
}
DEFAULT_DENSITY = "comfortable"
_SPACING_VARS = ("--w-pad", "--w-pad-x", "--w-gap")


def normalize_density(value):
    if value is None or isinstance(value, bool):
        return None
    key = str(value).strip().lower()
    if key in DENSITIES:
        return key
    return _DENSITY_ALIASES.get(key)


def density_error(fields):
    if "density" not in fields:
        return None
    if normalize_density(fields["density"]) is not None:
        return None
    return (f"density {fields['density']!r} is not a density; use "
            "density: compact, comfortable or spacious")


def _px_value(value):
    m = re.fullmatch(r"(-?[\d.]+)px", str(value).strip())
    return float(m.group(1)) if m else None


def _snap4(px, minimum=4, tie_up=False):
    """Nearest 4px-grid value, never below ``minimum``. Ties break
    toward the density direction (compact down, spacious up) so a
    density change never silently cancels itself on a tie."""
    import math
    q = px / 4
    n = math.floor(q + 0.5) if tie_up else math.ceil(q - 0.5)
    return max(minimum, n * 4)


def apply_density(vars_, density):
    """Scale a skin vars dict by a density. Returns a new dict.

    Spacing vars snap to the 4px grid; control height snaps too but
    is floored at TAP_FLOOR_PX (40px) in every density -- compact
    must never shrink a tap target below it. Adds --w-font-scale,
    --w-tap-target (== floored control height) and --w-density.
    Non-px vars (radius 999px pills excepted: radii are shape, not
    density, and are left alone) pass through untouched.
    """
    canon = normalize_density(density)
    if canon is None:
        raise ValueError(
            f"unknown density {density!r}; use "
            + ", ".join(DENSITIES))
    mult = DENSITIES[canon]
    tie_up = canon == "spacious"
    out = dict(vars_)
    for var in _SPACING_VARS:
        px = _px_value(out.get(var, ""))
        if px is not None:
            out[var] = f"{_snap4(px * mult['spacing'], minimum=8, tie_up=tie_up)}px"
    cell = out.get("--w-cell-pad", "")
    parts = [_px_value(p) for p in str(cell).split()]
    if parts and all(p is not None for p in parts):
        out["--w-cell-pad"] = " ".join(
            f"{_snap4(p * mult['spacing'], minimum=4, tie_up=tie_up)}px"
            for p in parts)
    control = _px_value(out.get("--w-control-h", ""))
    if control is not None:
        floored = max(TAP_FLOOR_PX, _snap4(control * mult["control"],
                                           minimum=0, tie_up=tie_up))
        out["--w-control-h"] = f"{floored}px"
        out["--w-tap-target"] = f"{floored}px"
    out["--w-font-scale"] = f"{mult['font']:g}"
    out["--w-density"] = canon
    return out


def density_vars(skin, density=DEFAULT_DENSITY):
    """A skin's vars at a density (see apply_density)."""
    return apply_density(_comp.SKINS[_skin(skin)]["vars"], density)


def density_css(skin, density=DEFAULT_DENSITY):
    """Density vars as a :root block (only density-owned vars, so it
    can layer over the skin base the generator already emits)."""
    canon = normalize_density(density)
    if canon is None:
        raise ValueError(f"unknown density {density!r}")
    base = _comp.SKINS[_skin(skin)]["vars"]
    scaled = apply_density(base, canon)
    owned = [v for v in scaled
             if v not in base or scaled[v] != base[v]]
    decls = "".join(f"{v}:{scaled[v]};" for v in owned
                    if v != "--w-density")
    return (f"/*w:variant:density:{canon}*/\n"
            f':root[data-density="{canon}"]{{{decls}}}\n'
            f"/*/w:variant:density:{canon}*/")


# -------------------------------------------------------------------- RTL

# Intentionally physical rules that survive conversion/audit by
# default. Each is a substring matched against "selector {prop:value}".
RTL_ALLOWLIST = (
    # The skip link is parked off-canvas above; its inline offset is
    # a fixed reveal position, converted separately if desired.
    ".w-skip",
    # Scrollbar geometry has no inline axis.
    "::-webkit-scrollbar",
)

_INLINE_PROPS = {}
for _base in ("margin", "padding", "border"):
    _INLINE_PROPS[f"{_base}-left"] = f"{_base}-inline-start"
    _INLINE_PROPS[f"{_base}-right"] = f"{_base}-inline-end"
    for _part in ("width", "style", "color"):
        if _base == "border":
            _INLINE_PROPS[f"border-left-{_part}"] = \
                f"border-inline-start-{_part}"
            _INLINE_PROPS[f"border-right-{_part}"] = \
                f"border-inline-end-{_part}"
_INLINE_PROPS.update({
    "left": "inset-inline-start",
    "right": "inset-inline-end",
    "border-top-left-radius": "border-start-start-radius",
    "border-top-right-radius": "border-start-end-radius",
    "border-bottom-left-radius": "border-end-start-radius",
    "border-bottom-right-radius": "border-end-end-radius",
})
_VALUE_PROPS = {  # property -> {physical value: logical value}
    "text-align": {"left": "start", "right": "end"},
    "float": {"left": "inline-start", "right": "inline-end"},
    "clear": {"left": "inline-start", "right": "inline-end"},
}
_SHORTHANDS = {  # 4-value physical shorthand -> (block, inline) pair
    "margin": ("margin-block", "margin-inline"),
    "padding": ("padding-block", "padding-inline"),
    "inset": ("inset-block", "inset-inline"),
    "border-width": ("border-block-width", "border-inline-width"),
    "border-style": ("border-block-style", "border-inline-style"),
    "border-color": ("border-block-color", "border-inline-color"),
}
_DECL_RE = re.compile(
    r"(?<![\w-])([a-zA-Z-]+)\s*:\s*([^;{}]+?)\s*(;|(?=\})|(?=$))")


def _split_values(value):
    """Top-level whitespace split (calc()/var() stay whole)."""
    parts, depth, cur = [], 0, ""
    for ch in value.strip():
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch.isspace() and depth == 0:
            if cur:
                parts.append(cur)
                cur = ""
        else:
            cur += ch
    if cur:
        parts.append(cur)
    return parts


def _convert_decl(prop, value):
    """One declaration -> list of (prop, value) logical equivalents,
    or None if already logical/symmetric."""
    low = prop.lower()
    clean = value.strip()
    important = ""
    if clean.lower().endswith("!important"):
        important = " !important"
        clean = clean[: -len("!important")].strip()
    if low in _INLINE_PROPS:
        return [(_INLINE_PROPS[low], clean + important)]
    if low in _VALUE_PROPS and clean.lower() in _VALUE_PROPS[low]:
        return [(low, _VALUE_PROPS[low][clean.lower()] + important)]
    if low in _SHORTHANDS:
        vals = _split_values(clean)
        # 1-3 values are inline-symmetric already; 4 values are
        # top/right/bottom/left and only need rewriting when the
        # inline sides actually differ.
        if len(vals) == 4 and vals[1] != vals[3]:
            block, inline = _SHORTHANDS[low]
            return [(block, f"{vals[0]} {vals[2]}{important}"),
                    (inline, f"{vals[3]} {vals[1]}{important}")]
        return None
    if low == "border-radius":
        vals = _split_values(clean.split("/")[0])
        if len(vals) == 4 and len(set(vals)) > 1 and "/" not in clean:
            # TL TR BR BL -> start-start, start-end, end-end, end-start
            corners = ("border-start-start-radius",
                       "border-start-end-radius",
                       "border-end-end-radius",
                       "border-end-start-radius")
            return [(c, v + important) for c, v in zip(corners, vals)]
        return None
    # background-position has no logical keywords in shipping CSS;
    # leave it physical for find_physical_properties to flag.
    return None


def _protect(css):
    """Replace comments/strings with placeholders so conversion and
    audit never rewrite inside them, and a brace/semicolon inside a
    string cannot break block parsing. Returns (protected, restore)
    where restore(text) puts the originals back."""
    pattern = re.compile(r"(/\*.*?\*/|\"(?:[^\"\\]|\\.)*\""
                         r"|'(?:[^'\\]|\\.)*')", re.S)
    saved = []

    def stash(m):
        saved.append(m.group(0))
        return f"\x00{len(saved) - 1}\x00"

    protected = pattern.sub(stash, css)

    def restore(text):
        return re.sub(r"\x00(\d+)\x00",
                      lambda m: saved[int(m.group(1))], text)

    return protected, restore


def _allowlisted(text, allowlist):
    return any(a and a in text for a in allowlist)


def convert_rtl(css, allowlist=RTL_ALLOWLIST):
    """Rewrite physical inline-axis CSS to logical properties.

    Rules whose selector matches the allowlist are left untouched.
    Symmetric shorthands, block-axis properties (top/bottom) and
    already-logical CSS pass through unchanged, so conversion is
    idempotent.
    """
    def convert_block(text):
        # Split into selector{body} chunks at top level; nested
        # @media bodies recurse through the same path.
        out, i = [], 0
        while i < len(text):
            brace = text.find("{", i)
            if brace == -1:
                out.append(text[i:])
                break
            depth, j = 1, brace + 1
            while j < len(text) and depth:
                depth += {"{": 1, "}": -1}.get(text[j], 0)
                j += 1
            selector, body = text[i:brace], text[brace + 1:j - 1]
            if "{" in body:  # @media/@supports: recurse
                out.append(selector + "{" + convert_block(body) + "}")
            elif _allowlisted(selector, allowlist):
                out.append(selector + "{" + body + "}")
            else:
                def repl(m):
                    converted = _convert_decl(m.group(1), m.group(2))
                    if converted is None:
                        return m.group(0)
                    return ";".join(f"{p}:{v}" for p, v in converted) \
                        + m.group(3)
                out.append(selector + "{"
                           + _DECL_RE.sub(repl, body) + "}")
            i = j
        return "".join(out)

    css, restore = _protect(css)
    if "{" not in css:  # bare declaration list (inline style)
        def repl(m):
            converted = _convert_decl(m.group(1), m.group(2))
            if converted is None:
                return m.group(0)
            return ";".join(f"{p}:{v}" for p, v in converted) \
                + m.group(3)
        return restore(_DECL_RE.sub(repl, css))
    return restore(convert_block(css))


def find_physical_properties(css, allowlist=RTL_ALLOWLIST):
    """Audit: physical inline-axis declarations still in ``css``.

    Returns [{selector, property, value, suggestion}]. Allowlisted
    selectors are skipped. This is the checker's evidence list --
    empty means the CSS is direction-agnostic.
    """
    findings = []

    def scan(text):
        i = 0
        while i < len(text):
            brace = text.find("{", i)
            if brace == -1:
                return
            depth, j = 1, brace + 1
            while j < len(text) and depth:
                depth += {"{": 1, "}": -1}.get(text[j], 0)
                j += 1
            selector = text[i:brace].strip()
            body = text[brace + 1:j - 1]
            if "{" in body:
                scan(body)
            elif not _allowlisted(selector, allowlist):
                for m in _DECL_RE.finditer(body):
                    prop, value = m.group(1).lower(), m.group(2).strip()
                    converted = _convert_decl(prop, value)
                    if converted is not None:
                        findings.append({
                            "selector": selector, "property": prop,
                            "value": value,
                            "suggestion": "; ".join(
                                f"{p}:{v}" for p, v in converted),
                        })
                    elif prop == "background-position" and re.search(
                            r"\b(left|right)\b", value):
                        findings.append({
                            "selector": selector, "property": prop,
                            "value": value,
                            "suggestion": "background-position has no "
                            "logical keyword; use a [dir=rtl] override "
                            "or a percentage position",
                        })
            i = j

    code, _restore = _protect(css)
    if "{" not in code:
        code = "[inline]{" + code + "}"
    scan(code)
    return findings


def rtl_css():
    """dir=rtl rules for the pieces logical properties cannot flip:
    directional glyphs and the toggle knob's physical translate."""
    return """/*w:variant:rtl*/
[dir="rtl"] .w-caret,[dir="rtl"] [data-w-flip]{transform:scaleX(-1)}
[dir="rtl"] .w-toggle[aria-checked="true"] .w-toggle-knob{transform:translateX(-24px)}
[dir="rtl"] .w-toasts{inset-inline-end:16px;inset-inline-start:auto}
[dir="rtl"] input,[dir="rtl"] textarea{unicode-bidi:plaintext}
[dir="rtl"] .w-table th,[dir="rtl"] .w-table td{text-align:start}
/*/w:variant:rtl*/"""


RTL_LANGUAGES = frozenset({
    "ar", "arc", "az", "ckb", "dv", "fa", "ha", "he", "khw", "ks",
    "ku", "ps", "sd", "ug", "ur", "yi",
})


def direction_for_language(lang):
    """'rtl' for RTL primary language subtags, else 'ltr'."""
    primary = re.split(r"[-_]", str(lang or "").strip().lower())[0]
    return "rtl" if primary in RTL_LANGUAGES else "ltr"


_RTL_VALUES = {
    "auto": "auto", "true": "rtl", "rtl": "rtl", "yes": "rtl",
    "false": "ltr", "ltr": "ltr", "no": "ltr", "off": "ltr",
}


def normalize_rtl(value):
    """'auto' | 'rtl' | 'ltr' | None (invalid)."""
    if isinstance(value, bool):
        return "rtl" if value else "ltr"
    if value is None:
        return None
    return _RTL_VALUES.get(str(value).strip().lower())


def rtl_error(fields):
    """Checker-facing validation for rtl:/direction: fields."""
    for key in ("rtl", "direction"):
        if key in fields and normalize_rtl(fields[key]) is None:
            return (f"{key} {fields[key]!r} is not a direction "
                    "setting; use rtl: auto, rtl: true or "
                    "direction: rtl|ltr")
    return None


# ---------------------------------------------------------- reduced motion

def reduced_motion_css():
    """Media-query block disabling Whole motion. Durations collapse
    to 0.01ms (not `none`) so transition/animation end events still
    fire for component JS that listens for them; --w-motion zeroes
    so token-driven transitions stop at the source."""
    return """/*w:variant:reduced-motion*/
@media (prefers-reduced-motion:reduce){
:root{--w-motion:0ms}
*,*::before,*::after{animation-duration:0.01ms!important;
animation-iteration-count:1!important;
transition-duration:0.01ms!important;scroll-behavior:auto!important}
}
/*/w:variant:reduced-motion*/"""


def reduced_motion_js():
    """matchMedia snippet for generator JS: WholeMotion.reduced is
    live (updates on OS setting change), onChange subscribes."""
    return """//w:variant:reduced-motion
var WholeMotion = (function () {
  var query = (typeof window !== "undefined" && window.matchMedia)
    ? window.matchMedia("(prefers-reduced-motion: reduce)") : null;
  var api = { reduced: !!(query && query.matches) };
  api.onChange = function (fn) {
    if (!query) return function () {};
    var handler = function (event) { api.reduced = !!event.matches; fn(api.reduced); };
    if (query.addEventListener) query.addEventListener("change", handler);
    else if (query.addListener) query.addListener(handler);
    return function () {
      if (query.removeEventListener) query.removeEventListener("change", handler);
      else if (query.removeListener) query.removeListener(handler);
    };
  };
  if (query) api.onChange(function () {});
  return api;
})();
//w:/variant:reduced-motion"""


_MOTION_DECL_RE = re.compile(
    r"(?<![\w-])(transition|animation)(-[a-z-]+)?\s*:\s*([^;{}]+)")


def _strip_comments(css):
    return re.sub(r"/\*.*?\*/", "", css or "", flags=re.S)


def _media_blocks(css, feature):
    """(block bodies, css with those blocks removed) for @media
    queries mentioning ``feature``."""
    css = _strip_comments(css)
    bodies, rest, i = [], [], 0
    pattern = re.compile(r"@media[^{]*\{")
    while True:
        m = pattern.search(css, i)
        if not m:
            rest.append(css[i:])
            break
        depth, j = 1, m.end()
        while j < len(css) and depth:
            depth += {"{": 1, "}": -1}.get(css[j], 0)
            j += 1
        if feature in css[m.start():m.end()].lower():
            bodies.append(css[m.end():j - 1])
            rest.append(css[i:m.start()])
        else:
            rest.append(css[i:j])
        i = j
    return bodies, "".join(rest)


def has_reduced_motion_guard(css):
    """True when a prefers-reduced-motion block actually disables
    transitions/animations (none, or near-zero duration), not merely
    mentions the query."""
    bodies, _ = _media_blocks(css or "", "prefers-reduced-motion")
    for body in bodies:
        low = re.sub(r"\s+", "", body.lower())
        disables = (
            "transition:none" in low or "animation:none" in low
            or "transition-duration:0" in low
            or "animation-duration:0" in low
            or "--w-motion:0" in low)
        if disables:
            return True
    return False


def unguarded_motion(css, js=None):
    """Motion that runs without a reduced-motion guard.

    Returns [{kind, evidence}] -- CSS transition/animation
    declarations outside the guard block (when no effective guard
    exists), plus JS animation entry points with no matchMedia
    reduced-motion check. Empty list means guarded or motionless.
    """
    findings = []
    css = _strip_comments(css)
    _, outside = _media_blocks(css, "prefers-reduced-motion")
    motion = []
    for m in _MOTION_DECL_RE.finditer(outside):
        value = m.group(3).strip().lower()
        if value in ("none", "0", "0ms", "0s") or \
                value.startswith(("none ", "none;", "none!")):
            continue
        if m.group(2) in ("-duration",) and \
                re.fullmatch(r"0(\.0+1?)?m?s(!important)?", value):
            continue
        motion.append(m.group(0).strip()[:80])
    if motion and not has_reduced_motion_guard(css):
        findings.append({
            "kind": "css", "count": len(motion),
            "evidence": motion[:5],
        })
    if js:
        js_motion = [name for name in
                     ("requestAnimationFrame", ".animate(",
                      "scrollIntoView({behavior")
                     if name in js]
        # scrollIntoView smooth only counts when smooth is named.
        if "scrollIntoView({behavior" in js_motion and \
                "smooth" not in js:
            js_motion.remove("scrollIntoView({behavior")
        guarded = "prefers-reduced-motion" in js and "matchMedia" in js
        if js_motion and not guarded:
            findings.append({
                "kind": "js", "count": len(js_motion),
                "evidence": js_motion,
            })
    return findings


# ------------------------------------------------------------------- print

_PRINT_HIDE = ("nav", ".w-toasts", ".w-menu-wrap", ".w-skip",
               ".w-portal", ".w-modal-back", "[data-w-print-hide]",
               "button", ".w-tablist", ".w-slider", ".w-toggle")


def print_css(skin=None, tokens=None):
    """@media print stylesheet generated from tokens: black on
    white, chrome/actions hidden, tables expanded (no scroll clip,
    repeating header), page-break discipline, link URLs shown.
    The skin contributes font + border width only; colour is
    deliberately not the skin's -- print is black on white."""
    font = ""
    border = "1px"
    if tokens and tokens.get("font"):
        font = tokens["font"]
    if skin is not None:
        canon = _skin(skin)
        font = font or _comp.SKINS[canon]["tokens"]["font"]
        border = _comp.SKINS[canon]["vars"]["--w-border"]
    hide = ",".join(_PRINT_HIDE)
    font_decl = f"font-family:{font};" if font else ""
    return f"""/*w:variant:print*/
@media print{{
@page{{margin:16mm}}
body{{background:#FFFFFF;color:#000000;{font_decl}}}
{hide}{{display:none!important}}
section,article{{background:#FFFFFF;color:#000000;
border:{border} solid #000000;break-inside:avoid}}
h1,h2,h3{{color:#000000;break-after:avoid}}
a{{color:#000000;text-decoration:underline}}
a[href^="http"]::after{{content:" (" attr(href) ")"}}
.w-table-wrap{{overflow:visible}}
table{{width:100%;border-collapse:collapse}}
thead{{display:table-header-group}}
tr{{break-inside:avoid}}
th,td{{border:1px solid #000000;color:#000000;background:#FFFFFF}}
input,textarea{{border:1px solid #000000;color:#000000;
background:#FFFFFF}}
*{{box-shadow:none!important;print-color-adjust:economy;
-webkit-print-color-adjust:economy}}
}}
/*/w:variant:print*/"""


def print_gaps(css):
    """What a print stylesheet is missing: [] when complete.
    Checks the block exists, hides nav/actions, expands tables,
    forces black on white and sets page breaks."""
    bodies, _ = _media_blocks(css or "", "print")
    if not bodies:
        return ["no @media print block"]
    body = "\n".join(bodies)
    low = re.sub(r"\s+", "", body.lower())
    gaps = []
    if "nav" not in body or "display:none" not in low:
        gaps.append("print block does not hide nav/actions")
    if "overflow:visible" not in low and "table" not in body:
        gaps.append("print block does not expand tables")
    if "#000" not in low and "color:black" not in low:
        gaps.append("print block does not force black text")
    if "#fff" not in low and "background:white" not in low and \
            "background:#ffffff" not in low:
        gaps.append("print block does not force a white ground")
    if "break-inside" not in low and "page-break" not in low:
        gaps.append("print block sets no page-break rules")
    return gaps


def has_print_stylesheet(css):
    return not print_gaps(css)


# --------------------------------------------------------- checker (V0xx)

def _diag(code, severity, node, message, impact, repair):
    return {"code": code, "severity": severity, "node": node,
            "message": message, "impact": [impact], "repair": repair}


def check_dark_contrast(skin=None, tokens=None, node="design:html"):
    """V013: dark (and light, when tokens given) contrast pairs.

    With a skin, both modes are verified -- a dark variant is only
    shippable if the light skin it pairs with still passes. With
    explicit tokens, that completed set is verified as-is.
    """
    diags = []
    if tokens is not None:
        missing = [k for k, _ in _TOKEN_VARS if k not in tokens]
        if missing:
            raise ValueError(
                f"token set missing {missing}; pass a completed set "
                "from light_tokens/dark_tokens/derive_dark_tokens")
        sets = [(tokens.get("mode", "dark"), tokens)]
    else:
        canon = _skin(skin or _comp.DEFAULT_SKIN)
        sets = [(mode, skin_tokens(canon, mode))
                for mode in ("light", "dark")]
    for mode, token_set in sets:
        for pair in contrast_pairs(token_set):
            if pair["passed"]:
                continue
            diags.append(_diag(
                "V013", "error", node,
                f"{mode} {pair['pair']} contrast {pair['ratio']:.2f}:1 "
                f"({pair['foreground']} on {pair['background']}) is "
                f"below {pair['minimum']}:1",
                "text or controls in this mode are unreadable for "
                "many users",
                "Adjust the token lightness (hue kept) until the "
                f"pair reaches {pair['minimum']}:1, or declare an "
                "explicit dark override in DARK_OVERRIDES with the "
                "reason derivation fails."))
    return diags


def _tap_targets_from_css(css):
    """(selector, px) for min-height/height on interactive rules and
    --w-control-h/--w-tap-target vars."""
    out = []
    for m in re.finditer(r"--w-(?:control-h|tap-target)\s*:\s*"
                         r"([\d.]+)px", css or ""):
        out.append((":root var", float(m.group(1))))
    for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", css or ""):
        selector, body = m.group(1).strip(), m.group(2)
        if not re.search(r"(^|[\s>+~,.#])(button|a|input|select|"
                         r"textarea|w-tab|w-option|w-day|w-menu-item)",
                         selector):
            continue
        for prop in ("min-height", "height"):
            mm = re.search(prop + r"\s*:\s*([\d.]+)px", body)
            if mm:
                out.append((selector, float(mm.group(1))))
                break
    return out


def check_density(vars_or_css=None, skin=None, density=None,
                  node="design:html"):
    """V014: density tap-target floor. Below 40px is an error in
    any density; 40-43px warns (platform guidance is 44px) except
    in compact, where 40px is the declared, floored tradeoff."""
    targets = []
    if isinstance(vars_or_css, dict):
        for var in ("--w-control-h", "--w-tap-target"):
            px = _px_value(vars_or_css.get(var, ""))
            if px is not None:
                targets.append((var, px))
        density = density or vars_or_css.get("--w-density")
    elif isinstance(vars_or_css, str):
        targets = _tap_targets_from_css(vars_or_css)
    if skin is not None:
        canon_density = normalize_density(density) or DEFAULT_DENSITY
        scaled = density_vars(skin, canon_density)
        targets.append(("--w-control-h",
                        _px_value(scaled["--w-control-h"])))
        density = canon_density
    canon = normalize_density(density) if density else None
    diags = []
    for where, px in targets:
        if px < TAP_FLOOR_PX:
            diags.append(_diag(
                "V014", "error", node,
                f"tap target {where} is {px:g}px, below the "
                f"{TAP_FLOOR_PX}px density floor",
                "targets this small are routinely mis-tapped, "
                "compact density included",
                f"Floor control height at {TAP_FLOOR_PX}px "
                "(apply_density does this); compact spacing may "
                "shrink, tap targets may not."))
        elif px < TAP_GUIDANCE_PX and canon != "compact":
            diags.append(_diag(
                "V014", "warning", node,
                f"tap target {where} is {px:g}px, below the "
                f"{TAP_GUIDANCE_PX}px platform guidance",
                "small targets are slower and error-prone on touch",
                "Raise control height to 44px, or declare "
                "density: compact to accept the 40px floor "
                "explicitly."))
    return diags


def check_rtl(css, declared=False, allowlist=RTL_ALLOWLIST,
              node="design:html"):
    """V015: physical inline-axis CSS. Error when RTL is declared
    (the product promised direction support), warning otherwise."""
    findings = find_physical_properties(css or "", allowlist)
    if not findings:
        return []
    shown = "; ".join(
        f"{f['selector']} {{{f['property']}:{f['value']}}}"
        for f in findings[:5])
    return [_diag(
        "V015", "error" if declared else "warning", node,
        f"{len(findings)} physical inline-axis declaration(s) "
        f"will not flip in RTL: {shown}",
        "layout stays left-anchored for RTL readers; menus, "
        "toasts and alignment land on the wrong side",
        "Run convert_rtl() over generated CSS (logical "
        "properties), or allowlist a rule that is intentionally "
        "physical with the reason recorded.")]


def check_reduced_motion(css, js=None, node="design:html"):
    """V016: motion CSS/JS without a reduced-motion guard."""
    findings = unguarded_motion(css, js)
    diags = []
    for finding in findings:
        diags.append(_diag(
            "V016", "error", node,
            f"{finding['kind']} motion runs without a "
            f"prefers-reduced-motion guard: "
            + ", ".join(finding["evidence"]),
            "users who request reduced motion still get animated "
            "transitions (vestibular risk, WCAG 2.3.3/2.2.2)",
            "Emit reduced_motion_css() with the bundle and gate "
            "JS animation on WholeMotion.reduced "
            "(reduced_motion_js())."))
    return diags


def check_print(css, required=False, node="design:html"):
    """V017: print stylesheet presence/completeness. Error only
    when the product declares print support; warning otherwise."""
    gaps = print_gaps(css or "")
    if not gaps:
        return []
    return [_diag(
        "V017", "error" if required else "warning", node,
        "print stylesheet incomplete: " + "; ".join(gaps),
        "printing the app wastes ink on chrome, clips tables "
        "and breaks pages mid-row",
        "Emit print_css(skin) with the bundle (black on white, "
        "nav/actions hidden, tables expanded, page breaks set).")]


def check_visual_variants(css="", js=None, skin=None, density=None,
                          rtl_declared=False, print_required=False,
                          node="design:html"):
    """Aggregate V013-V017 for the coordinator's visual checker.
    Dark contrast runs when a skin is known; the CSS checks always
    run on whatever CSS was emitted."""
    diags = []
    if skin is not None:
        diags += check_dark_contrast(skin=skin, node=node)
        diags += check_density(skin=skin, density=density, node=node)
    diags += check_density(css, density=density, node=node)
    diags += check_rtl(css, declared=rtl_declared, node=node)
    diags += check_reduced_motion(css, js, node=node)
    diags += check_print(css, required=print_required, node=node)
    seen, unique = set(), []
    for diag in diags:
        key = (diag["code"], diag["severity"], diag["message"])
        if key not in seen:
            seen.add(key)
            unique.append(diag)
    return unique


# ------------------------------------------------------- design fields

def parse_variant_fields(fields):
    """Design-node variant fields -> {dark, density, rtl, errors}.

    Defaults: dark auto, density comfortable, rtl auto. Invalid
    values collect checker-style error strings and fall back to the
    default, mirroring components.plan()'s never-guess-silently
    split: checker refuses, generation still runs.
    """
    fields = fields or {}
    errors = [e for e in (dark_error(fields), density_error(fields),
                          rtl_error(fields)) if e]
    rtl_raw = fields.get("rtl", fields.get("direction"))
    if "rtl" in fields and "direction" in fields:
        a, b = normalize_rtl(fields["rtl"]), \
            normalize_rtl(fields["direction"])
        if a and b and a != "auto" and b != "auto" and a != b:
            errors.append(
                f"rtl {fields['rtl']!r} and direction "
                f"{fields['direction']!r} disagree; declare one")
    return {
        "dark": normalize_dark(fields.get("dark")) or "auto",
        "density": normalize_density(fields.get("density"))
                   or DEFAULT_DENSITY,
        "rtl": normalize_rtl(rtl_raw) or "auto",
        "errors": errors,
    }


def variant_css(skin, dark="auto", density=DEFAULT_DENSITY,
                rtl="auto", reduced_motion=True, print_=True,
                base_css=None):
    """Assembled variant CSS for one skin, marker-delimited.

    ``base_css`` (the component bundle) is RTL-converted and
    prepended when rtl resolves to rtl/auto-with-conversion: logical
    properties are correct in LTR too, so conversion is safe to
    always apply when base_css is given and rtl is not ltr.
    """
    canon = _skin(skin)
    parts = []
    if base_css is not None:
        parts.append(convert_rtl(base_css)
                     if normalize_rtl(rtl) != "ltr" else base_css)
    dark_mode = normalize_dark(dark) or "auto"
    if dark_mode != "never":
        parts.append(dark_css(canon, mode="always"
                              if dark_mode == "always" else "auto"))
    if normalize_density(density) not in (None, DEFAULT_DENSITY):
        parts.append(density_css(canon, density))
    if normalize_rtl(rtl) != "ltr":
        parts.append(rtl_css())
    if reduced_motion:
        parts.append(reduced_motion_css())
    if print_:
        parts.append(print_css(canon))
    return "\n".join(parts)


def gallery_variant_sections(skins=None):
    """HTML fragment for the skins gallery: per skin, light/dark
    swatches with measured contrast, density control heights, and
    the variant contract. Coordinator inserts this after each
    skin's iframe section (see COORDINATOR_WIRING)."""
    chosen = [_skin(s) for s in skins] if skins else list(_comp.SKINS)
    sections = []
    for skin in chosen:
        report = contrast_report(skin)
        rows = []
        for mode in ("light", "dark"):
            tokens = report[mode]["tokens"]
            pairs = {p["pair"]: p["ratio"]
                     for p in report[mode]["pairs"]}
            rows.append(
                f'<tr data-variant-mode="{mode}">'
                f"<td>{mode}</td>"
                f'<td style="background:{tokens["background"]};'
                f'color:{tokens["ink"]}">Aa '
                f'{tokens["background"]}/{tokens["ink"]}</td>'
                f'<td style="background:{tokens["accent"]};'
                f'color:{tokens["on_accent"]}">accent '
                f'{tokens["accent"]}</td>'
                f"<td>ink/bg {pairs['ink/background']:.2f}:1, "
                f"accent/bg {pairs['accent/background']:.2f}:1, "
                f"on-accent {pairs['on_accent/accent']:.2f}:1</td>"
                "</tr>")
        densities = ", ".join(
            f"{name} {density_vars(skin, name)['--w-control-h']}"
            for name in DENSITIES)
        sections.append(
            f'<section data-variant-skin="{skin}">'
            f"<h3>{html.escape(_comp.SKINS[skin]['label'])} "
            "variants</h3>"
            "<table><thead><tr><th>Mode</th><th>Ground/ink</th>"
            "<th>Accent</th><th>Measured contrast</th></tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table>"
            f"<p>Density control heights: {densities} "
            f"(compact floored at {TAP_FLOOR_PX}px). "
            "RTL: logical properties + dir=rtl rules. "
            "Reduced motion and print stylesheets emitted with "
            "the bundle.</p></section>")
    return "\n".join(sections)


COORDINATOR_WIRING = """\
Whole v0.8 Lane 5 coordinator wiring (visual_variants.py is pure;
nothing below is done inside this module):

1. Checker (checker.py, design-node loop, alongside W021):
   fields = design fields; variants = parse_variant_fields(fields);
   each string in variants["errors"] is a W021 error. Treat
   dark/density/rtl/direction like skin/components for the
   no-skin-declared warning. components.plan() should carry
   variants["dark"/"density"/"rtl"] so generator/visual read one plan.

2. Generator emission (wherever components.css(plan)/js(plan) and the
   :root token block are emitted):
   - Light :root tokens: keep --bg/--ink/--accent/--on-accent, add
     --surface/--muted/--border/--focus/--error/--on-error from
     light_tokens(skin) (product token overrides: complete them via
     _complete_tokens-equivalent path or derive_dark_tokens(product
     tokens) for dark; do not hand-pick).
   - Append variant_css(skin, dark=..., density=..., rtl=...,
     base_css=components.css(plan)) INSTEAD of the raw component CSS
     when rtl is not ltr (it RTL-converts the bundle and appends
     dark/density/rtl/reduced-motion/print blocks, marker-delimited
     /*w:variant:...*/ for byte inventory). When rtl is ltr, pass
     base_css anyway or append variant_css(..., base_css=None) after
     the bundle; both are correct, conversion is LTR-safe.
   - <html> attributes: data-density="<density>", dir from
     direction_for_language(product lang) when rtl=auto, dir="rtl"
     when rtl=rtl; data-theme only when the user toggles (dark=auto
     follows prefers-color-scheme without it). Density font scale:
     body{font-size:calc(16px * var(--w-font-scale,1))} or multiply
     the type scale by --w-font-scale where sizes are declared.
   - JS: prepend reduced_motion_js() to the bundle; gate any
     requestAnimationFrame/animate/scrollIntoView-smooth on
     WholeMotion.reduced.

3. Visual checker (visual.py verify_visual): after V012, extend
   diags with check_visual_variants(css_text, js=script_text,
   skin=plan skin or None, density=plan density,
   rtl_declared=(rtl == "rtl"), print_required=<design declares
   print>). Codes: V013 dark contrast (error), V014 density tap
   floor (error <40px, warning 40-43px outside compact), V015 RTL
   physical properties (error when declared, else warning), V016
   reduced-motion guard (error), V017 print stylesheet (error when
   required, else warning). Note V002's accent threshold is 3:1;
   V013 holds skin accent/background to 4.5:1 in both modes.

4. Gallery (skins_gallery.py): after each skin <section>, insert
   gallery_variant_sections([skin]); optionally render a second
   iframe per skin with dark_css(skin, mode="always") + density_css
   compact + dir="rtl" on <html> to show variants live. The fragment
   already carries measured contrast + density heights, no JS needed.

5. Design syntax to document (AGENTS.md section 12/14):
   dark: auto|true|false, density: compact|comfortable|spacious,
   rtl: auto|true|false (or direction: rtl|ltr). Defaults
   auto/comfortable/auto.

Known limits: dark derivation is HSL lightness inversion, not a
perceptual (OKLCH) ramp -- hues hold, saturated grounds are capped;
print link-URL expansion covers http(s) hrefs only; RTL conversion
does not flip transforms/background-position (flagged by V015 /
handled for known components in rtl_css()); density font scale is a
var the generator must consume, component CSS still declares no
font-size; contrast is computed on token pairs, not rendered pixels.
"""
