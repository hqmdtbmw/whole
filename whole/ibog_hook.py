"""iBOG flagship hook: Whole product <-> iBOG-ready bundle (local only).

Lane 4 of Whole v1.0.0-rc5. This module is the Whole-side prototype of
the flagship integration designed in
``~/workspace/goals/agent-native-whole-system-programming-language/files/IBOG-FLAGSHIP.md``
(repo copy: ``docs/IBOG.md``). It does **not** touch iBOG software,
open a socket, sign up for anything, or publish anything. It converts
one checked Whole product into a single self-describing JSON bundle
that an iBOG environment could later import, host, sync and verify,
and converts such a bundle back into the Whole graph it came from,
refusing anything that does not re-validate.

Bundle shape (``format: "whole.ibog.bundle"``, ``bundle_version: 1``)::

    {
      "format": "whole.ibog.bundle",
      "bundle_version": 1,
      "product": {"name", "outcome", "non_goals", "targets"},
      "toolchain": {"whole_version", "graph_version",
                    "checker": {"error_count", "warning_count",
                                "diagnostics": [...]}},
      "graph": {"version", "nodes": [...]},        # canonical graph
      "source": "<.whole text>" | None,
      "operations_manifest": {
          "mcp": {... export_mcp_manifest dict ...},
          "operations": [{name, actor, input, effect, failure,
                          offline, money, consent_required,
                          consent_nodes}, ...]},
      "consent_policy": {
          "default_deny": true,
          "consents": [{name, actor, operations, limits, ...}],
          "policies": [{name, rule, ...}],
          "budgets": [...], "unknowns": [...],
          "money_operations": [...],
          "money_operations_without_consent": [...]},
      "demo_data": {"synthetic": true, "note": ...,
                    "entities": {EntityName: [row, ...]}},
      "hosting_hints": {"targets", "surfaces", "actors",
                        "runtime": "whole", "sync": ..., "registry": ...},
      "integrity": {"algorithm": "sha256",
                    "graph_sha256", "operations_manifest_sha256",
                    "consent_policy_sha256", "demo_data_sha256",
                    "source_sha256" | None, "bundle_sha256"}
    }

Rules, mirroring the rest of Whole:

- Export refuses a graph with checker errors (fragments do not ship);
  warnings (open unknowns, money without consent, ...) are carried in
  the bundle, never hidden. ``strict=True`` refuses warnings too.
- Import re-runs the checker on the bundled graph, cross-checks the
  manifest and consent summary against the graph, verifies every
  SHA-256, and rejects raw secret-shaped values anywhere in the
  bundle (references such as ``env:NAME`` are allowed, values are not).
- Export is deterministic: no timestamps, canonical JSON hashing, so
  the same product always produces a byte-identical bundle. That is
  what makes hosted registry verification (re-export and compare)
  possible later.
- Demo data is synthetic by construction and labelled as such; it is
  generated from entity field types, never copied from a real store.

Entry points: :func:`export_bundle`, :func:`validate_bundle`,
:func:`import_bundle`, file helpers :func:`export_file` /
:func:`import_file`, and :func:`main` (``python3 -m whole.ibog_hook
export|validate|import ...``). Wiring ``main`` into ``whole/cli.py``
as e.g. ``whole ibog-export`` is a coordinator step; this module is
deliberately usable without it. Standard library only.
"""
import copy
import hashlib
import json
import math
import os
import re
import sys

from . import __version__
from .checker import check as _check, errors as _errors
from .interchange import export_mcp_manifest
from .parser import ParseError, by_kind, parse

__all__ = [
    "BUNDLE_FORMAT", "BUNDLE_VERSION", "IbogBundleError",
    "export_bundle", "validate_bundle", "import_bundle",
    "export_file", "import_file", "bundle_to_json", "main",
    "CLI_SNIPPET",
]

BUNDLE_FORMAT = "whole.ibog.bundle"
BUNDLE_VERSION = 1
MAX_BUNDLE_BYTES = 4 * 1024 * 1024  # same cap as the CLI source loader

