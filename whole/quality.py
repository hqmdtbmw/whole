"""Whole v0.9 quality gate: coverage, mutation spot-checks, docs drift,
and the benchmark regression guard, in one stdlib-only module.

Run it (from the repo root)::

    python3 -m whole.quality                 # writes benchmark/QUALITY.md
    python3 -m whole.quality --strict        # exit 1 on any finding
    python3 -m whole.quality --out /tmp/Q.md --skip-benchmark

What it measures, honestly:

- **Coverage** is a bounded, deterministic *subset* workload (parse +
  check + simulate + generate three examples, refuse ``broken``, one
  runtime execution, small direct calls into primitives/query/depth),
  NOT the full test suite.  Line hits come from ``sys.monitoring``
  (Python 3.12+, falling back to ``sys.settrace``); the denominator is
  the executable-line set taken from the modules' code objects
  (``co_lines``), so blank/comment/docstring lines never count.
  Whole imports are lazy (inside functions) so a fresh
  ``python3 -m whole.quality`` process also counts import-time lines;
  in a long-lived process that already imported the core modules,
  module-level lines will read as missed and coverage is a floor.
- **Mutation spot-checks** take one rich, error-free base graph and
  break it one rule at a time (remove a required field, break a
  reference, bad contrast, money without policy/consent, enum /
  computed / view / notification / clock / bracket violations, ...),
  asserting the expected W-code appears.  A mutation whose expected
  code does NOT appear *survived*: it is reported as a finding for the
  coordinator, never silently fixed here.
- **Docs drift** verifies that README.md + AGENTS.md +
  docs/REFERENCE.md between them mention every CLI command (parsed
  from ``whole/cli.py`` choices), every checker W-code (ranges such as
  ``W000-W038`` count as mentioning each code in the range), and every
  registry module, and that the authoritative version strings agree
  (``whole/__init__.py``, ``pyproject.toml``, top CHANGELOG heading,
  ``benchmark/BASELINES.json`` toolchain_version, README title).
  Per-document gaps are reported as information, not drift: no single
  document is required to carry everything.
- **Benchmark guard** reuses ``whole.release`` (capture + compare
  against ``benchmark/BASELINES.json`` tolerances) and summarises
  regressions vs. benign changes.

Zero dependencies; local files only; no network.
"""
import argparse
import ast
import json
import os
import re
import sys
import time

CORE_MODULES = ("parser", "checker", "generator", "runtime", "typed",
                "depth", "query", "primitives")

DOC_FILES = ("README.md", "AGENTS.md", os.path.join("docs", "REFERENCE.md"))


def _repo_root(root=None):
    if root:
        return os.path.abspath(root)
    return os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


# ---------------------------------------------------------------- coverage

def executable_lines(path):
    """Executable line numbers of a .py file, from its code objects.

    Compiles the source and walks every nested code object collecting
    ``co_lines()`` line numbers.  This is the coverage denominator:
    comments, blanks and pure docstring lines are excluded, lines with
    several statements count once.
    """
    source = _read(path)
    code = compile(source, path, "exec")
    lines = set()
    stack = [code]
    while stack:
        current = stack.pop()
        for _start, _end, line in current.co_lines():
            if line is not None and line > 0:
                lines.add(line)
        for const in current.co_consts:
            if hasattr(const, "co_lines"):
                stack.append(const)
    # Docstrings are documentation, not behaviour: drop their lines
    # (a statement sharing a docstring's line would be dropped too;
    # that shape does not occur in this codebase).
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                             ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if (isinstance(first, ast.Expr)
                    and isinstance(first.value, ast.Constant)
                    and isinstance(first.value.value, str)):
                lines -= set(range(first.lineno, first.end_lineno + 1))
    return lines


def _measure_with_monitoring(fn, targets):
    """Run fn under sys.monitoring LINE events; return {path: {lines}}.

    Returning DISABLE after the first hit on a location keeps the
    overhead near zero: we only need the covered set, not hit counts.
    """
    monitoring = sys.monitoring
    tool_id = next(i for i in range(2, 6)
                   if monitoring.get_tool(i) is None)
    hits = {path: set() for path in targets}
    target_set = set(targets)

    def on_line(code, lineno):
        filename = os.path.abspath(code.co_filename)
        if filename in target_set:
            hits[filename].add(lineno)
        return monitoring.DISABLE

    monitoring.use_tool_id(tool_id, "whole-quality")
    try:
        monitoring.register_callback(tool_id, monitoring.events.LINE,
                                     on_line)
        monitoring.set_events(tool_id, monitoring.events.LINE)
        result = fn()
    finally:
        monitoring.set_events(tool_id, 0)
        monitoring.register_callback(tool_id, monitoring.events.LINE, None)
        monitoring.free_tool_id(tool_id)
    return hits, result


def _measure_with_settrace(fn, targets):
    """Fallback for Python < 3.12: sys.settrace line events."""
    hits = {path: set() for path in targets}
    target_set = set(targets)

    def tracer(frame, event, _arg):
        filename = os.path.abspath(frame.f_code.co_filename)
        if filename not in target_set:
            return None
        if event == "line":
            hits[filename].add(frame.f_lineno)
        return tracer

    previous = sys.gettrace()
    sys.settrace(tracer)
    try:
        result = fn()
    finally:
        sys.settrace(previous)
    return hits, result


