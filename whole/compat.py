"""Compatibility layer for the Whole v1 freeze (stdlib only).

Three things live here, and nothing else in the toolchain needs to
change for them to work:

1. **Graph schema versioning.** The canonical graph JSON is frozen at
   schema ``1.0`` (``schema/whole-graph.schema.json``). Pre-1.0 graphs
   carry no ``schema_version`` and either no ``version`` or the legacy
   wire version ``"0.1"`` that ``whole.parser.parse`` still emits.
   :func:`detect_version` recognises all of those shapes (dict, JSON
   text, or ``.whole`` source), :func:`migrate_graph` normalises any
   of them to the frozen v1 shape without mutating its input, and
   :func:`validate_compatibility` reports structured diagnostics
   instead of guessing.

   The legacy wire field ``version: "0.1"`` is deliberately *kept* in
   migrated graphs: every pre-1.0 consumer already reads it, and the
   frozen schema still pins it, so a migrated graph validates against
   both the old and the new schema. ``schema_version: "1.0"`` is the
   authoritative version from v1 on; readers must accept its absence
   (pre-1.0) forever within 1.x.

2. **A deprecation registry** for CLI commands/flags, Python API
   names and MCP tool names. A name is only deprecated once it is
   registered here with ``since`` / ``remove_in`` / ``replacement``;
   :func:`check_deprecated` then emits a :class:`DeprecationWarning`
   and returns a structured diagnostic in the same shape the checker
   uses (``code``/``severity``/``message``/``impact``/``repair``).
   Policy lives in ``docs/COMPATIBILITY.md``: deprecations are
   announced in a minor release and removed no earlier than the next
   major.

3. Nothing is registered as deprecated yet. Legacy spellings that
   exist today (for example ``--single-file``) keep working in 1.x;
   retiring one starts with a registry entry, never a silent removal.

This module is intentionally not wired into ``whole/cli.py`` or
``whole/mcp_server.py`` yet; the integration point is one
``check_deprecated(name, surface=...)`` call at each dispatch site.
"""
import copy
import functools
import json
import re
import warnings

from .parser import KINDS

__all__ = [
    "SCHEMA_VERSION", "LEGACY_WIRE_VERSION", "LEGACY_SCHEMA_VERSIONS",
    "SUPPORTED_SCHEMA_VERSIONS", "CompatError", "parse_version",
    "detect_version", "detect_version_detail", "is_compatible",
    "compatibility_report", "validate_compatibility",
    "assert_compatible", "migrate_graph", "migrate_graph_json",
    "WholeDeprecationWarning", "Deprecation", "DeprecationRegistry",
    "DEPRECATIONS", "register_deprecated", "check_deprecated",
    "deprecated_names", "deprecated",
]

#: Frozen graph schema version for the whole 1.x line.
SCHEMA_VERSION = "1.0"
#: Wire value of the legacy ``version`` field, kept for old consumers.
LEGACY_WIRE_VERSION = "0.1"
#: Schema versions that predate the freeze and migrate forward.
LEGACY_SCHEMA_VERSIONS = ("0.1",)
#: Every schema version this toolchain can read (after migration).
SUPPORTED_SCHEMA_VERSIONS = LEGACY_SCHEMA_VERSIONS + (SCHEMA_VERSION,)

_VERSION_RE = re.compile(r"^(\d+)\.(\d+)(?:\.(\d+))?$")
# Optional source pragma, a plain comment so old parsers ignore it:
#   # whole-schema: 1.0
_SOURCE_PRAGMA_RE = re.compile(
    r"^\s*(?:#|//)\s*(?:whole-schema|schema_version)\s*[:=]\s*"
    r"(\d+\.\d+(?:\.\d+)?)\s*$", re.MULTILINE)

# Field keys whose canonical value is a list; a bare scalar in a legacy
# graph is normalised to a one-item list.
_LIST_FIELDS = {
    "targets", "non_goals", "fields", "lifecycle", "input", "steps",
    "journeys", "actors", "operations", "blocks", "components",
    "contract", "tiebreaks", "group_by", "aggregate", "sort",
    "compensation", "requires",
}
# Legacy field aliases -> canonical key (checker/formatter already
# accept the alias spellings; the frozen graph stores one spelling).
_FIELD_ALIASES = {"inputs": "input", "outputs": "output"}
_NODE_KEYS = {"id", "kind", "name", "extends", "fields", "line",
              "field_types", "field_modifiers",
              "input_types", "input_modifiers"}
