"""Legacy adapter runtime: actually execute a wrapped legacy system.

Whole v1.0.0-rc2, Lane 2. ``whole.interchange.LegacyAdapter`` is the
rc1 runtime-*shaped* stub: permission/consent/validation checks and an
injected transport, deliberately no socket. This module is the real
HTTP executor for the same adapter spec dict, standard library only:

- Consent and permission are checked **before any HTTP call**; a
  refused call makes no request at all (the tests prove this against
  a local mock server that counts requests).
- Every attempt -- refused, applied, failed, replayed, rolled back --
  appends an audit entry (``runtime.audit_log``, plus an optional
  ``audit_sink`` callable). Audit entries carry a payload *hash* and
  input key names, never input values or secret material.
- Idempotency: a caller-supplied (or generated, for operations
  declared ``idempotent``) key is sent as the ``Idempotency-Key``
  header and remembered in memory. Replaying the same key with the
  same payload returns the recorded outcome with **no second HTTP
  call**; the same key with a different payload is refused as a
  conflict, also with no call.
- Rollback/compensation: when the primary call fails (non-2xx,
  timeout, connection error) and the operation declares a
  ``rollback``/``compensation``, the compensation call is made with
  a derived idempotency key and audited as its own phase. A failed
  rollback is reported, never hidden.

Spec extensions over the rc1 adapter spec (all optional, per
operation)::

    "http": {"method": "POST", "path": "/charge",
             "headers": {"X-Tenant": "acme"}}
    "rollback": {"operation": "RefundCharge"}        # named operation
    # or inline: {"method": "POST", "path": "/refund"}
    "idempotent": True

Defaults: ``POST /operations/<snake_name>`` against
``spec["endpoint"]`` (or the ``base_url`` constructor argument, which
is how tests point at a localhost mock). Auth: ``secret_ref:
"env:NAME"`` is resolved from the environment at call time and sent
as ``Authorization: Bearer`` (or the declared api-key header);
``vault:`` references are refused as not configured -- this runtime
does not pretend to speak to a vault. Plain ``http://`` is accepted
only for localhost/127.0.0.1/::1; anything else must be https.
"""
import hashlib
import json
import os
import re
import threading
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone

from . import interchange as _ix
from . import typed as _typed

__all__ = ["LegacyHttpRuntime", "execute_adapter", "make_http_transport",
           "validate_runtime_spec", "CLI_SNIPPET"]

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}


def _snake(name):
    text = re.sub(r"[^A-Za-z0-9]+", "_", str(name)).strip("_")
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", text)
    text = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", "_", text)
    return re.sub(r"_+", "_", text).lower() or "value"


def _diag(code, severity, message, repair, node=None):
    return {"code": code, "severity": severity, "node": node,
            "line": None, "message": message,
            "impact": ["the legacy call cannot run safely"]
            if severity == "error" else
            ["the legacy call runs with a missing safeguard"],
            "repair": repair}


def _http_config(spec, op):
    http = op.get("http") or {}
    method = str(http.get("method") or op.get("method")
                 or "POST").upper()
    path = http.get("path") or op.get("path") \
        or f"/operations/{_snake(op.get('name', 'operation'))}"
    headers = dict(http.get("headers") or {})
    return method, path, headers


def _rollback_config(spec, op):
    rollback = op.get("rollback") or op.get("compensation")
    if not rollback:
        return None
    if isinstance(rollback, str):
        rollback = {"operation": rollback}
    if not isinstance(rollback, dict):
        return {"invalid": rollback}
    if rollback.get("operation"):
        target = next((o for o in spec.get("operations") or []
                       if o.get("name") == rollback["operation"]), None)
        if target is None:
            return {"invalid": rollback["operation"]}
        method, path, headers = _http_config(spec, target)
        return {"operation": target["name"], "method": method,
                "path": path, "headers": headers, "target": target}
    method = str(rollback.get("method") or "POST").upper()
    path = rollback.get("path")
    if not path:
        return {"invalid": rollback}
    return {"operation": rollback.get("name") or "rollback",
            "method": method, "path": path,
            "headers": dict(rollback.get("headers") or {}),
            "target": None}


