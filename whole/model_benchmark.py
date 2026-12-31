"""Headline model benchmark: small-vs-frontier, Whole-vs-conventional.

This module is the *scoring harness and protocol plumbing* for the
pre-registered claim in the scope document::

    small model in Whole >= frontier model conventional
    on completeness, defects and design quality.

It makes NO model calls, needs no API keys and spends nothing. Real model
runs happen outside this module (a human/agent drives each arm under
``benchmark/PROTOCOL.md`` and saves the artifacts + a run record); this
harness then scores whatever was submitted, identically for every arm.

Four arms (same briefs, same budgets -- see benchmark/PROTOCOL.md):
``small_whole``, ``frontier_whole``, ``small_conventional``,
``frontier_conventional``.

Rubric (100 points, pre-registered; see benchmark/RUBRIC.md)
------------------------------------------------------------
completeness 30, defects 25, branches/failure 10, money/consent/audit 10,
design decisions 10, interventions 10, authored economy (lines) 5.
Completeness, defects and interventions deliberately outweigh lines:
a tiny fragment must never beat a complete product on economy.

Scoring honesty
---------------
* Whole submissions are scored from real evidence: parser, checker
  diagnostics (W000-W015), node completeness, simulator pass rate,
  declared branches/policies/design tokens, and hidden-checklist coverage
  over the graph text.
* Conventional submissions are scored by *documented heuristics only*:
  file/line counts, keyword/regex presence checks (auth, validation,
  error handling, offline, audit, tests, ...), Python syntax compilation
  (compile-only, never executed), TODO/placeholder density, and the same
  hidden-checklist coverage over the source corpus. Presence of a keyword
  is not proof a feature works; the headline verdict additionally needs
  the blind human review and journey walkthroughs in PROTOCOL.md.
* Interventions come from the run record. With no run record that
  dimension is excluded and the total is renormalised to 100, flagged
  ``provisional`` -- never silently assumed to be zero interventions.
* Visual/design scoring from lane 5 is optional: if a ``whole.visual*``
  style module with a recognisable scoring callable is importable it is
  blended into the design dimension; otherwise design is scored from
  declared design decisions alone. This module never depends on it.

Standalone use::

    python3 -m whole.model_benchmark briefs
    python3 -m whole.model_benchmark score examples/barbershop.whole \
        --brief 01-booking-deposit
    python3 -m whole.model_benchmark score path/to/conventional-app \
        --kind conventional --brief 01-booking-deposit \
        --metadata run-record.json --out-json score.json --out-md score.md
    python3 -m whole.model_benchmark dry-run --out-dir benchmark
"""
import argparse
import hashlib
import importlib
import json
import math
import os
import re
import sys
from collections import Counter
from datetime import datetime, timezone

ARMS = ("small_whole", "frontier_whole",
        "small_conventional", "frontier_conventional")

# Pre-registered weights. Changing these after seeing model results
# invalidates the comparison; see benchmark/PROTOCOL.md section 2.
RUBRIC_WEIGHTS = {
    "completeness": 30,
    "defects": 25,
    "branches_failure": 10,
    "money_consent_audit": 10,
    "design_decisions": 10,
    "interventions": 10,
    "authored_economy": 5,
}

CHECKLIST_CATEGORIES = ("journeys", "branches", "invariants",
                        "money_consent", "design", "operations")

# Fields a run record must carry for a headline-eligible run.
RUN_RECORD_REQUIRED = (
    "arm", "model_id", "brief_id", "brief_sha256", "started_at",
    "wall_time_s", "tokens_in", "tokens_out", "interventions",
    "repair_rounds", "artifact_path",
)

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_BRIEFS_DIR = os.path.join(_REPO_ROOT, "benchmark", "briefs")


# --------------------------------------------------------------------------
# Briefs + hidden checklists
# --------------------------------------------------------------------------

def _sha256_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def validate_checklist(checklist, source="<checklist>"):
    """Return a list of problems with a hidden acceptance checklist."""
    problems = []
    if not isinstance(checklist, dict):
        return [f"{source}: checklist is not a JSON object"]
    items = checklist.get("items")
    if not isinstance(items, list) or not items:
        return [f"{source}: checklist has no items"]
    seen = set()
    for item in items:
        iid = item.get("id")
        if not iid:
            problems.append(f"{source}: item without id: {item!r}")
            continue
        if iid in seen:
            problems.append(f"{source}: duplicate item id {iid!r}")
        seen.add(iid)
        if item.get("category") not in CHECKLIST_CATEGORIES:
            problems.append(
                f"{source}: {iid} category {item.get('category')!r} not in "
                f"{CHECKLIST_CATEGORIES}")
        if not item.get("description"):
            problems.append(f"{source}: {iid} has no description")
        for key in ("whole_signals", "conventional_signals"):
            signals = item.get(key)
            if not isinstance(signals, list) or not signals:
                problems.append(f"{source}: {iid} has no {key}")
    covered = {i.get("category") for i in items}
    for category in ("journeys", "branches", "invariants",
                     "money_consent", "design"):
        if category not in covered:
            problems.append(f"{source}: no {category} items")
    return problems


