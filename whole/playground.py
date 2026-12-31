"""Whole playground (v0.4): paste .whole, see graph/diagnostics/
simulation/generated preview. Stdlib HTTP server, no external assets.

    python3 -m whole playground [--port 8766]

Endpoints: GET / (UI), POST /api/check|simulate|build {source}.
Checker errors block simulate/build, mirroring the CLI. Source is
capped at 200KB; user source is never reflected unescaped into HTML
(the generated preview travels as JSON and is set via iframe srcdoc).
"""
import html
import json
import threading
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__
from .checker import check, errors
from .generator import web_app
from .parser import ParseError, parse
from .security import (RateLimiter, parse_content_length,
                       request_origin_allowed)
from .simulator import simulate

MAX_SOURCE = 200 * 1024

# The page uses one inline <script>/<style> and a sandboxed srcdoc
# preview; everything else is denied. frame-ancestors stops the
# playground itself being framed (clickjacking).
PAGE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'unsafe-inline'; "
        "style-src 'unsafe-inline'; connect-src 'self'; "
        "img-src 'self' data:; frame-src 'self'; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'none'"),
}

SAMPLE = """product CornerShop {
  outcome: "Customers order goods; the owner tracks stock and sales."
  targets: [web, server, agent_mcp]
}
actor Customer
actor Owner
entity Item {
  fields: [sku: Text unique required, name, stock: Quantity, price: Money]
  lifecycle: [active, discontinued]
  invariant: "sku is unique"
  invariant: "stock never goes below zero"
  privacy: "owner manages; customers see name and price"
}
operation AddItem {
  actor: Owner
  input: [sku, name, stock, price]
  effect: "create Item with status active"
  failure: "DuplicateSku: show the existing item instead"
  offline: "queue and reconcile on reconnect"
}
operation SellItem {
  actor: Customer
  input: [sku, quantity]
  effect: "decrement Item.stock by quantity where sku = sku"
  failure: "OutOfStock: offer a substitute, never oversell"
  offline: "queue the sale, reconcile stock on reconnect"
}
journey BuyGoods {
  steps: [browse_items, SellItem, receipt]
  empty: "no items yet: owner is prompted to add the first item"
  error: "out of stock: offer a substitute, never a dead end"
  offline: "sale queues on device and reconciles later"
}
design ShopDesign {
  palette: "warm cream ground, ink text, one yellow accent; bright daylight"
  type: "one strong grotesque for headlines, one readable sans for body"
  voice: "direct and warm; every label says what happens next"
  motion: "fast and physical; confirmations land with weight"
  background: "#EEE2B2"
  ink: "#111212"
  accent: "#F5C518"
  font: "Inter, system-ui, sans-serif"
}
surface ShopApp {
  journeys: [BuyGoods]
  design: ShopDesign
}
policy Money {
  rule: "every payment audited; idempotent charges"
}
"""


def _analyse(source):
    """(graph, diagnostics) — parse errors become W000 diagnostics."""
    try:
        graph = parse(source)
    except ParseError as e:
        return None, [e.diagnostic()]
    return graph, check(graph)


def _graph_summary(graph):
    counts = Counter(n["kind"] for n in graph["nodes"])
    return {"nodes": len(graph["nodes"]),
            "by_kind": dict(sorted(counts.items())),
            "ids": [n["id"] for n in graph["nodes"]]}


def handle_action(action, source):
    """Pure request logic, testable without HTTP. Returns (status, dict)."""
    if action not in ("check", "simulate", "build"):
        return 404, {"ok": False, "message": "unknown action"}
    if not isinstance(source, str):
        return 400, {"ok": False, "message": "source must be a string"}
    if len(source.encode("utf-8")) > MAX_SOURCE:
        return 413, {"ok": False, "message": "source too large (200KB cap)"}
    graph, diags = _analyse(source)
    errs = errors(diags)
    payload = {"ok": not errs, "diagnostics": diags,
               "error_count": len(errs),
               "warning_count": len(diags) - len(errs)}
    if graph is not None:
        payload["graph"] = _graph_summary(graph)
    if action == "check":
        return 200, payload
    if errs or graph is None:
        payload["message"] = "Refusing to build a fragment. Fix the scope first."
        return 422, payload
    if action == "simulate":
        results = simulate(graph)
        payload["results"] = results
        payload["passed"] = sum(1 for r in results if r.get("passed"))
        payload["total"] = len(results)
        payload["ok"] = payload["passed"] == payload["total"]
        return 200, payload
    if action == "build":
        payload["html"] = web_app(graph)
        return 200, payload
    return 404, {"ok": False, "message": "unknown action"}


