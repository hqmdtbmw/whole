"""Generic lowering tests: three different product shapes, one generator."""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole.parser import parse, by_kind
from whole.checker import check, errors
from whole.generator import web_app, manifests, humanize, plural, guard_keys
from whole.simulator import simulate

ROOT = os.path.join(os.path.dirname(__file__), "..")
EXAMPLES = ["barbershop.whole", "inventory.whole", "clinic.whole"]


def load(name):
    with open(os.path.join(ROOT, "examples", name), encoding="utf-8") as f:
        return parse(f.read())


class TestGenericLowering(unittest.TestCase):
    def test_all_examples_check_clean(self):
        for name in EXAMPLES:
            with self.subTest(example=name):
                self.assertEqual(errors(check(load(name))), [])

    def test_web_app_is_generic_for_every_example(self):
        for name in EXAMPLES:
            with self.subTest(example=name):
                graph = load(name)
                page = web_app(graph)
                product = by_kind(graph, "product")[0]
                self.assertIn(product["name"], page)
                # actor selector, offline banner + queue, audit log
                for needle in ('id="actor"', "offline", "queue",
                               "Audit log", "localStorage",
                               "never double-booked"):
                    self.assertIn(needle, page)
                # every entity: section, add form, empty state
                for entity in by_kind(graph, "entity"):
                    self.assertIn(f'id="entity-{entity["name"]}"', page)
                    self.assertIn(f"No {plural(entity['name'])} yet", page)
                    for field in entity["fields"]["fields"]:
                        self.assertIn(f'data-input="{field}"', page)
                # every operation: executable form, label, failure text
                for op in by_kind(graph, "operation"):
                    self.assertIn(f'data-op-form="{op["name"]}"', page)
                    self.assertIn(humanize(op["name"]), page)
                    self.assertIn(str(op["fields"]["failure"]), page)
                    for field in op["fields"]["input"]:
                        self.assertIn(f'data-input="{field}"', page)
                # every journey: steps + branches rendered
                for journey in by_kind(graph, "journey"):
                    self.assertIn(str(journey["fields"]["empty"]), page)
                    self.assertIn(str(journey["fields"]["error"]), page)
                    self.assertIn(str(journey["fields"]["offline"]), page)
                # design tokens drive the UI
                design = by_kind(graph, "design")[0]["fields"]
                for token in ("background", "ink", "accent"):
                    self.assertIn(str(design[token]), page)

    def test_barbershop_legacy_markers_preserved(self):
        page = web_app(load("barbershop.whole"))
        for needle in ("Barbershop", "Book haircut", "No bookings yet",
                       "never double-booked", "offline", "Audit log"):
            self.assertIn(needle, page)

    def test_record_picker_inputs(self):
        # input named after an entity renders as a record select
        page = web_app(load("barbershop.whole"))
        self.assertIn('data-record-select="Booking"', page)
        page = web_app(load("clinic.whole"))
        self.assertIn('data-record-select="Patient"', page)
        self.assertIn('data-record-select="Appointment"', page)
        page = web_app(load("inventory.whole"))
        self.assertIn('data-record-select="Product"', page)
        self.assertIn('data-record-select="Order"', page)

    def test_rules_section_renders_consent_workflow_budget(self):
        page = web_app(load("inventory.whole"))
        for needle in ("consent AgentRestock", "workflow WeeklyCount",
                       "budget MonthlyStock", "policy Money"):
            self.assertIn(needle, page)
        page = web_app(load("clinic.whole"))
        self.assertIn("consent ShareRecords", page)
        self.assertIn("workflow DailyTriage", page)

    def test_duplicate_guard_derived_from_invariant(self):
        def op_and_entity(graph, op_name, entity_name):
            op = next(o for o in by_kind(graph, "operation")
                      if o["name"] == op_name)
            entity = next(e for e in by_kind(graph, "entity")
                          if e["name"] == entity_name)
            return guard_keys(op, entity)

        shop = load("barbershop.whole")
        # "no two ... overlap" -> full input combination
        self.assertEqual(op_and_entity(shop, "BookHaircut", "Booking"),
                         ["barber", "service", "slot"])
        inv = load("inventory.whole")
        # "sku is unique" -> the named field only
        self.assertEqual(op_and_entity(inv, "AddProduct", "Product"), ["sku"])
        # no uniqueness invariant -> repeats allowed
        self.assertIsNone(op_and_entity(inv, "SellItem", "Order"))
        clinic = load("clinic.whole")
        # "no duplicate ... phone" -> the named field only
        self.assertEqual(op_and_entity(clinic, "RegisterPatient", "Patient"),
                         ["phone"])

    def test_manifests_cover_every_operation(self):
        for name in EXAMPLES:
            with self.subTest(example=name):
                graph = load(name)
                m = manifests(graph)
                op_names = {o["name"] for o in by_kind(graph, "operation")}
                self.assertEqual({t["name"] for t in m["mcp_tools"]}, op_names)
                self.assertEqual({a["operation"] for a in m["api"]}, op_names)
                for tool in m["mcp_tools"]:
                    self.assertEqual(tool["input_schema"]["required"],
                                     tool["input"])
                    self.assertTrue(tool["actor"] and tool["failure"])

    def test_simulation_passes_for_every_example(self):
        for name in EXAMPLES:
            with self.subTest(example=name):
                results = simulate(load(name))
                self.assertTrue(results)
                self.assertTrue(all(r["passed"] for r in results), results)
                for r in results:
                    self.assertEqual(set(r), {"scenario", "passed", "detail"})

    def test_simulation_exercises_guard_and_cancel(self):
        scenarios = [r["scenario"] for r in simulate(load("barbershop.whole"))]
        self.assertTrue(any("duplicate rejected" in s for s in scenarios))
        self.assertTrue(any("frees" in s for s in scenarios))
        scenarios = [r["scenario"] for r in simulate(load("inventory.whole"))]
        self.assertTrue(any("repeat allowed" in s for s in scenarios))

    def test_graph_text_is_escaped(self):
        graph = parse(
            'product Evil {\n'
            '  outcome: "<script>alert(1)</script>"\n'
            '  targets: [web]\n}\n'
            'actor User\n'
            'entity Thing {\n'
            '  fields: [name, status]\n'
            '  lifecycle: [open, cancelled]\n'
            '  invariant: "no two things overlap"\n'
            '  privacy: "<img src=x onerror=alert(1)>"\n}\n'
            'operation MakeThing {\n'
            '  actor: User\n'
            '  input: [name]\n'
            '  effect: "create Thing with status open"\n'
            '  failure: "</script><script>alert(2)</script>"\n}\n'
            'journey Go {\n'
            '  steps: [MakeThing]\n'
            '  empty: "none"\n  error: "bad"\n  offline: "queued"\n}\n'
            'design D {\n'
            '  palette: "plain"\n  type: "plain"\n  voice: "plain"\n'
            '  motion: "plain"\n'
            '  background: "red;}</style><script>alert(3)</script>"\n}\n'
            'surface S {\n  journeys: [Go]\n  design: D\n}\n')
        page = web_app(graph)
        self.assertNotIn("<script>alert", page)
        self.assertNotIn("<img src=x", page)
        self.assertNotIn("red;}</style>", page)
        # one executable script (the app) + one JSON-LD data block
        self.assertEqual(page.count("<script>"), 1)
        self.assertEqual(page.count(
            '<script type="application/ld+json">'), 1)
        self.assertEqual(page.count("</script>"), 2)

    @unittest.skipUnless(shutil.which("node"), "node not available")
    def test_generated_javascript_is_valid(self):
        for name in EXAMPLES:
            with self.subTest(example=name):
                page = web_app(load(name))
                script = re.search(r"<script>(.*)</script>", page, re.S).group(1)
                with tempfile.NamedTemporaryFile(
                        "w", suffix=".js", delete=False) as f:
                    f.write(script)
                    path = f.name
                try:
                    proc = subprocess.run(["node", "--check", path],
                                          capture_output=True, text=True)
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                finally:
                    os.unlink(path)


if __name__ == "__main__":
    unittest.main()
