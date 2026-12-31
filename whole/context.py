"""Agent context slices: never load the whole product to edit one node.

Whole is built for agents with small context windows. A product graph can
grow without bound, but what an agent must hold to do one job must not:

  whole context <file.whole>                 compact map of every node
  whole context <file.whole> --node Join     that node + direct dependencies
  whole context <file.whole> --node Join --budget 2000
  whole context <file.whole> --json          same, machine-readable

The map is one line per node (kind + name) plus counts and checker
status, so even a 106-node product maps in a few thousand characters.
A node slice is the node in canonical Whole form plus only the nodes it
directly references (actor, entities, design, ...) and the governance
nodes that point at it (consent, policy, unknown). Nothing else.

--budget caps the emitted characters. Overflow is never silent: dropped
dependencies are named, with the exact command that fetches each one.
"""
import json
import re

from .checker import check, errors

# Governance nodes that reference the node they govern. An agent editing
# an operation must see the consent that gates it even though the
# operation itself never names the consent.
_REVERSE_KINDS = {"consent", "policy", "unknown"}

# When a budget forces drops, keep the most load-bearing kinds longest.
_KEEP_PRIORITY = {
    "actor": 0, "entity": 1, "consent": 2, "policy": 3, "design": 4,
    "product": 5, "operation": 6, "journey": 7, "surface": 8,
}


def _referenced_names(node, names):
    """Node names this node's fields mention (exact values, list items,
    or whole words inside prose fields like effect/invariant)."""
    found = []
    if node.get("extends") in names:
        found.append(node["extends"])

    def scan(value):
        if isinstance(value, list):
            for item in value:
                scan(item)
        elif isinstance(value, str):
            if value in names:
                if value not in found:
                    found.append(value)
            else:
                for word in re.findall(r"[A-Za-z_][\w]*", value):
                    if word in names and word not in found:
                        found.append(word)

    for value in node["fields"].values():
        scan(value)
    return [n for n in found if n != node["name"]]


def dependencies(graph, node):
    """Direct dependencies of one node: what it references, plus the
    consent/policy/unknown nodes that reference it. Graph order kept."""
    by_name = {}
    for n in graph["nodes"]:
        by_name.setdefault(n["name"], n)
    wanted = set(_referenced_names(node, set(by_name)))
    for other in graph["nodes"]:
        if other["kind"] in _REVERSE_KINDS and other["name"] != node["name"]:
            if node["name"] in _referenced_names(other, {node["name"]}):
                wanted.add(other["name"])
    return [n for n in graph["nodes"]
            if n["name"] in wanted and n["name"] != node["name"]]


def _source_block(source, node):
    """The node's original canonical block, extracted by line number."""
    if not source:
        return None
    lines = source.splitlines()
    start = node.get("line", 0) - 1
    if start < 0 or start >= len(lines):
        return None
    head = lines[start].strip()
    if not head.startswith(f"{node['kind']} {node['name']}"):
        return None  # source and graph disagree (e.g. registry expansion)
    if "{" not in head:
        return head
    block = [lines[start].rstrip()]
    for line in lines[start + 1:]:
        block.append(line.rstrip())
        if line.strip() == "}":
            return "\n".join(block)
    return None


def render_node(node, source=None):
    """One node in canonical Whole form."""
    block = _source_block(source, node)
    if block:
        return block
    head = f"{node['kind']} {node['name']}"
    if node.get("extends"):
        head += f" extends {node['extends']}"
    if not node["fields"]:
        return head
    lines = [head + " {"]
    for key, value in node["fields"].items():
        values = value if isinstance(value, list) and value and \
            all(isinstance(v, str) and " " in v for v in value) else [value]
        for item in values:
            if isinstance(item, list):
                rendered = "[" + ", ".join(str(i) for i in item) + "]"
            elif isinstance(item, str) and (
                    " " in item or not re.fullmatch(r"[\w./-]+", item)):
                rendered = '"' + item.replace('"', "'") + '"'
            else:
                rendered = str(item)
            lines.append(f"  {key}: {rendered}")
    lines.append("}")
    return "\n".join(lines)


def _product_name(graph):
    for n in graph["nodes"]:
        if n["kind"] == "product":
            return n["name"]
    return "(unnamed product)"


def _status(graph):
    diags = check(graph)
    errs = errors(diags)
    return {"errors": len(errs), "warnings": len(diags) - len(errs)}


def _counts(graph):
    counts = {}
    for n in graph["nodes"]:
        counts[n["kind"]] = counts.get(n["kind"], 0) + 1
    return counts


