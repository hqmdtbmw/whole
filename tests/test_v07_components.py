"""Whole v0.7 component depth tests (Lane 3): popover portal +
viewport-edge flip/shift, configurable time step, brutalist/warm
skins with programmatic WCAG contrast, skins gallery, byte budget.

Generated-JS behaviour is driven through a Node DOM stub (same
approach as tests/test_components.py) with configurable element
rects and a window viewport, so flip/shift is exercised, not just
string-matched. Without Node, static assertions cover the contract.
"""
import html as html_mod
import os
import re
import shutil
import subprocess
import tempfile
import unittest

from whole.parser import parse
from whole.checker import check, errors
from whole.generator import web_app
from whole.visual import verify_visual
from whole import components as comp
from whole import skins_gallery

ROOT = os.path.join(os.path.dirname(__file__), "..")


def product(skin="editorial", components=None, native=True, extra=(),
            fields="[customer: Text, day: Date, slot: TimeRange, "
                   "confirmed: Boolean, status: Status]",
            inputs="[customer: Text, day: Date, slot: TimeRange]"):
    lines = [
        "product Studio {",
        '  outcome: "Clients book studio time and get reminded."',
        "  targets: [web]",
        "}",
        "actor Client",
        "entity Booking {",
        f"  fields: {fields}",
        "  lifecycle: [requested, confirmed, cancelled]",
        '  invariant: "no two confirmed bookings overlap for one studio"',
        '  privacy: "visible to the client and the studio"',
        "}",
        "operation BookStudio {",
        "  actor: Client",
        f"  input: {inputs}",
        '  effect: "create Booking with status requested"',
        '  failure: "SlotTaken: offer the nearest free slot"',
        '  offline: "queue and confirm on reconnect"',
        "}",
        "journey Book {",
        "  steps: [choose_slot, BookStudio, confirmation]",
        '  empty: "no slots: show the next free day"',
        '  error: "slot taken: offer alternatives"',
        '  offline: "queue the booking"',
        "}",
        "design StudioDesign {",
        '  palette: "warm paper, ink text, one accent; bright daylight"',
        '  type: "one grotesque, one readable sans; five sizes maximum"',
        '  voice: "direct; every label says what happens next"',
        '  motion: "fast and physical; nothing floats"',
        '  background: "#F7F1DF"',
        '  ink: "#241A10"',
        '  accent: "#14532D"',
        '  font: "Verdana, Geneva, sans-serif"',
    ]
    if skin:
        lines.append(f"  skin: {skin}")
    if components is not None:
        lines.append(f"  components: [{', '.join(components)}]")
    if native is not None:
        lines.append(f"  native_override: {str(native).lower()}")
    lines += [f"  {line}" for line in extra]
    lines += ["}", "surface ClientApp {", "  journeys: [Book]",
              "  design: StudioDesign", "}"]
    return parse("\n".join(lines) + "\n")


