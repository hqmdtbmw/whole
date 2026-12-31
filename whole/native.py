"""Whole Native generator: one core graph -> installable + native stubs.

Whole Web and Whole Native share one graph. The same operation that
becomes a web UI action, an API route and an MCP tool also becomes a
deep link, an iOS AppIntent stub and an Android AppFunctions-style stub.

Honest scope: this module generates a PWA (installable web app), deep
link maps, Swift/Kotlin *stubs* and per-target packaging checklists.
It does not compile native binaries, sign anything, create store
accounts, or submit to any store. Those steps need each platform's
toolchain, a developer account, fees and review -- the checklists say
exactly which, per target.

PWA assets: by default the PWA index is the single-file inline page
(``generate_native(graph, out)``, unchanged legacy output). With
``external_assets=True`` the page is split via ``whole.assets`` into
``pwa/index.html`` + ``pwa/app.css`` + ``pwa/app.js`` under a strict
CSP (no ``'unsafe-inline'``), the service worker precaches the assets
and its cache name embeds their content hash; if the page cannot be
split safely the inline page is kept and the refusal is reported in
``warnings`` -- never a silently broken strict-CSP page. The web app
manifest is identical in both modes.
"""
import hashlib
import html
import json
import re
from pathlib import Path
from urllib.parse import quote

from .assets import AssetError, precache_list, split_web_app
from .parser import by_kind

__all__ = ["generate_native", "audit_pwa", "audit_operation_stubs",
           "swift_type_for", "kotlin_type_for", "consent_gates"]

_DEFAULTS = {"background": "#EEE2B2", "ink": "#111212", "accent": "#F5C518"}
_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{3,8}$")

# Reserved words that must not be emitted bare as identifiers.
_SWIFT_RESERVED = {
    "associatedtype", "class", "deinit", "enum", "extension", "fileprivate",
    "func", "import", "init", "inout", "internal", "let", "open", "operator",
    "private", "precedencegroup", "protocol", "public", "rethrows", "static",
    "struct", "subscript", "typealias", "var", "break", "case", "continue",
    "default", "defer", "do", "else", "fallthrough", "for", "guard", "if",
    "in", "repeat", "return", "switch", "where", "while", "as", "Any",
    "catch", "false", "is", "nil", "super", "self", "Self", "throw",
    "throws", "true", "try", "Type", "Protocol",
}
_KOTLIN_RESERVED = {
    "as", "break", "class", "continue", "do", "else", "false", "for", "fun",
    "if", "in", "interface", "is", "null", "object", "package", "return",
    "super", "this", "throw", "true", "try", "typealias", "typeof", "val",
    "var", "when", "while", "by", "catch", "constructor", "delegate",
    "dynamic", "field", "file", "finally", "get", "import", "init",
    "param", "property", "receiver", "set", "setparam", "where", "data",
    "sealed", "inner", "out", "reified", "suspend", "tailrec", "value",
}


# ---------------------------------------------------------------- helpers

def _as_list(value):
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v) for v in value]
    return [str(value)]


def _product(graph):
    products = by_kind(graph, "product")
    if not products:
        return "WholeApp", []
    node = products[0]
    return str(node["name"]), _as_list(node["fields"].get("targets"))


_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")


def _product_version(graph):
    """Graph-declared product version, else the scaffold default.

    A product may declare ``version: "1.2.3"``; anything that is not
    semver-shaped falls back to 0.1.0 rather than being copied into
    native configs that would reject it.
    """
    products = by_kind(graph, "product")
    if products:
        raw = str(products[0]["fields"].get("version") or "").strip()
        if _SEMVER_RE.match(raw):
            return raw
    return "0.1.0"


def _tokens(graph):
    designs = by_kind(graph, "design")
    fields = designs[0]["fields"] if designs else {}
    tokens = {}
    for key, default in _DEFAULTS.items():
        raw = fields.get(key) or (fields.get("bg") if key == "background" else None)
        raw = str(raw).strip() if raw else ""
        tokens[key] = raw if _COLOR_RE.match(raw) else default
    tokens["font"] = str(fields.get("font") or "Inter, system-ui, sans-serif")
    return tokens


def _slug(name):
    slug = re.sub(r"[^a-z0-9]+", "-", str(name).lower()).strip("-")
    return slug or "wholeapp"


def _words(name):
    return [w for w in re.split(r"[^A-Za-z0-9]+", str(name)) if w]


def _pascal(name, fallback="Operation"):
    words = _words(name)
    if not words:
        return fallback
    # Preserve inner capitals of a single word (BookHaircut stays as-is).
    ident = "".join(w[0].upper() + w[1:] for w in words)
    if ident[0].isdigit():
        ident = fallback + ident
    return ident


def _camel(name, fallback="value"):
    pascal = _pascal(name, fallback=fallback.capitalize())
    ident = pascal[0].lower() + pascal[1:]
    return ident or fallback


def _unique(ident, seen):
    candidate, n = ident, 2
    while candidate in seen:
        candidate = f"{ident}{n}"
        n += 1
    seen.add(candidate)
    return candidate


def _swift_param(name, seen):
    ident = _camel(name)
    if ident in _SWIFT_RESERVED:
        ident += "Value"
    return _unique(ident, seen)


def _kotlin_param(name, seen):
    ident = _camel(name)
    if ident in _KOTLIN_RESERVED:
        ident += "Value"
    return _unique(ident, seen)


def _swift_string(text):
    out = []
    for ch in str(text):
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif ord(ch) < 0x20:
            out.append("\\u{%x}" % ord(ch))
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def _kotlin_string(text):
    out = []
    for ch in str(text):
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "$":
            out.append("\\$")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif ord(ch) < 0x20:
            out.append("\\u%04x" % ord(ch))
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def _comment_line(text):
    """Flatten arbitrary graph text into one safe comment line."""
    return re.sub(r"\s+", " ", str(text)).replace("*/", "* /").strip()


def _op_inputs(op):
    return _as_list(op["fields"].get("input"))


# ------------------------------------------------------- typed parameters
#
# Whole type -> (Swift type, Kotlin type, note). Entity/actor references
# and untyped inputs become String identifiers: a stub must not invent
# an entity type the app target does not have. Money is Decimal in
# Swift and Long minor units in Kotlin -- never a float. TimeRange is
# the graph's ISO-interval string until the app defines a range type
# AppIntents/AppFunctions can carry.

_TYPE_MAP = {
    "Text": ("String", "String", ""),
    "String": ("String", "String", ""),
    "Money": ("Decimal", "Long", "minor units in Kotlin; never float"),
    "Quantity": ("Int", "Int", ""),
    "Integer": ("Int", "Int", ""),
    "Int": ("Int", "Int", ""),
    "Decimal": ("Double", "Double", ""),
    "Boolean": ("Bool", "Boolean", ""),
    "Bool": ("Bool", "Boolean", ""),
    "Date": ("Date", "LocalDate", ""),
    "DateTime": ("Date", "LocalDateTime", ""),
    "Time": ("Date", "LocalTime", ""),
    "TimeRange": ("String", "String", "Whole TimeRange, ISO interval"),
    "Duration": ("Double", "Long", "seconds"),
    "Email": ("String", "String", ""),
    "Phone": ("String", "String", ""),
    "Url": ("URL", "String", ""),
    "URL": ("URL", "String", ""),
    "Id": ("String", "String", "identifier"),
    "Status": ("String", "String", ""),
    "File": ("IntentFile", "String", "file/URI reference"),
}


