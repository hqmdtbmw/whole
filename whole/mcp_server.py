"""Whole MCP server: the agent interface to the Whole compiler.

Transport: JSON-RPC 2.0, newline-delimited, over stdio (MCP protocol
2024-11-05). Zero dependencies, Python stdlib only.

Run it with either of:
    python3 -m whole.mcp_server
    python3 -m whole mcp          (once the CLI wires this module in)

Design intent: the reasoning lives in the compiler, so even the smallest
model can author a whole product. Every tool returns structured JSON
(diagnostics carry code/node/impact/repair), patches are proposed and
re-checked before anything is written, and ``whole_build`` refuses
fragments exactly like the CLI does.

``handle_message(msg)`` is a pure dispatch function (dict in, dict or
None out) so it can be unit-tested without a transport. ``serve_stdio``
is the thin loop around it.
"""
import json
import math
import os
import re
import sys
import tempfile

from . import __version__
from .checker import check, errors
from .generator import manifests, web_app
from .parser import KINDS, ParseError, parse
from .security import safe_join
from .simulator import simulate

PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "whole"

# Oversized-input caps: source, files on disk and one stdio line.
MAX_SOURCE_BYTES = 1024 * 1024
MAX_LINE_BYTES = 2 * 1024 * 1024

_FIELD_NAME_RE = re.compile(r"^[a-z_][\w]*$")
_NODE_NAME_RE = re.compile(r"^[A-Za-z_][\w]*$")
_BLOCK_HEADER_RE = re.compile(
    r"^(\s*)(\w+)\s+([A-Za-z_][\w]*)(?:\s+extends\s+([A-Za-z_][\w]*))?\s*(\{)?\s*$"
)


# --------------------------------------------------------------------------
# Tool catalogue (tools/list)
# --------------------------------------------------------------------------

def _schema(properties, required=()):
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


_STR = {"type": "string"}
_PATH = {"type": "string", "description": "Path to a .whole file."}
_SOURCE = {"type": "string", "description": "Inline .whole source text."}
_NODE = {
    "type": "string",
    "description": "Node to patch: 'kind:Name', 'kind Name', or bare 'Name'.",
}
_VALUE = {
    "description": "Field value: a string, a number, a boolean, or a list "
                   "of strings (rendered as [a, b]). Strings containing "
                   "spaces are quoted automatically.",
}