def validate_runtime_spec(spec, base_url=None):
    """rc1 adapter validation plus runtime (HTTP/rollback) checks.

    Returns diagnostics: ``ADAPT0xx`` from
    ``interchange.validate_adapter`` plus ``RT0xx`` -- RT001 endpoint
    missing/plain-http-nonlocal, RT002 bad HTTP method/path, RT003
    rollback names an undeclared operation or has no path, RT004
    write operation with no rollback declared (warning: failure then
    has no compensation), RT005 auth secret_ref this runtime cannot
    resolve (warning; calls refuse until wired).
    """
    diagnostics = list(_ix.validate_adapter(spec))
    if not isinstance(spec, dict):
        return diagnostics
    endpoint = base_url or spec.get("endpoint") \
        or spec.get("base_url") or ""
    if not endpoint:
        diagnostics.append(_diag(
            "RT001", "error",
            "adapter spec declares no endpoint/base_url to call",
            "Set spec['endpoint'] (https, or http on localhost)."))
    elif endpoint.startswith("http://"):
        host = re.sub(r"^http://", "", endpoint).split("/")[0] \
            .split(":")[0].strip("[]")
        if host not in _LOCAL_HOSTS:
            diagnostics.append(_diag(
                "RT001", "error",
                f"endpoint {endpoint!r} is plain http to a "
                "non-local host; credentials and payloads would "
                "travel in clear",
                "Use https, or http only against localhost."))
    elif not endpoint.startswith("https://"):
        diagnostics.append(_diag(
            "RT001", "error",
            f"endpoint {endpoint!r} is not an http(s) URL",
            "Use an https:// base URL (http://localhost for local "
            "mocks)."))
    auth = spec.get("auth") or {}
    secret_ref = auth.get("secret_ref") or ""
    if secret_ref and not secret_ref.startswith("env:"):
        diagnostics.append(_diag(
            "RT005", "warning",
            f"auth secret_ref {secret_ref!r} cannot be resolved by "
            "this runtime (only env:NAME is); calls will refuse as "
            "not configured",
            "Resolve vault references in the hosting layer and pass "
            "env:NAME, or wire a reviewed secret provider."))
    for op in spec.get("operations") or []:
        if not isinstance(op, dict) or not op.get("name"):
            continue
        node = f"operation:{op['name']}"
        method, path, _headers = _http_config(spec, op)
        if method not in _METHODS:
            diagnostics.append(_diag(
                "RT002", "error",
                f"operation {op['name']} http method {method!r} is "
                f"not one of {sorted(_METHODS)}",
                "Declare a real HTTP method.", node=node))
        if not str(path).startswith("/"):
            diagnostics.append(_diag(
                "RT002", "error",
                f"operation {op['name']} http path {path!r} must "
                "start with /",
                "Use an absolute path on the legacy service.",
                node=node))
        rollback = _rollback_config(spec, op)
        if rollback and "invalid" in rollback:
            diagnostics.append(_diag(
                "RT003", "error",
                f"operation {op['name']} rollback "
                f"{rollback['invalid']!r} does not name a declared "
                "operation or an inline method/path",
                "Declare the compensation operation, or give "
                "rollback {method, path}.", node=node))
        effect = str(op.get("effect") or "")
        write = not re.match(r"\s*(read|list|get|fetch)\b", effect,
                             re.I)
        if write and rollback is None:
            diagnostics.append(_diag(
                "RT004", "warning",
                f"writing operation {op['name']} declares no "
                "rollback/compensation; a failed call then has no "
                "undo path",
                "Declare rollback {operation: ...} or {method, "
                "path}; make the compensation itself idempotent.",
                node=node))
    return diagnostics


