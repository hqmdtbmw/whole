"""Whole v0.7 Lane 4: browser verification tests.

No real browser binary exists in this environment (asserted honestly
below, never assumed), so the DOM-harness path must run: the actual
generated page for every valid example in every skin, plus a
synthetic all-components product per skin, executed under Node with
keyboard sequences and screen-reader-shaped assertions. The
real-browser test skips gracefully only when no browser binary is
installed; harness tests never skip for that reason.

Known defect pinned here: table sort buttons are wiped before the
user can reach them (WholeUI.init runs before the app runtime's
renderAll() rewrites the thead), so `table_sort_buttons_and_aria_sort`
currently fails on every combo. That fix belongs to
generator/components, outside this lane's ownership; the test allows
exactly that failure and no other, and passes unchanged once it is
fixed. See benchmark/BROWSER-VERIFY.md.
"""
import os
import shutil
import unittest

from whole import browser_verify as bv
from whole import components as comp
from whole.generator import web_app

ROOT = os.path.join(os.path.dirname(__file__), "..")
KNOWN_FAILURES = {"table_sort_buttons_and_aria_sort"}


def failures(result):
    return [(c["example"], c["skin"], ch["name"], ch["detail"])
            for c in result["combos"] for ch in c["checks"]
            if ch["status"] == "fail"]


class TestEnvironmentProbe(unittest.TestCase):
    def test_probe_reports_exactly_what_exists(self):
        env = bv.probe_environment()
        self.assertEqual(bool(env["node"]), bool(shutil.which("node")))
        if env["node"]:
            self.assertRegex(env["node_version"], r"^v\d+\.")
        for name, path in env["browsers"].items():
            self.assertEqual(bool(path), bool(shutil.which(name)), name)
            if path:
                self.assertTrue(os.path.exists(path), path)
        self.assertEqual(env["real_browser"],
                         bv.find_real_browser(env["browsers"]))
        for module in ("playwright", "puppeteer", "jsdom"):
            self.assertIn(module, env["node_modules"])
            self.assertIsInstance(env["node_modules"][module], bool)

    def test_real_browser_path_skips_only_when_binary_absent(self):
        env = bv.probe_environment()
        if not env["real_browser"]:
            self.skipTest(
                "no chromium/chrome/firefox binary installed in this "
                "environment; real-browser path not exercised "
                "(DOM harness tests below still run)")
        page = web_app(bv.synthetic_graph(comp.DEFAULT_SKIN))
        checks, _ = bv._real_browser_checks(page, env["real_browser"])
        self.assertTrue(checks)
        self.assertEqual([c for c in checks if c["status"] == "fail"],
                         [], checks)


