"""Visual verification of generated Whole Web apps.

Static DOM/CSS analysis (html.parser + hand-rolled CSS parsing), zero
dependencies. If a headless Chromium/Chrome is already installed it is
used to render the page (--dump-dom) so JS-created controls are checked
too; nothing is ever installed. The result's "method" says which path
ran: "static" or "headless:<browser>+static-css".

Checks (diagnostics shaped like checker.py: {code, severity, node,
message, impact, repair}; impact is a list):

  V001 error    ink/background contrast below WCAG 4.5:1
  V002 error/   button-text contrast below 3.0:1 (error) or 4.5:1
       warning  (warning); accent/background below 3.0:1 (warning)
  V003 warning/ spacing values off the 4px grid (error when most are)
       error
  V004 error/   more distinct font sizes than the design declares
       warning  (default five); sub-12px text (warning)
  V005 error/   fixed width/min-width wider than a phone viewport;
       warning  long unbroken strings with no wrap rule
  V006 error/   missing viewport meta (error); no responsive rules
       warning  at all -- no @media and no fluid layout (warning)
  V007 error/   tap target under 24px (WCAG 2.5.8 AA, error) or
       warning  under 44px (platform guidance, warning)
  V008 error/   focus outline removed with no replacement (error);
       warning  no focus style declared (warning)
  V009 error/   img without alt, form control without a label,
       warning  button/link with no accessible name (errors);
                missing lang/title (warnings)
  V010 error/   anti-slop similarity to generic AI defaults:
       warning  score >= 0.60 error, >= 0.35 warning, tells named
  V011 warning  rendered colours drift from the graph's design tokens
  V012 error    native_override product whose generated output still
                contains browser-native controls (<select>, alert/
                confirm/prompt, date/time inputs) or unstyled
                scrollbars: Whole promised to render every control

passed == no error-severity diagnostics. Warnings are real findings
that do not block (e.g. the current generator's ink-on-accent button
text at 3.0-4.0:1 on some palettes).
"""
import colorsys
import os
import re
import shutil
import subprocess
import tempfile
from html.parser import HTMLParser

# --- whole components (v0.6 Lane 7): native-override audit ---
from . import components as _components

_BROWSERS = ("chromium", "google-chrome", "chromium-browser",
             "chromium-browser-stable", "google-chrome-stable")
_NAMED = {
    "white": (255, 255, 255), "black": (0, 0, 0), "red": (255, 0, 0),
    "green": (0, 128, 0), "blue": (0, 0, 255), "gray": (128, 128, 128),
    "grey": (128, 128, 128), "silver": (192, 192, 192),
    "purple": (128, 0, 128), "violet": (238, 130, 238),
    "indigo": (75, 0, 130), "pink": (255, 192, 203),
    "orange": (255, 165, 0), "yellow": (255, 255, 0),
    "teal": (0, 128, 128), "navy": (0, 0, 128), "cream": (255, 253, 208),
}
_WORD_NUMBERS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
                 "seven": 7, "eight": 8}
_EMOJI_RE = re.compile(
    "[\U0001F300-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F]")
_VOID = {"meta", "link", "img", "input", "br", "hr", "source", "wbr"}


def find_browser():
    """Path of an already-installed headless-capable browser, or None."""
    for name in _BROWSERS:
        path = shutil.which(name)
        if path:
            return path
    return None


# ---------------------------------------------------------------- parsing

class _Dom(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.elements = []      # {tag, attrs, text, ancestors}
        self.styles = []
        self.scripts = []
        self.stack = []
        self._style = None
        self._script = None

    def handle_starttag(self, tag, attrs):
        el = {"tag": tag, "attrs": dict(attrs), "text": "", "own": [],
              "ancestors": list(self.stack)}
        self.elements.append(el)
        if tag == "style":
            self._style = []
        if tag == "script":
            self._script = []
        if tag not in _VOID:
            self.stack.append(el)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if self.stack and self.stack[-1]["tag"] == tag:
            self.stack.pop()

    def handle_endtag(self, tag):
        if tag == "style" and self._style is not None:
            self.styles.append("".join(self._style))
            self._style = None
        if tag == "script" and self._script is not None:
            self.scripts.append("".join(self._script))
            self._script = None
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i]["tag"] == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        if self._style is not None:
            self._style.append(data)
            return
        if self._script is not None:
            self._script.append(data)
            return
        if any(el["tag"] in ("script", "style") for el in self.stack):
            return
        if self.stack:
            self.stack[-1]["own"].append(data)
        for el in self.stack:
            el["text"] += data


