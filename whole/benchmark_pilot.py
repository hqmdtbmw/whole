"""Benchmark pilot (rc2): dry end-to-end shake-out of the scoring pipeline.

PILOT -- NOT HEADLINE RESULTS. This module runs NO models, calls NO
external APIs and spends nothing. It exercises, with stand-ins already
in this repo (authoring-trial artifacts, the scripted repair loop,
hand-authored examples), the pipeline a real headline round would use
under ``benchmark/PROTOCOL.md``:

1. ingest a submission (artifact + brief + intervention log),
2. score the automated rubric parts (``whole.model_benchmark``),
3. build an anonymised, deterministically shuffled blind-review packet,
4. ingest reviewer scoring sheets and aggregate them (mean of two,
   median of three after a >2-point disagreement, inter-rater gaps),
5. count human interventions vs automated repair rounds,
6. freeze-snapshot the pre-registration inputs (SHA-256 over protocol,
   rubric, briefs + hidden checklists, and the pre-registration file)
   so any later tampering changes the combined hash.

Nothing here supports or refutes the small-vs-frontier claim: there are
no arms, no model runs and no human reviewers in the pilot. Scripted
reviewer sheets are synthetic numbers generated only to exercise
ingestion/aggregation; they are not human judgement. Every rendered
output carries ``PILOT_BANNER``.

Standalone use::

    python3 -m whole.benchmark_pilot run --out benchmark/PILOT-RC2.md
    python3 -m whole.benchmark_pilot freeze-hash
    python3 -m whole.benchmark_pilot verify-preregistration
"""
import argparse
import hashlib
import json
import math
import os
import random
import re
import sys
import tempfile
from datetime import datetime, timezone

from . import model_benchmark as mb

PILOT_BANNER = (
    "PILOT — NOT HEADLINE RESULTS. No models were run, no arms were "
    "tested, no human reviewers scored anything, and nothing here "
    "supports or refutes the small-vs-frontier claim. Stand-ins only; "
    "see benchmark/PROTOCOL.md for the real round."
)

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Where the (draft) pre-registration lives relative to this repo in the
# current workspace layout. It is a goal file, not yet copied into the
# repo; --preregistration / WHOLE_BENCHMARK_PREREGISTRATION overrides.
_PREREG_RELATIVE = os.path.join(
    "..", "goals", "agent-native-whole-system-programming-language",
    "files", "BENCHMARK-PREREGISTRATION.md")

STAND_IN_SOURCES = ("authoring_trial", "repair_loop", "example",
                    "scripted_demo")

# PROTOCOL.md section 4.4: hints/edits/restarts/clarifying answers are
# human interventions. Automated checker/simulator/test feedback is not;
# it is counted as repair rounds.
HUMAN_INTERVENTION_TYPES = frozenset({
    "hint", "edit", "restart", "clarifying_answer", "try_again",
    "human_help", "manual_fix", "human_edit", "prompt_nudge",
})
AUTOMATED_FEEDBACK_TYPES = frozenset({
    "checker_feedback", "simulator_feedback", "test_output",
    "repair_round", "build_feedback",
})
# PROTOCOL.md section 4.4: >4 interventions = human-assisted, excluded
# from the headline mean (but still listed).
HUMAN_ASSISTED_THRESHOLD = 4
# PROTOCOL.md section 7 / scoring sheets: >2-point reviewer gap triggers
# a third reviewer; final = median of three.
THIRD_REVIEWER_GAP = 2.0

# Journey tables per brief, derived from the public brief text (same
# tables as BENCHMARK-SCORING-SHEETS.md section 4; never from the hidden
# checklists).
JOURNEYS_BY_BRIEF = {
    "01-booking-deposit": [
        "J1 Browse practitioners/services/free times and book one slot.",
        "J2 Pay a deposit to confirm; agreed price does not change.",
        "J3 Cancel in good time and free the slot; a completed booking "
        "cannot be cancelled as if it never happened.",
        "J4 Owner/practitioner sees the day's bookings at a glance.",
        "J5 Race/retry: two customers, same slot; retried payment — "
        "no overlap, no double charge.",
        "J6 Refund needs owner authority; payments/refunds auditable; "
        "customer sees only their own bookings; agent booking needs "
        "explicit, limited, revocable consent.",
    ],
    "02-inventory-sales": [
        "J1 Add/edit products (unique SKU, name, price, stock on hand).",
        "J2 Sell an item: stock decreases, sale recorded, receipt "
        "produced.",
        "J3 Oversell refused with a useful alternative; stock never "
        "below zero; price/total locked once sale placed.",
        "J4 Take payment; failed payment keeps sale honest, retry or "
        "another method offered; retried payment never charges twice.",
        "J5 Archive/discontinue a product without breaking past sales; "
        "low-stock and out-of-stock visible before the counter.",
        "J6 Refunds/price changes need owner authority; cashier cannot "
        "do owner actions; customer sees only own purchases; agent "
        "restocking under explicit, limited, revocable consent with a "
        "spending cap.",
    ],
    "03-school-fees-attendance": [
        "J1 Enrol a pupil under a guardian, in a class, with term fee "
        "schedule.",
        "J2 Pay a fee instalment (guardian or bursar recording cash); "
        "receipt issued; balance updates immediately; duplicate payment "
        "never counts twice.",
        "J3 Balance never below zero or silently edited; waivers/"
        "refunds are explicit, approved, audited adjustments with a "
        "reason.",
        "J4 Teacher marks attendance; one mark per pupil per day; "
        "corrections recorded as corrections; repeated absence flagged "
        "to head teacher.",
        "J5 Guardian sees only own child(ren); teacher sees only their "
        "class; sharing a child's record/photo needs guardian's "
        "explicit, limited, revocable consent, and revocation stops "
        "sharing.",
        "J6 Bursar reconciles term takings against receipts; every "
        "payment/waiver/refund carries who, when, how much, why.",
    ],
}

BRANCH_KEYS = ("empty", "error", "offline", "wrong_user",
               "retry_double_submit", "consent", "audit", "undecided")
DESIGN_KEYS = ("overall", "palette", "typography", "voice", "motion",
               "consistency", "accessibility", "not_generic")


# --------------------------------------------------------------------------
# Freeze snapshot: SHA-256 over protocol + rubric + briefs + preregistration
# --------------------------------------------------------------------------

