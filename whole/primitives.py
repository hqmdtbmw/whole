"""Whole v0.8 language depth 2, lane 1: executable primitives.

This module is deliberately standalone (stdlib only, no network, no
``eval``) so the coordinator can wire it into checker / runtime /
generator / simulator / CLI without this lane touching those files.

Canonical syntax proposed for v0.8
----------------------------------
Conditional effects and guards::

    operation EnterTournament {
      input: [member: Member, fee_paid: Money, fee_due: Money]
      guard: "fee_paid >= fee_due"
      guard: "member.status = active"
      effect: "create Entry with status entered; increment Tournament.entered_count by 1 where tournament_code = tournament_code when entered_count < capacity; append member to Tournament.waitlist unless entered_count < capacity"
      failure: "TournamentFull: offer the waitlist"
    }

  - ``when <expr>`` suffix: clause applies only if the expression is true.
  - ``unless <expr>`` suffix: clause applies only if it is false.
  - Canonical order is ``<clause> [where ...] [when|unless <expr>]``
    (``where`` keeps its v0.4 targeting meaning from ``whole.depth``).
    The reversed ``when ... where ...`` order is also accepted.
  - ``guard:`` is a repeated operation field; every guard must hold or
    the operation is refused *before* any clause runs, with a structured
    refusal (see :func:`check_guards`).

  Expression grammar (safe, hand-written recursive descent, no eval)::

      expr       := or_expr
      or_expr    := and_expr ("or" and_expr)*
      and_expr   := not_expr ("and" not_expr)*
      not_expr   := "not" not_expr | comparison
      comparison := additive (("="|"=="|"!="|"<"|"<="|">"|">=") additive
                              | ("in"|"not in") "[" expr ("," expr)* "]")?
      additive   := term (("+"|"-") term)*
      term       := factor (("*"|"/"|"//"|"%") factor)*
      factor     := "-" factor | "(" expr ")" | literal | reference
      reference  := NAME ("." NAME)*        # input.x, record.field, x
      literal    := number | 'string' | "string" | true | false | null

  References resolve against a context dict: dotted paths walk nested
  dicts (``input.fee_paid``, ``member.status``); a bare name first looks
  in the context, then in ``context["input"]`` / ``context["record"]`` /
  ``context["fields"]`` if present. An unknown *bare* name in literal
  position (right of ``=``, inside an ``in`` list) is the literal token
  itself, matching v0.4 ``where status = confirmed``; anywhere else an
  unknown name is an error unless ``strict=False`` is relaxed further.
  Pass ``strict=True`` to make even literal-position bare names errors
  (quoted strings are then the only string literals). Numeric strings
  compare numerically against numbers; booleans never equal numbers.
  Division/modulo by zero is a structured error, never a crash.

Enum type::

    fields: [section: Enum[junior, senior, open], result: Enum[win, draw, loss] optional]

  :func:`parse_typed_field_spec` reads one such item standalone.
  Exhaustive handling (e.g. a journey/logic node listing a branch per
  case) is checked by :func:`check_enum_exhaustive`.

DateTime::

    fields: [starts_at: DateTime, date_of_birth: Date]

  ISO 8601 values; naive values are treated as UTC so comparisons are
  total. Durations: ``"14d"``, ``"2d 3h 30m"``, ``"14 days"``,
  ISO-8601 ``"P14D"`` / ``"PT2H30M"``, dicts, timedeltas, or kwargs.

Recurring schedules::

    recurrence: "weekly:Mon,Wed"        # also daily, monthly:15,
    recurrence: "monthly:last"          # every:2w / every:3d / every:1m
    exceptions: [2026-12-25, 2027-01-01]

File / attachment::

    fields: [scoresheet: File]
    # policy: max_size_bytes, allowed_mime_types / allowed_extensions

  :class:`LocalFileStore` is content-addressed by sha256 under a given
  directory: ``<root>/<sha[:2]>/<sha><ext>`` plus a ``<sha>.json``
  metadata sidecar. Names are sanitised; traversal is refused.

Diagnostics (suggested, coordinator to register in checker.py)
--------------------------------------------------------------
W031 conditional effect / guard malformed, unknown reference, or a
     guard that cannot be evaluated.
W032 enum declaration invalid, value not in enum, or non-exhaustive /
     unknown-case handling.
W033 DateTime / duration value invalid.
W034 recurrence spec invalid or expansion exceeds its cap.
W035 file metadata violates policy or storage path is unsafe.
(W036 notifications and W037 realtime live in their own modules.)
All diagnostics mirror the checker shape
``{code, severity, node, line, message, impact, repair}``.

Integration points for the coordinator (exact)
----------------------------------------------
- parser.py: list values must split on *top-level* commas only
  (respecting ``[]``, ``<>`` and quotes) or ``Enum[a, b]`` inside
  ``fields: [...]`` is torn apart; ``guard:`` already parses as a
  repeated key collecting a list; add ``File`` / ``Enum[...]`` /
  ``Recurrence`` handling via typed.py (canonical_type /
  validate_value delegating to parse_enum_spec / validate_enum_value /
  validate_file_metadata). Until then these helpers are standalone.
- checker.py ``check()``: register W031-W035; per operation call
  ``validate_conditional_effects(effect, known_names=inputs+fields)``
  and ``validate_guards(operation, known_names=...)``; per entity call
  ``parse_typed_field_spec`` on raw field items for Enum/File fields
  and ``check_enum_exhaustive`` wherever cases are handled.
- runtime.py / simulator.py: before executing an operation call
  ``check_guards(operation, context)`` and refuse with its structured
  refusal (HTTP 422-shaped); then execute only
  ``select_applicable_clauses(effect, context)`` (each returned clause
  still carries ``where_conditions`` for depth.select_target). File
  uploads go through ``LocalFileStore.put`` (policy from the graph);
  DateTime inputs validate via ``validate_datetime``; recurring
  entities expand via ``expand_recurrence`` with an explicit cap.
- generator.py: Enum fields render as a Whole select of exactly the
  declared values; DateTime/File use the native_override pickers;
  guards render as the operation's refusal message source, never as
  client-only validation (runtime re-checks).

Honest limits: expressions have no function calls, no date arithmetic
inside guards (precompute into context), and no string concatenation;
recurrence has no timezone/DST or nth-weekday-of-month form; file
mime detection trusts the declared mime/extension (no content
sniffing); the local store is single-process (atomic rename, no lock).
"""
import calendar
import hashlib
import json
import mimetypes
import os
import re
import tempfile
from datetime import date, datetime, timedelta, timezone

__all__ = [
    "DIAGNOSTIC_CODES", "PrimitiveError",
    # expressions / conditional effects / guards
    "parse_expression", "evaluate_expression", "expression_references",
    "validate_expression", "parse_conditional_effects",
    "validate_conditional_effects", "select_applicable_clauses",
    "evaluate_conditional_effects", "parse_guards", "validate_guards",
    "check_guards", "evaluate_guard",
    # enum
    "parse_enum_spec", "parse_typed_field_spec", "validate_enum_value",
    "validate_enum", "check_enum_exhaustive", "enum_exhaustiveness",
    # datetime
    "parse_datetime", "parse_date", "validate_datetime", "format_datetime",
    "parse_duration", "add_duration", "subtract_duration",
    "duration_between", "days_between", "age_on", "compare_datetime",
    # recurrence
    "parse_recurrence", "expand_recurrence", "expand_recurrence_result",
    "validate_recurrence",
    # files
    "safe_filename", "validate_file_metadata", "LocalFileStore",
    "store_file", "retrieve_file_metadata",
]

DIAGNOSTIC_CODES = {
    "W031": "conditional effect / guard malformed or unevaluable",
    "W032": "enum invalid, value not in enum, or handling not exhaustive",
    "W033": "DateTime / duration value invalid",
    "W034": "recurrence spec invalid or expansion over cap",
    "W035": "file metadata violates policy or unsafe storage path",
}


def _diag(code, message, impact, repair, node=None, severity="error"):
    if isinstance(node, dict):
        node_id, line = node.get("id"), node.get("line")
    else:
        node_id, line = node, None
    return {"code": code, "severity": severity, "node": node_id,
            "line": line, "message": message,
            "impact": list(impact), "repair": repair}


class PrimitiveError(ValueError):
    """Structured failure carrying a checker-shaped diagnostic."""

    def __init__(self, diagnostic):
        self.diagnostic = diagnostic
        super().__init__(diagnostic["message"])


def _err(code, message, impact, repair, node=None):
    return PrimitiveError(_diag(code, message, impact, repair, node))


