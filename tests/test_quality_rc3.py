"""Lane 6 (rc3 quality): accessibility regression + coverage-targeted
branch tests.

Accessibility: the surfaces Lane 6 owns (playground, docs site,
demo) must audit with zero findings under
``whole.resilience.accessibility_audit`` -- before rc3 the
playground had 4 warnings and the docs template 3 (missing
landmarks, orphan label, no focus style, no skip link), and one
built docs page (rfc-template) had two <h1>s.  The remaining
generated-HTML findings belong to other lanes' modules
(generator/runtime/skins_gallery) and are reported, not pinned,
here so fixing them does not break this file.

Coverage: the quality gate's bounded subset workload
(``whole.quality.default_workload`` over CORE_MODULES) measured
38.1% in a fresh process at rc3 start, weakest runtime (18.9%),
primitives (31.0%), depth (33.8%) and query (42.8%).  The tests
below target uncovered branches of primitives/depth/query/typed
(plus the audit and coverage machinery itself) with real
assertions, so running them measurably raises coverage of those
modules; see the lane report for before/after numbers and method.
"""
import importlib.util
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole import demo, depth, docs_site, playground, primitives, query
from whole import resilience as R
from whole import typed
from whole.parser import ParseError, parse
from whole.quality import (CORE_MODULES, default_workload,
                           executable_lines, measure_coverage)

ROOT = os.path.join(os.path.dirname(__file__), "..")


def audit_codes(page, surface="test"):
    audit = R.accessibility_audit(page, surface=surface)
    return audit, [f["code"] for f in audit["findings"]]


GOOD_PAGE = (
    "<!DOCTYPE html><html lang='en'><head>"
    "<meta charset='utf-8'>"
    "<meta name='viewport' content='width=device-width, initial-scale=1'>"
    "<title>Good page</title><style>"
    ":root{--bg:#FFFFFF;--ink:#111212}"
    "body{background:#FFFFFF;color:#111212}"
    ":focus-visible{outline:3px solid #111212}"
    "</style></head><body>"
    "<a href='#main'>Skip to main content</a>"
    "<header><nav aria-label='Main'><a href='/'>Home</a></nav></header>"
    "<main id='main' tabindex='-1'><h1>Good</h1>{body}</main>"
    "<footer>Done</footer></body></html>")


def good_page(body):
    return GOOD_PAGE.replace("{body}", body)


class TestOwnedSurfacesAccessible(unittest.TestCase):
    def assert_clean(self, page, surface):
        audit, _ = audit_codes(page, surface)
        self.assertEqual(audit["findings"], [],
                         f"{surface}: {audit['findings']}")
        self.assertTrue(audit["ok"])

    def test_playground_page_clean(self):
        self.assert_clean(playground._page(), "playground")

    def test_docs_template_clean(self):
        self.assert_clean(
            docs_site._page(
                "Index",
                "<h1>Whole <span>docs</span></h1><p>Start here.</p>",
                '<a href="index.html">Index</a>'),
            "docs")

    def test_built_docs_pages_all_clean(self):
        with tempfile.TemporaryDirectory() as tmp:
            written = docs_site.build_docs(tmp, root=ROOT)
            self.assertGreater(len(written), 10)
            for path in written:
                with open(path, encoding="utf-8") as handle:
                    self.assert_clean(handle.read(),
                                      os.path.basename(path))

    def test_demo_pages_clean(self):
        pages = {
            "demo_landing": demo.render_landing(),
            "demo_tour": demo.render_tour(),
            "demo_examples": demo.render_examples_index(),
            "demo_registry": demo.render_registry([{
                "name": "booking", "version": "1.0.0",
                "description": "Booking capability.",
                "provides": {"entities": ["Booking"]}}]),
            "demo_refusal": demo.render_refusal("broken", [{
                "code": "W001", "severity": "error",
                "node": "product:X", "message": "missing scope",
                "impact": ["refused"], "repair": "declare it"}]),
            "demo_not_found": demo.render_not_found("/nope"),
        }
        for surface, page in pages.items():
            self.assert_clean(page, surface)

    def test_audit_generated_html_owned_surfaces_clean(self):
        report = R.audit_generated_html()
        for surface in ("playground", "docs", "demo_landing",
                        "demo_tour", "demo_examples", "demo_registry",
                        "demo_refusal", "demo_not_found"):
            self.assertIn(surface, report["surfaces"])
            self.assertEqual(
                report["surfaces"][surface]["findings"], [],
                f"{surface}: {report['surfaces'][surface]['findings']}")

    def test_docs_markdown_outline_rules(self):
        html = docs_site.markdown_to_html(
            "# One\n\n### Skipped\n\n# Two\n\n## Skipped\n\n"
            "| A | B |\n|---|---|\n| 1 | 2 |\n")
        self.assertEqual(html.count("<h1"), 1)
        self.assertIn('<h2 id="skipped">Skipped</h2>', html)
        self.assertIn('<h2 id="two">Two</h2>', html)
        self.assertIn('<h2 id="skipped-2">Skipped</h2>', html)
        self.assertIn('<th scope="col">A</th>', html)


