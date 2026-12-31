"""Scripted repair-loop trial: how far do diagnostics alone carry an agent?

This module is a deterministic, mechanical stand-in for "a small model
following AGENTS.md": parse, check, take the FIRST error diagnostic,
apply one template repair derived from its code/message/repair text,
re-check, repeat. It uses ``mcp_server.propose_patch`` for ordinary
field patches (the same tool an agent would call) and falls back to
line-level insertion only where propose_patch cannot express the edit
(typed field lists, repeated ``invariant:`` lines, removing a duplicate
block, removing an ``extends`` clause).

One round = one checker feedback cycle acted on (PROTOCOL.md section
4.3), repairing the first error diagnostic. When a diagnostic bundles
several missing fields (``entity Booking missing ['lifecycle',
'invariant', 'privacy']``) the single repair inserts all of them: that
is what applying the diagnostic's own ``repair`` text means. Warnings
are never chased -- an open unknown must stay visible, not be
"repaired" away -- but they are reported.

HONESTY CONTRACT: this is scripted evidence about diagnostic and
AGENTS.md usability. No model was run. It is NOT small-vs-frontier
model evidence and says nothing about the headline benchmark claim.
Template repairs are deliberately generic placeholders (a generic
invariant, a generic consent limit): reaching 0 errors proves the
diagnostics are mechanically actionable, not that the resulting
product is correct. A domain rule the skeleton omitted (e.g. "no two
bookings overlap") is NOT recovered by a template.

Termination: round cap, unchanged source, a repeated source hash, or
the same diagnostic signature returning as first error after its
repair was attempted all stop the loop and are recorded as stuck.
"""
import json
import os
import re

from . import __version__
from .checker import check, errors
from .mcp_server import propose_patch
from .parser import ParseError, by_kind, parse
from .simulator import simulate
from . import typed as _typed

DISCLAIMER = (
    "Scripted repair-loop evidence only: a deterministic template agent "
    "applied one repair per checker diagnostic. No models were run. "
    "This is NOT small-vs-frontier model results and does not test the "
    "headline benchmark claim in benchmark/PROTOCOL.md."
)

# Known-good design tokens (ink/background contrast > 12:1, accent > 3:1).
_GOOD_TOKENS = {"background": "#FAF7EF", "ink": "#1A1D16", "accent": "#2E7D4F"}

_DESIGN_TEMPLATES = {
    "palette": "warm paper ground, ink text, one green accent; bright "
               "daylight, never dark or moody",
    "type": "one strong grotesque for headlines, one readable sans for "
            "body; five sizes maximum",
    "voice": "direct and warm, no hype; every label says what happens next",
    "motion": "fast and physical; confirmation lands with weight, "
              "nothing floats or glows",
}


# --------------------------------------------------------------------------
# Small source-editing helpers (propose_patch first, line edits where needed)
# --------------------------------------------------------------------------

def _diagnostics(source):
    """(graph_or_None, diagnostics); parse failures become W000."""
    try:
        graph = parse(source)
    except ParseError as exc:
        return None, [exc.diagnostic()]
    return graph, check(graph)


def _patch(source, node_id, field, value):
    """One field patch via the MCP propose_patch implementation."""
    patched, _action, _node = propose_patch(source, node_id, field, value)
    return patched


def _block_spans(source):
    """[(kind, name, extends, start_idx, end_idx_exclusive)] per block."""
    lines = source.splitlines()
    spans, i = [], 0
    header = re.compile(
        r"^(\w+)\s+([A-Za-z_]\w*)(?:\s+extends\s+([A-Za-z_]\w*))?\s*(\{)?\s*$")
    while i < len(lines):
        m = header.match(lines[i].strip())
        if not m or m.group(1) not in _KINDS:
            i += 1
            continue
        kind, name, extends, brace = m.groups()
        if not brace:
            spans.append((kind, name, extends, i, i + 1))
            i += 1
            continue
        j = i + 1
        while j < len(lines) and lines[j].strip() != "}":
            j += 1
        spans.append((kind, name, extends, i, min(j + 1, len(lines))))
        i = j + 1
    return spans


_KINDS = {
    "product", "actor", "entity", "operation", "journey", "surface",
    "design", "policy", "workflow", "integration", "consent", "budget",
    "unknown", "logic",
}


def _set_field_raw(source, node_id, field, raw_value):
    """Set ``field: <raw_value>`` verbatim (typed lists propose_patch
    would quote). Replaces the first occurrence or inserts before ``}``;
    expands a brace-less block; appends the block if it does not exist."""
    kind, _, name = node_id.partition(":")
    lines = source.splitlines()
    field_line = f"  {field}: {raw_value}"
    for b_kind, b_name, _ext, start, end in _block_spans(source):
        if b_kind != kind or b_name != name:
            continue
        if end - start == 1:  # brace-less, e.g. `actor Customer`
            lines[start:end] = [lines[start].rstrip() + " {", field_line, "}"]
            return "\n".join(lines) + "\n"
        field_re = re.compile(r"^\s*" + re.escape(field) + r"\s*:")
        for i in range(start + 1, end - 1):
            if field_re.match(lines[i]):
                lines[i] = field_line
                return "\n".join(lines) + "\n"
        lines.insert(end - 1, field_line)
        return "\n".join(lines) + "\n"
    block = f"{kind} {name} {{\n{field_line}\n}}"
    base = source.rstrip("\n")
    return (base + "\n\n" + block + "\n") if base else block + "\n"


def _append_block(source, block_text):
    base = source.rstrip("\n")
    return (base + "\n\n" + block_text.rstrip("\n") + "\n") if base \
        else block_text.rstrip("\n") + "\n"


def _remove_block(source, kind, name, occurrence=1):
    """Remove the nth block with this kind/name (duplicate repair)."""
    lines = source.splitlines()
    seen = 0
    for b_kind, b_name, _ext, start, end in _block_spans(source):
        if b_kind == kind and b_name == name:
            seen += 1
            if seen == occurrence:
                del lines[start:end]
                return "\n".join(lines).strip("\n") + "\n"
    return source


def _remove_extends(source, actor_name):
    lines = source.splitlines()
    for kind, name, extends, start, _end in _block_spans(source):
        if kind == "actor" and name == actor_name and extends:
            lines[start] = re.sub(r"\s+extends\s+\w+", "", lines[start])
            return "\n".join(lines) + "\n"
    return source


def _replace_invariant(source, entity_name, old_text, new_text):
    """Replace one specific invariant line (repeated keys: propose_patch
    only touches the first, which may be a different invariant)."""
    lines = source.splitlines()
    for kind, name, _ext, start, end in _block_spans(source):
        if kind == "entity" and name == entity_name:
            for i in range(start + 1, end):
                if lines[i].strip().startswith("invariant:") \
                        and old_text in lines[i]:
                    lines[i] = f'  invariant: "{new_text}"'
                    return "\n".join(lines) + "\n"
    return source


# --------------------------------------------------------------------------
# Typed spec reconstruction (fields:/input: lists with types/modifiers)
# --------------------------------------------------------------------------

def _specs(node, key):
    """[(name, type_or_None, [modifiers])] for fields/input, in order,
    duplicates preserved (the parser's name list keeps them)."""
    names_key = "field" if key == "fields" else "input"
    types = node.get(names_key + "_types") or {}
    mods = node.get(names_key + "_modifiers") or {}
    raw = node["fields"].get(key)
    names = raw if isinstance(raw, list) else [raw] if raw else []
    return [(n, types.get(n), list(mods.get(n, []))) for n in names]


def _render_specs(specs):
    parts = []
    for name, type_name, mods in specs:
        text = name
        if type_name:
            text += f": {type_name}"
        if mods:
            text += " " + " ".join(mods)
        parts.append(text)
    return "[" + ", ".join(parts) + "]"