# Same money vocabulary the checker uses for W006/W009.
_MONEY_RE = re.compile(
    r"\b(pay|pays|paid|payment|payments|charge|charges|charged|refund|"
    r"refunds|payout|payouts|debit|billing)\b", re.I)
_SECRET_KEYS = {"password", "secret", "token", "api_key", "apikey",
                "private_key", "credential", "credentials",
                "access_token", "refresh_token", "auth_token"}
_SECRET_REF_RE = re.compile(r"^(env|vault|secret|ref):")

CLI_SNIPPET = """\
# Coordinator wiring for whole/cli.py (not applied by Lane 4; cli.py is
# shared across lanes). Add near the other early subcommand dispatches
# in main(), before the argparse parser is built:
#
#     if argv[:1] in (["ibog-export"], ["ibog-validate"], ["ibog-import"]):
#         from .ibog_hook import main as ibog_main
#         sub = {"ibog-export": "export", "ibog-validate": "validate",
#                "ibog-import": "import"}[argv[0]]
#         return ibog_main([sub] + argv[1:])
#
# and document in the CLI docstring:
#   whole ibog-export <file.whole> [--out bundle.json] [--strict]
#   whole ibog-validate <bundle.json>
#   whole ibog-import <bundle.json> [--out graph.json]
"""


class IbogBundleError(ValueError):
    """A bundle (or product) that must not cross the iBOG boundary."""

    def __init__(self, code, message, repair, diagnostics=None):
        self.code = code
        self.message = message
        self.repair = repair
        self.diagnostics = diagnostics or []
        super().__init__(f"{code}: {message} Repair: {repair}")

    def to_dict(self):
        return {"code": self.code, "message": self.message,
                "repair": self.repair, "diagnostics": self.diagnostics}


def _diag(code, severity, message, repair):
    return {"code": code, "severity": severity, "node": None,
            "line": None, "message": message, "impact": [message],
            "repair": repair}


def _canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def _sha256(obj) -> str:
    if isinstance(obj, (bytes, bytearray)):
        return hashlib.sha256(bytes(obj)).hexdigest()
    return hashlib.sha256(_canonical(obj)).hexdigest()


def _as_list(value):
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _text(value):
    if value is None:
        return ""
    if isinstance(value, list):
        return "; ".join(str(v) for v in value)
    return str(value)


def _is_money_op(op):
    fields = op.get("fields", {})
    return bool(_MONEY_RE.search(
        f"{op.get('name', '')} {_text(fields.get('effect'))}"))


