"""Money-rules enforcement: ledger, escrow, split, rotation, deposit,
equals, mandate, pool, swap, deposit_terms, refund, split_terms.

Round-2 blind authoring (benchmark/AUTHORING-TRIAL-R2.md) showed the
core money rules of real briefs -- ajo/esusu rotation, escrow fee
splits, deposit-before-service -- could only be written as prose: a
clean check, with nothing enforced. This module makes them declared,
checked and executed. Round 3 (AUTHORING-TRIAL-R3.md) left five
shapes prose-only; rc6 closes them: record-lookup deposit terms,
per-order split percentages, cross-entity amount equality,
partial-release proportion caps and mandate-record gating.

Declaration: repeatable ``money:`` fields on an operation (the
existing grammar already collects repeated keys into a list). One
canonical form per rule, ``key=value`` pairs, lists in ``[...]``:

    money: "ledger debit_account=debit_account credit_account=credit_account debit_amount=debit_minor credit_amount=credit_minor"
    money: "escrow entity=EscrowHold ref=escrow_hold release_from=[delivered, arbitrated] amount_field=amount_minor released_field=released_minor release_amount=release_minor proportion=delivered_pct"
    money: "split total=release_minor ref=order_ref parts=[farmer_minor:Order.farmer_pct, aggregator_minor:aggregator_pct, transporter_minor:10]"
    money: "rotation recipient=member cycle=cycle paid_entity=Payout members_entity=Membership member_field=member position_field=payout_position"
    money: "deposit entity=Deposit ref=booking reference_field=booking amount_field=amount_minor required_entity=Booking required_ref=booking required_field=deposit_required_minor accepted=[confirmed]"
    money: "equals amount=amount_minor entity=Order ref=order_ref field=total_minor"
    money: "mandate entity=Mandate ref=mandate_ref actor=grantor_ref amount=release_minor operation=release_escrow actor_field=grantor_ref operation_field=scope limit_field=per_transaction_limit_minor total_limit_field=total_limit_minor usage_entity=Settlement usage_ref_field=mandate_ref usage_amount_field=release_minor usage_accepted=[settled] expires_field=expires_on today=today active=[active]"
    money: "pool amount=payout_minor entity=Contribution amount_field=amount_minor scope_field=cycle scope=cycle accepted=[confirmed]"

Semantics (identical in simulator, runtime and generated JS):

- All amounts are exact minor units (kobo/cents): integers only.
  Fractional, boolean, exponential or non-numeric amounts are refused,
  never rounded. Percentages are exact to 2dp (basis points).
- ledger: debit and credit accounts differ; debit_amount ==
  credit_amount > 0. An unbalanced entry is refused before any
  effect clause runs, so nothing is written.
- escrow: the referenced hold must exist and sit in a declared
  ``release_from`` lifecycle state (early release refused); the
  release amount (or the full remainder) must be positive and no
  more than held minus already released. Optional proportion cap:
  ``proportion=<input>`` (delivered percentage), ``proportion_field=
  <field>`` (stored on the hold) and/or ``proportion_cap=<pct>``
  (literal ceiling); cumulative released + this release must never
  exceed floor(held x effective proportion). Proportion forms
  require ``released_field`` so cumulative releases are knowable.
- split: each part percentage is a literal, an operation input
  (``farmer_minor:farmer_pct``) or a referenced record's field
  (``farmer_minor:Order.farmer_pct`` with ``ref=<input>`` naming the
  record). Percentages (<= 2dp, dynamic ones may be 0) must sum to
  exactly 100 at execution or the operation is refused; allocation
  is largest remainder, ties broken by larger percentage then
  declared order, so parts always sum to the total exactly. A part
  that is an operation input must equal its allocation to the minor
  unit (rounding theft refused even when the sum still matches); a
  part that is only a field of the created entity is computed and
  injected into the created record.
- rotation: the recipient must be the next unpaid member in declared
  order (literal ``order=[...]`` or membership records sorted by
  ``position_field``) for the given cycle. Out-of-turn and repeat
  payouts are refused; a completed cycle refuses further payouts
  until a new cycle value is used.
- deposit: accepted deposit records referencing the target must sum
  to at least the required minor units before the operation runs.
  The requirement is exactly one of ``required_minor=<literal>``,
  ``required=<input>`` or the stored terms
  ``required_entity=/required_ref=/required_field=`` read from the
  referenced record (the caller cannot declare a smaller deposit
  than the record demands). A required amount of 0 (e.g. an
  emergency referral's stored terms) passes with no deposit;
  service without (or with an insufficient) deposit is refused.
- equals: the amount input must equal the referenced record's field
  to the exact minor unit (stored terms: contribution equals the
  circle's fixed amount, payment equals the order total). A missing
  or ambiguous record, or an off-by-one amount, is refused.
- mandate: the referenced mandate record must exist, be in an
  ``active`` state (default ``[active]``), name the actor input
  (``actor_field``, default ``actor``), cover this operation
  (``operation_field``, default ``operation``; value is the rule's
  ``operation=`` literal, defaulting to the operation's own name,
  or ``*`` for all operations), optionally match ``scope=<input>``
  against ``scope_field``, and authorise the amount input up to
  ``limit_field`` (default ``limit_minor``) per transaction. With
  ``expires_field=`` + ``today=<input>`` (ISO dates), an expired
  mandate is refused; ``expires_on`` is the last valid day.

- mandate cumulative total: with ``total_limit_field=`` plus a
  usage history (``usage_entity=/usage_ref_field=/
  usage_amount_field=``, optional ``usage_accepted=[...]`` and
  ``usage_status_field=``), prior accepted usage naming this
  mandate plus this amount must not exceed the total limit.
- pool: the amount input must equal, to the minor unit, the sum of
  accepted records in one declared scope (payout = sum of this
  cycle's confirmed contributions). Empty/corrupt pools refuse.
- escrow ratio: ``delivered=<input> ordered=<input>`` (or
  ``delivered_field=/ordered_field=`` on the hold) derives the
  delivered proportion by exact rational arithmetic, floored to
  basis points; a declared ``proportion``/``proportion_field`` that
  disagrees is refused, and the derived proportion caps release.
- own-records scoping: ``own_field=<field> own=<input>`` (optionally
  ``own_context=person``) on escrow/deposit/equals/mandate/pool
  restricts prerequisite records to the declared owner; sums count
  only own records and a single-record mismatch refuses without
  confirming another owner's record. In runtime identity mode
  ``own_context=person`` (or ``own_field=owner_id``) binds to the
  authenticated person, overriding any caller-supplied owner input.

Checker codes: W039 ledger / malformed money rule, W040 escrow,
W041 split, W042 rotation, W043 deposit, W044 equals, W045 mandate.
A ``money:`` rule also triggers W006 (policy Money required).
Unknown keys are errors: a typo must never silently unenforce a
money rule.
"""
import re
from decimal import Decimal, InvalidOperation
from fractions import Fraction

from .parser import by_kind
from . import typed as _typed

CODES = {"ledger": "W039", "escrow": "W040", "split": "W041",
         "rotation": "W042", "deposit": "W043", "equals": "W044",
         "mandate": "W045", "pool": "W044"}