def _set_specs(source, node, key, specs):
    return _set_field_raw(source, node["id"], key, _render_specs(specs))


def _retype(source, node, key, field_name, new_type):
    specs = [(n, new_type if n == field_name else t, m)
             for n, t, m in _specs(node, key)]
    if field_name not in [n for n, _t, _m in specs]:
        specs.append((field_name, new_type, []))
    return _set_specs(source, node, key, specs)


def _add_field(source, entity, field_name, type_name, mods=()):
    specs = _specs(entity, "fields")
    if field_name in [n for n, _t, _m in specs]:
        return _retype(source, entity, "fields", field_name, type_name)
    specs.append((field_name, type_name, list(mods)))
    return _set_specs(source, entity, "fields", specs)


def _guess_type(field_name):
    name = field_name.lower()
    if name in ("status", "state"):
        return "Status"
    if any(k in name for k in ("price", "amount", "balance", "total",
                               "cost", "fee")):
        return "Money"
    if any(k in name for k in ("stock", "quantity", "qty", "count")):
        return "Quantity"
    if "email" in name:
        return "Email"
    if "phone" in name:
        return "Phone"
    if name in ("slot", "time_range"):
        return "TimeRange"
    if name in ("day", "date") or name.endswith("_on"):
        return "Date"
    return "Text"


# --------------------------------------------------------------------------
# Complete-node templates (a created node must not cascade new errors)
# --------------------------------------------------------------------------

def _entity_block(name):
    return (f"entity {name} {{\n"
            f"  fields: [name: Text, status: Status]\n"
            f"  lifecycle: [active, completed, cancelled]\n"
            f"  invariant: \"every {name} record follows its declared "
            f"lifecycle and is audited\"\n"
            f"  privacy: \"visible only to actors with a declared need\"\n"
            f"}}")


def _operation_block(name, actor):
    return (f"operation {name} {{\n"
            f"  actor: {actor}\n"
            f"  input: [reference: Text]\n"
            f"  effect: \"record an audited {name} event\"\n"
            f"  failure: \"{name}Failed: explain what happened and offer "
            f"a retry, never a dead end\"\n"
            f"  offline: \"queue on device and reconcile on reconnect\"\n"
            f"}}")


def _journey_block(name):
    return (f"journey {name} {{\n"
            f"  steps: [start, confirmation]\n"
            f"  empty: \"nothing here yet: say when to expect something "
            f"and offer the next step\"\n"
            f"  error: \"something failed: keep the user's work and offer "
            f"a retry\"\n"
            f"  offline: \"show cached state honestly and queue changes "
            f"for reconnect\"\n"
            f"}}")


def _design_block(name):
    lines = [f"design {name} {{"]
    for field in ("palette", "type", "voice", "motion"):
        lines.append(f'  {field}: "{_DESIGN_TEMPLATES[field]}"')
    for token, value in _GOOD_TOKENS.items():
        lines.append(f'  {token}: "{value}"')
    lines.append('  font: "Georgia, serif"')
    lines.append("}")
    return "\n".join(lines)


def _first_name(graph, kind, default=None):
    nodes = by_kind(graph, kind)
    return nodes[0]["name"] if nodes else default


def _ensure_actor(source, graph, name):
    if name in {a["name"] for a in by_kind(graph, "actor")}:
        return source
    return _append_block(source, f"actor {name}")


def _actor_or_create(source, graph):
    """(source, actor_name): first declared actor, else create Customer."""
    actor = _first_name(graph, "actor")
    if actor:
        return source, actor
    return _append_block(source, "actor Customer"), "Customer"


def _derive_input_specs(graph, operation):
    """Mechanical input template from the declared effect: fields of a
    created entity (minus status), mutation amount inputs typed by the
    field they feed, or a reference to a moved/marked entity."""
    entities = {e["name"]: e for e in by_kind(graph, "entity")}
    clauses = _typed.parse_effects(operation["fields"].get("effect"),
                                   list(entities))
    specs, seen = [], set()

    def add(name, type_name):
        if name and name not in seen:
            seen.add(name)
            specs.append((name, type_name, []))

    for clause in clauses:
        entity = entities.get(clause["entity"])
        if clause["verb"] == "create" and entity is not None:
            for name, type_name, _mods in _specs(entity, "fields"):
                if name != "status":
                    add(name, type_name or _guess_type(name))
        elif clause["verb"] in ("increment", "decrement", "set", "append"):
            expr = clause["expr"]
            if expr and not re.fullmatch(r"-?\d+(?:\.\d+)?|true|false", expr):
                field_type = None
                if entity is not None:
                    field_type = _typed.field_types(
                        entity, list(entities)).get(clause["field"])
                add(expr, field_type or "Quantity")
        elif clause["verb"] in ("move", "mark", "cancel"):
            add(clause["entity"].lower(), clause["entity"])
    if not specs:
        specs = [("reference", "Text", [])]
    return specs


# --------------------------------------------------------------------------
# One repair per diagnostic code. Each returns (new_source, action) or
# None when no mechanical repair exists (a finding, recorded as stuck).
# --------------------------------------------------------------------------

def _missing_list(message):
    # "missing ['targets']", "missing decisions ['type', ...]",
    # "missing ['empty', ...] branch(es)" all bundle the field list.
    m = re.search(r"missing (?:\w+ )?\[([^\]]*)\]", message)
    if not m:
        return []
    return re.findall(r"'([^']+)'", m.group(1))


def _quoted(message, pattern):
    m = re.search(pattern, message)
    return m.group(1) if m else None


def _node_of(graph, diag):
    if not diag.get("node"):
        return None
    for node in graph["nodes"]:
        if node["id"] == diag["node"]:
            return node
    return None


def _repair_missing_fields(source, graph, node, missing, templates):
    """Insert every field the diagnostic lists, from per-field templates.
    A template value may be a callable(source, graph, node) ->
    (source, value) for fields that need a node created first."""
    action_parts = []
    for field in missing:
        key = field.split("/")[0]
        if key not in templates:
            return None
        template = templates[key]
        if callable(template):
            source, value = template(source, graph, node)
            graph, _diags = _diagnostics(source)
            node = _node_of(graph, {"node": node["id"]}) or node
        else:
            value = template
        if isinstance(value, list) and any(":" in str(v) for v in value):
            source = _set_field_raw(
                source, node["id"], key,
                "[" + ", ".join(str(v) for v in value) + "]")
        else:
            source = _patch(source, node["id"], key, value)
        action_parts.append(f"{node['id']}.{key} := {value!r}")
    return source, "; ".join(action_parts)


