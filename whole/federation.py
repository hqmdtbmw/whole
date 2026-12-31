"""Cross-product federation through registry contracts (v0.8 lane 2).

Stdlib only, local only. One Whole product calls an operation owned
by another product *only* through a declared contract: product,
operation, typed inputs, typed outputs, and whether consent is
required. The contract is the whole agreement -- unknown input fields
are refused, mistyped values are refused, undeclared output fields
are refused, and a callee failure surfaces as a structured error
that never carries the callee's internals (no exception text, no
stack, no record dumps) across the boundary.

Pieces
------
- Contract declaration: :func:`parse_contract` accepts a dict, a
  ``key: value`` text declaration, or a :class:`FederationContract`;
  :func:`contracts_from_graph` derives contracts from a parsed
  ``.whole`` graph; :func:`contracts_from_registry_manifest` binds
  declarations to a registry manifest's ``contracts.provides``
  (an operation the module does not provide is a contract mismatch,
  never a silent call). :class:`ContractRegistry` holds the set a
  caller may use.
- Typed validation: :func:`validate_inputs` / :func:`validate_outputs`
  against Whole types (Text, Money = non-negative integer minor
  units, Quantity, Integer, Decimal, Boolean, Date, Time, TimeRange,
  Duration, Email, Phone, Url, Id, Status, DateTime, ``List<T>``,
  Any). ``bool`` is never an integer; unknown fields are refused by
  name; missing required fields are refused by name. Values are
  never echoed into errors.
- Consent: a contract with ``consent_required`` needs a mandate.
  Either a built-in mandate dict (actor/person, product, operations,
  amount cap in minor units, currency, expiry, revocation --
  :func:`check_consent_mandate`) or a coordinator hook
  ``consent_hook(context) -> bool | {"ok": bool}`` (e.g. backed by
  ``whole/payments.py`` mandates or runtime consent grants). The
  caller checks before transport; the endpoint checks again on
  arrival. No mandate and no hook = ``consent_denied``, fail closed.
- Audit: :class:`AuditLog` entries for *both* sides -- the caller
  logs every attempt (including local validation/consent refusals),
  the endpoint logs every arrival. Entries carry ids, actor, tenant,
  outcome and field *names* only, never values.
- Transports: :class:`InProcessTransport` to a duck-typed callee --
  an object with ``execute_operation(name, inputs, actor)``, a
  :class:`FederationEndpoint`, or a plain callable
  ``fn(name, inputs, actor)`` / ``fn(request)``.
  :class:`HttpTransport` (urllib, no redirects, size-capped,
  credential-free URLs only) to :func:`make_federation_server`, a
  stdlib HTTP front-end over an endpoint (``POST /federation/call``,
  ``GET /federation/contracts``, ``GET /health``), bearer-token
  gated when configured.

Call shape: ``FederationCaller.call`` never raises for domain
failures; it returns ``{"ok": True, "call_id", "product",
"operation", "outputs", "audit": {...}}`` or ``{"ok": False,
"call_id", "error": {"code", "message", ...}}`` with codes
``contract_unknown``, ``contract_mismatch``, ``validation_failed``,
``consent_denied``, ``callee_failure``, ``transport_failure``.
Contract *declaration* errors raise :class:`FederationError` at
parse/register time -- a broken contract is a build error, not a
runtime surprise.

Coordinator integration points
------------------------------
1. Runtime: wrap a ``WholeRuntime`` as a callee with
   :func:`runtime_endpoint(runtime, contracts, actor_map=...)` or
   hand ``FederationEndpoint`` a handler that calls
   ``runtime.execute``; expose ``make_federation_server`` beside the
   hosted server, or mount ``endpoint.handle(request)`` on a route.
   Map the federation ``actor`` (a person/tenant-scoped identity
   from ``whole/tenancy.py``) to the runtime actor role explicitly
   -- never trust a caller-supplied role name as authority.
2. Registry: publish federation contracts beside the module manifest
   (``contracts.federation: [declaration, ...]``) and load them with
   :func:`contracts_from_registry_manifest` after the normal
   registry verification gate; the gate proves the module, this
   module proves each call matches the declaration.
3. CLI: ``whole federate <product> <operation> --inputs '{...}'``
   is a thin wrapper over :class:`FederationCaller` +
   :class:`HttpTransport`.

Honest limits
-------------
- No service discovery, load balancing, retries or circuit breaking:
  one caller, one transport, one attempt (idempotency keys are
  passed through for the callee/runtime to honour). HTTP is
  bearer-token peer auth for local/LAN hosting, like
  ``whole/hosted.py`` -- not mTLS or public-internet identity.
- ``Any`` inputs/outputs are JSON-shape-checked only; a contract
  that declares ``Any`` has opted out of type safety for that field.
- Consent hooks are coordinator code: this module enforces that a
  check *happens* and fails closed, it cannot prove the hook's own
  mandate store is correct.
"""
import copy
import hashlib
import json
import math
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .typed import canonical_type, parse_field_spec

__all__ = [
    "FederationError", "FederationContract", "FieldSpec",
    "ContractRegistry", "AuditLog", "FederationCaller",
    "FederationEndpoint", "InProcessTransport", "HttpTransport",
    "parse_contract", "validate_contract", "contract_hash",
    "contracts_from_graph", "contracts_from_registry_manifest",
    "validate_inputs", "validate_outputs", "check_consent_mandate",
    "runtime_endpoint", "make_federation_server", "FORMAT",
]

FORMAT = "whole-federation/1"
_PRODUCT_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")
_OPERATION_RE = re.compile(r"^[A-Z][A-Za-z0-9_]*$")
_FIELD_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
_SAFE_CODE_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_CONTRACT_FIELDS = {"product", "operation", "version", "inputs",
                    "outputs", "consent_required", "consent_scope",
                    "actor", "description"}
_MAX_BODY = 1_000_000
_MAX_RESPONSE = 4_000_000


class FederationError(Exception):
    """Structured federation refusal: stable ``code`` + message."""

    def __init__(self, code, message, **details):
        self.code = code
        self.details = details
        super().__init__(f"{code}: {message}")

    def to_dict(self):
        return {"code": self.code, "message": str(self), **self.details}


def _error_result(call_id, code, message, **details):
    error = {"code": code, "message": message}
    error.update(details)
    return {"ok": False, "call_id": call_id, "error": error}


# ----------------------------------------------------------------------
# Contracts
# ----------------------------------------------------------------------