class TestNewSkins(unittest.TestCase):
    def test_five_skins_registered_with_aliases(self):
        self.assertEqual(sorted(comp.SKINS),
                         ["brutalist", "editorial", "soft",
                          "technical", "warm"])
        self.assertEqual(comp.normalize_skin("brutal"), "brutalist")
        self.assertEqual(comp.normalize_skin("brutalist-mono"),
                         "brutalist")
        self.assertEqual(comp.normalize_skin("human"), "warm")
        self.assertEqual(comp.normalize_skin("warm-human"), "warm")
        # v0.6 authoring preserved: mono still means technical.
        self.assertEqual(comp.normalize_skin("mono"), "technical")
        self.assertIsNone(comp.normalize_skin("glassmorphism"))

    def test_all_skins_genuinely_distinct(self):
        # Shape tuple (radii + border), density, motion, type and
        # label treatment must differ pairwise: no recolours.
        names = sorted(comp.SKINS)
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                va, vb = comp.SKINS[a]["vars"], comp.SKINS[b]["vars"]
                shape_a = (va["--w-radius"], va["--w-radius-lg"],
                            va["--w-border"], va["--w-border-style"])
                shape_b = (vb["--w-radius"], vb["--w-radius-lg"],
                            vb["--w-border"], vb["--w-border-style"])
                self.assertNotEqual(shape_a, shape_b, (a, b, "shape"))
                self.assertNotEqual(
                    (va["--w-pad"], va["--w-control-h"]),
                    (vb["--w-pad"], vb["--w-control-h"]),
                    (a, b, "density"))
                self.assertNotEqual(
                    (va["--w-motion"], va["--w-ease"]),
                    (vb["--w-motion"], vb["--w-ease"]),
                    (a, b, "motion"))
                self.assertNotEqual(comp.SKINS[a]["tokens"]["font"],
                                    comp.SKINS[b]["tokens"]["font"],
                                    (a, b, "type"))
                self.assertNotEqual(
                    va["--w-label-transform"] + va["--w-label-spacing"],
                    vb["--w-label-transform"] + vb["--w-label-spacing"],
                    (a, b, "labels"))

    def test_brutalist_and_warm_character(self):
        brutal = comp.SKINS["brutalist"]
        self.assertEqual(brutal["vars"]["--w-radius"], "0px")
        self.assertEqual(brutal["vars"]["--w-radius-lg"], "0px")
        self.assertEqual(brutal["vars"]["--w-border"], "4px")
        self.assertEqual(brutal["vars"]["--w-motion"], "0ms")
        self.assertIn("Courier", brutal["tokens"]["font"])
        self.assertIn("text-transform:uppercase",
                      comp._skin_css("brutalist"))
        warm = comp.SKINS["warm"]
        self.assertEqual(warm["vars"]["--w-radius"], "16px")
        self.assertEqual(warm["vars"]["--w-radius-lg"], "24px")
        self.assertEqual(warm["vars"]["--w-motion"], "320ms")
        self.assertIn("Palatino", warm["tokens"]["font"])
        self.assertEqual(warm["vars"]["--w-label-transform"], "none")

    def test_wcag_contrast_computed_for_every_skin(self):
        # Ratios are computed from the tokens, not eyeballed.
        for name, skin in comp.SKINS.items():
            t = skin["tokens"]
            ink_bg = comp.contrast(t["ink"], t["background"])
            accent_bg = comp.contrast(t["accent"], t["background"])
            on_accent = max(comp.contrast("#FFFFFF", t["accent"]),
                            comp.contrast(t["ink"], t["accent"]))
            with self.subTest(skin=name, ink_bg=round(ink_bg, 2),
                              accent_bg=round(accent_bg, 2),
                              on_accent=round(on_accent, 2)):
                self.assertGreaterEqual(ink_bg, 4.5)
                self.assertGreaterEqual(accent_bg, 3.0)
                self.assertGreaterEqual(on_accent, 4.5)
                self.assertGreaterEqual(
                    int(skin["vars"]["--w-control-h"][:-2]), 44)
        # The two new skins are stark/warm extremes, measured:
        self.assertAlmostEqual(
            comp.contrast("#000000", "#FFFFFF"), 21.0, places=1)
        warm = comp.SKINS["warm"]["tokens"]
        self.assertGreaterEqual(
            comp.contrast(warm["ink"], warm["background"]), 12.0)

    def test_native_override_works_in_new_skins(self):
        for skin in ("brutalist", "warm"):
            with self.subTest(skin=skin):
                graph = product(skin=skin,
                                components=["menu", "tabs", "tooltip"])
                self.assertEqual(errors(check(graph)), [])
                page = web_app(graph)
                self.assertEqual(comp.skin_of(page), skin)
                self.assertEqual(comp.native_violations(page), [])
                for needle in ("<select", "alert(", "confirm(",
                               'type="date"', 'type="time"',
                               "::-webkit-scrollbar",
                               "scrollbar-width", "w-portal"):
                    if needle == "w-portal":
                        self.assertIn(needle, page)
                    elif needle.startswith("::") or \
                            needle == "scrollbar-width":
                        self.assertIn(needle, page)
                    else:
                        self.assertNotIn(needle, page)
                result = verify_visual(graph, page,
                                       use_headless=False)
                self.assertTrue(result["passed"],
                                result["diagnostics"])
                self.assertEqual(result["slop_score"], 0)
                self.assertGreaterEqual(
                    result["metrics"]["smallest_tap_target_px"], 44)

    def test_new_skins_with_every_component_visual_clean(self):
        for skin in ("brutalist", "warm"):
            with self.subTest(skin=skin):
                graph = product(skin=skin,
                                components=list(comp.COMPONENTS))
                page = web_app(graph)
                self.assertEqual(set(comp.inventory(page)),
                                 set(comp.COMPONENTS))
                result = verify_visual(graph, page,
                                       use_headless=False)
                self.assertTrue(result["passed"],
                                result["diagnostics"])
                self.assertEqual(result["slop_score"], 0)