TOOLS = [
    {
        "name": "whole_read_graph",
        "description": "Parse a .whole file (or inline source) and return the "
                       "canonical graph JSON {version, nodes[]}.",
        "inputSchema": _schema({"path": _PATH, "source": _SOURCE}),
    },
    {
        "name": "whole_check",
        "description": "Run the scope checker on a .whole file or inline "
                       "source. Returns all diagnostics (each with code, "
                       "node, impact, repair) plus error/warning counts. "
                       "Fix one error at a time using its repair, then "
                       "re-check.",
        "inputSchema": _schema({"path": _PATH, "source": _SOURCE}),
    },
    {
        "name": "whole_diagnostics",
        "description": "Like whole_check but returns ONLY the errors, each "
                       "with its repair — the minimal fix-list for a small "
                       "model. Warnings are counted, not listed.",
        "inputSchema": _schema({"path": _PATH, "source": _SOURCE}),
    },
    {
        "name": "whole_propose_patch",
        "description": "Patch one field inside one block of inline source "
                       "WITHOUT writing any file: replaces the field if it "
                       "exists, inserts it before the closing brace if "
                       "missing, or appends a new block when node is "
                       "'kind:Name'/'kind Name' and does not exist yet. "
                       "Returns the patched source plus fresh diagnostics "
                       "so you can verify the fix before applying it.",
        "inputSchema": _schema(
            {"source": _SOURCE, "node": _NODE, "node_id": _NODE,
             "field": dict(_STR, description="Field name, snake_case."),
             "value": _VALUE},
            required=["source", "field", "value"],
        ),
    },
    {
        "name": "whole_apply_patch",
        "description": "Apply one field patch to a .whole file on disk and "
                       "return fresh diagnostics. Sandboxed to "
                       "WHOLE_MCP_ROOT (default: current directory); "
                       "paths escaping the root are refused and the "
                       "file is left unchanged. Prefer "
                       "whole_propose_patch first to preview the result.",
        "inputSchema": _schema(
            {"path": _PATH, "node": _NODE, "node_id": _NODE,
             "field": dict(_STR, description="Field name, snake_case."),
             "value": _VALUE},
            required=["path", "field", "value"],
        ),
    },
    {
        "name": "whole_simulate",
        "description": "Run the simulation twin over a .whole file or inline "
                       "source: synthetic scenarios verify journeys, "
                       "invariants, failure branches and lifecycle before "
                       "anything ships. Returns per-scenario pass/fail.",
        "inputSchema": _schema({"path": _PATH, "source": _SOURCE}),
    },
    {
        "name": "whole_build",
        "description": "Build a .whole file into index.html + app.css/app.js + manifests.json "
                       "+ graph.json in the output directory. Refuses (and "
                       "writes nothing) when the checker reports errors; "
                       "the diagnostics say exactly what to repair.",
        "inputSchema": _schema(
            {"path": _PATH, "source": _SOURCE,
             "out": dict(_STR, description="Output directory (default 'dist').")},
        ),
    },
    {
        "name": "whole_views",
        "description": "List declared views/algorithms/computed fields for a "
                       ".whole source, or evaluate one view over supplied "
                       "records (view + records arguments).",
        "inputSchema": _schema({"path": _PATH, "source": _SOURCE,
                                "view": _STR}),
    },
    {
        "name": "whole_algorithm",
        "description": "Run a declared algorithm capability (e.g. swiss "
                       "pairing) with contract checking; inputs as JSON.",
        "inputSchema": _schema({"path": _PATH, "source": _SOURCE,
                                "algorithm": _STR}),
    },
    {
        "name": "whole_author_guide",
        "description": "Return the Whole authoring guide (AGENTS.md): grammar, "
                       "required fields per construct, checker rules, the "
                       "check-repair workflow and a worked example. Load "
                       "this before authoring any .whole program.",
        "inputSchema": _schema({}),
    },
]

_TOOL_NAMES = {t["name"] for t in TOOLS}


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def _tool_result(payload, is_error=False):
    """MCP tool result: text content, JSON-encoded unless already text."""
    text = payload if isinstance(payload, str) else json.dumps(payload, indent=2)
    return {"content": [{"type": "text", "text": text}], "isError": bool(is_error)}


def _tool_error(message, repair=None):
    payload = {"ok": False, "error": message}
    if repair:
        payload["repair"] = repair
    return _tool_result(payload, is_error=True)


def _mcp_root():
    return os.path.realpath(os.environ.get("WHOLE_MCP_ROOT") or os.getcwd())


def _inside(path, root):
    return path == root or path.startswith(root + os.sep)


def _sandboxed_path(path, allow_temp=False):
    """Resolve ``path`` inside WHOLE_MCP_ROOT (default cwd) or raise.

    ``allow_temp`` (reads and build output) also permits the system
    temp directory, where agents legitimately stage files; writes via
    apply_patch stay root-only. Symlinks are resolved before the
    check, so a link inside the root pointing out is refused.
    """
    if not isinstance(path, str) or not path or "\x00" in path:
        raise ValueError("path must be a non-empty string")
    root = _mcp_root()
    if os.path.isabs(path):
        resolved = os.path.realpath(path)
        if _inside(resolved, root):
            return resolved
        if allow_temp and _inside(
                resolved, os.path.realpath(tempfile.gettempdir())):
            return resolved
        raise ValueError(f"path escapes sandbox root {root}: {path!r}")
    return str(safe_join(root, path))