def find_preregistration(repo_root=None, explicit=None):
    """Locate BENCHMARK-PREREGISTRATION.md or raise with instructions."""
    repo_root = repo_root or _REPO_ROOT
    candidates = []
    if explicit:
        candidates.append(explicit)
    env = os.environ.get("WHOLE_BENCHMARK_PREREGISTRATION")
    if env:
        candidates.append(env)
    candidates.append(os.path.normpath(
        os.path.join(repo_root, _PREREG_RELATIVE)))
    candidates.append(os.path.join(
        repo_root, "benchmark", "BENCHMARK-PREREGISTRATION.md"))
    for path in candidates:
        if path and os.path.isfile(path):
            return os.path.abspath(path)
    raise FileNotFoundError(
        "BENCHMARK-PREREGISTRATION.md not found (looked in: "
        + ", ".join(candidates)
        + "). Pass --preregistration <path> or set "
          "WHOLE_BENCHMARK_PREREGISTRATION.")


def freeze_file_list(repo_root=None, preregistration_path=None):
    """(label, path) pairs frozen for the pilot snapshot, sorted by label.

    Labels are stable, repo-relative names (never absolute paths) so the
    combined hash is reproducible on another machine with the same file
    contents. The pre-registration lives outside the repo, so its label
    says so instead of pretending a repo path.
    """
    repo_root = os.path.abspath(repo_root or _REPO_ROOT)
    files = [
        ("benchmark/PROTOCOL.md",
         os.path.join(repo_root, "benchmark", "PROTOCOL.md")),
        ("benchmark/RUBRIC.md",
         os.path.join(repo_root, "benchmark", "RUBRIC.md")),
        ("benchmark/REVIEWER-INSTRUCTIONS.md",
         os.path.join(repo_root, "benchmark",
                      "REVIEWER-INSTRUCTIONS.md")),
        ("benchmark/run-record.example.json",
         os.path.join(repo_root, "benchmark",
                      "run-record.example.json")),
        ("AGENTS.md", os.path.join(repo_root, "AGENTS.md")),
        ("whole/model_benchmark.py",
         os.path.join(repo_root, "whole", "model_benchmark.py")),
        ("whole/benchmark_pilot.py",
         os.path.join(repo_root, "whole", "benchmark_pilot.py")),
    ]
    briefs_dir = os.path.join(repo_root, "benchmark", "briefs")
    for fname in sorted(os.listdir(briefs_dir)):
        if fname.endswith(".md") or fname.endswith(".checklist.json"):
            files.append((f"benchmark/briefs/{fname}",
                          os.path.join(briefs_dir, fname)))
    prereg = find_preregistration(repo_root, preregistration_path)
    files.append((
        "BENCHMARK-PREREGISTRATION.md (goal files, outside repo)", prereg))
    # Scoring sheets live beside the pre-registration (goal files);
    # freeze them too when present so reviewer-facing text cannot
    # drift silently. Absent in a repo-only checkout: then the
    # per-file table in the pre-registration is the record.
    sheets = os.path.join(os.path.dirname(prereg),
                          "BENCHMARK-SCORING-SHEETS.md")
    if os.path.isfile(sheets):
        files.append((
            "BENCHMARK-SCORING-SHEETS.md (goal files, outside repo)",
            sheets))
    return sorted(files)


def compute_freeze_hash(files):
    """Combined SHA-256 over labelled file contents.

    Algorithm (documented so anyone can recompute): sort by label; for
    each file feed ``label + NUL + decimal byte length + NUL + raw
    bytes + NUL`` into one SHA-256. The label and length framing means
    renaming a file, moving bytes between files, or editing any byte
    changes the combined hash. Per-file hashes are returned too.
    """
    combined = hashlib.sha256()
    entries = []
    for label, path in sorted(files):
        with open(path, "rb") as f:
            data = f.read()
        entries.append({
            "label": label,
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        })
        combined.update(label.encode("utf-8"))
        combined.update(b"\x00")
        combined.update(str(len(data)).encode("ascii"))
        combined.update(b"\x00")
        combined.update(data)
        combined.update(b"\x00")
    return {
        "banner": PILOT_BANNER,
        "algorithm": "sha256 over sorted (label NUL byte-length NUL "
                     "raw-bytes NUL) per file",
        "combined_sha256": combined.hexdigest(),
        "files": entries,
    }


def verify_freeze_hash(files, expected_combined_sha256):
    """True iff the files still hash to the frozen combined value."""
    return compute_freeze_hash(files)["combined_sha256"] == \
        expected_combined_sha256


_HASH_ROW_RE = re.compile(
    r"^\|\s*`([^`]+)`[^|]*\|\s*`([0-9a-f]{64})`\s*\|", re.MULTILINE)


def check_preregistration_hashes(preregistration_path, repo_root=None):
    """Compare hashes recorded in the pre-registration against disk.

    The pre-registration (section 2) records a SHA-256 per frozen file.
    This re-checks each recorded path that resolves inside the repo and
    reports match/mismatch/missing honestly -- a mismatch means the
    file changed since the hash was recorded and the pre-registration
    must be re-issued before any real freeze (its own rule).
    """
    repo_root = os.path.abspath(repo_root or _REPO_ROOT)
    with open(preregistration_path, encoding="utf-8") as f:
        text = f.read()
    checks = []
    for recorded_path, recorded_hash in _HASH_ROW_RE.findall(text):
        rel = recorded_path
        if rel.startswith("whole-lang/"):
            rel = rel[len("whole-lang/"):]
        path = os.path.join(repo_root, rel)
        if not os.path.isfile(path):
            # Goal-file artefacts (e.g. BENCHMARK-SCORING-SHEETS.md)
            # live beside the pre-registration, outside the repo.
            beside = os.path.join(
                os.path.dirname(os.path.abspath(preregistration_path)),
                os.path.basename(rel))
            if os.path.isfile(beside):
                path = beside
        if not os.path.isfile(path):
            status, actual = "missing", None
        else:
            with open(path, "rb") as f:
                actual = hashlib.sha256(f.read()).hexdigest()
            status = "match" if actual == recorded_hash else "MISMATCH"
        checks.append({
            "recorded_path": recorded_path,
            "recorded_sha256": recorded_hash,
            "actual_sha256": actual,
            "status": status,
        })
    return checks


def verify_preregistration(preregistration_path=None, repo_root=None):
    """Verify every hash recorded in the pre-registration against disk.

    Returns ``{"ok": bool, "preregistration": path, "checks": [...],
    "mismatches": [...]}``. ``ok`` is True only when at least one hash
    row was found and every row matches the file on disk. This is the
    rc3 drift guard: AGENTS.md evolved after the rc1 pre-registration
    and its recorded hash went stale unnoticed until the rc2 pilot
    re-checked it, so verification is now one command
    (``python3 -m whole.benchmark_pilot verify-preregistration``)
    and a test (``tests/test_benchmark_prereg.py``).
    """
    repo_root = os.path.abspath(repo_root or _REPO_ROOT)
    prereg = find_preregistration(repo_root, preregistration_path)
    checks = check_preregistration_hashes(prereg, repo_root)
    mismatches = [c for c in checks if c["status"] != "match"]
    return {
        "banner": PILOT_BANNER,
        "ok": bool(checks) and not mismatches,
        "preregistration": prereg,
        "rows_checked": len(checks),
        "checks": checks,
        "mismatches": mismatches,
    }