class TestAccessibilityAuditBranches(unittest.TestCase):
    def test_good_page_has_no_findings(self):
        audit, _ = audit_codes(good_page("<p>Hi</p>"))
        self.assertEqual(audit["findings"], [])

    def test_empty_document(self):
        for payload in ("", "   ", None, 42):
            audit = R.accessibility_audit(payload)
            self.assertFalse(audit["ok"])
            self.assertEqual(audit["error_count"], 1)

    def test_aria_labelledby_multi_id(self):
        good = good_page((
            "<span id='a'>First</span> <span id='b'>name</span>"
            "<input id='n' aria-labelledby='a b'>"
            "<button aria-labelledby='a b'></button>"))
        _, codes = audit_codes(good)
        self.assertNotIn("A010", codes)
        self.assertNotIn("A013", codes)
        dangling = good_page((
            "<input id='n' aria-labelledby='a missing'>"
            "<a href='/x' aria-labelledby='missing'></a>"))
        _, codes = audit_codes(dangling)
        self.assertIn("A010", codes)
        self.assertIn("A013", codes)

    def test_img_alt_names_wrapping_link(self):
        page = good_page("<a href='/home'><img src='h.png' alt='Home'></a>")
        _, codes = audit_codes(page)
        self.assertNotIn("A013", codes)
        self.assertNotIn("A011", codes)

    def test_label_nested_in_heading(self):
        page = good_page((
            "<h2><label for='src'>Source</label></h2>"
            "<textarea id='src'></textarea>"))
        audit, _ = audit_codes(page)
        self.assertEqual(audit["findings"], [])

    def test_skip_link_must_resolve_to_main(self):
        dangling = good_page("<p>x</p>").replace(
            "href='#main'", "href='#nowhere'")
        _, codes = audit_codes(dangling)
        self.assertIn("A017", codes)
        elsewhere = good_page("<p id='other'>x</p>").replace(
            "href='#main'", "href='#other'")
        audit, codes = audit_codes(elsewhere)
        self.assertIn("A017", codes)
        self.assertIn("does not land on <main>",
                      audit["findings"][-1]["message"]
                      if audit["findings"] else "")

    def test_viewport_zoom_and_lang_validity(self):
        zoom = good_page("<p>x</p>").replace(
            "initial-scale=1", "initial-scale=1, user-scalable=no")
        _, codes = audit_codes(zoom)
        self.assertIn("A005", codes)
        bad_lang = good_page("<p>x</p>").replace(
            "lang='en'", "lang='123'")
        _, codes = audit_codes(bad_lang)
        self.assertIn("A003", codes)

    def test_focus_style_must_be_real_css(self):
        comment_only = good_page("<p>x</p>").replace(
            ":focus-visible{outline:3px solid #111212}",
            "/* :focus-visible{outline:3px solid red} */")
        _, codes = audit_codes(comment_only)
        self.assertIn("A015", codes)
        removed = good_page("<p>x</p>").replace(
            ":focus-visible{outline:3px solid #111212}",
            "a:focus{outline:none}")
        audit, codes = audit_codes(removed)
        self.assertIn("A015", codes)
        self.assertTrue(any(f["severity"] == "error"
                            for f in audit["findings"]
                            if f["code"] == "A015"))

    def test_contrast_tokens(self):
        self.assertAlmostEqual(R.contrast_ratio("#000", "#FFF"), 21.0,
                               places=1)
        self.assertIsNone(R.contrast_ratio("red", "#FFF"))
        low = good_page("<p>x</p>").replace(
            "--ink:#111212", "--ink:#EEEEEE")
        _, codes = audit_codes(low)
        self.assertIn("A018", codes)


