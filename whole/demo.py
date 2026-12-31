"""Whole demo experience (v1.0.0-rc1 lane): one local server for the
landing page, guided tour, playground, built examples, skins gallery
and registry listing. Stdlib HTTP only, zero dependencies, local only;
nothing here publishes anything.

    python3 -m whole.demo [--host 127.0.0.1] [--port 8768] [--root .]
    python3 -m whole.demo --write-static demo/index.html

Coordinator CLI wiring (``whole demo``) -- cli.py is NOT edited here.
Three small edits, following the existing playground pattern exactly:

1. Module docstring, beside the playground line::

       whole demo [root] [--host 127.0.0.1] [--port 8768]  landing + tour + playground + examples + skins + registry (local only)

2. Add ``"demo"`` to the ``command`` choices list in ``main()``.

3. Handler block, beside the ``playground`` block (before the
   ``if not args.file`` gate, since demo needs no .whole file)::

       if args.command == "demo":
           from .demo import serve_demo
           port = args.port if args.port != 8765 else 8768
           root = args.file or "."
           print(f"Whole demo at http://{args.host}:{port} "
                 "(Ctrl+C to stop)", file=sys.stderr)
           try:
               serve_demo(host=args.host, port=port, root=root)
           except KeyboardInterrupt:
               pass
           return 0

Routes: GET / (landing), /tour, /playground (+ POST /api/check|
simulate|build, delegated to whole.playground), /examples[/<name>],
/skins, /registry, /api/registry, /api/examples, /docs[/<page>],
/health. Examples are served from ``dist/<name>/`` when a build
exists there, otherwise generated on the fly from
``examples/<name>.whole`` (a fragment such as ``broken`` gets an
honest refusal page with the diagnostics, never a fake app).
"""
import argparse
import html
import json
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import __version__
from .playground import MAX_SOURCE, PAGE_HEADERS as _PLAYGROUND_HEADERS
from .playground import _page as _playground_page
from .playground import handle_action as _playground_action
from .security import (RateLimiter, parse_content_length,
                       request_origin_allowed)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8768  # serve 8765, playground 8766, hosted 8767, demo 8768

ROUTES = ("/", "/tour", "/playground", "/examples", "/skins",
          "/registry", "/api/registry", "/api/examples", "/docs",
          "/health")

# Demo pages carry no script at all; only the inline stylesheet.
DEMO_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; "
        "img-src 'self' data:; frame-ancestors 'none'; "
        "base-uri 'none'; form-action 'none'"),
}

# Built example apps carry their own CSP meta + external app.css/app.js;
# a demo CSP header on top would break them, so only the safe subset.
APP_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}

# The skins gallery needs inline script/style and srcdoc frames, the
# same shape the playground already allows itself.
SKINS_HEADERS = dict(_PLAYGROUND_HEADERS)

_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json",
    ".whole": "text/plain; charset=utf-8",
    ".md": "text/plain; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".webmanifest": "application/manifest+json",
}

# Fallback example list for render_landing() with no discovery input.
DEFAULT_EXAMPLES = ("barbershop", "clinic", "crownry", "inventory",
                    "logistics", "lvnchess", "school-fees", "broken")