def load_briefs(briefs_dir=DEFAULT_BRIEFS_DIR):
    """Load every ``<id>.md`` + ``<id>.checklist.json`` pair, sorted by id.

    The ``.md`` is the text a model is given; the checklist is hidden from
    the model and used only by the scorer. Raises FileNotFoundError for a
    missing directory and ValueError for an unpaired/invalid brief.
    """
    if not os.path.isdir(briefs_dir):
        raise FileNotFoundError(f"briefs directory not found: {briefs_dir}")
    briefs = []
    for fname in sorted(os.listdir(briefs_dir)):
        if not fname.endswith(".md"):
            continue
        brief_id = fname[:-3]
        brief_path = os.path.join(briefs_dir, fname)
        checklist_path = os.path.join(briefs_dir, brief_id + ".checklist.json")
        if not os.path.isfile(checklist_path):
            raise ValueError(f"brief {brief_id} has no hidden checklist "
                             f"at {checklist_path}")
        with open(brief_path, encoding="utf-8") as f:
            brief_text = f.read()
        with open(checklist_path, encoding="utf-8") as f:
            checklist = json.load(f)
        problems = validate_checklist(checklist, checklist_path)
        if problems:
            raise ValueError("; ".join(problems))
        if checklist.get("brief_id") not in (None, brief_id):
            raise ValueError(f"{checklist_path}: brief_id "
                             f"{checklist.get('brief_id')!r} != {brief_id!r}")
        briefs.append({
            "id": brief_id,
            "title": checklist.get("title", brief_id),
            "brief_path": brief_path,
            "checklist_path": checklist_path,
            "brief_text": brief_text,
            "brief_sha256": _sha256_text(brief_text),
            "checklist": checklist,
            "checklist_items": len(checklist["items"]),
        })
    if not briefs:
        raise ValueError(f"no briefs (*.md) found in {briefs_dir}")
    return briefs


def get_brief(brief_id, briefs_dir=DEFAULT_BRIEFS_DIR):
    for brief in load_briefs(briefs_dir):
        if brief["id"] == brief_id:
            return brief
    raise ValueError(f"unknown brief {brief_id!r} in {briefs_dir}")


def _resolve_checklist(brief=None, checklist=None, briefs_dir=DEFAULT_BRIEFS_DIR):
    """Accept a brief dict, a brief id, a checklist dict, or None."""
    if checklist is not None:
        return checklist, (brief or {}).get("id") if isinstance(brief, dict) else brief
    if isinstance(brief, dict):
        return brief.get("checklist"), brief.get("id")
    if isinstance(brief, str):
        found = get_brief(brief, briefs_dir)
        return found["checklist"], found["id"]
    return None, None


def _signal_matches(signal, corpus_lower):
    """A signal is a case-insensitive substring, or ``re:<regex>``."""
    if signal.startswith("re:"):
        try:
            return re.search(signal[3:], corpus_lower) is not None
        except re.error:
            return False
    return signal.lower() in corpus_lower


def score_checklist(checklist, corpus, kind):
    """Coverage of the hidden checklist over a text corpus.

    An item passes when ANY of its signals for this submission kind is
    present. This is a coverage proxy, not proof the behaviour works.
    """
    if not checklist:
        return None
    key = "whole_signals" if kind == "whole" else "conventional_signals"
    corpus_lower = corpus.lower()
    items, by_category = [], {}
    for item in checklist["items"]:
        matched = [s for s in item.get(key, [])
                   if _signal_matches(s, corpus_lower)]
        passed = bool(matched)
        items.append({"id": item["id"], "category": item["category"],
                      "description": item["description"],
                      "passed": passed, "matched_signals": matched})
        bucket = by_category.setdefault(item["category"],
                                        {"passed": 0, "total": 0})
        bucket["total"] += 1
        bucket["passed"] += int(passed)
    passed = sum(1 for i in items if i["passed"])
    return {
        "passed": passed, "total": len(items),
        "coverage": round(passed / len(items), 4) if items else 0.0,
        "by_category": by_category, "items": items,
        "missed": [i["id"] for i in items if not i["passed"]],
    }


# --------------------------------------------------------------------------
# Shared rubric arithmetic
# --------------------------------------------------------------------------

def _economy_fraction(authored_lines, completeness_fraction):
    """Lines economy, gated by completeness so fragments earn ~nothing.

    Log scale: <=20 lines -> 1.0, 2000+ lines -> 0.0, multiplied by the
    completeness fraction. Worth only 5 of 100 points by design.
    """
    lines = max(int(authored_lines or 0), 1)
    raw = (math.log10(2000) - math.log10(max(lines, 20))) / (
        math.log10(2000) - math.log10(20))
    raw = min(1.0, max(0.0, raw))
    return round(raw * completeness_fraction, 4)


def _interventions_fraction(metadata):
    """0 interventions -> 1.0, each human intervention costs 0.2."""
    if not metadata or metadata.get("interventions") is None:
        return None
    try:
        count = int(metadata["interventions"])
    except (TypeError, ValueError):
        return None
    return round(max(0.0, 1.0 - 0.2 * max(count, 0)), 4)