class LegacyHttpRuntime:
    """Execute adapter operations against a real (or mock) HTTP API.

    ``base_url`` overrides ``spec["endpoint"]`` -- tests pass a
    localhost mock; production passes the https endpoint. Raises
    :class:`whole.interchange.InterchangeError` when validation has
    errors, exactly like the rc1 stub.
    """

    def __init__(self, spec, base_url=None, audit_sink=None,
                 opener=None):
        diagnostics = validate_runtime_spec(spec, base_url=base_url)
        errors = [d for d in diagnostics if d["severity"] == "error"]
        if errors:
            raise _ix.InterchangeError(
                "invalid adapter runtime spec: " + "; ".join(
                    f"{d['code']} {d['message']}" for d in errors))
        self.spec = spec
        self.base_url = (base_url or spec.get("endpoint")
                         or spec.get("base_url")).rstrip("/")
        self.diagnostics = diagnostics
        self.audit_log = []
        self.audit_sink = audit_sink
        self._opener = opener or urllib.request.urlopen
        self._operations = {op["name"]: op
                            for op in spec.get("operations") or []}
        self._idempotency = {}   # (operation, key) -> record
        self._seq = 0
        self._lock = threading.RLock()

    # -- audit -------------------------------------------------------
    def _audit(self, operation, actor, outcome, phase="primary",
               detail=None, idempotency_key=None, http_status=None,
               payload=None):
        with self._lock:
            self._seq += 1
            entry = {
                "audit_id": f"legacy-{self._seq}",
                "at": datetime.now(timezone.utc).isoformat(),
                "adapter": self.spec.get("name"),
                "operation": operation, "actor": actor,
                "outcome": outcome, "phase": phase,
                "detail": detail,
                "idempotency_key": idempotency_key,
                "http_status": http_status,
                "input_keys": sorted(payload) if payload else [],
                "payload_hash": hashlib.sha256(json.dumps(
                    payload, sort_keys=True, default=str)
                    .encode()).hexdigest()[:16] if payload else None,
            }
            self.audit_log.append(entry)
        if self.audit_sink is not None:
            self.audit_sink(dict(entry))
        return entry

    # -- HTTP --------------------------------------------------------
    def _auth_headers(self):
        """(headers, error) -- secret values never enter the audit."""
        auth = self.spec.get("auth") or {}
        kind = str(auth.get("type") or "none").lower()
        if kind == "none":
            return {}, None
        secret_ref = auth.get("secret_ref") or ""
        if not secret_ref.startswith("env:"):
            return None, (f"auth secret_ref {secret_ref!r} is not "
                          "resolvable by this runtime (env:NAME only)")
        secret = os.environ.get(secret_ref[4:])
        if not secret:
            return None, (f"environment variable {secret_ref[4:]} "
                          "for the adapter credential is not set")
        if kind == "api_key":
            return {auth.get("header") or "X-Api-Key": secret}, None
        return {"Authorization": f"Bearer {secret}"}, None

    def _http_call(self, method, path, payload, headers,
                   idempotency_key, actor, operation, timeout_ms):
        """One HTTP request. Returns (status, parsed_body, error)."""
        url = self.base_url + path
        body = None
        request_headers = {"Accept": "application/json",
                           "X-Whole-Actor": str(actor),
                           "X-Whole-Operation": str(operation)}
        request_headers.update(headers)
        if idempotency_key:
            request_headers["Idempotency-Key"] = idempotency_key
        if method != "GET":
            body = json.dumps(payload).encode()
            request_headers["Content-Type"] = "application/json"
        elif payload:
            from urllib.parse import urlencode
            url += "?" + urlencode(payload)
        request = urllib.request.Request(
            url, data=body, headers=request_headers, method=method)
        timeout = (timeout_ms or 5000) / 1000.0
        try:
            with self._opener(request, timeout=timeout) as response:
                raw = response.read().decode("utf-8", "replace")
                return response.status, _parse_body(raw), None
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            return exc.code, _parse_body(raw), \
                f"legacy service answered HTTP {exc.code}"
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return None, None, f"legacy call failed: {exc}"

    # -- main entry --------------------------------------------------
    def call(self, operation, actor, inputs=None,
             consent_granted=False, idempotency_key=None):
        """Run one wrapped operation.

        Returns ``{ok, operation, actor, audit_id, idempotency_key,
        idempotent_replay, http_status, result}`` on success, or the
        same shape with ``ok: False`` and ``error {code, message}``
        plus ``rollback`` details when compensation ran. Check order:
        unknown operation -> permission -> consent -> input
        validation -> idempotency replay/conflict -> auth wiring ->
        HTTP -> rollback on failure. Nothing before the HTTP step
        touches the network.
        """
        inputs = dict(inputs or {})
        op = self._operations.get(operation)
        if op is None:
            entry = self._audit(operation, actor, "refused",
                                phase="refusal",
                                detail="unknown operation",
                                payload=inputs)
            return self._refusal(operation, actor, entry,
                                 "unknown_operation",
                                 f"{operation} is not a wrapped "
                                 "operation")
        required_actor = op.get("actor")
        if actor != required_actor:
            entry = self._audit(operation, actor, "refused",
                                phase="refusal",
                                detail="permission denied",
                                payload=inputs)
            return self._refusal(
                operation, actor, entry, "permission_denied",
                f"{actor} may not run {operation}; it belongs to "
                f"{required_actor}")
        money = _ix._is_money(operation, op.get("effect")) \
            or bool(op.get("money"))
        if (money or op.get("consent")) and not consent_granted:
            entry = self._audit(operation, actor, "refused",
                                phase="refusal",
                                detail="consent required; no HTTP "
                                       "call made",
                                payload=inputs)
            return self._refusal(
                operation, actor, entry, "consent_required",
                f"{operation} needs recorded consent before it runs; "
                "no legacy call was made")
        coerced, problem = self._validate_inputs(op, inputs)
        if problem:
            entry = self._audit(operation, actor, "refused",
                                phase="refusal", detail=problem,
                                payload=inputs)
            return self._refusal(operation, actor, entry,
                                 "validation_failed", problem)

        key = idempotency_key
        if key is None and op.get("idempotent"):
            key = uuid.uuid4().hex
        payload_hash = hashlib.sha256(json.dumps(
            coerced, sort_keys=True, default=str).encode()).hexdigest()
        if key:
            with self._lock:
                record = self._idempotency.get((operation, key))
            if record is not None:
                if record["payload_hash"] != payload_hash:
                    entry = self._audit(
                        operation, actor, "refused", phase="refusal",
                        detail="idempotency key reused with a "
                               "different payload; no HTTP call made",
                        idempotency_key=key, payload=coerced)
                    return self._refusal(
                        operation, actor, entry,
                        "idempotency_conflict",
                        f"idempotency key {key!r} was already used "
                        f"for {operation} with a different payload",
                        idempotency_key=key)
                entry = self._audit(
                    operation, actor, "replayed", phase="replay",
                    detail="recorded outcome returned; no HTTP call "
                           "made",
                    idempotency_key=key,
                    http_status=record["result"].get("http_status"),
                    payload=coerced)
                replay = dict(record["result"])
                replay["audit_id"] = entry["audit_id"]
                replay["idempotent_replay"] = True
                return replay

        auth_headers, auth_error = self._auth_headers()
        if auth_error:
            entry = self._audit(operation, actor, "not_configured",
                                phase="refusal", detail=auth_error,
                                idempotency_key=key, payload=coerced)
            return self._refusal(operation, actor, entry,
                                 "transport_not_configured", auth_error,
                                 idempotency_key=key)

        method, path, headers = _http_config(self.spec, op)
        headers = dict(headers, **auth_headers)
        timeout_ms = op.get("timeout_ms", self.spec.get("timeout_ms"))
        status, body, error = self._http_call(
            method, path, coerced, headers, key, actor, operation,
            timeout_ms)
        if error is None and status is not None and 200 <= status < 300:
            entry = self._audit(operation, actor, "applied",
                                detail=f"{method} {path}",
                                idempotency_key=key,
                                http_status=status, payload=coerced)
            result = {"ok": True, "operation": operation,
                      "actor": actor, "audit_id": entry["audit_id"],
                      "idempotency_key": key,
                      "idempotent_replay": False,
                      "http_status": status, "result": body}
            self._remember(operation, key, payload_hash, result)
            return result

        failure_message = str(op.get("failure")
                              or self.spec.get("failure") or error)
        entry = self._audit(operation, actor, "failed",
                            detail=f"{method} {path}: {error}",
                            idempotency_key=key, http_status=status,
                            payload=coerced)
        result = {"ok": False, "operation": operation, "actor": actor,
                  "audit_id": entry["audit_id"],
                  "idempotency_key": key, "idempotent_replay": False,
                  "http_status": status,
                  "error": {"code": "legacy_call_failed",
                            "message": failure_message,
                            "detail": error, "response": body}}
        rollback = self._run_rollback(op, actor, coerced, key,
                                      auth_headers, error)
        if rollback is not None:
            result["rollback"] = rollback
        self._remember(operation, key, payload_hash, result)
        return result

    def _remember(self, operation, key, payload_hash, result):
        if key:
            with self._lock:
                self._idempotency[(operation, key)] = {
                    "payload_hash": payload_hash,
                    "result": dict(result)}

    def _refusal(self, operation, actor, entry, code, message,
                 idempotency_key=None):
        return {"ok": False, "operation": operation, "actor": actor,
                "audit_id": entry["audit_id"],
                "idempotency_key": idempotency_key,
                "idempotent_replay": False, "http_status": None,
                "error": {"code": code, "message": message}}

    def _validate_inputs(self, op, inputs):
        coerced = {}
        for field in _ix._adapter_inputs(op):
            value = inputs.get(field["name"])
            if value in (None, ""):
                if "required" in field["modifiers"]:
                    return None, (f"{op['name']} is missing required "
                                  f"input {field['name']}")
                continue
            ok, value, message = _typed.validate_value(
                field["type"], value)
            if not ok:
                return None, f"{field['name']}: {message}"
            coerced[field["name"]] = value
        return coerced, None

    def _run_rollback(self, op, actor, payload, key, auth_headers,
                      cause):
        config = _rollback_config(self.spec, op)
        if config is None or "invalid" in config:
            return None
        rollback_payload = dict(payload)
        rollback_payload["rollback_of"] = op["name"]
        rollback_payload["rollback_cause"] = str(cause)
        target = config.get("target")
        if target is not None:
            declared = {f["name"]
                        for f in _ix._adapter_inputs(target)}
            if declared:
                rollback_payload = {
                    k: v for k, v in rollback_payload.items()
                    if k in declared or k.startswith("rollback_")}
        rollback_key = f"{key}:rollback" if key else uuid.uuid4().hex
        headers = dict(config["headers"], **auth_headers)
        timeout_ms = (target or op).get(
            "timeout_ms", self.spec.get("timeout_ms"))
        status, body, error = self._http_call(
            config["method"], config["path"], rollback_payload,
            headers, rollback_key, actor, config["operation"],
            timeout_ms)
        applied = error is None and status is not None \
            and 200 <= status < 300
        entry = self._audit(
            config["operation"], actor,
            "rollback_applied" if applied else "rollback_failed",
            phase="rollback",
            detail=f"compensation for {op['name']}: "
                   f"{config['method']} {config['path']}"
                   + ("" if applied else f": {error}"),
            idempotency_key=rollback_key, http_status=status,
            payload=rollback_payload)
        return {"operation": config["operation"], "ok": applied,
                "audit_id": entry["audit_id"],
                "idempotency_key": rollback_key,
                "http_status": status, "result": body,
                "error": None if applied else error}