class TestTimeStep(unittest.TestCase):
    def test_normalize_and_validate(self):
        for raw, want in [(5, 5), ("5", 5), ("10", 10), ("15min", 15),
                          ("15 minutes", 15), ("30", 30), (60, 60)]:
            self.assertEqual(comp.normalize_time_step(raw), want, raw)
        for raw in (None, 0, 7, "7", "abc", "", "15.5", True, -15):
            self.assertIsNone(comp.normalize_time_step(raw), raw)
        self.assertIsNone(comp.time_step_error({}))
        self.assertIsNone(comp.time_step_error({"time_step": "15"}))
        err = comp.time_step_error({"time_step": "7"})
        self.assertIn("7", err)
        self.assertIn("5, 10, 15, 30, 60", err)

    def test_plan_default_preserved_and_configured(self):
        self.assertEqual(comp.plan(product())["time_step"], 30)
        plan = comp.plan(product(extra=["time_step: 15"]))
        self.assertEqual(plan["time_step"], 15)
        self.assertEqual(plan["time_step_declared"], "15")
        # Invalid step: generation falls back to the default, the
        # checker-facing helper reports it (W021 wiring point).
        plan = comp.plan(product(extra=["time_step: 7"]))
        self.assertEqual(plan["time_step"], 30)
        self.assertIsNotNone(
            comp.time_step_error(plan["design"]["fields"]))
        # time_step alone activates the component system (default skin)
        plan = comp.plan(product(skin=None, native=None,
                                 extra=["time_step: 10"]))
        self.assertIsNotNone(plan)
        self.assertEqual(plan["time_step"], 10)

    def test_step_reaches_generated_bundle(self):
        page = web_app(product(extra=["time_step: 15"]))
        self.assertIn("var W_TIME_STEP = 15;", page)
        self.assertIn("[5, 10, 15, 30, 60].indexOf(step)", page)
        default_page = web_app(product())
        self.assertNotIn("W_TIME_STEP =", default_page)
        # Per-control markup override, validated:
        markup = comp.field_markup("op", "slot", "Slot", kind="time",
                                   hidden_attrs="", time_step=5)
        self.assertIn('data-step="5"', markup)
        markup = comp.field_markup("op", "slot", "Slot", kind="time",
                                   hidden_attrs="", time_step=7)
        self.assertIn('data-step="30"', markup)  # invalid -> default
        markup = comp.field_markup("op", "slot", "Slot", kind="time",
                                   hidden_attrs="")
        self.assertNotIn("data-step", markup)  # bundle/default rules
        pair = comp.field_markup("op", "range", "Range",
                                 kind="timerange", hidden_attrs="",
                                 time_step=10)
        self.assertEqual(pair.count('data-step="10"'), 2)


