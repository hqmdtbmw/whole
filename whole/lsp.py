"""Whole language server (``whole lsp``): LSP over stdio.

Zero dependencies, Python stdlib only. Transport is the standard LSP
base protocol: JSON-RPC 2.0 messages framed with ``Content-Length``
headers over stdin/stdout (binary). Run it with either of:

    python3 -m whole.lsp
    whole lsp            (once the CLI wires this module in)

What it provides, all derived from the same parser/checker the CLI
uses, so editor feedback can never drift from ``whole check``:

- ``textDocument/publishDiagnostics`` on open/change/save: checker
  diagnostics (W000-W019) with ranges on the offending node's header,
  severity mapped error->1 / warning->2, the repair in the message,
  and the structured ``{code, node, impact, repair}`` in ``data``;
- hover: construct docs on kind keywords, field docs on keys, and a
  summary of the declared node on names and references;
- completion: construct kinds at top level, field keys inside a block
  (required fields marked, already-present keys omitted except
  repeatable ``invariant``), declared names where a reference belongs
  (``actor:``, ``journeys:``, ``steps:``, ``extends``, effect targets,
  ``blocks:``...), type names and modifiers inside typed
  ``fields:``/``input:`` lists, and target names in ``targets:``;
- definition: a reference (actor, journey, design, operation step,
  extends parent, effect entity, typed-field reference) jumps to its
  declaration header;
- formatting: the canonical formatter (whole.formatter) as a
  whole-document edit; unparseable source yields no edits;
- document symbols: one symbol per block, fields as children;
- workspace symbols: blocks across open documents and ``.whole``
  files under the workspace roots, plus registry-provided nodes;
- rename (with prepareRename): a host-declared node and every
  reference to it in the file, as one WorkspaceEdit; invalid,
  duplicate, ambiguous and registry-provided names are refused;
- code actions (quickfix): mechanically safe checker repairs as
  WorkspaceEdits -- add missing required keys with explicit
  placeholders, create a missing referenced block skeleton, add a
  missing ``policy Money`` / product / consent / budget skeleton, or
  declare nodes a ``use``d module requires.

Sync is full-document (``TextDocumentSyncKind.Full``); incremental
range changes are also applied correctly if a client sends them.
Positions are UTF-16 code units, per the LSP default.

``use <capability>`` lines are expanded through the local registry
(``whole.registry.expand_use``, verification gate included), so
diagnostics, hover, definition and completion see the same graph
``whole check`` sees. Registry discovery mirrors the CLI: an explicit
``--registry`` / ``initializationOptions.registryDir`` /
``WHOLE_REGISTRY`` first, then ``registry/`` beside the file, then
``../registry`` beside the file, then ``registry/`` under each
workspace root, then ``./registry``. Diagnostics on registry-provided
nodes are mapped onto the ``use`` line that pulled the module in,
with ``relatedInformation`` pointing at the fragment declaration;
definition of a module-provided name jumps into the registry
``fragment.whole`` when that file is resolvable (a single-file
``.capability.json`` bundle has no fragment file, so definition
falls back to the ``use`` line). A failed expansion (missing,
tampered, colliding or unsatisfied module) publishes the registry
diagnostic on the ``use`` line instead of checker diagnostics on a
graph that does not exist.

The pure functions ``diagnostics_for`` / ``hover`` / ``completions`` /
``definition`` / ``document_symbols`` / ``workspace_symbols`` /
``prepare_rename`` / ``rename`` / ``code_actions`` take source text
(and a position where relevant) and return LSP-shaped dicts, so they
are unit-testable without stdio. ``LanguageServer.handle_message(msg)``
returns the list of outgoing messages (responses and notifications)
for one incoming message.
"""
import argparse
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

from . import __version__
from .checker import check
from .formatter import FIELD_ORDER, format_source
from .parser import KINDS, ParseError, parse
from .typed import MODIFIERS, TYPES

SERVER_NAME = "whole-lsp"

# Required fields per construct, mirroring whole.checker (W001-W015).
REQUIRED_FIELDS = {
    "product": ["outcome", "targets"],
    "actor": [],
    "entity": ["fields", "lifecycle", "invariant", "privacy"],
    "operation": ["actor", "input", "effect", "failure"],
    "journey": ["steps", "empty", "error", "offline"],
    "surface": ["journeys", "design"],
    "design": ["palette", "type", "voice", "motion"],
    "policy": [],
    "workflow": ["trigger", "steps"],
    "integration": ["provider", "operations"],
    "consent": ["actor", "operations", "limits"],
    "budget": ["metric", "limit"],
    "unknown": ["blocks", "question"],
    "logic": [],
}

KIND_DOCS = {
    "product": "The whole scope: outcome, non-goals and targets. "
               "Declared first; everything else serves it.",
    "actor": "A role that acts in the product. Operations name their "
             "actor; permissions are generated from actors. "
             "`extends` inherits another actor's permissions.",
    "entity": "Data the product owns: typed fields, lifecycle states, "
              "an invariant that must never break, and who may see it.",
    "operation": "One thing an actor can do: input, effect, and the "
                 "failure branch. Every operation is also an API "
                 "endpoint and an agent tool.",
    "journey": "A path a user walks: steps plus the empty, error and "
               "offline branches. Never a dead end.",
    "surface": "Where journeys are experienced, wired to a design. "
               "References journeys and a design by name.",
    "design": "Explicit design decisions: palette, type, voice, "
              "motion. Defaults do not compile.",
    "policy": "A governing rule, e.g. policy Money for audited, "
              "idempotent payments. Money operations require one.",
    "workflow": "A multi-step process: trigger, steps, and the "
                "failure / retry / compensation path.",
    "integration": "An external provider the product talks to, what "
                   "for, and what happens when it fails.",
    "consent": "Declared, revocable consent: who agreed, to which "
               "operations, within which limits.",
    "budget": "A measurable limit (metric + number) checked in CI "
              "and enforced in runtime telemetry.",
    "unknown": "An explicit hole in the scope: what it blocks and the "
               "exact question to ask the human. Never guess instead.",
    "logic": "A declared rule with input and output, testable in "
             "isolation.",
    "view": "A declared query over one entity: filter, group, "
            "aggregate, sort. Generates UI, API and MCP read tool.",
    "algorithm": "A capability with a contract: typed input/output "
                 "and terms the output must satisfy (e.g. swiss).",
    "notification": "A declared message: channel, template, consent, "
                    "triggering operation. Delivery re-checks consent.",
    "subscription": "A realtime channel over entity events, served "
                    "as SSE and consumed by generated apps.",
    "clock": "A declared timer: duration, increment, expiry operation.",
}

KEY_DOCS = {
    "outcome": "The user-visible result, one sentence.",
    "non_goals": "What the product deliberately is not. Stops scope creep.",
    "targets": "Where the graph lowers: web, ios, android, windows, "
               "server, agent_mcp.",
    "fields": "Typed fields: [sku: Text unique, price: Money, "
              "slot: TimeRange, status: Status].",
    "lifecycle": "Every state, in order: [requested, confirmed, "
                 "completed, cancelled].",
    "invariant": "A rule that must never break, stated testably. "
                 "Repeat the key for several invariants.",
    "privacy": "Who can see this entity's records.",
    "actor": "The declared actor who performs this / grants this.",
    "actors": "Declared actors this surface serves.",
    "input": "Typed inputs: [product: Product, quantity: Quantity].",
    "inputs": "Typed inputs (alias of input).",
    "requires": "Precondition that must hold before the effect runs.",
    "effect": "What changes: create/move/mark/cancel, or "
              "increment/decrement/set/append Entity.field; "
              "clauses separated by ';' are atomic.",
    "failure": "The named failure and what the user is offered instead. "
               "Never a dead end.",
    "offline": "What happens with no network: queue, read-only cache, "
               "or an honest refusal with a next step.",
    "steps": "Ordered steps; PascalCase steps are operations, "
             "lowercase steps are UI/process steps.",
    "empty": "What the user sees and does next when there is nothing yet.",
    "error": "What the user sees and does next when something fails.",
    "journeys": "Declared journeys this surface offers.",
    "design": "The declared design this surface renders with.",
    "palette": "Ground, ink, one accent, and the light. Decided, "
               "never a default gradient.",
    "type": "Headline face, body face, size discipline.",
    "voice": "How copy speaks; empty/error/offline copy follows it.",
    "motion": "How things move; confirmation lands with weight.",
    "background": "Background colour token (hex) the generator uses.",
    "ink": "Text colour token (hex); contrast vs background is checked.",
    "accent": "The one accent colour token (hex).",
    "font": "Font stack token the generator uses.",
    "rule": "The governing rule, stated so it can be audited.",
    "trigger": "What starts the workflow.",
    "cadence": "When the workflow runs (a time trigger).",
    "schedule": "When the workflow runs (a time trigger).",
    "retry": "How a failed step is retried.",
    "compensation": "How a failed workflow undoes or repairs its steps.",
    "provider": "The external system this integration talks to.",
    "operations": "Declared operations this covers.",
    "purpose": "Why this integration exists.",
    "limits": "Consent limits: amount/scope and revocation terms.",
    "revocable": "How consent is revoked, and that revocation is audited.",
    "metric": "What is measured, e.g. \"cold start\" or \"install size\".",
    "limit": "The budget limit, with a number and unit: \"1500ms\".",
    "currency": "Currency the limit is denominated in.",
    "blocks": "Operations (or nodes) this unknown blocks.",
    "question": "The exact question to ask the human.",
    "safe_default": "What to proceed on until the question is answered.",
    "output": "What the logic produces.",
    "scope": "Operations this consent covers.",
}

# Keys offered in completion per construct (canonical names only, not
# every checker alias). Falls back to the formatter's field order.
COMPLETION_KEYS = {
    "product": ["outcome", "non_goals", "targets"],
    "actor": [],
    "entity": ["fields", "lifecycle", "invariant", "privacy"],
    "operation": ["actor", "input", "requires", "effect", "failure",
                  "offline"],
    "journey": ["steps", "empty", "error", "offline"],
    "surface": ["journeys", "design", "actors"],
    "design": ["palette", "type", "voice", "motion", "background",
               "ink", "accent", "font"],
    "policy": ["rule"],
    "workflow": ["trigger", "cadence", "steps", "failure", "retry",
                 "compensation"],
    "integration": ["provider", "operations", "purpose", "failure"],
    "consent": ["actor", "operations", "limits", "revocable"],
    "budget": ["metric", "limit", "currency"],
    "unknown": ["blocks", "question", "safe_default"],
    "logic": ["input", "output", "rule"],
}

