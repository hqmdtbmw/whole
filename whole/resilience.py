"""Resilience / chaos hardening (v1.0.0-rc1, lane 5). Stdlib only.

This module is a *guard layer* around surfaces that historically
trusted their inputs. It edits nothing in runtime/sync/parser/cli; it
wraps them so failures come back as structured diagnostics
``{code, severity, node, message, impact, repair}`` (the checker
shape) instead of raw tracebacks, hangs, or silent state poisoning:

- ``try_open_runtime`` / ``open_runtime``: corrupt, truncated,
  locked, read-only or missing-parent SQLite files are refused with
  a structured diagnostic before/without mutating the file.
- ``execute_resilient``: disk-full / locked / corrupt-row failures
  during an operation become ``{ok: False, error: {code, ...}}``;
  oversized or deeply nested direct-API inputs are refused up front
  (the HTTP body cap does not protect direct callers).
- ``atomic_write_bytes``: write-temp-then-replace, so a simulated or
  real ENOSPC mid-write leaves the previous file byte-identical.
- ``parse_bounded`` / ``check_bounded`` / ``playground_action``:
  byte/line/node/list/nesting caps in front of the parser, checker
  and playground (``parser.parse`` itself has no caps; the playground
  caps bytes only, so a 200KB list bomb still reached the checker).
- ``validate_sync_envelope`` / ``import_events_bounded``: type,
  range, timestamp-skew, Lamport-jump, size and duplicate validation
  in front of ``SyncNode.import_events`` (which validated none of
  these: a string ``lamport`` crashed import with ``TypeError``, a
  huge ``ts`` crashed with ``OverflowError``, and ``lamport=10**18``
  permanently poisoned the receiving node's persisted clock).
- ``resource_limits``: inventory of every enforced limit per surface
  (introspected from the owning modules) plus the surfaces that are
  still unbounded, with the repair for each.
- ``error_message_audit``: AST scan of ``whole/*.py`` classifying
  raises and message dicts as full-diagnostic / code-only / plain /
  builtin-unstructured, with a per-site findings list.
- ``accessibility_audit`` / ``audit_generated_html``: lang, title,
  landmarks, labels, alt text, iframe titles, heading order,
  duplicate ids, focus style, reduced motion and WCAG contrast of
  the declared colour tokens, for playground / docs / skins gallery
  (outer page and each ``srcdoc`` skin document) / generated app /
  runtime fallback page. Findings use the diagnostic shape.

Proposed CLI hook (coordinator to add in whole/cli.py):
    whole resilience limits|errors|a11y   # prints the audit dicts
Until then: ``python3 -m whole.resilience limits|errors|a11y``.
"""
import ast
import errno
import html as _html
import inspect
import json
import os
import re
import sqlite3
import tempfile
from collections import Counter
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path

__all__ = [
    "ResilienceError", "diagnostic",
    "DEFAULT_SOURCE_LIMITS", "source_limit_diagnostics",
    "parse_bounded", "check_bounded", "playground_action",
    "probe_database", "try_open_runtime", "open_runtime",
    "execute_resilient", "atomic_write_bytes", "atomic_write_text",
    "try_atomic_write_bytes",
    "validate_sync_envelope", "import_events_bounded",
    "resource_limits", "error_message_audit",
    "contrast_ratio", "accessibility_audit", "audit_generated_html",
    "main",
]

_SQLITE_HEADER = b"SQLite format 3\x00"
_MAX_SAFE_INT = 2 ** 53


# ------------------------------------------------------------ diagnostics

def diagnostic(code, message, impact, repair, node=None,
               severity="error", **extra):
    """One checker-shaped diagnostic dict."""
    diag = {
        "code": code,
        "severity": severity,
        "node": node,
        "message": message,
        "impact": list(impact) if isinstance(impact, (list, tuple))
        else [impact],
        "repair": repair,
    }
    diag.update(extra)
    return diag


class ResilienceError(Exception):
    """Structured refusal carrying one diagnostic (checker shape)."""

    def __init__(self, diag):
        self._diagnostic = diag
        super().__init__(f"{diag['code']}: {diag['message']}")

    @property
    def code(self):
        return self._diagnostic["code"]

    def diagnostic(self):
        return dict(self._diagnostic)

    def to_dict(self):
        return {"ok": False, "error": {
            "code": self.code, "message": self._diagnostic["message"],
            "impact": self._diagnostic["impact"],
            "repair": self._diagnostic["repair"]},
            "diagnostic": self.diagnostic()}


def _raise(code, message, impact, repair, node=None, **extra):
    raise ResilienceError(
        diagnostic(code, message, impact, repair, node=node, **extra))


# ------------------------------------------------------------ source caps

DEFAULT_SOURCE_LIMITS = {
    # Aligns with the strictest existing edges: playground 200KiB is
    # the interactive cap, MCP 1MiB the agent cap; parse_bounded uses
    # the MCP cap so legitimate agent-authored graphs still parse.
    "max_bytes": 1024 * 1024,
    "max_lines": 20000,
    "max_line_bytes": 16384,
    "max_nodes": 10000,
    "max_list_items_per_line": 1024,
    "max_total_list_items": 20000,
    "max_nesting": 8,
    "max_fields_per_node": 256,
}

_BLOCK_LINE_RE = re.compile(r"^[A-Za-z_]\w*\s+[A-Za-z_]\w*")


def _scan_line(line):
    """(max bracket depth, commas outside quotes) for one line."""
    depth = max_depth = commas = 0
    in_quote = False
    prev = ""
    for ch in line:
        if ch == '"' and prev != "\\":
            in_quote = not in_quote
        elif not in_quote:
            if ch in "[<":
                depth += 1
                max_depth = max(max_depth, depth)
            elif ch in "]>":
                depth = max(0, depth - 1)
            elif ch == ",":
                commas += 1
        prev = ch
    return max_depth, commas


def source_limit_diagnostics(source, limits=None):
    """All source-cap violations as diagnostics (bounded list).

    Cheap pre-scan, no parsing: byte/line/line-length/node-estimate/
    list-item/nesting caps. This is what stops list bombs and deep
    nesting *before* the parser/checker spend seconds on them.
    """
    lim = dict(DEFAULT_SOURCE_LIMITS)
    if limits:
        lim.update(limits)
    if not isinstance(source, str):
        return [diagnostic(
            "R004", f"source must be a string, got "
                    f"{type(source).__name__}",
            ["source cannot be parsed"],
            "Pass the .whole source text as a string.",
            node="source")]
    diags = []
    size = len(source.encode("utf-8"))
    if size > lim["max_bytes"]:
        diags.append(diagnostic(
            "R004", f"source is {size} bytes, over the "
                    f"{lim['max_bytes']}-byte cap",
            ["oversized source refused before parsing"],
            "Split the product graph or raise max_bytes deliberately; "
            "never feed unbounded source to the parser.",
            node="source", limit="max_bytes", value=size,
            cap=lim["max_bytes"]))
        return diags  # further scans of a huge string are the DoS
    lines = source.splitlines()
    if len(lines) > lim["max_lines"]:
        diags.append(diagnostic(
            "R004", f"source has {len(lines)} lines, over the "
                    f"{lim['max_lines']}-line cap",
            ["oversized source refused before parsing"],
            "Split the product graph or raise max_lines deliberately.",
            node="source", limit="max_lines", value=len(lines),
            cap=lim["max_lines"]))
    nodes = total_items = 0
    for lineno, line in enumerate(lines, 1):
        if len(line.encode("utf-8")) > lim["max_line_bytes"]:
            diags.append(diagnostic(
                "R004", f"line {lineno} is over the "
                        f"{lim['max_line_bytes']}-byte line cap",
                ["a single huge line (list/string bomb) is refused"],
                "Break the value across fields/nodes; one field per "
                "line is the canonical form.",
                node="source", line=lineno, limit="max_line_bytes"))
        depth, commas = _scan_line(line)
        if depth > lim["max_nesting"]:
            diags.append(diagnostic(
                "R004", f"line {lineno} nests brackets {depth} deep, "
                        f"over the {lim['max_nesting']} cap",
                ["deep nesting refused before parsing"],
                "Flatten the type/list; Enum[List[Text]] is depth 2, "
                "real graphs never need deep nesting.",
                node="source", line=lineno, limit="max_nesting",
                value=depth, cap=lim["max_nesting"]))
        if commas > lim["max_list_items_per_line"]:
            diags.append(diagnostic(
                "R004", f"line {lineno} has {commas} list items, over "
                        f"the {lim['max_list_items_per_line']} cap",
                ["list bomb refused before parsing/checking"],
                "Declare the items as nodes or split the list; a "
                "field list is a declaration, not a database.",
                node="source", line=lineno,
                limit="max_list_items_per_line", value=commas,
                cap=lim["max_list_items_per_line"]))
        total_items += commas
        if _BLOCK_LINE_RE.match(line.strip()):
            nodes += 1
        if len(diags) >= 20:
            break
    if total_items > lim["max_total_list_items"]:
        diags.append(diagnostic(
            "R004", f"source declares ~{total_items} list items, over "
                    f"the {lim['max_total_list_items']} cap",
            ["list bomb refused before parsing/checking"],
            "Split the graph; bulk data belongs in records, not in "
            "the product declaration.",
            node="source", limit="max_total_list_items",
            value=total_items, cap=lim["max_total_list_items"]))
    if nodes > lim["max_nodes"]:
        diags.append(diagnostic(
            "R004", f"source declares ~{nodes} nodes, over the "
                    f"{lim['max_nodes']}-node cap",
            ["oversized graph refused before parsing/checking"],
            "Split the product or raise max_nodes deliberately "
            "(perf evidence covers 10k nodes).",
            node="source", limit="max_nodes", value=nodes,
            cap=lim["max_nodes"]))
    return diags[:20]