_TOP_KEYS = {"schema_version", "version", "nodes"}


def _diagnostic(code, severity, message, impact, repair, **extra):
    diag = {"code": code, "severity": severity, "node": None,
            "line": None, "message": message,
            "impact": list(impact), "repair": repair}
    diag.update(extra)
    return diag


class CompatError(ValueError):
    """Incompatible or unmigratable graph; carries structured diagnostics."""

    def __init__(self, diagnostics):
        if isinstance(diagnostics, dict):
            diagnostics = [diagnostics]
        self.diagnostics = list(diagnostics)
        super().__init__("; ".join(d["message"] for d in self.diagnostics))


def parse_version(text):
    """Parse ``"1.0"``/``"1.0.0"`` to a comparable ``(major, minor, patch)``.

    Raises :class:`CompatError` on anything else -- versions are never
    guessed.
    """
    if not isinstance(text, str) or not _VERSION_RE.match(text.strip()):
        raise CompatError(_diagnostic(
            "COMPAT001", "error", f"unrecognised version {text!r}",
            ["compatibility cannot be decided"],
            "Use a dotted numeric version such as '0.1' or '1.0'."))
    parts = [int(p) for p in text.strip().split(".")]
    return tuple(parts + [0] * (3 - len(parts)))


def _version_of_dict(graph):
    """(declared_version_or_None, origin) for a graph dict."""
    if graph.get("schema_version") is not None:
        return graph["schema_version"], "schema_version"
    if graph.get("version") is not None:
        return graph["version"], "version"
    return None, None


def detect_version_detail(graph_or_source):
    """Detect the schema version of a graph dict, JSON text or source.

    Returns ``{"version", "declared", "origin", "legacy"}`` where
    ``version`` is the effective schema version: a graph with no
    version fields at all is a pre-1.0 graph and reports ``"0.1"``
    with ``declared=False``. ``.whole`` source may declare
    ``# whole-schema: X.Y`` as a comment pragma; without one it is
    likewise pre-1.0. Malformed input raises :class:`CompatError`.
    """
    value = graph_or_source
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8")
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("{"):
            try:
                value = json.loads(text)
            except json.JSONDecodeError as exc:
                raise CompatError(_diagnostic(
                    "COMPAT002", "error",
                    f"graph JSON does not parse: {exc}",
                    ["version cannot be detected"],
                    "Pass a graph dict, valid graph JSON, or .whole source."))
        else:
            m = _SOURCE_PRAGMA_RE.search(value)
            if m:
                parse_version(m.group(1))
                return {"version": m.group(1), "declared": True,
                        "origin": "source-pragma",
                        "legacy": m.group(1) in LEGACY_SCHEMA_VERSIONS}
            return {"version": LEGACY_WIRE_VERSION, "declared": False,
                    "origin": None, "legacy": True}
    if not isinstance(value, dict):
        raise CompatError(_diagnostic(
            "COMPAT002", "error",
            f"expected a graph dict, JSON text or .whole source, "
            f"got {type(value).__name__}",
            ["version cannot be detected"],
            "Pass a graph dict, valid graph JSON, or .whole source."))
    declared, origin = _version_of_dict(value)
    if declared is None:
        return {"version": LEGACY_WIRE_VERSION, "declared": False,
                "origin": None, "legacy": True}
    parse_version(declared)  # raises on garbage, never guesses
    return {"version": declared, "declared": True, "origin": origin,
            "legacy": declared in LEGACY_SCHEMA_VERSIONS}


def detect_version(graph_or_source):
    """Effective schema version string; see :func:`detect_version_detail`."""
    return detect_version_detail(graph_or_source)["version"]