# (construct, key) -> construct kind(s) the value references.
REFERENCE_KEYS = {
    ("operation", "actor"): ("actor",),
    ("surface", "journeys"): ("journey",),
    ("surface", "design"): ("design",),
    ("surface", "actors"): ("actor",),
    ("surface", "actor"): ("actor",),
    ("journey", "steps"): ("operation",),
    ("workflow", "steps"): ("operation",),
    ("workflow", "flow"): ("operation",),
    ("consent", "actor"): ("actor",),
    ("consent", "actors"): ("actor",),
    ("consent", "operations"): ("operation",),
    ("consent", "operation"): ("operation",),
    ("consent", "scope"): ("operation",),
    ("integration", "operations"): ("operation",),
    ("integration", "operation"): ("operation",),
    ("unknown", "blocks"): None,  # any declared node
}

TARGETS = ["web", "ios", "android", "windows", "server", "agent_mcp"]
TYPE_NAMES = sorted(TYPES)
MODIFIER_NAMES = sorted(MODIFIERS)
REPEATABLE_KEYS = {"invariant"}

_HEADER_RE = re.compile(
    r"^(\s*)(\w+)\s+([A-Za-z_][\w]*)(?:\s+(extends)\s+([A-Za-z_][\w]*))?"
    r"\s*(\{)?\s*$")
_FIELD_RE = re.compile(r"^(\s*)([a-z_][\w]*)\s*:\s*(.*)$")
_USE_RE = re.compile(r"^\s*use\s+([A-Za-z_][\w-]*(?:@[\w.\-]+)?)\s*$")
_WORD_RE = re.compile(r"[A-Za-z_][\w]*")
_EFFECT_VERB_RE = re.compile(
    r"\b(create|move|mark|cancel|increment|decrement|set|append)\s+"
    r"(?:a\s+|an\s+|the\s+|new\s+)?([A-Za-z_][\w]*)?$")
# Any top-level `use ...` line, valid or not: expansion (and its R008
# refusal for malformed lines) is the registry's job, not the parser's.
_USE_LINE_RE = re.compile(r"^\s*use\b\s*(.*)$")
_USE_NAME_RE = re.compile(r"^\s*use\s+([a-z][a-z0-9-]*)"
                          r"(?:@(\d+\.\d+\.\d+))?\s*(?:#.*|//.*)?$")
_NODE_NAME_RE = re.compile(r"^[A-Z][A-Za-z0-9_]*$")
# Effect clauses naming their entity: `create Booking ...`,
# `decrement Product.stock by quantity`.
_EFFECT_TARGET_RE = re.compile(
    r"\b(?i:create|creates|move|moves|moved|mark|marks|cancel|cancels|"
    r"increment|decrement|set|append)\s+"
    r"(?:(?i:a|an|the|new)\s+)?([A-Za-z_][\w]*)")


# --------------------------------------------------------------------------
# Positions (LSP characters are UTF-16 code units)
# --------------------------------------------------------------------------

def _utf16_len(text):
    return len(text.encode("utf-16-le")) // 2


def _index_to_col(line, index):
    return _utf16_len(line[:index])


def _col_to_index(line, col):
    units = 0
    for i, ch in enumerate(line):
        if units >= col:
            return i
        units += 2 if ord(ch) > 0xFFFF else 1
    return len(line)


def _range(line_no, line, start_index, end_index):
    return {
        "start": {"line": line_no,
                  "character": _index_to_col(line, start_index)},
        "end": {"line": line_no,
                "character": _index_to_col(line, end_index)},
    }


def _position_in(source, position):
    """(lines, line_no, line_text, index) for an LSP position, clamped."""
    lines = source.splitlines()
    line_no = max(0, min(int(position.get("line", 0)), max(len(lines) - 1, 0)))
    line = lines[line_no] if lines else ""
    index = _col_to_index(line, max(0, int(position.get("character", 0))))
    return lines, line_no, line, index


def _word_at(line, index):
    """(word, start, end) for the identifier at index, or (None, i, i)."""
    for m in _WORD_RE.finditer(line):
        if m.start() <= index <= m.end():
            return m.group(0), m.start(), m.end()
    return None, index, index


# --------------------------------------------------------------------------
# Tolerant scan (works mid-edit, when the source may not parse)
# --------------------------------------------------------------------------

def scan_blocks(source):
    """Declared blocks with header/field spans, without validating."""
    blocks = []
    current = None
    for line_no, raw in enumerate(source.splitlines()):
        stripped = raw.strip()
        if current is not None:
            if stripped == "}":
                current["end_line"] = line_no
                blocks.append(current)
                current = None
                continue
            m = _FIELD_RE.match(raw)
            if m and not stripped.startswith(("#", "//")):
                current["fields"].append({
                    "key": m.group(2), "line": line_no,
                    "key_span": (m.start(2), m.end(2)),
                    "value_start": m.start(3),
                })
            continue
        if not stripped or stripped.startswith(("#", "//")):
            continue
        m = _HEADER_RE.match(raw)
        if m and m.group(2) in KINDS:
            block = {
                "kind": m.group(2), "name": m.group(3),
                "extends": m.group(5),
                "header_line": line_no, "end_line": line_no,
                "kind_span": (m.start(2), m.end(2)),
                "name_span": (m.start(3), m.end(3)),
                "extends_span": ((m.start(5), m.end(5))
                                 if m.group(5) else None),
                "fields": [],
            }
            if m.group(6):
                current = block
            else:
                blocks.append(block)
    if current is not None:  # unclosed block still counts as declared
        current["end_line"] = max(len(source.splitlines()) - 1,
                                  current["header_line"])
        blocks.append(current)
    return blocks


def _enclosing_block(blocks, line_no):
    for block in blocks:
        if block["header_line"] < line_no <= block["end_line"]:
            return block
    return None


def _neutralise_use(source):
    return "\n".join(
        "# use" if _USE_RE.match(line) else line
        for line in source.splitlines())


def _parse(source):
    """(graph_or_None, parse_error_or_None); `use` lines are not errors."""
    try:
        return parse(_neutralise_use(source)), None
    except ParseError as e:
        return None, e


# --------------------------------------------------------------------------
# Registry expansion (`use` lines)
# --------------------------------------------------------------------------

def _path_to_uri(path):
    return "file://" + quote(str(Path(path).resolve()))


def _use_lines(source):
    """[(line_no, name_or_None, version_or_None, raw_line)] for `use`."""
    uses = []
    depth = 0
    for line_no, raw in enumerate(source.splitlines()):
        stripped = raw.strip()
        if _USE_LINE_RE.match(raw) and not stripped.startswith(("#", "//")):
            m = _USE_NAME_RE.match(raw)
            uses.append((line_no, m.group(1) if m else None,
                         m.group(2) if m else None, raw))
            continue
        if stripped and not stripped.startswith(("#", "//")):
            depth += stripped.count("{") - stripped.count("}")
            depth = max(depth, 0)
    return uses


def _discover_registry(uri=None, registry_dir=None, roots=None):
    """Registry directory for a document, mirroring the CLI search.

    Explicit setting / ``WHOLE_REGISTRY`` wins even if missing (so the
    registry error names the configured path); otherwise the first
    existing ``registry/`` beside the file, above it, under a workspace
    root, or in the working directory. Falls back to ``"registry"``.
    """
    explicit = registry_dir or os.environ.get("WHOLE_REGISTRY")
    if explicit:
        return str(explicit)
    candidates = []
    path = _uri_to_path(uri) if uri else None
    if path:
        here = Path(path).resolve().parent
        candidates += [here / "registry", here.parent / "registry"]
    for root in roots or []:
        root_path = _uri_to_path(root) if "://" in str(root) else str(root)
        if root_path:
            candidates.append(Path(root_path) / "registry")
    candidates.append(Path("registry"))
    for candidate in candidates:
        if candidate.is_dir():
            return str(candidate)
    return "registry"


def _registry_fingerprint(registry_dir):
    """Cheap change stamp so cached expansions never go stale."""
    base = Path(registry_dir)
    if not base.is_dir():
        return None
    stamps = []
    try:
        entries = sorted(base.iterdir(), key=lambda p: p.name)
    except OSError:
        return None
    for entry in entries:
        try:
            if entry.is_dir():
                for child in sorted(entry.iterdir(), key=lambda p: p.name):
                    if child.is_file():
                        st = child.stat()
                        stamps.append((str(child), st.st_mtime_ns, st.st_size))
            elif entry.is_file():
                st = entry.stat()
                stamps.append((str(entry), st.st_mtime_ns, st.st_size))
        except OSError:
            continue
    return tuple(stamps)


_EXPANSION_CACHE = {}


def _resolve_modules(uses, registry_dir):
    """Module-provided nodes for hover/definition/symbols.

    Returns (provided, modules, requires) where provided maps node id
    ``kind:Name`` to {kind, name, module, version, use_line, block,
    fragment_path}; modules maps name to the loaded Module (or None
    when it cannot be loaded); requires is a set of (kind, name) the
    modules demand from the host. Resolution is best-effort and never
    raises: verification/collision/requirement refusals are reported
    through diagnostics (expand_use), while a name that plainly exists
    in a fragment stays navigable even while expansion is failing.
    """
    from .registry import RegistryError, find_module

    provided, modules, requires = {}, {}, set()
    singular = {"actors": "actor", "entities": "entity",
                "operations": "operation", "journeys": "journey",
                "designs": "design", "surfaces": "surface",
                "policies": "policy", "workflows": "workflow",
                "integrations": "integration", "consents": "consent",
                "budgets": "budget", "logics": "logic"}

    def visit(name, version, use_line, chain):
        if name in chain:
            return
        if name in modules:
            module = modules[name]
            if module is None:
                return
        else:
            try:
                module = find_module(registry_dir, name, version)
            except RegistryError:
                modules[name] = None
                return
            modules[name] = module
            for dep in module.dependencies:
                visit(dep["name"], dep["version"], use_line,
                      chain + [name])
        for kind_plural, names in module.requires.items():
            kind = singular.get(kind_plural)
            if kind:
                requires.update((kind, n) for n in names)
        fragment_path = None
        if os.path.isdir(module.path):
            candidate = os.path.join(module.path, "fragment.whole")
            if os.path.isfile(candidate):
                fragment_path = candidate
        for block in scan_blocks(module.fragment):
            node_id = f"{block['kind']}:{block['name']}"
            provided.setdefault(node_id, {
                "kind": block["kind"], "name": block["name"],
                "module": module.name, "version": module.version,
                "use_line": use_line, "block": block,
                "fragment": module.fragment,
                "fragment_path": fragment_path,
            })

    for line_no, name, version, _raw in uses:
        if name:
            visit(name, version, line_no, [])
    return provided, modules, requires