def _split_top(text, sep):
    parts, depth, cur = [], 0, ""
    for ch in text:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == sep and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    if cur.strip():
        parts.append(cur)
    return parts


def _parse_decls(body):
    decls = {}
    for part in _split_top(body, ";"):
        if ":" in part:
            key, value = part.split(":", 1)
            decls[key.strip().lower()] = value.strip()
    return decls


def _parse_css(css):
    """Return (rules, media_count). rules: [{selectors, decls, media}]."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    rules, media = [], 0

    def walk(text, in_media):
        nonlocal media
        i = 0
        while i < len(text):
            brace = text.find("{", i)
            if brace == -1:
                return
            prelude = text[i:brace].strip()
            depth, j = 1, brace + 1
            while j < len(text) and depth:
                depth += {"{": 1, "}": -1}.get(text[j], 0)
                j += 1
            body = text[brace + 1:j - 1]
            if prelude.lower().startswith("@media"):
                media += 1
                walk(body, True)
            elif prelude.startswith("@"):
                pass  # @font-face/@keyframes: not layout rules
            elif prelude:
                rules.append({
                    "selectors": [s.strip() for s in _split_top(prelude, ",")],
                    "decls": _parse_decls(body), "media": in_media})
            i = j

    walk(css, False)
    return rules, media


# ------------------------------------------------------------------ values

def _parse_colour(value, variables=None, depth=0):
    """CSS colour -> (r, g, b, alpha) 0-255/0-1, or None."""
    if not value or depth > 4:
        return None
    text = value.strip().lower()
    m = re.fullmatch(r"var\(\s*(--[\w-]+)\s*(?:,(.*))?\)", text, flags=re.S)
    if m:
        resolved = (variables or {}).get(m.group(1), m.group(2))
        return _parse_colour(resolved, variables, depth + 1)
    if text in _NAMED:
        r, g, b = _NAMED[text]
        return (r, g, b, 1.0)
    m = re.fullmatch(r"#([0-9a-f]{3,8})", text)
    if m:
        h = m.group(1)
        if len(h) in (3, 4):
            h = "".join(c * 2 for c in h)
        if len(h) == 6:
            h += "ff"
        if len(h) == 8:
            return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4)) + \
                (int(h[6:8], 16) / 255,)
        return None
    m = re.fullmatch(r"rgba?\(([^)]*)\)", text)
    if m:
        parts = [p.strip() for p in re.split(r"[,/]", m.group(1)) if p.strip()]
        if len(parts) >= 3:
            try:
                rgb = tuple(
                    float(p[:-1]) * 2.55 if p.endswith("%") else float(p)
                    for p in parts[:3])
                alpha = float(parts[3].rstrip("%")) / \
                    (100 if parts[3].endswith("%") else 1) \
                    if len(parts) > 3 else 1.0
                return rgb + (alpha,)
            except ValueError:
                return None
    m = re.fullmatch(r"hsla?\(([^)]*)\)", text)
    if m:
        parts = [p.strip() for p in re.split(r"[,/]", m.group(1)) if p.strip()]
        if len(parts) >= 3:
            try:
                hue = float(parts[0].rstrip("deg")) / 360
                sat = float(parts[1].rstrip("%")) / 100
                light = float(parts[2].rstrip("%")) / 100
                r, g, b = colorsys.hls_to_rgb(hue, light, sat)
                alpha = float(parts[3]) if len(parts) > 3 else 1.0
                return (r * 255, g * 255, b * 255, alpha)
            except ValueError:
                return None
    return None


def _blend(fg, bg):
    """Composite fg (with alpha) over opaque bg -> opaque (r, g, b)."""
    if fg is None:
        return None
    if bg is None or fg[3] >= 1:
        return fg[:3]
    a = fg[3]
    return tuple(fg[i] * a + bg[i] * (1 - a) for i in range(3))


def _contrast(a, b):
    def lum(rgb):
        def lin(c):
            c = c / 255
            return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
        r, g, bl = (lin(c) for c in rgb)
        return 0.2126 * r + 0.7152 * g + 0.0722 * bl
    la, lb = lum(a), lum(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def _px(value):
    """CSS length -> px float (rem/em at 16px root), or None."""
    if value is None:
        return None
    m = re.fullmatch(r"(-?[\d.]+)(px|rem|em|pt)?", value.strip().lower())
    if not m:
        return None
    n = float(m.group(1))
    return n * {"px": 1, "rem": 16, "em": 16, "pt": 4 / 3, None: 1}[m.group(2)]


def _lengths(value):
    """All px lengths in a shorthand value (skips %, auto, calc)."""
    out = []
    for token in _split_top(value, " "):
        token = token.strip()
        if token and token not in ("auto", "none", "inherit", "initial"):
            px = _px(token)
            if px is not None and re.search(r"(px|rem|em|pt)$", token):
                out.append(px)
    return out


def _diag(code, severity, node, message, impact, repair):
    return {"code": code, "severity": severity, "node": node,
            "message": message, "impact": [impact], "repair": repair}


def _graph_design(graph):
    """(design node, surface node, tokens, declared max font sizes)."""
    if not graph:
        return None, None, {}, 5
    nodes = graph.get("nodes", [])
    design = next((n for n in nodes if n.get("kind") == "design"), None)
    surface = next((n for n in nodes if n.get("kind") == "surface"), None)
    tokens, max_sizes = {}, 5
    if design:
        f = design.get("fields", {})
        for key, aliases in (("background", ("background", "bg", "ground")),
                             ("ink", ("ink", "text", "foreground", "fg")),
                             ("accent", ("accent", "primary"))):
            for alias in aliases:
                if f.get(alias):
                    tokens[key] = str(f[alias])
                    break
        type_text = str(f.get("type", "")).lower()
        m = re.search(r"(\w+)\s+sizes?\s+(?:maximum|max|at most)|"
                      r"(?:maximum|max|at most)\s+(?:of\s+)?(\w+)\s+sizes?",
                      type_text)
        if m:
            word = m.group(1) or m.group(2)
            max_sizes = _WORD_NUMBERS.get(word) or \
                (int(word) if word.isdigit() else 5)
    return design, surface, tokens, max_sizes


def _effective(rules, variables, predicate):
    """Merged declarations from rules whose selector matches predicate."""
    merged = {}
    for rule in rules:
        if rule.get("media"):
            continue  # dark/print/reduced-motion variants checked by V013+
        if any(predicate(s) for s in rule["selectors"]):
            merged.update(rule["decls"])
    return merged


def _colour_of(decls, props, variables):
    for prop in props:
        if prop in decls:
            colour = _parse_colour(decls[prop], variables)
            if colour:
                return colour
            # shorthand like background: linear-gradient(...) #fff
            for token in re.findall(r"#[0-9a-fA-F]{3,8}|rgba?\([^)]*\)",
                                    decls[prop]):
                colour = _parse_colour(token, variables)
                if colour:
                    return colour
    return None


# ------------------------------------------------------------------- slop

def _slop(dom, css_text, rules, variables, graph):
    """Similarity to generic AI-default design. Returns (score, tells)."""
    tells = []

    def tell(name, weight, evidence):
        tells.append({"tell": name, "weight": weight, "evidence": evidence})

    css = css_text.lower()
    visible = " ".join(el["text"] for el in dom.elements
                       if el["tag"] in ("h1", "h2", "h3", "button", "a",
                                        "li", "p"))
    gradients = re.findall(r"(?:linear|radial)-gradient\(([^)]*)\)", css)
    purple = []
    for grad in gradients:
        if re.search(r"purple|violet|indigo|fuchsia", grad):
            purple.append(grad[:60])
        for hexv in re.findall(r"#[0-9a-f]{6}", grad):
            r, g, b = (int(hexv[i:i + 2], 16) / 255 for i in (1, 3, 5))
            hue, _l, sat = colorsys.rgb_to_hls(r, g, b)
            if 0.62 <= hue <= 0.85 and sat > 0.25:
                purple.append(hexv)
    if purple:
        tell("purple/indigo gradient", 0.25,
             f"gradient stop {purple[0]}")
    elif gradients:
        tell("generic gradient wash", 0.08, "gradient background with no "
             "declared palette reason")
    if "backdrop-filter" in css and "blur" in css:
        tell("glassmorphism", 0.20, "backdrop-filter blur panels")
    design, _s, _t, _m = _graph_design(graph)
    type_decision = bool(design and design.get("fields", {}).get("type"))
    families = set()
    for rule in rules:
        fam = rule["decls"].get("font-family", "")
        if fam:
            families.add(fam.split(",")[0].strip().strip("'\"").lower())
    if families and families <= {"inter"} and not type_decision:
        tell("Inter everywhere, no type decision", 0.15,
             "sole font-family is Inter and the graph declares no type "
             "decision")
    classes = " ".join(el["attrs"].get("class", "") for el in dom.elements)
    cards = len(re.findall(r"\b(?:card|feature)\b", classes))
    has_hero = bool(re.search(r"\bhero\b", classes)) or \
        any(el["tag"] == "h1" for el in dom.elements)
    if cards >= 3 and has_hero:
        tell("hero + three-card skeleton", 0.20,
             f"hero heading over {cards} card/feature blocks")
    if re.search(r"get started", visible, re.I) and \
            re.search(r"learn more", visible, re.I):
        tell("Get Started / Learn More CTA pair", 0.08,
             "default call-to-action copy")
    emoji = _EMOJI_RE.findall(visible)
    if len(emoji) >= 2:
        tell("emoji icons", 0.15, f"{len(emoji)} emoji in headings/"
             "buttons/list items")
    radii = {d["border-radius"] for r in rules for d in [r["decls"]]
             if "border-radius" in d}
    shadows = [r["decls"]["box-shadow"] for r in rules
               if "box-shadow" in r["decls"]
               and r["decls"]["box-shadow"].lower()
               .replace("!important", "").strip() != "none"
               and not r.get("media")]
    if shadows and radii & {"12px", "16px", "24px", "1rem", "1.5rem",
                            "0.75rem"}:
        tell("default radius + soft shadow cards", 0.10,
             f"border-radius {sorted(radii)[0]} with box-shadow "
             f"{shadows[0][:40]}")
    elif radii & {"16px", "1rem"} and not shadows:
        tell("default 16px radius", 0.03, "border-radius:16px, no other "
             "shape decision visible")
    tailwind = re.findall(
        r"#(?:6366f1|8b5cf6|a855f7|3b82f6|06b6d4|ec4899)\b", css)
    if tailwind:
        tell("default framework palette", 0.10,
             f"{tailwind[0]} is a stock indigo/violet/blue token")
    cliches = [w for w in ("lorem ipsum", "supercharge", "seamless",
                           "cutting-edge", "revolutionize",
                           "unlock the power", "welcome to the future")
               if w in visible.lower()]
    if cliches:
        tell("generic marketing copy", min(0.08 * len(cliches), 0.16),
             ", ".join(cliches))
    score = round(min(1.0, sum(t["weight"] for t in tells)), 3)
    return score, tells


# ------------------------------------------------------------------ checks

def _render_headless(browser, html_text):
    """Rendered DOM via an installed browser, or None on any failure."""
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(
                "w", suffix=".html", delete=False, encoding="utf-8") as f:
            f.write(html_text)
            tmp = f.name
        out = subprocess.run(
            [browser, "--headless=new", "--disable-gpu", "--no-sandbox",
             "--dump-dom", "file://" + tmp],
            capture_output=True, text=True, timeout=30)
        if out.returncode == 0 and "<html" in out.stdout.lower():
            return out.stdout
    except (OSError, subprocess.TimeoutExpired):
        pass
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return None


def verify_visual(graph, html_text, use_headless=True):
    """Verify generated HTML against the graph's design decisions.

    graph may be None (HTML-only checks; type max defaults to five, no
    token-drift check). Returns {diagnostics, slop_score, tells, passed,
    method, error_count, warning_count, metrics}.
    """
    method = "static"
    if use_headless:
        browser = find_browser()
        if browser:
            rendered = _render_headless(browser, html_text)
            if rendered:
                html_text = rendered
                method = f"headless:{os.path.basename(browser)}+static-css"

    dom = _Dom()
    dom.feed(html_text or "")
    css_text = "\n".join(dom.styles)
    inline = [el["attrs"]["style"] for el in dom.elements
              if el["attrs"].get("style")]
    rules, media_count = _parse_css(css_text)
    for style in inline:
        rules.append({"selectors": ["[inline]"],
                      "decls": _parse_decls(style), "media": False})
    variables = {}
    for rule in rules:
        if not rule.get("media") and ":root" in rule["selectors"]:
            variables.update({k: v for k, v in rule["decls"].items()
                              if k.startswith("--")})

    design, surface, tokens, max_sizes = _graph_design(graph)
    design_node = design["id"] if design else "design:html"
    surface_node = surface["id"] if surface else "surface:html"
    diags, metrics = [], {}

    body = _effective(rules, variables,
                      lambda s: s in ("body", "html", ":root"))
    bg = _blend(_colour_of(body, ("background-color", "background"),
                           variables)
                or _parse_colour(tokens.get("background")), None) \
        or (255, 255, 255)
    ink = _blend(_colour_of(body, ("color",), variables)
                 or _parse_colour(tokens.get("ink")), bg) or (0, 0, 0)
    accent_raw = _parse_colour(variables.get("--accent")) or \
        _parse_colour(tokens.get("accent"))
    accent = _blend(accent_raw, bg)

    # V001 ink/background
    ratio = _contrast(ink, bg)
    metrics["ink_background_contrast"] = round(ratio, 2)
    if ratio < 4.5:
        diags.append(_diag(
            "V001", "error", design_node,
            f"ink/background contrast {ratio:.2f}:1 is below 4.5:1",
            "body text is unreadable for many users",
            "Darken ink or lighten background until contrast reaches "
            "4.5:1, and declare the pair as design tokens."))

    # V002 accent + button text
    if accent:
        ratio = _contrast(accent, bg)
        metrics["accent_background_contrast"] = round(ratio, 2)
        if ratio < 3.0:
            diags.append(_diag(
                "V002", "warning", design_node,
                f"accent/background contrast {ratio:.2f}:1 is below 3.0:1",
                "accent text, icons and focus states may disappear "
                "against the background",
                "Use the accent decoratively only at this contrast, or "
                "pick an accent reaching 3.0:1 against the background."))
    button = _effective(
        rules, variables,
        lambda s: re.fullmatch(r"(?:[\w#.\- ]*\s)?button(?:\.[\w-]+)?", s)
        and ":hover" not in s and ":focus" not in s
        and ".small" not in s)
    btn_bg = _blend(_colour_of(button, ("background-color", "background"),
                               variables), bg)
    btn_fg = _blend(_colour_of(button, ("color",), variables)
                    or (ink + (1.0,)), btn_bg or bg)
    if btn_bg and btn_fg:
        ratio = _contrast(btn_fg, btn_bg)
        metrics["button_text_contrast"] = round(ratio, 2)
        if ratio < 4.5:
            diags.append(_diag(
                "V002", "error" if ratio < 3.0 else "warning", design_node,
                f"button text contrast {ratio:.2f}:1 is below 4.5:1",
                "the primary action label is hard to read",
                "Put background/white text on the accent, or darken the "
                "accent until button text reaches 4.5:1."))

    # V003 spacing grid
    spacing = []
    for rule in rules:
        for prop, value in rule["decls"].items():
            if re.fullmatch(r"(margin|padding)(-(top|right|bottom|left))?"
                            r"|(row-|column-)?gap", prop):
                spacing += [v for v in _lengths(value) if v != 0]
    off_grid = sorted({v for v in spacing if v % 4 != 0})
    metrics["spacing_values"] = len(spacing)
    metrics["spacing_off_grid"] = off_grid
    if off_grid:
        share = sum(1 for v in spacing if v % 4 != 0) / max(len(spacing), 1)
        diags.append(_diag(
            "V003", "error" if share > 0.5 and len(spacing) >= 4
            else "warning", surface_node,
            f"spacing values {off_grid} are off the 4px grid "
            f"({share:.0%} of {len(spacing)} spacing values)",
            "off-grid spacing reads as accidental, not designed",
            "Snap margin/padding/gap values to multiples of 4px "
            "(4/8/12/16/24/32...)."))

    # V004 type scale
    sizes = set()
    for rule in rules:
        raw = rule["decls"].get("font-size")
        if raw:
            px = _px(raw)
            if px:
                sizes.add(round(px, 1))
    metrics["font_sizes_px"] = sorted(sizes)
    metrics["declared_max_font_sizes"] = max_sizes
    if len(sizes) > max_sizes:
        diags.append(_diag(
            "V004", "error", design_node,
            f"{len(sizes)} distinct font sizes {sorted(sizes)} exceed "
            f"the declared maximum of {max_sizes}",
            "an undisciplined type scale looks templated and noisy",
            f"Collapse to at most {max_sizes} sizes, or declare a "
            "larger maximum in the design type decision."))
    tiny = sorted(s for s in sizes if s < 12)
    if tiny:
        diags.append(_diag(
            "V004", "warning", design_node,
            f"font sizes {tiny}px are below 12px",
            "sub-12px text is unreadable on phones",
            "Raise the smallest text size to at least 12px."))

    # V005 overflow risks
    fixed = []
    for rule in rules:
        for prop in ("width", "min-width"):
            px = _px(rule["decls"].get(prop, ""))
            if px and px > 360:
                fixed.append((rule["selectors"][0], prop, px))
    metrics["fixed_widths_over_360"] = [f[2] for f in fixed]
    for selector, prop, px in fixed[:5]:
        diags.append(_diag(
            "V005", "error" if px > 480 else "warning", surface_node,
            f"{selector} has fixed {prop}:{px:g}px, wider than a "
            "360px phone viewport",
            "horizontal scrolling / clipped content on phones",
            "Use max-width with width:100%, or a fluid unit (%, vw, "
            "clamp), so the box shrinks with the viewport."))
    wraps = bool(re.search(r"(overflow-wrap|word-break)\s*:\s*"
                           r"(anywhere|break-word|break-all)", css_text))
    long_words = sorted({w for el in dom.elements
                         if el["tag"] not in ("script", "style")
                         for chunk in el["own"]
                         for w in chunk.split() if len(w) > 45})
    if long_words and not wraps:
        diags.append(_diag(
            "V005", "warning", surface_node,
            f"long unbroken string {long_words[0][:60]!r} "
            f"({len(long_words[0])} chars) with no wrap rule",
            "one long word/URL can force horizontal overflow",
            "Add overflow-wrap:anywhere on text containers, or break "
            "the string."))

    # V006 viewport + responsive
    viewport = next((el["attrs"].get("content", "") for el in dom.elements
                     if el["tag"] == "meta"
                     and el["attrs"].get("name", "").lower() == "viewport"),
                    None)
    fluid = bool(re.search(r"max-width\s*:|width\s*:\s*[\d.]+%|"
                           r"flex-wrap\s*:\s*wrap", css_text))
    metrics["media_queries"] = media_count
    metrics["viewport_meta"] = viewport
    if viewport is None:
        diags.append(_diag(
            "V006", "error", surface_node,
            "no viewport meta tag",
            "phones render the page zoomed-out at desktop width",
            'Add <meta name="viewport" content="width=device-width, '
            'initial-scale=1">.'))
    elif "width=device-width" not in viewport.replace(" ", ""):
        diags.append(_diag(
            "V006", "warning", surface_node,
            f"viewport meta {viewport!r} lacks width=device-width",
            "layout width will not match the device",
            "Set viewport content to width=device-width, "
            "initial-scale=1."))
    if media_count == 0 and not fluid:
        diags.append(_diag(
            "V006", "warning", surface_node,
            "no responsive rules: no @media queries and no fluid "
            "layout (max-width / % widths / flex-wrap)",
            "the layout cannot adapt between phone and desktop",
            "Add @media breakpoints or make the layout fluid "
            "(max-width container, % widths, wrapping flex)."))

    # V007 tap targets
    interactive = re.compile(
        r"(^|[\s>+~])(button|a|input|select|textarea)([.#:\[]|$)"
        r"|\.(btn|button)\b")
    # Cascade: merge, in source order, every rule that can apply to each
    # interactive selector (itself plus the bare element rules, so a
    # grouped input,select,button{padding} counts for button{...}).
    targets = []
    for rule in rules:
        for sel in rule["selectors"]:
            if not rule.get("media") and "::" not in sel and \
                    interactive.search(sel) and ":focus" not in sel \
                    and ":hover" not in sel and sel not in targets:
                targets.append(sel)
    smallest = []
    for target in targets:
        m = re.search(r"(button|a|input|select|textarea)(?:[.#:\[]|$)",
                      target)
        base = m.group(1) if m else None
        d = {}
        for rule in rules:
            if rule.get("media"):
                continue
            if any(s == target or (base and s == base)
                   for s in rule["selectors"]):
                d.update(rule["decls"])
        height = _px(d.get("height", "")) or _px(d.get("min-height", ""))
        if height is None:
            pad = _lengths(d.get("padding", ""))
            top = pad[0] if pad else 0
            bottom = pad[2] if len(pad) >= 3 else top
            pad_y = (_px(d.get("padding-top", "")) or top) + \
                (_px(d.get("padding-bottom", "")) or bottom)
            font_px = _px(d.get("font-size", "")) or 16
            line = _px(d.get("line-height", "")) or font_px * 1.2
            border = _lengths(d.get("border", "") or
                              d.get("border-width", ""))
            height = pad_y + line + (border[0] * 2 if border else 0)
        if height:
            smallest.append((round(height), target))
    if smallest:
        metrics["smallest_tap_target_px"] = min(smallest)[0]
        under44 = sorted({s for s in smallest if s[0] < 44})
        under24 = [s for s in under44 if s[0] < 24]
        if under24:
            diags.append(_diag(
                "V007", "error", surface_node,
                f"tap targets under 24px (WCAG 2.5.8 AA): "
                f"{[(s, h) for h, s in under24]}",
                "targets this small are routinely mis-tapped",
                "Give interactive elements at least 24px height, "
                "44px where space allows (padding counts)."))
        elif under44:
            diags.append(_diag(
                "V007", "warning", surface_node,
                f"tap targets under the 44px platform guidance: "
                f"{[(s, h) for h, s in under44]}",
                "small targets are slower and error-prone on touch",
                "Raise padding/min-height so targets reach 44px."))

    # V008 focus visibility
    focus_rules = [r for r in rules if any(":focus" in s
                                           for s in r["selectors"])]
    focus_visible = any(
        (r["decls"].get("outline", "").lower() not in ("", "none", "0")
         or r["decls"].get("box-shadow", "").lower() not in ("", "none")
         or "border" in r["decls"])
        for r in focus_rules)
    outline_killed = any(
        r["decls"].get("outline", "").lower() in ("none", "0")
        for r in rules
        if any(s.strip() in ("*", ":focus", ":focus-visible")
               or ":focus" in s for s in r["selectors"]))
    if outline_killed and not focus_visible:
        diags.append(_diag(
            "V008", "error", surface_node,
            "focus outline is removed (outline:none) with no "
            "replacement focus style",
            "keyboard users cannot see where they are",
            "Add :focus-visible with a visible outline or shadow "
            "instead of removing it."))
    elif not focus_rules:
        diags.append(_diag(
            "V008", "warning", surface_node,
            "no :focus/:focus-visible style declared",
            "focus indication falls back to the browser default, "
            "which may clash with the palette",
            "Declare :focus-visible { outline: 3px solid <accent>; "
            "outline-offset: 2px }."))

    # V009 alt / labels / accessible names
    label_fors = {el["attrs"]["for"] for el in dom.elements
                  if el["tag"] == "label" and el["attrs"].get("for")}
    for el in dom.elements:
        attrs, tag = el["attrs"], el["tag"]
        if tag == "img" and "alt" not in attrs:
            diags.append(_diag(
                "V009", "error", surface_node,
                f"img {attrs.get('src', '')[:60]!r} has no alt attribute",
                "screen readers announce the file name or nothing",
                'Add alt text, or alt="" if purely decorative.'))
        if tag in ("input", "select", "textarea") and \
                attrs.get("type", "text").lower() not in (
                    "hidden", "submit", "button", "reset", "image"):
            labelled = (attrs.get("id") in label_fors
                        or attrs.get("aria-label")
                        or attrs.get("aria-labelledby")
                        or any(a["tag"] == "label" for a in el["ancestors"]))
            if not labelled:
                diags.append(_diag(
                    "V009", "error", surface_node,
                    f"{tag} {attrs.get('id') or attrs.get('name') or ''!r} "
                    "has no label (placeholder does not count)",
                    "the field's purpose is invisible to assistive tech "
                    "and disappears once typed in",
                    "Add <label for=...> or aria-label."))
        if tag in ("button", "a") and not el["text"].strip() and \
                not attrs.get("aria-label") and \
                not attrs.get("aria-labelledby") and \
                not attrs.get("title"):
            diags.append(_diag(
                "V009", "error", surface_node,
                f"<{tag}> has no accessible name (no text, aria-label "
                "or title)",
                "screen-reader and voice-control users cannot identify "
                "or activate it",
                "Give it visible text or an aria-label."))
    html_el = next((el for el in dom.elements if el["tag"] == "html"), None)
    if html_el is not None and not html_el["attrs"].get("lang"):
        diags.append(_diag(
            "V009", "warning", surface_node, "<html> has no lang attribute",
            "screen readers may use the wrong pronunciation rules",
            'Add lang="en" (or the product language) to <html>.'))
    if not any(el["tag"] == "title" and el["text"].strip()
               for el in dom.elements):
        diags.append(_diag(
            "V009", "warning", surface_node, "no <title> text",
            "tabs, history and screen readers have no page name",
            "Add a descriptive <title>."))

    # V010 anti-slop similarity
    slop_score, tells = _slop(dom, css_text, rules, variables, graph)
    if slop_score >= 0.35:
        diags.append(_diag(
            "V010", "error" if slop_score >= 0.60 else "warning",
            design_node,
            f"anti-slop similarity {slop_score:.2f} to generic AI "
            f"defaults; tells: {', '.join(t['tell'] for t in tells)}",
            "the surface looks like every other AI-generated product; "
            "no design decision is visible",
            "Replace each named tell with a declared design decision "
            "(palette, type, shape) from the graph."))

    # V011 token drift
    if tokens:
        rendered = {"background": bg, "ink": ink, "accent": accent}
        drift = []
        for key, declared in tokens.items():
            want = _blend(_parse_colour(declared), bg)
            got = rendered.get(key)
            if want and got and any(abs(want[i] - got[i]) > 2
                                    for i in range(3)):
                drift.append(key)
        if drift:
            diags.append(_diag(
                "V011", "warning", design_node,
                f"rendered colours drift from declared design tokens: "
                f"{drift}",
                "the surface no longer matches the graph's design "
                "decision",
                "Render the declared background/ink/accent tokens, or "
                "update the design node to the new decision."))

    # V012 native-override audit (whole components)
    ui_plan = _components.plan(graph) if graph else None
    if ui_plan is not None:
        metrics["skin"] = ui_plan["skin"]
        metrics["native_override"] = ui_plan["native_override"]
        metrics["components"] = _components.inventory(html_text)
    if ui_plan is not None and ui_plan["native_override"]:
        native = []
        if any(el["tag"] == "select" for el in dom.elements):
            native.append("<select> element")
        date_inputs = [el["attrs"].get("type", "").lower()
                       for el in dom.elements if el["tag"] == "input"
                       and el["attrs"].get("type", "").lower() in
                       ("date", "time", "datetime-local", "month",
                        "week")]
        if date_inputs:
            native.append("native " + "/".join(sorted(set(date_inputs)))
                          + " input")
        script_text = "\n".join(dom.scripts)
        for fn in ("alert", "confirm", "prompt"):
            if re.search(r"(?<![\w.])" + fn + r"\s*\(", script_text):
                native.append(f"native {fn}() dialog")
        if native:
            diags.append(_diag(
                "V012", "error", design_node,
                "native_override product still renders browser-native "
                "controls: " + ", ".join(native),
                "the design promised Whole renders every control; "
                "native controls break the skin, keyboard model and "
                "accessibility contract",
                "Render these with Whole components (select, modal, "
                "datepicker, timepicker, toast) or drop "
                "native_override from the design node."))
        if "::-webkit-scrollbar" not in css_text and \
                "scrollbar-width" not in css_text:
            diags.append(_diag(
                "V012", "error", design_node,
                "native_override product has unstyled scrollbars",
                "scrollbars fall back to the browser default, "
                "outside the skin",
                "Emit the Whole scrollbar component "
                "(components: [scrollbar] is implied by "
                "native_override)."))

    # v0.8 V013-V017 variant rules (dark/density/RTL/motion/print)
    try:
        from .visual_variants import check_visual_variants, \
            parse_variant_fields
        _skin = None
        _density = None
        _rtl_declared = False
        if graph:
            _designs = [n for n in graph.get("nodes", [])
                        if n.get("kind") == "design"]
            if _designs:
                _f = _designs[0].get("fields", {})
                _skin = _f.get("skin")
                _v = parse_variant_fields(_f)
                _density = _v["density"]
                _rtl_declared = _v["rtl"] is True
        diags.extend(check_visual_variants(
            css_text, js="\n".join(dom.scripts), skin=_skin,
            density=_density, rtl_declared=_rtl_declared,
            node=design_node))
    except Exception:
        pass
    errors = [d for d in diags if d["severity"] == "error"]
    return {
        "diagnostics": diags,
        "slop_score": slop_score,
        "tells": tells,
        "passed": not errors,
        "method": method,
        "error_count": len(errors),
        "warning_count": len(diags) - len(errors),
        "metrics": metrics,
    }


def verify_file(path, graph=None, use_headless=True):
    """verify_visual on an HTML file (e.g. dist/<name>/index.html).

    External-asset builds (v0.9) link app.css/app.js; those sibling
    files are inlined for analysis so the checks see the same CSS/JS
    the browser would. Only same-directory basenames are read."""
    import os as _os
    with open(path, encoding="utf-8") as f:
        page = f.read()
    base = _os.path.dirname(_os.path.abspath(path))
    for name, tag in (("app.css", "style"), ("app.js", "script")):
        sibling = _os.path.join(base, name)
        if name in page and _os.path.isfile(sibling):
            with open(sibling, encoding="utf-8") as f:
                content = f.read()
            page = page + f"<{tag}>{content}</{tag}>"
    return verify_visual(graph, page, use_headless=use_headless)