def measure_coverage(fn, modules=CORE_MODULES, root=None, paths=None):
    """Run ``fn()`` once and report per-module line coverage.

    ``modules`` names files under ``<root>/whole/<name>.py``; pass
    ``paths`` (list of .py paths) instead for arbitrary files (tests).
    Returns a JSON-able dict (plus ``result``: whatever ``fn`` returned).
    """
    root = _repo_root(root)
    if paths is None:
        paths = [os.path.join(root, "whole", name + ".py")
                 for name in modules]
    paths = [os.path.abspath(p) for p in paths]
    denominators = {p: executable_lines(p) for p in paths}
    started = time.perf_counter()
    if hasattr(sys, "monitoring"):
        hits, result = _measure_with_monitoring(fn, paths)
        engine = "sys.monitoring"
    else:  # pragma: no cover - exercised only on Python < 3.12
        hits, result = _measure_with_settrace(fn, paths)
        engine = "sys.settrace"
    elapsed = time.perf_counter() - started

    per_module = {}
    total_exec = total_covered = 0
    for path in paths:
        executable = denominators[path]
        covered = hits.get(path, set()) & executable
        name = os.path.splitext(os.path.basename(path))[0]
        per_module[name] = {
            "path": os.path.relpath(path, root),
            "executable": len(executable),
            "covered": len(covered),
            "pct": round(100.0 * len(covered) / len(executable), 1)
                   if executable else 100.0,
            "missed": sorted(executable - covered),
        }
        total_exec += len(executable)
        total_covered += len(covered)
    return {
        "engine": engine,
        "elapsed_s": round(elapsed, 3),
        "modules": per_module,
        "total": {
            "executable": total_exec,
            "covered": total_covered,
            "pct": round(100.0 * total_covered / total_exec, 1)
                   if total_exec else 100.0,
        },
        "result": result,
    }


def default_workload(root=None):
    """The bounded coverage workload.  Deterministic, no network, no
    writes; returns a small summary dict so the run is auditable."""
    root = _repo_root(root)
    from .checker import check, errors
    from .generator import manifests, web_app
    from .parser import parse
    from .simulator import simulate

    summary = {}
    graphs = {}
    for name in ("barbershop", "clinic", "lvnchess", "broken"):
        source = _read(os.path.join(root, "examples", name + ".whole"))
        graph = parse(source)
        graphs[name] = graph
        diags = check(graph)
        entry = {"nodes": len(graph["nodes"]),
                 "errors": len(errors(diags)),
                 "warnings": len(diags) - len(errors(diags))}
        if not errors(diags):
            results = simulate(graph)
            entry["simulator"] = "%d/%d" % (
                sum(1 for r in results if r["passed"]), len(results))
            entry["generated_lines"] = len(web_app(graph).splitlines())
            entry["manifest_tools"] = len(
                manifests(graph).get("mcp_tools", []))
        summary[name] = entry

    # One real runtime execution (in-memory SQLite).
    from .runtime import WholeRuntime
    runtime = WholeRuntime(graphs["barbershop"])
    try:
        booked = runtime.execute(
            "BookHaircut", actor="Customer",
            inputs={"barber": "Ada", "service": "Cut", "slot": "10:00"})
        summary["runtime"] = {
            "booked_ok": bool(booked.get("ok")),
            "records": len(runtime.list_records("Booking")),
            "audit_events": len(runtime.audit_log()),
            "budget_diagnostics": len(runtime.budget_diagnostics()),
        }
    finally:
        runtime.close()

    # Small direct calls so primitives/query/depth paths that the
    # examples do not reach still execute real code (not mocks).
    from . import depth, primitives, query
    summary["primitives"] = {
        "enum_ok": primitives.validate_enum_value(
            "Enum[win, draw]", "win")[0],
        "datetime": primitives.format_datetime("2026-12-31T10:00:00+01:00"),
        "duration_s": primitives.parse_duration("14d").total_seconds(),
        "recurrence": len(primitives.expand_recurrence(
            "weekly:Mon,Wed", "2027-01-04", "2027-01-31")),
        "guard": primitives.evaluate_expression(
            "seats > 0", {"seats": 2}),
    }
    member = next(n for n in graphs["lvnchess"]["nodes"]
                  if n["name"] == "Member")
    summary["query"] = {
        "computed": query.evaluate_computed(
            member, {"member_code": "M1"}, {"Match": []},
            graphs["lvnchess"]),
        "view_rows": len(query.evaluate_view(
            {"name": "Recent", "fields": {
                "entity": "Match", "filter": "status = confirmed",
                "sort": ["score desc"], "empty": "none"}},
            [{"score": 1, "status": "confirmed"},
             {"score": 0, "status": "paired"}])),
    }
    tracker = depth.BudgetTracker(graphs["barbershop"])
    tracker.record("BookHaircut", latency_ms=12)
    summary["depth"] = {
        "budget_diagnostics": len(tracker.check()),
        "workflow": depth.run_workflow(
            parse(BASE_SOURCE), "ConfirmFlow",
            lambda step, inputs: {"ok": True}).get("status"),
    }
    return summary