def _expansion(source, uri=None, registry_dir=None, roots=None):
    """Expansion context for a document, or None without `use` lines.

    {uses, registry_dir, graph, error, provided, modules, requires}
    ``graph`` is the expanded graph (None when expansion refused);
    ``error`` is the registry diagnostic dict in that case.
    """
    uses = _use_lines(source)
    if not uses:
        return None
    registry = _discover_registry(uri, registry_dir, roots)
    key = (source, registry, _registry_fingerprint(registry))
    cached = _EXPANSION_CACHE.get(key)
    if cached is not None:
        return cached
    from .registry import RegistryError, expand_use

    provided, modules, requires = _resolve_modules(uses, registry)
    graph, error = None, None
    try:
        graph = parse(expand_use(source, registry))
    except RegistryError as e:
        error = e.diagnostics[0] if e.diagnostics else e.diagnostic
    except ParseError as e:  # expanded source should parse; be safe
        error = e.diagnostic()
    context = {"uses": uses, "registry_dir": registry, "graph": graph,
               "error": error, "provided": provided, "modules": modules,
               "requires": requires}
    if len(_EXPANSION_CACHE) > 64:
        _EXPANSION_CACHE.clear()
    _EXPANSION_CACHE[key] = context
    return context


def _provided_blocks(context):
    """Module-provided declarations shaped like scan_blocks entries."""
    if not context:
        return []
    blocks = []
    for info in context["provided"].values():
        block = dict(info["block"])
        block["module"] = info["module"]
        block["version"] = info["version"]
        blocks.append(block)
    return blocks


# --------------------------------------------------------------------------
# Diagnostics
# --------------------------------------------------------------------------

def _lsp_diag(diag, line_no, lines, start=None, end=None, extra_data=None,
              related=None, prefix=""):
    line = lines[line_no] if 0 <= line_no < len(lines) else ""
    if start is None:
        start = len(line) - len(line.lstrip())
        end = max(len(line.rstrip()), start)
    data = {"code": diag["code"], "node": diag.get("node"),
            "impact": diag["impact"], "repair": diag["repair"]}
    if extra_data:
        data.update(extra_data)
    out = {
        "range": _range(line_no, line, start, end),
        "severity": 1 if diag["severity"] == "error" else 2,
        "code": diag["code"],
        "source": "whole",
        "message": f"{prefix}{diag['message']}\nRepair: {diag['repair']}",
        "data": data,
    }
    if related:
        out["relatedInformation"] = related
    return out


def diagnostics_for(source, uri=None, registry_dir=None, roots=None):
    """LSP diagnostics for .whole source, from parser + checker.

    With ``use`` lines the checker runs on the registry-expanded
    graph: host-node diagnostics range over the host header,
    module-node diagnostics range over the ``use`` line that pulled
    the module in (with relatedInformation at the fragment
    declaration), and a refused expansion publishes the registry
    diagnostic (R001-R008) on the offending ``use`` line.
    """
    lines = source.splitlines()
    graph, parse_error = _parse(source)
    if parse_error is not None:
        diag = parse_error.diagnostic()
        line_no = min(max(diag["line"] - 1, 0), max(len(lines) - 1, 0))
        return [_lsp_diag(diag, line_no, lines)]

    context = _expansion(source, uri, registry_dir, roots)
    if context is not None:
        if context["error"] is not None:
            diag = context["error"]
            if diag.get("line"):
                line_no = min(diag["line"] - 1, max(len(lines) - 1, 0))
            else:
                line_no = context["uses"][0][0]
                for use_line, name, _v, _raw in context["uses"]:
                    if name and name in diag["message"]:
                        line_no = use_line
                        break
            return [_lsp_diag(
                diag, line_no, lines,
                extra_data={"origin": "registry",
                            "registry_dir": context["registry_dir"]})]
        graph = context["graph"]

    blocks = scan_blocks(source)
    by_id = {f"{b['kind']}:{b['name']}": b for b in blocks}
    out = []
    for diag in check(graph):
        node_id = diag.get("node") or ""
        block = by_id.get(node_id)
        if block:
            line_no = block["header_line"]
            out.append(_lsp_diag(
                diag, line_no, lines,
                start=block["kind_span"][0], end=block["name_span"][1]))
            continue
        info = context["provided"].get(node_id) if context else None
        if info:
            related = None
            if info["fragment_path"]:
                frag_lines = info["fragment"].splitlines()
                frag_block = info["block"]
                frag_line = frag_lines[frag_block["header_line"]] \
                    if frag_block["header_line"] < len(frag_lines) else ""
                related = [{
                    "location": {
                        "uri": _path_to_uri(info["fragment_path"]),
                        "range": _range(frag_block["header_line"], frag_line,
                                        frag_block["kind_span"][0],
                                        frag_block["name_span"][1]),
                    },
                    "message": f"declared in {info['module']}@"
                               f"{info['version']} fragment",
                }]
            out.append(_lsp_diag(
                diag, info["use_line"], lines,
                prefix=f"[{info['module']}@{info['version']}] ",
                extra_data={"origin": "registry",
                            "module": info["module"],
                            "version": info["version"]},
                related=related))
            continue
        # No node (e.g. W001 no product): first line, as before. The
        # expanded graph's line numbers never leak into host ranges.
        line_no = 0
        if context is None and diag.get("line"):
            line_no = min(diag["line"] - 1, max(len(lines) - 1, 0))
        out.append(_lsp_diag(diag, line_no, lines))
    return out


# --------------------------------------------------------------------------
# Hover / definition helpers
# --------------------------------------------------------------------------

def _node_summary(block, graph, provenance=None):
    lines = [f"**{block['kind']} {block['name']}**"]
    if provenance:
        lines.append(provenance)
    if block["extends"]:
        lines.append(f"extends {block['extends']}")
    lines.append(KIND_DOCS.get(block["kind"], ""))
    node = None
    if graph:
        node = next((n for n in graph["nodes"]
                     if n["kind"] == block["kind"]
                     and n["name"] == block["name"]), None)
    if node and node["fields"]:
        shown = []
        for key, value in node["fields"].items():
            text = ", ".join(map(str, value)) if isinstance(value, list) \
                else str(value)
            if len(text) > 80:
                text = text[:77] + "..."
            shown.append(f"- `{key}: {text}`")
        lines.append("\n".join(shown))
    required = REQUIRED_FIELDS.get(block["kind"], [])
    if required:
        present = {f["key"] for f in block["fields"]}
        missing = [k for k in required if k not in present]
        if missing:
            lines.append(f"Missing required: {', '.join(missing)}")
    return "\n\n".join(p for p in lines if p)


def _reference_kinds(source, blocks, line_no, line, index, word):
    """Construct kinds a word at this position references, or None."""
    header = _HEADER_RE.match(line)
    if header and header.group(2) in KINDS:
        if header.group(5) and header.start(5) <= index <= header.end(5):
            return ("actor",)
        if header.start(3) <= index <= header.end(3):
            return (header.group(2),)  # the declaration itself
        return None
    block = _enclosing_block(blocks, line_no)
    field = _FIELD_RE.match(line)
    if block and field:
        key = field.group(2)
        if key == "effect":
            return ("entity",)
        kinds = REFERENCE_KEYS.get((block["kind"], key), "unset")
        if kinds != "unset":
            return kinds
        if key in ("fields", "input", "inputs"):
            return ("entity", "actor")  # typed-field reference
    return None


def _resolve(blocks, word, kinds):
    matches = [b for b in blocks if b["name"] == word
               and (kinds is None or b["kind"] in kinds)]
    if not matches and kinds is not None:
        # A reference in a typed field may name an actor/entity the
        # context guess got wrong; fall back to any declaration.
        matches = [b for b in blocks if b["name"] == word]
    return matches


def _use_hover(context, name):
    """Markdown for a `use` line / module name, from the registry."""
    if context is None or name is None:
        return ("**use** — expand a verified registry capability, e.g. "
                "`use booking`.")
    module = context["modules"].get(name)
    if module is None:
        error = context["error"]
        detail = f" ({error['code']}: {error['message']})" if error else ""
        return (f"**use {name}** — module not resolvable in registry "
                f"`{context['registry_dir']}`{detail}.\n\n"
                "Publish or install it there, or remove the use line.")
    lines = [f"**use {module.name}@{module.version}** — registry "
             "capability"]
    description = (module.manifest.get("description") or "").strip()
    if description:
        lines.append(description)
    singular = {"entities": "entity", "policies": "policy",
                "journeys": "journey", "surfaces": "surface",
                "consents": "consent", "budgets": "budget",
                "logics": "logic", "actors": "actor",
                "operations": "operation", "designs": "design",
                "workflows": "workflow", "integrations": "integration"}
    provides = [f"{singular.get(kind, kind)} {n}" for kind, names
                in sorted(module.provides.items()) for n in names]
    if provides:
        lines.append("Provides: " + ", ".join(provides))
    requires = [f"{singular.get(kind, kind)} {n}" for kind, names
                in sorted(module.requires.items()) for n in names]
    if requires:
        lines.append("Host must declare: " + ", ".join(requires))
    if context["error"] is not None:
        lines.append(f"Expansion currently refused: "
                     f"{context['error']['code']}: "
                     f"{context['error']['message']}")
    return "\n\n".join(lines)


