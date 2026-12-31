"""Performance + scale tests (v0.6 Lane 4).

Deliberately small scales (200 / 1,000 nodes, one repeat) with generous
ceilings: these tests catch order-of-magnitude regressions and broken
synthetic graphs, they do not benchmark. The 5k/10k numbers live in
benchmark/PERF.md from `python3 -m whole.perf`.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole.checker import check
from whole.parser import parse
from whole.perf import (
    http_load_smoke, measure_scale, profile_pipeline, render_perf_md,
    run_perf, runtime_load_smoke, synthetic_counts, synthetic_source,
)
from whole.simulator import simulate


class SyntheticGraphTest(unittest.TestCase):
    def test_exact_node_counts_and_shape(self):
        for target in (40, 200, 1000):
            counts = synthetic_counts(target)
            self.assertEqual(sum(counts.values()), target)
            graph = parse(synthetic_source(target))
            self.assertEqual(len(graph["nodes"]), target)
            kinds = {}
            for node in graph["nodes"]:
                kinds[node["kind"]] = kinds.get(node["kind"], 0) + 1
            self.assertEqual(kinds, {k: v for k, v in counts.items() if v})

    def test_deterministic(self):
        self.assertEqual(synthetic_source(200), synthetic_source(200))

    def test_too_small_rejected(self):
        with self.assertRaises(ValueError):
            synthetic_source(10)

    def test_checker_clean_and_simulator_passes(self):
        graph = parse(synthetic_source(200))
        diags = check(graph)
        self.assertEqual([d for d in diags if d["severity"] == "error"], [])
        self.assertEqual([d for d in diags if d["severity"] == "warning"],
                         [])
        results = simulate(graph)
        self.assertTrue(results)
        self.assertTrue(all(r["passed"] for r in results),
                        [r for r in results if not r["passed"]][:3])

    def test_typed_fields_present(self):
        graph = parse(synthetic_source(200))
        entity = next(n for n in graph["nodes"] if n["kind"] == "entity")
        self.assertEqual(entity["field_types"]["slot"], "TimeRange")
        self.assertEqual(entity["field_types"]["stock"], "Quantity")
        self.assertIn("unique", entity["field_modifiers"]["code"])
        operation = next(n for n in graph["nodes"]
                         if n["kind"] == "operation")
        self.assertEqual(operation["input_types"]["amount"], "Money")


class TimingHarnessTest(unittest.TestCase):
    def test_measure_scale_200(self):
        row = measure_scale(200, repeats=1)
        self.assertEqual(row["nodes"], 200)
        self.assertEqual(row["checker_errors"], 0)
        self.assertEqual(row["simulator_passed"], row["simulator_total"])
        self.assertGreater(row["html_bytes"], 0)
        self.assertGreater(row["manifest_operations"], 0)
        for stage in ("parse", "check", "simulate", "build", "total"):
            self.assertGreater(row["seconds"][stage], 0)

    def test_measure_scale_1000_generous_ceilings(self):
        # Ceilings are ~10x the observed medians on the PERF.md machine;
        # they exist to catch quadratic blow-ups, not to grade hardware.
        row = measure_scale(1000, repeats=1)
        self.assertEqual(row["nodes"], 1000)
        self.assertEqual(row["checker_errors"], 0)
        self.assertEqual(row["simulator_passed"], row["simulator_total"])
        self.assertLess(row["seconds"]["parse"], 5)
        self.assertLess(row["seconds"]["check"], 10)
        self.assertLess(row["seconds"]["simulate"], 20)
        self.assertLess(row["seconds"]["build"], 20)

    def test_profile_pipeline_reports_hotspots(self):
        profile = profile_pipeline(200, top=5)
        self.assertEqual(profile["target_nodes"], 200)
        self.assertGreater(profile["total_s"], 0)
        self.assertTrue(profile["top"])
        self.assertIn("function", profile["top"][0])

    def test_render_perf_md(self):
        result = run_perf(scales=(200,), repeats=1, load=False,
                          profile=True)
        md = render_perf_md(result)
        self.assertIn("# Whole performance + scale", md)
        self.assertIn("| Nodes |", md)
        self.assertIn("Hotspots (cProfile", md)
        self.assertIn("Methodology and limits", md)
        self.assertIn("Single machine", md)


class LoadSmokeTest(unittest.TestCase):
    def test_runtime_concurrent_audit_and_idempotency(self):
        smoke = runtime_load_smoke(threads=4, per_thread=10,
                                   retry_threads=8)
        self.assertTrue(smoke["ok"], smoke)
        self.assertEqual(smoke["successes"], 40)
        self.assertEqual(smoke["integrity_after_load"]["audit_rows"], 40)
        self.assertTrue(smoke["integrity_after_load"]["seq_contiguous"])
        self.assertTrue(smoke["integrity_after_load"]["keys_unique"])
        self.assertEqual(smoke["retry_fresh"], 1)
        self.assertEqual(smoke["retry_replayed"], 7)
        self.assertEqual(smoke["audit_delta_for_retries"], 1)
        self.assertEqual(smoke["records"], smoke["expected_records"])

    def test_http_concurrent_audit_and_idempotency(self):
        smoke = http_load_smoke(threads=4, per_thread=5, retry_threads=8)
        self.assertTrue(smoke["ok"], smoke)
        self.assertEqual(smoke["successes"], 20)
        self.assertEqual(smoke["integrity_after_load"]["audit_rows"], 20)
        self.assertTrue(smoke["integrity_after_load"]["seq_contiguous"])
        self.assertEqual(smoke["retry_fresh"], 1)
        self.assertEqual(smoke["retry_replayed"], 7)
        self.assertEqual(smoke["audit_delta_for_retries"], 1)
        self.assertEqual(smoke["records"], smoke["expected_records"])


if __name__ == "__main__":
    unittest.main()
