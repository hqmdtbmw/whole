"""Simulation twin: synthetic actors walk the declared system, generically.

No product shape is baked in. Scenarios are derived from the graph:
- every journey declares empty/error/offline branches;
- every operation has a declared actor and a failure branch;
- every entity declares lifecycle/invariant/privacy;
- create operations ("create <Entity>") run against an in-memory store:
  first record lands, a duplicate is rejected when the entity invariant
  declares uniqueness/non-overlap (same guard rule as the generator),
  repeats are allowed when it does not, and a cancel-like lifecycle
  transition frees the guard so the record can be created again;
- typed invariants are exercised for real: an overlapping-but-not-
  identical TimeRange is rejected while an adjacent slot is allowed,
  and a decrement that would drive a Quantity below zero (oversell)
  is rejected with the whole multi-effect operation rolled back;
- guard composition (v0.7, LVNCHESS-GAPS gap 5): a unique field plus
  an overlap invariant on one entity compose -- each guard scenario
  isolates the guard under test (fresh unique values for the overlap
  cases, a non-overlapping slot for the different-unique case) so
  neither guard blocks the other's allowed case, while both still
  reject their own violation. Composite invariants (whole.query)
  are enforced in the same create/mutation preflight;
- bounded composite invariants compose with increment effects
  (v1.0.0-rc1, CROWNRY-GAPS gap 1): synthetic seeding respects a
  declared bounded pair -- the cap side is derived upward by the
  total increment volume the graph declares against the counter
  (create operations budgeted for their guard-composition
  re-executions), so a legitimate increment into the cap is
  exercised instead of refused by synthetic values seeded at the
  cap. A guard failure likewise does not poison unrelated
  scenarios: a mutation/move whose target record is missing
  (because an upstream create was refused) seeds a synthetic
  target, freshened clear of uniqueness/overlap guards, so the
  scenario is judged on its own guards;
- increment/decrement/set/append mutations execute against the store;
- move/mark operations find a target record and transition it;
- offline behaviour is declared per operation, or the local-first
  queue default applies.

Returns [{scenario, passed, detail}] — evidence, not file-writing.
"""
import re

from .parser import by_kind
from .generator import parse_effect, guard_keys, TERMINAL_STATES, CANCEL_STATES
from . import typed as _typed
from . import query as _query
from . import money as _money


