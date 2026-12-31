"""LvnChess real-product proof (Whole v0.6 lane 3).

examples/lvnchess.whole is a fresh graph for chess club / tournament
operations, authored only as Whole scope. This test pins the full
compiler contract programmatically: check (0 errors, only the three
declared open-unknown warnings), simulate (all pass), web build,
native package, visual anti-slop, and canonical formatting.
"""
import json
import os
import sys
import tempfile
import unittest
from collections import Counter

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole.parser import parse, by_kind
from whole.checker import check, errors
from whole.simulator import simulate
from whole.generator import web_app, manifests
from whole.native import generate_native
from whole.visual import verify_visual
from whole.formatter import format_source, is_formatted

ROOT = os.path.join(os.path.dirname(__file__), "..")
PATH = os.path.join(ROOT, "examples", "lvnchess.whole")
with open(PATH, encoding="utf-8") as _f:
    SOURCE = _f.read()
GRAPH = parse(SOURCE)

EXPECTED_WARNINGS = [
    ("W007", "unknown:RatingSystem"),
    ("W007", "unknown:PaymentProvider"),
    ("W007", "unknown:PairingFormat"),
]


class TestLvnChessGraph(unittest.TestCase):
    def test_shape_is_a_whole_product(self):
        kinds = Counter(n["kind"] for n in GRAPH["nodes"])
        self.assertEqual(len(GRAPH["nodes"]), 77)  # +bracket/prize logic, notification, subscription, clock (v0.8)
        self.assertEqual(kinds["actor"], 7)
        self.assertEqual(kinds["entity"], 10)
        self.assertEqual(kinds["operation"], 23)
        self.assertEqual(kinds["journey"], 6)
        self.assertEqual(kinds["surface"], 4)
        self.assertEqual(kinds["unknown"], 3)
        actors = {a["name"] for a in by_kind(GRAPH, "actor")}
        self.assertEqual(
            actors,
            {"Player", "Coach", "Arbiter", "Parent", "ClubOwner",
             "Admin", "Spectator"})

    def test_every_unknown_has_a_safe_default(self):
        for node in by_kind(GRAPH, "unknown"):
            self.assertTrue(node["fields"].get("question"), node["name"])
            self.assertTrue(node["fields"].get("blocks"), node["name"])
            self.assertTrue(
                node["fields"].get("safe_default"), node["name"])


class TestLvnChessCompilerContract(unittest.TestCase):
    def test_check_zero_errors_only_declared_unknown_warnings(self):
        diags = check(GRAPH)
        self.assertEqual(errors(diags), [])
        self.assertEqual(
            [(d["code"], d["node"]) for d in diags], EXPECTED_WARNINGS,
            "only the three declared open unknowns may warn")

    def test_simulate_all_pass(self):
        results = simulate(GRAPH)
        self.assertEqual(len(results), 116)
        self.assertEqual([r for r in results if not r["passed"]], [])

    def test_web_build_generates_app_and_manifests(self):
        html = web_app(GRAPH)
        self.assertIn("LvnChess", html)
        self.assertGreater(len(html.splitlines()), 500)
        manifest = manifests(GRAPH)
        # Manifests are JSON-serialisable (API + MCP tools per operation).
        json.dumps(manifest)
        text = json.dumps(manifest)
        for op in ("EnterTournament", "PayEntryFee", "RecordResult",
                   "PublishPairings", "PublishRatings"):
            self.assertIn(op, text)

    def test_native_package_builds(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "native")
            result = generate_native(GRAPH, out)
            self.assertGreaterEqual(len(result["files"]), 14)
            for rel in result["files"]:
                self.assertTrue(os.path.isfile(os.path.join(out, rel)), rel)

    def test_visual_passes_with_zero_slop(self):
        result = verify_visual(GRAPH, web_app(GRAPH), use_headless=False)
        self.assertTrue(result["passed"], result["diagnostics"])
        self.assertEqual(result["slop_score"], 0)
        self.assertEqual(result["error_count"], 0)
        self.assertEqual(result["warning_count"], 0)
        self.assertGreaterEqual(
            result["metrics"]["ink_background_contrast"], 4.5)
        self.assertGreaterEqual(
            result["metrics"]["accent_background_contrast"], 4.5)

    def test_fmt_clean_and_idempotent(self):
        self.assertTrue(is_formatted(SOURCE))
        self.assertEqual(format_source(SOURCE), SOURCE)


if __name__ == "__main__":
    unittest.main()