def _apply_rubric(fractions, metadata):
    """fractions: dimension -> 0..1 or None (excluded). Returns scoring."""
    dimensions, earned, available = {}, 0.0, 0.0
    for name, weight in RUBRIC_WEIGHTS.items():
        fraction = fractions.get(name)
        if fraction is None:
            dimensions[name] = {"weight": weight, "fraction": None,
                                "points": None, "scored": False}
            continue
        fraction = min(1.0, max(0.0, float(fraction)))
        points = round(weight * fraction, 2)
        dimensions[name] = {"weight": weight,
                            "fraction": round(fraction, 4),
                            "points": points, "scored": True}
        earned += points
        available += weight
    total = round(100.0 * earned / available, 2) if available else 0.0
    return {
        "dimensions": dimensions,
        "earned_points": round(earned, 2),
        "available_points": available,
        "total_score": total,  # renormalised to 100 over scored dimensions
        "provisional": available < sum(RUBRIC_WEIGHTS.values()),
        "unscored_dimensions": [n for n, d in dimensions.items()
                                if not d["scored"]],
    }


def validate_run_record(record):
    """Problems with a run record; [] means headline-eligible shape."""
    if not isinstance(record, dict):
        return ["run record is not a JSON object"]
    problems = [f"missing {f}" for f in RUN_RECORD_REQUIRED
                if record.get(f) in (None, "")]
    if record.get("arm") not in (None, "") and record["arm"] not in ARMS:
        problems.append(f"arm {record['arm']!r} not one of {ARMS}")
    for field in ("wall_time_s", "tokens_in", "tokens_out",
                  "interventions", "repair_rounds"):
        value = record.get(field)
        if value is not None and (not isinstance(value, (int, float))
                                  or value < 0):
            problems.append(f"{field} must be a non-negative number")
    return problems


def _optional_visual_score(graph):
    """Lane-5 visual/design score if importable; never a dependency.

    Probes a few plausible module/callable names, calls with the graph,
    and normalises a number or dict result to 0..1. Any failure (module
    absent, wrong shape, exception) returns (None, reason).
    """
    candidates = ("whole.visual", "whole.visual_checks",
                  "whole.design_checks", "whole.design_score")
    callables = ("score_visual", "visual_score", "check_visual",
                 "score_design", "design_score", "audit_design")
    for module_name in candidates:
        try:
            module = importlib.import_module(module_name)
        except Exception:
            continue
        for fn_name in callables:
            fn = getattr(module, fn_name, None)
            if not callable(fn):
                continue
            try:
                result = fn(graph)
            except Exception as exc:
                return None, f"{module_name}.{fn_name} raised {exc!r}"
            value = result
            if isinstance(result, dict):
                for key in ("score", "fraction", "visual_score",
                            "design_score", "total"):
                    if isinstance(result.get(key), (int, float)):
                        value = result[key]
                        break
                else:
                    return None, f"{module_name}.{fn_name} dict had no score"
            if isinstance(value, (int, float)):
                fraction = value / 100.0 if value > 1 else float(value)
                return round(min(1.0, max(0.0, fraction)), 4), \
                    f"{module_name}.{fn_name}"
            return None, f"{module_name}.{fn_name} returned {type(value)}"
    return None, "no visual scoring module importable (optional)"


# --------------------------------------------------------------------------
# Whole submissions
# --------------------------------------------------------------------------

def _graph_corpus(graph, source):
    parts = [source]
    for node in graph.get("nodes", []):
        parts.append(f"{node.get('kind')} {node.get('name')}")
        for key, value in node.get("fields", {}).items():
            parts.append(f"{key}: {value}")
    return "\n".join(parts)