class FieldSpec:
    """One typed contract field: canonical type + required flag."""

    __slots__ = ("name", "type", "required")

    def __init__(self, name, type_name, required=True):
        self.name = name
        self.type = type_name
        self.required = bool(required)

    def to_dict(self):
        return {"type": self.type, "required": self.required}

    def __eq__(self, other):
        return isinstance(other, FieldSpec) \
            and (self.name, self.type, self.required) == \
            (other.name, other.type, other.required)

    def __repr__(self):
        return (f"FieldSpec({self.name!r}, {self.type!r}, "
                f"required={self.required!r})")


def _canonical_field_type(raw, field):
    if not isinstance(raw, str) or not raw.strip():
        raise FederationError(
            "contract_mismatch",
            f"field {field!r} must declare a type (e.g. Text, Money, "
            "Quantity, List<Text>)", field=field)
    text = raw.strip()
    if text.lower() == "any":
        return "Any"
    canon = canonical_type(text)
    if canon is None:
        raise FederationError(
            "contract_mismatch",
            f"field {field!r} declares unknown type {raw!r}; use a "
            "Whole type (Text, Money, Quantity, Integer, Decimal, "
            "Boolean, Date, Time, TimeRange, Duration, Email, Phone, "
            "Url, Id, Status, DateTime, List<T>, Any)",
            field=field)
    return canon


def _parse_fields(raw, side):
    """Normalise inputs/outputs declarations to {name: FieldSpec}.

    Accepts a dict ``{name: "Money"}`` / ``{name: {"type": "Money",
    "required": false}}``, or a list of specs ``["amount: Money",
    "note: Text optional"]`` (the ``.whole`` input syntax).
    """
    fields = {}
    if raw is None:
        return fields
    items = []
    if isinstance(raw, dict):
        items = list(raw.items())
    elif isinstance(raw, (list, tuple)):
        for entry in raw:
            if isinstance(entry, dict) and "name" in entry:
                items.append((entry["name"], entry))
            elif isinstance(entry, str):
                name, type_name, mods = parse_field_spec(entry)
                if type_name is None:
                    raise FederationError(
                        "contract_mismatch",
                        f"{side} field {entry!r} declares no type; "
                        "federation fields are always typed "
                        "(e.g. 'amount: Money')", field=name)
                items.append((name, {"type": type_name,
                                     "required": "optional" not in mods}))
            else:
                raise FederationError(
                    "contract_mismatch",
                    f"{side} entries must be 'name: Type' strings or "
                    "dicts", field=None)
    else:
        raise FederationError(
            "contract_mismatch",
            f"contract {side} must be a dict or a list of "
            "'name: Type' specs")
    for name, spec in items:
        if not isinstance(name, str) or not _FIELD_RE.match(name):
            raise FederationError(
                "contract_mismatch",
                f"{side} field name {name!r} must be snake_case",
                field=name if isinstance(name, str) else None)
        if name in fields:
            raise FederationError(
                "contract_mismatch",
                f"duplicate {side} field {name!r}", field=name)
        if isinstance(spec, str):
            type_name, required = spec, True
            # "Money optional" / "Text?" shorthands
            parts = spec.strip().rstrip("?").split()
            if len(parts) == 2 and parts[1] == "optional":
                type_name, required = parts[0], False
            elif spec.strip().endswith("?"):
                type_name, required = spec.strip()[:-1], False
        elif isinstance(spec, dict):
            unknown = set(spec) - {"type", "required", "name",
                                   "description"}
            if unknown:
                raise FederationError(
                    "contract_mismatch",
                    f"{side} field {name!r} has unknown keys "
                    f"{sorted(unknown)}", field=name)
            type_name = spec.get("type")
            required = spec.get("required", True)
            if not isinstance(required, bool):
                raise FederationError(
                    "contract_mismatch",
                    f"{side} field {name!r} required must be a boolean",
                    field=name)
        else:
            raise FederationError(
                "contract_mismatch",
                f"{side} field {name!r} spec must be a type string "
                "or a dict", field=name)
        fields[name] = FieldSpec(
            name, _canonical_field_type(type_name, name), required)
    return fields


class FederationContract:
    """A validated cross-product operation contract."""

    __slots__ = ("product", "operation", "version", "inputs",
                 "outputs", "consent_required", "consent_scope",
                 "actor", "description")

    def __init__(self, product, operation, inputs=None, outputs=None,
                 version="1.0.0", consent_required=False,
                 consent_scope=None, actor=None, description=None):
        self.product = product
        self.operation = operation
        self.version = version
        self.inputs = _parse_fields(inputs, "inputs")
        self.outputs = _parse_fields(outputs, "outputs")
        self.consent_required = consent_required
        self.consent_scope = consent_scope
        self.actor = actor
        self.description = description
        validate_contract(self)

    @property
    def key(self):
        return (self.product, self.operation)

    def to_dict(self):
        return {
            "product": self.product, "operation": self.operation,
            "version": self.version,
            "inputs": {n: f.to_dict() for n, f in self.inputs.items()},
            "outputs": {n: f.to_dict()
                        for n, f in self.outputs.items()},
            "consent_required": self.consent_required,
            "consent_scope": self.consent_scope,
            "actor": self.actor, "description": self.description,
        }

    def hash(self):
        return contract_hash(self)

    def __eq__(self, other):
        return isinstance(other, FederationContract) \
            and self.to_dict() == other.to_dict()

    def __repr__(self):
        return (f"FederationContract({self.product!r}, "
                f"{self.operation!r}, version={self.version!r})")


