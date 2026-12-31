"""whole context: an agent never loads the whole product for one job."""
import json
import os
import unittest

from whole.parser import parse
from whole.context import context_map, context_slice, context_json

ROOT = os.path.join(os.path.dirname(__file__), "..")


def load(name):
    with open(os.path.join(ROOT, "examples", name), encoding="utf-8") as f:
        source = f.read()
    return source, parse(source)


class MapTest(unittest.TestCase):
    def test_crownry_map_is_small(self):
        source, graph = load("crownry.whole")
        self.assertEqual(len(graph["nodes"]), 106)
        text = context_map(graph, source=source,
                           file_label="examples/crownry.whole")
        # Exact measured size at introduction: 2,889 chars for a
        # 48,092-char product. Bound leaves headroom, still >12x smaller.
        self.assertLessEqual(len(text), 4000)
        self.assertLess(len(text), len(source) // 10)
        self.assertIn("106 nodes", text)
        self.assertIn("checker 0 error(s)", text)
        self.assertIn("operation PayTrainingFee", text)
        self.assertIn("entity Enrollment", text)

    def test_map_budget_omission_is_explicit(self):
        source, graph = load("crownry.whole")
        text = context_map(graph, source=source, budget=1000,
                           file_label="examples/crownry.whole")
        self.assertLessEqual(len(text), 1000)
        self.assertIn("omitted", text)
        self.assertIn("whole context examples/crownry.whole --node", text)


class SliceTest(unittest.TestCase):
    def test_slice_has_dependencies_and_excludes_unrelated(self):
        source, graph = load("crownry.whole")
        text = context_slice(graph, "PayTrainingFee", source=source,
                             file_label="examples/crownry.whole")
        self.assertIn("operation PayTrainingFee {", text)
        self.assertIn("actor Sponsor", text)
        self.assertIn("entity Enrollment {", text)
        self.assertIn("entity FeePayment {", text)
        # Governance pointing at the operation is included.
        self.assertIn("consent SponsorFeeMandate", text)
        # Unrelated nodes never load.
        self.assertNotIn("RegisterTrainee", text)
        self.assertNotIn("entity Cohort", text)
        self.assertLess(len(text), len(source) // 10)

    def test_landing_slice(self):
        source, graph = load("landing.whole")
        text = context_slice(graph, "Join", source=source,
                             file_label="examples/landing.whole")
        self.assertIn("operation Join {", text)
        self.assertIn("actor Visitor", text)
        self.assertIn("entity Signup {", text)
        self.assertNotIn("design PageDesign", text)

    def test_slice_budget_omission_is_explicit(self):
        source, graph = load("crownry.whole")
        text = context_slice(graph, "PayTrainingFee", source=source,
                             budget=1200,
                             file_label="examples/crownry.whole")
        self.assertLessEqual(len(text), 1200)
        self.assertIn("operation PayTrainingFee {", text)
        self.assertIn("omitted over budget 1200", text)
        self.assertIn("entity Enrollment", text)  # named as omitted
        self.assertIn(
            "fetch each: whole context examples/crownry.whole --node",
            text)

    def test_unknown_node_names_known_nodes(self):
        source, graph = load("landing.whole")
        with self.assertRaises(KeyError):
            context_slice(graph, "Nope", source=source)


class JsonTest(unittest.TestCase):
    def test_map_json_parses(self):
        source, graph = load("crownry.whole")
        payload = json.loads(context_json(
            graph, source=source, file_label="examples/crownry.whole"))
        self.assertEqual(payload["node_count"], 106)
        self.assertEqual(payload["checker"]["errors"], 0)
        self.assertEqual(len(payload["nodes"]), 106)

    def test_slice_json_parses_with_budget_omissions(self):
        source, graph = load("crownry.whole")
        text = context_json(graph, name="PayTrainingFee", source=source,
                            budget=1500,
                            file_label="examples/crownry.whole")
        payload = json.loads(text)
        self.assertEqual(payload["node"]["name"], "PayTrainingFee")
        self.assertTrue(payload["omitted"])
        for omitted in payload["omitted"]:
            self.assertIn("--node " + omitted["name"], omitted["fetch"])


if __name__ == "__main__":
    unittest.main()