def _apply_repair(source, graph, diag):
    code, message = diag["code"], diag["message"]
    node = _node_of(graph, diag)
    missing = _missing_list(message)

    if code == "W000":
        if "unclosed block" in message:
            return source.rstrip("\n") + "\n}\n", "append closing brace"
        return None  # syntax errors are not mechanically repairable

    if code == "W001":
        if node is None:
            block = ("product RepairedProduct {\n"
                     "  outcome: \"Users complete the core task honestly, "
                     "online or offline.\"\n"
                     "  targets: [web, agent_mcp]\n}")
            return _append_block(source, block), "append product block"
        return _repair_missing_fields(source, graph, node, missing, {
            "outcome": "Users complete the core task honestly, online "
                       "or offline.",
            "targets": ["web", "agent_mcp"],
        })

    if code == "W002":
        name = node["name"]
        return _repair_missing_fields(source, graph, node, missing, {
            "fields": ["name: Text", "status: Status"],
            "lifecycle": ["active", "completed", "cancelled"],
            "invariant": f"every {name} record follows its declared "
                         f"lifecycle and is audited",
            "privacy": "visible only to actors with a declared need",
        })

    if code == "W003":
        undeclared = _quoted(message, r"actor '([^']+)' is not declared")
        if undeclared:
            return (_ensure_actor(source, graph, undeclared),
                    f"append actor {undeclared} (diagnostic's add-or-fix: "
                    f"scripted agent always adds)")

        def actor_template(src, g, _node):
            return _actor_or_create(src, g)

        def input_template(src, g, op_node):
            specs = _derive_input_specs(g, op_node)
            return src, [f"{n}: {t}" if t else n for n, t, _m in specs]

        return _repair_missing_fields(source, graph, node, missing, {
            "actor": actor_template,
            "input": input_template,
            "effect": f"record an audited {node['name']} event",
            "failure": f"{node['name']}Failed: explain what happened, "
                       f"keep the user's work, offer a retry",
        })

    if code == "W004":
        def steps_template(src, g, _node):
            steps = ["start"]
            operation = _first_name(g, "operation")
            if operation:
                steps.append(operation)
            steps.append("confirmation")
            return src, steps

        return _repair_missing_fields(source, graph, node, missing, {
            "steps": steps_template,
            "empty": "nothing here yet: say when to expect something "
                     "and offer the next step",
            "error": "something failed: keep the user's work and offer "
                     "a retry, never a dead end",
            "offline": "show cached state honestly, queue changes and "
                       "reconcile on reconnect",
        })

    if code == "W005":
        if node["kind"] == "design":
            templates = dict(_DESIGN_TEMPLATES)
            result = _repair_missing_fields(
                source, graph, node, missing, templates)
            if result is None:
                return None
            source, action = result
            # Completing a design also declares its tokens, else the
            # repair trades a W005 error for W013 warnings.
            graph2, _ = _diagnostics(source)
            design = _node_of(graph2, diag)
            for token, value in _GOOD_TOKENS.items():
                if not design["fields"].get(token):
                    source = _patch(source, node["id"], token, value)
                    action += f"; {node['id']}.{token} := {value!r}"
            return source, action

        def journeys_template(src, g, _node):
            journey = _first_name(g, "journey")
            if journey:
                return src, [journey]
            return _append_block(src, _journey_block("MainJourney")), \
                ["MainJourney"]

        def design_template(src, g, surface):
            design = _first_name(g, "design")
            if design:
                return src, design
            name = surface["name"] + "Design"
            return _append_block(src, _design_block(name)), name

        return _repair_missing_fields(source, graph, node, missing, {
            "journeys": journeys_template,
            "design": design_template,
        })

    if code == "W006":
        block = ("policy Money {\n"
                 "  rule: \"every payment audited; idempotent charges; "
                 "refunds need the accountable actor\"\n}")
        return _append_block(source, block), "append policy Money"

    if code == "W007":
        def blocks_template(src, g, _node):
            operation = _first_name(g, "operation")
            return src, [operation] if operation else ["launch"]

        return _repair_missing_fields(source, graph, node, missing, {
            "blocks": blocks_template,
            "question": f"What should {node['name']} be at launch, and "
                        f"who decides? (placeholder: a human must "
                        f"replace this with the real question)",
        })

    if code == "W008":
        if message.startswith("duplicate "):
            kind, _, name = message.split(" ", 1)[1].partition(":")
            return (_remove_block(source, kind, name, occurrence=2),
                    f"remove second {kind}:{name} block")
        journey = _quoted(message, r"unknown journey '([^']+)'")
        if journey:
            return (_append_block(source, _journey_block(journey)),
                    f"append complete journey {journey}")
        design = _quoted(message, r"unknown design '([^']+)'")
        if design:
            return (_append_block(source, _design_block(design)),
                    f"append complete design {design}")
        return None

    if code == "W009":
        undeclared_actor = _quoted(
            message, r"consent \w+ actor '([^']+)' is not declared")
        if undeclared_actor:
            return (_ensure_actor(source, graph, undeclared_actor),
                    f"append actor {undeclared_actor}")
        undeclared_op = _quoted(
            message, r"references undeclared operation '([^']+)'")
        if undeclared_op:
            # Fix the reference rather than invent an operation the
            # consent was never granted for.
            replacement = _first_name(graph, "operation")
            if not replacement:
                return None
            field = "operations" if node["fields"].get("operations") \
                else "scope"
            current = node["fields"].get(field)
            refs = current if isinstance(current, list) else [current]
            refs = [replacement if r == undeclared_op else r for r in refs]
            return (_patch(source, node["id"], field, refs),
                    f"replace undeclared {undeclared_op} with existing "
                    f"operation {replacement} in {node['id']}.{field}")

        def actor_template(src, g, _node):
            return _actor_or_create(src, g)

        def operations_template(src, g, _node):
            operation = _first_name(g, "operation")
            return src, [operation] if operation else ["declared_operations"]

        return _repair_missing_fields(source, graph, node, missing, {
            "actor": actor_template,
            "operations": operations_template,
            "limits": "only within the declared scope and amount, "
                      "revocable anytime by the granting actor "
                      "(placeholder limits: a human must set the real cap)",
        })

    if code == "W010":
        unknown_step = _quoted(
            message, r"step '([^']+)' is not a declared operation")
        if unknown_step:
            source, actor = _actor_or_create(source, graph)
            return (_append_block(source,
                                  _operation_block(unknown_step, actor)),
                    f"append complete operation {unknown_step}")
        if "no failure path" in message:
            source = _patch(source, node["id"], "failure",
                            "a failed step is flagged to the accountable "
                            "actor; state is never silently changed")
            source = _patch(source, node["id"], "retry",
                            "retry the failed step once before escalating")
            source = _patch(source, node["id"], "compensation",
                            "partial work is undone or audited as an "
                            "explicit adjustment")
            return source, f"declare failure/retry/compensation on {node['id']}"
        return _repair_missing_fields(source, graph, node, missing, {
            "trigger": "when the declared condition occurs",
            "steps": ["start_step", "finish_step"],
        })

    if code == "W011":
        return _repair_missing_fields(source, graph, node, missing, {
            "metric": "operating cost per month",
            "limit": "100 USD per month unless the accountable actor "
                     "raises it (placeholder limit)",
        })

    if code == "W012":
        entity = _quoted(message, r"undeclared entity '([^']+)'")
        if entity:
            return (_append_block(source, _entity_block(entity)),
                    f"append complete entity {entity}")
        step = _quoted(message, r"step '([^']+)' is not a declared operation")
        if step:
            source, actor = _actor_or_create(source, graph)
            return (_append_block(source, _operation_block(step, actor)),
                    f"append complete operation {step}")
        actor = _quoted(message, r"undeclared actor '([^']+)'")
        if actor:
            return _ensure_actor(source, graph, actor), f"append actor {actor}"
        return None

    if code == "W013":
        if "contrast" in message and "below 4.5" in message:
            for token, value in _GOOD_TOKENS.items():
                source = _patch(source, node["id"], token, value)
            return source, (f"set known-good tokens {_GOOD_TOKENS} on "
                            f"{node['id']} (diagnostic gives a ratio, "
                            f"not brand-appropriate values)")
        return None

    if code == "W014":
        parent = _quoted(message, r"extends undeclared actor '([^']+)'")
        if parent:
            return _ensure_actor(source, graph, parent), \
                f"append actor {parent}"
        if "cycle" in message and node is not None:
            return (_remove_extends(source, node["name"]),
                    f"remove extends from actor {node['name']} to break "
                    f"the cycle")
        return None

    if code == "W015":
        if node["kind"] == "integration":
            result = _repair_missing_fields(source, graph, node, missing, {
                "provider": "ProviderToConfirm",
                "operations": ["sync_records"],
            })
            if result is None:
                return None
            source, action = result
            graph2, _ = _diagnostics(source)
            integration = _node_of(graph2, diag)
            if not integration["fields"].get("failure"):
                source = _patch(
                    source, node["id"], "failure",
                    "provider timeout or outage: queue, retry with "
                    "backoff, and tell the user honestly")
                action += f"; {node['id']}.failure declared"
            return source, action
        return _repair_missing_fields(source, graph, node, missing, {
            "input": ["reference: Text"],
            "output": "declared result",
        })

    if code == "W016":
        key = "fields" if node["kind"] == "entity" else "input"
        duplicate = _quoted(message, r"declares '([^']+)' twice")
        if duplicate:
            seen, specs = set(), []
            for spec in _specs(node, key):
                if spec[0] not in seen:
                    seen.add(spec[0])
                    specs.append(spec)
            return (_set_specs(source, node, key, specs),
                    f"deduplicate {node['id']}.{key} (keep first "
                    f"{duplicate})")
        unknown_mod = re.search(r"(\w+) has unknown modifier '([^']+)'",
                                message)
        if unknown_mod:
            field_name, modifier = unknown_mod.groups()
            specs = [(n, t, [m for m in mods if m != modifier])
                     if n == field_name else (n, t, mods)
                     for n, t, mods in _specs(node, key)]
            return (_set_specs(source, node, key, specs),
                    f"drop unknown modifier {modifier!r} from "
                    f"{node['id']} {field_name}")
        unknown_type = re.search(r"(\w+) has unknown type '([^']+)'",
                                 message)
        if unknown_type:
            field_name, type_name = unknown_type.groups()
            new_type = _guess_type(field_name)
            return (_retype(source, node, key, field_name, new_type),
                    f"retype {node['id']} {field_name}: {type_name} -> "
                    f"{new_type} (guessed from the field name)")
        return None

    if code == "W017":
        undeclared = _quoted(message, r"undeclared entity '([^']+)'")
        if undeclared:
            return (_append_block(source, _entity_block(undeclared)),
                    f"append complete entity {undeclared}")
        not_field = re.search(
            r"effect (\w+)s (\w+)\.(\w+), which is not a declared field",
            message)
        if not_field:
            verb, entity_name, field_name = not_field.groups()
            entity = next((e for e in by_kind(graph, "entity")
                           if e["name"] == entity_name), None)
            if entity is None:
                return None
            type_name = "Quantity" if verb in ("increment", "decrement") \
                else _guess_type(field_name)
            return (_add_field(source, entity, field_name, type_name),
                    f"add {field_name}: {type_name} to entity {entity_name}")
        wrong_type = re.search(
            r"(\w+)s (\w+)\.(\w+) of type (\w+)", message)
        if wrong_type:
            verb, entity_name, field_name, _old = wrong_type.groups()
            entity = next((e for e in by_kind(graph, "entity")
                           if e["name"] == entity_name), None)
            if entity is None:
                return None
            new_type = _guess_type(field_name)
            if new_type not in _typed.NUMERIC_TYPES:
                new_type = "Quantity"
            return (_retype(source, entity, "fields", field_name, new_type),
                    f"retype {entity_name}.{field_name} -> {new_type}")
        appends = re.search(r"appends to numeric (\w+)\.(\w+)", message)
        if appends:
            entity_name, field_name = appends.groups()
            entity = next((e for e in by_kind(graph, "entity")
                           if e["name"] == entity_name), None)
            if entity is None:
                return None
            return (_retype(source, entity, "fields", field_name, "Text"),
                    f"retype {entity_name}.{field_name} -> Text")
        bad_expr = re.search(
            r"effect \w+ (\w+)\.(\w+) by '([^']+)', which is neither",
            message)
        if bad_expr:
            entity_name, field_name, expr = bad_expr.groups()
            entity = next((e for e in by_kind(graph, "entity")
                           if e["name"] == entity_name), None)
            field_type = None
            if entity is not None:
                field_type = _typed.field_types(
                    entity, [e["name"] for e in by_kind(graph, "entity")]
                ).get(field_name)
            specs = _specs(node, "input")
            specs.append((expr, field_type or "Quantity", []))
            return (_set_specs(source, node, "input", specs),
                    f"add input {expr}: {field_type or 'Quantity'} to "
                    f"{node['id']}")
        feeds = re.search(r"feeds (\w+): \w+ into \w+\.\w+: (\w+)", message)
        if feeds:
            field_name, new_type = feeds.groups()
            return (_retype(source, node, "input", field_name, new_type),
                    f"retype input {field_name} -> {new_type} to match "
                    f"the field it feeds")
        creates = re.search(r"input (\w+): \w+ creates \w+\.\w+: (\w+)",
                            message)
        if creates:
            field_name, new_type = creates.groups()
            return (_retype(source, node, "input", field_name, new_type),
                    f"retype input {field_name} -> {new_type} to match "
                    f"the created field")
        return None

    if code == "W018":
        invariant = _quoted(message, r"invariant '([^']+)'")
        if "uniqueness invariant" in message and invariant:
            candidate = _quoted(
                invariant.lower(), r"\b([a-z_][\w]*)\s+(?:is|are)\s+unique\b")
            stopwords = {"mark", "record", "attendance", "account",
                         "booking", "order", "it", "this"}
            if candidate and candidate not in stopwords:
                return (_add_field(source, node, candidate, "Text",
                                   mods=("unique",)),
                        f"add {candidate}: Text unique to {node['id']} "
                        f"so the uniqueness invariant names a field")
            fields = [n for n, _t, _m in _specs(node, "fields")
                      if n != "status"]
            if fields:
                new_invariant = f"{fields[0]} is unique"
                return (_replace_invariant(source, node["name"], invariant,
                                           new_invariant),
                        f"rewrite invariant to name {fields[0]!r}: "
                        f"{new_invariant!r} (changes the declared rule)")
            return None
        if "overlap invariant" in message:
            return (_add_field(source, node, "slot", "TimeRange"),
                    f"add slot: TimeRange to {node['id']}")
        return None

    if code == "W019":
        invariant = _quoted(message, r"invariant '([^']+)'")
        non_numeric = re.search(r"field (\w+) is (\w+) but an invariant",
                               message)
        if non_numeric:
            field_name, _old = non_numeric.groups()
            new_type = _guess_type(field_name)
            if new_type not in _typed.NUMERIC_TYPES:
                new_type = "Quantity"
            return (_retype(source, node, "fields", field_name, new_type),
                    f"retype {node['id']} {field_name} -> {new_type}")
        if invariant:
            candidate = _quoted(
                invariant.lower(),
                r"\b([a-z_][\w]*)\s+never\s+(?:goes\s+|go\s+)?"
                r"(?:below zero|negative)\b")
            if candidate:
                return (_add_field(source, node, candidate, "Quantity"),
                        f"add {candidate}: Quantity to {node['id']} so "
                        f"the never-negative invariant names a field")
            fields = [n for n, _t, _m in _specs(node, "fields")
                      if n != "status"]
            if fields:
                new_invariant = f"{fields[0]} never goes below zero"
                source = _replace_invariant(source, node["name"],
                                            invariant, new_invariant)
                graph2, _ = _diagnostics(source)
                entity = _node_of(graph2, diag)
                source = _retype(source, entity, "fields", fields[0],
                                 "Quantity")
                return source, (f"rewrite invariant to name "
                                f"{fields[0]!r} and type it Quantity "
                                f"(changes the declared rule)")
        return None

    return None