class TestCoverageMachinery(unittest.TestCase):
    def test_executable_lines_excludes_docstring_and_comments(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "mod.py")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write('"""doc\nmore"""\n# comment\nx = 1\n\n'
                             "def f():\n    return x + 1\n")
            self.assertEqual(sorted(executable_lines(path)), [4, 6, 7])

    def test_measure_coverage_on_temp_module(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "mod.py")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("def f(flag):\n"
                             "    if flag:\n"
                             "        return 1\n"
                             "    return 2\n")
            def run():
                spec = importlib.util.spec_from_file_location(
                    "rc3_mod", path)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                return module.f(True)

            report = measure_coverage(run, paths=[path])
            self.assertEqual(report["result"], 1)
            entry = report["modules"]["mod"]
            self.assertEqual(entry["executable"], 4)
            self.assertEqual(entry["covered"], 3)
            self.assertEqual(entry["missed"], [4])

    def test_default_workload_core_coverage_sane(self):
        # In-process floor: module-level lines of already-imported
        # core modules read as missed, so this is a floor, not the
        # fresh-process quality-gate number (38.1% at rc3 start).
        report = measure_coverage(lambda: default_workload())
        self.assertEqual(set(report["modules"]), set(CORE_MODULES))
        self.assertGreater(report["total"]["pct"], 20.0)
        self.assertLess(report["total"]["pct"], 90.0)
        for entry in report["modules"].values():
            self.assertEqual(entry["covered"] + len(entry["missed"]),
                             entry["executable"])


class TestPrimitivesBranches(unittest.TestCase):
    def test_expression_evaluation(self):
        ev = primitives.evaluate_expression
        self.assertEqual(ev("1 + 2 * 3 - 4 / 2"), 5)
        self.assertTrue(ev("seats > 0 and not full",
                           {"seats": 2, "full": False}))
        self.assertTrue(ev("status in [active, paused]",
                           {"status": "active"}))
        self.assertTrue(ev('name = "Ada" and age >= 18',
                           {"name": "Ada", "age": 20}))
        self.assertEqual(primitives.expression_references("a + b.c * 2"),
                         ["a", "b.c"])
        for bad in ("1 / 0", "missing > 1", "1 +"):
            with self.assertRaises(primitives.PrimitiveError) as ctx:
                ev(bad, {})
            self.assertEqual(ctx.exception.diagnostic["code"], "W031")

    def test_validate_expression(self):
        self.assertEqual(
            primitives.validate_expression("status = active",
                                           {"status"}), [])
        diags = primitives.validate_expression("missing > 1", {"seats"})
        self.assertEqual([d["code"] for d in diags], ["W031"])
        self.assertIn("missing", diags[0]["message"])

    def test_conditional_effects_and_guards(self):
        applicable = primitives.select_applicable_clauses(
            "create Order when total > 0; cancel Order unless paid",
            {"total": 5, "paid": True})
        self.assertEqual([c["base_clause"] for c in applicable],
                         ["create Order"])
        result = primitives.evaluate_conditional_effects(
            "create Order when missing > 0", {})
        self.assertEqual(result["applicable"], [])
        self.assertEqual(len(result["skipped"]), 1)
        self.assertEqual(result["diagnostics"][0]["code"], "W031")
        refused = primitives.check_guards("seats > 0", {"seats": 0})
        self.assertFalse(refused["ok"])
        self.assertEqual(refused["refusal"]["code"], "W031")
        ok = primitives.evaluate_guard(["seats > 0", "price >= 0"],
                                       {"seats": 1, "price": 3})
        self.assertTrue(ok["ok"])

    def test_enum_branches(self):
        self.assertEqual(
            primitives.parse_enum_spec("Enum[win, draw, loss]")["values"],
            ["win", "draw", "loss"])
        with self.assertRaises(primitives.PrimitiveError):
            primitives.parse_enum_spec("Enum[win, win]")
        result = primitives.enum_exhaustiveness("Enum[win, draw]",
                                                ["win"])
        self.assertFalse(result["ok"])
        self.assertEqual(result["missing"], ["draw"])
        spec = primitives.parse_typed_field_spec(
            "email: Email unique required")
        self.assertEqual(spec["type"], "Email")
        self.assertEqual(spec["modifiers"], ["unique", "required"])

    def test_datetime_duration_recurrence(self):
        moment = primitives.parse_datetime("2026-12-31T10:00:00+01:00")
        self.assertEqual(moment.hour, 10)
        self.assertFalse(primitives.validate_datetime("31/12/2026")["ok"])
        self.assertEqual(
            primitives.parse_duration("2h 30m").total_seconds(), 9000)
        self.assertEqual(primitives.parse_duration("P14D").days, 14)
        self.assertEqual(
            primitives.add_duration("2026-12-31", "14d").date().isoformat(),
            "2027-01-14")
        self.assertEqual(primitives.age_on("2000-06-15", "2026-06-14"),
                         25)
        weekly = primitives.expand_recurrence(
            "weekly:Mon,Wed", "2027-01-04", "2027-01-31")
        self.assertEqual([d.isoformat() for d in weekly[:3]],
                         ["2027-01-04", "2027-01-06", "2027-01-11"])
        monthly = primitives.expand_recurrence(
            "monthly:last", "2027-01-01", "2027-03-31")
        self.assertEqual([d.isoformat() for d in monthly],
                         ["2027-01-31", "2027-02-28", "2027-03-31"])
        self.assertFalse(primitives.validate_recurrence("fortnightly")
                         ["ok"])
        capped = primitives.expand_recurrence_result(
            "daily", "2027-01-01", "2028-12-31", cap=10)
        self.assertEqual(len(capped["occurrences"]), 10)
        self.assertTrue(capped["truncated"])

    def test_file_policy_and_store(self):
        self.assertNotIn("/", primitives.safe_filename("a/b/../c d.pdf"))
        self.assertEqual(primitives.safe_filename(""), "file")
        ok = primitives.validate_file_metadata(
            {"name": "a.pdf", "size": 100,
             "mime_type": "application/pdf"},
            {"max_size": 1000, "allowed_types": ["application/pdf"]})
        self.assertTrue(ok["ok"])
        bad = primitives.validate_file_metadata(
            {"name": "a.exe", "size": 99999,
             "mime_type": "application/x-msdownload"},
            {"max_size": 1000, "allowed_types": ["application/pdf"]})
        self.assertFalse(bad["ok"])
        self.assertTrue(all(d["code"] == "W035"
                            for d in bad["diagnostics"]))
        with tempfile.TemporaryDirectory() as tmp:
            stored = primitives.store_file(tmp, b"hello", "note.txt",
                                           "text/plain")
            self.assertEqual(stored["size"], 5)
            again = primitives.store_file(tmp, b"hello", "note.txt",
                                          "text/plain")
            self.assertTrue(again["deduplicated"])
            meta = primitives.retrieve_file_metadata(tmp,
                                                     stored["sha256"])
            self.assertEqual(meta["name"], "note.txt")


