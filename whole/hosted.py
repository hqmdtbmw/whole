"""Hosted sync + registry server (v0.4, stdlib only).

Turns the file-based sync (``whole/sync.py``) and local-directory
registry (``whole/registry.py``) into HTTP services a second runtime can
talk to, without any external dependency:

    GET  /health                          -> {ok, node_id, version}
    GET  /sync/vector                     -> {vector, state_hash}
    GET  /sync/events?since=<json vector> -> export envelope (delta)
    POST /sync/events                     -> import envelope, report
    GET  /registry/modules                -> verified module list
    GET  /registry/modules/<name>         -> {manifest, files:{rel: b64}}
    POST /registry/modules                -> publish {manifest, files}
                                             (rc3; see below)

Auth: when ``auth_token`` is set, every route except ``/health``
requires ``Authorization: Bearer <token>`` (constant-time compare).
This is a shared-secret peer gate for local/LAN hosting, not user
identity. Pass ``signing_key=`` to also HMAC-sign sync events and
reject unsigned/forged imports (whole/security.py). Registry
downloads are verified client-side
with the full registry gate before anything is accepted on disk.

Registry publish/abuse limits (rc3): publishing requires a configured
``auth_token`` (an open server is read-only; there is no per-maintainer
identity yet, so any bearer holder can publish -- see
docs/REGISTRY-THREAT-MODEL.md). Publishes run the full registry gate
via ``publish_local`` and are never overwrites. Per-client (IP +
bearer fingerprint) fixed-window limits apply separately to publish
(default 30/min) and registry fetch (default 300/min), on top of the
global per-IP limiter; payload/module/module-count caps apply to
publishes. Errors are structured ``{ok, error, code, message, ...}``
with 429 ``rate_limited`` (+ ``Retry-After``) and 413
``payload_too_large`` / ``module_limit_exceeded``. A name similar to
an existing module is refused 409 ``typosquat_warning`` until the
publisher resends with ``acknowledge_similar: true``.
``registry_signing_key=`` makes the server HMAC-sign accepted
manifests (symmetric: verifiers can forge; not maintainer identity).

Client helpers: ``sync_via_http``, ``registry_list_http``,
``registry_install_http``, ``registry_publish_http``, and the
end-to-end ``signed_registry_demo``. No public registry exists yet.
"""
import base64
import binascii
import hashlib
import json
import math
import os
import re
import shutil
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__
from .registry import (RegistryError, check_rollback, compare_versions,
                       find_module, list_modules, load_module,
                       publish_local, validate_module_name, verify_module)
from .runtime import WholeRuntime
from .security import (SECURE_HEADERS, RateLimiter, constant_time_equals,
                       parse_content_length, request_origin_allowed,
                       safe_join, validate_header)
from .sync import SyncNode

_MAX_BODY = 16 * 1024 * 1024
_MAX_RESPONSE = 64 * 1024 * 1024
_MAX_MODULE_FILES = 64
_MAX_MODULE_BYTES = 32 * 1024 * 1024
#: rc3 publish defaults: a .whole fragment is text; these are generous
#: for real modules and small enough to bound abuse. All configurable
#: per server; rate limits accept None to disable (trusted loopback).
DEFAULT_PUBLISH_RATE_LIMIT = 30
DEFAULT_FETCH_RATE_LIMIT = 300
DEFAULT_REGISTRY_RATE_WINDOW = 60
DEFAULT_REGISTRY_MAX_PAYLOAD_BYTES = 4 * 1024 * 1024
DEFAULT_REGISTRY_MAX_MODULE_BYTES = 2 * 1024 * 1024
DEFAULT_REGISTRY_MAX_MODULES = 1000
_HEADERS = dict(SECURE_HEADERS)
_MODULE_NAME_RE = re.compile(r"^[a-z][a-z0-9-]*$")
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")


class HostedError(Exception):
    """Client-side hosted call failed (status + server message).

    ``code`` is the server's structured error code when it sent one
    (e.g. ``rate_limited``, ``payload_too_large``,
    ``typosquat_warning``, ``rollback_rejected``); ``details`` is the
    full error body. Both default to None for local failures.
    """

    def __init__(self, status, message, code=None, details=None):
        self.status = status
        self.code = code
        self.details = details
        super().__init__(f"hosted request failed ({status}): {message}")