def hover(source, position, uri=None, registry_dir=None, roots=None):
    """LSP Hover for the word at position, or None.

    References to registry-provided nodes summarise the fragment
    declaration and name the module they came from; hovering a `use`
    line summarises the module contract.
    """
    lines, line_no, line, index = _position_in(source, position)
    word, start, end = _word_at(line, index)
    if not word:
        return None
    blocks = scan_blocks(source)
    header = _HEADER_RE.match(line)
    field = _FIELD_RE.match(line)
    block = _enclosing_block(blocks, line_no)

    def result(markdown):
        return {"contents": {"kind": "markdown", "value": markdown},
                "range": _range(line_no, line, start, end)}

    use_match = _USE_NAME_RE.match(line)
    if use_match and block is None:
        context = _expansion(source, uri, registry_dir, roots)
        return result(_use_hover(context, use_match.group(1)))
    if word == "use" and block is None:
        context = _expansion(source, uri, registry_dir, roots)
        name = use_match.group(1) if use_match else None
        return result(_use_hover(context, name))
    if header and header.group(2) in KINDS \
            and header.start(2) <= index <= header.end(2):
        kind = header.group(2)
        required = REQUIRED_FIELDS.get(kind, [])
        text = f"**{kind}** — {KIND_DOCS[kind]}"
        if required:
            text += f"\n\nRequired: {', '.join(required)}"
        return result(text)
    if word == "extends":
        return result("**extends** — inherit another actor's permissions.")
    if block and field and field.start(2) <= index <= field.end(2):
        key = field.group(2)
        doc = KEY_DOCS.get(key, f"Field of {block['kind']} {block['name']}.")
        required = " (required)" if key in REQUIRED_FIELDS.get(
            block["kind"], []) else ""
        return result(f"**{block['kind']}.{key}**{required} — {doc}")
    if word in TYPE_NAMES and block and field \
            and field.group(2) in ("fields", "input", "inputs"):
        return result(f"**{word}** — field type. Types: "
                      f"{', '.join(TYPE_NAMES)}, or a declared "
                      "entity/actor name.")
    if word in MODIFIER_NAMES and block and field \
            and field.group(2) in ("fields", "input", "inputs"):
        return result(f"**{word}** — field modifier. Modifiers: "
                      f"{', '.join(MODIFIER_NAMES)}.")
    kinds = _reference_kinds(source, blocks, line_no, line, index, word)
    matches = _resolve(blocks, word, kinds)
    context = _expansion(source, uri, registry_dir, roots)
    if matches:
        graph = context["graph"] if context and context["graph"] \
            else _parse(source)[0]
        return result(_node_summary(matches[0], graph))
    if context:
        provided = _resolve(_provided_blocks(context), word, kinds)
        if provided:
            info = context["provided"][
                f"{provided[0]['kind']}:{provided[0]['name']}"]
            graph = context["graph"]
            if graph is None:
                # Expansion refused (e.g. a missing required actor):
                # summarise from the fragment alone.
                try:
                    graph = parse(info["fragment"])
                except ParseError:
                    graph = None
            provenance = (f"Provided by registry module "
                          f"`{info['module']}@{info['version']}` "
                          f"(via `use {info['module']}`).")
            if context["error"] is not None:
                provenance += (f" Expansion currently refused: "
                               f"{context['error']['code']}.")
            return result(_node_summary(info["block"], graph,
                                        provenance=provenance))
    return None


def _fragment_location(info):
    """Location of a module-provided declaration, or None when the
    module has no fragment file on disk (single-file bundle)."""
    if not info["fragment_path"]:
        return None
    frag_lines = info["fragment"].splitlines()
    block = info["block"]
    frag_line = frag_lines[block["header_line"]] \
        if block["header_line"] < len(frag_lines) else ""
    return {"uri": _path_to_uri(info["fragment_path"]),
            "range": _range(block["header_line"], frag_line,
                            block["name_span"][0], block["name_span"][1])}


def definition(source, uri, position, registry_dir=None, roots=None):
    """LSP Location (or list) of the declaration referenced at
    position, or None if the word resolves to no declaration.

    A registry-provided name jumps to its declaration in the module's
    ``fragment.whole``; when no fragment file is resolvable (bundle
    module, missing registry) it falls back to the ``use`` line in
    this document, and to None when the module is unknown entirely.
    Hovering definition on a `use` module name jumps to the fragment.
    """
    lines, line_no, line, index = _position_in(source, position)
    word, start, end = _word_at(line, index)
    if not word:
        return None
    blocks = scan_blocks(source)
    if _enclosing_block(blocks, line_no) is None:
        use_match = _USE_NAME_RE.match(line)
        if use_match and use_match.start(1) <= index <= use_match.end(1):
            context = _expansion(source, uri, registry_dir, roots)
            if context:
                module = context["modules"].get(use_match.group(1))
                if module is not None and os.path.isdir(module.path):
                    fragment = os.path.join(module.path, "fragment.whole")
                    if os.path.isfile(fragment):
                        return {"uri": _path_to_uri(fragment),
                                "range": _range(0, "", 0, 0)}
            return None
    kinds = _reference_kinds(source, blocks, line_no, line, index, word)
    matches = _resolve(blocks, word, kinds)
    if matches:
        locations = []
        for block in matches:
            decl_line = lines[block["header_line"]] \
                if block["header_line"] < len(lines) else ""
            locations.append({
                "uri": uri,
                "range": _range(block["header_line"], decl_line,
                                block["name_span"][0],
                                block["name_span"][1]),
            })
        return locations[0] if len(locations) == 1 else locations
    context = _expansion(source, uri, registry_dir, roots)
    if context:
        provided = _resolve(_provided_blocks(context), word, kinds)
        locations = []
        for block in provided:
            info = context["provided"][f"{block['kind']}:{block['name']}"]
            location = _fragment_location(info)
            if location is None:
                use_line = lines[info["use_line"]] \
                    if info["use_line"] < len(lines) else ""
                location = {"uri": uri,
                            "range": _range(info["use_line"], use_line,
                                            0, len(use_line.rstrip()))}
            locations.append(location)
        if locations:
            return locations[0] if len(locations) == 1 else locations
    return None


# --------------------------------------------------------------------------
# Completion
# --------------------------------------------------------------------------

# LSP CompletionItemKind values.
_KIND_KEYWORD = 14
_KIND_FIELD = 5
_KIND_REFERENCE = 18
_KIND_CLASS = 7
_KIND_VALUE = 12
_KIND_SNIPPET = 15


def _item(label, kind, detail, documentation=None, insert_text=None,
          snippet=False):
    item = {"label": label, "kind": kind, "detail": detail}
    if documentation:
        item["documentation"] = {"kind": "markdown", "value": documentation}
    if insert_text is not None:
        item["insertText"] = insert_text
        if snippet:
            item["insertTextFormat"] = 2
    return item


def _name_items(blocks, kinds):
    items = []
    seen = set()
    for block in blocks:
        if (block["kind"], block["name"]) in seen:
            continue
        seen.add((block["kind"], block["name"]))
        if kinds is None or block["kind"] in kinds:
            detail = f"{block['kind']} {block['name']}"
            if block.get("module"):
                detail += f" (via use {block['module']})"
            items.append(_item(
                block["name"], _KIND_REFERENCE, detail,
                KIND_DOCS.get(block["kind"])))
    return items


def _registry_module_names(registry_dir):
    """Module names in a registry directory, unverified and cheap:
    completion candidates only (expansion still verifies)."""
    base = Path(registry_dir)
    names = []
    if not base.is_dir():
        return names
    try:
        entries = sorted(base.iterdir(), key=lambda p: p.name)
    except OSError:
        return names
    for entry in entries:
        if entry.is_dir() and (entry / "manifest.json").is_file():
            names.append(entry.name.split("@")[0])
        elif entry.is_file() and entry.name.endswith(".capability.json"):
            names.append(entry.name[:-len(".capability.json")])
    return sorted(set(names))


def completions(source, position, uri=None, registry_dir=None,
                roots=None):
    """LSP CompletionItem list for the cursor position.

    Reference completions include registry-provided names from `use`d
    modules; after `use `, module names from the discovered registry
    complete.
    """
    lines, line_no, line, index = _position_in(source, position)
    prefix = line[:index]
    blocks = scan_blocks(source)
    block = _enclosing_block(blocks, line_no)
    context = _expansion(source, uri, registry_dir, roots)
    all_blocks = blocks + _provided_blocks(context)

    if block is None:
        # Top level: `actor Owner extends <here>` completes actor names;
        # a partial first word completes construct kinds.
        extends = re.match(r"^\s*actor\s+[A-Za-z_][\w]*\s+extends\s+"
                           r"(?:[A-Za-z_][\w]*)?$", prefix)
        if extends:
            return _name_items(all_blocks, ("actor",))
        if re.match(r"^\s*use\s+(?:[a-z][a-z0-9-]*)?$", prefix):
            registry = _discover_registry(uri, registry_dir, roots)
            return [_item(name, _KIND_REFERENCE,
                          f"registry module ({registry})")
                    for name in _registry_module_names(registry)]
        if re.match(r"^\s*[A-Za-z_][\w]*$", prefix) or not prefix.strip():
            items = []
            for kind in sorted(KINDS):
                required = REQUIRED_FIELDS.get(kind, [])
                if required:
                    body = "\n".join(f"  {key}: $0" if i == 0 else
                                     f"  {key}: "
                                     for i, key in enumerate(required))
                    insert = f"{kind} ${{1:Name}} {{\n{body}\n}}"
                elif kind == "actor":
                    insert = "actor ${1:Name}"
                else:
                    insert = f"{kind} ${{1:Name}} {{\n  $0\n}}"
                items.append(_item(kind, _KIND_KEYWORD,
                                   "construct", KIND_DOCS[kind],
                                   insert_text=insert, snippet=True))
            items.append(_item(
                "use", _KIND_KEYWORD, "registry capability",
                "Expand a verified registry capability, e.g. "
                "`use booking`. The CLI expands it before checking.",
                insert_text="use ${1:capability}", snippet=True))
            return items
        return []

    field = _FIELD_RE.match(line)
    if field and index > field.start(3) - 1 and ":" in prefix:
        key = field.group(2)
        value_prefix = prefix[field.start(3):] if index >= field.start(3) \
            else ""
        if key == "targets":
            return [_item(t, _KIND_VALUE, "target") for t in TARGETS]
        if key in ("fields", "input", "inputs"):
            segment = value_prefix.rsplit(",", 1)[-1].rsplit("[", 1)[-1]
            if ":" in segment:
                raw_after = segment.split(":", 1)[1]
                tokens = raw_after.split()
                if not tokens or (len(tokens) == 1
                                  and not raw_after.endswith(" ")):
                    declared = _name_items(all_blocks, ("entity", "actor"))
                    return [_item(t, _KIND_CLASS, "type")
                            for t in TYPE_NAMES] + declared
                return [_item(m, _KIND_KEYWORD, "modifier")
                        for m in MODIFIER_NAMES]
            return []
        if key == "effect":
            if _EFFECT_VERB_RE.search(value_prefix):
                return _name_items(all_blocks, ("entity",))
            return []
        kinds = REFERENCE_KEYS.get((block["kind"], key), "unset")
        if kinds != "unset":
            return _name_items(all_blocks, kinds)
        return []

    if re.match(r"^\s*[a-z_][\w]*$", prefix) or not prefix.strip():
        present = {f["key"] for f in block["fields"]
                   if f["line"] != line_no}
        keys = COMPLETION_KEYS.get(block["kind"],
                                   FIELD_ORDER.get(block["kind"], []))
        items = []
        for key in keys:
            if key in present and key not in REPEATABLE_KEYS:
                continue
            required = key in REQUIRED_FIELDS.get(block["kind"], [])
            items.append(_item(
                key, _KIND_FIELD,
                f"{block['kind']} field" + (" (required)" if required
                                            else ""),
                KEY_DOCS.get(key),
                insert_text=f"{key}: "))
        return items
    return []


# --------------------------------------------------------------------------
# Document symbols / formatting
# --------------------------------------------------------------------------

