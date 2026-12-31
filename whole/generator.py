"""Whole Web generator: generic lowering from any Whole graph + manifests.

One operation declaration generates: the human UI action, the API spec,
and the MCP tool manifest. Same permission, same validation, same audit.

Generic lowering rules (no product shape is baked in):
- Entities become data sections: an add form built from the declared
  fields (a lifecycle select for status/state) plus a table of records.
  Records persist in localStorage under whole:<Product>:<Entity>.
- Operations become executable actions: an input form from the declared
  inputs, required-input validation, actor permission (the selected
  actor must be the declared actor or extend it), success/failure
  messages from the declared effect/failure, and an audit entry.
  An input whose name matches an entity (booking -> Booking) renders
  as a record picker. When the effect says "create <Entity>", running
  the operation adds a record built from the input values (plus any
  remaining entity fields, offered as optional inputs). "move <Entity>
  to <state>" and "mark <Entity> <state>" transition the picked record.
  Any other effect records an audited event.
- Typed fields (sku: Text unique, stock: Quantity, slot: TimeRange)
  drive form controls (number/email/date/...), value validation, and
  invariant enforcement in the generated JS: uniqueness, true
  time-interval overlap (half-open, scoped e.g. per barber), and
  never-negative quantities. Multi-effect operations
  ("create Order ...; decrement Product.stock by quantity") preflight
  every clause before mutating anything, so an oversell rejects the
  whole operation -- no order, stock untouched, never negative.
- Duplicate guard, derived from the entity invariant: if an invariant
  declares uniqueness ("unique"/"duplicate"), the fields it names are
  the guard keys; if it declares non-overlap ("no two"/"overlap"), the
  operation's full input combination is the guard key. A second active
  record with the same guard values is rejected with the declared
  failure — never double-booked, never double-created. Cancel-like
  lifecycle states (cancelled/void/archived/...) free the guard.
  Entities with no such invariant allow repeats (e.g. selling the same
  item twice is legitimate).
- Journeys become navigation + sections showing steps and the declared
  empty/error/offline branches. Design tokens (background/ink/accent/
  font) drive the UI. Policies, consent, workflow, budget, integration,
  surface and unknown nodes render in a rules section.
- Offline: a banner shows connectivity; operations run locally
  (local-first) and queue in localStorage, reconciling (audited) on
  reconnect. The audit log persists in localStorage.

All graph text is escaped (html.escape for markup, JSON with </ neutralised
for the embedded config); design tokens are allow-list sanitised so graph
text cannot inject CSS.
"""
import html
import json
import re
from .parser import by_kind
from . import typed as _typed
# --- whole components (v0.6 Lane 7): skins + component system ---
from . import components as _components
from . import query as _query
from . import money as _money
from .identity_ui import identity_fragment as _identity_fragment

TERMINAL_STATES = ["cancelled", "canceled", "void", "deleted", "archived",
                   "no_show", "discharged"]
CANCEL_STATES = ["cancelled", "canceled", "void", "archived"]
_GUARD_NARROW = ("unique", "duplicate")       # guard on fields the invariant names
_GUARD_COMBO = ("no two", "overlap")          # guard on the full input combination


def _list(value):
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _text(value):
    return "" if value is None else str(value)


# rc2 perf: humanize/plural run per nav link, section and field
# control (tens of thousands of calls at 10k nodes) over a far smaller
# set of distinct names. Memoised on the text form; bounded wholesale.
_HUMANIZE_CACHE = {}
_PLURAL_CACHE = {}
_NAME_CACHE_CAP = 32768


def humanize(name):
    """BookHaircut -> 'Book haircut'; choose_slot -> 'Choose slot'."""
    text = _text(name)
    hit = _HUMANIZE_CACHE.get(text)
    if hit is not None:
        return hit
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text).replace("_", " ")
    spaced = spaced.strip().lower()
    out = spaced[:1].upper() + spaced[1:] if spaced else spaced
    if len(_HUMANIZE_CACHE) >= _NAME_CACHE_CAP:
        _HUMANIZE_CACHE.clear()
    _HUMANIZE_CACHE[text] = out
    return out


def plural(name):
    word = _text(name).lower()
    hit = _PLURAL_CACHE.get(word)
    if hit is not None:
        return hit
    if re.search(r"[^aeiou]y$", word):
        out = word[:-1] + "ies"
    elif re.search(r"(s|x|ch|sh)$", word):
        out = word + "es"
    else:
        out = word + "s"
    if len(_PLURAL_CACHE) >= _NAME_CACHE_CAP:
        _PLURAL_CACHE.clear()
    _PLURAL_CACHE[word] = out
    return out


# rc2 perf: canonical_type re-derivation. With entity refs it scans
# the ref list linearly for non-alias types; without refs it still
# re-runs its regex/alias checks per field control. Both forms are
# pure in (type_name, refs), so memoise: plain by type name, ref form
# by (id(refs list), type name) holding a reference to the list so
# its id cannot be reused by a different list while cached (same
# convention as the parse_effect cache below). Bounded wholesale.
_CANON_PLAIN_CACHE = {}
_CANON_REF_CACHE = {}      # (id(refs), type_name) -> (refs_ref, result)
_CANON_CACHE_CAP = 20000


def _canon_plain(type_name):
    if not isinstance(type_name, str):
        return _typed.canonical_type(type_name)
    if type_name in _CANON_PLAIN_CACHE:
        return _CANON_PLAIN_CACHE[type_name]
    out = _typed.canonical_type(type_name)
    if len(_CANON_PLAIN_CACHE) >= _CANON_CACHE_CAP:
        _CANON_PLAIN_CACHE.clear()
    _CANON_PLAIN_CACHE[type_name] = out
    return out


def _canon_refs(type_name, entity_names):
    if not isinstance(type_name, str):
        return _typed.canonical_type(type_name, entity_names)
    key = (id(entity_names), type_name)
    hit = _CANON_REF_CACHE.get(key)
    if hit is not None and hit[0] is entity_names:
        return hit[1]
    out = _typed.canonical_type(type_name, entity_names)
    if len(_CANON_REF_CACHE) >= _CANON_CACHE_CAP:
        _CANON_REF_CACHE.clear()
    _CANON_REF_CACHE[key] = (entity_names, out)
    return out


def _typed_specs(node, key, types_key, modifiers_key, refs,
                 canon_cache=None):
    """(names, canonical types, modifiers) in one _specs_from pass.

    Exactly typed.field_names + typed.field_types/input_types +
    typed.field_modifiers, which each re-parse every field spec;
    callers that need two or three of them paid that 2-3x per node.
    ``canon_cache`` (dict type_name -> canonical-or-raw) may be
    shared across one graph pass; results are identical either way.
    """
    names, raw_types, modifiers = _typed._specs_from(
        node, key, types_key, modifiers_key)
    types = {}
    for name, type_name in raw_types.items():
        if canon_cache is not None and type_name in canon_cache:
            types[name] = canon_cache[type_name]
            continue
        canon = _canon_refs(type_name, refs) or type_name
        if canon_cache is not None:
            canon_cache[type_name] = canon
        types[name] = canon
    return names, types, modifiers


# parse_effect cache (perf lane): typed.parse_effects rebuilds a
# lower-name -> entity map from entity_names on every call, which is
# O(entities) per operation -- quadratic on large graphs. Results are
# cached per (entity-name set, effect): lists with equal contents
# share entries (manifests/_config/simulator each build their own list
# for the same graph), resolved once per new list object and then by
# identity. Lists are treated as immutable while cached (references
# are held so ids cannot be reused by different lists). Results are
# copied out so callers cannot mutate cached entries. Bounded:
# cleared wholesale past the cap.
_PARSE_EFFECT_CACHE = {}
_PARSE_EFFECT_CACHE_CAP = 20000
_PARSE_EFFECT_LISTS = []   # [(names_tuple, canonical_list)]
_PARSE_EFFECT_ALIAS = {}   # id(list) -> (list_ref, canonical_id)
# rc2 perf: canonical_id -> (canonical_list, {lower: declared name}).
# A cache miss used to hand typed.parse_effects the full entity list,
# which rebuilds that lower-name map (O(entities)) on every call --
# and on large graphs nearly every effect is distinct ("create
# Item{i}"), so the result cache almost never hits and the map
# rebuild was the top hotspot in both simulate and build at 10k
# nodes (benchmark/PERF-RC2.md). parse_effects only ever looks up
# identifier tokens captured from the effect text, so a miss now
# passes just the declared names whose lower form appears as a token
# in the effect, resolved through this once-built map: identical
# clauses, O(effect tokens) instead of O(entities). A sentinel keeps
# "entities declared but none mentioned" distinct from "no entities
# declared" (the latter takes names as written).
_PARSE_EFFECT_LOWER = {}
_EFFECT_TOKEN_RE = re.compile(r"[A-Za-z_]\w*")
_NO_CANDIDATE = ["\x00whole:no-entity-mentioned"]


def _parse_effect_cache_id(entity_names):
    alias = _PARSE_EFFECT_ALIAS.get(id(entity_names))
    if alias is not None and alias[0] is entity_names:
        return alias[1]
    names_tuple = tuple(entity_names)
    for known_tuple, canonical in _PARSE_EFFECT_LISTS:
        if known_tuple == names_tuple:
            _PARSE_EFFECT_ALIAS[id(entity_names)] = (
                entity_names, id(canonical))
            return id(canonical)
    _PARSE_EFFECT_LISTS.append((names_tuple, entity_names))
    _PARSE_EFFECT_ALIAS[id(entity_names)] = (
        entity_names, id(entity_names))
    return id(entity_names)


def _copy_effect(out):
    clauses = [dict(c) for c in out["effects"]]
    return {"creates": out["creates"], "target": out["target"],
            "to_state": out["to_state"],
            "initial_status": out["initial_status"],
            "effects": clauses,
            "mutations": [c for c in clauses if c["verb"] in
                          ("increment", "decrement", "set", "append")]}


def parse_effect(effect, entity_names):
    """Read the executable intent out of a declared effect string.

    Backward-compatible summary (creates/target/to_state/initial_status)
    plus the full ordered ``effects`` clause list and ``mutations``
    (increment/decrement/set/append) from whole.typed.parse_effects.
    Only entity names declared in the graph are recognised.
    """
    key = None
    if isinstance(effect, str):
        cache_id = _parse_effect_cache_id(entity_names)
        key = (cache_id, effect)
        hit = _PARSE_EFFECT_CACHE.get(key)
        if hit is not None:
            return _copy_effect(hit)
        if entity_names:
            entry = _PARSE_EFFECT_LOWER.get(cache_id)
            if entry is None:
                # Later duplicates win, as in typed.parse_effects.
                entry = (entity_names,
                         {n.lower(): n for n in entity_names})
                _PARSE_EFFECT_LOWER[cache_id] = entry
            by_lower = entry[1]
            candidates = [by_lower[token] for token in
                          {t.lower() for t in
                           _EFFECT_TOKEN_RE.findall(effect)}
                          if token in by_lower]
            clauses = _typed.parse_effects(
                effect, candidates or _NO_CANDIDATE)
        else:
            clauses = _typed.parse_effects(effect, entity_names)
    else:
        clauses = _typed.parse_effects(effect, entity_names)
    out = {"creates": None, "target": None, "to_state": None,
           "initial_status": None, "effects": clauses,
           "mutations": [c for c in clauses if c["verb"] in
                         ("increment", "decrement", "set", "append")]}
    for clause in clauses:
        if clause["verb"] == "create" and out["creates"] is None:
            out["creates"] = clause["entity"]
            out["initial_status"] = clause["initial_status"]
        elif clause["verb"] in ("move", "mark", "cancel") \
                and out["target"] is None:
            out["target"] = clause["entity"]
            out["to_state"] = clause["to_state"]
    if key is not None:
        if len(_PARSE_EFFECT_CACHE) >= _PARSE_EFFECT_CACHE_CAP:
            _PARSE_EFFECT_CACHE.clear()
            _PARSE_EFFECT_LISTS.clear()
            _PARSE_EFFECT_ALIAS.clear()
            _PARSE_EFFECT_LOWER.clear()
        _PARSE_EFFECT_CACHE[key] = out
        return _copy_effect(out)
    return out