WORKLOAD_DESCRIPTION = (
    "parse + check barbershop/clinic/lvnchess/broken; simulate + "
    "generate (web_app + manifests) the three clean examples; one "
    "in-memory runtime BookHaircut execution + records/audit/telemetry; "
    "small direct primitives/query/depth calls (enum, datetime, "
    "duration, recurrence, guard expression, computed field, view, "
    "budget tracker, one workflow run). Not the full test suite.")


# ------------------------------------------------------- mutation checks

BASE_SOURCE = '''
product Shop {
  outcome: "Members book and pay for sessions."
  targets: [web, server, agent_mcp]
}
actor Member
actor Coach extends Member
entity Session {
  fields: [code: Text unique, member: Text, slot: TimeRange, price: Money, seats: Quantity, rating: Integer, games: Integer, result: Enum[win, draw, loss] optional, status: Status]
  lifecycle: [requested, confirmed, completed, cancelled]
  invariant: "no two confirmed sessions overlap for one member"
  invariant: "seats never negative"
  computed: "games = count(sessions where status = confirmed)"
  privacy: "visible to the member and coach"
}
operation Book {
  actor: Member
  input: [code: Text, slot: TimeRange, price: Money]
  effect: "create Session with status confirmed"
  failure: "SlotTaken: offer nearest free slot"
  offline: "queue and reconcile"
}
operation Pay {
  actor: Member
  input: [session, amount: Money]
  effect: "charge the price and mark Session paid"
  failure: "PaymentFailed: keep booking, offer retry"
  offline: "pay on reconnect"
}
journey BookAndPay {
  steps: [choose_slot, Book, Pay, confirmation]
  empty: "no slots: offer tomorrow"
  error: "payment failed: booking kept"
  offline: "queue booking"
}
design ShopDesign {
  palette: "cream ground, ink text, one yellow accent"
  type: "grotesque headlines, readable sans body"
  voice: "direct and warm"
  motion: "fast and physical"
  background: "#FAF7EF"
  ink: "#1A1D16"
  accent: "#2E7D4F"
  font: "Georgia, serif"
  skin: editorial
}
surface MemberApp {
  actors: [Member]
  journeys: [BookAndPay]
  design: ShopDesign
}
policy Money {
  rule: "every payment audited; idempotent charges"
}
consent Payments {
  actor: Member
  operations: [Pay]
  limits: "max 50000 minor units per charge; revocable"
}
workflow ConfirmFlow {
  trigger: "deposit paid"
  steps: [Book]
  retry: "3 attempts"
  failure: "keep booking, tell member"
  compensation: [Book]
}
budget Latency {
  metric: "operation latency"
  limit: "200ms"
}
integration Mailer {
  provider: "local mailer"
  purpose: "send receipts"
  failure: "queue and retry"
}
logic Pricing {
  input: "session, price"
  output: "confirmed when paid"
}
unknown Provider {
  blocks: [Pay]
  question: "Which payment provider?"
  safe_default: cash_only
}
view Standings {
  entity: Session
  filter: "status = confirmed"
  group_by: [member]
  aggregate: [count as games]
  sort: [games desc]
  actor: Member
  empty: "no confirmed sessions yet"
}
notification Receipt {
  channel: email
  actor: Member
  subject: "Receipt"
  template: "Hi {member}"
  consent: "opted in at booking"
  operation: Pay
}
subscription Live {
  channel: sessions
  entity: Session
  events: [confirmed, completed]
  actor: Member
  empty: "nothing live yet"
}
clock SessionClock {
  duration: "60m"
  increment: "5s"
  expiry: Pay
}
'''


def _swap(old, new):
    def mutate(source):
        return source.replace(old, new, 1)
    return mutate


def _append(text):
    def mutate(source):
        return source + text
    return mutate


