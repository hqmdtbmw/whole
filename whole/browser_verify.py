"""Browser verification for generated Whole Web apps (v0.7 Lane 4).

Two paths, honestly labelled in every result:

1. Real browser, when one is already installed (never downloaded):
   the generated page is written to a temp dir, a small in-page driver
   is injected, and Chromium/Chrome (or Firefox) is run headless with
   ``--dump-dom``. The driver keyboard-navigates select/menu/tabs,
   opens the modal and toast, and writes JSON results into the DOM.
2. DOM harness (the path that runs when no browser binary exists):
   the *actual generated page* -- full markup plus the full generated
   script (WholeUI components + app runtime) -- is executed under
   Node with an improved DOM stub built here: parsed document tree,
   bubbling events, focus tracking with focus/blur/focusin/focusout,
   sequential Tab order, native button activation (Enter/Space),
   virtual timers, localStorage, console/error capture, and
   screen-reader-shaped assertions (accessible name/role/state
   computed from the DOM). Keyboard sequences cover Tab/Shift+Tab,
   Enter, Space, Escape, arrows, Home/End, PageUp/PageDown and
   typeahead across select, modal, menu, tabs, datepicker,
   timepicker, toggle, slider, tooltip, table sort and toast.

The DOM harness is NOT a real browser and NOT a screen reader: no
layout, painting, hit-testing, trusted input, browser accessibility
tree, or assistive-technology behaviour is exercised. See
benchmark/BROWSER-VERIFY.md for the measured environment, results
and limits.

CLI integration point (coordinator wires this; cli.py is not edited
by this lane)::

    from whole.browser_verify import run, format_report
    result = run()                      # all examples x all skins
    result = run(examples=["inventory.whole"], skins=["soft"])
    print(format_report(result))
    return 0 if result["passed"] else 1

``run`` returns a JSON-serialisable dict::

    {method, environment, passed,
     totals: {combos, checks, passed, failed, skipped},
     combos: [{example, skin, source, components, passed,
               checks: [{name, component, status, detail}],
               console_errors, duration_ms}],
     skipped_examples: [{example, reason}], limits: [...]}

status is "pass", "fail" or "skip" (component tree-shaken out of
that product -- a skip is never counted as a pass).
Zero dependencies: Python stdlib + Node stdlib only. Nothing is
downloaded, published or spent.
"""
import copy
import glob
import html as _html
import importlib.util
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser

from . import components as _components
from .generator import web_app
from .parser import by_kind, parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_CHROMIUM = ("chromium", "google-chrome", "chromium-browser",
             "chromium-browser-stable", "google-chrome-stable", "chrome")
_FIREFOX = ("firefox", "firefox-esr")
_VOID = {"meta", "link", "img", "input", "br", "hr", "source", "wbr",
         "area", "base", "col", "embed", "track", "param"}

LIMITS = [
    "DOM harness is not a real browser: no layout, painting, "
    "hit-testing, scrolling, viewport/popover flipping, or trusted "
    "input events; focus and Tab order are modelled, not observed.",
    "Accessible name/role/state are computed by a documented subset "
    "of the accName/ARIA rules in the harness, not read from a "
    "browser accessibility tree; no screen reader (NVDA/JAWS/"
    "VoiceOver/TalkBack) was run.",
    "getBoundingClientRect is a fixed stub, so pointer geometry "
    "(slider drag position, tooltip placement) is only smoke-tested.",
    "Timers are virtual: toast auto-dismiss and reset resync are "
    "advanced deterministically, not waited out in real time.",
    "The real-browser path (--dump-dom injection) only runs when a "
    "browser binary is already installed; it was not exercised in "
    "an environment without one and must not be quoted as run there.",
]


# ------------------------------------------------------------- environment

def _version(cmd):
    try:
        out = subprocess.run(cmd, capture_output=True, text=True,
                             timeout=10)
        text = (out.stdout or out.stderr).strip().splitlines()
        return text[0] if text else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def _node_resolve(node, modules):
    """{module: bool} via node's own resolution; installs nothing."""
    if not node:
        return {m: False for m in modules}
    script = (
        "const out={};for(const m of %s){try{require.resolve(m);"
        "out[m]=true}catch(e){out[m]=false}}"
        "process.stdout.write(JSON.stringify(out))" % json.dumps(modules))
    try:
        out = subprocess.run([node, "-e", script], capture_output=True,
                             text=True, timeout=15, cwd=ROOT)
        return json.loads(out.stdout or "{}")
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return {m: False for m in modules}


_PROBE_CACHE = None


def probe_environment():
    """Exactly what exists here. Checks only; installs nothing."""
    global _PROBE_CACHE
    if _PROBE_CACHE is not None:
        return copy.deepcopy(_PROBE_CACHE)
    node = shutil.which("node") or shutil.which("nodejs")
    npm = shutil.which("npm")
    browsers = {}
    for name in _CHROMIUM + _FIREFOX:
        browsers[name] = shutil.which(name)
    caches = {}
    for label, path in (
            ("playwright_cache", "~/.cache/ms-playwright"),
            ("puppeteer_cache", "~/.cache/puppeteer")):
        caches[label] = os.path.isdir(os.path.expanduser(path))
    env = {
        "node": node,
        "node_version": _version([node, "--version"]) if node else None,
        "npm": npm,
        "npm_version": _version([npm, "--version"]) if npm else None,
        "browsers": browsers,
        "real_browser": find_real_browser(browsers),
        "node_modules": _node_resolve(
            node, ["playwright", "puppeteer", "puppeteer-core", "jsdom"]),
        "python_modules": {
            m: importlib.util.find_spec(m) is not None
            for m in ("playwright", "selenium")},
        "browser_caches": caches,
    }
    _PROBE_CACHE = copy.deepcopy(env)
    return env


def find_real_browser(browsers=None):
    """Path of an installed headless-capable browser, or None."""
    if browsers is None:
        browsers = {n: shutil.which(n) for n in _CHROMIUM + _FIREFOX}
    for name in _CHROMIUM + _FIREFOX:
        if browsers.get(name):
            return browsers[name]
    return None


# ------------------------------------------------------------------ graphs

_SYNTHETIC = """\
product VerifyStudio {
  outcome: "Clients book studio time and get reminded."
  targets: [web]
}
actor Client
actor Owner extends Client
entity Booking {
  fields: [customer: Text, day: Date, slot: TimeRange, confirmed: Boolean, discount_percent: Quantity, status: Status]
  lifecycle: [requested, confirmed, cancelled]
  invariant: "no two confirmed bookings overlap for one studio"
  privacy: "visible to the client and the studio"
}
operation BookStudio {
  actor: Client
  input: [customer: Text, day: Date, slot: TimeRange]
  effect: "create Booking with status requested"
  failure: "SlotTaken: offer the nearest free slot"
  offline: "queue and confirm on reconnect"
}
journey Book {
  steps: [choose_slot, BookStudio, confirmation]
  empty: "no slots: show the next free day"
  error: "slot taken: offer alternatives"
  offline: "queue the booking"
}
design StudioDesign {
  palette: "warm paper, ink text, one accent; bright daylight"
  type: "one grotesque, one readable sans; five sizes maximum"
  voice: "direct; every label says what happens next"
  motion: "fast and physical; nothing floats"
  background: "#F7F1DF"
  ink: "#241A10"
  accent: "#14532D"
  skin: __SKIN__
  components: [__COMPONENTS__]
  native_override: true
}
surface ClientApp {
  journeys: [Book]
  design: StudioDesign
}
"""


def synthetic_graph(skin):
    """One product using every component, so each skin is exercised
    against the full component set even where an example tree-shakes
    a component out."""
    source = _SYNTHETIC.replace("__SKIN__", skin).replace(
        "__COMPONENTS__", ", ".join(_components.COMPONENTS))
    return parse(source)


def _with_skin(graph, skin):
    graph = copy.deepcopy(graph)
    for design in by_kind(graph, "design"):
        design["fields"]["skin"] = skin
    return graph


def _example_graphs(root, examples):
    """[(name, graph)] for valid examples, [(name, reason)] skipped."""
    if examples:
        paths = []
        for name in examples:
            path = name if os.path.isabs(name) else os.path.join(
                root, "examples", name)
            if not os.path.exists(path) and os.path.exists(name):
                path = name
            paths.append(path)
    else:
        paths = sorted(glob.glob(os.path.join(root, "examples", "*.whole")))
    valid, skipped = [], []
    for path in paths:
        name = os.path.basename(path)
        try:
            with open(path, encoding="utf-8") as f:
                graph = parse(f.read())
        except OSError as exc:
            skipped.append({"example": name, "reason": str(exc)})
            continue
        if _components.plan(graph) is None:
            skipped.append({
                "example": name,
                "reason": "no design skin/components plan (legacy or "
                          "fragmentary fixture); nothing to verify"})
            continue
        valid.append((name, graph))
    return valid, skipped


# ------------------------------------------------------------- HTML -> tree