# --------------------------------------------------------------------------
# Intervention counting (PROTOCOL.md section 4.3-4.4)
# --------------------------------------------------------------------------

def count_interventions(events):
    """Count human interventions vs automated repair rounds from a log.

    ``events`` is a list of dicts with a ``type`` (see
    HUMAN_INTERVENTION_TYPES / AUTOMATED_FEEDBACK_TYPES) and an optional
    ``note``. Unknown types raise ValueError: silently guessing whether
    an event was human help would corrupt the count the claim depends
    on. Returns counts, per-type breakdown, notes, and whether the run
    crosses the >4 human-assisted threshold.
    """
    by_type = {}
    notes = []
    interventions = 0
    repair_rounds = 0
    for event in events or []:
        if not isinstance(event, dict) or "type" not in event:
            raise ValueError(
                f"intervention log event must be a dict with 'type': "
                f"{event!r}")
        etype = event["type"]
        if etype in HUMAN_INTERVENTION_TYPES:
            interventions += 1
        elif etype in AUTOMATED_FEEDBACK_TYPES:
            repair_rounds += 1
        else:
            raise ValueError(
                f"unknown intervention-log event type {etype!r}; "
                f"human types: {sorted(HUMAN_INTERVENTION_TYPES)}, "
                f"automated types: {sorted(AUTOMATED_FEEDBACK_TYPES)}")
        by_type[etype] = by_type.get(etype, 0) + 1
        if event.get("note"):
            notes.append(f"{etype}: {event['note']}")
    return {
        "interventions": interventions,
        "repair_rounds": repair_rounds,
        "human_assisted": interventions > HUMAN_ASSISTED_THRESHOLD,
        "by_type": dict(sorted(by_type.items())),
        "notes": notes,
    }


# --------------------------------------------------------------------------
# Submission ingestion + automated scoring
# --------------------------------------------------------------------------

def _artifact_sha256(path):
    """Hash a file, or a directory tree (sorted relpaths + contents)."""
    if os.path.isfile(path):
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    if os.path.isdir(path):
        digest = hashlib.sha256()
        for dirpath, dirnames, filenames in os.walk(path):
            dirnames[:] = sorted(dirnames)
            for fname in sorted(filenames):
                full = os.path.join(dirpath, fname)
                rel = os.path.relpath(full, path)
                with open(full, "rb") as f:
                    data = f.read()
                digest.update(rel.encode("utf-8") + b"\x00")
                digest.update(str(len(data)).encode("ascii") + b"\x00")
                digest.update(data + b"\x00")
        return digest.hexdigest()
    raise FileNotFoundError(f"artifact not found: {path}")


def ingest_submission(path, brief_id, stand_in_source, label,
                      intervention_log=None, kind="auto",
                      briefs_dir=mb.DEFAULT_BRIEFS_DIR):
    """Ingest one pilot stand-in submission and score automated parts.

    ``stand_in_source`` must name where the stand-in came from; pilot
    submissions are never headline-eligible and never carry an arm or a
    real model id, so a pilot artifact cannot be mistaken for (or
    relabelled as) a model run. The automated score comes from
    ``whole.model_benchmark.score_submission`` with the intervention
    count from the log, so the interventions dimension is scored, not
    assumed.
    """
    if stand_in_source not in STAND_IN_SOURCES:
        raise ValueError(
            f"stand_in_source must be one of {STAND_IN_SOURCES}, got "
            f"{stand_in_source!r}. Pilot ingestion is for stand-ins "
            f"only; real model runs go through PROTOCOL.md section 5 "
            f"run records, not this module.")
    if not os.path.exists(path):
        raise FileNotFoundError(f"artifact not found: {path}")
    brief = mb.get_brief(brief_id, briefs_dir)
    counts = count_interventions(intervention_log or [])
    artifact_hash = _artifact_sha256(path)
    metadata = {
        "arm": None,
        "model_id": f"pilot-stand-in:{stand_in_source}",
        "brief_id": brief_id,
        "brief_sha256": brief["brief_sha256"],
        "interventions": counts["interventions"],
        "intervention_notes": counts["notes"],
        "repair_rounds": counts["repair_rounds"],
        "artifact_path": path,
    }
    score = mb.score_submission(path, kind=kind, brief=brief,
                                metadata=metadata, briefs_dir=briefs_dir)
    return {
        "banner": PILOT_BANNER,
        "headline_eligible": False,
        "submission_id": f"pilot-{artifact_hash[:12]}",
        "label": label,
        "stand_in_source": stand_in_source,
        "kind": score["kind"],
        "brief_id": brief_id,
        "brief_sha256": brief["brief_sha256"],
        "artifact_path": path,
        "artifact_sha256": artifact_hash,
        "interventions": counts,
        "score": score,
    }


# --------------------------------------------------------------------------
# Blind-review packet (anonymised, deterministically shuffled)
# --------------------------------------------------------------------------

def build_blind_packet(submissions, seed="whole-rc2-pilot-v1"):
    """Shuffle submissions deterministically and assign blind codes.

    Returns ``{"reviewer_packet": ..., "coordinator_key": ...}``. The
    reviewer packet contains ONLY blind code, brief id, review order
    and the public journey table -- no arm, model, stand-in source,
    artifact path/name, submission id or automated score. The mapping
    back to submissions lives solely in the coordinator key, which must
    never be given to reviewers (see benchmark/REVIEWER-INSTRUCTIONS.md).
    Same seed + same submissions -> same packet, every time.
    """
    ordered = sorted(submissions, key=lambda s: s["submission_id"])
    rng = random.Random(seed)
    shuffled = list(ordered)
    rng.shuffle(shuffled)
    entries = []
    key = []
    for index, submission in enumerate(shuffled, start=1):
        code = f"P-{index:03d}"
        entries.append({
            "blind_code": code,
            "brief_id": submission["brief_id"],
            "review_order": index,
            "journeys": JOURNEYS_BY_BRIEF.get(submission["brief_id"], []),
            "sheet_fields": {
                "overall_journey": "0-10, half-points allowed",
                "overall_design": "0-10, half-points allowed",
                "journey_scores": "J1..J6, 0-10 each",
                "branch_scores": list(BRANCH_KEYS),
                "design_scores": list(DESIGN_KEYS),
                "trust": "yes | not_yet | no",
                "blindness_guess": {
                    "builder": "small_model | frontier_model | "
                               "human_team | no_idea",
                    "toolchain": "whole | conventional | no_idea",
                },
            },
        })
        key.append({
            "blind_code": code,
            "submission_id": submission["submission_id"],
            "label": submission["label"],
            "stand_in_source": submission["stand_in_source"],
            "brief_id": submission["brief_id"],
        })
    packet_id = hashlib.sha256(
        (str(seed) + "|" + "|".join(
            e["blind_code"] + ":" + e["brief_id"] for e in entries)
         ).encode("utf-8")).hexdigest()[:12]
    return {
        "reviewer_packet": {
            "banner": PILOT_BANNER,
            "packet_id": f"pilot-packet-{packet_id}",
            "seed": seed,
            "instructions": "benchmark/REVIEWER-INSTRUCTIONS.md",
            "entries": entries,
        },
        "coordinator_key": key,
    }


