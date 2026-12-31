"""Interchange: compatibility with everything that already exists.

Whole v1.0.0-rc1, Lane 8. ``whole/interop.py`` already covers OpenAPI
import and eject-to-code. This module covers the rest of the existing
world, in both directions, standard library only, no network:

Importers (existing format -> ``.whole`` source + graph)::

    import_sql(text)           SQL DDL CREATE TABLE (+ CREATE [UNIQUE] INDEX)
    import_graphql(text)       GraphQL SDL (type/input/enum/query/mutation)
    import_protobuf(text)      Protocol Buffers (message/enum/service/rpc)
    import_json_schema(doc)    JSON Schema (dict or JSON string)
    import_csv(text, ...)      CSV header + sample rows, types inferred

Exporters (Whole graph or ``.whole`` source -> existing format)::

    export_openapi(graph)      OpenAPI 3.0.3 dict (round-trips through
                               whole.interop.import_openapi)
    export_graphql(graph)      GraphQL SDL string
    export_sql(graph)          SQL DDL string (re-importable by import_sql)
    export_typescript(graph)   TypeScript declarations (.d.ts) string
    export_mcp_manifest(graph) MCP tool manifest dict
    export_a2a_agent_card(g)   A2A agent card dict

Legacy adapter (wrap an existing system as Whole operations)::

    validate_adapter(spec)     -> ADAPT0xx diagnostics
    adapter_to_whole(spec)     -> import-result dict (.whole source)
    adapter_from_graph(graph)  -> adapter spec dict
    LegacyAdapter(spec, transport=None).call(...)  runtime-shaped stub;
                               the transport is injected, this module
                               itself never opens a socket.

Every importer returns the same result dict::

    {"format": "sql", "source": "<.whole text>", "graph": {...}|None,
     "diagnostics": [ {code, severity, node, line, message, impact,
                        repair}, ... ],
     "entities": ["User", ...], "operations": ["CreateUser", ...]}

Importers never raise for malformed input: a format that cannot be
read comes back with ``source == ""``, ``graph is None`` and at least
one ``severity == "error"`` diagnostic (codes ``IX0xx``) naming the
exact problem and repair. Anything lossy-but-recoverable (a dropped
index, a JSON column flattened to Text, an unmapped scalar) is a
``warning`` diagnostic, never a silent guess. Successfully imported
source is labelled with ``imported default`` placeholders exactly like
``interop.import_openapi`` and checks with 0 checker errors (open
``unknown`` blocks warn by design). Exporters raise
:class:`InterchangeError` only when handed something that is not a
graph at all.

Fidelity notes that matter for round-trips: provenance is kept in
ordinary node fields the checker tolerates -- ``source: "sql:users"``
(original table), ``primary_key: "id"``, ``references: "author_id ->
Author.id"``, ``source: "graphql:mutation createPet"``,
``source_enums: "status:PetStatus"`` -- and the exporters read them
back. See docs/INTERCHANGE.md for the per-format mapping tables and
the honest limits of each direction.
"""
import csv as _csv
import io
import json
import re
from datetime import datetime, timezone

from . import typed as _typed
from .checker import check as _check
from .parser import ParseError, parse as _parse

__all__ = [
    "InterchangeError", "import_sql", "import_graphql", "import_protobuf",
    "import_proto", "import_json_schema", "import_csv", "import_format",
    "export_openapi", "export_graphql", "export_sql", "export_typescript",
    "export_mcp_manifest", "export_a2a_agent_card", "export_a2a_manifest",
    "export_format", "validate_adapter", "adapter_to_whole",
    "adapter_from_graph", "LegacyAdapter", "IMPORTERS", "EXPORTERS",
    "CLI_SNIPPET",
]


class InterchangeError(ValueError):
    """An exporter/adapter was handed something it cannot read at all."""


# ---------------------------------------------------------------------------
# Diagnostics + small shared helpers
# ---------------------------------------------------------------------------

def _diag(code, severity, message, repair, node=None, line=None):
    return {"code": code, "severity": severity, "node": node,
            "line": line, "message": message,
            "impact": ["import is incomplete or lossy"]
            if severity == "warning" else ["nothing was imported"],
            "repair": repair}


def _as_list(value):
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _text(value):
    if value is None:
        return ""
    if isinstance(value, list):
        return " ".join(str(v) for v in value)
    return str(value)


def _clean(value, limit=300):
    """One-line prose safe inside a quoted .whole string."""
    text = re.sub(r"\s+", " ", _text(value)).strip()
    text = text.replace('"', "'").replace("\\", "/")
    return text[:limit - 1].rstrip() + "…" if len(text) > limit else text


def _snake(name):
    text = re.sub(r"[^A-Za-z0-9]+", "_", _text(name)).strip("_")
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", text)
    text = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", "_", text)
    return re.sub(r"_+", "_", text).lower() or "value"


