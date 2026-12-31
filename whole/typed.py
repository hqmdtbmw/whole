"""Typed semantics for Whole v0.3: field types, effects, invariants.

Syntax (backward compatible -- untyped fields keep working everywhere):

    entity Product {
      fields: [sku: Text unique, price: Money, stock: Quantity,
               slot: TimeRange, email: Email, phone: Phone,
               status: Status]
    }
    operation SellItem {
      input: [product: Product, quantity: Quantity, customer: Text]
      effect: "create Order with status placed; decrement Product.stock by quantity"
    }

The parser keeps ``fields``/``input`` as plain name lists (every existing
consumer keeps working) and records types alongside the node as
``field_types`` / ``input_types`` dicts plus ``field_modifiers`` /
``input_modifiers`` (e.g. ``unique``). This module is the one place that
knows the type vocabulary, how to validate/coerce a value, how a
TimeRange interval overlaps, which invariants an entity declares
(uniqueness, non-overlap, never-negative), and how to read the effect
grammar:

    create <Entity> [with status <state>]
    move <Entity> to <state>          mark <Entity> <state-or-flag>
    cancel <Entity>
    increment|decrement <Entity>.<field> by <input-or-number>
    set <Entity>.<field> to <input-or-literal>
    append <input-or-literal> to <Entity>.<field>

Clauses are separated by ``;`` (``and`` before a known verb also works,
so legacy prose like "charge the price and mark Booking paid" still
reads). A TimeRange value is ``"10:00-11:00"``, an ISO interval
``"2026-01-01T10:00/2026-01-01T11:00"``, a ``{"start":..., "end":...}``
dict, or a lone start (``"10:00"``) whose length comes from a sibling
``duration``/``duration_minutes`` field in minutes, defaulting to 60.
Intervals are half-open: 10:00-11:00 and 11:00-12:00 do not overlap.
"""
import re
from datetime import date, datetime, time, timedelta

# Canonical type -> aliases. Entity/actor names are also valid types
# (references); the checker resolves those against the graph.
TYPES = {
    "Text": ("String", "Str"),
    "Money": (),
    "Quantity": ("Qty",),
    "Integer": ("Int",),
    "Decimal": ("Float", "Number"),
    "Boolean": ("Bool",),
    "Date": (),
    "Time": (),
    "DateTime": ("Datetime", "Timestamp"),
    "TimeRange": ("Interval", "Slot"),
    "Duration": (),
    "Email": (),
    "Phone": (),
    "Url": ("URL", "URI"),
    "Id": ("ID", "UUID", "Uuid"),
    "Status": ("State",),
    "File": ("Attachment",),
    "Enum": (),
}
_ALIASES = {}
for _canon, _aliases in TYPES.items():
    _ALIASES[_canon.lower()] = _canon
    for _a in _aliases:
        _ALIASES[_a.lower()] = _canon

NUMERIC_TYPES = {"Money", "Quantity", "Integer", "Decimal", "Duration"}
NONNEG_TYPES = {"Quantity", "Duration"}  # never below zero, by type
MODIFIERS = {"unique", "required", "optional", "nonneg", "non_negative",
             "public", "shared", "private", "owner_only", "computed"}
DEFAULT_SLOT_MINUTES = 60

TERMINAL_STATES = ["cancelled", "canceled", "void", "deleted", "archived",
                   "no_show", "discharged"]