SHOP_SOURCE = """
product Shop {
  outcome: "x"
  targets: [web]
}
actor Member
entity Account {
  fields: [code: Text unique required, balance: Money, credits: Money, debits: Money, status: Status]
  lifecycle: [active, closed]
  invariant: "balance equals credits minus debits"
  privacy: "owner only"
}
workflow ConfirmFlow {
  trigger: "paid"
  steps: [Confirm, Notify]
  retry: "2 attempts"
  failure: "tell member"
  compensation: [Refund]
}
budget Ops {
  metric: "operations per day"
  limit: "2"
}
budget Lat {
  metric: "operation latency"
  limit: "200ms"
}
"""


class TestDepthBranches(unittest.TestCase):
    def test_where_matching(self):
        conditions = depth.parse_where("sku = sku and status = active")
        self.assertEqual(conditions,
                         [("sku", "sku"), ("status", "active")])
        base, where = depth.strip_where(
            "decrement Item.stock by quantity where sku = sku")
        self.assertEqual(base, "decrement Item.stock by quantity")
        self.assertEqual(where, [("sku", "sku")])
        self.assertTrue(depth.match_where(
            {"sku": "A", "status": "active"}, conditions, {"sku": "A"}))
        self.assertEqual(
            depth.select_target([{"sku": "A"}, {"sku": "B"}],
                                depth.parse_where("sku = B")),
            {"sku": "B"})
        self.assertIsNone(depth.select_target(
            [{"sku": "A"}], depth.parse_where("sku = Z")))
        with self.assertRaises(ValueError):
            depth.select_target([{"sku": "A"}, {"sku": "A"}],
                                depth.parse_where("sku = A"))

    def test_lifecycle_and_invariants(self):
        graph = parse(SHOP_SOURCE)
        entity = next(n for n in graph["nodes"]
                      if n["kind"] == "entity")
        self.assertEqual(depth.lifecycle(entity), ["active", "closed"])
        self.assertTrue(depth.legal_transition(entity, "active",
                                               "closed"))
        self.assertFalse(depth.legal_transition(entity, "closed",
                                                "active"))
        ok, reason = depth.transition_reason(entity, "closed", "active")
        self.assertFalse(ok)
        self.assertIn("backwards", reason)
        self.assertEqual(depth.required_fields(entity), ["code"])
        violations = depth.check_depth_invariants(
            entity, {"code": "A1", "balance": 50, "credits": 100,
                     "debits": 30, "status": "active"})
        self.assertEqual([v["kind"] for v in violations], ["balance"])
        self.assertEqual(violations[0]["expected"], 70.0)
        violations = depth.check_depth_invariants(
            entity, {"balance": 70, "credits": 100, "debits": 30})
        self.assertEqual([v["kind"] for v in violations], ["required"])
        violations = depth.check_depth_invariants(
            entity, {"code": "A1", "status": "active"},
            from_status="closed")
        self.assertEqual([v["kind"] for v in violations],
                         ["transition"])

    def test_workflow_retry_failure_and_budgets(self):
        graph = parse(SHOP_SOURCE)
        calls = []

        def flaky(name, inputs):
            calls.append(name)
            if name == "Notify" and calls.count("Notify") < 2:
                raise RuntimeError("flaky")
            return {"ok": True}

        result = depth.run_workflow(graph, "ConfirmFlow", flaky)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(calls, ["Confirm", "Notify", "Notify"])

        def down(name, inputs):
            raise RuntimeError("down")

        result = depth.run_workflow(graph, "ConfirmFlow", down)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(
            [s["step"] for s in result["compensation_steps"]],
            ["Refund"])
        with self.assertRaises(ValueError):
            depth.run_workflow(graph, "Nope", flaky)

        tracker = depth.BudgetTracker(graph)
        for _ in range(3):
            tracker.record("Book", latency_ms=500)
        diags = tracker.check()
        self.assertEqual([d["code"] for d in diags], ["W020", "W020"])