def _pascal(name):
    parts = [p for p in re.split(r"[^A-Za-z0-9]+", _text(name)) if p]
    words = []
    for part in parts:
        words.extend(re.findall(
            r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+", part)
            or [part])
    out = "".join(w[:1].upper() + w[1:] for w in words)
    if not out or out[0].isdigit():
        out = "Imported" + out
    return out


def _singular(word):
    if word.endswith("ies") and len(word) > 3:
        return word[:-3] + "y"
    if word.endswith(("ses", "xes", "ches", "shes")):
        return word[:-2]
    if word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def _unique(name, taken):
    candidate, n = name, 2
    while candidate in taken:
        candidate = f"{name}{n}"
        n += 1
    taken.add(candidate)
    return candidate


_MONEY_RE = re.compile(
    r"\b(pay|pays|paid|payment|payments|charge|charges|charged|refund|"
    r"refunds|payout|payouts|debit|billing|checkout)\b", re.I)
_MONEY_FIELD_RE = re.compile(
    r"(^|_)(price|amount|balance|total|cost|fee|salary|wage)(_|$)")


def _is_money(*texts):
    joined = " ".join(_text(t) for t in texts)
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", joined)
    return bool(_MONEY_RE.search(spaced))


def _field_name(raw, diagnostics, where):
    """A snake_case .whole field name; renames are reported, not silent."""
    name = _snake(raw)
    if name and name[0].isdigit():
        name = "f_" + name
    if name != str(raw):
        diagnostics.append(_diag(
            "IX090", "warning",
            f"{where}: field {raw!r} renamed to {name!r} "
            "(Whole field names are snake_case)",
            "Rename it back only if you also rename every reference; "
            "the original name is kept in a source comment."))
    return name


# ---------------------------------------------------------------------------
# The shared import IR and the .whole renderer
#
# Entity IR:    {name, fields: [{name, type, modifiers}], lifecycle,
#                invariants, privacy, source, primary_key, references,
#                source_enums, comment}
# Operation IR: {name, actor, inputs: [{name, type, modifiers}], effect,
#                failure, offline, source, comment, money}
# ---------------------------------------------------------------------------

def _field(name, type_name="Text", modifiers=()):
    mods = []
    for mod in modifiers:
        if mod and mod not in mods:
            mods.append(mod)
    if "required" in mods and "optional" in mods:
        mods.remove("optional")
    return {"name": name, "type": type_name or "Text", "modifiers": mods}


def _spec_text(field):
    text = f"{field['name']}: {field['type']}"
    if field["modifiers"]:
        text += " " + " ".join(field["modifiers"])
    return text


def _finalise_entity(entity):
    """Guarantee the checker contract: status field, lifecycle, invariants."""
    fields = entity.setdefault("fields", [])
    seen, deduped = set(), []
    for field in fields:
        if field["name"] not in seen:
            seen.add(field["name"])
            deduped.append(field)
    entity["fields"] = deduped
    if not deduped:
        deduped.append(_field("id", "Id", ["required", "unique"]))
    status = next((f for f in deduped if f["name"] == "status"), None)
    # No status field is synthesized when the source had none: the
    # lifecycle is still declared, and SQL/GraphQL/JSON round-trips
    # keep exactly the columns/fields they started with.
    if status is not None and status["type"] != "Status":
        # A status enum becomes the lifecycle; the field itself is Status
        # (anything else is a W016 warning and loses lifecycle checks).
        if status["type"].startswith("Enum["):
            values = [v.strip() for v in
                      status["type"][5:-1].split(",") if v.strip()]
            if values and not entity.get("lifecycle"):
                entity["lifecycle"] = values
        status["type"] = "Status"
    if not entity.get("lifecycle"):
        entity["lifecycle"] = ["active", "archived"]
    entity["lifecycle"] = [_snake(s) for s in entity["lifecycle"]]
    invariants = entity.setdefault("invariants", [])
    unique_fields = [f["name"] for f in deduped
                     if "unique" in f["modifiers"]]
    for name in unique_fields:
        text = f"{name} is unique"
        if not any(name in inv and "unique" in inv for inv in invariants):
            invariants.append(text)
    required = [f["name"] for f in deduped
                if "required" in f["modifiers"]]
    if required and not any("required fields" in inv
                            for inv in invariants):
        invariants.append(
            "required fields (" + ", ".join(required) +
            ") are always present (imported)")
    if not invariants:
        invariants.append("records are never silently overwritten "
                          "(imported default, review)")
    entity.setdefault(
        "privacy",
        "visible only to authenticated ApiUser actors "
        "(imported default, review before launch)")
    return entity


def _create_operation(entity, taken_ops):
    """A write path for an entity no imported operation creates (W022)."""
    inputs = []
    for field in entity["fields"]:
        if field["name"] in ("id", "status", "created_at", "updated_at"):
            continue
        inputs.append(_field(field["name"], field["type"],
                             [m for m in field["modifiers"]
                              if m in ("required", "optional")]))
    if not inputs:
        inputs = [_field("note", "Text", ["optional"])]
    return {
        "name": _unique("Create" + entity["name"], taken_ops),
        "actor": "ApiUser", "inputs": inputs,
        "effect": f"create {entity['name']} with status "
                  f"{entity['lifecycle'][0]}",
        "failure": "CreateFailed: show the error, keep the entered "
                   "data, offer retry (imported default)",
        "offline": "queue the request on device and reconcile on "
                   "reconnect (imported default)",
        "source": "synthesized: create operation so the entity has a "
                  "write path; replace with the real operation",
        "money": _is_money(entity["name"]),
    }


def _render(fmt_label, product_name, outcome, entities, operations,
            diagnostics, extra_blocks=(), actors=("ApiUser",),
            unknowns=(), header_lines=()):
    """Render the IR as .whole source that checks with 0 errors."""
    for entity in entities:
        _finalise_entity(entity)
    entity_names = {e["name"] for e in entities}
    taken_ops = {op["name"] for op in operations}
    created = set()
    for op in operations:
        match = re.search(r"\bcreate\s+(?:a\s+|an\s+|the\s+|new\s+)?(\w+)",
                          op["effect"], re.I)
        if match and match.group(1) in entity_names:
            created.add(match.group(1))
        op.setdefault("actor", actors[0])
        op.setdefault("failure",
                      "RequestFailed: show the error, keep the entered "
                      "data, offer retry (imported default)")
        op.setdefault("offline",
                      "queue the request and reconcile on reconnect "
                      "(imported default)")
        if not op.get("inputs"):
            op["inputs"] = [_field("request_id", "Id", ["optional"])]
            op["source"] = ((op.get("source") or "synthesized")
                            + "; no inputs in source")
        op["money"] = op.get("money") or _is_money(
            op["name"], op["effect"])
    for entity in entities:
        if entity["name"] not in created:
            operations.append(_create_operation(entity, taken_ops))
    money_ops = [op["name"] for op in operations if op["money"]]

    lines = [f"# Imported from {fmt_label} by whole.interchange.",
             "# Anything marked 'imported default' is a placeholder a",
             "# human must review; undecidable scope is an explicit",
             "# unknown block, never a silent guess."]
    lines += [f"# {line}" for line in header_lines]
    lines += ["",
              f"product {_pascal(product_name)} {{",
              f'  outcome: "{_clean(outcome)}"',
              "  non_goals: [inventing_scope_beyond_the_imported_source]",
              "  targets: [web, server, agent_mcp]",
              "}", ""]
    for actor in actors:
        lines.append(f"actor {actor}")
    lines.append("")
    for entity in entities:
        if entity.get("comment"):
            lines.append(f"# {_clean(entity['comment'])}")
        lines.append(f"entity {entity['name']} {{")
        lines.append("  fields: [" + ", ".join(
            _spec_text(f) for f in entity["fields"]) + "]")
        lines.append("  lifecycle: [" +
                     ", ".join(entity["lifecycle"]) + "]")
        for invariant in entity["invariants"]:
            lines.append(f'  invariant: "{_clean(invariant)}"')
        lines.append(f'  privacy: "{_clean(entity["privacy"])}"')
        if entity.get("source"):
            lines.append(f'  source: "{_clean(entity["source"])}"')
        if entity.get("primary_key"):
            lines.append(f'  primary_key: "{entity["primary_key"]}"')
        for ref in entity.get("references") or []:
            lines.append(f'  references: "{_clean(ref)}"')
        for enum_src in entity.get("source_enums") or []:
            lines.append(f'  source_enums: "{_clean(enum_src)}"')
        lines += ["}", ""]
    for op in operations:
        if op.get("comment"):
            lines.append(f"# {_clean(op['comment'])}")
        lines += [f"operation {op['name']} {{",
                  f"  actor: {op['actor']}",
                  "  input: [" + ", ".join(
                      _spec_text(f) for f in op["inputs"]) + "]",
                  f'  effect: "{_clean(op["effect"])}"',
                  f'  failure: "{_clean(op["failure"])}"',
                  f'  offline: "{_clean(op["offline"])}"']
        if op.get("source"):
            lines.append(f'  source: "{_clean(op["source"])}"')
        lines += ["}", ""]
    lines += list(extra_blocks)
    steps = ", ".join(op["name"] for op in operations)
    lines += [
        "# Imported wiring so the product is whole, not fragments.",
        "journey ImportedFlow {",
        f"  steps: [{steps}]",
        '  empty: "nothing here yet: explain what will appear and offer '
        'the first action, never a dead end (imported default)"',
        '  error: "the request was refused: show its message, keep '
        'entered data, offer retry (imported default)"',
        '  offline: "show last synced data honestly and queue writes '
        'for reconnect (imported default)"',
        "}", "",
        "design ImportedDesign {",
        '  palette: "plain white ground, near-black ink, one blue '
        'accent (imported placeholder, decide for real)"',
        '  type: "one readable sans for headlines and body; five sizes '
        'maximum (imported placeholder)"',
        '  voice: "direct and plain; every label says what happens next '
        '(imported placeholder)"',
        '  motion: "fast and physical; confirmation lands with weight '
        '(imported placeholder)"',
        '  background: "#FFFFFF"',
        '  ink: "#111111"',
        '  accent: "#0057B8"',
        '  font: "system-ui, sans-serif"',
        "}", "",
        "surface WebApp {",
        "  journeys: [ImportedFlow]",
        "  design: ImportedDesign",
        f"  actors: [{', '.join(actors)}]",
        "}", "",
        "policy Access {",
        '  rule: "authenticated ApiUser actors only until real actors '
        'and permissions are decided (imported default)"',
        "}", "",
    ]
    if money_ops:
        lines += [
            "policy Money {",
            '  rule: "every payment audited; idempotent charges; '
            'refunds need a named human approver (imported default)"',
            "}", "",
            "consent PaymentConsent {",
            f"  actor: {actors[0]}",
            f"  operations: [{', '.join(money_ops)}]",
            '  limits: "only the amount the user confirmed, revocable '
            'anytime (imported default)"',
            "}", "",
        ]
    all_unknowns = list(unknowns) + [
        ("AuthModel", [op["name"] for op in operations],
         "Who are the real actors and how do they sign in? The "
         "imported source declares shapes, not people or roles; "
         "ApiUser is only a placeholder.",
         "authenticated_api_user_only"),
        ("ReviewImportedDefaults", ["WebApp"],
         "Which imported defaults are wrong for this product: entity "
         "lifecycles without a status enum, privacy, the single "
         "ImportedFlow journey, and the placeholder design decisions?",
         "keep_imported_defaults_until_reviewed"),
    ]
    if money_ops:
        all_unknowns.append((
            "PaymentProvider", money_ops,
            "Which payment provider actually moves the money, in "
            "which currency, and who approves refunds? The imported "
            "shape alone cannot decide this.",
            "record_only_no_real_charge"))
    for name, blocks, question, safe_default in all_unknowns:
        lines += [f"unknown {name} {{",
                  f"  blocks: [{', '.join(blocks)}]",
                  f'  question: "{_clean(question)}"',
                  f"  safe_default: {safe_default}",
                  "}", ""]
    return "\n".join(lines), operations


def _result(fmt, source, entities, operations, diagnostics):
    """Parse + check the rendered source; checker errors become IX099."""
    graph = None
    if source:
        try:
            graph = _parse(source)
        except ParseError as exc:  # pragma: no cover - renderer bug guard
            diagnostics.append(_diag(
                "IX099", "error",
                f"imported source does not parse: {exc}",
                "Report this as an interchange bug with the input."))
            return {"format": fmt, "source": "", "graph": None,
                    "diagnostics": diagnostics, "entities": [],
                    "operations": []}
        failed = False
        for diag in _check(graph):
            if diag.get("severity") == "error":
                failed = True
                diagnostics.append(_diag(
                    "IX099", "error",
                    f"imported source fails the checker: "
                    f"{diag.get('code')} {diag.get('message')}",
                    diag.get("repair") or "Fix the imported source.",
                    node=diag.get("node"), line=diag.get("line")))
        if failed:  # fail closed: IX099 means nothing was imported
            return {"format": fmt, "source": "", "graph": None,
                    "diagnostics": diagnostics, "entities": [],
                    "operations": []}
    return {"format": fmt, "source": source, "graph": graph,
            "diagnostics": diagnostics,
            "entities": [e["name"] for e in entities],
            "operations": [op["name"] for op in operations]}


def _failed(fmt, diagnostics):
    return {"format": fmt, "source": "", "graph": None,
            "diagnostics": diagnostics, "entities": [], "operations": []}


def _effect_for_verb(name, entity, lifecycle=()):
    """Executable effect text for a named operation on an entity."""
    if entity is None:
        return (f"record the {name} request and return the result "
                "(imported; name the entity it touches on review)")
    verb = re.match(r"^(Create|Add|New|Register|Insert|Update|Edit|Set|"
                    r"Patch|Delete|Remove|Archive|Cancel|Get|List|Fetch|"
                    r"Read|Find)", name)
    word = verb.group(1).lower() if verb else ""
    if word in ("create", "add", "new", "register", "insert"):
        initial = lifecycle[0] if lifecycle else "active"
        return f"create {entity} with status {initial}"
    if word in ("delete", "remove", "archive", "cancel"):
        for state in ("archived", "deleted", "cancelled"):
            if state in lifecycle:
                return f"move {entity} to {state}"
        return f"mark {entity} deleted"
    if word in ("update", "edit", "set", "patch"):
        return f"update {entity} fields from the request"
    if word in ("get", "list", "fetch", "read", "find"):
        return f"read {entity} records and return them"
    return f"record the {name} request against {entity} and return " \
           "the result (imported)"


def _guard_input_conflicts(op, entities_by_name, diagnostics):
    """A create effect whose inputs fight the entity's field types is
    W017; downgrade that effect to an audited record, loudly."""
    match = re.search(r"\bcreate\s+(\w+)", op["effect"])
    if not match or match.group(1) not in entities_by_name:
        return
    entity = entities_by_name[match.group(1)]
    field_types = {f["name"]: f["type"] for f in entity["fields"]}
    for inp in op["inputs"]:
        declared = field_types.get(inp["name"])
        if declared and declared != inp["type"]:
            diagnostics.append(_diag(
                "IX091", "warning",
                f"operation {op['name']}: input {inp['name']} is "
                f"{inp['type']} but {entity['name']}.{inp['name']} is "
                f"{declared}; effect downgraded to an audited record",
                "Align the input type with the entity field, then "
                "restore the create effect."))
            op["effect"] = (f"record the {op['name']} request against "
                            f"{entity['name']} and return the result "
                            "(imported; input types conflict, review)")
            return


# ---------------------------------------------------------------------------
# Import: SQL DDL -> .whole
# ---------------------------------------------------------------------------

_SQL_TYPES = {
    "int": "Integer", "integer": "Integer", "bigint": "Integer",
    "smallint": "Integer", "tinyint": "Integer", "mediumint": "Integer",
    "serial": "Integer", "bigserial": "Integer", "smallserial": "Integer",
    "int2": "Integer", "int4": "Integer", "int8": "Integer",
    "decimal": "Decimal", "numeric": "Decimal", "float": "Decimal",
    "double": "Decimal", "real": "Decimal", "money": "Money",
    "varchar": "Text", "char": "Text", "character": "Text",
    "text": "Text", "clob": "Text", "nvarchar": "Text", "nchar": "Text",
    "boolean": "Boolean", "bool": "Boolean",
    "date": "Date", "time": "Time", "timestamp": "DateTime",
    "datetime": "DateTime", "timestamptz": "DateTime",
    "uuid": "Id", "interval": "Duration",
}
_SQL_LOSSY = {"json", "jsonb", "blob", "bytea", "xml", "array", "set",
              "geometry", "point", "inet", "cidr", "macaddr", "tsvector"}


def _split_top(text, separator=","):
    """Split on separators not nested in () or quotes."""
    parts, depth, cur, quote = [], 0, "", None
    for ch in text:
        if quote:
            cur += ch
            if ch == quote:
                quote = None
            continue
        if ch in "'\"`":
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        if ch == separator and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    if cur.strip():
        parts.append(cur)
    return parts


def _sql_ident(raw):
    raw = raw.strip().strip(",")
    raw = re.sub(r"^(?:\"([^\"]+)\"|`([^`]+)`|\[([^\]]+)\])$",
                 lambda m: m.group(1) or m.group(2) or m.group(3), raw)
    if "." in raw:                      # schema.table -> table
        raw = raw.rsplit(".", 1)[-1].strip('"`[]')
    return raw


def _sql_statements(text):
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    text = re.sub(r"--[^\n]*", " ", text)
    return [s.strip() for s in _split_top(text, ";") if s.strip()]


def import_sql(text, product_name="ImportedDatabase"):
    """Import SQL DDL (CREATE TABLE / CREATE [UNIQUE] INDEX) as .whole.

    Tables become entities (singularised PascalCase; the original table
    name is kept in ``source: "sql:<table>"`` so export_sql restores
    it), columns become typed fields, PRIMARY KEY / UNIQUE / NOT NULL
    become ``unique`` / ``required`` modifiers plus invariants, and
    FOREIGN KEY / REFERENCES become entity-typed fields with a
    ``references:`` provenance line. A ``status`` ENUM or CHECK ... IN
    list becomes the lifecycle. Each entity gets a synthesized
    ``Create<Entity>`` operation. Non-DDL statements are dropped with a
    warning diagnostic each; no CREATE TABLE at all is an error.
    """
    diagnostics = []
    if not isinstance(text, str) or not text.strip():
        return _failed("sql", [_diag(
            "IX001", "error", "SQL input is empty",
            "Pass DDL text containing at least one CREATE TABLE.")])
    tables = {}          # raw table name -> entity IR (insertion order)
    pending_fk = []      # (entity, column, ref_table, ref_column)
    pending_unique = []  # (raw table, [columns]) from CREATE UNIQUE INDEX
    taken_entities = set()

    for statement in _sql_statements(text):
        head = re.match(r"(?is)create\s+(unique\s+)?(table|index)\b",
                        statement)
        if not head:
            kind = statement.split(None, 2)
            diagnostics.append(_diag(
                "IX002", "warning",
                f"dropped non-table statement: "
                f"{' '.join(kind[:2]).upper()} ... (only CREATE TABLE "
                "and CREATE [UNIQUE] INDEX are imported)",
                "Import the schema first; data, views, triggers and "
                "procedures are modelled as operations by hand."))
            continue
        if head.group(2).lower() == "index":
            match = re.search(
                r"(?is)on\s+([\w.\"`\[\]]+)\s*\(([^)]*)\)", statement)
            if head.group(1) and match:
                cols = [_sql_ident(c.split()[0])
                        for c in _split_top(match.group(2))]
                pending_unique.append((_sql_ident(match.group(1)), cols))
            elif match:
                diagnostics.append(_diag(
                    "IX003", "warning",
                    "dropped a non-unique index (Whole has no index "
                    "construct; it is a storage decision, not scope)",
                    "Re-create performance indexes in the database; "
                    "uniqueness is what the graph must carry."))
            continue
        match = re.match(
            r"(?is)create\s+table\s+(?:if\s+not\s+exists\s+)?"
            r"([\w.\"`\[\]]+)\s*\((.*)\)\s*(?:engine|with|tablespace|"
            r"partition|as\b.*)?$", statement.strip())
        if not match:
            diagnostics.append(_diag(
                "IX004", "warning",
                f"could not parse CREATE TABLE statement: "
                f"{statement[:80]!r}...",
                "Use the plain form CREATE TABLE name (column type "
                "constraints, ...); exotic table options are dropped."))
            continue
        raw_table, body = _sql_ident(match.group(1)), match.group(2)
        entity_name = _unique(
            _pascal(_singular(_snake(raw_table))), taken_entities)
        entity = {"name": entity_name, "fields": [], "invariants": [],
                  "source": f"sql:{raw_table}",
                  "references": [], "comment":
                  f"imported from SQL table {raw_table}"}
        tables[raw_table] = entity
        by_column = {}
        primary_key, unique_sets = [], []

        for item in _split_top(body):
            item = item.strip()
            if not item:
                continue
            upper = item.upper()
            constraint = re.match(
                r"(?is)(?:constraint\s+[\w\"`]+\s+)?"
                r"(primary\s+key|unique|foreign\s+key|check|key|index|"
                r"exclude)\b\s*(?:[\w\"`]+\s*)?"
                r"\(([^()]*(?:\([^()]*\)[^()]*)*)\)\s*(.*)$", item)
            if constraint and not re.match(
                    r"(?is)(primary|unique|foreign|check|key|index|"
                    r"exclude|constraint)\b", item.split("(")[0]) is None:
                kind = re.sub(r"\s+", " ", constraint.group(1).lower())
                cols = [_sql_ident(c.split()[0])
                        for c in _split_top(constraint.group(2))
                        if c.strip()]
                rest = constraint.group(3) or ""
                if kind == "primary key":
                    primary_key = cols
                elif kind == "unique":
                    unique_sets.append(cols)
                elif kind == "foreign key":
                    ref = re.search(
                        r"(?is)references\s+([\w.\"`\[\]]+)\s*"
                        r"(?:\(([^)]*)\))?", rest)
                    if ref and cols:
                        pending_fk.append((
                            entity, cols[0], _sql_ident(ref.group(1)),
                            _sql_ident((ref.group(2) or "id")
                                       .split(",")[0])))
                elif kind == "check":
                    check_in = re.search(
                        r"(?is)([\w\"`]+)\s+in\s*\(([^)]*)\)", item)
                    if check_in:
                        col = _field_name(_sql_ident(check_in.group(1)),
                                          diagnostics, raw_table)
                        values = [_snake(v.strip().strip("'\""))
                                  for v in _split_top(check_in.group(2))]
                        if col == "status":
                            entity["lifecycle"] = values
                        entity.setdefault("_check_enums", {})[col] = values
                    else:
                        diagnostics.append(_diag(
                            "IX005", "warning",
                            f"{raw_table}: CHECK constraint not imported "
                            f"as an invariant: {item[:70]!r}",
                            "Restate it as an entity invariant in the "
                            "imported source."))
                else:
                    diagnostics.append(_diag(
                        "IX003", "warning",
                        f"{raw_table}: dropped {kind} clause (storage "
                        "detail, not scope)",
                        "Re-create it in the database if it matters."))
                continue
            column = re.match(
                r"(?is)^(\"[^\"]+\"|`[^`]+`|\[[^\]]+\]|[\w]+)\s+"
                r"([a-z]+(?:\s+(?:precision|varying|with|without))?)"
                r"\s*(\([^)]*\))?\s*(.*)$", item)
            if not column:
                diagnostics.append(_diag(
                    "IX006", "warning",
                    f"{raw_table}: could not parse column definition "
                    f"{item[:70]!r}; column dropped",
                    "Use 'name TYPE constraints' column definitions."))
                continue
            raw_col = _sql_ident(column.group(1))
            col = _field_name(raw_col, diagnostics, raw_table)
            type_words = column.group(2).lower().split()
            sql_type = type_words[0]
            if type_words[:2] == ["double", "precision"]:
                sql_type = "double"
            if type_words[:2] == ["character", "varying"]:
                sql_type = "varchar"
            if type_words[:2] == ["timestamp", "with"] or \
                    type_words[:2] == ["timestamp", "without"]:
                sql_type = "timestamp"
            rest = (column.group(4) or "")
            modifiers = []
            if sql_type == "enum":
                values = [_snake(v.strip().strip("'\""))
                          for v in _split_top(
                              (column.group(3) or "()")[1:-1])]
                if col == "status":
                    entity["lifecycle"] = values
                    whole_type = "Status"
                else:
                    whole_type = "Enum[" + ", ".join(values) + "]"
            elif sql_type in _SQL_TYPES:
                whole_type = _SQL_TYPES[sql_type]
                if whole_type == "Decimal" and \
                        _MONEY_FIELD_RE.search(col):
                    whole_type = "Money"
                if col == "email" and whole_type == "Text":
                    whole_type = "Email"
                if col in ("url", "website") and whole_type == "Text":
                    whole_type = "Url"
                if col == "status" and whole_type == "Text":
                    whole_type = "Status"
                if col == "id" and whole_type in ("Integer", "Text"):
                    whole_type = "Id"
            else:
                whole_type = "Text"
                diagnostics.append(_diag(
                    "IX007", "warning",
                    f"{raw_table}.{raw_col}: SQL type "
                    f"{sql_type.upper()} has no Whole type; imported "
                    "as Text" + (" (lossy)" if sql_type in _SQL_LOSSY
                                 else ""),
                    "Retype the field by hand if Text is wrong; "
                    "structured JSON/BLOB columns need a real entity."))
            if re.search(r"(?i)\bprimary\s+key\b", rest):
                primary_key = [raw_col]
            if re.search(r"(?i)\bunique\b", rest):
                modifiers.append("unique")
            if re.search(r"(?i)\bnot\s+null\b", rest):
                modifiers.append("required")
            elif re.search(r"(?i)\bnull\b", rest):
                modifiers.append("optional")
            else:
                modifiers.append("optional")
            check_in = re.search(
                r"(?is)check\s*\(\s*[\w\"']+\s+in\s*\(([^)]*)\)",
                item)
            if check_in:
                values = [_snake(v.strip().strip("'\""))
                          for v in _split_top(check_in.group(1))]
                if col == "status":
                    entity["lifecycle"] = values
                elif whole_type == "Text":
                    whole_type = "Enum[" + ", ".join(values) + "]"
            ref = re.search(r"(?is)references\s+([\w.\"`\[\]]+)\s*"
                            r"(?:\(([^)]*)\))?", rest)
            if ref:
                pending_fk.append((
                    entity, raw_col, _sql_ident(ref.group(1)),
                    _sql_ident((ref.group(2) or "id").split(",")[0])))
            field = _field(col, whole_type, modifiers)
            entity["fields"].append(field)
            by_column[raw_col] = field
            by_column[col] = field

        for col in primary_key:
            field = by_column.get(col) or by_column.get(_snake(col))
            if field:
                if len(primary_key) == 1 and \
                        "unique" not in field["modifiers"]:
                    field["modifiers"].append("unique")
                if "required" not in field["modifiers"]:
                    field["modifiers"].append("required")
                field["modifiers"] = [m for m in field["modifiers"]
                                      if m != "optional"]
        if primary_key:
            entity["primary_key"] = ", ".join(_snake(c)
                                              for c in primary_key)
            if len(primary_key) > 1:
                entity["invariants"].append(
                    " and ".join(_snake(c) for c in primary_key) +
                    " together are unique (composite primary key, "
                    "imported)")
        for cols in unique_sets:
            if len(cols) == 1:
                field = by_column.get(cols[0])
                if field and "unique" not in field["modifiers"]:
                    field["modifiers"].append("unique")
            else:
                entity["invariants"].append(
                    " and ".join(_snake(c) for c in cols) +
                    " together are unique (imported)")
        for col, values in (entity.pop("_check_enums", {}) or {}).items():
            field = by_column.get(col)
            if field and col != "status" and field["type"] == "Text":
                field["type"] = "Enum[" + ", ".join(values) + "]"
        entity["_by_column"] = by_column

    if not tables:
        diagnostics.append(_diag(
            "IX001", "error",
            "no CREATE TABLE statement could be imported",
            "Pass DDL with at least one CREATE TABLE name (...); "
            "statement."))
        return _failed("sql", diagnostics)

    for raw_table, cols in pending_unique:
        entity = tables.get(raw_table)
        if entity is None:
            diagnostics.append(_diag(
                "IX008", "warning",
                f"unique index on unknown table {raw_table!r} dropped",
                "Import that table's CREATE TABLE in the same input."))
            continue
        if len(cols) == 1:
            field = entity["_by_column"].get(cols[0])
            if field and "unique" not in field["modifiers"]:
                field["modifiers"].append("unique")
        else:
            entity["invariants"].append(
                " and ".join(_snake(c) for c in cols) +
                " together are unique (imported)")

    for entity, raw_col, ref_table, ref_col in pending_fk:
        target = tables.get(ref_table)
        col = _snake(raw_col)
        if target is None:
            diagnostics.append(_diag(
                "IX008", "warning",
                f"{entity['name']}.{col} references table "
                f"{ref_table!r}, which was not imported; kept as a "
                "plain field",
                "Include that table's CREATE TABLE in the same input "
                "to import the relationship."))
            continue
        field = entity["_by_column"].get(raw_col) or \
            entity["_by_column"].get(col)
        if field is not None:
            field["type"] = target["name"]
        entity["references"].append(
            f"{col} -> {target['name']}.{_snake(ref_col)}")
    entities = list(tables.values())
    for entity in entities:
        entity.pop("_by_column", None)
    source, operations = _render(
        "SQL DDL", product_name,
        "Every table in the imported schema is available from one "
        "place, online or offline (imported outcome, review)",
        entities, [], diagnostics)
    return _result("sql", source, entities, operations, diagnostics)


# ---------------------------------------------------------------------------
# Import: GraphQL SDL -> .whole
# ---------------------------------------------------------------------------

_GQL_SCALARS = {
    "String": "Text", "Int": "Integer", "Float": "Decimal",
    "Boolean": "Boolean", "ID": "Id", "DateTime": "DateTime",
    "Date": "Date", "Time": "Time", "Email": "Email", "URL": "Url",
    "Url": "Url", "Decimal": "Decimal", "Money": "Money",
    "UUID": "Id", "Phone": "Phone",
}


def _strip_gql(text):
    text = re.sub(r'"""(?:.|\n)*?"""', " ", text)
    text = re.sub(r'"(?:[^"\\]|\\.)*"', " ", text)
    text = re.sub(r"#[^\n]*", " ", text)
    return text


def _gql_blocks(text):
    """(kind, name, header, body) for each top-level SDL definition."""
    blocks, pos = [], 0
    pattern = re.compile(
        r"(extend\s+)?(type|input|interface|enum|scalar|union|schema|"
        r"directive)\s+([A-Za-z_]\w*)?")
    while True:
        match = pattern.search(text, pos)
        if not match:
            break
        brace = text.find("{", match.end())
        if brace == -1:
            blocks.append((match.group(2), match.group(3),
                           text[match.start():], ""))
            break
        # A scalar/union/directive has no body; its "{" belongs to the
        # next definition. Only consume a body when nothing but
        # implements/directives sits between the header and the brace.
        between = text[match.end():brace]
        if match.group(2) in ("scalar", "union", "directive") and \
                re.search(r"\b(type|input|enum|interface|schema)\b",
                          between):
            blocks.append((match.group(2), match.group(3),
                           text[match.start():brace], ""))
            pos = match.end()
            continue
        depth, end = 0, brace
        while end < len(text):
            if text[end] == "{":
                depth += 1
            elif text[end] == "}":
                depth -= 1
                if depth == 0:
                    break
            end += 1
        blocks.append((match.group(2), match.group(3),
                       text[match.start():brace],
                       text[brace + 1:end]))
        pos = end + 1
    return blocks


def _gql_type_ref(raw):
    """'[Pet!]!' -> (base, is_list, required)."""
    raw = raw.strip()
    required = raw.endswith("!")
    if required:
        raw = raw[:-1].strip()
    is_list = raw.startswith("[") and raw.endswith("]")
    if is_list:
        inner = raw[1:-1].strip()
        base, _, _ = _gql_type_ref(inner)
        return base, True, required
    return raw, False, required


def _gql_fields(body):
    """[(name, [(arg, typeref)], typeref, directives)] from a type body."""
    fields, pos = [], 0
    pattern = re.compile(r"([A-Za-z_]\w{0,127})\s*(\((?:[^()]|\([^()]*\))*\))?"
                         r"\s*:\s*(\[[^\]]*\][!]?|[A-Za-z_]\w*[!]?)\s*"
                         r"((?:@[A-Za-z_]\w*(?:\([^)]*\))?\s*)*)")
    while True:
        match = pattern.search(body, pos)
        if not match:
            break
        args = []
        if match.group(2):
            for arg in _split_top(match.group(2)[1:-1]):
                arg_match = re.match(
                    r"\s*([A-Za-z_]\w*)\s*:\s*"
                    r"(\[[^\]]*\][!]?|[A-Za-z_]\w*[!]?)", arg)
                if arg_match:
                    args.append((arg_match.group(1), arg_match.group(2)))
        fields.append((match.group(1), args, match.group(3),
                       match.group(4) or ""))
        pos = match.end()
    return fields


def import_graphql(text, product_name="ImportedGraphqlApi"):
    """Import GraphQL SDL as .whole source.

    Object ``type``s become entities, ``input`` types become entities
    marked ``source: "graphql-input:<Name>"`` (export_graphql emits
    them back as inputs), ``enum`` values become ``Enum[...]`` fields
    (a status enum becomes the lifecycle), Query/Mutation fields become
    operations with typed inputs, ``!`` becomes ``required`` and
    ``[T]`` becomes ``List<T>``. Interfaces are flattened into their
    implementors; unions, subscriptions and custom scalars are
    reported as warnings, never silently dropped. A ``@unique``
    directive on a field (as export_graphql emits) becomes the
    ``unique`` modifier.
    """
    diagnostics = []
    if not isinstance(text, str) or not text.strip():
        return _failed("graphql", [_diag(
            "IX010", "error", "GraphQL SDL input is empty",
            "Pass SDL containing at least one type definition.")])
    blocks = _gql_blocks(_strip_gql(text))
    if not blocks:
        return _failed("graphql", [_diag(
            "IX010", "error", "no GraphQL type/input/enum definition "
            "could be read",
            "Pass SDL like: type Pet { id: ID! name: String! }")])

    enums, interfaces, roots = {}, {}, {"Query": "query",
                                        "Mutation": "mutation",
                                        "Subscription": "subscription"}
    type_blocks = []
    for kind, name, header, body in blocks:
        if kind == "schema":
            for root_kind, root_name in re.findall(
                    r"(query|mutation|subscription)\s*:\s*(\w+)", body):
                roots[root_name] = root_kind
        elif kind == "enum" and name:
            values = [_snake(v) for v in re.findall(r"[A-Za-z_]\w*",
                                                     body)]
            enums[name] = values
        elif kind == "interface" and name:
            interfaces[name] = _gql_fields(body)
        elif kind == "scalar" and name:
            if name not in _GQL_SCALARS:
                diagnostics.append(_diag(
                    "IX011", "warning",
                    f"custom scalar {name} imported as Text",
                    "Retype fields using it if Text is wrong."))
        elif kind == "union":
            diagnostics.append(_diag(
                "IX012", "warning",
                f"union {name} not imported (Whole entities are "
                "concrete; a union is a read-time choice)",
                "Model each member type as an entity and choose at "
                "the surface."))
        elif kind in ("type", "input") and name:
            type_blocks.append((kind, name, header, body))

    entity_names = {_pascal(name) for kind, name, _, _ in type_blocks
                    if name not in roots}
    taken_entities, entities, operations = set(), [], []
    taken_ops = set()

    def whole_type(base, is_list, field_name):
        if base in enums:
            values = enums[base]
            if field_name == "status":
                return "Status", values
            return "Enum[" + ", ".join(values) + "]", None
        if _pascal(base) in entity_names:
            mapped = _pascal(base)
        elif base in _GQL_SCALARS:
            mapped = _GQL_SCALARS[base]
            if field_name == "email" and mapped == "Text":
                mapped = "Email"
            if field_name == "status" and mapped == "Text":
                mapped = "Status"
            if mapped == "Decimal" and _MONEY_FIELD_RE.search(field_name):
                mapped = "Money"
        else:
            mapped = "Text"
            diagnostics.append(_diag(
                "IX011", "warning",
                f"unknown GraphQL type {base} on field {field_name} "
                "imported as Text",
                "Declare that type in the SDL or retype the field."))
        return (f"List<{mapped}>" if is_list else mapped), None

    for kind, name, header, body in type_blocks:
        fields = _gql_fields(body)
        if name in roots:
            root_kind = roots[name]
            for field_name, args, type_ref, _directives in fields:
                if field_name.startswith("_"):
                    continue
                base, _is_list, _req = _gql_type_ref(type_ref)
                target = _pascal(base) if _pascal(base) in entity_names \
                    else None
                inputs = []
                for arg_name, arg_ref in args:
                    arg_base, arg_list, arg_req = _gql_type_ref(arg_ref)
                    clean_arg = _field_name(arg_name, diagnostics, name)
                    arg_type, _ = whole_type(arg_base, arg_list, clean_arg)
                    inputs.append(_field(
                        clean_arg, arg_type,
                        ["required"] if arg_req else ["optional"]))
                op_name = _unique(_pascal(field_name), taken_ops)
                if root_kind == "query":
                    effect = (f"read {target} records and return them"
                              if target else
                              f"record the {op_name} query and return "
                              "the result (imported)")
                elif root_kind == "subscription":
                    diagnostics.append(_diag(
                        "IX013", "warning",
                        f"subscription {field_name} imported as an "
                        "operation; realtime delivery is not declared",
                        "Add a subscription node for the channel if "
                        "live updates matter."))
                    effect = (f"read {target} records and return them"
                              if target else
                              f"record the {op_name} subscription and "
                              "return the result (imported)")
                else:
                    effect = _effect_for_verb(op_name, target)
                operations.append({
                    "name": op_name, "actor": "ApiUser",
                    "inputs": inputs, "effect": effect,
                    "failure": "GraphqlError: show the error message, "
                               "keep entered data, offer retry "
                               "(imported default)",
                    "offline": "queue the mutation and reconcile on "
                               "reconnect (imported default)"
                               if root_kind == "mutation" else
                               "show last synced data and say it may "
                               "be stale (imported default)",
                    "source": f"graphql:{root_kind} {field_name} -> "
                              f"{type_ref}",
                    "money": _is_money(op_name),
                })
            continue
        entity_name = _unique(_pascal(name), taken_entities)
        entity = {"name": entity_name, "fields": [], "invariants": [],
                  "references": [], "source_enums": [],
                  "source": (f"graphql-input:{name}" if kind == "input"
                             else f"graphql:{name}"),
                  "comment": f"imported from GraphQL {kind} {name}"}
        implements = re.search(r"implements\s+([\w\s&]+)", header)
        inherited = []
        if implements:
            for iface in re.split(r"[&\s]+", implements.group(1)):
                inherited.extend(interfaces.get(iface.strip(), []))
        seen_fields = set()
        for field_name, args, type_ref, directives in inherited + fields:
            clean = _field_name(field_name, diagnostics, name)
            if clean in seen_fields:
                continue
            seen_fields.add(clean)
            if args:
                diagnostics.append(_diag(
                    "IX014", "warning",
                    f"{name}.{field_name} takes arguments; imported as "
                    "a plain field (arguments are not carried)",
                    "Model it as an operation if the arguments matter."))
            base, is_list, required = _gql_type_ref(type_ref)
            mapped, lifecycle = whole_type(base, is_list, clean)
            if lifecycle:
                entity["lifecycle"] = lifecycle
            if base in enums:
                entity["source_enums"].append(f"{clean}:{base}")
            modifiers = ["required"] if required else ["optional"]
            if "@unique" in directives or clean == "id":
                modifiers.append("unique")
                if "optional" in modifiers and clean == "id":
                    modifiers.remove("optional")
                    modifiers.append("required")
            entity["fields"].append(_field(clean, mapped, modifiers))
            if _pascal(base) in entity_names and not is_list:
                entity["references"].append(
                    f"{clean} -> {_pascal(base)}.id")
        entities.append(entity)

    if not entities and not operations:
        diagnostics.append(_diag(
            "IX010", "error",
            "GraphQL SDL declares no object/input types or root fields",
            "Add at least one type or a Query/Mutation root."))
        return _failed("graphql", diagnostics)
    by_name = {e["name"]: e for e in entities}
    for op in operations:
        # A create effect needs the lifecycle's first state.
        match = re.search(r"\bcreate\s+(\w+) with status active",
                          op["effect"])
        if match and match.group(1) in by_name:
            _finalise_entity(by_name[match.group(1)])
            op["effect"] = (f"create {match.group(1)} with status "
                            f"{by_name[match.group(1)]['lifecycle'][0]}")
        _guard_input_conflicts(op, by_name, diagnostics)
    source, operations = _render(
        "GraphQL SDL", product_name,
        "Every type and operation in the imported GraphQL schema is "
        "available from one place (imported outcome, review)",
        entities, operations, diagnostics)
    return _result("graphql", source, entities, operations, diagnostics)


# ---------------------------------------------------------------------------
# Import: Protocol Buffers -> .whole
# ---------------------------------------------------------------------------

_PROTO_SCALARS = {
    "double": "Decimal", "float": "Decimal",
    "int32": "Integer", "int64": "Integer", "uint32": "Integer",
    "uint64": "Integer", "sint32": "Integer", "sint64": "Integer",
    "fixed32": "Integer", "fixed64": "Integer",
    "sfixed32": "Integer", "sfixed64": "Integer",
    "bool": "Boolean", "string": "Text",
}


def _proto_blocks(text, keyword):
    """[(name, body)] for `keyword Name { ... }`, brace-balanced."""
    out, pos = [], 0
    pattern = re.compile(r"\b" + keyword + r"\s+([A-Za-z_]\w*)\s*\{")
    while True:
        match = pattern.search(text, pos)
        if not match:
            break
        depth, end = 1, match.end()
        while end < len(text) and depth:
            if text[end] == "{":
                depth += 1
            elif text[end] == "}":
                depth -= 1
            end += 1
        out.append((match.group(1), text[match.end():end - 1],
                    match.start(), end))
        pos = end
    return out


def import_protobuf(text, product_name="ImportedProtoService"):
    """Import a .proto file as .whole source.

    ``message``s become entities (nested messages become
    ``ParentChild`` entities), ``enum`` values become ``Enum[...]``
    fields (a status enum becomes the lifecycle), ``repeated`` becomes
    ``List<T>``, proto3 ``optional`` / proto2 ``required`` become
    modifiers, and each ``service`` rpc becomes an operation whose
    inputs are the request message's fields. ``map<...>`` and ``bytes``
    flatten to Text with a warning; ``oneof`` exclusivity becomes an
    invariant; streaming rpcs and unresolved ``import``s are warnings.
    Field numbers are not carried (they are wire detail; renumbering
    on export is the honest limit, see docs/INTERCHANGE.md).
    """
    diagnostics = []
    if not isinstance(text, str) or not text.strip():
        return _failed("protobuf", [_diag(
            "IX020", "error", "Protocol Buffers input is empty",
            "Pass .proto text with at least one message or service.")])
    cleaned = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    cleaned = re.sub(r"//[^\n]*", " ", cleaned)
    for imported in re.findall(r'import\s+"([^"]+)"', cleaned):
        if not imported.startswith("google/protobuf/"):
            diagnostics.append(_diag(
                "IX021", "warning",
                f"proto import {imported!r} not resolved; types from "
                "it import as Text",
                "Paste the imported messages into the same input to "
                "import them as entities."))

    enums = {}
    for name, body, _s, _e in _proto_blocks(cleaned, "enum"):
        values = []
        for value in re.findall(r"([A-Za-z_]\w*)\s*=\s*-?\d+", body):
            if value not in ("option",):
                values.append(_snake(value))
        enums[name] = values

    # Messages, including nested (Parent.Child -> ParentChild entity).
    raw_messages = []   # (entity_name, body_without_nested)

    def collect(body, prefix=""):
        spans = []
        for name, inner, start, end in _proto_blocks(body, "message"):
            entity_name = _pascal(prefix + name)
            collect(inner, prefix + name)
            raw_messages.append((entity_name, name, inner))
            spans.append((start, end))
        return spans

    collect(cleaned)
    if not raw_messages and not _proto_blocks(cleaned, "service"):
        return _failed("protobuf", diagnostics + [_diag(
            "IX020", "error",
            "no message or service definition could be read",
            "Pass .proto text like: message Pet { string name = 1; }")])

    message_names = {entity for entity, _raw, _b in raw_messages}
    raw_to_entity = {}
    for entity_name, raw_name, _b in raw_messages:
        raw_to_entity.setdefault(raw_name, entity_name)
    taken_entities, entities = set(), []

    def whole_type(proto_type, field_name):
        if proto_type in ("google.protobuf.Timestamp", "Timestamp"):
            return "DateTime"
        if proto_type in ("google.protobuf.Duration", "Duration"):
            return "Duration"
        if proto_type in enums:
            if field_name == "status":
                return "Status"
            return "Enum[" + ", ".join(enums[proto_type]) + "]"
        if proto_type in _PROTO_SCALARS:
            mapped = _PROTO_SCALARS[proto_type]
            if field_name == "email" and mapped == "Text":
                return "Email"
            if field_name == "status" and mapped == "Text":
                return "Status"
            if mapped == "Decimal" and _MONEY_FIELD_RE.search(field_name):
                return "Money"
            if field_name == "id" and mapped in ("Integer", "Text"):
                return "Id"
            return mapped
        if proto_type == "bytes":
            diagnostics.append(_diag(
                "IX022", "warning",
                f"bytes field {field_name} imported as Text (lossy)",
                "Model binary payloads as a File field with a policy."))
            return "Text"
        candidate = _pascal(proto_type.rsplit(".", 1)[-1])
        if candidate in message_names:
            return candidate
        if proto_type in raw_to_entity:
            return raw_to_entity[proto_type]
        diagnostics.append(_diag(
            "IX022", "warning",
            f"unknown proto type {proto_type} on field {field_name} "
            "imported as Text",
            "Include that message/enum in the same input."))
        return "Text"

    entity_by_name = {}
    for entity_name, raw_name, body in raw_messages:
        # Blank out nested message/enum/oneof bodies before field scan;
        # oneof fields are re-added below as optional.
        scan = body
        oneof_fields = []
        for _n, inner, start, end in sorted(
                _proto_blocks(body, "oneof"), key=lambda b: -b[2]):
            oneof_fields.extend(re.findall(
                r"(?:^|;|\})\s*([A-Za-z_][\w.]*)\s+([A-Za-z_]\w*)\s*=",
                ";" + inner))
            scan = scan[:start] + " " + scan[end:]
        for keyword in ("message", "enum"):
            for _n, _inner, start, end in sorted(
                    _proto_blocks(scan, keyword), key=lambda b: -b[2]):
                scan = scan[:start] + " " + scan[end:]
        entity = {"name": _unique(entity_name, taken_entities),
                  "fields": [], "invariants": [], "references": [],
                  "source_enums": [], "source": f"proto:{raw_name}",
                  "comment": f"imported from proto message {raw_name}"}
        for statement in scan.split(";"):
            statement = statement.strip()
            if not statement or re.match(
                    r"(reserved|option|extensions|extend)\b", statement):
                continue
            map_match = re.match(
                r"map\s*<\s*[\w.]+\s*,\s*[\w.]+\s*>\s+(\w+)\s*=",
                statement)
            if map_match:
                clean = _field_name(map_match.group(1), diagnostics,
                                    raw_name)
                diagnostics.append(_diag(
                    "IX023", "warning",
                    f"{raw_name}.{clean} is a map; imported as Text "
                    "(lossy)",
                    "Model the map entries as their own entity."))
                entity["fields"].append(
                    _field(clean, "Text", ["optional"]))
                continue
            field_match = re.match(
                r"(optional|required|repeated)?\s*([A-Za-z_][\w.]*)\s+"
                r"([A-Za-z_]\w*)\s*=\s*\d+", statement)
            if not field_match:
                continue
            label, proto_type, raw_field = field_match.groups()
            clean = _field_name(raw_field, diagnostics, raw_name)
            mapped = whole_type(proto_type, clean)
            if label == "repeated":
                mapped = f"List<{mapped}>"
            if proto_type in enums:
                entity["source_enums"].append(f"{clean}:{proto_type}")
                if clean == "status":
                    entity["lifecycle"] = enums[proto_type]
            modifiers = ["required"] if label == "required" \
                else ["optional"]
            if clean == "id":
                modifiers = ["required", "unique"]
            entity["fields"].append(_field(clean, mapped, modifiers))
            if mapped in message_names:
                entity["references"].append(f"{clean} -> {mapped}.id")
        if oneof_fields:
            names = []
            for proto_type, raw_field in oneof_fields:
                clean = _field_name(raw_field, diagnostics, raw_name)
                names.append(clean)
                entity["fields"].append(_field(
                    clean, whole_type(proto_type, clean), ["optional"]))
            entity["invariants"].append(
                "at most one of " + ", ".join(names) +
                " is set (oneof, imported)")
        entities.append(entity)
        entity_by_name[entity["name"]] = entity
        raw_to_entity[raw_name] = entity["name"]

    operations, taken_ops = [], set()
    for service_name, body, _s, _e in _proto_blocks(cleaned, "service"):
        for rpc in re.finditer(
                r"rpc\s+(\w+)\s*\(\s*(stream\s+)?([\w.]+)\s*\)\s*returns"
                r"\s*\(\s*(stream\s+)?([\w.]+)\s*\)", body):
            method, req_stream, request, resp_stream, response = \
                rpc.groups()
            if req_stream or resp_stream:
                diagnostics.append(_diag(
                    "IX024", "warning",
                    f"rpc {method} is streaming; imported as a plain "
                    "operation (streaming semantics not declared)",
                    "Add a subscription/clock node if the stream is "
                    "part of the product scope."))
            request_entity = entity_by_name.get(
                raw_to_entity.get(request.rsplit(".", 1)[-1], ""))
            inputs = []
            if request_entity:
                inputs = [_field(f["name"], f["type"],
                                 [m for m in f["modifiers"]
                                  if m in ("required", "optional")])
                          for f in request_entity["fields"]
                          if f["name"] != "status"]
            response_entity = raw_to_entity.get(
                response.rsplit(".", 1)[-1])
            target = response_entity if response_entity in \
                entity_by_name else None
            op_name = _unique(_pascal(method), taken_ops)
            effect = _effect_for_verb(op_name, target)
            if target and effect.startswith("create"):
                _finalise_entity(entity_by_name[target])
                effect = (f"create {target} with status "
                          f"{entity_by_name[target]['lifecycle'][0]}")
            operations.append({
                "name": op_name, "actor": "ApiUser", "inputs": inputs,
                "effect": effect,
                "failure": "RpcError: show the status message, keep "
                           "entered data, offer retry (imported "
                           "default)",
                "offline": "queue the request and reconcile on "
                           "reconnect (imported default)",
                "source": f"proto:{service_name}.{method} "
                          f"({request}) returns ({response})",
                "money": _is_money(op_name),
            })
    for op in operations:
        _guard_input_conflicts(op, entity_by_name, diagnostics)
    # Request messages are DTOs: their fields already became operation
    # inputs, so an unreferenced request message is not also an entity
    # (it would only earn a synthesized Create<...>Request operation).
    referenced = {f["type"] for e in entities for f in e["fields"]}
    request_names = set()
    for op in operations:
        req = re.search(r"\(([\w.]+)\) returns", op["source"])
        if req:
            request_names.add(req.group(1).rsplit(".", 1)[-1])
    entities = [e for e in entities
                if e["name"] in referenced
                or e["source"][6:] not in request_names]
    source, operations = _render(
        "Protocol Buffers", product_name,
        "Every message and rpc in the imported proto service is "
        "available from one place (imported outcome, review)",
        entities, operations, diagnostics)
    return _result("protobuf", source, entities, operations, diagnostics)


import_proto = import_protobuf


# ---------------------------------------------------------------------------
# Import: JSON Schema -> .whole
# ---------------------------------------------------------------------------

_JSON_FORMATS = {"email": "Email", "date-time": "DateTime",
                 "date": "Date", "time": "Time", "uri": "Url",
                 "url": "Url", "uuid": "Id", "phone": "Phone"}


def import_json_schema(doc, product_name=None):
    """Import a JSON Schema (dict or JSON string) as .whole source.

    The root object schema becomes an entity (``title`` names it),
    ``properties`` become typed fields, ``required`` becomes the
    ``required`` modifier, ``enum`` becomes ``Enum[...]`` (a status
    enum becomes the lifecycle), ``format`` maps to Email/DateTime/
    Date/Time/Url/Id, nested objects and arrays of objects become
    their own entities, ``$defs``/``definitions`` and local ``$ref``s
    resolve, and ``allOf`` merges. ``anyOf``/``oneOf`` pick the first
    non-null branch with a warning; ``additionalProperties`` and
    validation keywords (pattern, minimum, ...) are reported, not
    silently carried. A non-object root is a structured error.
    """
    diagnostics = []
    if isinstance(doc, str):
        try:
            doc = json.loads(doc)
        except json.JSONDecodeError as exc:
            return _failed("json_schema", [_diag(
                "IX030", "error",
                f"JSON Schema string does not parse: {exc}",
                "Pass a JSON object schema or a parsed dict.")])
    if not isinstance(doc, dict):
        return _failed("json_schema", [_diag(
            "IX030", "error",
            f"JSON Schema must be an object, got {type(doc).__name__}",
            "Pass a schema dict with type object and properties.")])
    # Depth/cycle guard: nested-object recursion below must never
    # raise RecursionError on hostile input (fuzz rc3).
    stack, seen_ids = [(doc, 0)], set()
    while stack:
        node, depth = stack.pop()
        if depth > 100:
            return _failed("json_schema", [_diag(
                "IX030", "error",
                "JSON Schema nested deeper than 100 levels",
                "Flatten the schema or split nested objects into "
                "$defs.")])
        if isinstance(node, (dict, list)):
            if id(node) in seen_ids:
                return _failed("json_schema", [_diag(
                    "IX030", "error",
                    "JSON Schema contains an object cycle",
                    "Pass a plain JSON tree without shared/cyclic "
                    "objects.")])
            seen_ids.add(id(node))
            children = node.values() if isinstance(node, dict) else node
            stack.extend((c, depth + 1) for c in children
                         if isinstance(c, (dict, list)))
    defs = {}
    for key in ("$defs", "definitions"):
        if isinstance(doc.get(key), dict):
            defs.update(doc[key])
    if isinstance((doc.get("components") or {}).get("schemas"), dict):
        defs.update(doc["components"]["schemas"])

    entities, taken_entities = [], set()
    def_entities = {}    # def name -> entity IR

    def resolve(schema, seen=()):
        if not isinstance(schema, dict):
            return {}
        ref = schema.get("$ref")
        if isinstance(ref, str):
            name = ref.rsplit("/", 1)[-1]
            if name in defs and name not in seen:
                merged = dict(resolve(defs[name], seen + (name,)))
                for key, value in schema.items():
                    if key != "$ref":
                        merged[key] = value
                merged["_ref_name"] = name
                return merged
            diagnostics.append(_diag(
                "IX031", "warning",
                f"$ref {ref!r} does not resolve inside the document; "
                "imported as Text",
                "Inline the referenced schema or add it under $defs."))
            return {"type": "string"}
        return schema

    def properties_of(schema):
        schema = resolve(schema)
        props, required = {}, []
        for part in _as_list(schema.get("allOf")):
            sub_props, sub_required = properties_of(part)
            props.update(sub_props)
            required.extend(r for r in sub_required
                            if r not in required)
        if isinstance(schema.get("properties"), dict):
            props.update(schema["properties"])
        for name in schema.get("required") or []:
            if name not in required:
                required.append(name)
        return props, required

    def type_of(schema, field_name, parent_name):
        """(whole type, lifecycle-or-None) for one property schema."""
        schema = resolve(schema)
        ref_name = schema.pop("_ref_name", None) if schema else None
        if ref_name and ref_name in def_entities:
            return def_entities[ref_name]["name"], None
        for combinator in ("anyOf", "oneOf"):
            if isinstance(schema.get(combinator), list):
                branches = [b for b in schema[combinator]
                            if isinstance(b, dict)
                            and b.get("type") != "null"]
                diagnostics.append(_diag(
                    "IX032", "warning",
                    f"{parent_name}.{field_name}: {combinator} with "
                    f"{len(schema[combinator])} branches imported as "
                    "the first non-null branch",
                    "Model the alternatives as separate entities or "
                    "an Enum if the choice is scope."))
                if branches:
                    return type_of(branches[0], field_name, parent_name)
                return "Text", None
        if isinstance(schema.get("enum"), list) and schema["enum"]:
            values = [_snake(v) for v in schema["enum"]
                      if isinstance(v, (str, int))]
            if field_name == "status":
                return "Status", values
            return "Enum[" + ", ".join(values) + "]", None
        json_type = schema.get("type")
        if isinstance(json_type, list):
            non_null = [t for t in json_type if t != "null"]
            json_type = non_null[0] if non_null else "string"
        if json_type == "array":
            inner, _ = type_of(schema.get("items") or {},
                               _singular(field_name), parent_name)
            return f"List<{inner}>", None
        if json_type == "object" or properties_of(schema)[0]:
            nested_name = _pascal(schema.get("title") or
                                  f"{parent_name} {_singular(field_name)}")
            entity = build_entity(nested_name, schema,
                                  f"json-schema:{parent_name}."
                                  f"{field_name}")
            return entity["name"], None
        if json_type == "integer":
            return ("Id" if field_name == "id" else "Integer"), None
        if json_type == "number":
            return ("Money" if _MONEY_FIELD_RE.search(field_name)
                    else "Decimal"), None
        if json_type == "boolean":
            return "Boolean", None
        fmt = _JSON_FORMATS.get(str(schema.get("format", "")).lower())
        if fmt:
            return fmt, None
        if field_name == "email":
            return "Email", None
        if field_name == "status":
            return "Status", None
        if field_name == "id":
            return "Id", None
        if json_type not in (None, "string"):
            diagnostics.append(_diag(
                "IX033", "warning",
                f"{parent_name}.{field_name}: JSON Schema type "
                f"{json_type!r} imported as Text",
                "Retype the field by hand if Text is wrong."))
        return "Text", None

    def build_entity(raw_name, schema, source):
        schema = resolve(schema)
        entity_name = _unique(_pascal(raw_name), taken_entities)
        entity = {"name": entity_name, "fields": [], "invariants": [],
                  "references": [], "source_enums": [],
                  "source": source,
                  "comment": f"imported from JSON Schema {raw_name}"}
        entities.append(entity)   # append first: recursive $refs see it
        props, required = properties_of(schema)
        if schema.get("additionalProperties") not in (None, False):
            diagnostics.append(_diag(
                "IX034", "warning",
                f"{entity_name}: additionalProperties allows undeclared "
                "fields; Whole entities are closed, so they are not "
                "imported",
                "Declare the extra fields explicitly."))
        for raw_prop, prop_schema in props.items():
            clean = _field_name(raw_prop, diagnostics, entity_name)
            mapped, lifecycle = type_of(prop_schema, clean, entity_name)
            if lifecycle:
                entity["lifecycle"] = lifecycle
            modifiers = ["required"] if raw_prop in required \
                else ["optional"]
            if clean == "id":
                modifiers = ["required", "unique"]
            entity["fields"].append(_field(clean, mapped, modifiers))
        return entity

    for def_name, def_schema in defs.items():
        if isinstance(def_schema, dict) and \
                (properties_of(def_schema)[0]
                 or def_schema.get("type") in (None, "object")):
            def_entities[def_name] = build_entity(
                def_schema.get("title") or def_name, def_schema,
                f"json-schema:$defs/{def_name}")
    root_props, _root_required = properties_of(doc)
    if not root_props and not def_entities:
        return _failed("json_schema", diagnostics + [_diag(
            "IX030", "error",
            "JSON Schema declares no object properties to import",
            "Pass an object schema with properties (or $defs of "
            "object schemas).")])
    if root_props:
        root_name = doc.get("title") or product_name or "ImportedRecord"
        build_entity(root_name, doc, "json-schema:root")
    title = doc.get("title") or product_name or "ImportedSchema"
    source, operations = _render(
        "JSON Schema", product_name or title,
        _clean(doc.get("description")) or
        "Every record in the imported schema is available from one "
        "place (imported outcome, review)",
        entities, [], diagnostics)
    return _result("json_schema", source, entities, operations,
                   diagnostics)


# ---------------------------------------------------------------------------
# Import: CSV -> .whole
# ---------------------------------------------------------------------------

def _csv_value_type(value):
    text = value.strip()
    if not text:
        return None
    if text.lower() in ("true", "false", "yes", "no"):
        return "Boolean"
    if re.fullmatch(r"[+-]?\d+", text):
        return "Integer"
    if re.fullmatch(r"[+-]?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?", text):
        return "Decimal"
    if re.fullmatch(r"[$€£₦]\s?[\d,]+(\.\d{1,2})?", text):
        return "Money"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return "Date"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2})?", text):
        return "DateTime"
    if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", text):
        return "Email"
    if re.fullmatch(r"https?://\S+", text):
        return "Url"
    return "Text"


