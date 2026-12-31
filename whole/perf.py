"""Performance + scale harness for Whole (v0.6 Lane 4).

Local only, standard library only. Three pieces:

1. ``synthetic_source(target_nodes)`` -- a deterministic, checker-clean
   ``.whole`` program with exactly ``target_nodes`` nodes: many actors,
   entities (typed fields; alternating uniqueness / overlap invariants),
   operations (a create per entity plus move operations), journeys,
   surfaces, and workflow/integration/logic/policy filler. The shape is
   deliberately regular -- it measures how the compiler scales with
   graph size, not how it handles any one real product.

2. ``run_perf(scales, repeats)`` -- median-of-repeats timings for the
   four pipeline stages (parse, check, simulate, build) at each scale,
   plus a cProfile hotspot table for the largest scale. "Build" is
   ``generator.web_app`` + ``generator.manifests`` + pretty JSON of the
   manifests, i.e. what ``whole build`` writes minus file I/O.

3. ``runtime_load_smoke`` / ``http_load_smoke`` -- concurrent operation
   calls (threads, released together on a barrier) against
   ``WholeRuntime`` directly and through the HTTP server, asserting
   audit-log integrity: one audit row per successful call, contiguous
   sequence numbers, unique idempotency keys, record count matching
   successes, and exactly one fresh execution when many threads retry
   with the same idempotency key.

Standalone use::

    python3 -m whole.perf                      # 1k/5k/10k, median of 3
    python3 -m whole.perf --scales 200,1000 --repeats 1
    python3 -m whole.perf --out benchmark/PERF.md --baseline before.json
    python3 -m whole.perf --json-out after.json
"""
import argparse
import cProfile
import io
import json
import os
import platform
import pstats
import statistics
import sys
import threading
import time
import tracemalloc
import urllib.request
from collections import Counter
from datetime import datetime, timezone

from .checker import check
from . import generator as _generator
from .generator import manifests, web_app
from .parser import parse
from .runtime import WholeRuntime, make_server
from .simulator import simulate

__all__ = [
    "synthetic_source", "synthetic_counts", "run_perf", "profile_pipeline",
    "profile_stages", "measure_memory", "runtime_soak",
    "runtime_load_smoke", "http_load_smoke", "machine_info",
    "render_perf_md", "render_rc2_md", "V06_BASELINE", "main",
]

# v0.6 after-optimisation medians from benchmark/PERF.md (same
# synthetic shape, same machine class; HTML output has since grown
# with rc1 features, so stage deltas vs v0.6 mix code growth with
# speed -- the rc1-before run in PERF-RC2.md is the clean compare).
V06_BASELINE = {
    1000: {"parse": 0.021, "check": 0.082, "simulate": 0.267,
           "build": 0.195, "total": 0.566},
    5000: {"parse": 0.140, "check": 0.507, "simulate": 1.538,
           "build": 1.399, "total": 3.584},
    10000: {"parse": 0.268, "check": 1.088, "simulate": 4.135,
            "build": 3.649, "total": 9.140},
}

# ----------------------------------------------------------------------
# Synthetic large graphs
# ----------------------------------------------------------------------

_ENTITY_FIELDS_UNIQUE = (
    "[code: Text unique, owner: Text, amount: Money, stock: Quantity, "
    "slot: TimeRange, contact: Email, status: Status]")
_ENTITY_FIELDS_OVERLAP = (
    "[code: Text, owner: Text, amount: Money, stock: Quantity, "
    "slot: TimeRange, contact: Email, status: Status]")
_CREATE_INPUT = (
    "[code: Text, owner: Text, amount: Money, stock: Quantity, "
    "slot: TimeRange, contact: Email]")
_JOURNEYS_PER_SURFACE = 25