_ALLOWED = {
    "ledger": {"debit_account", "credit_account",
               "debit_amount", "credit_amount"},
    "escrow": {"entity", "ref", "release_from", "amount_field",
               "released_field", "release_amount", "status_field",
               "proportion", "proportion_field", "proportion_cap",
               "delivered", "ordered", "delivered_field",
               "ordered_field", "own_field", "own", "own_context"},
    "split": {"total", "parts", "ref"},
    "rotation": {"recipient", "cycle", "paid_entity", "paid_member_field",
                 "paid_cycle_field", "order", "members_entity",
                 "member_field", "position_field", "scope"},
    "deposit": {"entity", "ref", "reference_field", "amount_field",
                "required", "required_minor", "accepted", "status_field",
                "required_entity", "required_ref", "required_field",
                "own_field", "own", "own_context"},
    "equals": {"amount", "entity", "ref", "field",
               "own_field", "own", "own_context"},
    "mandate": {"entity", "ref", "actor", "amount", "operation",
                "actor_field", "operation_field", "limit_field",
                "expires_field", "today", "active", "status_field",
                "scope", "scope_field", "total_limit_field",
                "usage_entity", "usage_ref_field",
                "usage_amount_field", "usage_accepted",
                "usage_status_field", "own_field", "own",
                "own_context"},
    "pool": {"amount", "entity", "amount_field", "scope_field",
             "scope", "accepted", "status_field", "own_field",
             "own", "own_context"},
}
_REQUIRED = {
    "ledger": {"debit_account", "credit_account",
               "debit_amount", "credit_amount"},
    "escrow": {"entity", "ref", "release_from", "amount_field"},
    "split": {"total", "parts"},
    "rotation": {"recipient", "cycle", "paid_entity"},
    "deposit": {"entity", "ref", "reference_field", "amount_field"},
    "equals": {"amount", "entity", "ref", "field"},
    "mandate": {"entity", "ref", "actor", "amount"},
    "pool": {"amount", "entity", "amount_field", "scope_field",
             "scope"},
}
_EXAMPLE = {
    "ledger": 'money: "ledger debit_account=debit_account '
              'credit_account=credit_account debit_amount=debit_minor '
              'credit_amount=credit_minor"',
    "escrow": 'money: "escrow entity=EscrowHold ref=escrow_hold '
              'release_from=[delivered] amount_field=amount_minor '
              'released_field=released_minor '
              'release_amount=release_minor proportion=delivered_pct"',
    "split": 'money: "split total=release_minor ref=order_ref '
             'parts=[farmer_minor:Order.farmer_pct, '
             'aggregator_minor:aggregator_pct, transporter_minor:10]"',
    "rotation": 'money: "rotation recipient=member cycle=cycle '
                'paid_entity=Payout members_entity=Membership '
                'member_field=member position_field=payout_position"',
    "deposit": 'money: "deposit entity=Deposit ref=booking '
               'reference_field=booking amount_field=amount_minor '
               'required_entity=Booking required_ref=booking '
               'required_field=deposit_required_minor '
               'accepted=[confirmed]"',
    "equals": 'money: "equals amount=amount_minor entity=Order '
              'ref=order_ref field=total_minor"',
    "mandate": 'money: "mandate entity=Mandate ref=mandate_ref '
               'actor=grantor_ref amount=release_minor '
               'operation=release_escrow actor_field=grantor_ref '
               'operation_field=scope '
               'limit_field=per_transaction_limit_minor '
               'total_limit_field=total_limit_minor '
               'usage_entity=Settlement usage_ref_field=mandate_ref '
               'usage_amount_field=release_minor '
               'usage_accepted=[settled] expires_field=expires_on '
               'today=today active=[active]"',
    "pool": 'money: "pool amount=payout_minor entity=Contribution '
            'amount_field=amount_minor scope_field=cycle scope=cycle '
            'accepted=[confirmed]"',
}
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PAIR = re.compile(r"([a-z_][a-z0-9_]*)=(\[[^\]]*\]|\S+)")


def minor_units(value):
    """Exact minor units as int, or None if not an exact integer.

    Accepts ints, integral floats (JSON 100.0) and digit strings
    (generated-web form values). Rejects bools, fractions, exponent
    notation and anything non-numeric: money is never rounded.
    """
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() and abs(value) < 2 ** 53 \
            else None
    if isinstance(value, str):
        text = value.strip()
        if re.fullmatch(r"-?\d+", text):
            return int(text)
    return None


def percent_to_bp(value):
    """Exact percentage (<= 2dp) as basis points, or None.

    Accepts ints, floats whose shortest form has at most 2dp
    (JSON 62.5) and digit strings (generated-web form values).
    Rejects bools, negatives, exponent notation and finer precision:
    a percentage is never rounded to make a split sum to 100.
    Range (0..100) is the caller's check.
    """
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value * 100 if value >= 0 else None
    text = repr(value) if isinstance(value, float) else str(value).strip()
    if not re.fullmatch(r"\d+(?:\.\d{1,2})?", text):
        return None
    whole, _, frac = text.partition(".")
    return int(whole) * 100 + int((frac + "00")[:2])