def _load_source(args):
    """Return (source, error_result). Exactly one of the two is not None.

    Paths are sandboxed exactly like apply_patch (root, or temp for
    reads) and must name a .whole file: an agent tool must not become
    an arbitrary-file-read oracle (/etc/passwd, ~/.ssh/...).
    """
    source = args.get("source")
    if isinstance(source, str) and source.strip():
        if len(source.encode("utf-8")) > MAX_SOURCE_BYTES:
            return None, _tool_error(
                "source too large (1MB cap)",
                "Split the product or pass a .whole path instead.")
        return source, None
    path = args.get("path")
    if isinstance(path, str) and path:
        try:
            resolved = _sandboxed_path(path, allow_temp=True)
        except ValueError as e:
            return None, _tool_error(
                str(e),
                "Set WHOLE_MCP_ROOT to the workspace the agent may "
                "read, and pass a .whole path inside it.")
        if not resolved.endswith(".whole"):
            return None, _tool_error(
                "path must name a .whole file",
                "Pass a .whole path, or inline 'source' instead.")
        try:
            if os.path.getsize(resolved) > MAX_SOURCE_BYTES:
                return None, _tool_error("file too large (1MB cap)")
            with open(resolved, encoding="utf-8") as f:
                return f.read(MAX_SOURCE_BYTES + 1), None
        except OSError as e:
            return None, _tool_error(
                f"cannot read {path!r}: {e.strerror or e}",
                "Pass an existing .whole path, or inline 'source' instead.")
    return None, _tool_error(
        "missing argument: pass 'path' (a .whole file) or 'source' (inline text)",
        "Retry with {\"path\": \"examples/barbershop.whole\"} or {\"source\": \"...\"}.")


def _parse_and_check(source):
    """Return (graph_or_None, diagnostics). Parse failures become W000."""
    try:
        graph = parse(source)
    except ParseError as e:
        return None, [e.diagnostic()]
    return graph, check(graph)


def _check_payload(diags):
    errs = errors(diags)
    return {
        "ok": not errs,
        "error_count": len(errs),
        "warning_count": len(diags) - len(errs),
        "diagnostics": diags,
    }


# --------------------------------------------------------------------------
# Patching (line editing over the canonical text projection)
# --------------------------------------------------------------------------

def format_value(value):
    """Render a JSON value in .whole field syntax.

    list -> [a, b]; string with spaces/specials -> "quoted"; bare word,
    number and boolean stay bare.
    """
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(format_value(v) for v in value) + "]"
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return '""'
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("value must be a finite number")
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, dict):
        raise ValueError(
            "value must be a string, number, boolean or list of those")
    text = str(value)
    if text and re.fullmatch(r"[A-Za-z0-9_][\w.\-/]*", text):
        return text
    return json.dumps(text)


def _split_node_spec(spec):
    """'entity:Booking' / 'entity Booking' -> ('entity', 'Booking');
    bare 'Booking' -> (None, 'Booking')."""
    if not isinstance(spec, str) or not spec.strip():
        return None, None
    spec = spec.strip()
    if ":" in spec:
        kind, _, name = spec.partition(":")
        return kind.strip() or None, name.strip() or None
    parts = spec.split()
    if len(parts) == 2:
        return parts[0], parts[1]
    return None, spec