def score_whole(path, brief=None, checklist=None, metadata=None,
                briefs_dir=DEFAULT_BRIEFS_DIR):
    """Score one submitted ``.whole`` file against the rubric."""
    from .checker import check
    from .parser import ParseError, by_kind, parse
    try:
        from .benchmark import completeness_score
    except Exception:  # benchmark module shape changed under us
        completeness_score = None

    checklist, brief_id = _resolve_checklist(brief, checklist, briefs_dir)
    with open(path, encoding="utf-8", errors="replace") as f:
        source = f.read()
    authored = sum(1 for line in source.splitlines()
                   if line.strip() and not line.strip().startswith(("#", "//")))
    result = {
        "submission": path, "kind": "whole", "brief_id": brief_id,
        "arm": (metadata or {}).get("arm"),
        "model_id": (metadata or {}).get("model_id"),
        "authored_lines": authored, "run_record": metadata,
        "run_record_problems": validate_run_record(metadata)
        if metadata else ["no run record supplied"],
    }

    try:
        graph = parse(source)
    except ParseError as exc:
        diag = exc.diagnostic()
        result.update({
            "parse_error": diag, "checker_errors": 1, "checker_warnings": 0,
            "checker_codes": {"W000": 1}, "diagnostics": [diag],
            "nodes_total": 0, "nodes_by_kind": {},
            "structural_completeness": 0.0, "simulator": None,
            "checklist": score_checklist(checklist, source, "whole"),
        })
        fractions = {"completeness": 0.0, "defects": 0.0,
                     "branches_failure": 0.0, "money_consent_audit": 0.0,
                     "design_decisions": 0.0,
                     "interventions": _interventions_fraction(metadata),
                     "authored_economy": 0.0}
        result.update(_apply_rubric(fractions, metadata))
        return result

    nodes = graph.get("nodes", [])
    diagnostics = check(graph)
    errors = [d for d in diagnostics if d.get("severity") == "error"]
    warnings = [d for d in diagnostics if d.get("severity") == "warning"]
    if completeness_score is not None:
        structural = completeness_score(nodes, diagnostics) / 100.0
    else:  # same published formula, inlined as a fallback
        node_ids = {n.get("id") for n in nodes}
        bad = {d.get("node") for d in errors if d.get("node") in node_ids}
        global_errors = sum(1 for d in errors if d.get("node") not in node_ids)
        units = len(nodes) + global_errors
        structural = (max(0.0, len(nodes) - len(bad) - 0.25 * len(warnings))
                      / units) if units else 0.0

    simulator = None
    if not errors:
        try:
            from .simulator import simulate
            sim = simulate(graph)
            passed = sum(1 for r in sim if r.get("passed"))
            simulator = {"passed": passed, "total": len(sim),
                         "pass_rate": round(passed / len(sim), 4) if sim else 0.0,
                         "failures": [r["scenario"] for r in sim
                                      if not r.get("passed")]}
        except Exception as exc:
            simulator = {"passed": 0, "total": 0, "pass_rate": 0.0,
                         "failures": [f"simulator raised {exc!r}"]}

    checklist_result = score_checklist(
        checklist, _graph_corpus(graph, source), "whole")
    completeness = (0.6 * checklist_result["coverage"] + 0.4 * structural
                    if checklist_result else structural)

    defects = 1.0 - min(0.9, 0.18 * len(errors)) - min(0.2, 0.03 * len(warnings))
    if simulator is not None:
        defects -= 0.4 * (1.0 - simulator["pass_rate"])
    elif errors:
        defects -= 0.1  # refused graph: behaviour unverifiable

    journeys = by_kind(graph, "journey")
    operations = by_kind(graph, "operation")
    entities = by_kind(graph, "entity")
    journey_branches = (
        sum(1 for j in journeys
            if all(j["fields"].get(k) for k in ("empty", "error", "offline")))
        / len(journeys)) if journeys else 0.0
    op_failure = (sum(1 for o in operations if o["fields"].get("failure"))
                  / len(operations)) if operations else 0.0
    op_offline = (sum(1 for o in operations if o["fields"].get("offline"))
                  / len(operations)) if operations else 0.0
    branches = 0.6 * journey_branches + 0.25 * op_failure + 0.15 * op_offline

    corpus_lower = _graph_corpus(graph, source).lower()
    money_ops = [o for o in operations if re.search(
        r"\b(pay|payment|charge|refund|payout|billing)\b",
        f"{o['name']} {o['fields'].get('effect', '')}".lower())]
    policies = {p["name"] for p in by_kind(graph, "policy")}
    money_checks = {
        "money_policy": ("Money" in policies) if money_ops else bool(policies),
        "consent": bool(by_kind(graph, "consent")),
        "audit": "audit" in corpus_lower,
        "access_privacy": bool(entities) and all(
            e["fields"].get("privacy") for e in entities),
    }
    money_fraction = (0.35 * money_checks["money_policy"]
                      + 0.25 * money_checks["consent"]
                      + 0.20 * money_checks["audit"]
                      + 0.20 * money_checks["access_privacy"])

    designs = by_kind(graph, "design")
    if designs:
        fields = designs[0]["fields"]
        decision = sum(1 for k in ("palette", "type", "voice", "motion")
                       if fields.get(k)) / 4
        tokens = sum(1 for k in ("background", "ink", "accent", "font")
                     if fields.get(k)) / 4
    else:
        decision = tokens = 0.0
    surfaces = by_kind(graph, "surface")
    wired = 1.0 if surfaces and all(
        s["fields"].get("journeys") and s["fields"].get("design")
        for s in surfaces) else 0.0
    design_fraction = 0.5 * decision + 0.3 * tokens + 0.2 * wired
    design_fraction -= 0.1 * sum(1 for d in warnings if d.get("code") == "W013")
    visual_fraction, visual_source = _optional_visual_score(graph)
    if visual_fraction is not None:
        design_fraction = 0.7 * design_fraction + 0.3 * visual_fraction

    fractions = {
        "completeness": completeness,
        "defects": defects,
        "branches_failure": branches,
        "money_consent_audit": money_fraction,
        "design_decisions": design_fraction,
        "interventions": _interventions_fraction(metadata),
        "authored_economy": _economy_fraction(authored, completeness),
    }
    result.update({
        "parse_error": None,
        "checker_errors": len(errors), "checker_warnings": len(warnings),
        "checker_codes": dict(sorted(Counter(
            d.get("code", "?") for d in diagnostics).items())),
        "diagnostics": diagnostics,
        "nodes_total": len(nodes),
        "nodes_by_kind": dict(sorted(Counter(
            n.get("kind", "?") for n in nodes).items())),
        "structural_completeness": round(structural, 4),
        "simulator": simulator,
        "checklist": checklist_result,
        "evidence": {
            "journey_branch_fraction": round(journey_branches, 4),
            "operation_failure_fraction": round(op_failure, 4),
            "operation_offline_fraction": round(op_offline, 4),
            "money_operations": [o["name"] for o in money_ops],
            "money_checks": money_checks,
            "design_decision_fraction": round(decision, 4),
            "design_token_fraction": round(tokens, 4),
            "surface_wired": bool(wired),
            "visual_score": visual_fraction, "visual_source": visual_source,
        },
    })
    result.update(_apply_rubric(fractions, metadata))
    return result


# --------------------------------------------------------------------------
# Conventional submissions (documented heuristics; never executed)
# --------------------------------------------------------------------------

_SKIP_DIRS = {".git", "node_modules", "dist", "build", "__pycache__",
              ".venv", "venv", ".next", "coverage", "vendor", "target"}