# Every command below exists in the CLI help (whole/cli.py docstring)
# today and was run against v0.9.0 before being written here.
# tests/test_v10_demo.py re-checks each one against the CLI help/docs
# so the tour cannot drift into promising a command that is not there.
TOUR_STEPS = (
    {
        "title": "Check your environment",
        "command": "python3 -m whole --version",
        "expect": "Prints the toolchain version, for example "
                  "\"whole 0.9.0\".",
        "note": "Then run python3 -m whole doctor for the full "
                "environment diagnosis (Python, package import, "
                "version consistency).",
    },
    {
        "title": "Check a complete product",
        "command": "python3 -m whole check examples/barbershop.whole",
        "expect": "Exits 0 with \"0 error(s)\". Warnings are printed, "
                  "not hidden: an open unknown (the payment provider "
                  "question) and design/consent warnings stay visible "
                  "until a human decides.",
        "note": "One .whole file declares outcome, actors, entities, "
                "operations, journeys, design, surfaces and policies. "
                "The checker verifies the whole scope, not one file "
                "at a time.",
        "link": ("/examples/barbershop", "Open the built barbershop app"),
    },
    {
        "title": "Watch the compiler refuse a fragment",
        "command": "python3 -m whole check examples/broken.whole",
        "expect": "Exits 1. Every diagnostic carries a code, the node, "
                  "the impact and the exact repair; nothing is guessed "
                  "to fill the gaps.",
        "note": "The refusal is the product working: missing scope is "
                "returned as structured repairs an agent can apply one "
                "at a time, then re-check.",
        "link": ("/examples/broken", "See the refusal page for broken"),
    },
    {
        "title": "Simulate the journeys",
        "command": "python3 -m whole simulate examples/clinic.whole",
        "expect": "Exits 0 and every synthetic scenario passes: journey "
                "branches, duplicate guards, lifecycle transitions and "
                "failure paths are exercised before any UI exists.",
        "note": "A failing scenario is treated as a scope bug in the "
                "graph, not a test bug to silence.",
        "link": ("/examples/clinic", "Open the built clinic app"),
    },
    {
        "title": "Check the design decisions",
        "command": "python3 -m whole visual examples/barbershop.whole",
        "expect": "A JSON report of contrast, spacing, type scale, tap "
                  "targets and anti-slop score. Design defaults do not "
                  "compile; palette, type, voice and motion are "
                  "declared decisions.",
        "note": "Static CSS estimates, honestly labelled: this is not "
                "measured browser layout.",
        "link": ("/skins", "Browse every component in every skin"),
    },
    {
        "title": "Build a working web app",
        "command": "python3 -m whole build examples/inventory.whole "
                   "--out dist/inventory",
        "expect": "Writes index.html plus external app.css/app.js "
                  "(strict CSP, SRI hashes), manifests.json (API + MCP "
                  "tools per operation) and graph.json. On checker "
                  "errors it refuses and writes nothing.",
        "note": "Entities become data and forms, operations become "
                "validated actions with actor permissions, offline "
                "queue and audit; journeys become navigation.",
        "link": ("/examples/inventory", "Open the built inventory app"),
    },
    {
        "title": "Reuse a verified capability",
        "command": "python3 -m whole registry-list",
        "expect": "Lists the local registry modules that pass the full "
                  "verification gate (hashes, contract, checker, "
                  "simulator): booking, curriculum, fees, inventory, "
                  "mentorship, payments, swiss, tracking.",
        "note": "A product reuses one with a single line such as "
                "\"use booking\"; collisions and unverified modules "
                "are refused, never silently merged.",
        "link": ("/registry", "Browse the registry listing"),
    },
    {
        "title": "Keep the canonical form",
        "command": "python3 -m whole fmt examples/clinic.whole --check",
        "expect": "Exits 0: the file is already in canonical form. "
                  "There is exactly one way to write each thing, so "
                  "diffs stay about decisions, not formatting.",
        "note": "Use --write to reformat; --check is the CI form.",
    },
    {
        "title": "Try it live in the playground",
        "command": "python3 -m whole playground --port 8766",
        "expect": "A local page where you paste .whole source and see "
                  "the graph, diagnostics with repairs, simulation "
                  "results and a generated preview. Errors block "
                  "simulate/build, mirroring the CLI.",
        "note": "The same playground is mounted on this demo server, "
                "so you do not need a second process right now.",
        "link": ("/playground", "Open the playground on this server"),
    },
    {
        "title": "See every skin",
        "command": "python3 -m whole skins-gallery --out skins.html",
        "expect": "Writes one standalone page showing every Whole "
                  "component in each built-in skin (editorial, soft, "
                  "technical, brutalist, warm), rendered by Whole "
                  "itself with no browser-native controls.",
        "note": "Skins are shape/type/density/motion systems, not "
                "colour swaps; product tokens override skin tokens.",
        "link": ("/skins", "Open the skins gallery on this server"),
    },
    {
        "title": "Read the docs, including the honest limits",
        "command": "python3 -m whole docs --out docs-site",
        "expect": "Writes a static docs site: tutorial, reference "
                  "(diagnostic table generated from the checker), "
                  "migration, FAQ, README, agent guide and examples.",
        "note": "Start with the tutorial, keep the reference open, "
                "and read the FAQ before believing any claim, "
                "including ours.",
        "link": ("/docs", "Open the docs on this server"),
    },
)


def _esc(value):
    return html.escape(str(value), quote=True)


# ---------------------------------------------------------------------
# Accessible page shell (ink on cream, one yellow accent, focus rings)
# ---------------------------------------------------------------------

_CSS = """
*{box-sizing:border-box}
body{margin:0;font-family:Inter,system-ui,-apple-system,sans-serif;
background:#EEE2B2;color:#111212;line-height:1.55}
.skip-link{position:absolute;left:16px;top:-64px;z-index:10;
background:#F5C518;color:#111212;font-weight:800;padding:10px 16px;
border:2px solid #111212;border-radius:0 0 10px 10px}
.skip-link:focus{top:0}
a{color:#111212;text-decoration:underline;text-underline-offset:3px}
a:focus-visible,button:focus-visible,[tabindex]:focus-visible{
outline:3px solid #111212;outline-offset:2px;
box-shadow:0 0 0 6px #F5C518}
header.site{border-bottom:3px solid #111212;padding:20px 24px 14px}
header.site .brand{font-weight:900;font-size:22px;letter-spacing:.02em}
header.site .brand span{background:#F5C518;padding:0 8px}
nav.site{margin-top:10px;display:flex;flex-wrap:wrap;gap:8px 18px}
nav.site a{font-weight:700}
main{max-width:960px;margin:auto;padding:24px}
footer.site{border-top:3px solid #111212;padding:18px 24px 28px;
max-width:960px;margin:auto;color:#33301f}
h1{font-size:44px;line-height:1.08;margin:8px 0 12px}
h1 span,mark{background:#F5C518;padding:0 8px}
h2{font-size:28px;margin:36px 0 10px}
h3{font-size:20px;margin:20px 0 6px}
.lede{font-size:20px;max-width:42em}
.muted{color:#33301f}
.card{background:#FFFDF4;border:2px solid #111212;border-radius:14px;
padding:16px 18px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));
gap:16px;padding:0;list-style:none}
.grid .card{height:100%}
.grid h3{margin-top:0}
code{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;
background:#FFFDF4;border:1px solid #111212;border-radius:5px;
padding:1px 5px}
pre{background:#111212;color:#EEE2B2;padding:16px;border-radius:12px;
overflow:auto}
pre code{background:none;border:none;color:inherit;padding:0}
ol.tour{padding-left:24px}
ol.tour>li{margin:0 0 28px}
.badge{display:inline-block;background:#F5C518;color:#111212;
border:2px solid #111212;border-radius:999px;padding:1px 10px;
font-weight:800;font-size:13px}
table{border-collapse:collapse;background:#FFFDF4;width:100%}
th,td{border:1.5px solid #111212;padding:8px 10px;text-align:left;
vertical-align:top}
caption{text-align:left;font-weight:800;padding:8px 0}
@media(max-width:640px){h1{font-size:34px}main{padding:18px}}
@media(prefers-reduced-motion:reduce){
*{animation:none!important;transition:none!important}}
"""

