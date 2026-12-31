import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole import benchmark as benchmark_module
from whole.benchmark import main, run_benchmark, write_benchmark_md

ROOT = os.path.join(os.path.dirname(__file__), "..")
EXAMPLES = os.path.join(ROOT, "examples")


def row_for(benchmark, name):
    for row in benchmark["results"]:
        if row["name"] == name:
            return row
    raise AssertionError(f"no benchmark row for {name!r}: "
                         f"{[r['name'] for r in benchmark['results']]}")


class TestBenchmark(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Examples are discovered dynamically; parallel lanes may add more
        # (inventory, clinic, ...), so never assert an exact example count.
        cls.benchmark = run_benchmark(EXAMPLES)

    def test_barbershop_row_builds_clean_with_density(self):
        row = row_for(self.benchmark, "barbershop")
        self.assertEqual(row["checker_errors"], 0)
        self.assertTrue(row["build_ok"])
        self.assertIsNotNone(row["ratio"])
        self.assertGreater(row["ratio"], 1)
        self.assertGreater(row["authored_lines"], 0)
        self.assertLessEqual(row["authored_lines"], row["total_lines"])
        self.assertGreater(row["nodes_total"], 0)
        self.assertEqual(sum(row["nodes_by_kind"].values()),
                         row["nodes_total"])
        self.assertFalse(row["simulator_skipped"])
        self.assertGreater(row["simulator_total"], 0)
        self.assertEqual(row["simulator_passed"], row["simulator_total"])
        gen = row["generated"]
        self.assertGreater(gen["web_app_lines"], 0)
        self.assertGreater(gen["web_app_bytes"], 0)
        self.assertGreater(gen["api_endpoints"], 0)
        self.assertGreater(gen["mcp_tools"], 0)
        self.assertEqual(gen["generated_lines"],
                         gen["web_app_lines"] + gen["manifest_lines"])
        self.assertEqual(row["generated_lines"], gen["generated_lines"])

    def test_broken_row_refused_and_scores_low(self):
        broken = row_for(self.benchmark, "broken")
        barbershop = row_for(self.benchmark, "barbershop")
        self.assertGreater(broken["checker_errors"], 0)
        self.assertTrue(broken["checker_codes"])
        self.assertFalse(broken["build_ok"])
        self.assertTrue(broken["simulator_skipped"])
        self.assertEqual(broken["generated_lines"], 0)
        self.assertIsNone(broken["ratio"])
        self.assertLess(broken["completeness_score"],
                        barbershop["completeness_score"])
        # A fragment must score low in absolute terms, not just relatively.
        self.assertLess(broken["completeness_score"], 50)

    def test_summary_and_json_serialisable(self):
        summary = self.benchmark["summary"]
        self.assertEqual(summary["examples"],
                         len(self.benchmark["results"]))
        self.assertGreaterEqual(summary["build_ok"], 1)
        self.assertGreaterEqual(summary["refused_or_failed"], 1)
        json.dumps(self.benchmark)  # must not raise

    def test_parse_error_becomes_row_not_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "garbage.whole"), "w",
                      encoding="utf-8") as f:
                f.write("banana Split {\n}\n")
            result = run_benchmark(tmp)
        self.assertEqual(len(result["results"]), 1)
        row = result["results"][0]
        self.assertFalse(row["build_ok"])
        self.assertEqual(row["completeness_score"], 0.0)
        self.assertIsNotNone(row["parse_error"])
        self.assertIn("W000", row["checker_codes"])

    def test_write_benchmark_md_table_methodology_caveats(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "BENCHMARK.md")
            returned = write_benchmark_md(self.benchmark, path)
            self.assertEqual(returned, path)
            with open(path, encoding="utf-8") as f:
                text = f.read()
        self.assertIn("| Example |", text)
        self.assertIn("barbershop.whole", text)
        self.assertIn("broken.whole", text)
        self.assertIn("## Methodology", text)
        self.assertIn("Completeness formula", text)
        self.assertIn("## Honest caveats", text)
        # Caveats must stay honest: template lines, intent, no model claim.
        self.assertIn("runtime/template", text)
        self.assertIn("not a frontier-vs-small-model result yet", text)
        self.assertIn("model comparison", text)

    def test_formula_documented_in_module(self):
        doc = benchmark_module.__doc__
        self.assertIn("Completeness formula", doc)
        self.assertIn("clean", doc)
        self.assertIn("0.25", doc)

    def test_main_standalone_writes_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "BENCHMARK.md")
            self.assertEqual(main([EXAMPLES, "--out", out]), 0)
            self.assertTrue(os.path.isfile(out))
            with open(out, encoding="utf-8") as f:
                self.assertIn("barbershop.whole", f.read())

    def test_main_missing_dir_is_error_not_crash(self):
        self.assertEqual(main(["/nonexistent-examples-dir-xyz"]), 2)


if __name__ == "__main__":
    unittest.main()