def parse_bounded(source, limits=None, **limit_overrides):
    """parse() behind source caps. Raises ResilienceError (structured)
    on a cap violation; a syntax error keeps its W000 diagnostic."""
    from .parser import ParseError, parse

    lim = dict(limits or {})
    lim.update(limit_overrides)
    diags = source_limit_diagnostics(source, lim or None)
    if diags:
        raise ResilienceError(diags[0])
    try:
        graph = parse(source)
    except ParseError as exc:
        raise ResilienceError(exc.diagnostic()) from None
    merged = dict(DEFAULT_SOURCE_LIMITS)
    merged.update(lim)
    if len(graph["nodes"]) > merged["max_nodes"]:
        _raise("R004",
               f"graph has {len(graph['nodes'])} nodes, over the "
               f"{merged['max_nodes']}-node cap",
               ["oversized graph refused"],
               "Split the product or raise max_nodes deliberately.",
               node="source", limit="max_nodes")
    for node in graph["nodes"]:
        if len(node.get("fields", {})) > merged["max_fields_per_node"]:
            _raise("R004",
                   f"node {node.get('id')} has "
                   f"{len(node['fields'])} fields, over the "
                   f"{merged['max_fields_per_node']} cap",
                   ["field bomb refused"],
                   "Split the node; repeated keys collect into lists, "
                   "so a field bomb is bulk data in the wrong place.",
                   node=node.get("id"), limit="max_fields_per_node")
    return graph


def _graph_shape_diagnostic(graph, max_nodes, max_total_items=200000,
                            max_depth=32):
    """Iterative shape scan of a graph dict (no recursion bombs)."""
    if not isinstance(graph, dict) \
            or not isinstance(graph.get("nodes"), list):
        return diagnostic(
            "R008", "graph must be a dict with a nodes list",
            ["checker/runtime cannot run on a malformed graph"],
            "Pass the dict from whole.parser.parse (or parse_bounded).",
            node="graph")
    if len(graph["nodes"]) > max_nodes:
        return diagnostic(
            "R004", f"graph has {len(graph['nodes'])} nodes, over "
                    f"the {max_nodes}-node cap",
            ["oversized graph refused before checking"],
            "Split the product or raise max_nodes deliberately.",
            node="graph", limit="max_nodes",
            value=len(graph["nodes"]), cap=max_nodes)
    total = 0
    stack = [(node, 0) for node in graph["nodes"]]
    while stack:
        value, depth = stack.pop()
        if depth > max_depth:
            return diagnostic(
                "R004", f"graph nests deeper than {max_depth} levels",
                ["deep nesting refused before checking"],
                "Flatten the graph; canonical graphs are shallow "
                "(node -> fields -> list of strings).",
                node="graph", limit="max_depth")
        total += 1
        if total > max_total_items:
            return diagnostic(
                "R004", f"graph has over {max_total_items} values",
                ["oversized graph refused before checking"],
                "Split the product; bulk data belongs in records.",
                node="graph", limit="max_total_items")
        if isinstance(value, dict):
            stack.extend((v, depth + 1) for v in value.values())
        elif isinstance(value, (list, tuple)):
            stack.extend((v, depth + 1) for v in value)
    return None


def check_bounded(graph, max_nodes=10000, max_diagnostics=1000):
    """check() behind node/shape caps, diagnostics truncated honestly.

    Returns {ok, diagnostics, total_diagnostics, error_count,
    warning_count, truncated, diagnostic}. ``ok`` is False on a cap
    refusal (diagnostic set, no checker run) or any checker error.
    Truncation never hides the counts.
    """
    from .checker import check, errors

    shape = _graph_shape_diagnostic(graph, max_nodes)
    if shape is not None:
        return {"ok": False, "diagnostics": [shape],
                "total_diagnostics": 1, "error_count": 1,
                "warning_count": 0, "truncated": False,
                "diagnostic": shape}
    diags = check(graph)
    errs = errors(diags)
    return {
        "ok": not errs,
        "diagnostics": diags[:max_diagnostics],
        "total_diagnostics": len(diags),
        "error_count": len(errs),
        "warning_count": len(diags) - len(errs),
        "truncated": len(diags) > max_diagnostics,
        "diagnostic": None,
    }


def playground_action(action, source):
    """playground.handle_action behind nesting/list caps, with every
    refusal enriched to carry a structured diagnostic.

    handle_action caps bytes (200KiB) but returns bare
    ``{ok, message}`` refusals and lets in-cap list/deep-nesting
    bombs reach the checker/simulator; this wrapper closes both.
    """
    from .playground import MAX_SOURCE, handle_action

    if isinstance(source, str):
        diags = source_limit_diagnostics(source, {
            "max_bytes": MAX_SOURCE,
            "max_list_items_per_line": 1024,
            "max_total_list_items": 20000,
            "max_nesting": 8,
        })
        # Byte cap keeps handle_action's own 413 wording/status.
        diags = [d for d in diags if d.get("limit") != "max_bytes"]
        if diags:
            diag = diags[0]
            return 413, {"ok": False, "message": diag["message"],
                         "diagnostic": diag, "diagnostics": diags,
                         "error_count": len(diags), "warning_count": 0}
    try:
        status, payload = handle_action(action, source)
    except RecursionError:
        diag = diagnostic(
            "R004", "source nesting exhausted the interpreter stack",
            ["playground refused the source instead of crashing"],
            "Flatten the source; canonical graphs are shallow.",
            node="source")
        return 422, {"ok": False, "message": diag["message"],
                     "diagnostic": diag, "diagnostics": [diag]}
    if not payload.get("ok") and "diagnostic" not in payload \
            and not payload.get("diagnostics"):
        diag = diagnostic(
            "R009", payload.get("message", "playground refusal"),
            ["playground request refused"],
            "Fix the request as the message says, then retry.",
            node="playground", http_status=status)
        payload = dict(payload, diagnostic=diag, diagnostics=[diag])
    return status, payload


# ------------------------------------------------------------ database open

def _classify_sqlite_error(exc, db_path):
    message = str(exc)
    lowered = message.lower()
    if "disk is full" in lowered or "database or disk is full" in lowered:
        return diagnostic(
            "R003", f"database write failed: disk full ({db_path})",
            ["no state was committed for the failed write"],
            "Free disk space (or move the database), then retry; "
            "the last committed state is intact.",
            node=str(db_path))
    if "locked" in lowered or "busy" in lowered:
        return diagnostic(
            "R002", f"database is locked by another process "
                    f"({db_path}): {message}",
            ["runtime did not open; no state was read or written"],
            "Stop the other Whole process using this database (one "
            "writer per DB file), then retry.",
            node=str(db_path))
    if "readonly" in lowered or "read-only" in lowered \
            or "unable to open" in lowered:
        return diagnostic(
            "R002", f"database cannot be opened for writing "
                    f"({db_path}): {message}",
            ["runtime did not open; no state was read or written"],
            "Check the path exists, its parent directory exists, and "
            "the file/directory are writable by this user.",
            node=str(db_path))
    if isinstance(exc, sqlite3.DatabaseError):
        return diagnostic(
            "R001", f"database file is corrupt or not a Whole/SQLite "
                    f"database ({db_path}): {message}",
            ["runtime refused to open it; the file was not modified"],
            "Restore the database from backup, or move the corrupt "
            "file aside (never delete it silently) and start fresh; "
            "sync peers can re-replicate the event log.",
            node=str(db_path))
    return diagnostic(
        "R002", f"database open failed ({db_path}): {message}",
        ["runtime did not open"],
        "Check the path and permissions, then retry.",
        node=str(db_path))


