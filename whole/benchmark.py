"""Benchmark harness: measure Whole's density claim honestly.

Discovers every ``*.whole`` file in an examples directory (sorted, so new
examples added by other lanes are picked up automatically on rerun), then
for each one records authored size, graph shape, checker diagnostics,
completeness, simulator results and generated output size.

Completeness formula (transparent, node-level)
----------------------------------------------
A node is *clean* when no error-severity diagnostic is attached to it.
Global errors (diagnostic with no node, e.g. "no product block") each add
one extra failed unit to the denominator. Warnings (e.g. an explicit
``unknown`` hole) deduct 0.25 units from the numerator, floored at zero::

    units            = total_nodes + global_errors
    clean_units      = total_nodes - nodes_with_errors
    completeness     = 100 * max(0, clean_units - 0.25 * warnings) / units
                       (0 when units == 0 or the file does not parse)

So a fully in-scope graph scores 100 (minus 0.25-node warning penalties),
and a fragment where most nodes violate scope rules scores low. This is
deliberately coarse: one missing field makes the whole node unclean, and
error severity beyond error/warning is not weighted. It measures "how
much of the declared graph is completely in scope", nothing more. Because
it derives only from diagnostics vs. node count, new checker rules are
reflected automatically without updating this module.

Generated lines
---------------
``generated_lines = web_app_lines + manifest_lines`` where manifest lines
are the pretty-printed (indent=2, sorted keys) JSON of
``generator.manifests(graph)``. ``ratio = generated_lines / authored_lines``
with authored lines counting non-empty, non-comment source lines. A file
the checker refuses is not generated at all (generated counts are 0 and
ratio is None): refused fragments earn no density credit.

Standalone use::

    python3 -m whole.benchmark [examples_dir] [--out BENCHMARK.md] [--json]
"""
import argparse
import json
import os
import sys
from collections import Counter
from datetime import datetime, timezone

from .checker import check
from .generator import manifests, web_app
from .parser import ParseError, parse
from .simulator import simulate

WARNING_PENALTY = 0.25


def _authored_counts(source):
    total = blank = comment = authored = 0
    for raw in source.splitlines():
        total += 1
        line = raw.strip()
        if not line:
            blank += 1
        elif line.startswith("#") or line.startswith("//"):
            comment += 1
        else:
            authored += 1
    return {
        "total_lines": total,
        "authored_lines": authored,
        "blank_lines": blank,
        "comment_lines": comment,
        "source_bytes": len(source.encode("utf-8")),
    }


def completeness_score(nodes, diagnostics):
    """Node-level completeness percentage; see module docstring formula."""
    total_nodes = len(nodes)
    node_ids = {n.get("id") for n in nodes}
    nodes_with_errors = {
        d.get("node") for d in diagnostics
        if d.get("severity") == "error" and d.get("node") in node_ids
    }
    global_errors = sum(
        1 for d in diagnostics
        if d.get("severity") == "error" and d.get("node") not in node_ids
    )
    warnings = sum(1 for d in diagnostics if d.get("severity") == "warning")
    units = total_nodes + global_errors
    if units == 0:
        return 0.0
    clean_units = total_nodes - len(nodes_with_errors)
    score = 100.0 * max(0.0, clean_units - WARNING_PENALTY * warnings) / units
    return round(score, 1)


def _empty_generated():
    return {
        "web_app_lines": 0,
        "web_app_bytes": 0,
        "manifest_lines": 0,
        "manifest_bytes": 0,
        "manifest_operations": 0,
        "api_endpoints": 0,
        "mcp_tools": 0,
        "generated_lines": 0,
        "generated_bytes": 0,
    }


def _manifest_counts(manifest):
    """Count operations/endpoints/tools tolerantly across manifest shapes."""
    if not isinstance(manifest, dict):
        return 0, 0, 0

    def _len(*keys):
        for key in keys:
            value = manifest.get(key)
            if isinstance(value, (list, dict)):
                return len(value)
        return 0

    api = _len("api", "api_endpoints", "endpoints")
    tools = _len("mcp_tools", "tools")
    operations = _len("operations") or max(api, tools)
    return operations, api, tools