class TestByteBudget(unittest.TestCase):
    def test_bundle_arithmetic_and_tree_shaking(self):
        full = comp.bundle_bytes(skin="warm", used=comp.COMPONENTS)
        shaken = comp.bundle_bytes(skin="warm",
                                   used={"select", "modal", "toast",
                                         "input", "focus", "states",
                                         "table", "scrollbar"})
        self.assertEqual(full["excluded"], [])
        self.assertEqual(shaken["excluded"],
                         ["datepicker", "timepicker", "tooltip",
                          "menu", "tabs", "toggle", "slider"])
        # Excluded components contribute exactly their chunk bytes:
        sizes = comp.component_sizes("warm")
        excluded_bytes = sum(sizes[n][0] + sizes[n][1]
                             for n in shaken["excluded"])
        self.assertEqual(full["total"] - shaken["total"],
                         excluded_bytes)
        self.assertEqual(full["total"],
                         full["css"] + full["js"])
        self.assertEqual(
            full["css"],
            full["skin_bytes"] + sum(
                c["css"] for c in full["components"].values()))
        self.assertEqual(
            full["js"],
            full["core_bytes"] + sum(
                c["js"] for c in full["components"].values()))
        # And the shaken bundle really emits no excluded markers.
        plan = {"skin": "warm", "used": set(shaken["used"]),
                "native_override": True}
        bundle = comp.css(plan) + comp.js(plan)
        for name in shaken["excluded"]:
            self.assertNotIn(f"/*w:{name}*/", bundle)
            self.assertNotIn(f"//w:{name}", bundle)

    def test_per_skin_totals_and_time_step_bytes(self):
        for skin in comp.SKINS:
            report = comp.bundle_bytes(skin=skin,
                                       used=comp.COMPONENTS)
            self.assertEqual(report["skin"], skin)
            self.assertGreater(report["total"], 0)
        stepped = comp.bundle_bytes(skin="warm",
                                    used=comp.COMPONENTS,
                                    time_step=15)
        plain = comp.bundle_bytes(skin="warm", used=comp.COMPONENTS)
        self.assertEqual(
            stepped["total"] - plain["total"],
            len(comp._time_step_js(15).encode()))

    def test_budget_diagnostic_severities(self):
        minimal = comp.plan(product(
            fields="[name: Text, status: Status]",
            inputs="[name: Text]"))
        self.assertIsNone(comp.budget_diagnostic(minimal))
        full = {"skin": "warm", "used": set(comp.COMPONENTS),
                "native_override": True, "component_budget": None}
        diag = comp.budget_diagnostic(full)
        self.assertEqual(diag["code"], "W030")
        self.assertEqual(diag["severity"], "warning")
        self.assertEqual(diag["budget"],
                         comp.DEFAULT_COMPONENT_BUDGET_BYTES)
        self.assertEqual(diag["over_by"],
                         diag["total"] - diag["budget"])
        self.assertTrue(diag["largest"])
        # Author-declared cap exceeded -> error (their hard limit).
        capped = comp.plan(product(extra=["component_budget: 1000"]))
        diag = comp.budget_diagnostic(capped)
        self.assertEqual(diag["severity"], "error")
        self.assertEqual(diag["budget"], 1000)
        # Generous declared cap -> silent.
        roomy = comp.plan(product(
            extra=["component_budget: 999999"]))
        self.assertIsNone(comp.budget_diagnostic(roomy))
        self.assertIsNone(comp.budget_diagnostic(None))
        self.assertIn("component_budget",
                      comp.component_budget_error(
                          {"component_budget": "lots"}))
        self.assertIsNone(comp.component_budget_error(
            {"component_budget": "20000"}))


class TestSkinsGallery(unittest.TestCase):
    def test_gallery_every_component_in_every_skin(self):
        page = skins_gallery.gallery_html()
        self.assertNotIn("http://", page)
        self.assertNotIn("https://", page)
        self.assertNotIn("<link", page)
        frames = re.findall(
            r'data-skin-frame="(\w+)"[^>]*srcdoc="([^"]*)"', page)
        self.assertEqual([f[0] for f in frames], list(comp.SKINS))
        for skin, doc in frames:
            doc = html_mod.unescape(doc)
            with self.subTest(skin=skin):
                self.assertIn(f'data-skin="{skin}"', doc)
                self.assertEqual(comp.skin_of(doc), skin)
                self.assertEqual(set(comp.inventory(doc)),
                                 set(comp.COMPONENTS))
                shown = set(re.findall(
                    r'data-w-component="(\w+)"', doc))
                self.assertEqual(shown, set(comp.COMPONENTS))
                self.assertEqual(comp.native_violations(doc), [])
                self.assertIn("w-portal", doc)
        # Lightweight for a 5-skin interactive page: no external
        # assets, well under half a megabyte.
        self.assertLess(len(page.encode()), 512 * 1024)

    def test_gallery_subset_write_and_unknown(self):
        page = skins_gallery.gallery_html(skins=["warm", "brutal"])
        frames = re.findall(r'data-skin-frame="(\w+)"', page)
        self.assertEqual(frames, ["warm", "brutalist"])
        with self.assertRaises(ValueError):
            skins_gallery.gallery_html(skins=["glassmorphism"])
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "nested", "skins.html")
            report = skins_gallery.write_gallery(path)
            self.assertEqual(report["skins"], list(comp.SKINS))
            self.assertEqual(report["components"],
                             list(comp.COMPONENTS))
            with open(path, encoding="utf-8") as f:
                self.assertEqual(len(f.read().encode()),
                                 report["bytes"])


# ------------------------------------------------------------- DOM stub