def import_csv(text, entity_name="ImportedRecord",
               product_name="ImportedCsv"):
    """Import CSV (header + sample rows) as one Whole entity.

    Column types are inferred from the sample rows (Boolean, Integer,
    Decimal, Money, Date, DateTime, Email, Url, else Text; mixed
    Integer/Decimal widens to Decimal, any other mixture falls back to
    Text with a warning). A column with no empty cells is ``required``;
    an ``id``/``*_id`` column whose sample values are all distinct is
    ``unique``. Inference is from the sample only -- the diagnostics
    say so, and the entity comment records how many rows were read.
    """
    diagnostics = []
    if not isinstance(text, str) or not text.strip():
        return _failed("csv", [_diag(
            "IX040", "error", "CSV input is empty",
            "Pass CSV text with a header row and sample rows.")])
    try:
        rows = [row for row in _csv.reader(io.StringIO(text))
                if any(cell.strip() for cell in row)]
    except _csv.Error as exc:
        return _failed("csv", [_diag(
            "IX040", "error", f"CSV does not parse: {exc}",
            "Pass well-formed CSV with a header row.")])
    if not rows or not any(cell.strip() for cell in rows[0]):
        return _failed("csv", [_diag(
            "IX040", "error", "CSV has no header row",
            "The first row must name the columns.")])
    header, samples = rows[0], rows[1:]
    if not samples:
        diagnostics.append(_diag(
            "IX041", "warning",
            "CSV has a header but no sample rows; every column is "
            "imported as optional Text",
            "Include sample rows so types can be inferred."))
    entity = {"name": _pascal(entity_name), "fields": [],
              "invariants": [], "references": [],
              "source": f"csv:{_snake(entity_name)}",
              "comment": f"imported from CSV header + {len(samples)} "
                         "sample row(s); types inferred from the "
                         "sample only"}
    seen = set()
    for index, raw_header in enumerate(header):
        clean = _field_name(raw_header.strip() or f"column_{index + 1}",
                            diagnostics, "csv")
        if clean in seen:
            clean = _unique(clean, seen)
            diagnostics.append(_diag(
                "IX042", "warning",
                f"duplicate CSV header {raw_header!r} renamed to "
                f"{clean!r}",
                "Rename the duplicate column in the source file."))
        seen.add(clean)
        values = [(row[index] if index < len(row) else "")
                  for row in samples]
        non_empty = [v for v in values if v.strip()]
        inferred = {_csv_value_type(v) for v in non_empty}
        inferred.discard(None)
        if not inferred:
            whole_type = "Text"
            if samples:
                diagnostics.append(_diag(
                    "IX043", "warning",
                    f"column {clean} is empty in every sample row; "
                    "imported as optional Text",
                    "Include rows with values, or drop the column."))
        elif len(inferred) == 1:
            whole_type = inferred.pop()
        elif inferred <= {"Integer", "Decimal"}:
            whole_type = "Decimal"
        elif inferred <= {"Integer", "Decimal", "Money"}:
            whole_type = "Money"
        else:
            whole_type = "Text"
            diagnostics.append(_diag(
                "IX044", "warning",
                f"column {clean} mixes types {sorted(inferred)} in "
                "the sample; imported as Text",
                "Clean the column or split it before importing."))
        if clean == "email" and whole_type == "Text":
            whole_type = "Email"
        if clean == "status" and whole_type == "Text":
            whole_type = "Status"
            distinct = sorted({_snake(v) for v in non_empty})
            if distinct:
                entity["lifecycle"] = distinct
        if clean == "id" and whole_type in ("Integer", "Text"):
            whole_type = "Id"
        modifiers = ["required"] if samples and \
            len(non_empty) == len(values) else ["optional"]
        if (clean == "id" or clean.endswith("_id")) and non_empty and \
                len(set(non_empty)) == len(non_empty):
            modifiers.append("unique")
        entity["fields"].append(_field(clean, whole_type, modifiers))
    entities = [entity]
    source, operations = _render(
        "CSV", product_name,
        f"Every {_snake(entity_name).replace('_', ' ')} row is "
        "available from one place (imported outcome, review)",
        entities, [], diagnostics)
    return _result("csv", source, entities, operations, diagnostics)