_TEXT_EXTS = {".py", ".js", ".jsx", ".ts", ".tsx", ".html", ".css", ".scss",
              ".json", ".md", ".txt", ".rb", ".go", ".rs", ".java", ".php",
              ".vue", ".svelte", ".sql", ".sh", ".yml", ".yaml", ".toml"}

# Presence heuristics: name -> regex over the lowercased source corpus.
# A hit means "some evidence this concern was addressed in code", nothing
# more. Patterns are deliberately broad and published in RUBRIC.md so any
# arm can see exactly what is measured (and why human review still gates
# the headline claim).
CONVENTIONAL_HEURISTICS = {
    "auth": r"\b(login|log in|sign in|password|session|jwt|auth|permission|role|token)\b",
    "validation": r"\b(validate|validation|required|schema|zod|pydantic|sanitize|is_valid|formerror)\b",
    "error_handling": r"(\btry\b|\bcatch\b|\bexcept\b|error message|onerror|error state|failed|failure)",
    "offline": r"\b(offline|service worker|serviceworker|localstorage|indexeddb|queue|sync|reconnect)\b",
    "audit": r"\b(audit|activity log|event log|audit_log|auditlog|history log)\b",
    "tests": r"\b(assert|describe\(|it\(|test_|def test|expect\()\b",
    "money_idempotency": r"\b(idempot|transaction|refund|payment|charge|receipt|invoice)\b",
    "consent_privacy": r"\b(consent|privacy|revoke|revocable|opt[- ]?in|data protection)\b",
    "persistence": r"\b(sqlite|database|postgres|mysql|mongodb|localstorage|indexeddb|fetch\(|api/)\b",
    "empty_state": r"\b(empty state|no results|nothing here|no .* yet|empty:|is_empty|length === 0|len\(.*\) == 0)\b",
    "design_tokens": r"(--[a-z-]+:|palette|design token|theme|font-family|background:|color:)",
    "accessibility": r"\b(aria-|alt=|role=|label for|<label|contrast|focus-visible|tabindex)\b",
    "responsive": r"(@media|viewport|max-width|min-width|responsive)",
    "run_instructions": r"\b(usage|how to run|getting started|install|npm|python3? -m|run:)\b",
}
_PLACEHOLDER_RE = re.compile(
    r"\b(todo|fixme|placeholder|lorem ipsum|coming soon|not implemented)\b")


def _scan_conventional(root):
    files, corpus_parts = [], []
    total_lines = code_lines = 0
    python_syntax_errors = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
        for fname in sorted(filenames):
            path = os.path.join(dirpath, fname)
            ext = os.path.splitext(fname)[1].lower()
            if ext not in _TEXT_EXTS:
                continue
            try:
                if os.path.getsize(path) > 1_000_000:
                    continue
                with open(path, encoding="utf-8", errors="replace") as f:
                    text = f.read()
            except OSError:
                continue
            lines = text.splitlines()
            nonempty = sum(1 for line in lines if line.strip())
            rel = os.path.relpath(path, root)
            files.append({"path": rel, "lines": len(lines),
                          "nonempty_lines": nonempty, "ext": ext})
            total_lines += len(lines)
            if ext not in (".md", ".txt", ".json", ".yml", ".yaml", ".toml"):
                code_lines += nonempty
            corpus_parts.append(f"\n# file: {rel}\n{text}")
            if ext == ".py":
                try:
                    compile(text, rel, "exec")  # syntax only; never runs
                except SyntaxError as exc:
                    python_syntax_errors.append(
                        {"path": rel, "line": exc.lineno,
                         "message": exc.msg})
    return files, "\n".join(corpus_parts), total_lines, code_lines, \
        python_syntax_errors