def largest_remainder(total_minor, percents_bp):
    """Allocate total_minor by basis-point percentages, exact sum.

    Floor each share, then hand the remaining minor units one each
    to the largest remainders (ties: larger percentage, then declared
    order). Deterministic across simulator/runtime/generated JS.
    """
    shares = []
    for bp in percents_bp:
        exact = total_minor * bp
        shares.append([exact // 10000, exact % 10000, bp])
    leftover = total_minor - sum(s[0] for s in shares)
    order = sorted(range(len(shares)),
                   key=lambda i: (-shares[i][1], -shares[i][2], i))
    for i in order[:leftover]:
        shares[i][0] += 1
    return [s[0] for s in shares]


def _parse_list(raw):
    inner = raw[1:-1].strip()
    if not inner:
        return []
    return [item.strip() for item in inner.split(",") if item.strip()]


def parse_money_rule(text):
    """Parse one ``money:`` value -> (rule_dict, error_or_None).

    Pure syntax; semantic checks (references resolve, percentages
    sum to 100) live in check_money. The rule dict is JSON-shaped so
    the generator can embed it in the web config unchanged.
    """
    text = str(text or "").strip()
    if not text:
        return None, "empty money rule"
    kind, _, rest = text.partition(" ")
    kind = kind.strip().lower()
    if kind not in CODES:
        return None, (f"unknown money rule kind {kind!r}; valid kinds: "
                      + ", ".join(sorted(CODES)))
    pairs = _PAIR.findall(rest)
    # Anything left over after removing the pairs is malformed prose.
    leftover = _PAIR.sub("", rest).strip()
    if leftover:
        return None, f"malformed money {kind} rule near {leftover!r}"
    rule = {"kind": kind}
    for key, raw in pairs:
        if key in rule:
            return None, f"money {kind} rule repeats key {key!r}"
        rule[key] = _parse_list(raw) if raw.startswith("[") else raw
    unknown = set(rule) - _ALLOWED[kind] - {"kind"}
    if unknown:
        return None, (f"money {kind} rule has unknown key(s) "
                      f"{sorted(unknown)}; allowed: "
                      f"{sorted(_ALLOWED[kind])}")
    missing = _REQUIRED[kind] - set(rule)
    if missing:
        return None, (f"money {kind} rule missing {sorted(missing)}; "
                      f"write e.g. {_EXAMPLE[kind]}")
    if kind == "split":
        parts = rule["parts"]
        if not isinstance(parts, list):
            return None, ("split parts must be a list: "
                          "parts=[farmer_minor:70, fee_minor:30]")
        parsed = []
        for item in parts:
            name, sep, source = item.partition(":")
            name, source = name.strip(), source.strip()
            if not sep or not _IDENT.match(name):
                return None, f"split part {item!r} is not name:percent"
            if re.fullmatch(r"\d+(?:\.\d{1,2})?", source):
                parsed.append({"name": name,
                               "percent_bp": percent_to_bp(source)})
            elif _IDENT.match(source):
                # Per-order percentage from an operation input.
                parsed.append({"name": name, "percent_input": source})
            elif re.fullmatch(r"[A-Z][A-Za-z0-9_]*\.[a-z_][a-z0-9_]*",
                              source):
                # Per-order percentage from the referenced record.
                entity, _, field = source.partition(".")
                parsed.append({"name": name, "percent_entity": entity,
                               "percent_field": field})
            else:
                return None, (
                    f"split part {name} percent {source!r} is not a "
                    "percentage with at most 2dp, an input name, or "
                    "Entity.field of the referenced record")
        rule["parts"] = parsed
    if kind == "escrow" and "proportion_cap" in rule:
        cap_bp = percent_to_bp(rule.pop("proportion_cap"))
        if cap_bp is None or not 0 < cap_bp <= 10000:
            return None, ("escrow proportion_cap must be a percentage "
                          "in (0, 100] with at most 2dp")
        rule["proportion_cap_bp"] = cap_bp
    for key in ("release_from", "accepted", "order", "active",
                "usage_accepted"):
        if key in rule and not isinstance(rule[key], list):
            rule[key] = [rule[key]]
    return rule, None


def money_rules(op):
    """(rules, [(code, message)]) declared on an operation node."""
    raw = op["fields"].get("money")
    if raw in (None, "", []):
        return [], []
    rules, errors = [], []
    for item in (raw if isinstance(raw, list) else [raw]):
        rule, error = parse_money_rule(item)
        if error:
            kind = str(item).strip().split(" ", 1)[0].lower()
            errors.append((CODES.get(kind, "W039"), error))
        else:
            rules.append(rule)
    return rules, errors


def has_money_rules(op):
    return op["fields"].get("money") not in (None, "", [])


# ------------------------------------------------------------- checker

def _diag(code, node, message, repair):
    return {"code": code, "severity": "error", "node": node["id"],
            "line": node.get("line"), "message": message,
            "impact": ["the money rule cannot be enforced as declared; "
                       "it would fall back to prose"],
            "repair": repair}


def check_money(graph):
    """W039-W045: every money rule must resolve and be enforceable."""
    out = []
    entities = {e["name"]: e for e in by_kind(graph, "entity")}
    entity_names = list(entities)

    def fields_of(entity):
        return _typed.field_names(entity)

    def types_of(entity):
        return _typed.field_types(entity, entity_names)

    def lifecycle_of(entity):
        raw = entity["fields"].get("lifecycle")
        return [str(s) for s in (raw if isinstance(raw, list)
                                 else [raw] if raw else [])]

    def numeric_ok(type_name):
        return type_name is None or _typed.canonical_type(
            type_name, entity_names) in ("Money", "Integer", "Quantity")

    def percent_ok(type_name):
        return type_name is None or _typed.canonical_type(
            type_name, entity_names) in ("Money", "Integer", "Quantity",
                                         "Decimal")

    for node in graph["nodes"]:
        if node["kind"] != "operation" and has_money_rules(node):
            out.append(_diag(
                "W039", node,
                f"money rule declared on {node['kind']} {node['name']}; "
                "money rules belong on the operation they guard",
                "Move the money: field onto the operation whose "
                "execution it must refuse."))

    for op in by_kind(graph, "operation"):
        if not has_money_rules(op):
            continue
        rules, errors = money_rules(op)
        for code, message in errors:
            out.append(_diag(code, op, f"operation {op['name']}: {message}",
                             "Write the canonical form, e.g. "
                             + _EXAMPLE.get(
                                 message.split(" ")[1]
                                 if len(message.split(" ")) > 1 else "",
                                 _EXAMPLE["ledger"])))
        inputs = _typed.input_names(op)
        in_types = _typed.input_types(op, entity_names)
        clauses = _typed.parse_effects(op["fields"].get("effect"),
                                       entity_names)
        created = next((c["entity"] for c in clauses
                        if c["verb"] == "create"), None)

        def need_input(code, rule, key):
            name = rule.get(key)
            if name not in inputs:
                out.append(_diag(
                    code, op,
                    f"operation {op['name']} money {rule['kind']} rule "
                    f"references {key}={name} but {name} is not an "
                    f"operation input {inputs}",
                    f"Add {name} to input: [...] (typed Money for "
                    "minor-unit amounts) or fix the rule."))
                return False
            return True

        def need_numeric_input(code, rule, key):
            if need_input(code, rule, key) and not numeric_ok(
                    in_types.get(rule[key])):
                out.append(_diag(
                    code, op,
                    f"operation {op['name']} money {rule['kind']} "
                    f"{key}={rule[key]} is typed "
                    f"{in_types.get(rule[key])}; minor-unit amounts "
                    "must be Money or Integer",
                    f"Type {rule[key]}: Money in input: [...]."))

        def need_percent_input(code, rule, name):
            if name not in inputs:
                out.append(_diag(
                    code, op,
                    f"operation {op['name']} money {rule['kind']} rule "
                    f"reads a percentage from {name} but {name} is not "
                    f"an operation input {inputs}",
                    f"Add {name}: Decimal to input: [...] or fix the "
                    "rule."))
            elif not percent_ok(in_types.get(name)):
                out.append(_diag(
                    code, op,
                    f"operation {op['name']} money {rule['kind']} "
                    f"percentage input {name} is typed "
                    f"{in_types.get(name)}; percentages must be "
                    "Decimal or Integer",
                    f"Type {name}: Decimal in input: [...]."))

        def need_entity(code, rule, key="entity"):
            entity = entities.get(rule.get(key))
            if entity is None:
                out.append(_diag(
                    code, op,
                    f"operation {op['name']} money {rule['kind']} rule "
                    f"references undeclared entity {rule.get(key)!r}",
                    f"Declare entity {rule.get(key)} or fix the name."))
            return entity

        def need_field(code, rule, entity, key, ok=numeric_ok,
                       want="Money", what="minor-unit amounts must be "
                       "Money or Integer"):
            name = rule.get(key) if isinstance(key, str) else key[1]
            if name == "status":
                return True
            if name not in fields_of(entity):
                out.append(_diag(
                    code, op,
                    f"operation {op['name']} money {rule['kind']} rule "
                    f"references {entity['name']}.{name} which is not "
                    f"a declared field {fields_of(entity)}",
                    f"Add {name}: {want} to {entity['name']} fields or "
                    "fix the rule."))
                return False
            if not ok(types_of(entity).get(name)):
                out.append(_diag(
                    code, op,
                    f"operation {op['name']} money {rule['kind']} "
                    f"{entity['name']}.{name} is typed "
                    f"{types_of(entity).get(name)}; {what}",
                    f"Type {name}: {want} on {entity['name']}."))
            return True

        def need_plain_field(code, rule, entity, name):
            if name != "status" and name not in fields_of(entity):
                out.append(_diag(
                    code, op,
                    f"operation {op['name']} money {rule['kind']} rule "
                    f"references {entity['name']}.{name} which is not "
                    f"a declared field {fields_of(entity)}",
                    f"Add {name} to {entity['name']} fields or name "
                    "the field in the rule."))
                return False
            return True

        def check_own(code, rule, entity):
            keys = {"own_field", "own", "own_context"} & set(rule)
            if not keys:
                return
            if "own_field" not in rule or not ({"own", "own_context"} & set(rule)):
                out.append(_diag(code, op,
                    f"operation {op['name']} money {rule['kind']} own-records scoping needs own_field=<field> plus own=<input> and/or own_context=person; a partial declaration would silently not scope",
                    "Write own_field=owner_id own=owner_ref own_context=person or drop the own keys."))
                return
            if "own" in rule:
                need_input(code, rule, "own")
            if rule.get("own_context") not in (None, "person"):
                out.append(_diag(code, op,
                    f"operation {op['name']} money {rule['kind']} own_context={rule['own_context']!r} is unsupported; only own_context=person exists",
                    "Use own_context=person or own=<input>."))
            if entity is not None and rule["own_field"] != "owner_id":
                need_plain_field(code, rule, entity, rule["own_field"])

        for rule in rules:
            kind, code = rule["kind"], CODES[rule["kind"]]
            if kind == "ledger":
                need_input(code, rule, "debit_account")
                need_input(code, rule, "credit_account")
                need_numeric_input(code, rule, "debit_amount")
                need_numeric_input(code, rule, "credit_amount")
                if rule["debit_account"] == rule["credit_account"]:
                    out.append(_diag(
                        code, op,
                        f"operation {op['name']} ledger debit and "
                        "credit account are the same input "
                        f"{rule['debit_account']}; an entry cannot "
                        "debit and credit one account",
                        "Name two account inputs, e.g. "
                        "debit_account=debit_account "
                        "credit_account=credit_account."))
            elif kind == "escrow":
                entity = need_entity(code, rule)
                need_input(code, rule, "ref")
                if "release_amount" in rule:
                    need_numeric_input(code, rule, "release_amount")
                if "proportion" in rule and "proportion_field" in rule:
                    out.append(_diag(
                        code, op,
                        f"operation {op['name']} escrow declares both "
                        "proportion=<input> and proportion_field=; the "
                        "delivered proportion has one source",
                        "Keep proportion=<input> (declared at release) "
                        "or proportion_field=<field> (stored terms); "
                        "proportion_cap= may still ceiling either."))
                if "proportion" in rule:
                    need_percent_input(code, rule, rule["proportion"])
                ratio_keys = {"delivered", "ordered",
                              "delivered_field", "ordered_field"}
                if ratio_keys & set(rule):
                    input_pair = {"delivered", "ordered"} <= set(rule)
                    field_pair = {"delivered_field",
                                  "ordered_field"} <= set(rule)
                    if input_pair == field_pair:
                        out.append(_diag(code, op,
                            f"operation {op['name']} escrow ratio needs exactly one pair: delivered=<input> ordered=<input> or delivered_field=/ordered_field= on the hold; delivered_pct must be derived, not merely declared",
                            "Declare one ratio pair; proportion= is then cross-checked against it."))
                    if input_pair:
                        need_input(code, rule, "delivered")
                        need_input(code, rule, "ordered")
                    if "released_field" not in rule:
                        out.append(_diag(code, op,
                            f"operation {op['name']} escrow ratio cap needs released_field=<field> so cumulative releases stay under the derived proportion",
                            "Add released_field=released_minor."))
                if any(key in rule for key in (
                        "proportion", "proportion_field",
                        "proportion_cap_bp")) \
                        and "released_field" not in rule:
                    out.append(_diag(
                        code, op,
                        f"operation {op['name']} escrow proportion cap "
                        "needs released_field=<field>; without the "
                        "already-released total, cumulative releases "
                        "could each stay under the proportion and "
                        "together exceed it",
                        "Add released_field=released_minor and "
                        "increment it on every release."))
                if entity is not None:
                    need_field(code, rule, entity, "amount_field")
                    if "released_field" in rule:
                        need_field(code, rule, entity, "released_field")
                    if "proportion_field" in rule:
                        need_field(code, rule, entity, "proportion_field",
                                   ok=percent_ok, want="Decimal",
                                   what="percentages must be Decimal "
                                   "or Integer")
                    for ratio_field in ("delivered_field", "ordered_field"):
                        if ratio_field in rule:
                            need_field(code, rule, entity,
                                       (ratio_field, rule[ratio_field]),
                                       ok=percent_ok, want="Quantity",
                                       what="quantities must be Quantity, Decimal or Integer")
                    check_own(code, rule, entity)
                    if "status_field" in rule and \
                            rule["status_field"] not in fields_of(entity) \
                            and rule["status_field"] != "status":
                        out.append(_diag(
                            code, op,
                            f"operation {op['name']} escrow "
                            f"status_field={rule['status_field']} is not "
                            f"a field of {entity['name']}",
                            "Use status_field=status or a declared "
                            "field."))
                    lifecycle = lifecycle_of(entity)
                    bad = [s for s in rule["release_from"]
                           if s not in lifecycle]
                    if not rule["release_from"] or bad:
                        out.append(_diag(
                            code, op,
                            f"operation {op['name']} escrow "
                            f"release_from={rule['release_from']} must "
                            f"name states in {entity['name']} lifecycle "
                            f"{lifecycle}",
                            "List the delivered/arbitrated states "
                            "release is allowed from."))
                    elif set(rule["release_from"]) >= set(lifecycle):
                        out.append(_diag(
                            code, op,
                            f"operation {op['name']} escrow "
                            "release_from covers every lifecycle state; "
                            "the hold could release immediately, which "
                            "is not escrow",
                            "Exclude the held/funded states from "
                            "release_from."))
            elif kind == "split":
                need_numeric_input(code, rule, "total")
                parts = rule["parts"]
                names = [p["name"] for p in parts]
                if len(parts) < 2:
                    out.append(_diag(
                        code, op,
                        f"operation {op['name']} split has "
                        f"{len(parts)} part(s); a split needs at least "
                        "two", "Declare parts=[a_minor:70, b_minor:30]."))
                if len(set(names)) != len(names):
                    out.append(_diag(
                        code, op,
                        f"operation {op['name']} split part names "
                        f"repeat: {names}",
                        "Give every part a distinct field/input name."))
                if "ref" in rule:
                    need_input(code, rule, "ref")
                literal_bp = sum(p["percent_bp"] for p in parts
                                 if "percent_bp" in p)
                dynamic = [p for p in parts if "percent_bp" not in p]
                if not dynamic and literal_bp != 10000:
                    out.append(_diag(
                        code, op,
                        f"operation {op['name']} split percentages sum "
                        f"to {literal_bp / 100:g}, not exactly 100; the "
                        "missing share would vanish or be invented",
                        "Adjust parts=[...] percentages to sum to "
                        "exactly 100 (2dp allowed)."))
                if dynamic and literal_bp > 10000:
                    out.append(_diag(
                        code, op,
                        f"operation {op['name']} split literal "
                        f"percentages already sum to "
                        f"{literal_bp / 100:g}; per-order percentages "
                        "cannot bring the total back to exactly 100",
                        "Lower the literal parts below 100 so the "
                        "per-order parts complete the split."))
                for part in parts:
                    if part.get("percent_bp", 1) <= 0:
                        out.append(_diag(
                            code, op,
                            f"operation {op['name']} split part "
                            f"{part['name']} has a non-positive "
                            "percentage",
                            "Every literal part must be above 0 "
                            "percent; a per-order part may be 0."))
                    if "percent_input" in part:
                        need_percent_input(code, rule,
                                           part["percent_input"])
                    if "percent_entity" in part:
                        if "ref" not in rule:
                            out.append(_diag(
                                code, op,
                                f"operation {op['name']} split part "
                                f"{part['name']} reads "
                                f"{part['percent_entity']}."
                                f"{part['percent_field']} but the rule "
                                "names no record: add ref=<input>",
                                "Add ref=<input naming the record "
                                "that carries the percentages>."))
                        source_entity = entities.get(
                            part["percent_entity"])
                        if source_entity is None:
                            out.append(_diag(
                                code, op,
                                f"operation {op['name']} split part "
                                f"{part['name']} references undeclared "
                                f"entity {part['percent_entity']!r}",
                                f"Declare entity "
                                f"{part['percent_entity']} or fix the "
                                "part."))
                        else:
                            need_field(
                                code, rule, source_entity,
                                ("percent_field", part["percent_field"]),
                                ok=percent_ok, want="Decimal",
                                what="percentages must be Decimal or "
                                "Integer")
                    if part["name"] in inputs:
                        if not numeric_ok(in_types.get(part["name"])):
                            out.append(_diag(
                                code, op,
                                f"operation {op['name']} split part "
                                f"{part['name']} is typed "
                                f"{in_types.get(part['name'])}; parts "
                                "are minor units (Money/Integer)",
                                f"Type {part['name']}: Money."))
                    elif created and part["name"] in fields_of(
                            entities[created]):
                        if not numeric_ok(types_of(
                                entities[created]).get(part["name"])):
                            out.append(_diag(
                                code, op,
                                f"operation {op['name']} split part "
                                f"{part['name']} on {created} is not "
                                "Money/Integer typed",
                                f"Type {part['name']}: Money on "
                                f"{created}."))
                    else:
                        out.append(_diag(
                            code, op,
                            f"operation {op['name']} split part "
                            f"{part['name']} is neither an operation "
                            "input nor a field of the created entity "
                            f"({created or 'none'}); its allocation "
                            "would have nowhere to land",
                            f"Add {part['name']}: Money to input: "
                            "[...] (validated exactly) or to the "
                            "created entity's fields (computed and "
                            "injected)."))
            elif kind == "rotation":
                need_input(code, rule, "recipient")
                need_input(code, rule, "cycle")
                if "scope" in rule:
                    need_input(code, rule, "scope")
                paid = need_entity(code, rule, "paid_entity")
                if paid is not None:
                    for key, default in (
                            ("paid_member_field", rule["recipient"]),
                            ("paid_cycle_field", rule["cycle"])):
                        name = rule.get(key, default)
                        if name not in fields_of(paid):
                            out.append(_diag(
                                code, op,
                                f"operation {op['name']} rotation "
                                f"history needs {paid['name']}.{name} "
                                f"(fields: {fields_of(paid)}); paid "
                                "recipients per cycle are read from "
                                "there",
                                f"Add {name} to {paid['name']} fields "
                                f"or set {key}=<field>."))
                has_order = bool(rule.get("order"))
                has_members = bool(rule.get("members_entity"))
                if has_order == has_members:
                    out.append(_diag(
                        code, op,
                        f"operation {op['name']} rotation must declare "
                        "exactly one order source: order=[...] or "
                        "members_entity=... with member_field and "
                        "position_field",
                        "Declare one order source; two would disagree "
                        "about who is next."))
                if has_order:
                    if len(rule["order"]) < 2 or len(
                            set(rule["order"])) != len(rule["order"]):
                        out.append(_diag(
                            code, op,
                            f"operation {op['name']} rotation order "
                            f"{rule['order']} must list at least two "
                            "distinct recipients",
                            "Write order=[first, second, ...] with "
                            "each recipient once."))
                if has_members:
                    members = need_entity(code, rule, "members_entity")
                    for key in ("member_field", "position_field"):
                        if key not in rule:
                            out.append(_diag(
                                code, op,
                                f"operation {op['name']} rotation "
                                f"members_entity needs {key}=<field>",
                                f"Add {key}=... naming the "
                                "membership field."))
                        elif members is not None and \
                                rule[key] not in fields_of(members):
                            out.append(_diag(
                                code, op,
                                f"operation {op['name']} rotation "
                                f"{key}={rule[key]} is not a field of "
                                f"{members['name']} "
                                f"{fields_of(members)}",
                                "Fix the field name or declare it."))
            elif kind == "deposit":
                entity = need_entity(code, rule)
                need_input(code, rule, "ref")
                record_keys = {"required_entity", "required_ref",
                               "required_field"}
                has_record = bool(record_keys & set(rule))
                sources = (("required" in rule)
                           + ("required_minor" in rule) + has_record)
                if sources != 1:
                    out.append(_diag(
                        code, op,
                        f"operation {op['name']} deposit must declare "
                        "exactly one requirement source: "
                        "required=<input>, required_minor=<minor "
                        "units>, or the stored terms "
                        "required_entity=/required_ref=/required_field=",
                        "Declare the deposit the service needs, e.g. "
                        "required_entity=Booking required_ref=booking "
                        "required_field=deposit_required_minor."))
                if has_record and not record_keys <= set(rule):
                    out.append(_diag(
                        code, op,
                        f"operation {op['name']} deposit stored-terms "
                        f"form is missing "
                        f"{sorted(record_keys - set(rule))}; the "
                        "required amount is read from a named record "
                        "field, all three keys together",
                        "Write required_entity=<Entity> "
                        "required_ref=<input> "
                        "required_field=<Money field>."))
                if "required" in rule:
                    need_numeric_input(code, rule, "required")
                if "required_minor" in rule:
                    literal = minor_units(rule["required_minor"])
                    if literal is None or literal <= 0:
                        out.append(_diag(
                            code, op,
                            f"operation {op['name']} deposit "
                            f"required_minor={rule['required_minor']!r} "
                            "is not a positive exact minor-unit amount",
                            "Write required_minor as a positive "
                            "integer of minor units."))
                if record_keys <= set(rule):
                    need_input(code, rule, "required_ref")
                    terms = need_entity(code, rule, "required_entity")
                    if terms is not None:
                        need_field(code, rule, terms, "required_field")
                if entity is not None:
                    if rule["reference_field"] not in fields_of(entity) \
                            and rule["reference_field"] != "id":
                        out.append(_diag(
                            code, op,
                            f"operation {op['name']} deposit "
                            f"reference_field={rule['reference_field']} "
                            f"is not a field of {entity['name']} "
                            f"{fields_of(entity)}",
                            "Name the deposit field that references "
                            "the service/booking."))
                    need_field(code, rule, entity, "amount_field")
                    check_own(code, rule, entity)
                    accepted = rule.get("accepted") or []
                    lifecycle = lifecycle_of(entity)
                    bad = [s for s in accepted if s not in lifecycle]
                    if bad:
                        out.append(_diag(
                            code, op,
                            f"operation {op['name']} deposit "
                            f"accepted={accepted} names states outside "
                            f"{entity['name']} lifecycle {lifecycle}",
                            "Accept only confirmed/paid states."))
            elif kind == "equals":
                need_numeric_input(code, rule, "amount")
                need_input(code, rule, "ref")
                entity = need_entity(code, rule)
                if entity is not None:
                    need_field(code, rule, entity, "field")
                    check_own(code, rule, entity)
            elif kind == "mandate":
                need_input(code, rule, "ref")
                need_input(code, rule, "actor")
                need_numeric_input(code, rule, "amount")
                if "scope" in rule:
                    need_input(code, rule, "scope")
                if "expires_field" in rule and "today" not in rule:
                    out.append(_diag(
                        code, op,
                        f"operation {op['name']} mandate "
                        "expires_field= needs today=<input>; expiry "
                        "is judged against a declared date, never a "
                        "hidden clock",
                        "Add today: Date to input: [...] and "
                        "today=today to the rule."))
                if "today" in rule and "expires_field" not in rule:
                    out.append(_diag(
                        code, op,
                        f"operation {op['name']} mandate today= has "
                        "no expires_field= to compare against; the "
                        "mandate would never expire",
                        "Add expires_field=expires_on or drop "
                        "today=."))
                if "today" in rule:
                    need_input(code, rule, "today")
                usage_keys = {"usage_entity", "usage_ref_field",
                              "usage_amount_field"}
                if "total_limit_field" in rule or usage_keys & set(rule):
                    if "total_limit_field" not in rule or not usage_keys <= set(rule):
                        out.append(_diag(code, op,
                            f"operation {op['name']} mandate cumulative total needs total_limit_field= plus usage_entity=/usage_ref_field=/usage_amount_field= naming the accepted usage history; a partial declaration would not enforce the total",
                            "Declare total_limit_field=total_limit_minor usage_entity=Settlement usage_ref_field=mandate_ref usage_amount_field=release_minor usage_accepted=[settled] together."))
                    if usage_keys <= set(rule):
                        usage = need_entity(code, rule, "usage_entity")
                        if usage is not None:
                            need_plain_field(code, rule, usage, rule["usage_ref_field"])
                            need_field(code, rule, usage, ("usage_amount_field", rule["usage_amount_field"]))
                            if "usage_status_field" in rule:
                                need_plain_field(code, rule, usage, rule["usage_status_field"])
                            accepted = rule.get("usage_accepted") or []
                            lifecycle = lifecycle_of(usage)
                            bad = [x for x in accepted if x not in lifecycle]
                            if bad:
                                out.append(_diag(code, op,
                                    f"operation {op['name']} mandate usage_accepted={accepted} names states outside {usage['name']} lifecycle {lifecycle}",
                                    "Accept only settled/confirmed usage states."))
                entity = need_entity(code, rule)
                if entity is not None:
                    need_plain_field(code, rule, entity,
                                     rule.get("actor_field", "actor"))
                    need_plain_field(code, rule, entity,
                                     rule.get("operation_field",
                                              "operation"))
                    need_field(code, rule, entity,
                               ("limit_field",
                                rule.get("limit_field", "limit_minor")))
                    if "total_limit_field" in rule:
                        need_field(code, rule, entity,
                                   ("total_limit_field", rule["total_limit_field"]))
                    check_own(code, rule, entity)
                    if "scope" in rule:
                        need_plain_field(
                            code, rule, entity,
                            rule.get("scope_field", "scope"))
                    if "expires_field" in rule:
                        need_plain_field(code, rule, entity,
                                         rule["expires_field"])
                    if "status_field" in rule:
                        need_plain_field(code, rule, entity,
                                         rule["status_field"])
                    active = rule.get("active") or ["active"]
                    lifecycle = lifecycle_of(entity)
                    bad = [s for s in active if s not in lifecycle]
                    if lifecycle and (not active or bad):
                        out.append(_diag(
                            code, op,
                            f"operation {op['name']} mandate "
                            f"active={active} must name states in "
                            f"{entity['name']} lifecycle {lifecycle}",
                            "List the live mandate states, e.g. "
                            "active=[granted]; revoked/expired states "
                            "stay out."))
            elif kind == "pool":
                need_numeric_input(code, rule, "amount")
                need_input(code, rule, "scope")
                entity = need_entity(code, rule)
                if entity is not None:
                    need_field(code, rule, entity, "amount_field")
                    need_plain_field(code, rule, entity, rule["scope_field"])
                    if "status_field" in rule:
                        need_plain_field(code, rule, entity, rule["status_field"])
                    check_own(code, rule, entity)
                    accepted = rule.get("accepted") or []
                    lifecycle = lifecycle_of(entity)
                    bad = [x for x in accepted if x not in lifecycle]
                    if bad:
                        out.append(_diag(code, op,
                            f"operation {op['name']} pool accepted={accepted} names states outside {entity['name']} lifecycle {lifecycle}",
                            "Accept only confirmed/settled pool states."))
    return out


# ---------------------------------------------------------- enforcement

def _violation(rule, message, **extra):
    return {"code": CODES[rule["kind"]], "kind": rule["kind"],
            "message": message, **extra}


def _find_ref(records, ref):
    """The one record a reference names, or (None, ambiguous_bool)."""
    if ref in (None, ""):
        return None, False
    by_id = [r for r in records
             if str(r.get("_id", "")) == str(ref)
             or str(r.get("id", "")) == str(ref)]
    if len(by_id) == 1:
        return by_id[0], False
    if len(by_id) > 1:
        return None, True
    hits = [r for r in records
            if any(str(v) == str(ref) for v in r.values()
                   if v not in (None, ""))]
    if len(hits) == 1:
        return hits[0], False
    return None, len(hits) > 1


# Public: the simulator seeds the same records enforcement reads.
find_ref = _find_ref


def _iso_date(value):
    """YYYY-MM-DD prefix of an ISO date/datetime, or None."""
    text = str(value or "")[:10]
    return text if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text) else None


def ratio_bp(delivered, ordered):
    """Delivered proportion in basis points, exact and floored.

    Quantities may be decimal (kg); arithmetic is rational, never
    float. Returns None for non-numeric, negative delivered, or
    non-positive ordered. Flooring is conservative: 1/3 is 3333bp,
    so a declared 33.34% is refused rather than rounded up.
    """
    def fraction(value):
        if isinstance(value, bool) or value is None:
            return None
        try:
            return Fraction(Decimal(str(value).strip()))
        except (InvalidOperation, ValueError, AttributeError):
            return None
    num, den = fraction(delivered), fraction(ordered)
    if num is None or den is None or num < 0 or den <= 0:
        return None
    return int(num * 10000 // den)


def _own_expected(rule, inputs, context):
    """Owner value a rule scopes to, or (None, declared_bool).

    Authenticated person context wins over caller input when the
    rule declares own_context=person or scopes owner_id: a caller
    cannot name someone else and borrow their records.
    """
    if "own_field" not in rule:
        return None, False
    person = (context or {}).get("person_id")
    if person not in (None, "") and (
            rule.get("own_context") == "person"
            or rule.get("own_field") == "owner_id"):
        return person, True
    if rule.get("own_context") == "person" and "own" not in rule:
        return None, True  # declared, but no identity: fail closed
    return inputs.get(rule.get("own")), True


def _own_ok(rule, record, inputs, context):
    expected, declared = _own_expected(rule, inputs, context)
    if not declared:
        return True
    if expected in (None, ""):
        return False
    return str(record.get(rule["own_field"], "")) == str(expected)


def enforce_money(op, inputs, records_by_entity, context=None):
    """(violations, computed) for one operation execution.

    ``records_by_entity`` is the pre-operation store; a non-empty
    violations list means refuse and write nothing. ``computed``
    carries split allocations for parts that are created-entity
    fields rather than inputs, to inject into the created record.
    """
    rules, errors = money_rules(op)
    violations = [{"code": code, "kind": "malformed", "message": message}
                  for code, message in errors]
    computed = {}
    for rule in rules:
        kind = rule["kind"]
        if kind == "ledger":
            debit_acct = inputs.get(rule["debit_account"])
            credit_acct = inputs.get(rule["credit_account"])
            debit = minor_units(inputs.get(rule["debit_amount"]))
            credit = minor_units(inputs.get(rule["credit_amount"]))
            if debit_acct in (None, "") or credit_acct in (None, ""):
                violations.append(_violation(
                    rule, "ledger entry needs both a debit and a "
                    "credit account"))
            elif str(debit_acct) == str(credit_acct):
                violations.append(_violation(
                    rule, f"ledger entry debits and credits the same "
                    f"account {debit_acct!r}"))
            if debit is None or credit is None:
                violations.append(_violation(
                    rule, "ledger amounts must be exact minor units "
                    f"(got debit={inputs.get(rule['debit_amount'])!r}, "
                    f"credit={inputs.get(rule['credit_amount'])!r}); "
                    "fractional money is never rounded"))
            elif debit <= 0 or credit <= 0:
                violations.append(_violation(
                    rule, f"ledger amounts must be positive minor "
                    f"units (got debit={debit}, credit={credit})"))
            elif debit != credit:
                violations.append(_violation(
                    rule, f"unbalanced ledger entry: debit {debit} "
                    f"minor units != credit {credit} minor units",
                    debit_minor=debit, credit_minor=credit))
        elif kind == "escrow":
            records = records_by_entity.get(rule["entity"], [])
            ref = inputs.get(rule["ref"])
            record, ambiguous = _find_ref(records, ref)
            if record is None:
                violations.append(_violation(
                    rule, f"escrow hold {ref!r} "
                    + ("is ambiguous" if ambiguous else "not found")
                    + f" in {rule['entity']}; release refused"))
                continue
            if not _own_ok(rule, record, inputs, context):
                violations.append(_violation(
                    rule, f"escrow hold {ref!r} is not in the "
                    "declared own-records scope; release refused"))
                continue
            status = record.get(rule.get("status_field", "status"))
            if str(status) not in rule["release_from"]:
                violations.append(_violation(
                    rule, f"escrow release refused: {rule['entity']} "
                    f"is {status!r}, release is allowed only from "
                    f"{rule['release_from']} (early release)",
                    status=status, release_from=rule["release_from"]))
                continue
            held = minor_units(record.get(rule["amount_field"]))
            released = minor_units(record.get(
                rule["released_field"], 0)) \
                if "released_field" in rule else 0
            if held is None or released is None or held < 0 \
                    or released < 0:
                violations.append(_violation(
                    rule, f"escrow hold amounts are not exact minor "
                    f"units (held={record.get(rule['amount_field'])!r}, "
                    f"released={released!r}); release refused"))
                continue
            remaining = held - released
            amount = None
            if "release_amount" in rule:
                amount = minor_units(inputs.get(rule["release_amount"]))
                if amount is None or amount <= 0:
                    violations.append(_violation(
                        rule, "escrow release amount must be positive "
                        "exact minor units (got "
                        f"{inputs.get(rule['release_amount'])!r})"))
                    amount = None
                elif amount > remaining:
                    violations.append(_violation(
                        rule, f"escrow release of {amount} minor units "
                        f"exceeds the {remaining} still held "
                        f"(held {held}, already released {released})",
                        held_minor=held, released_minor=released))
                    amount = None
            elif remaining <= 0:
                violations.append(_violation(
                    rule, f"escrow hold has nothing left to release "
                    f"(held {held}, already released {released})"))
            else:
                amount = remaining
            # Partial-release proportion cap: cumulative releases
            # never exceed the declared proportion of what is held.
            proportions = []
            declared_bp = None
            if "proportion" in rule:
                declared_bp = percent_to_bp(inputs.get(rule["proportion"]))
                proportions.append(declared_bp)
            if "proportion_field" in rule:
                declared_bp = percent_to_bp(
                    record.get(rule["proportion_field"]))
                proportions.append(declared_bp)
            if "delivered" in rule or "delivered_field" in rule:
                delivered_q = inputs.get(rule["delivered"]) \
                    if "delivered" in rule else record.get(
                        rule["delivered_field"])
                ordered_q = inputs.get(rule["ordered"]) \
                    if "ordered" in rule else record.get(
                        rule["ordered_field"])
                derived_bp = ratio_bp(delivered_q, ordered_q)
                if derived_bp is None or derived_bp > 10000:
                    violations.append(_violation(
                        rule, "escrow delivered ratio needs exact "
                        f"quantities (delivered={delivered_q!r}, "
                        f"ordered={ordered_q!r}) with delivered "
                        "between zero and ordered; release refused"))
                    proportions.append(None)
                else:
                    if declared_bp is not None and \
                            declared_bp != derived_bp:
                        violations.append(_violation(
                            rule, f"declared delivered_pct "
                            f"{declared_bp / 100:g}% does not equal "
                            f"the delivered ratio {delivered_q!r}/"
                            f"{ordered_q!r} = {derived_bp / 100:g}% "
                            "(floored to 2dp); release refused",
                            declared_bp=declared_bp,
                            derived_bp=derived_bp))
                    proportions.append(derived_bp)
            if "proportion_cap_bp" in rule:
                proportions.append(rule["proportion_cap_bp"])
            if proportions and amount is not None:
                if any(bp is None or bp > 10000 for bp in proportions):
                    violations.append(_violation(
                        rule, "escrow release proportion must be a "
                        "percentage in [0, 100] with at most 2dp; "
                        "release refused"))
                else:
                    effective_bp = min(proportions)
                    cap_minor = held * effective_bp // 10000
                    if released + amount > cap_minor:
                        violations.append(_violation(
                            rule, f"escrow release refused: "
                            f"{released} already released + {amount} "
                            f"would exceed {effective_bp / 100:g}% of "
                            f"the {held} held (cap {cap_minor} minor "
                            "units); partial release is capped by "
                            "the declared proportion",
                            held_minor=held,
                            released_minor=released,
                            proportion_bp=effective_bp,
                            cap_minor=cap_minor))
        elif kind == "split":
            total = minor_units(inputs.get(rule["total"]))
            if total is None or total <= 0:
                violations.append(_violation(
                    rule, "split total must be positive exact minor "
                    f"units (got {inputs.get(rule['total'])!r})"))
                continue
            # Per-order percentages: literal, input, or the
            # referenced record's stored terms.
            percents_bp = []
            unresolved = False
            for part in rule["parts"]:
                if "percent_bp" in part:
                    percents_bp.append(part["percent_bp"])
                elif "percent_input" in part:
                    percents_bp.append(percent_to_bp(
                        inputs.get(part["percent_input"])))
                else:
                    record, ambiguous = _find_ref(
                        records_by_entity.get(part["percent_entity"], []),
                        inputs.get(rule.get("ref")))
                    if record is None:
                        violations.append(_violation(
                            rule, f"split part {part['name']} reads "
                            f"{part['percent_entity']}."
                            f"{part['percent_field']} but the record "
                            f"{inputs.get(rule.get('ref'))!r} "
                            + ("is ambiguous" if ambiguous
                               else "was not found")
                            + "; split refused"))
                        unresolved = True
                        percents_bp.append(None)
                    else:
                        percents_bp.append(percent_to_bp(
                            record.get(part["percent_field"])))
            if unresolved:
                continue
            if any(bp is None or bp > 10000 for bp in percents_bp):
                violations.append(_violation(
                    rule, "split percentages must each be a percentage "
                    "in [0, 100] with at most 2dp; split refused"))
                continue
            if sum(percents_bp) != 10000:
                violations.append(_violation(
                    rule, f"split percentages sum to "
                    f"{sum(percents_bp) / 100:g}, not exactly 100; "
                    "the missing share would vanish or be invented, "
                    "so the split is refused",
                    percent_sum_bp=sum(percents_bp)))
                continue
            allocation = largest_remainder(total, percents_bp)
            for part, bp, expected in zip(rule["parts"], percents_bp,
                                          allocation):
                if part["name"] in inputs \
                        and inputs[part["name"]] not in (None, ""):
                    supplied = minor_units(inputs[part["name"]])
                    if supplied != expected:
                        violations.append(_violation(
                            rule, f"split part {part['name']} is "
                            f"{inputs[part['name']]!r} minor units; "
                            f"the exact largest-remainder share of "
                            f"{total} at {bp / 100:g}% "
                            f"is {expected} (parts must sum to the "
                            "total exactly, no rounding theft)",
                            part=part["name"], expected_minor=expected))
                else:
                    computed[part["name"]] = expected
        elif kind == "rotation":
            recipient = inputs.get(rule["recipient"])
            cycle = inputs.get(rule["cycle"])
            scope = inputs.get(rule["scope"]) if "scope" in rule else None
            if rule.get("order"):
                order = [str(name) for name in rule["order"]]
            else:
                members = records_by_entity.get(
                    rule["members_entity"], [])
                if "scope" in rule:
                    members = [m for m in members
                               if str(m.get(rule["scope"], ""))
                               == str(scope)]
                positioned = []
                seen_positions = set()
                duplicate = False
                for member in members:
                    position = minor_units(
                        member.get(rule["position_field"]))
                    name = member.get(rule["member_field"])
                    if position is None or name in (None, ""):
                        continue
                    if position in seen_positions:
                        duplicate = True
                    seen_positions.add(position)
                    positioned.append((position, str(name)))
                if duplicate:
                    violations.append(_violation(
                        rule, "rotation order is ambiguous: two "
                        f"{rule['members_entity']} records share a "
                        f"{rule['position_field']}"))
                    continue
                order = [name for _, name in sorted(positioned)]
            if len(order) < 2:
                violations.append(_violation(
                    rule, "rotation has fewer than two members in "
                    "order; payout refused until the roster is "
                    "declared"))
                continue
            if len(set(order)) != len(order):
                violations.append(_violation(
                    rule, f"rotation order repeats a recipient: "
                    f"{order}"))
                continue
            paid_field = rule.get("paid_member_field", rule["recipient"])
            cycle_field = rule.get("paid_cycle_field", rule["cycle"])
            paid = []
            for record in records_by_entity.get(rule["paid_entity"], []):
                if str(record.get("status", "")) in (
                        "void", "cancelled", "canceled", "archived",
                        "refunded"):
                    continue  # a void payout never consumed the turn
                if str(record.get(cycle_field, "")) != str(cycle):
                    continue
                if "scope" in rule and str(
                        record.get(rule["scope"], "")) != str(scope):
                    continue
                paid.append(str(record.get(paid_field, "")))
            unknown_paid = [p for p in paid if p not in order]
            if unknown_paid:
                violations.append(_violation(
                    rule, f"rotation history for cycle {cycle!r} "
                    f"names recipient(s) outside the order "
                    f"{unknown_paid}; payout refused"))
                continue
            expected = next((name for name in order
                             if name not in paid), None)
            if expected is None:
                violations.append(_violation(
                    rule, f"rotation cycle {cycle!r} is complete: "
                    "every member has received; start a new cycle "
                    "instead of paying anyone twice",
                    cycle=cycle))
            elif str(recipient) != expected:
                reason = ("already received in this cycle"
                          if str(recipient) in paid
                          else "is out of turn")
                violations.append(_violation(
                    rule, f"rotation payout refused: {recipient!r} "
                    f"{reason}; next recipient in cycle {cycle!r} "
                    f"is {expected!r}",
                    expected_recipient=expected, cycle=cycle))
        elif kind == "deposit":
            if "required_minor" in rule:
                required = minor_units(rule["required_minor"])
            elif "required_entity" in rule:
                # Stored terms: the referenced record, not the
                # caller, says how much deposit is required.
                terms_ref = inputs.get(rule["required_ref"])
                terms, ambiguous = _find_ref(
                    records_by_entity.get(rule["required_entity"], []),
                    terms_ref)
                if terms is None:
                    violations.append(_violation(
                        rule, f"deposit terms record {terms_ref!r} "
                        + ("is ambiguous" if ambiguous else "not found")
                        + f" in {rule['required_entity']}; service "
                        "refused until the stored terms are known"))
                    continue
                required = minor_units(terms.get(rule["required_field"]))
                if required is None or required < 0:
                    violations.append(_violation(
                        rule, f"stored deposit requirement "
                        f"{rule['required_entity']}."
                        f"{rule['required_field']} is "
                        f"{terms.get(rule['required_field'])!r}, not "
                        "exact minor units; service refused"))
                    continue
            else:
                required = minor_units(inputs.get(rule["required"]))
            if required is None or required < 0:
                violations.append(_violation(
                    rule, "required deposit must be exact minor units "
                    "of zero or more"))
                continue
            if required == 0:
                continue  # stored terms demand no deposit (emergency)
            ref = inputs.get(rule["ref"])
            accepted = rule.get("accepted") or []
            status_field = rule.get("status_field", "status")
            recorded = 0
            corrupt = False
            for record in records_by_entity.get(rule["entity"], []):
                reference = record.get(rule["reference_field"])
                if rule["reference_field"] == "id":
                    reference = record.get("_id", record.get("id"))
                if str(reference) != str(ref):
                    continue
                if accepted and str(record.get(status_field)) \
                        not in accepted:
                    continue
                if not _own_ok(rule, record, inputs, context):
                    continue  # another owner's deposit never counts
                amount = minor_units(record.get(rule["amount_field"]))
                if amount is None or amount < 0:
                    corrupt = True
                    continue
                recorded += amount
            if corrupt:
                violations.append(_violation(
                    rule, f"a {rule['entity']} record for {ref!r} "
                    "has a non-exact minor-unit amount; service "
                    "refused until the deposit record is corrected"))
            elif recorded < required:
                violations.append(_violation(
                    rule, f"deposit-before-service refused: "
                    f"{recorded} minor units of accepted deposit "
                    f"recorded for {ref!r}, {required} required",
                    recorded_minor=recorded, required_minor=required))
        elif kind == "equals":
            amount = minor_units(inputs.get(rule["amount"]))
            ref = inputs.get(rule["ref"])
            record, ambiguous = _find_ref(
                records_by_entity.get(rule["entity"], []), ref)
            if record is None:
                violations.append(_violation(
                    rule, f"stored-terms record {ref!r} "
                    + ("is ambiguous" if ambiguous else "not found")
                    + f" in {rule['entity']}; amount equality cannot "
                    "be verified, operation refused"))
                continue
            if not _own_ok(rule, record, inputs, context):
                violations.append(_violation(
                    rule, f"stored-terms record {ref!r} is not in "
                    "the declared own-records scope; operation "
                    "refused"))
                continue
            stored = minor_units(record.get(rule["field"]))
            if amount is None or amount < 0 or stored is None \
                    or stored < 0:
                violations.append(_violation(
                    rule, f"amount equality needs exact minor units "
                    f"(amount={inputs.get(rule['amount'])!r}, "
                    f"{rule['entity']}.{rule['field']}="
                    f"{record.get(rule['field'])!r}); fractional "
                    "money is never rounded"))
            elif amount != stored:
                violations.append(_violation(
                    rule, f"amount {amount} minor units does not "
                    f"equal the stored terms {rule['entity']}."
                    f"{rule['field']} = {stored} minor units; "
                    "refused to the exact minor unit",
                    amount_minor=amount, stored_minor=stored))
        elif kind == "mandate":
            ref = inputs.get(rule["ref"])
            record, ambiguous = _find_ref(
                records_by_entity.get(rule["entity"], []), ref)
            if record is None:
                violations.append(_violation(
                    rule, f"mandate {ref!r} "
                    + ("is ambiguous" if ambiguous else "not found")
                    + f" in {rule['entity']}; operation refused "
                    "without an active mandate"))
                continue
            if not _own_ok(rule, record, inputs, context):
                violations.append(_violation(
                    rule, f"mandate {ref!r} is not in the declared "
                    "own-records scope; operation refused"))
                continue
            active = rule.get("active") or ["active"]
            status = record.get(rule.get("status_field", "status"))
            if str(status) not in active:
                violations.append(_violation(
                    rule, f"mandate is {status!r}, not in the active "
                    f"states {active}; operation refused",
                    status=status))
            actor_field = rule.get("actor_field", "actor")
            if str(record.get(actor_field, "")) != str(
                    inputs.get(rule["actor"], "")):
                violations.append(_violation(
                    rule, f"mandate belongs to "
                    f"{record.get(actor_field)!r}, not "
                    f"{inputs.get(rule['actor'])!r}; operation "
                    "refused for the wrong actor"))
            operation_field = rule.get("operation_field", "operation")
            expected_op = rule.get("operation", op.get("name"))
            granted_op = str(record.get(operation_field, ""))
            if granted_op not in (str(expected_op), "*"):
                violations.append(_violation(
                    rule, f"mandate covers {granted_op!r}, not "
                    f"{expected_op!r}; operation refused outside "
                    "the mandate scope"))
            if "scope" in rule:
                scope_field = rule.get("scope_field", "scope")
                if str(record.get(scope_field, "")) != str(
                        inputs.get(rule["scope"], "")):
                    violations.append(_violation(
                        rule, f"mandate scope "
                        f"{record.get(scope_field)!r} does not match "
                        f"{inputs.get(rule['scope'])!r}; operation "
                        "refused"))
            amount = minor_units(inputs.get(rule["amount"]))
            limit_field = rule.get("limit_field", "limit_minor")
            limit = minor_units(record.get(limit_field))
            if amount is None or amount <= 0 or limit is None \
                    or limit < 0:
                violations.append(_violation(
                    rule, f"mandate limit check needs exact minor "
                    f"units (amount={inputs.get(rule['amount'])!r}, "
                    f"{rule['entity']}.{limit_field}="
                    f"{record.get(limit_field)!r}); operation "
                    "refused"))
            elif amount > limit:
                violations.append(_violation(
                    rule, f"amount {amount} minor units exceeds the "
                    f"mandate per-transaction limit {limit} minor "
                    "units; operation refused",
                    amount_minor=amount, limit_minor=limit))
            if "total_limit_field" in rule:
                total_limit = minor_units(
                    record.get(rule["total_limit_field"]))
                used, corrupt = 0, False
                accepted = rule.get("usage_accepted") or []
                usage_status = rule.get("usage_status_field", "status")
                for usage in records_by_entity.get(
                        rule.get("usage_entity"), []):
                    if str(usage.get(rule.get("usage_ref_field"), "")) \
                            != str(ref):
                        continue
                    if accepted and str(usage.get(usage_status)) \
                            not in accepted:
                        continue
                    prior = minor_units(
                        usage.get(rule.get("usage_amount_field")))
                    if prior is None or prior < 0:
                        corrupt = True
                        continue
                    used += prior
                if amount is None or total_limit is None \
                        or total_limit < 0 or corrupt:
                    violations.append(_violation(
                        rule, "mandate cumulative total check needs "
                        "exact minor units in the total limit and "
                        "every accepted usage record; operation "
                        "refused"))
                elif used + amount > total_limit:
                    violations.append(_violation(
                        rule, f"mandate cumulative total exceeded: "
                        f"{used} minor units already used + {amount} "
                        f"would exceed the total limit "
                        f"{total_limit} minor units; operation "
                        "refused",
                        used_minor=used, amount_minor=amount,
                        total_limit_minor=total_limit))
            if "expires_field" in rule:
                expires = _iso_date(record.get(rule["expires_field"]))
                today = _iso_date(inputs.get(rule.get("today")))
                if expires is None or today is None:
                    violations.append(_violation(
                        rule, f"mandate expiry needs ISO dates "
                        f"({rule['expires_field']}="
                        f"{record.get(rule['expires_field'])!r}, "
                        f"today={inputs.get(rule.get('today'))!r}); "
                        "operation refused"))
                elif expires < today:
                    violations.append(_violation(
                        rule, f"mandate expired on {expires} "
                        f"(today {today}); operation refused",
                        expires_on=expires, today=today))
        elif kind == "pool":
            amount = minor_units(inputs.get(rule["amount"]))
            scope = inputs.get(rule["scope"])
            accepted = rule.get("accepted") or []
            status_field = rule.get("status_field", "status")
            pooled, counted, corrupt = 0, 0, False
            for record in records_by_entity.get(rule["entity"], []):
                if str(record.get(rule["scope_field"], "")) != str(scope):
                    continue
                if accepted and str(record.get(status_field)) \
                        not in accepted:
                    continue
                if not _own_ok(rule, record, inputs, context):
                    continue
                value = minor_units(record.get(rule["amount_field"]))
                if value is None or value < 0:
                    corrupt = True
                    continue
                pooled += value
                counted += 1
            if amount is None or amount <= 0:
                violations.append(_violation(
                    rule, "pool amount must be positive exact minor "
                    f"units (got {inputs.get(rule['amount'])!r})"))
            elif corrupt:
                violations.append(_violation(
                    rule, f"a {rule['entity']} record in scope "
                    f"{scope!r} has a non-exact minor-unit amount; "
                    "pool payout refused"))
            elif counted == 0 or pooled != amount:
                violations.append(_violation(
                    rule, f"pool amount {amount} minor units does "
                    f"not equal the pooled sum {pooled} minor units "
                    f"from {counted} accepted {rule['entity']} "
                    f"record(s) in scope {scope!r}; refused to the "
                    "exact minor unit",
                    amount_minor=amount, pooled_minor=pooled,
                    pooled_records=counted))
    return violations, computed
