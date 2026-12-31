"""Parser for the .whole text projection.

Canonical form, tiny construct set, one way to write each thing — so a
small model can author it and constrained generation can enforce it.

Grammar (v0.1):
    program    := block*
    block      := KIND NAME ("extends" NAME)? ("{" field* "}")?
    field      := KEY ":" value
    value      := STRING | "[" item ("," item)* "]" | WORD
    KIND       := product | actor | entity | operation | journey |
                  surface | design | policy | workflow | integration |
                  consent | budget | unknown | logic
Comments start with # or //.

Typed fields (v0.3, backward compatible): entity ``fields:`` and
operation ``input:`` items may carry a type and modifiers --
``fields: [sku: Text unique, price: Money, stock: Quantity,
slot: TimeRange, status: Status]``. The stored list stays plain field
names (existing consumers unchanged); types/modifiers are recorded on
the node as ``field_types``/``field_modifiers`` (or ``input_*``). See
whole/typed.py for the vocabulary and effect grammar.
"""
import re

from .typed import parse_field_spec

KINDS = {
    "product", "actor", "entity", "operation", "journey", "surface",
    "design", "policy", "workflow", "integration", "consent", "budget",
    "unknown", "logic", "view", "algorithm",
    "notification", "subscription", "clock", "adapt",
}

BLOCK_RE = re.compile(
    r"^(\w+)\s+([A-Za-z_][\w]*)(?:\s+extends\s+([A-Za-z_][\w]*))?\s*(\{)?\s*$"
)
FIELD_RE = re.compile(r"^([a-z_][\w]*)\s*:\s*(.+)$")


class ParseError(Exception):
    def __init__(self, line, message):
        self.line = line
        self.message = message
        super().__init__(f"line {line}: {message}")

    def diagnostic(self):
        return {
            "code": "W000", "severity": "error", "node": None,
            "line": self.line, "message": self.message,
            "impact": ["program does not parse"],
            "repair": "Fix the syntax; one canonical form per construct.",
        }


def _split_top(inner):
    """Split on commas not nested in []/<> (Enum[a, b] stays one item)."""
    parts, depth, cur = [], 0, ""
    for ch in inner:
        if ch in "[<":
            depth += 1
        elif ch in "]>":
            depth = max(0, depth - 1)
        if ch == "," and depth == 0:
            parts.append(cur); cur = ""
        else:
            cur += ch
    parts.append(cur)
    return parts


def _value(raw):
    raw = raw.strip()
    if raw.startswith("[") and raw.endswith("]"):
        inner = raw[1:-1].strip()
        if not inner:
            return []
        return [i.strip().strip('"') for i in _split_top(inner) if i.strip()]
    if raw.startswith('"') and raw.endswith('"') and len(raw) >= 2:
        return raw[1:-1]
    return raw


def parse(source: str) -> dict:
    """Parse .whole source into the canonical graph (dict)."""
    nodes = []
    current = None
    for lineno, raw_line in enumerate(source.splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith("//"):
            continue
        if current is not None:
            if line == "}":
                nodes.append(current)
                current = None
                continue
            m = FIELD_RE.match(line)
            if not m:
                raise ParseError(lineno, f"expected 'key: value' inside "
                                         f"{current['kind']} {current['name']}, got: {line!r}")
            key, val = m.group(1), _value(m.group(2))
            if key in ("fields", "input", "inputs"):
                # typed items: keep names in the list, types on the node
                items = val if isinstance(val, list) else [val]
                names = []
                prefix = "field" if key == "fields" else "input"
                for item in items:
                    fname, ftype, fmods = parse_field_spec(item)
                    names.append(fname)
                    if ftype:
                        current.setdefault(prefix + "_types", {})[fname] = ftype
                    if fmods:
                        current.setdefault(prefix + "_modifiers", {})[fname] = fmods
                val = names
            if key in current["fields"]:
                # repeated keys (e.g. invariant) collect into a list
                prev = current["fields"][key]
                current["fields"][key] = prev + [val] if isinstance(prev, list) else [prev, val]
            else:
                current["fields"][key] = val
            continue
        m = BLOCK_RE.match(line)
        if not m:
            raise ParseError(lineno, f"expected a block like 'entity Booking {{', got: {line!r}")
        kind, name, extends, brace = m.groups()
        if kind not in KINDS:
            raise ParseError(lineno, f"unknown construct {kind!r}; valid: {sorted(KINDS)}")
        node = {
            "id": f"{kind}:{name}", "kind": kind, "name": name,
            "extends": extends, "fields": {}, "line": lineno,
        }
        if brace:
            current = node
        else:
            nodes.append(node)
    if current is not None:
        raise ParseError(current["line"], f"unclosed block {current['kind']} {current['name']}")
    return {"version": "0.1", "nodes": nodes}


def by_kind(graph, kind):
    return [n for n in graph["nodes"] if n["kind"] == kind]


def by_name(graph, name):
    for n in graph["nodes"]:
        if n["name"] == name:
            return n
    return None