_NAV = (
    ("/", "Home"),
    ("/tour", "Guided tour"),
    ("/playground", "Playground"),
    ("/examples", "Examples"),
    ("/skins", "Skins gallery"),
    ("/registry", "Registry"),
    ("/docs", "Docs"),
)


def _page(title, body_html, version=None):
    version = __version__ if version is None else version
    nav = "".join(f'<a href="{href}">{_esc(label)}</a>'
                  for href, label in _NAV)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(title)} — Whole demo</title>
<style>{_CSS}</style>
</head>
<body>
<a class="skip-link" href="#main">Skip to main content</a>
<header class="site">
<p class="brand">Whole <span>demo</span></p>
<nav class="site" aria-label="Demo sections">{nav}</nav>
</header>
<main id="main" tabindex="-1">
{body_html}
</main>
<footer class="site">
<p>Whole v{_esc(version)} (codename — the name is undecided). Local
only: this server runs on your machine, with zero dependencies, and
nothing here publishes anything. The small-model claim is
<strong>unproven</strong>; see the honest status on the
<a href="/">home page</a> and the FAQ in the <a href="/docs">docs</a>
before believing any claim, including ours.</p>
</footer>
</body>
</html>
"""


def _example_items(examples):
    """Normalise example inputs to dicts {name, product, built}."""
    if examples is None:
        examples = DEFAULT_EXAMPLES
    items = []
    for item in examples:
        if isinstance(item, dict):
            items.append({"name": str(item.get("name", "")),
                          "product": item.get("product"),
                          "built": bool(item.get("built"))})
        else:
            items.append({"name": str(item), "product": None,
                          "built": False})
    return [i for i in items if i["name"]]


def _registry_items(registry_modules):
    if registry_modules is None:
        return []
    items = []
    for item in registry_modules:
        if isinstance(item, dict):
            items.append(item)
        else:
            items.append({"name": str(item)})
    return [i for i in items if i.get("name")]


def _provides_summary(module):
    provides = module.get("provides") or {}
    parts = []
    for kind in ("entities", "operations", "journeys", "views",
                 "algorithms"):
        names = provides.get(kind) or []
        if names:
            parts.append(f"{kind}: {', '.join(str(n) for n in names)}")
    return "; ".join(parts)


# ---------------------------------------------------------------------
# Pure renderers (no filesystem, no network: unit-testable as strings)
# ---------------------------------------------------------------------

def render_landing(examples=None, registry_modules=None, version=None):
    """Landing page HTML. Pure: pass discovered examples/registry in.

    Honest claims only. The headline small-model claim is labelled
    unproven, the name is a codename, native output is described as
    PWA + stubs/checklists, and nothing implies publishing, a public
    registry, or a decided licence.
    """
    version = __version__ if version is None else version
    example_items = _example_items(examples)
    registry_items = _registry_items(registry_modules)

    example_cards = "".join(
        '<li><article class="card">'
        f'<h3><a href="/examples/{_esc(i["name"])}">'
        f'{_esc(i["product"] or i["name"])}</a></h3>'
        f'<p class="muted">examples/{_esc(i["name"])}.whole'
        + (" — served from the dist/ build." if i["built"]
           else " — generated on the fly by this server.")
        + '</p>'
        f'<p><a href="/examples/{_esc(i["name"])}.whole">'
        f'Read the {_esc(i["name"])} source</a></p>'
        "</article></li>"
        for i in example_items)
    if not example_cards:
        example_cards = ('<li><article class="card"><p>No examples '
                         'found under examples/ yet.</p></article></li>')

    if registry_items:
        registry_rows = "".join(
            "<tr>"
            f'<th scope="row">{_esc(m.get("name"))}</th>'
            f'<td>{_esc(m.get("version") or "")}</td>'
            f'<td>{_esc(m.get("description") or "")}</td>'
            "</tr>"
            for m in registry_items)
        registry_body = (
            '<table><caption>Verified local registry modules '
            '(hashes, contract, checker and simulator gate passed)'
            '</caption><thead><tr><th scope="col">Module</th>'
            '<th scope="col">Version</th>'
            '<th scope="col">What it provides</th></tr></thead>'
            f"<tbody>{registry_rows}</tbody></table>")
    else:
        registry_body = (
            "<p>No verified registry modules were found under "
            "<code>registry/</code> on this machine. The registry is "
            "a local directory; there is no public registry "
            "service.</p>")

    body = f"""
