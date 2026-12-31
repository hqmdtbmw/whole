"""External-asset lowering for generated Whole web apps (v0.9).

``generator.web_app`` emits one self-contained HTML file with inline
``<style>``/``<script>``, which forces ``'unsafe-inline'`` in its CSP.
This module splits that file into ``index.html`` + ``app.css`` +
``app.js`` (deterministic names, or content-hashed names on request),
rewrites the index to reference them with Subresource Integrity
(``integrity="sha384-..."``), and installs a strict CSP with no
``'unsafe-inline'`` anywhere::

    default-src 'none'; script-src 'self'; style-src 'self';
    img-src 'self' data:; font-src 'self'; connect-src 'self';
    worker-src 'self'; manifest-src 'self'; base-uri 'self';
    form-action 'self'; frame-ancestors 'none'; object-src 'none'

The same policy is returned as an HTTP header value: browsers ignore
``frame-ancestors`` in a ``<meta>`` CSP, so the header form is the
authoritative one when the app is served over HTTP; the meta form is
kept identical so the policy is visible (and enforced for the other
directives) even from a plain static file host.

Honest scope / refusal rules -- splitting must never silently change
semantics, so ambiguous input raises :class:`AssetError` instead of
guessing:

- every inline ``<style>``/executable ``<script>`` block is extracted
  (multiple blocks are concatenated in document order; the ``<link>``
  replaces the first style block and the deferred ``<script src>``
  replaces the first script block);
- a block carrying attributes that change meaning (``media=``,
  ``type="module"``, ``id=``, ``nonce=`` ...) is refused;
- inline event handlers (``on*=``), ``style=`` attributes and
  ``javascript:`` URLs are refused, because the strict CSP would
  silently break them -- fix the markup or stay single-file;
- unclosed/malformed blocks are refused;
- already-external ``<script src>`` tags and non-executable data
  blocks (e.g. ``type="application/json"``) are left in place and
  reported in ``warnings`` (a cross-origin ``src`` will be blocked by
  ``script-src 'self'``; that is the caller's decision to surface).

Everything outside the extracted blocks and the CSP meta is preserved
byte-for-byte (escaping included). Asset bytes are the extracted text
with exactly one trailing newline ensured. Same input -> same bytes:
gzip sizes are measured with ``mtime=0`` and JSON is written sorted.

Zero dependencies, stdlib only, no network.
"""
import base64
import gzip
import hashlib
import html as _html
import json
import re
from pathlib import Path

__all__ = [
    "AssetError",
    "strict_csp",
    "csp_meta_tag",
    "integrity_sha384",
    "sha256_hex",
    "asset_manifest",
    "byte_budget",
    "precache_list",
    "precache_js",
    "split_web_app",
    "write_external_build",
]


class AssetError(ValueError):
    """Refusal: the page cannot be split without changing semantics."""


# ------------------------------------------------------------------ CSP

# Same allowlist shape as app_crypto.build_csp: 'self'/'none', a scheme
# source (restricted per directive), or an https origin. Anything with
# ';', quotes, whitespace, '*', 'unsafe-inline' or 'unsafe-eval' can
# never be smuggled in through the extra-source options.
_CSP_SOURCE_RE = re.compile(
    r"^('self'|'none'|data:|blob:|https://[A-Za-z0-9.-]+(?::\d{1,5})?)$")


def _validate_sources(directive, sources, *, allow_data_blob=False):
    out = []
    for source in sources or ():
        if not isinstance(source, str) or not _CSP_SOURCE_RE.match(source):
            raise AssetError(
                f"invalid CSP source for {directive}: {source!r} "
                "(allowed: 'self', 'none', https://host[:port]"
                + (", data:, blob:" if allow_data_blob else "") + ")")
        if source in ("data:", "blob:") and not allow_data_blob:
            raise AssetError(f"{source} is not allowed in {directive}")
        if source not in out:
            out.append(source)
    return out