def score_conventional(path, brief=None, checklist=None, metadata=None,
                       briefs_dir=DEFAULT_BRIEFS_DIR):
    """Score a conventional submission directory by documented heuristics.

    The submission is never executed (untrusted code); defect scoring is a
    proxy from tests/error-handling/validation presence, Python syntax
    errors and placeholder density. See benchmark/RUBRIC.md.
    """
    if not os.path.isdir(path):
        raise FileNotFoundError(f"conventional submission dir not found: {path}")
    checklist, brief_id = _resolve_checklist(brief, checklist, briefs_dir)
    files, corpus, total_lines, code_lines, syntax_errors = \
        _scan_conventional(path)
    corpus_lower = corpus.lower()

    presence, evidence = {}, {}
    for name, pattern in CONVENTIONAL_HEURISTICS.items():
        match = re.search(pattern, corpus_lower)
        presence[name] = bool(match)
        evidence[name] = match.group(0) if match else None
    test_files = [f["path"] for f in files
                   if "test" in os.path.basename(f["path"]).lower()
                   or "spec" in os.path.basename(f["path"]).lower()]
    if test_files:
        presence["tests"] = True
    placeholders = len(_PLACEHOLDER_RE.findall(corpus_lower))

    breadth_keys = ("auth", "validation", "error_handling", "offline",
                    "audit", "tests", "persistence", "empty_state",
                    "money_idempotency", "consent_privacy")
    breadth = (sum(presence[k] for k in breadth_keys) / len(breadth_keys)
               if files else 0.0)
    checklist_result = score_checklist(checklist, corpus, "conventional")
    completeness = (0.6 * checklist_result["coverage"] + 0.4 * breadth
                    if checklist_result else breadth)
    if not files:
        completeness = 0.0

    if not files:
        defects = 0.0
    else:
        defects = (0.35 * presence["tests"]
                   + 0.25 * presence["error_handling"]
                   + 0.25 * presence["validation"]
                   + 0.15 * (placeholders == 0))
        defects -= min(0.6, 0.2 * len(syntax_errors))
        defects -= min(0.2, 0.02 * placeholders)

    branches = (presence["empty_state"] + presence["error_handling"]
                + presence["offline"]) / 3
    money_fraction = (0.35 * presence["money_idempotency"]
                      + 0.25 * presence["consent_privacy"]
                      + 0.20 * presence["audit"]
                      + 0.20 * presence["auth"])
    design_fraction = (0.30 * presence["design_tokens"]
                       + 0.30 * presence["accessibility"]
                       + 0.20 * presence["responsive"]
                       + 0.20 * presence["run_instructions"])

    fractions = {
        "completeness": completeness,
        "defects": defects,
        "branches_failure": branches,
        "money_consent_audit": money_fraction,
        "design_decisions": design_fraction,
        "interventions": _interventions_fraction(metadata),
        "authored_economy": _economy_fraction(code_lines, completeness),
    }
    result = {
        "submission": path, "kind": "conventional", "brief_id": brief_id,
        "arm": (metadata or {}).get("arm"),
        "model_id": (metadata or {}).get("model_id"),
        "authored_lines": code_lines, "total_lines": total_lines,
        "files_total": len(files), "files": files,
        "lines_by_ext": dict(sorted(Counter(
            f["ext"] for f in files).items())),
        "test_files": test_files,
        "python_syntax_errors": syntax_errors,
        "placeholder_hits": placeholders,
        "presence": presence, "presence_evidence": evidence,
        "structural_breadth": round(breadth, 4),
        "checklist": checklist_result,
        "defects_basis": "heuristic proxy; submission not executed",
        "run_record": metadata,
        "run_record_problems": validate_run_record(metadata)
        if metadata else ["no run record supplied"],
    }
    result.update(_apply_rubric(fractions, metadata))
    return result


def score_submission(path, kind="auto", **kwargs):
    """Score a ``.whole`` file or a conventional directory."""
    if kind == "auto":
        kind = "whole" if str(path).endswith(".whole") else "conventional"
    if kind == "whole":
        return score_whole(path, **kwargs)
    if kind == "conventional":
        return score_conventional(path, **kwargs)
    raise ValueError(f"kind must be whole|conventional|auto, got {kind!r}")


# --------------------------------------------------------------------------
# Reports
# --------------------------------------------------------------------------

def _mean(values):
    values = [v for v in values if isinstance(v, (int, float))]
    return round(sum(values) / len(values), 2) if values else None


def build_report(results, title="Whole model benchmark", dry_run=False,
                 notes=None):
    """Assemble scored results into a report dict (JSON-serialisable)."""
    by_arm = {}
    for arm in ARMS:
        rows = [r for r in results if r.get("arm") == arm]
        if not rows:
            continue
        by_arm[arm] = {
            "runs": len(rows),
            "mean_total_score": _mean([r["total_score"] for r in rows]),
            "mean_completeness_points": _mean(
                [r["dimensions"]["completeness"]["points"] for r in rows]),
            "mean_defects_points": _mean(
                [r["dimensions"]["defects"]["points"] for r in rows]),
            "mean_design_points": _mean(
                [r["dimensions"]["design_decisions"]["points"] for r in rows]),
            "mean_interventions": _mean(
                [(r.get("run_record") or {}).get("interventions")
                 for r in rows]),
            "mean_tokens_total": _mean(
                [((r.get("run_record") or {}).get("tokens_in") or 0)
                 + ((r.get("run_record") or {}).get("tokens_out") or 0)
                 for r in rows if r.get("run_record")]),
            "mean_wall_time_s": _mean(
                [(r.get("run_record") or {}).get("wall_time_s")
                 for r in rows]),
        }
    headline = {"claim": "small_whole >= frontier_conventional on "
                         "completeness, defects and design quality",
                "status": "insufficient_data"}
    small, frontier = by_arm.get("small_whole"), by_arm.get("frontier_conventional")
    if small and frontier and not dry_run:
        checks = {
            dim: small[f"mean_{dim}_points"] >= frontier[f"mean_{dim}_points"]
            for dim in ("completeness", "defects", "design")}
        headline.update({"checks": checks,
                         "status": "supported" if all(checks.values())
                         else "not_supported",
                         "small_whole": small,
                         "frontier_conventional": frontier,
                         "caveat": "automated scores only; headline verdict "
                                   "also requires blind human design rating "
                                   "and journey walkthroughs (PROTOCOL.md)"})
    elif dry_run:
        headline["status"] = "dry_run_no_model_results"
    return {
        "title": title, "dry_run": dry_run,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "rubric_weights": RUBRIC_WEIGHTS, "arms": list(ARMS),
        "results": results, "summary_by_arm": by_arm,
        "headline": headline, "notes": notes or [],
    }


