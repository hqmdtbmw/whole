"""rc2 benchmark pilot: dry pipeline shake-out with stand-ins only.

PILOT -- NOT HEADLINE RESULTS. These tests prove the pipeline
(ingestion, automated scoring, blind packet, reviewer aggregation,
intervention counting, freeze hash) works and stays honest. No model
is run and no small-vs-frontier claim is tested here.
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole import benchmark_pilot as bp

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


class TestFreezeHash(unittest.TestCase):
    def make_files(self, tmp):
        return [
            ("benchmark/PROTOCOL.md",
             write(os.path.join(tmp, "PROTOCOL.md"), "protocol v1\n")),
            ("benchmark/RUBRIC.md",
             write(os.path.join(tmp, "RUBRIC.md"), "rubric v1\n")),
            ("benchmark/briefs/01.md",
             write(os.path.join(tmp, "01.md"), "brief one\n")),
            ("BENCHMARK-PREREGISTRATION.md (goal files, outside repo)",
             write(os.path.join(tmp, "PREREG.md"), "prereg v1\n")),
        ]

    def test_hash_is_deterministic_and_order_independent(self):
        with tempfile.TemporaryDirectory() as tmp:
            files = self.make_files(tmp)
            first = bp.compute_freeze_hash(files)
            second = bp.compute_freeze_hash(list(reversed(files)))
            self.assertEqual(first["combined_sha256"],
                             second["combined_sha256"])
            self.assertEqual(len(first["combined_sha256"]), 64)
            self.assertIn("PILOT", first["banner"])
            for entry in first["files"]:
                self.assertEqual(len(entry["sha256"]), 64)
                self.assertGreater(entry["bytes"], 0)

    def test_tampering_any_file_changes_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            files = self.make_files(tmp)
            frozen = bp.compute_freeze_hash(files)["combined_sha256"]
            self.assertTrue(bp.verify_freeze_hash(files, frozen))
            for _label, path in files:
                with open(path, encoding="utf-8") as f:
                    original = f.read()
                write(path, original + "tampered\n")
                self.assertNotEqual(
                    bp.compute_freeze_hash(files)["combined_sha256"],
                    frozen, path)
                self.assertFalse(bp.verify_freeze_hash(files, frozen))
                write(path, original)
            self.assertTrue(bp.verify_freeze_hash(files, frozen))

    def test_renaming_a_label_changes_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            files = self.make_files(tmp)
            frozen = bp.compute_freeze_hash(files)["combined_sha256"]
            renamed = [(label + ".bak", path) if i == 0
                       else (label, path)
                       for i, (label, path) in enumerate(files)]
            self.assertNotEqual(
                bp.compute_freeze_hash(renamed)["combined_sha256"],
                frozen)

    def test_moving_bytes_between_files_changes_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = write(os.path.join(tmp, "a.md"), "hello")
            b = write(os.path.join(tmp, "b.md"), "world")
            before = bp.compute_freeze_hash(
                [("a", a), ("b", b)])["combined_sha256"]
            write(a, "helloworld")
            write(b, "")
            after = bp.compute_freeze_hash(
                [("a", a), ("b", b)])["combined_sha256"]
            self.assertNotEqual(before, after)

    def test_real_freeze_file_list_covers_protocol_rubric_briefs_prereg(
            self):
        try:
            files = bp.freeze_file_list(ROOT)
        except FileNotFoundError:
            self.skipTest("pre-registration goal file not present in "
                          "this checkout layout")
        labels = [label for label, _path in files]
        self.assertIn("benchmark/PROTOCOL.md", labels)
        self.assertIn("benchmark/RUBRIC.md", labels)
        for brief in ("01-booking-deposit", "02-inventory-sales",
                      "03-school-fees-attendance"):
            self.assertIn(f"benchmark/briefs/{brief}.md", labels)
            self.assertIn(
                f"benchmark/briefs/{brief}.checklist.json", labels)
        self.assertTrue(any("PREREGISTRATION" in label
                            for label in labels))
        freeze = bp.compute_freeze_hash(files)
        self.assertTrue(bp.verify_freeze_hash(
            files, freeze["combined_sha256"]))

    def test_preregistration_recorded_hash_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            write(os.path.join(tmp, "benchmark", "PROTOCOL.md"),
                  "protocol\n")
            import hashlib
            good = hashlib.sha256(b"protocol\n").hexdigest()
            prereg = write(os.path.join(tmp, "PREREG.md"),
                           "| File | SHA-256 |\n|---|---|\n"
                           f"| `benchmark/PROTOCOL.md` | `{good}` |\n"
                           "| `benchmark/RUBRIC.md` | `"
                           + "0" * 64 + "` |\n")
            checks = bp.check_preregistration_hashes(prereg, tmp)
            by_path = {c["recorded_path"]: c["status"] for c in checks}
            self.assertEqual(by_path["benchmark/PROTOCOL.md"], "match")
            self.assertEqual(by_path["benchmark/RUBRIC.md"], "missing")


class TestInterventionCounting(unittest.TestCase):
    def test_automated_feedback_is_not_an_intervention(self):
        counted = bp.count_interventions([
            {"type": "checker_feedback"},
            {"type": "simulator_feedback"},
            {"type": "test_output"},
            {"type": "repair_round"},
        ])
        self.assertEqual(counted["interventions"], 0)
        self.assertEqual(counted["repair_rounds"], 4)
        self.assertFalse(counted["human_assisted"])

    def test_human_help_counts_and_threshold_flags(self):
        counted = bp.count_interventions(
            [{"type": "hint"}, {"type": "edit"},
             {"type": "clarifying_answer"}, {"type": "restart"}])
        self.assertEqual(counted["interventions"], 4)
        self.assertFalse(counted["human_assisted"])
        counted = bp.count_interventions([{"type": "hint"}] * 5)
        self.assertEqual(counted["interventions"], 5)
        self.assertTrue(counted["human_assisted"])

    def test_unknown_event_type_is_rejected_not_guessed(self):
        with self.assertRaises(ValueError):
            bp.count_interventions([{"type": "vibes"}])
        with self.assertRaises(ValueError):
            bp.count_interventions([{"note": "no type"}])
        self.assertEqual(bp.count_interventions([])["interventions"], 0)
        self.assertEqual(bp.count_interventions(None)["repair_rounds"],
                         0)


class TestIngestion(unittest.TestCase):
    def test_authoring_trial_stand_in_scores_with_interventions(self):
        sub = bp.ingest_submission(
            os.path.join(ROOT, "benchmark", "authoring",
                         "01-booking-deposit.whole"),
            brief_id="01-booking-deposit",
            stand_in_source="authoring_trial",
            label="test stand-in",
            intervention_log=[{"type": "repair_round"}] * 3)
        self.assertFalse(sub["headline_eligible"])
        self.assertIn("PILOT", sub["banner"])
        self.assertIsNone(sub["score"]["arm"])
        self.assertTrue(
            sub["score"]["model_id"].startswith("pilot-stand-in:"))
        self.assertEqual(sub["interventions"]["interventions"], 0)
        self.assertEqual(sub["interventions"]["repair_rounds"], 3)
        # Interventions dimension is scored (10/10), not provisional.
        self.assertFalse(sub["score"]["provisional"])
        self.assertEqual(
            sub["score"]["dimensions"]["interventions"]["points"], 10)
        self.assertGreater(sub["score"]["total_score"], 80)
        self.assertEqual(len(sub["artifact_sha256"]), 64)

    def test_human_interventions_cost_rubric_points(self):
        sub = bp.ingest_submission(
            os.path.join(ROOT, "examples", "broken.whole"),
            brief_id="01-booking-deposit",
            stand_in_source="example",
            label="fragment with help",
            intervention_log=[{"type": "hint"}, {"type": "edit"}])
        self.assertEqual(
            sub["score"]["dimensions"]["interventions"]["points"], 6)
        # Fragment is reported and scores low; never dropped.
        self.assertLess(sub["score"]["total_score"], 40)

    def test_non_stand_in_source_is_refused(self):
        with self.assertRaises(ValueError):
            bp.ingest_submission(
                os.path.join(ROOT, "examples", "broken.whole"),
                brief_id="01-booking-deposit",
                stand_in_source="small_whole",
                label="pretending to be an arm")

    def test_conventional_directory_ingestion(self):
        with tempfile.TemporaryDirectory() as tmp:
            write(os.path.join(tmp, "app.py"),
                  "# login session validation audit offline consent\n"
                  "def book():\n    try:\n        assert True\n"
                  "    except Exception:\n        return 'error state'\n")
            write(os.path.join(tmp, "README.md"),
                  "Usage: python3 -m app. How to run: install first.\n")
            sub = bp.ingest_submission(
                tmp, brief_id="01-booking-deposit",
                stand_in_source="scripted_demo",
                label="conventional demo dir",
                kind="conventional")
            self.assertEqual(sub["kind"], "conventional")
            self.assertGreater(sub["score"]["total_score"], 0)
            self.assertEqual(len(sub["artifact_sha256"]), 64)


def fake_submissions(n=6):
    return [{
        "submission_id": f"pilot-{i:012d}",
        "label": f"secret-label-{i}",
        "stand_in_source": "authoring_trial",
        "brief_id": ["01-booking-deposit", "02-inventory-sales",
                     "03-school-fees-attendance"][i % 3],
        "artifact_path": f"/secret/path/product-{i}.whole",
        "score": {"dimensions": {
            "completeness": {"fraction": 0.5 + i * 0.05},
            "design_decisions": {"fraction": 0.6},
        }},
    } for i in range(n)]


class TestBlindPacket(unittest.TestCase):
    def test_deterministic_shuffle_and_codes(self):
        subs = fake_submissions()
        first = bp.build_blind_packet(subs, seed="seed-1")
        second = bp.build_blind_packet(list(reversed(subs)),
                                      seed="seed-1")
        self.assertEqual(first, second)
        entries = first["reviewer_packet"]["entries"]
        self.assertEqual([e["blind_code"] for e in entries],
                         [f"P-{i:03d}" for i in range(1, 7)])
        self.assertEqual([e["review_order"] for e in entries],
                         list(range(1, 7)))
        # Every submission appears exactly once in the key.
        self.assertEqual(
            sorted(k["submission_id"]
                   for k in first["coordinator_key"]),
            sorted(s["submission_id"] for s in subs))

    def test_reviewer_packet_is_anonymised(self):
        built = bp.build_blind_packet(fake_submissions(), seed="s")
        packet_json = json.dumps(built["reviewer_packet"])
        packet_md = bp.render_blind_packet_md(built["reviewer_packet"])
        for leaked in ("secret-label", "/secret/path", "authoring_trial",
                       "pilot-000000", "small_whole",
                       "frontier_conventional", "total_score",
                       "coordinator"):
            self.assertNotIn(leaked, packet_json)
            self.assertNotIn(leaked, packet_md)
        self.assertIn("PILOT", packet_json)
        self.assertIn("PILOT — NOT HEADLINE RESULTS", packet_md)
        for entry in built["reviewer_packet"]["entries"]:
            self.assertEqual(len(entry["journeys"]), 6)


def sheet(code="P-001", reviewer="r1", journey=8, design=7, **extra):
    base = {
        "blind_code": code,
        "brief_id": "01-booking-deposit",
        "reviewer_id": reviewer,
        "journey_scores": {f"J{i}": journey for i in range(1, 7)},
        "branch_scores": {k: journey for k in bp.BRANCH_KEYS},
        "design_scores": {k: design for k in bp.DESIGN_KEYS},
        "overall_journey": journey,
        "overall_design": design,
        "trust": "not_yet",
        "blindness_guess": {"builder": "no_idea",
                            "toolchain": "no_idea"},
    }
    base.update(extra)
    return base


class TestReviewerSheets(unittest.TestCase):
    def packet(self):
        return bp.build_blind_packet(
            fake_submissions(3), seed="s")["reviewer_packet"]

    def test_valid_sheet_and_aggregation_mean_of_two(self):
        agg = bp.aggregate_reviewer_sheets(
            [sheet(journey=8, design=7),
             sheet(reviewer="r2", journey=7, design=7.5)])
        row = agg["per_blind_code"]["P-001"]
        self.assertEqual(row["final_journey"], 7.5)
        self.assertEqual(row["final_design"], 7.25)
        self.assertFalse(row["needs_third_reviewer"])
        self.assertIn("mean of two", row["aggregation_rule"])
        self.assertFalse(agg["headline_eligible"])
        self.assertIsNone(agg["blindness_leak_rate"])

    def test_gap_over_two_needs_third_then_median_of_three(self):
        two = [sheet(journey=9), sheet(reviewer="r2", journey=5)]
        agg = bp.aggregate_reviewer_sheets(two)
        self.assertTrue(
            agg["per_blind_code"]["P-001"]["needs_third_reviewer"])
        three = two + [sheet(reviewer="r3", journey=7)]
        agg = bp.aggregate_reviewer_sheets(three)
        row = agg["per_blind_code"]["P-001"]
        self.assertEqual(row["final_journey"], 7)  # median, not mean
        self.assertIn("median of three", row["aggregation_rule"])
        self.assertFalse(row["needs_third_reviewer"])

    def test_validation_rejects_bad_scores_and_blindness_breach(self):
        packet = self.packet()
        code = packet["entries"][0]["blind_code"]
        brief = packet["entries"][0]["brief_id"]
        good = sheet(code=code)
        good["brief_id"] = brief
        self.assertEqual(bp.validate_reviewer_sheet(good, packet), [])
        for bad in (
                sheet(code=code, journey=11),
                sheet(code=code, journey=7.3),       # not a half-point
                sheet(code="P-999"),                  # not in packet
                sheet(code=code, arm="small_whole"),  # blindness breach
                sheet(code=code, model_id="x"),
                sheet(code=code, trust="maybe"),
        ):
            bad["brief_id"] = brief
            self.assertTrue(bp.validate_reviewer_sheet(bad, packet),
                            bad)

    def test_ingestion_flags_duplicates(self):
        result = bp.ingest_reviewer_sheets([sheet(), sheet()])
        self.assertEqual(len(result["accepted"]), 1)
        self.assertEqual(len(result["rejected"]), 1)
        self.assertIn("duplicate",
                      result["rejected"][0]["problems"][-1])

    def test_inter_rater_gap_and_correlation(self):
        sheets = []
        for i, (a, b) in enumerate([(9, 8), (7, 6), (5, 4), (3, 2)]):
            sheets.append(sheet(code=f"P-{i + 1:03d}", journey=a))
            sheets.append(sheet(code=f"P-{i + 1:03d}", reviewer="r2",
                                journey=b))
        agg = bp.aggregate_reviewer_sheets(sheets)
        self.assertEqual(agg["inter_rater"]["mean_abs_gap_journey"], 1)
        self.assertEqual(agg["inter_rater"]["correlation_journey"], 1)


class TestEndToEndPilot(unittest.TestCase):
    def test_run_pilot_end_to_end(self):
        try:
            pilot = bp.run_pilot(ROOT)
        except FileNotFoundError:
            self.skipTest("pre-registration goal file not present in "
                          "this checkout layout")
        self.assertFalse(pilot["headline_eligible"])
        self.assertIn("PILOT — NOT HEADLINE RESULTS", pilot["banner"])
        self.assertEqual(len(pilot["freeze"]["combined_sha256"]), 64)
        self.assertTrue(pilot["preregistration_checks"])
        sources = {s["stand_in_source"] for s in pilot["submissions"]}
        self.assertEqual(sources, {"authoring_trial", "repair_loop",
                                   "example"})
        self.assertEqual(len(pilot["submissions"]), 5)
        packet = pilot["blind_packet"]["reviewer_packet"]
        self.assertEqual(len(packet["entries"]), 5)
        self.assertEqual(pilot["reviewer_sheets_ingested"]["accepted"],
                         11)  # 5 codes x2 + 1 third reviewer
        self.assertEqual(pilot["reviewer_sheets_ingested"]["rejected"],
                         [])
        agg = pilot["aggregation"]
        self.assertEqual(len(agg["per_blind_code"]), 5)
        rules = [r["aggregation_rule"]
                 for r in agg["per_blind_code"].values()]
        self.assertTrue(any("median of three" in r for r in rules))
        self.assertEqual(
            pilot["intervention_demo"]["counted"]["interventions"], 2)
        self.assertTrue(pilot["intervention_demo"]
                        ["human_assisted_counted"]["human_assisted"])
        # Report: banner-labelled, freeze hash present, coordinator key
        # mapping absent, no headline verdict language.
        md = bp.render_pilot_md(pilot)
        self.assertIn("PILOT — NOT HEADLINE RESULTS", md)
        self.assertIn(pilot["freeze"]["combined_sha256"], md)
        for key in pilot["blind_packet"]["coordinator_key"]:
            self.assertNotIn(key["submission_id"], md)
        self.assertNotIn("claim is supported", md.lower())
        self.assertNotIn("small_whole >=", md)


if __name__ == "__main__":
    unittest.main()