def propose_patch(source, node_spec, field, value):
    """Patch one field in .whole source text.

    Returns (patched_source, action, node_id) or raises ValueError with a
    repair-oriented message. Actions: 'replaced', 'inserted',
    'expanded_block' (brace-less block gained braces), 'created_block'.
    Replacing touches the first occurrence of the field; repeated keys
    (e.g. several invariant lines) beyond the first are left untouched.
    """
    if not isinstance(source, str) or len(
            source.encode("utf-8")) > MAX_SOURCE_BYTES:
        raise ValueError("source must be a string of at most 1MB")
    if not isinstance(field, str) or not _FIELD_NAME_RE.match(field):
        raise ValueError(
            f"invalid field name {field!r}; fields are snake_case, "
            "e.g. 'offline', 'safe_default'")
    kind, name = _split_node_spec(node_spec)
    if name is not None and not _NODE_NAME_RE.match(name):
        raise ValueError(f"invalid node name {name!r}; names are PascalCase identifiers")
    if kind is not None and kind not in KINDS:
        raise ValueError(
            f"unknown construct {kind!r}; valid kinds: {sorted(KINDS)}")

    lines = source.splitlines()
    field_line = f"  {field}: {format_value(value)}"
    field_re = re.compile(r"^\s*" + re.escape(field) + r"\s*:")

    # Locate candidate blocks: (kind, name, header_index, has_brace)
    blocks = []
    in_block = False
    for i, raw in enumerate(lines):
        stripped = raw.strip()
        if in_block:
            if stripped == "}":
                in_block = False
            continue
        m = _BLOCK_HEADER_RE.match(raw)
        if m and m.group(2) in KINDS:
            blocks.append((m.group(2), m.group(3), i, bool(m.group(5))))
            in_block = bool(m.group(5))

    target = None
    if name is not None:
        for b in blocks:
            if b[1] == name and (kind is None or b[0] == kind):
                target = b
                break
    else:
        # No node given: unambiguous only if exactly one block already
        # carries the field, or there is a single block in total.
        carriers = []
        for b in blocks:
            if not b[3]:
                continue
            for raw in lines[b[2] + 1:]:
                if raw.strip() == "}":
                    break
                if field_re.match(raw):
                    carriers.append(b)
                    break
        if len(carriers) == 1:
            target = carriers[0]
        elif len(blocks) == 1:
            target = blocks[0]
        else:
            known = ", ".join(f"{k}:{n}" for k, n, _, _ in blocks) or "(none)"
            raise ValueError(
                "node is required: the field does not identify one block. "
                f"Pass node as 'kind:Name'. Blocks present: {known}")

    if target is None:
        if kind is None or name is None:
            known = ", ".join(f"{k}:{n}" for k, n, _, _ in blocks) or "(none)"
            raise ValueError(
                f"node {node_spec!r} not found and no kind given to create it. "
                f"Pass node as 'kind:Name' to append a new block. "
                f"Blocks present: {known}")
        block_text = f"{kind} {name} {{\n{field_line}\n}}"
        patched = source.rstrip("\n")
        patched = (patched + "\n\n" + block_text + "\n") if patched else block_text + "\n"
        return patched, "created_block", f"{kind}:{name}"

    b_kind, b_name, header_i, has_brace = target
    node_id = f"{b_kind}:{b_name}"
    if not has_brace:
        header = lines[header_i].rstrip()
        lines[header_i:header_i + 1] = [header + " {", field_line, "}"]
        return "\n".join(lines) + "\n", "expanded_block", node_id

    close_i = None
    for i in range(header_i + 1, len(lines)):
        if lines[i].strip() == "}":
            close_i = i
            break
        if field_re.match(lines[i]):
            lines[i] = field_line
            return "\n".join(lines) + "\n", "replaced", node_id
    if close_i is None:
        raise ValueError(
            f"block {node_id} is unclosed; add a closing '}}' line first")
    lines.insert(close_i, field_line)
    return "\n".join(lines) + "\n", "inserted", node_id


# --------------------------------------------------------------------------
# Tool implementations
# --------------------------------------------------------------------------

def _tool_read_graph(args):
    source, err = _load_source(args)
    if err:
        return err
    graph, diags = _parse_and_check(source)
    if graph is None:
        return _tool_result(_check_payload(diags), is_error=True)
    return _tool_result(graph)


def _tool_check(args):
    source, err = _load_source(args)
    if err:
        return err
    _, diags = _parse_and_check(source)
    payload = _check_payload(diags)
    return _tool_result(payload, is_error=not payload["ok"])