def render_report_md(report):
    lines = [f"# {report['title']}", ""]
    if report.get("dry_run"):
        lines += ["> **DRY RUN — NOT MODEL RESULTS.** Existing hand-authored "
                  "examples (and, where present, their generated output) were "
                  "scored as stand-in submissions only to prove the harness "
                  "runs and discriminates. No model was run, no arm was "
                  "tested, and nothing here supports or refutes the headline "
                  "claim. See `benchmark/PROTOCOL.md` for the real runs.",
                  ""]
    lines += [f"Generated: {report['generated_at']} (UTC)", "",
              "## Rubric (pre-registered, 100 points)", "",
              "| Dimension | Weight |", "|---|---:|"]
    lines += [f"| {k} | {v} |" for k, v in report["rubric_weights"].items()]
    lines += ["",
              "Completeness (30), defects (25) and interventions (10) "
              "outweigh authored lines (5, gated by completeness). Totals "
              "are renormalised over scored dimensions; a missing run "
              "record leaves interventions unscored and the total "
              "provisional, never assumed zero.", "",
              "## Results", "",
              "| Submission | Kind | Brief | Arm | Total /100 | "
              "Completeness /30 | Defects /25 | Design /10 | "
              "Interventions /10 | Authored lines |",
              "|---|---|---|---|---:|---:|---:|---:|---:|---:|"]
    for r in report["results"]:
        d = r["dimensions"]
        def pts(name):
            value = d[name]["points"]
            return "—" if value is None else f"{value:.1f}"
        lines.append(
            f"| `{r['submission']}` | {r['kind']} | {r.get('brief_id') or '—'} "
            f"| {r.get('arm') or '—'} | {r['total_score']:.1f}"
            f"{' (provisional)' if r['provisional'] else ''} "
            f"| {pts('completeness')} | {pts('defects')} "
            f"| {pts('design_decisions')} | {pts('interventions')} "
            f"| {r['authored_lines']} |")
    lines += ["", "## Per-submission detail", ""]
    for r in report["results"]:
        lines += [f"### `{r['submission']}` ({r['kind']})", ""]
        for name, dim in r["dimensions"].items():
            lines.append(
                f"- {name}: "
                + ("not scored" if not dim["scored"] else
                   f"{dim['points']:.1f}/{dim['weight']} "
                   f"(fraction {dim['fraction']:.2f})"))
        if r["kind"] == "whole":
            sim = r.get("simulator")
            lines += [
                f"- Checker: {r['checker_errors']} error(s), "
                f"{r['checker_warnings']} warning(s); codes "
                f"{r['checker_codes'] or 'none'}",
                f"- Structural completeness: "
                f"{r['structural_completeness'] * 100:.1f}%",
                "- Simulator: " + ("skipped (checker errors)" if sim is None
                                   else f"{sim['passed']}/{sim['total']}"),
            ]
        else:
            present = [k for k, v in r["presence"].items() if v]
            missing = [k for k, v in r["presence"].items() if not v]
            lines += [
                f"- Files: {r['files_total']}, code lines "
                f"{r['authored_lines']}, test files {len(r['test_files'])}, "
                f"Python syntax errors {len(r['python_syntax_errors'])}, "
                f"placeholder hits {r['placeholder_hits']}",
                f"- Heuristic presence: {', '.join(present) or 'none'}",
                f"- Heuristic absence: {', '.join(missing) or 'none'}",
                "- Defects basis: heuristic proxy; submission not executed.",
            ]
        checklist = r.get("checklist")
        if checklist:
            lines.append(
                f"- Hidden checklist: {checklist['passed']}/"
                f"{checklist['total']} "
                f"({checklist['coverage'] * 100:.0f}%); missed: "
                f"{', '.join(checklist['missed']) or 'none'}")
        if r.get("run_record_problems"):
            lines.append("- Run record: "
                         + "; ".join(r["run_record_problems"]))
        lines.append("")
    if report.get("summary_by_arm"):
        lines += ["## Summary by arm", "",
                  "| Arm | Runs | Mean total | Mean completeness | "
                  "Mean defects | Mean design | Mean interventions |",
                  "|---|---:|---:|---:|---:|---:|---:|"]
        for arm, s in report["summary_by_arm"].items():
            lines.append(
                f"| {arm} | {s['runs']} | {s['mean_total_score']} "
                f"| {s['mean_completeness_points']} "
                f"| {s['mean_defects_points']} | {s['mean_design_points']} "
                f"| {s['mean_interventions']} |")
        lines.append("")
    headline = report["headline"]
    lines += ["## Headline claim", "",
              f"Claim: {headline['claim']}.",
              f"Status: **{headline['status']}**."]
    if headline.get("caveat"):
        lines.append(headline["caveat"] + ".")
    if report.get("notes"):
        lines += ["", "## Notes", ""] + [f"- {n}" for n in report["notes"]]
    lines += ["", "## What still needs real model runs", "",
              "No score in a dry run is a model result. The headline claim "
              "needs all four arms run for real under "
              "`benchmark/PROTOCOL.md` (same briefs, budgets, repair "
              "allowance, no human help, >=3 replicates per arm per brief), "
              "each artifact scored with:", "",
              "```bash",
              "python3 -m whole.model_benchmark score <artifact> "
              "--brief <brief-id> --metadata <run-record.json> "
              "--out-json <score.json> --out-md <score.md>",
              "```", "",
              "plus blind human design rating and journey walkthroughs "
              "before any verdict is announced.", ""]
    return "\n".join(lines)


