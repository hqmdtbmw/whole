"""First-contributor experience: dev_setup script, quickstart, gallery.

Guards the rc4 contributor lane's deliverables:
- scripts/dev_setup.py logic (version gate, optional tools, smoke
  parsing, structured report, exit codes) with fakes, plus one real
  end-to-end run against this tree.
- docs/QUICKSTART.md exists and names the commands it promises.
- examples/README.md lists exactly the examples on disk.
- .github/GOOD_FIRST_ISSUES.md seeds 10+ issues, each with scope,
  files and an acceptance test.
"""

import importlib.util
import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_dev_setup():
    spec = importlib.util.spec_from_file_location(
        "dev_setup", ROOT / "scripts" / "dev_setup.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


dev_setup = load_dev_setup()


class FakeProc:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class PythonCheckTests(unittest.TestCase):
    def test_supported_versions_pass(self):
        for version in [(3, 10, 0), (3, 12, 3), (3, 13, 1), (4, 0, 0)]:
            check = dev_setup.python_check(version)
            self.assertEqual(check["status"], "pass", version)
            self.assertTrue(check["required"])

    def test_old_python_fails(self):
        check = dev_setup.python_check((3, 9, 18))
        self.assertEqual(check["status"], "fail")
        self.assertIn("3.9.18", check["detail"])
        self.assertIn(">= 3.10", check["detail"])


class ToolCheckTests(unittest.TestCase):
    def test_missing_optional_tool_warns_not_fails(self):
        check = dev_setup.tool_check(
            "node", "harness tests", which=lambda name: None
        )
        self.assertEqual(check["status"], "warn")
        self.assertFalse(check["required"])
        self.assertIn("optional", check["detail"])

    def test_present_tool_reports_version(self):
        def runner(argv, **kwargs):
            return FakeProc(stdout="v99.0.0\n")

        check = dev_setup.tool_check(
            "node", "harness tests",
            which=lambda name: "/usr/bin/node", runner=runner,
        )
        self.assertEqual(check["status"], "pass")
        self.assertIn("v99.0.0", check["detail"])

    def test_version_probe_failure_still_passes_on_presence(self):
        def runner(argv, **kwargs):
            raise OSError("cannot exec")

        check = dev_setup.tool_check(
            "gcc", "C tests", which=lambda name: "/usr/bin/gcc",
            runner=runner,
        )
        self.assertEqual(check["status"], "pass")
        self.assertIn("/usr/bin/gcc", check["detail"])


class SmokeCheckTests(unittest.TestCase):
    def fake_runner(self, check_diags, sim_scenarios,
                    check_rc=0, sim_rc=0):
        def runner(argv, **kwargs):
            if "check" in argv:
                return FakeProc(check_rc, stdout=json.dumps(check_diags))
            return FakeProc(sim_rc, stdout=json.dumps(sim_scenarios))
        return runner

    def test_clean_smoke_passes_and_counts_warnings(self):
        runner = self.fake_runner(
            [{"severity": "warning"}],
            [{"passed": True}, {"passed": True}],
        )
        checks = dev_setup.smoke_checks(ROOT, runner=runner)
        self.assertEqual([c["status"] for c in checks], ["pass", "pass"])
        self.assertIn("0 error(s), 1 warning(s)", checks[0]["detail"])
        self.assertIn("2/2 scenarios passed", checks[1]["detail"])

    def test_checker_errors_fail_even_with_zero_exit(self):
        runner = self.fake_runner(
            [{"severity": "error"}], [{"passed": True}], check_rc=0
        )
        checks = dev_setup.smoke_checks(ROOT, runner=runner)
        self.assertEqual(checks[0]["status"], "fail")

    def test_failed_scenario_fails_simulate(self):
        runner = self.fake_runner(
            [], [{"passed": True}, {"passed": False}]
        )
        checks = dev_setup.smoke_checks(ROOT, runner=runner)
        self.assertEqual(checks[1]["status"], "fail")
        self.assertIn("1/2", checks[1]["detail"])

    def test_unparseable_output_fails_not_crashes(self):
        def runner(argv, **kwargs):
            return FakeProc(0, stdout="not json")

        checks = dev_setup.smoke_checks(ROOT, runner=runner)
        self.assertEqual([c["status"] for c in checks], ["fail", "fail"])

    def test_missing_example_is_one_clear_failure(self):
        checks = dev_setup.smoke_checks(ROOT / "does-not-exist")
        self.assertEqual(len(checks), 1)
        self.assertEqual(checks[0]["status"], "fail")
        self.assertIn("not found", checks[0]["detail"])


class ReportTests(unittest.TestCase):
    def test_optional_warnings_do_not_block_ok(self):
        def runner(argv, **kwargs):
            if argv and argv[0].endswith(("node", "gcc")):
                return FakeProc(stdout="tool 1.0\n")
            if "check" in argv:
                return FakeProc(0, stdout="[]")
            return FakeProc(0, stdout=json.dumps([{"passed": True}]))

        report = dev_setup.collect_report(
            ROOT, which=lambda name: None, runner=runner,
            version_info=(3, 12, 0),
        )
        self.assertTrue(report["ok"])
        statuses = {c["name"]: c["status"] for c in report["checks"]}
        self.assertEqual(statuses["node"], "warn")
        self.assertEqual(statuses["gcc"], "warn")
        text = dev_setup.format_report(report)
        self.assertIn("[WARN] node", text)
        self.assertIn("Result: PASS", text)
        json.dumps(report)  # structured report must stay serialisable

    def test_required_failure_blocks_ok_and_formats_fail(self):
        report = dev_setup.collect_report(
            ROOT, which=lambda name: None,
            runner=lambda argv, **kw: FakeProc(1, stdout="[]"),
            version_info=(3, 9, 0),
        )
        self.assertFalse(report["ok"])
        self.assertIn("Result: FAIL", dev_setup.format_report(report))

    def test_real_end_to_end_run_passes(self):
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "dev_setup.py"),
             "--json"],
            capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        report = json.loads(proc.stdout)
        self.assertTrue(report["ok"])
        names = [c["name"] for c in report["checks"]]
        self.assertEqual(
            names,
            ["python", "node", "gcc", "smoke-check", "smoke-simulate"],
        )


class QuickstartTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = (ROOT / "docs" / "QUICKSTART.md").read_text()

    def test_promised_commands_are_present(self):
        for command in [
            "python3 scripts/dev_setup.py",
            "python3 -m whole check examples/clinic.whole",
            "python3 -m whole simulate examples/clinic.whole",
            "python3 -m whole check examples/broken.whole",
            "python3 -m whole build examples/clinic.whole",
            "python3 -m unittest tests.test_checker "
            "tests.test_rc4_contributor",
            "python3 -m unittest discover -s tests",
        ]:
            self.assertIn(command, self.text)

    def test_points_at_gallery_tutorial_and_seed_issues(self):
        for target in ["examples/README.md", "docs/TUTORIAL.md",
                       ".github/GOOD_FIRST_ISSUES.md", "CONTRIBUTING.md"]:
            self.assertIn(target, self.text)
            self.assertTrue((ROOT / target).is_file(), target)


class GalleryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = (ROOT / "examples" / "README.md").read_text()

    def test_gallery_lists_exactly_the_examples_on_disk(self):
        listed = re.findall(r"^\| `([a-z0-9-]+\.whole)` \|",
                            self.text, flags=re.MULTILINE)
        on_disk = sorted(p.name for p in (ROOT / "examples").glob("*.whole"))
        self.assertEqual(sorted(listed), on_disk)
        self.assertEqual(len(listed), len(set(listed)), "duplicate rows")

    def test_each_row_has_counts_and_commands_section_exists(self):
        rows = [line for line in self.text.splitlines()
                if re.match(r"\| `[a-z0-9-]+\.whole` \|", line)]
        for row in rows:
            cells = [c.strip() for c in row.strip().strip("|").split("|")]
            self.assertEqual(len(cells), 6, row)
            self.assertTrue(cells[1].isdigit(), row)   # nodes
            self.assertTrue(cells[2].isdigit(), row)   # ops
            self.assertIn("error", cells[3], row)      # check result
            self.assertTrue(cells[5], row)             # what it proves
        self.assertIn("python3 -m whole check examples/", self.text)
        self.assertIn("python3 -m whole simulate examples/", self.text)


class GoodFirstIssuesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = (ROOT / ".github" / "GOOD_FIRST_ISSUES.md").read_text()

    def test_at_least_ten_seed_issues_each_fully_scoped(self):
        sections = re.split(r"^## (GFI-\d+):", self.text,
                            flags=re.MULTILINE)[1:]
        pairs = list(zip(sections[::2], sections[1::2]))
        self.assertGreaterEqual(len(pairs), 10)
        ids = [gfi for gfi, _ in pairs]
        self.assertEqual(len(ids), len(set(ids)), "duplicate GFI ids")
        for gfi, body in pairs:
            for label in ["**Source:**", "**Scope:**", "**Files:**",
                          "**Acceptance test:**"]:
                self.assertIn(label, body, "{} missing {}".format(gfi, label))

    def test_grounded_in_documented_gaps(self):
        for source in ["benchmark/CROWNRY-GAPS.md",
                       "benchmark/LVNCHESS-GAPS.md",
                       "docs/FAQ.md"]:
            self.assertIn(source, self.text)


if __name__ == "__main__":
    unittest.main()