<h1>Declare the <span>whole product</span>. The compiler refuses fragments.</h1>
<p class="lede">Whole is a whole-product graph language for AI
agents. One <code>.whole</code> file declares the entire product —
outcome, actors, entities, operations, journeys, design, surfaces,
policies, consent, workflows, budgets and unknowns — and the compiler
lowers that one graph to a working web app, an API spec and an MCP
tool manifest per operation. If scope is missing, it does not guess:
it returns a structured diagnostic with the exact repair.</p>
<p><span class="badge">v{_esc(version)} codename</span>
<span class="badge">local only</span>
<span class="badge">zero dependencies</span></p>
<pre><code>python3 -m whole demo --port {DEFAULT_PORT}</code></pre>
<p class="muted">That one command serves this page plus the tour,
playground, examples, skins gallery and registry listing from your
own machine. Nothing here publishes anything, phones home, or needs
an account.</p>

<section aria-labelledby="try-heading">
<h2 id="try-heading">Try it, in order</h2>
<ul class="grid">
<li><article class="card"><h3><a href="/tour">Guided tour</a></h3>
<p>Step-by-step commands, each verified against the CLI, with what
you should see at every step — including the refusal.</p></article></li>
<li><article class="card"><h3><a href="/playground">Playground</a></h3>
<p>Paste <code>.whole</code> source; see the graph, diagnostics with
repairs, simulation results and a generated preview.</p></article></li>
<li><article class="card"><h3><a href="/examples">Built examples</a></h3>
<p>Complete products — barbershop, clinic, inventory and more —
served from <code>dist/</code> builds or generated on the fly.</p>
</article></li>
<li><article class="card"><h3><a href="/skins">Skins gallery</a></h3>
<p>Every Whole component in every built-in skin, rendered by Whole
itself: no browser-native select, date picker or dialog.</p>
</article></li>
<li><article class="card"><h3><a href="/registry">Registry</a></h3>
<p>Verified capability modules a product reuses with one
<code>use booking</code> line. Local directory, verified before
use.</p></article></li>
<li><article class="card"><h3><a href="/docs">Docs</a></h3>
<p>Tutorial, reference, migration guide and the FAQ that states the
limits in plain words.</p></article></li>
</ul>
</section>

<section aria-labelledby="how-heading">
<h2 id="how-heading">How it works</h2>
<ol>
<li><strong>Declare scope first.</strong> Outcome, non-goals and
targets before anything else; undecided things become explicit
<code>unknown</code> nodes with the exact question for a human,
never a silent default.</li>
<li><strong>Check and repair.</strong> The scope checker
(W000–W038) refuses fragments: entities need lifecycle, invariant
and privacy; operations need actor, input, effect and failure;
journeys need empty, error and offline branches; money needs a
policy and consent. Each diagnostic names the repair.</li>
<li><strong>Simulate.</strong> Synthetic scenarios exercise journeys,
invariants, failure branches and lifecycles against the graph
before any UI exists.</li>
<li><strong>Build.</strong> Whole Web lowers the graph to a working
app with validation, actor permissions, offline queue and audit,
plus API and MCP manifests so every operation is also an agent
tool with the same permissions.</li>
</ol>
</section>

<section aria-labelledby="examples-heading">
<h2 id="examples-heading">Examples</h2>
<p>Each example is one graph. <code>broken</code> is deliberate: it
shows what refusal looks like instead of a fake app.</p>
<ul class="grid">{example_cards}</ul>
</section>

<section aria-labelledby="registry-heading">
<h2 id="registry-heading">Registry</h2>
{registry_body}
<p><a href="/registry">Full registry listing with contracts and
evidence</a> · <a href="/api/registry">Registry as JSON</a></p>
</section>

<section aria-labelledby="honest-heading">
<h2 id="honest-heading">Honest status</h2>
<ul>
<li><strong>The small-model claim is unproven.</strong> Whole is
designed so the reasoning lives in the language and compiler, and
the hypothesis is that a small model plus Whole could match a
frontier model plus a conventional stack. That has not been tested with real models yet: a pre-registered benchmark protocol exists,
no model runs have happened under it, and the scripted repair-loop
trial is diagnostic-usability evidence, explicitly not model
results. Anyone quoting the claim as settled is overselling.</li>
<li><strong>“Whole” is a codename, and it will be open
source.</strong> The final name is still undecided — not chosen,
registered or trademark-checked. Open source is decided, but
public launch is not yet authorised: there is no public
repository, no published package and no public registry service
to rely on today, and no licence text has been published yet.</li>
<li><strong>Native is not store-ready binaries yet.</strong> Whole
Native currently emits an installable PWA plus platform stubs
(Swift App Intents, Kotlin AppFunctions) and packaging checklists
from the same graph. That is a lowering in progress, not finished
iOS/Android/desktop apps.</li>
<li><strong>Payments are sandbox-shaped.</strong> Money movement
goes through consent mandates, idempotency keys and audit, but the
provider is a local deterministic sandbox; no real money moves
until a human chooses a provider and a reviewed integration
lands.</li>
<li><strong>Local only, no publishing.</strong> This demo, the
playground, the registry and the generated apps run on your
machine with zero dependencies (Python 3 standard library).
Nothing in this demo publishes, uploads or deploys anything.</li>
</ul>
</section>
"""
    return _page("Whole — declare the whole product", body,
                 version=version)


def render_tour(steps=None, version=None):
    """Guided tour page: verified commands, expected results, links.

    Pure function of ``steps`` (default TOUR_STEPS). Every command in
    the default steps exists in the CLI help today; a test re-checks
    that so the tour cannot promise a command that is not there.
    """
    steps = TOUR_STEPS if steps is None else steps
    items = []
    for step in steps:
        link = ""
        if step.get("link"):
            href, label = step["link"]
            link = (f'<p><a href="{_esc(href)}">{_esc(label)}</a></p>')
        items.append(
            "<li>"
            f"<h3>{_esc(step['title'])}</h3>"
            f"<pre><code>{_esc(step['command'])}</code></pre>"
            f"<p><strong>What you should see:</strong> "
            f"{_esc(step['expect'])}</p>"
            f"<p>{_esc(step['note'])}</p>"
            f"{link}</li>")
    body = f"""
