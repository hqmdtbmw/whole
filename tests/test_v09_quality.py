"""v0.9 Lane 6 quality gate: whole/quality.py itself.

Coverage is measured on a small synthetic module (exact executable
denominator, exact covered set), the mutation harness is exercised on
a few real rules plus a planted survivor, the drift detector must
catch planted drift in a temp tree, and the benchmark guard must flag
a planted regression through whole.release.compare.
"""
import importlib.util
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole import quality

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


class CoverageTest(unittest.TestCase):
    def test_synthetic_module_exact_lines(self):
        source = (
            '"""Docstring line is not executable."""\n'   # 1
            "\n"                                          # 2
            "VALUE = 1  # comment\n"                      # 3
            "\n"                                          # 4
            "def pick(flag):\n"                           # 5
            "    if flag:\n"                              # 6
            "        return 'yes'\n"                      # 7
            "    return 'no'\n"                           # 8
            "\n"                                          # 9
            "def never_called():\n"                       # 10
            "    return 'unreached'\n")                   # 11
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "synthetic_mod.py")
            write(path, source)
            self.assertEqual(quality.executable_lines(path),
                             {3, 5, 6, 7, 8, 10, 11})

            def workload():
                spec = importlib.util.spec_from_file_location(
                    "synthetic_mod", path)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                return module.pick(True)

            report = quality.measure_coverage(workload, paths=[path],
                                              root=tmp)
            self.assertEqual(report["result"], "yes")
            row = report["modules"]["synthetic_mod"]
            self.assertEqual(row["executable"], 7)
            # import lines 3,5,10 + pick body 6,7; 8 and 11 missed
            self.assertEqual(row["covered"], 5)
            self.assertEqual(row["missed"], [8, 11])
            self.assertEqual(report["total"]["pct"], round(500 / 7, 1))
            self.assertIn(report["engine"],
                          ("sys.monitoring", "sys.settrace"))

    def test_core_modules_exist_with_denominators(self):
        for name in quality.CORE_MODULES:
            path = os.path.join(ROOT, "whole", name + ".py")
            self.assertTrue(os.path.isfile(path), path)
            self.assertGreater(len(quality.executable_lines(path)), 50,
                               name)


class MutationHarnessTest(unittest.TestCase):
    def test_base_graph_is_error_free(self):
        report = quality.mutation_spot_checks(mutations=[])
        self.assertEqual(report["base_errors"], 0)
        self.assertEqual(report["total"], 0)

    def test_kills_real_rules_and_reports_planted_survivor(self):
        mutations = [
            ("remove privacy", "W002",
             quality._swap('  privacy: "visible to the member and '
                           'coach"\n', "")),
            ("bad contrast", "W013",
             quality._swap('ink: "#1A1D16"', 'ink: "#FAF7EF"')),
            ("money without policy", "W006",
             quality._swap('policy Money {\n  rule: "every payment '
                           'audited; idempotent charges"\n}\n', "")),
            # Planted survivor: a harmless comment cannot produce W002.
            ("harmless comment", "W002",
             quality._append("\n# nothing broken here\n")),
            # Planted no-op: transform does not apply to the base.
            ("no-op transform", "W002",
             quality._swap("no such text anywhere", "replacement")),
        ]
        report = quality.mutation_spot_checks(mutations=mutations)
        self.assertEqual(report["total"], 5)
        self.assertEqual(report["killed"], 3)
        self.assertEqual(report["survived"], 2)
        self.assertEqual(report["kill_rate_pct"], 60.0)
        survived = {f["name"] for f in report["findings"]}
        self.assertEqual(survived,
                         {"harmless comment", "no-op transform"})
        noop = next(f for f in report["findings"]
                    if f["name"] == "no-op transform")
        self.assertIn("did not apply", noop["note"])

    def test_full_mutation_set_shape(self):
        # Every mutation names a real W-code and actually changes the
        # base source (no silent no-ops in the shipped set).
        codes = set(quality.checker_codes(ROOT))
        self.assertGreaterEqual(len(quality.MUTATIONS), 60)
        for name, expected, transform in quality.MUTATIONS:
            self.assertIn(expected, codes, name)
            self.assertNotEqual(transform(quality.BASE_SOURCE),
                                quality.BASE_SOURCE, name)