_SYMBOL_KINDS = {
    "product": 2,    # Module
    "actor": 11,     # Interface
    "entity": 5,     # Class
    "operation": 6,  # Method
    "journey": 12,   # Function
    "surface": 19,   # Object
    "design": 23,    # Struct
    "policy": 14,    # Constant
    "workflow": 24,  # Event
    "integration": 4,  # Package
    "consent": 20,   # Key
    "budget": 16,    # Number
    "unknown": 13,   # Variable
    "logic": 25,     # Operator
}


def document_symbols(source):
    lines = source.splitlines()
    symbols = []
    for block in scan_blocks(source):
        header_line = lines[block["header_line"]]
        end_line_no = block["end_line"]
        end_line = lines[end_line_no] if end_line_no < len(lines) else ""
        children = []
        for field in block["fields"]:
            field_line = lines[field["line"]]
            children.append({
                "name": field["key"],
                "kind": 8,  # Field
                "range": _range(field["line"], field_line,
                                field["key_span"][0],
                                len(field_line.rstrip())),
                "selectionRange": _range(field["line"], field_line,
                                         field["key_span"][0],
                                         field["key_span"][1]),
            })
        symbols.append({
            "name": block["name"],
            "detail": block["kind"],
            "kind": _SYMBOL_KINDS.get(block["kind"], 13),
            "range": {
                "start": {"line": block["header_line"], "character": 0},
                "end": {"line": end_line_no,
                        "character": _utf16_len(end_line)},
            },
            "selectionRange": _range(block["header_line"], header_line,
                                     block["name_span"][0],
                                     block["name_span"][1]),
            "children": children,
        })
    return symbols


def formatting_edits(source):
    """Whole-document TextEdit list; [] if already canonical or the
    source does not parse (never guess-format a fragment)."""
    try:
        formatted = format_source(source)
    except ParseError:
        return []
    if formatted == source:
        return []
    lines = source.splitlines()
    end_line = max(len(lines) - 1, 0)
    end_char = _utf16_len(lines[end_line]) if lines else 0
    if source.endswith("\n"):
        end_line, end_char = len(lines), 0
    return [{
        "range": {"start": {"line": 0, "character": 0},
                  "end": {"line": end_line, "character": end_char}},
        "newText": formatted,
    }]



# --------------------------------------------------------------------------
# Workspace symbols
# --------------------------------------------------------------------------

def workspace_symbols(documents, query="", roots=None, registry_dir=None):
    """SymbolInformation list across open documents and workspace files.

    ``documents`` maps uri -> text for open documents (they win over
    the on-disk copy). ``roots`` are workspace root paths or file://
    URIs scanned recursively for ``.whole`` files (bounded, hidden /
    build directories skipped). Registry-provided nodes of `use`d
    modules are included with locations in their fragment file.
    ``query`` filters by case-insensitive substring; empty means all.
    """
    query = (query or "").lower()
    symbols = []
    seen = set()

    def add(name, kind, uri, range_, container):
        if query and query not in name.lower():
            return
        key = (uri, name, range_["start"]["line"],
               range_["start"]["character"])
        if key in seen:
            return
        seen.add(key)
        symbols.append({"name": name,
                        "kind": _SYMBOL_KINDS.get(kind, 13),
                        "location": {"uri": uri, "range": range_},
                        "containerName": container})

    def add_document(uri, text):
        lines = text.splitlines()
        for block in scan_blocks(text):
            line = lines[block["header_line"]] \
                if block["header_line"] < len(lines) else ""
            add(block["name"], block["kind"], uri,
                _range(block["header_line"], line,
                       block["name_span"][0], block["name_span"][1]),
                block["kind"])
        context = _expansion(text, uri, registry_dir, roots)
        if context:
            for info in context["provided"].values():
                location = _fragment_location(info)
                if location is None:
                    use_lines = text.splitlines()
                    use_line = use_lines[info["use_line"]] \
                        if info["use_line"] < len(use_lines) else ""
                    location = {"uri": uri,
                                "range": _range(info["use_line"], use_line,
                                                0, len(use_line.rstrip()))}
                add(info["name"], info["kind"], location["uri"],
                    location["range"],
                    f"{info['kind']} via use {info['module']}")

    for uri, text in (documents or {}).items():
        add_document(uri, text)

    skip_dirs = {".git", "dist", "node_modules", "__pycache__",
                 ".venv", "docs-site", "registry"}
    open_uris = set((documents or {}).keys())
    scanned = 0
    for root in roots or []:
        root_path = _uri_to_path(root) if "://" in str(root) else str(root)
        if not root_path or not os.path.isdir(root_path):
            continue
        for dirpath, dirnames, filenames in os.walk(root_path):
            dirnames[:] = sorted(
                d for d in dirnames
                if d not in skip_dirs and not d.startswith("."))
            for filename in sorted(filenames):
                if not filename.endswith(".whole") or scanned >= 1000:
                    continue
                scanned += 1
                path = os.path.join(dirpath, filename)
                uri = _path_to_uri(path)
                if uri in open_uris:
                    continue
                try:
                    with open(path, encoding="utf-8") as f:
                        add_document(uri, f.read())
                except OSError:
                    continue
    symbols.sort(key=lambda s: (s["name"].lower(), s["location"]["uri"]))
    return symbols


# --------------------------------------------------------------------------
# Rename
# --------------------------------------------------------------------------

class RenameError(ValueError):
    """Rename refused: invalid/duplicate/ambiguous/registry name."""


def _rename_target(source, position, uri=None, registry_dir=None,
                   roots=None):
    """(block, word, start, end, context) for a renameable node.

    Raises RenameError with the reason when the word at position is a
    node reference that must not be renamed here (registry-provided,
    required by a module, ambiguous duplicates, unresolved). Returns
    None when the word is not a node name/reference at all.
    """
    lines, line_no, line, index = _position_in(source, position)
    word, start, end = _word_at(line, index)
    if not word:
        return None
    blocks = scan_blocks(source)
    if _enclosing_block(blocks, line_no) is None \
            and _USE_NAME_RE.match(line):
        raise RenameError(
            f"`{word}` is a registry module name; rename the module in "
            "the registry, not from a `use` line.")
    kinds = _reference_kinds(source, blocks, line_no, line, index, word)
    if kinds is None:
        # Only known reference contexts are renameable: a PascalCase
        # word in prose (failure text, invariants) is not a reference.
        return None
    context = _expansion(source, uri, registry_dir, roots)
    matches = [b for b in blocks if b["name"] == word
               and (kinds is None or b["kind"] in kinds)]
    if not matches:
        if context:
            provided = [i for i in context["provided"].values()
                        if i["name"] == word
                        and (kinds is None or i["kind"] in kinds)]
            if provided:
                info = provided[0]
                raise RenameError(
                    f"{info['kind']} {word} is provided by registry "
                    f"module {info['module']}@{info['version']}; rename "
                    "it in the module fragment and re-publish, not from "
                    "the host product.")
        raise RenameError(
            f"{word} is not declared in this file, so there is no "
            "declaration to rename; declare it or fix the reference.")
    if len(matches) > 1:
        raise RenameError(
            f"{word} is declared {len(matches)} times "
            f"({', '.join(b['kind'] for b in matches)}); rename is "
            "ambiguous until the duplicate is resolved.")
    block = matches[0]
    if (line_no, start, end) not in _reference_spans(source, block):
        return None
    if context and (block["kind"], block["name"]) in context["requires"]:
        modules = sorted({i["module"] for i in context["provided"].values()})
        raise RenameError(
            f"{block['kind']} {word} is required by a `use`d registry "
            f"module ({', '.join(modules) or 'see use lines'}); renaming "
            "it here would break expansion. Keep the name, or drop the "
            "module first.")
    return block, word, start, end, context


def prepare_rename(source, position, uri=None, registry_dir=None,
                   roots=None):
    """LSP prepareRename result {range, placeholder}, or None when the
    word at position cannot be renamed from here."""
    try:
        target = _rename_target(source, position, uri, registry_dir, roots)
    except RenameError:
        return None
    if target is None:
        return None
    _block, word, start, end, _context = target
    lines, line_no, line, _index = _position_in(source, position)
    return {"range": _range(line_no, line, start, end),
            "placeholder": word}


def _reference_spans(source, target):
    """[(line_no, start, end)] of every reference to target block,
    declaration included, in known reference contexts only."""
    kind, name = target["kind"], target["name"]
    spans = {(target["header_line"], target["name_span"][0],
              target["name_span"][1])}
    lines = source.splitlines()
    for block in scan_blocks(source):
        if block["extends"] == name and kind == "actor" \
                and block["extends_span"]:
            spans.add((block["header_line"], block["extends_span"][0],
                       block["extends_span"][1]))
        for field in block["fields"]:
            line = lines[field["line"]]
            value = line[field["value_start"]:]
            key = field["key"]
            if key == "effect":
                if kind != "entity":
                    continue
                for m in _EFFECT_TARGET_RE.finditer(value):
                    if m.group(1) == name:
                        spans.add((field["line"],
                                   field["value_start"] + m.start(1),
                                   field["value_start"] + m.end(1)))
                continue
            if key in ("fields", "input", "inputs"):
                if kind not in ("entity", "actor"):
                    continue
                # Typed reference `customer: Customer` and bare
                # PascalCase item `[Booking]`; the item's own field
                # name (`Booking: Text`) is not a reference.
                for pattern in (r":\s*(" + re.escape(name) + r")\b",
                                r"[\[,]\s*(" + re.escape(name)
                                + r")(?=\s*[\],])"):
                    for m in re.finditer(pattern, value):
                        spans.add((field["line"],
                                   field["value_start"] + m.start(1),
                                   field["value_start"] + m.end(1)))
                if value.strip() == name:
                    start = field["value_start"] + value.index(name)
                    spans.add((field["line"], start, start + len(name)))
                continue
            kinds = REFERENCE_KEYS.get((block["kind"], key), "unset")
            if kinds == "unset":
                continue
            if kinds is not None and kind not in kinds:
                continue
            if value.lstrip().startswith('"'):
                # A quoted single token (`actor: "Customer"`) is a
                # reference; quoted prose scope is not.
                inner = value.strip().strip('"')
                if inner == name:
                    start = field["value_start"] + value.index(name)
                    spans.add((field["line"], start, start + len(name)))
                continue
            for m in _WORD_RE.finditer(value):
                if m.group(0) == name:
                    spans.add((field["line"],
                               field["value_start"] + m.start(),
                               field["value_start"] + m.end()))
    return sorted(spans)