<h1>Guided <span>tour</span></h1>
<p class="lede">Run these from the repository root, in order. Every
command exists in the CLI today and was verified against
v{_esc(__version__ if version is None else version)} before being
written here; each step says what you should see, so a different
result is a real signal, not a shrug. Local only — nothing in this tour publishes anything.</p>
<h2>Steps</h2>
<ol class="tour">
{''.join(items)}
</ol>
<section aria-labelledby="tour-next-heading">
<h2 id="tour-next-heading">Where next</h2>
<ul>
<li><a href="/playground">Playground</a> — paste your own product
and run the check–repair loop live.</li>
<li><a href="/examples">Examples</a> — read a complete graph, then
open the app it builds.</li>
<li><a href="/docs">Docs</a> — tutorial first, FAQ before believing
any claim. The small-model claim remains <strong>unproven</strong>
until real model runs happen under the benchmark protocol.</li>
</ul>
</section>
"""
    return _page("Guided tour", body, version=version)


def render_examples_index(examples=None, version=None):
    items = _example_items(examples)
    cards = "".join(
        '<li><article class="card">'
        f'<h3><a href="/examples/{_esc(i["name"])}">'
        f'{_esc(i["product"] or i["name"])}</a></h3>'
        f'<p class="muted">examples/{_esc(i["name"])}.whole'
        + (" — served from the dist/ build." if i["built"]
           else " — generated on the fly; fragments get a refusal "
                "page with diagnostics.")
        + '</p>'
        f'<p><a href="/examples/{_esc(i["name"])}.whole">'
        f'Read the {_esc(i["name"])} source</a></p>'
        "</article></li>"
        for i in items)
    if not cards:
        cards = ('<li><article class="card"><p>No examples found '
                 'under examples/ on this machine.</p></article></li>')
    body = f"""
<h1>Built <span>examples</span></h1>
<p class="lede">Each example is one <code>.whole</code> graph lowered
to a working app. Builds under <code>dist/</code> are served as-is;
anything not built yet is generated on the fly. The deliberate
fragment, <code>broken</code>, returns its diagnostics instead of an
app — the compiler refuses fragments.</p>
<h2>All examples</h2>
<ul class="grid">{cards}</ul>
"""
    return _page("Examples", body, version=version)


def render_registry(registry_modules=None, version=None):
    items = _registry_items(registry_modules)
    if items:
        rows = []
        for module in items:
            evidence = module.get("evidence") or {}
            checker = evidence.get("checker") or {}
            simulator = evidence.get("simulator") or {}
            deps = ", ".join(
                str(d.get("name", d)) if isinstance(d, dict) else str(d)
                for d in (module.get("dependencies") or []))
            rows.append(
                "<tr>"
                f'<th scope="row">{_esc(module.get("name"))}</th>'
                f'<td>{_esc(module.get("version") or "")}</td>'
                f'<td>{_esc(module.get("description") or "")}'
                + (f'<br><span class="muted">'
                   f'{_esc(_provides_summary(module))}</span>'
                   if _provides_summary(module) else "")
                + "</td>"
                f'<td>{_esc(deps or "—")}</td>'
                f'<td>checker errors {_esc(checker.get("errors", "?"))}; '
                f'simulator {_esc(simulator.get("passed", "?"))}/'
                f'{_esc(simulator.get("total", "?"))}; '
                f'verified: {_esc(module.get("verified", "?"))}</td>'
                "</tr>")
        listing = (
            '<table><caption>Verified local registry modules'
            '</caption><thead><tr><th scope="col">Module</th>'
            '<th scope="col">Version</th>'
            '<th scope="col">Description and contract</th>'
            '<th scope="col">Depends on</th>'
            '<th scope="col">Evidence</th></tr></thead>'
            f"<tbody>{''.join(rows)}</tbody></table>")
    else:
        listing = ("<p>No verified registry modules were found under "
                   "<code>registry/</code> on this machine.</p>")
    body = f"""