def render_blind_packet_md(reviewer_packet):
    """Reviewer-facing packet. Must never contain the coordinator key."""
    lines = [
        "# Blind-review packet",
        "",
        f"> **{PILOT_BANNER}**",
        "",
        f"Packet: `{reviewer_packet['packet_id']}` · "
        f"Instructions: `{reviewer_packet['instructions']}`",
        "",
        "Review in the order below. You are not told who or what built "
        "each product, and that is deliberate. Score what you actually "
        "experience on the running product, including empty, error and "
        "offline branches.",
        "",
        "| Review order | Blind code | Brief |",
        "|---:|---|---|",
    ]
    for entry in reviewer_packet["entries"]:
        lines.append(f"| {entry['review_order']} | "
                     f"`{entry['blind_code']}` | {entry['brief_id']} |")
    for entry in reviewer_packet["entries"]:
        lines += ["", f"## {entry['blind_code']} — brief "
                      f"{entry['brief_id']}", ""]
        lines += [f"- {journey}" for journey in entry["journeys"]]
        lines += [
            "",
            "Submit one scoring sheet (JSON, schema in "
            "`benchmark/REVIEWER-INSTRUCTIONS.md`) with this blind code, "
            "journey scores J1-J6, branch scores, design scores, "
            "overall journey + overall design (0-10, half-points "
            "allowed), trust verdict and your blindness guess.",
        ]
    lines += ["", f"> **{PILOT_BANNER}**", ""]
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Reviewer sheet ingestion + aggregation
# --------------------------------------------------------------------------

def _is_half_point_score(value):
    return (isinstance(value, (int, float))
            and not isinstance(value, bool)
            and 0 <= value <= 10
            and abs(value * 2 - round(value * 2)) < 1e-9)


def validate_reviewer_sheet(sheet, reviewer_packet=None):
    """Problems with one reviewer sheet; [] means ingestible."""
    problems = []
    if not isinstance(sheet, dict):
        return ["reviewer sheet is not a JSON object"]
    for leaked in ("arm", "model_id", "stand_in_source",
                   "artifact_path", "submission_id"):
        if leaked in sheet:
            problems.append(
                f"sheet carries {leaked!r}: blindness breach, reviewers "
                f"must only ever see the blind code")
    code = sheet.get("blind_code")
    if not code:
        problems.append("missing blind_code")
    if not sheet.get("reviewer_id"):
        problems.append("missing reviewer_id")
    for field in ("overall_journey", "overall_design"):
        if not _is_half_point_score(sheet.get(field)):
            problems.append(
                f"{field} must be a 0-10 score in half-points, got "
                f"{sheet.get(field)!r}")
    journeys = sheet.get("journey_scores") or {}
    if not isinstance(journeys, dict) or not journeys:
        problems.append("journey_scores must be a non-empty object "
                        "(J1..J6)")
    else:
        for key, value in journeys.items():
            if not _is_half_point_score(value):
                problems.append(
                    f"journey_scores[{key!r}] must be 0-10 in "
                    f"half-points, got {value!r}")
    for group, keys in (("branch_scores", BRANCH_KEYS),
                        ("design_scores", DESIGN_KEYS)):
        scores = sheet.get(group) or {}
        if not isinstance(scores, dict):
            problems.append(f"{group} must be an object")
            continue
        for key in keys:
            if key in scores and not _is_half_point_score(scores[key]):
                problems.append(
                    f"{group}[{key!r}] must be 0-10 in half-points, "
                    f"got {scores[key]!r}")
        for key in scores:
            if key not in keys:
                problems.append(f"{group} has unknown key {key!r}")
    if sheet.get("trust") not in (None, "yes", "not_yet", "no"):
        problems.append(f"trust must be yes|not_yet|no, got "
                        f"{sheet.get('trust')!r}")
    if reviewer_packet is not None and code:
        entries = {e["blind_code"]: e
                   for e in reviewer_packet["entries"]}
        entry = entries.get(code)
        if entry is None:
            problems.append(
                f"blind_code {code!r} is not in packet "
                f"{reviewer_packet['packet_id']}")
        elif sheet.get("brief_id") not in (None, entry["brief_id"]):
            problems.append(
                f"brief_id {sheet.get('brief_id')!r} does not match "
                f"packet brief {entry['brief_id']!r} for {code}")
    return problems


def ingest_reviewer_sheets(sheets, reviewer_packet=None):
    """Validate a batch of sheets; duplicates are flagged, not merged."""
    accepted, rejected, seen = [], [], set()
    for sheet in sheets:
        problems = validate_reviewer_sheet(sheet, reviewer_packet)
        identity = (sheet.get("blind_code"), sheet.get("reviewer_id")) \
            if isinstance(sheet, dict) else (None, None)
        if identity in seen:
            problems.append(
                f"duplicate sheet for blind_code={identity[0]!r} "
                f"reviewer_id={identity[1]!r}")
        seen.add(identity)
        if problems:
            rejected.append({"sheet": sheet, "problems": problems})
        else:
            accepted.append(sheet)
    return {"banner": PILOT_BANNER, "accepted": accepted,
            "rejected": rejected}


def _median(values):
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2


def _pearson(xs, ys):
    if len(xs) < 3:
        return None
    mean_x = sum(xs) / len(xs)
    mean_y = sum(ys) / len(ys)
    num = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys))
    den = math.sqrt(sum((x - mean_x) ** 2 for x in xs)
                    * sum((y - mean_y) ** 2 for y in ys))
    if den == 0:
        return None
    return round(num / den, 4)