def _page():
    sample = html.escape(SAMPLE)
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Whole playground</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;font-family:Inter,system-ui,sans-serif;background:#EEE2B2;color:#111212}}
.skip-link{{position:absolute;left:16px;top:-64px;z-index:10;background:#F5C518;
color:#111212;font-weight:800;padding:10px 16px;border:2px solid #111212;
border-radius:0 0 10px 10px}}
.skip-link:focus{{top:0}}
a:focus-visible,button:focus-visible,textarea:focus-visible,
[tabindex]:focus-visible{{outline:3px solid #111212;outline-offset:2px;
box-shadow:0 0 0 6px #F5C518}}
header{{padding:28px 24px 4px}}h1{{margin:0;font-size:40px}}h1 span{{background:#F5C518;padding:0 8px}}
h2{{font-size:20px;margin:0 0 8px}}
nav{{display:flex;flex-wrap:wrap;gap:8px 18px;margin-top:8px}}
nav a{{color:#111212;font-weight:700}}
main{{display:grid;grid-template-columns:1fr 1fr;gap:16px;padding:16px 24px 24px}}
@media(max-width:900px){{main{{grid-template-columns:1fr}}}}
textarea{{width:100%;height:520px;font-family:ui-monospace,monospace;font-size:13px;
border:2px solid #111212;border-radius:12px;padding:12px;background:#fffdf4}}
button{{background:#F5C518;color:#111212;border:2px solid #111212;border-radius:10px;padding:10px 18px;
font-weight:800;cursor:pointer;margin:10px 8px 0 0}}
#out{{background:#fffdf4;border:2px solid #111212;border-radius:12px;padding:12px;
height:520px;overflow:auto;white-space:pre-wrap;font-family:ui-monospace,monospace;font-size:12.5px}}
iframe{{width:100%;height:520px;border:2px solid #111212;border-radius:12px;background:#fff}}
footer{{border-top:3px solid #111212;padding:16px 24px 24px;color:#33301f}}
.err{{color:#9c1c1c}}.warn{{color:#8a6d00}}
@media(prefers-reduced-motion:reduce){{
*{{animation:none!important;transition:none!important}}}}
</style></head><body>
<a class="skip-link" href="#main">Skip to main content</a>
<header><h1>Whole <span>playground</span></h1>
<p>Paste a whole product. The compiler refuses fragments and tells you
the exact repair. v{__version__}, local only.</p>
<nav aria-label="Playground sections">
<a href="#source-heading">Source</a>
<a href="#result-heading">Result</a>
</nav></header>
<main id="main" tabindex="-1">
<section aria-labelledby="source-heading">
<h2 id="source-heading"><label for="src">.whole source</label></h2>
<textarea id="src" spellcheck="false">{sample}</textarea>
<div>
<button type="button" data-action="check">Check</button>
<button type="button" data-action="simulate">Simulate</button>
<button type="button" data-action="build">Build preview</button>
</div>
</section>
<section aria-labelledby="result-heading">
<h2 id="result-heading">Result</h2>
<div id="out" role="status" aria-live="polite"
aria-labelledby="result-heading" tabindex="0">Press Check.</div>
<iframe id="preview" title="Generated app preview" sandbox="allow-scripts" hidden></iframe>
</section>
</main>
<footer><p>Whole v{__version__} playground. Local only: your source is
checked on this machine and nothing is published.</p></footer>
<script>
const out=document.getElementById('out'),preview=document.getElementById('preview');
function show(text){{preview.hidden=true;out.hidden=false;out.textContent=text;}}
async function run(action){{
  show('Running '+action+'…');
  try{{
    const res=await fetch('/api/'+action,{{method:'POST',
      headers:{{'Content-Type':'application/json'}},
      body:JSON.stringify({{source:document.getElementById('src').value}})}});
    const data=await res.json();
    if(action==='build'&&data.html){{out.hidden=true;preview.hidden=false;preview.srcdoc=data.html;return;}}
    let lines=[];
    if(data.graph)lines.push('Graph: '+data.graph.nodes+' nodes '+JSON.stringify(data.graph.by_kind));
    lines.push(data.error_count+' error(s), '+data.warning_count+' warning(s)');
    for(const d of data.diagnostics||[]){{
      lines.push('['+d.code+' '+d.severity+'] '+(d.node||'')+' '+d.message);
      lines.push('  impact: '+(d.impact||[]).join('; '));
      lines.push('  repair: '+d.repair);
    }}
    if(data.results)for(const r of data.results)
      lines.push((r.passed?'PASS ':'FAIL ')+r.scenario+' — '+r.detail);
    if(data.message)lines.push(data.message);
    show(lines.join('\\n'));
  }}catch(e){{show('Request failed: '+e);}}
}}
document.querySelectorAll('button[data-action]').forEach(b=>
  b.addEventListener('click',()=>run(b.dataset.action)));
</script></body></html>"""


class PlaygroundServer:
    def __init__(self, host="127.0.0.1", port=0, rate_limit=240,
                 rate_window=60):
        # check/simulate/build are CPU work on caller-supplied source:
        # per-IP rate limit by default (None disables, trusted only).
        self.limiter = (RateLimiter(max_requests=rate_limit,
                                    window_seconds=rate_window)
                        if rate_limit else None)
        outer = self

        class Handler(BaseHTTPRequestHandler):
            server_version = f"WholePlayground/{__version__}"
            protocol_version = "HTTP/1.1"
            timeout = 30  # slow-loris guard

            def log_message(self, *args):
                pass

            def _send(self, status, body, content_type):
                data = body.encode() if isinstance(body, str) else body
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                for name, value in PAGE_HEADERS.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(data)

            def _guard(self):
                if not request_origin_allowed(self.headers, outer.host):
                    self.close_connection = True
                    self._send(403, json.dumps(
                        {"ok": False,
                         "message": "cross-origin or non-local Host refused"}),
                        "application/json")
                    return True
                if outer.limiter is not None:
                    allowed, retry = outer.limiter.allow(
                        self.client_address[0])
                    if not allowed:
                        self._send(429, json.dumps(
                            {"ok": False, "message": "too many requests",
                             "retry_after_seconds": round(retry, 1)}),
                            "application/json")
                        return True
                return False

            def do_GET(self):
                if self._guard():
                    return
                if self.path.split("?")[0] in ("/", "/index.html"):
                    return self._send(200, _page(),
                                      "text/html; charset=utf-8")
                return self._send(404, json.dumps(
                    {"ok": False, "message": "unknown route"}),
                    "application/json")

            def do_POST(self):
                if self._guard():
                    return
                path = self.path.split("?")[0]
                action = path[len("/api/"):] if path.startswith("/api/") \
                    else None
                if action not in ("check", "simulate", "build"):
                    self.close_connection = True
                    return self._send(404, json.dumps(
                        {"ok": False, "message": "unknown route"}),
                        "application/json")
                try:
                    length = parse_content_length(
                        self.headers, MAX_SOURCE + 65536)
                except ValueError as e:
                    self.close_connection = True
                    status = 413 if str(e).startswith("too large") else 400
                    return self._send(status, json.dumps(
                        {"ok": False, "message": "invalid or oversized body"}),
                        "application/json")
                raw = self.rfile.read(length) if length else b""
                try:
                    data = json.loads(raw.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    return self._send(400, json.dumps(
                        {"ok": False, "message": "body is not valid JSON"}),
                        "application/json")
                status, payload = handle_action(
                    action, data.get("source") if isinstance(data, dict)
                    else None)
                return self._send(status, json.dumps(payload, default=str),
                                  "application/json")

        self.host = host
        self._server = ThreadingHTTPServer((host, port), Handler)
        self._thread = None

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


def make_playground_server(host="127.0.0.1", port=0, rate_limit=240,
                           rate_window=60):
    return PlaygroundServer(host=host, port=port, rate_limit=rate_limit,
                            rate_window=rate_window)


def serve_playground(host="127.0.0.1", port=8766):
    server = make_playground_server(host, port).start()
    print(f"Whole playground at {server.url} (Ctrl+C to stop)")
    try:
        server._thread.join()
    except KeyboardInterrupt:
        server.stop()