<h1>Capability <span>registry</span></h1>
<p class="lede">Reusable graph fragments, verified before use: file
hashes and provenance recompute exactly, the contract matches the
fragment, and wrapping it in a host product checks with 0 errors and
passes every simulator scenario. A product reuses one with a single
line such as <code>use booking</code>.</p>
<p>The registry is a local directory on this machine. There is
no public registry service, and nothing here publishes a module —
publishing is a separate, explicit CLI step a human chooses.</p>
{listing}
<p><a href="/api/registry">This listing as JSON</a></p>
"""
    return _page("Registry", body, version=version)


def render_refusal(name, diagnostics, version=None):
    rows = "".join(
        "<li>"
        f"<strong>{_esc(d.get('code'))} {_esc(d.get('severity'))}</strong> "
        f"{_esc(d.get('node') or '')}: {_esc(d.get('message') or '')}<br>"
        f"<span class=\"muted\">Impact: "
        f"{_esc('; '.join(str(x) for x in (d.get('impact') or [])))}"
        f"</span><br>Repair: {_esc(d.get('repair') or '')}"
        "</li>"
        for d in diagnostics)
    body = f"""
<h1>The compiler <span>refused</span> {_esc(name)}</h1>
<p class="lede">This example is a fragment, so there is no app to
serve — and inventing one would be exactly the guessing Whole exists
to prevent. Here are the diagnostics, each with its exact
repair.</p>
<ul>{rows}</ul>
<p><a href="/examples/{_esc(name)}.whole">Read the
{_esc(name)} source</a> · <a href="/playground">Fix it in the
playground</a> · <a href="/examples">Back to all examples</a></p>
"""
    return _page(f"Refused: {name}", body, version=version)


def render_not_found(path, version=None):
    body = f"""
