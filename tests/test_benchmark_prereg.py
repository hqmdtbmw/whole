"""Benchmark pre-registration drift guard (rc3, v2 re-issue).

The rc1 pre-registration recorded a SHA-256 for AGENTS.md; AGENTS.md
then evolved and the recorded hash went stale, flagged only when the
rc2 pilot re-checked it. These tests parse the hashes recorded in
BENCHMARK-PREREGISTRATION.md and assert they match the files on disk,
so any future drift fails loudly instead of at freeze time.

No models are run and nothing here tests the small-vs-frontier claim;
this is hash bookkeeping only. The pre-registration is a goal file
outside the repo: in a checkout layout without it, the on-disk tests
skip (the synthetic tests still run).
"""
import hashlib
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole import benchmark_pilot as bp

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

# Artefacts v2 must freeze. AGENTS.md is the regression case.
REQUIRED_ROWS = {
    "benchmark/PROTOCOL.md",
    "benchmark/RUBRIC.md",
    "benchmark/REVIEWER-INSTRUCTIONS.md",
    "benchmark/briefs/01-booking-deposit.md",
    "benchmark/briefs/01-booking-deposit.checklist.json",
    "benchmark/briefs/02-inventory-sales.md",
    "benchmark/briefs/02-inventory-sales.checklist.json",
    "benchmark/briefs/03-school-fees-attendance.md",
    "benchmark/briefs/03-school-fees-attendance.checklist.json",
    "whole-lang/AGENTS.md",
    "benchmark/run-record.example.json",
    "whole/model_benchmark.py",
    "whole/benchmark_pilot.py",
    "BENCHMARK-SCORING-SHEETS.md",
}

STALE_RC1_AGENTS_HASH = (
    "c8d2682bbaa64b95afe95091b3e3117b90cd6b6629135ecf0f856143d3452246")


def find_prereg_or_skip(test):
    try:
        return bp.find_preregistration(ROOT)
    except FileNotFoundError:
        test.skipTest("pre-registration goal file not present in "
                      "this checkout layout")


class TestRecordedHashesMatchDisk(unittest.TestCase):
    def test_all_recorded_hashes_match_files_on_disk(self):
        prereg = find_prereg_or_skip(self)
        result = bp.verify_preregistration(prereg, ROOT)
        self.assertGreaterEqual(result["rows_checked"],
                                len(REQUIRED_ROWS))
        self.assertEqual(
            result["mismatches"], [],
            "pre-registration hashes drifted from disk; re-issue "
            "with a supersession note before any freeze/run: "
            + repr(result["mismatches"]))
        self.assertTrue(result["ok"])

    def test_required_artefacts_are_all_recorded(self):
        prereg = find_prereg_or_skip(self)
        checks = bp.check_preregistration_hashes(prereg, ROOT)
        recorded = {c["recorded_path"] for c in checks}
        self.assertTrue(REQUIRED_ROWS.issubset(recorded),
                        f"missing rows: {REQUIRED_ROWS - recorded}")
        # No duplicate rows: one recorded hash per artefact.
        self.assertEqual(len(checks), len(recorded))

    def test_agents_md_row_is_current_not_stale_rc1(self):
        prereg = find_prereg_or_skip(self)
        checks = {c["recorded_path"]: c for c in
                  bp.check_preregistration_hashes(prereg, ROOT)}
        row = checks["whole-lang/AGENTS.md"]
        self.assertEqual(row["status"], "match")
        self.assertNotEqual(row["recorded_sha256"],
                            STALE_RC1_AGENTS_HASH)
        with open(os.path.join(ROOT, "AGENTS.md"), "rb") as f:
            self.assertEqual(
                row["recorded_sha256"],
                hashlib.sha256(f.read()).hexdigest())

    def test_scoring_sheets_resolve_beside_preregistration(self):
        # Goal-file artefact: resolved next to the pre-registration,
        # not inside the repo.
        prereg = find_prereg_or_skip(self)
        checks = {c["recorded_path"]: c for c in
                  bp.check_preregistration_hashes(prereg, ROOT)}
        row = checks["BENCHMARK-SCORING-SHEETS.md"]
        self.assertEqual(row["status"], "match")

    def test_supersession_note_present_and_stale_hash_not_a_row(self):
        prereg = find_prereg_or_skip(self)
        with open(prereg, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("Supersession", text)
        self.assertIn("v2", text)
        # The stale rc1 hash is documented in prose only; it must
        # never parse as a current recorded-hash row.
        checks = bp.check_preregistration_hashes(prereg, ROOT)
        self.assertNotIn(STALE_RC1_AGENTS_HASH,
                         {c["recorded_sha256"] for c in checks})


class TestVerifyDetectsDrift(unittest.TestCase):
    def make_layout(self, tmp):
        os.makedirs(os.path.join(tmp, "benchmark"))
        protocol = os.path.join(tmp, "benchmark", "PROTOCOL.md")
        with open(protocol, "w", encoding="utf-8") as f:
            f.write("protocol v1\n")
        good = hashlib.sha256(b"protocol v1\n").hexdigest()
        prereg = os.path.join(tmp, "BENCHMARK-PREREGISTRATION.md")
        with open(prereg, "w", encoding="utf-8") as f:
            f.write("| File | SHA-256 |\n|---|---|\n"
                    f"| `benchmark/PROTOCOL.md` | `{good}` |\n")
        return prereg, protocol

    def test_verify_ok_then_drift_then_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            prereg, protocol = self.make_layout(tmp)
            self.assertTrue(
                bp.verify_preregistration(prereg, tmp)["ok"])
            with open(protocol, "a", encoding="utf-8") as f:
                f.write("edited after recording\n")
            result = bp.verify_preregistration(prereg, tmp)
            self.assertFalse(result["ok"])
            self.assertEqual(
                [c["status"] for c in result["mismatches"]],
                ["MISMATCH"])
            os.remove(protocol)
            result = bp.verify_preregistration(prereg, tmp)
            self.assertFalse(result["ok"])
            self.assertEqual(
                [c["status"] for c in result["mismatches"]],
                ["missing"])

    def test_verify_with_no_rows_is_not_ok(self):
        with tempfile.TemporaryDirectory() as tmp:
            prereg = os.path.join(tmp, "BENCHMARK-PREREGISTRATION.md")
            with open(prereg, "w", encoding="utf-8") as f:
                f.write("# no hash table\n")
            result = bp.verify_preregistration(prereg, tmp)
            self.assertFalse(result["ok"])
            self.assertEqual(result["rows_checked"], 0)

    def test_cli_exit_code_zero_on_real_doc(self):
        # The CLI resolves recorded paths from the real repo root;
        # the mismatch exit-1 path is covered at function level by
        # test_verify_ok_then_drift_then_missing above.
        real = find_prereg_or_skip(self)
        self.assertEqual(
            bp.main(["verify-preregistration",
                     "--preregistration", real]), 0)


class TestFreezeListCoversRc3Artefacts(unittest.TestCase):
    def test_freeze_file_list_includes_agents_and_tooling(self):
        find_prereg_or_skip(self)
        labels = [label for label, _ in bp.freeze_file_list(ROOT)]
        for label in ("AGENTS.md", "benchmark/REVIEWER-INSTRUCTIONS.md",
                      "benchmark/run-record.example.json",
                      "whole/model_benchmark.py",
                      "whole/benchmark_pilot.py"):
            self.assertIn(label, labels)
        self.assertTrue(any("SCORING-SHEETS" in label
                            for label in labels))


if __name__ == "__main__":
    unittest.main()