# ---------------------------------------------------------------------------
# Exporters: graph extraction shared by every format
# ---------------------------------------------------------------------------

def _coerce_graph(graph_or_source):
    if isinstance(graph_or_source, str):
        try:
            return _parse(graph_or_source)
        except ParseError as exc:
            raise InterchangeError(
                f".whole source does not parse: {exc}") from exc
    if isinstance(graph_or_source, dict) and isinstance(
            graph_or_source.get("nodes"), list):
        return graph_or_source
    raise InterchangeError(
        "expected a Whole graph dict (whole.parser.parse output) or "
        f".whole source text, got {type(graph_or_source).__name__}")


def _nodes(graph, kind):
    return [n for n in graph.get("nodes", []) if n.get("kind") == kind]


def _graph_facts(graph):
    """Normalise a graph into product/actors/entities/operations."""
    products = _nodes(graph, "product")
    product = products[0] if products else {"name": "Product",
                                            "fields": {}}
    pfields = product.get("fields") or {}
    entities = []
    for node in _nodes(graph, "entity"):
        fields = node.get("fields") or {}
        types = _typed.field_types(node)
        modifiers = _typed.field_modifiers(node)
        entities.append({
            "name": node["name"],
            "fields": [{"name": name,
                        "type": types.get(name, "Text"),
                        "modifiers": modifiers.get(name, [])}
                       for name in _typed.field_names(node)],
            "lifecycle": [str(s) for s in _as_list(
                fields.get("lifecycle"))],
            "invariants": [_text(i) for i in _as_list(
                fields.get("invariant"))],
            "privacy": _text(fields.get("privacy")),
            "source": _text(fields.get("source")),
            "primary_key": _text(fields.get("primary_key")),
            "references": [_text(r) for r in _as_list(
                fields.get("references"))],
            "source_enums": [_text(r) for r in _as_list(
                fields.get("source_enums"))],
        })
    entity_names = [e["name"] for e in entities]
    operations = []
    for node in _nodes(graph, "operation"):
        fields = node.get("fields") or {}
        types = _typed.input_types(node, entity_names)
        modifiers = _typed._specs_from(
            node, "input", "input_types", "input_modifiers")[2]
        effect = _text(fields.get("effect"))
        target, creates = None, None
        match = re.search(r"\b(create|move|mark|update|read|list|get|"
                          r"fetch)\s+(?:a\s+|an\s+|the\s+|one\s+|new\s+)?"
                          r"(\w+)", effect, re.I)
        if match:
            for name in entity_names:
                if name.lower() == match.group(2).lower():
                    target = name
                    if match.group(1).lower() == "create":
                        creates = name
                    break
        operations.append({
            "name": node["name"],
            "actor": _text(fields.get("actor")),
            "inputs": [{"name": name,
                        "type": types.get(name, "Text"),
                        "modifiers": modifiers.get(name, [])}
                       for name in _typed.input_names(node)
                       if not (name == "request_id" and
                               "no inputs in source" in
                               _text(fields.get("source")))],
            "effect": effect, "failure": _text(fields.get("failure")),
            "offline": _text(fields.get("offline")),
            "source": _text(fields.get("source")),
            "target": target, "creates": creates,
            "money": _is_money(node["name"], effect),
        })
    return {
        "product": {"name": product["name"],
                    "outcome": _text(pfields.get("outcome")),
                    "targets": [str(t) for t in _as_list(
                        pfields.get("targets"))]},
        "actors": [{"name": a["name"], "extends": a.get("extends")}
                   for a in _nodes(graph, "actor")],
        "entities": entities, "entity_names": entity_names,
        "operations": operations,
        "policies": [{"name": p["name"],
                      "rule": _text((p.get("fields") or {}).get("rule"))}
                     for p in _nodes(graph, "policy")],
        "consents": [{"name": c["name"],
                      "actor": _text((c.get("fields") or {}).get("actor")),
                      "operations": [str(o) for o in _as_list(
                          (c.get("fields") or {}).get("operations"))],
                      "limits": _text((c.get("fields") or {}).get("limits"))}
                     for c in _nodes(graph, "consent")],
        "integrations": [{"name": i["name"],
                          "fields": i.get("fields") or {}}
                         for i in _nodes(graph, "integration")],
        "unknowns": [{"name": u["name"],
                      "question": _text((u.get("fields") or {})
                                        .get("question"))}
                     for u in _nodes(graph, "unknown")],
    }