def guard_keys(operation, entity, field_names=None):
    """Duplicate-guard keys for a create operation, from the invariant.

    None means repeats are allowed. See module docstring for the rule.
    ``field_names`` may carry the entity's already-derived field names
    (rc2 perf: _config derives them once per entity instead of once
    per create operation); identical result either way.
    """
    if entity is None:
        return None
    invariants = [_text(i).lower()
                  for i in _list(entity["fields"].get("invariant"))]
    inputs = [str(i) for i in _list(operation["fields"].get("input"))]
    for invariant in invariants:
        if any(p in invariant for p in _GUARD_NARROW):
            # only fields named by this uniqueness invariant itself
            named = [f for f in (field_names if field_names is not None
                                 else _typed.field_names(entity))
                     if re.search(r"\b" + re.escape(f.lower()) + r"\b",
                                  invariant)
                     and f in inputs]
            return named or inputs
    if any(p in invariant for invariant in invariants for p in _GUARD_COMBO):
        return inputs
    return None


def _json_schema_type(type_name):
    canon = _canon_plain(type_name) or type_name
    if canon in ("Money", "Decimal", "Quantity"):
        return {"type": "number"}
    if canon in ("Integer", "Duration"):
        return {"type": "integer"}
    if canon == "Boolean":
        return {"type": "boolean"}
    if canon and canon.startswith("List<"):
        return {"type": "array",
                "items": _json_schema_type(canon[5:-1])}
    schema = {"type": "string"}
    fmt = {"Email": "email", "Url": "uri", "Date": "date",
           "Time": "time", "DateTime": "date-time"}.get(canon)
    if fmt:
        schema["format"] = fmt
    if canon == "TimeRange":
        schema["description"] = "time interval, e.g. 10:00-11:00"
        schema["pattern"] = r"^\\d{1,2}:\\d{2}(-\\d{1,2}:\\d{2})?$"
    if canon:
        schema["x-whole-type"] = canon
    return schema


def manifests(graph):
    entities = by_kind(graph, "entity")
    entity_names = [e["name"] for e in entities]
    by_entity = {e["name"]: e for e in entities}
    ops = by_kind(graph, "operation")
    mcp_tools, api = [], []
    created_types_cache = {}
    canon_cache = {}
    for op in ops:
        inputs, in_types, _ = _typed_specs(
            op, "input", "input_types", "input_modifiers",
            entity_names, canon_cache)
        effect = parse_effect(op["fields"].get("effect"), entity_names)
        created = by_entity.get(effect["creates"]) if effect["creates"] else None
        if created and created["name"] not in created_types_cache:
            created_types_cache[created["name"]] = _typed_specs(
                created, "fields", "field_types", "field_modifiers",
                entity_names, canon_cache)[1]
        created_types = created_types_cache.get(
            created["name"], {}) if created else {}
        properties = {}
        for i in inputs:
            type_name = in_types.get(i) or created_types.get(i)
            properties[i] = _json_schema_type(type_name) if type_name \
                else {"type": "string"}
        money_rules, _money_errors = _money.money_rules(op)
        mcp_tools.append({
            **({"money_rules": money_rules} if money_rules else {}),
            "name": op["name"],
            "description": _text(op["fields"].get("effect")),
            "actor": op["fields"].get("actor"),
            "input": inputs,
            "input_types": in_types,
            "input_schema": {
                "type": "object",
                "properties": properties,
                "required": inputs,
            },
            "creates": effect["creates"],
            "target": effect["target"],
            "effects": effect["effects"],
            "failure": op["fields"].get("failure"),
            "offline": op["fields"].get("offline"),
        })
        api.append({
            **({"money_rules": money_rules} if money_rules else {}),
            "operation": op["name"], "method": "POST",
            "path": f"/operations/{op['name']}",
            "actor": op["fields"].get("actor"),
            "input": inputs,
            "input_types": in_types,
            "requires": op["fields"].get("requires"),
            "effect": op["fields"].get("effect"),
            "effects": effect["effects"],
            "failure": op["fields"].get("failure"),
            "offline": op["fields"].get("offline"),
        })
    language = _query.language_manifests(graph)
    for spec in language["views"]:
        mcp_tools.append(spec["mcp_tool"])
        api.append(spec["api_endpoint"])
    for spec in language["algorithms"]:
        if spec.get("mcp_tool"):
            mcp_tools.append(spec["mcp_tool"])
    return {"mcp_tools": mcp_tools, "api": api, "language": language}


_COLOR_RE = re.compile(r"^(#[0-9a-fA-F]{3,8}|[a-zA-Z]{3,20})$")
_FONT_RE = re.compile(r"^[\w\s,'\"-]+$")


def _tokens(graph):
    designs = by_kind(graph, "design")
    f = designs[0]["fields"] if designs else {}

    def color(key, default):
        value = _text(f.get(key, ""))
        return value if _COLOR_RE.match(value) else default

    font = _text(f.get("font", ""))
    accent = color("accent", "#F5C518")
    ink = color("ink", "#111212")
    def _lum(hexv):
        h = hexv.lstrip("#")
        if len(h) == 3: h = "".join(c*2 for c in h)
        try: rgb = [int(h[i:i+2], 16)/255 for i in (0, 2, 4)]
        except Exception: return 0.0
        rgb = [c/12.92 if c <= 0.03928 else ((c+0.055)/1.055)**2.4 for c in rgb]
        return 0.2126*rgb[0] + 0.7152*rgb[1] + 0.0722*rgb[2]
    def _contrast(a, b):
        la, lb = _lum(a), _lum(b)
        return (max(la, lb)+0.05)/(min(la, lb)+0.05)
    on_accent = ink if _contrast(ink, accent) >= _contrast("#FFFFFF", accent) else "#FFFFFF"
    # --- whole components hook: skin tokens fill gaps, product wins ---
    return _components.resolve_tokens(graph, {
        "bg": color("background", "#EEE2B2"), "ink": color("ink", "#111212"),
        "accent": accent, "on_accent": on_accent,
        "font": font if _FONT_RE.match(font) else "Inter, system-ui, sans-serif",
        "palette": _text(f.get("palette")), "voice": _text(f.get("voice")),
        "type": _text(f.get("type")), "motion": _text(f.get("motion")),
    })


def _config(graph, product):
    entities = by_kind(graph, "entity")
    entity_names = [e["name"] for e in entities]
    by_entity = {e["name"]: e for e in entities}
    # rc2 perf: derive each entity's field names/types once and share
    # them between guard_keys (per create op) and the entity configs
    # below, instead of re-parsing field specs at every use.
    canon_cache = {}
    entity_field_names = {}
    entity_field_types = {}
    for e in entities:
        names, types, _ = _typed_specs(
            e, "fields", "field_types", "field_modifiers",
            entity_names, canon_cache)
        entity_field_names[e["name"]] = names
        entity_field_types[e["name"]] = types
    ops = []
    for op in by_kind(graph, "operation"):
        effect = parse_effect(op["fields"].get("effect"), entity_names)
        created = by_entity.get(effect["creates"]) if effect["creates"] else None
        inputs, in_types, _ = _typed_specs(
            op, "input", "input_types", "input_modifiers",
            entity_names, canon_cache)
        money_rules, _money_errors = _money.money_rules(op)
        ops.append({
            **({"money": money_rules} if money_rules else {}),
            "name": op["name"], "label": humanize(op["name"]),
            "actor": _text(op["fields"].get("actor")),
            "input": inputs,
            "inputTypes": in_types,
            "effect": _text(op["fields"].get("effect")),
            "effects": effect["effects"],
            "failure": _text(op["fields"].get("failure")),
            "offline": _text(op["fields"].get("offline")),
            "creates": effect["creates"], "target": effect["target"],
            "toState": effect["to_state"],
            "initialStatus": effect["initial_status"],
            "guardKeys": guard_keys(
                op, created,
                entity_field_names[created["name"]]) if created else None,
        })
    entity_configs = []
    for e in entities:
        specs = _typed.invariant_specs(e, entity_names)
        entity_configs.append({
            "name": e["name"],
            "fields": entity_field_names[e["name"]],
            "fieldTypes": entity_field_types[e["name"]],
            "uniqueFields": specs["unique_fields"],
            "nonnegFields": specs["nonneg_fields"],
            "overlap": ({"timeField": specs["overlap"]["time_field"],
                         "scopeFields": specs["overlap"]["scope_fields"],
                         "durationField": specs["overlap"]["duration_field"]}
                        if specs["overlap"] else None),
            "lifecycle": [str(s) for s in _list(e["fields"].get("lifecycle"))],
            "emptyText": f"No {plural(e['name'])} yet. "
                         "Add one above, or run an operation that creates it.",
        })
    return {
        "product": product["name"],
        "actors": [{"name": a["name"], "extends": a["extends"]}
                   for a in by_kind(graph, "actor")],
        "entities": entity_configs,
        "operations": ops,
        "terminalStates": TERMINAL_STATES,
        "cancelStates": CANCEL_STATES,
    }


def _input_type(field, type_name=None):
    canon = _canon_plain(type_name) if type_name else None
    by_type = {"Money": "number", "Quantity": "number",
               "Integer": "number", "Decimal": "number",
               "Duration": "number", "Email": "email", "Phone": "tel",
               "Url": "url", "Date": "date", "Time": "time",
               "DateTime": "datetime-local"}
    if canon in by_type:
        return by_type[canon]
    f = field.lower()
    if any(w in f for w in ("price", "amount", "quantity", "stock", "count",
                            "total", "age", "qty")):
        return "number"
    if "email" in f:
        return "email"
    if f in ("time", "slot") or f.endswith("_time"):
        return "time"
    if "date" in f or f == "day":
        return "date"
    if "phone" in f:
        return "tel"
    return "text"