# (name, expected code, transform).  Each transform must change the
# base source; a no-op transform is itself reported as a finding.
MUTATIONS = [
    ("syntax: unclosed block", "W000",
     _append("\nentity Broken {\n  fields: [x]\n")),
    ("product: remove outcome", "W001",
     _swap('  outcome: "Members book and pay for sessions."\n', "")),
    ("product: remove targets", "W001",
     _swap("  targets: [web, server, agent_mcp]\n", "")),
    ("entity: remove fields", "W002",
     _swap("  fields: [code: Text unique, member: Text, slot: TimeRange,"
           " price: Money, seats: Quantity, rating: Integer,"
           " games: Integer, result: Enum[win, draw, loss] optional,"
           " status: Status]\n", "")),
    ("entity: remove lifecycle", "W002",
     _swap("  lifecycle: [requested, confirmed, completed, cancelled]\n",
           "")),
    ("entity: remove invariant", "W002",
     _swap('  invariant: "no two confirmed sessions overlap for one'
           ' member"\n  invariant: "seats never negative"\n', "")),
    ("entity: remove privacy", "W002",
     _swap('  privacy: "visible to the member and coach"\n', "")),
    ("operation: remove actor", "W003",
     _swap("operation Book {\n  actor: Member\n", "operation Book {\n")),
    ("operation: remove input", "W003",
     _swap("  input: [code: Text, slot: TimeRange, price: Money]\n", "")),
    ("operation: remove effect", "W003",
     _swap('  effect: "create Session with status confirmed"\n', "")),
    ("operation: remove failure", "W003",
     _swap('  failure: "SlotTaken: offer nearest free slot"\n', "")),
    ("operation: undeclared actor", "W003",
     _swap("operation Book {\n  actor: Member",
           "operation Book {\n  actor: Ghost")),
    ("journey: remove steps", "W004",
     _swap("  steps: [choose_slot, Book, Pay, confirmation]\n", "")),
    ("journey: remove empty", "W004",
     _swap('  empty: "no slots: offer tomorrow"\n', "")),
    ("journey: remove error", "W004",
     _swap('  error: "payment failed: booking kept"\n', "")),
    ("journey: remove offline", "W004",
     _swap('  offline: "queue booking"\n', "")),
    ("design: remove palette", "W005",
     _swap('  palette: "cream ground, ink text, one yellow accent"\n',
           "")),
    ("design: remove voice", "W005",
     _swap('  voice: "direct and warm"\n', "")),
    ("surface: remove journeys", "W005",
     _swap("  journeys: [BookAndPay]\n", "")),
    ("surface: remove design", "W005",
     _swap("  design: ShopDesign\n", "")),
    ("money: remove policy Money", "W006",
     _swap('policy Money {\n  rule: "every payment audited; idempotent'
           ' charges"\n}\n', "")),
    ("unknown: remove question", "W007",
     _swap('  question: "Which payment provider?"\n', "")),
    ("unknown: remove blocks", "W007",
     _swap("  blocks: [Pay]\n", "")),
    ("duplicate node", "W008", _append("\nactor Member\n")),
    ("surface: undeclared journey", "W008",
     _swap("journeys: [BookAndPay]", "journeys: [Nope]")),
    ("surface: undeclared design", "W008",
     _swap("design: ShopDesign", "design: Nope")),
    ("consent: remove limits", "W009",
     _swap('  limits: "max 50000 minor units per charge; revocable"\n',
           "")),
    ("consent: undeclared operation", "W009",
     _swap("  operations: [Pay]", "  operations: [GhostOp]")),
    ("money: remove consent node", "W009",
     _swap("consent Payments {\n  actor: Member\n  operations: [Pay]\n"
           '  limits: "max 50000 minor units per charge; revocable"\n}\n',
           "")),
    ("workflow: remove trigger", "W010",
     _swap('  trigger: "deposit paid"\n', "")),
    ("workflow: undeclared step", "W010",
     _swap("workflow ConfirmFlow {\n  trigger: \"deposit paid\"\n"
           "  steps: [Book]",
           "workflow ConfirmFlow {\n  trigger: \"deposit paid\"\n"
           "  steps: [GhostOp]")),
    ("budget: remove metric", "W011",
     _swap('  metric: "operation latency"\n', "")),
    ("budget: remove limit", "W011", _swap('  limit: "200ms"\n', "")),
    ("reference: effect creates undeclared entity", "W012",
     _swap('effect: "create Session', 'effect: "create Ghost')),
    ("reference: journey step undeclared operation", "W012",
     _swap("steps: [choose_slot, Book,", "steps: [choose_slot, GhostOp,")),
    ("reference: surface undeclared actor", "W012",
     _swap("  actors: [Member]", "  actors: [Ghost]")),
    ("design: ink/background contrast 1:1", "W013",
     _swap('ink: "#1A1D16"', 'ink: "#FAF7EF"')),
    ("design: slop palette", "W013",
     _swap('palette: "cream ground, ink text, one yellow accent"',
           'palette: "purple gradient with glassmorphism"')),
    ("actor: extends undeclared", "W014",
     _swap("actor Coach extends Member", "actor Coach extends Ghost")),
    ("actor: extends cycle", "W014",
     _swap("actor Member\n", "actor Member extends Coach\n")),
    ("integration: remove provider", "W015",
     _swap('  provider: "local mailer"\n', "")),
    ("integration: remove purpose", "W015",
     _swap('  purpose: "send receipts"\n', "")),
    ("typed: unknown type", "W016",
     _swap("code: Text unique", "code: Frobnicate unique")),
    ("typed: duplicate field", "W016",
     _swap("member: Text,", "member: Text, member: Text,")),
    ("effect: decrement undeclared field", "W017",
     _swap('effect: "create Session with status confirmed"',
           'effect: "create Session with status confirmed; '
           'decrement Session.nope by price"')),
    ("invariant: uniqueness names no field", "W018",
     _swap('invariant: "no two confirmed sessions overlap for one'
           ' member"', 'invariant: "unique"')),
    ("invariant: never-negative undeclared field", "W019",
     _swap('invariant: "seats never negative"',
           'invariant: "nope never negative"')),
    ("design: unknown skin", "W021",
     _swap("skin: editorial", "skin: sparkly")),
    ("entity: never written (dead scope)", "W022",
     _append("\nentity Orphan {\n  fields: [x: Text, status: Status]\n"
             "  lifecycle: [a, b]\n  invariant: \"x is set\"\n"
             "  privacy: \"nobody\"\n}\n")),
    ("computed: unknown dependency", "W023",
     _swap("count(sessions where", "count(nope where")),
    ("computed: dependency cycle", "W024",
     _swap('computed: "games = count(sessions where status = confirmed)"',
           'computed: "games = rating + 1"\n'
           '  computed: "rating = games + 1"')),
    ("computed: type mismatch", "W025",
     _swap("games: Integer", "games: Text")),
    ("view: undeclared entity", "W026",
     _swap("view Standings {\n  entity: Session",
           "view Standings {\n  entity: Ghost")),
    ("view: group_by undeclared field", "W026",
     _swap("group_by: [member]", "group_by: [nobody]")),
    ("composite invariant: undeclared field", "W027",
     _swap('invariant: "seats never negative"',
           'invariant: "composite: distinct [member, nope]"')),
    ("algorithm: unknown implementation", "W028",
     _append("\nalgorithm Swiss {\n  input: [x]\n  output: [y]\n"
             "  contract: [deterministic]\n  implementation: nope\n}\n")),
    ("design: component budget exceeded", "W030",
     _swap("skin: editorial", "skin: editorial\n  component_budget: 10")),
    ("guard: malformed expression", "W031",
     _swap("operation Book {\n  actor: Member",
           'operation Book {\n  actor: Member\n  guard: "seats >>"')),
    ("enum: duplicate value", "W032",
     _swap("Enum[win, draw, loss]", "Enum[win, win, loss]")),
    ("enum: non-exhaustive handles", "W032",
     _swap("operation Book {\n  actor: Member",
           "operation Book {\n  actor: Member\n"
           "  handles: [result=win]")),
    ("datetime: invalid declared value", "W033",
     _swap("operation Book {\n  actor: Member",
           'operation Book {\n  actor: Member\n'
           '  starts_at: "next Tuesday"')),
    ("recurrence: invalid declaration", "W034",
     _swap("operation Book {\n  actor: Member",
           'operation Book {\n  actor: Member\n'
           '  recurrence: "fortnightly-ish"')),
    ("file policy: invalid declaration", "W035",
     _swap("operation Book {\n  actor: Member",
           'operation Book {\n  actor: Member\n'
           '  file_policy: "max_size: banana; types: ???"')),
    ("notification: unknown channel", "W036",
     _swap("channel: email", "channel: pigeon")),
    ("notification: remove consent", "W036",
     _swap('  consent: "opted in at booking"\n', "")),
    ("notification: undeclared operation", "W036",
     _swap("  operation: Pay", "  operation: GhostOp")),
    ("clock: invalid duration", "W037",
     _swap('duration: "60m"', 'duration: "ages"')),
    ("subscription: undeclared entity", "W037",
     _swap("subscription Live {\n  channel: sessions\n  entity: Session",
           "subscription Live {\n  channel: sessions\n  entity: Ghost")),
    ("bracket: invalid declaration", "W038",
     _swap("operation Book {\n  actor: Member",
           'operation Book {\n  actor: Member\n'
           '  bracket: "round_robin_maybe"')),
    ("prize split: does not sum to 100", "W038",
     _swap("operation Book {\n  actor: Member",
           'operation Book {\n  actor: Member\n'
           '  prize_split: "50, 30, 10"')),
    ("tiebreaks: unknown name", "W038",
     _swap("operation Book {\n  actor: Member",
           "operation Book {\n  actor: Member\n"
           "  tiebreaks: [nonsense]")),
]