def rename(source, uri, position, new_name, registry_dir=None, roots=None):
    """WorkspaceEdit renaming the node at position to ``new_name``.

    Raises RenameError for an invalid name (not PascalCase, or a
    reserved type name), a name already declared in the file or
    provided by a `use`d module, and every prepareRename refusal.
    Renaming to the same name is an empty edit.
    """
    target = _rename_target(source, position, uri, registry_dir, roots)
    if target is None:
        raise RenameError("no renameable node name at this position.")
    block, word, _start, _end, context = target
    if new_name == word:
        return {"changes": {}}
    if not isinstance(new_name, str) or not _NODE_NAME_RE.match(new_name):
        raise RenameError(
            f"{new_name!r} is not a valid node name: names are "
            "PascalCase, e.g. BookHaircut.")
    if new_name in TYPE_NAMES:
        raise RenameError(
            f"{new_name} is a reserved field type name; pick another "
            "node name.")
    for other in scan_blocks(source):
        if other["name"] == new_name:
            raise RenameError(
                f"{other['kind']} {new_name} is already declared in "
                "this file; rename would create a duplicate.")
    if context:
        for info in context["provided"].values():
            if info["name"] == new_name:
                raise RenameError(
                    f"{info['kind']} {new_name} is already provided by "
                    f"registry module {info['module']}@"
                    f"{info['version']}; rename would collide on "
                    "expansion.")
    lines = source.splitlines()
    edits = [{
        "range": _range(line_no, lines[line_no], start, end),
        "newText": new_name,
    } for line_no, start, end in _reference_spans(source, block)]
    return {"changes": {uri: edits}}


# --------------------------------------------------------------------------
# Code actions (mechanically safe checker repairs)
# --------------------------------------------------------------------------

# Placeholder values for missing required keys. Every one is visibly a
# TODO (or a minimal safe default the title names): a code action must
# never silently invent scope, only make the hole explicit and
# checkable so the author fills it in.
_PLACEHOLDERS = {
    "outcome": '"TODO: state the user-visible outcome"',
    "non_goals": "[todo_non_goal]",
    "targets": "[web]",
    "fields": "[name: Text, status: Status]",
    "lifecycle": "[active, archived]",
    "invariant": '"TODO: state the rule that must never break"',
    "privacy": '"TODO: who can see these records"',
    "input": "[reference]",
    "inputs": "[reference]",
    "requires": '"TODO: precondition that must hold"',
    "effect": '"TODO: describe what changes"',
    "failure": '"TODO: name the failure and the next step offered"',
    "offline": '"TODO: queue, read-only cache, or honest refusal"',
    "steps": "[start_step]",
    "empty": '"TODO: what the user sees and does next when empty"',
    "error": '"TODO: what the user sees and does next on error"',
    "palette": '"TODO: ground, ink, one accent, and the light"',
    "type": '"TODO: headline face, body face, size discipline"',
    "voice": '"TODO: how copy speaks"',
    "motion": '"TODO: how things move"',
    "background": '"#FFFFFF"',
    "ink": '"#111111"',
    "accent": '"#1F7A44"',
    "font": '"TODO: font stack"',
    "rule": '"TODO: state the governing rule"',
    "trigger": '"TODO: what starts this"',
    "retry": '"TODO: how a failed step is retried"',
    "compensation": '"TODO: how a failed run is undone or repaired"',
    "provider": '"TODO: external provider"',
    "purpose": '"TODO: why this integration exists"',
    "limits": '"TODO: amount/scope limits and revocation terms"',
    "revocable": '"TODO: how consent is revoked, audited"',
    "metric": '"TODO: what is measured"',
    "limit": '"TODO: 0 units"',
    "question": '"TODO: the exact question to ask the human"',
    "safe_default": "todo_safe_default",
    "output": '"TODO: what the logic produces"',
    "blocks": "[TODO]",
}

# Checker alias spellings in missing-field messages -> canonical key.
_KEY_ALIASES = {
    "operations/scope": "operations",
    "limits/rule": "limits",
    "provider/system": "provider",
    "operations/purpose": "operations",
    "actor/actors": "actor",
}


def _skeleton(kind, name, blocks, context=None,
              preferred_operation=None, preferred_actor=None):
    """Block skeleton text (list of block strings) for a missing node.

    Required fields get placeholders; an operation skeleton also
    declares its actor when the file has none. Returns [] for a kind
    with no safe skeleton.
    """
    actors = [b["name"] for b in blocks if b["kind"] == "actor"]
    if context:
        actors += [i["name"] for i in context["provided"].values()
                   if i["kind"] == "actor"]
    operations = [b["name"] for b in blocks if b["kind"] == "operation"]
    if context:
        operations += [i["name"] for i in context["provided"].values()
                       if i["kind"] == "operation"]

    def braced(kind_, name_, keys, values=None):
        values = values or {}
        body = "\n".join(
            f"  {key}: {values.get(key, _PLACEHOLDERS.get(key, 'TODO'))}"
            for key in keys)
        return f"{kind_} {name_} {{\n{body}\n}}"

    if kind == "actor":
        return [f"actor {name}"]
    if kind == "product":
        return [braced(kind, name, ["outcome", "targets"])]
    if kind == "entity":
        return [braced(kind, name,
                       ["fields", "lifecycle", "invariant", "privacy"])]
    if kind == "operation":
        extra = []
        actor = actors[0] if actors else "Customer"
        if not actors:
            extra.append("actor Customer")
        return extra + [braced(
            kind, name, ["actor", "input", "effect", "failure", "offline"],
            {"actor": actor})]
    if kind == "journey":
        return [braced(kind, name, ["steps", "empty", "error", "offline"])]
    if kind == "design":
        return [braced(kind, name,
                       ["palette", "type", "voice", "motion",
                        "background", "ink", "accent"])]
    if kind == "surface":
        journeys = [b["name"] for b in blocks if b["kind"] == "journey"]
        designs = [b["name"] for b in blocks if b["kind"] == "design"]
        extra = []
        if not journeys:
            extra += _skeleton("journey", "TodoJourney", blocks, context)
            journeys = ["TodoJourney"]
        if not designs:
            extra += _skeleton("design", "TodoDesign", blocks, context)
            designs = ["TodoDesign"]
        return extra + [braced(kind, name, ["journeys", "design"],
                               {"journeys": f"[{journeys[0]}]",
                                "design": designs[0]})]
    if kind == "policy":
        rule = ('"every payment audited; idempotent charges"'
                if name == "Money" else _PLACEHOLDERS["rule"])
        return [braced(kind, name, ["rule"], {"rule": rule})]
    if kind == "workflow":
        return [braced(kind, name,
                       ["trigger", "steps", "failure", "retry",
                        "compensation"])]
    if kind == "integration":
        return [braced(kind, name,
                       ["provider", "operations", "purpose", "failure"],
                       {"operations": "[todo_operation]"})]
    if kind == "consent":
        extra = []
        actor = preferred_actor or (actors[0] if actors else "Customer")
        if actor not in actors:
            extra.append(f"actor {actor}")
        operation = preferred_operation or \
            (operations[0] if operations else "TodoOperation")
        if operation not in operations:
            extra += _skeleton("operation", operation, blocks, context)
        return extra + [braced(
            kind, name, ["actor", "operations", "limits", "revocable"],
            {"actor": actor, "operations": f"[{operation}]"})]
    if kind == "budget":
        return [braced(kind, name, ["metric", "limit"],
                       {"metric": '"install size"', "limit": '"50MB"'})]
    if kind == "unknown":
        return [braced(kind, name, ["blocks", "question"])]
    if kind == "logic":
        return [braced(kind, name, ["input", "output", "rule"])]
    return []


def _append_edit(source, block_texts):
    """TextEdit appending blocks at end of document."""
    lines = source.splitlines()
    if source.endswith("\n") or not source:
        line_no, char = len(lines), 0
        prefix = "\n" if source.strip() else ""
    else:
        line_no = max(len(lines) - 1, 0)
        char = _utf16_len(lines[line_no]) if lines else 0
        prefix = "\n\n" if source.strip() else ""
    return {"range": {"start": {"line": line_no, "character": char},
                      "end": {"line": line_no, "character": char}},
            "newText": prefix + "\n\n".join(block_texts) + "\n"}


def _missing_key_value(key, block, blocks, context):
    """(value_text, extra_block_texts) for one missing required key."""
    names = lambda kind: [b["name"] for b in blocks  # noqa: E731
                          if b["kind"] == kind] + (
        [i["name"] for i in context["provided"].values()
         if i["kind"] == kind] if context else [])
    if key == "actor":
        actors = names("actor")
        if actors:
            return actors[0], []
        return "Customer", ["actor Customer"]
    if key == "operations":
        if block["kind"] == "integration":
            return "[todo_operation]", []
        operations = names("operation")
        if operations:
            return f"[{operations[0]}]", []
        return "[TodoOperation]", _skeleton("operation", "TodoOperation",
                                            blocks, context)
    if key == "journeys":
        journeys = names("journey")
        if journeys:
            return f"[{journeys[0]}]", []
        return "[TodoJourney]", _skeleton("journey", "TodoJourney",
                                          blocks, context)
    if key == "design":
        designs = names("design")
        if designs:
            return designs[0], []
        return "TodoDesign", _skeleton("design", "TodoDesign",
                                       blocks, context)
    if key == "blocks":
        operations = names("operation")
        if operations:
            return f"[{operations[0]}]", []
        return "[TODO]", []
    return _PLACEHOLDERS.get(key), []


def _insert_fields_edit(source, block, field_lines):
    """TextEdit inserting `key: value` lines into a host block."""
    lines = source.splitlines()
    header = lines[block["header_line"]]
    if header.rstrip().endswith("{"):
        # Insert before the closing brace (scan end_line), or at the
        # end of an unclosed block.
        closing = block["end_line"]
        if closing < len(lines) and lines[closing].strip() == "}":
            return {"range": {"start": {"line": closing, "character": 0},
                              "end": {"line": closing, "character": 0}},
                    "newText": "".join(f"  {line}\n"
                                       for line in field_lines)}
        line_no = max(len(lines) - 1, 0)
        char = _utf16_len(lines[line_no]) if lines else 0
        return {"range": {"start": {"line": line_no, "character": char},
                          "end": {"line": line_no, "character": char}},
                "newText": "\n" + "".join(f"  {line}\n"
                                          for line in field_lines)}
    # Brace-less block (`actor Customer`): gain braces.
    extends = f" extends {block['extends']}" if block["extends"] else ""
    body = "\n".join(f"  {line}" for line in field_lines)
    return {"range": _range(block["header_line"], header, 0, len(header)),
            "newText": f"{block['kind']} {block['name']}{extends} {{\n"
                       f"{body}\n}}"}


_MISSING_LIST_RE = re.compile(r"missing (?:decisions |branch\(es\) )?"
                              r"\[([^\]]+)\]")