# ============================================================ expressions

_TOKEN_RE = re.compile(r"""
    \s*(?:
      (?P<string>"[^"]*"|'[^']*')
    | (?P<number>\d+(?:\.\d+)?)
    | (?P<op>==|!=|>=|<=|=|>|<|\+|-|\*|//|/|%|\(|\)|\[|\]|,)
    | (?P<ident>[A-Za-z_][\w]*(?:\.[A-Za-z_][\w]*)*)
    )""", re.X)
_KEYWORDS = {"and", "or", "not", "in", "true", "false", "null", "none"}


def _tokenise(text, code="W031"):
    tokens, pos = [], 0
    text = str(text)
    while pos < len(text):
        if text[pos].isspace():
            pos += 1
            continue
        m = _TOKEN_RE.match(text, pos)
        if not m or m.end() == pos:
            raise _err(code, f"cannot read expression near {text[pos:]!r}",
                       ["the guard/condition cannot be evaluated"],
                       "Use comparisons, and/or/not, arithmetic, field "
                       "or input references and literals only.")
        pos = m.end()
        kind = m.lastgroup
        tokens.append((kind, m.group(kind)))
    tokens.append(("end", ""))
    return tokens


class _ExprParser:
    """Recursive descent -> JSON-serialisable AST dicts. No eval."""

    def __init__(self, tokens, source):
        self.tokens, self.pos, self.source = tokens, 0, source

    def peek(self):
        return self.tokens[self.pos]

    def next(self):
        tok = self.tokens[self.pos]
        self.pos += 1
        return tok

    def fail(self, what):
        raise _err("W031",
                   f"expression {self.source!r}: expected {what}, "
                   f"got {self.peek()[1]!r}",
                   ["the guard/condition cannot be evaluated"],
                   "Write e.g. \"fee_paid >= fee_due and status = active\".")

    def at_keyword(self, word):
        kind, value = self.peek()
        return kind == "ident" and value.lower() == word

    def parse(self):
        node = self.parse_or()
        if self.peek()[0] != "end":
            self.fail("end of expression")
        return node

    def parse_or(self):
        node = self.parse_and()
        while self.at_keyword("or"):
            self.next()
            node = {"kind": "or", "left": node, "right": self.parse_and()}
        return node

    def parse_and(self):
        node = self.parse_not()
        while self.at_keyword("and"):
            self.next()
            node = {"kind": "and", "left": node, "right": self.parse_not()}
        return node

    def parse_not(self):
        if self.at_keyword("not"):
            # 'not in' is handled in comparison, not here: a leading
            # 'not' before a comparison operand is boolean negation.
            self.next()
            return {"kind": "not", "operand": self.parse_not()}
        return self.parse_comparison()

    def parse_comparison(self):
        left = self.parse_additive()
        kind, value = self.peek()
        if kind == "op" and value in ("=", "==", "!=", "<", "<=", ">", ">="):
            self.next()
            return {"kind": "compare", "op": "==" if value == "=" else value,
                    "left": left, "right": self.parse_additive()}
        negated = False
        if self.at_keyword("not"):
            save = self.pos
            self.next()
            if self.at_keyword("in"):
                negated = True
            else:
                self.pos = save
        if negated or self.at_keyword("in"):
            self.next()  # consume 'in'
            if self.peek() != ("op", "["):
                self.fail("'[' after 'in'")
            self.next()
            items = []
            if self.peek() != ("op", "]"):
                items.append(self.parse_additive())
                while self.peek() == ("op", ","):
                    self.next()
                    items.append(self.parse_additive())
            if self.peek() != ("op", "]"):
                self.fail("']'")
            self.next()
            return {"kind": "in", "negated": negated,
                    "left": left, "items": items}
        return left

    def parse_additive(self):
        node = self.parse_term()
        while self.peek()[0] == "op" and self.peek()[1] in ("+", "-"):
            op = self.next()[1]
            node = {"kind": "arith", "op": op,
                    "left": node, "right": self.parse_term()}
        return node

    def parse_term(self):
        node = self.parse_factor()
        while self.peek()[0] == "op" and \
                self.peek()[1] in ("*", "/", "//", "%"):
            op = self.next()[1]
            node = {"kind": "arith", "op": op,
                    "left": node, "right": self.parse_factor()}
        return node

    def parse_factor(self):
        kind, value = self.next()
        if (kind, value) == ("op", "-"):
            return {"kind": "neg", "operand": self.parse_factor()}
        if (kind, value) == ("op", "+"):
            return self.parse_factor()
        if (kind, value) == ("op", "("):
            node = self.parse_or()
            if self.peek() != ("op", ")"):
                self.fail("')'")
            self.next()
            return node
        if kind == "number":
            num = float(value)
            return {"kind": "literal",
                    "value": int(num) if num.is_integer() else num}
        if kind == "string":
            return {"kind": "literal", "value": value[1:-1]}
        if kind == "ident":
            low = value.lower()
            if low in ("true", "false"):
                return {"kind": "literal", "value": low == "true"}
            if low in ("null", "none"):
                return {"kind": "literal", "value": None}
            if low in _KEYWORDS:
                self.pos -= 1
                self.fail("a value")
            return {"kind": "ref", "name": value}
        self.pos -= 1
        self.fail("a value")


def parse_expression(text):
    """Expression text -> AST dict. Raises PrimitiveError (W031)."""
    if text is None or not str(text).strip():
        raise _err("W031", "empty expression",
                   ["the guard/condition cannot be evaluated"],
                   "Write e.g. \"quantity > 0\".")
    return _ExprParser(_tokenise(text), str(text)).parse()


def expression_references(ast_or_text):
    """Reference names used by an expression, in first-use order."""
    ast = parse_expression(ast_or_text) \
        if isinstance(ast_or_text, str) else ast_or_text
    refs = []

    def walk(node):
        if not isinstance(node, dict):
            return
        if node.get("kind") == "ref" and node["name"] not in refs:
            refs.append(node["name"])
        for value in node.values():
            if isinstance(value, dict):
                walk(value)
            elif isinstance(value, list):
                for item in value:
                    walk(item)

    walk(ast)
    return refs


_MISSING = object()


def _lookup(name, context):
    if not isinstance(context, dict):
        return _MISSING
    parts = name.split(".")
    if parts[0] in context:
        value = context[parts[0]]
        for part in parts[1:]:
            if isinstance(value, dict) and part in value:
                value = value[part]
            else:
                return _MISSING
        return value
    if len(parts) == 1:
        for scope in ("input", "inputs", "record", "fields", "entity"):
            inner = context.get(scope)
            if isinstance(inner, dict) and parts[0] in inner:
                return inner[parts[0]]
    return _MISSING


def _as_number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip().replace(",", ""))
        except ValueError:
            return None
    return None


