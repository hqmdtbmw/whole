import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole import model_benchmark as mb

ROOT = os.path.join(os.path.dirname(__file__), "..")
EXAMPLES = os.path.join(ROOT, "examples")
BRIEFS = os.path.join(ROOT, "benchmark", "briefs")


def full_metadata(arm="small_whole", interventions=0):
    return {
        "arm": arm, "model_id": "test-model-1",
        "brief_id": "01-booking-deposit", "brief_sha256": "abc123",
        "started_at": "2027-01-01T09:00:00+01:00", "wall_time_s": 600,
        "tokens_in": 10000, "tokens_out": 5000, "cost_usd": None,
        "interventions": interventions, "intervention_notes": [],
        "repair_rounds": 2, "artifact_path": "product.whole",
    }


class TestBriefs(unittest.TestCase):
    def test_briefs_load_with_hidden_checklists(self):
        briefs = mb.load_briefs(BRIEFS)
        self.assertGreaterEqual(len(briefs), 3)
        ids = [b["id"] for b in briefs]
        self.assertEqual(ids, sorted(ids))
        for brief in briefs:
            self.assertTrue(brief["brief_text"].strip())
            self.assertEqual(len(brief["brief_sha256"]), 64)
            self.assertGreaterEqual(brief["checklist_items"], 15)
            categories = {i["category"]
                          for i in brief["checklist"]["items"]}
            for required in ("journeys", "branches", "invariants",
                             "money_consent", "design"):
                self.assertIn(required, categories, brief["id"])
            # Hidden means hidden: checklist ids never leak into the brief.
            for item in brief["checklist"]["items"]:
                self.assertNotIn(item["id"], brief["brief_text"])

    def test_unseen_school_brief_present(self):
        brief = mb.get_brief("03-school-fees-attendance", BRIEFS)
        self.assertIn("attendance", brief["brief_text"].lower())
        self.assertIn("guardian", brief["brief_text"].lower())

    def test_missing_briefs_dir_raises(self):
        with self.assertRaises(FileNotFoundError):
            mb.load_briefs("/nonexistent-briefs-dir-xyz")


class TestRubricShape(unittest.TestCase):
    def test_weights_sum_100_and_lines_weigh_least(self):
        self.assertEqual(sum(mb.RUBRIC_WEIGHTS.values()), 100)
        self.assertGreater(mb.RUBRIC_WEIGHTS["completeness"],
                           mb.RUBRIC_WEIGHTS["authored_economy"])
        self.assertGreater(mb.RUBRIC_WEIGHTS["defects"],
                           mb.RUBRIC_WEIGHTS["authored_economy"])
        self.assertGreater(mb.RUBRIC_WEIGHTS["interventions"],
                           mb.RUBRIC_WEIGHTS["authored_economy"])
        self.assertEqual(set(mb.ARMS), {
            "small_whole", "frontier_whole",
            "small_conventional", "frontier_conventional"})


class TestWholeScoring(unittest.TestCase):
    def test_clean_example_beats_broken_by_a_lot(self):
        clean = mb.score_whole(
            os.path.join(EXAMPLES, "barbershop.whole"),
            brief="01-booking-deposit", briefs_dir=BRIEFS)
        broken = mb.score_whole(
            os.path.join(EXAMPLES, "broken.whole"),
            brief="01-booking-deposit", briefs_dir=BRIEFS)
        self.assertEqual(clean["checker_errors"], 0)
        self.assertGreater(broken["checker_errors"], 0)
        self.assertGreater(clean["total_score"], broken["total_score"] + 30)
        self.assertGreater(
            clean["dimensions"]["completeness"]["points"],
            broken["dimensions"]["completeness"]["points"])
        self.assertGreater(clean["dimensions"]["defects"]["points"],
                           broken["dimensions"]["defects"]["points"])
        # The fragment is smaller, yet must not win on economy overall.
        self.assertLess(broken["authored_lines"], clean["authored_lines"])
        self.assertLessEqual(
            broken["dimensions"]["authored_economy"]["points"],
            clean["dimensions"]["authored_economy"]["points"])
        self.assertIsNotNone(clean["simulator"])
        self.assertEqual(clean["simulator"]["passed"],
                         clean["simulator"]["total"])
        self.assertIsNone(broken["simulator"])  # refused: not simulated
        json.dumps(clean)
        json.dumps(broken)

    def test_inventory_scores_well_against_its_brief(self):
        result = mb.score_whole(
            os.path.join(EXAMPLES, "inventory.whole"),
            brief="02-inventory-sales", briefs_dir=BRIEFS)
        self.assertEqual(result["checker_errors"], 0)
        self.assertGreater(result["checklist"]["coverage"], 0.8)
        self.assertGreater(result["total_score"], 70)

    def test_parse_error_scores_zero_not_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "garbage.whole")
            with open(path, "w", encoding="utf-8") as f:
                f.write("banana Split {\n}\n")
            result = mb.score_whole(path)
        self.assertEqual(result["dimensions"]["completeness"]["points"], 0)
        self.assertEqual(result["dimensions"]["defects"]["points"], 0)
        self.assertIn("W000", result["checker_codes"])

    def test_interventions_scored_only_with_run_record(self):
        path = os.path.join(EXAMPLES, "barbershop.whole")
        no_record = mb.score_whole(path)
        self.assertTrue(no_record["provisional"])
        self.assertIn("interventions", no_record["unscored_dimensions"])
        clean_run = mb.score_whole(path, metadata=full_metadata())
        self.assertFalse(clean_run["provisional"])
        self.assertEqual(
            clean_run["dimensions"]["interventions"]["points"], 10)
        helped = mb.score_whole(
            path, metadata=full_metadata(interventions=3))
        self.assertEqual(
            helped["dimensions"]["interventions"]["points"], 4)
        self.assertLess(helped["total_score"], clean_run["total_score"])