def _diagnostic_codes(source):
    """Sorted unique codes for a source; parse errors count as W000."""
    from .checker import check
    from .parser import ParseError, parse
    try:
        graph = parse(source)
    except ParseError as exc:
        return [exc.diagnostic()["code"]]
    return sorted({d["code"] for d in check(graph)})


def mutation_spot_checks(base_source=BASE_SOURCE, mutations=None):
    """Break the base graph one rule at a time; report the kill rate.

    ``mutations`` is a list of ``(name, expected_code, transform)``
    where transform maps base source -> mutated source.  A mutation is
    killed iff the expected code appears in the mutated graph's
    diagnostics.  Survivors are returned as ``findings``.
    """
    from .checker import check, errors
    from .parser import parse
    base_diags = check(parse(base_source))
    results = []
    for name, expected, transform in (MUTATIONS if mutations is None
                                      else mutations):
        mutated = transform(base_source)
        if mutated == base_source:
            results.append({
                "name": name, "expected": expected, "killed": False,
                "observed": [], "note": "mutation did not apply "
                "(transform was a no-op against the base source)"})
            continue
        observed = _diagnostic_codes(mutated)
        killed = expected in observed
        results.append({
            "name": name, "expected": expected, "killed": killed,
            "observed": observed,
            "note": "" if killed else
                    "SURVIVED: expected %s, checker produced %s"
                    % (expected, observed or "no diagnostics")})
    # W020 is telemetry, not a graph rule: blow the declared 200ms
    # latency budget in the tracker and expect the diagnostic there.
    if mutations is None:
        from .depth import BudgetTracker
        tracker = BudgetTracker(parse(base_source))
        tracker.record("Book", latency_ms=500)
        observed = sorted({d["code"] for d in tracker.check()})
        killed = "W020" in observed
        results.append({
            "name": "budget: telemetry blows declared limit",
            "expected": "W020", "killed": killed, "observed": observed,
            "note": "" if killed else
                    "SURVIVED: expected W020 from BudgetTracker, got %s"
                    % (observed or "no diagnostics")})
    killed_count = sum(1 for r in results if r["killed"])
    return {
        "base_errors": len(errors(base_diags)),
        "base_codes": sorted({d["code"] for d in base_diags}),
        "total": len(results),
        "killed": killed_count,
        "survived": len(results) - killed_count,
        "kill_rate_pct": round(100.0 * killed_count / len(results), 1)
                         if results else 100.0,
        "results": results,
        "findings": [r for r in results if not r["killed"]],
    }