def synthetic_counts(target_nodes):
    """Node-kind counts for a synthetic graph of exactly target_nodes.

    Proportions: ~8% actors, ~30% entities, ~35% operations (one create
    per entity plus move operations for the remainder), ~20% journeys,
    one surface per 25 journeys, fixed product/design/budget/policy,
    and the remainder split across workflow/integration/logic/policy.
    """
    if target_nodes < 40:
        raise ValueError("target_nodes must be at least 40 for a valid "
                         "synthetic graph shape")
    actors = max(2, round(0.08 * target_nodes))
    entities = max(2, round(0.30 * target_nodes))
    operations = max(entities, round(0.35 * target_nodes))
    journeys = max(1, round(0.20 * target_nodes))
    surfaces = max(1, -(-journeys // _JOURNEYS_PER_SURFACE))
    fixed = 4  # product, design, budget, policy Access
    filler = target_nodes - (actors + entities + operations + journeys
                             + surfaces + fixed)
    if filler < 0:  # very small targets: trim journeys first
        journeys += filler
        surfaces = max(1, -(-journeys // _JOURNEYS_PER_SURFACE))
        filler = target_nodes - (actors + entities + operations + journeys
                                 + surfaces + fixed)
    workflows = filler // 4
    integrations = filler // 4
    logics = filler // 4
    policies = filler - workflows - integrations - logics
    counts = {
        "product": 1, "actor": actors, "entity": entities,
        "operation": operations, "journey": journeys, "surface": surfaces,
        "design": 1, "budget": 1, "policy": 1 + policies,
        "workflow": workflows, "integration": integrations,
        "logic": logics,
    }
    assert sum(counts.values()) == target_nodes, counts
    return counts


def synthetic_source(target_nodes):
    """Deterministic checker-clean .whole source, exactly target_nodes."""
    c = synthetic_counts(target_nodes)
    actors, entities = c["actor"], c["entity"]
    operations, journeys = c["operation"], c["journey"]
    out = []
    out.append(f"# Synthetic scale graph: {target_nodes} nodes "
               "(whole.perf.synthetic_source).")
    out.append("product ScaleProduct {")
    out.append('  outcome: "Many typed records are created, moved and '
               'audited at scale."')
    out.append("  non_goals: [marketplace]")
    out.append("  targets: [web, server, agent_mcp]")
    out.append("}")
    out.append("")
    out.append("actor Actor0")
    for i in range(1, actors):
        out.append(f"actor Actor{i} extends Actor0")
    out.append("")
    for i in range(entities):
        unique = (i % 2 == 0)
        out.append(f"entity Item{i} {{")
        out.append("  fields: " + (_ENTITY_FIELDS_UNIQUE if unique
                                   else _ENTITY_FIELDS_OVERLAP))
        out.append("  lifecycle: [draft, active, completed, cancelled]")
        if unique:
            out.append('  invariant: "code is unique"')
        else:
            out.append('  invariant: "no two active records overlap '
                       'for one owner"')
        out.append('  invariant: "stock never goes below zero"')
        out.append('  privacy: "visible to the owner and Actor0"')
        out.append("}")
    out.append("")
    for i in range(entities):
        out.append(f"operation CreateItem{i} {{")
        out.append(f"  actor: Actor{i % actors}")
        out.append(f"  input: {_CREATE_INPUT}")
        out.append(f'  effect: "create Item{i} with status active"')
        out.append('  failure: "Duplicate: show the existing record, '
                   'never create twice"')
        out.append('  offline: "queue on device and reconcile"')
        out.append("}")
    for i in range(operations - entities):
        out.append(f"operation CompleteItem{i} {{")
        out.append(f"  actor: Actor{i % actors}")
        out.append(f"  input: [item{i}: Item{i}]")
        out.append(f'  effect: "move Item{i} to completed"')
        out.append('  failure: "NotFound: explain and offer to create"')
        out.append('  offline: "queue and apply on reconnect"')
        out.append("}")
    out.append("")
    for i in range(journeys):
        out.append(f"journey Journey{i} {{")
        out.append(f"  steps: [start_step, CreateItem{i % entities}, "
                   "confirmation]")
        out.append('  empty: "nothing yet: offer to create the first '
                   'record"')
        out.append('  error: "creation refused: show why and the next '
                   'step"')
        out.append('  offline: "queue the creation, status shown '
                   'honestly"')
        out.append("}")
    out.append("")
    out.append("design ScaleDesign {")
    out.append('  palette: "paper white ground, ink text, one green '
               'accent; bright and calm"')
    out.append('  type: "serif headlines, readable sans body; five '
               'sizes maximum"')
    out.append('  voice: "quiet and precise; every label says what '
               'happens next"')
    out.append('  motion: "gentle and physical; confirmation settles"')
    out.append('  background: "#FAF7EF"')
    out.append('  ink: "#1A1D16"')
    out.append('  accent: "#2E7D4F"')
    out.append('  font: "Georgia, serif"')
    out.append("}")
    out.append("")
    for s in range(c["surface"]):
        refs = [f"Journey{i}" for i in range(
            s * _JOURNEYS_PER_SURFACE,
            min(journeys, (s + 1) * _JOURNEYS_PER_SURFACE))]
        out.append(f"surface Surface{s} {{")
        out.append(f"  journeys: [{', '.join(refs)}]")
        out.append("  design: ScaleDesign")
        out.append("}")
    out.append("")
    out.append("policy Access {")
    out.append('  rule: "actors see only their own records unless '
               'Actor0"')
    out.append("}")
    out.append("budget ScaleBudget {")
    out.append('  metric: "operation latency"')
    out.append('  limit: "200ms"')
    out.append("}")
    for i in range(c["workflow"]):
        out.append(f"workflow Workflow{i} {{")
        out.append("  trigger: \"daily schedule\"")
        out.append(f"  steps: [CreateItem{i % entities}]")
        out.append('  failure: "report the failed step to the owner"')
        out.append('  retry: "retry twice with backoff"')
        out.append('  compensation: "cancel the created record"')
        out.append("}")
    for i in range(c["integration"]):
        out.append(f"integration Integration{i} {{")
        out.append('  provider: "LocalStub"')
        out.append(f"  operations: [CreateItem{i % entities}]")
        out.append('  failure: "time out, queue, and tell the owner"')
        out.append("}")
    for i in range(c["logic"]):
        out.append(f"logic Logic{i} {{")
        out.append("  input: [amount: Money]")
        out.append("  output: [total: Money]")
        out.append("}")
    for i in range(c["policy"] - 1):
        out.append(f"policy Policy{i} {{")
        out.append(f'  rule: "rule {i} is audited and revocable"')
        out.append("}")
    return "\n".join(out) + "\n"


# ----------------------------------------------------------------------
# Timing harness
# ----------------------------------------------------------------------

def machine_info():
    cpu = platform.processor() or ""
    try:
        with open("/proc/cpuinfo", encoding="utf-8") as f:
            for line in f:
                if line.startswith("model name"):
                    cpu = line.split(":", 1)[1].strip()
                    break
    except OSError:
        pass
    return {
        "platform": platform.platform(),
        "python": platform.python_version(),
        "implementation": platform.python_implementation(),
        "cpu": cpu or "unknown",
        "cpu_count": os.cpu_count(),
    }


def _clear_effect_cache():
    # Cold-cache repeats: a one-shot CLI build/simulate starts with an
    # empty parse_effect cache, so repeats must too. Sharing *within*
    # one stage run (manifests + web_app, simulator main loop +
    # try_execute) still counts, as it would in that one-shot run.
    for name in ("_PARSE_EFFECT_CACHE", "_PARSE_EFFECT_LISTS",
                 "_PARSE_EFFECT_ALIAS", "_PARSE_EFFECT_LOWER",
                 "_CANON_PLAIN_CACHE", "_CANON_REF_CACHE",
                 "_HUMANIZE_CACHE", "_PLURAL_CACHE"):
        cache = getattr(_generator, name, None)
        if cache is not None:
            cache.clear()


def _measure(fn, repeats, setup=None):
    """(median_s, min_s, max_s, last_result) over repeats runs."""
    times, result = [], None
    for _ in range(repeats):
        if setup is not None:
            setup()
        start = time.perf_counter()
        result = fn()
        times.append(time.perf_counter() - start)
    return statistics.median(times), min(times), max(times), result


def _build(graph):
    html = web_app(graph)
    manifest = manifests(graph)
    manifest_json = json.dumps(manifest, indent=2, sort_keys=True)
    return html, manifest, manifest_json


def measure_scale(target_nodes, repeats=3):
    source = synthetic_source(target_nodes)
    parse_med, parse_min, parse_max, graph = _measure(
        lambda: parse(source), repeats)
    check_med, check_min, check_max, diags = _measure(
        lambda: check(graph), repeats)
    sim_med, sim_min, sim_max, sim = _measure(
        lambda: simulate(graph), repeats, setup=_clear_effect_cache)
    build_med, build_min, build_max, built = _measure(
        lambda: _build(graph), repeats, setup=_clear_effect_cache)
    html, manifest, manifest_json = built
    errors = [d for d in diags if d["severity"] == "error"]
    warnings = [d for d in diags if d["severity"] == "warning"]
    return {
        "target_nodes": target_nodes,
        "nodes": len(graph["nodes"]),
        "nodes_by_kind": dict(sorted(Counter(
            n["kind"] for n in graph["nodes"]).items())),
        "source_bytes": len(source.encode("utf-8")),
        "source_lines": source.count("\n"),
        "checker_errors": len(errors),
        "checker_warnings": len(warnings),
        "simulator_passed": sum(1 for r in sim if r["passed"]),
        "simulator_total": len(sim),
        "html_bytes": len(html.encode("utf-8")),
        "manifest_bytes": len(manifest_json.encode("utf-8")),
        "manifest_operations": len(manifest.get("api", [])),
        "repeats": repeats,
        "seconds": {
            "parse": parse_med, "check": check_med,
            "simulate": sim_med, "build": build_med,
            "total": parse_med + check_med + sim_med + build_med,
        },
        "seconds_min": {"parse": parse_min, "check": check_min,
                        "simulate": sim_min, "build": build_min},
        "seconds_max": {"parse": parse_max, "check": check_max,
                        "simulate": sim_max, "build": build_max},
    }


def profile_pipeline(target_nodes, top=15):
    """cProfile check+simulate+build (parse excluded: it is linear and
    small) on one synthetic graph; returns top rows by cumulative time."""
    graph = parse(synthetic_source(target_nodes))
    _clear_effect_cache()

    def pipeline():
        check(graph)
        simulate(graph)
        _build(graph)

    profiler = cProfile.Profile()
    profiler.enable()
    pipeline()
    profiler.disable()
    stats = pstats.Stats(profiler, stream=io.StringIO())
    stats.sort_stats("cumulative")
    rows = []
    for func, (cc, nc, tt, ct, _callers) in list(
            stats.stats.items()):
        rows.append({"function": f"{func[2]} ({os.path.basename(func[0])}"
                                 f":{func[1]})",
                     "calls": nc, "tottime_s": tt, "cumulative_s": ct})
    rows.sort(key=lambda r: r["cumulative_s"], reverse=True)
    total = rows[0]["cumulative_s"] if rows else 0.0
    for row in rows[:top]:
        row["cumulative_pct"] = (100.0 * row["cumulative_s"] / total
                                 if total else 0.0)
    return {"target_nodes": target_nodes, "total_s": total,
            "top": rows[:top]}


def profile_stages(target_nodes, top=10):
    """cProfile per stage (check/simulate/build), top rows by tottime.

    The combined profile_pipeline ranking mixes stages; per-stage
    tottime is what identifies the worst hotspot inside each stage.
    Simulate/build start with cold generator caches, as in
    measure_scale."""
    graph = parse(synthetic_source(target_nodes))
    stages = {}
    for name, fn in (("check", lambda: check(graph)),
                     ("simulate", lambda: simulate(graph)),
                     ("build", lambda: _build(graph))):
        _clear_effect_cache()
        profiler = cProfile.Profile()
        profiler.enable()
        fn()
        profiler.disable()
        stats = pstats.Stats(profiler, stream=io.StringIO())
        rows = [{"function": f"{func[2]} ({os.path.basename(func[0])}"
                              f":{func[1]})",
                 "calls": nc, "tottime_s": tt, "cumulative_s": ct}
                for func, (cc, nc, tt, ct, _c) in stats.stats.items()]
        rows.sort(key=lambda r: r["tottime_s"], reverse=True)
        stages[name] = {"total_s": sum(r["tottime_s"] for r in rows),
                        "top": rows[:top]}
    return {"target_nodes": target_nodes, "stages": stages}


# ----------------------------------------------------------------------
# Memory bounds (tracemalloc peaks)
# ----------------------------------------------------------------------

def _traced(fn):
    """(peak_bytes, current_bytes, result) for one tracemalloc session."""
    tracemalloc.start()
    try:
        result = fn()
        current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return peak, current, result


def measure_memory(target_nodes):
    """tracemalloc peak per stage plus a retaining whole pipeline.

    Parse is traced from source (its peak includes the graph).
    Check/simulate/build are traced on the pre-parsed graph, so
    their peaks are stage allocations on top of the graph, which
    itself was allocated outside tracing. The pipeline row traces
    parse+check+simulate+build retaining every output (graph,
    diagnostics, simulation results, HTML, manifests, manifest
    JSON) -- the honest upper bound for a one-shot build process.
    Tracemalloc counts Python allocations only (not interpreter,
    code, or allocator arenas) and slows execution several-fold;
    peaks are bounds for regression detection, not RSS.
    """
    source = synthetic_source(target_nodes)
    parse_peak, parse_current, graph = _traced(lambda: parse(source))
    peaks = {"parse": parse_peak}
    for name, fn in (("check", lambda: check(graph)),
                     ("simulate", lambda: simulate(graph)),
                     ("build", lambda: _build(graph))):
        _clear_effect_cache()
        peaks[name], _current, _result = _traced(fn)

    def pipeline():
        _clear_effect_cache()
        whole_graph = parse(source)
        diags = check(whole_graph)
        sim = simulate(whole_graph)
        built = _build(whole_graph)
        return whole_graph, diags, sim, built

    pipeline_peak, pipeline_current, _kept = _traced(pipeline)
    rss_kib = None
    try:
        import resource
        rss_kib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    except (ImportError, OSError, ValueError):
        pass
    return {
        "target_nodes": target_nodes,
        "nodes": len(graph["nodes"]),
        "source_bytes": len(source.encode("utf-8")),
        "peak_bytes": peaks,
        "parse_retained_bytes": parse_current,
        "pipeline_peak_bytes": pipeline_peak,
        "pipeline_retained_bytes": pipeline_current,
        "process_peak_rss_kib": rss_kib,
    }


# ----------------------------------------------------------------------
# Runtime load smoke (concurrency + audit integrity + idempotency)
# ----------------------------------------------------------------------

def _load_inputs(tag, i):
    return {"code": f"{tag}-{i}", "owner": f"owner-{tag}-{i}",
            "amount": 100 + i, "stock": 5, "slot": "10:00-11:00",
            "contact": f"user{i}@example.com"}


def _run_concurrent(workers):
    """Run worker callables released together; return list of results.

    Any exception in a worker is re-raised here so a smoke failure is
    loud, never a silently missing result."""
    barrier = threading.Barrier(len(workers))
    results = [None] * len(workers)
    failures = []

    def run(index, fn):
        try:
            barrier.wait(timeout=30)
            results[index] = fn()
        except Exception as exc:  # noqa: BLE001 - re-raised below
            failures.append(exc)

    threads = [threading.Thread(target=run, args=(i, fn))
               for i, fn in enumerate(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    if any(t.is_alive() for t in threads):
        raise RuntimeError("concurrent workers did not finish in 60s")
    if failures:
        raise RuntimeError(f"concurrent worker failed: {failures[0]!r}")
    return results


def _audit_integrity(audit, expected_rows):
    seqs = [row["seq"] for row in audit]
    keys = [row["idempotency_key"] for row in audit
            if row["idempotency_key"]]
    return {
        "audit_rows": len(audit),
        "expected_rows": expected_rows,
        "seq_contiguous": seqs == list(range(1, len(audit) + 1)),
        "keys_unique": len(keys) == len(set(keys)),
        "all_ok": all(row["result"].get("ok") for row in audit),
    }


def runtime_load_smoke(threads=8, per_thread=25, retry_threads=16):
    """Concurrent WholeRuntime.execute calls + same-key retry storm."""
    graph = parse(synthetic_source(120))
    runtime = WholeRuntime(graph)
    try:
        total = threads * per_thread
        workers = []
        for t in range(threads):
            def work(t=t):
                return [runtime.execute(
                    "CreateItem0", actor="Actor0",
                    inputs=_load_inputs(f"t{t}", i),
                    idempotency_key=f"load-{t}-{i}")
                    for i in range(per_thread)]
            workers.append(work)
        start = time.perf_counter()
        batches = _run_concurrent(workers)
        elapsed = time.perf_counter() - start
        results = [r for batch in batches for r in batch]
        successes = sum(1 for r in results if r.get("ok"))
        audit_after_load = runtime.audit_log()
        integrity = _audit_integrity(audit_after_load, total)

        # Retry storm: many threads, one idempotency key, same inputs.
        retry_inputs = _load_inputs("retry", 0)
        retry_workers = [
            (lambda: runtime.execute(
                "CreateItem0", actor="Actor0", inputs=dict(retry_inputs),
                idempotency_key="retry-storm"))
            for _ in range(retry_threads)]
        retry_results = _run_concurrent(retry_workers)
        fresh = sum(1 for r in retry_results
                    if r.get("ok") and not r.get("replayed"))
        replayed = sum(1 for r in retry_results if r.get("replayed"))
        audit_final = runtime.audit_log()
        records = runtime.list_records("Item0")
        return {
            "threads": threads, "per_thread": per_thread,
            "calls": total, "successes": successes,
            "elapsed_s": elapsed,
            "calls_per_second": total / elapsed if elapsed else 0.0,
            "integrity_after_load": integrity,
            "retry_threads": retry_threads,
            "retry_fresh": fresh, "retry_replayed": replayed,
            "audit_rows_final": len(audit_final),
            "audit_delta_for_retries": len(audit_final)
                                       - len(audit_after_load),
            "records": len(records),
            "expected_records": successes + fresh,
            "ok": (successes == total
                   and integrity["audit_rows"] == total
                   and integrity["seq_contiguous"]
                   and integrity["keys_unique"] and integrity["all_ok"]
                   and fresh == 1 and replayed == retry_threads - 1
                   and len(audit_final) == total + 1
                   and len(records) == successes + fresh),
        }
    finally:
        runtime.close()


def http_load_smoke(threads=8, per_thread=10, retry_threads=12):
    """Same integrity checks through the threaded HTTP server."""
    graph = parse(synthetic_source(120))
    server = make_server(graph, host="127.0.0.1", port=0)
    port = server.server_address[1]
    serving = threading.Thread(target=server.serve_forever, daemon=True)
    serving.start()

    def post(payload):
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/operations/CreateItem0",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read())

    try:
        total = threads * per_thread
        workers = []
        for t in range(threads):
            def work(t=t):
                return [post({"actor": "Actor0",
                              "inputs": _load_inputs(f"h{t}", i),
                              "idempotency_key": f"http-{t}-{i}"})
                        for i in range(per_thread)]
            workers.append(work)
        start = time.perf_counter()
        batches = _run_concurrent(workers)
        elapsed = time.perf_counter() - start
        results = [r for batch in batches for r in batch]
        successes = sum(1 for status, body in results
                        if status == 200 and body.get("ok"))
        audit_after_load = server.runtime.audit_log()
        integrity = _audit_integrity(audit_after_load, total)

        retry_payload = {"actor": "Actor0",
                         "inputs": _load_inputs("hretry", 0),
                         "idempotency_key": "http-retry-storm"}
        retry_results = _run_concurrent(
            [(lambda: post(dict(retry_payload)))
             for _ in range(retry_threads)])
        fresh = sum(1 for _s, b in retry_results
                    if b.get("ok") and not b.get("replayed"))
        replayed = sum(1 for _s, b in retry_results if b.get("replayed"))
        audit_final = server.runtime.audit_log()
        records = server.runtime.list_records("Item0")
        return {
            "threads": threads, "per_thread": per_thread,
            "calls": total, "successes": successes,
            "elapsed_s": elapsed,
            "calls_per_second": total / elapsed if elapsed else 0.0,
            "integrity_after_load": integrity,
            "retry_threads": retry_threads,
            "retry_fresh": fresh, "retry_replayed": replayed,
            "audit_rows_final": len(audit_final),
            "audit_delta_for_retries": len(audit_final)
                                       - len(audit_after_load),
            "records": len(records),
            "expected_records": successes + fresh,
            "ok": (successes == total
                   and integrity["audit_rows"] == total
                   and integrity["seq_contiguous"]
                   and integrity["keys_unique"] and integrity["all_ok"]
                   and fresh == 1 and replayed == retry_threads - 1
                   and len(audit_final) == total + 1
                   and len(records) == successes + fresh),
        }
    finally:
        server.shutdown()
        server.server_close()
        server.runtime.close()
        serving.join(timeout=10)


def runtime_soak(threads=16, per_thread=50, entities=8,
                 retry_threads=16, readers=2):
    """Sustained concurrent runtime soak with exact audit accounting.

    ``threads`` writers each issue ``per_thread`` creates spread over
    ``entities`` entities (unique-invariant and overlap-invariant
    alike); every tenth call per writer deliberately duplicates its
    first call's inputs under a fresh idempotency key, so it must be
    refused by the invariant. ``readers`` threads concurrently read
    the audit log and record lists, asserting every audit snapshot
    has contiguous sequence numbers. A same-key retry storm follows.

    Exact expectations (asserted in ``ok``): audit rows == fresh
    executions (successes + refusals; replays add none), successes
    == calls - deliberate duplicates, refusals == deliberate
    duplicates, sequence contiguous from 1, idempotency keys unique,
    records per entity == successes aimed at that entity (+1 for the
    retry storm's single fresh execution).
    """
    graph = parse(synthetic_source(200))
    counts = synthetic_counts(200)
    actors = counts["actor"]
    if entities > counts["entity"]:
        raise ValueError("entities exceeds synthetic entity count")
    runtime = WholeRuntime(graph)
    stop_readers = threading.Event()
    reader_stats = {"reads": 0, "errors": []}

    def reader():
        while not stop_readers.is_set():
            try:
                audit = runtime.audit_log()
                seqs = [row["seq"] for row in audit]
                if seqs != list(range(1, len(audit) + 1)):
                    reader_stats["errors"].append(
                        f"non-contiguous seq snapshot len={len(audit)}")
                    return
                runtime.list_records("Item0")
                reader_stats["reads"] += 1
            except Exception as exc:  # noqa: BLE001 - reported in ok
                reader_stats["errors"].append(repr(exc))
                return

    try:
        duplicates_per_thread = per_thread // 10
        workers = []
        for t in range(threads):
            def work(t=t):
                outcomes = []
                for i in range(per_thread):
                    entity = (t + i) % entities
                    duplicate = (i % 10 == 9)
                    # Duplicate of this writer's first call: same
                    # entity/inputs, fresh key -> invariant refusal.
                    src_i = 0 if duplicate else i
                    src_entity = (t + src_i) % entities
                    result = runtime.execute(
                        f"CreateItem{src_entity}",
                        actor=f"Actor{src_entity % actors}",
                        inputs=_load_inputs(f"s{t}", src_i),
                        idempotency_key=f"soak-{t}-{i}")
                    outcomes.append((src_entity, bool(result.get("ok")),
                                     duplicate))
                return outcomes
            workers.append(work)
        reader_threads = [threading.Thread(target=reader, daemon=True)
                          for _ in range(readers)]
        for thread in reader_threads:
            thread.start()
        start = time.perf_counter()
        try:
            batches = _run_concurrent(workers)
        finally:
            stop_readers.set()
            for thread in reader_threads:
                thread.join(timeout=10)
        elapsed = time.perf_counter() - start
        outcomes = [o for batch in batches for o in batch]
        calls = threads * per_thread
        successes = sum(1 for _e, ok, _d in outcomes if ok)
        refusals = calls - successes
        expected_refusals = threads * duplicates_per_thread
        audit = runtime.audit_log()
        integrity = _audit_integrity(audit, calls)
        audit_ok = sum(1 for row in audit if row["result"].get("ok"))
        expected_records = {}
        for entity, ok, _d in outcomes:
            if ok:
                expected_records[entity] = \
                    expected_records.get(entity, 0) + 1

        retry_inputs = _load_inputs("soak-retry", 0)
        retry_results = _run_concurrent([
            (lambda: runtime.execute(
                "CreateItem0", actor="Actor0",
                inputs=dict(retry_inputs),
                idempotency_key="soak-retry-storm"))
            for _ in range(retry_threads)])
        fresh = sum(1 for r in retry_results
                    if r.get("ok") and not r.get("replayed"))
        replayed = sum(1 for r in retry_results if r.get("replayed"))
        audit_final = runtime.audit_log()
        records = {e: len(runtime.list_records(f"Item{e}"))
                   for e in range(entities)}
        expected_final = dict(expected_records)
        expected_final[0] = expected_final.get(0, 0) + fresh
        records_exact = all(
            records[e] == expected_final.get(e, 0)
            for e in range(entities))
        return {
            "threads": threads, "per_thread": per_thread,
            "entities": entities, "readers": readers,
            "reader_reads": reader_stats["reads"],
            "reader_errors": reader_stats["errors"],
            "calls": calls, "successes": successes,
            "refusals": refusals,
            "expected_refusals": expected_refusals,
            "elapsed_s": elapsed,
            "calls_per_second": calls / elapsed if elapsed else 0.0,
            "audit_rows": len(audit), "audit_ok_rows": audit_ok,
            "integrity": integrity,
            "retry_threads": retry_threads,
            "retry_fresh": fresh, "retry_replayed": replayed,
            "audit_rows_final": len(audit_final),
            "records_by_entity": records,
            "expected_records_by_entity": {
                e: expected_final.get(e, 0) for e in range(entities)},
            "records_exact": records_exact,
            "ok": (successes == calls - expected_refusals
                   and refusals == expected_refusals
                   and len(audit) == calls and audit_ok == successes
                   and integrity["seq_contiguous"]
                   and integrity["keys_unique"]
                   and not reader_stats["errors"]
                   and fresh == 1 and replayed == retry_threads - 1
                   and len(audit_final) == calls + 1
                   and records_exact),
        }
    finally:
        stop_readers.set()
        runtime.close()


# ----------------------------------------------------------------------
# Whole run + report
# ----------------------------------------------------------------------

def run_perf(scales=(1000, 5000, 10000), repeats=3, load=True,
             profile=True, memory=True, soak=True,
             stage_profiles=False):
    rows = [measure_scale(n, repeats=repeats) for n in scales]
    result = {
        "generated_at": datetime.now(timezone.utc).isoformat(
            timespec="seconds"),
        "machine": machine_info(),
        "repeats": repeats,
        "scales": rows,
        "profile": profile_pipeline(max(scales)) if profile else None,
        "stage_profiles": (profile_stages(max(scales))
                           if stage_profiles else None),
        "memory": ([measure_memory(n) for n in scales]
                   if memory else None),
        "load": None,
        "soak": None,
    }
    if load:
        result["load"] = {
            "runtime": runtime_load_smoke(),
            "http": http_load_smoke(),
        }
        for name, smoke in result["load"].items():
            if not smoke["ok"]:
                raise RuntimeError(f"{name} load smoke integrity "
                                   f"failed: {smoke}")
    if soak:
        result["soak"] = runtime_soak()
        if not result["soak"]["ok"]:
            raise RuntimeError("runtime soak integrity failed: "
                               f"{result['soak']}")
    return result


def _fmt_s(seconds):
    if seconds < 0.01:
        return f"{seconds * 1000:.1f} ms"
    return f"{seconds:.3f} s"


def _scale_table(rows):
    lines = [
        "| Nodes | Source | Parse | Check | Simulate | Build | Total "
        "| Checker | Simulator | HTML | Manifests |",
        "|---:|---:|---:|---:|---:|---:|---:|---|---|---:|---:|",
    ]
    for r in rows:
        s = r["seconds"]
        lines.append(
            f"| {r['nodes']:,} | {r['source_bytes'] / 1024:.0f} KiB "
            f"| {_fmt_s(s['parse'])} | {_fmt_s(s['check'])} "
            f"| {_fmt_s(s['simulate'])} | {_fmt_s(s['build'])} "
            f"| {_fmt_s(s['total'])} "
            f"| {r['checker_errors']} err / {r['checker_warnings']} warn "
            f"| {r['simulator_passed']:,}/{r['simulator_total']:,} "
            f"| {r['html_bytes'] / 1024:.0f} KiB "
            f"| {r['manifest_bytes'] / 1024:.0f} KiB |")
    return lines


def _mib(num_bytes):
    return f"{num_bytes / 1048576:.1f} MiB"


def _memory_lines(memory):
    lines = [
        "## Memory bounds (tracemalloc peak)",
        "",
        "| Nodes | Parse peak | Check peak | Simulate peak | "
        "Build peak | Whole pipeline peak (retaining outputs) |",
        "|---:|---:|---:|---:|---:|---:|",
    ]
    for row in memory:
        peak = row["peak_bytes"]
        lines.append(
            f"| {row['nodes']:,} | {_mib(peak['parse'])} "
            f"| {_mib(peak['check'])} | {_mib(peak['simulate'])} "
            f"| {_mib(peak['build'])} "
            f"| {_mib(row['pipeline_peak_bytes'])} |")
    lines += [
        "",
        "Parse peak includes the graph; check/simulate/build peaks "
        "are stage allocations on top of the pre-parsed graph. The "
        "pipeline peak traces parse+check+simulate+build retaining "
        "graph, diagnostics, simulation results, HTML, manifests "
        "and manifest JSON -- the one-shot-process upper bound. "
        "Tracemalloc counts Python allocations only, not RSS.",
        "",
    ]
    return lines


def _soak_lines(soak):
    return [
        "## Concurrent runtime soak (exact audit accounting)",
        "",
        f"- {soak['threads']} writer threads x {soak['per_thread']} "
        f"creates over {soak['entities']} entities + "
        f"{soak['readers']} concurrent audit/record readers "
        f"({soak['reader_reads']} reads, errors: "
        f"{soak['reader_errors']}) = {soak['calls']} calls in "
        f"{_fmt_s(soak['elapsed_s'])} "
        f"({soak['calls_per_second']:.0f} calls/s): "
        f"{soak['successes']} succeeded, {soak['refusals']} refused "
        f"(expected {soak['expected_refusals']} deliberate "
        f"duplicates). Audit rows {soak['audit_rows']} = fresh "
        f"executions, ok rows {soak['audit_ok_rows']} = successes, "
        f"sequence contiguous: "
        f"{soak['integrity']['seq_contiguous']}, idempotency keys "
        f"unique: {soak['integrity']['keys_unique']}. Retry storm: "
        f"{soak['retry_threads']} threads, one key -> "
        f"{soak['retry_fresh']} fresh + {soak['retry_replayed']} "
        f"replayed; final audit rows {soak['audit_rows_final']} = "
        f"calls + 1. Records per entity exact: "
        f"{soak['records_exact']} ({soak['records_by_entity']}). "
        f"Integrity ok: {soak['ok']}.",
        "",
    ]


def render_perf_md(result, baseline=None):
    machine = result["machine"]
    rows = result["scales"]
    lines = [
        "# Whole performance + scale",
        "",
        "Generated by `python3 -m whole.perf --out benchmark/PERF.md` "
        f"on {result['generated_at']} (UTC). Median of "
        f"{result['repeats']} repeats per stage; single machine: "
        f"{machine['cpu']}, {machine['cpu_count']} CPUs visible, "
        f"{machine['platform']}, Python {machine['python']} "
        f"({machine['implementation']}).",
        "",
        "## Synthetic shape",
        "",
        "Deterministic graphs from `whole.perf.synthetic_source(N)` with "
        "exactly N nodes: ~8% actors (extending one root), ~30% entities "
        "with typed fields (`code/owner/amount/stock/slot/contact/status`; "
        "alternating `code is unique` and overlap-for-one-owner "
        "invariants, both with never-negative stock), ~35% operations "
        "(one typed create per entity plus move operations), ~20% "
        "journeys, one surface per 25 journeys, and "
        "workflow/integration/logic/policy filler. Every graph is "
        "checker-clean and fully simulated, so the timings include the "
        "real invariant/guard work, not a degenerate empty graph.",
        "",
        "## Stage timings (median)",
        "",
    ]
    lines += _scale_table(rows)
    lines += [
        "",
        "Parse is source -> graph; check/simulate/build run on the "
        "pre-parsed graph. Build is `generator.web_app` + "
        "`generator.manifests` + pretty-printed manifest JSON (what "
        "`whole build` writes, minus file I/O).",
        "",
    ]
    if baseline:
        base_rows = {r["nodes"]: r for r in baseline["scales"]}
        lines += [
            "## Before / after optimisation",
            "",
            "Baseline measured with the same harness, same machine, "
            "same session, immediately before the optimisation; the "
            "table above is after. Deltas are median total pipeline "
            "time. The optimisation (no semantics changed; module "
            "tests re-run green): generator field controls now look "
            "entities up in a lower-name dict instead of scanning every "
            "entity per control (the top hotspot: 52.8% of profiled "
            "time at 10k nodes), `parse_effect` results are cached per "
            "entity-name list instead of rebuilding the name map per "
            "operation (23.1%), created-entity field types are cached "
            "per entity, the simulator hoists one shared entity list "
            "plus field/guard/spec caches, and the checker resolves "
            "surface references against a name set and derives typed "
            "names/types once per node.",
            "",
            "| Nodes | Before total | After total | Change | "
            "Before build | After build | Before check | After check | "
            "Before simulate | After simulate |",
            "|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for r in rows:
            b = base_rows.get(r["nodes"])
            if not b:
                continue
            change = (100.0 * (r["seconds"]["total"]
                               - b["seconds"]["total"])
                      / b["seconds"]["total"])
            lines.append(
                f"| {r['nodes']:,} | {_fmt_s(b['seconds']['total'])} "
                f"| {_fmt_s(r['seconds']['total'])} | {change:+.1f}% "
                f"| {_fmt_s(b['seconds']['build'])} "
                f"| {_fmt_s(r['seconds']['build'])} "
                f"| {_fmt_s(b['seconds']['check'])} "
                f"| {_fmt_s(r['seconds']['check'])} "
                f"| {_fmt_s(b['seconds']['simulate'])} "
                f"| {_fmt_s(r['seconds']['simulate'])} |")
        lines.append("")
    profile = result.get("profile")
    if profile:
        lines += [
            f"## Hotspots (cProfile, check+simulate+build at "
            f"{profile['target_nodes']:,} nodes, "
            f"{_fmt_s(profile['total_s'])} profiled)",
            "",
            "| Function | Calls | Cumulative | Share |",
            "|---|---:|---:|---:|",
        ]
        for row in profile["top"]:
            lines.append(
                f"| `{row['function']}` | {row['calls']:,} "
                f"| {_fmt_s(row['cumulative_s'])} "
                f"| {row['cumulative_pct']:.1f}% |")
        lines.append("")
    load = result.get("load")
    if load:
        lines += ["## Runtime load smoke (concurrency + audit)", ""]
        for name, smoke in load.items():
            label = "WholeRuntime.execute" if name == "runtime" \
                else "HTTP POST /api/operations/CreateItem0"
            lines.append(
                f"- **{label}**: {smoke['threads']} threads x "
                f"{smoke['per_thread']} calls = {smoke['calls']} calls, "
                f"{smoke['successes']} succeeded in "
                f"{_fmt_s(smoke['elapsed_s'])} "
                f"({smoke['calls_per_second']:.0f} calls/s). Audit rows "
                f"{smoke['integrity_after_load']['audit_rows']} = "
                f"successes, sequence contiguous: "
                f"{smoke['integrity_after_load']['seq_contiguous']}, "
                f"idempotency keys unique: "
                f"{smoke['integrity_after_load']['keys_unique']}. "
                f"Retry storm: {smoke['retry_threads']} threads, one "
                f"key -> {smoke['retry_fresh']} fresh + "
                f"{smoke['retry_replayed']} replayed, audit delta "
                f"{smoke['audit_delta_for_retries']}, records "
                f"{smoke['records']} = expected "
                f"{smoke['expected_records']}. Integrity ok: "
                f"{smoke['ok']}.")
        lines.append("")
    if result.get("memory"):
        lines += _memory_lines(result["memory"])
    if result.get("soak"):
        lines += _soak_lines(result["soak"])
    lines += [
        "## Methodology and limits",
        "",
        "- Single machine, single process, CPython; numbers are for "
        "relative scaling and regression detection, not a cross-machine "
        "claim. Medians of a small repeat count; the box is shared, so "
        "treat small deltas (<10%) as noise.",
        "- Synthetic shape is regular: uniform field counts, shallow "
        "actor inheritance, one create per entity, surfaces listing 25 "
        "journeys each. Real graphs with deep `extends` chains, huge "
        "single surfaces, or many records per entity in the simulator "
        "store will have different constants (and the simulator's "
        "per-operation store scans grow with records created, which "
        "this shape keeps near one record per entity).",
        "- Build excludes file I/O and any native lowering; simulate "
        "excludes checker time (stages are timed independently).",
        "- Simulate/build repeats start with a cold parse_effect "
        "cache (cleared between repeats), matching a one-shot CLI "
        "run; cache sharing within one stage run still counts.",
        "- cProfile absolute times are inflated several-fold by "
        "per-call overhead (hundreds of millions of tiny calls at "
        "10k nodes); use its shares/ranking, not its seconds, and "
        "compare stages by the unprofiled medians above.",
        "- Load smoke is a correctness-under-concurrency check on "
        "in-memory SQLite behind the runtime's single lock, not a "
        "throughput benchmark: calls serialise on that lock by design, "
        "so calls/s is a floor for one process, and HTTP numbers "
        "include loopback + JSON. The HTTP rate limiter "
        "(600 requests/minute/IP) bounds any larger HTTP run.",
        "- rc2: the v0.6 remaining hotspot (typed-spec re-derivation "
        "plus typed.parse_effects rebuilding its entity lower-name "
        "map per distinct effect) is now cut at the checker/generator "
        "call sites -- candidate-reduced parse_effect, one _specs_from "
        "pass per node, memoised canonical_type/humanize. What "
        "remains is inside whole/typed.py and whole/simulator.py "
        "(invariant_specs/check_invariants re-derivation per "
        "simulated operation), outside this lane's edit ownership; "
        "see benchmark/PERF-RC2.md.",
        "- Tests (`tests/test_perf.py`) use 200/1,000-node graphs with "
        "generous ceilings so the suite stays fast; the 5k/10k numbers "
        "come only from running this script.",
        "",
    ]
    return "\n".join(lines)


def _delta_pct(after, before):
    return 100.0 * (after - before) / before if before else 0.0


def render_rc2_md(result, rc1_before=None):
    """PERF-RC2.md: rc2 numbers vs the rc1-before run and v0.6."""
    machine = result["machine"]
    rows = result["scales"]
    lines = [
        "# Whole performance + scale -- v1.0.0-rc2 (Lane 5)",
        "",
        f"Generated {result['generated_at']} (UTC) by "
        "`python3 -m whole.perf --scales 1000,5000,10000 --repeats 3 "
        "--stage-profiles --baseline <rc1-before.json> "
        "--rc2-out benchmark/PERF-RC2.md`. Median of "
        f"{result['repeats']} repeats per stage; single machine: "
        f"{machine['cpu']}, {machine['cpu_count']} CPUs visible, "
        f"{machine['platform']}, Python {machine['python']} "
        f"({machine['implementation']}). Local only, stdlib only.",
        "",
        "Synthetic shape and stage definitions are unchanged from "
        "benchmark/PERF.md (`whole.perf.synthetic_source(N)`, exactly "
        "N nodes, checker-clean, fully simulated; build = "
        "`generator.web_app` + `generator.manifests` + pretty "
        "manifest JSON, minus file I/O; simulate/build repeats start "
        "with cold generator caches).",
        "",
        "## Stage timings after rc2 optimisation (median)",
        "",
    ]
    lines += _scale_table(rows)
    lines.append("")
    if rc1_before:
        before = {r["nodes"]: r for r in rc1_before["scales"]}
        lines += [
            "## Before / after (rc1 as found -> rc2)",
            "",
            "Baseline measured with the same harness, same machine, "
            "same session, immediately before the rc2 edits; the "
            "table above is after. This is the clean comparison: "
            "identical synthetic graphs and identical HTML/manifest "
            "output sizes.",
            "",
            "| Nodes | Before total | After total | Change | "
            "Check before -> after | Simulate before -> after | "
            "Build before -> after |",
            "|---:|---:|---:|---:|---|---|---|",
        ]
        for r in rows:
            b = before.get(r["nodes"])
            if not b:
                continue
            s, bs = r["seconds"], b["seconds"]
            lines.append(
                f"| {r['nodes']:,} | {_fmt_s(bs['total'])} "
                f"| {_fmt_s(s['total'])} "
                f"| {_delta_pct(s['total'], bs['total']):+.1f}% "
                f"| {_fmt_s(bs['check'])} -> {_fmt_s(s['check'])} "
                f"({_delta_pct(s['check'], bs['check']):+.1f}%) "
                f"| {_fmt_s(bs['simulate'])} -> "
                f"{_fmt_s(s['simulate'])} "
                f"({_delta_pct(s['simulate'], bs['simulate']):+.1f}%) "
                f"| {_fmt_s(bs['build'])} -> {_fmt_s(s['build'])} "
                f"({_delta_pct(s['build'], bs['build']):+.1f}%) |")
        lines.append("")
    lines += [
        "## Vs v0.6 baseline (benchmark/PERF.md)",
        "",
        "v0.6 after-optimisation medians were 0.566 s / 3.584 s / "
        "9.140 s total at 1k/5k/10k nodes. rc1 as found measured "
        "slower than v0.6 at 10k on this box (HTML output had grown "
        "from ~15.5 MiB to ~16.7 MiB with rc1 features, and the box "
        "is shared -- treat the v0.6 delta as indicative, the "
        "rc1-before delta above as the measured optimisation).",
        "",
        "| Nodes | v0.6 total | rc2 total | Change | v0.6 check | "
        "rc2 check | v0.6 simulate | rc2 simulate | v0.6 build | "
        "rc2 build |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in rows:
        base = V06_BASELINE.get(r["nodes"])
        if not base:
            continue
        s = r["seconds"]
        lines.append(
            f"| {r['nodes']:,} | {_fmt_s(base['total'])} "
            f"| {_fmt_s(s['total'])} "
            f"| {_delta_pct(s['total'], base['total']):+.1f}% "
            f"| {_fmt_s(base['check'])} | {_fmt_s(s['check'])} "
            f"| {_fmt_s(base['simulate'])} | {_fmt_s(s['simulate'])} "
            f"| {_fmt_s(base['build'])} | {_fmt_s(s['build'])} |")
    lines += [
        "",
        "## What was optimised (behaviour-preserving)",
        "",
        "Hotspot evidence (cProfile, check+simulate+build at 10k "
        "nodes, rc1 as found): `typed.parse_effects` 3,500 calls "
        "with the largest tottime in both simulate and build -- it "
        "rebuilds a lower-name map of all 3,000 entities per call, "
        "and nearly every synthetic effect is distinct "
        "(`create Item{i}`), so the existing result cache almost "
        "never hit. Behind it: `typed._specs_from` / "
        "`parse_field_spec` / `canonical_type` re-derivation "
        "(field_names + field_types + field_modifiers each re-parse "
        "every field spec; canonical_type scans the ref list per "
        "non-alias type).",
        "",
        "- `generator.parse_effect`: on a cache miss, pass "
        "`typed.parse_effects` only the declared entities whose "
        "lower name appears as an identifier token in the effect "
        "(resolved through a once-built lower-name map; a sentinel "
        "preserves 'declared but none mentioned' vs 'none "
        "declared'). parse_effects only looks up tokens captured "
        "from the effect, so clauses are identical -- pinned by "
        "equivalence tests in `tests/test_rc2_perf.py`.",
        "- `generator._typed_specs` / checker `_specs_typed`: one "
        "`_specs_from` pass per node yields names + canonical "
        "types + modifiers, shared across manifests/_config/entity "
        "and operation sections and the checker's W016-W019 pass "
        "(which also reuses entity types/names in the operation "
        "pass instead of re-deriving them).",
        "- Memoised `canonical_type` (plain and ref forms), "
        "`humanize` and `plural` in the generator, and "
        "`canonical_type` per `check()` call in the checker; "
        "`guard_keys` accepts pre-derived field names. All caches "
        "bounded, cleared wholesale past their caps; perf repeats "
        "clear them between runs (cold-cache, one-shot CLI).",
        "- No semantics changed: checker diagnostics, generated "
        "HTML/manifest bytes and simulator results are unchanged "
        "on the synthetic graphs (same output sizes above), and "
        "the existing checker/generator/typed/perf/runtime test "
        "modules stay green.",
        "",
    ]
    profile = result.get("profile")
    if profile:
        lines += [
            f"## Hotspots after (cProfile, check+simulate+build at "
            f"{profile['target_nodes']:,} nodes, "
            f"{_fmt_s(profile['total_s'])} profiled)",
            "",
            "| Function | Calls | Cumulative | Share |",
            "|---|---:|---:|---:|",
        ]
        for row in profile["top"]:
            lines.append(
                f"| `{row['function']}` | {row['calls']:,} "
                f"| {_fmt_s(row['cumulative_s'])} "
                f"| {row['cumulative_pct']:.1f}% |")
        lines.append("")
    if rc1_before and rc1_before.get("profile"):
        before_profile = rc1_before["profile"]
        lines += [
            f"Hotspots before (same profile, rc1 as found, "
            f"{_fmt_s(before_profile['total_s'])} profiled): "
            + "; ".join(
                f"`{row['function']}` {row['cumulative_pct']:.1f}%"
                for row in before_profile["top"][1:8]) + ".",
            "",
        ]
    stage_profiles = result.get("stage_profiles")
    if stage_profiles:
        lines += [
            f"## Per-stage hotspots after (cProfile tottime at "
            f"{stage_profiles['target_nodes']:,} nodes)",
            "",
        ]
        for stage, data in stage_profiles["stages"].items():
            lines.append(f"### {stage} ({_fmt_s(data['total_s'])} "
                         "profiled)")
            lines.append("")
            lines.append("| Function | Calls | Tottime | Cumulative |")
            lines.append("|---|---:|---:|---:|")
            for row in data["top"][:8]:
                lines.append(
                    f"| `{row['function']}` | {row['calls']:,} "
                    f"| {_fmt_s(row['tottime_s'])} "
                    f"| {_fmt_s(row['cumulative_s'])} |")
            lines.append("")
    if result.get("memory"):
        lines += _memory_lines(result["memory"])
    if result.get("soak"):
        lines += _soak_lines(result["soak"])
    load = result.get("load")
    if load:
        lines += ["## Runtime load smoke (v0.6 harness, unchanged)",
                  ""]
        for name, smoke in load.items():
            label = "WholeRuntime.execute" if name == "runtime" \
                else "HTTP POST /api/operations/CreateItem0"
            lines.append(
                f"- **{label}**: {smoke['threads']} threads x "
                f"{smoke['per_thread']} = {smoke['calls']} calls, "
                f"{smoke['successes']} succeeded in "
                f"{_fmt_s(smoke['elapsed_s'])} "
                f"({smoke['calls_per_second']:.0f} calls/s); audit "
                f"rows = successes, sequence contiguous, keys "
                f"unique; retry storm {smoke['retry_fresh']} fresh + "
                f"{smoke['retry_replayed']} replayed. Integrity ok: "
                f"{smoke['ok']}.")
        lines.append("")
    lines += [
        "## Methodology and limits",
        "",
        "- Single shared machine, single process, CPython; medians "
        "of 3. Small deltas (<10%) are noise; the headline deltas "
        "are far above that, but absolute seconds will differ on "
        "another box or under load. Machine variance is exactly "
        "why the rc1-before run (same session) is the primary "
        "comparison and v0.6 is secondary.",
        "- Synthetic shape is regular (see PERF.md): uniform "
        "fields, shallow inheritance, one create per entity. "
        "Distinct-effect graphs are where candidate-reduced "
        "parse_effect wins most; graphs whose effects repeat "
        "verbatim already hit the old result cache and gain less.",
        "- cProfile inflates absolute times several-fold; use "
        "shares/ranking, compare stages by unprofiled medians.",
        "- Memory peaks are tracemalloc Python allocations, not "
        "RSS; the pipeline peak retains all outputs, which a real "
        "`whole build` need not (it can drop simulation results "
        "and diagnostics), so it is an upper bound.",
        "- Soak/load calls serialise on the runtime's single lock "
        "by design (in-memory SQLite); calls/s is a one-process "
        "floor and a correctness check, not a throughput claim. "
        "HTTP rate limiter (600/min/IP) bounds larger HTTP runs.",
        "- Remaining hotspot: `typed.invariant_specs` / "
        "`check_invariants` re-derivation inside the simulator "
        "(per simulated operation) and `query.language_manifests` "
        "in build -- both outside this lane's edit ownership "
        "(typed.py/simulator.py/query.py). Caching invariant specs "
        "per entity there is the next lever.",
        "- Tests: `tests/test_rc2_perf.py` pins parse_effect "
        "equivalence, memory-bound structure, soak exactness at "
        "small scale, and report rendering; 5k/10k numbers come "
        "only from running this script.",
        "",
    ]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="whole.perf",
        description="Whole performance + scale harness (local, stdlib).")
    parser.add_argument("--scales", default="1000,5000,10000",
                        help="comma-separated node counts")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--out", help="write PERF markdown report here")
    parser.add_argument("--json-out", help="write raw results JSON here")
    parser.add_argument("--baseline",
                        help="baseline results JSON for before/after")
    parser.add_argument("--no-load", action="store_true",
                        help="skip the runtime/HTTP load smoke")
    parser.add_argument("--no-profile", action="store_true")
    parser.add_argument("--no-memory", action="store_true",
                        help="skip tracemalloc memory bounds")
    parser.add_argument("--no-soak", action="store_true",
                        help="skip the concurrent runtime soak")
    parser.add_argument("--stage-profiles", action="store_true",
                        help="also cProfile each stage separately")
    parser.add_argument("--rc2-out",
                        help="write the PERF-RC2 report here "
                             "(--baseline is the rc1-before JSON)")
    args = parser.parse_args(argv)
    scales = tuple(int(s) for s in args.scales.split(",") if s.strip())
    result = run_perf(scales=scales, repeats=args.repeats,
                      load=not args.no_load,
                      profile=not args.no_profile,
                      memory=not args.no_memory,
                      soak=not args.no_soak,
                      stage_profiles=args.stage_profiles)
    baseline = None
    if args.baseline:
        with open(args.baseline, encoding="utf-8") as f:
            baseline = json.load(f)
    report = render_perf_md(result, baseline=baseline)
    if args.rc2_out:
        with open(args.rc2_out, "w", encoding="utf-8") as f:
            f.write(render_rc2_md(result, rc1_before=baseline))
        print(f"wrote {args.rc2_out}")
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(report)
        print(f"wrote {args.out}")
    elif not args.rc2_out:
        print(report)
    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as f:
            json.dump(result, f, indent=2)
        print(f"wrote {args.json_out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