_MISSING_TOKENS_RE = re.compile(r"missing colour tokens \[([^\]]+)\]")
_CREATE_PATTERNS = [
    (re.compile(r"(?:actor|extends undeclared actor|undeclared actor) "
                r"'([A-Z][A-Za-z0-9_]*)'(?: is not declared)?"), "actor"),
    (re.compile(r"unknown journey '([A-Z][A-Za-z0-9_]*)'"), "journey"),
    (re.compile(r"unknown design '([A-Z][A-Za-z0-9_]*)'"), "design"),
    (re.compile(r"undeclared entity '([A-Z][A-Za-z0-9_]*)'"), "entity"),
    (re.compile(r"step '([A-Z][A-Za-z0-9_]*)' is not a declared "
                r"operation"), "operation"),
    (re.compile(r"undeclared operation '([A-Z][A-Za-z0-9_]*)'"),
     "operation"),
    (re.compile(r"(?:input|field) '([A-Z][A-Za-z0-9_]*)' is not a "
                r"declared entity or actor"), "entity"),
]
_REQUIRES_RE = re.compile(r"requires (actor|policy|entity|operation) "
                          r"([A-Z][A-Za-z0-9_]*)")


def _diag_message(diag):
    return (diag.get("message") or "").split("\nRepair:")[0]


def code_actions(source, uri, range_=None, diagnostics=None,
                 registry_dir=None, roots=None):
    """Quickfix CodeActions for diagnostics in range.

    Uses the client-supplied ``diagnostics`` (the ones this server
    published, ``data`` included) when given, else recomputes and
    keeps those overlapping ``range_``. Only mechanically safe repairs
    are offered, each as a WorkspaceEdit with explicit placeholders:
    missing required keys, missing referenced block skeletons, and
    the whole-node repairs (product / policy Money / consent / budget
    / module-required declarations). Diagnostics on registry-provided
    nodes get no host edit -- the fix belongs in the fragment.
    """
    if not diagnostics:
        diagnostics = diagnostics_for(source, uri, registry_dir, roots)
        if range_:
            start = (range_["start"]["line"], range_["start"]["character"])
            end = (range_["end"]["line"], range_["end"]["character"])
            diagnostics = [
                d for d in diagnostics
                if (d["range"]["start"]["line"],
                    d["range"]["start"]["character"]) <= end
                and (d["range"]["end"]["line"],
                     d["range"]["end"]["character"]) >= start]
    blocks = scan_blocks(source)
    by_id = {f"{b['kind']}:{b['name']}": b for b in blocks}
    declared = {(b["kind"], b["name"]) for b in blocks}
    context = _expansion(source, uri, registry_dir, roots)
    if context:
        declared |= {(i["kind"], i["name"])
                     for i in context["provided"].values()}
    actions = []

    def add(title, diag, edits):
        if edits:
            actions.append({
                "title": title, "kind": "quickfix",
                "diagnostics": [diag],
                "edit": {"changes": {uri: edits}},
            })

    for diag in diagnostics:
        data = diag.get("data") or {}
        code = data.get("code") or diag.get("code")
        node_id = data.get("node")
        message = _diag_message(diag)
        # Strip the [module@version] prefix diagnostics_for adds.
        message = re.sub(r"^\[[^\]]+\]\s*", "", message)
        block = by_id.get(node_id or "")

        # Registry expansion refused for unsatisfied requirements:
        # declare what the module requires.
        if code == "R003":
            wanted = [(k, n) for k, n in _REQUIRES_RE.findall(message)
                      if (k, n) not in declared]
            texts = []
            for kind, name in wanted:
                texts += _skeleton(kind, name, blocks, context)
            if texts:
                add("Declare required "
                    + ", ".join(f"{k} {n}" for k, n in wanted)
                    + " (placeholder skeleton)", diag,
                    [_append_edit(source, texts)])
            continue
        if data.get("origin") == "registry":
            continue  # fix belongs in the fragment, not the host

        # Whole-node repairs the checker names exactly.
        if code == "W001" and block is None \
                and not any(b["kind"] == "product" for b in blocks):
            add("Add product skeleton (placeholder outcome/targets)",
                diag, [_append_edit(
                    source, _skeleton("product", "Product", blocks,
                                      context))])
            continue
        if code == "W006" and ("policy", "Money") not in declared:
            add("Add policy Money (audited, idempotent charges)", diag,
                [_append_edit(source, _skeleton("policy", "Money",
                                                blocks, context))])
            continue
        if code == "W009" and "no consent node" in message \
                and not any(b["kind"] == "consent" for b in blocks):
            # Point the consent at the money operation (and its actor)
            # the warning was raised on.
            preferred_op = block["name"] if block and \
                block["kind"] == "operation" else None
            preferred_actor = None
            graph, _err = _parse(source)
            if graph and preferred_op:
                node = next((n for n in graph["nodes"]
                             if n["kind"] == "operation"
                             and n["name"] == preferred_op), None)
                if node and isinstance(node["fields"].get("actor"), str):
                    preferred_actor = node["fields"]["actor"]
            texts = _skeleton("consent", "PaymentConsent", blocks,
                              context, preferred_operation=preferred_op,
                              preferred_actor=preferred_actor)
            add("Add consent PaymentConsent (placeholder limits)", diag,
                [_append_edit(source, texts)])
            continue
        if code == "W011" and "no budget node" in message \
                and not any(b["kind"] == "budget" for b in blocks):
            add("Add budget NativeBudget (placeholder limit)", diag,
                [_append_edit(source, _skeleton("budget", "NativeBudget",
                                                blocks, context))])
            continue

        # Missing referenced block: create its skeleton.
        created = False
        for pattern, kind in _CREATE_PATTERNS:
            m = pattern.search(message)
            if m and (kind, m.group(1)) not in declared:
                texts = _skeleton(kind, m.group(1), blocks, context)
                if texts:
                    add(f"Create {kind} {m.group(1)} skeleton "
                        "(placeholder fields)", diag,
                        [_append_edit(source, texts)])
                    created = True
                break
        if created:
            continue

        # Missing required keys on a host block: insert placeholders.
        if block is None:
            continue
        missing = []
        m = _MISSING_LIST_RE.search(message) or \
            _MISSING_TOKENS_RE.search(message)
        if m:
            missing = [item.strip().strip("'\"")
                       for item in m.group(1).split(",") if item.strip()]
        elif "missing failure handling" in message:
            missing = ["failure"]
        present = {f["key"] for f in block["fields"]}
        field_lines, extra_texts, added = [], [], []
        for raw_key in missing:
            key = _KEY_ALIASES.get(raw_key, raw_key)
            if "/" in key or key in present or key in added:
                continue
            value, extra = _missing_key_value(key, block, blocks, context)
            if value is None:
                continue
            field_lines.append(f"{key}: {value}")
            extra_texts += [t for t in extra if t not in extra_texts]
            added.append(key)
        if field_lines:
            edits = [_insert_fields_edit(source, block, field_lines)]
            if extra_texts:
                edits.append(_append_edit(source, extra_texts))
            add(f"Add missing {', '.join(added)} to "
                f"{block['kind']} {block['name']} (placeholder"
                f"{'s' if len(added) > 1 else ''})", diag, edits)
    return actions


# --------------------------------------------------------------------------
# Server
# --------------------------------------------------------------------------

def _result(msg_id, result):
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _error(msg_id, code, message):
    return {"jsonrpc": "2.0", "id": msg_id,
            "error": {"code": code, "message": message}}


def _publish(uri, text, version=None, registry_dir=None, roots=None):
    params = {"uri": uri,
              "diagnostics": diagnostics_for(text, uri, registry_dir,
                                             roots)}
    if version is not None:
        params["version"] = version
    return {"jsonrpc": "2.0",
            "method": "textDocument/publishDiagnostics",
            "params": params}


def _uri_to_path(uri):
    parsed = urlparse(uri or "")
    if parsed.scheme == "file":
        return unquote(parsed.path)
    return None


def _offset_at(text, position):
    lines = text.split("\n")
    line_no = max(0, min(int(position.get("line", 0)), len(lines) - 1))
    index = _col_to_index(lines[line_no],
                          max(0, int(position.get("character", 0))))
    return sum(len(line) + 1 for line in lines[:line_no]) + index


def apply_content_changes(text, changes):
    """Apply didChange contentChanges (full or ranged) in order."""
    for change in changes or []:
        new_text = change.get("text", "")
        change_range = change.get("range")
        if not change_range:
            text = new_text
            continue
        start = _offset_at(text, change_range["start"])
        end = _offset_at(text, change_range["end"])
        text = text[:start] + new_text + text[end:]
    return text


