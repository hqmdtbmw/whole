"""Whole component system tests (v0.6 Lane 7): skins, tree-shaking,
native_override audit, checker/visual diagnostics, token precedence,
and generated-JS behaviour driven through a Node DOM stub."""
import glob
import os
import re
import shutil
import subprocess
import tempfile
import unittest

from whole.parser import parse
from whole.checker import check, errors
from whole.generator import web_app
from whole.simulator import simulate
from whole.visual import verify_visual
from whole import components as comp

ROOT = os.path.join(os.path.dirname(__file__), "..")


def product(skin="editorial", components=None, native=True, tokens=True,
            fields="[customer: Text, day: Date, slot: TimeRange, "
                   "confirmed: Boolean, status: Status]",
            inputs="[customer: Text, day: Date, slot: TimeRange]",
            font=True):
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
    ]
    if tokens:
        lines += ['  background: "#F7F1DF"', '  ink: "#241A10"',
                  '  accent: "#14532D"']
        if font:
            lines.append('  font: "Verdana, Geneva, sans-serif"')
    if skin:
        lines.append(f"  skin: {skin}")
    if components is not None:
        lines.append(f"  components: [{', '.join(components)}]")
    if native is not None:
        lines.append(f"  native_override: {str(native).lower()}")
    lines += ["}", "surface ClientApp {", "  journeys: [Book]",
              "  design: StudioDesign", "}"]
    return parse("\n".join(lines) + "\n")


def codes(diags, severity=None):
    return [d["code"] for d in diags
            if severity is None or d["severity"] == severity]


class TestSkinRegistry(unittest.TestCase):
    def test_three_genuinely_distinct_skins(self):
        self.assertGreaterEqual(len(comp.SKINS), 3)
        names = sorted(comp.SKINS)
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                va, vb = comp.SKINS[a]["vars"], comp.SKINS[b]["vars"]
                # shape, density and motion all differ, not just colour
                self.assertNotEqual(
                    (va["--w-radius-lg"], va.get("--w-border"),
                     va.get("--w-shadow")),
                    (vb["--w-radius-lg"], vb.get("--w-border"),
                     vb.get("--w-shadow")), (a, b, "shape"))
                self.assertNotEqual(va["--w-pad"], vb["--w-pad"],
                                    (a, b, "density"))
                self.assertNotEqual(
                    (va["--w-motion"], va["--w-ease"]),
                    (vb["--w-motion"], vb["--w-ease"]), (a, b, "motion"))
                self.assertNotEqual(comp.SKINS[a]["tokens"]["font"],
                                    comp.SKINS[b]["tokens"]["font"],
                                    (a, b, "type"))
                self.assertNotEqual(va["--w-label-transform"] +
                                    va["--w-label-spacing"],
                                    vb["--w-label-transform"] +
                                    vb["--w-label-spacing"], (a, b))

    def test_skin_tokens_pass_contrast(self):
        for name, skin in comp.SKINS.items():
            t = skin["tokens"]
            with self.subTest(skin=name):
                self.assertGreaterEqual(
                    comp.contrast(t["ink"], t["background"]), 4.5)
                self.assertGreaterEqual(
                    comp.contrast(t["accent"], t["background"]), 3.0)
                on_accent = max(comp.contrast("#FFFFFF", t["accent"]),
                                comp.contrast(t["ink"], t["accent"]))
                self.assertGreaterEqual(on_accent, 4.5)
                # tap floor: control height never below 44px
                self.assertGreaterEqual(
                    int(skin["vars"]["--w-control-h"][:-2]), 44)

    def test_aliases_and_unknown(self):
        self.assertEqual(comp.normalize_skin("soft-rounded"), "soft")
        self.assertEqual(comp.normalize_skin("mono"), "technical")
        self.assertEqual(comp.normalize_skin("brutalist"), "brutalist")
        self.assertIsNone(comp.normalize_skin("neon-glass"))
        self.assertEqual(comp.normalize_component("dropdown"), "select")
        self.assertEqual(comp.normalize_component("popup"), "modal")
        self.assertIsNone(comp.normalize_component("carousel"))