# -------------------------------------------------------------- docs drift

def cli_commands(root=None):
    """CLI command names parsed from whole/cli.py (choices + specials)."""
    source = _read(os.path.join(_repo_root(root), "whole", "cli.py"))
    commands = []
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        for keyword in node.keywords:
            if keyword.arg == "choices" and isinstance(
                    keyword.value, (ast.List, ast.Tuple)):
                for elt in keyword.value.elts:
                    if isinstance(elt, ast.Constant) and isinstance(
                            elt.value, str):
                        commands.append(elt.value)
    # Commands dispatched before argparse (see cli.main).
    for special in ("doctor", "--version"):
        if special in source and special not in commands:
            commands.append(special)
    return commands


def checker_codes(root=None):
    source = _read(os.path.join(_repo_root(root), "whole", "checker.py"))
    return sorted(set(re.findall(r"\bW\d{3}\b", source)))


def registry_modules(root=None):
    """Registry module names: manifest name, else directory name."""
    registry = os.path.join(_repo_root(root), "registry")
    modules = []
    if os.path.isdir(registry):
        for entry in sorted(os.listdir(registry)):
            path = os.path.join(registry, entry)
            manifest = os.path.join(path, "manifest.json")
            if not os.path.isdir(path) or not os.path.isfile(manifest):
                continue
            try:
                name = json.loads(_read(manifest)).get("name") or entry
            except (ValueError, OSError):
                name = entry
            modules.append(name)
    return modules


def _mentioned_codes(text):
    """W-codes a document mentions, expanding W000-W038 style ranges."""
    codes = set(re.findall(r"\bW\d{3}\b", text))
    for lo, hi in re.findall(r"\bW(\d{3})\s*[-\u2013\u2014]\s*W?(\d{3})\b",
                             text):
        for number in range(int(lo), int(hi) + 1):
            codes.add("W%03d" % number)
    return codes


def _mentions_command(text, command):
    return bool(re.search(
        r"(?:whole\s+%s\b|`%s`)" % (re.escape(command),
                                     re.escape(command)), text))


def version_sources(root=None):
    """Authoritative version strings, by source (missing = absent)."""
    root = _repo_root(root)
    sources = {}
    init = os.path.join(root, "whole", "__init__.py")
    if os.path.isfile(init):
        match = re.search(r'__version__\s*=\s*"([^"]+)"', _read(init))
        if match:
            sources["whole/__init__.py"] = match.group(1)
    pyproject = os.path.join(root, "pyproject.toml")
    if os.path.isfile(pyproject):
        match = re.search(r'(?m)^version\s*=\s*"([^"]+)"', _read(pyproject))
        if match:
            sources["pyproject.toml"] = match.group(1)
    changelog = os.path.join(root, "CHANGELOG.md")
    if os.path.isfile(changelog):
        match = re.search(r"(?m)^##\s+(\d+\.\d+\.\d+)", _read(changelog))
        if match:
            sources["CHANGELOG.md (top entry)"] = match.group(1)
    baselines = os.path.join(root, "benchmark", "BASELINES.json")
    if os.path.isfile(baselines):
        try:
            version = json.loads(_read(baselines)).get("toolchain_version")
        except ValueError:
            version = None
        if version:
            sources["benchmark/BASELINES.json"] = version
    readme = os.path.join(root, "README.md")
    if os.path.isfile(readme):
        match = re.search(r"(?m)^#\s+Whole\s+v(\d+\.\d+)", _read(readme))
        if match:
            sources["README.md title (major.minor)"] = match.group(1)
    return sources