HARNESS = r"""
"use strict";
let checks = 0;
function ok(cond, label) {
  checks += 1;
  if (!cond) throw new Error("FAIL: " + label);
}
function camel(name) {
  return name.replace(/^data-/, "").replace(/-([a-z])/g,
    (m, c) => c.toUpperCase());
}
class El {
  constructor(tag) {
    this.tagName = tag.toUpperCase();
    this.children = []; this.parentNode = null;
    this.attributes = {}; this.dataset = {}; this.style = {};
    this.listeners = {}; this.hidden = false; this.value = "";
    this._text = ""; this._classes = new Set(); this._rect = null;
    const self = this;
    this.classList = {
      add: c => { self._classes.add(c); },
      remove: c => { self._classes.delete(c); },
      contains: c => self._classes.has(c),
    };
  }
  get className() { return [...this._classes].join(" "); }
  set className(v) {
    this._classes = new Set(String(v).split(/\s+/).filter(Boolean));
  }
  get id() { return this.attributes.id || ""; }
  set id(v) { this.attributes.id = v; }
  get firstChild() { return this.children[0] || null; }
  get nextSibling() {
    if (!this.parentNode) return null;
    const sibs = this.parentNode.children;
    return sibs[sibs.indexOf(this) + 1] || null;
  }
  get textContent() {
    return this._text + this.children.map(c => c.textContent).join("");
  }
  set textContent(v) { this._text = String(v); this.children = []; }
  setAttribute(name, value) {
    this.attributes[name] = String(value);
    if (name.startsWith("data-")) this.dataset[camel(name)] = String(value);
    if (name === "class") this.className = value;
  }
  getAttribute(name) {
    if (name in this.attributes) return this.attributes[name];
    if (name.startsWith("data-") && camel(name) in this.dataset)
      return this.dataset[camel(name)];
    return null;
  }
  removeAttribute(name) {
    delete this.attributes[name];
    if (name.startsWith("data-")) delete this.dataset[camel(name)];
  }
  appendChild(child) {
    if (child.parentNode) child.parentNode.removeChild(child);
    child.parentNode = this; this.children.push(child); return child;
  }
  insertBefore(child, ref) {
    if (child.parentNode) child.parentNode.removeChild(child);
    child.parentNode = this;
    const i = ref ? this.children.indexOf(ref) : -1;
    if (i < 0) this.children.push(child);
    else this.children.splice(i, 0, child);
    return child;
  }
  removeChild(child) {
    this.children = this.children.filter(c => c !== child);
    child.parentNode = null; return child;
  }
  addEventListener(type, fn) {
    (this.listeners[type] = this.listeners[type] || []).push(fn);
  }
  dispatchEvent(event) {
    if (!event.target) event.target = this;
    let node = this;
    while (node) {
      (node.listeners[event.type] || []).slice()
        .forEach(fn => fn(event));
      if (!event.bubbles) break;
      node = node.parentNode;
    }
    if (event.bubbles)
      (document.listeners[event.type] || []).slice()
        .forEach(fn => fn(event));
    return true;
  }
  focus() { document.activeElement = this; }
  getBoundingClientRect() {
    return this._rect ||
      {left: 0, top: 0, right: 200, bottom: 44, width: 200, height: 44};
  }
  matches(sel) {
    const parts = sel.match(/(\[[^\]]+\]|[.#]?[\w-]+)/g) || [];
    return parts.every(part => {
      if (part.startsWith(".")) return this._classes.has(part.slice(1));
      if (part.startsWith("#")) return this.id === part.slice(1);
      if (part.startsWith("[")) {
        const m = /^\[([\w-]+)(?:="([^"]*)")?\]$/.exec(part);
        const value = this.getAttribute(m[1]);
        return m[2] === undefined ? value !== null : value === m[2];
      }
      return this.tagName === part.toUpperCase();
    });
  }
  querySelectorAll(sel) {
    const out = [];
    const walk = node => node.children.forEach(child => {
      if (child.matches(sel)) out.push(child);
      walk(child);
    });
    walk(this);
    return out;
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
}
const document = {
  body: new El("body"), activeElement: null, listeners: {},
  documentElement: {clientWidth: 1000, clientHeight: 800},
  createElement: tag => new El(tag),
  querySelectorAll(sel) { return this.body.querySelectorAll(sel); },
  querySelector(sel) { return this.body.querySelector(sel); },
  getElementById(id) {
    let found = null;
    const walk = node => node.children.forEach(child => {
      if (child.id === id) found = child;
      walk(child);
    });
    walk(this.body);
    return found;
  },
  addEventListener(type, fn) {
    (this.listeners[type] = this.listeners[type] || []).push(fn);
  },
};
const window = {
  innerWidth: 1000, innerHeight: 800, listeners: {},
  addEventListener(type, fn) {
    (this.listeners[type] = this.listeners[type] || []).push(fn);
  },
};
const location = {hash: ""};
class Event {
  constructor(type, opts) {
    this.type = type; this.bubbles = !!(opts && opts.bubbles);
  }
}
function el(tag, cls, text) {
  const node = new El(tag);
  if (cls) node.className = cls;
  if (text != null) node.textContent = text;
  return node;
}
function key(node, keyName, opts) {
  const event = Object.assign(
    {type: "keydown", key: keyName, bubbles: true,
     preventDefault() { this.defaultPrevented = true; }}, opts || {});
  node.dispatchEvent(event);
  return event;
}
function click(node) {
  node.dispatchEvent({type: "click", bubbles: true,
                      preventDefault() {}});
}
__COMPONENT_JS__

function main() {
  // ---- pure flip/shift placement ----
  const view = {width: 1000, height: 800};
  let r = WholeUI.placeRect(
    {left: 100, top: 100, right: 300, bottom: 148, width: 200, height: 48},
    {width: 200, height: 200}, view, "stretch");
  ok(r.placement === "below" && r.top === 152 && r.left === 100 &&
     r.width === 200 && !r.flipped, "below when it fits");
  r = WholeUI.placeRect(
    {left: 100, top: 700, right: 300, bottom: 748, width: 200, height: 48},
    {width: 200, height: 200}, view, "stretch");
  ok(r.placement === "above" && r.flipped && r.top === 496,
     "flips above near bottom edge");
  r = WholeUI.placeRect(
    {left: 900, top: 100, right: 980, bottom: 148, width: 80, height: 48},
    {width: 240, height: 120}, view, "start");
  ok(r.left === 752, "shifts left at right edge");
  r = WholeUI.placeRect(
    {left: 0, top: 100, right: 80, bottom: 148, width: 80, height: 48},
    {width: 240, height: 120}, view, "start");
  ok(r.left === 8, "shifts right at left edge (8px margin)");
  r = WholeUI.placeRect(
    {left: 900, top: 100, right: 980, bottom: 148, width: 80, height: 48},
    {width: 240, height: 120}, view, "end");
  ok(r.left === 740, "end align: right edges line up");
  r = WholeUI.placeRect(
    {left: 100, top: 100, right: 420, bottom: 148, width: 320, height: 48},
    {width: 200, height: 120}, view, "stretch");
  ok(r.width === 320, "stretch: panel at least trigger width");
  r = WholeUI.placeRect(
    {left: 100, top: 100, right: 300, bottom: 148, width: 200, height: 48},
    {width: 2000, height: 120}, view, "start");
  ok(r.width === 984 && r.left === 8, "width clamped to viewport");
  r = WholeUI.placeRect(
    {left: 100, top: 140, right: 300, bottom: 188, width: 200, height: 48},
    {width: 200, height: 400}, {width: 1000, height: 300}, "stretch");
  ok(r.placement === "above" && r.maxHeight === 128 && r.top === 8,
     "neither side fits: roomier side, height-capped");

  // ---- select in portal, flipped, keyboard/ARIA preserved ----
  const wrap = el("div"); wrap.dataset.wSelect = "";
  const btn = el("button", "w-select-btn");
  btn.setAttribute("aria-haspopup", "listbox");
  btn.setAttribute("aria-expanded", "false");
  btn._rect = {left: 100, top: 700, right: 300, bottom: 748,
               width: 200, height: 48};
  const span = el("span", "w-select-value", "Choose fruit…");
  btn.appendChild(span);
  const hidden = el("input"); hidden.setAttribute("data-w-value", "");
  const list = el("ul", "w-pop w-listbox"); list.hidden = true;
  list.setAttribute("role", "listbox");
  list._rect = {left: 0, top: 0, right: 200, bottom: 200,
                width: 200, height: 200};
  [["", "Choose fruit…"], ["apple", "Apple"], ["banana", "Banana"]]
    .forEach(([value, label]) => {
      const opt = el("li", "w-option", label);
      opt.setAttribute("role", "option");
      opt.dataset.value = value;
      opt.setAttribute("aria-selected", value === "" ? "true" : "false");
      opt.setAttribute("tabindex", "-1");
      list.appendChild(opt);
    });
  wrap.appendChild(btn); wrap.appendChild(hidden); wrap.appendChild(list);
  document.body.appendChild(wrap);
  WholeUI.init(document);
  btn.focus();
  key(btn, "ArrowDown");
  ok(list.hidden === false, "select opens");
  ok(list.parentNode && list.parentNode.classList.contains("w-portal"),
     "listbox rendered into portal layer");
  ok(list.dataset.placement === "above", "listbox flipped above");
  ok(list.style.top === "496px" && list.style.left === "100px" &&
     list.style.width === "200px", "portal position applied");
  ok(btn.getAttribute("aria-expanded") === "true", "aria-expanded");
  ok(document.activeElement === list.children[0], "focus first option");
  key(document.activeElement, "ArrowDown");
  ok(document.activeElement === list.children[1], "ArrowDown in portal");
  key(document.activeElement, "Enter");
  ok(hidden.value === "apple", "choose writes value from portal");
  ok(list.children[1].getAttribute("aria-selected") === "true",
     "aria-selected updated while portalled");
  ok(list.hidden === true && list.parentNode === wrap,
     "close returns listbox home");
  ok(document.activeElement === btn, "focus returns to button");
  // outside click closes + restores
  key(btn, "ArrowDown");
  ok(list.parentNode.classList.contains("w-portal"), "reopens in portal");
  click(document.body);
  ok(list.hidden === true && list.parentNode === wrap,
     "outside click closes and restores home");
  ok(btn.getAttribute("aria-expanded") === "false", "aria collapsed");

  // ---- menu: end-aligned, shifted at right edge ----
  const mw = el("div"); mw.dataset.wMenu = "";
  const mbtn = el("button", "w-menu-btn", "Sections");
  mbtn.setAttribute("aria-haspopup", "menu");
  mbtn.setAttribute("aria-expanded", "false");
  mbtn._rect = {left: 920, top: 16, right: 992, bottom: 60,
                width: 72, height: 44};
  const mlist = el("ul", "w-pop w-menu-pop"); mlist.hidden = true;
  mlist.setAttribute("role", "menu");
  mlist._rect = {left: 0, top: 0, right: 240, bottom: 120,
                 width: 240, height: 120};
  ["Data", "Audit"].forEach(label => {
    const li = el("li");
    const item = el("button", "w-menu-item", label);
    item.setAttribute("role", "menuitem");
    item.dataset.href = "#" + label.toLowerCase();
    li.appendChild(item); mlist.appendChild(li);
  });
  mw.appendChild(mbtn); mw.appendChild(mlist);
  document.body.appendChild(mw);
  WholeUI.init(document);
  key(mbtn, "ArrowDown");
  ok(mlist.parentNode.classList.contains("w-portal"), "menu in portal");
  ok(mlist.style.left === "752px", "menu shifted inside right edge");
  ok(mlist.dataset.placement === "below", "menu below trigger");
  key(document.activeElement, "Escape");
  ok(mlist.hidden === true && mlist.parentNode === mw &&
     document.activeElement === mbtn, "menu Escape restores + refocus");

  // ---- datepicker in portal ----
  const dw = el("div"); dw.dataset.wDatepicker = "";
  dw.dataset.placeholder = "Choose date";
  const dbtn = el("button", "w-date-btn");
  dbtn.setAttribute("aria-haspopup", "dialog");
  dbtn.setAttribute("aria-expanded", "false");
  const dspan = el("span", "w-date-value", "Choose date");
  dbtn.appendChild(dspan);
  const dhidden = el("input"); dhidden.setAttribute("data-w-value", "");
  const dpop = el("div", "w-pop w-date-pop"); dpop.hidden = true;
  dpop.setAttribute("role", "dialog");
  dw.appendChild(dbtn); dw.appendChild(dhidden); dw.appendChild(dpop);
  document.body.appendChild(dw);
  WholeUI.init(document);
  click(dbtn);
  ok(dpop.hidden === false &&
     dpop.parentNode.classList.contains("w-portal"),
     "datepicker dialog in portal");
  key(document.activeElement, "Escape");
  ok(dpop.hidden === true && dpop.parentNode === dw &&
     document.activeElement === dbtn,
     "datepicker Escape restores + refocus");

  // ---- timepicker steps: configured, invalid, default ----
  function timeWrap(step) {
    const tw = el("div"); tw.dataset.wTimepicker = "";
    tw.dataset.placeholder = "Choose time";
    if (step != null) tw.dataset.step = String(step);
    const tbtn = el("button", "w-time-btn");
    tbtn.appendChild(el("span", "w-time-value", "Choose time"));
    const thidden = el("input"); thidden.setAttribute("data-w-value", "");
    const tlist = el("ul", "w-pop w-listbox"); tlist.hidden = true;
    tw.appendChild(tbtn); tw.appendChild(thidden); tw.appendChild(tlist);
    document.body.appendChild(tw);
    return {tw, tbtn, thidden, tlist};
  }
  const t15 = timeWrap(15);
  const tBad = timeWrap(7);
  const tDefault = timeWrap(null);
  WholeUI.init(document);
  ok(t15.tlist.children.length === 96, "15-minute step: 96 options");
  ok(t15.tlist.children[1].dataset.value === "00:15", "step applied");
  ok(tBad.tlist.children.length === 48,
     "invalid step falls back to 30 (no infinite loop)");
  ok(tDefault.tlist.children.length === 48,
     "default 30-minute step preserved");
  key(t15.tbtn, "ArrowDown");
  ok(t15.tlist.parentNode.classList.contains("w-portal"),
     "time listbox in portal");
  key(document.activeElement, "End");
  ok(document.activeElement.dataset.value === "23:45",
     "End = 23:45 at 15-minute steps");
  key(document.activeElement, "Enter");
  ok(t15.thidden.value === "23:45" && t15.tlist.parentNode === t15.tw,
     "time chosen, listbox restored home");

  // ---- tooltip flips into portal ----
  const tip = el("button", "", "Book");
  tip.dataset.wTooltip = "If this fails: offer another slot";
  tip._rect = {left: 100, top: 740, right: 200, bottom: 784,
               width: 100, height: 44};
  document.body.appendChild(tip);
  WholeUI.init(document);
  tip.dispatchEvent({type: "focus", bubbles: true});
  const bubble = document.querySelector(".w-tooltip");
  ok(bubble && bubble.getAttribute("role") === "tooltip",
     "tooltip shows on focus");
  ok(bubble.parentNode.classList.contains("w-portal"),
     "tooltip in portal layer");
  ok(bubble.dataset.placement === "above",
     "tooltip flips above near bottom edge");
  ok(tip.getAttribute("aria-describedby") === bubble.id,
     "tooltip describedby wired");
  tip.dispatchEvent({type: "blur", bubbles: true});
  ok(!document.querySelector(".w-tooltip"), "tooltip hides on blur");

  console.log(JSON.stringify({checks: checks, passed: true}));
}
try { main(); } catch (err) { console.error(err.stack); process.exit(1); }
"""