def _field_control(owner, field, required, entity_names, lifecycle,
                   type_name=None, ui=None, entity_by_lower=None):
    """One labelled form control for a declared input/field.

    With a component plan (ui) the control is a Whole component
    (dropdown/date picker/toggle/...); without one, legacy markup.
    """
    # --- whole components hook ---
    if ui is not None:
        return _component_field_control(owner, field, required,
                                        entity_names, lifecycle,
                                        type_name, entity_by_lower)
    esc = html.escape
    fid = esc(f"{owner}-{field}", quote=True)
    label = esc(humanize(field)) + ("" if required else " (optional)")
    if type_name:
        label += f" ({esc(type_name)})"
    attrs = (f'id="{fid}" data-input="{esc(field, quote=True)}" '
             f'aria-required="{"true" if required else "false"}"')
    if type_name:
        attrs += f' data-type="{esc(type_name, quote=True)}"'
    # Dict lookup, not a scan: this runs per field control, so a linear
    # search over entity_names made web_app quadratic in entity count
    # (the top cProfile hotspot at 10k nodes; see benchmark/PERF.md).
    if entity_by_lower is None:
        entity_by_lower = {n.lower(): n for n in entity_names}
    match = entity_by_lower.get(field.lower())
    canon = _canon_refs(type_name, entity_names) if type_name else None
    if match and canon in (None, match):
        control = (f'<select {attrs} data-record-select="{esc(match, quote=True)}">'
                   f'<option value="">Choose {esc(match.lower())}…</option></select>')
    elif field.lower() in ("status", "state") and lifecycle:
        options = "".join(f'<option>{esc(s)}</option>' for s in lifecycle)
        control = f'<select {attrs}>{options}</select>'
    elif canon == "Boolean":
        control = (f'<select {attrs}><option value="true">true</option>'
                   '<option value="false">false</option></select>')
    else:
        extra = ""
        if canon in ("Money", "Decimal", "Quantity"):
            extra = ' step="any"'
        if canon in ("Quantity", "Duration"):
            extra += ' min="0"'
        if canon == "Integer":
            extra = ' step="1"'
        if canon == "TimeRange":
            extra = ' placeholder="10:00-11:00"'
        control = f'<input {attrs} type="{_input_type(field, type_name)}"{extra}>'
    return f'<label for="{fid}">{label}</label>{control}'


# --- whole components hook: field -> Whole component mapping ---
def _component_field_control(owner, field, required, entity_names,
                             lifecycle, type_name, entity_by_lower=None):
    label = humanize(field) + ("" if required else " (optional)")
    if type_name:
        label += f" ({type_name})"
    hidden = (f'data-input="{html.escape(field, quote=True)}" '
              f'aria-required="{"true" if required else "false"}"')
    if type_name:
        hidden += f' data-type="{html.escape(type_name, quote=True)}"'
    if entity_by_lower is None:
        entity_by_lower = {n.lower(): n for n in entity_names}
    match = entity_by_lower.get(field.lower())
    canon = _canon_refs(type_name, entity_names) \
        if type_name else None
    if match and canon in (None, match):
        return _components.field_markup(
            owner, field, label, kind="record", placeholder=match,
            hidden_attrs=hidden)
    if field.lower() in ("status", "state") and lifecycle:
        return _components.field_markup(
            owner, field, label, kind="enum",
            options=[(s, s) for s in lifecycle], hidden_attrs=hidden)
    if canon == "Boolean":
        return _components.field_markup(owner, field, label,
                                        kind="boolean",
                                        hidden_attrs=hidden)
    if canon == "DateTime":
        kind = "datetime"
    elif canon == "TimeRange":
        kind = "timerange"
    elif canon == "Date" or (canon is None and
                             (field.lower() in ("date", "day")
                              or field.lower().endswith("_date")
                              or field.lower().startswith("date_"))):
        kind = "date"
    elif canon == "Time" or (canon is None and
                             (field.lower() in ("time", "slot")
                              or field.lower().endswith("_time"))):
        kind = "time"
    elif any(w in field.lower() for w in
             ("percent", "percentage", "volume", "brightness")):
        kind = "slider"
    else:
        kind = "input"
    if kind != "input":
        return _components.field_markup(owner, field, label, kind=kind,
                                        hidden_attrs=hidden)
    extra = ""
    if canon in ("Money", "Decimal", "Quantity"):
        extra = 'step="any"'
    if canon in ("Quantity", "Duration"):
        extra += ' min="0"'
    if canon == "Integer":
        extra = 'step="1"'
    # typed fields never fall back to name heuristics (a Text field
    # called mandate_reference is not a date)
    input_type = {"Money": "number", "Quantity": "number",
                  "Integer": "number", "Decimal": "number",
                  "Duration": "number", "Email": "email",
                  "Phone": "tel", "Url": "url"}.get(canon, "text") \
        if canon else _input_type(field, None)
    return _components.field_markup(
        owner, field, label, kind="input", input_type=input_type,
        extra_attrs=extra, hidden_attrs=hidden)


def _entity_section(entity, entity_names, ui=None, entity_by_lower=None):
    esc = html.escape
    name, f = entity["name"], entity["fields"]
    fields, types, _ = _typed_specs(
        entity, "fields", "field_types", "field_modifiers", entity_names)
    lifecycle = [str(s) for s in _list(f.get("lifecycle"))]
    invariants = "; ".join(_text(i) for i in _list(f.get("invariant")))
    controls = "".join(
        _field_control(f"ent-{name}", field, field.lower() not in ("status", "state"),
                       entity_names, lifecycle, types.get(field), ui=ui,
                       entity_by_lower=entity_by_lower)
        for field in fields)
    head = "".join(f"<th>{esc(humanize(field))}</th>" for field in fields)
    if "status" not in [x.lower() for x in fields]:
        head += "<th>Status</th>"
    return f"""<article id="entity-{esc(name, quote=True)}">
<h3>{esc(name)}</h3>
<p><small>Lifecycle: {esc(' → '.join(lifecycle))}<br>
Invariant: {esc(invariants)}<br>Privacy: {esc(_text(f.get('privacy')))}</small></p>
<form data-entity-form="{esc(name, quote=True)}">{controls}
<button type="submit">Add {esc(name.lower())}</button>
<p class="msg{' w-state' if ui else ''}" id="msg-ent-{esc(name, quote=True)}" role="status"></p></form>
<div class="scroll{' w-table-wrap' if ui else ''}"><table{' class="w-table"' if ui else ''}><thead><tr>{head}<th>Actions</th></tr></thead>
<tbody id="rows-{esc(name, quote=True)}"></tbody></table></div>
<p id="empty-{esc(name, quote=True)}"{' class="w-state w-empty w-loading"' if ui else ''}>No {esc(plural(name))} yet. Add one above, or run an operation that creates it.</p>
</article>"""


def _operation_section(op, config_op, entities_by_name, entity_names,
                       ui=None, entity_by_lower=None,
                       created_types_cache=None, created_names_cache=None):
    esc = html.escape
    f = op["fields"]
    inputs = config_op["input"]
    lifecycle = []
    extra = []
    created_types = {}
    if config_op["creates"]:
        created = entities_by_name[config_op["creates"]]
        lifecycle = [str(s) for s in _list(created["fields"].get("lifecycle"))]
        # rc2 perf: created entity's field names/types derived once
        # per entity across all operation sections, in one specs pass.
        if created_types_cache is not None and \
                config_op["creates"] in created_types_cache:
            created_types = created_types_cache[config_op["creates"]]
            created_names = (created_names_cache or {}).get(
                config_op["creates"])
            if created_names is None:
                created_names = _typed.field_names(created)
        else:
            created_names, created_types, _ = _typed_specs(
                created, "fields", "field_types", "field_modifiers",
                entity_names)
            if created_types_cache is not None:
                created_types_cache[config_op["creates"]] = created_types
            if created_names_cache is not None:
                created_names_cache[config_op["creates"]] = created_names
        extra = [x for x in created_names
                 if x not in inputs and x.lower() not in ("status", "state")]
    in_types = config_op.get("inputTypes") or {}
    controls = "".join(
        _field_control(f"op-{op['name']}", i, True, entity_names, lifecycle,
                       in_types.get(i) or created_types.get(i), ui=ui,
                       entity_by_lower=entity_by_lower)
        for i in inputs)
    controls += "".join(
        _field_control(f"op-{op['name']}", i, False, entity_names, lifecycle,
                       created_types.get(i), ui=ui,
                       entity_by_lower=entity_by_lower)
        for i in extra)
    # --- whole components hook: failure text as the submit tooltip ---
    tooltip = ""
    if ui and "tooltip" in ui["used"]:
        tooltip = (f' data-w-tooltip="If this fails: '
                   f'{esc(config_op["failure"], quote=True)}"')
    guard = ""
    if config_op["guardKeys"]:
        guard = (f"<br>Duplicate guard: same {esc(', '.join(config_op['guardKeys']))} "
                 "cannot be created twice while active.")
    offline = f"<br>Offline: {esc(config_op['offline'])}" if config_op["offline"] else ""
    requires = (f"<br>Requires: {esc(_text(f.get('requires')))}"
                if f.get("requires") else "")
    return f"""<article id="op-{esc(op['name'], quote=True)}">
<h3>{esc(config_op['label'])}</h3>
<p><small>Actor: {esc(config_op['actor'])} · Effect: {esc(config_op['effect'])}
<br>Failure: {esc(config_op['failure'])}{requires}{offline}{guard}</small></p>
<form data-op-form="{esc(op['name'], quote=True)}">{controls}
<button type="submit"{tooltip}>{esc(config_op['label'])}</button>
<p class="msg{' w-state' if ui else ''}" id="msg-{esc(op['name'], quote=True)}" role="status"></p></form>
</article>"""


def _journey_section(journey):
    esc = html.escape
    f = journey["fields"]
    steps = "".join(f"<li>{esc(humanize(s))}</li>"
                    for s in _list(f.get("steps")))
    return f"""<article id="journey-{esc(journey['name'], quote=True)}">
<h3>{esc(humanize(journey['name']))}</h3><ol>{steps}</ol>
<dl><dt>Empty</dt><dd>{esc(_text(f.get('empty')))}</dd>
<dt>Error</dt><dd>{esc(_text(f.get('error')))}</dd>
<dt>Offline</dt><dd>{esc(_text(f.get('offline')))}</dd></dl></article>"""


def _rules_section(graph, ui=None):
    esc = html.escape
    kinds = ("surface", "policy", "consent", "workflow", "budget",
             "integration", "unknown")
    items = []
    for node in graph["nodes"]:
        if node["kind"] not in kinds:
            continue
        fields = "; ".join(
            f"{esc(k)}: {esc(', '.join(_text(v) for v in _list(v)))}"
            for k, v in node["fields"].items())
        items.append(f"<li><strong>{esc(node['kind'])} {esc(node['name'])}</strong>"
                     f"<br><small>{fields}</small></li>")
    if not items:
        return ""
    # --- whole components hook: rules as a tab panel when tabs used ---
    attrs = (' role="tabpanel" aria-labelledby="tab-rules" hidden'
             if ui and "tabs" in ui["used"] else "")
    return (f'<section id="rules"{attrs}>'
            '<h2>Rules, consent &amp; limits</h2><ul>'
            + "".join(items) + "</ul></section>")