def _benchmark_file(path):
    name = os.path.splitext(os.path.basename(path))[0]
    with open(path, encoding="utf-8") as f:
        source = f.read()
    counts = _authored_counts(source)
    row = {
        "name": name,
        "file": os.path.basename(path),
        "path": path,
        **counts,
        "nodes_total": 0,
        "nodes_by_kind": {},
        "checker_errors": 0,
        "checker_warnings": 0,
        "checker_codes": [],
        "checker_code_counts": {},
        "diagnostics": [],
        "completeness_score": 0.0,
        "simulator_skipped": True,
        "simulator_passed": 0,
        "simulator_total": 0,
        "simulator_results": [],
        "generated": _empty_generated(),
        "generated_lines": 0,
        "ratio": None,
        "build_ok": False,
        "parse_error": None,
        "benchmark_error": None,
    }

    try:
        graph = parse(source)
    except ParseError as exc:
        diag = exc.diagnostic()
        row.update({
            "checker_errors": 1,
            "checker_codes": [diag["code"]],
            "checker_code_counts": {diag["code"]: 1},
            "diagnostics": [diag],
            "parse_error": diag,
        })
        return row
    except Exception as exc:  # never let one file kill the whole run
        row["benchmark_error"] = f"parse: {type(exc).__name__}: {exc}"
        row["checker_errors"] = 1
        return row

    nodes = graph.get("nodes", [])
    row["nodes_total"] = len(nodes)
    row["nodes_by_kind"] = dict(sorted(Counter(
        n.get("kind", "?") for n in nodes).items()))

    try:
        diagnostics = check(graph)
    except Exception as exc:
        row["benchmark_error"] = f"check: {type(exc).__name__}: {exc}"
        row["checker_errors"] = 1
        return row

    code_counts = Counter(d.get("code", "?") for d in diagnostics)
    row["diagnostics"] = diagnostics
    row["checker_errors"] = sum(
        1 for d in diagnostics if d.get("severity") == "error")
    row["checker_warnings"] = sum(
        1 for d in diagnostics if d.get("severity") == "warning")
    row["checker_codes"] = sorted(code_counts)
    row["checker_code_counts"] = dict(sorted(code_counts.items()))
    row["completeness_score"] = completeness_score(nodes, diagnostics)

    if row["checker_errors"]:
        # Refused fragment: no simulation, no generation, no density credit.
        return row

    # Simulator (only for checker-clean graphs).
    row["simulator_skipped"] = False
    try:
        sim_results = simulate(graph)
        row["simulator_results"] = sim_results
        row["simulator_total"] = len(sim_results)
        row["simulator_passed"] = sum(
            1 for r in sim_results if r.get("passed"))
    except Exception as exc:
        row["benchmark_error"] = f"simulate: {type(exc).__name__}: {exc}"

    # Generation.
    try:
        html = web_app(graph)
        manifest = manifests(graph)
        manifest_json = json.dumps(manifest, indent=2, sort_keys=True,
                                   ensure_ascii=False)
        operations, api, tools = _manifest_counts(manifest)
        generated = {
            "web_app_lines": len(html.splitlines()),
            "web_app_bytes": len(html.encode("utf-8")),
            "manifest_lines": len(manifest_json.splitlines()),
            "manifest_bytes": len(manifest_json.encode("utf-8")),
            "manifest_operations": operations,
            "api_endpoints": api,
            "mcp_tools": tools,
        }
        generated["generated_lines"] = (
            generated["web_app_lines"] + generated["manifest_lines"])
        generated["generated_bytes"] = (
            generated["web_app_bytes"] + generated["manifest_bytes"])
        row["generated"] = generated
        row["generated_lines"] = generated["generated_lines"]
        if counts["authored_lines"]:
            row["ratio"] = round(
                generated["generated_lines"] / counts["authored_lines"], 2)
        row["build_ok"] = True
    except Exception as exc:
        row["benchmark_error"] = f"generate: {type(exc).__name__}: {exc}"
        row["build_ok"] = False
    return row