def _tool_diagnostics(args):
    source, err = _load_source(args)
    if err:
        return err
    _, diags = _parse_and_check(source)
    errs = errors(diags)
    payload = {
        "ok": not errs,
        "error_count": len(errs),
        "warning_count": len(diags) - len(errs),
        "errors": errs,  # each carries code, node, impact, repair
    }
    return _tool_result(payload, is_error=not payload["ok"])


def _patch_payload(patched, action, node_id, field):
    _, diags = _parse_and_check(patched)
    payload = _check_payload(diags)
    payload.update({
        "source": patched,
        "patched_source": patched,
        "action": action,
        "node": node_id,
        "field": field,
    })
    return payload


def _tool_propose_patch(args):
    source = args.get("source")
    if not isinstance(source, str):
        return _tool_error("missing argument: 'source' (inline .whole text) is required",
                           "Pass the current source; nothing is written to disk.")
    if len(source.encode("utf-8")) > MAX_SOURCE_BYTES:
        return _tool_error("source too large (1MB cap)")
    if "field" not in args or "value" not in args:
        return _tool_error("missing argument: 'field' and 'value' are required",
                           "Example: {\"node\": \"journey:Book\", \"field\": "
                           "\"offline\", \"value\": \"queue and reconcile\"}.")
    node_spec = args.get("node_id") or args.get("node")
    try:
        patched, action, node_id = propose_patch(
            source, node_spec, args["field"], args["value"])
    except ValueError as e:
        return _tool_error(str(e))
    payload = _patch_payload(patched, action, node_id, args["field"])
    return _tool_result(payload, is_error=False)


def _tool_apply_patch(args):
    path = args.get("path")
    if not isinstance(path, str) or not path:
        return _tool_error("missing argument: 'path' is required",
                           "Pass the .whole file to patch in place.")
    try:
        path = _sandboxed_path(path)
    except ValueError as e:
        return _tool_error(
            str(e) + " (file left unchanged)",
            "Set WHOLE_MCP_ROOT to the workspace the agent may modify, "
            "and pass a path inside it.")
    if not path.endswith(".whole"):
        return _tool_error("path must name a .whole file (file left unchanged)")
    if "field" not in args or "value" not in args:
        return _tool_error("missing argument: 'field' and 'value' are required")
    try:
        if os.path.getsize(path) > MAX_SOURCE_BYTES:
            return _tool_error("file too large (1MB cap; file left unchanged)")
        with open(path, encoding="utf-8") as f:
            source = f.read()
    except OSError as e:
        return _tool_error(f"cannot read {path!r}: {e.strerror or e}")
    node_spec = args.get("node") or args.get("node_id")
    try:
        patched, action, node_id = propose_patch(
            source, node_spec, args["field"], args["value"])
    except ValueError as e:
        return _tool_error(str(e) + " (file left unchanged)")
    try:
        # Atomic replace in the same directory: a crash or a racing
        # reader never sees a truncated .whole file, and the target
        # symlink (already refused if it escapes) is not followed
        # through a second open.
        fd, tmp_path = tempfile.mkstemp(
            prefix=".whole-patch-", dir=os.path.dirname(path))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(patched)
            try:
                os.chmod(tmp_path, os.stat(path).st_mode & 0o777)
            except OSError:
                pass
            os.replace(tmp_path, path)
        except BaseException:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise
    except OSError as e:
        return _tool_error(f"cannot write {path!r}: {e.strerror or e}")
    payload = _patch_payload(patched, action, node_id, args["field"])
    payload["path"] = path
    payload["written"] = True
    return _tool_result(payload)


def _tool_simulate(args):
    source, err = _load_source(args)
    if err:
        return err
    graph, diags = _parse_and_check(source)
    if graph is None:
        return _tool_result(_check_payload(diags), is_error=True)
    results = simulate(graph)
    passed = sum(1 for r in results if r.get("passed"))
    payload = {
        "ok": passed == len(results),
        "passed": passed,
        "failed": len(results) - passed,
        "results": results,
        "diagnostics": diags,
        "error_count": len(errors(diags)),
    }
    return _tool_result(payload, is_error=not payload["ok"])