_CSS = """
:root{--bg:__BG__;--ink:__INK__;--accent:__ACCENT__;--on-accent:__ON_ACCENT__}
*{box-sizing:border-box}
body{margin:0;font-family:__FONT__;background:var(--bg);color:var(--ink)}
header,main,nav{max-width:920px;margin:auto;padding:16px 24px}
header{padding-top:48px}h1{font-size:52px;line-height:.98;margin:0}
h1 span{background:var(--accent);color:var(--on-accent);padding:0 12px}
nav{display:flex;flex-wrap:wrap;gap:8px}
nav a{color:var(--ink);border:2px solid var(--ink);border-radius:999px;
padding:12px 16px;text-decoration:none;font-weight:700;background:#fff8}
main{display:grid;gap:24px}
section{background:#fff8;border:2px solid var(--ink);border-radius:12px;padding:24px}
article{border-top:2px solid var(--ink);padding:16px 0}
article:first-of-type{border-top:none}
label{display:block;margin:12px 0 4px;font-weight:600}
input,select,button{width:100%;padding:12px;border:2px solid var(--ink);
border-radius:12px;font:inherit;background:#fff;color:var(--ink)}
button{background:var(--accent);color:var(--on-accent);font-weight:800;cursor:pointer;margin-top:16px}
button.small{width:auto;margin:0 8px 0 0;padding:12px 16px;font-weight:700}
:focus-visible{outline:3px solid var(--ink);outline-offset:2px}
.msg{min-height:24px;font-weight:700}.msg.error{color:#9c1c1c}
small{opacity:.78}.scroll{overflow-x:auto}
table{border-collapse:collapse;width:100%;margin-top:12px}
th,td{border-bottom:1px solid var(--ink);padding:8px;text-align:left;vertical-align:top}
#offline{display:none;background:var(--ink);color:var(--bg);padding:12px 24px;font-weight:700}
dt{font-weight:800}dd{margin:0 0 8px}
"""