def aggregate_reviewer_sheets(sheets, reviewer_packet=None):
    """Aggregate accepted sheets per blind code (scoring-sheets rules).

    Final score per code = mean of two reviewers, or median of three
    when a third reviewer was triggered by a >2-point gap. Codes with a
    >2 gap and only two sheets are flagged ``needs_third_reviewer``
    and their final is provisional. Inter-rater agreement is reported
    as mean absolute gap + Pearson correlation across codes with at
    least two reviewers. Blindness guesses are counted only: in the
    pilot there is no arm to guess correctly, so no leak rate exists.
    """
    by_code = {}
    for sheet in sheets:
        by_code.setdefault(sheet["blind_code"], []).append(sheet)
    brief_by_code = {}
    if reviewer_packet is not None:
        brief_by_code = {e["blind_code"]: e["brief_id"]
                         for e in reviewer_packet["entries"]}
    per_code = {}
    journey_gaps, design_gaps = [], []
    journey_pairs, design_pairs = [], []
    guess_counts = {"builder": {}, "toolchain": {}}
    for code in sorted(by_code):
        rows = sorted(by_code[code], key=lambda s: s["reviewer_id"])
        journeys = [r["overall_journey"] for r in rows]
        designs = [r["overall_design"] for r in rows]
        journey_gap = (max(journeys) - min(journeys)) if len(rows) > 1 \
            else None
        design_gap = (max(designs) - min(designs)) if len(rows) > 1 \
            else None
        needs_third = len(rows) == 2 and (
            journey_gap > THIRD_REVIEWER_GAP
            or design_gap > THIRD_REVIEWER_GAP)
        if len(rows) >= 3:
            final_journey = _median(journeys)
            final_design = _median(designs)
            rule = "median of three (third reviewer)"
        elif len(rows) == 2:
            final_journey = sum(journeys) / 2
            final_design = sum(designs) / 2
            rule = "mean of two" + (" (provisional: gap > 2, third "
                                    "reviewer required)"
                                    if needs_third else "")
        else:
            final_journey, final_design = journeys[0], designs[0]
            rule = "single reviewer (provisional)"
        if len(rows) >= 2:
            journey_gaps.append(abs(journeys[0] - journeys[1]))
            design_gaps.append(abs(designs[0] - designs[1]))
            journey_pairs.append((journeys[0], journeys[1]))
            design_pairs.append((designs[0], designs[1]))
        for row in rows:
            guess = row.get("blindness_guess") or {}
            for axis in ("builder", "toolchain"):
                value = guess.get(axis, "no_idea")
                guess_counts[axis][value] = \
                    guess_counts[axis].get(value, 0) + 1
        per_code[code] = {
            "brief_id": brief_by_code.get(code),
            "reviewers": [r["reviewer_id"] for r in rows],
            "overall_journey_scores": journeys,
            "overall_design_scores": designs,
            "journey_gap": journey_gap,
            "design_gap": design_gap,
            "needs_third_reviewer": needs_third,
            "final_journey": round(final_journey, 3),
            "final_design": round(final_design, 3),
            "aggregation_rule": rule,
            "trust": [r.get("trust") for r in rows],
        }
    by_brief = {}
    for code, row in per_code.items():
        if row["brief_id"]:
            bucket = by_brief.setdefault(row["brief_id"], [])
            bucket.append(row)
    brief_means = {
        brief: {
            "codes": len(rows),
            "mean_final_journey": round(
                sum(r["final_journey"] for r in rows) / len(rows), 3),
            "mean_final_design": round(
                sum(r["final_design"] for r in rows) / len(rows), 3),
        } for brief, rows in sorted(by_brief.items())
    }
    return {
        "banner": PILOT_BANNER,
        "headline_eligible": False,
        "per_blind_code": per_code,
        "by_brief": brief_means,
        "inter_rater": {
            "codes_with_two_plus_reviewers": len(journey_gaps),
            "mean_abs_gap_journey": round(
                sum(journey_gaps) / len(journey_gaps), 3)
            if journey_gaps else None,
            "mean_abs_gap_design": round(
                sum(design_gaps) / len(design_gaps), 3)
            if design_gaps else None,
            "correlation_journey": _pearson(
                [p[0] for p in journey_pairs],
                [p[1] for p in journey_pairs]),
            "correlation_design": _pearson(
                [p[0] for p in design_pairs],
                [p[1] for p in design_pairs]),
        },
        "blindness_guess_counts": guess_counts,
        "blindness_leak_rate": None,
        "blindness_note": "Pilot: no arms exist, so guesses cannot be "
                          "scored correct/incorrect and no leak rate "
                          "is reported. A real round reports guess "
                          "accuracy vs chance after unblinding.",
    }


# --------------------------------------------------------------------------
# Scripted reviewer stand-ins (synthetic; NOT human judgement)
# --------------------------------------------------------------------------

def _half_point(value):
    return max(0.0, min(10.0, round(value * 2) / 2))


def scripted_reviewer_sheets(submissions, built_packet):
    """Deterministic synthetic sheets to exercise ingestion/aggregation.

    Scores are derived mechanically from each submission's automated
    completeness/design fractions with fixed per-reviewer offsets. They
    exist only so the sheet pipeline runs end to end in the pilot; they
    are not human review and must never be quoted as design/journey
    quality. One code deliberately gets a >2-point journey gap so the
    third-reviewer path (median of three) is exercised too.
    """
    by_id = {s["submission_id"]: s for s in submissions}
    sheets = []
    entries = built_packet["reviewer_packet"]["entries"]
    for position, key in enumerate(built_packet["coordinator_key"]):
        submission = by_id[key["submission_id"]]
        dims = submission["score"]["dimensions"]
        base_journey = dims["completeness"]["fraction"] * 10
        base_design = dims["design_decisions"]["fraction"] * 10
        for reviewer, offset in (("scripted-reviewer-1", 0.0),
                                 ("scripted-reviewer-2", -0.5)):
            journey = _half_point(base_journey + offset)
            if position == 0 and reviewer == "scripted-reviewer-2":
                # Deliberate disagreement: exercises third-reviewer rule.
                journey = _half_point(journey - 3.0)
            design = _half_point(base_design + offset)
            sheets.append(_scripted_sheet(
                key["blind_code"], key["brief_id"], reviewer,
                journey, design))
        if position == 0:
            sheets.append(_scripted_sheet(
                key["blind_code"], key["brief_id"],
                "scripted-reviewer-3",
                _half_point(base_journey - 0.5),
                _half_point(base_design - 0.5)))
    assert len(entries) == len(built_packet["coordinator_key"])
    return sheets