<h1>Not <span>found</span></h1>
<p>No demo page lives at <code>{_esc(path)}</code>. The demo serves
the <a href="/">landing page</a>, <a href="/tour">guided tour</a>,
<a href="/playground">playground</a>, <a href="/examples">examples</a>,
<a href="/skins">skins gallery</a>, <a href="/registry">registry</a>
and <a href="/docs">docs</a>, plus a
<a href="/health">health endpoint</a>.</p>
"""
    return _page("Not found", body, version=version)


# ---------------------------------------------------------------------
# Discovery under a repository root
# ---------------------------------------------------------------------

_PRODUCT_RE = re.compile(r"^product\s+([A-Za-z][A-Za-z0-9_]*)", re.M)


def discover_examples(root="."):
    """[{name, product, built}] from <root>/examples + <root>/dist."""
    root = Path(root)
    examples_dir = root / "examples"
    found = []
    if examples_dir.is_dir():
        for path in sorted(examples_dir.glob("*.whole")):
            product = None
            try:
                match = _PRODUCT_RE.search(
                    path.read_text(encoding="utf-8"))
                product = match.group(1) if match else None
            except OSError:
                product = None
            found.append({
                "name": path.stem,
                "product": product,
                "built": (root / "dist" / path.stem
                          / "index.html").is_file(),
            })
    return found


def discover_registry(root="."):
    """Verified registry modules under <root>/registry ([] if none).

    Local paths are stripped: the listing is about the modules, not
    this machine's filesystem layout.
    """
    registry_dir = Path(root) / "registry"
    if not registry_dir.is_dir():
        return []
    try:
        from .registry import list_modules
        modules = list_modules(str(registry_dir))
    except Exception:
        return []
    cleaned = []
    for module in modules:
        entry = {k: v for k, v in module.items() if k != "path"}
        cleaned.append(entry)
    return cleaned


def write_static_landing(out="demo/index.html", root="."):
    """Write the static landing page to ``out``; return a report dict.

    The page is the same render_landing() the server serves at /,
    with examples/registry discovered under ``root``. Its links are
    root-relative demo routes, so they resolve when the file is
    served by the demo server; opened as a bare file it still reads
    as the honest landing page.
    """
    page = render_landing(examples=discover_examples(root),
                          registry_modules=discover_registry(root))
    out_path = Path(out)
    if out_path.parent and str(out_path.parent) not in ("", "."):
        out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(page, encoding="utf-8")
    return {"path": str(out_path), "bytes": len(page.encode("utf-8")),
            "version": __version__}


# Backwards-friendly alias: generating the static landing file.
generate_static_landing = write_static_landing


# ---------------------------------------------------------------------
# Server
# ---------------------------------------------------------------------

def _safe_child(base, *parts):
    """Resolve base/parts, refusing anything that escapes base."""
    base_resolved = Path(base).resolve()
    candidate = base_resolved.joinpath(*parts).resolve()
    if candidate == base_resolved or \
            base_resolved in candidate.parents:
        return candidate
    return None


class DemoServer:
    """Threading stdlib HTTP server for the demo experience.

    Mirrors PlaygroundServer's shape (start/stop/url/port, context
    manager, per-IP rate limit, local-Host/origin guard) so the CLI
    wiring and tests treat every Whole server the same way.
    """

    def __init__(self, host=DEFAULT_HOST, port=DEFAULT_PORT, root=".",
                 rate_limit=240, rate_window=60):
        self.host = host
        self.root = Path(root)
        self.limiter = (RateLimiter(max_requests=rate_limit,
                                    window_seconds=rate_window)
                        if rate_limit else None)
        self._cache = {}
        self._cache_lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            server_version = f"WholeDemo/{__version__}"
            protocol_version = "HTTP/1.1"
            timeout = 30  # slow-loris guard, as in the playground

            def log_message(self, *args):
                pass

            # -- plumbing -------------------------------------------
            def _send(self, status, body, content_type,
                      headers=None, head_only=False):
                data = body.encode("utf-8") \
                    if isinstance(body, str) else body
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                for name, value in (headers or DEMO_HEADERS).items():
                    self.send_header(name, value)
                self.end_headers()
                if not head_only:
                    self.wfile.write(data)

            def _json(self, status, payload, head_only=False):
                self._send(status, json.dumps(payload, default=str),
                           "application/json", head_only=head_only)

            def _guard(self):
                if not request_origin_allowed(self.headers, outer.host):
                    self.close_connection = True
                    self._json(403, {
                        "ok": False,
                        "message": "cross-origin or non-local Host "
                                   "refused"})
                    return True
                if outer.limiter is not None:
                    allowed, retry = outer.limiter.allow(
                        self.client_address[0])
                    if not allowed:
                        self._json(429, {
                            "ok": False,
                            "message": "too many requests",
                            "retry_after_seconds": round(retry, 1)})
                        return True
                return False

            def _not_found(self, path, head_only=False):
                if path.startswith("/api/"):
                    self._json(404, {"ok": False,
                                     "message": "unknown route"},
                               head_only=head_only)
                else:
                    self._send(404, render_not_found(path),
                               "text/html; charset=utf-8",
                               head_only=head_only)

            def _serve_file(self, path, headers, head_only=False):
                try:
                    data = Path(path).read_bytes()
                except OSError:
                    return self._not_found(
                        urlsplit(self.path).path, head_only)
                content_type = _CONTENT_TYPES.get(
                    Path(path).suffix.lower(),
                    "application/octet-stream")
                self._send(200, data, content_type, headers=headers,
                           head_only=head_only)

            # -- routes ---------------------------------------------
            def do_GET(self):
                self._handle_get(head_only=False)

            def do_HEAD(self):
                self._handle_get(head_only=True)

            def _handle_get(self, head_only):
                if self._guard():
                    return
                path = unquote(urlsplit(self.path).path)
                if path != "/" and path.endswith("/"):
                    path = path.rstrip("/") or "/"

                if path in ("/", "/index.html"):
                    page = render_landing(
                        examples=discover_examples(outer.root),
                        registry_modules=outer._registry())
                    return self._send(200, page,
                                      "text/html; charset=utf-8",
                                      head_only=head_only)
                if path == "/tour":
                    return self._send(200, render_tour(),
                                      "text/html; charset=utf-8",
                                      head_only=head_only)
                if path in ("/health", "/healthz"):
                    return self._json(200, {
                        "ok": True,
                        "service": "whole-demo",
                        "version": __version__,
                        "local_only": True,
                        "publishes": False,
                        "routes": list(ROUTES),
                    }, head_only=head_only)
                if path == "/playground":
                    return self._send(200, _playground_page(),
                                      "text/html; charset=utf-8",
                                      headers=_PLAYGROUND_HEADERS,
                                      head_only=head_only)
                if path == "/examples":
                    return self._send(
                        200,
                        render_examples_index(
                            discover_examples(outer.root)),
                        "text/html; charset=utf-8",
                        head_only=head_only)
                if path.startswith("/examples/"):
                    return self._example(path, head_only)
                if path in ("/skins", "/skins-gallery"):
                    return self._send(200, outer._skins(),
                                      "text/html; charset=utf-8",
                                      headers=SKINS_HEADERS,
                                      head_only=head_only)
                if path == "/registry":
                    return self._send(
                        200, render_registry(outer._registry()),
                        "text/html; charset=utf-8",
                        head_only=head_only)
                if path == "/api/registry":
                    return self._json(200, {
                        "ok": True,
                        "modules": outer._registry(),
                    }, head_only=head_only)
                if path == "/api/examples":
                    return self._json(200, {
                        "ok": True,
                        "examples": discover_examples(outer.root),
                    }, head_only=head_only)
                if path == "/docs" or path.startswith("/docs/"):
                    return self._docs(path, head_only)
                return self._not_found(path, head_only)

            def _example(self, path, head_only):
                rest = path[len("/examples/"):]
                name, _, asset = rest.partition("/")
                if not re.fullmatch(r"[a-z0-9][a-z0-9-]*(\.whole)?",
                                    name):
                    return self._not_found(path, head_only)
                if name.endswith(".whole") and not asset:
                    source = _safe_child(outer.root / "examples", name)
                    if source is None or not source.is_file():
                        return self._not_found(path, head_only)
                    return self._serve_file(source, DEMO_HEADERS,
                                            head_only)
                if asset:
                    # Built-app assets (app.css, app.js, manifests…),
                    # confined to dist/<name>/.
                    target = _safe_child(outer.root / "dist" / name,
                                         *asset.split("/"))
                    if target is None or not target.is_file():
                        return self._not_found(path, head_only)
                    return self._serve_file(target, APP_HEADERS,
                                            head_only)
                built = outer.root / "dist" / name / "index.html"
                if built.is_file():
                    return self._serve_file(built, APP_HEADERS,
                                            head_only)
                source_path = outer.root / "examples" / f"{name}.whole"
                if not source_path.is_file():
                    return self._not_found(path, head_only)
                # Generate on the fly; a fragment gets its diagnostics,
                # never a fabricated app.
                from .checker import check, errors
                from .generator import web_app
                from .parser import ParseError, parse
                try:
                    graph = parse(source_path.read_text(
                        encoding="utf-8"))
                    diagnostics = check(graph)
                except ParseError as exc:
                    diagnostics = [exc.diagnostic()]
                    graph = None
                except OSError:
                    return self._not_found(path, head_only)
                if graph is None or errors(diagnostics):
                    return self._send(
                        200, render_refusal(name, diagnostics),
                        "text/html; charset=utf-8",
                        head_only=head_only)
                return self._send(200, web_app(graph),
                                  "text/html; charset=utf-8",
                                  headers=APP_HEADERS,
                                  head_only=head_only)

            def _docs(self, path, head_only):
                rel = "index.html" if path == "/docs" \
                    else path[len("/docs/"):]
                if not re.fullmatch(r"[A-Za-z0-9._-]+", rel):
                    return self._not_found(path, head_only)
                target = _safe_child(outer.root / "docs-site", rel)
                if target is not None and target.is_file():
                    return self._serve_file(target, DEMO_HEADERS,
                                            head_only)
                body = """