def run_benchmark(examples_dir="examples"):
    """Benchmark every ``*.whole`` in *examples_dir* (discovered, sorted).

    Returns ``{"generated_at", "examples_dir", "results", "summary"}``.
    A missing directory raises ``FileNotFoundError``; an empty one yields
    zero results. Individual parse/check/generate failures become result
    rows instead of aborting the run.
    """
    if not os.path.isdir(examples_dir):
        raise FileNotFoundError(f"examples directory not found: {examples_dir}")
    files = sorted(
        os.path.join(examples_dir, f)
        for f in os.listdir(examples_dir) if f.endswith(".whole"))
    results = [_benchmark_file(path) for path in files]

    built = [r for r in results if r["build_ok"]]
    ratios = [r["ratio"] for r in built if r["ratio"] is not None]
    summary = {
        "examples": len(results),
        "build_ok": len(built),
        "refused_or_failed": len(results) - len(built),
        "total_authored_lines": sum(r["authored_lines"] for r in results),
        "total_generated_lines": sum(r["generated_lines"] for r in results),
        "total_checker_errors": sum(r["checker_errors"] for r in results),
        "total_checker_warnings": sum(
            r["checker_warnings"] for r in results),
        "mean_completeness_score": (
            round(sum(r["completeness_score"] for r in results)
                  / len(results), 1) if results else 0.0),
        "mean_ratio_built_only": (
            round(sum(ratios) / len(ratios), 2) if ratios else None),
        "simulator_passed": sum(r["simulator_passed"] for r in results),
        "simulator_total": sum(r["simulator_total"] for r in results),
    }
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(
            timespec="seconds"),
        "examples_dir": examples_dir,
        "results": results,
        "summary": summary,
    }


def _fmt_ratio(ratio):
    return "—" if ratio is None else f"{ratio:.2f}×"


def _fmt_sim(row):
    if row["simulator_skipped"]:
        return "skipped"
    return f"{row['simulator_passed']}/{row['simulator_total']}"