class TestConventionalScoring(unittest.TestCase):
    def _write_app(self, root, rich=True):
        os.makedirs(root)
        if rich:
            files = {
                "app.py": (
                    "import sqlite3\n"
                    "# login session token role permission auth\n"
                    "# validate required schema; audit activity log\n"
                    "# offline queue sync localstorage; consent revoke privacy\n"
                    "# payment idempotent transaction refund receipt\n"
                    "def sell():\n"
                    "    try:\n"
                    "        return fetch('/api/sell')\n"
                    "    except Exception:\n"
                    "        return 'error state: payment failed, retry'\n"
                    "EMPTY = 'empty state: no results yet'\n"),
                "style.css": (
                    ":root { --ink: #111; --accent: #f5c518; }\n"
                    "body { font-family: sans-serif; color: var(--ink); }\n"
                    "@media (max-width: 600px) { body { margin: 0; } }\n"
                    "/* aria-label contrast focus-visible label */\n"),
                "test_app.py": "def test_sell():\n    assert True\n",
                "README.md": "# App\nUsage: how to run: python3 -m app\n",
            }
        else:
            files = {"app.py": "# TODO placeholder\nprint('coming soon')\n"}
        for name, text in files.items():
            with open(os.path.join(root, name), "w", encoding="utf-8") as f:
                f.write(text)

    def test_rich_conventional_beats_stub(self):
        with tempfile.TemporaryDirectory() as tmp:
            rich_dir, stub_dir = os.path.join(tmp, "rich"), os.path.join(tmp, "stub")
            self._write_app(rich_dir, rich=True)
            self._write_app(stub_dir, rich=False)
            rich = mb.score_conventional(
                rich_dir, brief="02-inventory-sales", briefs_dir=BRIEFS,
                metadata=full_metadata(arm="frontier_conventional"))
            stub = mb.score_conventional(stub_dir)
        self.assertGreater(rich["total_score"], stub["total_score"] + 30)
        for key in ("auth", "validation", "error_handling", "offline",
                    "audit", "tests", "money_idempotency",
                    "consent_privacy"):
            self.assertTrue(rich["presence"][key], key)
        self.assertEqual(rich["test_files"], ["test_app.py"])
        self.assertGreater(rich["authored_lines"], 0)
        self.assertGreater(stub["placeholder_hits"], 0)
        json.dumps(rich)

    def test_python_syntax_error_counts_as_defect(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "bad.py"), "w", encoding="utf-8") as f:
                f.write("def broken(:\n")
            result = mb.score_conventional(tmp)
        self.assertEqual(len(result["python_syntax_errors"]), 1)
        self.assertLess(result["dimensions"]["defects"]["fraction"], 0.5)

    def test_missing_dir_raises(self):
        with self.assertRaises(FileNotFoundError):
            mb.score_conventional("/nonexistent-app-dir-xyz")


class TestRunRecordAndReport(unittest.TestCase):
    def test_validate_run_record(self):
        self.assertEqual(mb.validate_run_record(full_metadata()), [])
        problems = mb.validate_run_record({"arm": "huge_whole"})
        self.assertTrue(any("missing model_id" in p for p in problems))
        self.assertTrue(any("arm" in p for p in problems))
        self.assertTrue(mb.validate_run_record("nope"))

    def test_report_generation_json_and_markdown(self):
        clean = mb.score_whole(
            os.path.join(EXAMPLES, "barbershop.whole"),
            brief="01-booking-deposit", briefs_dir=BRIEFS,
            metadata=full_metadata())
        report = mb.build_report([clean], title="Test report")
        self.assertEqual(report["headline"]["status"], "insufficient_data")
        self.assertIn("small_whole", report["summary_by_arm"])
        md = mb.render_report_md(report)
        self.assertIn("## Rubric", md)
        self.assertIn("barbershop.whole", md)
        self.assertIn("Headline claim", md)
        with tempfile.TemporaryDirectory() as tmp:
            json_path = os.path.join(tmp, "r.json")
            md_path = os.path.join(tmp, "r.md")
            written = mb.write_report(report, json_path, md_path)
            self.assertEqual(written, [json_path, md_path])
            with open(json_path, encoding="utf-8") as f:
                self.assertEqual(json.load(f)["title"], "Test report")

    def test_dry_run_is_labelled_not_model_results(self):
        report = mb.dry_run(briefs_dir=BRIEFS)
        self.assertTrue(report["dry_run"])
        self.assertEqual(report["headline"]["status"],
                         "dry_run_no_model_results")
        self.assertTrue(report["results"])
        md = mb.render_report_md(report)
        self.assertIn("DRY RUN — NOT MODEL RESULTS", md)
        by_name = {os.path.basename(r["submission"]): r
                   for r in report["results"] if r["kind"] == "whole"}
        self.assertGreater(by_name["barbershop.whole"]["total_score"],
                           by_name["broken.whole"]["total_score"])

    def test_cli_briefs_and_score(self):
        self.assertEqual(mb.main(["briefs", "--briefs-dir", BRIEFS]), 0)
        self.assertEqual(mb.main([
            "score", os.path.join(EXAMPLES, "clinic.whole"),
            "--brief", "01-booking-deposit", "--briefs-dir", BRIEFS]), 0)
        self.assertEqual(mb.main(["score", "/nonexistent.whole"]), 2)


if __name__ == "__main__":
    unittest.main()