def _values_equal(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    na, nb = _as_number(a), _as_number(b)
    if na is not None and nb is not None:
        return na == nb
    if a is None or b is None:
        return a is b
    return str(a) == str(b)


def _truthy(value):
    if isinstance(value, str):
        return value.strip().lower() in ("true", "yes", "1")
    return bool(value)


def _eval(node, context, strict, literal_position=False):
    kind = node["kind"]
    if kind == "literal":
        return node["value"]
    if kind == "ref":
        value = _lookup(node["name"], context)
        if value is _MISSING:
            if literal_position and not strict and "." not in node["name"]:
                return node["name"]  # status = confirmed
            raise _err("W031",
                       f"unknown reference {node['name']!r} in expression",
                       ["the guard/condition reads a value that does "
                        "not exist"],
                       f"Declare {node['name'].split('.')[0]!r} as an "
                       "input/field, quote it if it is a literal, or "
                       "fix the name.")
        return value
    if kind == "not":
        return not _truthy(_eval(node["operand"], context, strict))
    if kind == "and":
        return _truthy(_eval(node["left"], context, strict)) and \
            _truthy(_eval(node["right"], context, strict))
    if kind == "or":
        return _truthy(_eval(node["left"], context, strict)) or \
            _truthy(_eval(node["right"], context, strict))
    if kind == "neg":
        num = _as_number(_eval(node["operand"], context, strict))
        if num is None:
            raise _err("W031", "cannot negate a non-number in expression",
                       ["the guard/condition cannot be evaluated"],
                       "Negate a numeric field or literal.")
        return -num
    if kind == "arith":
        left = _as_number(_eval(node["left"], context, strict))
        right = _as_number(_eval(node["right"], context, strict))
        if left is None or right is None:
            raise _err("W031",
                       f"arithmetic {node['op']!r} needs numbers, got "
                       f"{left!r} and {right!r}",
                       ["the guard/condition cannot be evaluated"],
                       "Use numeric fields/inputs in arithmetic.")
        if node["op"] in ("/", "//", "%") and right == 0:
            raise _err("W031", "division by zero in expression",
                       ["the guard/condition cannot be evaluated"],
                       "Guard the divisor, e.g. \"capacity > 0 and "
                       "entered / capacity < 1\".")
        result = {"+": left + right, "-": left - right,
                  "*": left * right, "/": left / right,
                  "//": left // right, "%": left % right}[node["op"]]
        return int(result) if float(result).is_integer() else result
    if kind == "compare":
        left = _eval(node["left"], context, strict)
        right = _eval(node["right"], context, strict, literal_position=True)
        if node["op"] == "==":
            return _values_equal(left, right)
        if node["op"] == "!=":
            return not _values_equal(left, right)
        na, nb = _as_number(left), _as_number(right)
        if na is not None and nb is not None:
            a, b = na, nb
        elif isinstance(left, str) and isinstance(right, str):
            a, b = left, right  # ISO dates/times order lexicographically
        else:
            raise _err("W031",
                       f"cannot order-compare {left!r} {node['op']} "
                       f"{right!r}",
                       ["the guard/condition cannot be evaluated"],
                       "Compare numbers, or ISO date/time strings.")
        return {"<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[node["op"]]
    if kind == "in":
        left = _eval(node["left"], context, strict)
        found = any(_values_equal(
            left, _eval(item, context, strict, literal_position=True))
            for item in node["items"])
        return not found if node["negated"] else found
    raise _err("W031", f"unsupported expression node {kind!r}",
               ["the guard/condition cannot be evaluated"],
               "Use comparisons, and/or/not and arithmetic only.")


def evaluate_expression(text_or_ast, context=None, strict=False):
    """Evaluate an expression against a context dict. No eval, ever.

    Raises PrimitiveError (W031) on malformed input, unknown reference,
    type misuse or division by zero."""
    ast = parse_expression(text_or_ast) \
        if isinstance(text_or_ast, str) else text_or_ast
    return _eval(ast, context or {}, strict)


def validate_expression(text, known_names=None, node=None):
    """W031 diagnostics for an expression (checker use). ``known_names``
    (inputs + fields) enables unknown-reference checks; bare names in
    literal position are exempt, matching evaluation."""
    try:
        ast = parse_expression(text)
    except PrimitiveError as exc:
        diag = dict(exc.diagnostic)
        if node is not None:
            diag["node"] = node.get("id") if isinstance(node, dict) else node
            diag["line"] = node.get("line") if isinstance(node, dict) else None
        return [diag]
    if known_names is None:
        return []
    known = {str(k) for k in known_names}
    diags = []

    def walk(node_, literal_position=False):
        if not isinstance(node_, dict):
            return
        if node_.get("kind") == "ref":
            root = node_["name"].split(".")[0]
            if root not in known and not (
                    literal_position and "." not in node_["name"]):
                diags.append(_diag(
                    "W031",
                    f"expression {text!r} references unknown {root!r}",
                    ["the guard/condition reads a value that does not exist"],
                    f"Declare {root!r} as an input/field, quote it if "
                    "it is a literal, or fix the name.", node=node))
            return
        if node_.get("kind") == "compare":
            walk(node_["left"])
            walk(node_["right"], literal_position=True)
            return
        if node_.get("kind") == "in":
            walk(node_["left"])
            for item in node_["items"]:
                walk(item, literal_position=True)
            return
        for value in node_.values():
            if isinstance(value, dict):
                walk(value)
            elif isinstance(value, list):
                for item in value:
                    walk(item)

    walk(ast)
    return diags


# ------------------------------------------- conditional effects / guards

def _split_top_level(text, separator=";"):
    parts, depth, quote, current = [], 0, None, ""
    for ch in str(text):
        if quote:
            current += ch
            if ch == quote:
                quote = None
            continue
        if ch in "\"'":
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        if ch == separator and depth == 0 and not quote:
            parts.append(current)
            current = ""
        else:
            current += ch
    if current.strip():
        parts.append(current)
    return [p.strip() for p in parts if p.strip()]


_COND_RE = re.compile(r"\b(when|unless)\b\s+(.+)$", re.I | re.S)
_WHERE_SPLIT_RE = re.compile(r"\bwhere\b\s+(.+)$", re.I | re.S)


def _split_condition(clause):
    """(head, kind|None, expr|None). Handles where before or after the
    condition; the returned head keeps any where clause."""
    text = clause.strip()
    # Find the last top-level when/unless outside quotes.
    match = None
    for m in re.finditer(r"\b(when|unless)\b", text, re.I):
        before = text[:m.start()]
        if before.count('"') % 2 == 0 and before.count("'") % 2 == 0:
            match = m
    if match is None:
        return text, None, None
    head = text[:match.start()].strip().rstrip(",").strip()
    kind = match.group(1).lower()
    expr = text[match.end():].strip()
    # Reversed order: "clause when expr where field = value"
    wm = _WHERE_SPLIT_RE.search(expr)
    if wm and not _WHERE_SPLIT_RE.search(head):
        head = f"{head} where {wm.group(1).strip()}"
        expr = expr[:wm.start()].strip()
    return head, kind, expr


def parse_conditional_effects(effect, entity_names=()):
    """Effect text -> clause dicts with conditions attached.

    Each clause: the typed.parse_effects fields (verb/entity/field/
    expr/to_state/initial_status, when recognisable) plus ``raw``,
    ``clause`` (head incl. any where), ``base_clause`` (head without
    where/condition), ``where_conditions`` [(field, value), ...] via
    whole.depth when importable, ``condition_kind`` when|unless|None,
    ``condition`` expression text|None and ``condition_ast``.
    Unrecognised prose clauses are kept with verb None (legacy effects
    stay audited events) so nothing is silently dropped. A malformed
    condition raises PrimitiveError (W031) -- a condition must never be
    silently dropped either."""
    try:
        from . import depth as _depth
        from . import typed as _typed
    except Exception:  # pragma: no cover - standalone fallback
        _depth = _typed = None
    clauses = []
    for raw in _split_top_level(effect or ""):
        head, kind, expr = _split_condition(raw)
        where_conditions, base = [], head
        if _depth is not None:
            try:
                base, where_conditions = _depth.strip_where(head)
            except ValueError as exc:
                raise _err("W031", f"effect clause {raw!r}: {exc}",
                           ["the clause target cannot be resolved"],
                           "Write where as 'field = value' conditions "
                           "joined with 'and'.")
        parsed = {}
        if _typed is not None:
            found = _typed.parse_effects(base, entity_names)
            if found:
                parsed = found[0]
        clause = {"verb": None, "entity": None, "field": None,
                  "expr": None, "to_state": None, "initial_status": None}
        clause.update(parsed)
        clause.update({
            "raw": raw, "clause": head, "base_clause": base,
            "where_conditions": [list(c) for c in where_conditions],
            "condition_kind": kind, "condition": expr,
            "condition_ast": parse_expression(expr) if expr else None,
        })
        clauses.append(clause)
    return clauses


def validate_conditional_effects(effect, known_names=None,
                                 entity_names=(), node=None):
    """W031 diagnostics for every condition in an effect string."""
    try:
        clauses = parse_conditional_effects(effect, entity_names)
    except PrimitiveError as exc:
        diag = dict(exc.diagnostic)
        if node is not None:
            diag["node"] = node.get("id") if isinstance(node, dict) else node
            diag["line"] = node.get("line") if isinstance(node, dict) else None
        return [diag]
    diags = []
    for clause in clauses:
        if clause["condition"]:
            diags.extend(validate_expression(
                clause["condition"], known_names, node=node))
    return diags


def evaluate_conditional_effects(effect_or_clauses, context=None,
                                 entity_names=(), strict=False):
    """{applicable, skipped, diagnostics}: clauses whose condition
    holds (or that have none), clauses skipped by their condition, and
    W031 diagnostics for conditions that could not be evaluated (such
    clauses are skipped, never applied on a guess)."""
    clauses = parse_conditional_effects(effect_or_clauses, entity_names) \
        if isinstance(effect_or_clauses, (str, type(None))) \
        else list(effect_or_clauses)
    applicable, skipped, diags = [], [], []
    for clause in clauses:
        if not clause.get("condition"):
            applicable.append(clause)
            continue
        try:
            holds = _truthy(evaluate_expression(
                clause["condition_ast"] or clause["condition"],
                context, strict=strict))
        except PrimitiveError as exc:
            diags.append(exc.diagnostic)
            skipped.append(clause)
            continue
        if holds == (clause["condition_kind"] == "when"):
            applicable.append(clause)
        else:
            skipped.append(clause)
    return {"applicable": applicable, "skipped": skipped,
            "diagnostics": diags}


def select_applicable_clauses(effect_or_clauses, context=None,
                              entity_names=(), strict=False):
    """Only the clauses that apply under ``context`` (see
    evaluate_conditional_effects for skipped/diagnostics detail)."""
    return evaluate_conditional_effects(
        effect_or_clauses, context, entity_names, strict)["applicable"]


def parse_guards(operation_or_text):
    """Operation node (or guard text / list) -> [{expression, ast, raw}].

    Reads repeated ``guard:`` fields (parser collects them into a list);
    ``guards:`` is accepted as an alias. Malformed guard text raises
    PrimitiveError (W031)."""
    if isinstance(operation_or_text, dict) and \
            "fields" in operation_or_text:
        fields = operation_or_text["fields"]
        raw = fields.get("guard", fields.get("guards"))
    else:
        raw = operation_or_text
    if raw is None:
        return []
    items = raw if isinstance(raw, list) else [raw]
    guards = []
    for item in items:
        text = str(item).strip()
        if not text:
            continue
        guards.append({"expression": text, "raw": item,
                       "ast": parse_expression(text)})
    return guards


def validate_guards(operation_or_text, known_names=None, node=None):
    """W031 diagnostics for an operation's guards (checker use)."""
    if node is None and isinstance(operation_or_text, dict):
        node = operation_or_text
    try:
        guards = parse_guards(operation_or_text)
    except PrimitiveError as exc:
        diag = dict(exc.diagnostic)
        if node is not None:
            diag["node"] = node.get("id") if isinstance(node, dict) else node
            diag["line"] = node.get("line") if isinstance(node, dict) else None
        return [diag]
    diags = []
    for guard in guards:
        diags.extend(validate_expression(
            guard["expression"], known_names, node=node))
    return diags


def check_guards(operation_or_text, context=None, strict=False,
                 failure=None):
    """Evaluate every guard; first failure is a structured refusal.

    Returns {ok, guards: [{expression, holds}], refusal: None |
    {kind: guard_refusal|guard_error, code: W031, guard, message,
    impact, repair, failure}}. ``failure`` may carry the operation's
    declared failure text so runtime/simulator can surface it verbatim.
    A guard that cannot be evaluated refuses too -- never guess."""
    if failure is None and isinstance(operation_or_text, dict):
        failure = operation_or_text.get("fields", {}).get("failure")
    try:
        guards = parse_guards(operation_or_text)
    except PrimitiveError as exc:
        return {"ok": False, "guards": [], "refusal": {
            "kind": "guard_error", "code": "W031", "guard": None,
            "message": exc.diagnostic["message"],
            "impact": exc.diagnostic["impact"],
            "repair": exc.diagnostic["repair"], "failure": failure}}
    results = []
    for guard in guards:
        try:
            holds = _truthy(evaluate_expression(
                guard["ast"], context, strict=strict))
        except PrimitiveError as exc:
            results.append({"expression": guard["expression"],
                            "holds": False})
            return {"ok": False, "guards": results, "refusal": {
                "kind": "guard_error", "code": "W031",
                "guard": guard["expression"],
                "message": exc.diagnostic["message"],
                "impact": exc.diagnostic["impact"],
                "repair": exc.diagnostic["repair"], "failure": failure}}
        results.append({"expression": guard["expression"], "holds": holds})
        if not holds:
            return {"ok": False, "guards": results, "refusal": {
                "kind": "guard_refusal", "code": "W031",
                "guard": guard["expression"],
                "message": f"guard refused: {guard['expression']}",
                "impact": ["the operation changes nothing"],
                "repair": "Satisfy the guard, or declare the refusal "
                          "path in the operation failure field.",
                "failure": failure}}
    return {"ok": True, "guards": results, "refusal": None}


# Alias: singular spelling some callers reach for first.
def evaluate_guard(operation_or_text, context=None, strict=False,
                   failure=None):
    return check_guards(operation_or_text, context, strict, failure)


# ==================================================================== enum

_ENUM_RE = re.compile(r"^Enum\s*\[\s*(.*?)\s*\]$", re.I | re.S)
_ENUM_VALUE_RE = re.compile(r"^[A-Za-z_][\w\-]*$")


def parse_enum_spec(type_text):
    """'Enum[a, b, c]' -> {type: 'Enum', values: [...], raw} or None if
    the text is not an Enum type at all. A malformed Enum (empty,
    duplicate or invalid values) raises PrimitiveError (W032)."""
    text = str(type_text or "").strip()
    m = _ENUM_RE.match(text)
    if not m:
        if re.match(r"^Enum\b", text, re.I):
            raise _err("W032", f"malformed enum type {text!r}",
                       ["no value set can be generated or validated"],
                       "Write Enum[value, value, ...] with at least "
                       "one value.")
        return None
    values = [v.strip().strip("\"'") for v in m.group(1).split(",")
              if v.strip()]
    if not values:
        raise _err("W032", f"enum type {text!r} declares no values",
                   ["no value can ever validate"],
                   "Declare at least one value: Enum[active].")
    seen = set()
    for value in values:
        if not _ENUM_VALUE_RE.match(value):
            raise _err("W032",
                       f"enum value {value!r} in {text!r} is not a "
                       "plain token",
                       ["the value cannot round-trip through forms, "
                        "storage and URLs"],
                       "Use snake_case tokens, e.g. Enum[checked_in].")
        if value in seen:
            raise _err("W032",
                       f"enum type {text!r} declares {value!r} twice",
                       ["the duplicate case is dead scope"],
                       f"Remove the duplicate {value!r}.")
        seen.add(value)
    return {"type": "Enum", "values": values, "raw": text}


_FIELD_SPEC_RE = re.compile(
    r"^([A-Za-z_][\w]*)\s*(\?)?\s*(?::\s*(.+?)\s*)?$")


def parse_typed_field_spec(item):
    """One typed field item, Enum/File aware, standalone::

        'section: Enum[junior, senior] required'
          -> {name, type: 'Enum[junior, senior]', enum_values: [...],
              modifiers: ['required'], optional: False}
        'scoresheet: File optional' -> type 'File', enum_values None
        'sku: Text unique' / 'sku' behave like typed.parse_field_spec.

    Raises PrimitiveError (W032) on a malformed Enum. Note for the
    coordinator: parser.py must split fields: lists on top-level commas
    only, or Enum[a, b] items never reach this helper intact."""
    text = str(item).strip().strip('"')
    m = _FIELD_SPEC_RE.match(text)
    if not m:
        return {"name": text, "type": None, "enum_values": None,
                "modifiers": [], "optional": False, "raw": item}
    name, optional_mark, rest = m.groups()
    modifiers, type_name, enum_values = [], None, None
    if rest:
        rest = rest.strip()
        # Enum[...] may contain spaces/commas; take it whole, modifiers
        # are the trailing words after the closing bracket.
        em = re.match(r"^(Enum\s*\[.*?\])\s*(.*)$", rest, re.I | re.S)
        lm = re.match(r"^(List\s*<\s*Enum\s*\[.*?\]\s*>)\s*(.*)$",
                      rest, re.I | re.S)
        if lm:
            inner = re.search(r"Enum\s*\[.*?\]", lm.group(1), re.I | re.S)
            enum_values = parse_enum_spec(inner.group(0))["values"]
            type_name, tail = lm.group(1), lm.group(2)
        elif em:
            enum_values = parse_enum_spec(em.group(1))["values"]
            type_name = "Enum[" + ", ".join(enum_values) + "]"
            tail = em.group(2)
        else:
            bits = rest.split()
            type_name, tail = bits[0], " ".join(bits[1:])
        modifiers = [w.lower() for w in tail.split()]
    optional = bool(optional_mark) or "optional" in modifiers
    if optional and "optional" not in modifiers:
        modifiers.append("optional")
    return {"name": name, "type": type_name, "enum_values": enum_values,
            "modifiers": modifiers, "optional": optional, "raw": item}


def validate_enum_value(values_or_spec, value):
    """(ok, coerced, message) -- same shape as typed.validate_value.
    ``values_or_spec`` is a value list or an 'Enum[...]' string."""
    if isinstance(values_or_spec, str):
        spec = parse_enum_spec(values_or_spec)
        values = spec["values"] if spec else []
    elif isinstance(values_or_spec, dict):
        values = list(values_or_spec.get("values", []))
    else:
        values = list(values_or_spec or [])
    if value in (None, ""):
        return False, value, "value is required"
    text = str(value).strip()
    if text in values:
        return True, text, ""
    return False, value, (f"expected one of {values}, got {value!r}")


def validate_enum(values_or_spec, value, node=None, field=None):
    """Structured form: {ok, value, values, diagnostics} (W032)."""
    if isinstance(values_or_spec, str):
        spec = parse_enum_spec(values_or_spec)
        values = spec["values"] if spec else []
    elif isinstance(values_or_spec, dict):
        values = list(values_or_spec.get("values", []))
    else:
        values = list(values_or_spec or [])
    ok, coerced, message = validate_enum_value(values, value)
    diags = [] if ok else [_diag(
        "W032",
        f"{field + ': ' if field else ''}{message}",
        ["the stored value is outside the declared set; exhaustive "
         "handling elsewhere will miss it"],
        f"Use one of {values}, or declare the new value in the Enum.",
        node=node)]
    return {"ok": ok, "value": coerced if ok else value,
            "values": values, "diagnostics": diags}


def _handled_cases(handled):
    if handled is None:
        return []
    if isinstance(handled, dict):
        return [str(k).strip() for k in handled]
    cases = []
    for item in handled if isinstance(handled, (list, tuple)) else [handled]:
        text = str(item).strip()
        # 'win: publish' / 'win -> publish' name the case first.
        text = re.split(r"\s*(?::|->|=>)\s*", text, maxsplit=1)[0].strip()
        if text:
            cases.append(text)
    return cases


def enum_exhaustiveness(values_or_spec, handled, node=None, field=None):
    """{ok, values, handled, missing, unknown, duplicates, diagnostics}.

    ``handled`` is a list of cases, 'case: action' strings, or a dict
    keyed by case. Missing = declared but unhandled; unknown = handled
    but undeclared; duplicates = handled twice."""
    if isinstance(values_or_spec, str):
        spec = parse_enum_spec(values_or_spec)
        values = spec["values"] if spec else []
    elif isinstance(values_or_spec, dict):
        values = list(values_or_spec.get("values", []))
    else:
        values = list(values_or_spec or [])
    cases = _handled_cases(handled)
    missing = [v for v in values if v not in cases]
    unknown = [c for c in cases if c not in values]
    duplicates = sorted({c for c in cases if cases.count(c) > 1})
    where = f"{field} " if field else ""
    diags = []
    if missing:
        diags.append(_diag(
            "W032",
            f"{where}enum handling is not exhaustive: missing "
            f"{missing} of {values}",
            ["those cases fall through with no declared behaviour"],
            f"Handle every case; add branches for {missing}.",
            node=node))
    if unknown:
        diags.append(_diag(
            "W032",
            f"{where}enum handling names unknown case(s) {unknown}; "
            f"declared values are {values}",
            ["the branch can never run; a real case may be unhandled "
             "behind the typo"],
            f"Fix the case name(s) to one of {values}, or declare "
            "them in the Enum.", node=node))
    if duplicates:
        diags.append(_diag(
            "W032",
            f"{where}enum case(s) {duplicates} handled more than once",
            ["the later branch silently wins"],
            "Keep one branch per case.", node=node))
    return {"ok": not diags, "values": values, "handled": cases,
            "missing": missing, "unknown": unknown,
            "duplicates": duplicates, "diagnostics": diags}


def check_enum_exhaustive(values_or_spec, handled, node=None, field=None):
    """Just the W032 diagnostics (checker use); [] means exhaustive."""
    return enum_exhaustiveness(
        values_or_spec, handled, node=node, field=field)["diagnostics"]


# ================================================================ datetime

def parse_datetime(value):
    """ISO DateTime -> aware datetime (naive treated as UTC).

    Accepts datetime/date objects, 'YYYY-MM-DD', 'YYYY-MM-DDTHH:MM[:SS]'
    with optional offset or Z, and a space separator. Anything else
    raises PrimitiveError (W033)."""
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, date):
        dt = datetime(value.year, value.month, value.day)
    elif isinstance(value, str) and value.strip():
        text = value.strip().replace("Z", "+00:00").replace("z", "+00:00")
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            try:
                d = date.fromisoformat(text[:10])
                if len(text) != 10:
                    raise ValueError(text)
                dt = datetime(d.year, d.month, d.day)
            except ValueError:
                raise _err("W033",
                           f"expected an ISO datetime, got {value!r}",
                           ["the moment cannot be stored, compared or "
                            "scheduled"],
                           "Use YYYY-MM-DDTHH:MM:SS with an offset or "
                           "Z, e.g. 2026-12-31T09:00:00Z.")
    else:
        raise _err("W033", f"expected an ISO datetime, got {value!r}",
                   ["the moment cannot be stored, compared or scheduled"],
                   "Use YYYY-MM-DDTHH:MM:SSZ.")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def parse_date(value):
    """ISO date (or datetime, taking its UTC date) -> date. W033."""
    if isinstance(value, datetime):
        return parse_datetime(value).astimezone(timezone.utc).date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}",
                                               value.strip()):
        try:
            return date.fromisoformat(value.strip())
        except ValueError:
            pass
    if isinstance(value, str) and "T" in value:
        return parse_datetime(value).astimezone(timezone.utc).date()
    raise _err("W033", f"expected a date YYYY-MM-DD, got {value!r}",
               ["the day cannot be stored or compared"],
               "Use YYYY-MM-DD, e.g. 2026-12-31.")