_JS = r"""
const C = __CONFIG__;
// whole-components hook: WholeUI when a skin bundle is emitted
const WholeUIRef = typeof WholeUI !== "undefined" ? WholeUI : null;
const $ = id => document.getElementById(id);
const keyFor = part => "whole:" + C.product + ":" + part;
function load(part, fallback) {
  try { const v = JSON.parse(localStorage.getItem(keyFor(part))); return v ?? fallback; }
  catch (e) { return fallback; }
}
function save(part, value) { localStorage.setItem(keyFor(part), JSON.stringify(value)); }
const records = name => load(name, []);
const entityByName = n => C.entities.find(e => e.name === n);
const opByName = n => C.operations.find(o => o.name === n);
let actor = C.actors.length ? C.actors[0].name : "";

function summary(entity, rec) {
  const parts = entity.fields.filter(f => f.toLowerCase() !== "status")
    .slice(0, 2).map(f => resolve(rec[f])).filter(Boolean);
  return parts.length ? parts.join(" · ") : rec._id;
}
function resolve(value) {
  if (!value) return "";
  for (const e of C.entities) {
    const hit = records(e.name).find(r => r._id === value);
    if (hit) return summary(e, hit);
  }
  return String(value);
}
function audit(message) {
  const log = load("audit", []);
  log.unshift({ at: new Date().toISOString(), actor: actor, message: message });
  save("audit", log); renderAudit();
}
function renderAudit() {
  const log = load("audit", []), ul = $("audit-list");
  ul.textContent = "";
  $("audit-empty").style.display = log.length ? "none" : "block";
  for (const entry of log) {
    const li = document.createElement("li");
    li.textContent = new Date(entry.at).toLocaleString() + " — " +
      entry.actor + ": " + entry.message;
    ul.appendChild(li);
  }
}
function columnsFor(entity, rows) {
  const cols = entity.fields.slice();
  if (!cols.some(f => f.toLowerCase() === "status")) cols.push("status");
  for (const rec of rows)
    for (const k of Object.keys(rec))
      if (!k.startsWith("_") && !cols.includes(k)) cols.push(k);
  return cols;
}
function renderEntity(entity) {
  const rows = records(entity.name), tbody = $("rows-" + entity.name);
  if (!tbody) return;
  tbody.textContent = "";
  $("empty-" + entity.name).style.display = rows.length ? "none" : "block";
  $("empty-" + entity.name).textContent = entity.emptyText;
  const cols = columnsFor(entity, rows);
  const headRow = tbody.closest("table").querySelector("thead tr");
  headRow.textContent = "";
  for (const col of cols.concat(["Actions"])) {
    const th = document.createElement("th"); th.textContent = col; headRow.appendChild(th);
  }
  for (const rec of rows) {
    const tr = document.createElement("tr");
    for (const col of cols) {
      const td = document.createElement("td");
      td.textContent = col === "status" ? (rec.status || "") : resolve(rec[col]);
      tr.appendChild(td);
    }
    const actions = document.createElement("td");
    const idx = entity.lifecycle.indexOf(rec.status);
    const next = entity.lifecycle[idx + 1];
    if (next && !C.cancelStates.includes(next))
      actions.appendChild(actionButton("→ " + next, "advance", entity.name, rec._id));
    const cancel = entity.lifecycle.find(s => C.cancelStates.includes(s));
    if (cancel && rec.status !== cancel && !C.terminalStates.includes(rec.status))
      actions.appendChild(actionButton(cancel, "cancel", entity.name, rec._id));
    actions.appendChild(actionButton("Delete", "delete", entity.name, rec._id));
    tr.appendChild(actions); tbody.appendChild(tr);
  }
  document.querySelectorAll('select[data-record-select="' + entity.name + '"]')
    .forEach(sel => {
      const keep = sel.value; sel.textContent = "";
      const first = document.createElement("option");
      first.value = "";
      first.textContent = rows.length ? "Choose " + entity.name.toLowerCase() + "…"
        : "No " + entity.name.toLowerCase() + " records yet — add one first";
      sel.appendChild(first);
      for (const rec of rows) {
        const opt = document.createElement("option");
        opt.value = rec._id;
        opt.textContent = summary(entity, rec) + " (" + (rec.status || "") + ")";
        sel.appendChild(opt);
      }
      sel.value = keep;
    });
  // whole-components hook: Whole dropdown record options + loaded state
  if (WholeUIRef) {
    WholeUIRef.setRecordOptions(entity, rows, summary);
    WholeUIRef.markLoaded(entity.name);
  }
}
function actionButton(label, action, entity, id) {
  const b = document.createElement("button");
  b.type = "button"; b.className = "small"; b.textContent = label;
  b.dataset.action = action; b.dataset.entity = entity; b.dataset.id = id;
  return b;
}
function renderAll() { C.entities.forEach(renderEntity); renderAudit(); updateBanner(); if (WholeUIRef && WholeUIRef.init) WholeUIRef.init(document); }
function setMsg(id, text, isError) {
  const el = $(id); if (!el) return;
  el.textContent = text;
  el.className = "msg" + (WholeUIRef ? " w-state" : "") +
    (isError ? " error" : "");
  // whole-components hook: toast mirrors the inline message
  if (WholeUIRef && text) WholeUIRef.toast(text, !!isError);
}
function collect(form) {
  const values = {};
  form.querySelectorAll("[data-input]").forEach(el => {
    values[el.dataset.input] = el.value.trim();
  });
  return values;
}
function actorCan(op) {
  let current = actor, seen = new Set();
  while (current && !seen.has(current)) {
    if (current === op.actor) return true;
    seen.add(current);
    const node = C.actors.find(a => a.name === current);
    current = node ? node.extends : null;
  }
  return false;
}
function queueOffline(op, values) {
  const queue = load("queue", []);
  queue.push({ op: op.name, values: values, actor: actor, at: new Date().toISOString() });
  save("queue", queue);
}
// --- typed semantics: validation, invariants, multi-effect execution ---
const NUMERIC_TYPES = ["Money", "Quantity", "Integer", "Decimal", "Duration"];
function parseRange(value, duration, day) {
  if (!value) return null;
  if (typeof value === "object") {
    if (value.start && value.end) return parseRange(value.start + "/" + value.end, duration, day);
    if (value.start) return parseRange(value.start, value.duration ?? duration, day);
    return null;
  }
  const parts = String(value).trim().split(/\s*(?:\.\.|\/|\s-\s|(?<=\d)-(?=\d{1,2}:))\s*/).filter(Boolean);
  const moment = text => {
    const m = /^(\d{1,2}):(\d{2})(?::(\d{2}))?$/.exec(text.trim());
    if (m) {
      const base = day ? new Date(day + "T00:00:00") : new Date(2000, 0, 1);
      if (isNaN(base)) return null;
      base.setHours(+m[1], +m[2], +(m[3] || 0), 0);
      return base.getTime();
    }
    const t = Date.parse(text);
    return isNaN(t) ? null : t;
  };
  if (parts.length === 2) {
    const a = moment(parts[0]); let b = moment(parts[1]);
    if (a === null || b === null) return null;
    if (b <= a && /^\d{1,2}:\d{2}/.test(parts[1].trim())) b += 86400000;
    return b > a ? [a, b] : null;
  }
  if (parts.length === 1) {
    const a = moment(parts[0]);
    if (a === null) return null;
    const mins = Number(duration) > 0 ? Number(duration) : 60;
    return [a, a + mins * 60000];
  }
  return null;
}
const rangesOverlap = (a, b) => !!a && !!b && a[0] < b[1] && b[0] < a[1];
function recordRange(entity, rec) {
  const spec = entity.overlap;
  if (!spec || !spec.timeField) return null;
  const dayField = entity.fields.find(f => entity.fieldTypes[f] === "Date" || f === "day" || f === "date");
  return parseRange(rec[spec.timeField],
    spec.durationField ? rec[spec.durationField] : null,
    dayField ? rec[dayField] : null);
}
function invariantViolation(entity, candidate, rows, excludeId) {
  for (const field of entity.nonnegFields || []) {
    const n = Number(candidate[field]);
    if (candidate[field] !== undefined && candidate[field] !== "" &&
        !isNaN(n) && n < 0)
      return entity.name + "." + field + " cannot go below zero (would be " + n + ")";
  }
  if (C.terminalStates.includes(candidate.status)) return null;
  const active = rows.filter(r => !C.terminalStates.includes(r.status) &&
    r._id !== excludeId);
  for (const field of entity.uniqueFields || []) {
    const value = candidate[field];
    if (value === undefined || value === "") continue;
    if (active.some(r => String(r[field] ?? "") === String(value)))
      return entity.name + "." + field + " " + value + " already exists (" +
        field + " is unique)";
  }
  const spec = entity.overlap;
  if (spec && spec.timeField) {
    const interval = recordRange(entity, candidate);
    if (interval) {
      for (const rec of active) {
        const scopeDiffers = (spec.scopeFields || []).some(f =>
          candidate[f] !== undefined && candidate[f] !== "" &&
          String(rec[f] ?? "") !== String(candidate[f]));
        if (scopeDiffers) continue;
        if (rangesOverlap(interval, recordRange(entity, rec)))
          return entity.name + " " + candidate[spec.timeField] +
            " overlaps an existing record (" +
            ((spec.scopeFields || []).join("+") || "same scope") +
            "); never double-booked";
      }
    }
  }
  return null;
}
function validateTyped(typeMap, values) {
  for (const [field, type] of Object.entries(typeMap || {})) {
    const value = values[field];
    if (value === undefined || value === "") continue;
    if (NUMERIC_TYPES.includes(type)) {
      if (isNaN(Number(value))) return field + " must be a " + type + " number";
      if ((type === "Quantity" || type === "Duration") && Number(value) < 0)
        return field + " (" + type + ") cannot be negative";
      if (type === "Integer" && !Number.isInteger(Number(value)))
        return field + " must be a whole number";
    } else if (type === "Email" && !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(value)) {
      return field + " must be an email address";
    } else if (type === "Phone" && !/^\+?[\d][\d\s\-()]{5,}$/.test(value)) {
      return field + " must be a phone number";
    } else if (type === "Url" && !/^[a-zA-Z][\w+.-]*:\/\/\S+$/.test(value)) {
      return field + " must be a URL like https://…";
    } else if (type === "Date" && isNaN(Date.parse(value))) {
      return field + " must be a date YYYY-MM-DD";
    } else if (type === "Time" && !/^\d{1,2}:\d{2}(:\d{2})?$/.test(value)) {
      return field + " must be a time HH:MM";
    } else if (type === "TimeRange" && !parseRange(value)) {
      return field + " must be a time range like 10:00-11:00";
    }
  }
  return null;
}
function resolveExpr(expr, values) {
  if (expr === null || expr === undefined) return null;
  if (Object.prototype.hasOwnProperty.call(values, expr)) return values[expr];
  if (/^-?\d+(\.\d+)?$/.test(expr)) return Number(expr);
  if (expr === "true") return true;
  if (expr === "false") return false;
  return expr;
}
function findTarget(entity, values, excludeKeys) {
  const rows = records(entity.name);
  const named = values[entity.name.toLowerCase()];
  const candidates = [];
  if (named) candidates.push(named);
  for (const [k, v] of Object.entries(values)) {
    if (excludeKeys && excludeKeys.includes(k)) continue;
    if (v) candidates.push(v);
  }
  for (const v of candidates) {
    const byId = rows.find(r => r._id === v);
    if (byId) return byId;
  }
  for (const v of candidates) {
    const hit = rows.find(r => Object.values(r).some(x => String(x) === String(v)));
    if (hit) return hit;
  }
  return null;
}
// --- money rules: ledger/escrow/split/rotation/deposit/equals/mandate/pool ---
// Mirrors whole/money.py exactly: exact minor units and percentages,
// largest-remainder splits (literal, input or record percentages),
// escrow release states and proportion caps, rotation order,
// deposit-before-service against stored terms, amount equality with
// stored terms, mandate-record gating.
// Returns a refusal reason, or null (injecting computed split parts).
function minorUnits(value) {
  if (typeof value === "number")
    return Number.isSafeInteger(value) ? value : null;
  if (typeof value === "string" && /^-?\d+$/.test(value.trim())) {
    const n = Number(value.trim());
    return Number.isSafeInteger(n) ? n : null;
  }
  return null;
}
function percentToBp(value) {
  if (typeof value === "boolean" || value === undefined || value === null)
    return null;
  if (typeof value === "number" && Number.isSafeInteger(value))
    return value >= 0 ? value * 100 : null;
  const text = String(value).trim();
  if (!/^\d+(?:\.\d{1,2})?$/.test(text)) return null;
  const parts = text.split(".");
  return Number(parts[0]) * 100 +
    Number(((parts[1] || "") + "00").slice(0, 2));
}
function isoDate(value) {
  const text = String(value ?? "").slice(0, 10);
  return /^\d{4}-\d{2}-\d{2}$/.test(text) ? text : null;
}
function largestRemainder(total, percentsBp) {
  const shares = percentsBp.map(bp => {
    const exact = total * bp;
    return { base: Math.floor(exact / 10000), rem: exact % 10000, bp: bp };
  });
  let leftover = total - shares.reduce((sum, s) => sum + s.base, 0);
  const order = shares.map((s, i) => i).sort((a, b) =>
    shares[b].rem - shares[a].rem || shares[b].bp - shares[a].bp || a - b);
  for (const i of order.slice(0, leftover)) shares[i].base += 1;
  return shares.map(s => s.base);
}
function findMoneyRef(rows, ref) {
  if (ref === undefined || ref === null || ref === "") return null;
  const byId = rows.filter(r => String(r._id ?? "") === String(ref) ||
    String(r.id ?? "") === String(ref));
  if (byId.length === 1) return byId[0];
  if (byId.length > 1) return null;
  const hits = rows.filter(r => Object.values(r).some(v =>
    v !== undefined && v !== null && v !== "" && String(v) === String(ref)));
  return hits.length === 1 ? hits[0] : null;
}
function ratioBp(delivered, ordered) {
  // Exact rational delivered/ordered in basis points, floored.
  // Decimal quantities via BigInt scaling; never float rounding.
  const parse = value => {
    if (typeof value === "boolean" || value === undefined ||
        value === null) return null;
    const text = String(value).trim();
    if (!/^-?\d+(?:\.\d+)?$/.test(text)) return null;
    const neg = text.startsWith("-");
    const body = neg ? text.slice(1) : text;
    const parts = body.split(".");
    const scale = (parts[1] || "").length;
    let scaled = BigInt(parts[0] + (parts[1] || ""));
    if (neg) scaled = -scaled;
    return { scaled: scaled, scale: scale };
  };
  const num = parse(delivered), den = parse(ordered);
  if (!num || !den || num.scaled < 0n || den.scaled <= 0n) return null;
  const bp = (num.scaled * 10000n * (10n ** BigInt(den.scale))) /
    (den.scaled * (10n ** BigInt(num.scale)));
  return bp > 1000000n ? 1000001 : Number(bp);
}
function ownOk(rule, record, values) {
  if (!rule.own_field) return true;
  const expected = rule.own ? values[rule.own] : null;
  if (expected === undefined || expected === null || expected === "")
    return false;  // own_context=person alone: no identity here, fail closed
  return String(record[rule.own_field] ?? "") === String(expected);
}
function moneyViolation(op, values) {
  for (const rule of op.money || []) {
    if (rule.kind === "ledger") {
      const debitAcct = values[rule.debit_account];
      const creditAcct = values[rule.credit_account];
      const debit = minorUnits(values[rule.debit_amount]);
      const credit = minorUnits(values[rule.credit_amount]);
      if (!debitAcct || !creditAcct)
        return "ledger entry needs both a debit and a credit account";
      if (String(debitAcct) === String(creditAcct))
        return "ledger entry debits and credits the same account " + debitAcct;
      if (debit === null || credit === null)
        return "ledger amounts must be exact minor units; fractional money is never rounded";
      if (debit <= 0 || credit <= 0)
        return "ledger amounts must be positive minor units";
      if (debit !== credit)
        return "unbalanced ledger entry: debit " + debit +
          " minor units != credit " + credit + " minor units";
    } else if (rule.kind === "escrow") {
      const record = findMoneyRef(records(rule.entity), values[rule.ref]);
      if (!record)
        return "escrow hold " + values[rule.ref] + " not found in " +
          rule.entity + "; release refused";
      if (!ownOk(rule, record, values))
        return "escrow hold " + values[rule.ref] +
          " is not in the declared own-records scope; release refused";
      const status = record[rule.status_field || "status"];
      if (!rule.release_from.map(String).includes(String(status)))
        return "escrow release refused: " + rule.entity + " is " + status +
          ", release is allowed only from " + rule.release_from.join(", ") +
          " (early release)";
      const held = minorUnits(record[rule.amount_field]);
      const released = rule.released_field
        ? minorUnits(record[rule.released_field] ?? 0) : 0;
      if (held === null || released === null || held < 0 || released < 0)
        return "escrow hold amounts are not exact minor units; release refused";
      const remaining = held - released;
      let amount = null;
      if (rule.release_amount) {
        amount = minorUnits(values[rule.release_amount]);
        if (amount === null || amount <= 0)
          return "escrow release amount must be positive exact minor units";
        if (amount > remaining)
          return "escrow release of " + amount + " minor units exceeds the " +
            remaining + " still held";
      } else if (remaining <= 0) {
        return "escrow hold has nothing left to release";
      } else {
        amount = remaining;
      }
      const proportions = [];
      let declaredBp = null;
      if (rule.proportion) {
        declaredBp = percentToBp(values[rule.proportion]);
        proportions.push(declaredBp);
      }
      if (rule.proportion_field) {
        declaredBp = percentToBp(record[rule.proportion_field]);
        proportions.push(declaredBp);
      }
      if (rule.delivered || rule.delivered_field) {
        const deliveredQ = rule.delivered ? values[rule.delivered]
          : record[rule.delivered_field];
        const orderedQ = rule.ordered ? values[rule.ordered]
          : record[rule.ordered_field];
        const derivedBp = ratioBp(deliveredQ, orderedQ);
        if (derivedBp === null || derivedBp > 10000)
          return "escrow delivered ratio needs exact quantities " +
            "with delivered between zero and ordered; release refused";
        if (declaredBp !== null && declaredBp !== derivedBp)
          return "declared delivered_pct " + (declaredBp / 100) +
            "% does not equal the delivered ratio " + deliveredQ +
            "/" + orderedQ + " = " + (derivedBp / 100) +
            "% (floored to 2dp); release refused";
        proportions.push(derivedBp);
      }
      if (rule.proportion_cap_bp !== undefined)
        proportions.push(rule.proportion_cap_bp);
      if (proportions.length && amount !== null) {
        if (proportions.some(bp => bp === null || bp > 10000))
          return "escrow release proportion must be a percentage in " +
            "[0, 100] with at most 2dp; release refused";
        const effectiveBp = Math.min(...proportions);
        const capMinor = Math.floor(held * effectiveBp / 10000);
        if (released + amount > capMinor)
          return "escrow release refused: " + released +
            " already released + " + amount + " would exceed " +
            (effectiveBp / 100) + "% of the " + held + " held (cap " +
            capMinor + " minor units); partial release is capped by " +
            "the declared proportion";
      }
    } else if (rule.kind === "split") {
      const total = minorUnits(values[rule.total]);
      if (total === null || total <= 0)
        return "split total must be positive exact minor units";
      const percentsBp = [];
      for (const part of rule.parts) {
        if (part.percent_bp !== undefined) {
          percentsBp.push(part.percent_bp);
        } else if (part.percent_input) {
          percentsBp.push(percentToBp(values[part.percent_input]));
        } else {
          const terms = findMoneyRef(records(part.percent_entity),
            values[rule.ref]);
          if (!terms)
            return "split part " + part.name + " reads " +
              part.percent_entity + "." + part.percent_field +
              " but the record " + values[rule.ref] +
              " was not found; split refused";
          percentsBp.push(percentToBp(terms[part.percent_field]));
        }
      }
      if (percentsBp.some(bp => bp === null || bp > 10000))
        return "split percentages must each be a percentage in " +
          "[0, 100] with at most 2dp; split refused";
      const percentSum = percentsBp.reduce((sum, bp) => sum + bp, 0);
      if (percentSum !== 10000)
        return "split percentages sum to " + (percentSum / 100) +
          ", not exactly 100; the missing share would vanish or be " +
          "invented, so the split is refused";
      const allocation = largestRemainder(total, percentsBp);
      for (let i = 0; i < rule.parts.length; i++) {
        const part = rule.parts[i];
        if (values[part.name] !== undefined && values[part.name] !== "") {
          if (minorUnits(values[part.name]) !== allocation[i])
            return "split part " + part.name + " is " + values[part.name] +
              " minor units; the exact largest-remainder share of " + total +
              " is " + allocation[i] +
              " (parts must sum to the total exactly, no rounding theft)";
        } else {
          values[part.name] = allocation[i];
        }
      }
    } else if (rule.kind === "rotation") {
      const recipient = values[rule.recipient];
      const cycle = values[rule.cycle];
      const scope = rule.scope ? values[rule.scope] : null;
      let order;
      if (rule.order && rule.order.length) {
        order = rule.order.map(String);
      } else {
        let members = records(rule.members_entity);
        if (rule.scope)
          members = members.filter(m =>
            String(m[rule.scope] ?? "") === String(scope));
        const positioned = [], seen = new Set();
        for (const member of members) {
          const position = minorUnits(member[rule.position_field]);
          const name = member[rule.member_field];
          if (position === null || !name) continue;
          if (seen.has(position))
            return "rotation order is ambiguous: two " + rule.members_entity +
              " records share a " + rule.position_field;
          seen.add(position);
          positioned.push([position, String(name)]);
        }
        order = positioned.sort((a, b) => a[0] - b[0]).map(pair => pair[1]);
      }
      if (order.length < 2)
        return "rotation has fewer than two members in order; payout refused";
      if (new Set(order).size !== order.length)
        return "rotation order repeats a recipient: " + order.join(", ");
      const paidField = rule.paid_member_field || rule.recipient;
      const cycleField = rule.paid_cycle_field || rule.cycle;
      const paid = records(rule.paid_entity)
        .filter(r => !["void", "cancelled", "canceled", "archived",
                        "refunded"].includes(String(r.status ?? "")) &&
          String(r[cycleField] ?? "") === String(cycle) &&
          (!rule.scope || String(r[rule.scope] ?? "") === String(scope)))
        .map(r => String(r[paidField] ?? ""));
      const unknownPaid = paid.filter(name => !order.includes(name));
      if (unknownPaid.length)
        return "rotation history for cycle " + cycle +
          " names recipient(s) outside the order " + unknownPaid.join(", ");
      const expected = order.find(name => !paid.includes(name));
      if (expected === undefined)
        return "rotation cycle " + cycle + " is complete: every member has " +
          "received; start a new cycle instead of paying anyone twice";
      if (String(recipient) !== expected)
        return "rotation payout refused: " + recipient +
          (paid.includes(String(recipient))
            ? " already received in this cycle" : " is out of turn") +
          "; next recipient in cycle " + cycle + " is " + expected;
    } else if (rule.kind === "deposit") {
      let required;
      if (rule.required_minor !== undefined) {
        required = minorUnits(rule.required_minor);
      } else if (rule.required_entity) {
        const terms = findMoneyRef(records(rule.required_entity),
          values[rule.required_ref]);
        if (!terms)
          return "deposit terms record " + values[rule.required_ref] +
            " not found in " + rule.required_entity +
            "; service refused until the stored terms are known";
        required = minorUnits(terms[rule.required_field]);
        if (required === null || required < 0)
          return "stored deposit requirement " + rule.required_entity +
            "." + rule.required_field + " is not exact minor units; " +
            "service refused";
      } else {
        required = minorUnits(values[rule.required]);
      }
      if (required === null || required < 0)
        return "required deposit must be exact minor units of zero or more";
      if (required === 0) continue;
      const ref = values[rule.ref];
      const accepted = rule.accepted || [];
      const statusField = rule.status_field || "status";
      let recorded = 0, corrupt = false;
      for (const record of records(rule.entity)) {
        const reference = rule.reference_field === "id"
          ? (record._id ?? record.id) : record[rule.reference_field];
        if (String(reference) !== String(ref)) continue;
        if (accepted.length &&
            !accepted.map(String).includes(String(record[statusField])))
          continue;
        if (!ownOk(rule, record, values)) continue;
        const amount = minorUnits(record[rule.amount_field]);
        if (amount === null || amount < 0) { corrupt = true; continue; }
        recorded += amount;
      }
      if (corrupt)
        return "a " + rule.entity + " record for " + ref +
          " has a non-exact minor-unit amount; service refused";
      if (recorded < required)
        return "deposit-before-service refused: " + recorded +
          " minor units of accepted deposit recorded for " + ref +
          ", " + required + " required";
    } else if (rule.kind === "equals") {
      const amount = minorUnits(values[rule.amount]);
      const record = findMoneyRef(records(rule.entity), values[rule.ref]);
      if (!record)
        return "stored-terms record " + values[rule.ref] + " not found in " +
          rule.entity + "; amount equality cannot be verified, " +
          "operation refused";
      if (!ownOk(rule, record, values))
        return "stored-terms record " + values[rule.ref] +
          " is not in the declared own-records scope; operation refused";
      const stored = minorUnits(record[rule.field]);
      if (amount === null || amount < 0 || stored === null || stored < 0)
        return "amount equality needs exact minor units; fractional " +
          "money is never rounded";
      if (amount !== stored)
        return "amount " + amount + " minor units does not equal the " +
          "stored terms " + rule.entity + "." + rule.field + " = " +
          stored + " minor units; refused to the exact minor unit";
    } else if (rule.kind === "mandate") {
      const record = findMoneyRef(records(rule.entity), values[rule.ref]);
      if (!record)
        return "mandate " + values[rule.ref] + " not found in " +
          rule.entity + "; operation refused without an active mandate";
      if (!ownOk(rule, record, values))
        return "mandate " + values[rule.ref] +
          " is not in the declared own-records scope; operation refused";
      const active = rule.active || ["active"];
      const status = record[rule.status_field || "status"];
      if (!active.map(String).includes(String(status)))
        return "mandate is " + status + ", not in the active states " +
          active.join(", ") + "; operation refused";
      const actorField = rule.actor_field || "actor";
      if (String(record[actorField] ?? "") !==
          String(values[rule.actor] ?? ""))
        return "mandate belongs to " + record[actorField] + ", not " +
          values[rule.actor] + "; operation refused for the wrong actor";
      const operationField = rule.operation_field || "operation";
      const expectedOp = rule.operation || op.name;
      const grantedOp = String(record[operationField] ?? "");
      if (grantedOp !== String(expectedOp) && grantedOp !== "*")
        return "mandate covers " + grantedOp + ", not " + expectedOp +
          "; operation refused outside the mandate scope";
      if (rule.scope) {
        const scopeField = rule.scope_field || "scope";
        if (String(record[scopeField] ?? "") !==
            String(values[rule.scope] ?? ""))
          return "mandate scope " + record[scopeField] +
            " does not match " + values[rule.scope] +
            "; operation refused";
      }
      const amount = minorUnits(values[rule.amount]);
      const limitField = rule.limit_field || "limit_minor";
      const limit = minorUnits(record[limitField]);
      if (amount === null || amount <= 0 || limit === null || limit < 0)
        return "mandate limit check needs exact minor units; " +
          "operation refused";
      if (amount > limit)
        return "amount " + amount + " minor units exceeds the mandate " +
          "per-transaction limit " + limit +
          " minor units; operation refused";
      if (rule.total_limit_field) {
        const totalLimit = minorUnits(record[rule.total_limit_field]);
        let used = 0, corrupt = false;
        const usageAccepted = rule.usage_accepted || [];
        const usageStatus = rule.usage_status_field || "status";
        for (const usage of records(rule.usage_entity)) {
          if (String(usage[rule.usage_ref_field] ?? "") !==
              String(values[rule.ref])) continue;
          if (usageAccepted.length &&
              !usageAccepted.map(String).includes(
                String(usage[usageStatus]))) continue;
          const prior = minorUnits(usage[rule.usage_amount_field]);
          if (prior === null || prior < 0) { corrupt = true; continue; }
          used += prior;
        }
        if (totalLimit === null || totalLimit < 0 || corrupt)
          return "mandate cumulative total check needs exact minor " +
            "units in the total limit and every accepted usage " +
            "record; operation refused";
        if (used + amount > totalLimit)
          return "mandate cumulative total exceeded: " + used +
            " minor units already used + " + amount +
            " would exceed the total limit " + totalLimit +
            " minor units; operation refused";
      }
      if (rule.expires_field) {
        const expires = isoDate(record[rule.expires_field]);
        const today = isoDate(values[rule.today]);
        if (!expires || !today)
          return "mandate expiry needs ISO dates; operation refused";
        if (expires < today)
          return "mandate expired on " + expires + " (today " + today +
            "); operation refused";
      }
    } else if (rule.kind === "pool") {
      const amount = minorUnits(values[rule.amount]);
      const scope = values[rule.scope];
      const accepted = rule.accepted || [];
      const statusField = rule.status_field || "status";
      let pooled = 0, counted = 0, corrupt = false;
      for (const record of records(rule.entity)) {
        if (String(record[rule.scope_field] ?? "") !== String(scope))
          continue;
        if (accepted.length &&
            !accepted.map(String).includes(String(record[statusField])))
          continue;
        if (!ownOk(rule, record, values)) continue;
        const value = minorUnits(record[rule.amount_field]);
        if (value === null || value < 0) { corrupt = true; continue; }
        pooled += value; counted += 1;
      }
      if (amount === null || amount <= 0)
        return "pool amount must be positive exact minor units";
      if (corrupt)
        return "a " + rule.entity + " record in scope " + scope +
          " has a non-exact minor-unit amount; pool payout refused";
      if (counted === 0 || pooled !== amount)
        return "pool amount " + amount + " minor units does not " +
          "equal the pooled sum " + pooled + " minor units from " +
          counted + " accepted " + rule.entity +
          " record(s) in scope " + scope +
          "; refused to the exact minor unit";
    }
  }
  return null;
}
function runOperation(op, values) {
  const msgId = "msg-" + op.name;
  const missing = op.input.filter(i => !values[i]);
  if (missing.length) {
    setMsg(msgId, "Add " + missing.join(", ") + " so this can run. " + op.failure, true);
    return;
  }
  if (!actorCan(op)) {
    setMsg(msgId, "Only " + op.actor + " can run " + op.label +
      ". Switch the actor above — you are acting as " + actor + ".", true);
    audit(op.name + " rejected: actor " + actor + " is not " + op.actor);
    return;
  }
  const typeProblem = validateTyped(op.inputTypes, values);
  if (typeProblem) {
    setMsg(msgId, typeProblem + ". " + op.failure, true);
    audit(op.name + " rejected: " + typeProblem);
    return;
  }
  const moneyProblem = moneyViolation(op, values);
  if (moneyProblem) {
    setMsg(msgId, moneyProblem + " — " + op.failure, true);
    audit(op.name + " rejected: " + moneyProblem);
    return;
  }
  // Preflight every clause before mutating anything: a rejected
  // operation (oversell, duplicate, overlap) changes nothing at all.
  const clauses = (op.effects && op.effects.length) ? op.effects
    : (op.creates ? [{verb: "create", entity: op.creates, initial_status: op.initialStatus}]
       : op.target ? [{verb: "move", entity: op.target, to_state: op.toState}] : []);
  const planned = [];  // {entity, rows, rec, isNew, detail}
  const rowsFor = name => {
    const found = planned.find(p => p.entity.name === name);
    if (found) return found.rows;
    const entity = entityByName(name);
    const rows = records(name).map(r => ({...r}));
    planned.push({entity: entity, rows: rows, details: []});
    return rows;
  };
  const reject = reason => {
    setMsg(msgId, reason + " — " + op.failure, true);
    audit(op.name + " rejected: " + reason);
  };
  for (const clause of clauses) {
    const entity = entityByName(clause.entity);
    if (!entity) continue;
    const rows = rowsFor(clause.entity);
    const plan = planned.find(p => p.entity.name === clause.entity);
    if (clause.verb === "create") {
      if (op.guardKeys && op.guardKeys.length && clause.entity === op.creates) {
        const clash = rows.some(rec => !C.terminalStates.includes(rec.status) &&
          op.guardKeys.every(k => String(rec[k] ?? "") === String(values[k] ?? "")));
        if (clash) return reject("Already exists (guard: never double-booked, never double-created)");
      }
      const rec = { _id: Date.now().toString(36) + Math.random().toString(36).slice(2, 7),
        _actor: actor, _created: new Date().toISOString(),
        status: clause.initial_status || entity.lifecycle[0] || "" };
      for (const [k, v] of Object.entries(values)) if (v) rec[k] = v;
      if (values.status) rec.status = values.status;
      const problem = validateTyped(entity.fieldTypes, rec) ||
        invariantViolation(entity, rec, rows, null);
      if (problem) return reject(problem);
      rows.push(rec);
      plan.details.push(clause.entity + " created (" + summary(entity, rec) +
        ", " + rec.status + ")");
    } else if (clause.verb === "move" || clause.verb === "mark" ||
               clause.verb === "cancel") {
      const rec = findTarget(entity, values, []);
      const live = rec ? rows.find(r => r._id === rec._id) : null;
      if (!live) return reject("No matching " + clause.entity + " record");
      if (entity.lifecycle.includes(clause.to_state)) live.status = clause.to_state;
      else live[clause.to_state] = clause.to_state;
      plan.details.push(clause.entity + " (" + summary(entity, live) +
        ") → " + clause.to_state);
    } else if (["increment", "decrement", "set", "append"].includes(clause.verb)) {
      const rec = findTarget(entity, values, [clause.expr]);
      const live = rec ? rows.find(r => r._id === rec._id) : null;
      if (!live) return reject("No matching " + clause.entity +
        " record to " + clause.verb + " " + clause.field);
      const value = resolveExpr(clause.expr, values);
      let next;
      if (clause.verb === "increment" || clause.verb === "decrement") {
        const amount = Number(value), current = Number(live[clause.field]);
        if (isNaN(amount)) return reject(clause.verb + " amount " +
          clause.expr + " is not a number");
        if (isNaN(current)) return reject(clause.entity + "." + clause.field +
          " has no numeric value to " + clause.verb);
        next = clause.verb === "increment" ? current + amount : current - amount;
      } else if (clause.verb === "set") {
        next = value;
      } else {
        const current = live[clause.field];
        next = Array.isArray(current) ? current.concat([value])
          : (current === undefined || current === "" ? [value] : [current, value]);
      }
      const candidate = {...live, [clause.field]: next};
      const problem = validateTyped(
          {[clause.field]: entity.fieldTypes[clause.field]}, candidate) ||
        invariantViolation(entity, candidate, rows, live._id);
      if (problem) return reject(problem +
        (clause.verb === "decrement" ? " (oversell refused; stock never negative)" : ""));
      live[clause.field] = next;
      plan.details.push(clause.entity + "." + clause.field + " " +
        clause.verb + " → " + (Array.isArray(next) ? next.join(", ") : next));
    }
  }
  for (const plan of planned) save(plan.entity.name, plan.rows);
  const detail = planned.flatMap(p => p.details).join("; ") || op.effect;
  let message = op.label + " done — " + detail + ".";
  if (!navigator.onLine) {
    queueOffline(op, values);
    message += " Offline: " + (op.offline || "queued on this device, reconciles on reconnect.");
  }
  setMsg(msgId, message, false);
  audit(op.name + ": " + detail + (navigator.onLine ? "" : " (queued offline)"));
  renderAll();
}
function addRecord(entity, values) {
  const msgId = "msg-ent-" + entity.name;
  const required = entity.fields.filter(f => f.toLowerCase() !== "status");
  const missing = required.filter(f => !values[f]);
  if (missing.length) {
    setMsg(msgId, "Add " + missing.join(", ") + " to create this " +
      entity.name.toLowerCase() + ".", true);
    return;
  }
  const typeProblem = validateTyped(entity.fieldTypes, values);
  if (typeProblem) {
    setMsg(msgId, typeProblem + ".", true);
    audit(entity.name + " add rejected: " + typeProblem);
    return;
  }
  const rows = records(entity.name);
  const rec = { _id: Date.now().toString(36) + Math.random().toString(36).slice(2, 7),
    _actor: actor, _created: new Date().toISOString(),
    status: values.status || entity.lifecycle[0] || "" };
  for (const [k, v] of Object.entries(values)) if (v) rec[k] = v;
  const problem = invariantViolation(entity, rec, rows, null);
  if (problem) {
    setMsg(msgId, problem + ".", true);
    audit(entity.name + " add rejected: " + problem);
    return;
  }
  rows.push(rec); save(entity.name, rows);
  setMsg(msgId, entity.name + " added (" + summary(entity, rec) + ").", false);
  audit(entity.name + " added directly (" + summary(entity, rec) + ")");
  renderAll();
}
function updateBanner() {
  const queue = load("queue", []);
  $("offline").style.display = navigator.onLine ? "none" : "block";
  $("queue-count").textContent = queue.length
    ? " " + queue.length + " operation(s) queued on this device." : "";
}
document.querySelectorAll("[data-op-form]").forEach(form => {
  form.addEventListener("submit", event => {
    event.preventDefault();
    // whole-components hook: loading/busy state while it runs
    if (WholeUIRef) WholeUIRef.setLoading(form, true);
    runOperation(opByName(form.dataset.opForm), collect(form));
    if (WholeUIRef)
      requestAnimationFrame(() => WholeUIRef.setLoading(form, false));
  });
});
document.querySelectorAll("[data-entity-form]").forEach(form => {
  form.addEventListener("submit", event => {
    event.preventDefault();
    if (WholeUIRef) WholeUIRef.setLoading(form, true);
    addRecord(entityByName(form.dataset.entityForm), collect(form));
    form.reset();
    if (WholeUIRef)
      requestAnimationFrame(() => WholeUIRef.setLoading(form, false));
  });
});
document.addEventListener("click", async event => {
  const b = event.target.closest("button[data-action]");
  if (!b) return;
  const entity = entityByName(b.dataset.entity), rows = records(entity.name);
  const rec = rows.find(r => r._id === b.dataset.id);
  if (!rec) return;
  // whole-components hook: confirmation is a Whole modal, never native
  if (b.dataset.action === "delete" && WholeUIRef) {
    const sure = await WholeUIRef.confirmDialog({
      title: "Delete this " + entity.name.toLowerCase() + "?",
      body: summary(entity, rec) +
        " will be removed from this device. The audit log keeps the record.",
      confirmLabel: "Delete", cancelLabel: "Keep it"});
    if (!sure) return;
  }
  if (b.dataset.action === "delete") {
    save(entity.name, rows.filter(r => r._id !== rec._id));
    audit(entity.name + " deleted (" + summary(entity, rec) + ")");
  } else if (b.dataset.action === "cancel") {
    rec.status = entity.lifecycle.find(s => C.cancelStates.includes(s));
    save(entity.name, rows);
    audit(entity.name + " → " + rec.status + " (" + summary(entity, rec) + ")");
  } else if (b.dataset.action === "advance") {
    rec.status = entity.lifecycle[entity.lifecycle.indexOf(rec.status) + 1];
    save(entity.name, rows);
    audit(entity.name + " → " + rec.status + " (" + summary(entity, rec) + ")");
  }
  renderAll();
  // whole-components hook: announce the change as a toast
  if (WholeUIRef)
    WholeUIRef.toast(entity.name + " " + b.dataset.action + " done (" +
      summary(entity, rec) + ").", false);
});
const actorSelect = $("actor");
if (actorSelect) actorSelect.addEventListener("change", () => {
  actor = actorSelect.value;
  audit("Now acting as " + actor);
});
addEventListener("offline", updateBanner);
addEventListener("online", () => {
  const queue = load("queue", []);
  if (queue.length) {
    save("queue", []);
    audit("Back online: reconciled " + queue.length + " queued operation(s): " +
      queue.map(q => q.op).join(", "));
  }
  updateBanner();
});
renderAll();
"""