class TestPlanAndTokens(unittest.TestCase):
    def test_design_node_syntax(self):
        graph = product(skin="soft", components=["tabs", "menu"],
                        native=True)
        plan = comp.plan(graph)
        self.assertEqual(plan["skin"], "soft")
        self.assertTrue(plan["native_override"])
        self.assertTrue({"tabs", "menu", "select", "modal", "toast",
                         "datepicker", "timepicker", "toggle",
                         "scrollbar"} <= plan["used"])
        self.assertEqual(errors(check(graph)), [])

    def test_legacy_graph_has_no_plan_and_keeps_native_select(self):
        graph = product(skin=None, components=None, native=None)
        self.assertIsNone(comp.plan(graph))
        page = web_app(graph)
        self.assertIn("<select", page)          # backward compatible
        self.assertNotIn("/*w:", page)
        result = verify_visual(graph, page, use_headless=False)
        self.assertNotIn("V012", codes(result["diagnostics"]))

    def test_product_tokens_override_skin_tokens(self):
        page = web_app(product(skin="technical"))
        # product background/ink/accent/font win over the skin's
        for token in ("--bg:#F7F1DF", "--ink:#241A10", "--accent:#14532D",
                      "Verdana, Geneva, sans-serif"):
            self.assertIn(token, page)
        self.assertNotIn(comp.SKINS["technical"]["tokens"]["background"],
                         page)
        # but the skin still owns shape/density/motion
        self.assertIn("--w-radius-lg:2px", page)
        self.assertIn("--w-motion:80ms", page)

    def test_skin_tokens_fill_missing_product_tokens(self):
        page = web_app(product(skin="soft", tokens=False))
        t = comp.SKINS["soft"]["tokens"]
        self.assertIn(f"--bg:{t['background']}", page)
        self.assertIn(f"--ink:{t['ink']}", page)
        self.assertIn(f"--accent:{t['accent']}", page)
        self.assertIn(t["font"], page)

    def test_skin_font_applies_when_product_declares_none(self):
        page = web_app(product(skin="editorial", font=False))
        self.assertIn(comp.SKINS["editorial"]["tokens"]["font"], page)
        self.assertIn("--bg:#F7F1DF", page)  # product colour still wins


class TestTreeShaking(unittest.TestCase):
    MINIMAL_FIELDS = "[name: Text, status: Status]"
    MINIMAL_INPUTS = "[name: Text]"

    def minimal(self, **kw):
        return product(fields=self.MINIMAL_FIELDS,
                       inputs=self.MINIMAL_INPUTS, **kw)

    def test_unused_components_are_not_emitted(self):
        page = web_app(self.minimal())
        inventory = comp.inventory(page)
        for absent in ("slider", "datepicker", "timepicker", "toggle",
                       "menu", "tabs", "tooltip"):
            self.assertNotIn(absent, inventory)
            self.assertNotIn(f"/*w:{absent}*/", page)
            self.assertNotIn(f"//w:{absent}", page)
        self.assertNotIn("w-slider", page)
        for present in ("select", "modal", "toast", "input", "table",
                        "focus", "states", "scrollbar"):
            self.assertIn(present, inventory)

    def test_declared_component_is_emitted(self):
        page = web_app(self.minimal(components=["slider", "tabs"]))
        self.assertIn("slider", comp.inventory(page))
        self.assertIn("tabs", comp.inventory(page))
        self.assertIn("/*w:slider*/", page)

    def test_field_driven_components(self):
        page = web_app(product())  # Date + TimeRange + Boolean fields
        inventory = comp.inventory(page)
        self.assertTrue({"datepicker", "timepicker", "toggle"}
                        <= set(inventory))
        self.assertNotIn("slider", inventory)
        percent = product(
            fields="[name: Text, discount_percent: Quantity, "
                   "status: Status]",
            inputs="[name: Text, discount_percent: Quantity]")
        page = web_app(percent)
        self.assertIn("slider", comp.inventory(page))
        self.assertIn('role="slider"', page)
        self.assertIn('aria-valuemax="100"', page)

    def test_emitted_chunk_bytes_match_measured_sizes(self):
        sizes = comp.component_sizes("editorial")
        page = web_app(product(components=["menu", "tabs", "tooltip",
                                           "slider"]))
        for name in comp.COMPONENTS:
            css = re.search(r"/\*w:" + name + r"\*/(.*?)/\*/w:" + name +
                            r"\*/", page, re.S)
            self.assertIsNotNone(css, name)
            self.assertEqual(len(css.group(1).strip().encode()),
                             len(comp._CSS[name].strip().encode()), name)
            self.assertEqual(sizes[name][0],
                             len(comp._CSS[name].encode()), name)
            self.assertEqual(sizes[name][1],
                             len(comp._JS[name].encode()), name)
        # tree-shaken bundle is strictly smaller than the full bundle
        full = comp._full_plan("editorial")
        shaken = comp.plan(self.minimal())
        self.assertLess(len(comp.css(shaken)) + len(comp.js(shaken)),
                        len(comp.css(full)) + len(comp.js(full)))