def _enum_values(type_name):
    if isinstance(type_name, str) and type_name.startswith("Enum["):
        return [v.strip() for v in type_name[5:-1].split(",")
                if v.strip()]
    return None


def _json_schema_for(type_name, entity_names, entity=None):
    """Whole type -> JSON Schema fragment (OpenAPI / MCP inputSchema)."""
    values = _enum_values(type_name)
    if values is not None:
        return {"type": "string", "enum": values,
                "x-whole-type": type_name}
    canon = _typed.canonical_type(type_name, entity_names) or type_name
    if canon in entity_names:
        return {"$ref": f"#/components/schemas/{canon}"}
    if isinstance(canon, str) and canon.startswith("List<"):
        return {"type": "array",
                "items": _json_schema_for(canon[5:-1], entity_names)}
    if canon in ("Money", "Decimal", "Quantity"):
        schema = {"type": "number"}
    elif canon in ("Integer", "Duration"):
        schema = {"type": "integer"}
    elif canon == "Boolean":
        schema = {"type": "boolean"}
    else:
        schema = {"type": "string"}
        fmt = {"Email": "email", "Url": "uri", "Date": "date",
               "Time": "time", "DateTime": "date-time",
               "Id": "uuid"}.get(canon)
        if fmt:
            schema["format"] = fmt
    if canon == "Status" and entity and entity.get("lifecycle"):
        schema["enum"] = list(entity["lifecycle"])
    if canon:
        schema["x-whole-type"] = canon
    return schema


def _required_names(fields):
    return [f["name"] for f in fields
            if "optional" not in f["modifiers"]]


# ---------------------------------------------------------------------------
# Export: OpenAPI 3
# ---------------------------------------------------------------------------

