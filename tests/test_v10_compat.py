"""v1.0 compatibility lane: schema freeze, migration, deprecations, golden.

Golden hashes live in tests/golden/manifest.json. After an
intentional example/generator change regenerate them with:

    python3 tests/golden/regenerate.py

(see tests/golden/README.md and docs/COMPATIBILITY.md).
"""
import copy
import hashlib
import importlib.util
import json
import os
import re
import sys
import unittest
import warnings

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole import compat
from whole.compat import (CompatError, DeprecationRegistry,
                          WholeDeprecationWarning, assert_compatible,
                          compatibility_report, detect_version,
                          detect_version_detail, is_compatible,
                          migrate_graph, migrate_graph_json,
                          validate_compatibility)
from whole.parser import KINDS, parse

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
GOLDEN_DIR = os.path.join(ROOT, "tests", "golden")


def load_golden_module():
    spec = importlib.util.spec_from_file_location(
        "golden_regenerate", os.path.join(GOLDEN_DIR, "regenerate.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


LEGACY = {
    "nodes": [
        {"kind": "product", "name": "Shop",
         "fields": {"outcome": "Sell things", "targets": "web"}},
        {"id": "actor:Customer"},
        {"kind": "operation", "name": "Pay", "extends": None, "line": 9,
         "fields": {"actor": "Customer", "inputs": ["amount"],
                    "effect": "create Order", "retries": 3,
                    "audited": True}},
    ]
}


class DetectVersionTest(unittest.TestCase):
    def test_missing_version_is_pre_1_0(self):
        self.assertEqual(detect_version({"nodes": []}), "0.1")
        detail = detect_version_detail({"nodes": []})
        self.assertFalse(detail["declared"])
        self.assertTrue(detail["legacy"])

    def test_legacy_wire_version(self):
        self.assertEqual(detect_version({"version": "0.1", "nodes": []}),
                         "0.1")

    def test_schema_version_is_authoritative(self):
        graph = {"schema_version": "1.0", "version": "0.1", "nodes": []}
        self.assertEqual(detect_version(graph), "1.0")
        self.assertEqual(detect_version_detail(graph)["origin"],
                         "schema_version")

    def test_json_text_and_bytes(self):
        text = json.dumps({"version": "0.1", "nodes": []})
        self.assertEqual(detect_version(text), "0.1")
        self.assertEqual(detect_version(text.encode()), "0.1")

    def test_source_without_pragma_is_pre_1_0(self):
        self.assertEqual(detect_version("actor Customer\n"), "0.1")

    def test_source_pragma(self):
        self.assertEqual(
            detect_version("# whole-schema: 1.0\nactor Customer\n"), "1.0")
        self.assertEqual(
            detect_version("// schema_version = 1.0\nactor Customer\n"),
            "1.0")

    def test_garbage_version_refused_not_guessed(self):
        with self.assertRaises(CompatError) as ctx:
            detect_version({"version": "banana", "nodes": []})
        self.assertEqual(ctx.exception.diagnostics[0]["code"], "COMPAT001")
        with self.assertRaises(CompatError):
            detect_version(42)
        with self.assertRaises(CompatError):
            detect_version("{not json")


class MigrateGraphTest(unittest.TestCase):
    def test_legacy_graph_migrates_to_v1(self):
        migrated = migrate_graph(copy.deepcopy(LEGACY))
        self.assertEqual(migrated["schema_version"], "1.0")
        # legacy wire version preserved for pre-1.0 consumers
        self.assertEqual(migrated["version"], "0.1")
        self.assertEqual(detect_version(migrated), "1.0")
        self.assertEqual(validate_compatibility(migrated), [])

    def test_legacy_shapes_normalised(self):
        migrated = migrate_graph(copy.deepcopy(LEGACY))
        product, actor, op = migrated["nodes"]
        self.assertEqual(product["id"], "product:Shop")
        self.assertIsNone(product["extends"])
        self.assertEqual(product["fields"]["targets"], ["web"])  # wrapped
        self.assertGreaterEqual(product["line"], 1)               # derived
        self.assertEqual(actor["kind"], "actor")                  # from id
        self.assertEqual(actor["name"], "Customer")
        self.assertEqual(actor["fields"], {})
        self.assertEqual(op["fields"]["input"], ["amount"])       # alias
        self.assertNotIn("inputs", op["fields"])
        self.assertEqual(op["fields"]["retries"], "3")            # scalar
        self.assertEqual(op["fields"]["audited"], "true")

    def test_input_never_mutated_and_idempotent(self):
        original = copy.deepcopy(LEGACY)
        once = migrate_graph(LEGACY)
        self.assertEqual(LEGACY, original)
        self.assertEqual(migrate_graph(once), once)

    def test_parser_output_migrates(self):
        with open(os.path.join(ROOT, "examples", "barbershop.whole"),
                  encoding="utf-8") as f:
            graph = parse(f.read())
        self.assertEqual(detect_version(graph), "0.1")
        migrated = migrate_graph(graph)
        self.assertEqual(len(migrated["nodes"]), len(graph["nodes"]))
        self.assertEqual(validate_compatibility(migrated), [])

    def test_unknown_keys_preserved_with_warning(self):
        graph = {"version": "0.1", "future_key": {"x": 1},
                 "nodes": [{"kind": "actor", "name": "A", "fields": {},
                            "future_node_key": 1}]}
        migrated = migrate_graph(graph)
        self.assertEqual(migrated["future_key"], {"x": 1})
        self.assertEqual(migrated["nodes"][0]["future_node_key"], 1)
        codes = {d["code"] for d in validate_compatibility(migrated)}
        self.assertEqual(codes, {"COMPAT020", "COMPAT026"})

    def test_future_major_refused(self):
        graph = {"schema_version": "2.0", "nodes": []}
        self.assertFalse(is_compatible(graph))
        with self.assertRaises(CompatError) as ctx:
            migrate_graph(graph)
        self.assertEqual(ctx.exception.diagnostics[0]["code"], "COMPAT012")
        with self.assertRaises(CompatError):
            assert_compatible(graph)

    def test_newer_1x_minor_reads_with_warning(self):
        graph = {"schema_version": "1.3", "version": "0.1", "nodes": []}
        self.assertTrue(is_compatible(graph))
        report = compatibility_report(graph)
        self.assertTrue(report["migratable"])
        self.assertEqual(report["diagnostics"][0]["code"], "COMPAT011")

    def test_malformed_refused(self):
        for bad in ({"nodes": "nope"},
                    {"nodes": [{"fields": {}}]},
                    {"nodes": [{"kind": "spaceship", "name": "X"}]},
                    {"nodes": [{"kind": "actor", "name": "A",
                                "fields": []}]},
                    "not a dict"):
            with self.subTest(bad=bad):
                with self.assertRaises(CompatError):
                    migrate_graph(bad)
        with self.assertRaises(CompatError):
            migrate_graph({"nodes": []}, to_version="0.1")  # no downgrade

    def test_migrate_graph_json(self):
        migrated = migrate_graph_json(json.dumps(LEGACY))
        self.assertEqual(migrated["schema_version"], "1.0")
        with self.assertRaises(CompatError):
            migrate_graph_json("{broken")

    def test_legacy_validation_is_warning_not_error(self):
        diags = validate_compatibility(copy.deepcopy(LEGACY))
        self.assertEqual([d["code"] for d in diags], ["COMPAT010"])
        self.assertEqual(diags[0]["severity"], "warning")
        for key in ("code", "severity", "node", "line", "message",
                    "impact", "repair"):
            self.assertIn(key, diags[0])
        self.assertTrue(is_compatible(copy.deepcopy(LEGACY)))


class SchemaFreezeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(os.path.join(ROOT, "schema", "whole-graph.schema.json"),
                  encoding="utf-8") as f:
            cls.schema = json.load(f)

    def test_schema_is_v1_frozen(self):
        schema = self.schema
        self.assertIn("1.0", schema["$id"])
        self.assertEqual(schema["version"], "1.0")
        self.assertEqual(
            schema["properties"]["schema_version"]["const"], "1.0")
        # pre-1.0 graphs (no schema_version) must still validate
        self.assertEqual(schema["required"], ["version", "nodes"])
        self.assertFalse(schema["additionalProperties"])

    def test_legacy_wire_version_const_unchanged(self):
        # Existing validation tests pin this; the freeze keeps it.
        self.assertEqual(self.schema["properties"]["version"]["const"],
                         "0.1")

    def test_kind_enum_and_id_pattern_cover_all_kinds(self):
        schema = self.schema
        self.assertEqual(set(schema["$defs"]["kind"]["enum"]), KINDS)
        pattern = schema["$defs"]["node"]["properties"]["id"]["pattern"]
        for kind in KINDS:
            self.assertRegex(f"{kind}:SomeName", pattern)
        self.assertEqual(
            set(schema["$defs"]["node"]["required"]),
            {"id", "kind", "name", "extends", "fields", "line"})

    def test_migrated_examples_fit_schema_shape(self):
        top = set(self.schema["properties"])
        node_keys = set(self.schema["$defs"]["node"]["properties"])
        for name in load_golden_module().EXAMPLES:
            with self.subTest(example=name):
                with open(os.path.join(ROOT, "examples", name + ".whole"),
                          encoding="utf-8") as f:
                    migrated = migrate_graph(parse(f.read()))
                self.assertLessEqual(set(migrated), top)
                self.assertEqual(migrated["schema_version"], "1.0")
                for node in migrated["nodes"]:
                    self.assertLessEqual(set(node), node_keys)
                    self.assertIn(node["kind"], KINDS)


class DeprecationRegistryTest(unittest.TestCase):
    def setUp(self):
        self.registry = DeprecationRegistry()
        self.registry.register("--old-flag", surface="cli", since="1.2.0",
                               remove_in="2.0.0",
                               replacement="--new-flag")

    def test_check_returns_structured_diagnostic_and_warns(self):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            diag = self.registry.check("--old-flag", surface="cli")
        self.assertEqual(len(caught), 1)
        self.assertTrue(issubclass(caught[0].category, DeprecationWarning))
        self.assertIs(caught[0].category, WholeDeprecationWarning)
        self.assertEqual(diag["code"], "DEP001")
        self.assertEqual(diag["severity"], "warning")
        self.assertEqual(diag["surface"], "cli")
        self.assertEqual(diag["name"], "--old-flag")
        self.assertEqual(diag["since"], "1.2.0")
        self.assertEqual(diag["remove_in"], "2.0.0")
        self.assertEqual(diag["replacement"], "--new-flag")
        self.assertIn("--new-flag", diag["repair"])

    def test_unknown_name_is_silent_none(self):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            self.assertIsNone(self.registry.check("--fine", surface="cli"))
        self.assertEqual(caught, [])

    def test_no_replacement_says_so(self):
        self.registry.register("whole_old_tool", surface="mcp",
                               since="1.1.0", remove_in="2.0.0")
        diag = self.registry.check("whole_old_tool", surface="mcp",
                                    warn=False)
        self.assertIsNone(diag["replacement"])
        self.assertIn("No replacement", diag["repair"])

    def test_removal_version_escalates_to_error(self):
        diag = self.registry.check("--old-flag", surface="cli", warn=False,
                                   current_version="2.0.0")
        self.assertEqual((diag["code"], diag["severity"]),
                         ("DEP002", "error"))

    def test_registration_rules_enforced(self):
        with self.assertRaises(CompatError):  # duplicate
            self.registry.register("--old-flag", surface="cli",
                                   since="1.3.0", remove_in="2.0.0")
        with self.assertRaises(CompatError):  # remove not after since
            self.registry.register("x", surface="api", since="2.0.0",
                                   remove_in="2.0.0")
        with self.assertRaises(CompatError):  # unknown surface
            self.registry.register("x", surface="carrier-pigeon",
                                   since="1.0.0", remove_in="2.0.0")
        entry = self.registry.register("--old-flag", surface="cli",
                                       since="1.2.0", remove_in="3.0.0",
                                       replacement="--new-flag",
                                       replace=True)
        self.assertEqual(entry.remove_in, "3.0.0")

    def test_surfaces_are_separate_namespaces(self):
        self.registry.register("--old-flag", surface="api", since="1.2.0",
                               remove_in="2.0.0")
        self.assertEqual(self.registry.names("cli"), ["--old-flag"])
        self.assertEqual(len(self.registry), 2)
        self.assertEqual(len(self.registry.all()), 2)

    def test_decorator_registers_and_warns(self):
        registry = DeprecationRegistry()

        @compat.deprecated(since="1.1.0", remove_in="2.0.0",
                           replacement="new_fn", registry=registry)
        def old_fn(x):
            return x + 1

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            self.assertEqual(old_fn(1), 2)
        self.assertEqual(len(caught), 1)
        self.assertTrue(issubclass(caught[0].category, DeprecationWarning))
        self.assertEqual(registry.names("api"), [old_fn.__qualname__])

    def test_global_registry_starts_empty(self):
        # Nothing is deprecated at 1.0; registering here must not leak.
        self.assertEqual(compat.deprecated_names(), [])
        compat.register_deprecated("tmp_name", surface="api",
                                   since="1.0.0", remove_in="2.0.0")
        try:
            diag = compat.check_deprecated("tmp_name", surface="api",
                                           warn=False)
            self.assertEqual(diag["name"], "tmp_name")
        finally:
            compat.DEPRECATIONS.clear()
        self.assertEqual(compat.deprecated_names(), [])


class GoldenTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.golden = load_golden_module()
        with open(os.path.join(GOLDEN_DIR, "manifest.json"),
                  encoding="utf-8") as f:
            cls.committed = json.load(f)

    def test_eight_clean_examples_pinned(self):
        self.assertEqual(sorted(self.committed["examples"]),
                         sorted(self.golden.EXAMPLES))
        self.assertEqual(len(self.committed["examples"]), 8)
        self.assertNotIn("broken", self.committed["examples"])
        self.assertEqual(self.committed["schema_version"], "1.0")
        self.assertEqual(self.committed["algorithm"], "sha256")

    def test_golden_hashes_match_fresh_generation(self):
        fresh = self.golden.compute_golden()
        self.assertEqual(
            fresh, self.committed,
            "golden drift: if intentional, run "
            "python3 tests/golden/regenerate.py and review the diff")

    def test_generation_is_deterministic(self):
        self.assertEqual(self.golden.compute_golden(),
                         self.golden.compute_golden())

    def test_source_hashes_match_files(self):
        for name, entry in self.committed["examples"].items():
            with self.subTest(example=name):
                with open(os.path.join(ROOT, entry["source"]), "rb") as f:
                    data = f.read()
                self.assertEqual(hashlib.sha256(data).hexdigest(),
                                 entry["source_sha256"])
                self.assertEqual(len(data), entry["source_bytes"])
                for part in ("web_app", "manifests"):
                    self.assertRegex(entry[part]["sha256"], r"^[0-9a-f]{64}$")
                    self.assertGreater(entry[part]["bytes"], 0)


class CompatibilityDocTest(unittest.TestCase):
    def test_policy_doc_covers_surfaces_and_regeneration(self):
        with open(os.path.join(ROOT, "docs", "COMPATIBILITY.md"),
                  encoding="utf-8") as f:
            doc = f.read()
        for needle in ("schema_version", "Semantic versioning",
                       "CLI compatibility", "Python API compatibility",
                       "MCP compatibility", "Deprecation policy",
                       "remove_in", "python3 tests/golden/regenerate.py"):
            self.assertIn(needle, doc)


if __name__ == "__main__":
    unittest.main()