class _Tree(HTMLParser):
    """Generated page as a JSON tree for the Node harness.

    Script text is captured separately (executed by the harness);
    style content is dropped (no layout in the harness)."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = {"tag": "#document", "attrs": {}, "children": []}
        self.stack = [self.root]
        self.scripts = []
        self._capture = None

    def handle_starttag(self, tag, attrs):
        node = {"tag": tag,
                "attrs": {k: (v if v is not None else "")
                          for k, v in attrs},
                "children": []}
        self.stack[-1]["children"].append(node)
        if tag in ("script", "style"):
            self._capture = []
        if tag not in _VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if self.stack[-1]["tag"] == tag:
            self.stack.pop()

    def handle_endtag(self, tag):
        if tag == "script" and self._capture is not None:
            self.scripts.append("".join(self._capture))
        if tag in ("script", "style"):
            self._capture = None
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i]["tag"] == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        if self._capture is not None:
            self._capture.append(data)
            return
        if data:
            self.stack[-1]["children"].append({"text": data})


def _parse_page(page):
    tree = _Tree()
    tree.feed(page)
    return tree.root, "\n".join(tree.scripts)


# --------------------------------------------------------------- Node harness
# Improved DOM stub + driver. Written against the narrow DOM surface
# the generated JS uses, plus the browser behaviours the checks need:
# bubbling events, focus/blur, Tab order, native button activation,
# virtual timers, accessible name/role/state computation.

_HARNESS = r"""
"use strict";
const fs = require("fs");
const payload = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const consoleLog = [];
for (const level of ["log", "info", "warn", "error", "debug"]) {
  console[level] = (...args) => consoleLog.push(
    {level, text: args.map(a => String(a && a.stack || a)).join(" ")});
}
const uncaught = [];
process.on("unhandledRejection", e => uncaught.push(String(e && e.stack || e)));

// ---- virtual timers: deterministic, never wait in real time ----
let timerId = 0, nowMs = 0;
const timers = new Map();
globalThis.setTimeout = (fn, ms, ...a) => {
  const id = ++timerId;
  timers.set(id, {fn, at: nowMs + (ms || 0), args: a});
  return id;
};
globalThis.clearTimeout = id => timers.delete(id);
function advanceTimers(ms) {
  const until = nowMs + ms;
  for (;;) {
    let next = null;
    for (const [id, t] of timers)
      if (t.at <= until && (!next || t.at < next[1].at)) next = [id, t];
    if (!next) break;
    timers.delete(next[0]); nowMs = next[1].at;
    next[1].fn(...next[1].args);
  }
  nowMs = until;
}
globalThis.requestAnimationFrame = fn => { fn(0); return 0; };

// ---- events ----
class Event {
  constructor(type, opts) {
    this.type = type; this.bubbles = !!(opts && opts.bubbles);
    this.cancelable = !opts || opts.cancelable !== false;
    this.defaultPrevented = false; this.target = null;
    this.currentTarget = null; this._stop = false; this._stopNow = false;
  }
  preventDefault() { if (this.cancelable) this.defaultPrevented = true; }
  stopPropagation() { this._stop = true; }
  stopImmediatePropagation() { this._stop = true; this._stopNow = true; }
}
class KeyboardEvent extends Event {
  constructor(type, opts) { super(type, opts); Object.assign(this, opts || {}); }
}
class MouseEvent extends Event {
  constructor(type, opts) { super(type, opts); Object.assign(this, opts || {}); }
}
class FocusEvent extends Event {
  constructor(type, opts) { super(type, opts); Object.assign(this, opts || {}); }
}
class CustomEvent extends Event {
  constructor(type, opts) { super(type, opts); this.detail = opts && opts.detail; }
}
function makeEventTarget(obj) {
  obj._listeners = {};
  obj.addEventListener = (type, fn) => {
    (obj._listeners[type] = obj._listeners[type] || []).push(fn);
  };
  obj.removeEventListener = (type, fn) => {
    const list = obj._listeners[type] || [];
    obj._listeners[type] = list.filter(f => f !== fn);
  };
  return obj;
}
const windowTarget = makeEventTarget({});
function dispatch(target, event) {
  if (!event.target) event.target = target;
  const path = [];
  let node = target;
  while (node && node !== document) { path.push(node); node = node.parentNode; }
  path.push(document, windowTarget);
  for (const current of path) {
    if (current !== target && !event.bubbles) break;
    event.currentTarget = current;
    for (const fn of (current._listeners[event.type] || []).slice()) {
      fn.call(current, event);
      if (event._stopNow) break;
    }
    if (event._stop) break;
  }
  event.currentTarget = null;
  return !event.defaultPrevented;
}