def strict_csp(*, connect_src=(), img_src=(), font_src=()):
    """The strict external-asset CSP (header value, no unsafe-inline).

    Extra sources are validated against an allowlist; there is no way
    to add ``'unsafe-inline'``/``'unsafe-eval'``/``*`` through here.
    """
    directives = [
        ("default-src", ["'none'"]),
        ("script-src", ["'self'"]),
        ("style-src", ["'self'"]),
        ("img-src", ["'self'", "data:"] + _validate_sources(
            "img-src", img_src, allow_data_blob=True)),
        ("font-src", ["'self'"] + _validate_sources(
            "font-src", font_src, allow_data_blob=True)),
        ("connect-src", ["'self'"] + _validate_sources(
            "connect-src", connect_src)),
        ("worker-src", ["'self'"]),
        ("manifest-src", ["'self'"]),
        ("base-uri", ["'self'"]),
        ("form-action", ["'self'"]),
        ("frame-ancestors", ["'none'"]),
        ("object-src", ["'none'"]),
    ]
    return "; ".join(f"{name} {' '.join(sources)}"
                     for name, sources in directives)


def csp_meta_tag(policy):
    """``<meta http-equiv="Content-Security-Policy" ...>`` for `policy`."""
    if not isinstance(policy, str) or not policy or \
            any(ord(c) < 32 or ord(c) == 127 for c in policy):
        raise AssetError("policy must be a non-empty header-safe string")
    content = _html.escape(policy, quote=True)
    return f'<meta http-equiv="Content-Security-Policy" content="{content}">'


# ------------------------------------------------------- hashes / sizes

def _as_bytes(data):
    return data.encode("utf-8") if isinstance(data, str) else bytes(data)


def sha256_hex(data):
    return hashlib.sha256(_as_bytes(data)).hexdigest()


def integrity_sha384(data):
    """Subresource Integrity value: ``sha384-<base64>``."""
    digest = hashlib.sha384(_as_bytes(data)).digest()
    return "sha384-" + base64.b64encode(digest).decode("ascii")


def _gzip_len(data):
    # mtime=0: the measurement is deterministic for identical bytes.
    return len(gzip.compress(_as_bytes(data), compresslevel=9, mtime=0))


_CONTENT_TYPES = {
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".webmanifest": "application/manifest+json; charset=utf-8",
    ".svg": "image/svg+xml",
}


def asset_manifest(assets):
    """{filename: {bytes, sha256, integrity, gzip_bytes, content_type}}.

    `assets` maps filename -> text (or bytes). Insertion order is
    preserved; callers pass css before js.
    """
    manifest = {}
    for name, content in (assets or {}).items():
        raw = _as_bytes(content)
        suffix = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
        manifest[name] = {
            "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "integrity": integrity_sha384(raw),
            "gzip_bytes": _gzip_len(raw),
            "content_type": _CONTENT_TYPES.get(
                suffix, "application/octet-stream"),
        }
    return manifest


def byte_budget(index_html, assets):
    """Raw + gzip byte budget for index + assets (html/css/js/total).

    ``total_gzip_bytes`` is the sum of the per-file gzip sizes, i.e.
    what a gzip-serving static host actually transfers, not the gzip
    of the concatenation.
    """
    assets = assets or {}
    css = [c for n, c in assets.items() if n.lower().endswith(".css")]
    js = [c for n, c in assets.items() if n.lower().endswith(".js")]
    other = [c for n, c in assets.items()
             if not n.lower().endswith((".css", ".js"))]

    def total(parts):
        return sum(len(_as_bytes(p)) for p in parts)

    def total_gzip(parts):
        return sum(_gzip_len(p) for p in parts)

    budget = {
        "html_bytes": len(_as_bytes(index_html)),
        "css_bytes": total(css),
        "js_bytes": total(js),
        "html_gzip_bytes": _gzip_len(index_html),
        "css_gzip_bytes": total_gzip(css),
        "js_gzip_bytes": total_gzip(js),
    }
    if other:
        budget["other_bytes"] = total(other)
        budget["other_gzip_bytes"] = total_gzip(other)
    budget["total_bytes"] = (budget["html_bytes"] + budget["css_bytes"]
                             + budget["js_bytes"]
                             + budget.get("other_bytes", 0))
    budget["total_gzip_bytes"] = (
        budget["html_gzip_bytes"] + budget["css_gzip_bytes"]
        + budget["js_gzip_bytes"] + budget.get("other_gzip_bytes", 0))
    return budget