class TestNativeOverride(unittest.TestCase):
    def test_override_output_has_no_native_controls(self):
        page = web_app(product(components=["menu", "tabs", "tooltip"]))
        for needle in ("<select", "alert(", "confirm(", "prompt(",
                       'type="date"', 'type="time"',
                       'type="datetime-local"', 'type="range"',
                       'type="checkbox"'):
            self.assertNotIn(needle, page)
        self.assertEqual(comp.native_violations(page), [])
        self.assertIn("::-webkit-scrollbar", page)
        self.assertIn("scrollbar-width", page)
        result = verify_visual(product(), page, use_headless=False)
        self.assertNotIn("V012", codes(result["diagnostics"]))
        self.assertTrue(result["passed"], result["diagnostics"])
        self.assertEqual(result["metrics"]["skin"], "editorial")
        self.assertTrue(result["metrics"]["native_override"])

    def test_visual_fails_when_native_control_slips_in(self):
        graph = product()
        page = web_app(graph).replace(
            "</main>", '<select id="x"><option>a</option></select>'
            '<input type="date"></main>')
        result = verify_visual(graph, page, use_headless=False)
        self.assertIn("V012", codes(result["diagnostics"], "error"))
        self.assertFalse(result["passed"])
        page = web_app(graph).replace("::-webkit-scrollbar", "::-x")
        page = page.replace("scrollbar-width", "x-width")
        result = verify_visual(graph, page, use_headless=False)
        self.assertIn("V012", codes(result["diagnostics"], "error"))

    def test_aria_contract_in_markup_and_js(self):
        page = web_app(product(components=["menu", "tabs", "tooltip"]))
        for needle in ('role="listbox"', 'role="option"',
                       'aria-haspopup="listbox"', 'aria-expanded="false"',
                       'aria-haspopup="dialog"', 'role="dialog"',
                       'aria-modal', 'role="switch"', 'aria-checked',
                       'role="tablist"', 'role="tab"', 'role="menu"',
                       'role="menuitem"', 'aria-haspopup="menu"',
                       'data-w-tooltip', 'setAttribute("role", "tooltip")',
                       'aria-live', 'setAttribute("role", "alert")',
                       'data-record-select', 'id="actor"'):
            self.assertIn(needle, page)