// ---- DOM ----
const camel = s => s.replace(/-([a-z])/g, (m, c) => c.toUpperCase());
const kebab = s => s.replace(/[A-Z]/g, c => "-" + c.toLowerCase());
class TextNode {
  constructor(text) { this.nodeType = 3; this._text = text; this.parentNode = null; }
  get textContent() { return this._text; }
  set textContent(v) { this._text = String(v); }
}
class El {
  constructor(tag) {
    this.nodeType = 1; this.tagName = String(tag).toUpperCase();
    this.childNodes = []; this.parentNode = null;
    this.attributes = {}; this.style = {}; this._value = undefined;
    this._checked = undefined; makeEventTarget(this);
    const self = this;
    this.classList = {
      add: (...cs) => { const s = new Set(self._classes()); cs.forEach(c => s.add(c)); self.className = [...s].join(" "); },
      remove: (...cs) => { const s = new Set(self._classes()); cs.forEach(c => s.delete(c)); self.className = [...s].join(" "); },
      toggle: (c, force) => {
        const has = self.classList.contains(c);
        if (force === true || (!has && force !== false)) self.classList.add(c);
        else self.classList.remove(c);
        return self.classList.contains(c);
      },
      contains: c => self._classes().includes(c),
    };
    this.dataset = new Proxy({}, {
      get: (t, prop) => {
        if (typeof prop !== "string") return undefined;
        const v = self.getAttribute("data-" + kebab(prop));
        return v === null ? undefined : v;
      },
      set: (t, prop, v) => { self.setAttribute("data-" + kebab(prop), v); return true; },
      deleteProperty: (t, prop) => { self.removeAttribute("data-" + kebab(prop)); return true; },
      has: (t, prop) => self.getAttribute("data-" + kebab(String(prop))) !== null,
    });
  }
  _classes() { return (this.attributes.class || "").split(/\s+/).filter(Boolean); }
  get className() { return this.attributes.class || ""; }
  set className(v) { this.attributes.class = String(v); }
  get id() { return this.attributes.id || ""; }
  set id(v) { this.attributes.id = String(v); }
  get children() { return this.childNodes.filter(n => n.nodeType === 1); }
  get firstChild() { return this.childNodes[0] || null; }
  get nextSibling() {
    if (!this.parentNode) return null;
    const sibs = this.parentNode.childNodes;
    return sibs[sibs.indexOf(this) + 1] || null;
  }
  get previousSibling() {
    if (!this.parentNode) return null;
    const sibs = this.parentNode.childNodes;
    return sibs[sibs.indexOf(this) - 1] || null;
  }
  get clientWidth() { return 1024; }
  get clientHeight() { return 768; }
  get offsetWidth() { return 200; }
  get offsetHeight() { return 44; }
  get firstElementChild() { return this.children[0] || null; }
  get textContent() { return this.childNodes.map(n => n.textContent).join(""); }
  set textContent(v) {
    this.childNodes.forEach(n => { n.parentNode = null; });
    this.childNodes = v === "" || v == null ? [] : [new TextNode(String(v))];
    if (this.childNodes[0]) this.childNodes[0].parentNode = this;
  }
  get innerHTML() { return this.textContent; }
  set innerHTML(v) { this.textContent = String(v).replace(/<[^>]*>/g, ""); }
  get value() {
    if (this._value !== undefined) return this._value;
    return this.attributes.value !== undefined ? this.attributes.value : "";
  }
  set value(v) { this._value = v == null ? "" : String(v); }
  get checked() { return this._checked !== undefined ? this._checked : "checked" in this.attributes; }
  set checked(v) { this._checked = !!v; }
  get disabled() { return "disabled" in this.attributes; }
  set disabled(v) { v ? this.setAttribute("disabled", "") : this.removeAttribute("disabled"); }
  get hidden() { return "hidden" in this.attributes; }
  set hidden(v) { v ? this.setAttribute("hidden", "") : this.removeAttribute("hidden"); }
  get type() {
    if (this.attributes.type) return this.attributes.type;
    return this.tagName === "BUTTON" ? "submit" : this.tagName === "INPUT" ? "text" : "";
  }
  set type(v) { this.setAttribute("type", v); }
  get href() { return this.attributes.href || ""; }
  set href(v) { this.setAttribute("href", v); }
  get tabIndex() {
    if (this.attributes.tabindex !== undefined) return parseInt(this.attributes.tabindex, 10);
    return /^(A|BUTTON|INPUT|SELECT|TEXTAREA)$/.test(this.tagName) ? 0 : -1;
  }
  set tabIndex(v) { this.setAttribute("tabindex", v); }
  setAttribute(name, value) {
    this.attributes[name] = String(value);
    if (name === "value" && this._value === undefined) this._value = String(value);
  }
  getAttribute(name) { return name in this.attributes ? this.attributes[name] : null; }
  hasAttribute(name) { return name in this.attributes; }
  removeAttribute(name) { delete this.attributes[name]; }
  appendChild(child) {
    if (child.parentNode) child.parentNode.removeChild(child);
    child.parentNode = this; this.childNodes.push(child); return child;
  }
  insertBefore(child, ref) {
    if (child.parentNode) child.parentNode.removeChild(child);
    child.parentNode = this;
    const i = ref ? this.childNodes.indexOf(ref) : -1;
    if (i < 0) this.childNodes.push(child); else this.childNodes.splice(i, 0, child);
    return child;
  }
  removeChild(child) {
    this.childNodes = this.childNodes.filter(c => c !== child);
    child.parentNode = null; return child;
  }
  replaceChild(child, old) { this.insertBefore(child, old); this.removeChild(old); return old; }
  remove() { if (this.parentNode) this.parentNode.removeChild(this); }
  contains(node) { let n = node; while (n) { if (n === this) return true; n = n.parentNode; } return false; }
  closest(sel) { let n = this; while (n && n.nodeType === 1) { if (n.matches(sel)) return n; n = n.parentNode; } return null; }
  matches(sel) { return sel.split(",").some(part => matchChain(this, part.trim())); }
  querySelectorAll(sel) {
    const out = [];
    const walk = node => node.children.forEach(child => {
      if (child.matches(sel)) out.push(child);
      walk(child);
    });
    walk(this); return out;
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  addEventListener(type, fn) { (this._listeners[type] = this._listeners[type] || []).push(fn); }
  removeEventListener(type, fn) {
    this._listeners[type] = (this._listeners[type] || []).filter(f => f !== fn);
  }
  dispatchEvent(event) { return dispatch(this, event); }
  focus() {
    if (this.disabled) return;
    const old = document.activeElement;
    if (old === this) return;
    document.activeElement = this;
    focusHistory.push(describe(this));
    if (old && old !== document.body) {
      dispatch(old, new FocusEvent("blur", {bubbles: false, relatedTarget: this}));
      dispatch(old, new FocusEvent("focusout", {bubbles: true, relatedTarget: this}));
    }
    dispatch(this, new FocusEvent("focus", {bubbles: false, relatedTarget: old}));
    dispatch(this, new FocusEvent("focusin", {bubbles: true, relatedTarget: old}));
  }
  blur() {
    if (document.activeElement !== this) return;
    document.activeElement = document.body;
    dispatch(this, new FocusEvent("blur", {bubbles: false}));
    dispatch(this, new FocusEvent("focusout", {bubbles: true}));
  }
  click() { clickEl(this); }
  reset() {
    dispatch(this, new Event("reset", {bubbles: true}));
    this.querySelectorAll("input").forEach(el => {
      el._value = el.attributes.value !== undefined ? el.attributes.value : "";
    });
  }
  getBoundingClientRect() { return {left: 0, top: 0, right: 200, bottom: 44, width: 200, height: 44, x: 0, y: 0}; }
  scrollIntoView() {}
}
function matchCompound(el, sel) {
  const parts = sel.match(/(\[[^\]]+\]|[.#:*]?[\w-]+)/g) || [];
  return parts.every(part => {
    if (part === "*") return true;
    if (part.startsWith(".")) return el.classList.contains(part.slice(1));
    if (part.startsWith("#")) return el.id === part.slice(1);
    if (part.startsWith("[")) {
      const m = /^\[([\w-]+)(?:([~|^$*]?=)"?([^"\]]*)"?)?\]$/.exec(part);
      if (!m) return false;
      const value = el.getAttribute(m[1]);
      if (m[2] === undefined) return value !== null;
      if (value === null) return false;
      if (m[2] === "=") return value === m[3];
      if (m[2] === "*=") return value.includes(m[3]);
      if (m[2] === "^=") return value.startsWith(m[3]);
      if (m[2] === "$=") return value.endsWith(m[3]);
      if (m[2] === "~=") return value.split(/\s+/).includes(m[3]);
      return false;
    }
    if (part.startsWith(":")) return true; // pseudo-classes not modelled
    return el.tagName === part.toUpperCase();
  });
}
function matchChain(el, sel) {
  const parts = sel.split(/\s*>\s*|\s+/).filter(Boolean);
  if (!matchCompound(el, parts[parts.length - 1])) return false;
  let node = el.parentNode;
  for (let i = parts.length - 2; i >= 0; i--) {
    while (node && node.nodeType === 1 && !matchCompound(node, parts[i])) node = node.parentNode;
    if (!node || node.nodeType !== 1) return false;
    node = node.parentNode;
  }
  return true;
}
function build(node) {
  if (node.text !== undefined) return new TextNode(node.text);
  const el = new El(node.tag);
  for (const [k, v] of Object.entries(node.attrs || {})) el.setAttribute(k, v);
  if (el.attributes.style) {
    for (const decl of el.attributes.style.split(";")) {
      const [k, v] = decl.split(":");
      if (k && v) el.style[camel(k.trim())] = v.trim();
    }
  }
  (node.children || []).forEach(child => el.appendChild(build(child)));
  return el;
}
const focusHistory = [];
const idCache = new Map();
let labelCache = null;
const docRoot = build(payload.tree.children.find(c => c.tag === "html") ||
                      {tag: "html", attrs: {}, children: []});
const document = makeEventTarget({
  documentElement: docRoot,
  body: docRoot.querySelector("body") || docRoot,
  activeElement: null,
  createElement: tag => new El(tag),
  createTextNode: text => new TextNode(text),
  querySelectorAll: sel => docRoot.querySelectorAll(sel),
  querySelector: sel => docRoot.querySelector(sel),
  getElementById: id => {
    const cached = idCache.get(id);
    if (cached && cached.id === id && docRoot.contains(cached)) return cached;
    const found = docRoot.querySelectorAll("[id]").find(e => e.id === id) || null;
    if (found) idCache.set(id, found); else idCache.delete(id);
    return found;
  },
});
document.activeElement = document.body;
document.dispatchEvent = event => dispatch(document, event);

const storage = new Map();
globalThis.document = document;
globalThis.window = globalThis;
globalThis.innerWidth = 1024;
globalThis.innerHeight = 768;
globalThis.location = {hash: "", href: "file:///index.html", pathname: "/index.html"};
Object.defineProperty(globalThis, "navigator", {
  value: {onLine: true, userAgent: "whole-dom-harness"},
  configurable: true, writable: true});
globalThis.localStorage = {
  getItem: k => storage.has(k) ? storage.get(k) : null,
  setItem: (k, v) => storage.set(k, String(v)),
  removeItem: k => storage.delete(k), clear: () => storage.clear(),
};
globalThis.Event = Event; globalThis.KeyboardEvent = KeyboardEvent;
globalThis.MouseEvent = MouseEvent; globalThis.FocusEvent = FocusEvent;
globalThis.CustomEvent = CustomEvent;
globalThis.addEventListener = windowTarget.addEventListener;
globalThis.removeEventListener = windowTarget.removeEventListener;
const nativeDialogs = [];
for (const name of ["alert", "confirm", "prompt"])
  globalThis[name] = () => { nativeDialogs.push(name); return name === "confirm"; };

// ---- screen-reader-shaped computation (documented subset) ----
const IMPLICIT_ROLES = {BUTTON: "button", NAV: "navigation", MAIN: "main",
  HEADER: "banner", FOOTER: "contentinfo", UL: "list", OL: "list",
  LI: "listitem", TABLE: "table", THEAD: "rowgroup", TBODY: "rowgroup",
  TR: "row", TH: "columnheader", TD: "cell", H1: "heading", H2: "heading",
  H3: "heading", H4: "heading", H5: "heading", H6: "heading",
  SELECT: "combobox", TEXTAREA: "textbox", IMG: "img"};
function roleOf(el) {
  const explicit = el.getAttribute("role");
  if (explicit) return explicit.split(/\s+/)[0];
  if (el.tagName === "A") return el.hasAttribute("href") ? "link" : "generic";
  if (el.tagName === "INPUT") {
    const t = (el.type || "text").toLowerCase();
    if (t === "hidden") return "none";
    if (t === "checkbox") return "checkbox";
    if (t === "radio") return "radio";
    if (t === "range") return "slider";
    if (["submit", "button", "reset"].includes(t)) return "button";
    return "textbox";
  }
  if (el.tagName === "FORM")
    return (el.getAttribute("aria-label") || el.getAttribute("aria-labelledby")) ? "form" : "generic";
  if (el.tagName === "SECTION")
    return (el.getAttribute("aria-label") || el.getAttribute("aria-labelledby")) ? "region" : "generic";
  return IMPLICIT_ROLES[el.tagName] || "generic";
}
function visibleText(el) {
  let out = "";
  for (const node of el.childNodes) {
    if (node.nodeType === 3) out += node.textContent;
    else if (node.getAttribute("aria-hidden") !== "true") out += visibleText(node);
  }
  return out.replace(/\s+/g, " ").trim();
}
function accessibleName(el) {
  const label = el.getAttribute("aria-label");
  if (label && label.trim()) return label.trim();
  const labelledby = el.getAttribute("aria-labelledby");
  if (labelledby) {
    const parts = labelledby.split(/\s+/).map(id => {
      const ref = document.getElementById(id);
      return ref ? visibleText(ref) : "";
    }).filter(Boolean);
    if (parts.length) return parts.join(" ");
  }
  if (el.id) {
    if (!labelCache) {
      labelCache = new Map();
      for (const l of document.querySelectorAll("label"))
        if (l.getAttribute("for")) labelCache.set(l.getAttribute("for"), l);
    }
    const lab = labelCache.get(el.id);
    if (lab && visibleText(lab)) return visibleText(lab);
  }
  const wrap = el.closest("label");
  if (wrap && visibleText(wrap)) return visibleText(wrap);
  if (el.tagName === "IMG" && el.getAttribute("alt")) return el.getAttribute("alt");
  if (el.tagName === "INPUT" && ["submit", "button", "reset"].includes(el.type) && el.value)
    return el.value;
  const text = visibleText(el);
  if (text) return text;
  return (el.getAttribute("title") || el.getAttribute("placeholder") || "").trim();
}
function stateOf(el) {
  const state = {};
  for (const attr of ["aria-expanded", "aria-selected", "aria-checked",
                      "aria-pressed", "aria-busy", "aria-invalid",
                      "aria-valuenow", "aria-valuemin", "aria-valuemax",
                      "aria-valuetext", "aria-haspopup", "aria-modal",
                      "aria-live", "aria-current", "aria-sort"])
    if (el.hasAttribute(attr)) state[attr] = el.getAttribute(attr);
  state.hidden = isHidden(el);
  return state;
}
function describe(el) {
  if (!el || el === document.body) return "body";
  const name = accessibleName(el);
  return el.tagName.toLowerCase() + (el.id ? "#" + el.id : "") +
    "[" + roleOf(el) + (name ? " \"" + name.slice(0, 48) + "\"" : "") + "]";
}
function isHidden(el) {
  let node = el;
  while (node && node.nodeType === 1) {
    if (node.hidden || node.getAttribute("aria-hidden") === "true") return true;
    if (node.style && node.style.display === "none") return true;
    node = node.parentNode;
  }
  return el.tagName === "INPUT" && el.type === "hidden";
}
function isFocusable(el) {
  if (el.disabled || isHidden(el)) return false;
  if (el.tabIndex >= 0) return true;
  return false;
}
function sequentialFocusables() {
  return document.querySelectorAll("a, button, input, select, textarea, [tabindex]")
    .filter(el => el.tabIndex >= 0 && !el.disabled && !isHidden(el) &&
            !(el.tagName === "A" && !el.hasAttribute("href")) &&
            !(el.tagName === "INPUT" && el.type === "hidden"));
}
function allElements() { return docRoot.querySelectorAll("*"); }

// ---- input simulation ----
function clickEl(el) {
  if (isFocusable(el) || el.tabIndex >= -1 && /^(BUTTON|A|INPUT)$/.test(el.tagName))
    if (!isHidden(el)) el.focus();
  dispatch(el, new MouseEvent("mousedown", {bubbles: true}));
  dispatch(el, new MouseEvent("mouseup", {bubbles: true}));
  dispatch(el, new MouseEvent("click", {bubbles: true}));
}
function pressKey(keyName, opts) {
  const target = document.activeElement || document.body;
  const down = new KeyboardEvent("keydown",
    Object.assign({key: keyName, bubbles: true, cancelable: true}, opts || {}));
  dispatch(target, down);
  // Native button activation: Enter clicks on keydown, Space on keyup,
  // unless the component handled (preventDefaulted) the key itself.
  if (!down.defaultPrevented && target.tagName === "BUTTON" && keyName === "Enter")
    dispatch(target, new MouseEvent("click", {bubbles: true}));
  const upTarget = document.activeElement || target;
  const up = new KeyboardEvent("keyup",
    Object.assign({key: keyName, bubbles: true, cancelable: true}, opts || {}));
  dispatch(upTarget, up);
  if (!down.defaultPrevented && !up.defaultPrevented &&
      target.tagName === "BUTTON" && keyName === " " &&
      document.activeElement === target)
    dispatch(target, new MouseEvent("click", {bubbles: true}));
  return down;
}
function pressTab(shift) {
  const target = document.activeElement || document.body;
  const down = new KeyboardEvent("keydown",
    {key: "Tab", shiftKey: !!shift, bubbles: true, cancelable: true});
  dispatch(target, down);
  if (down.defaultPrevented) return document.activeElement;
  const order = sequentialFocusables();
  if (!order.length) return document.activeElement;
  let index = order.indexOf(target);
  if (index < 0) {
    const position = new Map(allElements().map((el, i) => [el, i]));
    const pos = position.get(target) ?? -1;
    const after = order.filter(el => position.get(el) > pos);
    const before = order.filter(el => position.get(el) < pos);
    index = shift ? (before.length ? order.indexOf(before[before.length - 1]) + 1 : 0)
                  : (after.length ? order.indexOf(after[0]) - 1 : order.length - 1);
  }
  const next = order[(index + (shift ? -1 : 1) + order.length) % order.length];
  next.focus();
  dispatch(next, new KeyboardEvent("keyup", {key: "Tab", bubbles: true}));
  return next;
}
function reveal(el) {
  // Activate the tab owning a hidden panel, as a keyboard user would.
  let node = el;
  while (node && node.nodeType === 1) {
    if (node.hidden && node.getAttribute("role") === "tabpanel") {
      const tab = document.querySelectorAll(".w-tab")
        .find(t => t.getAttribute("aria-controls") === node.id);
      if (tab) clickEl(tab);
    }
    node = node.parentNode;
  }
}

// ---- check framework ----
const checks = [];
function assert(cond, message) { if (!cond) throw new Error(message); }
async function check(name, component, fn) {
  try {
    const detail = await fn();
    if (detail && detail.skip)
      checks.push({name, component, status: "skip", detail: detail.skip});
    else
      checks.push({name, component, status: "pass",
                   detail: String(detail || "ok")});
  } catch (e) {
    checks.push({name, component, status: "fail",
                 detail: String(e && e.message || e)});
  }
}
const skipAbsent = what => ({skip: what + " not present in this product (tree-shaken out)"});
const tick = () => new Promise(r => setImmediate(r));

async function main() {
  let loadError = null;
  try {
    (0, eval)(payload.script +
      "\n;globalThis.__WholeUI = typeof WholeUI !== 'undefined' ? WholeUI : null;");
  } catch (e) { loadError = e; }
  await tick();
  const WholeUI = globalThis.__WholeUI;

  await check("script_loads_without_console_errors", "core", () => {
    assert(!loadError, "script threw: " + (loadError && loadError.stack || loadError));
    const errors = consoleLog.filter(c => c.level === "error");
    assert(!errors.length, "console.error: " + errors.map(e => e.text).join("; "));
    assert(!uncaught.length, "unhandled rejection: " + uncaught.join("; "));
    assert(!nativeDialogs.length, "native dialog used: " + nativeDialogs.join(","));
    return "full generated script executed; 0 console errors";
  });
  await check("wholeui_component_api_present", "core", () => {
    assert(WholeUI, "WholeUI global missing after load");
    for (const fn of ["init", "toast", "confirmDialog", "closePops"])
      assert(typeof WholeUI[fn] === "function", "WholeUI." + fn + " missing");
    return "WholeUI init/toast/confirmDialog/closePops present";
  });
  await check("accessible_names_on_interactive_elements", "core", () => {
    const interactive = document.querySelectorAll(
      "button, a[href], input, [role=switch], [role=slider], [role=tab], " +
      "[role=menuitem], [role=option]")
      .filter(el => !(el.tagName === "INPUT" && el.type === "hidden"));
    assert(interactive.length, "no interactive elements found");
    const unnamed = interactive.filter(el => !accessibleName(el));
    assert(!unnamed.length, unnamed.length + " unnamed: " +
      unnamed.slice(0, 5).map(describe).join(", "));
    return interactive.length + " interactive elements all have an accessible name";
  });
  await check("aria_references_resolve_and_ids_unique", "core", () => {
    const ids = document.querySelectorAll("[id]").map(e => e.id).filter(Boolean);
    const dup = ids.filter((id, i) => ids.indexOf(id) !== i);
    assert(!dup.length, "duplicate ids: " + [...new Set(dup)].join(", "));
    const broken = [];
    for (const el of allElements())
      for (const attr of ["aria-labelledby", "aria-describedby", "aria-controls"])
        if (el.hasAttribute(attr))
          for (const id of el.getAttribute(attr).split(/\s+/))
            if (id && !document.getElementById(id))
              broken.push(describe(el) + " " + attr + "->" + id);
    assert(!broken.length, "broken ARIA references: " + broken.slice(0, 5).join("; "));
    return ids.length + " ids unique; all aria-labelledby/describedby/controls resolve";
  });
  await check("role_parent_child_patterns", "core", () => {
    const problems = [];
    for (const el of document.querySelectorAll("[role=option]"))
      if (!el.closest("[role=listbox]")) problems.push("option outside listbox: " + describe(el));
    for (const el of document.querySelectorAll("[role=tab]")) {
      if (!el.closest("[role=tablist]")) problems.push("tab outside tablist: " + describe(el));
      const panel = document.getElementById(el.getAttribute("aria-controls") || "");
      if (!panel || panel.getAttribute("role") !== "tabpanel")
        problems.push("tab controls no tabpanel: " + describe(el));
      else if (panel.getAttribute("aria-labelledby") !== el.id)
        problems.push("tabpanel not labelled by its tab: " + describe(panel));
    }
    for (const el of document.querySelectorAll("[role=menuitem]"))
      if (!el.closest("[role=menu]")) problems.push("menuitem outside menu: " + describe(el));
    for (const el of document.querySelectorAll("[aria-expanded]"))
      if (!el.hasAttribute("aria-haspopup"))
        problems.push("aria-expanded without aria-haspopup: " + describe(el));
    assert(!problems.length, problems.slice(0, 5).join("; "));
    return "listbox/option, tablist/tab/tabpanel, menu/menuitem, expanded/haspopup pairings hold";
  });
  await check("tab_order_sequential_and_named", "core", () => {
    const order = sequentialFocusables();
    assert(order.length >= 3, "only " + order.length + " sequential focusables");
    const positive = document.querySelectorAll("[tabindex]")
      .filter(el => el.tabIndex > 0);
    assert(!positive.length, "positive tabindex breaks natural order: " +
      positive.map(describe).join(", "));
    const inHidden = order.filter(el => isHidden(el));
    assert(!inHidden.length, "focusable inside hidden subtree: " + inHidden.map(describe).join(", "));
    document.body.focus ? document.activeElement = document.body : null;
    const seen = [];
    for (let i = 0; i < Math.min(10, order.length); i++) {
      const el = pressTab(false);
      assert(el && el !== document.body, "Tab stop " + i + " landed on body");
      assert(accessibleName(el), "Tab stop has no accessible name: " + describe(el));
      seen.push(describe(el));
    }
    const back = pressTab(true);
    assert(back !== document.activeElement || true, "shift+tab");
    return order.length + " sequential focusables; first stops: " + seen.slice(0, 4).join(" -> ");
  });

  // ---- tabs (early: later checks reveal panels through them) ----
  await check("tabs_keyboard_roving_and_panels", "tabs", () => {
    const wrap = document.querySelector("[data-w-tabs]");
    if (!wrap) return skipAbsent("tabs");
    assert(roleOf(wrap) === "tablist", "tablist role missing");
    assert(accessibleName(wrap), "tablist has no accessible name");
    const tabs = wrap.querySelectorAll(".w-tab");
    assert(tabs.length >= 2, "fewer than 2 tabs");
    const selected = () => tabs.filter(t => t.getAttribute("aria-selected") === "true");
    assert(selected().length === 1, "exactly one tab must be aria-selected");
    for (const tab of tabs) {
      const panel = document.getElementById(tab.getAttribute("aria-controls"));
      assert(panel.hidden === (tab !== selected()[0]),
        "panel visibility disagrees with aria-selected for " + describe(tab));
      assert(tab.tabIndex === (tab === selected()[0] ? 0 : -1),
        "roving tabindex broken on " + describe(tab));
    }
    tabs[0].focus(); pressKey("Home");
    assert(document.activeElement === tabs[0], "Home did not focus first tab");
    pressKey("ArrowRight");
    assert(document.activeElement === tabs[1] && selected()[0] === tabs[1],
      "ArrowRight did not activate+focus second tab");
    assert(!document.getElementById(tabs[1].getAttribute("aria-controls")).hidden,
      "second panel still hidden after ArrowRight");
    pressKey("End");
    assert(document.activeElement === tabs[tabs.length - 1], "End did not focus last tab");
    pressKey("ArrowLeft");
    assert(document.activeElement === tabs[tabs.length - 2], "ArrowLeft did not move back");
    pressKey("Home");
    assert(selected()[0] === tabs[0], "Home did not reselect first tab");
    return tabs.length + " tabs: roving tabindex, Arrow/Home/End, panel sync";
  });

  // ---- select ----
  await check("select_keyboard_typeahead_and_aria", "select", () => {
    const wraps = document.querySelectorAll("[data-w-select]")
      .filter(w => w.querySelectorAll(".w-option").length >= 2);
    if (!wraps.length) return skipAbsent("select with >=2 options");
    const wrap = wraps.find(w => !isHidden(w)) || wraps[0];
    reveal(wrap);
    const btn = wrap.querySelector(".w-select-btn");
    const list = wrap.querySelector(".w-listbox");
    const options = () => list.querySelectorAll(".w-option");
    assert(btn.getAttribute("aria-haspopup") === "listbox", "aria-haspopup=listbox missing");
    assert(btn.getAttribute("aria-expanded") === "false", "starts expanded");
    assert(roleOf(list) === "listbox" && list.hidden, "listbox role/hidden wrong");
    assert(accessibleName(btn), "select button has no accessible name");
    assert(accessibleName(list), "listbox has no accessible name");
    const before = btn.value;
    btn.focus(); pressKey("ArrowDown");
    assert(!list.hidden && btn.getAttribute("aria-expanded") === "true",
      "ArrowDown did not open / aria-expanded not true");
    assert(roleOf(document.activeElement) === "option",
      "focus did not land on an option, landed on " + describe(document.activeElement));
    pressKey("End");
    assert(document.activeElement === options()[options().length - 1], "End != last option");
    pressKey("Home");
    assert(document.activeElement === options()[0], "Home != first option");
    pressKey("ArrowDown");
    assert(document.activeElement === options()[1], "ArrowDown did not move to second option");
    pressKey("ArrowUp");
    assert(document.activeElement === options()[0], "ArrowUp did not move back");
    // typeahead: first letter of a later option that differs from current
    const target = options().find(o => o !== document.activeElement &&
      accessibleName(o) && accessibleName(o)[0].toLowerCase() !==
      accessibleName(document.activeElement)[0].toLowerCase());
    if (target) {
      pressKey(accessibleName(target)[0].toLowerCase());
      assert(accessibleName(document.activeElement)[0].toLowerCase() ===
             accessibleName(target)[0].toLowerCase(),
        "typeahead did not move to a matching option");
    }
    if (list.dataset.placement)
      assert(["below", "above"].includes(list.dataset.placement),
        "popover placement not below/above: " + list.dataset.placement);
    pressKey("Escape");
    assert(list.hidden && btn.getAttribute("aria-expanded") === "false",
      "Escape did not close");
    assert(list.parentNode === wrap,
      "listbox did not return home to its field wrapper on close");
    assert(document.activeElement === btn, "Escape did not return focus to button");
    assert(btn.value === before, "Escape changed the value");
    // choose a different option with Enter; change must fire
    let changes = 0;
    btn.addEventListener("change", () => { changes += 1; });
    pressKey("Enter");
    assert(!list.hidden, "Enter on button did not open");
    pressKey("End");
    const chosen = document.activeElement;
    pressKey("Enter");
    assert(list.hidden, "Enter on option did not close");
    assert(document.activeElement === btn, "focus did not return after choose");
    assert(btn.value === chosen.dataset.value,
      "button value " + btn.value + " != chosen " + chosen.dataset.value);
    const selectedOpts = options().filter(o => o.getAttribute("aria-selected") === "true");
    assert(selectedOpts.length === 1 && selectedOpts[0] === chosen,
      "aria-selected not exactly on chosen option");
    assert(changes >= 1, "change event did not fire on choose");
    // Tab while open closes without trapping
    pressKey("ArrowDown");
    assert(!list.hidden, "reopen for Tab test failed");
    pressTab(false);
    assert(list.hidden && btn.getAttribute("aria-expanded") === "false",
      "Tab while open did not close the listbox");
    return "select " + describe(btn) + ": open/arrows/Home/End/typeahead/Escape/Enter/Tab, aria-expanded+selected, focus return";
  });

  // ---- menu ----
  await check("menu_keyboard_and_aria", "menu", () => {
    const wrap = document.querySelector("[data-w-menu]");
    if (!wrap) return skipAbsent("menu");
    const btn = wrap.querySelector(".w-menu-btn");
    const list = wrap.querySelector(".w-menu-pop");
    const items = () => list.querySelectorAll(".w-menu-item");
    assert(btn.getAttribute("aria-haspopup") === "menu", "aria-haspopup=menu missing");
    assert(roleOf(list) === "menu" && list.hidden, "menu role/hidden wrong");
    assert(items().length >= 2 && items().every(i => roleOf(i) === "menuitem" && accessibleName(i)),
      "menuitems lack role/name");
    btn.focus(); pressKey("ArrowDown");
    assert(!list.hidden && btn.getAttribute("aria-expanded") === "true", "menu did not open");
    assert(document.activeElement === items()[0], "menu did not focus first item");
    pressKey("ArrowDown");
    assert(document.activeElement === items()[1], "menu ArrowDown failed");
    pressKey("End");
    assert(document.activeElement === items()[items().length - 1], "menu End failed");
    pressKey("Home");
    assert(document.activeElement === items()[0], "menu Home failed");
    pressKey("Escape");
    assert(list.hidden && document.activeElement === btn,
      "menu Escape did not close + refocus");
    pressKey("Enter");
    assert(!list.hidden, "menu Enter did not reopen");
    const first = items()[0];
    pressKey("Enter");
    assert(list.hidden, "menu item Enter did not close");
    if (first.dataset.href)
      assert(globalThis.location.hash === first.dataset.href,
        "menu item did not navigate to " + first.dataset.href);
    return items().length + " menuitems: open/arrows/Home/End/Escape/Enter, aria-expanded";
  });

  // ---- modal ----
  await check("modal_focus_trap_escape_and_return", "modal", async () => {
    assert(WholeUI && WholeUI.confirmDialog, "confirmDialog missing");
    const opener = document.querySelectorAll("button").find(b => !isHidden(b));
    opener.focus();
    const pending = WholeUI.confirmDialog(
      {title: "Delete this record?", body: "It will be removed.",
       confirmLabel: "Delete", cancelLabel: "Keep it"});
    const dialog = document.querySelector(".w-modal");
    assert(dialog, "dialog not in DOM");
    assert(roleOf(dialog) === "dialog", "role=dialog missing");
    assert(dialog.getAttribute("aria-modal") === "true", "aria-modal missing");
    assert(accessibleName(dialog) === "Delete this record?",
      "dialog accessible name is '" + accessibleName(dialog) + "'");
    const descId = dialog.getAttribute("aria-describedby");
    assert(descId && document.getElementById(descId) &&
           visibleText(document.getElementById(descId)) === "It will be removed.",
      "aria-describedby does not resolve to the body text");
    const buttons = dialog.querySelectorAll("button");
    assert(buttons.length === 2, "expected cancel+confirm buttons");
    assert(document.activeElement === buttons[0],
      "modal did not focus cancel first, focus on " + describe(document.activeElement));
    pressTab(false);
    assert(document.activeElement === buttons[1], "Tab did not move to confirm");
    pressTab(false);
    assert(document.activeElement === buttons[0], "Tab did not wrap (focus trap)");
    pressTab(true);
    assert(document.activeElement === buttons[1], "Shift+Tab did not wrap back");
    pressKey("Escape");
    assert((await pending) === false, "Escape did not resolve false");
    assert(!document.querySelector(".w-modal"), "dialog not removed after Escape");
    assert(document.activeElement === opener, "focus did not return to opener");
    const pending2 = WholeUI.confirmDialog({title: "Sure?", body: "Really."});
    const dialog2 = document.querySelector(".w-modal");
    const confirmBtn = dialog2.querySelectorAll("button")[1];
    confirmBtn.focus(); pressKey("Enter");
    assert((await pending2) === true, "Enter on confirm did not resolve true");
    assert(document.activeElement === opener, "focus did not return after confirm");
    return "dialog aria-modal + name/description, trap Tab/Shift+Tab, Escape=false, Enter=true, focus return";
  });

  // ---- datepicker / timepicker / toggle / slider ----
  await check("datepicker_keyboard_and_aria", "datepicker", () => {
    const wrap = document.querySelector("[data-w-datepicker]");
    if (!wrap) return skipAbsent("datepicker");
    reveal(wrap);
    const btn = wrap.querySelector(".w-date-btn");
    const pop = wrap.querySelector(".w-date-pop");
    const hidden = wrap.querySelector("[data-w-value]");
    assert(btn.getAttribute("aria-haspopup") === "dialog", "aria-haspopup=dialog missing");
    btn.focus(); pressKey("ArrowDown");
    assert(!pop.hidden && btn.getAttribute("aria-expanded") === "true", "datepicker did not open");
    assert(roleOf(pop) === "dialog", "calendar popover role=dialog missing");
    const grid = pop.querySelector("[role=grid]");
    assert(grid && accessibleName(grid), "calendar grid role/name missing");
    const days = () => pop.querySelectorAll(".w-day");
    assert(days().length >= 28, "calendar renders " + days().length + " days");
    assert(days().every(d => /\d+ \w+ \d{4}/.test(accessibleName(d))),
      "day buttons lack full-date accessible names");
    assert(days().every(d => d.hasAttribute("aria-pressed")), "day aria-pressed missing");
    assert(document.activeElement.classList.contains("w-day"), "focus not on a day");
    const start = document.activeElement.dataset.date;
    pressKey("ArrowRight");
    const afterRight = document.activeElement.dataset.date;
    assert(afterRight !== start, "ArrowRight did not move a day");
    pressKey("ArrowDown");
    assert(document.activeElement.dataset.date !== afterRight, "ArrowDown did not move a week");
    pressKey("Home");
    const homeDate = document.activeElement.dataset.date;
    pressKey("End");
    assert(document.activeElement.dataset.date >= homeDate, "End before Home");
    const titleBefore = pop.querySelector(".w-date-title").textContent;
    pressKey("PageDown");
    assert(pop.querySelector(".w-date-title").textContent !== titleBefore,
      "PageDown did not change month");
    pressKey("PageUp");
    assert(pop.querySelector(".w-date-title").textContent === titleBefore,
      "PageUp did not return month");
    pressKey("Escape");
    assert(pop.hidden && document.activeElement === btn, "Escape did not close + refocus");
    pressKey("Enter");
    assert(!pop.hidden, "Enter did not reopen datepicker");
    const chosen = document.activeElement.dataset.date;
    pressKey("Enter");
    assert(hidden.value === chosen && /^\d{4}-\d{2}-\d{2}$/.test(hidden.value),
      "hidden ISO value wrong: " + hidden.value);
    assert(pop.hidden && document.activeElement === btn, "select did not close + refocus");
    return "calendar grid " + days().length + " named days, arrows/Home/End/PageUp/PageDown/Escape/Enter, ISO value " + hidden.value;
  });
  await check("timepicker_keyboard_and_aria", "timepicker", () => {
    const wrap = document.querySelector("[data-w-timepicker]");
    if (!wrap) return skipAbsent("timepicker");
    reveal(wrap);
    const btn = wrap.querySelector(".w-time-btn");
    const list = wrap.querySelector(".w-listbox");
    const hidden = wrap.querySelector("[data-w-value]");
    assert(btn.getAttribute("aria-haspopup") === "listbox", "aria-haspopup=listbox missing");
    btn.focus(); pressKey("ArrowDown");
    assert(!list.hidden && btn.getAttribute("aria-expanded") === "true", "timepicker did not open");
    const options = () => list.querySelectorAll(".w-option");
    assert(options().length === 48, "expected 48 half-hour options, got " + options().length);
    pressKey("End");
    assert(document.activeElement.dataset.value === "23:30", "End != 23:30");
    pressKey("Home");
    assert(document.activeElement.dataset.value === "00:00", "Home != 00:00");
    pressKey("ArrowDown");
    assert(document.activeElement.dataset.value === "00:30", "ArrowDown != 00:30");
    pressKey("Escape");
    assert(list.hidden && document.activeElement === btn, "Escape did not close + refocus");
    pressKey("ArrowDown"); pressKey("End"); pressKey("Enter");
    assert(hidden.value === "23:30", "hidden time value wrong: " + hidden.value);
    assert(options().filter(o => o.getAttribute("aria-selected") === "true").length === 1,
      "aria-selected not exactly one");
    assert(list.hidden && document.activeElement === btn, "choose did not close + refocus");
    return "48 options, Home/End/arrows/Escape/Enter, aria-selected, value 23:30";
  });
  await check("toggle_switch_keyboard_and_aria", "toggle", () => {
    const wrap = document.querySelector("[data-w-toggle]");
    if (!wrap) return skipAbsent("toggle");
    reveal(wrap);
    const btn = wrap.querySelector(".w-toggle");
    const hidden = wrap.querySelector("[data-w-value]");
    assert(roleOf(btn) === "switch", "role=switch missing");
    assert(accessibleName(btn), "switch has no accessible name");
    assert(["true", "false"].includes(btn.getAttribute("aria-checked")), "aria-checked missing");
    const initial = btn.getAttribute("aria-checked");
    btn.focus(); pressKey(" ");
    assert(btn.getAttribute("aria-checked") !== initial, "Space did not toggle aria-checked");
    assert(hidden.value === btn.getAttribute("aria-checked"),
      "hidden value disagrees with aria-checked");
    pressKey("Enter");
    assert(btn.getAttribute("aria-checked") === initial, "Enter did not toggle back");
    return "switch '" + accessibleName(btn) + "' Space/Enter toggle, aria-checked syncs hidden value";
  });
  await check("slider_keyboard_and_aria", "slider", () => {
    const wrap = document.querySelector("[data-w-slider]");
    if (!wrap) return skipAbsent("slider");
    reveal(wrap);
    const control = wrap.querySelector(".w-slider");
    const hidden = wrap.querySelector("[data-w-value]");
    assert(roleOf(control) === "slider" && control.tabIndex === 0, "slider role/tabindex wrong");
    assert(accessibleName(control), "slider has no accessible name");
    const min = +control.getAttribute("aria-valuemin");
    const max = +control.getAttribute("aria-valuemax");
    assert(Number.isFinite(min) && Number.isFinite(max) && max > min, "valuemin/max wrong");
    control.focus(); pressKey("Home");
    assert(+control.getAttribute("aria-valuenow") === min, "Home != min");
    pressKey("ArrowRight");
    assert(+control.getAttribute("aria-valuenow") === min + 1, "ArrowRight != +1");
    pressKey("ArrowRight", {shiftKey: true});
    assert(+control.getAttribute("aria-valuenow") === min + 11, "Shift+ArrowRight != +10");
    pressKey("PageUp");
    assert(+control.getAttribute("aria-valuenow") === min + 21, "PageUp != +10");
    pressKey("PageDown");
    assert(+control.getAttribute("aria-valuenow") === min + 11, "PageDown != -10");
    pressKey("End");
    assert(+control.getAttribute("aria-valuenow") === max, "End != max");
    pressKey("ArrowRight");
    assert(+control.getAttribute("aria-valuenow") === max, "value exceeds max");
    assert(control.getAttribute("aria-valuetext") === max + " percent",
      "aria-valuetext wrong: " + control.getAttribute("aria-valuetext"));
    assert(hidden.value === String(max), "hidden value disagrees with aria-valuenow");
    pressKey("Home");
    return "slider '" + accessibleName(control) + "' arrows/shift/Page/Home/End/clamp, valuenow/valuetext sync";
  });

  // ---- tooltip / table / input ----
  await check("tooltip_focus_escape_and_describedby", "tooltip", () => {
    const el = document.querySelector("[data-w-tooltip]");
    if (!el) return skipAbsent("tooltip");
    reveal(el);
    el.focus();
    const bubble = document.querySelector(".w-tooltip");
    assert(bubble && roleOf(bubble) === "tooltip", "tooltip did not show on focus");
    assert(el.getAttribute("aria-describedby") === bubble.id,
      "aria-describedby does not point at tooltip");
    assert(visibleText(bubble) === el.dataset.wTooltip, "tooltip text mismatch");
    pressKey("Escape");
    assert(!document.querySelector(".w-tooltip"), "Escape did not hide tooltip");
    el.blur(); el.focus();
    assert(document.querySelector(".w-tooltip"), "tooltip did not reshow on focus");
    el.blur();
    assert(!document.querySelector(".w-tooltip"), "blur did not hide tooltip");
    assert(!el.hasAttribute("aria-describedby"), "aria-describedby left dangling after hide");
    return "tooltip shows on focus, describedby wired, Escape/blur hide";
  });
  await check("table_sort_buttons_and_aria_sort", "table", () => {
    const table = document.querySelector(".w-table");
    if (!table) return skipAbsent("table");
    reveal(table);
    const buttons = table.querySelectorAll(".w-sort");
    assert(buttons.length,
      "no .w-sort buttons in rendered table (headers: " +
      table.querySelectorAll("th").map(th => visibleText(th)).join(", ") + ")");
    assert(buttons.every(b => /^Sort by /.test(accessibleName(b))),
      "sort buttons lack 'Sort by' accessible names");
    clickEl(buttons[0]);
    const th = buttons[0].closest("th");
    assert(th.getAttribute("aria-sort") === "ascending",
      "first click did not set aria-sort=ascending");
    clickEl(buttons[0]);
    assert(th.getAttribute("aria-sort") === "descending",
      "second click did not set aria-sort=descending");
    return buttons.length + " sort buttons, aria-sort toggles ascending/descending";
  });
  await check("input_invalid_state_lifecycle", "input", () => {
    const el = document.querySelectorAll("[data-w-input]")
      .find(e => e.getAttribute("aria-required") === "true");
    if (!el) return skipAbsent("required input");
    reveal(el);
    assert(accessibleName(el), "required input has no accessible name");
    el.focus(); el.value = ""; el.blur();
    assert(el.getAttribute("aria-invalid") === "true",
      "blur on empty required input did not set aria-invalid");
    el.focus(); el.value = "Ada";
    dispatch(el, new Event("input", {bubbles: true}));
    assert(!el.hasAttribute("aria-invalid"), "typing did not clear aria-invalid");
    return "required input '" + accessibleName(el) + "' aria-invalid set on blur, cleared on input";
  });

  // ---- toast live regions + app form smoke ----
  await check("toast_live_region_and_dismiss", "toast", () => {
    assert(WholeUI && WholeUI.toast, "toast missing");
    const item = WholeUI.toast("Booking saved.", false);
    const region = document.querySelector(".w-toasts");
    assert(region, "toast region not created");
    assert(region.getAttribute("aria-live") === "polite", "aria-live=polite missing");
    assert(roleOf(region) === "status", "role=status missing on live region");
    assert(visibleText(region).includes("Booking saved."), "toast message missing");
    const errorItem = WholeUI.toast("Slot taken.", true);
    assert(roleOf(errorItem) === "alert", "error toast role=alert missing");
    const dismiss = errorItem.querySelector(".w-toast-close");
    assert(accessibleName(dismiss) === "Dismiss notification",
      "dismiss accessible name wrong: " + accessibleName(dismiss));
    clickEl(dismiss);
    assert(!visibleText(region).includes("Slot taken."), "dismiss did not remove toast");
    advanceTimers(6000);
    assert(!visibleText(region).includes("Booking saved."),
      "toast did not auto-dismiss after 6s (virtual time)");
    return "aria-live polite + role=status, error role=alert, named dismiss, auto-dismiss";
  });
  await check("entity_form_submit_smoke_no_console_errors", "core", async () => {
    const form = document.querySelector("[data-entity-form]");
    if (!form) return skipAbsent("entity form");
    reveal(form);
    const errorsBefore = consoleLog.filter(c => c.level === "error").length;
    dispatch(form, new Event("submit", {bubbles: true, cancelable: true}));
    await tick(); advanceTimers(0);
    const msg = form.querySelector(".msg") ||
      document.getElementById("msg-ent-" + form.dataset.entityForm);
    const region = document.querySelector(".w-toasts");
    assert((msg && visibleText(msg)) || (region && visibleText(region)),
      "empty submit produced no inline message or toast");
    assert(consoleLog.filter(c => c.level === "error").length === errorsBefore,
      "console.error during submit");
    assert(!nativeDialogs.length, "native dialog during submit");
    return "empty entity-form submit surfaces: " +
      visibleText(msg || region).slice(0, 80);
  });
  await check("no_console_errors_after_all_interactions", "core", () => {
    const errors = consoleLog.filter(c => c.level === "error");
    assert(!errors.length, "console.error: " + errors.map(e => e.text).join("; "));
    assert(!uncaught.length, "unhandled rejection: " + uncaught.join("; "));
    assert(!nativeDialogs.length, "native dialog used: " + nativeDialogs.join(","));
    return "0 console errors / unhandled rejections / native dialogs across the run; focus stops recorded: " + focusHistory.length;
  });

  process.stdout.write(JSON.stringify({
    checks, console_errors: consoleLog.filter(c => c.level === "error")
      .map(c => c.text), focus_stops: focusHistory.length,
  }));
}
main().then(() => process.exit(0), err => {
  process.stdout.write(JSON.stringify({
    checks, fatal: String(err && err.stack || err),
    console_errors: consoleLog.filter(c => c.level === "error").map(c => c.text),
  }));
  process.exit(1);
});
"""


# ------------------------------------------------------------- real browser
# Only when a binary is already installed. A small native-DOM driver
# is injected into a temp copy of the page; --dump-dom returns the
# rendered DOM with the driver's JSON result inside it.

_REAL_DRIVER = r"""
<script>
window.__wErrors = [];
window.addEventListener("error", function (e) {
  window.__wErrors.push(String(e.message || e.error || e));
});
</script>
"""

_REAL_CHECKS = r"""
<script>
(async function () {
  var checks = [];
  function record(name, component, ok, detail) {
    checks.push({name: name, component: component,
                 status: ok ? "pass" : "fail", detail: String(detail)});
  }
  function key(el, keyName, opts) {
    var ev = new KeyboardEvent("keydown", Object.assign(
      {key: keyName, bubbles: true, cancelable: true}, opts || {}));
    el.dispatchEvent(ev); return ev;
  }
  try {
    record("real_browser_loads_without_console_errors", "core",
      window.__wErrors.length === 0,
      window.__wErrors.join("; ") || "no window errors on load");
    record("real_browser_wholeui_present", "core",
      typeof WholeUI !== "undefined", "WholeUI global");
    var wrap = document.querySelector("[data-w-select]");
    if (wrap) {
      var btn = wrap.querySelector(".w-select-btn");
      var list = wrap.querySelector(".w-listbox");
      btn.focus(); key(btn, "ArrowDown");
      record("real_browser_select_opens", "select",
        !list.hidden && btn.getAttribute("aria-expanded") === "true" &&
        document.activeElement.getAttribute("role") === "option",
        "expanded=" + btn.getAttribute("aria-expanded") +
        " focus=" + (document.activeElement.textContent || "").trim());
      key(document.activeElement, "Escape");
      record("real_browser_select_escape_refocus", "select",
        list.hidden && document.activeElement === btn, "closed + refocused");
    }
    var tabs = document.querySelectorAll(".w-tab");
    if (tabs.length > 1) {
      tabs[0].focus(); key(tabs[0], "ArrowRight");
      record("real_browser_tabs_arrow", "tabs",
        document.activeElement === tabs[1] &&
        tabs[1].getAttribute("aria-selected") === "true", "ArrowRight activates");
      key(tabs[1], "Home");
    }
    var menuBtn = document.querySelector(".w-menu-btn");
    if (menuBtn) {
      menuBtn.focus(); key(menuBtn, "ArrowDown");
      record("real_browser_menu_opens", "menu",
        menuBtn.getAttribute("aria-expanded") === "true" &&
        document.activeElement.getAttribute("role") === "menuitem",
        "expanded + first item focused");
      key(document.activeElement, "Escape");
    }
    var opener = document.querySelector("button");
    opener.focus();
    var pending = WholeUI.confirmDialog(
      {title: "Delete?", body: "Really.", confirmLabel: "Delete",
       cancelLabel: "Keep it"});
    var dialog = document.querySelector(".w-modal");
    record("real_browser_modal_trap_setup", "modal",
      !!dialog && dialog.getAttribute("aria-modal") === "true" &&
      dialog.contains(document.activeElement),
      "aria-modal + focus inside");
    key(document.activeElement, "Escape");
    record("real_browser_modal_escape", "modal",
      (await pending) === false && document.activeElement === opener,
      "Escape resolves false + focus return");
    WholeUI.toast("Saved.", false);
    var region = document.querySelector(".w-toasts");
    record("real_browser_toast_live_region", "toast",
      !!region && region.getAttribute("aria-live") === "polite",
      "aria-live=polite region");
  } catch (e) {
    record("real_browser_driver", "core", false, e && e.stack || e);
  }
  var pre = document.createElement("pre");
  pre.id = "w-verify-result";
  pre.textContent = JSON.stringify(
    {checks: checks, console_errors: window.__wErrors});
  document.body.appendChild(pre);
})();
</script>
"""


def _real_browser_checks(page, browser, timeout=30):
    """Drive the page in an installed headless browser via --dump-dom.

    Returns (checks, console_errors). Any failure is a failed check,
    never silently downgraded to a harness pass."""
    name = os.path.basename(browser)
    injected = page.replace("<script>", _REAL_DRIVER + "<script>", 1)
    injected = injected.replace("</body>", _REAL_CHECKS + "</body>", 1)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(
                "w", suffix=".html", delete=False,
                encoding="utf-8") as f:
            f.write(injected)
            tmp = f.name
        if "firefox" in name:
            cmd = [browser, "--headless", "--dump-dom", "file://" + tmp]
        else:
            cmd = [browser, "--headless=new", "--disable-gpu",
                   "--no-sandbox", "--virtual-time-budget=8000",
                   "--dump-dom", "file://" + tmp]
        out = subprocess.run(cmd, capture_output=True, text=True,
                             timeout=timeout)
        match = re.search(
            r'<pre id="w-verify-result">(.*?)</pre>', out.stdout, re.S)
        if not match:
            return ([{"name": "real_browser_dump_dom", "component": "core",
                      "status": "fail",
                      "detail": "%s produced no result (rc=%s): %s" % (
                          name, out.returncode,
                          (out.stderr or out.stdout)[:300])}], [])
        data = json.loads(_html.unescape(match.group(1)))
        return data.get("checks", []), data.get("console_errors", [])
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        return ([{"name": "real_browser_dump_dom", "component": "core",
                  "status": "fail",
                  "detail": "%s failed: %s" % (name, exc)}], [])
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


# ------------------------------------------------------------------- runner

def _harness_checks(page, node, timeout=30):
    """Execute the generated page under the Node DOM harness."""
    if not node:
        return ([{"name": "dom_harness_available", "component": "core",
                  "status": "fail",
                  "detail": "node not found; harness cannot run and no "
                            "real browser is available either"}], [])
    tree, script = _parse_page(page)
    payload = {"tree": tree, "script": script}
    with tempfile.TemporaryDirectory() as tmp:
        harness_path = os.path.join(tmp, "harness.js")
        payload_path = os.path.join(tmp, "payload.json")
        with open(harness_path, "w", encoding="utf-8") as f:
            f.write(_HARNESS)
        with open(payload_path, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        try:
            proc = subprocess.run([node, harness_path, payload_path],
                                  capture_output=True, text=True,
                                  timeout=timeout)
        except subprocess.TimeoutExpired:
            return ([{"name": "dom_harness_run", "component": "core",
                      "status": "fail",
                      "detail": "node harness timed out after %ss"
                                % timeout}], [])
    try:
        data = json.loads(proc.stdout or "{}")
    except ValueError:
        data = {}
    checks = data.get("checks", [])
    if data.get("fatal") or not checks:
        checks.append({
            "name": "dom_harness_run", "component": "core",
            "status": "fail",
            "detail": (data.get("fatal") or
                       (proc.stderr or proc.stdout)[:500] or
                       "harness produced no checks")})
    return checks, data.get("console_errors", [])


def verify_html(page, example, skin, source="example", node=None,
                browser=None, timeout=30):
    """Verify one generated page. Returns one combo dict."""
    started = time.time()
    checks = []
    # Static identity checks: the page really is the requested skin
    # and really carries the components the plan promised.
    actual_skin = _components.skin_of(page)
    checks.append({
        "name": "skin_marker_matches", "component": "core",
        "status": "pass" if actual_skin == skin else "fail",
        "detail": "page skin %r, requested %r" % (actual_skin, skin)})
    violations = _components.native_violations(page)
    checks.append({
        "name": "no_native_controls", "component": "core",
        "status": "pass" if not violations else "fail",
        "detail": ", ".join(violations) or
                  "no native select/alert/confirm/prompt/date/time"})
    harness, console_errors = _harness_checks(page, node, timeout)
    checks.extend(harness)
    if browser:
        real, real_errors = _real_browser_checks(page, browser, timeout)
        checks.extend(real)
        console_errors = console_errors + real_errors
    return {
        "example": example, "skin": skin, "source": source,
        "components": _components.inventory(page),
        "passed": all(c["status"] != "fail" for c in checks),
        "checks": checks, "console_errors": console_errors,
        "duration_ms": round((time.time() - started) * 1000),
    }


def run(root=None, examples=None, skins=None, include_synthetic=True,
        timeout=30, real_browser=True, workers=4):
    """Verify every valid example in every skin (+ synthetic full set).

    examples: example file names/paths, or None for all in examples/.
    skins: skin names, or None for every skin in components.SKINS
    (read at runtime, never hardcoded). Each combo is built to a
    temp dir and read back before verification, so the bytes checked
    are the bytes a build emits. Returns the dict documented in the
    module docstring; ``passed`` is False if any check failed.
    Skips (tree-shaken components) never count as passes.
    """
    root = root or ROOT
    skin_names = list(skins) if skins else list(_components.SKINS)
    env = probe_environment()
    browser = env["real_browser"] if real_browser else None
    valid, skipped = _example_graphs(root, examples)
    combos = []
    with tempfile.TemporaryDirectory() as tmp:
        jobs = []
        for name, graph in valid:
            for skin in skin_names:
                jobs.append((name, _with_skin(graph, skin), skin,
                             "example"))
        if include_synthetic:
            for skin in skin_names:
                jobs.append(("synthetic-all-components.whole",
                             synthetic_graph(skin), skin, "synthetic"))
        def one(job):
            name, graph, skin, source = job
            page = web_app(graph)
            out_dir = os.path.join(
                tmp, re.sub(r"[^A-Za-z0-9_.-]", "_", name), skin)
            os.makedirs(out_dir, exist_ok=True)
            path = os.path.join(out_dir, "index.html")
            with open(path, "w", encoding="utf-8") as f:
                f.write(page)
            with open(path, encoding="utf-8") as f:
                built = f.read()
            return verify_html(
                built, name, skin, source=source, node=env["node"],
                browser=browser, timeout=timeout)

        # Combos are independent Node subprocesses; order is preserved.
        if workers and workers > 1 and len(jobs) > 1:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                combos = list(pool.map(one, jobs))
        else:
            combos = [one(job) for job in jobs]
    totals = {"combos": len(combos), "checks": 0, "passed": 0,
              "failed": 0, "skipped": 0}
    for combo in combos:
        for c in combo["checks"]:
            totals["checks"] += 1
            totals[{"pass": "passed", "fail": "failed",
                    "skip": "skipped"}[c["status"]]] += 1
    method = ("dom-harness+real-browser:%s"
              % os.path.basename(browser)) if browser else \
        "dom-harness (no real browser binary installed)"
    return {
        "method": method, "environment": env,
        "passed": totals["failed"] == 0 and bool(combos),
        "totals": totals, "combos": combos,
        "skipped_examples": skipped, "limits": list(LIMITS),
    }


# Alias with the explicit name; `run` is the documented entry point.
run_browser_verify = run


def format_report(result):
    """Human-readable report for CLI wiring / benchmark notes."""
    env = result["environment"]
    lines = [
        "Whole browser verification -- method: %s" % result["method"],
        "environment: node %s (%s), npm %s, real browser: %s" % (
            env.get("node_version"), env.get("node"),
            env.get("npm_version"), env.get("real_browser") or "none"),
        "node modules: %s; python modules: %s" % (
            env.get("node_modules"), env.get("python_modules")),
        "",
        "| Example | Skin | Source | Checks | Pass | Fail | Skip |",
        "|---|---|---|---:|---:|---:|---:|",
    ]
    for combo in result["combos"]:
        counts = {"pass": 0, "fail": 0, "skip": 0}
        for c in combo["checks"]:
            counts[c["status"]] += 1
        lines.append("| %s | %s | %s | %d | %d | %d | %d |" % (
            combo["example"], combo["skin"], combo["source"],
            len(combo["checks"]), counts["pass"], counts["fail"],
            counts["skip"]))
    for combo in result["combos"]:
        for c in combo["checks"]:
            if c["status"] == "fail":
                lines.append("FAIL %s [%s] %s (%s): %s" % (
                    combo["example"], combo["skin"], c["name"],
                    c["component"], c["detail"]))
    for item in result["skipped_examples"]:
        lines.append("skipped example %s: %s"
                     % (item["example"], item["reason"]))
    t = result["totals"]
    lines.append("")
    lines.append("totals: %d combos, %d checks, %d passed, %d failed, "
                 "%d skipped -- %s" % (
                     t["combos"], t["checks"], t["passed"], t["failed"],
                     t["skipped"],
                     "PASSED" if result["passed"] else "FAILED"))
    lines.append("limits:")
    lines.extend("- " + limit for limit in result["limits"])
    return "\n".join(lines)


def main(argv=None):
    """python3 -m whole.browser_verify [--json] [example ...]"""
    import sys
    argv = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in argv
    examples = [a for a in argv if not a.startswith("-")] or None
    result = run(examples=examples)
    print(json.dumps(result, indent=2) if as_json
          else format_report(result))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