def _scripted_sheet(blind_code, brief_id, reviewer_id, journey, design):
    return {
        "blind_code": blind_code,
        "brief_id": brief_id,
        "reviewer_id": reviewer_id,
        "product_ran": "scripted-stand-in (no product was walked)",
        "minutes": None,
        "journey_scores": {f"J{i}": _half_point(journey)
                           for i in range(1, 7)},
        "branch_scores": {key: _half_point(journey)
                          for key in BRANCH_KEYS},
        "design_scores": {key: _half_point(design)
                          for key in DESIGN_KEYS},
        "overall_journey": journey,
        "overall_design": design,
        "trust": "not_yet",
        "blindness_guess": {"builder": "no_idea",
                            "toolchain": "no_idea"},
        "defect_log": [],
        "notes": "Scripted pilot stand-in sheet: synthetic scores, "
                 "not human judgement.",
    }


# --------------------------------------------------------------------------
# End-to-end pilot run
# --------------------------------------------------------------------------

# Repair rounds recorded in benchmark/AUTHORING-TRIAL.md for the three
# authoring-trial agents (briefs 01/02/03). Automated checker/simulator
# feedback, not human interventions; no human help is recorded there.
_AUTHORING_TRIAL_REPAIR_ROUNDS = {
    "01-booking-deposit": 3,
    "02-inventory-sales": 0,
    "03-school-fees-attendance": 9,
}


def pilot_submissions(repo_root=None):
    """Ingest the repo stand-ins: authoring trial + repair loop + broken."""
    repo_root = os.path.abspath(repo_root or _REPO_ROOT)
    submissions = []
    for brief_id, rounds in sorted(
            _AUTHORING_TRIAL_REPAIR_ROUNDS.items()):
        submissions.append(ingest_submission(
            os.path.join(repo_root, "benchmark", "authoring",
                         f"{brief_id}.whole"),
            brief_id=brief_id,
            stand_in_source="authoring_trial",
            label=f"authoring-trial artifact, brief {brief_id}",
            intervention_log=[{"type": "repair_round"}] * rounds,
        ))
    # Scripted repair loop: repair the brief-01 skeleton from
    # repair_loop.trial_cases() and ingest the repaired source.
    from .repair_loop import repair, trial_cases
    case = trial_cases()[0]
    result = repair(case["source"])
    with tempfile.TemporaryDirectory(prefix="whole-pilot-") as tmp:
        repaired_path = os.path.join(tmp, "repaired-skeleton.whole")
        with open(repaired_path, "w", encoding="utf-8") as f:
            f.write(result["source"])
        submissions.append(ingest_submission(
            repaired_path,
            brief_id="01-booking-deposit",
            stand_in_source="repair_loop",
            label="scripted repair-loop output (brief-01 skeleton, "
                  f"{result['initial_errors']} initial errors -> "
                  f"{result['final_errors']})",
            intervention_log=[{"type": "checker_feedback"}]
            * len(result["rounds"]),
        ))
    # Hand-authored fragment: proves the pipeline scores a broken
    # submission low instead of dropping it (PROTOCOL.md section 2:
    # failed runs are reported, never deleted).
    submissions.append(ingest_submission(
        os.path.join(repo_root, "examples", "broken.whole"),
        brief_id="01-booking-deposit",
        stand_in_source="example",
        label="examples/broken.whole fragment (discrimination check)",
        intervention_log=[],
    ))
    return submissions


def run_pilot(repo_root=None, preregistration_path=None,
              seed="whole-rc2-pilot-v1"):
    """Run the whole dry pipeline and return every stage's output."""
    repo_root = os.path.abspath(repo_root or _REPO_ROOT)
    prereg = find_preregistration(repo_root, preregistration_path)
    freeze = compute_freeze_hash(
        freeze_file_list(repo_root, prereg))
    prereg_checks = check_preregistration_hashes(prereg, repo_root)
    submissions = pilot_submissions(repo_root)
    built = build_blind_packet(submissions, seed=seed)
    sheets = scripted_reviewer_sheets(submissions, built)
    ingested = ingest_reviewer_sheets(sheets, built["reviewer_packet"])
    aggregation = aggregate_reviewer_sheets(
        ingested["accepted"], built["reviewer_packet"])
    # Synthetic intervention-counting demo (not a run): automated
    # feedback must not count as human help; >4 human events must flag
    # human-assisted.
    intervention_demo = {
        "synthetic_log": [
            {"type": "checker_feedback"},
            {"type": "simulator_feedback"},
            {"type": "hint", "note": "synthetic demo hint"},
            {"type": "clarifying_answer",
             "note": "synthetic demo answer"},
            {"type": "test_output"},
        ],
        "human_assisted_log": [{"type": "hint"}] * 5,
    }
    intervention_demo["counted"] = count_interventions(
        intervention_demo["synthetic_log"])
    intervention_demo["human_assisted_counted"] = count_interventions(
        intervention_demo["human_assisted_log"])
    return {
        "banner": PILOT_BANNER,
        "headline_eligible": False,
        "generated_at": datetime.now(timezone.utc).isoformat(
            timespec="seconds"),
        "seed": seed,
        "freeze": freeze,
        "preregistration_checks": prereg_checks,
        "submissions": submissions,
        "blind_packet": built,
        "reviewer_sheets_ingested": {
            "accepted": len(ingested["accepted"]),
            "rejected": ingested["rejected"],
        },
        "aggregation": aggregation,
        "intervention_demo": intervention_demo,
    }


def _pts(score, dimension):
    value = score["dimensions"][dimension]["points"]
    return "—" if value is None else f"{value:.1f}"