def _mapped_type(whole_type, lang):
    """(native type, note) for one Whole type in 'swift'/'kotlin'."""
    raw = str(whole_type or "").strip()
    if not raw:
        return "String", "untyped in graph; identifier/string"
    if raw.lower().startswith("enum["):
        return "String", f"Whole {raw}; validate against declared values"
    m = re.fullmatch(r"[Ll]ist<(.+)>", raw)
    if m:
        inner, note = _mapped_type(m.group(1).strip(), lang)
        return (f"[{inner}]" if lang == "swift" else f"List<{inner}>"), note
    entry = _TYPE_MAP.get(raw)
    if entry:
        return entry[0 if lang == "swift" else 1], entry[2]
    return "String", f"{raw} reference (identifier)"


def swift_type_for(whole_type, optional=False):
    """Swift type for a Whole input type (see _TYPE_MAP)."""
    native, _note = _mapped_type(whole_type, "swift")
    return native + "?" if optional else native


def kotlin_type_for(whole_type, optional=False):
    """Kotlin type for a Whole input type (see _TYPE_MAP)."""
    native, _note = _mapped_type(whole_type, "kotlin")
    return native + "?" if optional else native


def _op_param_specs(op):
    """[(input name, whole type or None, optional)] for an operation."""
    types = op.get("input_types") or {}
    modifiers = op.get("input_modifiers") or {}
    return [(name, types.get(name),
             "optional" in (modifiers.get(name) or []))
            for name in _op_inputs(op)]


def consent_gates(graph):
    """{operation name: [consent node, ...]} from consent nodes.

    An operation is consent-gated when a ``consent`` node lists it in
    ``operations:`` (or the operation itself declares ``consent:``).
    """
    gates = {}
    for node in by_kind(graph, "consent"):
        for op_name in _as_list(node["fields"].get("operations")):
            gates.setdefault(op_name, []).append(node)
    for op in by_kind(graph, "operation"):
        declared = op["fields"].get("consent")
        if declared:
            gates.setdefault(str(op["name"]), []).append(
                {"name": str(declared), "fields": {}})
    return gates


# ------------------------------------------------------------------- PWA

def _fallback_index(product, tokens, operations):
    name = html.escape(product)
    items = "".join(
        f"<li><strong>{html.escape(op['name'])}</strong> — "
        f"{html.escape(str(op['fields'].get('effect', '')))}</li>"
        for op in operations)
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{name} — built with Whole</title>
<style>body{{margin:0;font-family:{tokens['font']};background:{tokens['background']};
color:{tokens['ink']};padding:48px 24px}}h1 span{{background:{tokens['accent']};
padding:0 10px}}</style></head><body>
<h1>{name} <span>app.</span></h1>
<p>Generated by Whole Native as an installable PWA shell.</p>
<h2>Operations</h2><ul>{items}</ul>
</body></html>"""


def _pwa_index(graph, product, tokens, operations):
    page = None
    try:
        from .generator import web_app  # parallel lanes keep this signature
        page = web_app(graph)
    except Exception:
        page = None
    if not isinstance(page, str) or not page.strip():
        page = _fallback_index(product, tokens, operations)

    if "manifest.webmanifest" not in page and 'rel="manifest"' not in page:
        link = ('<link rel="manifest" href="manifest.webmanifest">\n'
                f'<meta name="theme-color" content="{tokens["accent"]}">\n'
                '<link rel="icon" href="icon.svg" type="image/svg+xml">\n')
        if "</head>" in page:
            page = page.replace("</head>", link + "</head>", 1)
        else:
            page = link + page

    if "serviceWorker" not in page:
        script = """<script>
if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("sw.js").catch((err) =>
      console.warn("Whole PWA service worker registration failed:", err));
  });
}
</script>
"""
        if "</body>" in page:
            page = page.replace("</body>", script + "</body>", 1)
        else:
            page = page + script
    return page


def _pwa_manifest(product, tokens, description=""):
    manifest = {
        "name": product,
        "short_name": product[:12],
        "id": ".",
        "start_url": ".",
        "scope": ".",
        "display": "standalone",
        "background_color": tokens["background"],
        "theme_color": tokens["accent"],
        "icons": [
            {"src": "icon.svg", "sizes": "any",
             "type": "image/svg+xml", "purpose": "any"},
            {"src": "icon.svg", "sizes": "any",
             "type": "image/svg+xml", "purpose": "maskable"},
        ],
    }
    if description:
        manifest["description"] = description[:200]
    return json.dumps(manifest, indent=2) + "\n"


def _service_worker(product, asset_names=(), cache_suffix="v1"):
    cache = f"{_slug(product)}-pwa-{cache_suffix}"
    shell = precache_list(
        asset_names,
        extra=("offline.html", "manifest.webmanifest", "icon.svg"))
    shell_js = ",\n".join(f'  "{url}"' for url in shell)
    return f"""// Generated by Whole Native. Cache-first app shell with offline fallback.
// Bump the version in CACHE_NAME whenever the app shell changes
// (external-asset builds embed the asset content hash automatically).
const CACHE_NAME = "{cache}";
const APP_SHELL = [
{shell_js},
];

self.addEventListener("install", (event) => {{
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then((cache) => cache.addAll(APP_SHELL))
      .then(() => self.skipWaiting())
  );
}});

self.addEventListener("activate", (event) => {{
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(
        keys.filter((key) => key !== CACHE_NAME)
            .map((key) => caches.delete(key))))
      .then(() => self.clients.claim())
  );
}});

self.addEventListener("fetch", (event) => {{
  if (event.request.method !== "GET") return;
  event.respondWith(
    caches.match(event.request).then((cached) => {{
      if (cached) return cached;  // cache-first
      return fetch(event.request)
        .then((response) => {{
          const copy = response.clone();
          if (response.ok && new URL(event.request.url).origin === self.location.origin) {{
            caches.open(CACHE_NAME).then((cache) => cache.put(event.request, copy));
          }}
          return response;
        }})
        .catch(() => {{
          if (event.request.mode === "navigate") {{
            // Offline fallback: cached app shell first, then the
            // dedicated offline page if the shell is not cached.
            return caches.match("./index.html")
              .then((shell) => shell || caches.match("./offline.html"));
          }}
          return Response.error();
        }});
    }})
  );
}});
"""


def _icon_svg(product, tokens):
    initial = html.escape((product.strip()[:1] or "W").upper())
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512" role="img" aria-label="{html.escape(product)}">
  <rect width="512" height="512" rx="96" fill="{tokens['background']}"/>
  <rect x="56" y="56" width="400" height="400" rx="80" fill="{tokens['accent']}"/>
  <text x="256" y="256" text-anchor="middle" dominant-baseline="central"
        font-family="Inter, system-ui, sans-serif" font-size="280" font-weight="800"
        fill="{tokens['ink']}">{initial}</text>
</svg>
"""


