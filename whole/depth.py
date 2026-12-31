"""Language depth (v0.4): where clauses, deeper invariants, workflows,
budgets.

Explicit mutation targeting
---------------------------
Effect clauses may end with a where clause naming exactly which record
a mutation hits, instead of the runtime's heuristic target search:

    decrement Item.stock by quantity where sku = sku
    set Booking.status to cancelled where id = booking
    increment Account.balance by amount where account_id = account and currency = NGN

``where field = value``: if ``value`` names an operation input, the
input's runtime value is used; otherwise it is a literal (quotes
optional). Conditions join with ``and``. ``strip_where`` splits the
clause so ``typed.parse_effects`` can consume the remainder.

Invariant prose that now compiles (in addition to typed.py's unique /
overlap / never-negative):
- ``sum of <field> equals <field>`` (e.g. "sum of payments equals
  total") and ``<field> is/equals sum of <field>`` (e.g. "total is sum
  of amount"): if the candidate's summed field is a list it is summed
  (numbers, or dicts via amount/value/total); otherwise the sum is over
  existing records plus the candidate's scalar, falling back to
  ``all_records_by_entity`` records when no existing records are given.
  Field names may appear spaced (``unit price``) or pluralised
  (``payments`` for field ``payment``).
- ``<field> equals <field> minus <field>`` / ``plus`` — arithmetic
  identity on the candidate record (e.g. balance = credits - debits);
  list-valued operands are summed. ``equals`` may be ``is``.
- ``<field> is sum of <field> and <field>`` — same, additive form.
- ``<field> equals <field>`` — both sides declared fields.
  Money tolerance is half a cent (0.005). Missing/non-numeric operands
  make an identity unevaluable: no violation (required-check owns
  absence).
- "all fields required" / "every field is required" / "no field may
  be empty" / "no empty fields" / "all fields must be
  present|filled|non-empty" — completeness (``optional`` fields exempt;
  empty = missing, None, blank string, empty list; 0/False are present).
  Fields with the ``required`` modifier are always checked.
- Lifecycle transition legality: forward along the declared lifecycle,
  or into a terminal state (cancelled, no_show, failed, refunded,
  archived, deleted, completed*); never backwards, never out of a
  terminal state, never to an undeclared status. (*completed is
  terminal only when it is the last non-terminal-looking state is
  ambiguous, so completed counts terminal only if declared last or
  followed only by terminal states — see legal_transition.)
Unrecognised prose stays declarative and produces no violation.

Workflows execute with retries + failure/compensation paths; budgets
are enforced against runtime telemetry with W020 diagnostics.

Workflow fields (checker W010 aliases): steps/flow,
trigger/on/when/cadence/schedule (reported, not executed),
failure/on_failure, retry/retries, compensation/compensate/rollback.
Declared retry wins (int, digit in text, or once/twice/thrice);
``max_retries`` applies only when no retry field is declared. Retries
are additional attempts per step. On final failure, compensation steps
run first, then failure steps, one attempt each; a list value is a step
list, prose contributes its PascalCase names that are declared
operations. Status: completed | compensated (recovery steps declared
and all succeeded) | failed.

Budget fields (checker W011 aliases): metric/measure,
limit/max/maximum/value (first number wins). Enforceable metrics:
operation_count/operations/requests/calls (total count, blown when
count > limit) and latency_ms/latency/response time/cold start/
duration or an ``ms`` limit (aggregation: p95 in metric -> nearest-rank
p95, avg/mean -> mean, otherwise max). Other metrics are reported
unenforced in snapshot(), never faked. W020 severity: error when
blown, warning at >=90% of limit. Budget periods are not parsed/reset.
"""
import re
import time

from .parser import by_kind, by_name
from .typed import field_modifiers, field_names

TERMINAL_STATES = {"cancelled", "canceled", "no_show", "failed",
                   "refunded", "archived", "deleted", "rejected",
                   "expired", "void"}


# -- where clauses -----------------------------------------------------------

_WHERE_RE = re.compile(r"\bwhere\b\s+(.+)$", re.I)


_SET_EQUALS_RE = re.compile(
    r"^(\s*set\s+[A-Za-z_][\w]*\.[A-Za-z_][\w]*)\s*=\s*(.+)$", re.I)