# --------------------------------------------------------------------------
# The loop
# --------------------------------------------------------------------------

def _signature(diag):
    return (diag["code"], diag.get("node"), diag["message"])


def repair(source, max_rounds=25):
    """Run the scripted check-repair loop on ``source``.

    Returns {source, rounds, initial_errors, final_errors,
    final_warnings, simulate_passed, simulate, stuck, success}.
    ``rounds`` entries: {round, errors, codes, diagnostic, action}
    where errors/codes describe the state BEFORE that round's repair.
    Success means 0 final errors AND every simulate scenario passes;
    warnings may remain and are listed, never hidden.
    """
    rounds = []
    stuck = None
    seen_sources = {source}
    attempted = set()

    _graph, diags = _diagnostics(source)
    initial_errors = len(errors(diags))

    for round_no in range(1, max_rounds + 1):
        graph, diags = _diagnostics(source)
        errs = errors(diags)
        if not errs:
            break
        diag = errs[0]
        entry = {
            "round": round_no,
            "errors": len(errs),
            "codes": [d["code"] for d in errs],
            "diagnostic": diag,
            "action": None,
        }
        rounds.append(entry)
        if graph is None and diag["code"] != "W000":
            stuck = {"round": round_no, "diagnostic": diag,
                     "reason": "source does not parse"}
            break
        if _signature(diag) in attempted:
            stuck = {"round": round_no, "diagnostic": diag,
                     "reason": "same diagnostic returned as first error "
                               "after its repair was attempted; no "
                               "mechanical progress"}
            entry["action"] = "STUCK: " + stuck["reason"]
            break
        attempted.add(_signature(diag))
        # W000 has no graph; its repair only needs the message.
        result = _apply_repair(source, graph or {"nodes": []}, diag)
        if result is None:
            stuck = {"round": round_no, "diagnostic": diag,
                     "reason": "no mechanical template repair for this "
                               "diagnostic"}
            entry["action"] = "STUCK: " + stuck["reason"]
            break
        new_source, action = result
        entry["action"] = action
        if new_source == source or new_source in seen_sources:
            stuck = {"round": round_no, "diagnostic": diag,
                     "reason": "repair produced no new source state "
                               "(unchanged or previously seen)"}
            entry["action"] = action + " | STUCK: " + stuck["reason"]
            break
        seen_sources.add(new_source)
        source = new_source
    else:
        graph, diags = _diagnostics(source)
        if errors(diags):
            stuck = {"round": max_rounds,
                     "diagnostic": errors(diags)[0],
                     "reason": f"round cap ({max_rounds}) reached with "
                               f"{len(errors(diags))} error(s) left"}

    graph, diags = _diagnostics(source)
    final_errors = errors(diags)
    final_warnings = [d for d in diags if d["severity"] == "warning"]
    if graph is not None:
        scenarios = simulate(graph)
    else:
        scenarios = []
    simulate_passed = bool(scenarios) and all(s["passed"] for s in scenarios)
    return {
        "source": source,
        "rounds": rounds,
        "initial_errors": initial_errors,
        "final_errors": len(final_errors),
        "final_error_diagnostics": final_errors,
        "final_warnings": final_warnings,
        "simulate_passed": simulate_passed,
        "simulate": {
            "passed": sum(1 for s in scenarios if s["passed"]),
            "total": len(scenarios),
            "failures": [s for s in scenarios if not s["passed"]],
        },
        "stuck": stuck,
        "success": not final_errors and simulate_passed and stuck is None,
    }