class TestQueryTypedParserBranches(unittest.TestCase):
    def test_elo_and_computed(self):
        self.assertEqual(query.elo_expected(1200, 1200), 0.5)
        self.assertEqual(round(query.elo_update(1200, 1200, 1), 1),
                         1216.0)
        self.assertEqual(round(query.elo_update(1200, 1200, 0), 1),
                         1184.0)
        entity = {"name": "Line", "kind": "entity",
                  "fields": {"fields": ["price", "quantity", "total"],
                             "computed": ["total = price * quantity"]},
                  "field_types": {"total": "Money"}}
        self.assertEqual(
            query.evaluate_computed(entity, {"price": 3, "quantity": 4},
                                    {}, None),
            {"total": 12})
        self.assertEqual(
            query.evaluate_record(entity, {"price": 3, "quantity": 4},
                                  {})["total"], 12)

    def test_view_group_aggregate_sort(self):
        view = {"name": "V", "fields": {
            "entity": "Match", "filter": "status = confirmed",
            "group_by": ["white"],
            "aggregate": ["count as games", "sum(score) as points"],
            "sort": ["points desc"], "empty": "none"}}
        rows = query.evaluate_view(view, [
            {"white": "Ada", "score": 3, "status": "confirmed"},
            {"white": "Bo", "score": 1, "status": "confirmed"},
            {"white": "Bo", "score": 9, "status": "pending"}])
        self.assertEqual(rows, [{"white": "Ada", "games": 1,
                                 "points": 3},
                                {"white": "Bo", "games": 1,
                                 "points": 1}])
        empty = query.evaluate_view_result(view, [])
        self.assertTrue(empty["empty"])
        self.assertEqual(empty["total"], 0)

    def test_composite_and_swiss(self):
        entity = {"name": "Entry", "kind": "entity", "fields": {
            "fields": ["member", "tournament", "status", "fee_paid",
                       "fee_due"],
            "invariant": ["composite: distinct [member, tournament] "
                          "where status in [entered]; "
                          "bounded fee_paid <= fee_due"]}}
        violations = query.enforce_composite(
            entity,
            {"member": "Ada", "tournament": "T1", "status": "entered",
             "fee_paid": 10, "fee_due": 5},
            [{"member": "Ada", "tournament": "T1", "status": "entered",
              "fee_paid": 5, "fee_due": 5}])
        self.assertEqual([v["kind"] for v in violations],
                         ["unique", "quantity"])
        result = query.swiss_pairings([
            {"id": "a", "score": 2}, {"id": "b", "score": 2},
            {"id": "c", "score": 1}])
        self.assertEqual(result["bye"], "c")
        self.assertEqual(len(result["pairings"]), 1)
        self.assertFalse(result["pairings"][0]["rematch"])

    def test_typed_and_parser(self):
        self.assertEqual(
            [typed.canonical_type(name) for name in
             ("string", "int", "money", "Email", "Nope")],
            ["Text", "Integer", "Money", "Email", None])
        with self.assertRaises(ParseError) as ctx:
            parse("entity {")
        diag = ctx.exception.diagnostic()
        self.assertEqual(diag["code"], "W000")
        self.assertTrue(diag["repair"])


if __name__ == "__main__":
    unittest.main()
