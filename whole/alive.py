"""The living layer: a Whole product reported as an organism.

  whole alive <file.whole>              organism report (human-readable)
  whole alive <file.whole> --json       same, machine-readable
  whole alive <file.whole> --propose    adaptation proposals only

"Living" here is engineering, not a consciousness claim. The graph
already declares the organs; this command reads them back as one
self-model:

  senses        operations, subscriptions, clocks, notifications
  memory        entities with lifecycles, policy/audit nodes
  immune system invariants, checker rules triggered, consent gates,
                money rules
  metabolism    budgets, component budget, targets
  unknowns      what the organism knows it does not know, with the
                safe default it proceeds on
  adaptation    declared `adapt` nodes (sense -> when -> propose,
                consent always required)

Health is declared completeness, computed, never inflated:

  health = clamp(0, 100,
                 100 - 12*checker_errors
                     -  2*checker_warnings
                     -  3*open_unknowns
                     -  2*missing_paths)

missing_paths counts operations with no failure path, operations with
no offline path, and journeys missing an empty/error/offline branch.
A product with no errors, no warnings, no unknowns and every path
declared scores 100. Nothing else earns points: size, node count and
feature count do not raise health.

--propose runs the adaptation loop's first half deterministically:
observe the graph, propose canonical Whole snippets for each gap.
Proposals are never auto-applied. A human or agent applies one with
consent, re-checks, and the change is auditable and reversible as a
graph diff. See docs/LIVING.md.
"""
import json

from .checker import _consent_covers, _consent_exemption, _money_movement
from .checker import check, errors
from .money import money_rules
from .parser import by_kind
from . import typed as _typed

HEALTH_FORMULA = ("clamp(0, 100, 100 - 12*checker_errors "
                  "- 2*checker_warnings - 3*open_unknowns "
                  "- 2*missing_paths)")

_NATIVE_TARGETS = {"ios", "android", "windows"}


def _names(nodes):
    return [n["name"] for n in nodes]


def _as_list(value):
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v) for v in value]
    return [str(value)]


def _missing_paths(graph):
    """Operations/journeys with an undeclared failure/offline branch."""
    missing = []
    for op in by_kind(graph, "operation"):
        for field in ("failure", "offline"):
            if not op["fields"].get(field):
                missing.append({"node": op["id"], "missing": field})
    for journey in by_kind(graph, "journey"):
        for field in ("empty", "error", "offline"):
            if not journey["fields"].get(field):
                missing.append({"node": journey["id"], "missing": field})
    return missing


def health(graph, diags=None):
    """(score, breakdown). Declared completeness only; see module doc."""
    if diags is None:
        diags = check(graph)
    errs = len(errors(diags))
    warns = len(diags) - errs
    unknowns = len(by_kind(graph, "unknown"))
    missing = _missing_paths(graph)
    score = max(0, min(100, 100 - 12 * errs - 2 * warns
                       - 3 * unknowns - 2 * len(missing)))
    return score, {
        "formula": HEALTH_FORMULA,
        "checker_errors": errs,
        "checker_warnings": warns,
        "open_unknowns": unknowns,
        "missing_paths": len(missing),
        "missing_path_detail": missing,
    }


