"""Scope checker: the compiler refuses fragments.

Every diagnostic is structured for an agent: stable code, node id,
violated rule, impact graph, and an exact repair. A small model applies
one repair at a time and re-checks.

Diagnostic codes
----------------
Code  Severity        Rule
----  --------------  -----------------------------------------------------
W000  error           parse error (raised by the parser, not here)
W001  error           product missing, or missing outcome/targets
W002  error           entity missing fields/lifecycle/invariant/privacy
W003  error           operation missing actor/input/effect/failure, or
                      operation actor not declared
W004  error           journey missing steps/empty/error/offline branches
W005  error           design missing palette/type/voice/motion, or
                      surface missing journeys/design
W006  error           money-moving operation but no policy Money
W007  error/warning   unknown missing blocks/question (error); a fully
                      declared open unknown (warning)
W008  error           duplicate node, or surface referencing an unknown
                      journey/design
W009  error/warning   consent missing actor, operations/scope, or
                      limits/rule, or referencing an undeclared
                      actor/operation (error); money-moving operation
                      with no consent node at all (warning: consent
                      recommended, a Money policy may already govern it)
W010  error/warning   workflow missing trigger (cadence/schedule count
                      as a time trigger)/steps, a PascalCase step
                      referencing an undeclared operation, or no
                      failure path at all -- none of
                      failure/retry/compensation (error); some but not
                      all of failure/retry/compensation declared
                      (warning: resilience depth, not structure)
W011  error/warning   budget missing metric/limit (error); limit with
                      no number in it, or native targets
                      (ios/android/windows) with no budget node
                      (warning: an undeclared/unenforceable budget is
                      a risk, not a broken reference)
W012  error/warning   unresolved references: effect 'create/move
                      <Entity>' targeting an undeclared entity,
                      PascalCase journey step that is not an operation,
                      surface actors naming an undeclared actor
                      (error); entity field / operation input naming a
                      Capitalized undeclared entity/actor, or a surface
                      whose journeys use operations by actors outside
                      the surface's declared actors (warning: these may
                      be external types or an intentionally shared /
                      read-only surface)
W013  error/warning   design ink/background contrast below 4.5:1
                      (error, ratio computed); accent/background below
                      3.0:1, slop-default phrasing in palette/type
                      ('purple gradient', 'glassmorphism', 'inter
                      everywhere'), missing background/ink/accent
                      tokens, or a token that is not a hex colour
                      (warning: accent may be decorative, prose may
                      still guide a human, but tokens drive the UI)
W014  error           actor extends an undeclared actor, or an extends
                      cycle (inheritance must resolve)
W015  error/warning   integration missing provider/system or
                      operations/purpose (error: the integration is a
                      fragment); integration missing failure handling,
                      or logic missing input/output (warning: failure
                      may be handled by a workflow, logic may be a
                      declarative rule)

W016  error/warning   typed fields: unknown type name, duplicate field,
                      unknown modifier (error); status field typed as
                      something other than Status (warning)
W017  error           effect misuse: increment/decrement/set/append/
                      mark/cancel targeting an undeclared entity or
                      field, increment/decrement on a non-numeric
                      field, append to a numeric field, amount/value
                      expression that is neither an input nor a
                      literal, input type conflicting with the field
                      type it feeds
W018  error/warning   invariant declaration that cannot be enforced:
                      uniqueness naming no declared field, overlap
                      with no TimeRange/Time/slot field (error);
                      overlap scope naming no field (warning: guard
                      applies to every record)
W019  error           never-negative invariant naming an undeclared or
                      non-numeric field
W020  warning         declared budget blown in runtime telemetry
W021  error/warning   skin/component system: unknown skin or component
                      name, or a native_override value that is not
                      true/false (error); mixing skins across the
                      surfaces of one product, or native_override /
                      components declared with no skin (warning: the
                      editorial skin is the documented default)
W022  warning         completeness: an entity no operation effect ever
                      writes (dead scope -- e.g. a hand-modelled
                      AuditEntry; auditing is automatic, see AGENTS.md)
W023  error           computed field unknown/malformed dependency
W024  error           computed field dependency cycle
W025  error           computed field type mismatch
W026  error           view declaration invalid
W027  error           composite invariant invalid
W028  error           algorithm declaration invalid
W029  error           algorithm output violates its contract
W030  error/warning   component byte budget exceeded (error when a
                      component_budget is declared on the design node,
                      warning at the default threshold)
W031  error           conditional effect / guard expression invalid
W032  error           enum type invalid or handling not exhaustive
W033  error           DateTime/duration declaration invalid
W034  error           recurrence/schedule declaration invalid
W035  error           file/attachment policy invalid
W036  error           notification declaration invalid (channel/
                      template/consent)
W037  error           realtime subscription/clock declaration invalid
W038  error/warning   bracket/tiebreak/prize declaration invalid
                      (warning: seeding assumed)
W039  error           money ledger rule invalid: malformed/unknown
                      money rule, unresolved account/amount inputs,
                      or debit and credit naming one account
W040  error           money escrow rule invalid: undeclared hold
                      entity/fields, release_from outside the
                      lifecycle, or release allowed from every state
W041  error           money split rule invalid: percentages not
                      summing to exactly 100, or a part with nowhere
                      to land (not an input or created-entity field)
W042  error           money rotation rule invalid: no single order
                      source, or paid-history fields undeclared
W043  error           money deposit rule invalid: required deposit
                      undeclared/ambiguous, or accepted states
                      outside the deposit lifecycle
W044  error           money equals rule invalid: amount not bound
                      to a declared record field (cross-entity
                      amount equality against stored terms)
W045  error           money mandate rule invalid: mandate-record
                      gating undeclared/ambiguous (actor, scope,
                      limit, expiry judged against declared today)
W046  error/warning   consent completeness: an operation that moves
                      money but no consent node covers it. Declared
                      money movement (a money: ledger/escrow/split/
                      rotation rule) uncovered is an error, as is a
                      consent_exemption that is not a justified
                      cash_at_counter/payer_present declaration or
                      that tries to exempt declared money movement;
                      inferred money movement (pay/charge/refund/
                      payout-shaped name or effect, or increment/
                      decrement of a Money-typed field) uncovered
                      while consent is declared elsewhere is a
                      warning. No consent node at all stays the
                      W009 warning. Read-only/reporting operations
                      are not money-moving.
W047  error           adapt node incomplete or unconsented: an
                      adaptation loop must declare sense, when and
                      propose, and consent must be exactly
                      "required" -- the organism proposes, it never
                      self-modifies without consent

Severity policy: clear structural breaks and unresolved references are
errors; ambiguous or judgement-call rules are warnings. A warning never
blocks generation, but it is always reported with a repair.
"""
import re

from .parser import by_kind, by_name
from . import typed as _typed
# --- whole components (v0.6 Lane 7): skin/component validation ---
from . import components as _components
from . import query as _query
from . import money as _money

_EFFECT_TARGET_RE = re.compile(
    r"\b((?i:create|creates|move|moves|moved))\s+"
    r"(?:(?i:a|an|the|new)\s+)?([A-Z][A-Za-z0-9_]*)\b"
)
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
# Capitalized primitive type names an input/field may legitimately name
# without declaring an entity or actor for them.
_PRIMITIVE_TYPES = {
    "String", "Text", "Int", "Integer", "Float", "Decimal", "Number",
    "Boolean", "Date", "DateTime", "Time", "Money", "UUID", "Url",
    "URL", "Email", "Phone", "Quantity", "TimeRange", "Status", "Id",
    "Duration",
}
_SLOP_PHRASES = ("purple gradient", "glassmorphism", "inter everywhere")
_NATIVE_TARGETS = {"ios", "android", "windows"}


def _diag(code, node, message, impact, repair, severity="error"):
    return {
        "code": code, "severity": severity,
        "node": node["id"] if node else None,
        "line": node["line"] if node else None,
        "message": message, "impact": impact, "repair": repair,
    }


def _missing(node, fields):
    return [f for f in fields if f not in node["fields"] or node["fields"][f] in ("", [])]


def _field(node, *names):
    """(name, value) of the first present, non-empty alias, else (None, None)."""
    for name in names:
        value = node["fields"].get(name)
        if value not in (None, "", []):
            return name, value
    return None, None