class TestCheckerDiagnostics(unittest.TestCase):
    def test_unknown_skin_is_error_listing_skins(self):
        diags = check(product(skin="neon-glass"))
        w021 = [d for d in diags if d["code"] == "W021"]
        self.assertEqual(len(w021), 1)
        self.assertEqual(w021[0]["severity"], "error")
        for skin in comp.SKINS:
            self.assertIn(skin, w021[0]["repair"])

    def test_unknown_component_and_bad_native_value(self):
        diags = check(product(components=["carousel"]))
        self.assertIn("W021", codes(diags, "error"))
        graph = product()
        for node in graph["nodes"]:
            if node["kind"] == "design":
                node["fields"]["native_override"] = "maybe"
        diags = check(graph)
        self.assertIn("W021", codes(diags, "error"))

    def test_mixing_skins_across_surfaces_warns(self):
        graph = product(skin="editorial")
        graph["nodes"].append({
            "id": "design:AdminDesign", "kind": "design",
            "name": "AdminDesign", "extends": None, "line": 99,
            "fields": {"palette": "p", "type": "t", "voice": "v",
                       "motion": "m", "skin": "technical",
                       "background": "#F4F4F5", "ink": "#18181B",
                       "accent": "#1D4ED8"}})
        graph["nodes"].append({
            "id": "surface:AdminApp", "kind": "surface",
            "name": "AdminApp", "extends": None, "line": 100,
            "fields": {"journeys": ["Book"], "design": "AdminDesign"}})
        diags = check(graph)
        mixing = [d for d in diags if d["code"] == "W021"]
        self.assertEqual(len(mixing), 1)
        self.assertEqual(mixing[0]["severity"], "warning")
        self.assertIn("editorial", mixing[0]["message"])
        self.assertIn("technical", mixing[0]["message"])
        self.assertEqual(errors(diags), [])

    def test_native_override_without_skin_warns(self):
        diags = check(product(skin=None, native=True))
        w021 = [d for d in diags if d["code"] == "W021"]
        self.assertEqual(len(w021), 1)
        self.assertEqual(w021[0]["severity"], "warning")
        self.assertIn(comp.DEFAULT_SKIN, w021[0]["repair"])


class TestSkinsProof(unittest.TestCase):
    def test_same_product_in_all_skins(self):
        sizes = {}
        pages = {}
        with tempfile.TemporaryDirectory() as tmp:
            for skin in sorted(comp.SKINS):
                graph = product(skin=skin, font=False,
                                components=["menu", "tabs", "tooltip"])
                self.assertEqual(errors(check(graph)), [])
                page = web_app(graph)
                path = os.path.join(tmp, skin, "index.html")
                os.makedirs(os.path.dirname(path))
                with open(path, "w", encoding="utf-8") as f:
                    f.write(page)
                with open(path, encoding="utf-8") as f:
                    built = f.read()
                sizes[skin] = len(built.encode())
                pages[skin] = built
                self.assertEqual(comp.skin_of(built), skin)
                result = verify_visual(graph, built, use_headless=False)
                self.assertTrue(result["passed"], (skin, result))
                self.assertEqual(result["slop_score"], 0, skin)
                self.assertGreaterEqual(
                    result["metrics"]["smallest_tap_target_px"], 44, skin)
                self.assertGreaterEqual(
                    result["metrics"]["ink_background_contrast"], 4.5)
                self.assertEqual(comp.native_violations(built), [])
        # skins are not identical recolourings (sizes may coincide)
        self.assertEqual(len(sizes), len(comp.SKINS))
        self.assertEqual(len(set(pages.values())), len(comp.SKINS))

    def test_each_skin_with_every_component_visual_clean(self):
        for skin in sorted(comp.SKINS):
            with self.subTest(skin=skin):
                graph = product(skin=skin,
                                components=list(comp.COMPONENTS))
                page = web_app(graph)
                self.assertEqual(set(comp.inventory(page)),
                                 set(comp.COMPONENTS))
                result = verify_visual(graph, page, use_headless=False)
                self.assertTrue(result["passed"], result["diagnostics"])
                self.assertEqual(result["slop_score"], 0)

    def test_examples_declare_varied_skins_and_stay_clean(self):
        skins_seen = set()
        for path in sorted(glob.glob(os.path.join(ROOT, "examples",
                                                  "*.whole"))):
            if os.path.basename(path) == "broken.whole":
                continue  # deliberately fragmentary; no design node
            with self.subTest(example=os.path.basename(path)):
                with open(path, encoding="utf-8") as f:
                    graph = parse(f.read())
                plan = comp.plan(graph)
                self.assertIsNotNone(plan, path)
                skins_seen.add(plan["skin"])
                self.assertEqual(errors(check(graph)), [])
                self.assertTrue(all(r["passed"]
                                    for r in simulate(graph)))
                page = web_app(graph)
                result = verify_visual(graph, page, use_headless=False)
                self.assertTrue(result["passed"], result["diagnostics"])
                self.assertEqual(result["slop_score"], 0)
                if plan["native_override"]:
                    self.assertEqual(comp.native_violations(page), [])
                    for needle in ("<select", "alert(", "confirm(",
                                   'type="date"', 'type="time"'):
                        self.assertNotIn(needle, page)
        self.assertEqual(skins_seen, set(comp.SKINS))

    def test_skins_benchmark_doc_records_measured_bytes(self):
        path = os.path.join(ROOT, "benchmark", "SKINS.md")
        with open(path, encoding="utf-8") as f:
            doc = f.read()
        for skin in comp.SKINS:
            self.assertIn(skin, doc)
            base = comp.component_sizes(skin)["skin"][0]
            self.assertIn(str(base), doc, skin)
        for name, (css_bytes, js_bytes) in \
                comp.component_sizes().items():
            self.assertIn(name, doc)
            self.assertIn(str(css_bytes), doc, name)
            self.assertIn(str(js_bytes), doc, name)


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
    this._text = ""; this._classes = new Set();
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
    return {left: 0, bottom: 0, width: 200, height: 44};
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

