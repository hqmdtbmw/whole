"""Scripted repair-loop trial tests.

These tests cover the deterministic template agent in
whole/repair_loop.py. They are evidence about diagnostic usability,
NOT model results: no model is run anywhere here.
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole.repair_loop import (  # noqa: E402
    DISCLAIMER, repair, run_trial, trial_cases, write_report,
)

ROOT = os.path.join(os.path.dirname(__file__), "..")


def load_example(name):
    with open(os.path.join(ROOT, "examples", name), encoding="utf-8") as f:
        return f.read()


MULTI_CREATE = """
product School {
  outcome: "guardians enrol pupils"
  targets: [web, agent_mcp]
}
actor Bursar
entity Pupil {
  fields: [name: Text, status: Status]
  lifecycle: [enrolled, left]
  invariant: "every Pupil record is audited"
  privacy: "guardian and Bursar only"
}
entity ClassGroup {
  fields: [name: Text, status: Status]
  lifecycle: [active, closed]
  invariant: "every ClassGroup record is audited"
  privacy: "staff only"
}
operation EnrolPupil {
  actor: Bursar
  input: [name: Text]
  effect: "create Pupil with status enrolled; create ClassGroup with status active"
  failure: "DuplicatePupil: show the existing record"
  offline: "queue and reconcile"
}
journey Enrol {
  steps: [start, EnrolPupil, confirmation]
  empty: "no pupils yet: offer enrolment"
  error: "enrolment failed: keep the form and retry"
  offline: "queue the enrolment"
}
design SchoolDesign {
  palette: "calm paper ground, ink text, one blue accent"
  type: "one grotesque for headlines, one sans for body"
  voice: "calm and direct"
  motion: "fast and physical"
  background: "#FAF7EF"
  ink: "#1A1D16"
  accent: "#2050A0"
}
surface BursarApp {
  journeys: [Enrol]
  design: SchoolDesign
}
"""


class RepairLoopTests(unittest.TestCase):
    def test_broken_example_reaches_zero_errors_and_simulates(self):
        result = repair(load_example("broken.whole"))
        self.assertEqual(result["initial_errors"], 8)
        self.assertEqual(result["final_errors"], 0)
        self.assertTrue(result["simulate_passed"], result["simulate"])
        self.assertTrue(result["success"])
        self.assertIsNone(result["stuck"])
        self.assertLessEqual(len(result["rounds"]), 25)
        for entry in result["rounds"]:
            self.assertIn("round", entry)
            self.assertIn("errors", entry)
            self.assertIn("codes", entry)
            self.assertTrue(entry["action"])
        # Warnings are reported, never chased: Pay moves money with
        # no consent node (W009 warning) and that stays standing.
        self.assertEqual([w["code"] for w in result["final_warnings"]],
                         ["W009"])

    def test_each_brief_skeleton_terminates_clean(self):
        for case in trial_cases():
            with self.subTest(case=case["name"]):
                result = repair(case["source"])
                self.assertGreater(result["initial_errors"], 0)
                self.assertEqual(result["final_errors"], 0,
                                 result["final_error_diagnostics"])
                self.assertTrue(result["simulate_passed"],
                                result["simulate"])
                self.assertTrue(result["success"])
                self.assertIsNone(result["stuck"])

    def test_trial_covers_every_checker_code(self):
        report = run_trial()
        self.assertEqual(
            report["aggregate"]["codes_encountered"],
            [f"W{number:03d}" for number in range(1, 20)])
        self.assertEqual(report["aggregate"]["succeeded"],
                         report["aggregate"]["cases"])
        self.assertIn("No models were run", report["disclaimer"])

    def test_report_generation_writes_valid_json_with_disclaimer(self):
        with tempfile.TemporaryDirectory() as tmp:
            report, json_path, md_path = write_report(tmp)
            with open(json_path, encoding="utf-8") as f:
                loaded = json.load(f)
            self.assertEqual(loaded["disclaimer"], DISCLAIMER)
            self.assertIn("NOT small-vs-frontier", loaded["disclaimer"])
            self.assertEqual(len(loaded["cases"]), 4)
            for case in loaded["cases"]:
                self.assertIn("initial_errors", case)
                self.assertIn("rounds_attempted", case)
                self.assertIn("codes_encountered", case)
                self.assertIn("stuck", case)
                self.assertIn("simulate_passed", case)
            with open(md_path, encoding="utf-8") as f:
                markdown = f.read()
            self.assertIn("No models were run", markdown)
            self.assertIn("NOT small-vs-frontier model results", markdown)
            self.assertEqual(report["aggregate"]["cases"], 4)

    def test_loop_never_infinite_round_cap(self):
        result = repair(load_example("broken.whole"), max_rounds=3)
        self.assertEqual(len(result["rounds"]), 3)
        self.assertGreater(result["final_errors"], 0)
        self.assertFalse(result["success"])
        self.assertIsNotNone(result["stuck"])
        self.assertIn("round cap", result["stuck"]["reason"])

    def test_syntax_error_is_stuck_not_infinite(self):
        result = repair("product {\n  outcome: \"x\"\n}\n")
        self.assertEqual(len(result["rounds"]), 1)
        self.assertFalse(result["success"])
        self.assertIsNotNone(result["stuck"])
        self.assertEqual(result["stuck"]["diagnostic"]["code"], "W000")

    def test_unclosed_block_is_mechanically_repaired(self):
        result = repair(
            "product Shop {\n"
            "  outcome: \"customers book haircuts\"\n"
            "  targets: [web]\n")
        self.assertEqual(result["rounds"][0]["diagnostic"]["code"], "W000")
        # The brace is appended; remaining scope errors then repair
        # or the loop stops honestly -- either way it terminates.
        self.assertLessEqual(len(result["rounds"]), 25)

    def test_repair_is_deterministic(self):
        source = load_example("broken.whole")
        first, second = repair(source), repair(source)
        self.assertEqual(first["source"], second["source"])
        self.assertEqual([r["action"] for r in first["rounds"]],
                         [r["action"] for r in second["rounds"]])

    def test_clean_source_needs_no_rounds(self):
        result = repair(load_example("inventory.whole"))
        self.assertEqual(result["rounds"], [])
        self.assertEqual(result["final_errors"], 0)
        self.assertTrue(result["success"])
        # The open unknown warning stays visible.
        self.assertEqual([w["code"] for w in result["final_warnings"]],
                         ["W007"])

    def test_multi_create_simulate_finding_is_recorded_honestly(self):
        # Known simulator limitation found by this lane: two create
        # clauses check clean, but simulate misreports the first
        # create. repair() must surface that, not claim success.
        result = repair(MULTI_CREATE)
        self.assertEqual(result["final_errors"], 0)
        self.assertFalse(result["simulate_passed"])
        self.assertFalse(result["success"])
        failures = result["simulate"]["failures"]
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0]["scenario"], "EnrolPupil creates Pupil")


if __name__ == "__main__":
    unittest.main()