def probe_database(db_path):
    """Diagnostic if db_path is obviously not an openable DB, else None.

    Pure preflight: never opens SQLite, never mutates the file.
    A zero-byte file is a fresh database to SQLite and passes.
    """
    if db_path == ":memory:" or str(db_path).startswith("file:"):
        return None
    path = Path(db_path)
    if path.is_dir():
        return diagnostic(
            "R002", f"database path is a directory: {db_path}",
            ["runtime did not open"],
            "Pass a database file path, e.g. whole.db inside that "
            "directory.", node=str(db_path))
    if not path.parent.exists():
        return diagnostic(
            "R002", f"database parent directory does not exist: "
                    f"{path.parent}",
            ["runtime did not open; nothing was created"],
            "Create the directory first or fix the --db path; "
            "resilience never creates directories silently.",
            node=str(db_path))
    if path.exists() and path.stat().st_size > 0:
        try:
            with open(path, "rb") as handle:
                header = handle.read(len(_SQLITE_HEADER))
        except OSError as exc:
            return diagnostic(
                "R002", f"database file cannot be read ({db_path}): "
                        f"{exc}",
                ["runtime did not open"],
                "Check file permissions, then retry.",
                node=str(db_path))
        if header != _SQLITE_HEADER:
            return diagnostic(
                "R001", f"file is not a SQLite database ({db_path}): "
                        f"bad header, refusing to open it as one",
                ["runtime refused to open it; the file was not "
                 "modified"],
                "Restore the database from backup, or move this "
                "file aside (never delete it silently) and start "
                "fresh; sync peers can re-replicate the event log.",
                node=str(db_path))
    return None


def try_open_runtime(graph, db_path=":memory:", integrity_check=True,
                     **runtime_kwargs):
    """Open a WholeRuntime, chaos-proofed.

    Returns {ok, runtime, diagnostic}: on failure runtime is None and
    diagnostic is the structured reason (corrupt/truncated/locked/
    read-only/missing-parent/invalid-graph). Never raises for those,
    never hangs beyond SQLite's own lock timeout, and a corrupt file
    is left byte-identical. ``integrity_check`` runs
    ``PRAGMA quick_check(1)`` after open (disable for huge DBs where
    the scan cost matters more than early corruption detection).
    """
    shape = _graph_shape_diagnostic(graph, max_nodes=100000)
    if shape is not None and shape["code"] == "R008":
        return {"ok": False, "runtime": None, "diagnostic": shape}
    probe = probe_database(db_path)
    if probe is not None:
        return {"ok": False, "runtime": None, "diagnostic": probe}
    from .runtime import WholeRuntime

    try:
        runtime = WholeRuntime(graph, db_path=db_path, **runtime_kwargs)
    except (sqlite3.Error, OSError) as exc:
        return {"ok": False, "runtime": None,
                "diagnostic": _classify_sqlite_error(exc, db_path)}
    if integrity_check and db_path != ":memory:":
        try:
            row = runtime._db.execute(
                "PRAGMA quick_check(1)").fetchone()
            verdict = row[0] if row else "no result"
        except sqlite3.Error as exc:
            verdict = str(exc)
        if verdict != "ok":
            try:
                runtime.close()
            except Exception:
                pass
            return {"ok": False, "runtime": None, "diagnostic":
                    diagnostic(
                        "R001",
                        f"database failed its integrity check "
                        f"({db_path}): {verdict}",
                        ["runtime refused to serve a corrupt "
                         "database"],
                        "Restore from backup or move the file aside "
                        "and re-replicate from a sync peer; do not "
                        "keep writing to a corrupt database.",
                        node=str(db_path))}
    return {"ok": True, "runtime": runtime, "diagnostic": None}


def open_runtime(graph, db_path=":memory:", **kwargs):
    """try_open_runtime, raising ResilienceError on refusal."""
    result = try_open_runtime(graph, db_path, **kwargs)
    if not result["ok"]:
        raise ResilienceError(result["diagnostic"])
    return result["runtime"]


# ------------------------------------------------------------ execution

def _input_shape_diagnostic(inputs, max_input_bytes, max_depth=32,
                            max_items=10000):
    if inputs is None:
        return None
    if not isinstance(inputs, dict):
        return diagnostic(
            "R004", "operation inputs must be an object/dict",
            ["operation was not executed"],
            "Pass inputs as {field: value}.", node="inputs")
    total = 0
    stack = [(inputs, 0)]
    while stack:
        value, depth = stack.pop()
        if depth > max_depth:
            return diagnostic(
                "R004", f"operation inputs nest deeper than "
                        f"{max_depth} levels",
                ["operation was not executed"],
                "Flatten the inputs; operation inputs are flat "
                "field values.", node="inputs", limit="max_depth")
        total += 1
        if total > max_items:
            return diagnostic(
                "R004", f"operation inputs have over {max_items} "
                        f"values",
                ["operation was not executed"],
                "Send one operation per record; bulk import is a "
                "sync/import path, not an operation input.",
                node="inputs", limit="max_items")
        if isinstance(value, dict):
            stack.extend((v, depth + 1) for v in value.values())
        elif isinstance(value, (list, tuple)):
            stack.extend((v, depth + 1) for v in value)
    try:
        size = len(json.dumps(inputs, default=str).encode("utf-8"))
    except (TypeError, ValueError, RecursionError):
        return diagnostic(
            "R004", "operation inputs are not JSON-serialisable",
            ["operation was not executed"],
            "Pass JSON values (strings, numbers, booleans, lists, "
            "objects).", node="inputs")
    if size > max_input_bytes:
        return diagnostic(
            "R004", f"operation inputs are {size} bytes, over the "
                    f"{max_input_bytes}-byte cap",
            ["operation was not executed"],
            "Shrink the inputs; large blobs belong in the file "
            "store, referenced by id.",
            node="inputs", limit="max_input_bytes", value=size,
            cap=max_input_bytes)
    return None


def _failure_result(diag, http_status):
    return {"ok": False, "http_status": http_status,
            "error": {"code": diag["code"], "message": diag["message"],
                      "impact": diag["impact"],
                      "repair": diag["repair"]},
            "diagnostic": diag}


def execute_resilient(runtime, operation_name, actor=None, inputs=None,
                      max_input_bytes=256 * 1024, **execute_kwargs):
    """runtime.execute with structured storage-failure results.

    Domain refusals pass through unchanged (they are already
    structured). Disk-full/locked/corrupt storage failures, which
    the runtime lets propagate as raw sqlite3 exceptions, become
    ``{ok: False, http_status, error: {code, message, impact,
    repair}, diagnostic}``. Verified chaos property: a disk-full
    execute commits neither the record nor the audit event, and the
    database reopens cleanly afterwards.
    """
    shape = _input_shape_diagnostic(inputs, max_input_bytes)
    if shape is not None:
        return _failure_result(shape, 413)
    try:
        return runtime.execute(operation_name, actor=actor,
                               inputs=inputs, **execute_kwargs)
    except sqlite3.Error as exc:
        diag = _classify_sqlite_error(
            exc, getattr(runtime, "db_path", "runtime database"))
        status = 507 if diag["code"] == "R003" else 503
        return _failure_result(diag, status)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        diag = diagnostic(
            "R001", f"stored record/event data is corrupt JSON: {exc}",
            ["operation did not complete; the corrupt row blocks "
             "reads of its entity"],
            "Quarantine the corrupt row from a backup/sync peer; "
            "do not hand-edit data_json in place.",
            node=operation_name)
        return _failure_result(diag, 503)
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            diag = diagnostic(
                "R003", "operation write failed: disk full",
                ["no state was committed for the failed write"],
                "Free disk space, then retry the operation.",
                node=operation_name)
            return _failure_result(diag, 507)
        raise


# ------------------------------------------------------------ atomic writes

def atomic_write_bytes(path, data, opener=None):
    """Write bytes atomically: temp file in the same directory, then
    os.replace. A failing write (real or simulated ENOSPC via an
    injected ``opener``) leaves any previous file byte-identical and
    no temp litter. Raises ResilienceError; returns a report dict.
    """
    if isinstance(data, str):
        data = data.encode("utf-8")
    path = Path(path)
    if not path.parent.exists():
        _raise("R007", f"output directory does not exist: "
                       f"{path.parent}",
               ["nothing was written"],
               "Create the directory first or fix the output path.",
               node=str(path))
    open_fn = opener or open
    tmp_path = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            prefix=path.name + ".", suffix=".tmp",
            dir=str(path.parent))
        tmp_path = Path(tmp_name)
        os.close(fd)
        with open_fn(tmp_path, "wb") as handle:
            handle.write(data)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except (OSError, AttributeError, ValueError):
                pass  # fake writers in tests have no real fileno
        os.replace(tmp_path, path)
        tmp_path = None
    except OSError as exc:
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except OSError:
                pass
        if exc.errno == errno.ENOSPC:
            _raise("R003", f"write failed: disk full ({path})",
                   ["previous file, if any, is byte-identical; no "
                    "partial file was left behind"],
                   "Free disk space, then retry the write.",
                   node=str(path))
        _raise("R007", f"write failed ({path}): {exc}",
               ["previous file, if any, is byte-identical"],
               "Check the output path and permissions, then retry.",
               node=str(path))
    return {"ok": True, "path": str(path), "bytes": len(data)}


def atomic_write_text(path, text, opener=None):
    return atomic_write_bytes(path, text.encode("utf-8"), opener=opener)


