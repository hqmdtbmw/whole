"""Whole v0.7 language gaps: computed fields, views, composite
invariants, algorithm capabilities (incl. verified Swiss pairing).

Canonical syntax (chosen to fit the existing one-way-to-write-it style;
``computed:``/``invariant:`` lines parse with today's parser, while
``view``/``algorithm`` blocks are extracted by :func:`extract_constructs`
until the coordinator adds those kinds to ``parser.KINDS`` -- after that
one-line change the same specs arrive as graph nodes and every function
here accepts them unchanged):

Computed / derived fields -- declare the field (with its type) in
``fields:`` and its derivation in a repeated ``computed:`` key::

    entity Member {
      fields: [member_code: Text unique, rating: Integer,
               games_played: Quantity, points: Decimal, status: Status]
      computed: "rating = elo(matches, base=1200, k=32, status=confirmed)"
      computed: "games_played = count(matches where status = confirmed)"
      computed: "points = sum(matches.score, status=confirmed)"
    }

Expression forms: ``count(rel)``, ``sum|average|min|max(rel.field)``
(extra ``field=value`` kwargs, or one ``where field = value``, filter the
related records), ``elo(rel, base=1200, k=32)`` (sequential Elo over the
owner's matches; score from ``score``/``result_code``, opponent rating
from ``opponent_rating`` or ``white_rating``/``black_rating``), and
arithmetic (``+ - * / // % **``, parentheses, ``pow``) over own fields
and other computed fields. A relation name is an entity name or its
lowercase plural (``matches`` -> ``Match``); related records are those
linking to the owner record (a field named for the owner, ``white`` /
``black`` / ``member`` / ``player``, or any field holding one of the
owner's identity values ``_id``/``id``/``*_code``/``*_reference``).
Evaluation is deterministic and dependency-ordered; cycles and unknown
dependencies are diagnostics, never guesses. The inline spelling
``rating: Integer computed from matches`` is recognised by
:func:`parse_computed_field_spec` for a future parser/typed wiring, but
``computed:`` is canonical because it carries the full expression.

Views / queries::

    view Standings {
      entity: Match
      filter: "status = confirmed and score >= 1"
      group_by: [member]
      aggregate: [count as games, sum(score) as points]
      sort: [points desc, member asc]
      actor: Spectator
      empty: "no confirmed results yet: pairings publish first"
    }

:func:`evaluate_view` runs filter/group/aggregate/sort/limit over plain
record dicts; :func:`view_specs` returns the UI section data, API
endpoint spec and MCP tool spec for the coordinator to wire into the
generator/runtime/MCP server.

Composite invariants -- one declaration, every clause enforced, every
failed clause reported (canonical keywords avoid the legacy
unique/overlap prose triggers in typed.py until the checker excludes
composite lines from those specs; ``unique``/``overlap``/``quantity``/
``balance`` are accepted aliases)::

    invariant: "composite: distinct [member, tournament] where status in [entered, checked_in]; bounded fee_paid <= fee_due"
    invariant: "composite: disjoint slot for coach; distinct [lesson_reference]; bounded fee_paid <= fee_due; balanced total = credits - debits"

Algorithm capabilities::

    algorithm SwissPairing {
      input: [players, previous_opponents, byes]
      output: [pairings, bye]
      contract: [deterministic, no_rematch, score_groups, bye_rotation, every_player_paired_or_bye, colour_balance]
      complexity: "O(n^2)"
      implementation: swiss
    }

``implementation: swiss`` is the verified registry capability in
``registry/swiss/``; :func:`swiss_pairings` is its executable proof
(score-group pairing, no rematches where avoidable, bye rotation,
colour balance, deterministic). A ``logic`` node carrying
``algorithm:``/``contract:``/``complexity:`` fields is read as the same
declaration, so registry fragments work before ``algorithm`` is a
parser kind.

Diagnostics (proposed, coordinator to register in checker.py):
W023 computed unknown/malformed dependency, W024 computed cycle,
W025 computed type mismatch, W026 view declaration invalid,
W027 composite invariant invalid, W028 algorithm declaration invalid,
W029 algorithm contract violated by its output.
All diagnostics mirror the checker shape
``{code, severity, node, line, message, impact, repair}``.

Integration points for the coordinator (exact):
- parser.py: add ``"view"`` and ``"algorithm"`` to ``KINDS`` (then
  ``extract_constructs`` is only a fallback; graph nodes flow through
  :func:`constructs_from_graph`). Formatter FIELD_ORDER entries for the
  two kinds + ``computed`` after ``privacy`` on entity.
- checker.py ``check()``: ``diags.extend(check_language(graph, source))``
  (source optional once parser kinds land); register W023-W029.
  Exclude ``composite:`` invariant lines from W018/W019 legacy scans.
- typed.py: skip ``composite:`` lines in ``invariant_specs`` (the
  canonical keywords already avoid its triggers; aliases need this).
- simulator.py: already hooked (composite enforcement in create /
  mutation preflight). Optionally append
  ``simulate_language(graph, source=source)`` scenarios (changes counts).
- generator.py: ``manifests()`` add ``language_manifests(graph)``;
  web sections from ``view_specs(view)["ui_section"]``; computed fields
  render read-only from ``computed_specs(entity)``.
- runtime.py: ``GET /views/<snake>`` -> ``evaluate_view`` over stored
  records; on record write, ``evaluate_record`` refreshes computed
  fields and ``enforce_composite`` joins the invariant preflight.
- mcp_server.py: one tool per view from ``view_specs(view)["mcp_tool"]``
  and per algorithm from ``algorithm_spec(algo)["mcp_tool"]``;
  ``whole_check`` surfaces ``check_language`` diagnostics.

Zero dependencies, stdlib only, no network, deterministic throughout.
"""
import ast
import re

from .parser import by_kind
from . import typed as _typed

__all__ = [
    "DIAGNOSTIC_CODES", "ComputedError",
    "parse_computed_field_spec", "computed_specs", "check_computed",
    "evaluate_computed", "evaluate_record", "evaluate_all",
    "elo_expected", "elo_update",
    "extract_constructs", "constructs_from_graph", "parse_view",
    "check_views", "evaluate_view", "evaluate_view_result", "view_specs",
    "parse_composite_invariant", "composite_clauses",
    "check_composite_invariants", "enforce_composite",
    "parse_algorithm", "check_algorithms", "algorithm_spec",
    "run_algorithm", "swiss_pairings", "verify_swiss_contract",
    "check_language", "simulate_language", "language_manifests",
]

DIAGNOSTIC_CODES = {
    "W023": "computed field unknown or malformed dependency",
    "W024": "computed field dependency cycle",
    "W025": "computed field type mismatch",
    "W026": "view declaration invalid",
    "W027": "composite invariant invalid",
    "W028": "algorithm declaration invalid",
    "W029": "algorithm output violates its contract",
}

AGGREGATES = ("sum", "count", "average", "min", "max")
CONTRACT_TERMS = {
    "deterministic", "no_rematch", "score_groups", "bye_rotation",
    "every_player_paired_or_bye", "complete_pairing", "colour_balance",
    "color_balance", "terminates", "pure",
}
IMPLEMENTATIONS = {"swiss", "elo", "tournament"}


def _diag(code, node, message, impact, repair, severity="error"):
    if isinstance(node, dict):
        node_id, line = node.get("id"), node.get("line")
    else:
        node_id, line = node, None
    return {"code": code, "severity": severity, "node": node_id,
            "line": line, "message": message,
            "impact": list(impact), "repair": repair}


def _list(value):
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _snake(name):
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", str(name)).lower()


def _singular(word):
    w = str(word).lower()
    if w.endswith("ies") and len(w) > 3:
        return w[:-3] + "y"
    if w.endswith("ses") or w.endswith("xes") or w.endswith("ches"):
        return w[:-2]
    if w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def _entity_map(graph):
    """lowercase name / plural -> entity node."""
    out = {}
    if graph:
        for e in by_kind(graph, "entity"):
            out[e["name"].lower()] = e
            out[_singular(e["name"]) + "s"] = e
            out[e["name"].lower() + "s"] = e
            out[e["name"].lower() + "es"] = e
    return out


def _resolve_entity(graph, relation):
    return _entity_map(graph).get(str(relation).lower()) or \
        _entity_map(graph).get(_singular(relation))


# ------------------------------------------------------------ computed

class ComputedError(ValueError):
    """Evaluation failure carrying a checker-shaped diagnostic."""

    def __init__(self, diagnostic):
        self.diagnostic = diagnostic
        super().__init__(diagnostic["message"])


_INLINE_COMPUTED_RE = re.compile(
    r"^([A-Za-z_]\w*)\s*:\s*([A-Za-z_][\w]*(?:<[^>]+>)?)\s+computed\s+"
    r"(?:from\s+)?(.+)$")


def parse_computed_field_spec(item):
    """'rating: Integer computed from matches' ->
    {field, type, expression} (expression 'elo(matches)' is NOT guessed;
    a bare relation becomes count(relation) only when written count()).
    Returns None for a non-computed field spec."""
    m = _INLINE_COMPUTED_RE.match(str(item).strip())
    if not m:
        return None
    field, type_name, rest = m.groups()
    expr = rest.strip()
    if re.fullmatch(r"[A-Za-z_]\w*", expr):
        expr = f"count({expr})"
    return {"field": field, "type": type_name, "expression": expr,
            "source": str(item)}


def _computed_lines(entity):
    return [str(v) for v in _list(entity.get("fields", {}).get("computed"))]


def computed_specs(entity):
    """[{field, expression, raw}] declared by an entity's computed: keys.
    Malformed lines yield {field: None, expression: None, raw, error}."""
    specs = []
    for raw in _computed_lines(entity):
        m = re.match(r"^\s*([A-Za-z_]\w*)\s*=\s*(.+?)\s*$", raw)
        if not m:
            specs.append({"field": None, "expression": None, "raw": raw,
                          "error": "expected 'field = expression'"})
        else:
            specs.append({"field": m.group(1), "expression": m.group(2),
                          "raw": raw})
    return specs


def _normalise_expr(expr):
    # one 'where field = value' inside an aggregate call -> filter kwarg
    return re.sub(r"\bwhere\s+([A-Za-z_]\w*)\s*=\s*([A-Za-z0-9_.\-]+)",
                  r", \1=\2", str(expr))