def contract_hash(contract):
    """SHA-256 of the canonical contract dict (mismatch detection)."""
    canonical = json.dumps(parse_contract(contract).to_dict(),
                           sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def validate_contract(contract):
    """Validate a contract's shape; raise ``contract_mismatch``."""
    if not isinstance(contract, FederationContract):
        contract = parse_contract(contract)
        return contract
    if not isinstance(contract.product, str) \
            or not _PRODUCT_RE.match(contract.product):
        raise FederationError(
            "contract_mismatch",
            f"contract product {contract.product!r} must be a "
            "product name (letters, digits, '-'/'_')")
    if not isinstance(contract.operation, str) \
            or not _OPERATION_RE.match(contract.operation):
        raise FederationError(
            "contract_mismatch",
            f"contract operation {contract.operation!r} must be a "
            "PascalCase operation name")
    if not isinstance(contract.version, str) \
            or not _VERSION_RE.match(contract.version):
        raise FederationError(
            "contract_mismatch",
            f"contract version {contract.version!r} must be "
            "MAJOR.MINOR.PATCH")
    if not isinstance(contract.consent_required, bool):
        raise FederationError(
            "contract_mismatch",
            "consent_required must be a boolean; declare it "
            "explicitly, defaults do not federate")
    if contract.consent_scope is not None and not isinstance(
            contract.consent_scope, str):
        raise FederationError("contract_mismatch",
                              "consent_scope must be a string or None")
    if contract.actor is not None and not (
            isinstance(contract.actor, str)
            and _OPERATION_RE.match(contract.actor)):
        raise FederationError(
            "contract_mismatch",
            f"contract actor {contract.actor!r} must be a PascalCase "
            "actor name or None")
    return contract


def _parse_text_declaration(text):
    """``key: value`` lines/semicolons -> declaration dict.

    Example::

        product: Payments
        operation: ChargeCard
        inputs: [amount: Money, customer: Text, note: Text optional]
        outputs: [receipt: Text]
        consent: required
    """
    decl = {}
    for chunk in re.split(r"[;\n]", text):
        chunk = chunk.strip()
        if not chunk or chunk.startswith("#"):
            continue
        if ":" not in chunk:
            raise FederationError(
                "contract_mismatch",
                f"contract declaration line {chunk!r} is not "
                "'key: value'")
        key, _, value = chunk.partition(":")
        key, value = key.strip().lower(), value.strip()
        if key in ("inputs", "outputs", "input", "output"):
            inner = value.strip("[]")
            decl["inputs" if key.startswith("input") else "outputs"] = [
                part.strip() for part in inner.split(",")
                if part.strip()] if inner else []
        elif key in ("consent", "consent_required"):
            decl["consent_required"] = value.lower() in (
                "required", "true", "yes")
            if value.lower() not in ("required", "true", "yes",
                                     "not_required", "false", "no",
                                     "none"):
                raise FederationError(
                    "contract_mismatch",
                    f"consent must be 'required' or 'not_required', "
                    f"got {value!r}")
        elif key in _CONTRACT_FIELDS:
            decl[key] = value.strip("\"'")
        else:
            raise FederationError(
                "contract_mismatch",
                f"unknown contract declaration key {key!r}; expected "
                f"one of {sorted(_CONTRACT_FIELDS | {'consent'})}")
    return decl


def parse_contract(declaration):
    """Parse/validate a contract declaration (dict, text or contract).

    Unknown top-level keys are refused: a misspelled
    ``consent_requird`` must never silently mean "no consent".
    """
    if isinstance(declaration, FederationContract):
        return validate_contract(declaration)
    if isinstance(declaration, str):
        declaration = _parse_text_declaration(declaration)
    if not isinstance(declaration, dict):
        raise FederationError(
            "contract_mismatch",
            "contract declaration must be a dict or 'key: value' text")
    unknown = set(declaration) - _CONTRACT_FIELDS
    if unknown:
        raise FederationError(
            "contract_mismatch",
            f"contract declaration has unknown keys {sorted(unknown)}; "
            f"expected {sorted(_CONTRACT_FIELDS)}")
    if "consent_required" not in declaration:
        raise FederationError(
            "contract_mismatch",
            "contract must declare consent_required explicitly; "
            "defaults do not federate")
    return FederationContract(
        product=declaration.get("product"),
        operation=declaration.get("operation"),
        inputs=declaration.get("inputs"),
        outputs=declaration.get("outputs"),
        version=declaration.get("version", "1.0.0"),
        consent_required=declaration.get("consent_required"),
        consent_scope=declaration.get("consent_scope"),
        actor=declaration.get("actor"),
        description=declaration.get("description"))


def contracts_from_graph(graph, *, consent_required_operations=(),
                         outputs_by_operation=None):
    """Derive contracts from a parsed ``.whole`` graph dict.

    Inputs come from each operation's typed ``input:`` list (untyped
    inputs become ``Any`` -- visible in the contract, never hidden).
    Outputs default to ``{ok: Boolean, record_id: Id optional}``
    (the runtime result shape) unless ``outputs_by_operation``
    declares real ones. Consent defaults to required exactly for
    operations named in ``consent_required_operations`` or carrying
    a ``consent:`` field -- the coordinator passes the graph's
    consent-node coverage; this helper does not guess money rules.
    """
    nodes = graph.get("nodes", []) if isinstance(graph, dict) else []
    product_node = next((n for n in nodes if n.get("kind") == "product"),
                        None)
    if product_node is None:
        raise FederationError(
            "contract_mismatch",
            "graph has no product node; federation contracts are "
            "per-product")
    product = product_node["name"]
    # Consent-node coverage declared in the graph itself
    # (operations:/operation:/scope: lists naming operations).
    consent_covered = set()
    for node in nodes:
        if node.get("kind") != "consent":
            continue
        for key in ("operations", "operation", "scope", "scopes"):
            value = node.get("fields", {}).get(key)
            for entry in value if isinstance(value, list) else [value]:
                if isinstance(entry, str):
                    consent_covered.add(entry)
    contracts = []
    for node in nodes:
        if node.get("kind") != "operation":
            continue
        fields = node.get("fields", {})
        raw_inputs = fields.get("input") or []
        if not isinstance(raw_inputs, list):
            raw_inputs = [raw_inputs]
        inputs = []
        for entry in raw_inputs:
            name, type_name, mods = parse_field_spec(str(entry))
            inputs.append({
                "name": name, "type": type_name or "Any",
                "required": "optional" not in mods})
        outputs = (outputs_by_operation or {}).get(
            node["name"],
            {"ok": "Boolean", "record_id": "Id optional"})
        contracts.append(FederationContract(
            product=product, operation=node["name"], inputs=inputs,
            outputs=outputs,
            consent_required=(
                node["name"] in set(consent_required_operations)
                or node["name"] in consent_covered
                or bool(fields.get("consent"))),
            consent_scope=(str(fields["consent"])
                           if fields.get("consent") else None),
            actor=fields.get("actor")
            if isinstance(fields.get("actor"), str) else None))
    return contracts


def contracts_from_registry_manifest(manifest, declarations=None):
    """Bind contract declarations to a registry manifest.

    Declarations come from the argument or the manifest's
    ``contracts.federation`` list. Every declared operation must be
    in the manifest's ``contracts.provides.operations`` -- calling
    an operation the verified module does not provide is a
    ``contract_mismatch`` at load time, not a runtime surprise.
    A declaration naming a different product than the manifest's
    ``product`` field (when present) is likewise refused.
    """
    if not isinstance(manifest, dict):
        raise FederationError("contract_mismatch",
                              "registry manifest must be a dict")
    contracts_block = manifest.get("contracts") or {}
    provides = (contracts_block.get("provides") or {}).get(
        "operations") or []
    if declarations is None:
        declarations = contracts_block.get("federation") or []
    contracts = []
    for declaration in declarations:
        contract = parse_contract(declaration)
        if contract.operation not in provides:
            raise FederationError(
                "contract_mismatch",
                f"operation {contract.operation!r} is not in the "
                f"registry manifest's contracts.provides.operations "
                f"{sorted(provides)}; the verified module does not "
                "provide it",
                operation=contract.operation)
        manifest_product = manifest.get("product")
        if manifest_product and contract.product != manifest_product:
            raise FederationError(
                "contract_mismatch",
                f"contract product {contract.product!r} does not "
                f"match manifest product {manifest_product!r}",
                operation=contract.operation)
        contracts.append(contract)
    return contracts


class ContractRegistry:
    """The set of contracts a caller/endpoint is willing to use."""

    def __init__(self, contracts=()):
        self._contracts = {}
        for contract in contracts:
            self.register(contract)

    def register(self, declaration):
        contract = parse_contract(declaration)
        existing = self._contracts.get(contract.key)
        if existing is not None and existing != contract:
            raise FederationError(
                "contract_mismatch",
                f"conflicting contracts registered for "
                f"{contract.product}.{contract.operation}; refusing "
                "to silently replace one",
                operation=contract.operation)
        self._contracts[contract.key] = contract
        return contract

    def get(self, product, operation):
        return self._contracts.get((product, operation))

    def require(self, product, operation):
        contract = self.get(product, operation)
        if contract is None:
            raise FederationError(
                "contract_unknown",
                f"no federation contract for {product}.{operation}; "
                "cross-product calls need a declared contract",
                operation=operation)
        return contract

    def list(self):
        return [self._contracts[k].to_dict()
                for k in sorted(self._contracts)]

    def __len__(self):
        return len(self._contracts)


# ----------------------------------------------------------------------
# Typed value validation
# ----------------------------------------------------------------------

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PHONE_RE = re.compile(r"^\+?[\d][\d\s\-()]{5,}$")
_TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$")


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _check_value(type_name, value):
    """True if ``value`` satisfies the Whole type. Strict, no coercion:
    federation boundaries do not guess (``"5"`` is not a Quantity)."""
    if type_name == "Any":
        try:
            json.dumps(value)
            return True
        except (TypeError, ValueError):
            return False
    if type_name.startswith("List<") and type_name.endswith(">"):
        inner = type_name[5:-1]
        return isinstance(value, list) and all(
            _check_value(inner, item) for item in value)
    if type_name in ("Text", "Status"):
        return isinstance(value, str) and bool(value.strip()) \
            if type_name == "Status" else isinstance(value, str)
    if type_name == "Boolean":
        return isinstance(value, bool)
    if type_name in ("Integer",):
        return _is_int(value)
    if type_name in ("Quantity", "Money"):
        # Money crosses the boundary as integer minor units, matching
        # whole.payments / identity amounts. Floats are refused: a
        # fractional minor unit is a bug, not a rounding choice.
        return _is_int(value) and value >= 0
    if type_name in ("Decimal", "Duration"):
        if isinstance(value, bool) \
                or not isinstance(value, (int, float)):
            return False
        if not math.isfinite(value):
            return False
        return value >= 0 if type_name == "Duration" else True
    if type_name == "Email":
        return isinstance(value, str) and bool(_EMAIL_RE.match(value))
    if type_name == "Phone":
        return isinstance(value, str) and bool(_PHONE_RE.match(value))
    if type_name == "Url":
        if not isinstance(value, str):
            return False
        parsed = urllib.parse.urlparse(value)
        return parsed.scheme in ("http", "https") \
            and bool(parsed.hostname)
    if type_name == "Id":
        return (_is_int(value) and value >= 0) or (
            isinstance(value, str) and bool(value.strip()))
    if type_name == "Date":
        if not isinstance(value, str):
            return False
        try:
            date.fromisoformat(value)
            return True
        except ValueError:
            return False
    if type_name == "DateTime":
        if not isinstance(value, str):
            return False
        try:
            datetime.fromisoformat(value.replace("Z", "+00:00"))
            return True
        except ValueError:
            return False
    if type_name == "Time":
        match = _TIME_RE.match(value) if isinstance(value, str) else None
        return bool(match) and int(match.group(1)) < 24 \
            and int(match.group(2)) < 60
    if type_name == "TimeRange":
        if not isinstance(value, str) or "-" not in value:
            return False
        start, _, end = value.partition("-")
        if not (_check_value("Time", start.strip())
                and _check_value("Time", end.strip())):
            return False
        def minutes(t):
            h, m = t.strip().split(":")[:2]
            return int(h) * 60 + int(m)
        return minutes(end) > minutes(start)
    return False


def _validate_fields(fields, values, side):
    """Cleaned copy of ``values`` or raise ``validation_failed``.

    Unknown fields, missing required fields and type failures are
    reported by field name only -- values never appear in errors.
    Optional fields present as ``None`` are dropped.
    """
    if values is None:
        values = {}
    if not isinstance(values, dict):
        raise FederationError(
            "validation_failed",
            f"{side} must be an object of named fields")
    unknown = sorted(set(values) - set(fields))
    if unknown:
        raise FederationError(
            "validation_failed",
            f"unknown {side} field(s) {unknown}; the contract "
            "declares exactly "
            f"{sorted(fields)} -- undeclared fields are refused, "
            "never forwarded",
            unknown_fields=unknown)
    missing, invalid, cleaned = [], [], {}
    for name, spec in fields.items():
        if name not in values or values[name] is None:
            if spec.required:
                missing.append(name)
            continue
        if not _check_value(spec.type, values[name]):
            invalid.append({"field": name, "expected_type": spec.type})
            continue
        cleaned[name] = copy.deepcopy(values[name])
    if missing:
        raise FederationError(
            "validation_failed",
            f"missing required {side} field(s) {sorted(missing)}",
            missing_fields=sorted(missing))
    if invalid:
        raise FederationError(
            "validation_failed",
            f"{side} field(s) failed type checks: "
            + ", ".join(f"{i['field']} must be {i['expected_type']}"
                        for i in invalid),
            invalid_fields=invalid)
    return cleaned


def validate_inputs(contract, inputs):
    """Typed-check call inputs against the contract (cleaned copy)."""
    return _validate_fields(parse_contract(contract).inputs, inputs,
                            "input")


def validate_outputs(contract, outputs):
    """Typed-check callee outputs; undeclared fields are refused so
    callee internals cannot leak through extra keys."""
    return _validate_fields(parse_contract(contract).outputs, outputs,
                            "output")


# ----------------------------------------------------------------------
# Consent mandates
# ----------------------------------------------------------------------

_AMOUNT_FIELDS = ("amount_minor", "amount", "price", "total", "cost")


def _call_amount(inputs):
    for field in _AMOUNT_FIELDS:
        value = (inputs or {}).get(field)
        if _is_int(value):
            return value
    return None


def check_consent_mandate(mandate, contract, *, actor, inputs,
                          clock=time.time):
    """Validate a built-in mandate dict for one call, or raise
    ``consent_denied``. Mandate shape::

        {"actor": "person-1" (or "person_id"), "product": "Payments",
         "operations": ["ChargeCard"] or "*",
         "max_amount_minor": 50000, "currency": "NGN",
         "expires_at": <epoch>, "revoked": false,
         "scope": "payments" (optional, matches consent_scope)}
    """
    contract = parse_contract(contract)
    def deny(reason):
        raise FederationError(
            "consent_denied",
            f"consent mandate does not cover "
            f"{contract.product}.{contract.operation}: {reason}",
            operation=contract.operation)
    if not isinstance(mandate, dict):
        deny("no mandate was presented")
    if mandate.get("revoked"):
        deny("mandate is revoked")
    expires = mandate.get("expires_at")
    if expires is not None:
        if isinstance(expires, bool) \
                or not isinstance(expires, (int, float)):
            deny("mandate expiry is malformed")
        if clock() >= expires:
            deny("mandate has expired")
    mandate_actor = mandate.get("actor", mandate.get("person_id"))
    if mandate_actor is not None and actor is not None \
            and str(mandate_actor) != str(actor):
        deny("mandate belongs to a different actor")
    if mandate.get("product") not in (None, contract.product):
        deny("mandate is for a different product")
    operations = mandate.get("operations", mandate.get("operation"))
    if operations is not None:
        allowed = [operations] if isinstance(operations, str) \
            else list(operations) if isinstance(
                operations, (list, tuple)) else []
        if "*" not in allowed and contract.operation not in allowed:
            deny("operation is outside the mandate scope")
    if contract.consent_scope and mandate.get("scope") not in (
            None, contract.consent_scope):
        deny("mandate scope does not match the contract consent scope")
    cap = mandate.get("max_amount_minor", mandate.get("max_amount"))
    if cap is not None:
        if not _is_int(cap) or cap < 0:
            deny("mandate amount cap is malformed")
        amount = _call_amount(inputs)
        if amount is not None and amount > cap:
            deny("amount exceeds the mandate cap")
    currency = (inputs or {}).get("currency")
    if mandate.get("currency") and currency \
            and str(mandate["currency"]).upper() != str(currency).upper():
        deny("currency is outside the mandate")
    return True


def _enforce_consent(contract, *, actor, inputs, mandate, hook,
                     caller_product, tenant_id, clock):
    """Fail-closed consent gate shared by caller and endpoint."""
    if not contract.consent_required:
        return
    context = {
        "product": contract.product, "operation": contract.operation,
        "consent_scope": contract.consent_scope, "actor": actor,
        "caller_product": caller_product, "tenant_id": tenant_id,
        "inputs": copy.deepcopy(inputs),
        "amount_minor": _call_amount(inputs),
        "mandate": copy.deepcopy(mandate) if mandate else None,
    }
    if hook is not None:
        try:
            verdict = hook(context)
        except FederationError:
            raise
        except Exception:
            # Hook internals never cross the boundary either.
            raise FederationError(
                "consent_denied",
                f"consent check for {contract.product}."
                f"{contract.operation} could not be completed; "
                "refused", operation=contract.operation) from None
        if verdict is True or (isinstance(verdict, dict)
                               and verdict.get("ok") is True):
            return
        raise FederationError(
            "consent_denied",
            f"consent was denied for {contract.product}."
            f"{contract.operation}",
            operation=contract.operation)
    check_consent_mandate(mandate, contract, actor=actor,
                          inputs=inputs, clock=clock)


# ----------------------------------------------------------------------
# Audit
# ----------------------------------------------------------------------

class AuditLog:
    """Append-only in-memory federation audit (one per side).

    Entries record field *names*, never values, so the log is safe
    to show an operator of either product.
    """

    def __init__(self, side, clock=time.time):
        if side not in ("caller", "callee"):
            raise FederationError("contract_mismatch",
                                  "audit side must be caller/callee")
        self.side = side
        self._clock = clock
        self._lock = threading.RLock()
        self._entries = []

    def record(self, *, call_id, caller_product, product, operation,
               actor, tenant_id, outcome, error_code=None,
               input_fields=(), output_fields=()):
        with self._lock:
            entry = {
                "seq": len(self._entries) + 1, "side": self.side,
                "ts": self._clock(), "call_id": call_id,
                "caller_product": caller_product, "product": product,
                "operation": operation, "actor": actor,
                "tenant_id": tenant_id, "outcome": outcome,
                "error_code": error_code,
                "input_fields": sorted(input_fields),
                "output_fields": sorted(output_fields),
            }
            self._entries.append(entry)
            return dict(entry)

    def entries(self):
        with self._lock:
            return [dict(e) for e in self._entries]

    def __len__(self):
        with self._lock:
            return len(self._entries)


# ----------------------------------------------------------------------
# Endpoint (callee side) + transports + caller
# ----------------------------------------------------------------------

def _invoke_callee(callee, request):
    """Duck-typed callee invocation (see module docstring)."""
    if isinstance(callee, FederationEndpoint):
        return callee.handle(request)
    execute_operation = getattr(callee, "execute_operation", None)
    if callable(execute_operation):
        return execute_operation(request["operation"],
                                 copy.deepcopy(request["inputs"]),
                                 request.get("actor"))
    if callable(callee):
        try:
            return callee(request["operation"],
                          copy.deepcopy(request["inputs"]),
                          request.get("actor"))
        except TypeError:
            return callee(copy.deepcopy(request))
    raise FederationError(
        "callee_failure",
        "callee is neither an endpoint, an execute_operation object, "
        "nor callable")


def _normalise_callee_result(raw, contract):
    """Callee return -> validated outputs, or structured failure.

    Accepts a bare outputs dict or a runtime-shaped
    ``{"ok": True, ...}`` result (outputs are then the declared
    fields present in it, e.g. ``ok``/``record_id``). A callee
    ``{"ok": False, "error": {...}}`` becomes ``callee_failure``
    carrying only a sanitised error code -- never its message.
    """
    if not isinstance(raw, dict):
        raise FederationError(
            "callee_failure",
            f"{contract.product}.{contract.operation} returned a "
            "non-object result; refused",
            operation=contract.operation)
    if raw.get("ok") is False:
        callee_code = (raw.get("error") or {}).get("code") \
            if isinstance(raw.get("error"), dict) else None
        details = {"operation": contract.operation}
        if isinstance(callee_code, str) \
                and _SAFE_CODE_RE.match(callee_code):
            details["callee_code"] = callee_code
        raise FederationError(
            "callee_failure",
            f"{contract.product}.{contract.operation} failed on the "
            "callee side; details stay with the callee",
            **details)
    if "outputs" in raw and isinstance(raw["outputs"], dict) \
            and set(raw) <= {"ok", "outputs", "call_id", "audit"}:
        outputs = raw["outputs"]
    elif raw.get("ok") is True:
        outputs = {name: raw[name] for name in contract.outputs
                   if name in raw}
    else:
        outputs = raw
    try:
        return validate_outputs(contract, outputs)
    except FederationError as exc:
        # Output shape breach is a contract mismatch, not a caller
        # validation error -- and the offending values stay hidden.
        raise FederationError(
            "contract_mismatch",
            f"{contract.product}.{contract.operation} returned "
            f"outputs that do not match the contract "
            f"({exc.code}); refused",
            operation=contract.operation,
            **{k: v for k, v in exc.details.items()
               if k in ("unknown_fields", "missing_fields",
                        "invalid_fields")}) from None


class FederationEndpoint:
    """Callee side: contract/consent checks, execution, callee audit.

    ``handler`` is the duck-typed callee (``execute_operation``
    object or callable). ``handle(request)`` never raises for domain
    failures and never leaks handler exception text.
    """

    def __init__(self, product, contracts, handler, *,
                 consent_hook=None, audit_log=None, clock=time.time):
        self.product = product
        self.registry = contracts if isinstance(
            contracts, ContractRegistry) else ContractRegistry(contracts)
        for contract in self.registry._contracts.values():
            if contract.product != product:
                raise FederationError(
                    "contract_mismatch",
                    f"endpoint for {product!r} was given a contract "
                    f"for {contract.product!r}")
        self.handler = handler
        self.consent_hook = consent_hook
        self.audit = audit_log or AuditLog("callee", clock=clock)
        self._clock = clock

    def handle(self, request):
        if not isinstance(request, dict):
            return _error_result(None, "contract_mismatch",
                                 "federation request must be an object")
        call_id = request.get("call_id") or ("call-" + uuid.uuid4().hex[:16])
        product = request.get("product")
        operation = request.get("operation")
        actor = request.get("actor")
        tenant_id = request.get("tenant_id")
        caller_product = request.get("caller_product")
        input_fields = list((request.get("inputs") or {}).keys()) \
            if isinstance(request.get("inputs"), dict) else []

        def fail(code, message, **details):
            self.audit.record(
                call_id=call_id, caller_product=caller_product,
                product=product, operation=operation, actor=actor,
                tenant_id=tenant_id, outcome="denied"
                if code in ("consent_denied", "validation_failed",
                            "contract_mismatch", "contract_unknown")
                else "error",
                error_code=code, input_fields=input_fields)
            return _error_result(call_id, code, message, **details)

        if request.get("format") not in (None, FORMAT):
            return fail("contract_mismatch",
                        "unknown federation request format")
        if product != self.product:
            return fail("contract_mismatch",
                        "request is addressed to a different product")
        contract = self.registry.get(product, operation) \
            if isinstance(operation, str) else None
        if contract is None:
            return fail("contract_unknown",
                        f"no federation contract for "
                        f"{product}.{operation}")
        if request.get("contract_hash") not in (None, contract.hash()):
            return fail(
                "contract_mismatch",
                f"caller contract for {product}.{operation} does not "
                "match the callee contract (hash differs); refusing "
                "to execute under a different agreement",
                operation=operation)
        if request.get("contract_version") not in (None,
                                                   contract.version):
            return fail(
                "contract_mismatch",
                f"caller contract version "
                f"{request.get('contract_version')!r} != callee "
                f"{contract.version!r}", operation=operation)
        try:
            inputs = validate_inputs(contract, request.get("inputs"))
            _enforce_consent(
                contract, actor=actor, inputs=inputs,
                mandate=request.get("consent_mandate"),
                hook=self.consent_hook,
                caller_product=caller_product, tenant_id=tenant_id,
                clock=self._clock)
        except FederationError as exc:
            return fail(exc.code, str(exc).split(": ", 1)[-1],
                        **exc.details)
        try:
            raw = _invoke_callee(self.handler, {
                "operation": operation, "inputs": inputs,
                "actor": actor, "tenant_id": tenant_id,
                "caller_product": caller_product, "call_id": call_id,
                "idempotency_key": request.get("idempotency_key"),
                "product": product})
            outputs = _normalise_callee_result(raw, contract)
        except FederationError as exc:
            return fail(exc.code, str(exc).split(": ", 1)[-1],
                        **exc.details)
        except Exception:
            # Handler exception text/traceback stays on this side.
            return fail(
                "callee_failure",
                f"{product}.{operation} failed on the callee side; "
                "details stay with the callee", operation=operation)
        entry = self.audit.record(
            call_id=call_id, caller_product=caller_product,
            product=product, operation=operation, actor=actor,
            tenant_id=tenant_id, outcome="ok",
            input_fields=list(inputs), output_fields=list(outputs))
        return {"ok": True, "call_id": call_id, "product": product,
                "operation": operation, "outputs": outputs,
                "audit": {"side": "callee", "seq": entry["seq"],
                          "call_id": call_id}}


class InProcessTransport:
    """Transport to a local callee/endpoint (same process)."""

    def __init__(self, callee):
        self.callee = callee

    def __call__(self, request):
        if isinstance(self.callee, FederationEndpoint):
            return self.callee.handle(request)
        # Raw callee: no endpoint checks/audit on that side -- the
        # caller still validated inputs/consent and will validate
        # outputs. Prefer an endpoint for callee-side audit.
        return {"ok": True, "call_id": request.get("call_id"),
                "raw_outputs": _invoke_callee(self.callee, request)}


class HttpTransport:
    """urllib transport to a federation HTTP server (local/LAN).

    Refuses redirects (a peer must not bounce the bearer token to
    another origin), credential-bearing URLs and oversized bodies,
    mirroring ``whole/hosted.py``.
    """

    def __init__(self, base_url, auth_token=None, timeout=10):
        if not isinstance(base_url, str):
            raise FederationError("transport_failure",
                                  "base_url must be a string")
        parsed = urllib.parse.urlparse(base_url)
        if parsed.scheme not in ("http", "https") \
                or not parsed.hostname:
            raise FederationError(
                "transport_failure",
                "base_url must be http(s)://host[:port][/prefix]")
        if parsed.username or parsed.password or parsed.fragment:
            raise FederationError(
                "transport_failure",
                "base_url must not embed credentials or a fragment")
        if auth_token is not None and (
                not isinstance(auth_token, str) or not auth_token
                or any(ord(c) < 33 or ord(c) == 127
                       for c in auth_token)):
            raise FederationError(
                "transport_failure",
                "auth_token must be a non-empty header-safe string")
        self.base_url = base_url.rstrip("/")
        self.auth_token = auth_token
        self.timeout = timeout

    def __call__(self, request):
        body = json.dumps(request).encode("utf-8")
        if len(body) > _MAX_BODY:
            raise FederationError(
                "transport_failure",
                "federation request exceeds the transport size limit")
        headers = {"Content-Type": "application/json",
                   "Accept": "application/json"}
        if self.auth_token:
            headers["Authorization"] = f"Bearer {self.auth_token}"
        req = urllib.request.Request(
            self.base_url + "/federation/call", data=body,
            headers=headers, method="POST")

        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args, **kw):
                raise FederationError(
                    "transport_failure",
                    "federation peer attempted a redirect; refused")

        opener = urllib.request.build_opener(_NoRedirect)
        try:
            with opener.open(req, timeout=self.timeout) as resp:
                raw = resp.read(_MAX_RESPONSE + 1)
        except FederationError:
            raise
        except urllib.error.HTTPError as exc:
            # A structured federation error body is returned for the
            # caller to sanitise (code/field-names only); anything
            # else is status-only -- peer body text never echoes.
            try:
                payload = json.loads(
                    exc.read(_MAX_RESPONSE).decode("utf-8"))
            except Exception:
                payload = None
            if isinstance(payload, dict) \
                    and payload.get("ok") is False \
                    and isinstance(payload.get("error"), dict):
                return payload
            raise FederationError(
                "transport_failure",
                f"federation peer answered HTTP {exc.code}",
                http_status=exc.code) from None
        except (urllib.error.URLError, TimeoutError, OSError):
            host = urllib.parse.urlparse(self.base_url).hostname
            raise FederationError(
                "transport_failure",
                f"cannot reach federation peer {host}") from None
        if len(raw) > _MAX_RESPONSE:
            raise FederationError(
                "transport_failure",
                "federation response exceeds the size limit")
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise FederationError(
                "transport_failure",
                "federation peer returned a non-JSON response") from None
        if not isinstance(payload, dict):
            raise FederationError(
                "transport_failure",
                "federation peer returned a non-object response")
        return payload