def _tool_build(args):
    source, err = _load_source(args)
    if err:
        return err
    out = args.get("out") or "dist"
    if not isinstance(out, str):
        return _tool_error("'out' must be a directory path string")
    try:
        out = _sandboxed_path(out, allow_temp=True)
    except ValueError as e:
        return _tool_error(
            str(e) + " (nothing written)",
            "Build into a directory inside WHOLE_MCP_ROOT (or temp).")
    if out == _mcp_root():
        return _tool_error(
            "refusing to build into the sandbox root itself; "
            "pass an output subdirectory such as 'dist'")
    graph, diags = _parse_and_check(source)
    payload = _check_payload(diags)
    if graph is None or payload["error_count"]:
        payload.update({"built": False, "out": out, "files": []})
        return _tool_result(payload, is_error=True)
    try:
        os.makedirs(out, exist_ok=True)
        for filename in ("index.html", "app.css", "app.js",
                         "manifests.json", "graph.json",
                         "asset-manifest.json"):
            if os.path.islink(os.path.join(out, filename)):
                raise ValueError(
                    f"refusing to write through symlink {filename}")
        from .assets import write_external_build
        summary = write_external_build(
            graph, out,
            single_file=bool(args.get("single_file")))
        written = [os.path.join(out, name)
                   for name in summary["files"]]
    except Exception as e:  # generator/IO failure: report, never crash the server
        return _tool_error(f"build failed: {e}",
                           "Check the graph with whole_check and retry.")
    payload.update({
        "built": True,
        "out": out,
        "files": written,
        "node_count": len(graph["nodes"]),
    })
    return _tool_result(payload)


_FALLBACK_GUIDE = """# Whole authoring guide (summary)

Whole is a whole-product graph language: one .whole file declares the
product, actors, entities, operations, journeys, design, surfaces,
policies and unknowns. The compiler refuses fragments.

Workflow: declare scope first (product outcome/targets), then actors,
entities (fields/lifecycle/invariant/privacy), operations
(actor/input/effect/failure), journeys (steps/empty/error/offline),
design (palette/type/voice/motion — defaults do not compile), surfaces
(journeys/design) and policies. Record undecided scope as
unknown blocks with blocks/question. Run whole_check, apply one
diagnostic's repair at a time via whole_propose_patch, re-check until
0 errors, then whole_simulate and whole_build.

(The full AGENTS.md was not found next to the whole package.)
"""


def _tool_author_guide(args):
    guide_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "AGENTS.md")
    try:
        with open(guide_path, encoding="utf-8") as f:
            return _tool_result(f.read())
    except OSError:
        return _tool_result(_FALLBACK_GUIDE)


def _tool_views(args):
    source, err = _load_source(args)
    if err:
        return err
    graph, diags = _parse_and_check(source)
    if graph is None:
        return _tool_result(_check_payload(diags), is_error=True)
    from . import query as _query
    language = _query.language_manifests(graph)
    view_name = args.get("view")
    if view_name and isinstance(args.get("records"), list):
        views = {v["name"]: v for v in
                 _query.constructs_from_graph(graph)["views"]}
        view = views.get(view_name)
        if view is None:
            return _tool_error(f"no declared view {view_name!r}",
                               f"Declared: {sorted(views)}")
        return _tool_result(_query.evaluate_view_result(
            view, args["records"], args.get("params") or {}))
    return _tool_result(language)


def _tool_algorithm(args):
    from . import query as _query
    name = args.get("algorithm") or "swiss"
    inputs = args.get("inputs") if isinstance(args.get("inputs"), dict) else {}
    if args.get("source") or args.get("path"):
        source, err = _load_source(args)
        if err:
            return err
        graph, diags = _parse_and_check(source)
        if graph is None:
            return _tool_result(_check_payload(diags), is_error=True)
        algos = {a["name"]: a for a in
                 _query.constructs_from_graph(graph)["algorithms"]}
        algo = algos.get(name)
        if algo is None:
            return _tool_error(f"no declared algorithm {name!r}",
                               f"Declared: {sorted(algos)}")
        return _tool_result(_query.run_algorithm(algo, inputs))
    return _tool_result(_query.run_algorithm(name, inputs))