def context_map(graph, source=None, budget=None, file_label="<file.whole>"):
    """Compact map: counts, checker status, one line per node."""
    counts = _counts(graph)
    status = _status(graph)
    header = [
        f"product {_product_name(graph)}: {len(graph['nodes'])} nodes, "
        f"checker {status['errors']} error(s), "
        f"{status['warnings']} warning(s)",
        "counts: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())),
        f"fetch one node: whole context {file_label} --node <Name>",
    ]
    node_lines = [f"{n['kind']} {n['name']}" for n in graph["nodes"]]
    omitted = []
    if budget is not None:
        kept = []
        size = len("\n".join(header)) + 1
        for line in node_lines:
            if size + len(line) + 1 <= budget:
                kept.append(line)
                size += len(line) + 1
            else:
                omitted.append(line)
        if omitted:
            def make_note():
                return (f"omitted {len(omitted)} node(s) over budget "
                        f"{budget}: " + ", ".join(omitted) +
                        f" | fetch: whole context {file_label} "
                        f"--node <Name>")
            note = make_note()
            # The omission note itself must fit; shrink the kept list
            # until it does, naming every node we drop to make room.
            while kept and len("\n".join(header + kept + [note])) > budget:
                omitted.insert(0, kept.pop())
                note = make_note()
            if len("\n".join(header + kept + [note])) > budget:
                # Budget too small to name every omission: name as many
                # as fit and state the exact remainder, never silently.
                room = budget - len("\n".join(header + kept)) - 120
                named, used = [], 0
                for line in omitted:
                    if used + len(line) + 2 > room:
                        break
                    named.append(line); used += len(line) + 2
                note = (f"omitted {len(omitted)} node(s) over budget "
                        f"{budget}: " + ", ".join(named) +
                        f", +{len(omitted) - len(named)} more"
                        f" | fetch: whole context {file_label} "
                        f"--node <Name>")
            node_lines = kept + [note]
    return "\n".join(header + node_lines) + "\n"


def context_slice(graph, name, source=None, budget=None,
                  file_label="<file.whole>"):
    """One node plus its direct dependencies, canonical Whole form."""
    node = next((n for n in graph["nodes"] if n["name"] == name), None)
    if node is None:
        known = ", ".join(n["name"] for n in graph["nodes"])
        raise KeyError(f"no node named {name!r}; known nodes: {known}")
    deps = dependencies(graph, node)
    # Keep load-bearing kinds first when a budget forces drops.
    deps.sort(key=lambda n: (_KEEP_PRIORITY.get(n["kind"], 9),
                             graph["nodes"].index(n)))
    blocks = [(node, render_node(node, source))]
    blocks += [(d, render_node(d, source)) for d in deps]
    omitted = []
    if budget is not None:
        while len(blocks) > 1 and \
                len("\n\n".join(b for _, b in blocks)) + 1 > budget:
            omitted.insert(0, blocks.pop()[0])
        if omitted:
            def make_note():
                names = ", ".join(f"{d['kind']} {d['name']}"
                                  for d in omitted)
                return (f"# omitted over budget {budget}: {names}\n"
                        f"# fetch each: whole context {file_label} "
                        f"--node <Name>")
            note = make_note()
            while len(blocks) > 1 and \
                    len("\n\n".join([b for _, b in blocks] + [note])) + 1 \
                    > budget:
                omitted.insert(0, blocks.pop()[0])
                note = make_note()
            blocks.append((None, note))
    return "\n\n".join(b for _, b in blocks) + "\n"


def context_json(graph, name=None, source=None, budget=None,
                 file_label="<file.whole>"):
    """Machine-readable map or slice. Budget caps serialized chars."""
    if name is None:
        payload = {
            "product": _product_name(graph),
            "node_count": len(graph["nodes"]),
            "counts": _counts(graph),
            "checker": _status(graph),
            "nodes": [{"kind": n["kind"], "name": n["name"]}
                      for n in graph["nodes"]],
            "omitted": [],
            "fetch_node": f"whole context {file_label} --node <Name>",
        }
        if budget is not None:
            while payload["nodes"] and \
                    len(json.dumps(payload, separators=(",", ":"))) > budget:
                dropped = payload["nodes"].pop()
                payload["omitted"].insert(0, {
                    **dropped,
                    "fetch": f"whole context {file_label} "
                             f"--node {dropped['name']}"})
        return json.dumps(payload, separators=(",", ":")) + "\n"

    node = next((n for n in graph["nodes"] if n["name"] == name), None)
    if node is None:
        known = ", ".join(n["name"] for n in graph["nodes"])
        raise KeyError(f"no node named {name!r}; known nodes: {known}")
    deps = dependencies(graph, node)
    deps.sort(key=lambda n: (_KEEP_PRIORITY.get(n["kind"], 9),
                             graph["nodes"].index(n)))
    payload = {
        "product": _product_name(graph),
        "checker": _status(graph),
        "node": {"kind": node["kind"], "name": node["name"],
                 "source": render_node(node, source)},
        "dependencies": [{"kind": d["kind"], "name": d["name"],
                          "source": render_node(d, source)} for d in deps],
        "omitted": [],
    }
    if budget is not None:
        while payload["dependencies"] and \
                len(json.dumps(payload, separators=(",", ":"))) > budget:
            dropped = payload["dependencies"].pop()
            payload["omitted"].insert(0, {
                "kind": dropped["kind"], "name": dropped["name"],
                "fetch": f"whole context {file_label} "
                         f"--node {dropped['name']}"})
    return json.dumps(payload, separators=(",", ":")) + "\n"