_SPEC_RE = re.compile(
    r"^([A-Za-z_][\w]*)\s*(?:\?\s*)?(?::\s*([A-Za-z_][\w]*(?:<[^>]+>|\[[^\]]+\])?)\s*(\?)?"
    r"((?:\s+[A-Za-z_][\w]*)*))?$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PHONE_RE = re.compile(r"^\+?[\d][\d\s\-()]{5,}$")
_URL_RE = re.compile(r"^[a-zA-Z][\w+.-]*://\S+$")
_TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$")


def canonical_type(name, known_refs=()):
    """Canonical type name, a declared entity/actor name, or None."""
    if not name:
        return None
    text = str(name).strip()
    if text.lower().startswith("enum["):
        return text  # Enum[a, b] carries its values; primitives validates
    m = re.fullmatch(r"[Ll]ist<(.+)>", text)
    if m:
        inner = canonical_type(m.group(1).strip(), known_refs)
        return f"List<{inner}>" if inner else None
    if text.lower() in _ALIASES:
        return _ALIASES[text.lower()]
    for ref in known_refs:
        if ref.lower() == text.lower():
            return ref
    return None


def parse_field_spec(item):
    """'sku: Text unique' -> ('sku', 'Text', ['unique']); 'sku' -> (name, None, [])."""
    text = str(item).strip().strip('"')
    m = _SPEC_RE.match(text)
    if not m:
        return text, None, []
    name, type_name, optional, modifiers = m.groups()
    mods = [w.lower() for w in (modifiers or "").split()]
    if optional or text.split(":")[0].strip().endswith("?"):
        mods.append("optional")
    return name, type_name, mods


def _specs_from(node, key, types_key, modifiers_key):
    names, types, modifiers = [], {}, {}
    raw = node.get("fields", {}).get(key)
    for item in (raw if isinstance(raw, list) else [raw] if raw else []):
        name, type_name, mods = parse_field_spec(item)
        names.append(name)
        if type_name:
            types[name] = type_name
        if mods:
            modifiers[name] = mods
    # Parser-recorded types win; hand-built graphs may carry either form.
    _types = node.get(types_key)
    for name, type_name in (_types.items() if isinstance(_types, dict) else []):
        types[name] = type_name
        if name not in names:
            names.append(name)
    _mods = node.get(modifiers_key)
    for name, mods in (_mods.items() if isinstance(_mods, dict) else []):
        modifiers[name] = list(mods)
    return names, types, modifiers


def field_names(entity):
    return _specs_from(entity, "fields", "field_types", "field_modifiers")[0]


def field_types(entity, known_refs=()):
    """{field: canonical-or-raw type} for declared typed fields."""
    _, types, _ = _specs_from(entity, "fields", "field_types", "field_modifiers")
    return {k: canonical_type(v, known_refs) or v for k, v in types.items()}


def field_modifiers(entity):
    return _specs_from(entity, "fields", "field_types", "field_modifiers")[2]


def input_names(operation):
    return _specs_from(operation, "input", "input_types", "input_modifiers")[0]


def input_types(operation, known_refs=()):
    _, types, _ = _specs_from(operation, "input", "input_types", "input_modifiers")
    return {k: canonical_type(v, known_refs) or v for k, v in types.items()}


# ---------------------------------------------------------------- values

def _number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        cleaned = value.strip().replace(",", "")
        cleaned = re.sub(r"^[^\d.\-]+", "", cleaned)  # currency prefix
        try:
            return float(cleaned) if cleaned not in ("", "-", ".") else None
        except ValueError:
            return None
    return None


def _as_int_if_whole(value):
    return int(value) if isinstance(value, float) and value.is_integer() else value


def parse_time_range(value, duration_minutes=None, day=None):
    """Interval as (start, end) datetimes, or None if unparseable.

    Accepts dict {start, end|duration}, "A-B" / "A/B" / "A..B" where A/B
    are HH:MM or ISO datetimes, or a lone start plus duration (sibling
    duration field, else DEFAULT_SLOT_MINUTES). ``day`` (a Date value)
    anchors bare HH:MM times so different days never overlap.
    """
    if isinstance(value, dict):
        start = value.get("start") or value.get("from") or value.get("begin")
        end = value.get("end") or value.get("to") or value.get("until")
        dur = value.get("duration", value.get("duration_minutes",
                                              duration_minutes))
        if start is None:
            return None
        if end is not None:
            return parse_time_range(f"{start}/{end}", day=day)
        return parse_time_range(start, duration_minutes=dur, day=day)
    if value is None:
        return None
    text = str(value).strip()
    parts = re.split(r"\s*(?:\.\.|\/|\s-\s|(?<=\d)-(?=\d{1,2}:))\s*", text)
    parts = [p for p in parts if p]
    if len(parts) == 2:
        start = _parse_moment(parts[0], day)
        end = _parse_moment(parts[1], day)
        if start is None or end is None:
            return None
        if end <= start and _TIME_RE.match(parts[1].strip()):
            end += timedelta(days=1)  # 23:00-01:00 crosses midnight
        return (start, end) if end > start else None
    if len(parts) == 1:
        start = _parse_moment(parts[0], day)
        if start is None:
            return None
        minutes = _number(duration_minutes)
        if minutes is None or minutes <= 0:
            minutes = DEFAULT_SLOT_MINUTES
        return start, start + timedelta(minutes=float(minutes))
    return None


def _parse_moment(text, day=None):
    text = str(text).strip()
    m = _TIME_RE.match(text)
    if m:
        base = date(2000, 1, 1)
        if day:
            try:
                base = date.fromisoformat(str(day)[:10])
            except ValueError:
                pass
        try:
            return datetime.combine(
                base, time(int(m.group(1)), int(m.group(2)),
                           int(m.group(3) or 0)))
        except ValueError:
            return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


def intervals_overlap(a, b):
    """Half-open overlap: touching endpoints do not overlap."""
    return bool(a and b and a[0] < b[1] and b[0] < a[1])


def validate_value(type_name, value, known_refs=()):
    """(ok, coerced, message). Coercion: numeric strings -> numbers,
    'true'/'false' -> bool; everything else passes through as-is."""
    canon = canonical_type(type_name, known_refs)
    if canon is None:
        return True, value, ""  # unknown type is the checker's problem
    if value in (None, ""):
        return False, value, "value is required"
    if canon.startswith("List<"):
        inner = canon[5:-1]
        items = value if isinstance(value, list) else [value]
        coerced = []
        for item in items:
            ok, item_value, msg = validate_value(inner, item, known_refs)
            if not ok:
                return False, value, msg
            coerced.append(item_value)
        return True, coerced, ""
    if canon in NUMERIC_TYPES:
        num = _number(value)
        if num is None:
            return False, value, f"expected a {canon} number, got {value!r}"
        if canon in ("Integer", "Quantity", "Duration") and float(num) != int(num):
            if canon == "Integer":
                return False, value, f"expected a whole number, got {value!r}"
        if canon in NONNEG_TYPES and num < 0:
            return False, value, f"{canon} cannot be negative, got {value!r}"
        return True, _as_int_if_whole(num), ""
    if canon == "Boolean":
        if isinstance(value, bool):
            return True, value, ""
        if str(value).strip().lower() in ("true", "yes", "1"):
            return True, True, ""
        if str(value).strip().lower() in ("false", "no", "0"):
            return True, False, ""
        return False, value, f"expected true or false, got {value!r}"
    text = str(value).strip()
    if canon == "Email" and not _EMAIL_RE.match(text):
        return False, value, f"expected an email address, got {value!r}"
    if canon == "Phone" and not _PHONE_RE.match(text):
        return False, value, f"expected a phone number, got {value!r}"
    if canon == "Url" and not _URL_RE.match(text):
        return False, value, f"expected a URL like https://…, got {value!r}"
    if canon == "Date":
        try:
            date.fromisoformat(text[:10])
        except ValueError:
            return False, value, f"expected a date YYYY-MM-DD, got {value!r}"
    if canon == "Time" and not _TIME_RE.match(text):
        return False, value, f"expected a time HH:MM, got {value!r}"
    if canon == "DateTime" and _parse_moment(text) is None:
        return False, value, f"expected an ISO datetime, got {value!r}"
    if str(canon).lower().startswith("enum["):
        from .primitives import validate_enum_value
        return validate_enum_value(canon, value)
    if canon == "File":
        # metadata dict or a bare filename; policy checks live in
        # whole.primitives.validate_file_metadata
        if isinstance(value, dict):
            if not value.get("name"):
                return False, value, "file metadata needs a name"
        elif not text:
            return False, value, "expected a file name or metadata"
    if canon == "TimeRange" and parse_time_range(value) is None:
        return False, value, (f"expected a time range like 10:00-11:00, "
                              f"got {value!r}")
    return True, value, ""


# ------------------------------------------------------------ invariants

def _invariants(entity):
    raw = entity.get("fields", {}).get("invariant")
    if raw is None:
        return []
    return [str(i) for i in (raw if isinstance(raw, list) else [raw])]


def _named_fields(invariant, names):
    low = invariant.lower()
    return [n for n in names
            if re.search(r"\b" + "[ _]".join(re.escape(p)
                                               for p in n.lower().split("_"))
                         + r"\b", low)]


def invariant_specs(entity, known_refs=()):
    """Executable invariants declared by an entity:

    {unique_fields: [...], nonneg_fields: [...],
     overlap: {time_field, scope_fields, duration_field} | None}
    Derived from field modifiers, field types (Quantity/Duration are
    never negative) and invariant prose ("sku is unique", "stock never
    goes below zero", "no two confirmed bookings overlap for one barber").
    """
    names = field_names(entity)
    types = field_types(entity, known_refs)
    modifiers = field_modifiers(entity)
    unique, nonneg, overlap = [], [], None

    for name in names:
        if "unique" in modifiers.get(name, []) and name not in unique:
            unique.append(name)
        if types.get(name) in NONNEG_TYPES or \
                {"nonneg", "non_negative"} & set(modifiers.get(name, [])):
            if name not in nonneg:
                nonneg.append(name)

    time_field = next((n for n in names if types.get(n) == "TimeRange"), None) \
        or next((n for n in names if n.lower() in ("slot", "time_range",
                                                   "timerange")), None)
    duration_field = next((n for n in names
                           if n.lower() in ("duration", "duration_minutes")
                           or types.get(n) == "Duration"), None)

    for invariant in _invariants(entity):
        if invariant.strip().lower().startswith("composite:"):
            continue  # composite clauses enforced by whole.query
        low = invariant.lower()
        named = _named_fields(invariant, names)
        if "unique" in low or "duplicate" in low:
            for name in named:
                if name not in unique:
                    unique.append(name)
        if re.search(r"never (goes |go )?(below zero|negative)|"
                     r"not negative|>= ?0|at least zero", low):
            for name in named:
                if name not in nonneg:
                    nonneg.append(name)
        if "overlap" in low or "no two" in low:
            scope = [n for n in named
                     if n not in (time_field, duration_field, "status")]
            if not scope:
                # "for one barber" / "per doctor" names the scope even
                # when the field is e.g. barber_id.
                m = re.search(r"\b(?:for|per)\s+(?:one\s+|each\s+|a\s+)?(\w+)", low)
                if m:
                    scope = [n for n in names
                             if n.lower().startswith(m.group(1))
                             and n not in (time_field, duration_field)]
            temporal = time_field or next(
                (n for n in names if types.get(n) in ("Time", "DateTime")
                 or n.lower() in ("time", "starts_at", "start")), None)
            overlap = {"time_field": temporal, "scope_fields": scope,
                       "duration_field": duration_field}
    return {"unique_fields": unique, "nonneg_fields": nonneg,
            "overlap": overlap}


def _record_interval(entity, record, spec):
    time_field = spec["time_field"]
    if not time_field or record.get(time_field) in (None, ""):
        return None
    types = field_types(entity)
    day_field = next((n for n in field_names(entity)
                      if types.get(n) == "Date" or n.lower() in ("day", "date")),
                     None)
    duration = record.get(spec["duration_field"]) if spec["duration_field"] else None
    return parse_time_range(record.get(time_field), duration_minutes=duration,
                            day=record.get(day_field) if day_field else None)


def check_invariants(entity, candidate, existing, known_refs=(),
                     terminal_states=TERMINAL_STATES, exclude_id=None):
    """First invariant violation for candidate vs existing records, or None.

    existing/candidate are plain data dicts (status included). Terminal
    records (cancelled/archived/...) free uniqueness and overlap.
    Returns {"kind": unique|overlap|nonneg, "field":..., "message":...}.
    """
    specs = invariant_specs(entity, known_refs)
    for name in specs["nonneg_fields"]:
        num = _number(candidate.get(name))
        if num is not None and num < 0:
            return {"kind": "nonneg", "field": name,
                    "message": f"{entity['name']}.{name} cannot go below "
                               f"zero (would be {_as_int_if_whole(num):g})"}
    if str(candidate.get("status", "")) in terminal_states:
        return None  # terminal records free uniqueness/overlap guards
    active = [r for r in existing
              if str(r.get("status", "")) not in terminal_states
              and not (exclude_id is not None
                       and str(r.get("_id", r.get("id", ""))) == str(exclude_id))]
    for name in specs["unique_fields"]:
        value = candidate.get(name)
        if value in (None, ""):
            continue
        if any(str(r.get(name, "")) == str(value) for r in active):
            return {"kind": "unique", "field": name,
                    "message": f"{entity['name']}.{name} {value!r} already "
                               f"exists ({name} is unique)"}
    spec = specs["overlap"]
    if spec and spec["time_field"]:
        interval = _record_interval(entity, candidate, spec)
        if interval:
            for rec in active:
                if any(str(rec.get(s, "")) != str(candidate.get(s, ""))
                       for s in spec["scope_fields"]
                       if candidate.get(s) not in (None, "")):
                    continue
                if intervals_overlap(interval,
                                     _record_interval(entity, rec, spec)):
                    scope = "+".join(spec["scope_fields"]) or "same scope"
                    return {"kind": "overlap", "field": spec["time_field"],
                            "message": f"{entity['name']} "
                                       f"{candidate.get(spec['time_field'])!r} "
                                       f"overlaps an existing record "
                                       f"({scope}); never double-booked"}
    return None


# ---------------------------------------------------------------- effects

_VERBS = ("create", "move", "mark", "cancel", "increment", "decrement",
          "set", "append")
_CLAUSE_SPLIT = re.compile(
    r";|\band\s+(?=(?:" + "|".join(_VERBS) + r")\b)", re.I)
_MUTATION_RE = re.compile(
    r"\b(increment|decrement|set)\s+([A-Za-z_]\w*)\.([A-Za-z_]\w*)\s+"
    r"(?:by|to)\s+(\S+)", re.I)
_MUTATION_OF_RE = re.compile(
    r"\b(increment|decrement)\s+([A-Za-z_]\w*)\s+of\s+([A-Za-z_]\w*)\s+"
    r"by\s+(\S+)", re.I)
_APPEND_RE = re.compile(
    r"\bappend\s+(\S+)\s+to\s+([A-Za-z_]\w*)\.([A-Za-z_]\w*)", re.I)
_CREATE_RE = re.compile(r"\bcreate\s+(?:a\s+|an\s+|the\s+|new\s+)?([A-Za-z_]\w*)", re.I)
_MOVE_RE = re.compile(r"\bmove\s+([A-Za-z_]\w*)\s+to\s+([A-Za-z_]\w*)", re.I)
_MARK_RE = re.compile(r"\bmark\s+([A-Za-z_]\w*)\s+([A-Za-z_]\w*)", re.I)
_CANCEL_RE = re.compile(r"\bcancel\s+(?:the\s+)?([A-Za-z_]\w*)", re.I)


def parse_effects(effect, entity_names=()):
    """Effect text -> ordered executable clauses (dicts).

    Each clause: {verb, entity, field, expr, to_state, initial_status}
    with irrelevant keys None. Unrecognised prose clauses are skipped
    (legacy effects stay audited events); entity names are matched
    case-insensitively against declared entities when given, otherwise
    taken as written so the checker can flag undeclared targets.
    """
    text = "" if effect is None else str(effect)
    by_lower = {n.lower(): n for n in entity_names}

    def entity_name(raw):
        return by_lower.get(raw.lower(), raw if not entity_names else None)

    clauses = []
    for part in _CLAUSE_SPLIT.split(text):
        part = part.strip(" ,")
        if not part:
            continue
        m = _APPEND_RE.search(part)
        if m and entity_name(m.group(2)):
            clauses.append({"verb": "append", "entity": entity_name(m.group(2)),
                            "field": m.group(3), "expr": m.group(1).strip(","),
                            "to_state": None, "initial_status": None})
            continue
        m = _MUTATION_RE.search(part) or _MUTATION_OF_RE.search(part)
        if m:
            verb = m.group(1).lower()
            if _MUTATION_OF_RE.search(part) and "." not in part.split("by")[0]:
                field, entity, expr = m.group(2), m.group(3), m.group(4)
            else:
                entity, field, expr = m.group(2), m.group(3), m.group(4)
            if entity_name(entity):
                clauses.append({"verb": verb, "entity": entity_name(entity),
                                "field": field, "expr": expr.strip(","),
                                "to_state": None, "initial_status": None})
            continue
        m = _CREATE_RE.search(part)
        if m and entity_name(m.group(1)):
            status = re.search(r"\b(?:with\s+)?status\s+(\w+)", part, re.I)
            clauses.append({"verb": "create", "entity": entity_name(m.group(1)),
                            "field": None, "expr": None, "to_state": None,
                            "initial_status": status.group(1) if status else None})
            continue
        m = _MOVE_RE.search(part)
        if m and entity_name(m.group(1)):
            clauses.append({"verb": "move", "entity": entity_name(m.group(1)),
                            "field": None, "expr": None,
                            "to_state": m.group(2), "initial_status": None})
            continue
        m = _MARK_RE.search(part)
        if m and entity_name(m.group(1)):
            clauses.append({"verb": "mark", "entity": entity_name(m.group(1)),
                            "field": None, "expr": None,
                            "to_state": m.group(2), "initial_status": None})
            continue
        m = _CANCEL_RE.search(part)
        if m and entity_name(m.group(1)):
            clauses.append({"verb": "cancel", "entity": entity_name(m.group(1)),
                            "field": None, "expr": None,
                            "to_state": "cancelled", "initial_status": None})
    return clauses


def resolve_expr(expr, inputs):
    """Input name -> its value; number -> number; true/false -> bool;
    anything else is a literal token (e.g. a status name)."""
    if expr is None:
        return None
    text = str(expr).strip().strip(",").strip('"').strip("'")
    if text in inputs:
        return inputs[text]
    num = _number(text)
    if num is not None and re.fullmatch(r"-?\d+(?:\.\d+)?", text):
        return _as_int_if_whole(num)
    if text.lower() in ("true", "false"):
        return text.lower() == "true"
    return text


def apply_mutation(clause, record, inputs):
    """New field value for increment/decrement/set/append on a record
    dict, or raise ValueError with a human message. Pure: caller checks
    invariants against the would-be record before committing."""
    verb, field = clause["verb"], clause["field"]
    value = resolve_expr(clause["expr"], inputs)
    if verb in ("increment", "decrement"):
        amount = _number(value)
        if amount is None:
            raise ValueError(f"{verb} amount {clause['expr']!r} is not a number")
        current = _number(record.get(field))
        if current is None:
            raise ValueError(f"{clause['entity']}.{field} has no numeric "
                             f"value to {verb} (got {record.get(field)!r})")
        delta = amount if verb == "increment" else -amount
        return _as_int_if_whole(current + delta)
    if verb == "set":
        return value
    if verb == "append":
        current = record.get(field)
        if current in (None, ""):
            return [value]
        if isinstance(current, list):
            return current + [value]
        return [current, value]
    raise ValueError(f"not a mutation verb: {verb}")