def _list(value):
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def simulate(graph):
    results = []

    def record(name, ok, detail):
        results.append({"scenario": name, "passed": bool(ok), "detail": detail})

    actors = {a["name"] for a in by_kind(graph, "actor")}
    entities = {e["name"]: e for e in by_kind(graph, "entity")}
    operations = by_kind(graph, "operation")
    journeys = by_kind(graph, "journey")
    store = {name: [] for name in entities}
    counter = [0]
    # Perf (see benchmark/PERF.md): one shared entity_names list object
    # for the whole run -- rebuilding the entity list per operation made
    # typed.parse_effects rebuild its name map per call (quadratic),
    # and it also defeats generator.parse_effect's cache. Field
    # names/types and guard keys are likewise derived once per entity /
    # operation instead of on every synthetic execution.
    entity_names = list(entities)
    entity_by_lower = {n.lower(): n for n in entity_names}
    _field_names_cache = {}
    _field_types_cache = {}
    _guard_keys_cache = {}
    _specs_cache = {}

    def field_names_of(entity):
        if entity["name"] not in _field_names_cache:
            _field_names_cache[entity["name"]] = _typed.field_names(entity)
        return _field_names_cache[entity["name"]]

    def field_types_of(entity):
        if entity["name"] not in _field_types_cache:
            _field_types_cache[entity["name"]] = _typed.field_types(
                entity, entity_names)
        return _field_types_cache[entity["name"]]

    def guard_keys_of(op, entity):
        if op["name"] not in _guard_keys_cache:
            _guard_keys_cache[op["name"]] = guard_keys(op, entity)
        return _guard_keys_cache[op["name"]]

    def specs_of(entity):
        if entity["name"] not in _specs_cache:
            _specs_cache[entity["name"]] = _typed.invariant_specs(
                entity, entity_names)
        return _specs_cache[entity["name"]]

    def canon_type(type_name):
        # canonical_type with entity refs, without its linear ref scan
        # on the common paths (primitive alias or exact entity name).
        if not type_name:
            return None
        canon = _typed.canonical_type(type_name)
        if canon is not None:
            return canon
        ref = entity_by_lower.get(str(type_name).strip().lower())
        if ref is not None:
            return ref
        return _typed.canonical_type(type_name, entity_names)

    record("graph has journeys", bool(journeys),
           f"{len(journeys)} journey(s) declared")
    for j in journeys:
        branches = all(j["fields"].get(k) for k in ("empty", "error", "offline"))
        record(f"journey {j['name']} branches", branches,
               "empty/error/offline all declared" if branches else "missing branch")

    for e in entities.values():
        lifecycle = _list(e["fields"].get("lifecycle"))
        ok = bool(lifecycle and e["fields"].get("invariant")
                  and e["fields"].get("privacy"))
        record(f"entity {e['name']} lifecycle/invariant/privacy", ok,
               f"lifecycle {' \u2192 '.join(map(str, lifecycle))}" if lifecycle
               else "no lifecycle declared")

    for op in operations:
        actor = op["fields"].get("actor")
        record(f"operation {op['name']} actor and failure declared",
               actor in actors and bool(op["fields"].get("failure")),
               f"actor {actor}; failure: {op['fields'].get('failure')}")
        offline = op["fields"].get("offline")
        record(f"operation {op['name']} offline behaviour", True,
               str(offline) if offline else
               "not declared; local-first queue default applies")

    def synthetic_value(name, type_name, salt="1"):
        canon = canon_type(type_name)
        if canon in entities:  # reference: point at a real simulated record
            rows = [r for r in store[canon]
                    if r.get("status") not in TERMINAL_STATES] or store[canon]
            return rows[0]["_id"] if rows else f"{name}-{salt}"
        if canon == "Quantity":
            return {"stock": 10, "quantity": 1, "duration": 60}.get(name, 2)
        if canon in ("Money", "Decimal"):
            return 100
        if canon in ("Integer", "Duration"):
            return 60 if name.startswith("duration") else 1
        if canon == "Boolean":
            return True
        if canon == "Date":
            return "2026-01-01"
        if canon == "Time":
            return "10:00"
        if canon == "TimeRange":
            return "10:00-11:00"
        if canon == "Email":
            return f"{name}{salt}@example.com"
        if canon == "Phone":
            return f"+23480000000{salt.zfill(2)}"
        if canon == "Url":
            return "https://example.com"
        # Legacy untyped fields: name-shaped synthetics so invariants
        # (overlap on slot, never-negative stock) still exercise.
        if name in ("slot", "time_range", "timerange"):
            return "10:00-11:00"
        if name in ("time", "starts_at"):
            return "10:00"
        if name in ("day", "date"):
            return "2026-01-01"
        if name in ("stock",):
            return 10
        if name in ("quantity", "qty", "count"):
            return 1
        if name in ("price", "amount", "total", "cost"):
            return 100
        if "email" in name:
            return f"{name}{salt}@example.com"
        if "phone" in name:
            return f"+23480000000{salt.zfill(2)}"
        return f"{name}-{salt}"

    def split_percents_bp(rule):
        """Synthetic per-order percentages summing to exactly 100.

        Literal parts keep their percentage; dynamic parts (input or
        record sourced) share the remainder equally in basis points,
        so a legitimate split scenario is never refused by its own
        rule. Used by synthetic values, seeding and attack cases.
        """
        literal = sum(p["percent_bp"] for p in rule["parts"]
                      if "percent_bp" in p)
        dynamic = [p for p in rule["parts"] if "percent_bp" not in p]
        remaining = max(0, 10000 - literal)
        shares = {}
        if dynamic:
            base, extra = divmod(remaining, len(dynamic))
            for index, part in enumerate(dynamic):
                shares[part["name"]] = base + (1 if index < extra else 0)
        return [p["percent_bp"] if "percent_bp" in p
                else shares[p["name"]] for p in rule["parts"]]

    def bp_value(bp):
        return bp // 100 if bp % 100 == 0 else bp / 100

    def synthetic_values(op, salt="1"):
        in_types = _typed.input_types(op, entity_names)
        effect = parse_effect(op["fields"].get("effect"), entity_names)
        created_types = {}
        if effect["creates"]:
            created_types = field_types_of(entities[effect["creates"]])
        values = {name: synthetic_value(
                    name, in_types.get(name) or created_types.get(name)
                    or entity_by_lower.get(name.lower()), salt)
                for name in _typed.input_names(op)}
        # Money: synthetic split inputs must be the exact
        # largest-remainder allocation (per-order percentages
        # summing to exactly 100), a proportion input starts at
        # 100%, and a mandate today starts inside validity -- or
        # every legitimate scenario would be refused by its own rule.
        for rule in _money.money_rules(op)[0]:
            if rule["kind"] == "split" and rule["total"] in values:
                values[rule["total"]] = 10000
                percents_bp = split_percents_bp(rule)
                allocation = _money.largest_remainder(10000, percents_bp)
                for part, bp, amount in zip(rule["parts"], percents_bp,
                                            allocation):
                    if "percent_input" in part \
                            and part["percent_input"] in values:
                        values[part["percent_input"]] = bp_value(bp)
                    if part["name"] in values:
                        values[part["name"]] = amount
            elif rule["kind"] == "escrow":
                if rule.get("proportion") in values:
                    values[rule["proportion"]] = 100
                if rule.get("delivered") in values:
                    values[rule["delivered"]] = 100
                if rule.get("ordered") in values:
                    values[rule["ordered"]] = 100
            elif rule["kind"] == "mandate" \
                    and rule.get("today") in values:
                values[rule["today"]] = "2026-01-01"
        return values

    # -- bounded-invariant seeding (CROWNRY-GAPS gap 1) -------------
    # A bounded pair (counter <= cap) seeded with equal synthetic
    # values (capacity 2, enrolled_count 2; fee_due 100, fee_paid
    # 100) makes every legitimate increment into the cap fail, and
    # the refused create then poisons later scenarios that need the
    # record. Seeding therefore derives the cap from the counter
    # plus the increment volume the graph itself declares, and a
    # missing mutation/move target is seeded (ensure_target below)
    # instead of failing an unrelated scenario.
    _bounded_cache = {}
    _BOUNDED_RE = re.compile(
        r"^\s*([A-Za-z_]\w*|-?\d+(?:\.\d+)?)\s*(<=|<|>=|>)\s*"
        r"([A-Za-z_]\w*|-?\d+(?:\.\d+)?)\s*$")

    def _is_number(value):
        return isinstance(value, (int, float)) \
            and not isinstance(value, bool)

    def _as_int_if_whole(value):
        return int(value) if float(value).is_integer() else value

    def bounded_pairs(entity):
        """Simple bounded clauses as (counter, cap, literal, strict).

        Exactly one of counter/cap may be None, with literal holding
        that side's numeric value (``fee_paid >= 0``, ``score <=
        100``). Arithmetic expressions over several fields are left
        to enforce_composite; seeding cannot derive a cap for them.
        """
        if entity["name"] not in _bounded_cache:
            pairs = []
            for clause in _query.composite_clauses(entity):
                if clause["kind"] != "quantity" or not clause["expression"]:
                    continue
                m = _BOUNDED_RE.match(clause["expression"])
                if not m:
                    continue
                left, op, right = m.group(1), m.group(2), m.group(3)
                counter, cap = (left, right) if op in ("<=", "<") \
                    else (right, left)
                if counter == cap:
                    continue
                literal = None
                if re.fullmatch(r"-?\d+(?:\.\d+)?", counter):
                    literal, counter = float(counter), None
                if re.fullmatch(r"-?\d+(?:\.\d+)?", cap):
                    literal, cap = float(cap), None
                if counter is None and cap is None:
                    continue
                pairs.append((counter, cap, literal, op in ("<", ">")))
            _bounded_cache[entity["name"]] = pairs
        return _bounded_cache[entity["name"]]

    _increment_volume = [None]

    def increment_volume(entity_name, field):
        """(total increment volume, largest set value) the simulator
        may apply to entity.field across the whole run.

        A create operation re-executes for its guard-composition
        scenarios (different-key, adjacent-slot, cancel-frees), so
        its mutations are budgeted four runs -- the maximum number
        of successful executions; duplicate/overlap/oversell runs
        are refused before any mutation lands. Other operations run
        once. Amounts are literal or the synthetic value of the
        named input, exactly what try_execute will apply.
        """
        if _increment_volume[0] is None:
            volume = {}
            for op in operations:
                effect = parse_effect(op["fields"].get("effect"),
                                      entity_names)
                runs = 4 if effect["creates"] else 1
                in_types = _typed.input_types(op, entity_names)
                for clause in effect["mutations"]:
                    if clause["verb"] not in ("increment", "set"):
                        continue
                    expr = str(clause["expr"] or "")
                    try:
                        amount = float(expr)
                    except ValueError:
                        amount = synthetic_value(expr, in_types.get(expr))
                        amount = float(amount) if _is_number(amount) else 0.0
                    if amount <= 0:
                        continue
                    key = (clause["entity"], clause["field"])
                    total, set_max = volume.get(key, (0.0, 0.0))
                    if clause["verb"] == "increment":
                        total += amount * runs
                    else:
                        set_max = max(set_max, amount)
                    volume[key] = (total, set_max)
            _increment_volume[0] = volume
        return _increment_volume[0].get((entity_name, field), (0.0, 0.0))

    def adjust_bounded(entity, values):
        """Make synthetic values respect the entity's bounded pairs.

        Field-vs-field: derive the cap upward (counter + declared
        increment volume), never lowering the counter -- a fresh
        record may legitimately start part-full, it just must not
        start so full that the graph's own increments overflow.
        Counter-vs-literal: seed the counter below the ceiling.
        Literal-vs-cap: seed the cap at or above the floor. Pairs
        sharing a field settle over repeated passes. Values that
        are absent or non-numeric are left alone (enforce_composite
        skips them too).
        """
        pairs = bounded_pairs(entity)
        if not pairs:
            return values
        for _ in range(len(pairs) + 1):
            changed = False
            for counter, cap, literal, strict in pairs:
                slack = 1 if strict else 0
                if counter and cap:
                    if not (_is_number(values.get(counter))
                            and _is_number(values.get(cap))):
                        continue
                    volume, set_max = increment_volume(
                        entity["name"], counter)
                    needed = max(values[counter], set_max) + volume + slack
                    if values[cap] < needed:
                        values[cap] = _as_int_if_whole(needed)
                        changed = True
                elif counter:  # counter <= literal ceiling
                    if not _is_number(values.get(counter)):
                        continue
                    volume, _set_max = increment_volume(
                        entity["name"], counter)
                    ceiling = literal - volume - slack
                    if values[counter] > ceiling:
                        values[counter] = _as_int_if_whole(
                            max(0.0, ceiling))
                        changed = True
                elif cap:  # literal floor <= cap
                    if not _is_number(values.get(cap)):
                        continue
                    if values[cap] < literal + slack:
                        values[cap] = _as_int_if_whole(literal + slack)
                        changed = True
            if not changed:
                break
        return values

    def changed_value(name, type_name, current):
        canon = canon_type(type_name)
        if canon == "Phone":
            return "+2348000000099"
        if canon == "Email":
            return "other@example.com"
        if canon == "TimeRange":
            return "12:00-13:00"
        if canon == "Date":
            return "2026-01-02"
        if canon in _typed.NUMERIC_TYPES:
            return (current or 0) + 1
        return f"{name}-other"

    def find_target(entity_name, values, exclude=()):
        rows = store[entity_name]
        named = values.get(entity_name.lower())
        candidates = ([named] if named not in (None, "") else []) + \
            [v for k, v in values.items()
             if k not in exclude and v not in (None, "")]
        for value in candidates:
            for rec in rows:
                if str(rec.get("_id")) == str(value):
                    return rec
        fields = field_names_of(entities[entity_name])
        for value in candidates:
            for rec in rows:
                if any(str(rec.get(k)) == str(value) for k in fields):
                    return rec
        return None

    def ensure_target(entity_name, values, op, exclude=()):
        """Seed a synthetic target record if none is findable.

        Guard-composition, second half (CROWNRY-GAPS gap 1): when an
        upstream create was refused, later operations that move or
        mutate that entity used to fail with "no record", so one
        guard failure poisoned unrelated scenarios. The scenario
        under test is about its own guards, so seed the record it
        needs -- bounded-adjusted, with unique/composite-distinct
        fields freshened and time ranges shifted clear so the seed
        itself cannot block a later create's guard scenarios.
        Returns True when a record was seeded.
        """
        if find_target(entity_name, values, exclude=exclude) is not None:
            return False
        entity = entities[entity_name]
        types = field_types_of(entity)
        counter[0] += 1
        salt = str(1000 + counter[0])
        seed = {name: synthetic_value(name, types.get(name), salt)
                for name in field_names_of(entity)}
        guard_fields = list(specs_of(entity)["unique_fields"])
        for clause in _query.composite_clauses(entity):
            if clause["kind"] == "unique":
                guard_fields += [f for f in clause["fields"]
                                 if f not in guard_fields]
        for name in list(seed):
            if types.get(name) == "TimeRange" or name in (
                    "slot", "time_range", "timerange"):
                seed[name] = "16:00-17:00"
            if name not in guard_fields:
                continue
            value = seed[name]
            if isinstance(value, bool):
                continue
            if _is_number(value):
                seed[name] = value + 1000 + counter[0]
            elif types.get(name) == "Date" or name in ("day", "date"):
                seed[name] = "2026-02-01"
            elif types.get(name) == "Time" or name in ("time", "starts_at"):
                seed[name] = "16:00"
            elif isinstance(value, str) and salt not in value:
                seed[name] = f"{name}-{salt}"
        adjust_bounded(entity, seed)
        lifecycle = _list(entity["fields"].get("lifecycle"))
        seed["status"] = str(lifecycle[0]) if lifecycle else ""
        in_types = _typed.input_types(op, entity_names)
        ref = next((values[name] for name, type_name in in_types.items()
                    if canon_type(type_name) == entity_name
                    and values.get(name) not in (None, "")), None)
        if ref is None:
            ref = values.get(entity_name.lower())
        seed["_id"] = str(ref) if ref not in (None, "") \
            else f"{entity_name.lower()}-{counter[0]}"
        store[entity_name].append(seed)
        if find_target(entity_name, values, exclude=exclude) is None:
            # No reference input to align by id: align one field with
            # an input value so the scenario can find its target,
            # preferring fields that carry no guard or bound.
            pair_fields = {f for pair in bounded_pairs(entity)
                           for f in pair[:2] if f}
            candidates = sorted(
                (n for n in seed if n in values and n not in exclude
                 and n != "status"),
                key=lambda n: (n in guard_fields, n in pair_fields))
            for name in candidates:
                seed[name] = values[name]
                if find_target(entity_name, values,
                               exclude=exclude) is not None:
                    break
            adjust_bounded(entity, seed)
        return True

    _rotation_seeded = set()

    def seed_money(op, values):
        """Seed money-rule prerequisites for a legitimate execution.

        Like ensure_target: the scenario under test is the operation's
        own guards, so an escrow hold is put in a releasable state, an
        accepted deposit is recorded against the stored terms, a
        rotation roster is seeded in order (once per operation --
        synthetic membership creates otherwise pollute positions),
        per-order split percentages and stored-terms amounts are put
        on the referenced record, and an active in-limit mandate is
        granted. Attack scenarios never seed; they craft state
        directly against enforce_money below.
        """
        def ensure_record(entity_name, ref):
            record, _ambiguous = _money.find_ref(
                store[entity_name], ref)
            if record is None:
                entity = entities[entity_name]
                types = field_types_of(entity)
                record = {name: synthetic_value(
                    name, types.get(name), "7")
                    for name in field_names_of(entity)}
                record["_id"] = str(ref)
                store[entity_name].append(record)
            return record

        for rule in _money.money_rules(op)[0]:
            kind = rule["kind"]
            if kind == "escrow" and rule["entity"] in store:
                ref = str(values.get(rule["ref"], "escrow-seed"))
                record = ensure_record(rule["entity"], ref)
                record[rule.get("status_field", "status")] = \
                    rule["release_from"][0]
                record["status"] = rule["release_from"][0]
                record[rule["amount_field"]] = 100000
                if "released_field" in rule:
                    record[rule["released_field"]] = 0
                if "proportion_field" in rule:
                    record[rule["proportion_field"]] = 100
                if "delivered_field" in rule:
                    record[rule["delivered_field"]] = 100
                    record[rule["ordered_field"]] = 100
                if "own_field" in rule and rule.get("own") in values:
                    record[rule["own_field"]] = values[rule["own"]]
            elif kind == "split":
                for part, bp in zip(rule["parts"],
                                    split_percents_bp(rule)):
                    if "percent_entity" in part \
                            and part["percent_entity"] in store:
                        record = ensure_record(
                            part["percent_entity"],
                            values.get(rule.get("ref")))
                        record[part["percent_field"]] = bp_value(bp)
            elif kind == "equals" and rule["entity"] in store:
                record = ensure_record(rule["entity"],
                                       values.get(rule["ref"]))
                amount = _money.minor_units(values.get(rule["amount"]))
                record[rule["field"]] = amount if amount is not None \
                    else 100
                if "own_field" in rule and rule.get("own") in values:
                    record[rule["own_field"]] = values[rule["own"]]
            elif kind == "mandate" and rule["entity"] in store:
                record = ensure_record(rule["entity"],
                                       values.get(rule["ref"]))
                amount = _money.minor_units(values.get(rule["amount"]))
                active = (rule.get("active") or ["active"])[0]
                record[rule.get("status_field", "status")] = active
                record["status"] = active
                record[rule.get("actor_field", "actor")] = \
                    values.get(rule["actor"])
                record[rule.get("operation_field", "operation")] = \
                    rule.get("operation", op["name"])
                record[rule.get("limit_field", "limit_minor")] = \
                    max(100000, amount or 0)
                if "scope" in rule:
                    record[rule.get("scope_field", "scope")] = \
                        values.get(rule["scope"])
                if "total_limit_field" in rule:
                    record[rule["total_limit_field"]] = \
                        max(1000000, amount or 0)
                if "own_field" in rule and rule.get("own") in values:
                    record[rule["own_field"]] = values[rule["own"]]
                if "expires_field" in rule:
                    record[rule["expires_field"]] = "2999-01-01"
            elif kind == "deposit" and rule["entity"] in store:
                ref = values.get(rule["ref"])
                if "required_entity" in rule \
                        and rule["required_entity"] in store:
                    terms = ensure_record(
                        rule["required_entity"],
                        values.get(rule["required_ref"]))
                    terms[rule["required_field"]] = 5000
                    required = 5000
                elif "required_minor" in rule:
                    required = _money.minor_units(rule["required_minor"])
                else:
                    required = _money.minor_units(
                        values.get(rule.get("required")))
                seed_id = f"deposit-seed-{op['name']}"
                record = next((r for r in store[rule["entity"]]
                               if r.get("_id") == seed_id), None)
                if record is None:
                    entity = entities[rule["entity"]]
                    types = field_types_of(entity)
                    record = {name: synthetic_value(
                        name, types.get(name), "7")
                        for name in field_names_of(entity)}
                    record["_id"] = seed_id
                    store[rule["entity"]].append(record)
                record[rule["reference_field"]] = ref
                record[rule["amount_field"]] = required or 10000
                if "own_field" in rule and rule.get("own") in values:
                    record[rule["own_field"]] = values[rule["own"]]
                accepted = rule.get("accepted") or []
                if accepted:
                    record[rule.get("status_field", "status")] = accepted[0]
                    record["status"] = accepted[0]
            elif kind == "pool" and rule["entity"] in store:
                amount = _money.minor_units(values.get(rule["amount"]))
                # Synthetic pool records from earlier scenarios may
                # already fill this scope: a legitimate payout is
                # for exactly that pooled sum, so align the amount
                # instead of seeding a second, conflicting pool.
                accepted_pre = rule.get("accepted") or []
                existing = [r for r in store[rule["entity"]]
                            if str(r.get(rule["scope_field"], ""))
                            == str(values.get(rule["scope"]))
                            and (not accepted_pre or str(r.get(
                                rule.get("status_field", "status")))
                                in accepted_pre)
                            and (not rule.get("own_field")
                                 or str(r.get(rule["own_field"], ""))
                                 == str(values.get(rule.get("own"))))]
                pooled = sum(_money.minor_units(
                    r.get(rule["amount_field"])) or 0 for r in existing)
                if existing and pooled > 0:
                    values[rule["amount"]] = pooled
                    continue
                seed_id = f"pool-seed-{op['name']}"
                record = next((r for r in store[rule["entity"]]
                               if r.get("_id") == seed_id), None)
                if record is None:
                    entity = entities[rule["entity"]]
                    types = field_types_of(entity)
                    record = {name: synthetic_value(
                        name, types.get(name), "7")
                        for name in field_names_of(entity)}
                    record["_id"] = seed_id
                    store[rule["entity"]].append(record)
                record[rule["scope_field"]] = values.get(rule["scope"])
                record[rule["amount_field"]] = amount or 10000
                accepted = rule.get("accepted") or []
                if accepted:
                    record[rule.get("status_field", "status")] = accepted[0]
                    record["status"] = accepted[0]
                if "own_field" in rule and rule.get("own") in values:
                    record[rule["own_field"]] = values[rule["own"]]
            elif kind == "rotation" and rule.get("members_entity") \
                    and op["name"] not in _rotation_seeded:
                _rotation_seeded.add(op["name"])
                members_entity = rule["members_entity"]
                if members_entity not in store:
                    continue
                recipient = str(values.get(rule["recipient"],
                                           "member-1"))
                entity = entities[members_entity]
                types = field_types_of(entity)
                roster = []
                for index, name in enumerate(
                        [recipient, recipient + "-other",
                         recipient + "-third"], 1):
                    record = {field: synthetic_value(
                        field, types.get(field), str(index))
                        for field in field_names_of(entity)}
                    record["_id"] = f"{members_entity.lower()}-seed-{index}"
                    record[rule["member_field"]] = name
                    record[rule["position_field"]] = index
                    if "scope" in rule:
                        record[rule["scope"]] = values.get(rule["scope"])
                    lifecycle = _list(entity["fields"].get("lifecycle"))
                    record["status"] = str(lifecycle[0]) if lifecycle else ""
                    roster.append(record)
                store[members_entity] = roster

    def try_execute(op, values, seed=False):
        """Execute all effect clauses atomically against the store.

        Returns (ok, detail, created_record_or_None). Mirrors the
        runtime/generated JS: guard + typed invariants preflighted,
        a rejected operation changes nothing. ``seed`` first puts
        money-rule prerequisites in place for legitimate executions;
        duplicate/oversell/attack executions never seed.
        """
        caller_values = values
        values = dict(values)
        if seed:
            # A legitimate seeded create must not fail because an
            # earlier operation's synthetic record used the same
            # unique reference value: freshen unique string inputs
            # that collide. Duplicate-guard scenarios never seed,
            # so the guard itself is still attack-tested.
            for clause in parse_effect(
                    op["fields"].get("effect"),
                    entity_names)["effects"]:
                if clause["verb"] != "create":
                    continue
                entity = entities[clause["entity"]]
                for field in specs_of(entity)["unique_fields"]:
                    value = values.get(field)
                    if not isinstance(value, str):
                        continue
                    taken = {str(r.get(field, ""))
                             for r in store[clause["entity"]]}
                    if value in taken:
                        candidate = f"{value}-{op['name']}"
                        suffix = 2
                        while candidate in taken:
                            candidate = f"{value}-{op['name']}-{suffix}"
                            suffix += 1
                        values[field] = candidate
                        # The duplicate scenario reuses caller
                        # values: it must duplicate the record
                        # actually created, freshened reference
                        # included.
                        caller_values[field] = candidate
            seed_money(op, values)
        if _money.has_money_rules(op):
            violations, computed = _money.enforce_money(op, values, store)
            if violations:
                return False, violations[0]["message"], None
            values.update(computed)
        clauses = parse_effect(op["fields"].get("effect"),
                               entity_names)["effects"]
        planned_creates = []   # (entity_name, record)
        planned_updates = []   # (record, field, new_value)
        created_rec = None
        for clause in clauses:
            verb, entity_name = clause["verb"], clause["entity"]
            entity = entities[entity_name]
            lifecycle = [str(s) for s in _list(entity["fields"].get("lifecycle"))]
            if verb == "create":
                keys = guard_keys_of(op, entity)
                existing = store[entity_name] + \
                    [r for n, r in planned_creates if n == entity_name]
                if keys and any(
                        rec.get("status") not in TERMINAL_STATES and
                        all(str(rec.get(k, "")) == str(values.get(k, ""))
                            for k in keys) for rec in existing):
                    return False, f"duplicate guard on {'+'.join(keys)}", None
                counter[0] += 1
                rec = dict(values)
                rec["_id"] = f"{entity_name.lower()}-{counter[0]}"
                rec["status"] = clause["initial_status"] or \
                    (lifecycle[0] if lifecycle else "")
                violation = _typed.check_invariants(
                    entity, rec, existing, entity_names)
                if violation:
                    return False, violation["message"], None
                # v0.7 hook: composite invariants enforce together with
                # the typed guards (all clauses; first failure reported
                # here, whole.query.enforce_composite lists every one).
                composite = _query.enforce_composite(
                    entity, rec, existing, graph)
                if composite:
                    return False, composite[0]["message"], None
                planned_creates.append((entity_name, rec))
                created_rec = rec
            elif verb in ("move", "mark", "cancel"):
                rec = find_target(entity_name, values)
                if rec is None:
                    return False, f"no {entity_name} record to {verb}", None
                field = "status" if clause["to_state"] in lifecycle \
                    or verb in ("move", "cancel") else clause["to_state"]
                planned_updates.append(
                    (rec, field, clause["to_state"]
                     if field == "status" else clause["to_state"]))
            else:  # increment / decrement / set / append
                rec = find_target(entity_name, values,
                                  exclude=(clause["expr"],))
                if rec is None:
                    return False, (f"no {entity_name} record to {verb} "
                                   f"{clause['field']}"), None
                current = dict(rec)
                for target, field, value in planned_updates:
                    if target is rec:
                        current[field] = value
                try:
                    new_value = _typed.apply_mutation(clause, current, values)
                except ValueError as exc:
                    return False, str(exc), None
                candidate = dict(current)
                candidate[clause["field"]] = new_value
                others = [r for r in store[entity_name] if r is not rec]
                violation = _typed.check_invariants(
                    entity, candidate, others, entity_names)
                if violation:
                    return False, violation["message"], None
                composite = _query.enforce_composite(
                    entity, candidate, others, graph)
                if composite:
                    return False, composite[0]["message"], None
                planned_updates.append((rec, clause["field"], new_value))
        for entity_name, rec in planned_creates:
            store[entity_name].append(rec)
        for rec, field, value in planned_updates:
            rec[field] = value
        return True, "executed", created_rec

    for op in operations:
        effect = parse_effect(op["fields"].get("effect"), entity_names)
        values = synthetic_values(op)
        if effect["creates"]:
            entity = entities[effect["creates"]]
            # Bounded seeding: the created record's cap is derived
            # from its counter plus declared increment volume, and
            # any mutation/move target on another entity is seeded
            # if an upstream refusal left none to find.
            adjust_bounded(entity, values)
            for clause in effect["effects"]:
                if clause["verb"] != "create" \
                        and clause["entity"] != effect["creates"]:
                    ensure_target(
                        clause["entity"], values, op,
                        exclude=(clause["expr"],) if clause["field"]
                        else ())
            ok, detail, first = try_execute(op, values, seed=True)
            record(f"{op['name']} creates {effect['creates']}",
                   ok and first in store[effect["creates"]],
                   f"record created with status "
                   f"{first['status'] if first else '?'}"
                   + ("" if ok else f"; {detail}"))
            for clause in effect["mutations"]:
                target = find_target(clause["entity"], values,
                                     exclude=(clause["expr"],))
                record(f"{op['name']} {clause['verb']}s "
                       f"{clause['entity']}.{clause['field']}",
                       ok and target is not None,
                       f"{clause['entity']}.{clause['field']} is now "
                       f"{target.get(clause['field']) if target else '?'} "
                       f"after {clause['verb']} by {clause['expr']}")
                if clause["verb"] == "decrement" and target is not None:
                    before = target.get(clause["field"])
                    orders_before = len(store[effect["creates"]])
                    oversell = dict(values)
                    oversell[clause["expr"]] = 999999
                    ok_over, detail_over, _ = try_execute(op, oversell)
                    record(f"{op['name']} oversell rejected "
                           f"({clause['field']} never negative)",
                           not ok_over
                           and target.get(clause["field"]) == before
                           and len(store[effect["creates"]]) == orders_before,
                           f"decrement beyond stock refused ({detail_over}); "
                           f"{clause['field']} stays {before}, no new "
                           f"{effect['creates']}")
            keys = guard_keys_of(op, entity)
            if not keys:
                # rc4 authoring round 2: composite distinct clauses and
                # `unique` field modifiers are real duplicate guards
                # even without a prose uniqueness invariant; the
                # repeat scenario must expect rejection, not demand a
                # legitimate repeat the composite rightly refuses.
                _specs = specs_of(entity)
                _guard_fields = [f for f in _specs["unique_fields"]
                                 if f in values]
                for _clause in _query.composite_clauses(entity):
                    # Only when every distinct field is an operation
                    # input can a repeat actually violate the clause;
                    # a partial match (actor-implicit member) is not
                    # a duplicate guard for this operation.
                    if _clause["kind"] == "unique" and all(
                            _f in values for _f in _clause["fields"]):
                        for _f in _clause["fields"]:
                            if _f not in _guard_fields:
                                _guard_fields.append(_f)
                if _guard_fields:
                    keys = _guard_fields
            if keys:
                ok_dup, _, _ = try_execute(op, dict(values))
                record(f"{op['name']} duplicate rejected (invariant)",
                       not ok_dup,
                       f"same {'+'.join(keys)} while active is refused: "
                       f"{op['fields'].get('failure')}")
                specs = specs_of(entity)
                overlap = specs["overlap"] or {}
                changed_key = next(
                    (k for k in (overlap.get("scope_fields") or [])
                     if k in keys),
                    next((k for k in specs["unique_fields"] if k in keys),
                         keys[0]))
                in_types = _typed.input_types(op, entity_names)
                field_types = field_types_of(entity)
                # Guard composition (v0.7): isolate the guard under
                # test. A unique field + overlap invariant on one
                # entity used to fail each other's allowed case --
                # "different <unique> allowed" kept the same scope+slot
                # so the overlap guard rightly refused it, and
                # "adjacent slot allowed" kept the same unique value
                # so the uniqueness guard rightly refused it. Fresh
                # unique values for overlap cases and a clear slot
                # for the different-key case prove both guards at once
                # without weakening either rejection.
                unique_fields = [f for f in specs["unique_fields"]
                                 if f in values]
                # composite distinct [...] fields compose the same way:
                # freshen them too, or a composite clause blocks the
                # other guards' allowed cases (and vice versa)
                for _clause in _query.composite_clauses(entity):
                    if _clause["kind"] == "unique":
                        for _f in _clause["fields"]:
                            if _f in values and _f not in unique_fields:
                                unique_fields.append(_f)
                _fresh_offsets = {"different": 101, "overlap": 202,
                                  "adjacent": 303}

                def fresh_unique(base, tag, skip=()):
                    out = dict(base)
                    for fname in unique_fields:
                        if fname in skip:
                            continue
                        value = changed_value(
                            fname,
                            in_types.get(fname) or field_types.get(fname),
                            values.get(fname))
                        if isinstance(value, str) and "@" in value:
                            local, _, domain = value.partition("@")
                            value = f"{local}-{tag}@{domain}"
                        elif isinstance(value, str) and \
                                value.startswith("+"):
                            value = value + str(_fresh_offsets[tag])
                        elif isinstance(value, str):
                            value = f"{value}-{tag}"
                        elif isinstance(value, (int, float)):
                            value = value + _fresh_offsets[tag]
                        out[fname] = value
                    return out

                changed = fresh_unique(values, "different",
                                       skip=(changed_key,))
                changed[changed_key] = changed_value(
                    changed_key,
                    in_types.get(changed_key) or field_types.get(changed_key),
                    values.get(changed_key))
                time_field = overlap.get("time_field")
                if time_field in values and changed_key != time_field \
                        and changed_key not in \
                        (overlap.get("scope_fields") or []):
                    # same scope: move clear of the first record so the
                    # overlap guard cannot block this allowed case
                    changed[time_field] = "14:00-15:00"
                # Freshened unique values may have moved a bounded
                # counter; re-derive the cap so only the guard under
                # test decides this allowed case.
                adjust_bounded(entity, changed)
                # rc4: freshening a reference key points move/mutation
                # clauses at a record that does not exist yet; seed it
                # so the guard, not a missing target, decides.
                for _clause in effect["effects"]:
                    if _clause["verb"] != "create" and \
                            _clause["entity"] != effect["creates"]:
                        ensure_target(
                            _clause["entity"], changed, op,
                            exclude=(_clause["expr"],)
                            if _clause["field"] else ())
                _rotation = next(
                    (r for r in _money.money_rules(op)[0]
                     if r["kind"] == "rotation"), None)
                if _rotation is not None:
                    # The different-key case is a legitimate second
                    # payout: it goes to the next recipient in order.
                    if _rotation.get("order"):
                        _order = [str(n) for n in _rotation["order"]]
                    else:
                        _order = [str(m[_rotation["member_field"]])
                                  for m in sorted(
                                      store.get(_rotation[
                                          "members_entity"], []),
                                      key=lambda m: m.get(
                                          _rotation["position_field"], 0))]
                    _paid_field = _rotation.get(
                        "paid_member_field", _rotation["recipient"])
                    _cycle_field = _rotation.get(
                        "paid_cycle_field", _rotation["cycle"])
                    _paid = [str(r.get(_paid_field, "")) for r in
                             store.get(_rotation["paid_entity"], [])
                             if str(r.get(_cycle_field, ""))
                             == str(changed.get(_rotation["cycle"]))
                             and str(r.get("status", "")) not in (
                                 "void", "cancelled", "canceled",
                                 "archived", "refunded")]
                    _next = next((n for n in _order if n not in _paid),
                                 None)
                    if _next is not None:
                        changed[_rotation["recipient"]] = _next
                ok_changed, detail_changed, _ = try_execute(op, changed, seed=True)
                record(f"{op['name']} different {changed_key} allowed",
                       ok_changed,
                       "guard is on the declared combination, not global"
                       + ("" if ok_changed else f"; {detail_changed}"))
                if time_field in values:
                    shifted = fresh_unique(
                        values, "overlap",
                        skip=tuple(overlap.get("scope_fields") or []))
                    shifted[time_field] = "10:30-11:30"
                    adjust_bounded(entity, shifted)
                    ok_shift, detail_shift, _ = try_execute(op, shifted)
                    record(f"{op['name']} overlapping "
                           f"{time_field} rejected (interval)",
                           not ok_shift,
                           f"10:30-11:30 overlaps 10:00-11:00 for the same "
                           f"{'+'.join(overlap['scope_fields']) or 'scope'}: "
                           f"{detail_shift}")
                    adjacent = fresh_unique(
                        values, "adjacent",
                        skip=tuple(overlap.get("scope_fields") or []))
                    adjacent[time_field] = "11:00-12:00"
                    adjust_bounded(entity, adjacent)
                    ok_adj, detail_adj, _ = try_execute(op, adjacent, seed=True)
                    record(f"{op['name']} adjacent "
                           f"{time_field} allowed",
                           ok_adj,
                           "half-open intervals: 11:00-12:00 touches but "
                           "does not overlap 10:00-11:00"
                           + ("" if ok_adj else f"; {detail_adj}"))
                lifecycle = [str(s) for s in _list(entity["fields"].get("lifecycle"))]
                cancel = next((s for s in lifecycle if s in CANCEL_STATES), None)
                if cancel and first is not None:
                    first["status"] = cancel
                    ok_free, detail_free, _ = try_execute(op, dict(values), seed=True)
                    record(f"cancel-like transition frees {effect['creates']} guard",
                           ok_free,
                           f"{cancel} record no longer blocks recreation"
                           + ("" if ok_free else f"; {detail_free}"))
            else:
                # rc4: a create+decrement repeat is legitimate only if
                # stock remains; top the decremented field back up so
                # the scenario tests repeat-legitimacy, not exhaustion
                # (oversell has its own scenario above).
                for clause in effect["mutations"]:
                    if clause["verb"] == "decrement":
                        _t = find_target(clause["entity"], values,
                                         exclude=(clause["expr"],))
                        if _t is not None and isinstance(
                                _t.get(clause["field"]), (int, float)):
                            _amt = values.get(clause["expr"])
                            if isinstance(_amt, (int, float)):
                                _t[clause["field"]] += _amt
                rotation = next(
                    (r for r in _money.money_rules(op)[0]
                     if r["kind"] == "rotation"), None)
                if rotation is not None:
                    # A rotation payout must never repeat: the repeat
                    # scenario pays the next recipient in order.
                    if rotation.get("order"):
                        order = [str(n) for n in rotation["order"]]
                    else:
                        order = [str(m[rotation["member_field"]]) for m in
                                 sorted(store.get(
                                     rotation["members_entity"], []),
                                     key=lambda m: m.get(
                                         rotation["position_field"], 0))]
                    paid_field = rotation.get(
                        "paid_member_field", rotation["recipient"])
                    cycle_field = rotation.get(
                        "paid_cycle_field", rotation["cycle"])
                    paid = [str(r.get(paid_field, "")) for r in
                            store.get(rotation["paid_entity"], [])
                            if str(r.get(cycle_field, ""))
                            == str(values.get(rotation["cycle"]))]
                    nxt = next((n for n in order if n not in paid), None)
                    repeat_values = dict(values)
                    if nxt is not None:
                        repeat_values[rotation["recipient"]] = nxt
                        for field in specs_of(entity)["unique_fields"]:
                            if field in repeat_values and isinstance(
                                    repeat_values[field], str):
                                repeat_values[field] += "-next"
                    ok_repeat, detail_repeat, _ = try_execute(
                        op, repeat_values, seed=True)
                    record(f"{op['name']} repeat advances rotation to "
                           f"{nxt} (no repeat payout)",
                           ok_repeat and nxt is not None,
                           "second payout goes to the next recipient "
                           "in order, never the same member twice"
                           + ("" if ok_repeat else f"; {detail_repeat}"))
                else:
                    ok_repeat, detail_repeat, _ = try_execute(
                        op, dict(values), seed=True)
                    record(f"{op['name']} repeat allowed (no uniqueness invariant)",
                           ok_repeat,
                           "entity invariant declares no uniqueness/non-overlap, "
                           "so repeats are legitimate"
                           + ("" if ok_repeat else f"; {detail_repeat}"))
        elif effect["mutations"]:
            # Seed any move/mutation target an upstream refusal left
            # missing, so this scenario is judged on its own guards
            # rather than poisoned by that refusal.
            seeded = False
            for clause in effect["effects"]:
                if clause["verb"] == "create":
                    continue
                seeded = ensure_target(
                    clause["entity"], values, op,
                    exclude=(clause["expr"],) if clause["field"]
                    else ()) or seeded
            if seeded:
                values = synthetic_values(op)
            ok, detail, _ = try_execute(op, values, seed=True)
            for clause in effect["mutations"]:
                target = find_target(clause["entity"], values,
                                     exclude=(clause["expr"],))
                record(f"{op['name']} {clause['verb']}s "
                       f"{clause['entity']}.{clause['field']}",
                       ok and target is not None,
                       f"{clause['entity']}.{clause['field']} is now "
                       f"{target.get(clause['field']) if target else '?'}"
                       + ("" if ok else f"; {detail}"))
                if clause["verb"] == "decrement" and target is not None:
                    before = target.get(clause["field"])
                    oversell = dict(values)
                    if clause["expr"] in oversell:
                        oversell[clause["expr"]] = 999999
                        ok_over, detail_over, _ = try_execute(op, oversell)
                        record(f"{op['name']} oversell rejected "
                               f"({clause['field']} never negative)",
                               not ok_over
                               and target.get(clause["field"]) == before,
                               f"refused ({detail_over}); "
                               f"{clause['field']} stays {before}")
        elif effect["target"] and effect["to_state"]:
            # Full synthetic seed (not a bare id/status row) when no
            # target is findable, so later mutations on this entity
            # still have numeric fields to work with.
            ensure_target(effect["target"], values, op)
            rows = store[effect["target"]]
            # Point entity-named inputs at a real, non-terminal record.
            _lc = [str(s) for s in _list(
                entities[effect["target"]]["fields"].get("lifecycle"))]
            _terminal = {"cancelled", "canceled", "no_show", "refunded",
                         "expired", "completed", "delivered", "returned"}
            _live = [r for r in rows
                     if str(r.get("status")) not in _terminal
                     or (_lc and str(r.get("status")) != _lc[-1]
                         and str(r.get("status")) in _lc
                         and any(s not in _terminal
                                 for s in _lc[_lc.index(str(r.get("status"))) + 1:]))]
            _pick = _live[0] if _live else rows[0]
            for name in list(values):
                if name.lower() == effect["target"].lower():
                    values[name] = _pick["_id"]
            ok, detail, _ = try_execute(op, values, seed=True)
            rec = find_target(effect["target"], values) or _pick
            lifecycle = [str(s) for s in _list(
                entities[effect["target"]]["fields"].get("lifecycle"))]
            if effect["to_state"] in lifecycle:
                passed = ok and rec.get("status") == effect["to_state"]
            else:
                passed = ok and rec.get(effect["to_state"]) == effect["to_state"]
            record(f"{op['name']} moves {effect['target']} to "
                   f"{effect['to_state']}", passed,
                   f"target record transitioned; failure branch: "
                   f"{op['fields'].get('failure')}"
                   + ("" if ok else f"; {detail}"))
        else:
            record(f"{op['name']} records an audited event",
                   bool(op["fields"].get("effect")),
                   f"effect: {op['fields'].get('effect')}")
    # -- money rules: crafted legitimate + attack scenarios ----------
    # Each declared rule is exercised against explicit state (not the
    # polluted synthetic store): the legitimate case must pass and
    # each attack must be refused by name. try_execute above already
    # enforces the same rules on the operation scenarios.
    for op in operations:
        raw = op["fields"].get("money")
        if raw in (None, "", []):
            continue
        rules, rule_errors = _money.money_rules(op)
        if rule_errors:
            continue
        raw_items = raw if isinstance(raw, list) else [raw]
        for raw_item, rule in zip(raw_items, rules):
            kind = rule["kind"]
            single = {"name": op["name"],
                      "fields": {"money": [raw_item]}}

            def verdict(inputs, records):
                violations, computed = _money.enforce_money(
                    single, inputs, records)
                return violations, computed

            if kind == "ledger":
                legit = {rule["debit_account"]: "buyer_cash",
                         rule["credit_account"]: "escrow_hold",
                         rule["debit_amount"]: 10000,
                         rule["credit_amount"]: 10000}
                attack = {**legit, rule["credit_amount"]: 9999}
                cases = [("satisfied", legit, {}, True),
                         ("attack refused: unbalanced ledger entry",
                          attack, {}, False)]
            elif kind == "escrow":
                entity = entities.get(rule["entity"])
                lifecycle = [str(s) for s in _list(
                    entity["fields"].get("lifecycle"))] if entity else []
                held_state = next(
                    (s for s in lifecycle
                     if s not in rule["release_from"]), "held")
                inputs = {rule["ref"]: "hold-1"}
                if "own" in rule:
                    inputs[rule["own"]] = "owner-1"
                if "release_amount" in rule:
                    inputs[rule["release_amount"]] = 10000
                # Proportion cap: delivered 40% (or the literal cap,
                # whichever binds) of 100000 held caps cumulative
                # release at the proportion; one minor unit above
                # the cap is the attack.
                proportion_bp = None
                # A full-remainder release is legitimate only at a
                # 100% proportion; a partial release is capped at 40%.
                delivered = 40 if "release_amount" in rule else 100
                if "proportion" in rule:
                    inputs[rule["proportion"]] = delivered
                    proportion_bp = delivered * 100
                if "delivered" in rule:
                    inputs[rule["delivered"]] = delivered
                    inputs[rule["ordered"]] = 100
                    proportion_bp = delivered * 100
                if "delivered_field" in rule:
                    proportion_bp = delivered * 100
                if "proportion_field" in rule:
                    proportion_bp = delivered * 100
                if "proportion_cap_bp" in rule:
                    proportion_bp = rule["proportion_cap_bp"] \
                        if proportion_bp is None else min(
                            proportion_bp, rule["proportion_cap_bp"])
                held_minor = 100000 if proportion_bp is not None \
                    else 10000
                cap_minor = held_minor * proportion_bp // 10000 \
                    if proportion_bp is not None else None
                if cap_minor is not None \
                        and "release_amount" in rule:
                    inputs[rule["release_amount"]] = cap_minor

                def hold(status, released=0):
                    record = {"_id": "hold-1", "status": status,
                              rule["amount_field"]: held_minor}
                    if "released_field" in rule:
                        record[rule["released_field"]] = released
                    if "proportion_field" in rule:
                        record[rule["proportion_field"]] = delivered
                    if "delivered_field" in rule:
                        record[rule["delivered_field"]] = delivered
                        record[rule["ordered_field"]] = 100
                    if "own_field" in rule:
                        record[rule["own_field"]] = "owner-1"
                    if "status_field" in rule:
                        record[rule["status_field"]] = status
                    return {rule["entity"]: [record]}
                cases = [("satisfied", inputs,
                          hold(rule["release_from"][0]), True),
                         ("attack refused: early escrow release",
                          inputs, hold(held_state), False)]
                if cap_minor is not None \
                        and "release_amount" in rule \
                        and cap_minor + 1 <= held_minor:
                    over = {**inputs,
                            rule["release_amount"]: cap_minor + 1}
                    cases.append(
                        ("attack refused: escrow release above the "
                         "declared proportion", over,
                         hold(rule["release_from"][0]), False))
                    if cap_minor >= 2:
                        # Cumulative: half already released, releasing
                        # the whole cap again exceeds the proportion.
                        cases.append(
                            ("attack refused: cumulative escrow "
                             "release above the declared proportion",
                             inputs,
                             hold(rule["release_from"][0],
                                  released=cap_minor // 2), False))
                if "delivered" in rule or "delivered_field" in rule:
                    # Declared pct (or release at cap) vs a smaller
                    # true ratio: 30/100 delivered, not 40/100.
                    ratio_inputs = dict(inputs)
                    ratio_records = hold(rule["release_from"][0])
                    if "delivered" in rule:
                        ratio_inputs[rule["delivered"]] = 30
                    else:
                        ratio_records[rule["entity"]][0][
                            rule["delivered_field"]] = 30
                    cases.append(
                        ("attack refused: delivered_pct above the "
                         "delivered ratio", ratio_inputs,
                         ratio_records, False))
                if "own_field" in rule:
                    other = hold(rule["release_from"][0])
                    other[rule["entity"]][0][rule["own_field"]] = \
                        "someone-else"
                    cases.append(
                        ("attack refused: escrow hold outside "
                         "own-records scope", inputs, other, False))
            elif kind == "split":
                total = 1000003
                percents_bp = split_percents_bp(rule)
                allocation = _money.largest_remainder(total, percents_bp)
                legit = {rule["total"]: total}
                if "ref" in rule:
                    legit[rule["ref"]] = "terms-1"
                records = {}
                for part, bp, amount in zip(rule["parts"], percents_bp,
                                            allocation):
                    legit[part["name"]] = amount
                    if "percent_input" in part:
                        legit[part["percent_input"]] = bp_value(bp)
                    if "percent_entity" in part:
                        row = records.setdefault(
                            part["percent_entity"],
                            [{"_id": "terms-1"}])[0]
                        row[part["percent_field"]] = bp_value(bp)
                stolen = dict(legit)
                stolen[rule["parts"][0]["name"]] -= 1
                stolen[rule["parts"][-1]["name"]] += 1
                cases = [("satisfied", legit, records, True),
                         ("attack refused: split rounding theft",
                          stolen, records, False)]
                # Per-order percentages must sum to exactly 100:
                # 99.99 and 100.01 are both refused.
                dynamic = next(
                    (part for part in rule["parts"]
                     if "percent_bp" not in part), None)
                if dynamic is not None:
                    for delta_bp, label in (
                            (-1, "99.99"), (1, "100.01")):
                        bad_inputs = dict(legit)
                        bad_records = {
                            entity: [dict(row) for row in rows]
                            for entity, rows in records.items()}
                        index = rule["parts"].index(dynamic)
                        bad_bp = percents_bp[index] + delta_bp
                        if "percent_input" in dynamic:
                            bad_inputs[dynamic["percent_input"]] = \
                                bp_value(bad_bp)
                        else:
                            bad_records[dynamic["percent_entity"]][0][
                                dynamic["percent_field"]] = \
                                bp_value(bad_bp)
                        cases.append(
                            (f"attack refused: split percentages "
                             f"summing to {label}", bad_inputs,
                             bad_records, False))
            elif kind == "rotation":
                if rule.get("order"):
                    order = [str(n) for n in rule["order"]]
                    members = {}
                else:
                    order = ["member_one", "member_two", "member_three"]
                    roster = []
                    for index, name in enumerate(order, 1):
                        roster_row = {rule["member_field"]: name,
                                      rule["position_field"]: index}
                        if "scope" in rule:
                            roster_row[rule["scope"]] = "scope-1"
                        roster.append(roster_row)
                    members = {rule["members_entity"]: roster}
                paid_field = rule.get("paid_member_field",
                                      rule["recipient"])
                cycle_field = rule.get("paid_cycle_field", rule["cycle"])

                def rotation_inputs(recipient):
                    inputs = {rule["recipient"]: recipient,
                              rule["cycle"]: "cycle-1"}
                    if "scope" in rule:
                        inputs[rule["scope"]] = "scope-1"
                    return inputs

                def paid_records(names):
                    rows = []
                    for name in names:
                        record = {paid_field: name,
                                  cycle_field: "cycle-1"}
                        if "scope" in rule:
                            record[rule["scope"]] = "scope-1"
                        rows.append(record)
                    return {**members, rule["paid_entity"]: rows}
                cases = [
                    ("satisfied", rotation_inputs(order[0]),
                     paid_records([]), True),
                    ("attack refused: out-of-turn rotation payout",
                     rotation_inputs(order[1]), paid_records([]), False),
                    ("attack refused: repeat rotation payout",
                     rotation_inputs(order[0]),
                     paid_records([order[0]]), False)]
            elif kind == "deposit":
                required = _money.minor_units(rule["required_minor"]) \
                    if "required_minor" in rule else 5000
                inputs = {rule["ref"]: "target-1"}
                if "own" in rule:
                    inputs[rule["own"]] = "owner-1"
                if "required" in rule:
                    inputs[rule["required"]] = required
                if "required_ref" in rule:
                    inputs[rule["required_ref"]] = "target-1"
                accepted = rule.get("accepted") or []
                status_field = rule.get("status_field", "status")

                def deposit_record(amount, terms=True):
                    record = {rule["reference_field"]: "target-1",
                              rule["amount_field"]: amount,
                              "status": accepted[0] if accepted
                              else "confirmed"}
                    record[status_field] = record["status"]
                    if "own_field" in rule:
                        record[rule["own_field"]] = "owner-1"
                    records = {rule["entity"]: [record]}
                    if terms and "required_entity" in rule:
                        records.setdefault(
                            rule["required_entity"], []).append(
                            {"_id": "target-1",
                             rule["required_field"]: required})
                    return records
                cases = [
                    ("satisfied", inputs, deposit_record(required), True),
                    ("attack refused: service without deposit",
                     inputs, deposit_record(0), False),
                    ("attack refused: insufficient deposit",
                     inputs, deposit_record(required // 2), False)]
                if "required_entity" in rule:
                    # Stored terms govern: one minor unit under the
                    # record's requirement, and no terms record at
                    # all, are both refused.
                    cases.append(
                        ("attack refused: deposit one minor unit "
                         "under the stored terms", inputs,
                         deposit_record(required - 1), False))
                    cases.append(
                        ("attack refused: deposit terms record "
                         "missing", inputs,
                         deposit_record(required, terms=False), False))
                if "own_field" in rule:
                    other = deposit_record(required)
                    other[rule["entity"]][0][rule["own_field"]] = \
                        "someone-else"
                    cases.append(
                        ("attack refused: another owner's deposit "
                         "does not count", inputs, other, False))
            elif kind == "equals":
                inputs = {rule["amount"]: 5000, rule["ref"]: "terms-1"}
                if "own" in rule:
                    inputs[rule["own"]] = "owner-1"
                stored_row = {"_id": "terms-1", rule["field"]: 5000}
                if "own_field" in rule:
                    stored_row[rule["own_field"]] = "owner-1"
                stored = {rule["entity"]: [stored_row]}
                cases = [
                    ("satisfied", inputs, stored, True),
                    ("attack refused: amount one minor unit off the "
                     "stored terms",
                     {**inputs, rule["amount"]: 5001}, stored, False),
                    ("attack refused: stored-terms record missing",
                     inputs, {rule["entity"]: []}, False)]
                if "own_field" in rule:
                    other = {rule["entity"]: [
                        {**stored_row, rule["own_field"]:
                         "someone-else"}]}
                    cases.append(
                        ("attack refused: stored terms outside "
                         "own-records scope", inputs, other, False))
            elif kind == "mandate":
                inputs = {rule["ref"]: "mandate-1",
                          rule["actor"]: "grantor-1",
                          rule["amount"]: 5000}
                if "scope" in rule:
                    inputs[rule["scope"]] = "scope-1"
                if "own" in rule:
                    inputs[rule["own"]] = "owner-1"
                if "today" in rule:
                    inputs[rule["today"]] = "2026-01-01"
                active = (rule.get("active") or ["active"])[0]

                def mandate_record(**overrides):
                    record = {
                        "_id": "mandate-1", "status": active,
                        rule.get("actor_field", "actor"): "grantor-1",
                        rule.get("operation_field", "operation"):
                            rule.get("operation", op["name"]),
                        rule.get("limit_field", "limit_minor"): 10000}
                    record[rule.get("status_field", "status")] = active
                    if "scope" in rule:
                        record[rule.get("scope_field", "scope")] = \
                            "scope-1"
                    if "expires_field" in rule:
                        record[rule["expires_field"]] = "2026-12-31"
                    if "total_limit_field" in rule:
                        record[rule["total_limit_field"]] = 12000
                    if "own_field" in rule:
                        record[rule["own_field"]] = "owner-1"
                    record.update(overrides)
                    return {rule["entity"]: [record]}
                cases = [
                    ("satisfied", inputs, mandate_record(), True),
                    ("attack refused: mandate absent", inputs,
                     {rule["entity"]: []}, False),
                    ("attack refused: mandate over its "
                     "per-transaction limit",
                     {**inputs, rule["amount"]: 10001},
                     mandate_record(), False),
                    ("attack refused: mandate for the wrong actor",
                     {**inputs, rule["actor"]: "someone-else"},
                     mandate_record(), False),
                    ("attack refused: mandate outside its operation "
                     "scope", inputs,
                     mandate_record(**{rule.get(
                         "operation_field", "operation"):
                         "another_operation"}), False)]
                if "expires_field" in rule:
                    cases.append(
                        ("attack refused: mandate expired", inputs,
                         mandate_record(**{rule["expires_field"]:
                                           "2025-12-31"}), False))
                if "total_limit_field" in rule:
                    usage_status = rule.get("usage_status_field",
                                            "status")
                    accepted = rule.get("usage_accepted") or []
                    usage_row = {
                        rule["usage_ref_field"]: "mandate-1",
                        rule["usage_amount_field"]: 8000,
                        "status": accepted[0] if accepted else "settled"}
                    usage_row[usage_status] = usage_row["status"]
                    cumulative = mandate_record()
                    cumulative[rule["usage_entity"]] = [usage_row]
                    cases.append(
                        ("attack refused: mandate cumulative "
                         "total_limit exceeded", inputs,
                         cumulative, False))
                if "own_field" in rule:
                    cases.append(
                        ("attack refused: mandate outside "
                         "own-records scope", inputs,
                         mandate_record(**{rule["own_field"]:
                                           "someone-else"}), False))
            elif kind == "pool":
                inputs = {rule["amount"]: 30000, rule["scope"]: "cycle-1"}
                if "own" in rule:
                    inputs[rule["own"]] = "owner-1"
                accepted = rule.get("accepted") or []
                status_field = rule.get("status_field", "status")

                def pool_records(amounts, owner="owner-1"):
                    rows = []
                    for value in amounts:
                        row = {rule["scope_field"]: "cycle-1",
                               rule["amount_field"]: value,
                               "status": accepted[0] if accepted
                               else "confirmed"}
                        row[status_field] = row["status"]
                        if "own_field" in rule:
                            row[rule["own_field"]] = owner
                        rows.append(row)
                    return {rule["entity"]: rows}
                cases = [
                    ("satisfied", inputs,
                     pool_records([10000, 20000]), True),
                    ("attack refused: pool payout one minor unit "
                     "above the pooled sum",
                     {**inputs, rule["amount"]: 30001},
                     pool_records([10000, 20000]), False),
                    ("attack refused: pool payout from an empty pool",
                     inputs, pool_records([]), False)]
                if "own_field" in rule:
                    cases.append(
                        ("attack refused: another owner's records "
                         "do not fill the pool", inputs,
                         pool_records([30000],
                                      owner="someone-else"), False))
            else:
                continue
            for label, inputs, records, should_pass in cases:
                violations, _computed = verdict(inputs, records)
                passed = (not violations) if should_pass \
                    else bool(violations)
                record(f"money rule {label} [{kind} in {op['name']}]",
                       passed,
                       "enforced in simulator, runtime and generated JS"
                       if should_pass else
                       (violations[0]["message"] if violations
                        else "attack was NOT refused"))
    return results