def export_openapi(graph_or_source, version="1.0.0"):
    """Export a Whole graph as an OpenAPI 3.0.3 document (dict).

    Entities become ``components.schemas`` (typed properties, required
    list, status lifecycle as an enum, ``x-whole-*`` extensions for
    unique/invariants/privacy). Operations become paths: an operation
    imported from OpenAPI keeps its original method + path (from its
    ``source:`` field); every other operation is
    ``POST /operations/<snake_name>`` with ``operationId`` set to the
    Whole operation name, so ``interop.import_openapi`` round-trips
    operation names and inputs. Actor/effect/failure/offline ride in
    ``x-whole-*`` extensions -- OpenAPI has no place for them, and
    pretending otherwise would be the dishonest option.
    """
    facts = _graph_facts(_coerce_graph(graph_or_source))
    entity_names = facts["entity_names"]
    schemas = {}
    for entity in facts["entities"]:
        properties = {}
        for field in entity["fields"]:
            schema = _json_schema_for(field["type"], entity_names,
                                      entity)
            if "unique" in field["modifiers"]:
                schema = dict(schema, **{"x-whole-unique": True})
            properties[field["name"]] = schema
        schemas[entity["name"]] = {
            "type": "object", "properties": properties,
            "required": _required_names(entity["fields"]),
            "x-whole-lifecycle": entity["lifecycle"],
            "x-whole-invariants": entity["invariants"],
            "x-whole-privacy": entity["privacy"],
        }
    paths = {}
    for op in facts["operations"]:
        route = re.match(r"(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS|"
                         r"TRACE)\s+(/\S*)", op["source"] or "")
        if route:
            method, path = route.group(1).lower(), route.group(2)
        else:
            method, path = "post", f"/operations/{_snake(op['name'])}"
        properties = {f["name"]: _json_schema_for(f["type"],
                                                  entity_names)
                      for f in op["inputs"]}
        if op["creates"]:
            success = {"$ref": f"#/components/schemas/{op['creates']}"}
        elif op["target"]:
            success = {"type": "array", "items": {
                "$ref": f"#/components/schemas/{op['target']}"}}
        else:
            success = {"type": "object",
                       "properties": {"ok": {"type": "boolean"}}}
        operation = {
            "operationId": op["name"],
            "summary": op["effect"] or op["name"],
            "requestBody": {
                "required": bool(properties),
                "content": {"application/json": {"schema": {
                    "type": "object", "properties": properties,
                    "required": _required_names(op["inputs"])}}}},
            "responses": {
                "200": {"description": "operation applied",
                        "content": {"application/json":
                                    {"schema": success}}},
                "400": {"description": op["failure"] or
                        "the operation was refused"}},
            "x-whole-actor": op["actor"],
            "x-whole-effect": op["effect"],
            "x-whole-failure": op["failure"],
            "x-whole-offline": op["offline"],
        }
        paths.setdefault(path, {})[method] = operation
    return {
        "openapi": "3.0.3",
        "info": {"title": facts["product"]["name"], "version": version,
                 "description": facts["product"]["outcome"]},
        "paths": paths,
        "components": {"schemas": schemas},
        "x-whole-actors": [a["name"] for a in facts["actors"]],
        "x-whole-targets": facts["product"]["targets"],
    }


# ---------------------------------------------------------------------------
# Export: GraphQL SDL
# ---------------------------------------------------------------------------

_GQL_TYPES = {"Text": "String", "Integer": "Int", "Quantity": "Int",
              "Decimal": "Float", "Money": "Float", "Boolean": "Boolean",
              "Id": "ID", "Date": "Date", "DateTime": "DateTime",
              "Time": "Time", "Email": "String", "Phone": "String",
              "Url": "String", "Status": "String", "Duration": "Int",
              "TimeRange": "String", "File": "String"}


def _gql_type_for(type_name, entity_names, enum_name=None):
    values = _enum_values(type_name)
    if values is not None:
        return enum_name or "String"
    canon = _typed.canonical_type(type_name, entity_names) or type_name
    if canon in entity_names:
        return canon
    if isinstance(canon, str) and canon.startswith("List<"):
        return "[" + _gql_type_for(canon[5:-1], entity_names) + "]"
    return _GQL_TYPES.get(canon, "String")


def export_graphql(graph_or_source):
    """Export a Whole graph as GraphQL SDL.

    Entities become object types (``graphql-input:`` entities become
    ``input`` types again), ``Enum[...]`` fields become named enum
    types (the original enum name is restored from ``source_enums``),
    a status field becomes an enum of its lifecycle, ``unique``
    becomes a ``@unique`` directive (declared at the top, since
    GraphQL has no uniqueness), and operations become Query fields
    (read effects) or Mutation fields (everything else) -- unless the
    graph was imported from GraphQL, in which case only the imported
    root fields are exported, with their original names and kinds,
    and synthesized create operations are left out.
    """
    facts = _graph_facts(_coerce_graph(graph_or_source))
    entity_names = facts["entity_names"]
    enum_types = {}      # enum type name -> values
    lines = [f"# {facts['product']['name']} -- exported from Whole.",
             "# @unique is a Whole extension: GraphQL has no "
             "uniqueness constraint.",
             "directive @unique on FIELD_DEFINITION", ""]
    if any(f["type"] in ("Date", "DateTime", "Time")
           for e in facts["entities"] for f in e["fields"]):
        for scalar in ("Date", "DateTime", "Time"):
            if any(f["type"] == scalar
                   for e in facts["entities"] for f in e["fields"]):
                lines.append(f"scalar {scalar}")
        lines.append("")

    def enum_name_for(owner, field):
        for entry in owner.get("source_enums") or []:
            if ":" in entry:
                fname, ename = entry.split(":", 1)
                if fname == field["name"]:
                    return ename
        return _pascal(owner["name"]) + _pascal(field["name"])

    for entity in facts["entities"]:
        kind = "input" if entity["source"].startswith(
            "graphql-input:") else "type"
        lines.append(f"{kind} {entity['name']} {{")
        for field in entity["fields"]:
            values = _enum_values(field["type"])
            if values is not None:
                ename = enum_name_for(entity, field)
                enum_types[ename] = values
                gql_type = ename
            elif field["type"] == "Status" and entity["lifecycle"]:
                ename = enum_name_for(entity, field)
                enum_types[ename] = list(entity["lifecycle"])
                gql_type = ename
            else:
                gql_type = _gql_type_for(field["type"], entity_names)
            required = "optional" not in field["modifiers"]
            unique = " @unique" if "unique" in field["modifiers"] \
                and kind == "type" else ""
            lines.append(f"  {field['name']}: {gql_type}"
                         f"{'!' if required else ''}{unique}")
        lines += ["}", ""]
    for ename, values in enum_types.items():
        lines.append(f"enum {ename} {{")
        lines += [f"  {value}" for value in values]
        lines += ["}", ""]

    imported = [op for op in facts["operations"]
                if op["source"].startswith("graphql:")]
    exported_ops = imported if imported else facts["operations"]
    queries, mutations = [], []
    for op in exported_ops:
        source_match = re.match(r"graphql:(query|mutation|subscription)"
                                r"\s+(\w+)", op["source"] or "")
        if source_match:
            root_kind, field_name = source_match.groups()
            if root_kind == "subscription":
                root_kind = "query"
        else:
            root_kind = "query" if re.match(
                r"\s*(read|list|get|fetch)\b", op["effect"], re.I) \
                else "mutation"
            field_name = _snake(op["name"])
            # camelCase the field name, GraphQL convention.
            parts = field_name.split("_")
            field_name = parts[0] + "".join(p.title() for p in parts[1:])
        args = []
        for field in op["inputs"]:
            gql_type = _gql_type_for(field["type"], entity_names)
            if "optional" not in field["modifiers"]:
                gql_type += "!"
            args.append(f"{field['name']}: {gql_type}")
        verbatim = re.search(r"->\s*(\[[^\]]*\][!]?|[A-Za-z_]\w*[!]?)",
                             op["source"] or "")
        if source_match and verbatim:
            return_type = verbatim.group(1)
        elif op["creates"] or op["target"]:
            return_type = op["creates"] or op["target"]
            if root_kind == "query" and not op["creates"]:
                return_type = f"[{return_type}!]!"
        else:
            return_type = "Boolean!"
        arg_text = f"({', '.join(args)})" if args else ""
        line = f"  {field_name}{arg_text}: {return_type}"
        (queries if root_kind == "query" else mutations).append(line)
    if not queries:
        queries.append("  _health: Boolean!")
    lines.append("type Query {")
    lines += queries
    lines += ["}", ""]
    if mutations:
        lines.append("type Mutation {")
        lines += mutations
        lines += ["}", ""]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Export: SQL DDL
# ---------------------------------------------------------------------------

_SQL_EXPORT_TYPES = {"Text": "TEXT", "Integer": "INTEGER",
                     "Quantity": "INTEGER", "Decimal": "NUMERIC",
                     "Money": "NUMERIC(12, 2)", "Boolean": "BOOLEAN",
                     "Date": "DATE", "DateTime": "TIMESTAMP",
                     "Time": "TIME", "Email": "TEXT", "Phone": "TEXT",
                     "Url": "TEXT", "Status": "TEXT", "Id": "INTEGER",
                     "Duration": "INTEGER", "TimeRange": "TEXT",
                     "File": "TEXT"}


def export_sql(graph_or_source):
    """Export a Whole graph as SQL DDL (Postgres-flavoured, portable).

    One ``CREATE TABLE`` per entity; the original table name is
    restored from ``source: "sql:<table>"`` when present, otherwise
    the snake_case entity name is used. ``unique``/``required``
    become UNIQUE / NOT NULL, a declared ``primary_key`` (or a unique
    ``id``) becomes PRIMARY KEY, entity-typed fields become
    ``INTEGER REFERENCES <table>(id)``, ``Enum[...]`` and status
    lifecycles become CHECK ... IN constraints, and ``List<T>``
    becomes TEXT with a comment (a join table is a design decision
    the exporter does not invent). Identifiers are double-quoted.
    The output re-imports through :func:`import_sql`.
    """
    facts = _graph_facts(_coerce_graph(graph_or_source))
    entity_names = facts["entity_names"]
    table_of = {}
    for entity in facts["entities"]:
        if entity["source"].startswith("sql:"):
            table_of[entity["name"]] = entity["source"][4:]
        else:
            table_of[entity["name"]] = _snake(entity["name"])
    blocks = [f"-- {facts['product']['name']} -- exported from Whole."]
    for entity in facts["entities"]:
        table = table_of[entity["name"]]
        primary = [c.strip() for c in entity["primary_key"].split(",")
                   if c.strip()]
        if not primary and any(f["name"] == "id" and
                               "unique" in f["modifiers"]
                               for f in entity["fields"]):
            primary = ["id"]
        columns, constraints = [], []
        for field in entity["fields"]:
            values = _enum_values(field["type"])
            canon = _typed.canonical_type(field["type"], entity_names) \
                or field["type"]
            comment = ""
            if values is not None:
                sql_type = "TEXT"
                constraints.append(
                    f'CHECK ("{field["name"]}" IN ('
                    + ", ".join(f"'{v}'" for v in values) + "))")
            elif canon in entity_names:
                sql_type = "INTEGER"
                comment = f" REFERENCES \"{table_of[canon]}\"(id)"
            elif isinstance(canon, str) and canon.startswith("List<"):
                sql_type = "TEXT"
                comment = (f" -- List<{canon[5:-1]}> flattened to TEXT; "
                           "use a join table in a real schema")
            else:
                sql_type = _SQL_EXPORT_TYPES.get(canon, "TEXT")
            parts = [f'"{field["name"]}"', sql_type]
            if primary == [field["name"]]:
                parts.append("PRIMARY KEY")
            else:
                if "unique" in field["modifiers"]:
                    parts.append("UNIQUE")
                if "optional" not in field["modifiers"]:
                    parts.append("NOT NULL")
            if field["type"] == "Status" and entity["lifecycle"]:
                constraints.append(
                    f'CHECK ("{field["name"]}" IN ('
                    + ", ".join(f"'{v}'" for v in entity["lifecycle"])
                    + "))")
            columns.append("  " + " ".join(parts) + comment)
        if len(primary) > 1:
            columns.append("  PRIMARY KEY (" + ", ".join(
                f'"{c}"' for c in primary) + ")")
        columns += ["  " + c for c in constraints]
        blocks.append(f'CREATE TABLE "{table}" (\n'
                      + ",\n".join(columns) + "\n);")
    return "\n\n".join(blocks) + "\n"


# ---------------------------------------------------------------------------
# Export: TypeScript declarations
# ---------------------------------------------------------------------------

_TS_TYPES = {"Text": "string", "Integer": "number", "Quantity": "number",
             "Decimal": "number", "Money": "number", "Boolean": "boolean",
             "Id": "string", "Date": "string", "DateTime": "string",
             "Time": "string", "Email": "string", "Phone": "string",
             "Url": "string", "Status": "string", "Duration": "number",
             "TimeRange": "string", "File": "string"}


def _ts_type_for(type_name, entity_names, entity=None):
    values = _enum_values(type_name)
    if values is not None:
        return " | ".join(json.dumps(v) for v in values)
    canon = _typed.canonical_type(type_name, entity_names) or type_name
    if canon in entity_names:
        return canon
    if isinstance(canon, str) and canon.startswith("List<"):
        inner = _ts_type_for(canon[5:-1], entity_names)
        return f"Array<{inner}>"
    if canon == "Status" and entity and entity.get("lifecycle"):
        return " | ".join(json.dumps(v) for v in entity["lifecycle"])
    return _TS_TYPES.get(canon, "string")


def export_typescript(graph_or_source):
    """Export a Whole graph as TypeScript declarations (.d.ts text).

    One ``export interface`` per entity (``Enum[...]`` and status
    lifecycles become string-literal unions, optional fields get
    ``?``), one ``<Operation>Input`` interface plus an
    ``<Operation>Operation`` function type per operation, and a
    ``WholeActor`` union of the declared actors. Types only -- this
    is a contract for a TypeScript team, not a runtime.
    """
    facts = _graph_facts(_coerce_graph(graph_or_source))
    entity_names = facts["entity_names"]
    lines = [f"// {facts['product']['name']} -- exported from Whole.",
             f"// {facts['product']['outcome']}", ""]
    if facts["actors"]:
        lines.append("export type WholeActor = " + " | ".join(
            json.dumps(a["name"]) for a in facts["actors"]) + ";")
        lines.append("")
    for entity in facts["entities"]:
        lines.append(f"export interface {entity['name']} {{")
        for field in entity["fields"]:
            optional = "?" if "optional" in field["modifiers"] else ""
            lines.append(
                f"  {field['name']}{optional}: "
                f"{_ts_type_for(field['type'], entity_names, entity)};")
        lines += ["}", ""]
    for op in facts["operations"]:
        lines.append(f"export interface {op['name']}Input {{")
        for field in op["inputs"]:
            optional = "?" if "optional" in field["modifiers"] else ""
            lines.append(
                f"  {field['name']}{optional}: "
                f"{_ts_type_for(field['type'], entity_names)};")
        lines.append("}")
        result = op["creates"] or op["target"] or "void"
        if op["target"] and not op["creates"] and re.match(
                r"\s*(read|list|get|fetch)\b", op["effect"], re.I):
            result = f"Array<{result}>"
        lines.append(
            f"export type {op['name']}Operation = "
            f"(actor: WholeActor, input: {op['name']}Input) => "
            f"Promise<{result}>;")
        lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Export: MCP manifest + A2A agent card
# ---------------------------------------------------------------------------

def export_mcp_manifest(graph_or_source, version="1.0.0"):
    """Export operations as an MCP tool manifest (dict).

    Shape follows the MCP tool listing (``name``, ``description``,
    ``inputSchema``) so a host can register the tools directly; the
    Whole facts MCP has no slot for (actor permission, failure and
    offline branches, created entity) ride in ``annotations`` and
    ``x-whole-*`` keys. ``mcp_tools`` mirrors ``tools`` in the shape
    ``whole.generator.manifests`` already emits.
    """
    facts = _graph_facts(_coerce_graph(graph_or_source))
    entity_names = facts["entity_names"]
    tools = []
    for op in facts["operations"]:
        properties = {f["name"]: _json_schema_for(f["type"],
                                                  entity_names)
                      for f in op["inputs"]}
        tools.append({
            "name": op["name"],
            "description": op["effect"] or op["name"],
            "inputSchema": {"type": "object", "properties": properties,
                            "required": _required_names(op["inputs"])},
            "annotations": {
                "actor": op["actor"],
                "readOnlyHint": bool(re.match(
                    r"\s*(read|list|get|fetch)\b", op["effect"], re.I)),
                "destructiveHint": bool(re.search(
                    r"\b(delete|remove|cancel|archive)\b", op["effect"],
                    re.I)),
                "idempotentHint": not op["money"],
            },
            "x-whole-failure": op["failure"],
            "x-whole-offline": op["offline"],
            "x-whole-creates": op["creates"],
            "x-whole-target": op["target"],
        })
    return {
        "name": _snake(facts["product"]["name"]),
        "version": version,
        "description": facts["product"]["outcome"],
        "tools": tools,
        "mcp_tools": tools,
        "x-whole-actors": [a["name"] for a in facts["actors"]],
        "x-whole-entities": entity_names,
    }