def format_datetime(value):
    """Aware ISO string in UTC with Z, e.g. 2026-12-31T09:00:00Z."""
    dt = parse_datetime(value).astimezone(timezone.utc)
    text = dt.isoformat().replace("+00:00", "Z")
    return text


def validate_datetime(value, node=None, field=None):
    """{ok, value: normalised ISO|None, diagnostics} (W033)."""
    try:
        normalised = format_datetime(value)
    except PrimitiveError as exc:
        diag = dict(exc.diagnostic)
        if field:
            diag["message"] = f"{field}: {diag['message']}"
        if node is not None:
            diag["node"] = node.get("id") if isinstance(node, dict) else node
            diag["line"] = node.get("line") if isinstance(node, dict) else None
        return {"ok": False, "value": None, "diagnostics": [diag]}
    return {"ok": True, "value": normalised, "diagnostics": []}


_DURATION_UNITS = {
    "w": "weeks", "week": "weeks", "weeks": "weeks",
    "d": "days", "day": "days", "days": "days",
    "h": "hours", "hr": "hours", "hrs": "hours",
    "hour": "hours", "hours": "hours",
    "m": "minutes", "min": "minutes", "mins": "minutes",
    "minute": "minutes", "minutes": "minutes",
    "s": "seconds", "sec": "seconds", "secs": "seconds",
    "second": "seconds", "seconds": "seconds",
}
_ISO_DURATION_RE = re.compile(
    r"^(-)?P(?:(\d+(?:\.\d+)?)W)?(?:(\d+(?:\.\d+)?)D)?"
    r"(?:T(?:(\d+(?:\.\d+)?)H)?(?:(\d+(?:\.\d+)?)M)?"
    r"(?:(\d+(?:\.\d+)?)S)?)?$", re.I)