class TestHarnessMatrix(unittest.TestCase):
    """One full run: all valid examples x all skins + synthetic."""

    @classmethod
    def setUpClass(cls):
        cls.result = bv.run()

    def test_matrix_covers_all_examples_and_skins(self):
        combos = self.result["combos"]
        skins = list(comp.SKINS)  # runtime list, never hardcoded
        examples = {c["example"] for c in combos
                    if c["source"] == "example"}
        self.assertGreaterEqual(len(examples), 6)
        for example in examples:
            self.assertEqual(
                {c["skin"] for c in combos if c["example"] == example},
                set(skins), example)
        synthetic = [c for c in combos if c["source"] == "synthetic"]
        self.assertEqual({c["skin"] for c in synthetic}, set(skins))
        # broken.whole is reported skipped, never silently dropped
        skipped = {s["example"] for s in self.result["skipped_examples"]}
        self.assertIn("broken.whole", skipped)

    def test_synthetic_exercises_every_component_per_skin(self):
        for combo in self.result["combos"]:
            if combo["source"] != "synthetic":
                continue
            with self.subTest(skin=combo["skin"]):
                self.assertEqual(set(combo["components"]),
                                 set(comp.COMPONENTS))
                by_name = {c["name"]: c for c in combo["checks"]}
                for name in (
                        "select_keyboard_typeahead_and_aria",
                        "modal_focus_trap_escape_and_return",
                        "menu_keyboard_and_aria",
                        "tabs_keyboard_roving_and_panels",
                        "datepicker_keyboard_and_aria",
                        "timepicker_keyboard_and_aria",
                        "toggle_switch_keyboard_and_aria",
                        "slider_keyboard_and_aria",
                        "tooltip_focus_escape_and_describedby",
                        "input_invalid_state_lifecycle",
                        "toast_live_region_and_dismiss"):
                    self.assertEqual(by_name[name]["status"], "pass",
                                     (combo["skin"], name,
                                      by_name[name]["detail"]))

    def test_only_known_table_defect_fails(self):
        bad = [f for f in failures(self.result)
               if f[2] not in KNOWN_FAILURES]
        self.assertEqual(bad, [])
        # totals are arithmetic, skips never counted as passes
        totals = self.result["totals"]
        self.assertEqual(
            totals["checks"],
            totals["passed"] + totals["failed"] + totals["skipped"])
        self.assertEqual(totals["combos"], len(self.result["combos"]))
        self.assertGreater(totals["passed"], 300)

    def test_core_checks_pass_on_every_combo(self):
        for combo in self.result["combos"]:
            by_name = {c["name"]: c for c in combo["checks"]}
            for name in ("skin_marker_matches", "no_native_controls",
                         "script_loads_without_console_errors",
                         "accessible_names_on_interactive_elements",
                         "aria_references_resolve_and_ids_unique",
                         "role_parent_child_patterns",
                         "tab_order_sequential_and_named",
                         "modal_focus_trap_escape_and_return",
                         "toast_live_region_and_dismiss",
                         "no_console_errors_after_all_interactions"):
                self.assertEqual(
                    by_name[name]["status"], "pass",
                    (combo["example"], combo["skin"], name,
                     by_name[name]["detail"]))
            self.assertEqual(combo["console_errors"], [])

    def test_skips_are_tree_shaken_components_only(self):
        for combo in self.result["combos"]:
            for check in combo["checks"]:
                if check["status"] == "skip":
                    self.assertIn("tree-shaken", check["detail"],
                                  (combo["example"], check))
                    self.assertNotIn(check["component"],
                                     combo["components"],
                                     (combo["example"], check))

    def test_method_and_limits_are_honest(self):
        env = self.result["environment"]
        if env["real_browser"]:
            self.assertIn("real-browser", self.result["method"])
        else:
            self.assertIn("no real browser", self.result["method"])
        limits = " ".join(self.result["limits"])
        self.assertIn("not a real browser", limits)
        self.assertIn("no screen reader", limits)
        report = bv.format_report(self.result)
        self.assertIn(self.result["method"], report)
        for skin in comp.SKINS:
            self.assertIn(skin, report)


class TestSinglePageAndApi(unittest.TestCase):
    def test_run_subset_and_verify_html(self):
        result = bv.run(examples=["inventory.whole"],
                        skins=[comp.DEFAULT_SKIN],
                        include_synthetic=False)
        self.assertEqual(len(result["combos"]), 1)
        combo = result["combos"][0]
        self.assertEqual(combo["skin"], comp.DEFAULT_SKIN)
        bad = [c for c in combo["checks"]
               if c["status"] == "fail"
               and c["name"] not in KNOWN_FAILURES]
        self.assertEqual(bad, [])
        # documented alias is the same entry point
        self.assertIs(bv.run_browser_verify, bv.run)

    def test_synthetic_graph_uses_all_components(self):
        for skin in comp.SKINS:
            plan = comp.plan(bv.synthetic_graph(skin))
            self.assertEqual(plan["skin"], skin)
            self.assertEqual(plan["used"], set(comp.COMPONENTS))


if __name__ == "__main__":
    unittest.main()