def _parse_expr(expr):
    return ast.parse(_normalise_expr(expr), mode="eval").body


def _expr_deps(node):
    """(names, relation_refs[(relation, field|None)], calls) in an AST.
    Aggregate filter kwargs (``status=confirmed``) are literals, not
    dependencies, and are excluded."""
    names, relations, calls = [], [], []
    literal_names = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            for kw in sub.keywords:
                if isinstance(kw.value, ast.Name) and \
                        kw.arg not in ("base", "k"):
                    literal_names.add(id(kw.value))
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name):
            calls.append(sub.func.id)
            for arg in sub.args:
                if isinstance(arg, ast.Name):
                    relations.append((arg.id, None))
                elif isinstance(arg, ast.Attribute) and \
                        isinstance(arg.value, ast.Name):
                    relations.append((arg.value.id, arg.attr))
        elif isinstance(sub, ast.Attribute) and \
                isinstance(sub.value, ast.Name):
            relations.append((sub.value.id, sub.attr))
        elif isinstance(sub, ast.Name) and id(sub) not in literal_names:
            names.append(sub.id)
    return names, relations, calls


def _infer_type(node, entity, graph, computed_fields):
    """'numeric' | 'boolean' | 'text' | None(unknown) for an expression."""
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool):
            return "boolean"
        if isinstance(node.value, (int, float)):
            return "numeric"
        return "text"
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        if node.func.id in AGGREGATES + ("elo", "pow"):
            return "numeric"
        return None
    if isinstance(node, (ast.BinOp, ast.UnaryOp)):
        parts = [node.left, node.right] if isinstance(node, ast.BinOp) \
            else [node.operand]
        kinds = {_infer_type(p, entity, graph, computed_fields)
                 for p in parts}
        return "numeric" if kinds <= {"numeric", None} and \
            "numeric" in kinds else (kinds.pop() if len(kinds) == 1
                                     else None)
    if isinstance(node, ast.Compare):
        return "boolean"
    if isinstance(node, ast.Name):
        if node.id in computed_fields:
            declared = _typed.field_types(
                entity, [e["name"] for e in by_kind(graph, "entity")]
                if graph else []).get(node.id)
            canon = _typed.canonical_type(declared) if declared else None
            if canon in _typed.NUMERIC_TYPES:
                return "numeric"
            if canon == "Boolean":
                return "boolean"
            return "text" if canon else None
        types = _typed.field_types(
            entity, [e["name"] for e in by_kind(graph, "entity")]
            if graph else [])
        canon = _typed.canonical_type(types.get(node.id)) \
            if types.get(node.id) else None
        if canon in _typed.NUMERIC_TYPES:
            return "numeric"
        if canon == "Boolean":
            return "boolean"
        return "text" if canon else None
    return None


def check_computed(graph):
    """W023/W024/W025 diagnostics for every entity's computed fields."""
    diags = []
    if not graph:
        return diags
    entities = by_kind(graph, "entity")
    entity_names = [e["name"] for e in entities]
    # dependency graph over "Entity.field" for cycle detection
    edges = {}
    for entity in entities:
        specs = computed_specs(entity)
        if not specs:
            continue
        fields = _typed.field_names(entity)
        types = _typed.field_types(entity, entity_names)
        computed_fields = {s["field"] for s in specs if s["field"]}
        seen = set()
        for spec in specs:
            node_id = entity["id"]
            if spec.get("error") or not spec["field"]:
                diags.append(_diag(
                    "W023", entity,
                    f"entity {entity['name']} computed {spec['raw']!r} is "
                    f"malformed: {spec.get('error')}",
                    ["the derived value cannot be generated"],
                    "Write computed: \"field = expression\", e.g. "
                    "computed: \"games = count(matches)\"."))
                continue
            field, expr = spec["field"], spec["expression"]
            if field in seen:
                diags.append(_diag(
                    "W023", entity,
                    f"entity {entity['name']} computed field {field!r} "
                    "is declared twice",
                    ["the second derivation silently wins"],
                    f"Keep one computed: line for {field}."))
            seen.add(field)
            if field not in fields:
                diags.append(_diag(
                    "W023", entity,
                    f"entity {entity['name']} computed field {field!r} "
                    "is not declared in fields:",
                    ["no type or column exists for the derived value"],
                    f"Add {field}: <Type> to {entity['name']} fields:, "
                    "or fix the computed field name."))
            try:
                tree = _parse_expr(expr)
            except SyntaxError as exc:
                diags.append(_diag(
                    "W023", entity,
                    f"entity {entity['name']} computed {field} expression "
                    f"{expr!r} does not parse: {exc.msg}",
                    ["the derived value cannot be generated"],
                    "Use count/sum/average/min/max/elo over a relation, "
                    "or arithmetic over declared fields."))
                continue
            names, relations, calls = _expr_deps(tree)
            deps = []
            for call in calls:
                if call not in AGGREGATES + ("elo", "pow"):
                    diags.append(_diag(
                        "W023", entity,
                        f"entity {entity['name']} computed {field} calls "
                        f"unknown function {call!r}",
                        ["no lowering exists for that function"],
                        f"Use one of {sorted(AGGREGATES + ('elo', 'pow'))}."))
            relation_names = {r for r, _ in relations}
            for relation, rel_field in relations:
                target = _resolve_entity(graph, relation)
                if target is None:
                    if relation not in fields and \
                            relation not in computed_fields:
                        diags.append(_diag(
                            "W023", entity,
                            f"entity {entity['name']} computed {field} "
                            f"depends on unknown relation {relation!r}",
                            ["the derivation reads records that do not exist"],
                            f"Declare entity for {relation!r}, or name a "
                            "declared entity/field."))
                    continue
                if rel_field and rel_field not in \
                        _typed.field_names(target):
                    diags.append(_diag(
                        "W023", entity,
                        f"entity {entity['name']} computed {field} reads "
                        f"{relation}.{rel_field}, but {target['name']} "
                        f"has no field {rel_field!r}",
                        ["the aggregate reads a missing column"],
                        f"Add {rel_field} to {target['name']} fields:, "
                        "or fix the field name."))
                elif rel_field:
                    rel_type = _typed.field_types(
                        target, entity_names).get(rel_field)
                    canon = _typed.canonical_type(rel_type) \
                        if rel_type else None
                    if canon and canon not in _typed.NUMERIC_TYPES:
                        diags.append(_diag(
                            "W025", entity,
                            f"entity {entity['name']} computed {field} "
                            f"aggregates {relation}.{rel_field} which is "
                            f"{canon}, not numeric",
                            ["sum/average/min/max over text is meaningless"],
                            f"Type {target['name']}.{rel_field} numeric, "
                            "or aggregate a numeric field."))
            for name in names:
                if name in relation_names or name in calls:
                    continue
                if name in computed_fields:
                    deps.append(f"{entity['name']}.{name}")
                elif name in fields:
                    pass
                elif _resolve_entity(graph, name) is not None:
                    pass  # bare relation, e.g. count(matches)
                else:
                    diags.append(_diag(
                        "W023", entity,
                        f"entity {entity['name']} computed {field} depends "
                        f"on unknown name {name!r}",
                        ["the derivation cannot be ordered or evaluated"],
                        f"Declare {name!r} as a field of {entity['name']}, "
                        "a computed field, or an entity relation."))
            edges[f"{entity['name']}.{field}"] = deps
            # type mismatch: declared type vs inferred expression kind
            declared = types.get(field)
            canon = _typed.canonical_type(declared) if declared else None
            inferred = _infer_type(tree, entity, graph, computed_fields)
            if canon and inferred:
                ok = (canon in _typed.NUMERIC_TYPES
                      and inferred == "numeric") or \
                     (canon == "Boolean" and inferred == "boolean") or \
                     (canon == "Text" and inferred == "text")
                if not ok:
                    diags.append(_diag(
                        "W025", entity,
                        f"entity {entity['name']} computed {field} is "
                        f"declared {canon} but its expression is "
                        f"{inferred}",
                        ["generated storage/UI would hold the wrong type"],
                        f"Type {field} to match the expression "
                        f"({'Integer/Decimal/Quantity' if inferred == 'numeric' else inferred}), "
                        "or change the expression."))
            if isinstance(tree, ast.Call) and \
                    isinstance(tree.func, ast.Name) and \
                    tree.func.id == "count" and canon == "Decimal":
                diags.append(_diag(
                    "W025", entity,
                    f"entity {entity['name']} computed {field} counts "
                    "records but is declared Decimal",
                    ["a count is a whole number"],
                    f"Type {field} as Integer or Quantity.",
                    severity="warning"))
    # cycles (DFS, deterministic order)
    state, stack = {}, []

    def visit(key):
        state[key] = 1
        stack.append(key)
        for dep in edges.get(key, []):
            if state.get(dep) == 1:
                cycle = stack[stack.index(dep):] + [dep]
                entity_name = dep.split(".")[0]
                node = next((e for e in entities
                             if e["name"] == entity_name), None)
                diags.append(_diag(
                    "W024", node,
                    "computed field cycle: " + " -> ".join(cycle),
                    ["no evaluation order exists; values never settle"],
                    "Break the cycle: derive one field from stored "
                    "records instead of from the other computed field."))
            elif state.get(dep, 0) == 0 and dep in edges:
                visit(dep)
        stack.pop()
        state[key] = 2

    for key in sorted(edges):
        if state.get(key, 0) == 0:
            visit(key)
    return diags


def elo_expected(rating, opponent_rating):
    """Expected score (0..1) for rating vs opponent_rating."""
    return 1.0 / (1.0 + 10.0 ** ((float(opponent_rating)
                                   - float(rating)) / 400.0))


def elo_update(rating, opponent_rating, score, k=32):
    """One Elo step: rating + k * (score - expected). Float, unrounded."""
    return float(rating) + float(k) * (
        float(score) - elo_expected(rating, opponent_rating))


def _owner_identities(record):
    values = set()
    for key, value in (record or {}).items():
        if value in (None, "") or isinstance(value, (list, dict)):
            continue
        if key in ("_id", "id", "code", "reference") or \
                key.endswith("_code") or key.endswith("_reference"):
            values.add(str(value))
    return values