def render_benchmark_md(benchmark):
    """Render the markdown report for a run_benchmark() result (or list)."""
    if isinstance(benchmark, list):
        benchmark = {"generated_at": None, "results": benchmark,
                     "summary": {}}
    results = benchmark.get("results", [])
    summary = benchmark.get("summary", {})
    lines = [
        "# Whole benchmark",
        "",
        "Authored intent vs. generated output, checker completeness and "
        "simulation, per example. Regenerate with:",
        "",
        "```bash",
        "python3 -m whole.benchmark examples --out BENCHMARK.md",
        "```",
        "",
    ]
    if benchmark.get("generated_at"):
        lines += [f"Generated: {benchmark['generated_at']} (UTC)", ""]
    lines += [
        "| Example | Authored lines (total) | Nodes | Checker errors / warnings | "
        "Completeness | Simulator | Generated lines (web + manifests) | "
        "API endpoints | MCP tools | Ratio | Build |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for r in results:
        gen = r["generated"]
        lines.append(
            f"| {r['file']} | {r['authored_lines']} ({r['total_lines']}) "
            f"| {r['nodes_total']} "
            f"| {r['checker_errors']} / {r['checker_warnings']} "
            f"| {r['completeness_score']:.1f}% "
            f"| {_fmt_sim(r)} "
            f"| {gen['generated_lines']} ({gen['web_app_lines']} + "
            f"{gen['manifest_lines']}) "
            f"| {gen['api_endpoints']} | {gen['mcp_tools']} "
            f"| {_fmt_ratio(r['ratio'])} "
            f"| {'ok' if r['build_ok'] else 'refused/failed'} |")
    if not results:
        lines.append("| _(no .whole examples found)_ | | | | | | | | | | |")
    lines += ["", "## Per-example detail", ""]
    for r in results:
        kinds = ", ".join(f"{k}×{v}" for k, v in r["nodes_by_kind"].items())
        codes = ", ".join(
            f"{c}×{n}" for c, n in r["checker_code_counts"].items()) or "none"
        gen = r["generated"]
        lines += [
            f"### {r['file']}",
            "",
            f"- Authored: {r['authored_lines']} non-empty, non-comment lines "
            f"({r['total_lines']} total, {r['comment_lines']} comment, "
            f"{r['blank_lines']} blank; {r['source_bytes']} bytes)",
            f"- Nodes: {r['nodes_total']}" + (f" ({kinds})" if kinds else ""),
            f"- Checker: {r['checker_errors']} error(s), "
            f"{r['checker_warnings']} warning(s); codes: {codes}",
            f"- Completeness: {r['completeness_score']:.1f}%",
            f"- Simulator: {_fmt_sim(r)}"
            + (" (checker errors)" if r["simulator_skipped"] else ""),
            f"- Generated: {gen['generated_lines']} lines "
            f"({gen['web_app_lines']} web app / {gen['web_app_bytes']} bytes + "
            f"{gen['manifest_lines']} manifest JSON / "
            f"{gen['manifest_bytes']} bytes); "
            f"{gen['manifest_operations']} manifest operation(s), "
            f"{gen['api_endpoints']} API endpoint(s), "
            f"{gen['mcp_tools']} MCP tool(s)",
            f"- Ratio (generated / authored): {_fmt_ratio(r['ratio'])}",
            f"- Build: {'ok' if r['build_ok'] else 'refused/failed'}",
        ]
        if r.get("parse_error"):
            lines.append(
                f"- Parse error: line {r['parse_error'].get('line')}: "
                f"{r['parse_error'].get('message')}")
        if r.get("benchmark_error"):
            lines.append(f"- Benchmark error: {r['benchmark_error']}")
        lines.append("")
    if summary:
        lines += [
            "## Summary",
            "",
            f"- Examples: {summary.get('examples', len(results))} "
            f"({summary.get('build_ok', 0)} built, "
            f"{summary.get('refused_or_failed', 0)} refused/failed)",
            f"- Authored lines (all examples): "
            f"{summary.get('total_authored_lines', 0)}; generated lines "
            f"(built only): {summary.get('total_generated_lines', 0)}",
            f"- Mean completeness: "
            f"{summary.get('mean_completeness_score', 0):.1f}%",
            f"- Mean ratio (built examples only): "
            f"{_fmt_ratio(summary.get('mean_ratio_built_only'))}",
            f"- Simulator: {summary.get('simulator_passed', 0)}/"
            f"{summary.get('simulator_total', 0)} scenarios passed "
            f"(checker-clean examples only)",
            "",
        ]
    lines += [
        "## Methodology",
        "",
        "- Examples are discovered dynamically: every `*.whole` file in the "
        "examples directory, sorted by filename. Rerunning after adding an "
        "example regenerates this report with the new row; no list is "
        "hard-coded.",
        "- Authored lines count non-empty, non-comment (`#` / `//`) source "
        "lines; total lines are shown alongside. Authored lines measure "
        "declared intent, not effort or quality.",
        "- Completeness formula: a node is clean when no error-severity "
        "diagnostic is attached to it; global errors (no node) each add one "
        "failed unit to the denominator; warnings deduct 0.25 units. "
        "`completeness = 100 * max(0, clean_nodes - 0.25 * warnings) / "
        "(total_nodes + global_errors)`, and 0 for unparseable files. One "
        "missing field makes the whole node unclean; severity beyond "
        "error/warning is not weighted.",
        "- Generated lines = web app lines + pretty-printed manifest JSON "
        "lines (API spec + MCP tools). Ratio = generated lines / authored "
        "lines. Files the checker refuses are not simulated or generated, "
        "so they earn no density credit (ratio shown as —).",
        "- Simulator runs only on checker-clean graphs; its pass count is "
        "reported per example, never merged into the ratio.",
        "",
        "## Honest caveats",
        "",
        "- Generated lines include runtime/template code (HTML/CSS/JS "
        "scaffolding, state handling, audit log) and pretty-printed JSON "
        "formatting. A line ratio is a density signal, not proof the "
        "generated product is complete, correct or beautiful; the same "
        "template counted against a tiny input inflates the ratio, and "
        "minified output would deflate it without changing the product.",
        "- Authored lines measure intent declared in the graph. They do not "
        "count the compiler/generator code that makes the density possible, "
        "nor the human or model effort of deciding the scope.",
        "- Completeness is node-level and checker-relative: it says how "
        "much of the declared graph satisfies the current scope rules, not "
        "whether the scope itself is the right product. A complete graph "
        "of the wrong product still scores 100%.",
        "- This is not a frontier-vs-small-model result yet. Nothing here "
        "shows that a small model can author these graphs, or that Whole "
        "beats a conventional stack in a model's hands. The next benchmark "
        "is the model comparison pre-registered in the scope document "
        "(`../goals/agent-native-whole-system-programming-language/files/`): "
        "same product briefs, small vs. frontier models, with and without "
        "Whole, scored on checker/simulator pass and finished-product "
        "quality — not lines alone.",
        "- Examples are hand-authored proofs, currently few and small. "
        "Numbers will move as the generator generalises beyond the booking "
        "shape and as more examples (inventory, clinic, …) land; rerun "
        "this harness at integration rather than quoting stale figures.",
        "",
    ]
    return "\n".join(lines)


def write_benchmark_md(results, path="BENCHMARK.md"):
    """Write the markdown report for run_benchmark() output to *path*.

    Accepts the dict from :func:`run_benchmark` or a bare results list.
    Returns the path written.
    """
    text = render_benchmark_md(results)
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="whole.benchmark",
        description="Benchmark authored .whole intent vs generated output.")
    ap.add_argument("examples_dir", nargs="?", default="examples",
                    help="directory of .whole examples (default: examples)")
    ap.add_argument("--out", default="BENCHMARK.md",
                    help="markdown report path (default: BENCHMARK.md)")
    ap.add_argument("--no-write", action="store_true",
                    help="do not write the markdown report")
    ap.add_argument("--json", action="store_true",
                    help="print the full benchmark result as JSON")
    args = ap.parse_args(argv)

    examples_dir = args.examples_dir
    if not os.path.isdir(examples_dir) and examples_dir == "examples":
        # Allow running from outside the repo root with the default dir.
        fallback = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "examples")
        if os.path.isdir(fallback):
            examples_dir = fallback
    try:
        benchmark = run_benchmark(examples_dir)
    except FileNotFoundError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    if not args.no_write:
        write_benchmark_md(benchmark, args.out)
    if args.json:
        print(json.dumps(benchmark, indent=2, ensure_ascii=False))
    else:
        for r in benchmark["results"]:
            print(f"{r['file']}: authored={r['authored_lines']} "
                  f"nodes={r['nodes_total']} "
                  f"errors={r['checker_errors']} "
                  f"warnings={r['checker_warnings']} "
                  f"completeness={r['completeness_score']:.1f}% "
                  f"simulator={_fmt_sim(r)} "
                  f"generated={r['generated_lines']} "
                  f"ratio={_fmt_ratio(r['ratio'])} "
                  f"build={'ok' if r['build_ok'] else 'refused/failed'}")
        s = benchmark["summary"]
        print(f"{s['examples']} example(s), {s['build_ok']} built, "
              f"mean completeness {s['mean_completeness_score']:.1f}%, "
              f"mean ratio (built) {_fmt_ratio(s['mean_ratio_built_only'])}"
              + ("" if args.no_write else f"; wrote {args.out}"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