def alive_report(graph):
    """The product as an organism, read from the graph itself."""
    diags = check(graph)
    score, breakdown = health(graph, diags)
    products = by_kind(graph, "product")
    product = products[0] if products else {"name": "(unnamed)",
                                            "fields": {}}
    entities = by_kind(graph, "entity")
    invariants = 0
    for entity in entities:
        value = entity["fields"].get("invariant")
        if value:
            invariants += len(value) if isinstance(value, list) else 1
    money_count = sum(len(money_rules(op)[0])
                      for op in by_kind(graph, "operation"))
    component_budget = None
    for design in by_kind(graph, "design"):
        if design["fields"].get("component_budget") is not None:
            component_budget = design["fields"]["component_budget"]
            try:
                component_budget = int(component_budget)
            except (TypeError, ValueError):
                pass
            break
    return {
        "product": product["name"],
        "node_count": len(graph["nodes"]),
        "health": score,
        "health_breakdown": breakdown,
        "senses": {
            "operations": _names(by_kind(graph, "operation")),
            "subscriptions": _names(by_kind(graph, "subscription")),
            "clocks": _names(by_kind(graph, "clock")),
            "notifications": _names(by_kind(graph, "notification")),
        },
        "memory": {
            "entities_with_lifecycle": [
                e["name"] for e in entities if e["fields"].get("lifecycle")],
            "entities_without_lifecycle": [
                e["name"] for e in entities
                if not e["fields"].get("lifecycle")],
            "policies": _names(by_kind(graph, "policy")),
        },
        "immune_system": {
            "invariants": invariants,
            "checker_rules_triggered": sorted({d["code"] for d in diags}),
            "checker_errors": breakdown["checker_errors"],
            "checker_warnings": breakdown["checker_warnings"],
            "consent_gates": _names(by_kind(graph, "consent")),
            "money_rules": money_count,
        },
        "metabolism": {
            "budgets": [
                {"name": b["name"],
                 "metric": b["fields"].get("metric"),
                 "limit": b["fields"].get("limit")}
                for b in by_kind(graph, "budget")],
            "component_budget": component_budget,
            "targets": _as_list(product["fields"].get("targets")),
        },
        "unknowns": [
            {"name": u["name"],
             "question": u["fields"].get("question"),
             "blocks": _as_list(u["fields"].get("blocks")),
             "safe_default": u["fields"].get("safe_default")}
            for u in by_kind(graph, "unknown")],
        "adaptation": [
            {"name": a["name"],
             "sense": a["fields"].get("sense"),
             "when": a["fields"].get("when"),
             "propose": a["fields"].get("propose"),
             "consent": a["fields"].get("consent")}
            for a in by_kind(graph, "adapt")],
    }


def proposals(graph):
    """Deterministic adaptation proposals from graph gaps.

    Each proposal names the rule, the node, and the exact canonical
    snippet to apply. Nothing here mutates the graph: observe and
    propose are the organism's job; consent and apply are not.
    """
    found = []

    def add(rule, node, gap, snippet, apply):
        found.append({"rule": rule, "node": node["id"], "gap": gap,
                      "snippet": snippet, "apply": apply,
                      "consent": "required"})

    for op in by_kind(graph, "operation"):
        if not op["fields"].get("offline"):
            add("A001", op, "operation has no offline path",
                f"operation {op['name']} {{\n"
                f'  offline: "queue on device, reconcile on reconnect; '
                f'state shown honestly"\n}}',
                f"insert the offline field into operation {op['name']}")
        if not op["fields"].get("failure"):
            add("A002", op, "operation has no failure path",
                f"operation {op['name']} {{\n"
                f'  failure: "explain what failed, keep the user\'s '
                f'input, offer the next step"\n}}',
                f"insert the failure field into operation {op['name']}")

    for entity in by_kind(graph, "entity"):
        if not entity["fields"].get("invariant"):
            add("A003", entity, "entity has no invariant",
                f"entity {entity['name']} {{\n"
                f'  invariant: "state the rule that must always hold '
                f'for {entity["name"]}"\n}}',
                f"insert the invariant field into entity "
                f"{entity['name']}")

    consents = by_kind(graph, "consent")
    money_fields = {
        e["name"]: {field for field, ftype
                    in _typed.field_types(e).items() if ftype == "Money"}
        for e in by_kind(graph, "entity")}
    for op in by_kind(graph, "operation"):
        tier, reason = _money_movement(op, money_fields)
        if tier is None or _consent_covers(op, consents):
            continue
        exemption, _detail = _consent_exemption(op)
        if exemption == "valid" and tier != "declared":
            continue
        actor = op["fields"].get("actor", "Customer")
        add("A004", op,
            f"money-moving operation ({reason}) has no consent gate",
            f"consent {op['name']}Consent {{\n"
            f"  actor: {actor}\n"
            f"  operations: [{op['name']}]\n"
            f'  limits: "amount cap, expiry, and revocation terms"\n'
            f"}}",
            f"add the consent node; {actor} grants it, nobody else can")

    for journey in by_kind(graph, "journey"):
        for field, text in (
                ("empty", "nothing here yet: invite the first action, "
                          "never a dead end"),
                ("error", "explain what failed and offer the next step"),
                ("offline", "queue honestly, confirm on reconnect")):
            if not journey["fields"].get(field):
                add("A005", journey,
                    f"journey has no {field} branch",
                    f"journey {journey['name']} {{\n"
                    f'  {field}: "{text}"\n}}',
                    f"insert the {field} field into journey "
                    f"{journey['name']}")

    products = by_kind(graph, "product")
    if products and not by_kind(graph, "budget"):
        targets = set(_as_list(products[0]["fields"].get("targets")))
        if targets & _NATIVE_TARGETS:
            add("A006", products[0],
                "native targets declared with no budget node",
                'budget AppBudget {\n'
                '  metric: "install size"\n'
                '  limit: "35MB"\n'
                '}',
                "add the budget node and set a real limit")

    return found