def _version_diagnostics(version):
    """Diagnostics for a detected version (empty means fully current)."""
    parsed = parse_version(version)
    if version == SCHEMA_VERSION:
        return []
    if version in LEGACY_SCHEMA_VERSIONS:
        return [_diagnostic(
            "COMPAT010", "warning",
            f"pre-1.0 graph (schema {version}); migrate to "
            f"{SCHEMA_VERSION} with whole.compat.migrate_graph",
            ["graph still reads correctly; it just predates the freeze"],
            "Run migrate_graph(graph) and store the result; the legacy "
            "version field is preserved for old consumers.")]
    if parsed[0] == 1:
        # 1.x minor additions are backward compatible by policy.
        return [_diagnostic(
            "COMPAT011", "warning",
            f"graph schema {version} is newer than the frozen "
            f"{SCHEMA_VERSION}; unknown optional fields are preserved",
            ["this toolchain reads the graph but may ignore newer fields"],
            "Upgrade the toolchain, or accept that newer optional "
            "fields are carried through untouched.")]
    return [_diagnostic(
        "COMPAT012", "error",
        f"graph schema {version} is not supported by this toolchain "
        f"(reads {', '.join(SUPPORTED_SCHEMA_VERSIONS)} and 1.x)",
        ["the graph cannot be read safely"],
        "Migrate the graph with a toolchain that supports its schema, "
        "or re-export it at schema 1.0.")]


def validate_compatibility(graph):
    """Structured diagnostics for a graph dict; ``[]`` means current v1.

    A legacy graph yields one warning (it migrates cleanly); an
    unsupported future major or a malformed shape yields errors.
    This checks the *envelope* (version, node shape) only -- scope
    rules remain the checker's job (``whole.checker.check``).
    """
    if not isinstance(graph, dict):
        return [_diagnostic(
            "COMPAT002", "error",
            f"graph must be a dict, got {type(graph).__name__}",
            ["graph cannot be read"],
            "Pass the dict produced by whole.parser.parse or graph JSON.")]
    try:
        detail = detect_version_detail(graph)
    except CompatError as exc:
        return exc.diagnostics
    diags = _version_diagnostics(detail["version"])
    for key in sorted(set(graph) - _TOP_KEYS):
        diags.append(_diagnostic(
            "COMPAT020", "warning", f"unknown top-level graph key {key!r}",
            ["key is preserved by migration but ignored by this toolchain"],
            "Remove the key, or keep it knowing 1.x readers ignore it."))
    nodes = graph.get("nodes")
    if not isinstance(nodes, list):
        diags.append(_diagnostic(
            "COMPAT021", "error", "graph 'nodes' must be a list",
            ["graph cannot be read"],
            "Provide nodes as a list of node dicts (possibly empty)."))
        return diags
    for index, node in enumerate(nodes):
        where = f"nodes[{index}]"
        if not isinstance(node, dict):
            diags.append(_diagnostic(
                "COMPAT022", "error", f"{where} must be a dict",
                ["node cannot be read"],
                "Each node is {id, kind, name, extends, fields, line}."))
            continue
        kind, name = node.get("kind"), node.get("name")
        if kind is not None and kind not in KINDS:
            diags.append(_diagnostic(
                "COMPAT023", "error",
                f"{where} has unknown kind {kind!r}",
                ["construct is outside the frozen 1.x set"],
                f"Use one of: {', '.join(sorted(KINDS))}."))
        if kind and name and node.get("id") not in (None, f"{kind}:{name}"):
            diags.append(_diagnostic(
                "COMPAT024", "error",
                f"{where} id {node.get('id')!r} does not match "
                f"'{kind}:{name}'",
                ["references by id would not resolve"],
                "Set id to 'kind:Name', or drop it and let "
                "migrate_graph derive it."))
        if "fields" in node and not isinstance(node["fields"], dict):
            diags.append(_diagnostic(
                "COMPAT025", "error", f"{where} 'fields' must be a dict",
                ["node fields cannot be read"],
                "Fields are a map of snake_case key to string/list value."))
        for key in sorted(set(node) - _NODE_KEYS):
            diags.append(_diagnostic(
                "COMPAT026", "warning",
                f"{where} has unknown node key {key!r}",
                ["key is preserved by migration but ignored in 1.x"],
                "Remove the key, or keep it knowing 1.x readers ignore it."))
    return diags