class DocsDriftTest(unittest.TestCase):
    def synthetic_root(self, tmp, readme_extra=""):
        write(os.path.join(tmp, "whole", "cli.py"),
              "import argparse\n"
              "ap = argparse.ArgumentParser()\n"
              "ap.add_argument('command', choices=['check', 'frobnicate'])\n")
        write(os.path.join(tmp, "whole", "checker.py"),
              '"""W001 product\nW002 entity\n"""\n')
        write(os.path.join(tmp, "whole", "__init__.py"),
              '__version__ = "1.2.3"\n')
        write(os.path.join(tmp, "registry", "booking", "manifest.json"),
              json.dumps({"name": "booking", "version": "1.0.0"}))
        write(os.path.join(tmp, "README.md"),
              "# Whole v1.2\n\n`whole check` W001-W002 booking\n"
              + readme_extra)
        write(os.path.join(tmp, "AGENTS.md"), "# Agents\n")
        write(os.path.join(tmp, "docs", "REFERENCE.md"), "# Reference\n")
        write(os.path.join(tmp, "CHANGELOG.md"), "## 1.2.3 - today\n")
        write(os.path.join(tmp, "pyproject.toml"),
              '[project]\nname = "whole-lang"\nversion = "1.2.3"\n')
        return tmp

    def test_planted_drift_is_caught(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.synthetic_root(tmp)
            report = quality.docs_drift(tmp)
            self.assertFalse(report["ok"])
            drift = {(d["kind"], d["item"]) for d in report["drift"]}
            # 'frobnicate' is in no document; everything else is in
            # README (W001-W002 range counts for both codes).
            self.assertEqual(drift, {("cli_command", "frobnicate")})
            self.assertEqual(
                report["per_doc_gaps"]["cli_commands"]["AGENTS.md"],
                ["check", "frobnicate"])
            self.assertEqual(report["inventory"]["registry_modules"],
                             ["booking"])

    def test_clean_tree_and_version_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.synthetic_root(tmp, readme_extra="`whole frobnicate`\n")
            self.assertTrue(quality.docs_drift(tmp)["ok"])
            write(os.path.join(tmp, "pyproject.toml"),
                  '[project]\nname = "whole-lang"\nversion = "9.9.9"\n')
            report = quality.docs_drift(tmp)
            self.assertFalse(report["ok"])
            self.assertIn("version",
                          {d["kind"] for d in report["drift"]})

    def test_real_inventory_is_complete(self):
        commands = quality.cli_commands(ROOT)
        for expected in ("check", "build", "benchmark-guard", "doctor",
                         "--version"):
            self.assertIn(expected, commands)
        self.assertEqual(quality.checker_codes(ROOT)[0], "W000")
        self.assertIn("booking", quality.registry_modules(ROOT))


class BenchmarkGuardTest(unittest.TestCase):
    BASE = {"format": "whole-benchmark-baselines/1",
            "toolchain_version": "0.8.0",
            "tolerances": {"completeness_points": 0.5,
                           "ratio_drop_pct": 5.0,
                           "generated_drop_pct": 5.0,
                           "simulator_passed_drop": 0,
                           "checker_errors_increase": 0},
            "examples": {"demo": {
                "authored_lines": 10, "generated_lines": 200,
                "ratio": 20.0, "simulator_passed": 5,
                "simulator_total": 5, "completeness": 99.0,
                "checker_errors": 0, "build_ok": True}}}

    def test_identical_capture_is_ok(self):
        report = quality.benchmark_guard(
            ROOT, current=json.loads(json.dumps(self.BASE)),
            baselines=self.BASE)
        self.assertTrue(report["ok"])
        self.assertEqual(report["checked"], 1)
        self.assertIn("no regressions", report["summary"])

    def test_planted_regression_is_flagged(self):
        current = json.loads(json.dumps(self.BASE))
        current["examples"]["demo"]["checker_errors"] = 2
        current["examples"]["demo"]["simulator_passed"] = 3
        report = quality.benchmark_guard(ROOT, current=current,
                                         baselines=self.BASE)
        self.assertFalse(report["ok"])
        metrics = {r["metric"] for r in report["regressions"]}
        self.assertEqual(metrics, {"checker_errors", "simulator_passed"})
        self.assertIn("REGRESSIONS", report["summary"])


class MainTest(unittest.TestCase):
    def test_main_writes_report_without_benchmark(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "QUALITY.md")
            code = quality.main(["--root", ROOT, "--out", out,
                                 "--skip-benchmark"])
            self.assertEqual(code, 0)
            with open(out, encoding="utf-8") as f:
                text = f.read()
            for heading in ("## Coverage", "## Mutation spot-checks",
                            "## Docs drift", "## Benchmark guard"):
                self.assertIn(heading, text)
            self.assertIn("Skipped (--skip-benchmark)", text)


if __name__ == "__main__":
    unittest.main()