# ------------------------------------------------------------- precache

def _check_relative_name(name, what="asset name"):
    if not isinstance(name, str) or not name or name.startswith("/") \
            or "\\" in name or ":" in name or ".." in name.split("/") \
            or re.search(r"[\s\"'<>]", name):
        raise AssetError(f"unsafe {what}: {name!r}")
    return name


def precache_list(asset_names=(), *, include_index=True, extra=()):
    """Service-worker precache URLs for an external-asset build.

    ``["./", "./index.html", "./app.css", "./app.js", ...]`` --
    deduplicated, order preserved, all same-origin relative.
    """
    urls = []
    if include_index:
        urls += ["./", "./index.html"]
    for name in list(asset_names or ()) + list(extra or ()):
        _check_relative_name(name, "precache entry")
        url = name if name.startswith("./") else "./" + name
        if url not in urls:
            urls.append(url)
    return urls


def precache_js(asset_names=(), *, include_index=True, extra=(),
                const_name="APP_SHELL"):
    """``const APP_SHELL = [...];`` JS for a service worker."""
    if not re.match(r"^[A-Za-z_$][A-Za-z0-9_$]*$", const_name or ""):
        raise AssetError(f"invalid JS const name: {const_name!r}")
    urls = precache_list(asset_names, include_index=include_index,
                         extra=extra)
    return f"const {const_name} = {json.dumps(urls, indent=2)};"


# ---------------------------------------------------------------- split

_STYLE_RE = re.compile(r"<style\b([^>]*)>(.*?)</style\s*>", re.I | re.S)
_SCRIPT_RE = re.compile(r"<script\b([^>]*)>(.*?)</script\s*>", re.I | re.S)
_ATTR_RE = re.compile(
    r"""([A-Za-z][A-Za-z0-9_-]*)(?:\s*=\s*("[^"]*"|'[^']*'|[^\s>]+))?""")
_CSP_META_RE = re.compile(
    r"""<meta\b[^>]*http-equiv\s*=\s*["']Content-Security-Policy["'][^>]*>""",
    re.I)
# Inline handlers / style attributes / javascript: URLs would be
# silently broken by the strict CSP, so their presence is a refusal.
# Scanned only outside extracted blocks; attribute values in generated
# markup are quote-escaped, so escaped text cannot false-positive.
_INLINE_ATTR_RE = re.compile(r"<[^>]*\s(on[A-Za-z]+|style)\s*=", re.I)
_JS_URL_RE = re.compile(r"""<[^>]*\s(?:href|src|action)\s*=\s*["']\s*javascript:""",
                        re.I)
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def _parse_attrs(attr_text):
    attrs = {}
    for match in _ATTR_RE.finditer(attr_text or ""):
        name = match.group(1).lower()
        raw = match.group(2)
        if raw is None:
            value = True
        elif len(raw) >= 2 and raw[0] in "\"'" and raw[-1] == raw[0]:
            value = raw[1:-1]
        else:
            value = raw
        attrs[name] = value
    return attrs


def _check_asset_name(name, suffix):
    if not isinstance(name, str) or not _NAME_RE.match(name) \
            or ".." in name or not name.lower().endswith(suffix):
        raise AssetError(
            f"asset name must be a plain basename ending {suffix}: "
            f"{name!r}")
    return name


def _hashed_name(name, content):
    stem, dot, ext = name.rpartition(".")
    return f"{stem}.{sha256_hex(content)[:12]}{dot}{ext}"