def export_a2a_agent_card(graph_or_source,
                          base_url="https://example.invalid",
                          version="1.0.0"):
    """Export an A2A agent card (dict) for the product.

    Follows the A2A agent-card shape (name, description, url, version,
    capabilities, default input/output modes, skills): each Whole
    operation becomes one skill whose id is the snake_case operation
    name and whose tags carry the actor permission. ``base_url`` is a
    placeholder by default and MUST be replaced with the real agent
    endpoint before publishing the card at
    ``/.well-known/agent-card.json``; nothing here contacts a network
    or registers the agent anywhere.
    """
    facts = _graph_facts(_coerce_graph(graph_or_source))
    skills = []
    for op in facts["operations"]:
        skills.append({
            "id": _snake(op["name"]),
            "name": op["name"],
            "description": op["effect"] or op["name"],
            "tags": [t for t in (op["actor"],
                                 "money" if op["money"] else "")
                     if t],
            "examples": [f"{op['name']} with " + ", ".join(
                f["name"] for f in op["inputs"])] if op["inputs"]
            else [op["name"]],
            "inputModes": ["application/json"],
            "outputModes": ["application/json"],
        })
    return {
        "protocolVersion": "0.3.0",
        "name": facts["product"]["name"],
        "description": facts["product"]["outcome"],
        "url": base_url.rstrip("/") + "/a2a",
        "provider": {"organization": facts["product"]["name"],
                     "url": base_url},
        "version": version,
        "capabilities": {"streaming": False,
                         "pushNotifications": False,
                         "stateTransitionHistory": False},
        "defaultInputModes": ["text/plain", "application/json"],
        "defaultOutputModes": ["text/plain", "application/json"],
        "skills": skills,
        "supportsAuthenticatedExtendedCard": False,
        "x-whole-actors": [a["name"] for a in facts["actors"]],
        "x-whole-entities": facts["entity_names"],
        "x-whole-note": "Replace the placeholder url with the real "
                        "agent endpoint before publishing this card.",
    }


export_a2a_manifest = export_a2a_agent_card


# ---------------------------------------------------------------------------
# Legacy adapter: wrap an existing system as Whole operations
#
# Spec dict (the declaration format; see docs/INTERCHANGE.md):
#   {
#     "name": "LegacyBilling", "system": "BillingCo SOAP service",
#     "protocol": "http"|"soap"|"grpc"|"sql"|"queue"|"file",
#     "endpoint": "https://billing.example.com/api",
#     "auth": {"type": "api_key", "secret_ref": "env:BILLING_KEY"},
#     "actors": ["Customer", "Owner"],
#     "permissions": {"billing_admin": "Owner", ...},  # legacy role
#                                                      # -> Whole actor
#     "consent": {"actor": "Customer", "limits": "max ...; revocable"},
#     "audit": {"sink": "audit_log", "retain_days": 365},
#     "entities": [{"name": "Invoice", "fields": [...]}],
#     "operations": [{
#        "name": "ChargeCard", "actor": "Customer",
#        "permission": "billing:charge",
#        "input": [{"name": "amount", "type": "Money",
#                   "required": True}],
#        "effect": "create Invoice with status issued",
#        "failure": "...", "offline": "...",
#        "consent": True, "audit": True, "idempotent": True,
#        "timeout_ms": 5000}],
#   }
# Secrets are references only ("env:NAME", "vault:path"); a raw secret
# value anywhere in the spec is ADAPT006, an error.
# ---------------------------------------------------------------------------

_ADAPT_PROTOCOLS = {"http", "https", "soap", "grpc", "sql", "queue",
                    "file", "sftp", "webhook"}
_SECRET_KEYS = {"password", "secret", "token", "api_key", "apikey",
                "private_key", "credential", "credentials"}
_SECRET_REF_RE = re.compile(r"^(env|vault|secret|ref):")


def _adapt_diag(code, severity, message, repair, node=None):
    diag = _diag(code, severity, message, repair, node=node)
    diag["impact"] = ["the legacy system cannot be wrapped safely"] \
        if severity == "error" else \
        ["the adapter works but a safeguard is missing"]
    return diag


def _adapter_inputs(op):
    """Normalise an adapter operation's inputs to field IR."""
    raw = op.get("input") or op.get("inputs") or []
    if isinstance(raw, dict):
        raw = [{"name": name, "type": type_name}
               for name, type_name in raw.items()]
    inputs = []
    for item in raw:
        if isinstance(item, str):
            name, _, type_name = item.partition(":")
            inputs.append(_field(_snake(name), type_name.strip()
                                 or "Text", ["required"]))
        elif isinstance(item, dict) and item.get("name"):
            modifiers = ["required"] if item.get("required", True) \
                else ["optional"]
            inputs.append(_field(_snake(item["name"]),
                                 item.get("type") or "Text", modifiers))
    return inputs


def _find_raw_secrets(node, path="spec"):
    found = []
    if isinstance(node, dict):
        for key, value in node.items():
            if str(key).lower() in _SECRET_KEYS and \
                    isinstance(value, str) and value and \
                    not _SECRET_REF_RE.match(value):
                found.append(f"{path}.{key}")
            found.extend(_find_raw_secrets(value, f"{path}.{key}"))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            found.extend(_find_raw_secrets(value, f"{path}[{index}]"))
    return found


def validate_adapter(spec):
    """Validate a legacy-adapter spec; returns ADAPT0xx diagnostics.

    ADAPT001 missing name/system · ADAPT002 no/duplicate/misnamed
    operations · ADAPT003 operation actor missing or undeclared ·
    ADAPT004 failure/offline branch missing · ADAPT005 money operation
    without consent · ADAPT006 raw secret in the spec (or no auth on a
    writing adapter) · ADAPT007 audit missing/disabled on a write ·
    ADAPT008 permission mapping missing/incomplete · ADAPT009 unknown
    protocol or non-https endpoint · ADAPT010 unknown/duplicate input
    type · ADAPT011 unsafe retry on a non-idempotent write ·
    ADAPT012 timeout missing or implausible.
    """
    diagnostics = []
    if not isinstance(spec, dict):
        return [_adapt_diag(
            "ADAPT001", "error",
            f"adapter spec must be a dict, got {type(spec).__name__}",
            "Pass a spec dict; see docs/INTERCHANGE.md for the shape.")]
    if not spec.get("name") or not (spec.get("system")
                                    or spec.get("provider")):
        diagnostics.append(_adapt_diag(
            "ADAPT001", "error",
            "adapter spec needs both 'name' and 'system' (the existing "
            "system being wrapped)",
            "Name the adapter and the legacy system it wraps."))
    protocol = str(spec.get("protocol") or "http").lower()
    if protocol not in _ADAPT_PROTOCOLS:
        diagnostics.append(_adapt_diag(
            "ADAPT009", "error",
            f"unknown adapter protocol {protocol!r}",
            f"Use one of {sorted(_ADAPT_PROTOCOLS)}."))
    endpoint = str(spec.get("endpoint") or spec.get("base_url") or "")
    if endpoint and protocol in ("http", "https", "soap", "webhook") \
            and not endpoint.startswith("https://") \
            and "localhost" not in endpoint \
            and "127.0.0.1" not in endpoint:
        diagnostics.append(_adapt_diag(
            "ADAPT009", "warning",
            f"adapter endpoint {endpoint!r} is not https",
            "Use https for anything leaving the machine; plain http "
            "leaks credentials and payloads."))
    for path in _find_raw_secrets(spec):
        diagnostics.append(_adapt_diag(
            "ADAPT006", "error",
            f"raw secret value at {path}; secrets are references only",
            "Replace it with a reference like 'env:NAME' or "
            "'vault:path' and rotate the exposed secret."))
    operations = spec.get("operations") or []
    if not operations:
        diagnostics.append(_adapt_diag(
            "ADAPT002", "error", "adapter declares no operations",
            "List the legacy capabilities being wrapped as operations."))
    actors = [str(a) for a in _as_list(spec.get("actors"))]
    permissions = spec.get("permissions") or {}
    if not isinstance(permissions, dict):
        permissions = {}
        diagnostics.append(_adapt_diag(
            "ADAPT008", "error",
            "'permissions' must map legacy roles to Whole actors",
            "Use {\"legacy_role\": \"WholeActor\", ...}."))
    for legacy_role, actor in permissions.items():
        if actors and actor not in actors:
            diagnostics.append(_adapt_diag(
                "ADAPT008", "error",
                f"permission mapping {legacy_role!r} -> {actor!r} "
                "names an actor not in spec['actors']",
                "Declare the actor or fix the mapping."))
    consent_spec = spec.get("consent") or {}
    audit_spec = spec.get("audit")
    auth = spec.get("auth") or {}
    seen_ops = set()
    for op in operations:
        if not isinstance(op, dict):
            diagnostics.append(_adapt_diag(
                "ADAPT002", "error",
                f"adapter operation is not a dict: {op!r}",
                "Each operation is a dict with name/actor/input/"
                "effect/failure."))
            continue
        name = str(op.get("name") or "")
        node = f"operation:{name}" if name else None
        if not re.fullmatch(r"[A-Z][A-Za-z0-9]*", name):
            diagnostics.append(_adapt_diag(
                "ADAPT002", "error",
                f"adapter operation name {name!r} is not PascalCase",
                "Name operations like Whole operations: ChargeCard.",
                node=node))
        if name in seen_ops:
            diagnostics.append(_adapt_diag(
                "ADAPT002", "error",
                f"duplicate adapter operation {name!r}",
                "Each wrapped capability is declared once.", node=node))
        seen_ops.add(name)
        actor = op.get("actor")
        if not actor:
            diagnostics.append(_adapt_diag(
                "ADAPT003", "error",
                f"operation {name} declares no actor; wrapped "
                "capabilities still need a permission owner",
                "Set 'actor' to the Whole actor allowed to run it.",
                node=node))
        elif actors and actor not in actors:
            diagnostics.append(_adapt_diag(
                "ADAPT003", "error",
                f"operation {name} actor {actor!r} is not in "
                "spec['actors']",
                "Declare the actor or map the legacy role to a "
                "declared one.", node=node))
        if not op.get("permission") and not permissions:
            diagnostics.append(_adapt_diag(
                "ADAPT008", "warning",
                f"operation {name} has no legacy permission and the "
                "spec has no permission mapping",
                "Record which legacy role/permission the operation "
                "needs, mapped to its Whole actor.", node=node))
        if not op.get("failure") and not spec.get("failure"):
            diagnostics.append(_adapt_diag(
                "ADAPT004", "error",
                f"operation {name} declares no failure branch; a "
                "legacy system failing silently is the failure mode "
                "this construct exists to prevent",
                "State what the user is offered when the legacy call "
                "fails.", node=node))
        if not op.get("offline") and not spec.get("offline"):
            diagnostics.append(_adapt_diag(
                "ADAPT004", "warning",
                f"operation {name} declares no offline behaviour",
                "State queue/refuse/read-only for no-network.",
                node=node))
        effect = _text(op.get("effect"))
        money = _is_money(name, effect) or bool(op.get("money"))
        write = money or bool(re.search(
            r"\b(create|update|delete|move|mark|charge|send|post|put)\b",
            effect, re.I)) or op.get("write", True) and not re.match(
            r"\s*(read|list|get|fetch)\b", effect, re.I)
        if money and not (op.get("consent") or consent_spec):
            diagnostics.append(_adapt_diag(
                "ADAPT005", "error",
                f"money operation {name} has no consent declaration",
                "Add spec['consent'] (actor + limits) or "
                "'consent': true on the operation.", node=node))
        if write and (op.get("audit") is False or
                      (audit_spec is None and op.get("audit") is not True)
                      or (isinstance(audit_spec, dict)
                          and audit_spec.get("enabled") is False)):
            diagnostics.append(_adapt_diag(
                "ADAPT007", "error" if money else "warning",
                f"writing operation {name} has no audit declaration",
                "Declare spec['audit'] (sink + retention); every "
                "wrapped write is audited.", node=node))
        if write and str(auth.get("type") or "none").lower() == "none" \
                and protocol in ("http", "https", "soap", "grpc",
                                 "webhook"):
            diagnostics.append(_adapt_diag(
                "ADAPT006", "warning",
                f"writing operation {name} wraps a network system "
                "with auth type 'none'",
                "Declare how the adapter authenticates (secret_ref "
                "only, never a raw secret).", node=node))
        inputs = _adapter_inputs(op)
        seen_inputs = set()
        for field in inputs:
            if field["name"] in seen_inputs:
                diagnostics.append(_adapt_diag(
                    "ADAPT010", "error",
                    f"operation {name} declares input "
                    f"{field['name']!r} twice",
                    "Declare each input once.", node=node))
            seen_inputs.add(field["name"])
            declared_entities = {
                _pascal(e["name"]) for e in spec.get("entities") or []
                if isinstance(e, dict) and e.get("name")}
            if _typed.canonical_type(field["type"]) is None and \
                    field["type"] not in declared_entities:
                diagnostics.append(_adapt_diag(
                    "ADAPT010", "error",
                    f"operation {name} input {field['name']} has "
                    f"unknown type {field['type']!r}",
                    "Use a Whole type (Text, Money, Integer, ...) or "
                    "a declared entity name.", node=node))
        retry = op.get("retry") or spec.get("retry")
        if retry and not op.get("idempotent") and \
                "idempotency_key" not in seen_inputs:
            diagnostics.append(_adapt_diag(
                "ADAPT011", "warning",
                f"operation {name} retries a non-idempotent write "
                "with no idempotency_key input; a retry can apply "
                "twice",
                "Mark it idempotent only if the legacy system "
                "guarantees it, or add an idempotency_key input.",
                node=node))
        timeout = op.get("timeout_ms", spec.get("timeout_ms"))
        if timeout is None:
            diagnostics.append(_adapt_diag(
                "ADAPT012", "warning",
                f"operation {name} declares no timeout_ms; a hung "
                "legacy call hangs the product",
                "Set a timeout the failure branch can honour.",
                node=node))
        elif not isinstance(timeout, (int, float)) or \
                timeout <= 0 or timeout > 120000:
            diagnostics.append(_adapt_diag(
                "ADAPT012", "warning",
                f"operation {name} timeout_ms {timeout!r} is "
                "implausible (expected 1..120000)",
                "Set a realistic per-call timeout in milliseconds.",
                node=node))
    return diagnostics