def render_alive(report, proposal_list=None):
    """Human-readable organism report."""
    s, m = report["senses"], report["memory"]
    i, met = report["immune_system"], report["metabolism"]
    b = report["health_breakdown"]
    lines = [
        f"product {report['product']}: {report['node_count']} nodes, "
        f"health {report['health']}/100",
        f"  health = {b['formula']}",
        f"  errors {b['checker_errors']}, warnings "
        f"{b['checker_warnings']}, open unknowns {b['open_unknowns']}, "
        f"missing paths {b['missing_paths']}",
        "",
        "senses (how it perceives and acts)",
        f"  operations: {len(s['operations'])}"
        + (f" ({', '.join(s['operations'])})" if s["operations"] else ""),
        f"  subscriptions: {', '.join(s['subscriptions']) or 'none'}",
        f"  clocks: {', '.join(s['clocks']) or 'none'}",
        f"  notifications: {', '.join(s['notifications']) or 'none'}",
        "",
        "memory (what it remembers, under what rules)",
        f"  entities with lifecycle: "
        f"{len(m['entities_with_lifecycle'])}"
        + (f" ({', '.join(m['entities_with_lifecycle'])})"
           if m["entities_with_lifecycle"] else ""),
    ]
    if m["entities_without_lifecycle"]:
        lines.append("  entities without lifecycle: "
                     + ", ".join(m["entities_without_lifecycle"]))
    lines += [
        f"  policies: {', '.join(m['policies']) or 'none'}",
        "",
        "immune system (what it refuses)",
        f"  invariants: {i['invariants']}",
        f"  checker rules triggered: "
        f"{', '.join(i['checker_rules_triggered']) or 'none'}",
        f"  consent gates: {', '.join(i['consent_gates']) or 'none'}",
        f"  money rules: {i['money_rules']}",
        "",
        "metabolism (what it may spend)",
        "  budgets: " + (", ".join(
            f"{x['name']} {x['metric']} <= {x['limit']}"
            for x in met["budgets"]) or "none declared"),
        f"  component budget: "
        f"{met['component_budget'] if met['component_budget'] is not None else 'none declared'}",
        f"  targets: {', '.join(met['targets']) or 'none declared'}",
        "",
        "unknowns (what it knows it does not know)",
    ]
    if report["unknowns"]:
        for u in report["unknowns"]:
            lines.append(
                f"  {u['name']}: {u['question']} "
                f"(blocks {', '.join(u['blocks']) or 'nothing'}; "
                f"safe default: {u['safe_default'] or 'none declared'})")
    else:
        lines.append("  none open")
    lines += ["", "adaptation (declared sense -> propose loops)"]
    if report["adaptation"]:
        for a in report["adaptation"]:
            lines.append(
                f"  adapt {a['name']}: sense {a['sense']!r} "
                f"when {a['when']!r} propose {a['propose']!r} "
                f"consent {a['consent']}")
    else:
        lines.append("  none declared")
    if proposal_list is not None:
        lines += ["", f"adaptation proposals: {len(proposal_list)} "
                      "(proposals only; nothing is auto-applied)"]
        for p in proposal_list:
            lines += [f"  [{p['rule']}] {p['node']}: {p['gap']}",
                      "    " + p["snippet"].replace("\n", "\n    "),
                      f"    apply: {p['apply']} (consent required)"]
    return "\n".join(lines) + "\n"


def alive_json(graph, propose=False):
    payload = alive_report(graph)
    if propose:
        payload["proposals"] = proposals(graph)
    return json.dumps(payload, indent=2) + "\n"