def _parse_body(raw):
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return {"raw": raw}


def execute_adapter(spec, operation, actor, inputs=None,
                    consent_granted=False, idempotency_key=None,
                    base_url=None):
    """One-shot convenience: build a runtime and run one operation.

    Note the idempotency/audit state lives on the runtime instance,
    so repeated calls that must deduplicate should reuse one
    :class:`LegacyHttpRuntime` instead.
    """
    runtime = LegacyHttpRuntime(spec, base_url=base_url)
    return runtime.call(operation, actor, inputs,
                        consent_granted=consent_granted,
                        idempotency_key=idempotency_key)


def make_http_transport(spec, base_url=None):
    """A transport callable for ``interchange.LegacyAdapter``.

    Bridges the rc1 stub to real HTTP for callers already wired to
    it. Prefer :class:`LegacyHttpRuntime` directly: it adds
    idempotency replay and rollback, which a bare transport cannot.
    The transport raises on non-2xx so the stub's declared failure
    branch fires.
    """
    runtime = LegacyHttpRuntime(spec, base_url=base_url)

    def transport(operation, payload, meta):
        op = runtime._operations[operation]
        method, path, headers = _http_config(spec, op)
        auth_headers, auth_error = runtime._auth_headers()
        if auth_error:
            raise RuntimeError(auth_error)
        status, body, error = runtime._http_call(
            method, path, payload, dict(headers, **auth_headers),
            meta.get("idempotency_key"), meta.get("actor"),
            operation, meta.get("timeout_ms"))
        if error is not None or not (200 <= (status or 0) < 300):
            raise RuntimeError(error or f"HTTP {status}")
        return body

    transport.runtime = runtime
    return transport


CLI_SNIPPET = '''\
# --- coordinator: optional rc2 wiring (Lane 2 does not edit cli.py) ---
#     if args.command == "adapter-run":
#         # whole adapter-run <adapter.json> <Operation> <Actor>
#         #                   [--base-url http://127.0.0.1:PORT]
#         from .legacy_runtime import LegacyHttpRuntime
#         spec = json.load(open(args.file, encoding="utf-8"))
#         runtime = LegacyHttpRuntime(spec, base_url=args.base_url)
#         print(json.dumps(runtime.call(
#             operation, actor, inputs, consent_granted=consent),
#             indent=2))
'''