def compatibility_report(graph):
    """Machine-readable summary: version, migratability, diagnostics."""
    try:
        detail = detect_version_detail(graph)
    except CompatError as exc:
        return {"ok": False, "version": None, "declared": False,
                "schema_version": SCHEMA_VERSION, "migratable": False,
                "diagnostics": exc.diagnostics}
    diags = validate_compatibility(graph)
    errors = [d for d in diags if d["severity"] == "error"]
    return {"ok": not errors, "version": detail["version"],
            "declared": detail["declared"], "origin": detail["origin"],
            "legacy": detail["legacy"],
            "schema_version": SCHEMA_VERSION,
            "migratable": not errors, "diagnostics": diags}


def is_compatible(graph):
    """True when the graph reads (possibly after migration) in 1.x."""
    return compatibility_report(graph)["ok"]


def assert_compatible(graph):
    """Return ``graph`` or raise :class:`CompatError` with diagnostics."""
    errors = [d for d in validate_compatibility(graph)
              if d["severity"] == "error"]
    if errors:
        raise CompatError(errors)
    return graph


def _scalar_text(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _normalise_item(item):
    # Inside a list, items are strings; a repeated key collects a
    # list of values, so one level of nesting is preserved as-is.
    if isinstance(item, list):
        return [_normalise_item(sub) for sub in item]
    return "" if item is None else _scalar_text(item)


def _normalise_value(key, value):
    if isinstance(value, list):
        return [_normalise_item(item) for item in value]
    if value is None:
        return [] if key in _LIST_FIELDS else ""
    text = _scalar_text(value)
    return [text] if key in _LIST_FIELDS else text


def _normalise_node(node, index):
    if not isinstance(node, dict):
        raise CompatError(_diagnostic(
            "COMPAT022", "error", f"nodes[{index}] must be a dict",
            ["node cannot be migrated"],
            "Each node is {id, kind, name, extends, fields, line}."))
    node = copy.deepcopy(node)
    kind, name = node.get("kind"), node.get("name")
    if (not kind or not name) and isinstance(node.get("id"), str) \
            and ":" in node["id"]:
        id_kind, id_name = node["id"].split(":", 1)
        kind = kind or id_kind
        name = name or id_name
    if not kind or not name:
        raise CompatError(_diagnostic(
            "COMPAT027", "error",
            f"nodes[{index}] needs kind and name (or an id 'kind:Name')",
            ["node identity cannot be derived"],
            "Declare the node kind and PascalCase name explicitly."))
    if kind not in KINDS:
        raise CompatError(_diagnostic(
            "COMPAT023", "error", f"nodes[{index}] has unknown kind {kind!r}",
            ["construct is outside the frozen 1.x set"],
            f"Use one of: {', '.join(sorted(KINDS))}."))
    fields = node.get("fields")
    if fields is None:
        fields = {}
    if not isinstance(fields, dict):
        raise CompatError(_diagnostic(
            "COMPAT025", "error", f"nodes[{index}] 'fields' must be a dict",
            ["node fields cannot be migrated"],
            "Fields are a map of snake_case key to string/list value."))
    normalised = {}
    for key, value in fields.items():
        canonical = _FIELD_ALIASES.get(key, key)
        value = _normalise_value(canonical, value)
        if canonical in normalised:
            prev = normalised[canonical]
            prev_list = prev if isinstance(prev, list) else [prev]
            add = value if isinstance(value, list) else [value]
            normalised[canonical] = prev_list + \
                [item for item in add if item not in prev_list]
        else:
            normalised[canonical] = value
    out = {"id": f"{kind}:{name}", "kind": kind, "name": name,
           "extends": node.get("extends") or None,
           "fields": normalised,
           "line": node["line"] if isinstance(node.get("line"), int)
                   and node["line"] >= 1 else index + 1}
    for key in ("field_types", "input_types"):
        if isinstance(node.get(key), dict) and node[key]:
            out[key] = {str(k): _scalar_text(v)
                        for k, v in node[key].items()}
    for key in ("field_modifiers", "input_modifiers"):
        if isinstance(node.get(key), dict) and node[key]:
            out[key] = {str(k): ([_scalar_text(i) for i in v]
                                 if isinstance(v, list)
                                 else [_scalar_text(v)])
                        for k, v in node[key].items()}
    for key, value in node.items():  # preserve unknown keys (1.x rule)
        if key not in out and key not in _NODE_KEYS:
            out[key] = value
    return out


def migrate_graph(graph, *, to_version=SCHEMA_VERSION):
    """Return ``graph`` normalised to the frozen v1 shape (new dict).

    Accepts pre-1.0 graphs (no version fields, or ``version: "0.1"``),
    current v1 graphs (idempotent), and 1.x graphs with unknown
    optional fields (preserved). Legacy shapes normalised: missing
    ``extends``/``fields``/``line``/``id`` derived, ``inputs``/
    ``outputs`` aliases folded to ``input``/``output``, scalar values
    for list fields wrapped, non-string scalars rendered as their
    Whole text form. The input is never mutated. Unsupported future
    majors and malformed nodes raise :class:`CompatError`; migration
    never guesses a node identity.
    """
    if to_version != SCHEMA_VERSION:
        raise CompatError(_diagnostic(
            "COMPAT013", "error",
            f"migration target {to_version!r} is not supported; the "
            f"frozen schema is {SCHEMA_VERSION}",
            ["graph was left unchanged"],
            f"Migrate to {SCHEMA_VERSION}; downgrades are not offered."))
    if not isinstance(graph, dict):
        raise CompatError(_diagnostic(
            "COMPAT002", "error",
            f"graph must be a dict, got {type(graph).__name__}",
            ["graph cannot be migrated"],
            "Pass the dict produced by whole.parser.parse or graph JSON."))
    detail = detect_version_detail(graph)
    blocking = [d for d in _version_diagnostics(detail["version"])
                if d["severity"] == "error"]
    if blocking:
        raise CompatError(blocking)
    nodes = graph.get("nodes")
    if not isinstance(nodes, list):
        raise CompatError(_diagnostic(
            "COMPAT021", "error", "graph 'nodes' must be a list",
            ["graph cannot be migrated"],
            "Provide nodes as a list of node dicts (possibly empty)."))
    out = {"schema_version": SCHEMA_VERSION,
           "version": LEGACY_WIRE_VERSION,
           "nodes": [_normalise_node(node, i)
                     for i, node in enumerate(nodes)]}
    for key, value in graph.items():  # preserve unknown keys (1.x rule)
        if key not in out:
            out[key] = copy.deepcopy(value)
    return out


def migrate_graph_json(text):
    """Parse graph JSON text and migrate it; see :func:`migrate_graph`."""
    try:
        graph = json.loads(text)
    except (json.JSONDecodeError, TypeError) as exc:
        raise CompatError(_diagnostic(
            "COMPAT002", "error", f"graph JSON does not parse: {exc}",
            ["graph cannot be migrated"],
            "Pass valid graph JSON text."))
    return migrate_graph(graph)


# ---------------------------------------------------------------------------
# Deprecation registry (CLI / API / MCP names)
# ---------------------------------------------------------------------------

class WholeDeprecationWarning(DeprecationWarning):
    """A registered Whole name was used after its deprecation."""


SURFACES = ("cli", "api", "mcp")


class Deprecation:
    """One registered deprecation: name, surface, since/remove_in/replacement."""

    __slots__ = ("name", "surface", "since", "remove_in",
                 "replacement", "message")

    def __init__(self, name, *, surface="api", since, remove_in,
                 replacement=None, message=None):
        if surface not in SURFACES:
            raise CompatError(_diagnostic(
                "DEP010", "error",
                f"deprecation surface {surface!r} is not one of {SURFACES}",
                ["deprecation was not registered"],
                "Register against the surface users actually touch: "
                "'cli', 'api' or 'mcp'."))
        if not name or not isinstance(name, str):
            raise CompatError(_diagnostic(
                "DEP011", "error", "deprecated name must be a non-empty string",
                ["deprecation was not registered"],
                "Name the exact command, flag, function or tool."))
        if parse_version(since) >= parse_version(remove_in):
            raise CompatError(_diagnostic(
                "DEP012", "error",
                f"{name!r}: remove_in ({remove_in}) must be after "
                f"since ({since})",
                ["deprecation was not registered"],
                "Announce in a minor release; remove no earlier than "
                "the next major (docs/COMPATIBILITY.md)."))
        self.name = name
        self.surface = surface
        self.since = since
        self.remove_in = remove_in
        self.replacement = replacement
        self.message = message

    def diagnostic(self, *, current_version=None):
        removed = current_version is not None and \
            parse_version(current_version) >= parse_version(self.remove_in)
        repair = (f"Use {self.replacement} instead."
                  if self.replacement else
                  "No replacement: stop using it before "
                  f"{self.remove_in}.")
        message = self.message or (
            f"{self.surface} name {self.name!r} is deprecated since "
            f"{self.since} and will be removed in {self.remove_in}"
            + (f"; use {self.replacement} instead"
               if self.replacement else ""))
        return _diagnostic(
            "DEP002" if removed else "DEP001",
            "error" if removed else "warning", message,
            [f"{self.name!r} stops working in {self.remove_in}"],
            repair, surface=self.surface, name=self.name,
            since=self.since, remove_in=self.remove_in,
            replacement=self.replacement)

    def to_dict(self):
        return {"name": self.name, "surface": self.surface,
                "since": self.since, "remove_in": self.remove_in,
                "replacement": self.replacement,
                "message": self.message}

    def __repr__(self):
        return (f"Deprecation({self.name!r}, surface={self.surface!r}, "
                f"since={self.since!r}, remove_in={self.remove_in!r}, "
                f"replacement={self.replacement!r})")


class DeprecationRegistry:
    """Registry of deprecated names, keyed by (surface, name)."""

    def __init__(self):
        self._entries = {}

    def register(self, name, *, surface="api", since, remove_in,
                 replacement=None, message=None, replace=False):
        entry = Deprecation(name, surface=surface, since=since,
                            remove_in=remove_in, replacement=replacement,
                            message=message)
        key = (surface, name)
        if key in self._entries and not replace:
            raise CompatError(_diagnostic(
                "DEP013", "error",
                f"{surface} name {name!r} is already registered as "
                f"deprecated since {self._entries[key].since}",
                ["existing deprecation was kept"],
                "Update the existing entry (replace=True) instead of "
                "registering twice."))
        self._entries[key] = entry
        return entry

    def get(self, name, surface=None):
        if surface is not None:
            return self._entries.get((surface, name))
        matches = [e for (s, n), e in self._entries.items() if n == name]
        return matches[0] if len(matches) == 1 else None

    def check(self, name, surface=None, *, warn=True,
              current_version=None, stacklevel=2):
        """Diagnostic for a deprecated name, else ``None``.

        Emits :class:`WholeDeprecationWarning` (a
        ``DeprecationWarning``) unless ``warn=False``. With
        ``current_version`` at or past ``remove_in`` the diagnostic
        severity is ``error``: the name is due for removal.
        """
        entry = self.get(name, surface)
        if entry is None:
            return None
        diag = entry.diagnostic(current_version=current_version)
        if warn:
            warnings.warn(diag["message"], WholeDeprecationWarning,
                          stacklevel=stacklevel + 1)
        return diag

    def names(self, surface=None):
        return sorted(n for (s, n) in self._entries
                      if surface is None or s == surface)

    def all(self):
        return [self._entries[key].to_dict()
                for key in sorted(self._entries)]

    def clear(self):
        self._entries.clear()

    def __len__(self):
        return len(self._entries)

    def __contains__(self, key):
        return key in self._entries


#: Process-wide registry. Starts empty: nothing is deprecated in 1.0.
DEPRECATIONS = DeprecationRegistry()


def register_deprecated(name, **kwargs):
    """Register a deprecation in the process-wide registry."""
    return DEPRECATIONS.register(name, **kwargs)


def check_deprecated(name, surface=None, **kwargs):
    """Check a name against the process-wide registry (warns + diagnostic)."""
    kwargs.setdefault("stacklevel", 2)
    return DEPRECATIONS.check(name, surface, **kwargs)


def deprecated_names(surface=None):
    return DEPRECATIONS.names(surface)


def deprecated(*, since, remove_in, replacement=None, surface="api",
               name=None, registry=None):
    """Decorator: register a Python API name and warn on every call."""
    reg = registry if registry is not None else DEPRECATIONS

    def wrap(fn):
        entry_name = name or fn.__qualname__
        if (surface, entry_name) not in reg:
            reg.register(entry_name, surface=surface, since=since,
                         remove_in=remove_in, replacement=replacement)

        @functools.wraps(fn)
        def inner(*args, **kwargs):
            reg.check(entry_name, surface, stacklevel=2)
            return fn(*args, **kwargs)
        return inner
    return wrap