# --------------------------------------------------------------------------
# Broken starting points, derived from the benchmark briefs.
#
# Each skeleton is what a first fragmentary draft of that brief looks
# like: the brief's actors/entities/operations named, but scope fields
# stripped (targets, lifecycle/invariant/privacy, failure branches,
# design decisions, consent limits, workflow failure paths, budgets)
# and a few realistic defects planted (undeclared references, a typed
# field of the wrong type, a duplicate block, unreadable contrast).
# They are hand-authored stand-ins derived from briefs 01-03, NOT
# model output. examples/broken.whole is the fourth case, as shipped.
# --------------------------------------------------------------------------

BOOKING_DEPOSIT_SKELETON = """\
# SlotBook skeleton derived from benchmark brief 01 (booking-deposit):
# actors/entities/operations named, scope fields stripped.
product SlotBook {
  outcome: "A customer books a practitioner at a chosen time, pays a deposit to confirm, and can cancel in good time."
}

actor Customer
actor Practitioner
actor Owner extends Manager

entity Booking {
  fields: [customer: Text, practitioner: Text, slot: TimeRange, price: Money, status: Status]
}

entity Deposit {
  fields: [booking: Booking, amount: Money, status: Status]
  lifecycle: [held, applied, refunded, forfeited]
  invariant: "amount never goes below zero"
  privacy: "visible to the customer and the Owner"
}

operation BookSlot {
  actor: Customer
  effect: "create Booking with status confirmed"
  offline: "book now and reconcile, earliest confirmation wins"
}

operation PayDeposit {
  actor: Customer
  input: [booking, amount: Text]
  effect: "charge the deposit and create Deposit with status held"
  failure: "PaymentFailed: keep the booking, offer retry or another method"
  offline: "book now, pay the deposit on reconnect"
}

operation CancelBooking {
  actor: Customer
  input: [booking]
  effect: "move Booking to cancelled and free the slot"
  failure: "AlreadyCompleted: explain and offer to book again"
  offline: "queue the cancellation, apply on reconnect"
}

journey Book {
  steps: [choose_practitioner, choose_slot, BookSlot, PayDeposit, confirmation]
}

design StudioDesign {
  palette: "warm cream ground, ink text, one yellow accent; bright daylight"
}

surface CustomerApp {
  journeys: [Book, OwnerDay]
}

consent AgentBooking {
  actor: Customer
}

workflow DepositReminder {
  steps: [SendReminder]
}

integration Payments {
  provider: "Paystack"
}

unknown PaymentProvider {
  blocks: [PayDeposit]
}
"""

INVENTORY_SALES_SKELETON = """\
# CornerStock skeleton derived from benchmark brief 02
# (inventory-sales): catalogue/sale named, scope fields stripped,
# stock typed Text, a duplicate actor, unreadable design tokens.
product CornerStock {
  outcome: "The owner tracks stock and the cashier sells from one place, online or offline, with every sale audited."
  targets: [web, android, agent_mcp]
}

actor Owner
actor Cashier
actor Customer
actor Cashier

entity Product {
  fields: [sku: Text unique, name: Text indexed, price: Money, stock: Text, status: Status]
  lifecycle: [active, low_stock, out_of_stock, archived]
  invariant: "sku is unique across the catalogue"
  invariant: "stock never goes below zero"
  privacy: "visible to Owner and Cashier; customers see name and price only"
}

entity Order {
  fields: [customer: Text, product: Product, quantity: Quantity, total: Money, status: Status]
  lifecycle: [placed, paid, fulfilled, cancelled]
  invariant: "total is locked when the order is placed"
}

operation AddProduct {
  actor: Owner
  input: [sku: Text, name: Text, price: Money, stock: Quantity]
  effect: "create Product with status active"
  failure: "DuplicateSku: a product with that sku already exists, edit it instead"
  offline: "queue on device and reconcile, earliest entry wins"
}

operation SellItem {
  actor: Cashier
  effect: "create Order with status placed; decrement Product.stock by quantity"
  offline: "sell now, reconcile stock on reconnect"
}

operation TakePayment {
  actor: Cashier
  input: [order, method]
  effect: "charge the locked total and mark Order paid"
  failure: "PaymentFailed: keep the order, offer retry or cash"
  offline: "take cash now, record the payment on reconnect"
}

operation ArchiveProduct {
  actor: Owner
  input: [product]
  effect: "move Product to archived"
  failure: "StillSelling: fulfil or cancel open orders first"
  offline: "queue the archive, apply on reconnect"
}

journey Sell {
  steps: [check_stock, SellItem, TakePayment, receipt]
  empty: "shelf empty: show what arrives tomorrow, never a dead end"
  error: "payment failed: order kept, retry or pay cash at the counter"
}

design ShopDesign {
  palette: "warm paper ground, deep green ink, one leaf accent; bright daylight"
  type: "one strong grotesque for headlines, one readable sans for body; five sizes maximum"
  voice: "plain and quick; every label says what happens next"
  motion: "fast and physical; a sale lands with weight, nothing floats"
  background: "#FFFFFF"
  ink: "#EEEEEE"
  accent: "#1F7A44"
  font: "Georgia, serif"
}

surface CounterApp {
  journeys: [Sell]
  design: ShopDesign
  actors: [Cashier, Manager]
}

policy Access {
  rule: "cashiers cannot do owner-only actions; customers see only their own purchases"
}

consent AgentRestock {
  actor: Owner
  operations: [RestockEverything]
  limits: "restock known skus only, weekly total capped, revocable anytime"
}

workflow WeeklyCount {
  steps: [count_shelves, compare_stock, owner_approves_adjustments]
  cadence: "every Monday morning"
}

budget MonthlyStock {
  metric: "stock purchases per month"
}

logic LowStockRule {
  input: [stock: Quantity]
}

unknown SupplierFeed {
  blocks: [AddProduct]
  question: "Does the supplier send a price list file, or is entry manual at launch?"
  safe_default: manual_entry
}
"""