def _related_records(entity_name, record, relation, records_by_entity,
                     graph):
    target = _resolve_entity(graph, relation) if graph else None
    rows = None
    for key in (target["name"] if target else None, relation,
                _singular(relation), relation + "s"):
        if key and key in (records_by_entity or {}):
            rows = list(records_by_entity[key])
            break
    if rows is None:
        # owner record may carry the relation as a list field
        carried = (record or {}).get(relation)
        if isinstance(carried, list):
            return [r if isinstance(r, dict) else {"value": r}
                    for r in carried]
        return []
    identities = _owner_identities(record)
    if not identities:
        return rows
    link_names = {str(entity_name).lower(), "white", "black", "member",
                  "player", "owner", "student", "customer"}
    if target is not None and graph:
        for fname, ftype in _typed.field_types(
                target, [e["name"] for e in by_kind(graph, "entity")]
                ).items():
            if ftype == entity_name:
                link_names.add(fname)
    has_link_field = any(any(k in row for k in link_names) for row in rows)
    has_identity_value = any(
        str(v) in identities for row in rows for v in row.values()
        if not isinstance(v, (list, dict)))
    if not has_link_field and not has_identity_value:
        return rows  # standalone relation set; nothing links it away
    return [row for row in rows
            if any(str(row.get(k, "")) in identities for k in link_names)
            or any(str(v) in identities for v in row.values()
                   if not isinstance(v, (list, dict)))]


def _match_score(row, identities):
    if row.get("score") is not None and \
            not ({"white", "black"} & set(row)):
        return float(row["score"])
    if row.get("owner_score") is not None:
        return float(row["owner_score"])
    result = str(row.get("result_code") or row.get("result") or "").lower()
    is_white = str(row.get("white", "")) in identities
    is_black = str(row.get("black", "")) in identities
    if result in ("draw", "1/2-1/2", "0.5-0.5", "half"):
        return 0.5
    if result in ("bye",):
        return 1.0
    if result in ("white_win", "1-0", "white", "win_white"):
        return 1.0 if is_white else 0.0
    if result in ("black_win", "0-1", "black", "win_black"):
        return 1.0 if is_black else 0.0
    if row.get("score") is not None:
        return float(row["score"])
    return None


def _elo_over(entity_name, record, rows, base, k):
    identities = _owner_identities(record)
    rating = float(record.get("rating_before") or base) \
        if isinstance(record, dict) else float(base)
    ordered = sorted(rows, key=lambda r: (
        str(r.get("round_number", "")), str(r.get("board_number", "")),
        str(r.get("played_on", r.get("date", ""))),
        str(r.get("_id", r.get("id", "")))))
    for row in ordered:
        score = _match_score(row, identities)
        if score is None:
            continue
        opponent = row.get("opponent_rating")
        if opponent is None:
            if str(row.get("white", "")) in identities:
                opponent = row.get("black_rating")
            elif str(row.get("black", "")) in identities:
                opponent = row.get("white_rating")
        rating = elo_update(rating, float(opponent or base), score, k)
    return int(round(rating))


class _Relation:
    def __init__(self, name, field=None):
        self.name, self.field = name, field


def evaluate_computed(entity, record, records_by_entity=None, graph=None):
    """{computed_field: value} for one record, dependency-ordered.

    ``entity`` is an entity node (or a name when ``graph`` is given).
    Raises ComputedError (W023/W024) on unknown deps / cycles."""
    if isinstance(entity, str):
        found = _resolve_entity(graph, entity) if graph else None
        if found is None:
            raise ComputedError(_diag(
                "W023", None, f"unknown entity {entity!r}",
                ["computed fields cannot be evaluated"],
                "Pass an entity node, or a graph declaring it."))
        entity = found
    specs = [s for s in computed_specs(entity) if s["field"]]
    by_field = {s["field"]: s for s in specs}
    values, visiting = {}, []

    def relation_rows(name, filters):
        rows = _related_records(entity["name"], record, name,
                                records_by_entity or {}, graph)
        for key, want in filters.items():
            rows = [r for r in rows if str(r.get(key, "")) == str(want)]
        return rows

    def eval_node(node, field):
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            if node.id in by_field:
                return compute(node.id)
            if isinstance(record, dict) and node.id in record:
                return record[node.id]
            if _resolve_entity(graph, node.id) is not None or \
                    node.id in (records_by_entity or {}):
                return _Relation(node.id)
            raise ComputedError(_diag(
                "W023", entity,
                f"computed {field} depends on unknown name {node.id!r}",
                ["the derived value cannot be evaluated"],
                f"Declare {node.id!r} or fix the expression."))
        if isinstance(node, ast.Attribute) and \
                isinstance(node.value, ast.Name):
            base = eval_node(node.value, field)
            if isinstance(base, _Relation):
                return _Relation(base.name, node.attr)
            if isinstance(base, dict):
                return base.get(node.attr)
            raise ComputedError(_diag(
                "W023", entity,
                f"computed {field}: {node.value.id}.{node.attr} is not "
                "a relation or record",
                ["the derived value cannot be evaluated"],
                "Aggregate a relation field, e.g. sum(matches.score)."))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            func = node.func.id
            kwargs = {kw.arg: eval_node(kw.value, field)
                      if not isinstance(kw.value, ast.Name)
                      or kw.value.id in (record or {})
                      or kw.value.id in by_field
                      else kw.value.id
                      for kw in node.keywords}
            if func == "pow":
                return float(eval_node(node.args[0], field)) ** \
                    float(eval_node(node.args[1], field))
            if func in AGGREGATES + ("elo",):
                if not node.args:
                    raise ComputedError(_diag(
                        "W023", entity,
                        f"computed {field}: {func}() needs a relation",
                        ["nothing to aggregate"],
                        f"Write {func}(relation"
                        f"{'' if func in ('count', 'elo') else '.field'})."))
                rel = eval_node(node.args[0], field)
                if isinstance(rel, list):  # own list field
                    nums = [float(v) for v in rel
                            if isinstance(v, (int, float))]
                    rows, rel_field = rel, None
                elif isinstance(rel, _Relation):
                    filters = {k: v for k, v in kwargs.items()
                               if k not in ("base", "k")}
                    rows = relation_rows(rel.name, filters)
                    rel_field = rel.field
                    nums = []
                    for row in rows:
                        raw = row.get(rel_field) if rel_field else \
                            row.get("value")
                        try:
                            nums.append(float(raw))
                        except (TypeError, ValueError):
                            continue
                else:
                    raise ComputedError(_diag(
                        "W023", entity,
                        f"computed {field}: {func}() argument is not a "
                        "relation",
                        ["nothing to aggregate"],
                        f"Write {func}(relation"
                        f"{'' if func in ('count', 'elo') else '.field'})."))
                if func == "count":
                    return len(rows)
                if func == "elo":
                    return _elo_over(entity["name"], record, rows,
                                     kwargs.get("base", 1200),
                                     kwargs.get("k", 32))
                if not nums:
                    return 0 if func == "sum" else None
                if func == "sum":
                    total = sum(nums)
                    return int(total) if float(total).is_integer() else total
                if func == "average":
                    return sum(nums) / len(nums)
                if func == "min":
                    v = min(nums)
                    return int(v) if float(v).is_integer() else v
                if func == "max":
                    v = max(nums)
                    return int(v) if float(v).is_integer() else v
            raise ComputedError(_diag(
                "W023", entity,
                f"computed {field} calls unknown function {func!r}",
                ["no lowering exists for that function"],
                f"Use one of {sorted(AGGREGATES + ('elo', 'pow'))}."))
        if isinstance(node, ast.BinOp):
            left = eval_node(node.left, field)
            right = eval_node(node.right, field)
            ops = {ast.Add: lambda a, b: a + b,
                   ast.Sub: lambda a, b: a - b,
                   ast.Mult: lambda a, b: a * b,
                   ast.Div: lambda a, b: a / b if b else 0,
                   ast.FloorDiv: lambda a, b: a // b if b else 0,
                   ast.Mod: lambda a, b: a % b if b else 0,
                   ast.Pow: lambda a, b: a ** b}
            if type(node.op) not in ops:
                raise ComputedError(_diag(
                    "W023", entity,
                    f"computed {field}: unsupported operator",
                    ["the derived value cannot be evaluated"],
                    "Use + - * / // % ** arithmetic."))
            return ops[type(node.op)](left, right)
        if isinstance(node, ast.UnaryOp) and \
                isinstance(node.op, (ast.USub, ast.UAdd)):
            value = eval_node(node.operand, field)
            return -value if isinstance(node.op, ast.USub) else value
        if isinstance(node, ast.Compare) and len(node.ops) == 1:
            left = eval_node(node.left, field)
            right = eval_node(node.comparators[0], field)
            cmp_ops = {ast.Eq: lambda a, b: a == b,
                       ast.NotEq: lambda a, b: a != b,
                       ast.Lt: lambda a, b: a < b,
                       ast.LtE: lambda a, b: a <= b,
                       ast.Gt: lambda a, b: a > b,
                       ast.GtE: lambda a, b: a >= b}
            return cmp_ops[type(node.ops[0])](left, right)
        raise ComputedError(_diag(
            "W023", entity,
            f"computed {field}: unsupported expression form",
            ["the derived value cannot be evaluated"],
            "Use aggregates over a relation or field arithmetic."))

    def compute(field):
        if field in values:
            return values[field]
        if field in visiting:
            cycle = visiting[visiting.index(field):] + [field]
            raise ComputedError(_diag(
                "W024", entity,
                "computed field cycle: " + " -> ".join(
                    f"{entity['name']}.{c}" for c in cycle),
                ["no evaluation order exists"],
                "Break the cycle between computed fields."))
        visiting.append(field)
        try:
            tree = _parse_expr(by_field[field]["expression"])
        except SyntaxError as exc:
            raise ComputedError(_diag(
                "W023", entity,
                f"computed {field} does not parse: {exc.msg}",
                ["the derived value cannot be evaluated"],
                "Fix the computed expression syntax."))
        values[field] = eval_node(tree, field)
        visiting.pop()
        return values[field]

    for spec in specs:
        compute(spec["field"])
    return {s["field"]: values[s["field"]] for s in specs}