def docs_drift(root=None):
    """Structured drift between code and README/AGENTS/REFERENCE.

    Drift = an item mentioned in NONE of the three documents, a
    missing document, or disagreeing authoritative version strings.
    ``per_doc_gaps`` is informational only.
    """
    root = _repo_root(root)
    docs = {}
    drift = []
    for rel in DOC_FILES:
        path = os.path.join(root, rel)
        if os.path.isfile(path):
            docs[rel] = _read(path)
        else:
            drift.append({"kind": "missing_doc", "item": rel,
                          "present_in": [],
                          "message": "%s is missing" % rel})
    commands = cli_commands(root)
    codes = checker_codes(root)
    modules = registry_modules(root)

    def check_items(kind, items, present_fn):
        gaps = {}
        for rel, text in docs.items():
            gaps[rel] = [item for item in items
                         if not present_fn(text, item)]
        for item in items:
            present_in = [rel for rel, text in docs.items()
                          if present_fn(text, item)]
            if not present_in:
                drift.append({
                    "kind": kind, "item": item, "present_in": [],
                    "message": "%s %r is mentioned in none of %s"
                               % (kind, item, ", ".join(DOC_FILES))})
        return gaps

    per_doc_gaps = {
        "cli_commands": check_items("cli_command", commands,
                                    _mentions_command),
        "w_codes": check_items(
            "w_code", codes,
            lambda text, code: code in _mentioned_codes(text)),
        "registry_modules": check_items(
            "registry_module", modules,
            lambda text, name: bool(
                re.search(r"\b%s\b" % re.escape(name), text))),
    }

    versions = version_sources(root)
    full = {src: v for src, v in versions.items()
            if re.fullmatch(r"\d+\.\d+\.\d+", v)}
    if len(set(full.values())) > 1:
        drift.append({
            "kind": "version", "item": "toolchain version",
            "present_in": sorted(full),
            "message": "version strings disagree: %s"
                       % ", ".join("%s=%s" % kv
                                   for kv in sorted(full.items()))})
    title = versions.get("README.md title (major.minor)")
    package = versions.get("whole/__init__.py")
    if title and package and not package.startswith(title + "."):
        drift.append({
            "kind": "version", "item": "README title",
            "present_in": ["README.md"],
            "message": "README title v%s does not match package "
                       "version %s" % (title, package)})
    return {
        "docs_checked": list(DOC_FILES),
        "inventory": {"cli_commands": commands, "w_codes": codes,
                      "registry_modules": modules},
        "versions": versions,
        "per_doc_gaps": per_doc_gaps,
        "drift": drift,
        "ok": not drift,
    }


# ---------------------------------------------------------- benchmark guard

def benchmark_guard(root=None, current=None, baselines=None,
                    tolerances=None):
    """Compare a fresh benchmark capture with the stored baselines.

    Reuses ``whole.release`` capture/compare; pass ``current`` and/or
    ``baselines`` dicts to skip the capture / file read (tests).
    """
    root = _repo_root(root)
    from .release import capture_baselines, compare, load_baselines
    if baselines is None:
        baselines = load_baselines(
            os.path.join(root, "benchmark", "BASELINES.json"))
    if current is None:
        current = capture_baselines(os.path.join(root, "examples"))
    report = compare(current, baselines, tolerances)
    report["summary"] = (
        "OK: %d examples checked, no regressions (%d benign change(s))"
        % (report["checked"], len(report["changes"]))
        if report["ok"] else
        "REGRESSIONS: %d across %d checked example(s): %s"
        % (len(report["regressions"]), report["checked"],
           "; ".join(r["message"] for r in report["regressions"])))
    return report


# ------------------------------------------------------------------ report

def run_quality(root=None, include_benchmark=True):
    """All four gates; returns the structured report dict."""
    root = _repo_root(root)
    coverage = measure_coverage(lambda: default_workload(root), root=root)
    workload_summary = coverage.pop("result")
    return {
        "coverage": coverage,
        "workload": workload_summary,
        "mutations": mutation_spot_checks(),
        "docs": docs_drift(root),
        "benchmark": benchmark_guard(root) if include_benchmark else None,
    }