SCHOOL_FEES_SKELETON = """\
# SchoolDesk skeleton derived from benchmark brief 03
# (school-fees-attendance): pupils/fees/attendance named, scope
# fields stripped, a duplicated receipt field, an unnamed unique.
product SchoolDesk {
  outcome: "Guardians pay school fees in instalments and see an honest balance; teachers mark attendance once per pupil per day."
}

actor Guardian
actor Teacher
actor Bursar
actor HeadTeacher

entity Pupil {
  fields: [name: Text, guardian: Text, class_name: Text, status: Status]
}

entity FeeAccount {
  fields: [pupil: Pupil, balance: Money, status: Status]
  lifecycle: [open, settled, waived, closed]
  invariant: "balance never goes below zero"
  invariant: "account reference is unique"
  privacy: "visible to the pupil's guardian, the Bursar, and the HeadTeacher"
}

entity Receipt {
  fields: [pupil: Pupil, amount: Money, reference: Text, reference: Text, status: Status]
  lifecycle: [issued, voided]
  invariant: "reference is unique across receipts"
  privacy: "visible to the pupil's guardian and the Bursar"
}

entity AttendanceMark {
  fields: [pupil: Pupil, day: Date, mark: Text, status: Status]
  lifecycle: [recorded, corrected]
  invariant: "attendance is unique per day"
  privacy: "visible to the pupil's guardian, their Teacher, and the HeadTeacher"
}

operation CreateClassGroup {
  actor: HeadTeacher
  input: [name: Text]
  effect: "create ClassGroup with status active"
  failure: "DuplicateClass: show the existing class instead"
  offline: "queue and reconcile on reconnect"
}

operation EnrolPupil {
  actor: Bursar
  input: [name: Text, guardian: Text, class_name: Text]
  effect: "create Pupil with status enrolled"
  failure: "DuplicatePupil: show the existing record instead of enrolling twice"
  offline: "enrol on paper-thin cache and reconcile, earliest entry wins"
}

operation OpenFeeAccount {
  actor: Bursar
  input: [pupil: Pupil, balance: Money]
  effect: "create FeeAccount with status open"
  failure: "AccountExists: show the existing balance instead"
  offline: "queue and reconcile on reconnect"
}

operation PayInstalment {
  actor: Guardian
  input: [pupil: Pupil, amount: Money, reference: Text]
  effect: "charge the instalment and create Receipt with status issued"
  failure: "PaymentFailed: balance unchanged, offer retry or pay the Bursar in cash"
  offline: "record the payment intent and reconcile without double-counting"
}

operation MarkAttendance {
  actor: Teacher
  input: [pupil: Pupil, day: Date, mark: Text]
  effect: "create AttendanceMark with status recorded"
  offline: "mark offline at the classroom door, reconcile on reconnect"
}

journey PayFees {
  steps: [see_balance, PayInstalment, receipt]
}

design SchoolDesign {
  palette: "calm paper ground, ink text, one blue accent; bright and readable"
  type: "one clear grotesque for headlines, one readable sans for body; five sizes maximum"
  background: "#FAF7EF"
  ink: "#1A1D16"
  accent: "#2050A0"
  font: "Georgia, serif"
}

surface GuardianApp {
  journeys: [PayFees, MarkRegister]
  design: SchoolDesign
}

consent ShareChildData {
  actor: Guardian
  operations: [EnrolPupil]
}

workflow AbsenceAlert {
  trigger: "a pupil is marked absent three days in a row"
  steps: [FlagAbsence]
  failure: "alert undelivered: flag stays on the HeadTeacher list until seen"
}

budget ReminderBudget {
  metric: "reminder messages per term"
}

integration ReminderChannel {
  provider: "SMS gateway"
}

unknown PaymentChannel {
  blocks: [PayInstalment]
  question: "Bank transfer, card, or cash recorded by the Bursar at launch?"
  safe_default: cash_recorded_by_bursar
}
"""


def _repo_root():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def trial_cases():
    """The four starting points: three brief-derived skeletons plus
    examples/broken.whole exactly as shipped."""
    with open(os.path.join(_repo_root(), "examples", "broken.whole"),
              encoding="utf-8") as handle:
        broken = handle.read()
    return [
        {
            "name": "01-booking-deposit-skeleton",
            "brief": "benchmark/briefs/01-booking-deposit.md",
            "derivation": "Hand-authored fragment of brief 01: SlotBook "
                          "actors/entities/operations named; targets, "
                          "Booking lifecycle/invariant/privacy, BookSlot "
                          "input/failure, journey branches, design "
                          "decisions, surface design, consent "
                          "operations/limits, workflow "
                          "trigger/failure-path, integration purpose "
                          "and the unknown's question stripped; Owner "
                          "extends an undeclared Manager, PayDeposit "
                          "amount typed Text against a Money field, "
                          "surface references an undeclared OwnerDay "
                          "journey, workflow steps an undeclared "
                          "SendReminder.",
            "source": BOOKING_DEPOSIT_SKELETON,
        },
        {
            "name": "02-inventory-sales-skeleton",
            "brief": "benchmark/briefs/02-inventory-sales.md",
            "derivation": "Hand-authored fragment of brief 02: "
                          "CornerStock catalogue/sale named; Order "
                          "privacy, SellItem input/failure, journey "
                          "offline branch, workflow failure path and "
                          "budget limit stripped; duplicate actor "
                          "Cashier, Product.stock typed Text under a "
                          "never-negative invariant and a decrement, "
                          "unknown field modifier 'indexed', consent "
                          "covering undeclared RestockEverything, "
                          "surface naming undeclared actor Manager, "
                          "ink/background contrast ~1.16:1, no policy "
                          "Money for TakePayment.",
            "source": INVENTORY_SALES_SKELETON,
        },
        {
            "name": "03-school-fees-skeleton",
            "brief": "benchmark/briefs/03-school-fees-attendance.md",
            "derivation": "Hand-authored fragment of brief 03: "
                          "SchoolDesk pupils/fees/attendance named; "
                          "targets, Pupil lifecycle/invariant/privacy, "
                          "MarkAttendance failure, journey branches, "
                          "design voice/motion, consent limits, budget "
                          "limit and integration purpose stripped; "
                          "CreateClassGroup creates undeclared "
                          "ClassGroup, "
                          "Receipt declares reference twice, FeeAccount "
                          "uniqueness invariant names no declared "
                          "field, surface references undeclared "
                          "MarkRegister journey, workflow steps "
                          "undeclared FlagAbsence, no policy Money for "
                          "PayInstalment.",
            "source": SCHOOL_FEES_SKELETON,
        },
        {
            "name": "examples-broken",
            "brief": None,
            "derivation": "examples/broken.whole exactly as shipped in "
                          "the repo (deliberately fragmentary HalfShop).",
            "source": broken,
        },
    ]