class FederationCaller:
    """Caller side: contract lookup, validation, consent, transport,
    output validation, caller audit. ``call`` returns structured
    results and never raises for domain failures."""

    def __init__(self, caller_product, contracts, transport, *,
                 consent_hook=None, audit_log=None, clock=time.time):
        self.caller_product = caller_product
        self.registry = contracts if isinstance(
            contracts, ContractRegistry) else ContractRegistry(contracts)
        self.transport = transport
        self.consent_hook = consent_hook
        self.audit = audit_log or AuditLog("caller", clock=clock)
        self._clock = clock

    def call(self, product, operation, inputs=None, *, actor=None,
             consent_mandate=None, tenant_id=None,
             idempotency_key=None):
        call_id = "call-" + uuid.uuid4().hex[:16]
        input_fields = list(inputs.keys()) \
            if isinstance(inputs, dict) else []

        def fail(code, message, **details):
            self.audit.record(
                call_id=call_id, caller_product=self.caller_product,
                product=product, operation=operation, actor=actor,
                tenant_id=tenant_id,
                outcome="denied" if code in (
                    "consent_denied", "validation_failed",
                    "contract_mismatch", "contract_unknown") else "error",
                error_code=code, input_fields=input_fields)
            return _error_result(call_id, code, message, **details)

        contract = self.registry.get(product, operation)
        if contract is None:
            return fail(
                "contract_unknown",
                f"no federation contract for {product}.{operation}; "
                "cross-product calls need a declared contract",
                operation=operation)
        try:
            cleaned = validate_inputs(contract, inputs)
            _enforce_consent(
                contract, actor=actor, inputs=cleaned,
                mandate=consent_mandate, hook=self.consent_hook,
                caller_product=self.caller_product,
                tenant_id=tenant_id, clock=self._clock)
        except FederationError as exc:
            return fail(exc.code, str(exc).split(": ", 1)[-1],
                        **exc.details)
        request = {
            "format": FORMAT, "call_id": call_id,
            "caller_product": self.caller_product,
            "product": product, "operation": operation,
            "contract_version": contract.version,
            "contract_hash": contract.hash(),
            "actor": actor, "tenant_id": tenant_id,
            "inputs": cleaned,
            "consent_mandate": copy.deepcopy(consent_mandate)
            if consent_mandate else None,
            "idempotency_key": idempotency_key,
        }
        try:
            response = self.transport(request)
        except FederationError as exc:
            return fail(exc.code, str(exc).split(": ", 1)[-1],
                        **exc.details)
        except Exception:
            return fail("transport_failure",
                        "federation transport failed; no callee "
                        "details are available", operation=operation)
        if not isinstance(response, dict):
            return fail("transport_failure",
                        "federation transport returned a non-object "
                        "response", operation=operation)
        if response.get("ok") is False:
            error = response.get("error") \
                if isinstance(response.get("error"), dict) else {}
            code = error.get("code")
            if code == "unauthenticated":
                code = "transport_failure"
            if code not in ("contract_unknown", "contract_mismatch",
                            "validation_failed", "consent_denied",
                            "callee_failure", "transport_failure"):
                code = "callee_failure"
            # Only the code (and sanitised field names) cross back;
            # a hostile/buggy peer cannot inject message text.
            details = {"operation": operation}
            for key in ("callee_code", "unknown_fields",
                        "missing_fields", "invalid_fields"):
                if key in error:
                    details[key] = error[key]
            return fail(code,
                        f"{product}.{operation} was refused or failed "
                        f"({code}); details stay with the callee",
                        **details)
        raw = response.get("raw_outputs", response)
        try:
            outputs = _normalise_callee_result(raw, contract) \
                if "raw_outputs" in response else validate_outputs(
                    contract, response.get("outputs"))
        except FederationError as exc:
            return fail(exc.code, str(exc).split(": ", 1)[-1],
                        **exc.details)
        entry = self.audit.record(
            call_id=call_id, caller_product=self.caller_product,
            product=product, operation=operation, actor=actor,
            tenant_id=tenant_id, outcome="ok",
            input_fields=list(cleaned), output_fields=list(outputs))
        return {"ok": True, "call_id": call_id, "product": product,
                "operation": operation, "outputs": outputs,
                "audit": {"side": "caller", "seq": entry["seq"],
                          "call_id": call_id}}