def strip_where(clause):
    """'decrement Item.stock by q where sku = sku' ->
    ('decrement Item.stock by q', [('sku', 'sku')]).

    The returned clause is consumable by typed.parse_effects, including
    normalising 'set Booking.status = cancelled' to the existing
    'set Booking.status to cancelled' spelling."""
    text = str(clause).strip()
    m = _WHERE_RE.search(text)
    if not m:
        head, conditions = text, []
    else:
        head = text[:m.start()].strip().rstrip(";").strip()
        conditions = parse_where(m.group(1))
    sm = _SET_EQUALS_RE.match(head)
    if sm:
        head = f"{sm.group(1)} to {sm.group(2).strip()}"
    return head, conditions


def parse_where(text):
    """Parse where conditions from a full effect clause, a 'where ...'
    suffix, or bare conditions:
    'decrement Item.stock by q where sku = sku' -> [('sku','sku')];
    'where sku = sku and currency = NGN' -> [('sku','sku'),
    ('currency','NGN')]. Field may be entity-qualified (Item.sku).
    Malformed conditions raise ValueError: explicit targeting must
    never be silently dropped."""
    text = str(text).strip().rstrip(";").strip()
    m = _WHERE_RE.search(text)
    if m:
        text = m.group(1).strip()
    conditions = []
    for part in re.split(r"\band\b", text, flags=re.I):
        part = part.strip().rstrip(";").strip()
        if not part:
            continue
        cm = re.fullmatch(
            r"([A-Za-z_][\w]*(?:\.[A-Za-z_][\w]*)?)\s*=\s*(.+)", part)
        if not cm:
            raise ValueError(
                f"cannot parse where condition {part!r}; "
                "expected 'field = value'")
        value = cm.group(2).strip().strip('"').strip("'")
        conditions.append((cm.group(1).split(".")[-1], value))
    return conditions


def _resolve(value, inputs):
    if value in (inputs or {}):
        resolved = inputs[value]
        if isinstance(resolved, dict):  # record input identifies by id
            return resolved.get("id", resolved.get("_id", resolved))
        return resolved
    if isinstance(value, str):
        if value.lower() in ("true", "false"):
            return value.lower() == "true"
        num = _num(value)
        if num is not None and re.fullmatch(r"-?\d+(?:\.\d+)?", value):
            return int(num) if num == int(num) else num
    return value


def _values_equal(actual, expected):
    if isinstance(actual, dict):
        actual = actual.get("id", actual.get("_id", actual))
    if isinstance(actual, bool) or isinstance(expected, bool):
        return str(actual).lower() == str(expected).lower()
    na, nb = _num(actual), _num(expected)
    if na is not None and nb is not None:
        return na == nb
    return str(actual) == str(expected)


def match_where(record, conditions, inputs=None):
    """True if record satisfies every (field, value) condition
    (vacuously true for none). Record may be a data dict or a runtime
    {id, entity, status, data} record; a missing field never matches."""
    data = record.get("data", record) if isinstance(record, dict) else {}
    if not isinstance(data, dict):
        data = {}
    for field, value in conditions or []:
        if field in data:
            actual = data[field]
        elif field == "id" and isinstance(record, dict) and "id" in record:
            actual = record["id"]
        elif field == "id" and "_id" in data:
            actual = data["_id"]
        elif field == "_id" and "id" in data:
            actual = data["id"]
        else:
            return False
        if not _values_equal(actual, _resolve(value, inputs)):
            return False
    return True


def select_target(records, conditions, inputs=None, exactly_one=True):
    """The record matching conditions; None if none.

    With exactly_one (default), multiple matches raise ValueError —
    an ambiguous mutation target must never silently pick one.
    """
    matches = [r for r in records if match_where(r, conditions, inputs)]
    if not matches:
        return None
    if exactly_one and len(matches) > 1:
        raise ValueError(
            f"where clause {conditions} matches {len(matches)} records; "
            "narrow it until it names exactly one")
    return matches[0]


# -- deeper invariants ---------------------------------------------------------