# Findings the trial is designed to surface, stated with the exact
# wording a coordinator could paste into AGENTS.md / diagnostics.
# Each is grounded in a repair the scripted agent actually had to make
# (or a placeholder it had to invent) during the run below.
RECOMMENDATIONS = [
    {
        "finding": "Bundled missing-field diagnostics are the loop's "
                   "best feature: one W002/W004 naming every missing "
                   "field repairs in one round. But a fragmentary "
                   "start still needs more rounds than PROTOCOL.md's "
                   "10-round allowance if the agent fixes one "
                   "diagnostic per round (see rounds per case).",
        "recommendation": "AGENTS.md section 4.6, add: 'Independent "
                          "diagnostics on different nodes may be "
                          "repaired in the same round; re-check after "
                          "the batch. One diagnostic per round is the "
                          "fallback when repairs interact.' Or raise "
                          "the PROTOCOL repair allowance before any "
                          "model run -- decide before run 1, not after.",
    },
    {
        "finding": "Add-or-fix diagnostics (W003 undeclared actor, "
                   "W008 unknown journey/design, W012/W014 undeclared "
                   "references) give no way to choose: the scripted "
                   "agent always adds the missing node, so a typo'd "
                   "actor 'Ghost' becomes a real actor and an "
                   "undeclared journey becomes a generic stub journey "
                   "with invented branches.",
        "recommendation": "AGENTS.md section 8, add: 'Before adding a "
                          "node for an undeclared reference, check the "
                          "spelling against declared names and the "
                          "brief: a near-miss is a typo to fix, not a "
                          "node to create. A stub you create to satisfy "
                          "a reference must be filled with the real "
                          "scope in the same session, never left "
                          "generic.'",
    },
    {
        "finding": "Template repairs reach 0 errors with generic "
                   "placeholders (audit-only invariant, placeholder "
                   "consent limits, placeholder budget limit, generic "
                   "unknown question, ProviderToConfirm). The checker "
                   "cannot tell a real domain rule ('no two bookings "
                   "overlap for one practitioner') from filler, so "
                   "'checks clean' overstates completeness.",
        "recommendation": "AGENTS.md section 4.6, add: 'A repair that "
                          "inserts a placeholder (generic invariant, "
                          "invented limit, invented question) is not "
                          "done: replace it with the brief's actual "
                          "rule, or record an unknown. Never present a "
                          "placeholder-filled graph as complete.' "
                          "Consider a checker warning for invariant/"
                          "limits text containing 'placeholder'.",
    },
    {
        "finding": "W013 contrast error reports the ratio but no "
                   "target values; the scripted agent overwrote the "
                   "whole token set with known-good colours, silently "
                   "discarding the product's brand decision.",
        "recommendation": "Checker W013 repair, extend to: 'Darken ink "
                          "or lighten background until the contrast "
                          "ratio reaches at least 4.5:1 (e.g. ink "
                          "#1A1D16 on background #FAF7EF is >12:1); "
                          "keep the product's hue family -- do not "
                          "replace the palette wholesale.'",
    },
    {
        "finding": "W016 unknown type and W019 non-numeric field are "
                   "repaired by guessing the type from the field "
                   "name (amount -> Money, stock -> Quantity). The "
                   "diagnostics list the vocabulary but do not say "
                   "which type the field's role implies.",
        "recommendation": "AGENTS.md section 10, add: 'Type by role: "
                          "money amounts (price, amount, balance, "
                          "total) are Money; countable stock/quantity "
                          "is Quantity; a never-negative invariant "
                          "implies Quantity or Money. If the role is "
                          "genuinely unclear, record an unknown "
                          "instead of guessing.'",
    },
    {
        "finding": "W018 uniqueness invariant naming no field: the "
                   "scripted agent extracted the noun before 'is "
                   "unique' and added that field. When no noun can be "
                   "extracted it must rewrite the invariant, which "
                   "changes the declared rule -- the diagnostic does "
                   "not warn about that.",
        "recommendation": "Checker W018 repair, extend to: 'Name the "
                          "field, e.g. invariant: \"sku is unique\", "
                          "or mark it: sku: Text unique. If the "
                          "invariant meant a field that does not exist "
                          "yet, add the field; do not rewrite the "
                          "invariant to name a different field.'",
    },
    {
        "finding": "Warnings are correctly never chased (open "
                   "unknowns, partial workflow resilience, logic "
                   "without output, money without consent in "
                   "broken.whole), but nothing in AGENTS.md tells an "
                   "agent which warnings are acceptable to ship with "
                   "versus fix-before-build.",
        "recommendation": "AGENTS.md section 3, add: 'Warnings do not "
                          "block build, but classify each before "
                          "shipping: open unknown = ask the human; "
                          "money without consent / partial workflow "
                          "failure path = fix now; design-token and "
                          "coverage warnings = fix or explicitly "
                          "accept with the human.'",
    },
    {
        "finding": "An effect with two create clauses ('create Pupil "
                   "...; create ClassGroup ...') checks clean after "
                   "repair but simulate reports the first create as "
                   "failed ('record created with status active', "
                   "passed=False): simulator try_execute overwrites "
                   "created_rec per clause and the scenario checks "
                   "membership in the first entity's store. Found "
                   "while building this trial; reproduced in "
                   "tests/test_repair_loop.py.",
        "recommendation": "Simulator: return the record created for "
                          "the scenario's entity (or one scenario per "
                          "create clause). Until multi-create is "
                          "supported end to end, AGENTS.md section 10 "
                          "add: 'One create per operation; additional "
                          "clauses are mutations (increment/decrement/"
                          "set/append) or move/mark.'",
    },
    {
        "finding": "W000 syntax errors (other than an unclosed block) "
                   "have no mechanical repair and stop the loop "
                   "immediately; the diagnostic repair text is only "
                   "'Fix the syntax; one canonical form per "
                   "construct.'",
        "recommendation": "Parser diagnostics: include the expected "
                          "form for the specific failure, e.g. "
                          "'expected key: value inside entity "
                          "Booking; fields are snake_case, one per "
                          "line' and 'unknown construct X; valid: "
                          "...' already does this -- extend the same "
                          "specificity to every ParseError.",
    },
]