def run_harness(js):
    harness = HARNESS.replace("__COMPONENT_JS__", js)
    with tempfile.NamedTemporaryFile(
            "w", suffix=".js", delete=False) as f:
        f.write(harness)
        path = f.name
    try:
        return subprocess.run(["node", path], capture_output=True,
                              text=True, timeout=60)
    finally:
        os.unlink(path)


class TestPortalBehaviour(unittest.TestCase):
    def full_js(self, time_step=comp.DEFAULT_TIME_STEP):
        plan = {"skin": "warm", "used": set(comp.COMPONENTS),
                "native_override": True, "time_step": time_step}
        return comp.js(plan)

    def test_portal_flip_and_step_behaviour_in_node(self):
        if not shutil.which("node"):
            js = self.full_js()
            for needle in ("w-portal", "placeRect", "unplacePop",
                           "registerPop", '"above"', '"below"',
                           "aria-expanded", '"Escape"'):
                self.assertIn(needle, js)
            return
        proc = run_harness(self.full_js())
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertIn('"passed":true', proc.stdout)
        checks = int(re.search(r'"checks":(\d+)', proc.stdout).group(1))
        self.assertGreaterEqual(checks, 30)

    def test_design_time_step_config_drives_picker_in_node(self):
        # Bundle-level W_TIME_STEP (from design time_step: 5) applies
        # to a picker with no per-control data-step.
        if not shutil.which("node"):
            self.assertIn("var W_TIME_STEP = 5;", self.full_js(5))
            return
        js = self.full_js(time_step=5)
        self.assertIn("var W_TIME_STEP = 5;", js)
        # Reuse the harness but the default-step expectation changes:
        # tDefault (no data-step) now builds 288 five-minute options.
        harness_js = js
        proc_js = harness_js
        harness = HARNESS.replace("__COMPONENT_JS__", proc_js)
        harness = harness.replace(
            'ok(tDefault.tlist.children.length === 48,',
            'ok(tDefault.tlist.children.length === 288,')
        harness = harness.replace(
            '"default 30-minute step preserved"',
            '"design time_step 5 applied by default"')
        with tempfile.NamedTemporaryFile(
                "w", suffix=".js", delete=False) as f:
            f.write(harness)
            path = f.name
        try:
            proc = subprocess.run(["node", path], capture_output=True,
                                  text=True, timeout=60)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)


if __name__ == "__main__":
    unittest.main()