def _as_list(value):
    """Normalise a field value to a list of trimmed strings."""
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    text = str(value).strip()
    if not text:
        return []
    if "," in text:
        return [part.strip() for part in text.split(",") if part.strip()]
    return [text]


def _is_pascal_case(word):
    """True for operation-style names (Pay, BookHaircut); not for UI
    steps (choose_slot), prose, or acronyms (OTP)."""
    return bool(re.fullmatch(r"[A-Z][a-z0-9]*(?:[A-Z][a-z0-9]*)*", word)) \
        and not (len(word) > 1 and word.isupper())


def _text(value):
    if isinstance(value, list):
        return " ".join(str(v) for v in value)
    return str(value or "")


def _hex_rgb(value):
    """Parse #RGB / #RRGGBB (hash optional) to (r, g, b) 0..1, else None."""
    text = str(value or "").strip().lstrip("#")
    if re.fullmatch(r"[0-9a-fA-F]{3}", text):
        text = "".join(c * 2 for c in text)
    if not re.fullmatch(r"[0-9a-fA-F]{6}", text):
        return None
    return tuple(int(text[i:i + 2], 16) / 255 for i in (0, 2, 4))


def _contrast_ratio(colour_a, colour_b):
    """WCAG 2.x contrast ratio between two (r, g, b) colours."""
    def luminance(rgb):
        def linear(c):
            return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
        r, g, b = (linear(c) for c in rgb)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    lum_a, lum_b = luminance(colour_a), luminance(colour_b)
    lighter, darker = max(lum_a, lum_b), min(lum_a, lum_b)
    return (lighter + 0.05) / (darker + 0.05)


# ---- W046 consent completeness (rc6) ----------------------------------
# Money movement is detected in two tiers. "declared": the operation
# carries a money: ledger/escrow/split/rotation rule (a deposit-only
# rule is a precondition gate, not movement). "inferred": the name or
# effect is pay/charge/refund/payout-shaped, or the effect increments/
# decrements a Money-typed entity field. A Money-typed input alone is
# not movement (setting a price), and neither is `set` on a Money field
# (price assignment/correction). Read-only/reporting names (view, list,
# export, report, delay, reminder, request, ...) are not movement
# unless the effect itself charges/pays/debits/disburses or marks
# something paid/refunded.
_MONEY_NAME_TOKENS = {
    "pay", "pays", "paid", "payment", "payments", "charge", "charges",
    "charged", "refund", "refunds", "refunded", "payout", "payouts",
    "debit", "debits", "debited", "billing", "disburse", "disbursed",
    "disbursement",
}
_MONEY_EFFECT_RE = re.compile(
    r"\b(pay|pays|paid|charge|charges|charged|refund|refunds|refunded|"
    r"payout|payouts|debit|debits|debited|disburse|disbursed|"
    r"disbursement)\b"
    r"|\b(take|accept|collect|process|make|record)\s+"
    r"(a\s+|the\s+)?payments?\b")
_MONEY_ACTION_RE = re.compile(
    r"\b(pay|pays|charge|charges|charged|debit|debits|debited|"
    r"disburse|disbursed)\b|\bmark\b[^.;]*\b(paid|refunded)\b")
_NON_MOVING_TOKENS = {
    "view", "list", "show", "get", "export", "report", "print",
    "search", "fetch", "read", "history", "status", "delay",
    "reminder", "notice", "request",
}
_MONEY_FIELD_MUTATION_RE = re.compile(
    r"\b(increment|decrement)\s+([A-Z][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)")
# The only consent exemptions: the payer is physically present and
# authorises this one transaction, so there is no stored credential,
# deferred charge, or pooled fund for a mandate to govern. Anything
# else needs a consent node. Declared as an operation field
#   consent_exemption: "cash_at_counter: <justification, 8+ words>"
# (never `consent: cash_at_counter` -- the runtime reads `consent:` as
# a grant-gated scope, which would block the counter flow it exempts).
_CONSENT_EXEMPTIONS = {"cash_at_counter", "payer_present"}


def _name_tokens(name):
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(name))
    spaced = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", " ", spaced)
    return [t.lower() for t in re.findall(r"[A-Za-z]+", spaced)]


def _money_movement(op, money_fields):
    """(tier, reason) if the operation moves money, else (None, None).

    tier is "declared" (money: rule) or "inferred" (name/effect/typed
    field shape); see the W046 comment above for the exact definition.
    """
    if _money.has_money_rules(op):
        kinds = {rule["kind"] for rule in _money.money_rules(op)[0]}
        if not kinds or kinds - {"deposit"}:
            label = "/".join(sorted(kinds - {"deposit"})) or "malformed"
            return "declared", f"money: {label} rule"
    effect = _text(op["fields"].get("effect"))
    for _verb, entity, field in _MONEY_FIELD_MUTATION_RE.findall(effect):
        if field in money_fields.get(entity, ()):
            return "inferred", f"effect moves Money field {entity}.{field}"
    tokens = _name_tokens(op["name"])
    effect_lower = effect.lower()
    if (set(tokens) & _MONEY_NAME_TOKENS
            or _MONEY_EFFECT_RE.search(effect_lower)):
        if (set(tokens) & _NON_MOVING_TOKENS
                and not _MONEY_ACTION_RE.search(effect_lower)):
            return None, None  # reporting/requesting/delaying, not moving
        return "inferred", "pay/charge/refund/payout-shaped name or effect"
    return None, None


def _consent_covers(op, consents):
    """True if a consent node covers the operation, mirroring the
    runtime: listed in operations/operation/scope/scopes, named
    <Op>Consent / Consent<Op> / <Op>, or named by the operation's own
    consent:/consent_scope: field (by node name or scope value). An
    operation consent: naming nothing declared does not cover: the
    declaration must resolve, like every other reference."""
    op_consent = op["fields"].get("consent") or \
        op["fields"].get("consent_scope")
    for c in consents:
        listed = []
        for key in ("operations", "operation", "scope", "scopes"):
            listed += [ref for ref in _as_list(c["fields"].get(key))
                       if _IDENT_RE.match(ref)]
        if op["name"] in listed:
            return True
        if c["name"] in (op["name"], op["name"] + "Consent",
                         "Consent" + op["name"]):
            return True
        if op_consent and str(op_consent) in (
                c["name"], str(c["fields"].get("scope"))):
            return True
    return False


def _consent_exemption(op):
    """(state, detail): state is None (no exemption declared), "valid",
    or "invalid" with the reason it cannot be accepted."""
    raw = op["fields"].get("consent_exemption")
    if raw in (None, "", []):
        return None, None
    if not isinstance(raw, str):
        return "invalid", "consent_exemption must be one quoted string"
    form, sep, justification = raw.partition(":")
    form = form.strip().lower()
    if form not in _CONSENT_EXEMPTIONS:
        return "invalid", (
            f"unknown exemption form {form!r}; the only forms are "
            "cash_at_counter and payer_present")
    if not sep or len(justification.split()) < 8:
        return "invalid", (
            f"{form} exemption needs a justification after the colon "
            "(8+ words: who is present, what amount is locked, and "
            "that no stored credential or deferred charge is used)")
    return "valid", form