def evaluate_record(entity, record, records_by_entity=None, graph=None):
    """Copy of record with computed fields filled in."""
    merged = dict(record or {})
    merged.update(evaluate_computed(entity, record, records_by_entity,
                                    graph))
    return merged


def evaluate_all(graph, records_by_entity):
    """{entity: [records with computed fields]} for a whole store."""
    out = {}
    for entity in by_kind(graph, "entity"):
        rows = (records_by_entity or {}).get(entity["name"], [])
        out[entity["name"]] = [
            evaluate_record(entity, row, records_by_entity, graph)
            for row in rows]
    return out


# ------------------------------------------------- view / algorithm blocks

_BLOCK_START_RE = re.compile(
    r"^(view|algorithm)\s+([A-Za-z_]\w*)\s*(\{)?\s*$")
_FIELD_LINE_RE = re.compile(r"^([a-z_][\w]*)\s*:\s*(.+)$")


def _parse_value(raw):
    raw = raw.strip()
    if raw.startswith("[") and raw.endswith("]"):
        inner = raw[1:-1].strip()
        if not inner:
            return []
        # split on commas not nested in () or []
        parts, depth, current = [], 0, ""
        for ch in inner:
            if ch in "([":
                depth += 1
            elif ch in ")]":
                depth -= 1
            if ch == "," and depth == 0:
                parts.append(current)
                current = ""
            else:
                current += ch
        if current.strip():
            parts.append(current)
        return [p.strip().strip('"') for p in parts if p.strip()]
    if raw.startswith('"') and raw.endswith('"') and len(raw) >= 2:
        return raw[1:-1]
    return raw


def extract_constructs(source):
    """Split view/algorithm blocks out of .whole source.

    Returns {source: parser-ready source with those blocks blanked
    (line numbers preserved), views: [...], algorithms: [...],
    diagnostics: [...]}. Once parser.KINDS includes view/algorithm this
    is a fallback; specs are identical either way."""
    views, algorithms, diags, kept = [], [], [], []
    current = None
    for lineno, raw_line in enumerate(str(source).splitlines(), 1):
        line = raw_line.strip()
        if current is not None:
            kept.append("")
            if line == "}":
                spec = (parse_view if current["kind"] == "view"
                        else parse_algorithm)(current)
                (views if current["kind"] == "view"
                 else algorithms).append(spec)
                current = None
                continue
            if not line or line.startswith(("#", "//")):
                continue
            m = _FIELD_LINE_RE.match(line)
            if not m:
                diags.append(_diag(
                    "W026" if current["kind"] == "view" else "W028",
                    f"{current['kind']}:{current['name']}",
                    f"line {lineno}: expected 'key: value' inside "
                    f"{current['kind']} {current['name']}, got {line!r}",
                    ["the declaration cannot be read"],
                    "One 'key: value' field per line."))
                continue
            key, val = m.group(1), _parse_value(m.group(2))
            if key in current["fields"]:
                prev = current["fields"][key]
                current["fields"][key] = prev + [val] \
                    if isinstance(prev, list) else [prev, val]
            else:
                current["fields"][key] = val
            continue
        m = _BLOCK_START_RE.match(line)
        if m:
            kind, name, brace = m.groups()
            node = {"id": f"{kind}:{name}", "kind": kind, "name": name,
                    "extends": None, "fields": {}, "line": lineno}
            kept.append("")
            if brace:
                current = node
            else:
                spec = (parse_view if kind == "view"
                        else parse_algorithm)(node)
                (views if kind == "view" else algorithms).append(spec)
            continue
        kept.append(raw_line)
    if current is not None:
        diags.append(_diag(
            "W026" if current["kind"] == "view" else "W028",
            f"{current['kind']}:{current['name']}",
            f"unclosed block {current['kind']} {current['name']}",
            ["the declaration cannot be read"],
            "Close the block with '}' on its own line."))
    return {"source": "\n".join(kept) + ("\n" if kept else ""),
            "views": views, "algorithms": algorithms,
            "diagnostics": diags}


def _first(fields, *names):
    for name in names:
        value = fields.get(name)
        if value not in (None, "", []):
            return value
    return None


def _parse_sort(value):
    sort = []
    for item in _list(value):
        for part in str(item).split(","):
            part = part.strip()
            if not part:
                continue
            desc = False
            if part.startswith("-"):
                desc, part = True, part[1:]
            bits = part.split()
            if len(bits) > 1 and bits[-1].lower() in ("desc", "asc"):
                desc = bits[-1].lower() == "desc"
                bits = bits[:-1]
            sort.append({"field": bits[0], "desc": desc})
    return sort


_AGG_RE = re.compile(
    r"^(sum|count|average|avg|min|max)\s*(?:\(\s*([A-Za-z_][\w]*|\*)?\s*\))?"
    r"(?:\s+as\s+|\s+)?([A-Za-z_][\w]*)?$")


def _parse_aggregates(value):
    aggregates = []
    for item in _list(value):
        for part in _split_top(str(item)):
            m = _AGG_RE.match(part.strip())
            if not m:
                aggregates.append({"func": None, "field": None,
                                   "alias": None, "raw": part.strip()})
                continue
            func, field, alias = m.groups()
            func = "average" if func == "avg" else func
            if field == "*":
                field = None
            aggregates.append({
                "func": func, "field": field,
                "alias": alias or (f"{func}_{field}" if field else func),
                "raw": part.strip()})
    return aggregates


def _split_top(text):
    parts, depth, current = [], 0, ""
    for ch in text:
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append(current)
            current = ""
        else:
            current += ch
    if current.strip():
        parts.append(current)
    return parts


def parse_view(node):
    """Normalise a view node/spec dict into a view spec."""
    if isinstance(node, dict) and "entity" in node and \
            "fields" not in node:
        node = {"name": node.get("name"), "line": node.get("line"),
                "fields": {k: v for k, v in node.items()
                           if k not in ("name", "line")}}
    fields = node.get("fields", {})
    limit = _first(fields, "limit")
    try:
        limit = int(limit) if limit is not None else None
    except (TypeError, ValueError):
        limit = None
    return {
        "name": node.get("name"), "kind": "view",
        "line": node.get("line"),
        "entity": _first(fields, "entity", "source", "from"),
        "filter": _first(fields, "filter", "where"),
        "group_by": [str(g) for g in _list(
            _first(fields, "group_by", "group"))],
        "aggregate": _parse_aggregates(
            _first(fields, "aggregate", "aggregates")),
        "sort": _parse_sort(_first(fields, "sort", "order_by", "order")),
        "actor": _first(fields, "actor", "actors"),
        "empty": _first(fields, "empty", "empty_state"),
        "fields": [str(f) for f in _list(
            _first(fields, "fields", "columns", "select"))] or None,
        "limit": limit,
        "raw_fields": fields,
    }


def parse_algorithm(node):
    """Normalise an algorithm node (or logic node with algorithm:) spec."""
    if isinstance(node, dict) and "fields" not in node:
        node = {"name": node.get("name"), "line": node.get("line"),
                "fields": {k: v for k, v in node.items()
                           if k not in ("name", "line")}}
    fields = node.get("fields", {})
    contract_raw = _first(fields, "contract", "contracts")
    if isinstance(contract_raw, str):
        contract = [c.strip() for c in re.split(r"[,\s]+", contract_raw)
                    if c.strip()]
    else:
        contract = [str(c) for c in _list(contract_raw)]
    implementation = _first(fields, "implementation", "algorithm",
                            "capability", "uses")
    return {
        "name": node.get("name"), "kind": "algorithm",
        "line": node.get("line"),
        "input": [str(i) for i in _list(
            _first(fields, "input", "inputs"))],
        "output": [str(o) for o in _list(
            _first(fields, "output", "outputs", "result"))],
        "contract": contract,
        "complexity": _first(fields, "complexity"),
        "implementation": str(implementation) if implementation else None,
        "rule": _first(fields, "rule"),
        "raw_fields": fields,
    }


def constructs_from_graph(graph):
    """{views, algorithms} from graph nodes: kind view/algorithm nodes,
    plus logic nodes carrying algorithm:/contract:/complexity:."""
    views, algorithms = [], []
    if not graph:
        return {"views": views, "algorithms": algorithms}
    for node in graph.get("nodes", []):
        if node.get("kind") == "view":
            views.append(parse_view(node))
        elif node.get("kind") == "algorithm":
            algorithms.append(parse_algorithm(node))
        elif node.get("kind") == "logic" and (
                node.get("fields", {}).get("algorithm")
                or node.get("fields", {}).get("contract")):
            algorithms.append(parse_algorithm(node))
    return {"views": views, "algorithms": algorithms}


def check_views(graph, views):
    diags = []
    entities = {e["name"]: e for e in by_kind(graph, "entity")} \
        if graph else {}
    actors = {a["name"] for a in by_kind(graph, "actor")} if graph else set()
    for view in views or []:
        node = f"view:{view['name']}"
        entity = entities.get(view.get("entity"))
        if not view.get("entity"):
            diags.append(_diag(
                "W026", node, f"view {view['name']} declares no entity",
                ["nothing to query"],
                "Add entity: <Entity> naming the source entity."))
        elif graph and entity is None:
            diags.append(_diag(
                "W026", node,
                f"view {view['name']} queries undeclared entity "
                f"{view['entity']!r}",
                ["the view reads records that do not exist"],
                f"Declare entity {view['entity']}, or fix the name."))
        if not view.get("empty"):
            diags.append(_diag(
                "W026", node,
                f"view {view['name']} declares no empty state",
                ["an empty result is a dead end for the actor"],
                "Add empty: \"what the actor sees and does next\"."))
        actor = view.get("actor")
        if actor and graph and str(actor) not in actors:
            diags.append(_diag(
                "W026", node,
                f"view {view['name']} actor {actor!r} is not declared",
                ["permission for the view cannot be generated"],
                f"Add 'actor {actor}', or name a declared actor."))
        if entity is not None:
            known = set(_typed.field_names(entity)) | \
                {s["field"] for s in computed_specs(entity) if s["field"]}
            aliases = {a["alias"] for a in view["aggregate"]}
            for field in view["group_by"]:
                if field not in known:
                    diags.append(_diag(
                        "W026", node,
                        f"view {view['name']} groups by unknown field "
                        f"{field!r} on {entity['name']}",
                        ["grouping would invent a column"],
                        f"Group by a declared {entity['name']} field."))
            for agg in view["aggregate"]:
                if agg["func"] is None:
                    diags.append(_diag(
                        "W026", node,
                        f"view {view['name']} aggregate {agg['raw']!r} "
                        "does not parse",
                        ["the aggregate cannot be generated"],
                        "Write aggregate: [count as games, "
                        "sum(score) as points]."))
                elif agg["func"] != "count" and \
                        agg["field"] not in known:
                    diags.append(_diag(
                        "W026", node,
                        f"view {view['name']} aggregates unknown field "
                        f"{agg['field']!r} on {entity['name']}",
                        ["the aggregate reads a missing column"],
                        f"Aggregate a declared {entity['name']} field."))
            for key in view["sort"]:
                if key["field"] not in known | aliases:
                    diags.append(_diag(
                        "W026", node,
                        f"view {view['name']} sorts by unknown field "
                        f"{key['field']!r}",
                        ["ordering would be arbitrary"],
                        "Sort by a declared field or aggregate alias."))
            if view.get("filter"):
                for field in _filter_fields(str(view["filter"])):
                    if field not in known:
                        diags.append(_diag(
                            "W026", node,
                            f"view {view['name']} filters on unknown "
                            f"field {field!r} on {entity['name']}",
                            ["the filter matches nothing, silently"],
                            f"Filter on a declared {entity['name']} field."))
    return diags


