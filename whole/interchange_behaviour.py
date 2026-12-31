"""Behaviour-carrying interchange helpers (Whole v1.0.0-rc2, Lane 2).

``whole/interchange.py`` (rc1) imports *shape*: tables, types, messages,
operations. This module wraps those importers -- it does not edit or
fork them -- and carries the *behaviour* the shape importers honestly
reported dropping:

- SQL ``CHECK`` ranges/comparisons, ``DEFAULT`` values and foreign-key
  ``ON DELETE`` / ``ON UPDATE`` actions become entity invariants (plus
  the ``nonneg`` field modifier where a check proves it), with a
  structured ``behaviour`` dict beside the source.
- GraphQL directives (``@auth``/``@requiresAuth``/``@permission``,
  ``@deprecated``, federation ``@key``/``@requires``/``@external``,
  ``@consent``, and anything unknown) become ``policy`` / ``consent`` /
  ``unknown`` nodes, never a silent drop.
- Protocol Buffers field numbers, ``reserved`` ranges/names, ``oneof``
  membership and field options are preserved in a JSON-able manifest
  dict, and ``export_proto`` renders a ``.proto`` back from a graph
  plus that manifest with the original numbers intact.
- OpenAPI ``securitySchemes`` plus global/per-operation ``security``
  requirements (with OAuth scopes) become ``policy`` (and, where user
  consent is what the scheme actually is, ``consent``) nodes.

Every helper returns the rc1 import-result dict
``{format, source, graph, diagnostics, entities, operations}`` plus a
``behaviour`` key. Injected nodes/invariants are re-parsed and
re-checked: if injection ever produced a checker error the helper
returns the *unmodified* base import with a ``BX099`` error diagnostic
instead of shipping broken source. Anything carried only as prose
(an invariant the runtime cannot enforce yet) or not carried at all
is a ``warning`` diagnostic (``BX0xx``), never silent. Standard
library only, no network.
"""
import json
import re

from . import interchange as _ix
from .checker import check as _check
from .parser import ParseError, parse as _parse

__all__ = [
    "import_sql_behaviour", "import_graphql_behaviour",
    "import_protobuf_behaviour", "import_proto_behaviour",
    "import_openapi_behaviour", "proto_manifest", "export_proto",
    "export_proto_manifest", "conformance_report", "EXPORT_LOSSES",
    "CLI_SNIPPET",
]


def _diag(code, severity, message, repair, node=None):
    return {"code": code, "severity": severity, "node": node,
            "line": None, "message": message,
            "impact": ["behaviour is carried as prose or not at all; "
                       "review before relying on it"]
            if severity == "warning" else
            ["behaviour import failed; shape import is unchanged"],
            "repair": repair}


def _clean(value, limit=280):
    text = re.sub(r"\s+", " ", str(value)).strip()
    text = text.replace('"', "'").replace("\\", "/")
    return text[:limit - 1].rstrip() + "…" if len(text) > limit else text


def _snake(name):
    text = re.sub(r"[^A-Za-z0-9]+", "_", str(name)).strip("_")
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", text)
    text = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", "_", text)
    return re.sub(r"_+", "_", text).lower() or "value"