def check(graph):
    diags = []
    nodes = graph["nodes"]
    # Defensive: type-corrupt graph JSON must yield diagnostics, not crash.
    for n in nodes:
        if not isinstance(n.get("name"), str):
            n["name"] = str(n.get("name"))
        if not isinstance(n.get("fields"), dict):
            n["fields"] = {}

    # duplicates
    seen = {}
    for n in nodes:
        if n["id"] in seen:
            diags.append(_diag("W008", n, f"duplicate {n['id']}",
                               ["ambiguous references everywhere"],
                               "Rename or merge the duplicate node."))
        seen[n["id"]] = n

    products = by_kind(graph, "product")
    if not products:
        diags.append(_diag("W001", None, "no product block: the whole scope is missing",
                           ["agent will invent scope subjectively"],
                           "Add: product Name { outcome: \"...\" targets: [web] }"))
    for p in products:
        miss = _missing(p, ["outcome", "targets"])
        if miss:
            diags.append(_diag("W001", p, f"product missing {miss}",
                               ["stack/target decisions get guessed"],
                               f"Add {miss} to product {p['name']}."))

    actor_names = {a["name"] for a in by_kind(graph, "actor")}
    entity_names = {e["name"] for e in by_kind(graph, "entity")}
    operation_names = {o["name"] for o in by_kind(graph, "operation")}
    operations_by_name = {o["name"]: o for o in by_kind(graph, "operation")}

    for e in by_kind(graph, "entity"):
        miss = _missing(e, ["fields", "lifecycle", "invariant", "privacy"])
        if miss:
            diags.append(_diag("W002", e, f"entity {e['name']} missing {miss}",
                               [f"data rules for {e['name']} will be invented per surface"],
                               f"Declare {miss} on entity {e['name']}."))

    policies = {p["name"].lower() for p in by_kind(graph, "policy")}
    for op in by_kind(graph, "operation"):
        miss = _missing(op, ["actor", "input", "effect", "failure"])
        if miss:
            diags.append(_diag("W003", op, f"operation {op['name']} missing {miss}",
                               [f"journeys using {op['name']} have undefined behaviour"],
                               f"Declare {miss} on operation {op['name']}."))
        actor = op["fields"].get("actor")
        for one_actor in (actor if isinstance(actor, list) else [actor]):
            if one_actor and str(one_actor) not in actor_names:
                diags.append(_diag("W003", op, f"operation {op['name']} actor {one_actor!r} is not declared",
                                   ["permission checks cannot be generated"],
                                   f"Add 'actor {one_actor}' or fix the actor name."))
        text = (op["name"] + " " + str(op["fields"].get("effect", ""))).lower()
        if (any(w in text for w in ("pay", "charge", "refund", "payout"))
                or _money.has_money_rules(op)) and "money" not in policies:
            diags.append(_diag("W006", op, f"operation {op['name']} moves money but no policy Money exists",
                               ["unaudited payments", "double-charge risk"],
                               "Add policy Money { rule: \"every payment audited; idempotent charges\" }"))

    for j in by_kind(graph, "journey"):
        miss = _missing(j, ["steps", "empty", "error", "offline"])
        if miss:
            diags.append(_diag("W004", j, f"journey {j['name']} missing {miss} branch(es)",
                               [f"users hit dead ends in {j['name']}"],
                               f"Declare {miss} on journey {j['name']}: what the user sees and does next."))

    for d in by_kind(graph, "design"):
        miss = _missing(d, ["palette", "type", "voice", "motion"])
        if miss:
            diags.append(_diag("W005", d, f"design {d['name']} missing decisions {miss}",
                               ["agent falls back to generic AI-slop defaults"],
                               f"Decide {miss} explicitly; defaults do not compile."))

    # Perf: name set for reference checks; by_name() scans every node
    # per reference, which is quadratic on large graphs (PERF.md).
    node_names = {n["name"] for n in nodes}
    for s in by_kind(graph, "surface"):
        miss = _missing(s, ["journeys", "design"])
        if miss:
            diags.append(_diag("W005", s, f"surface {s['name']} missing {miss}",
                               ["surface has no defined experience"],
                               f"Declare {miss} on surface {s['name']}."))
        for ref in s["fields"].get("journeys", []) if isinstance(s["fields"].get("journeys"), list) else []:
            if not isinstance(ref, str) or ref not in node_names:
                diags.append(_diag("W008", s, f"surface {s['name']} references unknown journey {ref!r}",
                                   ["broken navigation"],
                                   f"Add journey {ref} or fix the reference."))
        design = s["fields"].get("design")
        if design and (not isinstance(design, str)
                       or design not in node_names):
            diags.append(_diag("W008", s, f"surface {s['name']} references unknown design {design!r}",
                               ["surface renders with no design system"],
                               f"Add design {design} with palette/type/voice/motion decisions."))

    # ---- W009 consent -------------------------------------------------
    consents = by_kind(graph, "consent")
    for c in consents:
        _, actor_value = _field(c, "actor", "actors", "granted_by", "by")
        ops_field, ops_value = _field(c, "operations", "operation", "scope")
        _, limits_value = _field(c, "limits", "limit", "rule", "rules")
        miss = []
        if actor_value is None:
            miss.append("actor")
        if ops_value is None:
            miss.append("operations/scope")
        if limits_value is None:
            miss.append("limits/rule")
        if miss:
            diags.append(_diag("W009", c, f"consent {c['name']} missing {miss}",
                               ["consent cannot be enforced or audited: who "
                                "agreed to what, within which limits, is undefined"],
                               f"Declare {miss} on consent {c['name']}, e.g. "
                               "actor: Customer, operations: [Pay], "
                               "limits: \"up to the locked price, revocable anytime\"."))
        for ref in _as_list(actor_value):
            if _IDENT_RE.match(ref) and ref not in actor_names:
                diags.append(_diag("W009", c,
                                   f"consent {c['name']} actor {ref!r} is not declared",
                                   ["consent is granted by nobody the system knows"],
                                   f"Add 'actor {ref}' or fix the actor name."))
        # A list (or a lone identifier) is a set of operation references;
        # prose scope ("charge up to ...") is descriptive, not a reference.
        for ref in _as_list(ops_value):
            if _IDENT_RE.match(ref) and ref not in operation_names:
                diags.append(_diag("W009", c,
                                   f"consent {c['name']} {ops_field} references "
                                   f"undeclared operation {ref!r}",
                                   ["consent covers an operation that does not exist"],
                                   f"Add operation {ref} or fix the reference."))
    # ---- W046 consent completeness ------------------------------------
    # Every money-moving operation must be covered by a consent node or
    # carry a justified consent_exemption. Declared money movement
    # (money: rules) uncovered is an error: the author opted into
    # enforceable money, and pooled/escrow/ledger funds are never a
    # cash-at-counter flow. Inferred movement uncovered while consent
    # is declared elsewhere is a warning (heuristic detection, per the
    # severity policy), and with no consent node at all it stays the
    # long-standing W009 warning. An unjustified exemption is an error
    # in all cases: a declared-but-empty escape hatch is worse than
    # none, because it looks decided.
    money_fields = {
        e["name"]: {field for field, ftype
                    in _typed.field_types(e).items() if ftype == "Money"}
        for e in by_kind(graph, "entity")}
    for op in by_kind(graph, "operation"):
        tier, reason = _money_movement(op, money_fields)
        if tier is None:
            continue
        exemption, detail = _consent_exemption(op)
        covered = _consent_covers(op, consents)
        actor = op["fields"].get("actor", "Customer")
        consent_repair = (
            "Add a consent node covering it, e.g. consent "
            f"{op['name']}Consent {{ actor: {actor} "
            f"operations: [{op['name']}] "
            "limits: \"amount cap, expiry, and revocation terms\" }, "
            f"or add {op['name']} to an existing consent node's "
            "operations list.")
        if exemption == "invalid":
            diags.append(_diag(
                "W046", op,
                f"operation {op['name']} consent_exemption is not a "
                f"justified exemption: {detail}",
                ["an unjustified exemption silently waives consent "
                 "for a money-moving operation"],
                "Write consent_exemption: \"cash_at_counter: <who is "
                "present, what amount is locked, no stored credential "
                "or deferred charge>\" (or payer_present likewise), "
                f"or remove it and declare consent. {consent_repair}"))
            continue
        if exemption == "valid" and tier == "declared":
            diags.append(_diag(
                "W046", op,
                f"operation {op['name']} declares money movement "
                f"({reason}), so consent_exemption {detail} cannot "
                "substitute for a consent node",
                ["pooled, escrowed, split, or ledger money moves "
                 "without a declared, revocable mandate"],
                f"Remove the exemption. {consent_repair}"))
            continue
        if covered or exemption == "valid":
            continue
        if tier == "declared":
            diags.append(_diag(
                "W046", op,
                f"operation {op['name']} moves money ({reason}) but "
                "no consent node covers it",
                ["declared money movement executes without declared, "
                 "revocable user consent"],
                consent_repair))
        elif consents:
            diags.append(_diag(
                "W046", op,
                f"operation {op['name']} appears to move money "
                f"({reason}) but no consent node covers it; consent "
                "declared elsewhere does not cover it",
                ["money moves without declared, revocable user "
                 "consent, behind a false sense of coverage"],
                consent_repair + " If the payer is present and no "
                "stored credential or deferred charge is used, "
                "declare consent_exemption: \"cash_at_counter: "
                "<justification>\" instead.",
                severity="warning"))
        else:
            diags.append(_diag(
                "W009", op,
                f"operation {op['name']} moves money but no consent node exists",
                ["money moves without declared, revocable user consent"],
                "Add a consent node, e.g. consent PaymentConsent { "
                f"actor: {actor} "
                f"operations: [{op['name']}] "
                "limits: \"amount and revocation terms\" }.",
                severity="warning"))

    # ---- W010 workflow ------------------------------------------------
    for w in by_kind(graph, "workflow"):
        _, trigger = _field(w, "trigger", "on", "when", "cadence", "schedule")
        _, steps = _field(w, "steps", "flow")
        miss = []
        if trigger is None:
            miss.append("trigger")
        if steps is None:
            miss.append("steps")
        if miss:
            diags.append(_diag("W010", w, f"workflow {w['name']} missing {miss}",
                               [f"nothing starts {w['name']}, or it runs no defined steps"],
                               f"Declare {miss} on workflow {w['name']}: what "
                               "starts it and the ordered steps it runs."))
        for step in _as_list(steps):
            if _is_pascal_case(step) and step not in operation_names:
                diags.append(_diag("W010", w,
                                   f"workflow {w['name']} step {step!r} is not a "
                                   "declared operation",
                                   ["workflow halts at a step that does not exist"],
                                   f"Add operation {step} or fix the step name; "
                                   "lowercase steps are plain process/UI steps."))
        failure_path = {
            "failure": _field(w, "failure", "on_failure")[1],
            "retry": _field(w, "retry", "retries")[1],
            "compensation": _field(w, "compensation", "compensate", "rollback")[1],
        }
        missing_path = [k for k, v in failure_path.items() if v is None]
        if len(missing_path) == len(failure_path):
            diags.append(_diag("W010", w,
                               f"workflow {w['name']} declares no failure path "
                               "(failure/retry/compensation)",
                               ["a failed step leaves the product in an undefined state"],
                               f"Declare failure, retry, and compensation on "
                               f"workflow {w['name']}: what happens when a step fails."))
        elif missing_path:
            diags.append(_diag("W010", w,
                               f"workflow {w['name']} missing {missing_path}",
                               ["failure handling is partial: retries or undo "
                                "behaviour will be invented"],
                               f"Declare {missing_path} on workflow {w['name']}.",
                               severity="warning"))

    # ---- W011 budget --------------------------------------------------
    budgets = by_kind(graph, "budget")
    for b in budgets:
        _, metric = _field(b, "metric", "measure")
        _, limit = _field(b, "limit", "max", "maximum", "value")
        miss = []
        if metric is None:
            miss.append("metric")
        if limit is None:
            miss.append("limit")
        if miss:
            diags.append(_diag("W011", b, f"budget {b['name']} missing {miss}",
                               ["budget cannot be checked in CI or at runtime"],
                               f"Declare {miss} on budget {b['name']}, e.g. "
                               "metric: \"cold start\" limit: \"1500ms\"."))
        elif not re.search(r"\d", _text(limit)):
            diags.append(_diag("W011", b,
                               f"budget {b['name']} limit {limit!r} has no number in it",
                               ["a qualitative limit cannot be enforced or regressed against"],
                               "Give the limit a number and unit, e.g. \"1500ms\", "
                               "\"50MB\", \"$20/month\".",
                               severity="warning"))
    if not budgets:
        for p in products:
            targets = {t.lower() for t in _as_list(p["fields"].get("targets"))}
            native = sorted(targets & _NATIVE_TARGETS)
            if native:
                diags.append(_diag("W011", p,
                                   f"product {p['name']} targets {native} but no "
                                   "budget node exists",
                                   ["performance/cost budget undeclared: native "
                                    "builds bloat unchecked"],
                                   "Add a budget node, e.g. budget NativeBudget { "
                                   "metric: \"install size\" limit: \"50MB\" }.",
                                   severity="warning"))

    # ---- W012 references ----------------------------------------------
    for op in by_kind(graph, "operation"):
        for verb, target in _EFFECT_TARGET_RE.findall(_text(op["fields"].get("effect"))):
            if target not in entity_names:
                diags.append(_diag("W012", op,
                                   f"operation {op['name']} effect {verb.lower()}s "
                                   f"undeclared entity {target!r}",
                                   [f"{target} has no fields, lifecycle, or privacy rules"],
                                   f"Add entity {target} with fields/lifecycle/"
                                   "invariant/privacy, or fix the effect."))
        for ref in _as_list(op["fields"].get("input")):
            if _is_pascal_case(ref) and ref not in entity_names \
                    and ref not in actor_names and ref not in _PRIMITIVE_TYPES:
                diags.append(_diag("W012", op,
                                   f"operation {op['name']} input {ref!r} is not a "
                                   "declared entity or actor",
                                   ["input type is undefined; surfaces will invent its shape"],
                                   f"Add entity {ref}, or use a lowercase input name "
                                   "if it is a plain value.",
                                   severity="warning"))

    for e in by_kind(graph, "entity"):
        for ref in _as_list(e["fields"].get("fields")):
            if _is_pascal_case(ref) and ref not in entity_names \
                    and ref not in actor_names and ref not in _PRIMITIVE_TYPES:
                diags.append(_diag("W012", e,
                                   f"entity {e['name']} field {ref!r} is not a "
                                   "declared entity or actor",
                                   ["the relationship target is undefined"],
                                   f"Add entity/actor {ref}, or use a lowercase "
                                   "field name if it is a plain value.",
                                   severity="warning"))

    journeys_by_name = {j["name"]: j for j in by_kind(graph, "journey")}
    for j in by_kind(graph, "journey"):
        for step in _as_list(j["fields"].get("steps")):
            if _is_pascal_case(step) and step not in operation_names:
                diags.append(_diag("W012", j,
                                   f"journey {j['name']} step {step!r} is not a "
                                   "declared operation",
                                   ["the journey reaches a step with no defined behaviour"],
                                   f"Add operation {step} or fix the step name; "
                                   "lowercase steps are UI steps."))

    actor_parent = {a["name"]: a["extends"] for a in by_kind(graph, "actor")}

    _ancestors_cache = {}

    def ancestors(name):
        if name not in _ancestors_cache:
            chain, seen_names = [], set()
            current = actor_parent.get(name)
            while current and current not in seen_names:
                chain.append(current)
                seen_names.add(current)
                current = actor_parent.get(current)
            _ancestors_cache[name] = chain
        return _ancestors_cache[name]

    for s in by_kind(graph, "surface"):
        _, actors_value = _field(s, "actors", "actor")
        if actors_value is None:
            continue
        surface_actors = _as_list(actors_value)
        for ref in surface_actors:
            if _IDENT_RE.match(ref) and ref not in actor_names:
                diags.append(_diag("W012", s,
                                   f"surface {s['name']} actors reference "
                                   f"undeclared actor {ref!r}",
                                   ["surface permission checks cannot be generated"],
                                   f"Add 'actor {ref}' or fix the actor name."))
        valid_actors = [a for a in surface_actors if a in actor_names]
        warned = set()
        for journey_ref in _as_list(s["fields"].get("journeys")):
            journey = journeys_by_name.get(journey_ref)
            if not journey:
                continue
            for step in _as_list(journey["fields"].get("steps")):
                op = operations_by_name.get(step)
                if not op:
                    continue
                op_actor = op["fields"].get("actor")
                if not op_actor or op_actor not in actor_names or op_actor in warned:
                    continue
                covered = any(sa == op_actor or op_actor in ancestors(sa)
                              for sa in valid_actors)
                if not covered:
                    warned.add(op_actor)
                    diags.append(_diag(
                        "W012", s,
                        f"surface {s['name']} journey {journey_ref} uses "
                        f"operation {step} by actor {op_actor!r}, who is not in "
                        f"surface actors {surface_actors}",
                        ["the surface offers an action its actors cannot perform"],
                        f"Add {op_actor} to surface {s['name']} actors, or "
                        "move the journey to that actor's surface.",
                        severity="warning"))

    # ---- W013 design / accessibility / drift --------------------------
    for d in by_kind(graph, "design"):
        tokens = {
            "background": _field(d, "background", "bg", "ground")[1],
            "ink": _field(d, "ink", "text", "foreground", "fg")[1],
            "accent": _field(d, "accent", "primary")[1],
        }
        missing_tokens = [k for k, v in tokens.items() if v is None]
        if missing_tokens:
            diags.append(_diag("W013", d,
                               f"design {d['name']} missing colour tokens {missing_tokens}",
                               ["tokens drive the UI; without them surfaces "
                                "invent colours per target"],
                               f"Declare {missing_tokens} as hex tokens on "
                               f"design {d['name']}, e.g. background: \"#EEE2B2\" "
                               "ink: \"#111212\" accent: \"#F5C518\".",
                               severity="warning"))
        rgb = {}
        for token, value in tokens.items():
            if value is None:
                continue
            rgb[token] = _hex_rgb(value)
            if rgb[token] is None:
                diags.append(_diag("W013", d,
                                   f"design {d['name']} {token} token {value!r} "
                                   "is not a hex colour",
                                   ["contrast cannot be computed or generated from it"],
                                   f"Give {token} a hex value like \"#111212\".",
                                   severity="warning"))
        if rgb.get("background") and rgb.get("ink"):
            ratio = _contrast_ratio(rgb["ink"], rgb["background"])
            if ratio < 4.5:
                diags.append(_diag("W013", d,
                                   f"design {d['name']} ink/background contrast "
                                   f"{ratio:.2f}:1 is below 4.5:1",
                                   ["body text is unreadable for many users"],
                                   "Darken ink or lighten background until the "
                                   "contrast ratio reaches at least 4.5:1."))
        if rgb.get("background") and rgb.get("accent"):
            ratio = _contrast_ratio(rgb["accent"], rgb["background"])
            if ratio < 3.0:
                diags.append(_diag("W013", d,
                                   f"design {d['name']} accent/background contrast "
                                   f"{ratio:.2f}:1 is below 3.0:1",
                                   ["accent text, icons, and focus states may "
                                    "disappear against the background"],
                                   "Use the accent only decoratively at this "
                                   "contrast, or pick an accent reaching 3.0:1 "
                                   "against the background.",
                                   severity="warning"))
        prose = (_text(d["fields"].get("palette")) + " "
                 + _text(d["fields"].get("type"))).lower().replace("-", " ")
        for phrase in _SLOP_PHRASES:
            if phrase in prose:
                diags.append(_diag("W013", d,
                                   f"design {d['name']} palette/type uses slop "
                                   f"default {phrase!r}",
                                   ["design drift: the product looks like every "
                                    "other AI-generated surface"],
                                   "Decide a specific palette/type for this "
                                   "product instead of the default.",
                                   severity="warning"))

    # ---- W014 actor extends -------------------------------------------
    for a in by_kind(graph, "actor"):
        parent = a["extends"]
        if parent and parent not in actor_names:
            diags.append(_diag("W014", a,
                               f"actor {a['name']} extends undeclared actor {parent!r}",
                               ["inherited permissions cannot be resolved"],
                               f"Add 'actor {parent}' or fix the extends name."))
    actors_by_name = {a["name"]: a for a in by_kind(graph, "actor")}
    reported_cycles = set()
    for a in by_kind(graph, "actor"):
        chain, index = [], {}
        current = a["name"]
        while current in actor_names and current not in index:
            index[current] = len(chain)
            chain.append(current)
            current = actor_parent.get(current)
        if current in index:  # walked back into this chain: a cycle
            cycle = chain[index[current]:]
            if frozenset(cycle) not in reported_cycles:
                reported_cycles.add(frozenset(cycle))
                diags.append(_diag("W014", actors_by_name[cycle[0]],
                                   "actor extends cycle: "
                                   + " -> ".join(cycle + [cycle[0]]),
                                   ["permission inheritance never resolves"],
                                   "Break the cycle: one actor in the loop "
                                   "must not extend another in the loop."))

    # ---- W015 integration / logic -------------------------------------
    for i in by_kind(graph, "integration"):
        _, provider = _field(i, "provider", "system", "service")
        _, ops = _field(i, "operations", "operation", "purpose")
        _, failure = _field(i, "failure", "on_failure", "fallback")
        miss = []
        if provider is None:
            miss.append("provider/system")
        if ops is None:
            miss.append("operations/purpose")
        if miss:
            diags.append(_diag("W015", i, f"integration {i['name']} missing {miss}",
                               ["nobody knows what this integration talks to or why"],
                               f"Declare {miss} on integration {i['name']}, e.g. "
                               "provider: \"Paystack\" operations: [charge, refund]."))
        if failure is None:
            diags.append(_diag("W015", i,
                               f"integration {i['name']} missing failure handling",
                               ["provider outages become product outages"],
                               f"Declare failure on integration {i['name']}: "
                               "timeout, retry, and what the user sees.",
                               severity="warning"))
    for logic in by_kind(graph, "logic"):
        _, logic_input = _field(logic, "input", "inputs")
        _, logic_output = _field(logic, "output", "outputs", "result")
        miss = []
        if logic_input is None:
            miss.append("input")
        if logic_output is None:
            miss.append("output")
        if miss:
            diags.append(_diag("W015", logic, f"logic {logic['name']} missing {miss}",
                               ["logic cannot be tested or generated without "
                                "declared inputs and outputs"],
                               f"Declare {miss} on logic {logic['name']}.",
                               severity="warning"))


    # ---- W016-W019 typed semantics ------------------------------------
    known_refs = sorted(entity_names | actor_names)
    entities_by_name = {e["name"]: e for e in by_kind(graph, "entity")}

    # rc2 perf: canonical_type scans known_refs linearly for
    # non-alias types and was called per field/input (twice per
    # status field); the distinct type names in one graph are few,
    # so memoise per check() call. Likewise field_names/field_types/
    # field_modifiers each re-parse every field spec -- one
    # _specs_from pass yields all three, identically.
    _canon_cache = {}

    def _canon(type_name):
        if not isinstance(type_name, str):
            return _typed.canonical_type(type_name, known_refs)
        if type_name not in _canon_cache:
            _canon_cache[type_name] = _typed.canonical_type(
                type_name, known_refs)
        return _canon_cache[type_name]

    def _specs_typed(node, key, types_key, modifiers_key):
        names, raw_types, modifiers = _typed._specs_from(
            node, key, types_key, modifiers_key)
        types = {k: _canon(v) or v for k, v in raw_types.items()}
        return names, types, modifiers

    _entity_types_cache = {}
    _entity_names_cache = {}

    def _check_typed(node, names, types, modifiers, what):
        seen_names = set()
        for name in names:
            if name in seen_names:
                diags.append(_diag("W016", node,
                                   f"{what} {node['name']} declares {name!r} twice",
                                   ["the second declaration silently wins "
                                    "in generated forms and storage"],
                                   f"Remove the duplicate {name!r} from "
                                   f"{node['name']}."))
            seen_names.add(name)
            for mod in modifiers.get(name, []):
                if mod not in _typed.MODIFIERS:
                    diags.append(_diag("W016", node,
                                       f"{what} {node['name']} {name} has "
                                       f"unknown modifier {mod!r}",
                                       ["the modifier is ignored, so the "
                                        "rule it meant is not enforced"],
                                       f"Use one of {sorted(_typed.MODIFIERS)} "
                                       f"on {name}, or drop {mod!r}."))
            type_name = types.get(name)
            canon = _canon(type_name) if type_name else None
            if type_name and canon is None:
                diags.append(_diag("W016", node,
                                   f"{what} {node['name']} {name} has unknown "
                                   f"type {type_name!r}",
                                   ["no validation or input control can be "
                                    "generated for an unknown type"],
                                   f"Type {name} as one of "
                                   f"{sorted(_typed.TYPES)} or a declared "
                                   "entity/actor name."))
            if name.lower() in ("status", "state") and type_name and \
                    canon not in (None, "Status"):
                diags.append(_diag("W016", node,
                                   f"entity {node['name']} {name} is typed "
                                   f"{type_name}, not Status",
                                   ["lifecycle transitions write status "
                                    "values the type does not describe"],
                                   f"Type {name} as Status, or rename the field.",
                                   severity="warning"))

    for e in by_kind(graph, "entity"):
        names, types, modifiers = _specs_typed(
            e, "fields", "field_types", "field_modifiers")
        _entity_types_cache[e["name"]] = types
        _entity_names_cache[e["name"]] = names
        _check_typed(e, names, types, modifiers, "entity")
        specs = _typed.invariant_specs(e, known_refs)
        for invariant in _typed._invariants(e):
            low = invariant.lower()
            named = _typed._named_fields(invariant, names)
            if ("unique" in low or "duplicate" in low) and not named:
                diags.append(_diag("W018", e,
                                   f"entity {e['name']} uniqueness invariant "
                                   f"{invariant!r} names no declared field",
                                   ["nothing can be guarded: duplicates "
                                    "will be created freely"],
                                   "Name the field, e.g. invariant: \"sku is "
                                   "unique\", or mark it: sku: Text unique."))
            if re.search(r"never (goes |go )?(below zero|negative)|"
                         r"not negative", low):
                if not named:
                    diags.append(_diag("W019", e,
                                       f"entity {e['name']} never-negative "
                                       f"invariant {invariant!r} names no "
                                       "declared field",
                                       ["the quantity that must stay "
                                        "non-negative is unidentified, so "
                                        "oversell cannot be rejected"],
                                       "Name the field, e.g. invariant: "
                                       "\"stock never goes below zero\", "
                                       "and type it Quantity."))
                for name in named:
                    if types.get(name) and types[name] not in _typed.NUMERIC_TYPES:
                        diags.append(_diag("W019", e,
                                           f"entity {e['name']} field {name} "
                                           f"is {types[name]} but an invariant "
                                           "keeps it from going negative",
                                           ["a non-numeric field has no "
                                            "below-zero to enforce"],
                                           f"Type {name} as Quantity, or fix "
                                           "the invariant."))
            if "overlap" in low or "no two" in low:
                overlap = specs["overlap"] or {}
                if not overlap.get("time_field"):
                    diags.append(_diag("W018", e,
                                       f"entity {e['name']} overlap invariant "
                                       f"{invariant!r} but no TimeRange/Time/"
                                       "slot field is declared",
                                       ["intervals cannot be compared, so "
                                        "double-booking cannot be rejected"],
                                       "Add a slot: TimeRange field (or a "
                                       "time: Time field plus duration: "
                                       "Quantity) to " + e["name"] + "."))
                elif not overlap.get("scope_fields") and \
                        types.get(overlap.get("time_field")) == "TimeRange":
                    diags.append(_diag("W018", e,
                                       f"entity {e['name']} overlap invariant "
                                       "names no scope field",
                                       ["the guard applies to every record: "
                                        "two different barbers/doctors "
                                        "cannot share a time"],
                                       "Name the scope, e.g. invariant: "
                                       "\"no two confirmed bookings overlap "
                                       "for one barber\".",
                                       severity="warning"))

    def entity_types(entity):
        if entity["name"] not in _entity_types_cache:
            _entity_types_cache[entity["name"]] = _specs_typed(
                entity, "fields", "field_types", "field_modifiers")[1]
        return _entity_types_cache[entity["name"]]

    def entity_field_names(entity):
        if entity["name"] not in _entity_names_cache:
            _entity_names_cache[entity["name"]] = _typed.field_names(entity)
        return _entity_names_cache[entity["name"]]

    for op in by_kind(graph, "operation"):
        inputs, in_types, _ = _specs_typed(
            op, "input", "input_types", "input_modifiers")
        _check_typed(op, inputs, in_types,
                     op.get("input_modifiers") or {}, "operation")
        clauses = _typed.parse_effects(op["fields"].get("effect"))
        for clause in clauses:
            verb, target = clause["verb"], clause["entity"]
            if verb in ("create", "move"):
                continue  # W012 owns undeclared create/move targets
            entity = entities_by_name.get(target)
            if entity is None:
                diags.append(_diag("W017", op,
                                   f"operation {op['name']} effect {verb}s "
                                   f"undeclared entity {target!r}",
                                   [f"{target} has no fields or rules to "
                                    f"{verb} against"],
                                   f"Add entity {target}, or fix the effect."))
                continue
            if verb in ("mark", "cancel"):
                continue
            field = clause["field"]
            names = entity_field_names(entity)
            types = entity_types(entity)
            if field not in names and field != "status":
                diags.append(_diag("W017", op,
                                   f"operation {op['name']} effect {verb}s "
                                   f"{target}.{field}, which is not a "
                                   f"declared field of {target}",
                                   ["the mutation writes a field no form, "
                                    "table or invariant knows about"],
                                   f"Add {field} to entity {target} fields "
                                   f"{names}, or fix the effect."))
                continue
            field_type = types.get(field)
            if verb in ("increment", "decrement") and field_type and \
                    field_type not in _typed.NUMERIC_TYPES:
                diags.append(_diag("W017", op,
                                   f"operation {op['name']} {verb}s "
                                   f"{target}.{field} of type {field_type}",
                                   ["only numeric fields can be "
                                    "incremented or decremented"],
                                   f"Type {field} as Quantity/Money/Integer, "
                                   f"or use set {target}.{field} to ..."))
            if verb == "append" and field_type in _typed.NUMERIC_TYPES:
                diags.append(_diag("W017", op,
                                   f"operation {op['name']} appends to "
                                   f"numeric {target}.{field} ({field_type})",
                                   ["appending to a number has no meaning; "
                                    "the value would be corrupted"],
                                   f"Use increment {target}.{field} by ..., "
                                   "or type the field Text/List<Text>."))
            expr = clause["expr"] or ""
            is_literal = bool(re.fullmatch(r"-?\d+(?:\.\d+)?|true|false",
                                           expr)) or verb in ("set", "append")
            if expr not in inputs and not is_literal:
                diags.append(_diag("W017", op,
                                   f"operation {op['name']} effect {verb} "
                                   f"{target}.{field} by {expr!r}, which is "
                                   "neither an input nor a number",
                                   ["the amount is undefined at runtime; "
                                    "the mutation cannot execute"],
                                   f"Add {expr} to operation {op['name']} "
                                   f"input {inputs}, or use a number."))
            if expr in in_types and field_type and verb in ("set", "increment",
                                                            "decrement"):
                expr_type = _canon(in_types[expr])
                numeric_pair = {expr_type, field_type} <= _typed.NUMERIC_TYPES
                if expr_type and expr_type != field_type and not numeric_pair:
                    diags.append(_diag("W017", op,
                                       f"operation {op['name']} feeds "
                                       f"{expr}: {expr_type} into "
                                       f"{target}.{field}: {field_type}",
                                       ["typed values are silently "
                                        "reinterpreted across types"],
                                       f"Type input {expr} as {field_type}, "
                                       f"or {target}.{field} as {expr_type}."))
        # input types feeding a created entity's fields must agree
        for clause in clauses:
            if clause["verb"] != "create":
                continue
            entity = entities_by_name.get(clause["entity"])
            if entity is None:
                continue
            types = entity_types(entity)
            for name, type_name in in_types.items():
                field_type = types.get(name)
                canon = _canon(type_name)
                if field_type and canon and canon != field_type and \
                        not ({canon, field_type} <= _typed.NUMERIC_TYPES):
                    diags.append(_diag("W017", op,
                                       f"operation {op['name']} input "
                                       f"{name}: {canon} creates "
                                       f"{clause['entity']}.{name}: {field_type}",
                                       ["the stored value will not match "
                                        "the declared field type"],
                                       f"Type input {name} as {field_type}."))

    # ---- W021 skins / components / native_override -------------------
    _skins_by_design = {}
    for d in by_kind(graph, "design"):
        fields = d["fields"]
        skin_raw = fields.get("skin")
        skin = _components.normalize_skin(skin_raw)
        if skin_raw is not None and skin is None:
            diags.append(_diag(
                "W021", d,
                f"design {d['name']} declares unknown skin {skin_raw!r}",
                ["no skin renders: shape, density and motion are "
                 "undefined for every surface using this design"],
                "Use one of the built-in skins: "
                + ", ".join(sorted(_components.SKINS))
                + f" (e.g. skin: {_components.DEFAULT_SKIN})."))
        if skin:
            _skins_by_design[d["name"]] = skin
        for _err in (_components.time_step_error(fields),
                     _components.component_budget_error(fields)):
            if _err:
                diags.append(_diag(
                    "W021", d, f"design {d['name']}: {_err}",
                    ["the declared component option cannot be honoured"],
                    "Fix the value as the message states, or remove it."))

        for comp in _as_list(fields.get("components")):
            if _components.normalize_component(comp) is None:
                diags.append(_diag(
                    "W021", d,
                    f"design {d['name']} declares unknown component "
                    f"{comp!r}",
                    ["the component cannot be emitted; the surface "
                     "would silently lose that control"],
                    "Use built-in components only: "
                    + ", ".join(_components.COMPONENTS) + "."))
        native = fields.get("native_override")
        if native is not None and not (_components._truthy(native)
                                       or _components._falsy(native)):
            diags.append(_diag(
                "W021", d,
                f"design {d['name']} native_override {native!r} is not "
                "true or false",
                ["whether Whole must replace every browser-native "
                 "control is undecided"],
                "Write native_override: true (Whole renders every "
                "control; visual fails on any native select/date/"
                "dialog) or native_override: false."))
        if skin is None and skin_raw is None and (
                "native_override" in fields or "components" in fields):
            diags.append(_diag(
                "W021", d,
                f"design {d['name']} declares components/native_override "
                "with no skin",
                [f"the {_components.DEFAULT_SKIN} skin is used by "
                 "default; shape and density were not decided"],
                f"Declare the skin explicitly, e.g. skin: "
                f"{_components.DEFAULT_SKIN} (built-in skins: "
                + ", ".join(sorted(_components.SKINS)) + ").",
                severity="warning"))
    _surface_skins = {}
    for s_node in by_kind(graph, "surface"):
        design_name = s_node["fields"].get("design")
        if isinstance(design_name, str) and \
                design_name in _skins_by_design:
            _surface_skins[s_node["name"]] = _skins_by_design[design_name]
    _distinct_skins = sorted(set(_surface_skins.values()))
    if len(_distinct_skins) > 1:
        diags.append(_diag(
            "W021", by_kind(graph, "surface")[0],
            "product mixes skins across surfaces: "
            + ", ".join(f"{name}={skin}" for name, skin
                        in sorted(_surface_skins.items())),
            ["one product, several shape languages: users relearn "
             "every control per surface"],
            "Pick one skin for the product (product tokens still "
             "override colours/font), or record the split as an "
             "unknown with the reason.",
            severity="warning"))

    # ---- W022 dead entities (completeness illusion guard) ------------
    _written = set()
    for _op in by_kind(graph, "operation"):
        _effect = _op["fields"].get("effect")
        if isinstance(_effect, str):
            for _verb, _ent in re.findall(
                    r"\b(create|move|mark|cancel|increment|decrement|"
                    r"set|append)\s+([A-Z][A-Za-z0-9_]*)", _effect):
                _written.add(_ent)
    for _e in by_kind(graph, "entity"):
        if _e["name"] not in _written:
            diags.append(_diag(
                "W022", _e,
                f"entity {_e['name']} is never written by any operation "
                "effect (dead scope)",
                ["the entity renders but nothing can create or change "
                 "its records; a clean check would overstate "
                 "completeness"],
                f"Add an operation whose effect creates/moves/marks "
                f"{_e['name']}, or delete the entity. Note: auditing "
                "is automatic (runtime audit log + generated audit "
                "view); do not hand-model an AuditEntry entity.",
                severity="warning"))

    # ---- W023-W029 language depth (computed/views/composite/algorithm)
    try:
        diags.extend(_query.check_language(graph))
    except Exception as exc:  # checker must never crash on odd graphs
        diags.append(_diag("W026", None,
                           f"language-depth check failed: {exc}",
                           ["computed/view/algorithm scope unverified"],
                           "Simplify the computed/view/algorithm "
                           "declaration and re-check."))
    # ---- W030 component byte budget -----------------------------------
    try:
        _plan = _components.plan(graph)
        if _plan is not None:
            _bd = _components.budget_diagnostic(_plan)
            if _bd is not None:
                _designs = by_kind(graph, "design")
                _bd = {k: _bd[k] for k in
                       ("code", "severity", "message", "repair")
                       if k in _bd}
                _bd.setdefault("node", _designs[0]["id"] if _designs else None)
                _bd.setdefault("line", _designs[0].get("line") if _designs else None)
                _bd.setdefault("impact", ["generated bundle grows past "
                                          "the declared lightweight budget"])
                diags.append(_bd)
    except Exception:
        pass

    # ---- W031-W038 language depth 2 + tournament (v0.8) ---------------
    try:
        diags.extend(_check_v08(graph))
    except Exception as exc:  # checker must never crash on odd graphs
        diags.append(_diag("W031", None,
                           f"v0.8 declaration check failed: {exc}",
                           ["conditional/enum/notification scope unverified"],
                           "Simplify the declaration and re-check."))
    # ---- W039-W043 money rules (rc5) --------------------------------
    try:
        diags.extend(_money.check_money(graph))
    except Exception as exc:  # checker must never crash on odd graphs
        diags.append(_diag("W039", None,
                           f"money rule check failed: {exc}",
                           ["money rules unverified"],
                           "Simplify the money: declaration and re-check."))
    for u in by_kind(graph, "unknown"):
        miss = _missing(u, ["blocks", "question"])
        if miss:
            diags.append(_diag("W007", u, f"unknown {u['name']} missing {miss}",
                               ["undecided scope stays invisible"],
                               f"Declare {miss}: what it blocks and the exact question to ask."))
        else:
            diags.append(_diag("W007", u,
                               f"open unknown {u['name']}: {u['fields'].get('question')}",
                               [f"blocks {u['fields'].get('blocks')}"],
                               "Ask the human, or proceed on safe_default if declared.",
                               severity="warning"))
    # ---- W047 adaptation loops (living layer) ------------------------
    # An adapt node declares a sense -> when -> propose loop. It may
    # only ever propose: consent must be exactly "required", so no
    # adaptation applies itself. See docs/LIVING.md.
    for a in by_kind(graph, "adapt"):
        miss = _missing(a, ["sense", "when", "propose"])
        if miss:
            diags.append(_diag(
                "W047", a, f"adapt {a['name']} missing {miss}",
                ["an adaptation loop with no declared sense, trigger "
                 "or proposal cannot be reviewed before it acts"],
                f"Declare {miss} on adapt {a['name']}: what it senses, "
                "when it fires, and the exact change it proposes."))
        if str(a["fields"].get("consent", "")).strip() != "required":
            diags.append(_diag(
                "W047", a,
                f"adapt {a['name']} consent is not \"required\"",
                ["the product could modify itself without consent"],
                f"Set consent: required on adapt {a['name']}. "
                "Adaptations are proposals until a human or agent "
                "with authority consents; there is no other mode."))
    return diags