def _offline_html(product, tokens):
    name = html.escape(product)
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{name} — offline</title>
<style>
body{{margin:0;font-family:{tokens['font']};background:{tokens['background']};
color:{tokens['ink']};padding:48px 24px}}
h1 span{{background:{tokens['accent']};padding:0 10px}}
button{{background:{tokens['accent']};color:{tokens['ink']};border:2px solid {tokens['ink']};
border-radius:10px;padding:12px 20px;font:inherit;font-weight:800;cursor:pointer}}
</style></head><body>
<h1>{name} <span>offline.</span></h1>
<p>You are offline. The app shell is cached on this device; anything that
needs the network will work again when you reconnect. Nothing here claims
your last action was saved on a server.</p>
<button onclick="location.reload()">Try again</button>
</body></html>
"""


# ------------------------------------------------------------- deep links

def _deeplinks(product, operations, journeys, surfaces):
    slug = _slug(product)
    scheme = f"whole://{slug}"

    def entries(nodes, kind):
        result = {}
        for node in nodes:
            segment = quote(str(node["name"]), safe="")
            path = f"/{kind}/{segment}"
            result[str(node["name"])] = {
                "path": path,
                "url": f"{scheme}{path}",
                "https_path": path,
            }
        return result

    return json.dumps({
        "product": product,
        "scheme": scheme,
        "operations": entries(operations, "operations"),
        "journeys": entries(journeys, "journeys"),
        "surfaces": entries(surfaces, "surfaces"),
        "universal_links": {
            "platform": "ios",
            "path_patterns": ["/operations/*", "/journeys/*", "/surfaces/*"],
            "notes": [
                "Not active until the app is built and signed in Xcode with "
                "an Associated Domains entitlement (applinks:<your-domain>).",
                "Host an apple-app-site-association file (no extension, "
                "application/json) at https://<your-domain>/.well-known/ "
                "listing your Apple Team ID + bundle ID and these paths.",
                "Universal links need a real HTTPS domain you control; the "
                "whole:// scheme below is the fallback for local/testing.",
            ],
        },
        "app_links": {
            "platform": "android",
            "path_patterns": ["/operations/*", "/journeys/*", "/surfaces/*"],
            "notes": [
                "Not active until the Android app declares intent filters "
                "with android:autoVerify=\"true\" for your HTTPS domain.",
                "Host https://<your-domain>/.well-known/assetlinks.json "
                "naming the app package and its signing-certificate "
                "SHA-256 fingerprint, or verification fails silently.",
                "The whole:// scheme below works without verification but "
                "any app can claim a custom scheme; prefer verified "
                "HTTPS app links for anything sensitive.",
            ],
        },
        "notes": [
            f"Custom scheme form: {scheme}/operations/<Name>, "
            f"{scheme}/journeys/<Name>, {scheme}/surfaces/<Name>.",
            "Deep links only route; each operation still needs its actor "
            "permission, input validation and failure branch enforced by "
            "the app/API, exactly as declared in the graph.",
        ],
    }, indent=2) + "\n"


# ------------------------------------------------------------ iOS / Swift

def _swift_intents(product, operations, gates=None):
    gates = gates or {}
    lines = [
        "// Generated by Whole Native from the same graph as Whole Web.",
        f"// Product: {_comment_line(product)}",
        "//",
        "// HONEST STATUS: stubs only. This file was NOT compiled here.",
        "// It needs a Mac with Xcode, an Apple Developer account, a bundle",
        "// ID, signing/provisioning, and App Store review before anyone",
        "// can install it. Drop this file into an iOS app target (iOS 16+",
        "// for AppIntents) and wire each TODO to your API. Parameter types",
        "// are mapped from the graph's declared input types (Money is",
        "// Decimal, Quantity/Integer is Int, Date is Date, entity",
        "// references and untyped inputs are String identifiers).",
        "// Consent-gated operations carry wholeConsentGates and must verify",
        "// that consent (actor, limits, revocability) before performing.",
        "",
        "import AppIntents",
        "import Foundation",
        "",
    ]
    seen_types = set()
    struct_names = []
    for op in operations:
        name = str(op["name"])
        fields = op["fields"]
        struct_name = _unique(_pascal(name) + "Intent", seen_types)
        struct_names.append((name, struct_name))
        op_gates = gates.get(name, [])
        effect = str(fields.get("effect") or f"Run {name}")
        description = effect
        if fields.get("failure"):
            description += f" Failure: {fields['failure']}"
        if fields.get("actor"):
            description += f" Actor: {fields['actor']}."
        for gate in op_gates:
            description += (f" Consent-gated by {gate['name']}: verify "
                            "consent before performing.")
        lines += [
            f"/// Operation: {_comment_line(name)}",
            f"/// Effect: {_comment_line(effect)}",
        ]
        if fields.get("failure"):
            lines.append(f"/// Failure: {_comment_line(fields['failure'])}")
        if fields.get("offline"):
            lines.append(f"/// Offline: {_comment_line(fields['offline'])}")
        for gate in op_gates:
            gate_fields = gate.get("fields") or {}
            detail = "; ".join(
                f"{key}: {_comment_line(gate_fields[key])}"
                for key in ("actor", "limits", "revocable")
                if gate_fields.get(key))
            lines.append(f"/// Consent-gated: {_comment_line(gate['name'])}"
                         + (f" ({detail})" if detail else ""))
        gate_list = ", ".join(_swift_string(g["name"]) for g in op_gates)
        lines += [
            f"struct {struct_name}: AppIntent {{",
            f"    static var title: LocalizedStringResource = {_swift_string(name)}",
            f"    static var description = IntentDescription({_swift_string(description)})",
            f"    static let wholeConsentGates: [String] = [{gate_list}]",
            "",
        ]
        seen_params = set()
        for raw, whole_type, optional in _op_param_specs(op):
            param = _swift_param(raw, seen_params)
            native, note = _mapped_type(whole_type, "swift")
            if optional:
                native += "?"
            comment = f"  // {_comment_line(whole_type or 'untyped')}"
            if note:
                comment += f" -- {_comment_line(note)}"
            lines.append(
                f"    @Parameter(title: {_swift_string(raw)}) "
                f"var {param}: {native}{comment}")
        if _op_inputs(op):
            lines.append("")
        lines += [
            "    func perform() async throws -> some IntentResult & ProvidesDialog {",
        ]
        if op_gates:
            names = ", ".join(g["name"] for g in op_gates)
            lines.append(
                f"        // CONSENT GATE: verify { _comment_line(names) } "
                "consent for the actor")
            lines.append(
                "        // (limits + revocability in the graph) and refuse "
                "if it is absent or revoked.")
        lines += [
            f"        // TODO: call the API for this operation, e.g.",
            f"        // POST /operations/{quote(name, safe='')} with the parameters above,",
            "        // enforcing the actor permission and failure branch from the graph.",
            f"        return .result(dialog: {_swift_string('TODO: ' + name + ' is not wired to the API yet.')})",
            "    }",
            "}",
            "",
        ]
    if not operations:
        lines.append("// No operations declared in the graph; nothing to stub.")
    else:
        lines += [
            "// Registers every operation intent as an App Shortcut. Phrases",
            "// are starting points: localise them and test on a real device.",
            "struct WholeAppShortcuts: AppShortcutsProvider {",
            "    static var appShortcuts: [AppShortcut] {",
        ]
        for name, struct_name in struct_names:
            phrase = _swift_string(
                _comment_line(name) + " in \\(.applicationName)")
            # _swift_string escaped the backslash; AppShortcut phrases
            # need the literal interpolation, so undo that one escape.
            phrase = phrase.replace("\\\\(.applicationName)",
                                    "\\(.applicationName)")
            lines += [
                f"        AppShortcut(intent: {struct_name}(),",
                f"                    phrases: [{phrase}],",
                f"                    shortTitle: {_swift_string(name)},",
                '                    systemImageName: "app"),',
            ]
        lines += ["    }", "}"]
    return "\n".join(lines).rstrip() + "\n"


# --------------------------------------------------------- Android/Kotlin

def _kotlin_functions(product, operations, gates=None):
    gates = gates or {}
    package = re.sub(r"[^a-z0-9_]", "_", _slug(product).replace("-", "_"))
    if package[0].isdigit():
        package = "app_" + package
    imports = sorted({
        "java.time." + _mapped_type(whole_type, "kotlin")[0]
        for op in operations
        for _raw, whole_type, _opt in _op_param_specs(op)
        if _mapped_type(whole_type, "kotlin")[0]
        in ("LocalDate", "LocalDateTime", "LocalTime")})
    lines = [
        "// Generated by Whole Native from the same graph as Whole Web.",
        f"// Product: {_comment_line(product)}",
        "//",
        "// HONEST STATUS: stubs only. This file was NOT compiled here.",
        "// It needs Android Studio, a Gradle Android project, a signing",
        "// keystore, a Google Play developer account and Play review",
        "// before anyone can install it. The AppFunctions API surface is",
        "// still evolving: verify the current androidx.appfunctions",
        "// annotations/library version, then annotate each function with",
        "// @AppFunction (or its current equivalent) before wiring in.",
        "// Parameter types are mapped from the graph (Money is Long minor",
        "// units, Quantity/Integer is Int, Date is LocalDate, entity",
        "// references and untyped inputs are String identifiers).",
        "// Consent-gated operations carry @ConsentGated and must verify",
        "// that consent (actor, limits, revocability) before running.",
        "",
        f"package whole.{package}",
        "",
    ]
    lines += [f"import {name}" for name in imports]
    if imports:
        lines.append("")
    lines += [
        "/** Marks an operation that may only run under a declared consent. */",
        "@Target(AnnotationTarget.FUNCTION)",
        "@Retention(AnnotationRetention.RUNTIME)",
        "@Repeatable",
        "annotation class ConsentGated(val consent: String)",
        "",
        "object WholeAppFunctions {",
    ]
    seen_funcs = set()
    for op in operations:
        name = str(op["name"])
        fields = op["fields"]
        func = _camel(name, fallback="operation")
        if func in _KOTLIN_RESERVED:
            func += "Operation"
        func = _unique(func, seen_funcs)
        op_gates = gates.get(name, [])
        effect = str(fields.get("effect") or f"Run {name}")
        lines += [
            "",
            "    /**",
            f"     * Operation: {_comment_line(name)}",
            f"     * Effect: {_comment_line(effect)}",
        ]
        if fields.get("failure"):
            lines.append(f"     * Failure: {_comment_line(fields['failure'])}")
        if fields.get("actor"):
            lines.append(f"     * Actor: {_comment_line(fields['actor'])}")
        if fields.get("offline"):
            lines.append(f"     * Offline: {_comment_line(fields['offline'])}")
        for gate in op_gates:
            gate_fields = gate.get("fields") or {}
            detail = "; ".join(
                f"{key}: {_comment_line(gate_fields[key])}"
                for key in ("actor", "limits", "revocable")
                if gate_fields.get(key))
            lines.append(f"     * Consent-gated: {_comment_line(gate['name'])}"
                         + (f" ({detail})" if detail else ""))
        for raw, whole_type, optional in _op_param_specs(op):
            native, note = _mapped_type(whole_type, "kotlin")
            lines.append(
                f"     * @param {_camel(raw)} Whole "
                f"{_comment_line(whole_type or 'untyped')} -> {native}"
                + (" (optional)" if optional else "")
                + (f"; {_comment_line(note)}" if note else ""))
        lines.append("     */")
        for gate in op_gates:
            lines.append(f"    @ConsentGated({_kotlin_string(gate['name'])})")
        seen_params = set()
        params = []
        for raw, whole_type, optional in _op_param_specs(op):
            native, _note = _mapped_type(whole_type, "kotlin")
            param = _kotlin_param(raw, seen_params)
            params.append(f"{param}: {native}?" + " = null" if optional
                          else f"{param}: {native}")
        lines += [
            f"    suspend fun {func}({', '.join(params)}): String {{",
        ]
        if op_gates:
            names = ", ".join(g["name"] for g in op_gates)
            lines.append(
                f"        // CONSENT GATE: verify {_comment_line(names)} "
                "consent for the actor")
            lines.append(
                "        // (limits + revocability in the graph) and refuse "
                "if it is absent or revoked.")
        lines += [
            f"        // TODO: call the API for this operation, e.g.",
            f"        // POST /operations/{quote(name, safe='')} with the parameters above,",
            "        // enforcing the actor permission and failure branch from the graph.",
            f"        TODO({_kotlin_string('Wire ' + name + ' to the API')})",
            "    }",
        ]
    if not operations:
        lines.append("    // No operations declared in the graph; nothing to stub.")
    lines.append("}")
    return "\n".join(lines) + "\n"


# -------------------------------------------------------------- checklists

def _checklist(product, title, generated, steps):
    lines = [
        f"# {product} — {title} packaging checklist",
        "",
        "Generated by Whole Native. Honest split: what Whole already made,",
        "and what still needs a platform toolchain, a developer account,",
        "signing, fees and store review. Whole did none of the second list.",
        "",
        "## What Whole generated",
        "",
    ]
    lines += [f"- {item}" for item in generated]
    lines += ["", "## What you still need (signing / store / account)", ""]
    lines += [f"{i}. {step}" for i, step in enumerate(steps, 1)]
    lines += [
        "",
        "## Not done by Whole",
        "",
        "- No binary was built, compiled or signed here.",
        "- No developer account was created and no fee was paid.",
        "- Nothing was submitted to any store, and no review was passed.",
        "- Replace placeholder icons with final PNG icon sets at the sizes",
        "  each store asks for; the generated icon.svg is a starting mark.",
        "",
    ]
    return "\n".join(lines)


def _checklists(product, operations, external_assets=False):
    op_names = ", ".join(str(op["name"]) for op in operations) or "(none)"
    pwa = [
        "`pwa/` installable PWA: index.html, "
        + ("app.css + app.js (external assets, strict CSP, precached "
           "by the service worker), " if external_assets else "")
        + "manifest.webmanifest, sw.js "
        "(cache-first shell + offline fallback), icon.svg, offline.html.",
        f"`deeplinks.json` routes for operations: {op_names}.",
    ]
    return {
        "checklists/windows.md": _checklist(
            product, "Windows", pwa + [
                "This checklist; no .exe/.msix was generated.",
            ], [
                "Fastest honest path: host `pwa/` over HTTPS and let users "
                "install it from Edge/Chrome (install prompt / Apps menu). "
                "No store, account or signing needed for that path.",
                "For the Microsoft Store: create a Microsoft Partner Center "
                "developer account (registration fee applies; check the "
                "current price) and reserve the app name.",
                "Package as MSIX with PWABuilder or Visual Studio + the "
                "Windows SDK on a Windows machine; supply PNG icons in the "
                "sizes Partner Center requires.",
                "Signing: Store packages are signed by Microsoft after "
                "certification; sideloaded MSIX needs your own code-signing "
                "certificate, and unsigned installers trip SmartScreen.",
                "Submit in Partner Center with a privacy policy URL, age "
                "ratings and screenshots; pass Microsoft certification/"
                "review before the store listing goes live.",
                "Test install, offline launch and deep links on a clean "
                "Windows 10/11 machine before submitting.",
            ]),
        "checklists/macos.md": _checklist(
            product, "macOS", pwa + [
                "This checklist; no .app/.dmg was generated.",
            ], [
                "Fastest honest path: host `pwa/` over HTTPS; users add it "
                "to the Dock from Safari or install it from Chrome. No "
                "store, account or signing needed for that path.",
                "For a native .app: you need a Mac with Xcode and an Apple "
                "Developer Program account (annual fee, about $99/year; "
                "check the current price). Wrap the web app yourself "
                "(WKWebView/Tauri/Electron) — Whole generated no wrapper.",
                "Signing: sign with a Developer ID (direct distribution) or "
                "Mac App Store certificate, enable the hardened runtime, "
                "and notarize with Apple or Gatekeeper blocks first launch.",
                "Mac App Store path additionally needs App Sandbox "
                "entitlements, privacy labels, screenshots and App Review.",
                "Direct-download path needs a stapled notarization ticket "
                "and an update mechanism you operate yourself.",
                "Test on a clean Mac account: first launch, offline, deep "
                "links, and uninstall.",
            ]),
        "checklists/linux.md": _checklist(
            product, "Linux", pwa + [
                "This checklist; no .deb/.rpm/AppImage/Flatpak/Snap was "
                "generated.",
            ], [
                "Fastest honest path: host `pwa/` over HTTPS; users install "
                "it from Chromium/Chrome. No store, account or signing "
                "needed for that path.",
                "For distro packages, pick your format(s): .deb/.rpm, "
                "AppImage, Flatpak (Flathub) or Snap (Snap Store). Each "
                "needs its own packaging files, a .desktop entry and PNG "
                "icons — none generated here.",
                "Signing: sign packages/repositories with your own GPG key "
                "for .deb/.rpm; Flatpak/Snap builds are signed by their "
                "store infrastructure after review.",
                "Store accounts: Flathub submission is a pull request with "
                "review; Snap Store needs a Snapcraft/Ubuntu One account; "
                "both are free to join but have review queues and rules.",
                "Declare permissions honestly (network, filesystem) in the "
                "Flatpak/Snap manifest; over-broad permissions fail review.",
                "Test install/launch/offline on at least one Debian-family "
                "and one Fedora-family system before announcing.",
            ]),
        "checklists/ios.md": _checklist(
            product, "iOS", pwa + [
                "`ios/AppIntents.swift` stubs, one AppIntent per operation "
                f"({op_names}), each TODO-wired to the API.",
                "`deeplinks.json` universal-link path patterns and notes.",
            ], [
                "You need a Mac with Xcode and an Apple Developer Program "
                "account (annual fee, about $99/year; check current price). "
                "Whole has no Apple account and compiled nothing.",
                "Create the iOS app target yourself (SwiftUI/UIKit), choose "
                "a bundle ID, and drop AppIntents.swift into the target; "
                "replace each TODO with a real API call plus the graph's "
                "actor permission and failure branch.",
                "Signing: enable automatic signing in Xcode with your team; "
                "provisioning profiles and capabilities (Associated "
                "Domains for universal links) come from your account.",
                "Host the apple-app-site-association file on your HTTPS "
                "domain (see deeplinks.json) and verify universal links "
                "on a real device.",
                "Supply the full PNG app-icon set, privacy nutrition labels "
                "and a privacy policy URL; test via TestFlight first.",
                "Submit through App Store Connect and pass App Review; "
                "budget days for review and possible rejection rounds.",
            ]),
        "checklists/android.md": _checklist(
            product, "Android", pwa + [
                "`android/AppFunctions.kt` stubs, one suspend function per "
                f"operation ({op_names}), each TODO-wired to the API.",
                "`deeplinks.json` app-link path patterns and notes.",
            ], [
                "You need Android Studio and a Gradle Android project; "
                "Whole generated no project, APK or AAB and compiled "
                "nothing.",
                "Choose a permanent applicationId/package name, drop "
                "AppFunctions.kt in, verify the current "
                "androidx.appfunctions API, and replace each TODO with a "
                "real API call plus the graph's permission/failure rules.",
                "Signing: create an upload keystore, keep it backed up and "
                "private (losing it can lock you out of updates), and enrol "
                "in Play App Signing.",
                "Store account: Google Play Console developer account "
                "(one-time fee, about $25; check current price), identity "
                "verification, Data safety form and privacy policy URL.",
                "Host /.well-known/assetlinks.json with your signing "
                "certificate fingerprint so app links verify (see "
                "deeplinks.json).",
                "Build a signed release AAB, test on real devices (install, "
                "offline, deep links), then submit and pass Play review.",
            ]),
    }


# ------------------------------------------------------------------- main

def generate_native(graph, out_dir, external_assets=False):
    """Generate Whole Native artifacts for `graph` into `out_dir`.

    Returns {"files": [relative posix paths], "product": name,
             "targets": [...], "external_assets": bool actually used,
             "warnings": [...]}. Files: pwa/ (index, manifest, service
    worker, icon, offline page; plus app.css/app.js when
    `external_assets` splits the page), deeplinks.json,
    ios/AppIntents.swift, android/AppFunctions.kt, checklists/*.md,
    native-manifest.json.

    `external_assets=True` splits the PWA page into index.html +
    app.css + app.js under a strict CSP and precaches the assets in
    sw.js; if the split is refused (whole.assets.AssetError) the
    inline single-file page is kept and the reason lands in
    ``warnings``. Default False keeps the legacy inline output.
    """
    product, targets = _product(graph)
    tokens = _tokens(graph)
    operations = by_kind(graph, "operation")
    journeys = by_kind(graph, "journey")
    surfaces = by_kind(graph, "surface")

    page = _pwa_index(graph, product, tokens, operations)
    warnings = []
    split = None
    if external_assets:
        try:
            split = split_web_app(page)
            warnings.extend(split["warnings"])
        except AssetError as exc:
            warnings.append(
                f"external assets refused ({exc}); PWA kept as the "
                "inline single-file page")
    asset_names = list(split["assets"]) if split else []
    if split:
        # Content-addressed cache name: any asset change busts the
        # cache-first shell automatically, no manual version bump.
        digest = hashlib.sha256()
        for name in asset_names:
            digest.update(name.encode("utf-8"))
            digest.update(split["assets"][name].encode("utf-8"))
        cache_suffix = digest.hexdigest()[:12]
    else:
        cache_suffix = "v1"

    contents = {"pwa/index.html": split["index_html"] if split else page}
    for name in asset_names:
        contents[f"pwa/{name}"] = split["assets"][name]
    contents.update({
        "pwa/manifest.webmanifest": _pwa_manifest(
            product, tokens,
            str((by_kind(graph, "product") or [{}])[0]
                .get("fields", {}).get("outcome") or "")),
        "pwa/sw.js": _service_worker(product, asset_names, cache_suffix),
        "pwa/icon.svg": _icon_svg(product, tokens),
        "pwa/offline.html": _offline_html(product, tokens),
        "deeplinks.json": _deeplinks(product, operations, journeys, surfaces),
        "ios/AppIntents.swift": _swift_intents(
            product, operations, consent_gates(graph)),
        "android/AppFunctions.kt": _kotlin_functions(
            product, operations, consent_gates(graph)),
    })
    contents.update(_checklists(product, operations,
                                external_assets=bool(split)))

    files = list(contents) + ["native-manifest.json"]
    status = {
        "pwa": {
            "status": "generated",
            "detail": "Installable PWA shell (manifest, cache-first "
                      "service worker, offline fallback, icon). Needs "
                      "HTTPS hosting; PNG icons may be required by some "
                      "browsers/stores for install prompts."
                      + (" External assets: app.css/app.js under a "
                         "strict CSP (no 'unsafe-inline'), precached "
                         "by the service worker."
                         if split else ""),
        },
        "ios": {
            "status": "stubs+checklist",
            "detail": "AppIntents.swift stubs + checklists/ios.md. Not "
                      "compiled, signed or submitted; needs Mac/Xcode, "
                      "Apple Developer account, fees and App Review.",
        },
        "android": {
            "status": "stubs+checklist",
            "detail": "AppFunctions.kt stubs + checklists/android.md. "
                      "Not compiled, signed or submitted; needs Android "
                      "Studio, keystore, Play account, fees and review.",
        },
        "windows": {
            "status": "checklist/PWA-install path",
            "detail": "Install the PWA from Edge/Chrome, or follow "
                      "checklists/windows.md for MSIX/Microsoft Store.",
        },
        "macos": {
            "status": "checklist/PWA-install path",
            "detail": "Add the PWA to the Dock, or follow "
                      "checklists/macos.md for signing/notarization.",
        },
        "linux": {
            "status": "checklist/PWA-install path",
            "detail": "Install the PWA from Chromium, or follow "
                      "checklists/linux.md for distro packaging.",
        },
    }
    manifest = {
        "product": product,
        "version": _product_version(graph),
        "targets": targets,
        "operations": [str(op["name"]) for op in operations],
        "journeys": [str(j["name"]) for j in journeys],
        "surfaces": [str(s["name"]) for s in surfaces],
        "files": files,
        "status": status,
        "target_status": status,
        "honest_limits": [
            "PWA is generated; iOS/Android are source stubs, not apps.",
            "Desktop targets are checklists plus the PWA-install path.",
            "Nothing was compiled, signed, submitted or reviewed, and "
            "no developer account or fee was handled here.",
            "Deep links route only; permissions/validation still belong "
            "to the app/API per the graph.",
        ],
    }
    if split:
        manifest["external_assets"] = {
            "assets": split["asset_manifest"],
            "budget": split["budget"],
            "csp": split["csp"],
            "csp_header": {"Content-Security-Policy": split["csp"]},
            "precache": precache_list(
                asset_names,
                extra=("offline.html", "manifest.webmanifest",
                       "icon.svg")),
        }
        manifest["honest_limits"].append(
            "offline.html still carries its own inline style/handler "
            "and no CSP meta; serve the strict CSP header for the app "
            "shell (index.html/app.css/app.js), not blindly for "
            "offline.html, or it will not render as generated.")
    if warnings:
        manifest["warnings"] = warnings
    contents["native-manifest.json"] = json.dumps(manifest, indent=2) + "\n"

    root = Path(out_dir)
    for relative, text in contents.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")

    return {"files": files, "product": product,
            "version": _product_version(graph), "targets": targets,
            "external_assets": bool(split), "warnings": warnings}


# ------------------------------------------------------------------ audits
#
# Programmatic completeness audits (rc3). Each returns
# {"ok": bool, "errors": [...], "warnings": [...], ...details}.
# Errors are structural gaps a generator fix can close; warnings are
# honest gates (placeholder identifiers, unpinned dependencies,
# hosting/signing) that no local generator may paper over.

def _audit_result(errors, warnings, **details):
    result = {"ok": not errors, "errors": errors, "warnings": warnings}
    result.update(details)
    return result


def _read_text(path):
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError:
        return None


def _png_dimensions(path):
    """(width, height) from a PNG IHDR, or None if not a PNG."""
    try:
        data = Path(path).read_bytes()[:24]
    except OSError:
        return None
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n" \
            or data[12:16] != b"IHDR":
        return None
    return (int.from_bytes(data[16:20], "big"),
            int.from_bytes(data[20:24], "big"))


def audit_pwa(out_dir, graph=None):
    """Audit the generated PWA under ``out_dir/pwa`` for installability.

    Checks the web app manifest (name/short_name/id, start_url, scope,
    display, theme/background colours, PNG icons at 192 and 512 plus
    a maskable icon, icon files present with matching dimensions),
    the index page (manifest link, theme-color, service-worker
    registration), and the service worker (install/activate/fetch
    handlers, precache covering every emitted asset except sw.js
    itself, every precache entry present on disk, offline fallback
    to the cached shell and offline.html). With ``graph`` given, the
    manifest name and colours must also match the graph.

    Note: ``generate_native`` alone emits only an SVG icon; the PNG
    192/512 icons are merged into ``pwa/`` by
    ``whole.native_assets.generate_native_assets`` run afterwards on
    the same directory (the CLI order). This audit fails until then,
    which is the honest installability state of the native-only tree.
    """
    root = Path(out_dir) / "pwa"
    errors, warnings, checks = [], [], {}

    def check(name, condition, error):
        checks[name] = bool(condition)
        if not condition:
            errors.append(error)
        return bool(condition)

    manifest_text = _read_text(root / "manifest.webmanifest")
    manifest = {}
    if manifest_text is None:
        errors.append("pwa/manifest.webmanifest is missing")
    else:
        try:
            manifest = json.loads(manifest_text)
        except ValueError as exc:
            errors.append(f"pwa/manifest.webmanifest is not valid JSON: {exc}")
    if not isinstance(manifest, dict):
        errors.append("pwa/manifest.webmanifest is not a JSON object")
        manifest = {}

    check("manifest.name", bool(str(manifest.get("name") or "").strip()),
          "manifest has no name")
    check("manifest.short_name",
          bool(str(manifest.get("short_name") or "").strip()),
          "manifest has no short_name")
    check("manifest.id", bool(manifest.get("id")),
          "manifest has no id (install identity is unstable without it)")
    check("manifest.start_url", bool(manifest.get("start_url")),
          "manifest has no start_url")
    check("manifest.scope", bool(manifest.get("scope")),
          "manifest has no scope")
    check("manifest.display",
          manifest.get("display") in ("standalone", "fullscreen",
                                      "minimal-ui"),
          f"manifest display {manifest.get('display')!r} is not an "
          "installable display mode")
    for key in ("theme_color", "background_color"):
        check(f"manifest.{key}",
              bool(_COLOR_RE.match(str(manifest.get(key) or ""))),
              f"manifest {key} {manifest.get(key)!r} is not a colour")

    icons = manifest.get("icons") if isinstance(
        manifest.get("icons"), list) else []
    icon_report = []
    png_sizes, maskable_sizes = set(), set()
    for icon in icons:
        if not isinstance(icon, dict) or not icon.get("src"):
            errors.append(f"manifest icon entry is malformed: {icon!r}")
            continue
        src = str(icon["src"])
        purposes = str(icon.get("purpose") or "any").split()
        sizes = str(icon.get("sizes") or "")
        entry = {"src": src, "sizes": sizes, "purpose": purposes,
                 "exists": (root / src).is_file(), "dimensions": None}
        if src.startswith(("http://", "https://", "//")):
            errors.append(f"manifest icon {src} is remote; install "
                          "icons must ship with the PWA")
        elif not entry["exists"]:
            errors.append(f"manifest icon {src} does not exist in pwa/")
        if icon.get("type") == "image/png" or src.endswith(".png"):
            dims = _png_dimensions(root / src)
            entry["dimensions"] = list(dims) if dims else None
            if entry["exists"] and dims is None:
                errors.append(f"manifest icon {src} is not a readable PNG")
            if dims:
                if sizes not in ("any", f"{dims[0]}x{dims[1]}"):
                    errors.append(
                        f"manifest icon {src} declares sizes {sizes!r} "
                        f"but the PNG is {dims[0]}x{dims[1]}")
                if dims[0] == dims[1]:
                    if "any" in purposes:
                        png_sizes.add(dims[0])
                    if "maskable" in purposes:
                        maskable_sizes.add(dims[0])
        icon_report.append(entry)
    for required in (192, 512):
        check(f"icons.png_{required}", required in png_sizes,
              f"manifest has no PNG icon at {required}x{required} "
              "(purpose any); run generate_native_assets after "
              "generate_native to merge the generated PNG set")
    if 512 not in maskable_sizes:
        warnings.append("manifest has no 512 maskable PNG icon; "
                        "adaptive-icon cropping may clip the mark")
    checks["icons.maskable_512"] = 512 in maskable_sizes

    if graph is not None:
        product, _targets = _product(graph)
        tokens = _tokens(graph)
        check("graph.name", manifest.get("name") == product,
              f"manifest name {manifest.get('name')!r} != graph "
              f"product {product!r}")
        check("graph.theme_color",
              manifest.get("theme_color") == tokens["accent"],
              "manifest theme_color does not match the design accent")
        check("graph.background_color",
              manifest.get("background_color") == tokens["background"],
              "manifest background_color does not match the design "
              "background")

    index = _read_text(root / "index.html") or ""
    check("index.exists", bool(index), "pwa/index.html is missing")
    check("index.manifest_link",
          'rel="manifest"' in index and "manifest.webmanifest" in index,
          "pwa/index.html does not link manifest.webmanifest")
    check("index.theme_color", 'name="theme-color"' in index,
          "pwa/index.html has no theme-color meta")
    # Registration may live inline (single-file page) or in the split
    # app.js (external-assets page); either registers the same sw.js.
    page_scripts = index + "".join(
        _read_text(path) or "" for path in sorted(root.glob("*.js"))
        if path.name != "sw.js")
    check("index.service_worker",
          "serviceWorker" in page_scripts and "sw.js" in page_scripts,
          "neither pwa/index.html nor its scripts register sw.js")

    sw = _read_text(root / "sw.js") or ""
    check("sw.exists", bool(sw), "pwa/sw.js is missing")
    for handler in ("install", "activate", "fetch"):
        check(f"sw.{handler}_handler",
              f'addEventListener("{handler}"' in sw,
              f"service worker has no {handler} handler")
    check("sw.cache_name",
          bool(re.search(r'CACHE_NAME\s*=\s*"[^"]+"', sw)),
          "service worker has no versioned CACHE_NAME")
    check("sw.offline_fallback",
          "offline.html" in sw and '"navigate"' in sw,
          "service worker has no navigation offline fallback")
    if "skipWaiting" not in sw or "clients.claim" not in sw:
        warnings.append("service worker does not skipWaiting/"
                        "clients.claim; updates wait for all tabs "
                        "to close")

    shell_match = re.search(r"APP_SHELL\s*=\s*\[(.*?)\]", sw, re.S)
    precache = []
    if shell_match:
        precache = re.findall(r'"([^"]+)"', shell_match.group(1))
    check("sw.precache_list", bool(precache),
          "service worker APP_SHELL precache list is missing/empty")
    precached = set()
    for url in precache:
        rel = "index.html" if url in ("./", ".", "/") \
            else url[2:] if url.startswith("./") else url
        precached.add(rel)
        if url.startswith(("http://", "https://", "//")):
            errors.append(f"precache entry {url} is remote")
        elif not (root / rel).is_file():
            errors.append(f"precache entry {url} has no file in pwa/ "
                          "(cache.addAll would fail the install)")
    assets = sorted(
        str(path.relative_to(root)) for path in root.rglob("*")
        if path.is_file() and path.name != "sw.js") if root.is_dir() else []
    missing = [asset for asset in assets if asset not in precached]
    check("sw.precache_covers_assets", not missing,
          "service worker precache does not cover emitted assets: "
          + ", ".join(missing))
    check("sw.precache_offline", "offline.html" in precached,
          "offline.html is not precached, so the offline fallback "
          "itself needs the network")

    warnings.append("install prompts still need HTTPS hosting (or "
                    "localhost); no local audit can grant that")
    return _audit_result(errors, warnings, checks=checks,
                         manifest=manifest, icons=icon_report,
                         precache=precache, assets=assets)


def _expected_stub_names(operations):
    """Generator-identical Swift struct / Kotlin function names."""
    seen_types, seen_funcs, expected = set(), set(), {}
    for op in operations:
        name = str(op["name"])
        struct_name = _unique(_pascal(name) + "Intent", seen_types)
        func = _camel(name, fallback="operation")
        if func in _KOTLIN_RESERVED:
            func += "Operation"
        func = _unique(func, seen_funcs)
        expected[name] = (struct_name, func)
    return expected


def _split_params(text):
    """Split a parameter list on top-level commas (List<X> safe)."""
    parts, depth, current = [], 0, ""
    for ch in text:
        if ch in "<[(":
            depth += 1
        elif ch in ">])":
            depth = max(0, depth - 1)
        if ch == "," and depth == 0:
            parts.append(current)
            current = ""
        else:
            current += ch
    if current.strip():
        parts.append(current)
    return [part.strip() for part in parts if part.strip()]


def audit_operation_stubs(graph, out_dir):
    """Compare graph operations against the emitted Swift/Kotlin stubs.

    Every operation must have exactly one Swift AppIntent struct and
    one Kotlin suspend function, with one typed parameter per graph
    input (type mapped by swift_type_for/kotlin_type_for, optional
    inputs optional), an App Shortcut registration, and consent
    marking (Swift wholeConsentGates / Kotlin @ConsentGated) exactly
    matching the graph's consent nodes. Extra stubs with no graph
    operation are errors too: the stubs must not drift from the graph.
    """
    root = Path(out_dir)
    operations = by_kind(graph, "operation")
    gates = consent_gates(graph)
    expected = _expected_stub_names(operations)
    errors, warnings, report = [], [], {}

    swift = _read_text(root / "ios" / "AppIntents.swift")
    kotlin = _read_text(root / "android" / "AppFunctions.kt")
    if swift is None:
        errors.append("ios/AppIntents.swift is missing")
        swift = ""
    if kotlin is None:
        errors.append("android/AppFunctions.kt is missing")
        kotlin = ""

    swift_structs = dict(re.findall(
        r"struct (\w+): AppIntent \{(.*?)\n\}", swift, re.S))
    kotlin_funcs = {}
    for match in re.finditer(
            r"((?:\s*@ConsentGated\(\"[^\"]*\"\)\n)*)"
            r"\s*suspend fun (\w+)\(([^)]*)\)\s*:\s*String", kotlin):
        annotations = re.findall(r'@ConsentGated\("([^"]*)"\)',
                                 match.group(1))
        kotlin_funcs[match.group(2)] = (annotations, match.group(3))

    for op in operations:
        name = str(op["name"])
        struct_name, func_name = expected[name]
        gate_names = [gate["name"] for gate in gates.get(name, [])]
        entry = {"consent_gated": gate_names,
                 "swift": {"struct": struct_name, "params": {}},
                 "kotlin": {"function": func_name, "params": {}}}
        report[name] = entry

        body = swift_structs.get(struct_name)
        if body is None:
            errors.append(f"{name}: no Swift struct {struct_name}: AppIntent")
        else:
            gate_match = re.search(
                r"wholeConsentGates: \[String\] = \[([^\]]*)\]", body)
            found_gates = re.findall(r'"([^"]*)"',
                                     gate_match.group(1)) \
                if gate_match else None
            entry["swift"]["consent_gates"] = found_gates
            if found_gates != gate_names:
                errors.append(
                    f"{name}: Swift wholeConsentGates {found_gates} != "
                    f"graph consent gates {gate_names}")
            if gate_names and "CONSENT GATE" not in body:
                errors.append(f"{name}: Swift perform() has no consent "
                              "gate check marker")
            seen = set()
            expected_params = {}
            for raw, whole_type, optional in _op_param_specs(op):
                expected_params[_swift_param(raw, seen)] = \
                    swift_type_for(whole_type, optional)
            found_params = dict(re.findall(
                r'@Parameter\(title: "[^"]*"\) var (\w+): '
                r'([A-Za-z0-9_<>\[\]?]+)', body))
            entry["swift"]["params"] = found_params
            if found_params != expected_params:
                errors.append(
                    f"{name}: Swift parameters {found_params} != "
                    f"expected typed parameters {expected_params}")
            if f"AppShortcut(intent: {struct_name}()" not in swift:
                errors.append(f"{name}: no AppShortcut registration "
                              f"for {struct_name}")

        found_func = kotlin_funcs.get(func_name)
        if found_func is None:
            errors.append(f"{name}: no Kotlin suspend fun {func_name}")
        else:
            annotations, params_text = found_func
            entry["kotlin"]["consent_gates"] = annotations
            if annotations != gate_names:
                errors.append(
                    f"{name}: Kotlin @ConsentGated {annotations} != "
                    f"graph consent gates {gate_names}")
            seen = set()
            expected_params = {}
            for raw, whole_type, optional in _op_param_specs(op):
                expected_params[_kotlin_param(raw, seen)] = \
                    kotlin_type_for(whole_type, optional)
            found_params = {}
            for part in _split_params(params_text):
                param_match = re.match(
                    r"(\w+):\s*([A-Za-z0-9_<>\[\]?]+)", part)
                if param_match:
                    found_params[param_match.group(1)] = \
                        param_match.group(2)
            entry["kotlin"]["params"] = found_params
            if found_params != expected_params:
                errors.append(
                    f"{name}: Kotlin parameters {found_params} != "
                    f"expected typed parameters {expected_params}")

    extra_swift = sorted(set(swift_structs)
                         - {pair[0] for pair in expected.values()})
    extra_kotlin = sorted(set(kotlin_funcs)
                          - {pair[1] for pair in expected.values()})
    if extra_swift:
        errors.append("Swift intents with no graph operation: "
                      + ", ".join(extra_swift))
    if extra_kotlin:
        errors.append("Kotlin functions with no graph operation: "
                      + ", ".join(extra_kotlin))
    if operations and "AppShortcutsProvider" not in swift:
        errors.append("Swift stubs have no AppShortcutsProvider")
    if operations and "annotation class ConsentGated" not in kotlin:
        errors.append("Kotlin stubs do not define @ConsentGated")
    warnings.append("stubs are not compiled here; Swift/Kotlin "
                    "toolchains, signing and store review remain gated")
    return _audit_result(errors, warnings, operations=report)