def parse_duration(spec=None, **kwargs):
    """Duration -> timedelta.

    Accepts a timedelta, a number (minutes), a dict
    {weeks, days, hours, minutes, seconds}, kwargs of the same names,
    '14d' / '2d 3h 30m' / '14 days' / '-3 hours', and ISO-8601
    'P14D' / 'PT2H30M'. Invalid input raises PrimitiveError (W033)."""
    if kwargs:
        unknown = set(kwargs) - {"weeks", "days", "hours", "minutes",
                                 "seconds"}
        if unknown:
            raise _err("W033", f"unknown duration part(s) {sorted(unknown)}",
                       ["the duration cannot be applied"],
                       "Use weeks/days/hours/minutes/seconds.")
        base = parse_duration(spec) if spec is not None else timedelta(0)
        return base + timedelta(**{k: float(v) for k, v in kwargs.items()})
    if isinstance(spec, timedelta):
        return spec
    if isinstance(spec, (int, float)) and not isinstance(spec, bool):
        return timedelta(minutes=float(spec))
    if isinstance(spec, dict):
        unknown = set(spec) - {"weeks", "days", "hours", "minutes",
                               "seconds"}
        if unknown:
            raise _err("W033", f"unknown duration part(s) {sorted(unknown)}",
                       ["the duration cannot be applied"],
                       "Use weeks/days/hours/minutes/seconds.")
        return timedelta(**{k: float(v) for k, v in spec.items()})
    if isinstance(spec, str) and spec.strip():
        text = spec.strip()
        m = _ISO_DURATION_RE.match(text)
        if m and any(m.groups()[1:]):
            sign = -1 if m.group(1) else 1
            weeks, days, hours, minutes, seconds = (
                float(g or 0) for g in m.groups()[1:])
            return sign * timedelta(weeks=weeks, days=days, hours=hours,
                                    minutes=minutes, seconds=seconds)
        sign = 1
        if text.startswith(("-", "+")):
            sign = -1 if text[0] == "-" else 1
            text = text[1:].strip()
        parts = re.findall(
            r"(\d+(?:\.\d+)?)\s*([A-Za-z]+)", text)
        remainder = re.sub(r"\d+(?:\.\d+)?\s*[A-Za-z]+", "", text)
        remainder = remainder.replace(",", " ").strip()
        if parts and not remainder:
            total = timedelta(0)
            for amount, unit in parts:
                key = _DURATION_UNITS.get(unit.lower())
                if key is None:
                    break
                total += timedelta(**{key: float(amount)})
            else:
                return sign * total
    raise _err("W033", f"expected a duration like '14d' or '2h 30m', "
                       f"got {spec!r}",
               ["the duration cannot be applied"],
               "Write e.g. 14d, 2h 30m, 14 days, or P14D.")