def _ensure_trailing_newline(text):
    return text if text.endswith("\n") else text + "\n"


def split_web_app(page, *, hashed=False, css_name="app.css",
                  js_name="app.js", connect_src=(), img_src=(),
                  font_src=()):
    """Split an inline generated page into index + external assets.

    Returns a dict: ``mode`` ("external"), ``index_html``, ``assets``
    ({filename: text}, css first), ``asset_manifest``, ``budget``
    (plus ``original_bytes``/``original_gzip_bytes`` for comparison),
    ``csp`` (header value), ``csp_header`` ((name, value) tuple),
    ``csp_meta`` (meta tag), ``precache``, ``files`` and ``warnings``.

    With ``hashed=True`` asset names embed the first 12 hex chars of
    their sha256 (``app.<hash>.css``) for immutable caching; the
    default deterministic ``app.css``/``app.js`` names suit service
    workers and simple static hosting. Raises :class:`AssetError` on
    ambiguous input (see module docstring) -- nothing is guessed.
    """
    if not isinstance(page, str) or not page.strip():
        raise AssetError("page must be a non-empty HTML string")
    _check_asset_name(css_name, ".css")
    _check_asset_name(js_name, ".js")
    if css_name == js_name:
        raise AssetError("css_name and js_name must differ")
    policy = strict_csp(connect_src=connect_src, img_src=img_src,
                        font_src=font_src)
    warnings = []

    style_matches = list(_STYLE_RE.finditer(page))
    script_matches = list(_SCRIPT_RE.finditer(page))
    if len(re.findall(r"<style\b", page, re.I)) != len(style_matches):
        raise AssetError("unclosed or malformed <style> block; refusing "
                         "to guess where the CSS ends")
    if len(re.findall(r"<script\b", page, re.I)) != len(script_matches):
        raise AssetError("unclosed or malformed <script> block; "
                         "refusing to guess where the JS ends")

    css_parts, style_spans = [], []
    for match in style_matches:
        attrs = _parse_attrs(match.group(1))
        extra = set(attrs) - {"type"}
        if extra:
            raise AssetError(
                f"<style> with attribute(s) {sorted(extra)} cannot be "
                "externalised without changing semantics (e.g. media=); "
                "refusing")
        if str(attrs.get("type", "text/css")).lower() != "text/css":
            raise AssetError(
                f"<style type={attrs.get('type')!r}> is not CSS; refusing")
        css_parts.append(match.group(2))
        style_spans.append(match.span())

    js_parts, script_spans = [], []
    for match in script_matches:
        attrs = _parse_attrs(match.group(1))
        body = match.group(2)
        if "src" in attrs:
            if body.strip():
                raise AssetError(
                    "<script src=...> with an inline body is ambiguous "
                    "(browsers ignore the body); refusing")
            src = str(attrs["src"])
            if re.match(r"^(?:https?:)?//", src):
                warnings.append(
                    f"cross-origin script {src!r} left in place; "
                    "script-src 'self' will block it")
            continue
        type_value = str(attrs.get("type", "text/javascript")).lower()
        if type_value == "module":
            raise AssetError(
                '<script type="module"> has module scoping/defer '
                "semantics a classic external file would change; "
                "refusing")
        if type_value not in ("text/javascript",
                              "application/javascript"):
            if type_value != "application/ld+json":
                warnings.append(
                    f"non-executable <script type={type_value!r}> data "
                    "block left inline (CSP script-src does not govern it)")
            continue
        extra = set(attrs) - {"type"}
        if extra:
            raise AssetError(
                f"inline <script> with attribute(s) {sorted(extra)} "
                "cannot be externalised without changing semantics; "
                "refusing")
        js_parts.append(body)
        script_spans.append(match.span())

    # Scan what remains (outside extracted blocks) for markup the
    # strict CSP would break.
    removed = sorted(style_spans + script_spans)
    remainder, pos = [], 0
    for start, end in removed:
        remainder.append(page[pos:start])
        pos = end
    remainder.append(page[pos:])
    remainder = "".join(remainder)
    inline_attr = _INLINE_ATTR_RE.search(remainder)
    if inline_attr:
        raise AssetError(
            f"inline {inline_attr.group(1)!r} attribute present; the "
            "strict CSP (no 'unsafe-inline') would silently break it. "
            "Move it into the stylesheet/script or stay single-file")
    if _JS_URL_RE.search(remainder):
        raise AssetError(
            "javascript: URL present; the strict CSP would block it. "
            "Replace it with a real handler or stay single-file")

    assets = {}
    css_file = js_file = None
    if css_parts:
        css_text = _ensure_trailing_newline("\n".join(
            part.rstrip("\n") for part in css_parts))
        css_file = _hashed_name(css_name, css_text) if hashed else css_name
        assets[css_file] = css_text
    if js_parts:
        # ";\n" between blocks guards against ASI merging the last
        # expression of one block with the first token of the next.
        js_text = _ensure_trailing_newline("\n;\n".join(
            part.rstrip("\n") for part in js_parts))
        js_file = _hashed_name(js_name, js_text) if hashed else js_name
        assets[js_file] = js_text
    if not assets:
        warnings.append("no inline <style>/<script> found; index is "
                        "rewritten with the strict CSP only")
    manifest = asset_manifest(assets)

    replacements = []  # (start, end, text)
    for i, (start, end) in enumerate(style_spans):
        replacements.append((start, end,
                             f'<link rel="stylesheet" href="{css_file}" '
                             f'integrity="{manifest[css_file]["integrity"]}">'
                             if i == 0 else ""))
    for i, (start, end) in enumerate(script_spans):
        replacements.append((start, end,
                             f'<script src="{js_file}" defer '
                             f'integrity="{manifest[js_file]["integrity"]}">'
                             "</script>" if i == 0 else ""))

    meta = csp_meta_tag(policy)
    csp_match = _CSP_META_RE.search(page)
    if csp_match:
        replacements.append((csp_match.span()[0], csp_match.span()[1],
                             meta))
    else:
        head = re.search(r"<head\b[^>]*>", page, re.I)
        html_tag = re.search(r"<html\b[^>]*>", page, re.I)
        anchor = head or html_tag
        if anchor:
            replacements.append((anchor.end(), anchor.end(),
                                 "\n" + meta))
        else:
            replacements.append((0, 0, meta + "\n"))
            warnings.append("no <head>/<html> found; CSP meta prepended")

    index_html = page
    for start, end, text in sorted(replacements, reverse=True):
        index_html = index_html[:start] + text + index_html[end:]

    budget = byte_budget(index_html, assets)
    budget["original_bytes"] = len(_as_bytes(page))
    budget["original_gzip_bytes"] = _gzip_len(page)
    return {
        "mode": "external",
        "index_html": index_html,
        "assets": assets,
        "asset_manifest": manifest,
        "budget": budget,
        "csp": policy,
        "csp_header": ("Content-Security-Policy", policy),
        "csp_meta": meta,
        "precache": precache_list(list(assets)),
        "files": ["index.html"] + list(assets),
        "warnings": warnings,
    }