def _json_clean(value, path="demo_data"):
    """Reject non-JSON values (and NaN/inf) instead of mangling them."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise IbogBundleError(
                "IBOG006", f"{path} contains a non-finite number",
                "Use finite JSON numbers in demo data.")
        return value
    if isinstance(value, list):
        return [_json_clean(v, f"{path}[{i}]")
                for i, v in enumerate(value)]
    if isinstance(value, dict):
        out = {}
        for key, val in value.items():
            if not isinstance(key, str):
                raise IbogBundleError(
                    "IBOG006", f"{path} has a non-string key {key!r}",
                    "Demo data keys must be strings.")
            out[key] = _json_clean(val, f"{path}.{key}")
        return out
    raise IbogBundleError(
        "IBOG006", f"{path} contains a non-JSON value of type "
        f"{type(value).__name__}",
        "Pass demo data as plain JSON values (dict/list/str/num/bool).")


def _find_raw_secrets(node, path="bundle"):
    """Secret-shaped keys holding raw values, anywhere in the bundle."""
    found = []
    if isinstance(node, dict):
        for key, val in node.items():
            here = f"{path}.{key}"
            if (isinstance(key, str) and key.lower() in _SECRET_KEYS
                    and isinstance(val, str) and val
                    and not _SECRET_REF_RE.match(val)):
                found.append(here)
            found.extend(_find_raw_secrets(val, here))
    elif isinstance(node, list):
        for i, val in enumerate(node):
            found.extend(_find_raw_secrets(val, f"{path}[{i}]"))
    return found


# ---------------------------------------------------------------------------
# Demo data: synthetic rows derived from entity declarations only.
# ---------------------------------------------------------------------------

def _demo_value(field, type_name, entity, index, entity_names):
    lifecycle = _as_list(entity.get("fields", {}).get("lifecycle"))
    suffix = index + 1
    if field == "status" or type_name == "Status":
        return lifecycle[0] if lifecycle else "active"
    if type_name in entity_names:
        return f"demo-{type_name.lower()}-{suffix}"
    return {
        "Money": 2500 * suffix,          # minor units, demo only
        "Quantity": 3 * suffix,
        "Integer": suffix,
        "Decimal": 1.5 * suffix,
        "Boolean": True,
        "Date": "2027-01-04",
        "Time": "09:00",
        "DateTime": "2027-01-04T09:00:00Z",
        "TimeRange": "2027-01-04T09:00/2027-01-04T09:30",
        "Duration": "30m",
        "Email": f"demo{suffix}@example.invalid",
        "Phone": "+2340000000000",
        "Url": "https://example.invalid/demo",
        "Id": f"demo-{field}-{suffix}",
    }.get(type_name, f"demo-{field}-{suffix}")


def _demo_data(graph, rows_per_entity=2):
    entities = by_kind(graph, "entity")
    entity_names = {e["name"] for e in entities}
    out = {}
    for entity in entities:
        fields = _as_list(entity.get("fields", {}).get("fields"))
        types = entity.get("field_types", {})
        out[entity["name"]] = [
            {field: _demo_value(field, types.get(field), entity, i,
                                entity_names)
             for field in fields}
            for i in range(rows_per_entity)
        ]
    return {
        "synthetic": True,
        "note": ("Synthetic demo rows generated from entity field types "
                 "for preview/onboarding only. Not real customer data; "
                 "a hosted runtime must seed a fresh store or import "
                 "the owner's real data under their consent."),
        "entities": out,
    }


# ---------------------------------------------------------------------------
# Consent / policy summary: what an agent may do, stated before hosting.
# ---------------------------------------------------------------------------

def _consent_policy(graph):
    consents, policies, budgets, unknowns = [], [], [], []
    covered = {}  # operation name -> [consent node names]
    for node in by_kind(graph, "consent"):
        fields = node.get("fields", {})
        ops = [str(o) for o in _as_list(fields.get("operations"))]
        for op in ops:
            covered.setdefault(op, []).append(node["name"])
        consents.append({
            "name": node["name"],
            "actor": fields.get("actor"),
            "operations": ops,
            "limits": _text(fields.get("limits")),
            "revocable": _text(fields.get("revocable")) or None,
        })
    for node in by_kind(graph, "policy"):
        fields = node.get("fields", {})
        policies.append({"name": node["name"],
                         "rule": _text(fields.get("rule"))})
    for node in by_kind(graph, "budget"):
        fields = node.get("fields", {})
        budgets.append({"name": node["name"],
                        "metric": _text(fields.get("metric")),
                        "limit": _text(fields.get("limit")),
                        "currency": fields.get("currency")})
    for node in by_kind(graph, "unknown"):
        fields = node.get("fields", {})
        unknowns.append({
            "name": node["name"],
            "blocks": [str(b) for b in _as_list(fields.get("blocks"))],
            "question": _text(fields.get("question")),
            "safe_default": fields.get("safe_default"),
        })
    money_ops = [op["name"] for op in by_kind(graph, "operation")
                 if _is_money_op(op)]
    return {
        "default_deny": True,
        "note": ("An agent acting in iBOG may run an operation only as "
                 "its declared actor, inside a live consent grant "
                 "where one is required, and under these policies and "
                 "budgets. Money operations without a consent node "
                 "are listed explicitly and must gain one (or an "
                 "owner decision) before hosted money movement."),
        "consents": consents,
        "policies": policies,
        "budgets": budgets,
        "unknowns": unknowns,
        "money_operations": money_ops,
        "money_operations_without_consent": [
            name for name in money_ops if name not in covered],
    }, covered


def _operations_manifest(graph, covered):
    operations = []
    for op in by_kind(graph, "operation"):
        fields = op.get("fields", {})
        money = _is_money_op(op)
        consent_nodes = covered.get(op["name"], [])
        operations.append({
            "name": op["name"],
            "actor": fields.get("actor"),
            "input": [str(i) for i in _as_list(fields.get("input"))],
            "input_types": dict(op.get("input_types", {})),
            "effect": _text(fields.get("effect")),
            "failure": _text(fields.get("failure")),
            "offline": _text(fields.get("offline")) or None,
            "money": money,
            "consent_required": bool(money or consent_nodes),
            "consent_nodes": consent_nodes,
        })
    return {"mcp": export_mcp_manifest(graph), "operations": operations}


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

def export_bundle(source_or_graph, *, demo_data=None, strict=False,
                  rows_per_entity=2):
    """Export a checked Whole product as an iBOG-ready bundle dict.

    ``source_or_graph`` is ``.whole`` source text or a parsed graph.
    Raises :class:`IbogBundleError` on parse failure, checker errors
    (or warnings under ``strict=True``), non-JSON demo data, or raw
    secret-shaped values. Deterministic: same input, same bundle.
    """
    source = None
    if isinstance(source_or_graph, str):
        source = source_or_graph
        try:
            graph = parse(source)
        except ParseError as exc:
            raise IbogBundleError(
                "IBOG001", f"source does not parse: {exc.message}",
                "Fix the syntax; one canonical form per construct.",
                [exc.diagnostic()]) from exc
    elif isinstance(source_or_graph, dict) and isinstance(
            source_or_graph.get("nodes"), list):
        graph = copy.deepcopy(source_or_graph)
    else:
        raise IbogBundleError(
            "IBOG001", "export_bundle needs .whole source text or a "
            "parsed graph dict with a nodes list",
            "Pass the product source or whole.parser.parse(source).")

    diags = _check(graph)
    errs = _errors(diags)
    if errs or (strict and diags):
        raise IbogBundleError(
            "IBOG002",
            f"product has {len(errs)} checker error(s)"
            + (f" and {len(diags) - len(errs)} warning(s) under "
               "strict=True" if strict and not errs else "")
            + "; fragments do not cross into iBOG",
            "Run the check-repair loop until 0 errors, then export.",
            diags)

    products = by_kind(graph, "product")
    if len(products) != 1:  # checker W001 covers 0; >1 is ambiguous here
        raise IbogBundleError(
            "IBOG002", f"expected exactly one product node, found "
            f"{len(products)}",
            "Declare one product per bundle; split multi-product "
            "graphs before export.", diags)
    product = products[0]
    pfields = product.get("fields", {})

    if demo_data is None:
        demo = _demo_data(graph, rows_per_entity=rows_per_entity)
    else:
        demo = {"synthetic": True,
                "note": "Caller-supplied demo data, labelled synthetic.",
                "entities": _json_clean(demo_data)}

    consent_policy, covered = _consent_policy(graph)
    bundle = {
        "format": BUNDLE_FORMAT,
        "bundle_version": BUNDLE_VERSION,
        "product": {
            "name": product["name"],
            "outcome": _text(pfields.get("outcome")),
            "non_goals": [str(v) for v in
                          _as_list(pfields.get("non_goals"))],
            "targets": [str(v) for v in _as_list(pfields.get("targets"))],
        },
        "toolchain": {
            "whole_version": __version__,
            "graph_version": graph.get("version"),
            "checker": {
                "error_count": 0,
                "warning_count": len(diags),
                "diagnostics": diags,
            },
        },
        "graph": graph,
        "source": source,
        "operations_manifest": _operations_manifest(graph, covered),
        "consent_policy": consent_policy,
        "demo_data": demo,
        "hosting_hints": {
            "runtime": "whole",
            "targets": [str(v) for v in _as_list(pfields.get("targets"))],
            "actors": [a["name"] for a in by_kind(graph, "actor")],
            "surfaces": [s["name"] for s in by_kind(graph, "surface")],
            "sync": ("hosted sync of runtime events; identity and "
                     "consent revocation win over stale grants"),
            "registry": ("verify this bundle by re-exporting the graph "
                         "and comparing bundle_sha256 before listing"),
        },
    }
    secrets = _find_raw_secrets(bundle)
    if secrets:
        raise IbogBundleError(
            "IBOG005", "bundle would carry raw secret-shaped value(s) "
            f"at {', '.join(secrets)}",
            "Replace secret values with references (env:NAME, "
            "vault:path); secrets never travel in a bundle.")
    bundle["integrity"] = {
        "algorithm": "sha256",
        "graph_sha256": _sha256(bundle["graph"]),
        "operations_manifest_sha256": _sha256(
            bundle["operations_manifest"]),
        "consent_policy_sha256": _sha256(bundle["consent_policy"]),
        "demo_data_sha256": _sha256(bundle["demo_data"]),
        "source_sha256": (_sha256(source.encode("utf-8"))
                          if source is not None else None),
        "bundle_sha256": _sha256(bundle),
    }
    return bundle


def bundle_to_json(bundle):
    """Canonical pretty JSON for a bundle (stable key order)."""
    return json.dumps(bundle, indent=2, sort_keys=True,
                      ensure_ascii=False, allow_nan=False) + "\n"


# ---------------------------------------------------------------------------
# Validate / import
# ---------------------------------------------------------------------------

def _graph_without_lines(graph):
    stripped = copy.deepcopy(graph)
    for node in stripped.get("nodes", []):
        node.pop("line", None)
    return stripped


def validate_bundle(bundle):
    """Validate a bundle dict; never raises for malformed input.

    Returns ``{ok, errors, warnings, product, operation_count,
    checker_warning_count}`` where errors/warnings are diagnostics
    with exact repairs. A bundle is importable iff ``ok`` is true.
    """
    errors, warnings = [], []

    def err(code, message, repair):
        errors.append(_diag(code, "error", message, repair))

    if not isinstance(bundle, dict):
        err("IBOG003", "bundle is not a JSON object",
            "Pass the dict produced by export_bundle / bundle JSON.")
        return {"ok": False, "errors": errors, "warnings": warnings,
                "product": None, "operation_count": 0,
                "checker_warning_count": 0}
    if bundle.get("format") != BUNDLE_FORMAT:
        err("IBOG003", f"format is {bundle.get('format')!r}, expected "
            f"{BUNDLE_FORMAT!r}",
            "Only whole.ibog.bundle files import through this hook.")
    if bundle.get("bundle_version") != BUNDLE_VERSION:
        err("IBOG003", f"bundle_version is "
            f"{bundle.get('bundle_version')!r}; this hook reads "
            f"version {BUNDLE_VERSION}",
            "Re-export with a current Whole toolchain, or upgrade the "
            "importer; never guess at a newer bundle shape.")

    secrets = _find_raw_secrets(bundle)
    if secrets:
        err("IBOG005", "raw secret-shaped value(s) at "
            + ", ".join(secrets),
            "Remove secret values; carry references (env:NAME, "
            "vault:path) only, and rotate anything that travelled.")

    graph = bundle.get("graph")
    if not isinstance(graph, dict) or not isinstance(
            graph.get("nodes"), list):
        err("IBOG003", "bundle.graph.nodes is missing or not a list",
            "Re-export the product; the canonical graph is mandatory.")
        graph = {"version": None, "nodes": []}
    nodes_ok = True
    for node in graph["nodes"]:
        if not isinstance(node, dict) or not all(
                isinstance(node.get(k), str)
                for k in ("id", "kind", "name")) \
                or not isinstance(node.get("fields"), dict):
            err("IBOG003", f"malformed graph node: {node!r:.120}",
                "Nodes need string id/kind/name and a fields object; "
                "re-export rather than hand-editing the graph.")
            nodes_ok = False
            break
    if not nodes_ok:
        # The checker assumes well-formed nodes; a malformed graph is
        # refused here rather than crashing the importer.
        graph = {"version": graph.get("version"), "nodes": []}

    checker_diags = []
    if graph["nodes"]:
        checker_diags = _check(graph)
        for diag in _errors(checker_diags):
            errors.append(diag)
        warnings.extend(d for d in checker_diags
                        if d["severity"] != "error")

    products = by_kind(graph, "product") if graph["nodes"] else []
    product_name = products[0]["name"] if len(products) == 1 else None
    if graph["nodes"] and len(products) != 1:
        err("IBOG003", f"graph has {len(products)} product node(s), "
            "expected exactly one",
            "One bundle, one product; split and re-export.")
    declared = bundle.get("product")
    if not isinstance(declared, dict) or (
            product_name and declared.get("name") != product_name):
        err("IBOG004", "bundle.product does not match the graph's "
            "product node",
            "Re-export; the header must describe the graph it carries.")

    operations = by_kind(graph, "operation") if graph["nodes"] else []
    op_names = [op["name"] for op in operations]
    manifest = bundle.get("operations_manifest")
    manifest_ops = (manifest.get("operations")
                    if isinstance(manifest, dict) else None)
    if not isinstance(manifest_ops, list) or [
            o.get("name") if isinstance(o, dict) else None
            for o in manifest_ops] != op_names:
        err("IBOG004", "operations_manifest does not list exactly the "
            "graph's operations, in order",
            "Re-export; iBOG must never host an operation the graph "
            "does not declare, or miss one it does.")
    else:
        for entry, op in zip(manifest_ops, operations):
            if entry.get("actor") != op.get("fields", {}).get("actor"):
                err("IBOG004", f"manifest actor for {op['name']} "
                    "disagrees with the graph",
                    "Re-export; actor permission comes from the graph.")
                break
    mcp_tools = []
    if isinstance(manifest, dict) and isinstance(manifest.get("mcp"), dict):
        mcp_tools = [t.get("name") for t in
                     manifest["mcp"].get("tools", [])
                     if isinstance(t, dict)]
    if mcp_tools != op_names:
        err("IBOG004", "MCP tool manifest does not match the graph's "
            "operations",
            "Re-export; every operation is one agent tool, no more, "
            "no fewer.")

    consent_policy = bundle.get("consent_policy")
    if not isinstance(consent_policy, dict):
        err("IBOG004", "consent_policy summary is missing",
            "Re-export; hosting without a consent/policy summary is "
            "refused.")
    elif graph["nodes"]:
        expected, _ = _consent_policy(graph)
        for key in ("consents", "policies", "budgets", "unknowns",
                    "money_operations",
                    "money_operations_without_consent"):
            if consent_policy.get(key) != expected[key]:
                err("IBOG004", f"consent_policy.{key} disagrees with "
                    "the graph",
                    "Re-export; consent and policy are read from the "
                    "graph, never edited in the bundle.")
                break
        if consent_policy.get("default_deny") is not True:
            err("IBOG004", "consent_policy.default_deny is not true",
                "Agent access is default-deny; re-export.")

    demo = bundle.get("demo_data")
    if not isinstance(demo, dict) or demo.get("synthetic") is not True \
            or not isinstance(demo.get("entities"), dict):
        err("IBOG004", "demo_data must be present and labelled "
            "synthetic",
            "Re-export; unlabelled data must never be seeded as demo.")
    elif graph["nodes"]:
        entity_fields = {
            e["name"]: set(_as_list(e.get("fields", {}).get("fields")))
            for e in by_kind(graph, "entity")}
        for entity_name, rows in demo["entities"].items():
            if entity_name not in entity_fields:
                err("IBOG004", f"demo_data names undeclared entity "
                    f"{entity_name!r}",
                    "Demo rows only for declared entities; re-export.")
                break
            if not isinstance(rows, list) or any(
                    not isinstance(row, dict)
                    or not set(row) <= entity_fields[entity_name]
                    for row in rows):
                err("IBOG004", f"demo_data rows for {entity_name} use "
                    "undeclared fields",
                    "Demo rows carry declared fields only; re-export.")
                break

    source = bundle.get("source")
    if source is not None:
        if not isinstance(source, str):
            err("IBOG004", "bundle.source is not text",
                "Source is the .whole text or null; re-export.")
        else:
            try:
                reparsed = parse(source)
            except ParseError as exc:
                err("IBOG004", f"bundle.source does not parse: "
                    f"{exc.message}", "Re-export from checked source.")
            else:
                if _graph_without_lines(reparsed) != \
                        _graph_without_lines(graph):
                    err("IBOG004", "bundle.source parses to a different "
                        "graph than bundle.graph",
                        "Re-export; source and graph must be one "
                        "product, not two.")

    integrity = bundle.get("integrity")
    if not isinstance(integrity, dict) \
            or integrity.get("algorithm") != "sha256":
        err("IBOG005", "integrity block missing or not sha256",
            "Re-export; unverifiable bundles do not import.")
    else:
        checks = {
            "graph_sha256": bundle.get("graph"),
            "operations_manifest_sha256": bundle.get("operations_manifest"),
            "consent_policy_sha256": bundle.get("consent_policy"),
            "demo_data_sha256": bundle.get("demo_data"),
        }
        for key, value in checks.items():
            try:
                actual = _sha256(value)
            except (TypeError, ValueError):
                actual = None
            if integrity.get(key) != actual:
                err("IBOG005", f"integrity.{key} does not match the "
                    "bundle contents (tampered or stale)",
                    "Re-export from the checked product; never patch "
                    "a bundle by hand.")
        expected_source_hash = (_sha256(source.encode("utf-8"))
                                if isinstance(source, str) else None)
        if integrity.get("source_sha256") != expected_source_hash:
            err("IBOG005", "integrity.source_sha256 does not match "
                "bundle.source",
                "Re-export; source and graph must travel together.")
        unsigned = {k: v for k, v in bundle.items() if k != "integrity"}
        try:
            actual_bundle_hash = _sha256(unsigned)
        except (TypeError, ValueError):
            actual_bundle_hash = None
        if integrity.get("bundle_sha256") != actual_bundle_hash:
            err("IBOG005", "integrity.bundle_sha256 does not match the "
                "bundle contents (tampered or stale)",
                "Re-export from the checked product; a registry must "
                "reject this bundle as-is.")

    return {"ok": not errors, "errors": errors, "warnings": warnings,
            "product": product_name,
            "operation_count": len(op_names),
            "checker_warning_count": len(
                [d for d in checker_diags if d["severity"] != "error"])}


def import_bundle(bundle):
    """Validate and unpack a bundle back into Whole-side pieces.

    Accepts a bundle dict or its JSON text. Raises
    :class:`IbogBundleError` (with every diagnostic) if validation
    fails. On success returns ``{graph, source, product,
    operations_manifest, consent_policy, demo_data, validation}`` —
    exactly what a hosted runtime needs to start from the graph.
    """
    if isinstance(bundle, (str, bytes)):
        if isinstance(bundle, bytes):
            if len(bundle) > MAX_BUNDLE_BYTES:
                raise IbogBundleError(
                    "IBOG003", "bundle exceeds the 4MiB cap",
                    "Split the product or raise the cap deliberately "
                    "in the importer, never silently.")
            bundle = bundle.decode("utf-8")
        try:
            bundle = json.loads(bundle)
        except json.JSONDecodeError as exc:
            raise IbogBundleError(
                "IBOG003", f"bundle is not valid JSON: {exc}",
                "Pass bundle JSON produced by export_bundle.") from exc
    validation = validate_bundle(bundle)
    if not validation["ok"]:
        first = validation["errors"][0]
        raise IbogBundleError(
            first["code"],
            f"bundle refused: {len(validation['errors'])} error(s); "
            f"first: {first['message']}",
            first["repair"], validation["errors"])
    return {
        "graph": copy.deepcopy(bundle["graph"]),
        "source": bundle.get("source"),
        "product": copy.deepcopy(bundle["product"]),
        "operations_manifest": copy.deepcopy(
            bundle["operations_manifest"]),
        "consent_policy": copy.deepcopy(bundle["consent_policy"]),
        "demo_data": copy.deepcopy(bundle["demo_data"]),
        "validation": validation,
    }


# ---------------------------------------------------------------------------
# File helpers + CLI entry (coordinator wires this into whole/cli.py)
# ---------------------------------------------------------------------------

def export_file(source_path, out_path=None, *, strict=False):
    """Export a ``.whole`` file to a bundle; optionally write JSON."""
    if os.path.getsize(source_path) > MAX_BUNDLE_BYTES:
        raise IbogBundleError(
            "IBOG001", f"{source_path}: source exceeds 4MiB cap",
            "Split the product; one bundle per product.")
    with open(source_path, encoding="utf-8") as f:
        source = f.read()
    if any(line.strip().startswith("use ")
           for line in source.splitlines()):
        raise IbogBundleError(
            "IBOG001", "source uses registry capabilities (use lines) "
            "that this hook does not expand",
            "Expand first (whole check/build path) or export the "
            "expanded graph via export_bundle(graph); a bundle must "
            "carry the whole product, not unresolved references.")
    bundle = export_bundle(source, strict=strict)
    if out_path:
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(bundle_to_json(bundle))
    return bundle


def import_file(bundle_path):
    """Read, validate and unpack a bundle JSON file."""
    if os.path.getsize(bundle_path) > MAX_BUNDLE_BYTES:
        raise IbogBundleError(
            "IBOG003", f"{bundle_path}: bundle exceeds the 4MiB cap",
            "Refuse oversized bundles; investigate before raising.")
    with open(bundle_path, encoding="utf-8") as f:
        return import_bundle(f.read())


def main(argv=None):
    """``export|validate|import`` — local files only, no network."""
    argv = list(sys.argv[1:] if argv is None else argv)
    usage = ("usage: python3 -m whole.ibog_hook "
             "export <file.whole> [--out bundle.json] [--strict]\n"
             "       python3 -m whole.ibog_hook validate <bundle.json>\n"
             "       python3 -m whole.ibog_hook import <bundle.json> "
             "[--out graph.json]")
    if not argv or argv[0] not in ("export", "validate", "import") \
            or len(argv) < 2:
        print(usage, file=sys.stderr)
        return 2
    command, path, rest = argv[0], argv[1], argv[2:]
    out = None
    if "--out" in rest:
        idx = rest.index("--out")
        if idx + 1 >= len(rest):
            print(usage, file=sys.stderr)
            return 2
        out = rest[idx + 1]
    try:
        if command == "export":
            bundle = export_file(path, out, strict="--strict" in rest)
            summary = {"product": bundle["product"]["name"],
                       "operations": len(
                           bundle["operations_manifest"]["operations"]),
                       "checker_warnings": bundle["toolchain"]
                       ["checker"]["warning_count"],
                       "money_operations_without_consent": bundle[
                           "consent_policy"]
                       ["money_operations_without_consent"],
                       "bundle_sha256": bundle["integrity"]
                       ["bundle_sha256"],
                       "written": out}
            print(bundle_to_json(bundle) if out is None
                  else json.dumps(summary, indent=2, sort_keys=True))
            return 0
        if command == "validate":
            with open(path, encoding="utf-8") as f:
                result = validate_bundle(json.loads(f.read()))
            print(json.dumps(result, indent=2, sort_keys=True,
                             default=str))
            return 0 if result["ok"] else 1
        imported = import_file(path)
        graph_json = json.dumps(imported["graph"], indent=2,
                                sort_keys=True) + "\n"
        if out:
            with open(out, "w", encoding="utf-8") as f:
                f.write(graph_json)
            print(json.dumps(
                {"product": imported["validation"]["product"],
                 "operations": imported["validation"]["operation_count"],
                 "checker_warnings": imported["validation"]
                 ["checker_warning_count"], "written": out},
                indent=2, sort_keys=True))
        else:
            print(graph_json, end="")
        return 0
    except (IbogBundleError, OSError, json.JSONDecodeError) as exc:
        detail = exc.to_dict() if isinstance(exc, IbogBundleError) \
            else {"code": "IBOG000", "message": str(exc),
                  "repair": "Check the path and file contents."}
        print(json.dumps(detail, indent=2, sort_keys=True),
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