<h1>Docs not <span>built</span> yet</h1>
<p>Generate the static docs site from the repository root, then
reload this page:</p>
<pre><code>python3 -m whole docs --out docs-site</code></pre>
<p>Meanwhile the <a href="/tour">guided tour</a> covers the same
ground step by step.</p>
"""
                return self._send(200, _page("Docs", body),
                                  "text/html; charset=utf-8",
                                  head_only=head_only)

            def do_POST(self):
                if self._guard():
                    return
                path = unquote(urlsplit(self.path).path)
                action = path[len("/api/"):] \
                    if path.startswith("/api/") else None
                if action not in ("check", "simulate", "build"):
                    self.close_connection = True
                    return self._json(404, {"ok": False,
                                            "message": "unknown route"})
                try:
                    length = parse_content_length(
                        self.headers, MAX_SOURCE + 65536)
                except ValueError as exc:
                    self.close_connection = True
                    status = 413 if str(exc).startswith("too large") \
                        else 400
                    return self._json(status, {
                        "ok": False,
                        "message": "invalid or oversized body"})
                raw = self.rfile.read(length) if length else b""
                try:
                    data = json.loads(raw.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    return self._json(400, {
                        "ok": False,
                        "message": "body is not valid JSON"})
                status, payload = _playground_action(
                    action,
                    data.get("source") if isinstance(data, dict)
                    else None)
                return self._json(status, payload)

            def _method_not_allowed(self):
                self.close_connection = True
                self._json(405, {"ok": False,
                                 "message": "method not allowed"})

            do_PUT = _method_not_allowed
            do_DELETE = _method_not_allowed
            do_PATCH = _method_not_allowed

        self._server = ThreadingHTTPServer((host, port), Handler)
        self._thread = None

    # Cached, moderately expensive listings/pages.
    def _registry(self):
        with self._cache_lock:
            if "registry" not in self._cache:
                self._cache["registry"] = discover_registry(self.root)
            return self._cache["registry"]

    def _skins(self):
        with self._cache_lock:
            if "skins" not in self._cache:
                from .skins_gallery import gallery_html
                self._cache["skins"] = gallery_html()
            return self._cache["skins"]

    @property
    def port(self):
        return self._server.server_address[1]

    @property
    def url(self):
        return f"http://{self.host}:{self.port}"

    def start(self):
        self._thread = threading.Thread(
            target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._server.shutdown()
        self._server.server_close()
        if self._thread:
            self._thread.join(timeout=5)

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()


def make_demo_server(host=DEFAULT_HOST, port=DEFAULT_PORT, root=".",
                     rate_limit=240, rate_window=60):
    """Create (but do not start) the demo server.

    ``make_demo_server(host, port, root)``: root is the repository
    directory holding examples/, dist/, registry/ and docs-site/.
    Port 0 picks a free port (tests); read it back via ``.port``.
    """
    return DemoServer(host=host, port=port, root=root,
                      rate_limit=rate_limit, rate_window=rate_window)


def serve_demo(host=DEFAULT_HOST, port=DEFAULT_PORT, root="."):
    """Serve the demo until Ctrl+C. This is what `whole demo` calls."""
    server = make_demo_server(host, port, root).start()
    print(f"Whole demo at {server.url} (Ctrl+C to stop)",
          flush=True)
    print("  / landing · /tour guided tour · /playground · "
          "/examples · /skins · /registry · /docs · /health")
    print("  Local only; nothing here publishes anything.")
    try:
        server._thread.join()
    except KeyboardInterrupt:
        server.stop()
    return 0


def main(argv=None):
    """CLI entry: python3 -m whole.demo [--write-static PATH]"""
    parser = argparse.ArgumentParser(
        prog="whole demo",
        description="Whole demo: landing, tour, playground, examples, "
                    "skins gallery and registry, local only.")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--root", default=".",
                        help="repository root holding examples/, "
                             "dist/, registry/, docs-site/")
    parser.add_argument("--write-static", nargs="?",
                        const="demo/index.html", default=None,
                        metavar="PATH",
                        help="write the static landing page and exit "
                             "(default path demo/index.html)")
    args = parser.parse_args(argv)
    if args.write_static:
        report = write_static_landing(args.write_static, root=args.root)
        print(f"wrote {report['path']} ({report['bytes']} bytes)")
        return 0
    try:
        return serve_demo(host=args.host, port=args.port,
                          root=args.root)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