def _check_v08(graph):
    """W031-W038: conditional effects/guards, enum, DateTime, recurrence,
    file policy, notifications, realtime, brackets; design variants."""
    from . import primitives as _prim
    from . import notifications as _notif
    from . import realtime as _rt
    from . import tournament as _tour
    out = []
    def add(code, node, msg, repair, severity="error"):
        out.append(_diag(code, node, msg,
                         ["the declaration cannot execute as written"],
                         repair, severity=severity))
    for op in by_kind(graph, "operation"):
        f = op["fields"]
        effect = f.get("effect")
        if effect:
            try:
                _prim.parse_conditional_effects(str(effect))
            except Exception as exc:
                add("W031", op, f"operation {op['name']} conditional "
                    f"effect invalid: {exc}",
                    "Write clauses as '<effect> [where ...] "
                    "[when|unless <expr>]'.")
        guards = f.get("guard")
        if guards:
            try:
                for d in _prim.validate_guards(guards):
                    add("W031", op, f"operation {op['name']} guard: "
                        f"{d.get('message', d)}",
                        d.get("repair", "Fix the guard expression."))
            except Exception as exc:
                add("W031", op, f"operation {op['name']} guard invalid: "
                    f"{exc}", "Fix the guard expression.")
        handles = f.get("handles")
        if handles:
            # Exhaustive enum handling: handles: [field=value, ...]
            # must cover every value of the enum declared for field
            # (operation input type first, then any entity field type).
            items = handles if isinstance(handles, list) else [handles]
            handled = {}
            for item in items:
                text = str(item).strip()
                if "=" not in text:
                    add("W032", op, f"operation {op['name']} handles "
                        f"entry {text!r} is not field=value",
                        "Write handles: [result=win, result=draw, ...] "
                        "covering every enum value.")
                    continue
                fname, _, value = text.partition("=")
                handled.setdefault(fname.strip(), set()).add(value.strip())
            for fname, values in handled.items():
                spec = (op.get("input_types") or {}).get(fname)
                if not spec:
                    for ent in by_kind(graph, "entity"):
                        spec = (ent.get("field_types") or {}).get(fname)
                        if spec:
                            break
                if not spec or not str(spec).lower().startswith("enum"):
                    add("W032", op, f"operation {op['name']} handles "
                        f"{fname} but no Enum type is declared for it",
                        f"Declare {fname}: Enum[...] on the input or "
                        "entity field, or remove the handles entry.")
                    continue
                try:
                    declared = set(_prim.parse_enum_spec(str(spec))["values"])
                except Exception:
                    continue  # enum-spec error reported below
                unknown = values - declared
                missing = declared - values
                if unknown:
                    add("W032", op, f"operation {op['name']} handles "
                        f"unknown {fname} value(s) {sorted(unknown)}",
                        f"Handle only declared values {sorted(declared)}.")
                if missing:
                    add("W032", op, f"operation {op['name']} enum "
                        f"handling for {fname} is not exhaustive: "
                        f"missing {sorted(missing)}",
                        "Add a handles entry for every enum value: "
                        + ", ".join(f"{fname}={v}"
                                    for v in sorted(declared)) + ".")
    for node in graph["nodes"]:
        for types_key in ("field_types", "input_types"):
            for fname, ftype in (node.get(types_key) or {}).items():
                if str(ftype).lower().startswith("enum"):
                    try:
                        _prim.parse_enum_spec(str(ftype))
                    except Exception as exc:
                        add("W032", node, f"{node['name']}.{fname} enum "
                            f"invalid: {exc}",
                            "Declare Enum[value, value] with unique "
                            "snake_case values.")
        f = node["fields"]
        for key in ("schedule", "recurrence", "recurring"):
            if f.get(key):
                try:
                    _prim.parse_recurrence(str(f[key]))
                except Exception as exc:
                    add("W034", node, f"{node['name']} {key} invalid: "
                        f"{exc}", "Use daily/weekly:Mon,Wed/monthly:15/"
                        "every:2w with optional '; except ...'.")
        # Declared DateTime/Date/duration values must parse (W033):
        # a field whose name or declared type says temporal, carrying
        # a literal that is not ISO, is prose the runtime cannot use.
        types = {**(node.get("field_types") or {}),
                 **(node.get("input_types") or {})}
        for key, value in f.items():
            if not isinstance(value, str) or not value.strip():
                continue
            declared = str(types.get(key, "")).lower()
            temporal = declared in ("datetime", "date", "duration") or \
                key.endswith(("_at", "_on", "_date", "_time")) or \
                key in ("starts_at", "ends_at", "due_at", "deadline")
            if not temporal:
                continue
            try:
                if declared == "duration" or key.endswith("_duration"):
                    _prim.parse_duration(value)
                elif declared == "date" or key.endswith(("_on", "_date")):
                    _prim.parse_date(value)
                else:
                    _prim.parse_datetime(value)
            except Exception as exc:
                add("W033", node, f"{node['name']}.{key} declared "
                    f"temporal value invalid: {exc}",
                    "Declare an ISO value, e.g. 2027-01-31T09:00:00Z "
                    "(DateTime), 2027-01-31 (Date) or 14d (duration).")
        if f.get("file_policy") or f.get("attachment_policy"):
            pol = f.get("file_policy") or f.get("attachment_policy")
            parsed_pol = _parse_policy(pol)
            problems = []
            if isinstance(pol, str) and pol.strip() and not parsed_pol:
                problems.append("no key: value pairs could be read")
            raw_max = parsed_pol.get("max_size")
            if raw_max is not None and \
                    "max_size_bytes" not in parsed_pol:
                problems.append(f"max_size {raw_max!r} is not a size "
                                "like 5MB")
            for mime in parsed_pol.get("allowed_mime_types", []):
                if not re.fullmatch(
                        r"[a-z0-9!#$&^_.+-]+/([a-z0-9!#$&^_.+-]+|\*)",
                        str(mime).strip().lower()):
                    problems.append(f"allowed type {mime!r} is not a "
                                    "mime type or wildcard")
            unknown_keys = set(parsed_pol) - {
                "max_size", "max_size_bytes", "min_size",
                "min_size_bytes", "types", "allowed_mime_types",
                "allowed_types", "allowed_extensions", "extensions"}
            if unknown_keys:
                problems.append("unknown policy key(s) "
                                + ", ".join(sorted(unknown_keys)))
            if problems:
                add("W035", node, f"{node['name']} file policy "
                    f"invalid: {'; '.join(problems)}",
                    "Declare e.g. file_policy: \"max_size: 5MB; "
                    "types: image/*, application/pdf\".")
        if f.get("bracket") or f.get("tiebreaks") or \
                f.get("prize_split") or f.get("prizes"):
            try:
                spec_node = node
                if not f.get("bracket"):
                    # tiebreaks/prize declared without a bracket:
                    # validate those options only, do not invent a
                    # missing-format error for a logic node.
                    spec_node = {**node, "fields": {
                        **f, "bracket": "single_elimination seeded"}}
                for d in _tour.check_bracket_declaration(spec_node):
                    out.append({**d, "code": "W038",
                                "node": node["id"],
                                "line": node.get("line")})
            except Exception as exc:
                add("W038", node, f"{node['name']} bracket declaration "
                    f"invalid: {exc}",
                    "Declare bracket: \"single_elimination seeded\".")
        if node["kind"] == "design":
            from .visual_variants import parse_variant_fields
            v = parse_variant_fields(f)
            for err_key in ("dark_error", "density_error", "rtl_error"):
                if v.get(err_key):
                    add("W021", node, f"design {node['name']}: "
                        f"{v[err_key]}",
                        "dark: auto|true|false, density: compact|"
                        "comfortable|spacious, rtl: auto|true|false.")
    try:
        out.extend(_notif.check_notifications(graph))
    except Exception:
        pass
    try:
        out.extend(_rt.check_subscriptions(graph))
    except Exception:
        pass
    for node in by_kind(graph, "clock"):
        try:
            from .realtime import validate_clock_declaration
            for d in validate_clock_declaration(node):
                out.append({**d, "node": node["id"],
                            "line": node.get("line")})
        except Exception as exc:
            add("W037", node, f"clock {node['name']} invalid: {exc}",
                "Declare duration/increment/expiry operation.")
    return out


def _parse_policy(raw):
    """'max_size: 5MB; types: image/*, application/pdf' -> dict."""
    if isinstance(raw, dict):
        return raw
    pol = {}
    for part in str(raw).split(";"):
        if ":" in part:
            k, v = part.split(":", 1)
            pol[k.strip()] = v.strip()
    if "max_size" in pol:
        m = re.match(r"([\d.]+)\s*(KB|MB|GB|B)?", pol["max_size"], re.I)
        if m:
            mult = {"B": 1, "KB": 1024, "MB": 1024**2,
                    "GB": 1024**3}[(m.group(2) or "B").upper()]
            pol["max_size_bytes"] = int(float(m.group(1)) * mult)
    if "types" in pol:
        pol["allowed_mime_types"] = [t.strip() for t in
                                     pol["types"].split(",")]
    return pol


def errors(diags):
    return [d for d in diags if d["severity"] == "error"]