def render_pilot_md(pilot):
    """Render PILOT-RC2.md. Coordinator key is deliberately NOT included."""
    freeze = pilot["freeze"]
    lines = [
        "# Whole benchmark pilot (rc2) — dry scoring-pipeline shake-out",
        "",
        f"> **{PILOT_BANNER}**",
        "",
        f"Generated: {pilot['generated_at']} (UTC) by "
        f"`python3 -m whole.benchmark_pilot run`. Packet seed: "
        f"`{pilot['seed']}`.",
        "",
        "This pilot shakes out the scoring pipeline end to end using "
        "stand-ins already in the repo (authoring-trial artifacts, the "
        "scripted repair loop, a hand-authored fragment, scripted "
        "reviewer sheets). It is the free/honest precursor the decision "
        "pack recommends before any paid round: it proves ingestion, "
        "automated scoring, blind packet construction, reviewer-sheet "
        "aggregation, intervention counting and the freeze hash work. "
        "It proves nothing about any model.",
        "",
        "## 1. Freeze snapshot (pre-registration inputs)",
        "",
        f"> **{PILOT_BANNER}**",
        "",
        "Combined SHA-256 over protocol + rubric + briefs (text and "
        "hidden checklists) + AGENTS.md + reviewer instructions + "
        "run-record example + scoring harness + this pilot module + "
        "pre-registration (+ scoring sheets when beside it), "
        "computed as: "
        f"{freeze['algorithm']}. Any edit to any listed file changes "
        "this hash (tested: `tests/test_rc2_benchmark_pilot.py`).",
        "",
        f"**Combined freeze hash: `{freeze['combined_sha256']}`**",
        "",
        "| File | Bytes | SHA-256 |",
        "|---|---:|---|",
    ]
    for entry in freeze["files"]:
        lines.append(f"| `{entry['label']}` | {entry['bytes']} | "
                     f"`{entry['sha256']}` |")
    lines += [
        "",
        "Honest status: this is a pilot snapshot, **not** the official "
        "freeze. The pre-registration itself is still marked DRAFT "
        "with TBD model/budget/reviewer slots and no Daniel sign-off; "
        "the official freeze happens only after those decisions, with "
        "hashes re-verified and a freeze timestamp (pre-registration "
        "section 7).",
        "",
        "### Hashes recorded inside the pre-registration, re-checked",
        "",
        "| Recorded path | Status |",
        "|---|---|",
    ]
    for check in pilot["preregistration_checks"]:
        lines.append(f"| `{check['recorded_path']}` | "
                     f"{check['status']} |")
    mismatches = [c for c in pilot["preregistration_checks"]
                  if c["status"] != "match"]
    if mismatches:
        lines += [
            "",
            "**Action before any real freeze:** "
            + ", ".join(f"`{c['recorded_path']}` ({c['status']})"
                        for c in mismatches)
            + " no longer matches the hash recorded in the "
              "pre-registration. Per its own rule, the "
              "pre-registration must be re-issued/re-verified before "
              "runs; do not freeze on stale hashes.",
        ]
    else:
        lines += ["", "All recorded hashes still match the files on "
                      "disk."]
    lines += [
        "",
        "## 2. Stand-in submissions ingested + automated scoring",
        "",
        f"> **{PILOT_BANNER}**",
        "",
        "Automated rubric only (`whole.model_benchmark`, weights in "
        "`benchmark/RUBRIC.md`). Interventions come from each "
        "stand-in's log (automated repair rounds are not human "
        "interventions). No arm, no model id: pilot submissions are "
        "structurally incapable of entering a headline mean.",
        "",
        "| Stand-in | Brief | Total /100 | Completeness /30 | "
        "Defects /25 | Design /10 | Interventions /10 | Checklist | "
        "Checker err/warn | Simulator | Human interventions | "
        "Repair rounds |",
        "|---|---|---:|---:|---:|---:|---:|---|---|---|---:|---:|",
    ]
    for sub in pilot["submissions"]:
        score = sub["score"]
        checklist = score.get("checklist") or {}
        simulator = score.get("simulator")
        sim_text = ("skipped (checker errors)" if simulator is None
                    else f"{simulator['passed']}/{simulator['total']}")
        lines.append(
            f"| {sub['label']} | {sub['brief_id']} | "
            f"{score['total_score']:.1f} | "
            f"{_pts(score, 'completeness')} | "
            f"{_pts(score, 'defects')} | "
            f"{_pts(score, 'design_decisions')} | "
            f"{_pts(score, 'interventions')} | "
            f"{checklist.get('passed', '—')}/"
            f"{checklist.get('total', '—')} | "
            f"{score.get('checker_errors', '—')}/"
            f"{score.get('checker_warnings', '—')} | {sim_text} | "
            f"{sub['interventions']['interventions']} | "
            f"{sub['interventions']['repair_rounds']} |")
    lines += [
        "",
        "Reading this table: the authoring-trial artifacts were "
        "authored by frontier-class agents given only brief + "
        "`AGENTS.md` (see `benchmark/AUTHORING-TRIAL.md`); the "
        "repair-loop output is a deterministic template agent fixing a "
        "hand-authored skeleton; `broken.whole` is a fragment included "
        "to prove discrimination (a refused fragment scores far below "
        "a complete graph and is reported, not dropped). Two cautions: "
        "(1) totals here include the interventions dimension (10/10 "
        "at zero human help), so they are not directly comparable to "
        "the provisional, interventions-unscored totals in "
        "`AUTHORING-TRIAL.md` / `DRY-RUN-REPORT.md`; (2) the "
        "repair-loop stand-in scoring near the authoring artifacts "
        "is itself evidence for "
        "RUBRIC.md's honest limit — template placeholder prose can "
        "hit checklist signals and pass the simulator without being "
        "a real product (presence is not working), which is exactly "
        "why blind human journey review gates any headline verdict. "
        "None of these "
        "numbers is a model result and no small-vs-frontier comparison "
        "exists in this pilot.",
        "",
        "## 3. Intervention counting",
        "",
        f"> **{PILOT_BANNER}**",
        "",
        "Rule (PROTOCOL.md section 4.3-4.4): checker/simulator/test "
        "feedback counts as repair rounds, never as human "
        "interventions; hints, edits, restarts, clarifying answers and "
        "try-again prompts count as interventions (each costs rubric "
        "points); more than 4 = human-assisted, listed but excluded "
        "from any headline mean. Unknown log event types are rejected "
        "rather than guessed.",
        "",
        "Synthetic counting demo (not a run): log "
        + ", ".join(e["type"]
                    for e in pilot["intervention_demo"]["synthetic_log"])
        + f" -> {pilot['intervention_demo']['counted']['interventions']}"
          f" intervention(s), "
          f"{pilot['intervention_demo']['counted']['repair_rounds']} "
          f"repair round(s), human-assisted: "
          f"{pilot['intervention_demo']['counted']['human_assisted']}. "
          f"A synthetic log of 5 hints -> human-assisted: "
          f"{pilot['intervention_demo']['human_assisted_counted']['human_assisted']}.",
        "",
        "## 4. Blind-review packet (reviewer view)",
        "",
        f"> **{PILOT_BANNER}**",
        "",
        "Anonymised and shuffled deterministically from the packet "
        "seed: same seed + same submissions always produce this order "
        "and these codes. The reviewer packet contains only blind "
        "code, brief and the public journey table — no arm, model, "
        "stand-in source, artifact path or automated score. The "
        "coordinator key mapping codes back to submissions is "
        "deliberately **not** printed in this report and must never "
        "reach reviewers.",
        "",
    ]
    packet = pilot["blind_packet"]["reviewer_packet"]
    lines += ["| Review order | Blind code | Brief |",
              "|---:|---|---|"]
    for entry in packet["entries"]:
        lines.append(f"| {entry['review_order']} | "
                     f"`{entry['blind_code']}` | {entry['brief_id']} |")
    lines += [
        "",
        f"Packet id: `{packet['packet_id']}`. Full reviewer packet "
        "rendering: `whole.benchmark_pilot.render_blind_packet_md`. "
        "Reviewer instructions: `benchmark/REVIEWER-INSTRUCTIONS.md`.",
        "",
        "## 5. Reviewer-sheet ingestion + aggregation (scripted sheets)",
        "",
        f"> **{PILOT_BANNER}**",
        "",
        f"Scripted reviewer stand-ins submitted "
        f"{pilot['reviewer_sheets_ingested']['accepted']} sheet(s); "
        f"{len(pilot['reviewer_sheets_ingested']['rejected'])} "
        "rejected. These scores are synthetic (derived mechanically "
        "from automated fractions) purely to exercise ingestion and "
        "aggregation — no human walked any product, so they say "
        "nothing about journey or design quality. One code "
        "deliberately carries a >2-point journey gap to exercise the "
        "third-reviewer rule (final = median of three).",
        "",
        "| Blind code | Brief | Journey scores | Design scores | "
        "Final journey | Final design | Rule |",
        "|---|---|---|---|---:|---:|---|",
    ]
    aggregation = pilot["aggregation"]
    for code, row in aggregation["per_blind_code"].items():
        lines.append(
            f"| `{code}` | {row['brief_id']} | "
            f"{row['overall_journey_scores']} | "
            f"{row['overall_design_scores']} | "
            f"{row['final_journey']} | {row['final_design']} | "
            f"{row['aggregation_rule']} |")
    inter = aggregation["inter_rater"]
    lines += [
        "",
        f"Inter-rater (scripted sheets): codes with 2+ reviewers: "
        f"{inter['codes_with_two_plus_reviewers']}; mean absolute gap "
        f"journey {inter['mean_abs_gap_journey']}, design "
        f"{inter['mean_abs_gap_design']}; correlation journey "
        f"{inter['correlation_journey']}, design "
        f"{inter['correlation_design']}. Blindness guesses: "
        f"{aggregation['blindness_guess_counts']} — "
        f"{aggregation['blindness_note']}",
        "",
        "## 6. What this pilot does and does not establish",
        "",
        f"> **{PILOT_BANNER}**",
        "",
        "Exercised end to end: submission ingestion with artifact "
        "hashing; automated rubric scoring incl. hidden-checklist "
        "coverage, checker/simulator evidence and the interventions "
        "dimension; deterministic anonymised blind packet; reviewer "
        "sheet validation (ranges, half-points, packet membership, "
        "blindness-breach fields, duplicates); aggregation (mean of "
        "two, median of three after a >2 gap, inter-rater gaps/"
        "correlation, guess counting); intervention vs repair-round "
        "counting incl. the human-assisted threshold; freeze hash + "
        "tamper sensitivity; pre-registration recorded-hash re-check.",
        "",
        "Not established, still required for any headline claim: "
        "Daniel's five decisions (pairing, spend, reviewers, "
        "publishable-vs-internal, token cap); official freeze with "
        "sign-off; toolchain appendices and (for publishable) sealed "
        "brief variants hashed and withheld; named small/frontier "
        "models; 36 real runs under PROTOCOL.md budgets with run "
        "records and transcripts; two blind human reviewers walking "
        "running products; unblinding only after all sheets are in. "
        "Automated scores remain evidence, not the verdict "
        "(RUBRIC.md honest limits).",
        "",
        "## Reproduce",
        "",
        "```bash",
        "cd whole-lang",
        "python3 -m whole.benchmark_pilot run --out benchmark/PILOT-RC2.md",
        "python3 -m whole.benchmark_pilot freeze-hash",
        "python3 -m unittest tests.test_rc2_benchmark_pilot -v",
        "```",
        "",
        f"> **{PILOT_BANNER}**",
        "",
    ]
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="whole.benchmark_pilot",
        description="Dry benchmark pilot: stand-ins only, no model "
                    "calls, nothing spent. " + PILOT_BANNER)
    sub = ap.add_subparsers(dest="command", required=True)
    p_run = sub.add_parser("run", help="run the pilot, write the report")
    p_run.add_argument("--out", default=os.path.join(
        _REPO_ROOT, "benchmark", "PILOT-RC2.md"))
    p_run.add_argument("--seed", default="whole-rc2-pilot-v1")
    p_run.add_argument("--preregistration", default=None,
                       help="path to BENCHMARK-PREREGISTRATION.md")
    p_freeze = sub.add_parser(
        "freeze-hash", help="print the freeze snapshot hash as JSON")
    p_freeze.add_argument("--preregistration", default=None)
    p_verify = sub.add_parser(
        "verify-preregistration",
        help="check every SHA-256 recorded in the pre-registration "
             "against the files on disk; exit 1 on any drift")
    p_verify.add_argument("--preregistration", default=None)
    args = ap.parse_args(argv)
    try:
        if args.command == "verify-preregistration":
            result = verify_preregistration(
                preregistration_path=args.preregistration)
            print(json.dumps(result, indent=2, ensure_ascii=False))
            if result["ok"]:
                print(f"OK: all {result['rows_checked']} recorded "
                      f"hashes match the files on disk.")
                return 0
            print("DRIFT: recorded hashes do not match disk for: "
                  + ", ".join(c["recorded_path"]
                              for c in result["mismatches"])
                  + ". Re-issue the pre-registration before any "
                    "freeze or run.", file=sys.stderr)
            return 1
        if args.command == "freeze-hash":
            freeze = compute_freeze_hash(freeze_file_list(
                preregistration_path=args.preregistration))
            print(json.dumps(freeze, indent=2, ensure_ascii=False))
            return 0
        pilot = run_pilot(preregistration_path=args.preregistration,
                          seed=args.seed)
        directory = os.path.dirname(os.path.abspath(args.out))
        os.makedirs(directory, exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(render_pilot_md(pilot))
        print(PILOT_BANNER)
        print(f"freeze hash: {pilot['freeze']['combined_sha256']}")
        for sub_ in pilot["submissions"]:
            print(f"{sub_['label']}: total "
                  f"{sub_['score']['total_score']:.1f}/100 "
                  f"(stand-in, not a model result)")
        print(f"blind packet: "
              f"{pilot['blind_packet']['reviewer_packet']['packet_id']} "
              f"({len(pilot['blind_packet']['reviewer_packet']['entries'])}"
              f" entries, coordinator key withheld)")
        print(f"reviewer sheets accepted: "
              f"{pilot['reviewer_sheets_ingested']['accepted']}, "
              f"rejected: "
              f"{len(pilot['reviewer_sheets_ingested']['rejected'])} "
              f"(scripted stand-ins)")
        print(f"wrote {args.out}")
        return 0
    except (FileNotFoundError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
