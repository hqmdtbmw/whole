"""Performance + scale tests, rc2 Lane 5.

Pins the behaviour-preserving optimisations (candidate-reduced
parse_effect, single-pass typed specs, memoised canonical/humanize)
against the unoptimised typed.py derivations, plus the new memory
bounds, concurrent soak exactness, per-stage profiles and the
PERF-RC2 report renderer. Small scales only; the 1k/5k/10k numbers
live in benchmark/PERF-RC2.md from `python3 -m whole.perf`.
"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole import typed
from whole.checker import check
from whole.generator import (
    _canon_plain, _canon_refs, _typed_specs, guard_keys, humanize,
    manifests, parse_effect, plural, web_app,
)
from whole.parser import parse
from whole.perf import (
    V06_BASELINE, measure_memory, profile_stages, render_rc2_md,
    run_perf, runtime_soak, synthetic_source,
)


class ParseEffectEquivalenceTest(unittest.TestCase):
    """Candidate reduction must not change a single clause."""

    NAMES = ["Booking", "Barber", "Order", "Product", "order_line"]

    EFFECTS = [
        "create Booking with status confirmed",
        "create booking",                      # case-insensitive
        "create a new Barber",
        "create Spaceship",                    # undeclared: no clause
        "move Booking to cancelled",
        "move Spaceship to cancelled",
        "mark Booking confirmed",
        "cancel the Booking",
        "cancel Booking",
        "increment Product.stock by quantity",
        "decrement stock of Product by 2",
        "set Order.total to amount",
        "append note to Order.notes",
        "create Order; decrement Product.stock by quantity",
        "create Order and decrement Product.stock by quantity",
        "create order_line with status draft",
        "read Booking",                        # prose: no clause
        "notify the Barber about Booking",     # mentioned, no verb
        "",
        "   ",
        None,
    ]

    def test_clauses_match_typed_parse_effects(self):
        for effect in self.EFFECTS:
            with self.subTest(effect=effect):
                self.assertEqual(
                    parse_effect(effect, self.NAMES)["effects"],
                    typed.parse_effects(effect, self.NAMES))

    def test_no_entities_declared_takes_names_as_written(self):
        for effect in ("create Booking", "move Booking to done"):
            self.assertEqual(parse_effect(effect, [])["effects"],
                             typed.parse_effects(effect, []))
            self.assertTrue(parse_effect(effect, [])["effects"])

    def test_summary_fields(self):
        out = parse_effect("create Order; move Booking to confirmed",
                           self.NAMES)
        self.assertEqual(out["creates"], "Order")
        self.assertEqual(out["target"], "Booking")
        self.assertEqual(out["to_state"], "confirmed")

    def test_large_entity_list_still_exact(self):
        names = [f"Item{i}" for i in range(500)]
        effect = "create Item499 with status active"
        self.assertEqual(parse_effect(effect, names)["effects"],
                         typed.parse_effects(effect, names))
        self.assertEqual(
            parse_effect("create Item500", names)["effects"], [])


class TypedSpecsEquivalenceTest(unittest.TestCase):
    def test_one_pass_matches_typed_derivations(self):
        graph = parse(synthetic_source(200))
        entities = [n for n in graph["nodes"] if n["kind"] == "entity"]
        names = [e["name"] for e in entities]
        canon_cache = {}
        for entity in entities[:10]:
            got_names, got_types, got_mods = _typed_specs(
                entity, "fields", "field_types", "field_modifiers",
                names, canon_cache)
            self.assertEqual(got_names, typed.field_names(entity))
            self.assertEqual(got_types,
                             typed.field_types(entity, names))
            self.assertEqual(got_mods, typed.field_modifiers(entity))
        ops = [n for n in graph["nodes"] if n["kind"] == "operation"]
        for op in ops[:10]:
            got_names, got_types, _ = _typed_specs(
                op, "input", "input_types", "input_modifiers",
                names, canon_cache)
            self.assertEqual(got_names, typed.input_names(op))
            self.assertEqual(got_types, typed.input_types(op, names))

    def test_canon_caches_match_typed(self):
        refs = ["Booking", "Barber"]
        for type_name in ("Text", "money", "Booking", "booking",
                          "Spaceship", "List<Text>", "Enum[a, b]",
                          "", None):
            self.assertEqual(_canon_plain(type_name),
                             typed.canonical_type(type_name))
            self.assertEqual(_canon_refs(type_name, refs),
                             typed.canonical_type(type_name, refs))

    def test_humanize_plural_unchanged(self):
        self.assertEqual(humanize("BookHaircut"), "Book haircut")
        self.assertEqual(humanize("choose_slot"), "Choose slot")
        self.assertEqual(humanize(""), "")
        self.assertEqual(humanize(None), "")
        self.assertEqual(plural("Booking"), "bookings")
        self.assertEqual(plural("Category"), "categories")
        self.assertEqual(plural("Box"), "boxes")
        self.assertEqual(plural("Class"), "classes")

    def test_guard_keys_with_prederived_names(self):
        graph = parse(synthetic_source(200))
        entities = {n["name"]: n for n in graph["nodes"]
                    if n["kind"] == "entity"}
        for op in [n for n in graph["nodes"]
                   if n["kind"] == "operation"][:10]:
            created = parse_effect(
                op["fields"].get("effect"), list(entities))["creates"]
            if not created:
                continue
            entity = entities[created]
            self.assertEqual(
                guard_keys(op, entity),
                guard_keys(op, entity, typed.field_names(entity)))

    def test_generated_output_deterministic_and_checker_clean(self):
        graph = parse(synthetic_source(200))
        self.assertEqual(check(graph), [])
        self.assertEqual(web_app(graph), web_app(graph))
        self.assertEqual(
            json.dumps(manifests(graph), sort_keys=True),
            json.dumps(manifests(graph), sort_keys=True))


class MemoryBoundsTest(unittest.TestCase):
    def test_measure_memory_200(self):
        row = measure_memory(200)
        self.assertEqual(row["nodes"], 200)
        for stage in ("parse", "check", "simulate", "build"):
            self.assertGreater(row["peak_bytes"][stage], 0)
        # Retaining pipeline peak bounds every single stage's
        # retained output; generous ceiling catches blow-ups only.
        self.assertGreater(row["pipeline_peak_bytes"],
                           row["peak_bytes"]["parse"])
        self.assertLess(row["pipeline_peak_bytes"], 64 * 1048576)
        self.assertGreater(row["parse_retained_bytes"], 0)


class RuntimeSoakTest(unittest.TestCase):
    def test_soak_exact_audit_accounting(self):
        soak = runtime_soak(threads=8, per_thread=20, entities=8,
                            retry_threads=8)
        self.assertTrue(soak["ok"], soak)
        self.assertEqual(soak["calls"], 160)
        self.assertEqual(soak["refusals"], 16)   # every 10th call
        self.assertEqual(soak["successes"], 144)
        self.assertEqual(soak["audit_rows"], 160)
        self.assertEqual(soak["audit_ok_rows"], 144)
        self.assertTrue(soak["integrity"]["seq_contiguous"])
        self.assertTrue(soak["integrity"]["keys_unique"])
        self.assertEqual(soak["reader_errors"], [])
        self.assertGreater(soak["reader_reads"], 0)
        self.assertEqual(soak["retry_fresh"], 1)
        self.assertEqual(soak["retry_replayed"], 7)
        self.assertEqual(soak["audit_rows_final"], 161)
        self.assertTrue(soak["records_exact"])
        self.assertEqual(
            sum(soak["records_by_entity"].values()), 145)


class StageProfilesAndReportTest(unittest.TestCase):
    def test_profile_stages_200(self):
        profile = profile_stages(200, top=3)
        self.assertEqual(profile["target_nodes"], 200)
        self.assertEqual(set(profile["stages"]),
                         {"check", "simulate", "build"})
        for stage in profile["stages"].values():
            self.assertGreater(stage["total_s"], 0)
            self.assertTrue(stage["top"])
            self.assertIn("tottime_s", stage["top"][0])

    def test_render_rc2_md(self):
        result = run_perf(scales=(200,), repeats=1, load=False,
                          profile=True, memory=True, soak=False,
                          stage_profiles=True)
        md = render_rc2_md(result, rc1_before=result)
        self.assertIn("# Whole performance + scale -- v1.0.0-rc2", md)
        self.assertIn("Before / after (rc1 as found -> rc2)", md)
        self.assertIn("Vs v0.6 baseline", md)
        self.assertIn("Memory bounds (tracemalloc peak)", md)
        self.assertIn("Per-stage hotspots after", md)
        self.assertIn("Methodology and limits", md)

    def test_v06_baseline_recorded(self):
        self.assertEqual(V06_BASELINE[10000]["total"], 9.140)
        self.assertEqual(V06_BASELINE[1000]["total"], 0.566)


if __name__ == "__main__":
    unittest.main()