def format_report(report):
    """benchmark/QUALITY.md: real numbers, findings first-class."""
    from . import __version__
    cov = report["coverage"]
    mut = report["mutations"]
    docs = report["docs"]
    bench = report["benchmark"]
    lines = [
        "# Whole quality gate",
        "",
        "Toolchain %s, Python %s. Generated by `python3 -m "
        "whole.quality` (stdlib only, local files, no network). "
        "Re-run it; do not hand-edit the numbers."
        % (__version__, sys.version.split()[0]),
        "",
        "## Coverage (bounded subset workload)",
        "",
        "Engine: `%s`. Workload: %s" % (cov["engine"],
                                        WORKLOAD_DESCRIPTION),
        "",
        "This is **not** full-suite coverage: it is the floor the "
        "examples + one runtime execution + small direct calls reach. "
        "Module-level lines count only when the process imports the "
        "core modules inside the measurement (true for the CLI).",
        "",
        "| Module | Covered | Executable | Coverage |",
        "|---|---:|---:|---:|",
    ]
    for name in CORE_MODULES:
        row = cov["modules"][name]
        lines.append("| whole/%s.py | %d | %d | %.1f%% |"
                     % (name, row["covered"], row["executable"],
                        row["pct"]))
    lines += [
        "| **total** | **%d** | **%d** | **%.1f%%** |"
        % (cov["total"]["covered"], cov["total"]["executable"],
           cov["total"]["pct"]),
        "",
        "Workload summary: `%s` (%.2fs under measurement)."
        % (json.dumps(report["workload"], sort_keys=True,
                      default=str), cov["elapsed_s"]),
        "",
        "## Mutation spot-checks (checker rules)",
        "",
        "Base graph: %d error(s), codes %s. **%d/%d mutations killed "
        "(%.1f%%); %d survived.**"
        % (mut["base_errors"], mut["base_codes"], mut["killed"],
           mut["total"], mut["kill_rate_pct"], mut["survived"]),
        "",
    ]
    if mut["findings"]:
        lines += ["Surviving mutations are findings for the "
                  "coordinator (the checker was not changed here):", ""]
        for finding in mut["findings"]:
            lines.append("- **%s** (expected %s): %s"
                         % (finding["name"], finding["expected"],
                            finding["note"]))
        lines.append("")
    lines += [
        "| Mutation | Expected | Killed | Observed codes |",
        "|---|---|---|---|",
    ]
    for result in mut["results"]:
        lines.append("| %s | %s | %s | %s |"
                     % (result["name"], result["expected"],
                        "yes" if result["killed"] else "**NO**",
                        ", ".join(result["observed"]) or "-"))
    lines += [
        "",
        "Not graph-mutation reachable: W029 (algorithm output "
        "violating its contract is a runtime check in whole/query.py, "
        "covered by tests/test_v07_language.py). W020 is checked via "
        "the budget tracker above, not the graph checker.",
        "",
        "## Docs drift (README + AGENTS + docs/REFERENCE)",
        "",
        "Inventory: %d CLI commands, %d W-codes (%s-%s), %d registry "
        "modules (%s). Versions: %s."
        % (len(docs["inventory"]["cli_commands"]),
           len(docs["inventory"]["w_codes"]),
           docs["inventory"]["w_codes"][0],
           docs["inventory"]["w_codes"][-1],
           len(docs["inventory"]["registry_modules"]),
           ", ".join(docs["inventory"]["registry_modules"]),
           ", ".join("%s=%s" % kv
                     for kv in sorted(docs["versions"].items()))),
        "",
    ]
    if docs["drift"]:
        lines.append("**Drift found (%d):**" % len(docs["drift"]))
        lines.append("")
        for entry in docs["drift"]:
            lines.append("- %s" % entry["message"])
    else:
        lines.append("No drift: every command, W-code and registry "
                     "module is mentioned in at least one of the "
                     "three documents, and version strings agree.")
    lines += ["", "Per-document gaps (informational; no single "
              "document must carry everything):", ""]
    for kind in ("cli_commands", "w_codes", "registry_modules"):
        for rel in DOC_FILES:
            gaps = docs["per_doc_gaps"][kind].get(rel, [])
            lines.append("- %s missing from %s: %s"
                         % (kind, rel, ", ".join(gaps) or "none"))
    lines += ["", "## Benchmark guard", ""]
    if bench is None:
        lines.append("Skipped (--skip-benchmark).")
    else:
        lines.append(bench["summary"] + ".")
        lines.append("")
        lines.append("Tolerances: `%s`."
                     % json.dumps(bench["tolerances"], sort_keys=True))
        for change in bench["changes"]:
            lines.append("- change (not a regression): %s"
                         % change["message"])
    lines.append("")
    return "\n".join(lines)


def main(argv=None):
    """python3 -m whole.quality [--root DIR] [--out PATH] [--strict]
    [--skip-benchmark].  Exit 0 when the report is written; with
    --strict, exit 1 if any mutation survived, docs drifted, or the
    benchmark regressed."""
    parser = argparse.ArgumentParser(prog="whole.quality")
    parser.add_argument("--root", default=None,
                        help="repo root (default: package parent)")
    parser.add_argument("--out", default=None,
                        help="report path (default: "
                             "<root>/benchmark/QUALITY.md)")
    parser.add_argument("--strict", action="store_true",
                        help="exit 1 on surviving mutations, docs "
                             "drift, or benchmark regressions")
    parser.add_argument("--skip-benchmark", action="store_true",
                        help="skip the benchmark capture/compare")
    args = parser.parse_args(argv)
    root = _repo_root(args.root)
    report = run_quality(root, include_benchmark=not args.skip_benchmark)
    out = args.out or os.path.join(root, "benchmark", "QUALITY.md")
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        f.write(format_report(report))
    cov = report["coverage"]["total"]
    mut = report["mutations"]
    print("quality: coverage %.1f%% (%d/%d, subset workload); "
          "mutations %d/%d killed (%.1f%%), %d survived; docs drift "
          "%d; benchmark %s; wrote %s"
          % (cov["pct"], cov["covered"], cov["executable"],
             mut["killed"], mut["total"], mut["kill_rate_pct"],
             mut["survived"], len(report["docs"]["drift"]),
             "skipped" if report["benchmark"] is None
             else ("ok" if report["benchmark"]["ok"] else "REGRESSED"),
             out))
    if args.strict and (mut["survived"] or report["docs"]["drift"]
                        or (report["benchmark"]
                            and not report["benchmark"]["ok"])):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