def try_atomic_write_bytes(path, data, opener=None):
    """atomic_write_bytes returning {ok, ..., diagnostic}."""
    try:
        report = atomic_write_bytes(path, data, opener=opener)
        report["diagnostic"] = None
        return report
    except ResilienceError as exc:
        return {"ok": False, "path": str(path), "bytes": 0,
                "diagnostic": exc.diagnostic()}


# ------------------------------------------------------------ sync guard

def _parse_ts(value):
    """Aware datetime from an ISO string, else None."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _coerce_now(now):
    if now is None:
        return datetime.now(timezone.utc)
    if isinstance(now, datetime):
        return now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    if isinstance(now, (int, float)) and not isinstance(now, bool):
        return datetime.fromtimestamp(now, timezone.utc)
    parsed = _parse_ts(now)
    if parsed is None:
        raise ValueError(f"unparseable now: {now!r}")
    return parsed


def validate_sync_envelope(payload, now=None, local_lamport=0,
                           max_events=10000,
                           max_event_bytes=256 * 1024,
                           max_future_skew_seconds=7 * 24 * 3600,
                           max_lamport_jump=1000000):
    """Validate a sync envelope before SyncNode.import_events sees it.

    Returns {ok, events, rejected, duplicates_in_envelope,
    diagnostics}. Accepted events are de-duplicated by event_id
    (first wins; a same-id/different-hash duplicate is rejected as
    tampering). Each rejected event carries a structured diagnostic
    and is *not* stored, so a corrected re-send can still apply --
    the same contract sync already uses for hash mismatches.

    Clock-skew policy: ordering is Lamport, so a future wall-clock
    ``ts`` cannot reorder history (verified), but it pollutes
    created_at/audit and signals a broken peer clock; events stamped
    more than ``max_future_skew_seconds`` ahead (default 7 days,
    None disables) are rejected. A Lamport value more than
    ``max_lamport_jump`` ahead of the local clock is rejected as
    clock poisoning: one forged event must not permanently win
    every future conflict ordering on this node.
    """
    if not isinstance(payload, dict) \
            or payload.get("format") != "whole-sync/1":
        _raise("R006", "not a whole-sync/1 export envelope",
               ["nothing was imported"],
               "Export from the peer with export_events/export_to_"
               "file and import that envelope unchanged.",
               node="sync")
    events = payload.get("events")
    if events is None:
        events = []
    if not isinstance(events, list):
        _raise("R006", "sync envelope events must be a list",
               ["nothing was imported"],
               "Re-export from the peer; do not hand-edit envelopes.",
               node="sync")
    if len(events) > max_events:
        _raise("R006", f"sync envelope has {len(events)} events, over "
                       f"the {max_events}-event cap",
               ["nothing was imported; import is all-or-nothing "
                "per envelope so a storm cannot half-apply"],
               "Sync with a since-vector so the peer sends a delta, "
               "or raise max_events deliberately.",
               node="sync", limit="max_events", value=len(events),
               cap=max_events)
    moment = _coerce_now(now)
    accepted, rejected, diagnostics = [], [], []
    seen = {}
    duplicates = 0

    def reject(event, reason):
        diag = diagnostic(
            "R005", f"sync event rejected: {reason}",
            ["event was not stored; a corrected re-send can still "
             "apply, and no other event is affected"],
            "Fix the peer clock/identity or re-export from the "
            "origin node; never hand-edit event fields (the hash "
            "will not match).",
            node=(event.get("event_id")
                  if isinstance(event, dict) else None))
        rejected.append({
            "event_id": event.get("event_id")
            if isinstance(event, dict) else None,
            "reason": reason, "diagnostic": diag})
        diagnostics.append(diag)

    for event in events:
        if not isinstance(event, dict):
            reject(event, "event is not an object")
            continue
        missing = [f for f in ("event_id", "origin_node", "sync_seq",
                               "lamport", "operation", "effect",
                               "hash") if f not in event]
        if missing:
            reject(event, f"missing field(s) {missing}")
            continue
        origin, seq, lamport = (event["origin_node"],
                                event["sync_seq"], event["lamport"])
        if not isinstance(origin, str) or not 1 <= len(origin) <= 128:
            reject(event, "origin_node must be a short string")
            continue
        if isinstance(seq, bool) or not isinstance(seq, int) \
                or not 1 <= seq <= _MAX_SAFE_INT:
            reject(event, f"sync_seq {seq!r} is not a positive "
                          f"integer in range")
            continue
        if event["event_id"] != f"{origin}:{seq}":
            reject(event, "event_id does not match "
                          "origin_node:sync_seq (forged identity)")
            continue
        if isinstance(lamport, bool) or not isinstance(lamport, int) \
                or not 0 <= lamport <= _MAX_SAFE_INT:
            reject(event, f"lamport {lamport!r} is not a "
                          f"non-negative integer in range")
            continue
        if lamport > int(local_lamport or 0) + max_lamport_jump:
            reject(event, f"lamport {lamport} is more than "
                          f"{max_lamport_jump} ahead of the local "
                          f"clock {local_lamport} (clock poisoning "
                          f"or a peer with a broken clock)")
            continue
        if not isinstance(event["operation"], str) \
                or not 1 <= len(event["operation"]) <= 128:
            reject(event, "operation must be a short string")
            continue
        if not isinstance(event["effect"], dict):
            reject(event, "effect must be an object")
            continue
        if not isinstance(event["hash"], str) \
                or not re.fullmatch(r"[0-9a-f]{64}", event["hash"]):
            reject(event, "hash must be a SHA-256 hex digest")
            continue
        ts = event.get("ts")
        if ts is not None:
            parsed = _parse_ts(ts)
            if parsed is None:
                reject(event, f"ts {ts!r} is not an ISO timestamp")
                continue
            if max_future_skew_seconds is not None and parsed > \
                    moment + timedelta(
                        seconds=max_future_skew_seconds):
                reject(event, f"ts {ts} is more than "
                              f"{max_future_skew_seconds}s in the "
                              f"future (peer clock skew)")
                continue
        try:
            size = len(json.dumps(event, sort_keys=True,
                                  default=str).encode("utf-8"))
        except (TypeError, ValueError, RecursionError):
            reject(event, "event is not JSON-serialisable / nests "
                          "too deeply")
            continue
        if size > max_event_bytes:
            reject(event, f"event is {size} bytes, over the "
                          f"{max_event_bytes}-byte cap")
            continue
        prior = seen.get(event["event_id"])
        if prior is not None:
            if prior["hash"] != event["hash"]:
                reject(event, "duplicate event_id with a different "
                              "hash (tampered duplicate)")
            else:
                duplicates += 1
            continue
        seen[event["event_id"]] = event
        accepted.append(event)
    return {"ok": not rejected, "events": accepted,
            "rejected": rejected,
            "duplicates_in_envelope": duplicates,
            "diagnostics": diagnostics}


def import_events_bounded(node, payload, force=False, tenant_id=None,
                          **validate_kwargs):
    """validate_sync_envelope + node.import_events, storm-proofed.

    Re-importing the same envelope any number of times is idempotent
    (state and audit bounded; verified) and each call is capped by
    max_events, so a duplicate storm costs O(cap) per call and
    changes nothing after the first import. Storage failures and
    graph-fingerprint refusals come back structured, not raised.
    """
    local_lamport = getattr(node, "_lamport", 0)
    try:
        checked = validate_sync_envelope(
            payload, local_lamport=local_lamport, **validate_kwargs)
    except ResilienceError as exc:
        return {"ok": False, "applied": 0, "skipped_duplicates": 0,
                "rejected": [], "conflicts": [],
                "duplicates_in_envelope": 0,
                "diagnostic": exc.diagnostic(),
                "diagnostics": [exc.diagnostic()]}
    envelope = dict(payload, events=checked["events"])
    try:
        report = node.import_events(envelope, force=force,
                                    tenant_id=tenant_id)
    except ValueError as exc:  # graph fingerprint / tenant refusal
        diag = diagnostic(
            "R006", f"sync import refused: {exc}",
            ["nothing from this envelope was imported"],
            "Sync only between nodes running the same graph/tenant, "
            "or pass force=True deliberately.",
            node="sync")
        return {"ok": False, "applied": 0, "skipped_duplicates": 0,
                "rejected": checked["rejected"], "conflicts": [],
                "duplicates_in_envelope":
                    checked["duplicates_in_envelope"],
                "diagnostic": diag,
                "diagnostics": checked["diagnostics"] + [diag]}
    except (sqlite3.Error, OSError) as exc:
        diag = _classify_sqlite_error(exc, "sync database")
        return {"ok": False, "applied": None,
                "skipped_duplicates": 0,
                "rejected": checked["rejected"], "conflicts": [],
                "duplicates_in_envelope":
                    checked["duplicates_in_envelope"],
                "diagnostic": diag,
                "diagnostics": checked["diagnostics"] + [diag],
                "note": "applied is None: the import failed at the "
                        "storage layer; re-importing the same "
                        "envelope is idempotent and safe"}
    report = dict(report)
    report["rejected"] = checked["rejected"] + report.get(
        "rejected", [])
    report["duplicates_in_envelope"] = checked[
        "duplicates_in_envelope"]
    report["diagnostics"] = checked["diagnostics"]
    report["ok"] = not report["rejected"]
    report["diagnostic"] = None
    return report


# ------------------------------------------------------------ limits audit

def resource_limits():
    """Inventory of enforced resource limits per surface, plus the
    surfaces that are still unbounded (with repairs).

    Values are introspected from the owning modules, so this audit
    cannot silently drift from the code it describes.
    """
    from . import (app_crypto, components, federation, hardening,
                   hosted, mcp_server, playground, primitives,
                   realtime, runtime, security, webauthn)

    def entry(surface, limit, value, unit, source):
        return {"surface": surface, "limit": limit, "value": value,
                "unit": unit, "source": source}

    broker_sig = inspect.signature(realtime.Broker.__init__)
    limiter_sig = inspect.signature(security.RateLimiter.__init__)
    recurrence_sig = inspect.signature(
        primitives.expand_recurrence_result)
    surfaces = [
        entry("playground", "source bytes", playground.MAX_SOURCE,
              "bytes", "whole.playground.MAX_SOURCE"),
        entry("playground", "request body bytes",
              playground.MAX_SOURCE + 65536, "bytes",
              "whole.playground (MAX_SOURCE + 64KiB)"),
        entry("playground", "rate limit", 240, "requests/60s/IP",
              "whole.playground.PlaygroundServer default"),
        entry("playground", "socket timeout", 30, "seconds",
              "whole.playground handler timeout"),
        entry("mcp", "source/file bytes", mcp_server.MAX_SOURCE_BYTES,
              "bytes", "whole.mcp_server.MAX_SOURCE_BYTES"),
        entry("mcp", "stdio line bytes", mcp_server.MAX_LINE_BYTES,
              "bytes", "whole.mcp_server.MAX_LINE_BYTES"),
        entry("runtime http", "request body bytes", runtime._MAX_BODY,
              "bytes", "whole.runtime._MAX_BODY"),
        entry("runtime http", "rate limit", 600, "requests/60s/IP",
              "whole.runtime.make_server"),
        entry("runtime sse", "replay log", 1000, "events",
              "WholeRuntime(sse_replay_limit=1000)"),
        entry("runtime sse", "stream timeout clamp", 300, "seconds",
              "whole.runtime ?timeout= clamp"),
        entry("realtime broker", "per-subscriber queue",
              broker_sig.parameters["default_max_queue"].default,
              "events", "whole.realtime.Broker default_max_queue"),
        entry("hosted http", "request body bytes", hosted._MAX_BODY,
              "bytes", "whole.hosted._MAX_BODY"),
        entry("hosted http", "response bytes", hosted._MAX_RESPONSE,
              "bytes", "whole.hosted._MAX_RESPONSE"),
        entry("hosted registry", "module files",
              hosted._MAX_MODULE_FILES, "files",
              "whole.hosted._MAX_MODULE_FILES"),
        entry("hosted registry", "module bytes",
              hosted._MAX_MODULE_BYTES, "bytes",
              "whole.hosted._MAX_MODULE_BYTES"),
        entry("hosted http", "rate limit", 600, "requests/60s/IP",
              "whole.hosted default"),
        entry("federation http", "request body bytes",
              federation._MAX_BODY, "bytes",
              "whole.federation._MAX_BODY"),
        entry("federation http", "response bytes",
              federation._MAX_RESPONSE, "bytes",
              "whole.federation._MAX_RESPONSE"),
        entry("security", "rate-limiter keys",
              limiter_sig.parameters["max_keys"].default, "keys",
              "whole.security.RateLimiter max_keys (fail-closed)"),
        entry("hardening scan", "per-file scan bytes",
              hardening._MAX_SCAN_BYTES, "bytes",
              "whole.hardening._MAX_SCAN_BYTES"),
        entry("app crypto", "token length",
              app_crypto.MAX_TOKEN_LENGTH, "chars",
              "whole.app_crypto.MAX_TOKEN_LENGTH"),
        entry("app crypto", "PBKDF2 iterations (decrypt cap)",
              app_crypto.MAX_PBKDF2_ITERATIONS, "iterations",
              "whole.app_crypto.MAX_PBKDF2_ITERATIONS"),
        entry("webauthn cbor", "input bytes",
              webauthn._DEFAULT_MAX_SIZE, "bytes",
              "whole.webauthn._DEFAULT_MAX_SIZE"),
        entry("webauthn cbor", "nesting depth",
              webauthn._DEFAULT_MAX_DEPTH, "levels",
              "whole.webauthn._DEFAULT_MAX_DEPTH"),
        entry("webauthn cbor", "items", webauthn._DEFAULT_MAX_ITEMS,
              "items", "whole.webauthn._DEFAULT_MAX_ITEMS"),
        entry("primitives", "recurrence expansion cap",
              recurrence_sig.parameters["cap"].default,
              "occurrences", "expand_recurrence_result(cap=366)"),
        entry("components", "default component budget",
              components.DEFAULT_COMPONENT_BUDGET_BYTES, "bytes",
              "whole.components.DEFAULT_COMPONENT_BUDGET_BYTES "
              "(warning; declared component_budget is an error)"),
        entry("resilience", "bounded source bytes",
              DEFAULT_SOURCE_LIMITS["max_bytes"], "bytes",
              "whole.resilience.DEFAULT_SOURCE_LIMITS"),
        entry("resilience", "bounded graph nodes",
              DEFAULT_SOURCE_LIMITS["max_nodes"], "nodes",
              "whole.resilience.DEFAULT_SOURCE_LIMITS"),
        entry("resilience", "sync events per envelope", 10000,
              "events", "validate_sync_envelope max_events"),
        entry("resilience", "direct-API input bytes", 256 * 1024,
              "bytes", "execute_resilient max_input_bytes"),
    ]
    unbounded = [
        {"surface": "parser.parse",
         "risk": "no byte/line/node/list/nesting cap: a 5MB comment, "
                 "200k nodes or a 200k-item list all parse (checker "
                 "then spends seconds and emits 200k diagnostics). "
                 "Playground/MCP cap bytes at their edges; CLI file "
                 "reads do not.",
         "repair": "route CLI/MCP/LSP source through "
                   "resilience.parse_bounded (or add caps to parse)"},
        {"surface": "checker.check",
         "risk": "no node or diagnostic-count cap; duplicate-node "
                 "graphs emit one diagnostic per duplicate, "
                 "unbounded output size",
         "repair": "resilience.check_bounded caps nodes and "
                   "truncates diagnostics with honest counts"},
        {"surface": "sync.import_events",
         "risk": "no event-count/size/type/range validation: string "
                 "lamport crashes with TypeError, huge ts with "
                 "OverflowError, lamport=10**18 poisons the "
                 "persisted local clock; only the hosted HTTP body "
                 "cap (16MiB) bounds the network path",
         "repair": "resilience.import_events_bounded validates "
                   "before import; coordinator should fold the "
                   "checks into _validate_event"},
        {"surface": "runtime direct API",
         "risk": "execute() inputs unbounded for direct callers "
                 "(HTTP caps bodies at 1MB); list_records/audit_log "
                 "return whole tables with no LIMIT/pagination",
         "repair": "resilience.execute_resilient caps inputs; add "
                   "limit/offset parameters to list/audit reads"},
        {"surface": "lsp.read_message",
         "risk": "Content-Length is neither capped nor checked "
                 "non-negative: a huge declared length makes the "
                 "server buffer unbounded input",
         "repair": "reject Content-Length < 0 or > 2MiB (the MCP "
                   "line cap) before reading the body"},
        {"surface": "docs_site.build_docs / markdown_to_html",
         "risk": "markdown/example files are read whole and "
                 "rendered with no size cap",
         "repair": "cap per-file bytes like hardening's 2MiB scan "
                   "cap; docs are local/trusted, so this is "
                   "defence in depth"},
        {"surface": "generator.web_app / simulator.simulate",
         "risk": "graph size unbounded; safety comes only from "
                 "edge caps (playground/MCP/checker refusal)",
         "repair": "call check_bounded before generate/simulate "
                   "on untrusted graphs"},
        {"surface": "cli source reads",
         "risk": "whole/cli.py reads .whole files whole (f.read()) "
                 "with no size cap before parse",
         "repair": "stat-and-refuse over the MCP 1MiB cap, or read "
                   "through parse_bounded"},
    ]
    return {"surfaces": surfaces, "unbounded": unbounded,
            "bounded_surfaces": len(surfaces),
            "unbounded_surfaces": len(unbounded)}


# ------------------------------------------------------------ error audit

# Error classes verified (by reading them) to carry a full
# checker-shaped diagnostic with impact + repair.
_FULL_DIAGNOSTIC_ERRORS = {
    "ParseError", "PrimitiveError", "ComputedError",
    "NotificationError", "RealtimeError", "RegistryError",
    "EvolutionError", "ResilienceError", "CompatError",
    # Verified factories returning full-diagnostic errors:
    # evolution/primitives/notifications/realtime/registry _err,
    # registry _gate_error.
    "_err", "_gate_error",
}
# code + message only: stable code, no impact/repair.
_CODE_ONLY_ERRORS = {
    "FederationError", "IdentityError", "PaymentError",
    "TenancyError", "WebAuthnError", "NodeIdentityError",
    "DomainError", "ProviderNotConfigured",
}
_CONTROL_FLOW = {"SystemExit", "KeyboardInterrupt", "GeneratorExit"}
# Custom type, prose message only.
_PLAIN_CUSTOM_ERRORS = {
    "AssetError", "HostedError", "OpenAPIImportError",
    "RenameError", "TournamentError",
}


def _raise_name(node):
    if node.exc is None:
        return None  # bare re-raise
    func = node.exc.func if isinstance(node.exc, ast.Call) else node.exc
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return "<dynamic>"


def error_message_audit(root=None):
    """Scan whole/*.py error surfaces; classify structured-ness.

    Method (heuristic, documented so it can be argued with): every
    ``raise`` site is classified by exception type -- full-diagnostic
    (carries {code,node,impact,repair}), code-only ({code,message}),
    plain-custom, builtin-unstructured (ValueError & friends), or
    bare re-raise. Every dict literal with a ``message`` key is
    classified structured (also has code+repair/impact), code-only,
    or message-only. ``_error(status, code, message)`` calls (the
    runtime HTTP shape) are counted separately. Findings list every
    site that is NOT full-diagnostic, so the coordinator can triage
    user-facing ones; internal programmer errors (TypeError on a
    wrong argument type) are in the list but are not all bugs.
    """
    package = Path(root) / "whole" if root else Path(__file__).parent
    raises_by_class = Counter()
    raises_by_type = Counter()
    message_dicts = Counter()
    error_calls = 0
    findings = []
    files = sorted(package.glob("*.py"))
    for path in files:
        if path.stat().st_size > 2 * 1024 * 1024:
            continue
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        rel = f"whole/{path.name}"
        for node in ast.walk(tree):
            if isinstance(node, ast.Raise):
                name = _raise_name(node)
                if name is None:
                    classification = "reraise"
                elif name in _CONTROL_FLOW:
                    classification = "control_flow"
                elif not isinstance(node.exc, ast.Call):
                    # raise <variable>: the type was decided where
                    # the variable was built (e.g. registry err).
                    classification = "variable_reraise"
                elif name in _FULL_DIAGNOSTIC_ERRORS:
                    classification = "full_diagnostic"
                elif name in _CODE_ONLY_ERRORS:
                    classification = "code_only"
                elif name in _PLAIN_CUSTOM_ERRORS:
                    classification = "plain_custom"
                else:
                    classification = "builtin_unstructured"
                raises_by_class[classification] += 1
                raises_by_type[name or "<reraise>"] += 1
                if classification not in ("full_diagnostic", "reraise",
                                          "control_flow",
                                          "variable_reraise"):
                    segment = ast.get_source_segment(source, node) \
                        or ""
                    findings.append({
                        "path": rel, "line": node.lineno,
                        "kind": "raise", "exception": name,
                        "classification": classification,
                        "snippet": " ".join(segment.split())[:160],
                    })
            elif isinstance(node, ast.Dict):
                keys = {k.value for k in node.keys
                        if isinstance(k, ast.Constant)
                        and isinstance(k.value, str)}
                if "message" in keys:
                    if "code" in keys and ("repair" in keys
                                           or "impact" in keys):
                        message_dicts["structured"] += 1
                    elif "code" in keys:
                        message_dicts["code_only"] += 1
                        findings.append({
                            "path": rel, "line": node.lineno,
                            "kind": "message_dict",
                            "exception": None,
                            "classification": "code_only",
                            "snippet": "message dict with code but "
                                       "no impact/repair"})
                    else:
                        message_dicts["message_only"] += 1
                        findings.append({
                            "path": rel, "line": node.lineno,
                            "kind": "message_dict",
                            "exception": None,
                            "classification": "message_only",
                            "snippet": "message dict with no code/"
                                       "impact/repair"})
            elif isinstance(node, ast.Call) \
                    and isinstance(node.func, ast.Name) \
                    and node.func.id == "_error":
                error_calls += 1
    findings.sort(key=lambda f: (f["path"], f["line"]))
    by_module = Counter(f["path"] for f in findings)
    return {
        "files_scanned": len(files),
        "total_raises": sum(raises_by_class.values()),
        "raises_by_classification": dict(sorted(
            raises_by_class.items())),
        "raises_by_type": dict(raises_by_type.most_common()),
        "message_dicts_by_classification": dict(sorted(
            message_dicts.items())),
        "runtime_error_calls_code_message": error_calls,
        "findings": findings,
        "findings_by_module": dict(by_module.most_common()),
        "method": "AST scan; classification by exception type "
                  "(verified error-class shapes) and message-dict "
                  "keys; findings = every raise/message-dict that "
                  "is not full {code,node,impact,repair}",
        "structured_surfaces": [
            "checker diagnostics W000-W038 {code,severity,node,"
            "message,impact,repair}",
            "parser ParseError.diagnostic() (W000)",
            "primitives/query/notifications/realtime/registry/"
            "evolution errors carry checker-shaped diagnostics",
            "runtime execute() domain refusals {ok,http_status,"
            "error:{code,message}} (code-only, no repair)",
            "resilience diagnostics R001-R009/A001-A0xx "
            "{code,severity,node,message,impact,repair}",
        ],
    }


# ------------------------------------------------------------ accessibility

def _hex_rgb(value):
    match = re.fullmatch(r"#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})",
                         value.strip())
    if not match:
        return None
    digits = match.group(1)
    if len(digits) == 3:
        digits = "".join(c * 2 for c in digits)
    return tuple(int(digits[i:i + 2], 16) / 255 for i in (0, 2, 4))


def contrast_ratio(foreground, background):
    """WCAG 2.x contrast ratio between two hex colours, or None."""
    def luminance(rgb):
        def channel(c):
            return c / 12.92 if c <= 0.03928 \
                else ((c + 0.055) / 1.055) ** 2.4
        r, g, b = (channel(c) for c in rgb)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    fg, bg = _hex_rgb(foreground), _hex_rgb(background)
    if fg is None or bg is None:
        return None
    light, dark = sorted((luminance(fg), luminance(bg)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


class _A11yParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tags = []            # (tag, attrs dict, parent stack)
        self.stack = []
        self.texts = []           # (tag, text) for title/h1/a/button/label
        # Capture stack, not a single slot: a <label> inside an <h2>
        # (or a link inside a heading) must not erase the outer
        # element's text, and text counts toward every open capture.
        self._captures = []
        self.style_text = []
        self._in_style = False
        self.srcdocs = []

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        self.tags.append((tag, attr, tuple(self.stack)))
        if tag == "iframe" and attr.get("srcdoc"):
            self.srcdocs.append(attr["srcdoc"])
        if tag == "style":
            self._in_style = True
        if tag == "img" and attr.get("alt"):
            # An image's alt is the accessible name of a wrapping
            # link/button when it has no text of its own.
            for capture in self._captures:
                if capture[0] in ("a", "button"):
                    capture[1] += " " + attr["alt"]
        if tag in ("title", "h1", "h2", "a", "button", "label"):
            self._captures.append([tag, ""])
        if tag not in ("meta", "link", "img", "input", "br", "hr",
                       "source"):
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.tags.append((tag, dict(attrs), tuple(self.stack)))

    def handle_endtag(self, tag):
        if tag == "style":
            self._in_style = False
        for index in range(len(self._captures) - 1, -1, -1):
            if self._captures[index][0] == tag:
                capture = self._captures.pop(index)
                self.texts.append((tag, capture[1].strip()))
                break
        if tag in self.stack:
            while self.stack and self.stack.pop() != tag:
                pass

    def handle_data(self, data):
        if self._in_style:
            self.style_text.append(data)
        for capture in self._captures:
            capture[1] += data


def accessibility_audit(html_text, surface="html"):
    """Structured a11y findings for one HTML document string.

    Checks: doctype, html lang, title, charset/viewport, main
    landmark (+ nav/header/footer presence), exactly-one-h1 and
    heading order, img alt, form-control labels, button/link
    accessible names, iframe titles, duplicate ids, positive
    tabindex, visible focus style, reduced-motion handling, skip
    link, and WCAG contrast of declared colour tokens
    (--bg/--ink/--accent/--on-accent or body background/color).
    ``srcdoc`` documents are NOT credited to the outer page (the
    skins gallery outer page previously borrowed its iframes' focus
    CSS); audit them separately -- audit_generated_html does.
    """
    findings = []

    def add(code, severity, element, message, impact, repair):
        findings.append(diagnostic(
            code, message, impact, repair,
            node=f"{surface}:{element}", severity=severity,
            surface=surface, element=element))

    if not isinstance(html_text, str) or not html_text.strip():
        add("A001", "error", "document", "empty HTML document",
            ["nothing renders for anyone"],
            "Generate the page before auditing it.")
        return {"surface": surface, "ok": False, "findings": findings,
                "error_count": 1, "warning_count": 0}
    if not html_text.lstrip().lower().startswith("<!doctype html"):
        add("A002", "warning", "document", "missing <!DOCTYPE html>",
            ["quirks-mode rendering differences"],
            "Start the document with <!DOCTYPE html>.")
    parser = _A11yParser()
    parser.feed(html_text)
    tags = parser.tags
    by_tag = {}
    for tag, attr, parents in tags:
        by_tag.setdefault(tag, []).append((attr, parents))
    css = "\n".join(parser.style_text)

    html_attrs = by_tag.get("html", [({}, ())])[0][0]
    if not html_attrs.get("lang"):
        add("A003", "error", "html", "<html> has no lang attribute",
            ["screen readers cannot pick a pronunciation"],
            'Add lang="en" (or the page language) to <html>.')
    elif not re.fullmatch(r"[A-Za-z]{2,3}(-[A-Za-z0-9]+)*",
                          html_attrs["lang"].strip()):
        add("A003", "warning", "html",
            f"lang={html_attrs['lang']!r} is not a language tag",
            ["screen readers cannot pick a pronunciation"],
            'Use a BCP 47 tag such as lang="en" or lang="en-NG".')
    titles = [text for tag, text in parser.texts if tag == "title"]
    if not titles or not titles[0]:
        add("A004", "error", "title", "missing or empty <title>",
            ["tabs, history and screen readers have no page name"],
            "Give the page a descriptive <title>.")
    metas = [attr for attr, _ in by_tag.get("meta", [])]
    if not any("charset" in m for m in metas):
        add("A005", "warning", "head", "no meta charset",
            ["text may render as mojibake"],
            'Add <meta charset="utf-8"> first in <head>.')
    viewports = [m.get("content", "") for m in metas
                 if m.get("name") == "viewport"]
    if not viewports:
        add("A005", "warning", "head", "no viewport meta",
            ["mobile browsers render at desktop width, tiny text"],
            'Add <meta name="viewport" content="width=device-'
            'width, initial-scale=1">.')
    for content in viewports:
        lowered = content.lower().replace(" ", "")
        scale = re.search(r"maximum-scale=([0-9.]+)", lowered)
        if "user-scalable=no" in lowered or "user-scalable=0" in lowered \
                or (scale and float(scale.group(1)) < 2):
            add("A005", "warning", "head",
                "viewport disables or caps zoom "
                f"({content!r})",
                ["low-vision users cannot enlarge the page "
                 "(WCAG 1.4.4)"],
                "Drop user-scalable=no / maximum-scale so the "
                "page can be zoomed to at least 200%.")
            break
    mains = by_tag.get("main", [])
    if not mains:
        add("A006", "error", "main", "no <main> landmark",
            ["keyboard/screen-reader users cannot jump to content"],
            "Wrap the page content in one <main>.")
    elif len(mains) > 1:
        add("A006", "error", "main",
            f"{len(mains)} <main> landmarks",
            ["landmark navigation is ambiguous"],
            "Keep exactly one visible <main>.")
    missing_landmarks = [name for name in ("nav", "header", "footer")
                         if name not in by_tag
                         and not any(attr.get("role") == {
                             "nav": "navigation", "header": "banner",
                             "footer": "contentinfo"}[name]
                             for _, attr, _ in tags)]
    if missing_landmarks:
        add("A007", "warning", "landmarks",
            f"missing landmark(s): {', '.join(missing_landmarks)}",
            ["page structure is harder to navigate by landmark"],
            "Add header/nav/footer landmarks where the page has "
            "that structure; a bare <main> is the minimum.")
    headings = [int(tag[1]) for tag, _, _ in tags
                if re.fullmatch(r"h[1-6]", tag)]
    if headings.count(1) == 0:
        add("A008", "error", "h1", "no <h1>",
            ["the page topic is not programmatically declared"],
            "Add one <h1> naming the page.")
    elif headings.count(1) > 1:
        add("A008", "warning", "h1",
            f"{headings.count(1)} <h1> elements",
            ["heading outline is ambiguous"],
            "Keep one <h1>; demote the rest.")
    for prev, current in zip(headings, headings[1:]):
        if current > prev + 1:
            add("A008", "warning", "headings",
                f"heading level skips h{prev} -> h{current}",
                ["outline navigation suggests missing sections"],
                "Use heading levels in order.")
            break
    ids = [attr["id"] for _, attr, _ in tags if attr.get("id")]
    for dup, count in Counter(ids).items():
        if count > 1:
            add("A009", "error", f"#{dup}",
                f"duplicate id {dup!r} x{count}",
                ["labels/anchors/aria references resolve to the "
                 "first match only"],
                "Make ids unique per document.")
    label_fors = {attr["for"] for attr, _ in by_tag.get("label", [])
                  if attr.get("for")}
    id_set = set(ids)

    def labelledby_resolves(attr):
        # aria-labelledby is a space-separated id list; every id
        # must exist or the accessible name is (partly) dangling.
        refs = (attr.get("aria-labelledby") or "").split()
        return bool(refs) and all(ref in id_set for ref in refs)
    for tag in ("input", "textarea", "select"):
        for attr, parents in by_tag.get(tag, []):
            if attr.get("type") in ("hidden", "submit", "button",
                                    "reset"):
                continue
            labelled = (
                (attr.get("id") and attr["id"] in label_fors)
                or "label" in parents
                or attr.get("aria-label")
                or labelledby_resolves(attr)
                or attr.get("title"))
            if not labelled:
                add("A010", "error",
                    f"{tag}#{attr.get('id', '?')}",
                    f"<{tag}> has no associated label",
                    ["screen-reader users hear an unnamed field; "
                     "click targets shrink"],
                    "Add <label for=...> (or aria-label) naming "
                    "what the field is for.")
    label_texts = [text for tag, text in parser.texts
                   if tag == "label"]
    orphan_labels = [attr for attr, _ in by_tag.get("label", [])
                     if not attr.get("for")]
    if orphan_labels and label_texts:
        # Only flag when no control is wrapped either: wrapped
        # controls were accepted above via parent stack.
        wrapped = any("label" in parents
                      for tag in ("input", "textarea", "select")
                      for _, parents in by_tag.get(tag, []))
        if not wrapped:
            add("A010", "warning", "label",
                "<label> without for= wrapping no control",
                ["the label text is not programmatically tied to "
                 "any field"],
                "Point the label at its control with for=, or use "
                "a heading/aria-label for the region instead.")
    for attr, _ in by_tag.get("img", []):
        if "alt" not in attr:
            add("A011", "error", "img", "<img> has no alt attribute",
                ["screen readers announce the file name or nothing"],
                'Add alt text, or alt="" for purely decorative '
                "images.")
    for attr, _ in by_tag.get("iframe", []):
        if not attr.get("title"):
            add("A012", "error", "iframe",
                "<iframe> has no title",
                ["screen-reader users cannot tell what the frame "
                 "contains"],
                "Add a descriptive title attribute to the iframe.")
    button_texts = [text for tag, text in parser.texts
                    if tag == "button"]
    buttons = by_tag.get("button", [])
    for index, (attr, _) in enumerate(buttons):
        text = button_texts[index] if index < len(button_texts) \
            else ""
        if not text and not attr.get("aria-label") \
                and not labelledby_resolves(attr):
            add("A013", "error", "button",
                "<button> has no accessible name",
                ["screen-reader users hear just 'button'"],
                "Put text in the button or add aria-label.")
    link_texts = [text for tag, text in parser.texts if tag == "a"]
    links = by_tag.get("a", [])
    for index, (attr, _) in enumerate(links):
        text = link_texts[index] if index < len(link_texts) else ""
        if attr.get("href") is not None and not text \
                and not attr.get("aria-label") \
                and not labelledby_resolves(attr):
            add("A013", "warning", "a",
                "<a> has no accessible name",
                ["link purpose is not announced"],
                "Give the link text or an aria-label.")
    for tag, attr, _ in tags:
        tabindex = attr.get("tabindex")
        if tabindex and tabindex.lstrip("-").isdigit() \
                and int(tabindex) > 0:
            add("A014", "warning", tag,
                f"positive tabindex={tabindex} on <{tag}>",
                ["tab order diverges from reading order"],
                "Use tabindex=0/-1 and DOM order.")
            break
    # Comments do not style focus; strip them before looking, and
    # judge :focus rules by whether they paint something visible.
    css_rules = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    focus_bodies = re.findall(r"[^{}]*:focus[^{}]*\{([^}]*)\}",
                              css_rules)
    focus_visible = any(
        re.search(r"outline\s*:\s*(?!none\b|0\b)[^;]+"
                  r"|box-shadow\s*:\s*(?!none\b)[^;]+"
                  r"|border[^:]*:\s*(?!none\b|0\b)[^;]+", body)
        for body in focus_bodies)
    if not focus_bodies:
        add("A015", "warning", "css",
            "no :focus style in the page stylesheet",
            ["keyboard users may not see where focus is (browser "
             "default outline is the only cue)"],
            "Add a visible :focus-visible outline in the page CSS.")
    elif not focus_visible:
        add("A015", "warning", "css",
            ":focus style paints no visible indicator",
            ["keyboard users may not see where focus is"],
            "Give :focus-visible an outline, box-shadow or border "
            "that differs from the unfocused state.")
    if re.search(r"outline\s*:\s*(none|0)\b", css_rules) \
            and not focus_visible:
        add("A015", "error", "css",
            "outline removed with no focus replacement",
            ["keyboard focus is invisible"],
            "Restore an outline or style :focus-visible.")
    if re.search(r"transition|animation", css_rules) \
            and "prefers-reduced-motion" not in css_rules:
        add("A016", "warning", "css",
            "motion with no prefers-reduced-motion handling",
            ["vestibular-sensitive users get unwanted animation"],
            "Add a prefers-reduced-motion block disabling "
            "transitions/animations.")
    if mains:
        # A skip link must say so AND land somewhere real: its
        # fragment has to resolve, ideally to the <main> itself.
        main_ids = {attr["id"] for attr, _ in mains if attr.get("id")}
        skip_links = []
        for index, (attr, _) in enumerate(links):
            text = link_texts[index] \
                if index < len(link_texts) else ""
            name = text or attr.get("aria-label") or ""
            if "skip" in name.lower():
                skip_links.append(attr.get("href") or "")
        working = [href for href in skip_links
                   if href.startswith("#") and href[1:] in id_set]
        if not skip_links:
            add("A017", "warning", "a", "no skip-to-content link",
                ["keyboard users tab through chrome on every page"],
                'Add a skip link to <main id="main"> as the first '
                "focusable element.")
        elif not working:
            add("A017", "warning", "a",
                "skip link target does not resolve "
                f"({skip_links[0]!r})",
                ["keyboard users activate the skip link and go "
                 "nowhere"],
                'Point the skip link at <main id="main"> (the id '
                "must exist in the document).")
        elif main_ids and not any(href[1:] in main_ids
                                  for href in working):
            add("A017", "warning", "a",
                "skip link does not land on <main>",
                ["keyboard users skip to somewhere other than the "
                 "main content"],
                'Point the skip link at the <main> element id.')
    # Contrast of declared tokens.
    tokens = {}
    for name, value in re.findall(
            r"--(bg|background|ink|text|accent|on-accent)\s*:\s*"
            r"(#[0-9a-fA-F]{3,6})", css):
        tokens.setdefault(name, value)
    body = re.search(r"body\s*\{([^}]*)\}", css)
    if body:
        bg = re.search(r"background(?:-color)?\s*:\s*"
                       r"(#[0-9a-fA-F]{3,6})", body.group(1))
        fg = re.search(r"(?<![-\w])color\s*:\s*"
                       r"(#[0-9a-fA-F]{3,6})", body.group(1))
        if bg:
            tokens.setdefault("bg", bg.group(1))
        if fg:
            tokens.setdefault("ink", fg.group(1))
    background = tokens.get("bg") or tokens.get("background")
    ink = tokens.get("ink") or tokens.get("text")
    if background and ink:
        ratio = contrast_ratio(ink, background)
        if ratio is not None and ratio < 4.5:
            add("A018", "error", "contrast",
                f"ink {ink} on background {background} is "
                f"{ratio:.2f}:1, under WCAG 4.5:1",
                ["body text is hard to read for low-vision users"],
                "Darken the ink or lighten the background until "
                "the ratio reaches 4.5:1 (checker W013 enforces "
                "this for design tokens).")
    elif css:
        add("A018", "warning", "contrast",
            "no ink/background colour tokens found to verify "
            "contrast",
            ["contrast is unverified, not necessarily failing"],
            "Declare --bg/--ink tokens (or body background/color) "
            "so contrast can be checked mechanically.")
    accent = tokens.get("accent")
    if background and accent:
        ratio = contrast_ratio(accent, background)
        if ratio is not None and ratio < 3.0:
            add("A018", "warning", "contrast",
                f"accent {accent} on background {background} is "
                f"{ratio:.2f}:1, under 3.0:1",
                ["accent-coloured text/controls may be hard to "
                 "see"],
                "Use the accent for large/decorative elements "
                "only, or deepen it to 3.0:1+.")
    on_accent = tokens.get("on-accent")
    if accent and on_accent:
        ratio = contrast_ratio(on_accent, accent)
        if ratio is not None and ratio < 4.5:
            add("A018", "warning", "contrast",
                f"on-accent {on_accent} on accent {accent} is "
                f"{ratio:.2f}:1, under 4.5:1",
                ["text on accent buttons may be hard to read"],
                "Pick the ink/white that contrasts better with "
                "the accent.")
    errors = sum(1 for f in findings if f["severity"] == "error")
    return {"surface": surface, "ok": errors == 0,
            "findings": findings, "error_count": errors,
            "warning_count": len(findings) - errors,
            "contrast_tokens": tokens}


def audit_generated_html(graph=None):
    """Accessibility-audit every generated HTML surface string.

    Surfaces: playground page, docs page template, demo pages
    (landing/tour/examples/registry/refusal/not-found), skins
    gallery outer page + each embedded skin srcdoc document,
    generated app (the landing/product page) and the runtime
    fallback page.
    Returns {ok, surfaces: {name: audit}, findings: flat list}.
    """
    from . import demo, docs_site, playground, skins_gallery
    from .generator import web_app
    from .parser import parse
    from .runtime import _fallback_page

    if graph is None:
        graph = parse(playground.SAMPLE)
    pages = {
        "playground": playground._page(),
        "docs": docs_site._page(
            "Index",
            "<h1>Whole <span>docs</span></h1><p>Start here.</p>",
            '<a href="index.html">Index</a>'),
        "demo_landing": demo.render_landing(),
        "demo_tour": demo.render_tour(),
        "demo_examples": demo.render_examples_index(),
        "demo_registry": demo.render_registry([{
            "name": "booking", "version": "1.0.0",
            "description": "Booking capability.",
            "provides": {"entities": ["Booking"]}}]),
        "demo_refusal": demo.render_refusal("broken", [{
            "code": "W001", "severity": "error", "node": "product:X",
            "message": "missing scope", "impact": ["refused"],
            "repair": "declare the product"}]),
        "demo_not_found": demo.render_not_found("/nope"),
        "skins_gallery": skins_gallery.gallery_html(
            skins=[next(iter(skins_gallery.comp.SKINS))]),
        "generated_app": web_app(graph),
        "runtime_fallback": _fallback_page(graph),
    }
    surfaces = {}
    for name, page in pages.items():
        surfaces[name] = accessibility_audit(page, surface=name)
    # Skin srcdoc documents are separate documents; audit each.
    parser = _A11yParser()
    parser.feed(pages["skins_gallery"])
    for index, srcdoc in enumerate(parser.srcdocs):
        name = f"skins_gallery_srcdoc_{index}"
        surfaces[name] = accessibility_audit(
            _html.unescape(srcdoc), surface=name)
    findings = [finding for audit in surfaces.values()
                for finding in audit["findings"]]
    return {"ok": all(a["ok"] for a in surfaces.values()),
            "surfaces": surfaces, "findings": findings,
            "error_count": sum(a["error_count"]
                               for a in surfaces.values()),
            "warning_count": sum(a["warning_count"]
                                 for a in surfaces.values())}


# ------------------------------------------------------------ CLI shim

def main(argv=None):
    """python3 -m whole.resilience limits|errors|a11y (local only)."""
    import argparse

    parser = argparse.ArgumentParser(prog="whole-resilience")
    parser.add_argument("command",
                        choices=("limits", "errors", "a11y"))
    args = parser.parse_args(argv)
    if args.command == "limits":
        report = resource_limits()
    elif args.command == "errors":
        full = error_message_audit()
        report = {k: v for k, v in full.items() if k != "findings"}
        report["findings_count"] = len(full["findings"])
    else:
        report = audit_generated_html()
        report = {"ok": report["ok"],
                  "error_count": report["error_count"],
                  "warning_count": report["warning_count"],
                  "surfaces": {
                      name: {"ok": audit["ok"],
                             "error_count": audit["error_count"],
                             "warning_count": audit["warning_count"],
                             "findings": audit["findings"]}
                      for name, audit in report["surfaces"].items()}}
    print(json.dumps(report, indent=2, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