def _num(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        cleaned = re.sub(r"^[^0-9.\-]+", "", value.strip().replace(",", ""))
        try:
            return float(cleaned)
        except ValueError:
            return None
    return None


def _invariants(entity):
    raw = entity.get("fields", {}).get("invariant")
    if raw is None:
        return []
    return [str(i) for i in (raw if isinstance(raw, list) else [raw])]


def _field_in(text, names):
    low = text.lower()
    for name in sorted(names, key=len, reverse=True):
        pattern = r"\b" + "[ _]".join(
            re.escape(p) for p in name.lower().split("_")) + r"s?\b"
        if re.search(pattern, low):
            return name
    return None


def balance_specs(entity):
    """Compiled balance/sum invariant specs from prose. See module doc."""
    names = field_names(entity)
    specs = []
    for invariant in _invariants(entity):
        low = invariant.lower()
        m = re.search(r"sum of\s+([\w ]+?)\s+(?:equals?|is)\s+([\w ]+?)(?:\.|$)",
                      low)
        if m:
            summed = _field_in(m.group(1), names)
            total = _field_in(m.group(2), names)
            if summed and total and summed != total:
                specs.append({"kind": "sum", "summed": summed,
                              "total": total, "prose": invariant})
                continue
        m = re.search(
            r"([\w ]+?)\s+(?:equals?|is)\s+([\w ]+?)\s+(minus|plus)\s+([\w ]+?)(?:\.|$)",
            low)
        if m:
            target = _field_in(m.group(1), names)
            left = _field_in(m.group(2), names)
            right = _field_in(m.group(4), names)
            if target and left and right and len({target, left, right}) == 3:
                specs.append({"kind": "identity", "target": target,
                              "left": left, "op": m.group(3),
                              "right": right, "prose": invariant})
                continue
        m = re.search(
            r"([\w ]+?)\s+is\s+(?:the\s+)?sum of\s+([\w ]+?)\s+and\s+([\w ]+?)(?:\.|$)",
            low)
        if m:
            target = _field_in(m.group(1), names)
            left = _field_in(m.group(2), names)
            right = _field_in(m.group(3), names)
            if target and left and right and len({target, left, right}) == 3:
                specs.append({"kind": "identity", "target": target,
                              "left": left, "op": "plus",
                              "right": right, "prose": invariant})
                continue
        m = re.search(
            r"([\w ]+?)\s+(?:is|equals?)\s+(?:the\s+)?sum of\s+([\w ]+?)(?:\.|$)",
            low)
        if m:
            total = _field_in(m.group(1), names)
            summed = _field_in(m.group(2), names)
            if summed and total and summed != total:
                specs.append({"kind": "sum", "summed": summed,
                              "total": total, "prose": invariant})
                continue
        m = re.search(r"([\w ]+?)\s+(?:equals?|is)\s+([\w ]+?)(?:\.|$)",
                      low)
        if m:
            left = _field_in(m.group(1), names)
            right = _field_in(m.group(2), names)
            if left and right and left != right:
                specs.append({"kind": "identity", "target": left,
                              "left": right, "op": "equal",
                              "right": None, "prose": invariant})
    return specs


# Alias for coordinator/checker wiring.
depth_invariant_specs = balance_specs


def required_fields(entity):
    """Fields that must be present and non-empty on every record."""
    names = field_names(entity)
    modifiers = field_modifiers(entity)
    required = [n for n in names if "required" in modifiers.get(n, [])]
    for invariant in _invariants(entity):
        low = invariant.lower()
        if re.search(r"\b(all|every) fields? (are |is )?required\b"
                     r"|\bno field may be empty\b|\bno empty fields?\b"
                     r"|\ball fields must be (present|filled|non[- ]?empty|set)\b",
                     low):
            for n in names:
                if n not in required and "optional" not in modifiers.get(n, []):
                    required.append(n)
    return required


def lifecycle(entity):
    raw = entity.get("fields", {}).get("lifecycle")
    if raw is None:
        return []
    return [str(s) for s in (raw if isinstance(raw, list) else [raw])]


def _is_terminal(entity, status):
    # A terminal-sounding state is only truly terminal when the declared
    # lifecycle has no later non-terminal state to move to (e.g. logistics
    # failed -> returned/out_for_delivery is domain-legal).
    states = lifecycle(entity)
    if status in states:
        idx = states.index(status)
        later = states[idx + 1:]
        if status in TERMINAL_STATES or status == "completed":
            return all(s in TERMINAL_STATES or s == "completed"
                       for s in later)
        return False
    return status in TERMINAL_STATES


def legal_transition(entity, from_status, to_status):
    """True when a lifecycle status change is legal.

    Legal: creation (from None/""), staying put, moving forward along
    the lifecycle (skipping allowed), or moving into a terminal state
    from a non-terminal state. Illegal: undeclared from/to status,
    backwards, or out of a terminal state. No lifecycle declared ->
    True (nothing to enforce against). See transition_reason for why.
    """
    return transition_reason(entity, from_status, to_status)[0]


def transition_reason(entity, from_status, to_status):
    """(legal: bool, reason: str); legal_transition is the bool form."""
    states = lifecycle(entity)
    if not states:
        return True, "no lifecycle declared"
    if to_status not in states:
        return False, (f"{to_status!r} is not a declared "
                       f"{entity['name']} status {states}")
    if from_status in (None, "") or from_status == to_status:
        return True, "initial or unchanged status"
    if from_status not in states:
        return False, f"current status {from_status!r} is not declared"
    if _is_terminal(entity, from_status):
        return False, (f"{entity['name']} is {from_status} (terminal); "
                       "it cannot move again")
    if _is_terminal(entity, to_status):
        return True, "move into terminal state"
    if states.index(to_status) > states.index(from_status):
        return True, "forward along lifecycle"
    return False, (f"lifecycle moves forward only: {from_status} -> "
                   f"{to_status} goes backwards in {states}")


def check_transition(entity, from_status, to_status):
    """Violation dict {kind, field, message, from, to} or None."""
    legal, reason = transition_reason(entity, from_status, to_status)
    if legal:
        return None
    return {"kind": "transition", "field": "status",
            "from": from_status, "to": to_status,
            "message": f"illegal {entity['name']} transition: {reason}"}


def _operand(data, field):
    """Numeric operand: scalar as-is, list summed (numbers or dicts via
    amount/value/total), missing/non-numeric -> None."""
    if field is None or field not in data or data[field] in (None, ""):
        return None
    value = data[field]
    if isinstance(value, list):
        total = 0.0
        for item in value:
            if isinstance(item, dict):
                item = next((item[k] for k in ("amount", "value", "total")
                             if item.get(k) is not None), None)
            num = _num(item)
            if num is None:
                return None
            total += num
        return total
    return _num(value)


def _record_data(record):
    data = record.get("data", record) if isinstance(record, dict) else {}
    return data if isinstance(data, dict) else {}


def check_depth_invariants(entity, candidate, existing_records=(),
                           all_records_by_entity=None, from_status=None,
                           existing=None):
    """All depth-invariant violations for a candidate record.

    Returns a list of {kind, field, message, ...}; empty means clean.
    Covers balance/sum identities, required-field completeness and
    transition legality. The previous status comes from ``from_status``,
    else candidate previous_status/_previous_status, else an existing
    record with the same id. ``existing`` is a legacy alias for
    ``existing_records``.
    """
    if existing is not None:
        existing_records = existing
    existing_records = list(existing_records or [])
    violations = []
    data = _record_data(candidate)
    for spec in balance_specs(entity):
        if spec["kind"] == "identity":
            target = _operand(data, spec["target"])
            left = _operand(data, spec["left"])
            right = _operand(data, spec["right"]) \
                if spec["op"] != "equal" else 0
            if None in (target, left, right):
                continue
            expected = {"minus": left - (right or 0),
                        "plus": left + (right or 0),
                        "equal": left}[spec["op"]]
            if abs(target - expected) > 0.005:
                violations.append({
                    "kind": "balance", "field": spec["target"],
                    "invariant": spec["prose"], "expected": expected,
                    "actual": target,
                    "message": f"{entity['name']}.{spec['target']} is "
                               f"{target:g} but invariant "
                               f"{spec['prose']!r} requires {expected:g}"})
        else:  # sum
            total = _operand(data, spec["total"])
            if total is None:
                continue
            candidate_value = data.get(spec["summed"])
            if isinstance(candidate_value, list):
                summed = _operand(data, spec["summed"])
                if summed is None:
                    continue
            else:
                pool = existing_records
                if not pool and all_records_by_entity:
                    pool = [r for records in
                            all_records_by_entity.values()
                            for r in records
                            if spec["summed"] in _record_data(r)]
                summed = sum(_operand(_record_data(r), spec["summed"]) or 0
                             for r in pool)
                cand_id = data.get("id", data.get("_id"))
                already = cand_id is not None and any(
                    str(_record_data(r).get("id",
                                            _record_data(r).get("_id", "")))
                    == str(cand_id) for r in pool)
                if not already:
                    summed += _num(candidate_value) or 0
            if abs(total - summed) > 0.005:
                violations.append({
                    "kind": "balance", "field": spec["total"],
                    "invariant": spec["prose"], "expected": summed,
                    "actual": total,
                    "message": f"{entity['name']}.{spec['total']} is "
                               f"{total:g} but sum of "
                               f"{spec['summed']} is {summed:g}"})
    for name in required_fields(entity):
        value = data.get(name)
        if value is None or (isinstance(value, str)
                             and not value.strip()) \
                or (isinstance(value, list) and not value):
            violations.append({
                "kind": "required", "field": name,
                "message": f"{entity['name']}.{name} is required and "
                           "may not be empty"})
    if from_status is None:
        from_status = data.get("previous_status",
                               data.get("_previous_status"))
    if from_status is None and data.get("status") is not None:
        cand_id = data.get("id", data.get("_id"))
        if cand_id is not None:
            for record in existing_records:
                other = _record_data(record)
                if str(other.get("id", other.get("_id", ""))) == \
                        str(cand_id) and other.get("status") is not None:
                    from_status = other["status"]
                    break
    if from_status is not None and data.get("status") is not None:
        violation = check_transition(entity, from_status, data["status"])
        if violation:
            violations.append(violation)
    return violations


# -- workflow execution ---------------------------------------------------------

def _field(node, *names):
    fields = node.get("fields", {})
    for name in names:
        if fields.get(name) not in (None, "", []):
            return fields[name]
    return None


def _as_list(value):
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _parse_retries(value, default=0):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return max(0, int(value))
    if isinstance(value, str):
        m = re.search(r"\b(\d+)\b", value)
        if m:
            return int(m.group(1))
        if re.search(r"\bonce\b", value, re.I):
            return 1
        if re.search(r"\btwice\b", value, re.I):
            return 2
        if re.search(r"\bthrice\b", value, re.I):
            return 3
    return default


def _recovery_steps(graph, value):
    """Compensation/failure field -> executable step names: a list is a
    step list; prose contributes PascalCase names that are declared
    operations (other prose is a human declaration, not a step)."""
    if isinstance(value, list):
        return [str(v) for v in value if str(v).strip()]
    if isinstance(value, str):
        known = {n["name"] for n in by_kind(graph, "operation")}
        return [w for w in re.findall(r"\b[A-Z][A-Za-z0-9]*\b", value)
                if w in known]
    return []


def run_workflow(graph, workflow_name, execute_step, inputs=None,
                 max_retries=None):
    """Execute a declared workflow with retries + failure path.

    ``execute_step(step_name, inputs)`` returns a result or raises; it
    receives a copy of inputs each call. Steps run in order; a failing
    step retries up to the declared retry count (``retry: "3"``,
    ``"recount once"`` -> 1); ``max_retries`` applies only when no
    retry field is declared (default 0). Retries are additional
    attempts. If a step still fails, compensation steps run first,
    then failure steps, one attempt each, all of them. Returns
    {workflow, trigger, status, steps:[{step, phase, attempts, status,
    error, result}], compensation_steps, failure_steps, error} with
    status completed | compensated | failed. Unknown workflow or a
    workflow with no steps raises ValueError.
    """
    node = by_name(graph, workflow_name)
    if node is None or node["kind"] != "workflow":
        raise ValueError(f"no workflow {workflow_name!r} in graph")
    steps = [str(x) for x in _as_list(_field(node, "steps", "flow"))]
    if not steps:
        raise ValueError(f"workflow {workflow_name!r} declares no steps")
    declared_retry = _field(node, "retry", "retries")
    if declared_retry is not None:
        retries = _parse_retries(declared_retry)
    elif max_retries is not None:
        retries = max(0, int(max_retries))
    else:
        retries = 0
    inputs = dict(inputs or {})

    def attempt(step, phase, allowed_retries):
        attempts, error, result = 0, None, None
        while attempts <= allowed_retries:
            attempts += 1
            try:
                result = execute_step(step, dict(inputs))
                error = None
                break
            except Exception as exc:  # step failure is workflow data
                error = f"{type(exc).__name__}: {exc}"
        return {"step": step, "phase": phase, "attempts": attempts,
                "status": "completed" if error is None else "failed",
                "error": error, "result": result}

    result = {
        "workflow": workflow_name,
        "trigger": _field(node, "trigger", "on", "when", "cadence",
                          "schedule"),
        "status": "completed", "steps": [],
        "compensation_steps": [], "failure_steps": [], "error": None,
    }
    for step in steps:
        entry = attempt(step, "main", retries)
        result["steps"].append(entry)
        if entry["status"] == "failed":
            result["error"] = entry["error"]
            for comp in _recovery_steps(
                    graph, _field(node, "compensation", "compensate",
                                  "rollback")):
                centry = attempt(comp, "compensation", 0)
                if centry["status"] == "completed":
                    centry["status"] = "compensated"
                result["compensation_steps"].append(centry)
                result["steps"].append(centry)
            for fail_step in _recovery_steps(
                    graph, _field(node, "failure", "on_failure")):
                fentry = attempt(fail_step, "failure", 0)
                result["failure_steps"].append(fentry)
                result["steps"].append(fentry)
            recovery = (result["compensation_steps"]
                        + result["failure_steps"])
            result["status"] = "compensated" if recovery and all(
                r["status"] in ("completed", "compensated")
                for r in recovery) else "failed"
            result["failure"] = _field(node, "failure", "on_failure")
            return result
    return result


# -- budgets --------------------------------------------------------------------

def _parse_limit(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str):
        m = re.search(r"([\d][\d,]*(?:\.\d+)?)", value)
        if m:
            return float(m.group(1).replace(",", ""))
    return None


def _budget_kind(metric, limit_value=None):
    low = str(metric or "").lower()
    if re.search(r"operation[_ ]count|\boperations\b|\brequests\b|"
                 r"\bcalls\b", low):
        return "operation_count"
    if re.search(r"latency|response time|cold start|duration|p95|"
                 r"\bms\b|millisecond", low) or re.search(
            r"\bms\b|millisecond", str(limit_value or ""), re.I):
        return "latency_ms"
    return None


class BudgetTracker:
    """Runtime telemetry vs declared budget nodes (W020 when blown).

    ``graph_or_budgets``: a graph dict, a list of budget nodes, one
    budget node, or plain {name, metric/measure, limit/max} dicts.
    ``clock`` returns seconds (snapshot elapsed + measure()).
    Enforceable metrics: operation counts and latency (p95/avg/max by
    metric name; see module docstring). Other metrics are reported
    unenforced in snapshot(), never faked.
    """

    def __init__(self, graph_or_budgets=None, budgets=None,
                 clock=time.monotonic):
        self._clock = clock
        self._started = clock()
        self._counts = {}
        self._latencies = {}
        self._budgets = []
        if budgets is not None:
            nodes = budgets
        elif isinstance(graph_or_budgets, dict) and \
                "nodes" in graph_or_budgets:
            nodes = by_kind(graph_or_budgets, "budget")
        elif isinstance(graph_or_budgets, (list, tuple)):
            nodes = list(graph_or_budgets)
        elif isinstance(graph_or_budgets, dict):
            nodes = [graph_or_budgets]
        else:
            nodes = []
        for node in nodes:
            if not isinstance(node, dict):
                continue
            fields = node.get("fields", node)
            metric = next((fields[k] for k in ("metric", "measure")
                           if fields.get(k) not in (None, "")), None)
            limit_value = next((fields[k] for k in
                                ("limit", "max", "maximum", "value")
                                if fields.get(k) not in (None, "")), None)
            self._budgets.append({
                "name": node.get("name", "budget"),
                "metric": metric, "limit": _parse_limit(limit_value),
                "limit_value": limit_value,
                "kind": _budget_kind(metric, limit_value),
                "node": node.get("id")
                or f"budget:{node.get('name', 'budget')}",
            })

    def record(self, operation, latency_ms=None):
        """Record one operation; returns current W020 diagnostics."""
        self._counts[operation] = self._counts.get(operation, 0) + 1
        self._counts["__total__"] = self._counts.get("__total__", 0) + 1
        if latency_ms is not None:
            self._latencies.setdefault(operation, []).append(
                float(latency_ms))
            self._latencies.setdefault("__total__", []).append(
                float(latency_ms))
        return self.check()

    def measure(self, operation):
        """Context manager timing a block via the tracker clock;
        latency is recorded even when the block raises."""
        tracker = self

        class _Measure:
            def __enter__(self):
                self.start = tracker._clock()
                return self

            def __exit__(self, *exc):
                tracker.record(
                    operation, (tracker._clock() - self.start) * 1000.0)
                return False

        return _Measure()

    def reset(self):
        self._counts, self._latencies = {}, {}
        self._started = self._clock()

    def _latency_stat(self, metric):
        lat = sorted(self._latencies.get("__total__", []))
        if not lat:
            return None
        low = str(metric or "").lower()
        if "p95" in low:
            rank = max(1, -(-95 * len(lat) // 100))  # ceil(0.95n)
            return lat[min(rank, len(lat)) - 1]
        if "avg" in low or "mean" in low or "average" in low:
            return sum(lat) / len(lat)
        return lat[-1]

    def _observed(self, budget):
        if budget["kind"] == "operation_count":
            return float(self._counts.get("__total__", 0))
        if budget["kind"] == "latency_ms":
            return self._latency_stat(budget["metric"])
        return None

    def snapshot(self):
        lat = sorted(self._latencies.get("__total__", []))
        p95 = None
        if lat:
            rank = max(1, -(-95 * len(lat) // 100))
            p95 = lat[min(rank, len(lat)) - 1]
        budgets = []
        for budget in self._budgets:
            observed = self._observed(budget)
            budgets.append(dict(
                budget, observed=observed,
                remaining=(budget["limit"] - observed)
                if budget["limit"] is not None and observed is not None
                else None,
                blown=bool(budget["limit"] is not None
                           and observed is not None
                           and observed > budget["limit"]),
                enforced=budget["kind"] is not None
                and budget["limit"] is not None,
                unsupported=budget["kind"] is None))
        return {
            "operations": self._counts.get("__total__", 0),
            "total_operations": self._counts.get("__total__", 0),
            "per_operation": {k: v for k, v in self._counts.items()
                              if k != "__total__"},
            "operation_counts": {k: v for k, v in self._counts.items()
                                 if k != "__total__"},
            "latency_ms": {
                "count": len(lat), "samples": len(lat),
                "max": lat[-1] if lat else None,
                "avg": (sum(lat) / len(lat)) if lat else None,
                "p95": p95,
            },
            "budgets": budgets,
            "elapsed_s": self._clock() - self._started,
        }

    def check(self):
        """W020 diagnostics: error when a budget is blown, warning at
        >=90% of its limit. Unenforceable metrics never appear."""
        diags = []
        for budget in self._budgets:
            if budget["kind"] is None or budget["limit"] is None:
                continue
            actual = self._observed(budget)
            if actual is None:
                continue
            if actual > budget["limit"]:
                severity, verb = "error", "blown"
            elif budget["limit"] > 0 and actual >= 0.9 * budget["limit"]:
                severity, verb = "warning", "nearly blown"
            else:
                continue
            what = (f"{actual:g} operations"
                    if budget["kind"] == "operation_count"
                    else f"latency {actual:g}ms")
            diags.append({
                "code": "W020", "severity": severity,
                "node": budget["node"], "line": None,
                "message": f"budget {budget['name']} {verb}: "
                           f"{budget['metric']} limit "
                           f"{budget['limit']:g}, actual {what}",
                "impact": ["declared performance/cost budget is "
                           "not being met in production"],
                "repair": "Profile the slowest/most frequent "
                          "operations, or raise the budget "
                          "deliberately in the graph.",
            })
        return diags