def run_trial(cases=None, max_rounds=25):
    """Run repair() over the trial cases; return the report dict."""
    cases = trial_cases() if cases is None else cases
    case_reports = []
    for case in cases:
        result = repair(case["source"], max_rounds=max_rounds)
        codes = []
        for entry in result["rounds"]:
            code = entry["diagnostic"]["code"]
            if code not in codes:
                codes.append(code)
        case_reports.append({
            "name": case["name"],
            "brief": case.get("brief"),
            "derivation": case.get("derivation"),
            "initial_errors": result["initial_errors"],
            "rounds_to_clean": len(result["rounds"]) if result["success"]
                               else None,
            "rounds_attempted": len(result["rounds"]),
            "codes_encountered": codes,
            "stuck": result["stuck"],
            "final_errors": result["final_errors"],
            "final_warnings": result["final_warnings"],
            "simulate_passed": result["simulate_passed"],
            "simulate": result["simulate"],
            "success": result["success"],
            "rounds": result["rounds"],
            "final_source": result["source"],
        })
    succeeded = [c for c in case_reports if c["success"]]
    all_codes = []
    for case in case_reports:
        for code in case["codes_encountered"]:
            if code not in all_codes:
                all_codes.append(code)
    return {
        "title": "Whole scripted repair-loop trial",
        "disclaimer": DISCLAIMER,
        "whole_version": __version__,
        "method": (
            "Deterministic scripted agent (whole/repair_loop.py): parse "
            "+ check, repair the first error diagnostic with a template "
            "derived from its code/message (one diagnostic per round; "
            "a diagnostic bundling several missing fields inserts all "
            "of them), re-check, repeat up to "
            f"{max_rounds} rounds. Field patches go through "
            "mcp_server.propose_patch, the same implementation behind "
            "whole_propose_patch. Warnings are reported, never chased. "
            "Success = 0 final errors and every simulate scenario "
            "passes. Starting points are hand-authored skeletons "
            "derived from benchmark briefs 01-03 plus "
            "examples/broken.whole; they are not model output."
        ),
        "max_rounds": max_rounds,
        "cases": case_reports,
        "aggregate": {
            "cases": len(case_reports),
            "succeeded": len(succeeded),
            "stuck": sum(1 for c in case_reports if c["stuck"]),
            "initial_errors_total": sum(c["initial_errors"]
                                        for c in case_reports),
            "rounds_total": sum(c["rounds_attempted"]
                                for c in case_reports),
            "rounds_min": min((c["rounds_attempted"]
                               for c in case_reports), default=None),
            "rounds_max": max((c["rounds_attempted"]
                               for c in case_reports), default=None),
            "codes_encountered": sorted(all_codes),
            "final_warnings_total": sum(len(c["final_warnings"])
                                        for c in case_reports),
        },
        "recommendations": RECOMMENDATIONS,
    }


def render_markdown(report):
    agg = report["aggregate"]
    lines = [
        "# Whole scripted repair-loop trial",
        "",
        f"> **{report['disclaimer']}**",
        "",
        f"Whole version: {report['whole_version']} · "
        f"max rounds per case: {report['max_rounds']}",
        "",
        "## Method",
        "",
        report["method"],
        "",
        "## Aggregate",
        "",
        f"- Cases: {agg['cases']} · succeeded (0 errors + simulate "
        f"passes): {agg['succeeded']} · stuck: {agg['stuck']}",
        f"- Initial errors total: {agg['initial_errors_total']} · "
        f"repair rounds total: {agg['rounds_total']} "
        f"(min {agg['rounds_min']}, max {agg['rounds_max']} per case)",
        f"- Diagnostic codes encountered: "
        f"{', '.join(agg['codes_encountered'])}",
        f"- Final warnings left standing (reported, not chased): "
        f"{agg['final_warnings_total']}",
        "",
        "## Per case",
        "",
        "| Case | Initial errors | Rounds | Final errors | Simulate | "
        "Warnings left | Stuck |",
        "|---|---:|---:|---:|---|---:|---|",
    ]
    for case in report["cases"]:
        sim = f"{case['simulate']['passed']}/{case['simulate']['total']}"
        stuck = "yes" if case["stuck"] else "no"
        lines.append(
            f"| {case['name']} | {case['initial_errors']} | "
            f"{case['rounds_attempted']} | {case['final_errors']} | "
            f"{sim} | {len(case['final_warnings'])} | {stuck} |")
    for case in report["cases"]:
        lines += [
            "",
            f"### {case['name']}",
            "",
            f"Brief: {case['brief'] or '(none)'}",
            "",
            f"Derivation: {case['derivation']}",
            "",
            f"Codes encountered (in repair order): "
            f"{', '.join(case['codes_encountered']) or '(none)'}",
            "",
        ]
        if case["stuck"]:
            diag = case["stuck"]["diagnostic"]
            lines += [
                f"**Stuck** at round {case['stuck']['round']}: "
                f"{diag['code']} {diag.get('node')}: {diag['message']} "
                f"-- {case['stuck']['reason']}",
                "",
            ]
        if case["final_warnings"]:
            lines.append("Warnings left standing:")
            lines.append("")
            for warning in case["final_warnings"]:
                lines.append(f"- {warning['code']} {warning.get('node')}: "
                             f"{warning['message']}")
            lines.append("")
        lines += [
            "| Round | Errors before | First diagnostic | Repair applied |",
            "|---:|---:|---|---|",
        ]
        for entry in case["rounds"]:
            diag = entry["diagnostic"]
            action = (entry["action"] or "").replace("|", "\\|")
            lines.append(
                f"| {entry['round']} | {entry['errors']} | "
                f"{diag['code']} {diag.get('node') or ''}: "
                f"{diag['message']} | {action} |")
    lines += [
        "",
        "## What this does and does not prove",
        "",
        "- It proves the diagnostics are mechanically actionable: a "
        "deterministic template agent with no understanding reached "
        "0 errors and a passing simulation from fragmentary starts, "
        "using only each diagnostic's code/message/repair.",
        "- It does NOT prove a small model can do this (no model was "
        "run), does NOT test the headline claim, and does NOT prove "
        "the repaired products are correct: template repairs insert "
        "generic placeholders, so domain rules omitted from a "
        "skeleton (overlap, consent caps, real questions) are filled "
        "with filler the checker accepts. Clean is structural, not "
        "semantic.",
        "- One repair can clear several diagnostics when they share "
        "a root cause: in the inventory case, retyping Product.stock "
        "from Text to Quantity cleared the final 4 errors at once "
        "(one W019 plus three W017s), so 15 initial errors took 12 "
        "rounds.",
        "- Rounds per case exceed PROTOCOL.md's 10-round model "
        "allowance for the most fragmentary starts when repairing "
        "one diagnostic per round; see recommendations.",
        "",
        "## Recommended AGENTS.md / diagnostic improvements",
        "",
    ]
    for i, rec in enumerate(report["recommendations"], 1):
        lines += [f"{i}. **Finding:** {rec['finding']}",
                  f"   **Recommendation:** {rec['recommendation']}", ""]
    lines += [
        "## Reproduce",
        "",
        "```bash",
        "cd whole-lang",
        "python3 -m whole.repair_loop   # rewrites benchmark/REPAIR-TRIAL.{json,md}",
        "python3 -m unittest tests.test_repair_loop -v",
        "```",
        "",
    ]
    return "\n".join(lines)


def write_report(out_dir=None, max_rounds=25):
    """Run the trial and write REPAIR-TRIAL.json + .md. Returns
    (report, json_path, md_path)."""
    if out_dir is None:
        out_dir = os.path.join(_repo_root(), "benchmark")
    report = run_trial(max_rounds=max_rounds)
    os.makedirs(out_dir, exist_ok=True)
    json_path = os.path.join(out_dir, "REPAIR-TRIAL.json")
    md_path = os.path.join(out_dir, "REPAIR-TRIAL.md")
    with open(json_path, "w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2)
        handle.write("\n")
    with open(md_path, "w", encoding="utf-8") as handle:
        handle.write(render_markdown(report))
    return report, json_path, md_path


def main(argv=None):
    argv = list(argv or [])
    out_dir = None
    if "--out-dir" in argv:
        out_dir = argv[argv.index("--out-dir") + 1]
    report, json_path, md_path = write_report(out_dir)
    agg = report["aggregate"]
    print(DISCLAIMER)
    for case in report["cases"]:
        print(f"{case['name']}: {case['initial_errors']} initial "
              f"errors -> {case['final_errors']} final in "
              f"{case['rounds_attempted']} rounds; simulate "
              f"{case['simulate']['passed']}/{case['simulate']['total']}; "
              f"success={case['success']}")
    print(f"aggregate: {agg['succeeded']}/{agg['cases']} succeeded, "
          f"{agg['rounds_total']} rounds, codes "
          f"{', '.join(agg['codes_encountered'])}")
    print(f"wrote {json_path} and {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