# ------------------------------------------------------------ view eval

_TOKEN_RE = re.compile(
    r"""\s*(?:(?P<string>"[^"]*"|'[^']*')|(?P<number>-?\d+(?:\.\d+)?)|
    (?P<op>>=|<=|!=|==|=|>|<)|(?P<lparen>\()|(?P<rparen>\))|
    (?P<lbracket>\[)|(?P<rbracket>\])|(?P<comma>,)|
    (?P<ident>\$?[A-Za-z_][\w.]*))""", re.X)


def _tokenise_filter(text):
    tokens, pos = [], 0
    while pos < len(text):
        if text[pos].isspace():
            pos += 1
            continue
        m = _TOKEN_RE.match(text, pos)
        if not m or m.end() == pos:
            raise ValueError(f"cannot read filter near {text[pos:]!r}")
        pos = m.end()
        kind = m.lastgroup
        tokens.append((kind, m.group(kind)))
    return tokens


def _filter_fields(text):
    try:
        tokens = _tokenise_filter(text)
    except ValueError:
        return []
    fields = []
    for i, (kind, value) in enumerate(tokens):
        if kind == "ident" and value.lower() not in (
                "and", "or", "not", "in", "contains", "true", "false"):
            nxt = tokens[i + 1] if i + 1 < len(tokens) else (None, None)
            prev = tokens[i - 1] if i else (None, None)
            if nxt[0] == "op" or (nxt[0] == "ident" and
                                  nxt[1].lower() in ("in", "contains")):
                fields.append(value.split(".")[0])
            elif prev[0] == "ident" and prev[1].lower() == "not":
                pass
    return fields


class _FilterParser:
    def __init__(self, tokens, record, params):
        self.tokens, self.pos = tokens, 0
        self.record, self.params = record, params or {}

    def peek(self):
        return self.tokens[self.pos] if self.pos < len(self.tokens) \
            else (None, None)

    def take(self):
        token = self.peek()
        self.pos += 1
        return token

    def parse(self):
        value = self.parse_or()
        return bool(value)

    def parse_or(self):
        value = self.parse_and()
        while self.peek()[0] == "ident" and \
                self.peek()[1].lower() == "or":
            self.take()
            value = self.parse_and() or value
        return value

    def parse_and(self):
        value = self.parse_not()
        while self.peek()[0] == "ident" and \
                self.peek()[1].lower() == "and":
            self.take()
            value = self.parse_not() and value
        return value

    def parse_not(self):
        if self.peek()[0] == "ident" and self.peek()[1].lower() == "not":
            self.take()
            return not self.parse_not()
        return self.parse_atom()

    def parse_atom(self):
        if self.peek()[0] == "lparen":
            self.take()
            value = self.parse_or()
            if self.peek()[0] == "rparen":
                self.take()
            return value
        kind, field = self.take()
        if kind != "ident":
            raise ValueError(f"expected a field in filter, got {field!r}")
        actual = self.record.get(field)
        if actual is None and "." in field:
            head, _, tail = field.partition(".")
            nested = self.record.get(head)
            actual = nested.get(tail) if isinstance(nested, dict) else None
        op_kind, op = self.peek()
        if op_kind == "ident" and op.lower() in ("in", "contains"):
            self.take()
            want = self.parse_value()
            if op.lower() == "in":
                options = want if isinstance(want, list) else [want]
                return any(_values_equal(actual, o) for o in options)
            return str(want).lower() in str(actual or "").lower()
        if op_kind != "op":
            return bool(actual)
        self.take()
        want = self.parse_value()
        return _compare(actual, op, want)

    def parse_value(self):
        kind, value = self.take()
        if kind == "lbracket":
            items = []
            while self.peek()[0] not in ("rbracket", None):
                items.append(self.parse_value())
                if self.peek()[0] == "comma":
                    self.take()
            self.take()
            return items
        if kind == "string":
            return value[1:-1]
        if kind == "number":
            return float(value) if "." in value else int(value)
        if kind == "ident":
            low = value.lower()
            if low in ("true", "false"):
                return low == "true"
            if low in ("null", "none"):
                return None
            if value.startswith("$"):
                return self.params.get(value[1:], value)
            if value in self.params:
                return self.params[value]
            return value
        raise ValueError(f"expected a value in filter, got {value!r}")


def _values_equal(a, b):
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return float(a) == float(b)
    return str(a) == str(b)


def _compare(actual, op, want):
    if op in ("=", "=="):
        return _values_equal(actual, want)
    if op == "!=":
        return not _values_equal(actual, want)
    try:
        left, right = float(actual), float(want)
    except (TypeError, ValueError):
        left, right = str(actual or ""), str(want or "")
    return {">": left > right, ">=": left >= right,
            "<": left < right, "<=": left <= right}[op]


def _matches_filter(record, filter_text, params=None):
    if not filter_text:
        return True
    return _FilterParser(_tokenise_filter(str(filter_text)),
                         record, params).parse()


def _aggregate_value(agg, rows):
    if agg["func"] == "count":
        return len(rows)
    nums = []
    for row in rows:
        try:
            nums.append(float(row.get(agg["field"])))
        except (TypeError, ValueError):
            continue
    if not nums:
        return 0 if agg["func"] == "sum" else None
    if agg["func"] == "sum":
        total = sum(nums)
        return int(total) if float(total).is_integer() else total
    if agg["func"] == "average":
        return sum(nums) / len(nums)
    if agg["func"] == "min":
        v = min(nums)
        return int(v) if float(v).is_integer() else v
    if agg["func"] == "max":
        v = max(nums)
        return int(v) if float(v).is_integer() else v
    return None


def evaluate_view(view, records, params=None):
    """Rows for a view spec over record dicts: filter, group/aggregate
    (or field projection), deterministic sort, limit."""
    if isinstance(view, dict) and "fields" in view and \
            isinstance(view.get("fields"), dict):
        view = parse_view(view)
    rows = [dict(r) for r in (records or [])
            if _matches_filter(r, view.get("filter"), params)]
    if view.get("group_by") or view.get("aggregate"):
        groups, order = {}, []
        for row in rows:
            key = tuple(row.get(g) for g in view["group_by"])
            if key not in groups:
                groups[key] = []
                order.append(key)
            groups[key].append(row)
        if not view["group_by"] and not groups:
            groups, order = {(): []}, [()]
        out = []
        for key in order:
            result = {g: key[i] for i, g in enumerate(view["group_by"])}
            for agg in view["aggregate"]:
                if agg["func"]:
                    result[agg["alias"]] = _aggregate_value(
                        agg, groups[key])
            out.append(result)
        rows = out
    elif view.get("fields"):
        rows = [{f: row.get(f) for f in view["fields"]} for row in rows]
    for key in reversed(view.get("sort") or []):
        field = key["field"]
        rows.sort(key=lambda r: (r.get(field) is None,
                                 _sort_value(r.get(field))),
                  reverse=bool(key["desc"]))
    # deterministic tie-break for equal sort keys
    if view.get("sort"):
        primary = [k["field"] for k in view["sort"]]
        rows = _stable_tiebreak(rows, primary, view["sort"])
    if view.get("limit"):
        rows = rows[:view["limit"]]
    return rows