def runtime_endpoint(runtime, contracts, *, product=None,
                     actor_map=None, consent_hook=None,
                     audit_log=None):
    """Wrap a ``WholeRuntime``-like object as a federation endpoint.

    ``actor_map`` maps the federation actor (person/tenant identity)
    to the runtime actor role; unmapped actors are refused rather
    than trusted. Without a map, the contract's declared ``actor``
    is used. Runtime results are normalised to contract outputs
    (``ok``/``record_id`` by default) and runtime error messages
    never cross the boundary.
    """
    product = product or getattr(runtime, "_product", None)
    registry = contracts if isinstance(contracts, ContractRegistry) \
        else ContractRegistry(contracts)
    if product is None and len(registry) == 1:
        product = next(iter(registry._contracts.values())).product
    if product is None:
        raise FederationError(
            "contract_mismatch",
            "runtime_endpoint needs a product name (runtime has no "
            "_product and contracts span several products)")

    class _RuntimeHandler:
        def execute_operation(self, name, inputs, actor):
            contract = registry.get(product, name)
            if actor_map is not None:
                role = actor_map.get(actor)
                if role is None:
                    return {"ok": False,
                            "error": {"code": "actor_unmapped"}}
            else:
                role = contract.actor if contract else None
                if role is None:
                    return {"ok": False,
                            "error": {"code": "actor_unmapped"}}
            return runtime.execute(name, actor=role, inputs=inputs)

    return FederationEndpoint(product, registry, _RuntimeHandler(),
                              consent_hook=consent_hook,
                              audit_log=audit_log)