class HostedServer:
    """Threaded HTTP front-end over one SyncNode + a registry dir."""

    def __init__(self, graph, db_path=":memory:", host="127.0.0.1",
                 port=0, auth_token=None, registry_dir=None,
                 node_id=None, require_auth=False, signing_key=None,
                 rate_limit=600, rate_window=60,
                 publish_rate_limit=DEFAULT_PUBLISH_RATE_LIMIT,
                 fetch_rate_limit=DEFAULT_FETCH_RATE_LIMIT,
                 registry_rate_window=DEFAULT_REGISTRY_RATE_WINDOW,
                 registry_max_payload_bytes=(
                     DEFAULT_REGISTRY_MAX_PAYLOAD_BYTES),
                 registry_max_module_bytes=(
                     DEFAULT_REGISTRY_MAX_MODULE_BYTES),
                 registry_max_modules=DEFAULT_REGISTRY_MAX_MODULES,
                 registry_max_files=_MAX_MODULE_FILES,
                 registry_signing_key=None):
        if auth_token is not None and (
                not isinstance(auth_token, str) or not auth_token):
            raise ValueError(
                "auth_token must be a non-empty string or None "
                "(an empty token must not silently mean 'no auth')")
        for label, value in (
                ("publish_rate_limit", publish_rate_limit),
                ("fetch_rate_limit", fetch_rate_limit)):
            if value is not None and (not isinstance(value, int)
                                      or isinstance(value, bool)
                                      or value <= 0):
                raise ValueError(f"{label} must be a positive int or None")
        for label, value in (
                ("registry_rate_window", registry_rate_window),
                ("registry_max_payload_bytes",
                 registry_max_payload_bytes),
                ("registry_max_module_bytes", registry_max_module_bytes),
                ("registry_max_modules", registry_max_modules),
                ("registry_max_files", registry_max_files)):
            if not isinstance(value, int) or isinstance(value, bool) \
                    or value <= 0:
                raise ValueError(f"{label} must be a positive int")
        if isinstance(registry_signing_key, str):
            registry_signing_key = registry_signing_key.encode("utf-8")
        if registry_signing_key is not None and (
                not isinstance(registry_signing_key, (bytes, bytearray))
                or not registry_signing_key):
            raise ValueError(
                "registry_signing_key must be non-empty bytes/str or None")
        self.runtime = WholeRuntime(graph, db_path=db_path,
                                    require_auth=require_auth)
        self.node = SyncNode(self.runtime, node_id=node_id,
                             signing_key=signing_key)
        self.auth_token = auth_token
        self.registry_dir = registry_dir
        self.host = host
        self.registry_max_payload_bytes = registry_max_payload_bytes
        self.registry_max_module_bytes = registry_max_module_bytes
        self.registry_max_modules = registry_max_modules
        self.registry_max_files = registry_max_files
        self.registry_signing_key = (bytes(registry_signing_key)
                                     if registry_signing_key else None)
        # Per-IP fixed window, health included: an unauthenticated
        # flood must not be free. rate_limit=None disables (tests /
        # trusted loopback only).
        self.limiter = (RateLimiter(max_requests=rate_limit,
                                    window_seconds=rate_window)
                        if rate_limit else None)
        # rc3: separate per-client publish/fetch windows. Publishing
        # runs the checker+simulator gate, so its default is far
        # tighter than fetching.
        self.publish_limiter = (
            RateLimiter(max_requests=publish_rate_limit,
                        window_seconds=registry_rate_window)
            if publish_rate_limit else None)
        self.fetch_limiter = (
            RateLimiter(max_requests=fetch_rate_limit,
                        window_seconds=registry_rate_window)
            if fetch_rate_limit else None)
        outer = self

        class Handler(BaseHTTPRequestHandler):
            server_version = f"WholeHosted/{__version__}"
            protocol_version = "HTTP/1.1"
            timeout = 30  # slow-loris: idle sockets do not live forever

            def log_message(self, *args):
                pass

            def _send(self, status, payload, headers=None):
                body = json.dumps(payload, default=str).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                for k, v in _HEADERS.items():
                    self.send_header(k, v)
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def _fail(self, status, message, code=None, headers=None,
                      **extra):
                payload = {"ok": False, "error": status,
                           "message": message}
                if code:
                    payload["code"] = code
                payload.update(extra)
                self._send(status, payload, headers=headers)

            def _rate_limited(self, retry, kind):
                self._fail(
                    429, "too many requests" if kind == "global"
                    else f"too many {kind} requests",
                    code="rate_limited", limit_kind=kind,
                    retry_after_seconds=round(retry, 1),
                    headers={"Retry-After": str(max(1, math.ceil(retry)))})

            def _client_key(self):
                # Per-client = IP + fingerprint of the presented
                # bearer token (never the token itself). With the
                # current single shared token this distinguishes
                # hosts, not maintainers -- stated in the threat
                # model, not dressed up as identity.
                auth = self.headers.get("Authorization", "")
                token = auth[7:].strip() if auth.lower().startswith(
                    "bearer ") else ""
                fingerprint = hashlib.sha256(
                    token.encode()).hexdigest()[:16] if token else "anon"
                return f"{self.client_address[0]}:{fingerprint}"

            def _registry_limit(self, kind):
                """True (already answered 429) if over the limit."""
                limiter = (outer.publish_limiter if kind == "publish"
                           else outer.fetch_limiter)
                if limiter is None:
                    return False
                allowed, retry = limiter.allow(self._client_key())
                if not allowed:
                    self.close_connection = True
                    self._rate_limited(retry, kind)
                    return True
                return False

            def _guard(self):
                """Rate limit + origin/host guard. True = already answered."""
                if not request_origin_allowed(self.headers, outer.host):
                    self.close_connection = True
                    self._fail(403, "cross-origin or non-local Host refused")
                    return True
                if outer.limiter is not None:
                    allowed, retry = outer.limiter.allow(
                        self.client_address[0])
                    if not allowed:
                        self._rate_limited(retry, "global")
                        return True
                return False

            def _authed(self):
                if not outer.auth_token:
                    return True
                auth = self.headers.get("Authorization", "")
                token = auth[7:].strip() if auth.lower().startswith(
                    "bearer ") else ""
                return constant_time_equals(token, outer.auth_token)

            def _read_json(self, max_bytes=_MAX_BODY):
                """(data, None) or (None, (status, message, code))."""
                try:
                    length = parse_content_length(self.headers, max_bytes)
                except ValueError as e:
                    # Body framing is untrusted/unread: do not let the
                    # next request on this connection be parsed from
                    # leftover body bytes (request smuggling shape).
                    self.close_connection = True
                    if str(e).startswith("too large"):
                        return None, (413,
                                      f"payload exceeds {max_bytes} bytes",
                                      "payload_too_large")
                    return None, (400, "invalid body framing",
                                  "invalid_body")
                raw = self.rfile.read(length) if length else b""
                if not raw:
                    return {}, None
                try:
                    data = json.loads(raw.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    return None, (400, "body is not valid JSON",
                                  "invalid_body")
                if not isinstance(data, dict):
                    return None, (400, "body must be a JSON object",
                                  "invalid_body")
                return data, None

            def do_GET(self):
                if self._guard():
                    return
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path.rstrip("/") or "/"
                if path == "/health":
                    from .app_crypto import build_health_payload
                    authed = bool(outer.auth_token) and self._authed()
                    payload = build_health_payload(
                        authed, node_id=outer.node.node_id,
                        version=__version__,
                        state_hash=outer.node.state_hash())
                    payload["ok"] = True
                    return self._send(200, payload)
                if not self._authed():
                    return self._fail(401, "missing or invalid bearer token")
                if path == "/sync/vector":
                    return self._send(200, {
                        "ok": True, "node_id": outer.node.node_id,
                        "vector": outer.node.vector(),
                        "state_hash": outer.node.state_hash()})
                if path == "/sync/events":
                    qs = urllib.parse.parse_qs(parsed.query)
                    since = None
                    if qs.get("since"):
                        try:
                            since = json.loads(qs["since"][0])
                        except ValueError:
                            return self._fail(400, "since must be a JSON vector")
                    return self._send(200, outer.node.export_events(since=since))
                if path == "/registry/modules":
                    if not outer.registry_dir:
                        return self._fail(404, "no registry hosted here")
                    if self._registry_limit("fetch"):
                        return
                    return self._send(200, {
                        "ok": True,
                        "modules": list_modules(outer.registry_dir)})
                if path.startswith("/registry/modules/"):
                    if not outer.registry_dir:
                        return self._fail(404, "no registry hosted here")
                    if self._registry_limit("fetch"):
                        return
                    name = urllib.parse.unquote(
                        path[len("/registry/modules/"):])
                    if not _MODULE_NAME_RE.match(name):
                        return self._fail(400, "invalid module name")
                    _qs = urllib.parse.parse_qs(parsed.query)
                    _ver = (_qs.get("version") or [None])[0]
                    if _ver is not None and not _VERSION_RE.match(_ver):
                        return self._fail(400, "invalid module version")
                    try:
                        module = find_module(outer.registry_dir, name,
                                             version=_ver)
                    except RegistryError:
                        # Do not leak the server-side registry path.
                        return self._fail(404, "module not found")
                    return self._send(200, {
                        "ok": True, "name": module.name,
                        "version": module.version,
                        "manifest": module.manifest,
                        "files": {rel: base64.b64encode(data).decode()
                                  for rel, data in module.files.items()}})
                return self._fail(404, "unknown route")

            def _publish_module(self):
                """POST /registry/modules: gated, capped, never overwrite."""
                if not outer.registry_dir:
                    self.close_connection = True
                    return self._fail(404, "no registry hosted here",
                                      code="no_registry")
                if not outer.auth_token:
                    # Fail closed: an unauthenticated server must not
                    # become a public write endpoint by accident.
                    self.close_connection = True
                    return self._fail(
                        403, "publishing requires a configured bearer "
                             "token on the hosted server",
                        code="publish_disabled")
                if self._registry_limit("publish"):
                    return
                data, err = self._read_json(
                    outer.registry_max_payload_bytes)
                if err:
                    return self._fail(*err)
                manifest = data.get("manifest")
                files = data.get("files")
                if not isinstance(manifest, dict) \
                        or not isinstance(files, dict) or not files:
                    return self._fail(
                        400, "publish body must be {manifest, files} "
                             "with a non-empty files object",
                        code="invalid_publish")
                name = manifest.get("name")
                version = manifest.get("version")
                existing = outer._existing_module_names()
                checked = validate_module_name(name, existing)
                if not checked["ok"]:
                    return self._fail(
                        400, "invalid module name: "
                             + "; ".join(checked["errors"]),
                        code="invalid_name", errors=checked["errors"])
                if not isinstance(version, str) \
                        or not _VERSION_RE.match(version):
                    return self._fail(
                        400, "manifest version must be MAJOR.MINOR.PATCH",
                        code="invalid_version")
                warnings = list(checked["warnings"])
                if warnings and data.get("acknowledge_similar") is not True:
                    return self._fail(
                        409, f"module name {name!r} is similar to an "
                             "existing module; resend with "
                             "acknowledge_similar=true only if this is "
                             "deliberately a distinct module",
                        code="typosquat_warning", warnings=warnings)
                if name not in existing \
                        and len(existing) >= outer.registry_max_modules:
                    return self._fail(
                        413, f"registry module limit reached "
                             f"({outer.registry_max_modules} modules)",
                        code="module_limit_exceeded",
                        limit=outer.registry_max_modules)
                if len(files) > outer.registry_max_files:
                    return self._fail(
                        413, f"module has {len(files)} files, limit is "
                             f"{outer.registry_max_files}",
                        code="payload_too_large",
                        limit=outer.registry_max_files)
                decoded, total = {}, 0
                for rel, b64 in files.items():
                    if (not isinstance(rel, str)
                            or not isinstance(b64, str)
                            or rel != os.path.basename(rel)
                            or rel in ("", ".", "..", "manifest.json")
                            or "/" in rel or "\\" in rel or "\x00" in rel):
                        return self._fail(
                            400, f"unsafe file path in payload: {rel!r}",
                            code="invalid_publish")
                    try:
                        blob = base64.b64decode(b64, validate=True)
                    except (binascii.Error, ValueError):
                        return self._fail(
                            400, f"file {rel!r} is not valid base64",
                            code="invalid_publish")
                    total += len(blob)
                    if total > outer.registry_max_module_bytes:
                        return self._fail(
                            413, "module contents exceed "
                                 f"{outer.registry_max_module_bytes} bytes",
                            code="payload_too_large",
                            limit=outer.registry_max_module_bytes)
                    decoded[rel] = blob
                if "fragment.whole" not in decoded:
                    return self._fail(
                        400, "publish payload has no fragment.whole",
                        code="invalid_publish")
                if manifest.get("signature"):
                    warnings.append({
                        "name": name, "similar_to": None, "distance": None,
                        "reason": "client-supplied signature ignored: "
                                  "the server recomputes hashes/evidence "
                                  "and signs only with its own "
                                  "registry_signing_key"})
                versions = outer._existing_module_versions(name)
                if versions and compare_versions(version, versions[-1]) < 0:
                    warnings.append({
                        "name": name, "similar_to": name, "distance": None,
                        "reason": f"version {version} is below the "
                                  f"highest hosted version "
                                  f"{versions[-1]} (backport?); "
                                  "consumers with a rollback floor "
                                  "will refuse it"})
                os.makedirs(outer.registry_dir, exist_ok=True)
                tmp = tempfile.mkdtemp(prefix=".whole-publish-")
                try:
                    for rel, blob in decoded.items():
                        with open(os.path.join(tmp, rel), "wb") as f:
                            f.write(blob)
                    with open(os.path.join(tmp, "manifest.json"), "w",
                              encoding="utf-8") as f:
                        json.dump(manifest, f)
                    try:
                        final = publish_local(
                            tmp, outer.registry_dir, overwrite=False,
                            signing_key=outer.registry_signing_key)
                    except RegistryError as exc:
                        diag = exc.diagnostic
                        status = 409 if diag["code"] == "R007" else 422
                        return self._fail(
                            status,
                            f"publish refused: {diag['message']}",
                            code="publish_refused",
                            diagnostics=exc.diagnostics)
                finally:
                    shutil.rmtree(tmp, ignore_errors=True)
                if not outer.registry_signing_key:
                    warnings.append({
                        "name": name, "similar_to": None, "distance": None,
                        "reason": "published unsigned: no "
                                  "registry_signing_key configured on "
                                  "the server"})
                return self._send(201, {
                    "ok": True, "name": final["name"],
                    "version": final["version"],
                    "signed": bool(final.get("signature")),
                    "warnings": warnings, "manifest": final})

            def do_POST(self):
                if self._guard():
                    return
                path = urllib.parse.urlparse(self.path).path.rstrip("/") or "/"
                if not self._authed():
                    self.close_connection = True
                    return self._fail(401, "missing or invalid bearer token")
                if path == "/registry/modules":
                    return self._publish_module()
                if path != "/sync/events":
                    self.close_connection = True
                    return self._fail(404, "unknown route")
                data, err = self._read_json()
                if err:
                    return self._fail(*err)
                try:
                    report = outer.node.import_events(data)
                except ValueError:
                    return self._fail(400, "invalid sync envelope")
                return self._send(200, {
                    "ok": True, "report": report,
                    "vector": outer.node.vector(),
                    "state_hash": outer.node.state_hash()})

        self._server = ThreadingHTTPServer((host, port), Handler)
        self._thread = None

    def _existing_module_names(self):
        """Module names present in the hosted registry dir.

        Cheap directory scan (no verification gate): publish abuse
        checks must not themselves become a CPU amplifier. Canonical
        entries are ``<name>``, ``<name>@<version>`` or
        ``<name>.capability.json``.
        """
        names = set()
        if not self.registry_dir or not os.path.isdir(self.registry_dir):
            return names
        for entry in os.listdir(self.registry_dir):
            full = os.path.join(self.registry_dir, entry)
            if os.path.isdir(full) and os.path.isfile(
                    os.path.join(full, "manifest.json")):
                names.add(entry.split("@", 1)[0])
            elif os.path.isfile(full) \
                    and entry.endswith(".capability.json"):
                names.add(entry[:-len(".capability.json")].split("@", 1)[0])
        return names

    def _existing_module_versions(self, name):
        versions = []
        if not self.registry_dir or not os.path.isdir(self.registry_dir):
            return versions
        for entry in os.listdir(self.registry_dir):
            if entry == name or entry.startswith(name + "@"):
                manifest_path = os.path.join(
                    self.registry_dir, entry, "manifest.json")
                version = entry[len(name) + 1:] if "@" in entry else None
                if not version and os.path.isfile(manifest_path) \
                        and os.path.getsize(manifest_path) <= 1024 * 1024:
                    try:
                        with open(manifest_path, encoding="utf-8") as f:
                            version = json.load(f).get("version")
                    except (ValueError, OSError):
                        version = None
                if version and _VERSION_RE.match(str(version)):
                    versions.append(str(version))
        return sorted(set(versions),
                      key=lambda v: tuple(int(p) for p in v.split(".")))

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
        self.node.close()

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()


def make_hosted_server(graph, db_path=":memory:", host="127.0.0.1",
                       port=0, auth_token=None, registry_dir=None,
                       node_id=None, require_auth=False,
                       signing_key=None, rate_limit=600, rate_window=60,
                       **registry_options):
    """Build (not start) a HostedServer; call .start() / use as context.

    ``registry_options`` are the rc3 registry limits/signing options
    of :class:`HostedServer` (publish_rate_limit, fetch_rate_limit,
    registry_rate_window, registry_max_payload_bytes,
    registry_max_module_bytes, registry_max_modules,
    registry_max_files, registry_signing_key); unknown names raise
    TypeError from the constructor, never silently ignored.
    """
    return HostedServer(graph, db_path=db_path, host=host, port=port,
                        auth_token=auth_token, registry_dir=registry_dir,
                        node_id=node_id, require_auth=require_auth,
                        signing_key=signing_key, rate_limit=rate_limit,
                        rate_window=rate_window, **registry_options)


# -- client helpers ------------------------------------------------------

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects: a hosted peer must not bounce the client
    (and its Authorization header) to another origin (SSRF shape)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise HostedError(code, "hosted peer attempted a redirect; refused")


def _validate_base_url(base_url):
    """Only http(s), a real host, no embedded credentials/fragment.

    The caller chooses the peer (LAN/local hosting is the point), so
    private addresses are not blocked; what is blocked is scheme
    smuggling (file:, ftp:, data:), credential-bearing URLs that leak
    into errors/logs, and header-injection through the token.
    """
    if not isinstance(base_url, str):
        raise HostedError(0, "base_url must be a string")
    parsed = urllib.parse.urlparse(base_url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise HostedError(
            0, "base_url must be http(s)://host[:port][/prefix]")
    if parsed.username or parsed.password:
        raise HostedError(0, "base_url must not embed credentials")
    if parsed.fragment:
        raise HostedError(0, "base_url must not carry a fragment")
    return base_url.rstrip("/")


def _request(base_url, path, auth_token=None, payload=None, timeout=10,
             max_payload_bytes=_MAX_BODY):
    base = _validate_base_url(base_url)
    url = base + path
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode()
        if len(data) > max_payload_bytes:
            raise HostedError(413, "payload exceeds hosted body limit",
                              code="payload_too_large")
        headers["Content-Type"] = "application/json"
    if auth_token:
        try:
            validate_header("Authorization", f"Bearer {auth_token}")
        except ValueError:
            raise HostedError(0, "auth_token contains illegal characters") \
                from None
        headers["Authorization"] = f"Bearer {auth_token}"
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method="POST" if data is not None else "GET")
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read(_MAX_RESPONSE + 1)
            if len(raw) > _MAX_RESPONSE:
                raise HostedError(502, "hosted response too large")
            return json.loads(raw.decode("utf-8"))
    except HostedError:
        raise
    except urllib.error.HTTPError as e:
        body = {}
        try:
            parsed = json.loads(e.read(65536).decode("utf-8"))
            if isinstance(parsed, dict):
                body = parsed
        except Exception:
            body = {}
        raise HostedError(e.code, body.get("message") or e.reason,
                          code=body.get("code"),
                          details=body or None) from None
    except urllib.error.URLError as e:
        # Host only, never the full URL (no credential/query leakage).
        host = urllib.parse.urlparse(base).hostname
        raise HostedError(0, f"cannot reach hosted peer {host}: "
                             f"{e.reason}") from None


def sync_via_http(node, base_url, auth_token=None, timeout=10):
    """Bidirectional sync between local ``node`` and a hosted peer.

    Pushes events the peer lacks, pulls events we lack, imports both
    ways. Returns {pushed, pulled, converged, state_hash, peer_state_hash}.
    """
    peer = _request(base_url, "/sync/vector", auth_token, timeout=timeout)
    peer_vector = peer.get("vector") or {}
    # Push first (export taken against peer vector), then pull.
    push_payload = node.export_events(since=peer_vector)
    push = _request(base_url, "/sync/events", auth_token,
                    payload=push_payload, timeout=timeout)
    since = urllib.parse.quote(json.dumps(node.vector()))
    pull_payload = _request(base_url, f"/sync/events?since={since}",
                            auth_token, timeout=timeout)
    pulled = node.import_events(pull_payload)
    peer_after = _request(base_url, "/sync/vector", auth_token,
                          timeout=timeout)
    local_hash = node.state_hash()
    return {
        "pushed": push.get("report"),
        "pulled": pulled,
        "converged": local_hash == peer_after.get("state_hash"),
        "state_hash": local_hash,
        "peer_state_hash": peer_after.get("state_hash"),
        "peer_node_id": peer.get("node_id"),
    }


def registry_list_http(base_url, auth_token=None, timeout=10):
    """List verified modules hosted at ``base_url``."""
    return _request(base_url, "/registry/modules", auth_token,
                    timeout=timeout).get("modules", [])


def registry_publish_http(base_url, source_path, auth_token=None,
                          timeout=10, acknowledge_similar=False,
                          max_payload_bytes=(
                              DEFAULT_REGISTRY_MAX_PAYLOAD_BYTES)):
    """Publish a module directory/bundle to a hosted registry (rc3).

    The server re-runs the full verification gate, recomputes
    hashes/evidence/provenance, refuses overwrites, and signs with
    its own ``registry_signing_key`` when configured. Returns the
    server response ``{ok, name, version, signed, warnings,
    manifest}``. A typosquat-similar name raises HostedError 409
    ``typosquat_warning`` (warnings in ``.details``) unless
    ``acknowledge_similar=True``.
    """
    module = load_module(source_path)
    checked = validate_module_name(module.name)
    if not checked["ok"]:
        raise HostedError(400, "invalid module name: "
                          + "; ".join(checked["errors"]),
                          code="invalid_name")
    payload = {
        "manifest": module.manifest,
        "files": {rel: base64.b64encode(data).decode()
                  for rel, data in sorted(module.files.items())},
        "acknowledge_similar": bool(acknowledge_similar),
    }
    return _request(base_url, "/registry/modules", auth_token,
                    payload=payload, timeout=timeout,
                    max_payload_bytes=max_payload_bytes)


def registry_install_http(base_url, name, dest_dir, auth_token=None,
                          timeout=10, signing_key=None, version=None,
                          min_version=None, pinned_content_hash=None,
                          allow_rollback=False):
    """Download ``name`` from a hosted registry into ``dest_dir``.

    The payload is written to a temp module dir and must pass the full
    registry verification gate (hashes + checker + simulator, plus
    signature when ``signing_key`` is given) before it is moved into
    place; a tampered download is rejected and removed.
    ``version`` pins the exact hosted version; ``min_version`` is a
    rollback floor and ``pinned_content_hash`` pins the provenance
    hash (both checked before anything is written). Installing over
    a newer installed version is refused as a rollback unless
    ``allow_rollback=True`` (it was already refused as a silent swap;
    now it says why). Dependencies are not auto-fetched here --
    verification reports them; whole.evolution.install_from_hosted
    resolves the closure. Returns the installed module directory.
    """
    if not isinstance(name, str) or not _MODULE_NAME_RE.match(name):
        # Also the traversal guard: dest is dest_dir/<name>, so a name
        # like "../../evil" must never reach the filesystem join.
        raise HostedError(400, f"invalid module name: {name!r}",
                          code="invalid_name")
    if version is not None and not _VERSION_RE.match(str(version)):
        raise HostedError(400, f"invalid module version: {version!r}",
                          code="invalid_version")
    path = f"/registry/modules/{urllib.parse.quote(name, safe='')}"
    if version is not None:
        path += f"?version={urllib.parse.quote(str(version), safe='')}"
    payload = _request(base_url, path, auth_token, timeout=timeout)
    if not isinstance(payload, dict):
        raise HostedError(502, "hosted registry returned a bad payload")
    manifest = payload.get("manifest") or {}
    files = payload.get("files") or {}
    if (not isinstance(manifest, dict) or not isinstance(files, dict)
            or manifest.get("name") != name or not files
            or len(files) > _MAX_MODULE_FILES
            or not _VERSION_RE.match(str(manifest.get("version") or ""))):
        raise HostedError(502, f"hosted registry returned a bad payload "
                               f"for {name!r}")
    try:
        check_rollback(
            name, manifest["version"], floor_version=min_version,
            pinned_content_hash=pinned_content_hash,
            candidate_content_hash=(manifest.get("provenance")
                                    or {}).get("content_hash"))
    except RegistryError as exc:
        raise HostedError(409, exc.diagnostic["message"],
                          code="rollback_rejected",
                          details={"diagnostics": exc.diagnostics}) \
            from None
    decoded, total = {}, 0
    for rel, b64 in files.items():
        if (not isinstance(rel, str) or not isinstance(b64, str)
                or rel != os.path.basename(rel)
                or rel in ("", ".", "..", "manifest.json")
                or "/" in rel or "\\" in rel or "\x00" in rel):
            raise HostedError(502, f"unsafe file path in payload: {rel!r}")
        try:
            data = base64.b64decode(b64, validate=True)
        except (binascii.Error, ValueError):
            raise HostedError(502, f"file {rel!r} is not valid base64") \
                from None
        total += len(data)
        if total > _MAX_MODULE_BYTES:
            raise HostedError(502, "downloaded module exceeds size limit")
        decoded[rel] = data
    os.makedirs(dest_dir, exist_ok=True)
    dest = str(safe_join(dest_dir, name))
    if os.path.islink(dest):
        raise HostedError(409, f"{name} install path is a symlink; refusing")
    tmp = tempfile.mkdtemp(prefix=".whole-hosted-", dir=dest_dir)
    try:
        for rel, data in decoded.items():
            with open(os.path.join(tmp, rel), "wb") as f:
                f.write(data)
        with open(os.path.join(tmp, "manifest.json"), "w",
                  encoding="utf-8") as f:
            json.dump(manifest, f, indent=2, sort_keys=True)
            f.write("\n")
        report = verify_module(tmp, registry_dir=dest_dir,
                               signing_key=signing_key)
        if not report["ok"]:
            raise HostedError(
                502, f"downloaded module {name!r} failed verification: "
                + "; ".join(d["message"] for d in report["diagnostics"]),
                code="verification_failed",
                details={"diagnostics": report["diagnostics"]})
        if os.path.isdir(dest):
            existing = load_module(dest)
            same = (existing.manifest == manifest
                    and existing.files == decoded)
            if same:
                shutil.rmtree(tmp)
                return dest
            if not allow_rollback and existing.version \
                    and _VERSION_RE.match(str(existing.version)) \
                    and compare_versions(manifest["version"],
                                         existing.version) < 0:
                raise HostedError(
                    409, f"{name}@{manifest['version']} would roll back "
                         f"installed {name}@{existing.version}; refused",
                    code="rollback_rejected")
            raise HostedError(
                409, f"{name} already installed at {dest} with different "
                     "contents; refusing to swap silently")
        os.rename(tmp, dest)
        return dest
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


# -- signed end-to-end demo (rc3) ----------------------------------------

_DEMO_FRAGMENT = """entity Note {
  fields: [title, status]
  lifecycle: [draft, published, archived]
  invariant: "title is unique among published notes"
  privacy: "visible to Customer only"
}

operation WriteNote {
  actor: Customer
  input: [title]
  effect: "create Note with status draft"
  failure: "DuplicateTitle: open the existing note instead"
  offline: "queue and reconcile on reconnect"
}
"""

_DEMO_HOST = """product DemoHost {
  outcome: "A fresh consumer product using one signed capability."
  targets: [web, agent_mcp]
}

actor Customer

use demo-notes@1.1.0

journey Main {
  steps: [WriteNote]
  empty: "no notes yet: offer the first note"
  error: "failed: keep the work, offer a retry"
  offline: "queue and reconcile on reconnect"
}

design DemoDesign {
  palette: "white ground, ink text, one green accent; bright"
  type: "one grotesque for headlines, one sans for body"
  voice: "direct and exact"
  motion: "fast and physical"
  background: "#FFFFFF"
  ink: "#111111"
  accent: "#1F7A44"
  font: "Inter, system-ui, sans-serif"
}

surface DemoApp {
  journeys: [Main]
  design: DemoDesign
}
"""

_DEMO_PRODUCT = """product DemoRegistryHost {
  outcome: "Host product for the signed registry demo server."
  targets: [web]
}

actor Customer

entity Placeholder {
  fields: [name, status]
  lifecycle: [active, archived]
  invariant: "name is unique"
  privacy: "visible to Customer only"
}

operation AddPlaceholder {
  actor: Customer
  input: [name]
  effect: "create Placeholder with status active"
  failure: "DuplicateName: open the existing placeholder"
  offline: "queue and reconcile on reconnect"
}

journey Main {
  steps: [AddPlaceholder]
  empty: "nothing yet: offer the first placeholder"
  error: "failed: keep the work, offer a retry"
  offline: "queue and reconcile on reconnect"
}

design DemoDesign {
  palette: "white ground, ink text, one green accent; bright"
  type: "one grotesque for headlines, one sans for body"
  voice: "direct and exact"
  motion: "fast and physical"
  background: "#FFFFFF"
  ink: "#111111"
  accent: "#1F7A44"
  font: "Inter, system-ui, sans-serif"
}

surface DemoApp {
  journeys: [Main]
  design: DemoDesign
}
"""


def signed_registry_demo(work_dir=None, signing_key=None,
                         auth_token="demo-token-not-a-real-secret"):
    """Signed module verification, end to end, on localhost only.

    Publishes ``demo-notes`` 1.0.0 then 1.1.0 to a local hosted
    registry that HMAC-signs accepted manifests, installs 1.1.0 into
    a fresh consumer registry verifying signature + provenance +
    SBOM file hashes + the checker/simulator gate, expands it into a
    consumer product, then proves three rejections: wrong signing
    key, rollback to 1.0.0 under a 1.1.0 floor, and a tampered
    server-side fragment. Returns a structured report; ``ok`` is
    True only if every step behaved as claimed. The demo key/token
    defaults are labelled non-secrets; pass real ones to rehearse a
    real deployment shape. ``work_dir`` defaults to a fresh temp dir
    (returned in the report; the caller owns cleanup).
    """
    from .checker import check, errors as checker_errors
    from .parser import parse
    from .registry import expand_use, sbom_report

    if signing_key is None:
        signing_key = b"whole-demo-signing-key-not-a-real-secret"
    elif isinstance(signing_key, str):
        signing_key = signing_key.encode("utf-8")
    work_dir = str(work_dir) if work_dir else tempfile.mkdtemp(
        prefix="whole-signed-demo-")
    os.makedirs(work_dir, exist_ok=True)
    registry_dir = os.path.join(work_dir, "hosted-registry")
    consumer_dir = os.path.join(work_dir, "consumer-registry")
    steps = []

    def step(name, ok, detail):
        steps.append({"step": name, "ok": bool(ok), "detail": detail})
        return ok

    def write_source(version, description):
        src = os.path.join(work_dir, f"src-{version}", "demo-notes")
        os.makedirs(src, exist_ok=True)
        manifest = {
            "schema": "whole-capability/1", "name": "demo-notes",
            "version": version, "description": description,
            "author": "Whole demo", "license": "Apache-2.0",
            "dependencies": [],
            "contracts": {
                "provides": {"entities": ["Note"],
                             "operations": ["WriteNote"]},
                "requires": {"actors": ["Customer"]}},
        }
        with open(os.path.join(src, "manifest.json"), "w",
                  encoding="utf-8") as f:
            json.dump(manifest, f)
        with open(os.path.join(src, "fragment.whole"), "w",
                  encoding="utf-8") as f:
            f.write(_DEMO_FRAGMENT)
        return src

    report = {"ok": False, "work_dir": work_dir, "steps": steps,
              "rejections": {}}
    with make_hosted_server(
            parse(_DEMO_PRODUCT), auth_token=auth_token,
            registry_dir=registry_dir, node_id="signed-demo",
            registry_signing_key=signing_key) as server:
        for version in ("1.0.0", "1.1.0"):
            published = registry_publish_http(
                server.url,
                write_source(version, f"signed demo notes {version}"),
                auth_token=auth_token)
            step(f"publish demo-notes@{version}",
                 published.get("ok") and published.get("signed"),
                 f"signed={published.get('signed')} "
                 f"warnings={published.get('warnings')}")
        installed = registry_install_http(
            server.url, "demo-notes", consumer_dir,
            auth_token=auth_token, signing_key=signing_key,
            version="1.1.0", min_version="1.1.0")
        report["installed_path"] = installed
        sbom = sbom_report(installed, registry_dir=consumer_dir,
                           signing_key=signing_key)
        report["sbom"] = sbom
        step("install 1.1.0 into fresh consumer, verify signature/"
             "provenance/SBOM",
             sbom["verified"] and sbom["files_ok"]
             and sbom["provenance"]["ok"]
             and sbom["signature"]["present"]
             and sbom["signature"]["verified"],
             f"verified={sbom['verified']} files_ok={sbom['files_ok']} "
             f"provenance_ok={sbom['provenance']['ok']} "
             f"signature={sbom['signature']}")
        expanded = expand_use(_DEMO_HOST, consumer_dir)
        diags = check(parse(expanded))
        step("expand installed module into consumer product",
             not checker_errors(diags),
             f"checker errors={len(checker_errors(diags))}")
        probes = [
            ("wrong_key", dict(signing_key=b"wrong-demo-key",
                               version="1.1.0", min_version="1.1.0")),
            ("rollback", dict(signing_key=signing_key,
                              version="1.0.0", min_version="1.1.0")),
        ]
        for label, kwargs in probes:
            try:
                registry_install_http(
                    server.url, "demo-notes",
                    os.path.join(work_dir, f"consumer-{label}"),
                    auth_token=auth_token, **kwargs)
                report["rejections"][label] = None
                step(f"reject {label}", False, "install unexpectedly "
                                               "succeeded")
            except HostedError as exc:
                report["rejections"][label] = {
                    "status": exc.status, "code": exc.code,
                    "message": str(exc)}
                step(f"reject {label}", True,
                     f"status={exc.status} code={exc.code}")
        # Tamper last: it corrupts the hosted copy for later installs.
        hosted_fragment = os.path.join(
            registry_dir, "demo-notes@1.1.0", "fragment.whole")
        with open(hosted_fragment, "a", encoding="utf-8") as f:
            f.write("\n# tampered after signing\n")
        try:
            registry_install_http(
                server.url, "demo-notes",
                os.path.join(work_dir, "consumer-tampered"),
                auth_token=auth_token, signing_key=signing_key,
                version="1.1.0", min_version="1.1.0")
            report["rejections"]["tampered"] = None
            step("reject tampered", False,
                 "install unexpectedly succeeded")
        except HostedError as exc:
            report["rejections"]["tampered"] = {
                "status": exc.status, "code": exc.code,
                "message": str(exc)}
            step("reject tampered", True,
                 f"status={exc.status} code={exc.code}")
    report["ok"] = bool(steps) and all(s["ok"] for s in steps)
    return report