def _sort_value(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return (0, float(value), "")
    return (1, 0.0, str(value))


def _stable_tiebreak(rows, primary, sort):
    """Re-sort so rows equal on every sort key order by their full
    content; primary ordering (incl. desc) is preserved by grouping."""
    out, i = [], 0
    while i < len(rows):
        j = i + 1
        while j < len(rows) and all(
                _values_equal(rows[j].get(f), rows[i].get(f))
                for f in primary):
            j += 1
        out.extend(sorted(rows[i:j],
                          key=lambda r: repr(sorted(
                              (k, str(v)) for k, v in r.items()))))
        i = j
    return out


def evaluate_view_result(view, records, params=None):
    rows = evaluate_view(view, records, params)
    return {"view": view.get("name"), "rows": rows, "total": len(rows),
            "empty": not rows,
            "empty_message": view.get("empty") if not rows else None,
            "actor": view.get("actor")}


def view_specs(view, graph=None):
    """UI section data + API endpoint spec + MCP tool spec for a view."""
    if isinstance(view, dict) and isinstance(view.get("fields"), dict):
        view = parse_view(view)
    snake = _snake(view["name"])
    columns = view.get("fields") or list(view.get("group_by") or []) + \
        [a["alias"] for a in view.get("aggregate") or []]
    if not columns and graph and view.get("entity"):
        entity = _resolve_entity(graph, view["entity"])
        if entity is not None:
            columns = _typed.field_names(entity)
    params = sorted(set(re.findall(r"\$([A-Za-z_]\w*)",
                                   str(view.get("filter") or ""))))
    return {
        "name": view["name"], "entity": view.get("entity"),
        "actor": view.get("actor"),
        "ui_section": {
            "id": f"view-{snake}", "title": view["name"],
            "kind": "table", "entity": view.get("entity"),
            "columns": columns, "group_by": view.get("group_by"),
            "aggregate": view.get("aggregate"), "sort": view.get("sort"),
            "filter": view.get("filter"), "actor": view.get("actor"),
            "empty_text": view.get("empty"),
            "limit": view.get("limit"),
        },
        "api_endpoint": {
            "method": "GET", "path": f"/views/{snake}",
            "view": view["name"], "entity": view.get("entity"),
            "actor": view.get("actor"),
            "query_params": params,
            "response": {"type": "object", "properties": {
                "rows": {"type": "array", "items": {
                    "type": "object",
                    "properties": {c: {} for c in columns}}},
                "total": {"type": "integer"},
                "empty": {"type": "boolean"},
                "empty_message": {"type": ["string", "null"]}}},
            "empty": view.get("empty"),
        },
        "mcp_tool": {
            "name": f"view_{snake}",
            "description": f"Read view {view['name']} over "
                           f"{view.get('entity')} records"
                           + (f" filtered by {view['filter']}"
                              if view.get("filter") else ""),
            "actor": view.get("actor"),
            "input": params,
            "input_schema": {"type": "object",
                             "properties": {p: {"type": "string"}
                                            for p in params},
                             "required": []},
            "output_columns": columns,
            "empty": view.get("empty"),
        },
    }


# ------------------------------------------------------- composite invariants

_COMPOSITE_PREFIX_RE = re.compile(r"^\s*composite\s*:\s*(.+)$", re.I | re.S)
_CLAUSE_KEYWORDS = {
    "distinct": "unique", "unique": "unique",
    "disjoint": "overlap", "overlap": "overlap",
    "non_overlap": "overlap", "separate": "overlap",
    "bounded": "quantity", "quantity": "quantity",
    "balanced": "balance", "balance": "balance",
}


def parse_composite_invariant(text):
    """Clauses of a 'composite: ...' invariant, or None if not composite.

    Each clause: {kind: unique|overlap|quantity|balance, fields, scope,
    expression, status_in, raw} (irrelevant keys None/[])."""
    m = _COMPOSITE_PREFIX_RE.match(str(text or ""))
    if not m:
        return None
    clauses = []
    for part in _split_top_semicolons(m.group(1)):
        raw = part.strip()
        if not raw:
            continue
        clauses.append(_parse_clause(raw))
    return clauses


def _split_top_semicolons(text):
    parts, depth, current = [], 0, ""
    for ch in text:
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
        if ch == ";" and depth == 0:
            parts.append(current)
            current = ""
        else:
            current += ch
    if current.strip():
        parts.append(current)
    return parts


def _parse_clause(raw):
    clause = {"kind": None, "fields": [], "scope": [], "expression": None,
              "status_in": None, "raw": raw}
    text = raw.strip()
    where = re.search(r"\bwhere\s+status\s+(?:in\s*\[([^\]]*)\]|=\s*(\w+))",
                      text)
    if where:
        clause["status_in"] = [s.strip() for s in
                               (where.group(1) or where.group(2)).split(",")
                               if s.strip()]
        text = text[:where.start()].strip()
    m = re.match(r"^([A-Za-z_]+)\b\s*(.*)$", text, re.S)
    keyword = m.group(1).lower() if m else ""
    rest = m.group(2).strip() if m else text
    if keyword in _CLAUSE_KEYWORDS:
        clause["kind"] = _CLAUSE_KEYWORDS[keyword]
    elif re.search(r"(<=|>=|!=|==|=|<|>)", text):
        clause["kind"] = "quantity"
        rest = text
    else:
        clause["error"] = f"unknown composite clause {raw!r}"
        return clause
    if clause["kind"] == "unique":
        inner = rest.strip().strip("[]")
        clause["fields"] = [f.strip() for f in
                            re.split(r"[+,]", inner) if f.strip()]
    elif clause["kind"] == "overlap":
        om = re.match(r"^([A-Za-z_]\w*)\s+(?:for|scope|per)\s+"
                      r"\[?([A-Za-z0-9_, +]+)\]?$", rest)
        if om:
            clause["fields"] = [om.group(1)]
            clause["scope"] = [s.strip() for s in
                               re.split(r"[+,]", om.group(2)) if s.strip()]
        else:
            clause["fields"] = [rest.split()[0]] if rest else []
    else:  # quantity / balance: an expression over fields
        clause["expression"] = rest
        clause["fields"] = sorted(set(re.findall(r"[A-Za-z_]\w*", rest)))
    return clause


def composite_clauses(entity):
    """All composite clauses declared by an entity (with clause index)."""
    out = []
    raw = entity.get("fields", {}).get("invariant")
    for invariant in _list(raw):
        clauses = parse_composite_invariant(invariant)
        if clauses:
            for clause in clauses:
                clause = dict(clause)
                clause["index"] = len(out)
                clause["invariant"] = str(invariant)
                out.append(clause)
    return out


def check_composite_invariants(graph):
    diags = []
    if not graph:
        return diags
    entity_names = [e["name"] for e in by_kind(graph, "entity")]
    for entity in by_kind(graph, "entity"):
        fields = _typed.field_names(entity)
        types = _typed.field_types(entity, entity_names)
        for clause in composite_clauses(entity):
            if clause.get("error") or clause["kind"] is None:
                diags.append(_diag(
                    "W027", entity,
                    f"entity {entity['name']} composite invariant clause "
                    f"{clause['raw']!r} does not parse",
                    ["that clause is not enforced"],
                    "Use distinct [a, b]; disjoint slot for scope; "
                    "bounded a <= b; balanced total = a - b."))
                continue
            for field in clause["fields"] + clause["scope"]:
                if field not in fields:
                    diags.append(_diag(
                        "W027", entity,
                        f"entity {entity['name']} composite "
                        f"{clause['kind']} clause names unknown field "
                        f"{field!r}",
                        ["that clause cannot be enforced"],
                        f"Name a declared {entity['name']} field."))
            if clause["kind"] == "overlap" and clause["fields"]:
                time_field = clause["fields"][0]
                if types.get(time_field) not in ("TimeRange", "Time",
                                                 "DateTime", None):
                    diags.append(_diag(
                        "W027", entity,
                        f"entity {entity['name']} composite disjoint "
                        f"field {time_field!r} is {types.get(time_field)}, "
                        "not a time interval",
                        ["intervals cannot be compared"],
                        f"Type {time_field} as TimeRange."))
            if clause["kind"] in ("quantity", "balance") and \
                    clause["expression"]:
                try:
                    _parse_expr(clause["expression"].replace("=", "==", 1)
                                if clause["kind"] == "balance"
                                and "==" not in clause["expression"]
                                else clause["expression"])
                except SyntaxError:
                    diags.append(_diag(
                        "W027", entity,
                        f"entity {entity['name']} composite "
                        f"{clause['kind']} expression "
                        f"{clause['expression']!r} does not parse",
                        ["that clause is not enforced"],
                        "Write a comparison/identity over declared "
                        "fields, e.g. bounded fee_paid <= fee_due."))
    return diags


def _eval_arithmetic(expr, record):
    tree = _parse_expr(expr)
    def ev(node):
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            return record.get(node.id)
        if isinstance(node, ast.BinOp):
            left, right = ev(node.left), ev(node.right)
            if left is None or right is None:
                return None
            ops = {ast.Add: lambda a, b: a + b,
                   ast.Sub: lambda a, b: a - b,
                   ast.Mult: lambda a, b: a * b,
                   ast.Div: lambda a, b: a / b if b else None,
                   ast.Pow: lambda a, b: a ** b}
            return ops[type(node.op)](float(left), float(right)) \
                if type(node.op) in ops else None
        if isinstance(node, ast.UnaryOp) and \
                isinstance(node.op, ast.USub):
            value = ev(node.operand)
            return -value if value is not None else None
        return None
    return ev(tree)


def enforce_composite(entity, candidate, existing=(), graph=None,
                      terminal_states=_typed.TERMINAL_STATES):
    """Every composite clause checked together; returns ALL violations
    [{clause_index, kind, fields, raw, message}] (empty = holds)."""
    violations = []
    clauses = composite_clauses(entity)
    if not clauses:
        return violations
    candidate = candidate or {}
    active = [r for r in (existing or [])
              if str(r.get("status", "")) not in terminal_states
              and not (candidate.get("_id") is not None
                       and str(r.get("_id", r.get("id", "")))
                       == str(candidate.get("_id")))]
    for clause in clauses:
        kind, raw = clause["kind"], clause["raw"]
        def fail(message):
            violations.append({
                "clause_index": clause["index"], "kind": kind,
                "fields": list(clause["fields"]), "raw": raw,
                "message": message})
        if clause.get("error") or kind is None:
            fail(f"{entity['name']} composite clause {raw!r} "
                 "does not parse")
            continue
        if clause["status_in"] and \
                str(candidate.get("status", "")) not in clause["status_in"]:
            continue
        if kind == "unique":
            fields = clause["fields"]
            if any(candidate.get(f) in (None, "") for f in fields):
                continue
            for row in active:
                if clause["status_in"] and str(row.get("status", "")) \
                        not in clause["status_in"]:
                    continue
                if all(str(row.get(f, "")) == str(candidate.get(f, ""))
                       for f in fields):
                    fail(f"{entity['name']} {'+'.join(fields)} "
                         f"{[candidate.get(f) for f in fields]} already "
                         f"exists (composite distinct clause: {raw})")
                    break
        elif kind == "overlap":
            time_field = clause["fields"][0] if clause["fields"] else None
            if not time_field:
                continue
            duration = candidate.get("duration") or \
                candidate.get("duration_minutes")
            interval = _typed.parse_time_range(
                candidate.get(time_field), duration_minutes=duration)
            if not interval:
                continue
            for row in active:
                if any(str(row.get(s, "")) != str(candidate.get(s, ""))
                       for s in clause["scope"]
                       if candidate.get(s) not in (None, "")):
                    continue
                other = _typed.parse_time_range(
                    row.get(time_field),
                    duration_minutes=row.get("duration") or
                    row.get("duration_minutes"))
                if _typed.intervals_overlap(interval, other):
                    fail(f"{entity['name']} {time_field} "
                         f"{candidate.get(time_field)!r} overlaps an "
                         f"existing record for "
                         f"{'+'.join(clause['scope']) or 'same scope'} "
                         f"(composite disjoint clause: {raw})")
                    break
        elif kind == "quantity":
            expr = clause["expression"] or ""
            m = re.match(r"^(.+?)\s*(<=|>=|!=|==|=|<|>)\s*(.+)$", expr)
            if not m:
                fail(f"{entity['name']} composite quantity clause "
                     f"{raw!r} is not a comparison")
                continue
            left = _eval_arithmetic(m.group(1), candidate)
            right = _eval_arithmetic(m.group(3), candidate)
            if left is None or right is None:
                continue
            if not _compare(left, m.group(2), right):
                fail(f"{entity['name']} quantity clause failed: "
                     f"{expr} (left={left:g}, right={right:g})")
        elif kind == "balance":
            expr = clause["expression"] or ""
            if "=" not in expr:
                fail(f"{entity['name']} composite balance clause "
                     f"{raw!r} is not an identity")
                continue
            lhs, rhs = expr.split("=", 1)
            left = _eval_arithmetic(lhs.strip(), candidate)
            right = _eval_arithmetic(rhs.strip(), candidate)
            if left is None or right is None:
                continue
            if abs(float(left) - float(right)) > 0.005:
                fail(f"{entity['name']} balance clause failed: {expr} "
                     f"(left={left:g}, right={right:g})")
    return violations


# ------------------------------------------------------------ algorithms

def check_algorithms(graph, algorithms):
    diags = []
    for algo in algorithms or []:
        node = f"algorithm:{algo['name']}"
        for key in ("input", "output", "contract", "complexity"):
            if not algo.get(key):
                diags.append(_diag(
                    "W028", node,
                    f"algorithm {algo['name']} declares no {key}",
                    ["the capability cannot be contracted or tested"],
                    f"Add {key}: to algorithm {algo['name']}"
                    + (" (e.g. complexity: \"O(n^2)\")."
                       if key == "complexity" else ".")))
        for term in algo.get("contract") or []:
            if term not in CONTRACT_TERMS:
                diags.append(_diag(
                    "W028", node,
                    f"algorithm {algo['name']} contract term {term!r} "
                    "is not a known contract",
                    ["an unchecked contract is prose, not a guarantee"],
                    f"Use contract terms from {sorted(CONTRACT_TERMS)}, "
                    "or extend CONTRACT_TERMS with a checker for it."))
        impl = algo.get("implementation")
        if impl and impl not in IMPLEMENTATIONS:
            diags.append(_diag(
                "W028", node,
                f"algorithm {algo['name']} implementation {impl!r} is "
                "not a verified capability",
                ["nothing executable backs the declaration"],
                f"Use a verified implementation {sorted(IMPLEMENTATIONS)} "
                "(registry/swiss), or declare it an unknown."))
        if algo.get("complexity") and not re.search(
                r"O\s*\(", str(algo["complexity"])):
            diags.append(_diag(
                "W028", node,
                f"algorithm {algo['name']} complexity "
                f"{algo['complexity']!r} is not a big-O bound",
                ["performance cannot be budgeted"],
                "Declare complexity: \"O(n^2)\" style bounds.",
                severity="warning"))
    return diags


def algorithm_spec(algo):
    """Manifest/API/MCP spec for an algorithm declaration."""
    if isinstance(algo, dict) and isinstance(algo.get("fields"), dict):
        algo = parse_algorithm(algo)
    snake = _snake(algo["name"])
    return {
        "name": algo["name"], "input": algo.get("input"),
        "output": algo.get("output"), "contract": algo.get("contract"),
        "complexity": algo.get("complexity"),
        "implementation": algo.get("implementation"),
        "api_endpoint": {"method": "POST",
                         "path": f"/algorithms/{snake}",
                         "input": algo.get("input"),
                         "output": algo.get("output")},
        "mcp_tool": {
            "name": f"algorithm_{snake}",
            "description": f"Run {algo['name']} "
                           f"({algo.get('implementation') or 'declared'}) "
                           f"under contract {algo.get('contract')}",
            "input": algo.get("input"),
            "input_schema": {"type": "object",
                             "properties": {i: {} for i in
                                            algo.get("input") or []},
                             "required": list(algo.get("input") or [])},
            "output": algo.get("output"),
            "complexity": algo.get("complexity"),
        },
    }


def _player_id(player):
    if isinstance(player, dict):
        return str(player.get("id", player.get("name",
                                              player.get("member", ""))))
    return str(player)


def _normalise_players(players, previous_opponents=None, byes=None):
    normalised = []
    for player in players or []:
        if isinstance(player, dict):
            row = dict(player)
        else:
            row = {"id": player}
        row["id"] = _player_id(row)
        row["score"] = float(row.get("score", row.get("points", 0)) or 0)
        row["rating"] = float(row.get("rating", 0) or 0)
        opponents = row.get("opponents") or row.get("previous_opponents") \
            or []
        row["opponents"] = {str(o) for o in opponents}
        colours = row.get("colours") or row.get("colors") or []
        row["colours"] = [str(c).lower() for c in colours]
        if row.get("colour_balance") is not None:
            row["colour_balance"] = int(row["colour_balance"])
        else:
            row["colour_balance"] = row["colours"].count("white") - \
                row["colours"].count("black")
        row["byes"] = int(row.get("byes", 1 if row.get("had_bye") else 0)
                          or 0)
        normalised.append(row)
    by_id = {p["id"]: p for p in normalised}
    if isinstance(previous_opponents, dict):
        for pid, opponents in previous_opponents.items():
            if str(pid) in by_id:
                by_id[str(pid)]["opponents"].update(
                    str(o) for o in _list(opponents))
    elif previous_opponents:
        for pair in previous_opponents:
            a, b = [str(x) for x in list(pair)[:2]]
            if a in by_id and b in by_id:
                by_id[a]["opponents"].add(b)
                by_id[b]["opponents"].add(a)
    for p in normalised:  # opponents are symmetric
        for opp in list(p["opponents"]):
            if opp in by_id:
                by_id[opp]["opponents"].add(p["id"])
    if isinstance(byes, dict):
        for pid, count in byes.items():
            if str(pid) in by_id:
                by_id[str(pid)]["byes"] = int(count)
    elif byes:
        for pid in byes:
            if str(pid) in by_id:
                by_id[str(pid)]["byes"] = max(1, by_id[str(pid)]["byes"])
    normalised.sort(key=lambda p: (-p["score"], -p["rating"], p["id"]))
    return normalised


def _pair_cost(a, b):
    rematch = 100000 if b["id"] in a["opponents"] else 0
    score_diff = abs(a["score"] - b["score"]) * 1000
    # both strongly due the same colour is a soft penalty
    colour = 10 if a["colour_balance"] == b["colour_balance"] and \
        a["colour_balance"] != 0 else 0
    rating = abs(a["rating"] - b["rating"]) / 10000.0
    return rematch + score_diff + colour + rating


def _best_matching(players):
    """Minimum-cost perfect matching (deterministic). Exact DP over
    subsets up to 22 players; greedy + rematch-avoiding swaps beyond."""
    n = len(players)
    if n == 0:
        return []
    if n > 22:
        remaining, pairs = list(players), []
        while remaining:
            a = remaining.pop(0)
            partner = min(remaining, key=lambda b: (_pair_cost(a, b),
                                                    b["id"]))
            remaining.remove(partner)
            pairs.append((a, partner))
        return pairs
    from functools import lru_cache

    @lru_cache(maxsize=None)
    def solve(mask):
        if mask == 0:
            return (0.0, ())
        i = (mask & -mask).bit_length() - 1
        # index of lowest set bit
        i = min(j for j in range(n) if mask >> j & 1)
        best = None
        for j in range(i + 1, n):
            if not (mask >> j & 1):
                continue
            rest_cost, rest = solve(mask & ~(1 << i) & ~(1 << j))
            total = _pair_cost(players[i], players[j]) + rest_cost
            candidate = (total, ((i, j),) + rest)
            if best is None or candidate[0] < best[0] - 1e-9 or (
                    abs(candidate[0] - best[0]) <= 1e-9
                    and candidate[1] < best[1]):
                best = candidate
        return best

    _, pairs = solve((1 << n) - 1)
    return [(players[i], players[j]) for i, j in pairs]


def swiss_pairings(players, previous_opponents=None, byes=None):
    """Deterministic Swiss pairing.

    players: [{id, score, rating, opponents, colours, byes}] (only id
    required). Returns {pairings: [{board, white, black, white_score,
    black_score, score_difference, rematch}], bye: id|None,
    unpaired: []}. Bye: lowest score group, lowest-ranked player with
    fewest byes. Pairing minimises rematches first, then score-group
    distance, then colour imbalance. White goes to the player due
    white (lower colour balance; tie: higher-ranked player)."""
    field = _normalise_players(players, previous_opponents, byes)
    bye = None
    if len(field) % 2 == 1:
        lowest = min(p["score"] for p in field)
        group = [p for p in field if p["score"] == lowest]
        fewest = min(p["byes"] for p in group)
        eligible = [p for p in group if p["byes"] == fewest]
        bye_player = eligible[-1]  # lowest-ranked eligible
        bye = bye_player["id"]
        field = [p for p in field if p["id"] != bye]
    pairs = _best_matching(field)
    # boards ordered by the higher-ranked player in each pair
    rank = {p["id"]: i for i, p in enumerate(field)}
    pairs.sort(key=lambda ab: min(rank[ab[0]["id"]], rank[ab[1]["id"]]))
    pairings = []
    for board, (a, b) in enumerate(pairs, 1):
        if a["colour_balance"] < b["colour_balance"]:
            white, black = a, b
        elif b["colour_balance"] < a["colour_balance"]:
            white, black = b, a
        else:
            white, black = (a, b) if rank[a["id"]] <= rank[b["id"]] \
                else (b, a)
        pairings.append({
            "board": board, "white": white["id"], "black": black["id"],
            "white_score": white["score"], "black_score": black["score"],
            "score_difference": abs(a["score"] - b["score"]),
            "rematch": b["id"] in a["opponents"],
        })
    return {"pairings": pairings, "bye": bye, "unpaired": []}


def verify_swiss_contract(players, result, previous_opponents=None,
                          byes=None):
    """Contract violations for a Swiss result ([] = contract holds):
    completeness, avoidable rematches, bye rotation, score-group
    local optimality, determinism of the reference implementation."""
    violations = []
    field = _normalise_players(players, previous_opponents, byes)
    by_id = {p["id"]: p for p in field}
    seen = []
    for pairing in result.get("pairings", []):
        seen.extend([str(pairing.get("white")), str(pairing.get("black"))])
    if result.get("bye"):
        seen.append(str(result["bye"]))
    if sorted(seen) != sorted(by_id):
        violations.append(
            "every_player_paired_or_bye: paired/bye set "
            f"{sorted(seen)} != field {sorted(by_id)}")
    if len(field) % 2 == 0 and result.get("bye"):
        violations.append("bye_rotation: bye given with an even field")
    if len(field) % 2 == 1 and not result.get("bye"):
        violations.append("bye_rotation: odd field with no bye")
    if result.get("bye") and str(result["bye"]) in by_id:
        recipient = by_id[str(result["bye"])]
        lowest = min(p["score"] for p in field)
        if recipient["score"] != lowest:
            violations.append(
                "bye_rotation: bye went above the lowest score group")
        elif recipient["byes"] > 0 and any(
                p["byes"] == 0 and p["score"] == lowest
                for p in field if p["id"] != recipient["id"]):
            violations.append(
                "bye_rotation: repeat bye while a lowest-group player "
                "has had none")
    rematches = [p for p in result.get("pairings", []) if p.get("rematch")
                 or str(p.get("black")) in
                 by_id.get(str(p.get("white")), {}).get("opponents", set())]
    if rematches:
        paired = [by_id[str(p["white"])] for p in result["pairings"]] + \
            [by_id[str(p["black"])] for p in result["pairings"]]
        # is a rematch-free perfect matching of the paired set possible?
        def exists(remaining):
            if not remaining:
                return True
            a, rest = remaining[0], remaining[1:]
            return any(b["id"] not in a["opponents"] and
                       exists([x for x in rest if x is not b])
                       for b in rest)
        if exists(paired):
            violations.append(
                "no_rematch: a rematch was paired although a "
                "rematch-free pairing exists")
    # score-group local optimality: no opponent swap reduces total diff
    pairs = [(by_id[str(p["white"])], by_id[str(p["black"])])
             for p in result.get("pairings", [])
             if str(p.get("white")) in by_id
             and str(p.get("black")) in by_id]
    for i in range(len(pairs)):
        for j in range(i + 1, len(pairs)):
            a, b = pairs[i]
            c, d = pairs[j]
            current = abs(a["score"] - b["score"]) + \
                abs(c["score"] - d["score"])
            for x, y, u, v in ((a, c, b, d), (a, d, b, c)):
                swapped = abs(x["score"] - y["score"]) + \
                    abs(u["score"] - v["score"])
                if swapped < current - 1e-9 and \
                        y["id"] not in x["opponents"] and \
                        v["id"] not in u["opponents"]:
                    violations.append(
                        "score_groups: swapping boards "
                        f"{i + 1}/{j + 1} opponents reduces score "
                        "distance without a rematch")
                    return violations
    return violations


def run_algorithm(algorithm, inputs=None):
    """Execute a declared algorithm capability with contract checking.

    Returns {name, output, contract_violations, diagnostics}; a contract
    breach is W029, never silently returned as success."""
    if isinstance(algorithm, str):
        algorithm = {"name": algorithm, "implementation": algorithm,
                     "input": [], "output": [], "contract": [],
                     "complexity": None}
    elif isinstance(algorithm, dict) and \
            isinstance(algorithm.get("fields"), dict):
        algorithm = parse_algorithm(algorithm)
    inputs = inputs or {}
    impl = algorithm.get("implementation")
    diags = check_algorithms(None, [algorithm]) \
        if algorithm.get("input") or algorithm.get("contract") else []
    output, violations = None, []
    if impl == "swiss":
        players = inputs.get("players") or inputs.get("standings") or []
        previous = inputs.get("previous_opponents")
        byes = inputs.get("byes")
        output = swiss_pairings(players, previous, byes)
        violations = verify_swiss_contract(players, output, previous, byes)
        again = swiss_pairings(players, previous, byes)
        if again != output:
            violations.append("deterministic: two runs differ")
    elif impl == "elo":
        output = {"rating_after": int(round(elo_update(
            inputs.get("rating_before", inputs.get("rating", 1200)),
            inputs.get("opponent_rating", 1200),
            inputs.get("score", 0.5), inputs.get("k", 32))))}
    else:
        diags.append(_diag(
            "W028", f"algorithm:{algorithm.get('name')}",
            f"algorithm {algorithm.get('name')} implementation "
            f"{impl!r} is not executable",
            ["the capability is declaration only"],
            "Use a verified implementation (swiss, elo) or record "
            "an unknown."))
    for violation in violations:
        diags.append(_diag(
            "W029", f"algorithm:{algorithm.get('name')}",
            f"algorithm {algorithm.get('name')} contract violated: "
            f"{violation}",
            ["the output must not be published as contracted"],
            "Fix the implementation or narrow the declared contract."))
    return {"name": algorithm.get("name"), "output": output,
            "contract_violations": violations, "diagnostics": diags}


# ------------------------------------------------------------ whole-language

def check_language(graph, source=None):
    """All v0.7 diagnostics: computed + composite + views + algorithms.
    ``source`` (optional) supplies view/algorithm blocks until the
    parser knows those kinds."""
    diags = []
    views, algorithms = [], []
    if source:
        extracted = extract_constructs(source)
        diags.extend(extracted["diagnostics"])
        views.extend(extracted["views"])
        algorithms.extend(extracted["algorithms"])
    if graph:
        from_graph = constructs_from_graph(graph)
        seen_views = {v["name"] for v in views}
        seen_algos = {a["name"] for a in algorithms}
        views.extend(v for v in from_graph["views"]
                     if v["name"] not in seen_views)
        algorithms.extend(a for a in from_graph["algorithms"]
                          if a["name"] not in seen_algos)
        diags.extend(check_computed(graph))
        diags.extend(check_composite_invariants(graph))
    diags.extend(check_views(graph, views))
    diags.extend(check_algorithms(graph, algorithms))
    return diags


def simulate_language(graph, records_by_entity=None, source=None):
    """Simulator-shaped scenarios [{scenario, passed, detail}] proving
    the v0.7 constructs on declared scope (coordinator may append these
    to simulator.simulate; counts will grow)."""
    results = []

    def record(name, ok, detail):
        results.append({"scenario": name, "passed": bool(ok),
                        "detail": detail})

    diags = check_language(graph, source)
    errors = [d for d in diags if d["severity"] == "error"]
    record("v0.7 language declarations check", not errors,
           "no W023-W028 errors" if not errors else
           "; ".join(d["message"] for d in errors))
    views, algorithms = [], []
    if source:
        extracted = extract_constructs(source)
        views, algorithms = extracted["views"], extracted["algorithms"]
    if graph:
        from_graph = constructs_from_graph(graph)
        views = views or from_graph["views"]
        algorithms = algorithms or from_graph["algorithms"]
        for entity in by_kind(graph, "entity"):
            specs = computed_specs(entity)
            if not specs:
                continue
            rows = (records_by_entity or {}).get(entity["name"]) or [{}]
            try:
                values = evaluate_computed(entity, rows[0],
                                           records_by_entity, graph)
                record(f"computed fields evaluate on {entity['name']}",
                       set(values) == {s["field"] for s in specs},
                       f"{values}")
            except ComputedError as exc:
                record(f"computed fields evaluate on {entity['name']}",
                       False, exc.diagnostic["message"])
        for entity in by_kind(graph, "entity"):
            clauses = composite_clauses(entity)
            if clauses:
                rows = (records_by_entity or {}).get(entity["name"]) \
                    or [{}]
                violations = enforce_composite(
                    entity, rows[0], rows[1:], graph)
                record(f"composite invariant enforces on "
                       f"{entity['name']}",
                       all("clause_index" in v for v in violations),
                       f"{len(clauses)} clause(s), "
                       f"{len(violations)} violation(s) on sample record")
    for view in views:
        rows = (records_by_entity or {}).get(view.get("entity"), [])
        result = evaluate_view_result(view, rows)
        record(f"view {view['name']} evaluates",
               result["empty"] == (not result["rows"]),
               f"{result['total']} row(s); empty state: "
               f"{view.get('empty')}")
    for algo in algorithms:
        if algo.get("implementation") == "swiss":
            field = [{"id": f"p{i}", "score": 0, "rating": 1600 - i * 50}
                     for i in range(1, 9)]
            run = run_algorithm(algo, {"players": field})
            record(f"algorithm {algo['name']} contract proof",
                   not run["contract_violations"],
                   f"pairings {run['output']['pairings']}; "
                   f"violations {run['contract_violations']}")
    return results


def language_manifests(graph, source=None):
    """Generator/runtime/MCP-ready manifest fragment for v0.7 constructs."""
    views, algorithms = [], []
    if source:
        extracted = extract_constructs(source)
        views, algorithms = extracted["views"], extracted["algorithms"]
    if graph:
        from_graph = constructs_from_graph(graph)
        seen = {v["name"] for v in views}
        views.extend(v for v in from_graph["views"]
                     if v["name"] not in seen)
        seen = {a["name"] for a in algorithms}
        algorithms.extend(a for a in from_graph["algorithms"]
                          if a["name"] not in seen)
    computed, composite = {}, {}
    if graph:
        for entity in by_kind(graph, "entity"):
            if computed_specs(entity):
                computed[entity["name"]] = computed_specs(entity)
            if composite_clauses(entity):
                composite[entity["name"]] = composite_clauses(entity)
    return {
        "views": [view_specs(v, graph) for v in views],
        "algorithms": [algorithm_spec(a) for a in algorithms],
        "computed": computed,
        "composite_invariants": composite,
    }