class LanguageServer:
    """Stateful LSP handler: documents, lifecycle, dispatch.

    ``handle_message`` returns a list of outgoing JSON-RPC messages
    (possibly empty for notifications). ``exit_code`` is set when the
    client sends ``exit``: 0 after ``shutdown``, 1 without it.
    """

    def __init__(self, registry_dir=None, roots=None):
        self.documents = {}  # uri -> {"text": str, "version": int|None}
        self.initialized = False
        self.shutdown_requested = False
        self.exit_code = None
        self.registry_dir = registry_dir
        self.roots = list(roots or [])  # workspace root URIs/paths

    def _publish(self, uri, text, version=None):
        return _publish(uri, text, version, self.registry_dir, self.roots)

    # -- document access -------------------------------------------------
    def _text_for(self, uri):
        doc = self.documents.get(uri)
        if doc is not None:
            return doc["text"]
        path = _uri_to_path(uri)
        if path:
            try:
                with open(path, encoding="utf-8") as f:
                    return f.read()
            except OSError:
                return None
        return None

    # -- dispatch --------------------------------------------------------
    def handle_message(self, msg):
        if not isinstance(msg, dict) or not isinstance(msg.get("method"), str):
            return [_error(msg.get("id") if isinstance(msg, dict) else None,
                           -32600,
                           "Invalid Request: expected an object with a "
                           "'method' string")]
        method = msg["method"]
        msg_id = msg.get("id")
        is_request = "id" in msg
        params = msg.get("params") or {}
        if not isinstance(params, dict):
            return [_error(msg_id, -32602,
                           "Invalid params: expected an object")] \
                if is_request else []

        if method == "exit":
            self.exit_code = 0 if self.shutdown_requested else 1
            return []
        if method == "initialize":
            self.initialized = True
            folders = params.get("workspaceFolders") or []
            roots = [f["uri"] for f in folders
                     if isinstance(f, dict) and f.get("uri")]
            if params.get("rootUri"):
                roots.append(params["rootUri"])
            elif params.get("rootPath"):
                roots.append(params["rootPath"])
            if roots:
                self.roots = roots
            options = params.get("initializationOptions") or {}
            if isinstance(options, dict):
                registry = options.get("registryDir") or \
                    options.get("registry_dir") or options.get("registry")
                if registry:
                    self.registry_dir = str(registry)
            return [_result(msg_id, {
                "capabilities": {
                    "textDocumentSync": {
                        "openClose": True,
                        "change": 1,  # Full
                        "save": {"includeText": True},
                    },
                    "hoverProvider": True,
                    "completionProvider": {
                        "triggerCharacters": [":", " ", "[", ","],
                    },
                    "definitionProvider": True,
                    "documentFormattingProvider": True,
                    "documentSymbolProvider": True,
                    "workspaceSymbolProvider": True,
                    "renameProvider": {"prepareProvider": True},
                    "codeActionProvider": {
                        "codeActionKinds": ["quickfix"],
                        "resolveProvider": False,
                    },
                    "workspace": {
                        "workspaceFolders": {"supported": True,
                                             "changeNotifications": True},
                    },
                },
                "serverInfo": {"name": SERVER_NAME,
                               "version": __version__},
            })]
        if not self.initialized:
            if is_request:
                return [_error(msg_id, -32002,
                               "Server not initialized: send "
                               "'initialize' first")]
            return []
        if self.shutdown_requested and is_request:
            return [_error(msg_id, -32600,
                           "Invalid Request: server is shutting down")]
        if method == "initialized" or method.startswith("$/"):
            return []
        if method == "shutdown":
            self.shutdown_requested = True
            return [_result(msg_id, None)]

        handler = self._HANDLERS.get(method)
        if handler is not None:
            try:
                return handler(self, msg_id, params)
            except Exception as e:  # a handler bug must not kill the server
                return [_error(msg_id, -32603, f"Internal error: {e}")] \
                    if is_request else []
        if is_request:
            return [_error(msg_id, -32601, f"Method not found: {method}")]
        return []

    # -- text document sync ----------------------------------------------
    def _did_open(self, msg_id, params):
        doc = params.get("textDocument") or {}
        uri, text = doc.get("uri", ""), doc.get("text", "")
        self.documents[uri] = {"text": text,
                               "version": doc.get("version")}
        return [self._publish(uri, text, doc.get("version"))]

    def _did_change(self, msg_id, params):
        doc = params.get("textDocument") or {}
        uri = doc.get("uri", "")
        current = self.documents.get(uri, {"text": "", "version": None})
        text = apply_content_changes(current["text"],
                                     params.get("contentChanges"))
        self.documents[uri] = {"text": text,
                               "version": doc.get("version")}
        return [self._publish(uri, text, doc.get("version"))]

    def _did_save(self, msg_id, params):
        doc = params.get("textDocument") or {}
        uri = doc.get("uri", "")
        text = params.get("text")
        if text is None:
            text = self._text_for(uri)
        if text is None:
            return []
        version = self.documents.get(uri, {}).get("version")
        self.documents[uri] = {"text": text, "version": version}
        return [self._publish(uri, text, version)]

    def _did_close(self, msg_id, params):
        doc = params.get("textDocument") or {}
        uri = doc.get("uri", "")
        self.documents.pop(uri, None)
        return [{"jsonrpc": "2.0",
                 "method": "textDocument/publishDiagnostics",
                 "params": {"uri": uri, "diagnostics": []}}]

    # -- language features -------------------------------------------------
    def _feature(self, msg_id, params, fn, empty):
        doc = params.get("textDocument") or {}
        uri = doc.get("uri", "")
        text = self._text_for(uri)
        if text is None:
            return [_result(msg_id, empty)]
        return [_result(msg_id, fn(text, uri, params.get("position")
                                    or {"line": 0, "character": 0}))]

    def _hover(self, msg_id, params):
        return self._feature(
            msg_id, params,
            lambda text, uri, pos: hover(text, pos, uri,
                                         self.registry_dir, self.roots),
            None)

    def _completion(self, msg_id, params):
        return self._feature(
            msg_id, params,
            lambda text, uri, pos: {
                "isIncomplete": False,
                "items": completions(text, pos, uri, self.registry_dir,
                                     self.roots)},
            {"isIncomplete": False, "items": []})

    def _definition(self, msg_id, params):
        return self._feature(
            msg_id, params,
            lambda text, uri, pos: definition(text, uri, pos,
                                              self.registry_dir,
                                              self.roots),
            None)

    def _prepare_rename(self, msg_id, params):
        return self._feature(
            msg_id, params,
            lambda text, uri, pos: prepare_rename(
                text, pos, uri, self.registry_dir, self.roots),
            None)

    def _rename(self, msg_id, params):
        doc = params.get("textDocument") or {}
        uri = doc.get("uri", "")
        text = self._text_for(uri)
        if text is None:
            return [_error(msg_id, -32602,
                           f"document not open or unreadable: {uri}")]
        try:
            edit = rename(text, uri,
                          params.get("position")
                          or {"line": 0, "character": 0},
                          params.get("newName"),
                          self.registry_dir, self.roots)
        except RenameError as e:
            return [_error(msg_id, -32602, str(e))]
        return [_result(msg_id, edit)]

    def _code_action(self, msg_id, params):
        doc = params.get("textDocument") or {}
        uri = doc.get("uri", "")
        text = self._text_for(uri)
        if text is None:
            return [_result(msg_id, [])]
        context = params.get("context") or {}
        only = context.get("only")
        if only and not any("quickfix".startswith(kind) or
                            kind.startswith("quickfix") for kind in only):
            return [_result(msg_id, [])]
        return [_result(msg_id, code_actions(
            text, uri, params.get("range"),
            context.get("diagnostics"), self.registry_dir, self.roots))]

    def _workspace_symbol(self, msg_id, params):
        documents = {uri: doc["text"]
                     for uri, doc in self.documents.items()}
        return [_result(msg_id, workspace_symbols(
            documents, params.get("query") or "", self.roots,
            self.registry_dir))]

    def _did_change_workspace_folders(self, msg_id, params):
        event = params.get("event") or {}
        for folder in event.get("added") or []:
            if isinstance(folder, dict) and folder.get("uri") \
                    and folder["uri"] not in self.roots:
                self.roots.append(folder["uri"])
        removed = {f.get("uri") for f in event.get("removed") or []
                   if isinstance(f, dict)}
        self.roots = [r for r in self.roots if r not in removed]
        return []

    def _formatting(self, msg_id, params):
        doc = params.get("textDocument") or {}
        text = self._text_for(doc.get("uri", ""))
        return [_result(msg_id,
                        formatting_edits(text) if text is not None else [])]

    def _document_symbol(self, msg_id, params):
        doc = params.get("textDocument") or {}
        text = self._text_for(doc.get("uri", ""))
        return [_result(msg_id,
                        document_symbols(text) if text is not None else [])]

    _HANDLERS = {
        "textDocument/didOpen": _did_open,
        "textDocument/didChange": _did_change,
        "textDocument/didSave": _did_save,
        "textDocument/didClose": _did_close,
        "textDocument/hover": _hover,
        "textDocument/completion": _completion,
        "textDocument/definition": _definition,
        "textDocument/formatting": _formatting,
        "textDocument/documentSymbol": _document_symbol,
        "textDocument/prepareRename": _prepare_rename,
        "textDocument/rename": _rename,
        "textDocument/codeAction": _code_action,
        "workspace/symbol": _workspace_symbol,
        "workspace/didChangeWorkspaceFolders":
            _did_change_workspace_folders,
    }


# --------------------------------------------------------------------------
# Framing / stdio transport
# --------------------------------------------------------------------------

def read_message(stream):
    """Read one Content-Length-framed JSON-RPC message from a binary
    stream. Returns a dict, or None at clean EOF. Raises ValueError on
    malformed headers or JSON."""
    content_length = None
    while True:
        line = stream.readline()
        if not line:
            return None  # EOF (before or between messages)
        line = line.strip()
        if not line:
            if content_length is not None:
                break
            continue  # tolerate leading blank lines
        name, sep, value = line.partition(b":")
        if not sep:
            raise ValueError(f"malformed LSP header: {line!r}")
        if name.strip().lower() == b"content-length":
            try:
                content_length = int(value.strip())
            except ValueError:
                raise ValueError(
                    f"invalid Content-Length: {value.strip()!r}")
            if content_length < 0 or content_length > 8 * 1024 * 1024:
                raise ValueError(
                    f"Content-Length out of bounds: {content_length}")
        # Content-Type and other headers are accepted and ignored.
    body = b""
    while len(body) < content_length:
        chunk = stream.read(content_length - len(body))
        if not chunk:
            return None  # EOF mid-message: client went away
        body += chunk
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ValueError(f"invalid JSON in LSP message: {e}")


def write_message(stream, msg):
    """Write one Content-Length-framed JSON-RPC message; flushes."""
    body = json.dumps(msg).encode("utf-8")
    stream.write(f"Content-Length: {len(body)}\r\n\r\n".encode("ascii"))
    stream.write(body)
    stream.flush()


def serve_stdio(stdin=None, stdout=None, server=None):
    """Framed JSON-RPC loop over stdio. Returns the process exit code:
    0 if the client shut down cleanly before exit/EOF, else 1."""
    stdin = stdin if stdin is not None else sys.stdin.buffer
    stdout = stdout if stdout is not None else sys.stdout.buffer
    if hasattr(stdin, "buffer"):
        stdin = stdin.buffer
    if hasattr(stdout, "buffer"):
        stdout = stdout.buffer
    server = server or LanguageServer()
    while server.exit_code is None:
        try:
            msg = read_message(stdin)
        except ValueError as e:
            write_message(stdout, _error(None, -32700, f"Parse error: {e}"))
            continue
        if msg is None:
            break
        for outgoing in server.handle_message(msg):
            write_message(stdout, outgoing)
    if server.exit_code is not None:
        return server.exit_code
    return 0 if server.shutdown_requested else 1


def main(argv=None):
    """Entry point for `python3 -m whole.lsp` / CLI 'lsp' wiring."""
    ap = argparse.ArgumentParser(
        prog="whole lsp",
        description="Whole language server (LSP over stdio).")
    ap.add_argument("--stdio", action="store_true",
                    help="serve over stdio (the only transport; "
                         "accepted for editor compatibility)")
    ap.add_argument("--registry", default=None,
                    help="registry directory for `use` expansion "
                         "(default: discovered beside the file / "
                         "workspace root, else ./registry)")
    args = ap.parse_args(argv)
    return serve_stdio(server=LanguageServer(
        registry_dir=args.registry))


if __name__ == "__main__":
    raise SystemExit(main())