# --- search-engine emission: browsers/crawlers recognise the product ---
def _seo_description(product, limit=160):
    text = " ".join(_text(product["fields"].get("outcome")).split())
    if not text:
        text = f"{product['name']}, built with Whole."
    if len(text) > limit:
        cut = text[:limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:")
        text = (cut or text[:limit - 1]) + "\u2026"
    return text


def _seo_url(product):
    """Declared canonical/site URL only; never invented."""
    for key in ("url", "site", "canonical"):
        value = _text(product["fields"].get(key)).strip()
        if re.fullmatch(r"https?://[^\s\"<>]+", value):
            return value
    return None


def seo_head(product):
    """Meta description, robots, Open Graph, Twitter card, canonical
    (only when declared) and JSON-LD, all escaped from the graph."""
    esc = html.escape
    title = f"{product['name']} \u2014 built with Whole"
    desc = _seo_description(product)
    url = _seo_url(product)
    lines = [
        f'<meta name="description" content="{esc(desc, quote=True)}">',
        '<meta name="robots" content="index,follow">',
        f'<meta property="og:title" content="{esc(title, quote=True)}">',
        f'<meta property="og:description" content="{esc(desc, quote=True)}">',
        '<meta property="og:type" content="website">',
        '<meta name="twitter:card" content="summary">',
        f'<meta name="twitter:title" content="{esc(title, quote=True)}">',
        f'<meta name="twitter:description" content="{esc(desc, quote=True)}">',
    ]
    if url:
        lines.append(f'<link rel="canonical" href="{esc(url, quote=True)}">')
        lines.append(f'<meta property="og:url" content="{esc(url, quote=True)}">')
    data = {"@context": "https://schema.org", "@type": "WebApplication",
            "name": product["name"], "description": desc,
            "applicationCategory": "WebApplication"}
    if url:
        data["url"] = url
    blob = (json.dumps(data, ensure_ascii=False)
            .replace("<", "\\u003c").replace("\u2028", "\\u2028")
            .replace("\u2029", "\\u2029"))
    lines.append(f'<script type="application/ld+json">{blob}</script>')
    return "\n".join(lines)


def seo_files(graph):
    """sitemap.xml + robots.txt for a build directory."""
    products = by_kind(graph, "product")
    product = products[0] if products else {
        "name": "Whole", "kind": "product", "fields": {}}
    url = _seo_url(product)
    loc = html.escape(url or "/", quote=True)
    sitemap = ('<?xml version="1.0" encoding="UTF-8"?>\n'
               '<urlset xmlns="http://www.sitemaps.org/schemas/'
               'sitemap/0.9">\n'
               f"<url><loc>{loc}</loc></url>\n</urlset>\n")
    robots = "User-agent: *\nAllow: /\n"
    if url:
        robots += f"Sitemap: {url.rstrip('/')}/sitemap.xml\n"
    return {"sitemap.xml": sitemap, "robots.txt": robots}


def web_app(graph):
    esc = html.escape
    products = by_kind(graph, "product")
    product = products[0] if products else {
        "name": "Whole", "kind": "product", "fields": {}}
    config = _config(graph, product)
    tokens = _tokens(graph)
    # --- whole components hook: skin/component plan (None = legacy) ---
    ui = _components.plan(graph)
    entities = by_kind(graph, "entity")
    entity_names = [e["name"] for e in entities]
    entities_by_name = {e["name"]: e for e in entities}
    config_ops = {o["name"]: o for o in config["operations"]}

    actor_options = "".join(
        f'<option>{esc(a["name"])}</option>' for a in config["actors"])
    nav = "".join(
        [f'<a href="#journey-{esc(j["name"], quote=True)}">{esc(humanize(j["name"]))}</a>'
         for j in by_kind(graph, "journey")]
        + [f'<a href="#entity-{esc(e["name"], quote=True)}">{esc(plural(e["name"]).capitalize())}</a>'
           for e in entities]
        + [f'<a href="#op-{esc(o["name"], quote=True)}">{esc(humanize(o["name"]))}</a>'
           for o in by_kind(graph, "operation")]
        + ['<a href="#audit">Audit log</a>'])
    journeys = "".join(_journey_section(j) for j in by_kind(graph, "journey"))
    _lang = _query.language_manifests(graph)
    view_sections = "".join(
        f'<section id="{esc(s["ui_section"]["id"], quote=True)}">'
        f'<h3>{esc(humanize(s["name"]))}</h3>'
        f'<p>View over {esc(str(s["entity"]))} records'
        + (f' for {esc(str(s["actor"]))}' if s["actor"] else "")
        + f'. Columns: {esc(", ".join(s["ui_section"]["columns"]))}. '
        f'Served live at <code>GET /api{esc(s["api_endpoint"]["path"])}</code> '
        f'and as MCP tool <code>{esc(s["mcp_tool"]["name"])}</code>.</p>'
        f'<p class="empty">{esc(str(s["ui_section"]["empty_text"] or "Nothing here yet."))}</p></section>'
        for s in _lang["views"])
    _design_fields = (by_kind(graph, "design")[0]["fields"]
                      if by_kind(graph, "design") else {})
    _encrypt = str(_design_fields.get("encrypt_storage", "")).lower() \
        in ("true", "yes", "1")
    _identity = _identity_fragment(
        encrypt_storage=_encrypt,
        product=product["name"],
        operations=[{"name": o["name"],
                     "actor": o["fields"].get("actor"),
                     "entity": parse_effect(o["fields"].get("effect"),
                                            entity_names)["creates"]}
                    for o in by_kind(graph, "operation")],
        skin=ui["skin"] if ui else None)
    identity_html = (f'<section id="identity"><h2>Identity</h2>'
                     f'{_identity["html"]}</section>')
    entity_by_lower = {n.lower(): n for n in entity_names}
    data_sections = "".join(
        _entity_section(e, entity_names, ui=ui,
                        entity_by_lower=entity_by_lower)
        for e in entities)
    created_types_cache = {}
    created_names_cache = {}
    op_sections = "".join(
        _operation_section(o, config_ops[o["name"]], entities_by_name,
                           entity_names, ui=ui,
                           entity_by_lower=entity_by_lower,
                           created_types_cache=created_types_cache,
                           created_names_cache=created_names_cache)
        for o in by_kind(graph, "operation"))
    css = (_CSS.replace("__BG__", tokens["bg"]).replace("__INK__", tokens["ink"])
           .replace("__ACCENT__", tokens["accent"]).replace("__ON_ACCENT__", tokens["on_accent"]).replace("__FONT__", tokens["font"]))
    config_json = (json.dumps(config, ensure_ascii=False)
                   .replace("<", "\\u003c").replace("\u2028", "\\u2028")
                   .replace("\u2029", "\\u2029"))
    js = _JS.replace("__CONFIG__", config_json)
    # --- whole components hook: tree-shaken CSS/JS + chrome markup ---
    css = css + "\n" + _identity["css"]
    js = js + "\n" + _identity["js"]
    if ui is not None:
        css = css + "\n" + _components.css(ui)
        js = _components.js(ui) + "\n" + js
    # --- v0.8 variants: dark/density/RTL/reduced-motion/print + CSP ---
    from .visual_variants import parse_variant_fields, variant_css, \
        reduced_motion_js
    from .app_crypto import build_csp
    _designs = by_kind(graph, "design")
    _dfields = _designs[0]["fields"] if _designs else {}
    _variant = parse_variant_fields(_dfields)
    _skin = ui["skin"] if ui else "editorial"
    # Variant CSS emits when the design declares dark/density/rtl
    # (examples all do); undeclared legacy graphs keep legacy output
    # and the visual checker reports V013-V017 honestly.
    if any(k in _dfields for k in ("dark", "density", "rtl",
                                   "direction")):
        try:
            from .visual_variants import convert_rtl
            if _variant["rtl"] is not False:
                css = convert_rtl(css)
            css = css + "\n" + variant_css(
                _skin, dark=_variant["dark"],
                density=_variant["density"], rtl=_variant["rtl"])
        except Exception:
            pass
    js = js + "\n" + reduced_motion_js()
    _csp = build_csp(mode="inline")
    _dir = ' dir="rtl"' if _variant["rtl"] is True else ""
    _subs = by_kind(graph, "subscription")
    if _subs:
        _channels = json.dumps(
            [str(n["fields"].get("channel", n["name"])) for n in _subs])
        js = js + ("\n/* whole realtime: declared subscriptions */"
                   "\n(function(){try{var ch=" + _channels + ";"
                   "ch.forEach(function(c){var es=new EventSource("
                   "'/api/events?channel='+encodeURIComponent(c));"
                   "es.onmessage=function(ev){document.dispatchEvent("
                   "new CustomEvent('whole:event',{detail:{channel:c,"
                   "data:ev.data}}));};});}catch(e){}})();")
    if _encrypt:
        # Encrypted storage (v0.9): WholeStorage snippet first, sync
        # load/save swapped to the unlocked in-memory cache, render
        # gated until unlock, plaintext DOM cleared on lock.
        from .storage_js import storage_js_snippet
        _parts = entity_names + ["audit", "queue"]
        js = js.replace(
            "function load(part, fallback) {\n"
            "  try { const v = JSON.parse(localStorage.getItem(keyFor(part))); return v ?? fallback; }\n"
            "  catch (e) { return fallback; }\n}",
            "function load(part, fallback) { "
            "return WholeStorage.load(part, fallback); }")
        js = js.replace(
            'function save(part, value) { localStorage.setItem(keyFor(part), JSON.stringify(value)); }',
            "function save(part, value) { const p = "
            "WholeStorage.save(part, value); p.catch(err => { "
            "const m = document.querySelector('.msg'); "
            "if (m) { m.textContent = err.message; "
            "m.classList.add('error'); } }); return p; }")
        js = js.replace(
            "function renderAll() { C.entities.forEach(renderEntity); "
            "renderAudit(); updateBanner(); if (WholeUIRef && "
            "WholeUIRef.init) WholeUIRef.init(document); }",
            "function renderAll() { "
            "if (!WholeStorage.isUnlocked()) { "
            "document.body.dataset.wholeLocked = 'true'; "
            "C.entities.forEach(e => { const t = $('rows-' + e.name); "
            "if (t) t.textContent = ''; }); "
            "const al = $('audit-list'); if (al) al.textContent = ''; "
            "updateBanner(); return; } "
            "delete document.body.dataset.wholeLocked; "
            "C.entities.forEach(renderEntity); renderAudit(); "
            "updateBanner(); if (WholeUIRef && WholeUIRef.init) "
            "WholeUIRef.init(document); }")
        js = (storage_js_snippet(product["name"], parts=_parts)
              + "\n" + js
              + "\ndocument.addEventListener("
                "'whole:storage-unlocked', renderAll);"
              + "\ndocument.addEventListener("
                "'whole:storage-locked', renderAll);"
              + "\naddEventListener('beforeunload', e => { "
                "if (WholeStorage.status().dirtyParts.length) { "
                "e.preventDefault(); e.returnValue = ''; } });"
              + "\ndocument.addEventListener('visibilitychange', "
                "() => { if (document.visibilityState === 'hidden') "
                "WholeStorage.flush().catch(() => {}); });")
        css = css + ("\nbody[data-whole-locked='true'] #data,"
                     "body[data-whole-locked='true'] #operations,"
                     "body[data-whole-locked='true'] #audit"
                     "{display:none}")
    # --- whole components hook: actor picker, menu, tabs, skip link ---
    actor_control = (
        _components.actor_markup([a["name"] for a in config["actors"]])
        if ui is not None else
        f'<label for="actor">Acting as</label>\n'
        f'<select id="actor">{actor_options}</select>')
    section_tabs = [("journeys", "Journeys"), ("data", "Data"),
                    ("operations", "Operations")]
    rules_html = _rules_section(graph, ui=ui)
    if rules_html:
        section_tabs.append(("rules", "Rules"))
    section_tabs.append(("audit", "Audit log"))
    menu_html = ""
    tabs_html = ""
    skip_html = ""
    if ui is not None:
        if "menu" in ui["used"]:
            menu_html = _components.menu_markup(
                [("#" + panel, label) for panel, label in section_tabs])
        if "tabs" in ui["used"]:
            tabs_html = _components.tabs_markup(section_tabs)
        if "focus" in ui["used"]:
            skip_html = ('<a class="w-skip" href="#main">'
                         'Skip to content</a>')
    def panel_attrs(panel):
        if ui is None or "tabs" not in ui["used"]:
            return ""
        return (f' role="tabpanel" aria-labelledby="tab-{panel}"'
                + ("" if panel == "journeys" else " hidden"))
    design_line = " · ".join(x for x in (
        f"Palette: {tokens['palette']}" if tokens["palette"] else "",
        f"Type: {tokens['type']}" if tokens["type"] else "",
        f"Voice: {tokens['voice']}" if tokens["voice"] else "",
        f"Motion: {tokens['motion']}" if tokens["motion"] else "",
        f"Skin: {ui['skin']}" if ui else "",
        "Native override: Whole renders every control"
        if ui and ui["native_override"] else "") if x)
    return f"""<!DOCTYPE html>
<html lang="en"{_dir}{f' data-skin="{ui["skin"]}"' if ui else ''}><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{esc(_csp, quote=True)}">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(product['name'])} — built with Whole</title>
{seo_head(product)}
<style>{css}</style></head><body>{skip_html}
<div id="offline">You are offline. Work queues on this device and reconciles on reconnect.<span id="queue-count"></span></div>
<header><h1>{esc(product['name'])} <span>whole.</span></h1>
<p>{esc(_text(product['fields'].get('outcome')))}</p>
<p><small>Generated by Whole from one .whole graph — data, operations, journeys,
design and audit lowered generically. {esc(design_line)}</small></p>
{actor_control}{menu_html}</header>
<nav>{nav}</nav>
<main id="main">{tabs_html}
<section id="journeys"{panel_attrs("journeys")}><h2>Journeys</h2>{journeys}</section>
<section id="data"{panel_attrs("data")}><h2>Data</h2>{data_sections}</section>
<section id="operations"{panel_attrs("operations")}><h2>Operations (same for humans and agents)</h2>{op_sections}{view_sections}</section>
{identity_html}
{rules_html}
<section id="audit"{panel_attrs("audit")}><h2>Audit log</h2>
<p id="audit-empty">No audit entries yet. Every operation and change is recorded here.</p>
<ul id="audit-list"></ul></section>
</main>
<script>{js}</script></body></html>"""