_TOOL_IMPL = {
    "whole_read_graph": _tool_read_graph,
    "whole_check": _tool_check,
    "whole_diagnostics": _tool_diagnostics,
    "whole_propose_patch": _tool_propose_patch,
    "whole_apply_patch": _tool_apply_patch,
    "whole_simulate": _tool_simulate,
    "whole_build": _tool_build,
    "whole_views": _tool_views,
    "whole_algorithm": _tool_algorithm,
    "whole_author_guide": _tool_author_guide,
}


# --------------------------------------------------------------------------
# JSON-RPC dispatch
# --------------------------------------------------------------------------

def _response(msg_id, result):
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _error_response(msg_id, code, message):
    return {"jsonrpc": "2.0", "id": msg_id,
            "error": {"code": code, "message": message}}


def handle_message(msg):
    """Dispatch one JSON-RPC message. Returns a response dict, or None
    for notifications (which must not be answered)."""
    if not isinstance(msg, dict) or not isinstance(msg.get("method"), str):
        return _error_response(
            msg.get("id") if isinstance(msg, dict) else None,
            -32600, "Invalid Request: expected an object with a 'method' string")
    method = msg["method"]
    msg_id = msg.get("id")
    params = msg.get("params") or {}
    if not isinstance(params, dict):
        return _error_response(msg_id, -32602, "Invalid params: expected an object")

    if method.startswith("notifications/"):
        return None
    if method == "initialize":
        return _response(msg_id, {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": __version__},
        })
    if method == "ping":
        return _response(msg_id, {})
    if method == "tools/list":
        return _response(msg_id, {"tools": TOOLS})
    if method == "tools/call":
        name = params.get("name")
        if name not in _TOOL_NAMES:
            return _error_response(
                msg_id, -32602,
                f"Unknown tool {name!r}; available: {sorted(_TOOL_NAMES)}")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            return _error_response(msg_id, -32602,
                                   "Invalid params: 'arguments' must be an object")
        try:
            return _response(msg_id, _TOOL_IMPL[name](arguments))
        except Exception as e:  # a tool bug must not kill the server
            return _response(msg_id, _tool_error(f"internal tool error: {e}"))
    return _error_response(msg_id, -32601, f"Method not found: {method}")


def serve_stdio(stdin=None, stdout=None):
    """Newline-delimited JSON-RPC loop over stdio (the MCP transport)."""
    stdin = stdin if stdin is not None else sys.stdin
    stdout = stdout if stdout is not None else sys.stdout
    while True:
        line = stdin.readline(MAX_LINE_BYTES + 2)
        if not line:
            break
        if len(line) > MAX_LINE_BYTES and not line.endswith("\n"):
            # Drain the rest of the oversized line, then refuse it:
            # one message must not exhaust memory.
            while True:
                chunk = stdin.readline(MAX_LINE_BYTES + 2)
                if not chunk or chunk.endswith("\n"):
                    break
            response = _error_response(
                None, -32600, "Invalid Request: message too large")
            stdout.write(json.dumps(response) + "\n")
            stdout.flush()
            continue
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as e:
            response = _error_response(None, -32700, f"Parse error: {e}")
        else:
            try:
                response = handle_message(msg)
            except Exception as e:
                response = _error_response(
                    msg.get("id") if isinstance(msg, dict) else None,
                    -32603, f"Internal error: {e}")
        if response is not None:
            stdout.write(json.dumps(response) + "\n")
            stdout.flush()
    return 0


def main(argv=None):
    """Entry point for `python3 -m whole.mcp_server` / CLI 'mcp' wiring."""
    return serve_stdio()


if __name__ == "__main__":
    raise SystemExit(main())