async function main() {
  // ---- select: keyboard, ARIA, focus return, typeahead ----
  const wrap = el("div"); wrap.dataset.wSelect = "";
  const btn = el("button", "w-select-btn");
  btn.setAttribute("aria-haspopup", "listbox");
  btn.setAttribute("aria-expanded", "false");
  const span = el("span", "w-select-value", "Choose fruit…");
  btn.appendChild(span);
  const hidden = el("input"); hidden.setAttribute("data-w-value", "");
  hidden.value = "";
  const list = el("ul", "w-listbox"); list.hidden = true;
  list.setAttribute("role", "listbox");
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
  let changes = 0;
  btn.addEventListener("change", () => { changes += 1; });
  WholeUI.init(document);
  btn.focus();
  key(btn, "ArrowDown");
  ok(list.hidden === false, "select opens on ArrowDown");
  ok(btn.getAttribute("aria-expanded") === "true", "aria-expanded true");
  ok(document.activeElement === list.children[0], "focus first option");
  key(document.activeElement, "ArrowDown");
  ok(document.activeElement === list.children[1], "ArrowDown moves");
  key(document.activeElement, "End");
  ok(document.activeElement === list.children[2], "End jumps to last");
  key(document.activeElement, "Home");
  ok(document.activeElement === list.children[0], "Home jumps to first");
  key(document.activeElement, "b");
  ok(document.activeElement === list.children[2], "typeahead finds Banana");
  key(document.activeElement, "Enter");
  ok(hidden.value === "banana", "hidden value set");
  ok(btn.value === "banana", "button value set");
  ok(span.textContent === "Banana", "label updated");
  ok(list.children[2].getAttribute("aria-selected") === "true",
     "aria-selected updated");
  ok(list.hidden === true, "select closes on Enter");
  ok(document.activeElement === btn, "focus returns to button");
  ok(changes === 1, "change fired once");
  key(btn, "ArrowDown");
  key(document.activeElement, "Escape");
  ok(list.hidden === true && hidden.value === "banana",
     "Escape closes without changing value");
  ok(document.activeElement === btn, "Escape returns focus");

  // ---- modal: focus trap, escape, focus return, confirm ----
  const opener = el("button", "", "Delete");
  document.body.appendChild(opener);
  opener.focus();
  const pending = WholeUI.confirmDialog(
    {title: "Delete this booking?", body: "It will be removed.",
     confirmLabel: "Delete", cancelLabel: "Keep it"});
  const dialog = document.querySelector(".w-modal");
  ok(dialog && dialog.getAttribute("role") === "dialog", "dialog role");
  ok(dialog.getAttribute("aria-modal") === "true", "aria-modal");
  const modalButtons = dialog.querySelectorAll("button");
  ok(document.activeElement === modalButtons[0],
     "modal focuses cancel first");
  key(document.activeElement, "Tab");
  ok(document.activeElement === modalButtons[1], "Tab moves to confirm");
  key(document.activeElement, "Tab");
  ok(document.activeElement === modalButtons[0], "Tab wraps (trap)");
  key(document.activeElement, "Tab", {shiftKey: true});
  ok(document.activeElement === modalButtons[1], "Shift+Tab wraps back");
  key(document.activeElement, "Escape");
  ok((await pending) === false, "Escape cancels");
  ok(!document.querySelector(".w-modal"), "dialog removed");
  ok(document.activeElement === opener, "focus returns to opener");
  const pending2 = WholeUI.confirmDialog({title: "Sure?"});
  const dialog2 = document.querySelector(".w-modal");
  click(dialog2.querySelectorAll("button")[1]);
  ok((await pending2) === true, "confirm resolves true");

  // ---- datepicker: open, arrows, select, month paging ----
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
  ok(dpop.hidden === false, "datepicker opens");
  ok(dbtn.getAttribute("aria-expanded") === "true", "date aria-expanded");
  const days = dpop.querySelectorAll(".w-day");
  const now = new Date();
  const expectedDays =
    new Date(now.getFullYear(), now.getMonth() + 1, 0).getDate();
  ok(days.length === expectedDays, "calendar renders the month");
  ok(document.activeElement.classList.contains("w-day"),
     "focus lands on a day");
  const before = document.activeElement.dataset.date;
  key(document.activeElement, "ArrowRight");
  ok(document.activeElement.dataset.date !== before,
     "ArrowRight moves a day");
  const chosen = document.activeElement.dataset.date;
  key(document.activeElement, "Enter");
  ok(dhidden.value === chosen, "date value written as ISO");
  ok(/^\d{4}-\d{2}-\d{2}$/.test(dhidden.value), "ISO format");
  ok(dpop.hidden === true, "datepicker closes on select");
  ok(document.activeElement === dbtn, "focus returns to date button");
  ok(dspan.textContent.length > 4, "date label formatted");
  click(dbtn);
  const titleBefore = dpop.querySelector(".w-date-title").textContent;
  key(document.activeElement, "PageDown");
  ok(dpop.querySelector(".w-date-title").textContent !== titleBefore,
     "PageDown moves a month");
  key(document.activeElement, "Escape");
  ok(dpop.hidden === true, "Escape closes datepicker");

  // ---- timepicker ----
  const tw = el("div"); tw.dataset.wTimepicker = "";
  tw.dataset.placeholder = "Choose time"; tw.dataset.step = "30";
  const tbtn = el("button", "w-time-btn");
  const tspan = el("span", "w-time-value", "Choose time");
  tbtn.appendChild(tspan);
  const thidden = el("input"); thidden.setAttribute("data-w-value", "");
  const tlist = el("ul", "w-listbox"); tlist.hidden = true;
  tw.appendChild(tbtn); tw.appendChild(thidden); tw.appendChild(tlist);
  document.body.appendChild(tw);
  WholeUI.init(document);
  ok(tlist.children.length === 48, "48 half-hour options built");
  key(tbtn, "ArrowDown");
  ok(tlist.hidden === false, "timepicker opens");
  key(document.activeElement, "End");
  ok(document.activeElement.dataset.value === "23:30", "End = 23:30");
  key(document.activeElement, "Enter");
  ok(thidden.value === "23:30", "time value written");

  // ---- toggle + slider ----
  const gw = el("div"); gw.dataset.wToggle = "";
  const gbtn = el("button", "w-toggle");
  gbtn.setAttribute("role", "switch");
  gbtn.setAttribute("aria-checked", "false");
  const glabel = el("span", "w-toggle-label", "Off");
  gbtn.appendChild(glabel);
  const ghidden = el("input"); ghidden.setAttribute("data-w-value", "");
  ghidden.value = "false";
  gw.appendChild(gbtn); gw.appendChild(ghidden);
  document.body.appendChild(gw);
  const sw = el("div"); sw.dataset.wSlider = "";
  const scontrol = el("div", "w-slider");
  scontrol.setAttribute("role", "slider");
  scontrol.setAttribute("aria-valuemin", "0");
  scontrol.setAttribute("aria-valuemax", "100");
  const fill = el("span", "w-slider-fill");
  const thumb = el("span", "w-slider-thumb");
  const readout = el("span", "w-slider-value", "0%");
  scontrol.appendChild(fill); scontrol.appendChild(thumb);
  scontrol.appendChild(readout);
  const shidden = el("input"); shidden.setAttribute("data-w-value", "");
  shidden.value = "0";
  sw.appendChild(scontrol); sw.appendChild(shidden);
  document.body.appendChild(sw);
  WholeUI.init(document);
  click(gbtn);
  ok(ghidden.value === "true" &&
     gbtn.getAttribute("aria-checked") === "true" &&
     glabel.textContent === "On", "toggle switches on");
  key(scontrol, "ArrowRight");
  ok(shidden.value === "1" &&
     scontrol.getAttribute("aria-valuenow") === "1", "slider ArrowRight");
  key(scontrol, "End");
  ok(shidden.value === "100", "slider End");
  key(scontrol, "Home");
  ok(shidden.value === "0", "slider Home");
  key(scontrol, "PageUp");
  ok(shidden.value === "10", "slider PageUp");

  // ---- tabs + menu ----
  const tabsWrap = el("div"); tabsWrap.dataset.wTabs = "";
  tabsWrap.setAttribute("role", "tablist");
  const tabA = el("button", "w-tab", "Data");
  tabA.setAttribute("role", "tab");
  tabA.setAttribute("aria-controls", "panel-data");
  const tabB = el("button", "w-tab", "Audit");
  tabB.setAttribute("role", "tab");
  tabB.setAttribute("aria-controls", "panel-audit");
  tabsWrap.appendChild(tabA); tabsWrap.appendChild(tabB);
  const panelA = el("section"); panelA.id = "panel-data";
  const panelB = el("section"); panelB.id = "panel-audit";
  document.body.appendChild(tabsWrap);
  document.body.appendChild(panelA); document.body.appendChild(panelB);
  const mw = el("div"); mw.dataset.wMenu = "";
  const mbtn = el("button", "w-menu-btn", "Sections");
  mbtn.setAttribute("aria-haspopup", "menu");
  mbtn.setAttribute("aria-expanded", "false");
  const mlist = el("ul", "w-pop w-menu-pop"); mlist.hidden = true;
  mlist.setAttribute("role", "menu");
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
  ok(panelA.hidden === false && panelB.hidden === true,
     "first tab panel visible");
  ok(tabA.getAttribute("aria-selected") === "true", "tab aria-selected");
  key(tabA, "ArrowRight");
  ok(panelB.hidden === false && panelA.hidden === true,
     "ArrowRight activates next tab");
  ok(document.activeElement === tabB, "tab focus follows");
  key(mbtn, "ArrowDown");
  ok(mlist.hidden === false, "menu opens");
  ok(document.activeElement.textContent === "Data",
     "menu focuses first item");
  key(document.activeElement, "ArrowDown");
  ok(document.activeElement.textContent === "Audit", "menu ArrowDown");
  key(document.activeElement, "Escape");
  ok(mlist.hidden === true && document.activeElement === mbtn,
     "menu Escape closes and refocuses");

  // ---- toast announcements + tooltip ----
  WholeUI.toast("Booking saved.", false);
  const region = document.querySelector(".w-toasts");
  ok(region && region.getAttribute("aria-live") === "polite",
     "toast live region");
  ok(region.textContent.includes("Booking saved."), "toast message");
  const errorToast = WholeUI.toast("Slot taken.", true);
  ok(errorToast.getAttribute("role") === "alert", "error toast alerts");
  const dismiss = errorToast.querySelector(".w-toast-close");
  ok(dismiss.getAttribute("aria-label") === "Dismiss notification",
     "toast dismiss labelled");
  click(dismiss);
  ok(!region.textContent.includes("Slot taken."), "toast dismisses");
  const tip = el("button", "", "Book");
  tip.dataset.wTooltip = "If this fails: offer another slot";
  document.body.appendChild(tip);
  WholeUI.init(document);
  tip.dispatchEvent({type: "focus", bubbles: true});
  const bubble = document.querySelector(".w-tooltip");
  ok(bubble && bubble.getAttribute("role") === "tooltip",
     "tooltip shows on focus");
  ok(tip.getAttribute("aria-describedby") === bubble.id,
     "tooltip describedby wired");
  tip.dispatchEvent({type: "blur", bubbles: true});
  ok(!document.querySelector(".w-tooltip"), "tooltip hides on blur");

  console.log(JSON.stringify({checks: checks, passed: true}));
}
main().then(() => process.exit(0), err => {
  console.error(err.stack); process.exit(1);
});
"""


class TestGeneratedJsBehaviour(unittest.TestCase):
    def component_js(self):
        page = web_app(product(components=list(comp.COMPONENTS)))
        match = re.search(r'("use strict";\nvar WholeUI = .*?'
                          r"WholeUI\.init\(document\);)", page, re.S)
        self.assertIsNotNone(match)
        return match.group(1)

    def test_component_js_behaviour_in_node_dom_stub(self):
        if not shutil.which("node"):
            # No Node in this environment: fall back to rigorous static
            # assertions on the keyboard/ARIA handlers instead of
            # silently skipping the behaviour contract.
            js = self.component_js()
            for needle in ('"ArrowDown"', '"ArrowUp"', '"Home"', '"End"',
                           '"Escape"', '"Enter"', '"Tab"',
                           "aria-expanded", "aria-selected", "aria-modal",
                           "aria-checked", "aria-valuenow", "focus()"):
                self.assertIn(needle, js)
            return
        harness = HARNESS.replace("__COMPONENT_JS__",
                                  self.component_js())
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
        self.assertIn('"passed":true', proc.stdout)
        checks = int(re.search(r'"checks":(\d+)', proc.stdout).group(1))
        self.assertGreaterEqual(checks, 40)

    def test_generated_js_syntax_valid_for_examples(self):
        if not shutil.which("node"):
            self.skipTest("node not available for --check")
        for path in sorted(glob.glob(os.path.join(ROOT, "examples",
                                                  "*.whole"))):
            if os.path.basename(path) == "broken.whole":
                continue
            with open(path, encoding="utf-8") as f:
                page = web_app(parse(f.read()))
            script = re.search(r"<script>(.*)</script>", page, re.S)
            with tempfile.NamedTemporaryFile(
                    "w", suffix=".js", delete=False) as f:
                f.write(script.group(1))
                tmp = f.name
            try:
                proc = subprocess.run(["node", "--check", tmp],
                                      capture_output=True, text=True)
                self.assertEqual(proc.returncode, 0,
                                 (path, proc.stderr))
            finally:
                os.unlink(tmp)


if __name__ == "__main__":
    unittest.main()