def _pascal(name):
    parts = [p for p in re.split(r"[^A-Za-z0-9]+", str(name)) if p]
    words = []
    for part in parts:
        words.extend(re.findall(
            r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+", part)
            or [part])
    out = "".join(w[:1].upper() + w[1:] for w in words)
    return ("Imported" + out) if (not out or out[0].isdigit()) else out


def _singular(word):
    if word.endswith("ies") and len(word) > 3:
        return word[:-3] + "y"
    if word.endswith(("ses", "xes", "ches", "shes")):
        return word[:-2]
    if word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def _entity_name_for_table(raw_table, graph):
    """Entity the rc1 importer made for a table, via its provenance."""
    for node in graph["nodes"]:
        if node["kind"] == "entity" and \
                (node.get("fields") or {}).get("source") == \
                f"sql:{raw_table}":
            return node["name"]
    return _pascal(_singular(_snake(raw_table)))


def _nodes(graph, kind):
    return [n for n in (graph or {}).get("nodes", [])
            if n.get("kind") == kind]


def _finish(base, source, behaviour, extra_diagnostics):
    """Re-parse/re-check enriched source; fall back loudly on error."""
    diagnostics = list(base["diagnostics"]) + list(extra_diagnostics)
    if not base["source"]:
        return dict(base, diagnostics=diagnostics, behaviour=behaviour)
    try:
        graph = _parse(source)
    except ParseError as exc:  # pragma: no cover - injection bug guard
        diagnostics.append(_diag(
            "BX099", "error",
            f"behaviour injection broke the source ({exc}); returning "
            "the unmodified shape import",
            "Report this as an interchange_behaviour bug with input."))
        return dict(base, diagnostics=diagnostics, behaviour=behaviour)
    errors = [d for d in _check(graph) if d.get("severity") == "error"]
    if errors:
        diagnostics.append(_diag(
            "BX099", "error",
            "behaviour injection produced checker errors ("
            + "; ".join(f"{d.get('code')} {d.get('message')}"
                        for d in errors[:3])
            + "); returning the unmodified shape import",
            "Report this as an interchange_behaviour bug with input."))
        return dict(base, diagnostics=diagnostics, behaviour=behaviour)
    return {"format": base["format"], "source": source, "graph": graph,
            "diagnostics": diagnostics,
            "entities": base["entities"],
            "operations": base["operations"], "behaviour": behaviour}


def _inject_invariants(source, invariants_by_entity):
    """Insert invariant lines before each named entity's closing brace."""
    if not invariants_by_entity:
        return source
    lines, out, current = source.splitlines(), [], None
    for line in lines:
        match = re.match(r"entity\s+(\w+)\s*\{", line)
        if match:
            current = match.group(1)
        if line == "}" and current in invariants_by_entity:
            for invariant in invariants_by_entity[current]:
                if f'invariant: "{_clean(invariant)}"' not in source:
                    out.append(f'  invariant: "{_clean(invariant)}"')
            current = None
        out.append(line)
    return "\n".join(out) + "\n"


def _add_field_modifier(source, entity, field, modifier):
    """Add a modifier to one typed field spec inside one entity block."""
    lines, out, current, done = source.splitlines(), [], None, False
    for line in lines:
        match = re.match(r"entity\s+(\w+)\s*\{", line)
        if match:
            current = match.group(1)
        elif line == "}":
            current = None
        if not done and current == entity and \
                line.strip().startswith("fields:"):
            pattern = re.compile(
                r"(\b" + re.escape(field) + r":\s*[A-Za-z][\w<>\[\], ]*?)"
                r"(\s*(?:,|\]))")
            def _add(m):
                if re.search(r"\b" + modifier + r"\b", m.group(1)):
                    return m.group(0)
                return m.group(1).rstrip() + " " + modifier + m.group(2)
            line, count = pattern.subn(_add, line, count=1)
            done = bool(count)
        out.append(line)
    return "\n".join(out) + "\n", done


def _append_blocks(source, blocks):
    text = source.rstrip() + "\n"
    for block in blocks:
        text += "\n" + block.rstrip() + "\n"
    return text


def _free_name(base_name, graph, taken):
    names = {n["name"] for n in (graph or {}).get("nodes", [])} | taken
    candidate, n = base_name, 2
    while candidate in names:
        candidate = f"{base_name}{n}"
        n += 1
    taken.add(candidate)
    return candidate


# ---------------------------------------------------------------------------
# SQL behaviour: CHECK / DEFAULT / ON DELETE / ON UPDATE
# ---------------------------------------------------------------------------

def _split_top(text, separator=","):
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


def _balanced(text, start):
    """(inner, end_index) for the parenthesised group opening at start."""
    depth, quote = 0, None
    for i in range(start, len(text)):
        ch = text[i]
        if quote:
            if ch == quote:
                quote = None
            continue
        if ch in "'\"`":
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return text[start + 1:i], i
    return text[start + 1:], len(text)


def _sql_tables(text):
    """[(raw_table, body)] for CREATE TABLE statements, comments gone."""
    cleaned = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    cleaned = re.sub(r"--[^\n]*", " ", cleaned)
    tables = []
    for match in re.finditer(
            r"(?is)create\s+table\s+(?:if\s+not\s+exists\s+)?"
            r"([\w.\"`\[\]]+)\s*\(", cleaned):
        raw = match.group(1).rsplit(".", 1)[-1].strip('"`[]')
        body, _end = _balanced(cleaned, match.end() - 1)
        tables.append((raw, body))
    return tables


_NUM = r"-?\d+(?:\.\d+)?"
_OP_WORDS = {">=": "at least", "<=": "at most", ">": "greater than",
             "<": "less than", "=": "equal to", "<>": "not equal to",
             "!=": "not equal to"}


def _describe_check(expr):
    """(prose, [(field, proves_nonneg)], understood) for a CHECK body."""
    text = re.sub(r"\s+", " ", expr).strip()
    while text.startswith("(") and text.endswith(")"):
        inner, end = _balanced(text, 0)
        if end != len(text) - 1:
            break
        text = inner.strip()
    between = re.fullmatch(
        r"(?i)([\w\"`]+)\s+between\s+(" + _NUM + r")\s+and\s+(" +
        _NUM + r")", text)
    if between:
        field = _snake(between.group(1).strip('"`'))
        lo, hi = between.group(2), between.group(3)
        return (f"{field} is between {lo} and {hi} inclusive "
                "(CHECK constraint, imported)",
                [(field, float(lo) >= 0)], True)
    if re.fullmatch(r"(?i)[\w\"`]+\s+in\s*\(.*\)", text):
        return None, [], True        # enum/lifecycle: rc1 carries it
    parts = re.split(r"(?i)\s+and\s+", text)
    if len(parts) > 1:
        prose, fields, understood = [], [], True
        for part in parts:
            sub, sub_fields, sub_ok = _describe_check(part)
            if sub:
                prose.append(sub.replace(
                    " (CHECK constraint, imported)", ""))
            fields.extend(sub_fields)
            understood = understood and sub_ok
        if prose:
            return (" and ".join(prose) +
                    " (CHECK constraint, imported)", fields, understood)
        return None, fields, understood
    compare = re.fullmatch(
        r"(?i)([\w\"`]+)\s*(>=|<=|<>|!=|>|<|=)\s*(" + _NUM + r"|'[^']*')",
        text)
    if compare:
        field = _snake(compare.group(1).strip('"`'))
        op, value = compare.group(2), compare.group(3)
        nonneg = op in (">=", ">") and value.replace(".", "", 1) \
            .lstrip("-").isdigit() and float(value) >= 0
        return (f"{field} is {_OP_WORDS[op]} {value} "
                "(CHECK constraint, imported)",
                [(field, nonneg)], True)
    flipped = re.fullmatch(
        r"(?i)(" + _NUM + r")\s*(>=|<=|>|<)\s*([\w\"`]+)", text)
    if flipped:
        value, op = flipped.group(1), flipped.group(2)
        field = _snake(flipped.group(3).strip('"`'))
        swap = {">=": "<=", "<=": ">=", ">": "<", "<": ">"}
        return (f"{field} is {_OP_WORDS[swap[op]]} {value} "
                "(CHECK constraint, imported)",
                [(field, swap[op] == ">=" and float(value) >= 0)], True)
    cross = re.fullmatch(r"(?i)([\w\"`]+)\s*(>=|<=|<>|!=|>|<)\s*([\w\"`]+)",
                         text)
    if cross:
        left = _snake(cross.group(1).strip('"`'))
        right = _snake(cross.group(3).strip('"`'))
        return (f"{left} is {_OP_WORDS[cross.group(2)]} {right} "
                "(CHECK constraint, imported)", [], True)
    length = re.fullmatch(
        r"(?i)(?:length|char_length)\s*\(\s*([\w\"`]+)\s*\)\s*"
        r"(>=|<=|>|<|=)\s*(\d+)", text)
    if length:
        field = _snake(length.group(1).strip('"`'))
        return (f"{field} length is {_OP_WORDS[length.group(2)]} "
                f"{length.group(3)} characters "
                "(CHECK constraint, imported)", [], True)
    return (f"CHECK ({_clean(text, 160)}) holds "
            "(imported verbatim; not machine-checked)", [], False)


_FK_ACTIONS = {"cascade": "deleting the parent deletes the child row",
               "set null": "deleting the parent clears the reference",
               "set default": "deleting the parent resets the "
                              "reference to its default",
               "restrict": "a parent with children cannot be deleted",
               "no action": "a parent with children cannot be "
                            "deleted (checked at statement end)"}


def import_sql_behaviour(text, product_name="ImportedDatabase"):
    """SQL DDL import carrying CHECK/DEFAULT/FK-action behaviour.

    Wraps :func:`whole.interchange.import_sql`. ``CHECK`` comparisons,
    ranges (``BETWEEN``), cross-column comparisons and length checks
    become entity invariants; a check proving ``field >= 0`` also adds
    the enforceable ``nonneg`` modifier. ``DEFAULT`` becomes an
    invariant naming the default (function defaults such as ``now()``
    warn: Whole has no column-default executor, the creating
    operation must supply the value). ``ON DELETE``/``ON UPDATE``
    actions become invariants on the child entity. ``CHECK ... IN``
    lists stay with the rc1 enum/lifecycle handling. Unrecognised
    CHECK expressions are carried verbatim as invariants with a
    ``BX001`` warning -- present in the graph, honestly unenforced.
    ``result["behaviour"]`` is ``{checks, defaults, foreign_keys}``
    keyed by raw table name.
    """
    base = _ix.import_sql(text, product_name=product_name)
    behaviour = {"checks": {}, "defaults": {}, "foreign_keys": []}
    diagnostics = []
    if not base["source"] or not isinstance(text, str):
        return dict(base, behaviour=behaviour)
    invariants, nonneg = {}, []
    entities = {n["name"]: n for n in _nodes(base["graph"], "entity")}

    for raw_table, body in _sql_tables(text):
        entity = _entity_name_for_table(raw_table, base["graph"])
        node = entities.get(entity, {})
        field_names = (node.get("fields") or {}).get("fields") or []
        lifecycle = (node.get("fields") or {}).get("lifecycle") or []

        def add_invariant(prose):
            bucket = invariants.setdefault(entity, [])
            if prose not in bucket:
                bucket.append(prose)

        # CHECK constraints, table-level and column-level alike.
        for match in re.finditer(r"(?is)\bcheck\s*\(", body):
            expr, _end = _balanced(body, match.end() - 1)
            prose, fields, understood = _describe_check(expr)
            behaviour["checks"].setdefault(raw_table, []).append(
                {"expression": re.sub(r"\s+", " ", expr).strip(),
                 "invariant": prose, "understood": understood})
            if prose is None:
                continue
            add_invariant(prose)
            for field, proves in fields:
                if proves and field in field_names:
                    nonneg.append((entity, field))
                elif field not in field_names:
                    diagnostics.append(_diag(
                        "BX002", "warning",
                        f"{raw_table}: CHECK names column {field!r}, "
                        f"which is not a field of {entity}; invariant "
                        "carried but cannot bind to a field",
                        "Check the column name against the imported "
                        "entity fields.", node=f"entity:{entity}"))
            if not understood:
                diagnostics.append(_diag(
                    "BX001", "warning",
                    f"{raw_table}: CHECK ({_clean(expr, 90)}) is "
                    "carried verbatim as an invariant; Whole does not "
                    "evaluate it yet",
                    "Restate it as a comparison/range invariant or "
                    "enforce it in the creating operation.",
                    node=f"entity:{entity}"))

        # Column defaults.
        for item in _split_top(body):
            col_match = re.match(
                r"(?is)^\s*(\"[^\"]+\"|`[^`]+`|[\w]+)\s+\w+", item)
            default = re.search(
                r"(?is)\bdefault\s+(\([^)]*\)|'[^']*'|[\w.]+(?:\(\))?)",
                item)
            if not col_match or not default:
                continue
            if col_match.group(1).strip('"`').lower() in (
                    "primary", "unique", "foreign", "check",
                    "constraint", "key", "index"):
                continue
            field = _snake(col_match.group(1).strip('"`'))
            value = default.group(1).strip()
            behaviour["defaults"].setdefault(raw_table, {})[field] = value
            add_invariant(
                f"{field} defaults to {value} when not supplied "
                "(DEFAULT, imported)")
            if "(" in value:
                diagnostics.append(_diag(
                    "BX003", "warning",
                    f"{raw_table}.{field}: DEFAULT {value} is a "
                    "function/expression; Whole records it as an "
                    "invariant but no executor evaluates it -- the "
                    "creating operation must supply the value",
                    "Supply the value in the create operation or "
                    "declare a computed field.",
                    node=f"entity:{entity}"))
            if field == "status":
                status_value = _snake(value.strip("'()"))
                if lifecycle and status_value not in lifecycle:
                    diagnostics.append(_diag(
                        "BX003", "warning",
                        f"{raw_table}.status defaults to "
                        f"{status_value!r}, which is not in the "
                        f"imported lifecycle {lifecycle}; one of "
                        "them is wrong",
                        "Align the DEFAULT with the status CHECK/enum "
                        "or extend the lifecycle.",
                        node=f"entity:{entity}"))

        # Foreign-key actions (inline REFERENCES and FK clauses).
        # NOT NULL may be declared on the column while the FK action
        # sits in a separate FOREIGN KEY clause; track both.
        not_null_columns = set()
        for item in _split_top(body):
            col_match = re.match(
                r"(?is)^\s*(\"[^\"]+\"|`[^`]+`|[\w]+)\s", item)
            if col_match and re.search(r"(?is)\bnot\s+null\b", item):
                not_null_columns.add(
                    _snake(col_match.group(1).strip('"`')))
        for item in _split_top(body):
            ref = re.search(
                r"(?is)(?:foreign\s+key\s*\(\s*([\w\"`]+)\s*\)\s*)?"
                r"references\s+([\w.\"`\[\]]+)\s*(?:\([^)]*\))?\s*(.*)$",
                item)
            if not ref:
                continue
            if ref.group(1):
                column = _snake(ref.group(1).strip('"`'))
            else:
                col_match = re.match(
                    r"(?is)^\s*(\"[^\"]+\"|`[^`]+`|[\w]+)\s", item)
                column = _snake(col_match.group(1).strip('"`')) \
                    if col_match else "reference"
            ref_table = ref.group(2).rsplit(".", 1)[-1].strip('"`[]')
            tail = ref.group(3) or ""
            actions = {}
            for event in ("delete", "update"):
                action = re.search(
                    r"(?is)on\s+" + event +
                    r"\s+(cascade|set\s+null|set\s+default|restrict|"
                    r"no\s+action)", tail)
                if action:
                    actions[event] = re.sub(
                        r"\s+", " ", action.group(1).lower())
            parent = _entity_name_for_table(ref_table, base["graph"])
            behaviour["foreign_keys"].append({
                "table": raw_table, "column": column,
                "references_table": ref_table, "entity": entity,
                "parent_entity": parent, "on_delete":
                actions.get("delete"), "on_update":
                actions.get("update")})
            for event, action in actions.items():
                verb = "deleting" if event == "delete" else "updating"
                meaning = _FK_ACTIONS[action].replace(
                    "deleting", verb).replace("deleted",
                                              "deleted" if
                                              event == "delete"
                                              else "updated")
                add_invariant(
                    f"{column} -> {parent}: ON {event.upper()} "
                    f"{action.upper()} -- {meaning} (imported)")
                if action == "set null" and (
                        column in not_null_columns or re.search(
                            r"(?is)\bnot\s+null\b", item)):
                    diagnostics.append(_diag(
                        "BX004", "warning",
                        f"{raw_table}.{column} is NOT NULL but its "
                        f"foreign key says ON {event.upper()} SET "
                        "NULL; the database would refuse the action",
                        "Drop NOT NULL or change the FK action.",
                        node=f"entity:{entity}"))

    if any(behaviour["checks"].values()):
        # The rc1 importer warned IX005 for table CHECKs it dropped;
        # they are carried above now, so the warning would be false.
        base = dict(base, diagnostics=[
            d for d in base["diagnostics"] if d["code"] != "IX005"])
    source = _inject_invariants(base["source"], invariants)
    for entity, field in nonneg:
        source, done = _add_field_modifier(source, entity, field,
                                           "nonneg")
        if not done:
            diagnostics.append(_diag(
                "BX002", "warning",
                f"{entity}.{field}: CHECK proves non-negative but "
                "the field spec could not be annotated nonneg; the "
                "invariant still carries the rule",
                "Add the nonneg modifier by hand.",
                node=f"entity:{entity}"))
    return _finish(base, source, behaviour, diagnostics)


# ---------------------------------------------------------------------------
# GraphQL behaviour: directives -> policy / consent / unknown
# ---------------------------------------------------------------------------

_AUTH_DIRECTIVES = {"auth", "authenticated", "requiresauth",
                    "requires_auth", "permission", "permissions",
                    "role", "roles", "policy", "authorize",
                    "authorization", "private", "protected"}
_CONSENT_DIRECTIVES = {"consent", "privacy", "gdpr", "pii"}
_FEDERATION_DIRECTIVES = {"key", "requires", "provides", "external",
                          "shareable", "override", "inaccessible",
                          "tag", "link", "composeDirective"}
_KNOWN_DIRECTIVES = _AUTH_DIRECTIVES | _CONSENT_DIRECTIVES | \
    _FEDERATION_DIRECTIVES | {"deprecated", "specifiedby", "oneof",
                              "unique", "skip", "include", "defer",
                              "stream"}


def _gql_directive_occurrences(text):
    """Directive uses with their location, from raw SDL.

    Returns (definitions, uses) where each use is
    {name, args, owner_kind, owner, field}. Descriptions (string
    literals) are blanked first so a ``@`` inside prose is not read
    as a directive.
    """
    cleaned = re.sub(r'"""(?:.|\n)*?"""', " ", text)
    # Blank description-position strings only; directive argument
    # strings (role: "admin") are behaviour and must survive.
    cleaned = re.sub(r'(?m)^\s*"(?:[^"\\]|\\.)*"\s*$', " ", cleaned)
    cleaned = re.sub(r"#[^\n]*", " ", cleaned)
    definitions = {}
    for match in re.finditer(
            r"directive\s+@(\w+)\s*(?:\([^)]*\))?\s*(?:repeatable\s*)?"
            r"on\s+([A-Z_]+(?:\s*\|\s*[A-Z_]+)*)", cleaned):
        definitions[match.group(1)] = [
            loc.strip() for loc in match.group(2).split("|")
            if loc.strip()]
    uses = []
    block_pattern = re.compile(
        r"\b(extend\s+)?(type|input|interface|enum|schema)\s+(\w+)?"
        r"([^{]*)\{")
    pos = 0
    while True:
        match = block_pattern.search(cleaned, pos)
        if not match:
            break
        kind, name, header = match.group(2), match.group(3), \
            match.group(4) or ""
        depth, end = 1, match.end()
        while end < len(cleaned) and depth:
            if cleaned[end] == "{":
                depth += 1
            elif cleaned[end] == "}":
                depth -= 1
            end += 1
        body = cleaned[match.end():end - 1]
        for directive in re.finditer(
                r"@(\w+)\s*(\((?:[^()]|\([^()]*\))*\))?", header):
            uses.append({"name": directive.group(1),
                         "args": (directive.group(2) or "")[1:-1].strip(),
                         "owner_kind": kind, "owner": name,
                         "field": None})
        # Field-level: scan field definitions in order; directives in
        # the text between one definition's type and the next
        # definition belong to the first. (Line-splitting misattributes
        # directives when several fields share a line.)
        if kind == "enum":
            pattern = re.compile(r"\b([A-Z_][A-Z0-9_]*)\b")
            matches = list(pattern.finditer(body))
            spans = [(m.group(1), m.end(),
                      matches[i + 1].start() if i + 1 < len(matches)
                      else len(body))
                     for i, m in enumerate(matches)]
        else:
            pattern = re.compile(
                r"\b(\w+)\s*(?:\((?:[^()]|\([^()]*\))*\))?\s*:\s*"
                r"[\[\]\w!]+")
            # A name: Type pair inside directive arguments
            # (@auth(role: ADMIN)) is not a field definition.
            directive_spans = [m.span() for m in re.finditer(
                r"@\w+\s*\((?:[^()]|\([^()]*\))*\)", body)]
            matches = [m for m in pattern.finditer(body)
                       if not any(a <= m.start() < b
                                  for a, b in directive_spans)]
            spans = [(m.group(1), m.end(),
                      matches[i + 1].start() if i + 1 < len(matches)
                      else len(body))
                     for i, m in enumerate(matches)]
        for owner_field, start, stop in spans:
            for directive in re.finditer(
                    r"@(\w+)\s*(\((?:[^()]|\([^()]*\))*\))?",
                    body[start:stop]):
                uses.append({"name": directive.group(1),
                             "args": (directive.group(2) or "")
                             [1:-1].strip(),
                             "owner_kind": kind, "owner": name,
                             "field": owner_field})
        pos = end
    return definitions, uses


def import_graphql_behaviour(text, product_name="ImportedGraphqlApi"):
    """GraphQL SDL import carrying directive behaviour.

    Wraps :func:`whole.interchange.import_graphql` and maps directives
    the shape importer drops:

    - ``@auth``/``@authenticated``/``@requiresAuth``/``@permission``/
      ``@role``/``@policy`` (and friends) -> a ``policy
      GraphqlAuthPolicy`` naming every guarded type/field and its
      arguments verbatim; who the roles *are* stays the base import's
      ``unknown AuthModel``.
    - ``@consent``/``@privacy``/``@gdpr``/``@pii`` on a Query/Mutation
      field -> a ``consent`` node covering that operation; on an
      object field -> an invariant on the entity.
    - ``@deprecated`` -> a ``policy DeprecatedGraphqlFields`` plus an
      invariant on the owning entity where there is one, and a
      ``BX012`` warning: removal timing is a human decision.
    - Federation ``@key`` -> uniqueness invariant; ``@requires``/
      ``@provides``/``@external``/``@shareable``/``@override``/
      ``@inaccessible``/``@tag`` -> ``unknown
      GraphqlFederationBehaviour`` (another service owns that data).
    - Any other directive -> ``unknown GraphqlDirective<Name>`` plus a
      ``BX010`` warning. Nothing is silently dropped.

    ``@unique``/``@skip``/``@include``/``@specifiedBy``/``@oneOf`` are
    recorded in ``behaviour`` (``@unique`` is already carried by the
    rc1 importer as the ``unique`` modifier).
    """
    base = _ix.import_graphql(text, product_name=product_name)
    behaviour = {"directive_definitions": {}, "directives": [],
                 "auth": [], "deprecated": [], "consent": [],
                 "federation": [], "unknown_directives": []}
    diagnostics = []
    if not base["source"] or not isinstance(text, str):
        return dict(base, behaviour=behaviour)
    definitions, uses = _gql_directive_occurrences(text)
    behaviour["directive_definitions"] = definitions
    graph = base["graph"]
    entity_names = {n["name"] for n in _nodes(graph, "entity")}
    operation_names = {n["name"] for n in _nodes(graph, "operation")}
    actor = (_nodes(graph, "actor") or [{"name": "ApiUser"}])[0]["name"]
    taken, blocks, invariants = set(), [], {}

    def describe(use):
        where = use["owner"] or "schema"
        if use["field"]:
            where += "." + use["field"]
        args = f"({use['args']})" if use["args"] else ""
        return f"@{use['name']}{args} on {where}"

    auth_uses, deprecated, consent_ops, federation = [], [], [], []
    unknown_by_name = {}
    for use in uses:
        key = use["name"].lower()
        behaviour["directives"].append(
            dict(use, description=describe(use)))
        if key in _AUTH_DIRECTIVES:
            auth_uses.append(use)
            behaviour["auth"].append(describe(use))
        elif key == "deprecated":
            deprecated.append(use)
            behaviour["deprecated"].append(describe(use))
            owner = _pascal(use["owner"] or "")
            if owner in entity_names and use["field"]:
                invariants.setdefault(owner, []).append(
                    f"{_snake(use['field'])} is deprecated "
                    f"({use['args'] or 'no reason given'}, imported "
                    "from GraphQL @deprecated)")
        elif key in _CONSENT_DIRECTIVES:
            behaviour["consent"].append(describe(use))
            op_name = _pascal(use["field"] or "")
            if use["owner"] in ("Query", "Mutation", "Subscription") \
                    and op_name in operation_names:
                consent_ops.append(op_name)
            else:
                owner = _pascal(use["owner"] or "")
                if owner in entity_names and use["field"]:
                    invariants.setdefault(owner, []).append(
                        f"{_snake(use['field'])} needs consent/"
                        f"privacy handling @{use['name']}"
                        f"({use['args']}) (imported)")
                else:
                    diagnostics.append(_diag(
                        "BX011", "warning",
                        f"{describe(use)}: consent/privacy directive "
                        "is not on a root operation or entity field; "
                        "recorded in behaviour only",
                        "Attach consent to the operation that "
                        "collects or reveals the data."))
        elif key in _FEDERATION_DIRECTIVES:
            federation.append(use)
            behaviour["federation"].append(describe(use))
            if key == "key":
                owner = _pascal(use["owner"] or "")
                if owner in entity_names:
                    invariants.setdefault(owner, []).append(
                        f"federation @key({use['args']}) identifies "
                        f"{owner} across services (imported)")
        elif key in _KNOWN_DIRECTIVES:
            pass                     # recorded above; rc1/GraphQL own it
        else:
            unknown_by_name.setdefault(use["name"], []).append(use)
            behaviour["unknown_directives"].append(describe(use))

    if auth_uses:
        name = _free_name("GraphqlAuthPolicy", graph, taken)
        rules = "; ".join(describe(u) for u in auth_uses)
        blocks.append(
            f"policy {name} {{\n"
            f'  rule: "GraphQL auth directives imported verbatim: '
            f'{_clean(rules, 500)}; enforce per field/operation and '
            'map the named roles to declared actors before launch"\n'
            "}")
        diagnostics.append(_diag(
            "BX013", "warning",
            f"{len(auth_uses)} GraphQL auth directive(s) carried as "
            f"policy {name}; role names are not yet Whole actors",
            "Map each named role to a declared actor and enforce "
            "the policy in the resolver/operation."))
    if deprecated:
        name = _free_name("DeprecatedGraphqlFields", graph, taken)
        listing = "; ".join(describe(u) for u in deprecated)
        blocks.append(
            f"policy {name} {{\n"
            f'  rule: "deprecated GraphQL surface imported: '
            f'{_clean(listing, 500)}; do not build new work on it"\n'
            "}")
        diagnostics.append(_diag(
            "BX012", "warning",
            f"{len(deprecated)} @deprecated use(s) carried as policy "
            f"{name}; no removal date is declared",
            "Decide a removal version/date and migrate callers."))
    if consent_ops:
        name = _free_name("GraphqlConsent", graph, taken)
        blocks.append(
            f"consent {name} {{\n"
            f"  actor: {actor}\n"
            f"  operations: [{', '.join(sorted(set(consent_ops)))}]\n"
            '  limits: "only what the user confirmed in the GraphQL '
            'consent/privacy directive, revocable anytime '
            '(imported)"\n'
            "}")
    if federation:
        name = _free_name("GraphqlFederationBehaviour", graph, taken)
        listing = "; ".join(describe(u) for u in federation)
        blocks.append(
            f"unknown {name} {{\n"
            "  blocks: [WebApp]\n"
            f'  question: "Federation directives were imported '
            f'({_clean(listing, 400)}). Which subgraph owns each '
            'field, and how are @requires/@external fields resolved '
            'at runtime?"\n'
            "  safe_default: treat_federated_fields_as_local_until_"
            "reviewed\n"
            "}")
        diagnostics.append(_diag(
            "BX014", "warning",
            f"{len(federation)} federation directive(s) carried as "
            f"unknown {name}; cross-service resolution is not "
            "generated",
            "Answer the unknown: name the owning subgraph per field."))
    for directive_name, group in sorted(unknown_by_name.items()):
        name = _free_name(
            "GraphqlDirective" + _pascal(directive_name), graph, taken)
        listing = "; ".join(describe(u) for u in group)
        blocks.append(
            f"unknown {name} {{\n"
            "  blocks: [WebApp]\n"
            f'  question: "What does the GraphQL directive '
            f'@{directive_name} do ({_clean(listing, 300)})? It was '
            'imported as a question, not guessed at."\n'
            "  safe_default: ignore_directive_until_reviewed\n"
            "}")
        diagnostics.append(_diag(
            "BX010", "warning",
            f"unknown GraphQL directive @{directive_name} "
            f"({len(group)} use(s)) carried as unknown {name}",
            "Declare its behaviour as a policy/consent/invariant, "
            "or remove it from the SDL."))
    source = _inject_invariants(base["source"], invariants)
    source = _append_blocks(source, blocks)
    return _finish(base, source, behaviour, diagnostics)


# ---------------------------------------------------------------------------
# Protobuf behaviour: field numbers + reserved ranges in a manifest
# ---------------------------------------------------------------------------

def _proto_clean(text):
    cleaned = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    return re.sub(r"//[^\n]*", " ", cleaned)


def _proto_block_spans(text, keyword):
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


def _parse_reserved(body):
    ranges, names = [], []
    for match in re.finditer(r"(?s)\breserved\s+([^;]+);", body):
        for item in _split_top(match.group(1)):
            item = item.strip()
            if item.startswith(('"', "'")):
                names.append(item.strip("\"'"))
                continue
            span = re.fullmatch(r"(-?\d+)\s+to\s+(-?\d+|max)", item)
            if span:
                end = 536870911 if span.group(2) == "max" \
                    else int(span.group(2))
                ranges.append({"start": int(span.group(1)), "end": end})
            elif re.fullmatch(r"-?\d+", item):
                ranges.append({"start": int(item), "end": int(item)})
    return ranges, names


def proto_manifest(text):
    """Preserve proto wire identity: numbers, reserved, options.

    Returns ``{syntax, package, messages, enums, services,
    diagnostics}`` where each message is keyed by its Whole entity
    name (nested ``Parent.Child`` -> ``ParentChild``, matching the
    rc1 importer) and carries ``proto_name``, ordered ``fields``
    (``name``, ``number``, original ``type``, ``label``, ``oneof``,
    ``options``), ``reserved`` ranges and ``reserved_names``.
    Duplicate field numbers, a field inside a reserved range/name,
    and numbers in protobuf's implementation-reserved band
    (19000-19999) are diagnostics (``BX02x``), never silent.
    """
    diagnostics = []
    manifest = {"syntax": None, "package": None, "messages": {},
                "enums": {}, "services": {}, "diagnostics": diagnostics}
    if not isinstance(text, str) or not text.strip():
        diagnostics.append(_diag(
            "BX020", "error", "Protocol Buffers input is empty",
            "Pass .proto text with at least one message."))
        return manifest
    cleaned = _proto_clean(text)
    syntax = re.search(r'syntax\s*=\s*"([^"]+)"', cleaned)
    package = re.search(r"\bpackage\s+([\w.]+)\s*;", cleaned)
    manifest["syntax"] = syntax.group(1) if syntax else None
    manifest["package"] = package.group(1) if package else None

    for name, body, _s, _e in _proto_block_spans(cleaned, "enum"):
        values = [{"name": v, "number": int(n)} for v, n in
                  re.findall(r"([A-Za-z_]\w*)\s*=\s*(-?\d+)", body)
                  if v != "option"]
        ranges, names = _parse_reserved(body)
        manifest["enums"][name] = {"values": values,
                                   "reserved": ranges,
                                   "reserved_names": names}

    def collect(body, prefix=""):
        for name, inner, _s, _e in _proto_block_spans(body, "message"):
            entity = _pascal(prefix + name)
            collect(inner, prefix + name)
            scan = inner
            oneofs = {}
            for oneof_name, oneof_body, start, end in sorted(
                    _proto_block_spans(inner, "oneof"),
                    key=lambda b: -b[2]):
                oneofs[oneof_name] = oneof_body
                # Length-preserving blanking keeps field offsets
                # comparable for declaration-order sorting.
                scan = scan[:start] + " " * (end - start) + scan[end:]
            for keyword in ("message", "enum"):
                for _n, _i, start, end in sorted(
                        _proto_block_spans(scan, keyword),
                        key=lambda b: -b[2]):
                    scan = scan[:start] + " " * (end - start) \
                        + scan[end:]
            fields = []

            def read_fields(chunk, oneof=None, base_offset=0):
                offset = 0
                for statement in chunk.split(";"):
                    statement_offset = base_offset + offset + \
                        (len(statement) - len(statement.lstrip()))
                    offset += len(statement) + 1
                    statement = statement.strip()
                    if not statement or re.match(
                            r"(reserved|option|extensions|extend)\b",
                            statement):
                        continue
                    map_match = re.match(
                        r"map\s*<\s*([\w.]+)\s*,\s*([\w.]+)\s*>\s+"
                        r"(\w+)\s*=\s*(\d+)\s*(\[.*\])?$", statement)
                    field_match = re.match(
                        r"(optional|required|repeated)?\s*"
                        r"([A-Za-z_][\w.]*)\s+([A-Za-z_]\w*)\s*=\s*"
                        r"(\d+)\s*(\[.*\])?$", statement)
                    if map_match:
                        fields.append({
                            "name": map_match.group(3),
                            "number": int(map_match.group(4)),
                            "type": f"map<{map_match.group(1)}, "
                                    f"{map_match.group(2)}>",
                            "label": "map", "oneof": oneof,
                            "_offset": statement_offset,
                            "options": _field_options(
                                map_match.group(5))})
                    elif field_match:
                        label, proto_type, fname, number, options = \
                            field_match.groups()
                        fields.append({
                            "name": fname, "number": int(number),
                            "type": proto_type, "label": label,
                            "oneof": oneof, "_offset": statement_offset,
                            "options": _field_options(options)})

            read_fields(scan)
            for oneof_name, oneof_body in oneofs.items():
                read_fields(oneof_body, oneof=oneof_name,
                            base_offset=inner.find(oneof_body))
            fields.sort(key=lambda f: f.pop("_offset", 0))
            ranges, names = _parse_reserved(inner)
            manifest["messages"][entity] = {
                "proto_name": name, "fields": fields,
                "reserved": ranges, "reserved_names": names,
                "oneofs": sorted(oneofs)}
            seen = {}
            for field in fields:
                number = field["number"]
                if number in seen:
                    diagnostics.append(_diag(
                        "BX021", "error",
                        f"{name}: field number {number} is used by "
                        f"both {seen[number]} and {field['name']}; "
                        "wire identity is ambiguous",
                        "Renumber one field and reserve the old "
                        "number.", node=f"entity:{entity}"))
                seen[number] = field["name"]
                if 19000 <= number <= 19999:
                    diagnostics.append(_diag(
                        "BX022", "warning",
                        f"{name}.{field['name']} uses number "
                        f"{number}, inside protobuf's reserved "
                        "implementation band 19000-19999",
                        "Move it outside 19000-19999.",
                        node=f"entity:{entity}"))
                for span in ranges:
                    if span["start"] <= number <= span["end"]:
                        diagnostics.append(_diag(
                            "BX023", "error",
                            f"{name}.{field['name']} uses reserved "
                            f"number {number} "
                            f"({span['start']} to {span['end']})",
                            "Give the field a fresh number; reserved "
                            "numbers must never be reused.",
                            node=f"entity:{entity}"))
                if field["name"] in names:
                    diagnostics.append(_diag(
                        "BX023", "error",
                        f"{name}.{field['name']} reuses a reserved "
                        "field name",
                        "Rename the field; reserved names must "
                        "never be reused.", node=f"entity:{entity}"))

    collect(cleaned)
    for service, body, _s, _e in _proto_block_spans(cleaned, "service"):
        rpcs = []
        for rpc in re.finditer(
                r"rpc\s+(\w+)\s*\(\s*(stream\s+)?([\w.]+)\s*\)\s*"
                r"returns\s*\(\s*(stream\s+)?([\w.]+)\s*\)", body):
            rpcs.append({"name": rpc.group(1),
                         "request": rpc.group(3),
                         "response": rpc.group(5),
                         "request_stream": bool(rpc.group(2)),
                         "response_stream": bool(rpc.group(4))})
        manifest["services"][service] = {"rpcs": rpcs}
    return manifest


def _field_options(raw):
    if not raw:
        return {}
    options = {}
    for item in _split_top(raw.strip()[1:-1]):
        if "=" in item:
            key, value = item.split("=", 1)
            options[key.strip()] = value.strip().strip('"')
    return options


def import_protobuf_behaviour(text,
                              product_name="ImportedProtoService"):
    """Proto import with wire identity preserved in ``behaviour``.

    Wraps :func:`whole.interchange.import_protobuf`;
    ``result["behaviour"]["proto_manifest"]`` is
    :func:`proto_manifest`'s dict, so field numbers and reserved
    ranges survive beside the graph and ``export_proto`` can render
    them back. Manifest errors (duplicate/reserved numbers) are
    appended as diagnostics; the shape import itself is unchanged.
    """
    base = _ix.import_protobuf(text, product_name=product_name)
    manifest = proto_manifest(text) if isinstance(text, str) else \
        proto_manifest("")
    behaviour = {"proto_manifest": manifest}
    if not base["source"]:
        return dict(base, behaviour=behaviour,
                    diagnostics=list(base["diagnostics"]) +
                    manifest["diagnostics"])
    return _finish(base, base["source"], behaviour,
                   manifest["diagnostics"])


import_proto_behaviour = import_protobuf_behaviour


_WHOLE_TO_PROTO = {"Text": "string", "Integer": "int64",
                   "Quantity": "int64", "Decimal": "double",
                   "Money": "double", "Boolean": "bool", "Id": "string",
                   "Email": "string", "Phone": "string",
                   "Url": "string", "Status": "string",
                   "Date": "string", "DateTime":
                   "google.protobuf.Timestamp", "Time": "string",
                   "Duration": "google.protobuf.Duration",
                   "TimeRange": "string", "File": "bytes"}


def export_proto(graph_or_source, manifest=None):
    """Render a ``.proto`` from a graph plus a preserved manifest.

    With a manifest (from :func:`proto_manifest` /
    ``import_protobuf_behaviour``) original field numbers, types,
    labels, ``oneof`` grouping, options and ``reserved``
    ranges/names are restored exactly -- that is the round-trip the
    rc1 importer honestly could not do. Without one, numbers are
    assigned sequentially per message and a ``BX024`` warning says
    so: renumbering breaks wire compatibility with anything already
    deployed. Returns ``{proto, manifest, diagnostics}``; the
    manifest in the result describes what was actually emitted, so
    ``proto_manifest(result["proto"])`` equals it on numbers/reserved.
    Entities present in the graph but absent from the manifest are
    emitted with sequential numbers and a warning; manifest messages
    absent from the graph (rpc request DTOs) are still emitted, with
    a warning, because dropping them would break the service shape.
    """
    graph = _ix._coerce_graph(graph_or_source)
    diagnostics = []
    entities = _nodes(graph, "entity")
    entity_names = {n["name"] for n in entities}
    if manifest is None:
        manifest = {"syntax": "proto3", "package": None,
                    "messages": {}, "enums": {}, "services": {}}
        diagnostics.append(_diag(
            "BX024", "warning",
            "no proto manifest supplied; field numbers were assigned "
            "sequentially and reserved ranges are unknown -- this "
            "breaks wire compatibility with deployed peers",
            "Pass the manifest from import_protobuf_behaviour to "
            "preserve wire identity."))
    messages = dict(manifest.get("messages") or {})
    emitted = {"syntax": manifest.get("syntax") or "proto3",
               "package": manifest.get("package"), "messages": {},
               "enums": manifest.get("enums") or {},
               "services": manifest.get("services") or {},
               "diagnostics": []}
    lines = [f'syntax = "{emitted["syntax"]}";', ""]
    if emitted["package"]:
        lines += [f"package {emitted['package']};", ""]
    for enum_name, enum in (manifest.get("enums") or {}).items():
        lines.append(f"enum {enum_name} {{")
        for value in enum.get("values") or []:
            lines.append(f"  {value['name']} = {value['number']};")
        for span in enum.get("reserved") or []:
            lines.append(f"  reserved {span['start']}"
                         + (f" to {span['end']}"
                            if span["end"] != span["start"] else "")
                         + ";")
        if enum.get("reserved_names"):
            lines.append("  reserved " + ", ".join(
                f'"{n}"' for n in enum["reserved_names"]) + ";")
        lines += ["}", ""]

    def render_message(entity_name, spec):
        proto_name = spec.get("proto_name") or entity_name
        out = [f"message {proto_name} {{"]
        oneof_fields = {}
        for field in spec.get("fields") or []:
            if field.get("oneof"):
                oneof_fields.setdefault(field["oneof"], []).append(field)
        emitted_oneofs = set()
        for field in spec.get("fields") or []:
            oneof_name = field.get("oneof")
            if not oneof_name:
                out.append("  " + _proto_field_line(field))
            elif oneof_name not in emitted_oneofs:
                # Group at the first member's position so field
                # declaration order survives the round-trip.
                emitted_oneofs.add(oneof_name)
                out.append(f"  oneof {oneof_name} {{")
                for member in oneof_fields[oneof_name]:
                    out.append("    " + _proto_field_line(
                        member, in_oneof=True))
                out.append("  }")
        for span in spec.get("reserved") or []:
            out.append(f"  reserved {span['start']}"
                       + (f" to {span['end']}"
                          if span["end"] != span["start"] else "") + ";")
        if spec.get("reserved_names"):
            out.append("  reserved " + ", ".join(
                f'"{n}"' for n in spec["reserved_names"]) + ";")
        out.append("}")
        emitted["messages"][entity_name] = {
            "proto_name": proto_name,
            "fields": [dict(f) for f in spec.get("fields") or []],
            "reserved": list(spec.get("reserved") or []),
            "reserved_names": list(spec.get("reserved_names") or []),
            "oneofs": sorted(oneof_fields)}
        return out

    for entity in entities:
        name = entity["name"]
        if name in messages:
            lines += render_message(name, messages.pop(name)) + [""]
            continue
        diagnostics.append(_diag(
            "BX025", "warning",
            f"entity {name} is not in the proto manifest; emitted "
            "with sequential field numbers",
            "Add it to the manifest with stable numbers before "
            "deploying.", node=f"entity:{name}"))
        types = entity.get("field_types") or {}
        fields = []
        for index, field_name in enumerate(
                (entity.get("fields") or {}).get("fields") or [], 1):
            whole_type = types.get(field_name, "Text")
            label = None
            if whole_type.startswith("List<"):
                label, whole_type = "repeated", whole_type[5:-1]
            if whole_type.startswith("Enum["):
                proto_type = "string"
            elif whole_type in entity_names:
                proto_type = whole_type
            else:
                proto_type = _WHOLE_TO_PROTO.get(whole_type, "string")
            fields.append({"name": field_name, "number": index,
                           "type": proto_type, "label": label,
                           "oneof": None, "options": {}})
        lines += render_message(name, {"proto_name": name,
                                       "fields": fields}) + [""]
    for name, spec in messages.items():
        diagnostics.append(_diag(
            "BX025", "warning",
            f"manifest message {spec.get('proto_name', name)} is not "
            "an entity in the graph (rpc DTO or dropped); emitted "
            "anyway to preserve the wire shape",
            "Remove it from the manifest if it is truly retired, "
            "and reserve its numbers in its replacement."))
        lines += render_message(name, spec) + [""]
    for service, spec in (manifest.get("services") or {}).items():
        lines.append(f"service {service} {{")
        for rpc in spec.get("rpcs") or []:
            request = ("stream " if rpc.get("request_stream") else "") \
                + rpc["request"]
            response = ("stream " if rpc.get("response_stream")
                        else "") + rpc["response"]
            lines.append(f"  rpc {rpc['name']}({request}) returns "
                         f"({response});")
        lines += ["}", ""]
    return {"proto": "\n".join(lines), "manifest": emitted,
            "diagnostics": diagnostics}


def _proto_field_line(field, in_oneof=False):
    label = field.get("label")
    prefix = "" if in_oneof or not label or label == "map" \
        else label + " "
    options = field.get("options") or {}
    option_text = ""
    if options:
        rendered = []
        for key, value in options.items():
            if value in ("true", "false") or re.fullmatch(
                    r"-?\d+(\.\d+)?", str(value)):
                rendered.append(f"{key} = {value}")
            else:
                rendered.append(f'{key} = "{value}"')
        option_text = " [" + ", ".join(rendered) + "]"
    return (f"{prefix}{field['type']} {field['name']} = "
            f"{field['number']}{option_text};")


export_proto_manifest = export_proto


# ---------------------------------------------------------------------------
# OpenAPI behaviour: security schemes -> policy / consent
# ---------------------------------------------------------------------------

def _load_openapi(spec):
    if isinstance(spec, dict):
        return spec
    if isinstance(spec, str) and spec.lstrip().startswith("{"):
        return json.loads(spec)
    raise ValueError("expected an OpenAPI dict or JSON string")


def import_openapi_behaviour(spec):
    """OpenAPI import carrying security-scheme behaviour.

    Wraps :func:`whole.interop.import_openapi` (which already records
    scheme *names* in its ``unknown AuthModel``) and adds: a
    ``policy ApiSecurity`` describing every scheme (type, flow,
    header/query placement, scopes) and which operations require it;
    and, when a scheme is user consent in substance (OAuth2 /
    OpenID Connect), a ``consent ApiAccessConsent`` covering the
    operations that require it, with the scopes as its limits.
    Machine credentials (apiKey, HTTP basic/bearer, mutual TLS) get
    policy only -- inventing user consent for them would be a lie --
    plus a ``BX031`` warning that token validation/issuance is not
    generated. Operations declaring ``security: []`` are recorded as
    explicitly unauthenticated, with a warning. Malformed input
    returns a structured error result instead of raising.
    """
    from .interop import OpenAPIImportError, import_openapi
    behaviour = {"security_schemes": {}, "secured_operations": {},
                 "unauthenticated_operations": [], "scopes": {}}
    try:
        document = _load_openapi(spec)
        source = import_openapi(document)
    except (ValueError, OpenAPIImportError) as exc:
        return {"format": "openapi", "source": "", "graph": None,
                "diagnostics": [_diag(
                    "BX030", "error",
                    f"OpenAPI import failed: {exc}",
                    "Pass a valid OpenAPI 3 document (dict or JSON "
                    "string).")],
                "entities": [], "operations": [],
                "behaviour": behaviour}
    graph = _parse(source)
    base = {"format": "openapi", "source": source, "graph": graph,
            "diagnostics": [],
            "entities": [n["name"] for n in _nodes(graph, "entity")],
            "operations": [n["name"]
                           for n in _nodes(graph, "operation")]}
    diagnostics = []
    schemes = ((document.get("components") or {})
               .get("securitySchemes") or {})
    behaviour["security_schemes"] = schemes
    global_security = document.get("security")

    # Map "METHOD /path" (the operation source provenance) -> security.
    route_security = {}
    for path, item in (document.get("paths") or {}).items():
        if not isinstance(item, dict):
            continue
        for method, operation in item.items():
            if isinstance(operation, dict) and method.lower() in (
                    "get", "post", "put", "patch", "delete", "head",
                    "options", "trace"):
                route_security[f"{method.upper()} {path}"] = \
                    operation.get("security", global_security)
    consent_ops, scheme_ops = [], {}
    for node in _nodes(graph, "operation"):
        route = (node.get("fields") or {}).get("source") or ""
        requirement = route_security.get(route, global_security)
        if requirement == []:
            behaviour["unauthenticated_operations"].append(node["name"])
            diagnostics.append(_diag(
                "BX032", "warning",
                f"operation {node['name']} declares security: [] "
                "(explicitly unauthenticated) while schemes exist",
                "Confirm it is meant to be public; otherwise give "
                "it a security requirement.",
                node=f"operation:{node['name']}"))
            continue
        required = []
        for entry in requirement or []:
            if isinstance(entry, dict):
                for scheme_name, scopes in entry.items():
                    required.append(scheme_name)
                    scheme_ops.setdefault(scheme_name, []).append(
                        node["name"])
                    if scopes:
                        behaviour["scopes"].setdefault(
                            scheme_name, set()).update(scopes)
                    scheme = schemes.get(scheme_name) or {}
                    if scheme.get("type") in ("oauth2", "openIdConnect"):
                        consent_ops.append(node["name"])
        if required:
            behaviour["secured_operations"][node["name"]] = required
    behaviour["scopes"] = {k: sorted(v)
                           for k, v in behaviour["scopes"].items()}

    if not schemes:
        diagnostics.append(_diag(
            "BX033", "warning",
            "OpenAPI document declares no securitySchemes; every "
            "operation imports as authenticated-ApiUser-only by "
            "placeholder",
            "Declare the real schemes, or confirm the API is "
            "public."))
        return _finish(base, source, behaviour, diagnostics)

    taken, blocks = set(), []
    actor = (_nodes(graph, "actor") or [{"name": "ApiUser"}])[0]["name"]
    descriptions = []
    for scheme_name, scheme in sorted(schemes.items()):
        scheme = scheme or {}
        kind = scheme.get("type", "unknown")
        detail = kind
        if kind == "apiKey":
            detail += (f" in {scheme.get('in', '?')} "
                       f"named {scheme.get('name', '?')}")
        elif kind == "http":
            detail += f" scheme {scheme.get('scheme', '?')}"
            if scheme.get("bearerFormat"):
                detail += f" ({scheme['bearerFormat']})"
        elif kind == "oauth2":
            flows = scheme.get("flows") or {}
            detail += " flows " + ", ".join(sorted(flows))
            scopes = sorted({scope for flow in flows.values()
                             for scope in
                             (flow.get("scopes") or {})})
            if scopes:
                detail += " scopes " + ", ".join(scopes)
        elif kind == "openIdConnect":
            detail += f" discovery {scheme.get('openIdConnectUrl', '?')}"
        ops = sorted(set(scheme_ops.get(scheme_name, [])))
        descriptions.append(
            f"{scheme_name}: {detail}; required by "
            + (", ".join(ops) if ops else "no operation (declared "
                                          "but unused)"))
        if not ops:
            diagnostics.append(_diag(
                "BX034", "warning",
                f"security scheme {scheme_name} is declared but no "
                "operation requires it",
                "Wire it to the operations it protects or remove "
                "it."))
    policy_name = _free_name("ApiSecurity", graph, taken)
    blocks.append(
        f"policy {policy_name} {{\n"
        f'  rule: "OpenAPI security schemes imported: '
        f'{_clean("; ".join(descriptions), 700)}; validate '
        'credentials before the operation actor check"\n'
        "}")
    machine = [name for name, scheme in schemes.items()
               if (scheme or {}).get("type") not in
               ("oauth2", "openIdConnect")]
    if machine:
        diagnostics.append(_diag(
            "BX031", "warning",
            f"machine credential scheme(s) {', '.join(sorted(machine))} "
            "carried as policy only; token issuance/validation is "
            "not generated and no user consent was invented for them",
            "Wire real credential validation in the server and "
            "rotate credentials per the policy."))
    if consent_ops:
        consent_name = _free_name("ApiAccessConsent", graph, taken)
        scope_text = "; ".join(
            f"{scheme}: {', '.join(scopes)}"
            for scheme, scopes in sorted(behaviour["scopes"].items()))
        blocks.append(
            f"consent {consent_name} {{\n"
            f"  actor: {actor}\n"
            f"  operations: [{', '.join(sorted(set(consent_ops)))}]\n"
            f'  limits: "OAuth/OpenID scopes granted by the user: '
            f'{_clean(scope_text or "no scopes declared", 300)}; '
            'revocable anytime (imported)"\n'
            "}")
    return _finish(base, _append_blocks(source, blocks), behaviour,
                   diagnostics)


# ---------------------------------------------------------------------------
# Exporter conformance: round-trips + documented losses
# ---------------------------------------------------------------------------

EXPORT_LOSSES = {
    "openapi": [
        "actor/effect/failure/offline ride in x-whole-* extensions; "
        "a non-Whole consumer sees plain POST operations",
        "journeys, design, surfaces, unknowns and consent limits do "
        "not survive (consent scope is not an OpenAPI concept)",
        "field modifiers beyond required (unique) survive only as "
        "x-whole-unique extensions",
    ],
    "graphql": [
        "invariants, privacy, lifecycle order beyond the status enum, "
        "failure/offline branches and consent do not survive",
        "Money/Decimal both become Float; Email/Phone/Url become "
        "String; Id becomes ID",
        "operations without a GraphQL source export under camelCase "
        "names, so re-import renames them to PascalCase of that",
    ],
    "sql": [
        "List<T> flattens to TEXT (join table is a design decision)",
        "operations, actors, journeys, design and consent do not "
        "survive; re-import synthesizes Create<Entity> operations",
        "Money becomes NUMERIC(12,2); Email/Url/Status become TEXT "
        "(status lifecycle survives as CHECK ... IN)",
        "CHECK/DEFAULT/FK-action behaviour survives only if the "
        "exported DDL contains it; rc1 export_sql does not emit "
        "behaviour invariants back as constraints",
    ],
    "typescript": [
        "types only: no runtime, validation, invariants, privacy, "
        "failure/offline or consent",
        "Id/Date/DateTime/Time/Email all become string; Money and "
        "Decimal become number",
        "unique modifiers and entity references beyond the named "
        "interface do not survive",
    ],
    "proto_manifest": [
        "without a preserved manifest, field numbers are sequential "
        "and reserved ranges are lost (BX024)",
        "invariants/privacy/consent/failure branches have no proto "
        "slot and do not survive",
        "Whole types with no proto scalar (Email, Money, Status) "
        "export as string/double/string unless the manifest kept "
        "the original type",
    ],
}


def _entity_fields(graph):
    return {n["name"]: list((n.get("fields") or {}).get("fields")
                             or [])
            for n in _nodes(graph, "entity")}


def conformance_report(graph_or_source, manifest=None):
    """Round-trip a graph through every exporter and report survival.

    For each format: export, re-import where a re-importer exists
    (OpenAPI via ``interop.import_openapi``, GraphQL/SQL via the rc1
    importers, proto via :func:`export_proto` + :func:`proto_manifest`;
    TypeScript has no importer, so survival is asserted on the
    emitted declarations), then compare entities, operations and
    per-entity fields. Returns ``{format: {ok, entities, operations,
    fields, losses, diagnostics}}`` where the entity/operation/field
    values are the *surviving* names and ``losses`` is the documented
    known-loss list for that format. ``ok`` means every original
    entity and field survived; operation survival is reported
    separately because SQL/TypeScript legitimately synthesize or
    rename operations (see losses).
    """
    from .interop import import_openapi
    graph = _ix._coerce_graph(graph_or_source)
    entities = _entity_fields(graph)
    operations = [n["name"] for n in _nodes(graph, "operation")]
    report = {}

    def entry(fmt, survived_entities, survived_operations,
              survived_fields, diagnostics=()):
        fields_ok = all(
            set(fields) <= set(survived_fields.get(name, []))
            for name, fields in entities.items())
        report[fmt] = {
            "ok": set(entities) <= set(survived_entities) and fields_ok,
            "entities": sorted(set(entities) & set(survived_entities)),
            "operations": sorted(set(operations)
                                 & set(survived_operations)),
            "fields": {name: sorted(set(fields)
                                    & set(survived_fields.get(
                                        name, [])))
                       for name, fields in entities.items()},
            "losses": list(EXPORT_LOSSES[fmt]),
            "diagnostics": list(diagnostics),
        }

    doc = _ix.export_openapi(graph)
    back = _parse(import_openapi(doc))
    entry("openapi", _entity_fields(back),
          [n["name"] for n in _nodes(back, "operation")],
          _entity_fields(back))

    sdl = _ix.export_graphql(graph)
    back = _ix.import_graphql(sdl)
    entry("graphql", back["entities"], back["operations"],
          _entity_fields(back["graph"]) if back["graph"] else {},
          back["diagnostics"])

    ddl = _ix.export_sql(graph)
    back = _ix.import_sql(ddl)
    entry("sql", back["entities"], back["operations"],
          _entity_fields(back["graph"]) if back["graph"] else {},
          back["diagnostics"])

    dts = _ix.export_typescript(graph)
    ts_fields = {}
    for name, fields in entities.items():
        block = re.search(r"export interface " + re.escape(name) +
                          r" \{(.*?)\}", dts, re.S)
        ts_fields[name] = re.findall(r"^\s+(\w+)\??:", block.group(1),
                                     re.M) if block else []
    ts_ops = re.findall(r"export type (\w+)Operation =", dts)
    entry("typescript", list(ts_fields), ts_ops, ts_fields)

    exported = export_proto(graph, manifest)
    reparsed = proto_manifest(exported["proto"])
    proto_fields = {name: [_snake(f["name"]) for f in spec["fields"]]
                    for name, spec in reparsed["messages"].items()}
    proto_ops = [_pascal(rpc["name"])
                 for service in reparsed["services"].values()
                 for rpc in service["rpcs"]]
    entry("proto_manifest", list(proto_fields), proto_ops, proto_fields,
          exported["diagnostics"])
    report["proto_manifest"]["field_numbers_preserved"] = all(
        {f["name"]: f["number"] for f in spec["fields"]} ==
        {f["name"]: f["number"]
         for f in reparsed["messages"].get(name, {}).get("fields", [])}
        for name, spec in exported["manifest"]["messages"].items())
    return report


CLI_SNIPPET = '''\
# --- coordinator: optional rc2 wiring (Lane 2 does not edit cli.py) ---
# import-format could dispatch behaviour variants, e.g.:
#
#     from .interchange_behaviour import (
#         import_sql_behaviour, import_graphql_behaviour,
#         import_protobuf_behaviour, import_openapi_behaviour)
#     BEHAVIOUR_IMPORTERS = {"sql": import_sql_behaviour,
#                            "graphql": import_graphql_behaviour,
#                            "protobuf": import_protobuf_behaviour,
#                            "openapi": import_openapi_behaviour}
'''