def write_report(report, json_path=None, md_path=None):
    written = []
    if json_path:
        _write_text(json_path, json.dumps(report, indent=2,
                                          ensure_ascii=False) + "\n")
        written.append(json_path)
    if md_path:
        _write_text(md_path, render_report_md(report))
        written.append(md_path)
    return written


def _write_text(path, text):
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


# --------------------------------------------------------------------------
# Dry run over the existing examples (stand-ins, NOT model results)
# --------------------------------------------------------------------------

# Nearest brief per known example, for harness demonstration only. The
# school brief is deliberately unseen: no example is scored against it.
_DRY_RUN_BRIEF_BY_EXAMPLE = {
    "barbershop": "01-booking-deposit",
    "inventory": "02-inventory-sales",
    "clinic": "01-booking-deposit",
    "broken": "01-booking-deposit",
}


def dry_run(examples_dir=None, briefs_dir=DEFAULT_BRIEFS_DIR, dist_dir=None):
    """Score existing examples as stand-ins; proves discrimination only."""
    examples_dir = examples_dir or os.path.join(_REPO_ROOT, "examples")
    dist_dir = dist_dir or os.path.join(_REPO_ROOT, "dist")
    briefs = {b["id"]: b for b in load_briefs(briefs_dir)}
    results = []
    for fname in sorted(os.listdir(examples_dir)):
        if not fname.endswith(".whole"):
            continue
        name = fname[:-6]
        brief = briefs.get(_DRY_RUN_BRIEF_BY_EXAMPLE.get(name, ""))
        results.append(score_whole(
            os.path.join(examples_dir, fname), brief=brief))
        generated = os.path.join(dist_dir, name)
        if name != "broken" and os.path.isdir(generated):
            # Generated output scored through the conventional heuristic
            # path purely to exercise it; it is not a model submission.
            results.append(score_conventional(generated, brief=brief))
    return build_report(
        results, title="Whole model benchmark — DRY RUN", dry_run=True,
        notes=[
            "Stand-ins: hand-authored examples/*.whole scored against the "
            "nearest brief checklist; dist/<example> (compiler-generated "
            "output) scored through the conventional heuristic path only "
            "to exercise it. Neither is a model submission.",
            "broken.whole is included to prove the harness discriminates: "
            "a refused fragment must score far below a complete graph.",
            "The school brief (03-school-fees-attendance) is unseen: no "
            "example is scored against it.",
            "Interventions are unscored (no run records), so totals are "
            "provisional and renormalised.",
        ])


# --------------------------------------------------------------------------
# CLI (coordinator may also wire this into whole/cli.py; not done here)
# --------------------------------------------------------------------------

def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="whole.model_benchmark",
        description="Score Whole/conventional submissions for the "
                    "small-vs-frontier headline benchmark. No model calls.")
    sub = ap.add_subparsers(dest="command", required=True)

    p_briefs = sub.add_parser("briefs", help="list briefs + checklist sizes")
    p_briefs.add_argument("--briefs-dir", default=DEFAULT_BRIEFS_DIR)

    p_score = sub.add_parser("score", help="score one submission")
    p_score.add_argument("path")
    p_score.add_argument("--kind", default="auto",
                         choices=("auto", "whole", "conventional"))
    p_score.add_argument("--brief", default=None, help="brief id")
    p_score.add_argument("--briefs-dir", default=DEFAULT_BRIEFS_DIR)
    p_score.add_argument("--metadata", default=None,
                         help="run-record JSON (arm, model, tokens, "
                              "interventions, ...)")
    p_score.add_argument("--out-json", default=None)
    p_score.add_argument("--out-md", default=None)

    p_dry = sub.add_parser("dry-run", help="score examples as stand-ins")
    p_dry.add_argument("--examples", default=None)
    p_dry.add_argument("--briefs-dir", default=DEFAULT_BRIEFS_DIR)
    p_dry.add_argument("--out-dir", default=os.path.join(_REPO_ROOT, "benchmark"))

    args = ap.parse_args(argv)
    try:
        if args.command == "briefs":
            for brief in load_briefs(args.briefs_dir):
                print(f"{brief['id']}: {brief['title']} "
                      f"({brief['checklist_items']} hidden checklist items, "
                      f"brief sha256 {brief['brief_sha256'][:12]}...)")
            return 0
        if args.command == "score":
            metadata = None
            if args.metadata:
                with open(args.metadata, encoding="utf-8") as f:
                    metadata = json.load(f)
            result = score_submission(
                args.path, kind=args.kind, brief=args.brief,
                metadata=metadata, briefs_dir=args.briefs_dir)
            report = build_report([result])
            if args.out_json or args.out_md:
                write_report(report, args.out_json, args.out_md)
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return 0
        if args.command == "dry-run":
            report = dry_run(examples_dir=args.examples,
                             briefs_dir=args.briefs_dir)
            json_path = os.path.join(args.out_dir, "DRY-RUN-REPORT.json")
            md_path = os.path.join(args.out_dir, "DRY-RUN-REPORT.md")
            write_report(report, json_path, md_path)
            for r in report["results"]:
                print(f"{r['submission']} [{r['kind']}] "
                      f"brief={r.get('brief_id')} "
                      f"total={r['total_score']:.1f}"
                      f"{' provisional' if r['provisional'] else ''} "
                      f"lines={r['authored_lines']}")
            print(f"DRY RUN (not model results): wrote {md_path} and "
                  f"{json_path}")
            return 0
    except (FileNotFoundError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