# ----------------------------------------------------------------------
# HTTP server (stdlib)
# ----------------------------------------------------------------------

def make_federation_server(endpoint, host="127.0.0.1", port=0,
                           auth_token=None):
    """Threading HTTP server over an endpoint (not yet serving).

    Routes: ``GET /health``, ``GET /federation/contracts``,
    ``POST /federation/call``. When ``auth_token`` is set, the
    federation routes require ``Authorization: Bearer <token>``
    (constant-time compare). Returns the server; ``server.url`` and
    ``server.endpoint`` are attached. Caller starts/stops it
    (``serve_forever`` in a thread / ``shutdown``), mirroring
    ``whole.hosted``.
    """
    if auth_token is not None and (
            not isinstance(auth_token, str) or not auth_token):
        raise FederationError(
            "transport_failure",
            "auth_token must be a non-empty string or None (an empty "
            "token must not silently mean 'no auth')")

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 30

        def log_message(self, *args):
            pass

        def _send(self, status, payload):
            body = json.dumps(payload, default=str).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _authed(self):
            if not auth_token:
                return True
            import hmac as _hmac
            auth = self.headers.get("Authorization", "")
            token = auth[7:].strip() \
                if auth.lower().startswith("bearer ") else ""
            return _hmac.compare_digest(token, auth_token)

        def do_GET(self):
            path = urllib.parse.urlparse(self.path).path.rstrip("/") \
                or "/"
            if path == "/health":
                return self._send(200, {"ok": True,
                                        "product": endpoint.product,
                                        "format": FORMAT})
            if not self._authed():
                return self._send(401, {"ok": False, "error": {
                    "code": "unauthenticated",
                    "message": "missing or invalid bearer token"}})
            if path == "/federation/contracts":
                return self._send(200, {
                    "ok": True, "product": endpoint.product,
                    "contracts": endpoint.registry.list()})
            return self._send(404, {"ok": False, "error": {
                "code": "not_found", "message": "unknown route"}})

        def do_POST(self):
            path = urllib.parse.urlparse(self.path).path.rstrip("/") \
                or "/"
            if path != "/federation/call":
                self.close_connection = True
                return self._send(404, {"ok": False, "error": {
                    "code": "not_found", "message": "unknown route"}})
            if not self._authed():
                self.close_connection = True
                return self._send(401, {"ok": False, "error": {
                    "code": "unauthenticated",
                    "message": "missing or invalid bearer token"}})
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if length < 0 or length > _MAX_BODY:
                self.close_connection = True
                return self._send(413, {"ok": False, "error": {
                    "code": "too_large",
                    "message": "request body too large"}})
            raw = self.rfile.read(length) if length else b""
            try:
                request = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return self._send(400, {"ok": False, "error": {
                    "code": "validation_failed",
                    "message": "body is not valid JSON"}})
            result = endpoint.handle(request)
            status = 200 if result.get("ok") else {
                "contract_unknown": 404, "contract_mismatch": 409,
                "validation_failed": 422, "consent_denied": 403,
            }.get((result.get("error") or {}).get("code"), 502)
            return self._send(status, result)

    server = ThreadingHTTPServer((host, port), Handler)
    server.endpoint = endpoint
    server.url = f"http://{host}:{server.server_address[1]}"
    return server