# ---------------------------------------------------------------- write

def _existing_csp(page):
    match = _CSP_META_RE.search(page)
    if not match:
        return None
    content = re.search(r"""content\s*=\s*["']([^"']*)["']""",
                        match.group(0), re.I)
    return _html.unescape(content.group(1)) if content else None


def _remove_stale(out, keep):
    """Delete files a previous asset-manifest.json recorded that this
    build no longer produces (e.g. app.css after --single-file).
    Basenames only, confined to `out`; anything else is left alone."""
    previous = out / "asset-manifest.json"
    if not previous.is_file():
        return []
    try:
        recorded = json.loads(previous.read_text(encoding="utf-8"))
        names = recorded.get("files") or []
    except (OSError, ValueError, AttributeError):
        return []
    removed = []
    for name in names:
        if not isinstance(name, str) or name in keep \
                or name != Path(name).name or name in ("", ".", ".."):
            continue
        stale = out / name
        if stale.is_file():
            stale.unlink()
            removed.append(name)
    return removed


def write_external_build(graph_or_html, out_dir, manifests=None,
                         graph=None, *, single_file=False, hashed=False,
                         css_name="app.css", js_name="app.js",
                         connect_src=(), img_src=(), font_src=()):
    """Write a web build directory: index + assets + JSON sidecars.

    `graph_or_html` is a graph dict (``{"nodes": [...]}``; the page is
    lowered with ``generator.web_app`` and `manifests`/`graph` default
    to ``generator.manifests(graph)`` / the graph itself) or an HTML
    string (then `manifests` and `graph` are optional dicts written
    as ``manifests.json``/``graph.json`` when given).

    External mode (default) writes ``index.html``, ``app.css``,
    ``app.js`` and ``asset-manifest.json`` (mode, CSP + header, asset
    hashes/integrity, byte budget, precache list, warnings).
    ``single_file=True`` is the passthrough opt-out: the page is
    written byte-for-byte unchanged, no assets are emitted, and the
    asset manifest honestly records the inline CSP it kept.

    Returns a JSON-safe summary dict. Raises :class:`AssetError` for
    ambiguous pages (external mode) or a non-graph dict.
    """
    if isinstance(graph_or_html, dict):
        if not isinstance(graph_or_html.get("nodes"), list):
            raise AssetError(
                "graph dict must have a 'nodes' list; pass HTML text "
                "or a parsed Whole graph")
        from .generator import web_app, manifests as _manifests
        graph = graph_or_html if graph is None else graph
        page = web_app(graph_or_html)
        if manifests is None:
            manifests = _manifests(graph_or_html)
    elif isinstance(graph_or_html, str):
        page = graph_or_html
    else:
        raise AssetError("graph_or_html must be a graph dict or HTML str")

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    if single_file:
        result = {
            "mode": "single-file",
            "index_html": page,
            "assets": {},
            "asset_manifest": {},
            "budget": byte_budget(page, {}),
            "csp": _existing_csp(page),
            "precache": precache_list(()),
            "files": ["index.html"],
            "warnings": ["single-file mode: inline <style>/<script> "
                         "and its CSP are left unchanged"],
        }
        result["budget"]["original_bytes"] = len(_as_bytes(page))
        result["budget"]["original_gzip_bytes"] = _gzip_len(page)
    else:
        result = split_web_app(page, hashed=hashed, css_name=css_name,
                               js_name=js_name, connect_src=connect_src,
                               img_src=img_src, font_src=font_src)

    contents = {"index.html": result["index_html"]}
    contents.update(result["assets"])
    if graph is not None:
        from .generator import seo_files
        contents.update(seo_files(graph))
    if manifests is not None:
        contents["manifests.json"] = json.dumps(manifests, indent=2) + "\n"
    if graph is not None:
        contents["graph.json"] = json.dumps(graph, indent=2) + "\n"

    files = list(contents) + ["asset-manifest.json"]
    summary = {
        "mode": result["mode"],
        "out_dir": str(out),
        "files": files,
        "assets": result["asset_manifest"],
        "budget": result["budget"],
        "csp": result["csp"],
        "csp_header": ({"Content-Security-Policy": result["csp"]}
                       if result["csp"] else None),
        "precache": result["precache"],
        "warnings": result["warnings"],
    }
    contents["asset-manifest.json"] = json.dumps(
        {k: v for k, v in summary.items() if k != "out_dir"},
        indent=2, sort_keys=True) + "\n"

    removed = _remove_stale(out, keep=set(contents))
    for name, text in contents.items():
        (out / name).write_text(text, encoding="utf-8", newline="\n")
    if removed:
        summary["removed_stale"] = removed
    return summary