def adapter_to_whole(spec, product_name=None):
    """Render a legacy-adapter spec as .whole source (import result).

    Emits an ``integration`` node (provider, purpose, protocol,
    endpoint, auth reference, permission mapping, audit sink), one
    ``operation`` per wrapped capability with its actor/consent/audit
    mapping kept in the ``source:`` provenance, a ``consent`` node when
    consent is declared, ``policy Money`` when money moves, and an
    ``unknown`` for the credential/endpoint decisions a spec cannot
    make. Validation errors (ADAPT0xx) come back as diagnostics and
    nothing is rendered -- a half-safe adapter is refused, not
    guessed at.
    """
    diagnostics = validate_adapter(spec)
    if any(d["severity"] == "error" for d in diagnostics):
        return _failed("legacy_adapter", diagnostics)
    name = _pascal(spec["name"])
    system = _clean(spec.get("system") or spec.get("provider"))
    actors = [str(a) for a in _as_list(spec.get("actors"))] or ["ApiUser"]
    entities = []
    for raw in spec.get("entities") or []:
        if isinstance(raw, dict) and raw.get("name"):
            fields = []
            for item in raw.get("fields") or []:
                if isinstance(item, dict):
                    fields.append(_field(
                        _snake(item.get("name", "value")),
                        item.get("type") or "Text",
                        ["required"] if item.get("required", True)
                        else ["optional"]))
                else:
                    fname, _, ftype = str(item).partition(":")
                    fields.append(_field(_snake(fname),
                                         ftype.strip() or "Text",
                                         ["required"]))
            entities.append({
                "name": _pascal(raw["name"]), "fields": fields,
                "invariants": [_clean(i) for i in
                               _as_list(raw.get("invariant"))],
                "source": f"legacy:{_snake(name)}",
                "comment": f"wrapped from {system}"})
    entity_names = {e["name"] for e in entities}
    permissions = spec.get("permissions") or {}
    consent_spec = spec.get("consent") or {}
    operations = []
    for op in spec.get("operations") or []:
        effect = _clean(op.get("effect")) or (
            f"record the {op['name']} request against the legacy "
            "system and return the result")
        match = re.search(r"\bcreate\s+(\w+)", effect)
        if match and match.group(1) not in entity_names:
            diagnostics.append(_adapt_diag(
                "ADAPT013", "warning",
                f"operation {op['name']} effect creates "
                f"{match.group(1)}, which the spec does not declare "
                "as an entity; effect downgraded to an audited record",
                "Declare the entity under spec['entities'] to keep "
                "the create effect."))
            effect = (f"record the {op['name']} request against the "
                      "legacy system and return the result")
        provenance = [f"legacy:{_snake(name)}.{_snake(op['name'])}"]
        if op.get("permission"):
            provenance.append(f"permission {op['permission']}")
        if op.get("consent") or consent_spec:
            provenance.append("consent required")
        provenance.append("audited")
        if op.get("timeout_ms") or spec.get("timeout_ms"):
            provenance.append(
                f"timeout {op.get('timeout_ms') or spec.get('timeout_ms')}ms")
        operations.append({
            "name": op["name"], "actor": op.get("actor") or actors[0],
            "inputs": _adapter_inputs(op), "effect": effect,
            "failure": _clean(op.get("failure") or spec.get("failure")),
            "offline": _clean(op.get("offline") or spec.get("offline")
                              or "refuse honestly and offer retry on "
                                 "reconnect (imported default)"),
            "source": "; ".join(provenance),
            "money": _is_money(op["name"], effect)
                     or bool(op.get("money")),
        })
    auth = spec.get("auth") or {}
    audit_spec = spec.get("audit") or {}
    mapping = ", ".join(f"{role} -> {actor}"
                        for role, actor in permissions.items()) \
        or "actor per operation (see source lines)"
    integration = [
        f"integration {name} {{",
        f'  provider: "{system}"',
        f'  purpose: "wrap {system} as Whole operations with consent, '
        'audit and permission mapping"',
        f"  protocol: {str(spec.get('protocol') or 'http').lower()}",
    ]
    if spec.get("endpoint") or spec.get("base_url"):
        integration.append(
            f'  endpoint: "{_clean(spec.get("endpoint") or spec.get("base_url"))}"')
    if auth:
        integration.append(
            f'  auth: "{_clean(auth.get("type", "none"))} via '
            f'{_clean(auth.get("secret_ref", "no secret"))}"')
    integration += [
        f'  permissions: "{_clean(mapping)}"',
        f'  audit: "{_clean(audit_spec.get("sink", "audit_log") if isinstance(audit_spec, dict) else "audit_log")}; every wrapped call recorded"',
        f'  failure: "{_clean(spec.get("failure") or "legacy call failed: show the error, keep entered data, offer retry")}"',
        "}", "",
    ]
    consent_blocks = []
    money_ops = [op["name"] for op in operations if op["money"]]
    consent_ops = [op["name"] for op in spec.get("operations") or []
                   if op.get("consent")] or money_ops
    if consent_spec or consent_ops:
        consent_actor = consent_spec.get("actor") or actors[0]
        if consent_actor not in actors:
            consent_actor = actors[0]
        consent_blocks = [
            f"consent {name}Consent {{",
            f"  actor: {consent_actor}",
            f"  operations: [{', '.join(consent_ops)}]",
            f'  limits: "{_clean(consent_spec.get("limits") or "only what the user confirmed, revocable anytime (imported default)")}"',
            "}", "",
        ]
    source, operations = _render(
        f"legacy adapter {name}", product_name or name,
        f"{system} capabilities are available from one place with "
        "consent and audit (imported outcome, review)",
        entities, operations, diagnostics,
        extra_blocks=integration + consent_blocks,
        actors=tuple(actors),
        unknowns=[(
            "LegacyCredentials", [op["name"] for op in operations],
            f"Who owns the {system} credential, how is it rotated, "
            "and what happens when the legacy system is retired? The "
            "spec carries a secret reference, never the secret.",
            "adapter_refuses_without_credential")])
    return _result("legacy_adapter", source, entities, operations,
                   diagnostics)


def adapter_from_graph(graph_or_source):
    """Recover an adapter spec dict from a graph's integration nodes."""
    facts = _graph_facts(_coerce_graph(graph_or_source))
    if not facts["integrations"]:
        raise InterchangeError(
            "graph declares no integration node to recover an adapter "
            "spec from")
    integration = facts["integrations"][0]
    fields = integration["fields"]
    operations = []
    for op in facts["operations"]:
        if op["source"].startswith("legacy:") or \
                not facts["integrations"][1:]:
            operations.append({
                "name": op["name"], "actor": op["actor"],
                "input": [{"name": f["name"], "type": f["type"],
                           "required": "optional" not in f["modifiers"]}
                          for f in op["inputs"]],
                "effect": op["effect"], "failure": op["failure"],
                "offline": op["offline"],
                "consent": "consent required" in op["source"],
                "audit": True,
            })
    return {
        "name": integration["name"],
        "system": _text(fields.get("provider")),
        "protocol": _text(fields.get("protocol")) or "http",
        "endpoint": _text(fields.get("endpoint")),
        "actors": [a["name"] for a in facts["actors"]],
        "operations": operations,
    }


class LegacyAdapter:
    """Runtime-shaped call stub for a legacy adapter spec.

    ``transport`` is an injected callable
    ``transport(operation_name, payload, meta) -> dict``; this class
    itself never opens a socket. Without a transport every call
    returns a structured ``transport_not_configured`` error -- the
    stub is honest about not calling anything. Every attempt (allowed,
    refused, failed) is appended to ``audit_log`` with actor,
    operation, outcome and timestamp. Permission (actor match),
    consent (money/consent operations need ``consent_granted=True``),
    required-input and type checks run before the transport is
    touched, in that order.
    """

    def __init__(self, spec, transport=None):
        diagnostics = validate_adapter(spec)
        errors = [d for d in diagnostics if d["severity"] == "error"]
        if errors:
            raise InterchangeError(
                "invalid adapter spec: " + "; ".join(
                    f"{d['code']} {d['message']}" for d in errors))
        self.spec = spec
        self.transport = transport
        self.diagnostics = diagnostics
        self.audit_log = []
        self._operations = {op["name"]: op
                            for op in spec.get("operations") or []}
        self._seq = 0

    def _audit(self, operation, actor, outcome, detail=None):
        self._seq += 1
        entry = {"audit_id": f"adapt-{self._seq}",
                 "at": datetime.now(timezone.utc).isoformat(),
                 "adapter": self.spec.get("name"),
                 "operation": operation, "actor": actor,
                 "outcome": outcome, "detail": detail}
        self.audit_log.append(entry)
        return entry

    def call(self, operation, actor, inputs=None, consent_granted=False,
             idempotency_key=None):
        """One wrapped call. Returns {ok, operation, actor, audit_id,
        result} or {ok: False, ..., error: {code, message}}."""
        inputs = dict(inputs or {})
        op = self._operations.get(operation)
        if op is None:
            entry = self._audit(operation, actor, "refused",
                                "unknown operation")
            return {"ok": False, "operation": operation, "actor": actor,
                    "audit_id": entry["audit_id"],
                    "error": {"code": "unknown_operation",
                              "message": f"{operation} is not a "
                                         "wrapped operation"}}
        required_actor = op.get("actor")
        permissions = self.spec.get("permissions") or {}
        allowed = {required_actor} | {
            mapped for mapped in permissions.values()
            if mapped == required_actor}
        if actor not in allowed:
            entry = self._audit(operation, actor, "refused",
                                "permission denied")
            return {"ok": False, "operation": operation, "actor": actor,
                    "audit_id": entry["audit_id"],
                    "error": {"code": "permission_denied",
                              "message": f"{actor} may not run "
                                         f"{operation}; it belongs to "
                                         f"{required_actor}"}}
        money = _is_money(operation, op.get("effect")) or \
            bool(op.get("money"))
        if (money or op.get("consent") or self.spec.get("consent")) \
                and (money or op.get("consent")) \
                and not consent_granted:
            entry = self._audit(operation, actor, "refused",
                                "consent required")
            return {"ok": False, "operation": operation, "actor": actor,
                    "audit_id": entry["audit_id"],
                    "error": {"code": "consent_required",
                              "message": f"{operation} needs recorded "
                                         "consent before it runs"}}
        coerced = {}
        for field in _adapter_inputs(op):
            value = inputs.get(field["name"])
            if value in (None, ""):
                if "required" in field["modifiers"]:
                    entry = self._audit(operation, actor, "refused",
                                        f"missing {field['name']}")
                    return {"ok": False, "operation": operation,
                            "actor": actor,
                            "audit_id": entry["audit_id"],
                            "error": {"code": "validation_failed",
                                      "message": f"{operation} is "
                                                 f"missing required "
                                                 f"input "
                                                 f"{field['name']}"}}
                continue
            ok, value, message = _typed.validate_value(
                field["type"], value)
            if not ok:
                entry = self._audit(operation, actor, "refused", message)
                return {"ok": False, "operation": operation,
                        "actor": actor, "audit_id": entry["audit_id"],
                        "error": {"code": "validation_failed",
                                  "message": f"{field['name']}: "
                                             f"{message}"}}
            coerced[field["name"]] = value
        if self.transport is None:
            entry = self._audit(operation, actor, "not_configured",
                                "no transport injected")
            return {"ok": False, "operation": operation, "actor": actor,
                    "audit_id": entry["audit_id"],
                    "error": {"code": "transport_not_configured",
                              "message": "no transport was injected; "
                                         "the adapter stub makes no "
                                         "network call"}}
        meta = {"actor": actor, "permission": op.get("permission"),
                "timeout_ms": op.get("timeout_ms",
                                     self.spec.get("timeout_ms")),
                "idempotency_key": idempotency_key,
                "auth_ref": (self.spec.get("auth") or {}).get(
                    "secret_ref")}
        try:
            result = self.transport(operation, coerced, meta)
        except Exception as exc:  # legacy failure -> declared branch
            entry = self._audit(operation, actor, "failed", str(exc))
            return {"ok": False, "operation": operation, "actor": actor,
                    "audit_id": entry["audit_id"],
                    "error": {"code": "legacy_call_failed",
                              "message": _clean(op.get("failure") or
                                                self.spec.get("failure")
                                                or str(exc))}}
        entry = self._audit(operation, actor, "applied")
        return {"ok": True, "operation": operation, "actor": actor,
                "audit_id": entry["audit_id"], "result": result}


# ---------------------------------------------------------------------------
# Format dispatch (for the CLI the coordinator wires)
# ---------------------------------------------------------------------------

IMPORTERS = {"sql": import_sql, "graphql": import_graphql,
             "protobuf": import_protobuf, "proto": import_protobuf,
             "json_schema": import_json_schema,
             "json-schema": import_json_schema, "csv": import_csv}
EXPORTERS = {"openapi": export_openapi, "graphql": export_graphql,
             "sql": export_sql, "typescript": export_typescript,
             "ts": export_typescript, "mcp": export_mcp_manifest,
             "a2a": export_a2a_agent_card}


def import_format(fmt, text, **kwargs):
    """Dispatch to an importer by name; unknown format is IX000."""
    importer = IMPORTERS.get(str(fmt).lower())
    if importer is None:
        return _failed(str(fmt), [_diag(
            "IX000", "error", f"unknown import format {fmt!r}",
            f"Use one of {sorted(IMPORTERS)} (OpenAPI lives in "
            "whole.interop.import_openapi).")])
    return importer(text, **kwargs)


def export_format(fmt, graph_or_source, **kwargs):
    """Dispatch to an exporter by name (dict for JSON formats, str
    for SDL/DDL/.d.ts)."""
    exporter = EXPORTERS.get(str(fmt).lower())
    if exporter is None:
        raise InterchangeError(
            f"unknown export format {fmt!r}; use one of "
            f"{sorted(EXPORTERS)}")
    return exporter(graph_or_source, **kwargs)


CLI_SNIPPET = '''\
# --- coordinator: wire into whole/cli.py (do not edit from Lane 8) ---
# Add "import-format", "export-format", "adapter-check" to the command
# list, then dispatch before the generic file handling:
#
#     if args.command == "import-format":
#         # whole import-format <sql|graphql|protobuf|json_schema|csv>
#         #                     <file> [--out file.whole]
#         from .interchange import import_format
#         fmt, path = args.file, args.extra[0]
#         with open(path, encoding="utf-8") as handle:
#             result = import_format(fmt, handle.read())
#         for diag in result["diagnostics"]:
#             print(json.dumps(diag))
#         if not result["source"]:
#             return 1
#         if args.out:
#             with open(args.out, "w", encoding="utf-8") as handle:
#                 handle.write(result["source"])
#             print(f"Imported {path} ({fmt}) -> {args.out}")
#         else:
#             print(result["source"])
#         return 0
#
#     if args.command == "export-format":
#         # whole export-format <openapi|graphql|sql|typescript|mcp|a2a>
#         #                     <file.whole> [--out file]
#         from .interchange import export_format, InterchangeError
#         fmt, path = args.file, args.extra[0]
#         with open(path, encoding="utf-8") as handle:
#             graph = parse(handle.read())
#         try:
#             exported = export_format(fmt, graph)
#         except InterchangeError as exc:
#             print(json.dumps([{"code": "IX000", "severity": "error",
#                                "message": str(exc)}], indent=2))
#             return 1
#         text = exported if isinstance(exported, str) else \\
#             json.dumps(exported, indent=2)
#         if args.out:
#             with open(args.out, "w", encoding="utf-8") as handle:
#                 handle.write(text)
#             print(f"Exported {path} ({fmt}) -> {args.out}")
#         else:
#             print(text)
#         return 0
#
#     if args.command == "adapter-check":
#         # whole adapter-check <adapter.json> [--out file.whole]
#         from .interchange import adapter_to_whole
#         with open(args.file, encoding="utf-8") as handle:
#             spec = json.load(handle)
#         result = adapter_to_whole(spec)
#         for diag in result["diagnostics"]:
#             print(json.dumps(diag))
#         if not result["source"]:
#             return 1
#         if args.out:
#             with open(args.out, "w", encoding="utf-8") as handle:
#                 handle.write(result["source"])
#         return 0
'''