def add_duration(value, duration=None, **kwargs):
    """DateTime + duration -> aware datetime (UTC-normalised input)."""
    return parse_datetime(value) + parse_duration(duration, **kwargs)


def subtract_duration(value, duration=None, **kwargs):
    """DateTime - duration -> aware datetime."""
    return parse_datetime(value) - parse_duration(duration, **kwargs)


def duration_between(start, end):
    """Signed timedelta end - start."""
    return parse_datetime(end) - parse_datetime(start)


def days_between(start, end):
    """Whole elapsed days from start to end, signed and symmetric:
    days_between(a, b) == -days_between(b, a). Date-only inputs give
    the exact calendar difference."""
    seconds = duration_between(start, end).total_seconds()
    whole = int(abs(seconds) // 86400)
    return whole if seconds >= 0 else -whole


def age_on(birth, on):
    """Completed years of age on a date. A 29 Feb birthday is reached
    on 1 Mar in non-leap years. ``on`` before birth raises W033."""
    born, day = parse_date(birth), parse_date(on)
    if day < born:
        raise _err("W033",
                   f"age_on: {day.isoformat()} is before birth "
                   f"{born.isoformat()}",
                   ["a negative age would corrupt eligibility checks"],
                   "Check the birth date and the reference date.")
    years = day.year - born.year
    if (day.month, day.day) < (born.month, born.day):
        years -= 1
    return years


def compare_datetime(a, b):
    """-1 / 0 / 1 as a is before / equal to / after b (offsets honoured,
    naive treated as UTC)."""
    da, db = parse_datetime(a), parse_datetime(b)
    return (da > db) - (da < db)


# =============================================================== recurrence

_WEEKDAYS = {"mon": 0, "monday": 0, "tue": 1, "tues": 1, "tuesday": 1,
             "wed": 2, "wednesday": 2, "thu": 3, "thur": 3, "thurs": 3,
             "thursday": 3, "fri": 4, "friday": 4, "sat": 5,
             "saturday": 5, "sun": 6, "sunday": 6}
_WEEKDAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def _parse_weekday(token):
    text = str(token).strip().lower()
    if text in _WEEKDAYS:
        return _WEEKDAYS[text]
    if re.fullmatch(r"[0-6]", text):  # 0=Mon .. 6=Sun, documented
        return int(text)
    raise _err("W034", f"unknown weekday {token!r} in recurrence",
               ["the schedule cannot be expanded"],
               "Use Mon Tue Wed Thu Fri Sat Sun.")


def parse_recurrence(spec, exceptions=None):
    """Recurrence spec -> normalised dict::

        {kind: daily|weekly|monthly|yearly|every, interval: int,
         weekdays: [0..6] (weekly), month_day: int|'last'|None,
         month: int|None, unit: d|w|m|y|None (every),
         exceptions: ['YYYY-MM-DD', ...], raw}

    Accepted strings: 'daily', 'daily:2', 'weekly', 'weekly:Mon,Wed',
    'weekly:2:Mon,Wed' (every 2nd week), 'monthly', 'monthly:15',
    'monthly:last', 'yearly:12-25', 'every:2w' / 'every:3d' /
    'every:1m' / 'every:2weeks'. Exceptions come from the argument, a
    dict spec's 'exceptions', or a trailing '; except 2026-12-25, ...'.
    A dict spec {kind/frequency, interval, weekdays, month_day,
    exceptions} is also accepted. Invalid specs raise W034."""
    raw = spec
    exc = list(exceptions or [])
    if isinstance(spec, dict) and "kind" in spec and "exceptions" in spec \
            and "weekdays" in spec:
        return dict(spec)  # already normalised by parse_recurrence
    if isinstance(spec, dict):
        exc = list(spec.get("exceptions", [])) + exc
        kind = str(spec.get("kind") or spec.get("frequency") or "").lower()
        if not kind:
            raise _err("W034", f"recurrence {spec!r} declares no kind",
                       ["the schedule cannot be expanded"],
                       "Declare kind: daily|weekly|monthly|every.")
        interval = spec_dict_interval(spec)
        if kind == "every" or spec.get("unit"):
            unit = str(spec.get("unit") or "w")
            spec = f"every:{interval}{unit}"
        elif kind == "weekly":
            spec = f"weekly:{interval}"
            if raw.get("weekdays"):
                spec += ":" + ",".join(str(w) for w in raw["weekdays"])
        elif kind == "daily":
            spec = f"daily:{interval}"
        elif kind == "monthly":
            spec = "monthly"
            if raw.get("month_day") is not None:
                spec += ":" + str(raw["month_day"])
        elif kind == "yearly" and raw.get("month") is not None:
            spec = f"yearly:{raw['month']}-{raw.get('month_day', 1)}"
        else:
            spec = kind
    text = str(spec or "").strip()
    m = re.search(r";\s*except(?:ions)?\s*:?\s*(.+)$", text, re.I)
    if m:
        exc += [p.strip() for p in m.group(1).split(",") if p.strip()]
        text = text[:m.start()].strip()
    exc_dates = sorted({parse_date(e).isoformat() for e in exc})
    low = text.lower()
    result = {"kind": None, "interval": 1, "weekdays": [],
              "month_day": None, "month": None, "unit": None,
              "exceptions": exc_dates, "raw": raw}

    def fail():
        raise _err("W034", f"cannot parse recurrence {raw!r}",
                   ["the schedule cannot be expanded"],
                   "Write daily, weekly:Mon,Wed, monthly:15, "
                   "monthly:last, or every:2w.")

    if not text:
        fail()
    every = re.fullmatch(
        r"every\s*:\s*(\d+)\s*(d|day|days|w|week|weeks|m|month|months|"
        r"y|year|years)", low)
    if every:
        interval = int(every.group(1))
        if interval < 1:
            fail()
        unit = {"d": "d", "w": "w", "m": "m", "y": "y"}[every.group(2)[0]]
        result.update(kind="every", interval=interval, unit=unit)
        return result
    parts = [p.strip() for p in text.split(":")]
    kind = parts[0].lower()
    rest = parts[1:]
    if kind == "daily":
        if rest:
            if len(rest) == 1 and rest[0].isdigit() and int(rest[0]) >= 1:
                result["interval"] = int(rest[0])
            else:
                fail()
        result["kind"] = "daily"
        return result
    if kind == "weekly":
        result["kind"] = "weekly"
        for part in rest:
            if part.isdigit():
                if int(part) < 1:
                    fail()
                result["interval"] = int(part)
            elif part:
                result["weekdays"] = sorted(
                    {_parse_weekday(t) for t in part.split(",") if t.strip()})
        return result
    if kind == "monthly":
        result["kind"] = "monthly"
        if rest:
            if len(rest) != 1:
                fail()
            if rest[0].lower() == "last":
                result["month_day"] = "last"
            elif rest[0].isdigit() and 1 <= int(rest[0]) <= 31:
                result["month_day"] = int(rest[0])
            else:
                fail()
        return result
    if kind == "yearly":
        result["kind"] = "yearly"
        if rest:
            m2 = re.fullmatch(r"(\d{1,2})-(\d{1,2})", rest[0]) \
                if len(rest) == 1 else None
            if not m2 or not (1 <= int(m2.group(1)) <= 12
                              and 1 <= int(m2.group(2)) <= 31):
                fail()
            result["month"] = int(m2.group(1))
            result["month_day"] = int(m2.group(2))
        return result
    fail()


def spec_dict_interval(spec):
    try:
        return int(spec.get("interval", 1))
    except (TypeError, ValueError):
        raise _err("W034", f"recurrence interval {spec.get('interval')!r} "
                           "is not a number",
                   ["the schedule cannot be expanded"],
                   "Use a whole-number interval of 1 or more.")


def validate_recurrence(spec, exceptions=None, node=None):
    """{ok, recurrence|None, diagnostics} (W034)."""
    try:
        parsed = parse_recurrence(spec, exceptions)
    except PrimitiveError as exc:
        diag = dict(exc.diagnostic)
        if node is not None:
            diag["node"] = node.get("id") if isinstance(node, dict) else node
            diag["line"] = node.get("line") if isinstance(node, dict) else None
        return {"ok": False, "recurrence": None, "diagnostics": [diag]}
    return {"ok": True, "recurrence": parsed, "diagnostics": []}


def _add_months(day, months, anchor_day=None):
    month_index = day.year * 12 + (day.month - 1) + months
    year, month = divmod(month_index, 12)
    month += 1
    last = calendar.monthrange(year, month)[1]
    return date(year, month, min(anchor_day or day.day, last))


def _occurrence_dates(spec, start, end):
    """Yield occurrence dates in [start, end] (exceptions not applied).
    Monthly day 29-31 clamps to the month's last day."""
    kind, interval = spec["kind"], spec["interval"]
    if kind == "daily" or (kind == "every" and spec["unit"] == "d"):
        step = interval
        day = start
        while day <= end:
            yield day
            day += timedelta(days=step)
        return
    if kind == "weekly" or (kind == "every" and spec["unit"] == "w"):
        weekdays = spec["weekdays"] or [start.weekday()]
        first_monday = start - timedelta(days=start.weekday())
        week = 0
        while True:
            monday = first_monday + timedelta(weeks=week * interval)
            if monday > end:
                return
            for weekday in weekdays:
                day = monday + timedelta(days=weekday)
                if start <= day <= end:
                    yield day
            week += 1
    if kind == "monthly" or (kind == "every" and spec["unit"] in ("m", "y")):
        step_months = interval if kind == "monthly" else \
            interval * (12 if spec["unit"] == "y" else 1)
        month_day = spec["month_day"] if kind == "monthly" else start.day
        cursor = date(start.year, start.month, 1)
        while cursor <= end:
            last = calendar.monthrange(cursor.year, cursor.month)[1]
            wanted = last if month_day == "last" else \
                min(month_day or start.day, last)
            day = date(cursor.year, cursor.month, wanted)
            if start <= day <= end:
                yield day
            cursor = _add_months(cursor, step_months, anchor_day=1)
        return
    if kind == "yearly":
        month = spec["month"] or start.month
        month_day = spec["month_day"] or start.day
        for year in range(start.year, end.year + 1):
            last = calendar.monthrange(year, month)[1]
            day = date(year, month, min(month_day, last))
            if start <= day <= end:
                yield day
        return


def expand_recurrence_result(spec, start, end, exceptions=None, cap=366):
    """{occurrences, truncated, cap, recurrence}. Occurrences are dates,
    or datetimes carrying start's time/offset when start is a datetime.
    Window is inclusive at both ends; exceptions remove occurrences.
    More than ``cap`` occurrences truncates here (flagged, never
    silent); expand_recurrence raises instead."""
    if cap is None or int(cap) < 1:
        raise _err("W034", f"recurrence cap {cap!r} must be 1 or more",
                   ["an unbounded expansion could hang the runtime"],
                   "Pass an explicit positive cap.")
    cap = int(cap)
    parsed = spec if isinstance(spec, dict) and "kind" in spec and \
        "exceptions" in spec else parse_recurrence(spec, exceptions)
    if exceptions:
        extra = {parse_date(e).isoformat() for e in exceptions}
        parsed = dict(parsed, exceptions=sorted(
            set(parsed["exceptions"]) | extra))
    start_dt = parse_datetime(start) if isinstance(start, datetime) \
        or (isinstance(start, str) and "T" in start) else None
    start_day, end_day = parse_date(start), parse_date(end)
    if end_day < start_day:
        raise _err("W034",
                   f"recurrence window {start_day}..{end_day} is empty "
                   "(end before start)",
                   ["no occurrence can fall in a reversed window"],
                   "Swap the window bounds.")
    excluded = set(parsed["exceptions"])
    occurrences, truncated = [], False
    for day in _occurrence_dates(parsed, start_day, end_day):
        if day.isoformat() in excluded:
            continue
        if len(occurrences) >= cap:
            truncated = True
            break
        if start_dt is not None:
            occurrences.append(datetime(
                day.year, day.month, day.day, start_dt.hour,
                start_dt.minute, start_dt.second, start_dt.microsecond,
                tzinfo=start_dt.tzinfo))
        else:
            occurrences.append(day)
    return {"occurrences": occurrences, "truncated": truncated,
            "cap": cap, "recurrence": parsed}


def expand_recurrence(spec, start, end, exceptions=None, cap=366):
    """Occurrences between start and end inclusive, exceptions removed.
    Exceeding ``cap`` raises PrimitiveError (W034) rather than silently
    truncating a schedule somebody will rely on."""
    result = expand_recurrence_result(spec, start, end, exceptions, cap)
    if result["truncated"]:
        raise _err("W034",
                   f"recurrence {spec!r} expands past the cap of {cap} "
                   f"occurrences in {start}..{end}",
                   ["a truncated schedule silently drops real dates"],
                   "Narrow the window or raise the cap deliberately.")
    return result["occurrences"]


# ==================================================================== files

_MIME_RE = re.compile(r"^[\w.+-]+/[\w.+-]+$")
_UNSAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def safe_filename(name):
    """Basename-only, traversal-free filename. 'a/b/../c d.pdf' ->
    'c_d.pdf'; empty/dot-only names become 'file'."""
    text = str(name or "").replace("\\", "/").split("/")[-1].strip()
    text = text.strip(". ")
    text = _UNSAFE_NAME_RE.sub("_", text)
    text = re.sub(r"_{2,}", "_", text).strip("._-") or "file"
    if "." not in text and "." in str(name or ""):
        ext = str(name).rsplit(".", 1)[-1]
        ext = _UNSAFE_NAME_RE.sub("", ext)
        if ext:
            text = f"{text}.{ext}"
    return text[:200]


def _normalise_policy(policy):
    policy = dict(policy or {})
    max_size = policy.get("max_size_bytes", policy.get("max_size"))
    allowed_mime = policy.get("allowed_mime_types",
                              policy.get("allowed_types",
                                         policy.get("allowed_mime")))
    allowed_ext = policy.get("allowed_extensions",
                             policy.get("allowed_exts"))
    # allowed_types may mix mimes, extensions and 'image/*' categories.
    mimes, exts = [], []
    for item in allowed_mime or []:
        text = str(item).strip().lower()
        if "/" in text:
            mimes.append(text)
        elif text:
            exts.append(text.lstrip("."))
    for item in allowed_ext or []:
        exts.append(str(item).strip().lower().lstrip("."))
    return {"max_size_bytes": int(max_size) if max_size is not None else None,
            "min_size_bytes": int(policy["min_size_bytes"])
            if policy.get("min_size_bytes") is not None else None,
            "allowed_mime_types": mimes, "allowed_extensions": exts}


def validate_file_metadata(metadata, policy=None, node=None):
    """{ok, metadata: normalised, diagnostics} (W035).

    metadata: {name/filename, size/size_bytes, mime_type/content_type}.
    policy: {max_size_bytes|max_size, min_size_bytes,
    allowed_mime_types|allowed_types (mimes, 'image/*', or extensions),
    allowed_extensions}. Traversal in the name, a missing/negative
    size, a malformed mime, an oversize file, or a disallowed
    mime/extension are each a diagnostic; nothing is guessed."""
    meta = dict(metadata or {})
    name = meta.get("name", meta.get("filename", ""))
    size = meta.get("size", meta.get("size_bytes"))
    mime = meta.get("mime_type", meta.get("content_type", meta.get("mime")))
    pol = _normalise_policy(policy)
    diags = []

    def add(message, repair):
        diags.append(_diag("W035", message,
                           ["the attachment cannot be accepted safely"],
                           repair, node=node))

    name_text = str(name or "")
    if not name_text.strip():
        add("file has no name", "Give the attachment its original filename.")
    elif "/" in name_text or "\\" in name_text or "\x00" in name_text \
            or name_text.strip() in (".", ".."):
        add(f"file name {name_text!r} contains a path",
            "Send the bare filename only; storage paths are derived "
            "from the content hash, never from the name.")
    extension = name_text.rsplit(".", 1)[-1].lower() \
        if "." in name_text.strip(".") else ""
    if isinstance(size, bool) or size is None:
        add("file size is missing", "Declare the byte size of the upload.")
        size_value = None
    else:
        try:
            size_value = int(size)
            if float(size) != size_value:
                raise ValueError
        except (TypeError, ValueError):
            add(f"file size {size!r} is not a whole number of bytes",
                "Declare the byte size as an integer.")
            size_value = None
    if size_value is not None:
        if size_value < 0:
            add(f"file size {size_value} is negative",
                "Declare the real byte size.")
        if pol["max_size_bytes"] is not None and \
                size_value > pol["max_size_bytes"]:
            add(f"file is {size_value} bytes, over the "
                f"{pol['max_size_bytes']}-byte policy limit",
                "Compress or split the file, or raise the declared "
                "policy limit deliberately.")
        if pol["min_size_bytes"] is not None and \
                size_value < pol["min_size_bytes"]:
            add(f"file is {size_value} bytes, under the "
                f"{pol['min_size_bytes']}-byte policy minimum",
                "Check the upload is not empty or truncated.")
    mime_text = str(mime).strip().lower() if mime else None
    if mime_text and not _MIME_RE.match(mime_text):
        add(f"mime type {mime!r} is malformed",
            "Use a type like application/pdf or image/png.")
        mime_text = None
    if pol["allowed_mime_types"]:
        allowed = pol["allowed_mime_types"]
        if not mime_text:
            add(f"file declares no mime type; policy allows {allowed}",
                "Declare the content type with the upload.")
        elif mime_text not in allowed and not any(
                a.endswith("/*") and mime_text.startswith(a[:-1])
                for a in allowed):
            add(f"mime type {mime_text!r} is not allowed; policy "
                f"allows {allowed}",
                "Upload an allowed type, or widen the declared policy.")
    if pol["allowed_extensions"] and \
            extension not in pol["allowed_extensions"]:
        add(f"extension {extension or '(none)'!r} is not allowed; "
            f"policy allows {pol['allowed_extensions']}",
            "Upload an allowed file type, or widen the declared policy.")
    normalised = {"name": safe_filename(name_text),
                  "original_name": name_text,
                  "size": size_value, "size_bytes": size_value,
                  "mime_type": mime_text, "extension": extension}
    return {"ok": not diags, "metadata": normalised, "diagnostics": diags}


class LocalFileStore:
    """Content-addressed local attachment store (no network).

    Layout: ``<root>/<sha256[:2]>/<sha256><ext>`` + ``<sha256>.json``
    sidecar metadata. Identical content deduplicates. Writes are
    atomic (temp file + rename) and policy is checked before any byte
    lands. ``clock`` (callable returning an ISO string) stamps
    stored_at; default stamps nothing time-varying into the hash path.
    """

    def __init__(self, root, policy=None, clock=None):
        self.root = os.path.abspath(str(root))
        self.policy = policy
        self._clock = clock
        os.makedirs(self.root, exist_ok=True)

    def _shard_dir(self, sha):
        shard = os.path.join(self.root, sha[:2])
        os.makedirs(shard, exist_ok=True)
        # Refuse a pre-planted symlink shard escaping the root.
        if os.path.commonpath([os.path.realpath(shard),
                                os.path.realpath(self.root)]) != \
                os.path.realpath(self.root):
            raise _err("W035", f"storage shard for {sha[:8]} escapes "
                               "the store root",
                       ["attachments could be written outside the "
                        "declared directory"],
                       "Remove the symlink and use a plain directory.")
        return shard

    @staticmethod
    def _check_sha(sha):
        text = str(sha or "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", text):
            raise _err("W035", f"{sha!r} is not a sha256 content id",
                       ["the attachment cannot be located safely"],
                       "Address files by the sha256 id returned on store.")
        return text

    def put(self, content, name, mime_type=None, policy=None):
        """Store bytes/str under policy; returns metadata dict with
        id/sha256, name, size, mime_type, extension, relative path and
        deduplicated flag. Policy violation raises PrimitiveError
        (W035) and writes nothing."""
        data = content.encode("utf-8") if isinstance(content, str) \
            else bytes(content)
        mime = mime_type or mimetypes.guess_type(str(name))[0]
        check = validate_file_metadata(
            {"name": name, "size": len(data), "mime_type": mime},
            policy if policy is not None else self.policy)
        if not check["ok"]:
            raise PrimitiveError(check["diagnostics"][0])
        meta = check["metadata"]
        sha = hashlib.sha256(data).hexdigest()
        ext = f".{meta['extension']}" if meta["extension"] else ""
        shard = self._shard_dir(sha)
        blob = os.path.join(shard, sha + ext)
        deduplicated = os.path.exists(blob)
        if not deduplicated:
            fd, tmp = tempfile.mkstemp(dir=shard, prefix=".tmp-")
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                os.replace(tmp, blob)
            except BaseException:
                if os.path.exists(tmp):
                    os.unlink(tmp)
                raise
        record = {"id": sha, "sha256": sha, "name": meta["name"],
                  "original_name": meta["original_name"],
                  "size": len(data), "size_bytes": len(data),
                  "mime_type": meta["mime_type"],
                  "extension": meta["extension"],
                  "path": os.path.relpath(blob, self.root),
                  "deduplicated": deduplicated}
        if self._clock is not None:
            record["stored_at"] = self._clock()
        sidecar = os.path.join(shard, sha + ".json")
        if not os.path.exists(sidecar):
            fd, tmp = tempfile.mkstemp(dir=shard, prefix=".tmp-")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(record, handle, sort_keys=True)
                os.replace(tmp, sidecar)
            except BaseException:
                if os.path.exists(tmp):
                    os.unlink(tmp)
                raise
        return record

    # Friendly alias.
    store = put

    def _find_blob(self, sha):
        shard = os.path.join(self.root, sha[:2])
        if not os.path.isdir(shard):
            return None
        for entry in sorted(os.listdir(shard)):
            if entry == sha or entry.startswith(sha + "."):
                if entry.endswith(".json"):
                    continue
                return os.path.join(shard, entry)
        return None

    def exists(self, sha):
        return self._find_blob(self._check_sha(sha)) is not None

    def retrieve_metadata(self, sha):
        """Stored metadata for a content id, or None if absent. Falls
        back to reconstructing size/extension from the blob when the
        sidecar is missing."""
        sha = self._check_sha(sha)
        sidecar = os.path.join(self.root, sha[:2], sha + ".json")
        if os.path.exists(sidecar):
            with open(sidecar, encoding="utf-8") as handle:
                return json.load(handle)
        blob = self._find_blob(sha)
        if blob is None:
            return None
        ext = os.path.splitext(blob)[1].lstrip(".")
        return {"id": sha, "sha256": sha, "name": os.path.basename(blob),
                "size": os.path.getsize(blob),
                "size_bytes": os.path.getsize(blob),
                "mime_type": mimetypes.guess_type(blob)[0],
                "extension": ext,
                "path": os.path.relpath(blob, self.root),
                "deduplicated": False}

    # Alias matching the task wording.
    get_metadata = retrieve_metadata

    def read_bytes(self, sha):
        """Stored content bytes, or None if absent."""
        sha = self._check_sha(sha)
        blob = self._find_blob(sha)
        if blob is None:
            return None
        with open(blob, "rb") as handle:
            return handle.read()


def store_file(root, content, name, mime_type=None, policy=None):
    """One-shot LocalFileStore(root, policy).put(...)."""
    return LocalFileStore(root, policy=policy).put(content, name, mime_type)


def retrieve_file_metadata(root, sha):
    """One-shot metadata lookup under a store root."""
    return LocalFileStore(root).retrieve_metadata(sha)
