"""Tests for the iBOG flagship hook (whole/ibog_hook.py), rc5 Lane 4.

Local only: export a checked Whole product as an iBOG-ready bundle,
validate/import it back, and prove tampering, drift and secrets are
refused. Run from the repo root:
    python3 -m unittest tests.test_rc5_ibog -v
"""
import copy
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from whole.ibog_hook import (
    BUNDLE_FORMAT, BUNDLE_VERSION, IbogBundleError, bundle_to_json,
    export_bundle, export_file, import_bundle, import_file, main,
    validate_bundle,
)
from whole.parser import by_kind, parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXAMPLES = os.path.join(ROOT, "examples")


def read_example(name):
    with open(os.path.join(EXAMPLES, name), encoding="utf-8") as f:
        return f.read()


class TestExportImportRoundTrip(unittest.TestCase):
    def test_inventory_round_trip(self):
        source = read_example("inventory.whole")
        bundle = export_bundle(source)
        self.assertEqual(bundle["format"], BUNDLE_FORMAT)
        self.assertEqual(bundle["bundle_version"], BUNDLE_VERSION)
        self.assertEqual(bundle["product"]["name"], "CornerShop")
        self.assertEqual(bundle["toolchain"]["checker"]["error_count"], 0)

        result = validate_bundle(bundle)
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(result["product"], "CornerShop")
        self.assertEqual(result["operation_count"], 4)

        imported = import_bundle(bundle_to_json(bundle))
        self.assertEqual(imported["graph"], parse(source))
        self.assertEqual(imported["source"], source)
        self.assertEqual(
            [o["name"] for o in
             imported["operations_manifest"]["operations"]],
            ["AddProduct", "SellItem", "TakePayment", "ArchiveProduct"])
        self.assertEqual(
            [t["name"] for t in
             imported["operations_manifest"]["mcp"]["tools"]],
            ["AddProduct", "SellItem", "TakePayment", "ArchiveProduct"])

    def test_barbershop_round_trip_and_warnings_carried(self):
        source = read_example("barbershop.whole")
        bundle = export_bundle(source)
        # Open-unknown warnings travel in the bundle instead of being
        # hidden at the boundary; Pay is consent-covered since rc6
        # (W046), so no money operation lacks consent.
        self.assertGreater(
            bundle["toolchain"]["checker"]["warning_count"], 0)
        self.assertEqual(
            bundle["consent_policy"]["money_operations"], ["Pay"])
        self.assertEqual(
            bundle["consent_policy"]
            ["money_operations_without_consent"], [])
        self.assertEqual(
            [u["name"] for u in bundle["consent_policy"]["unknowns"]],
            ["PaymentProvider"])
        imported = import_bundle(bundle)
        self.assertEqual(imported["graph"], parse(source))
        self.assertTrue(imported["validation"]["ok"])

    def test_export_is_deterministic(self):
        source = read_example("inventory.whole")
        first, second = export_bundle(source), export_bundle(source)
        self.assertEqual(bundle_to_json(first), bundle_to_json(second))
        self.assertEqual(first["integrity"]["bundle_sha256"],
                         second["integrity"]["bundle_sha256"])

    def test_export_from_graph_without_source(self):
        graph = parse(read_example("inventory.whole"))
        bundle = export_bundle(graph)
        self.assertIsNone(bundle["source"])
        self.assertIsNone(bundle["integrity"]["source_sha256"])
        imported = import_bundle(bundle)
        self.assertEqual(imported["graph"], graph)
        self.assertIsNone(imported["source"])

    def test_consent_policy_summary(self):
        bundle = export_bundle(read_example("inventory.whole"))
        summary = bundle["consent_policy"]
        self.assertTrue(summary["default_deny"])
        self.assertEqual(
            [(c["name"], c["actor"], c["operations"])
             for c in summary["consents"]],
            [("AgentRestock", "Owner", ["AddProduct"])])
        self.assertEqual([p["name"] for p in summary["policies"]],
                         ["Money", "Access"])
        self.assertEqual([b["name"] for b in summary["budgets"]],
                         ["MonthlyStock"])
        ops = {o["name"]: o for o in
               bundle["operations_manifest"]["operations"]}
        self.assertTrue(ops["AddProduct"]["consent_required"])
        self.assertEqual(ops["AddProduct"]["consent_nodes"],
                         ["AgentRestock"])
        self.assertTrue(ops["TakePayment"]["money"])
        self.assertTrue(ops["TakePayment"]["consent_required"])
        self.assertFalse(ops["SellItem"]["consent_required"])
        self.assertEqual(ops["SellItem"]["actor"], "Cashier")

    def test_demo_data_is_synthetic_and_typed(self):
        bundle = export_bundle(read_example("inventory.whole"))
        demo = bundle["demo_data"]
        self.assertTrue(demo["synthetic"])
        self.assertEqual(sorted(demo["entities"]), ["Order", "Product"])
        product_rows = demo["entities"]["Product"]
        self.assertEqual(len(product_rows), 2)
        # Unique sku varies per row; status is the first lifecycle state.
        self.assertNotEqual(product_rows[0]["sku"],
                            product_rows[1]["sku"])
        self.assertEqual(product_rows[0]["status"], "active")
        self.assertIsInstance(product_rows[0]["price"], int)
        self.assertIsInstance(product_rows[0]["stock"], int)

    def test_caller_demo_data(self):
        bundle = export_bundle(
            read_example("inventory.whole"),
            demo_data={"Product": [{"sku": "demo-1", "name": "Demo",
                                    "price": 100, "stock": 1,
                                    "status": "active"}]})
        self.assertTrue(validate_bundle(bundle)["ok"])
        self.assertEqual(
            bundle["demo_data"]["entities"]["Product"][0]["sku"],
            "demo-1")


class TestRefusals(unittest.TestCase):
    def test_broken_product_refused_at_export(self):
        with self.assertRaises(IbogBundleError) as ctx:
            export_bundle(read_example("broken.whole"))
        self.assertEqual(ctx.exception.code, "IBOG002")
        self.assertTrue(ctx.exception.diagnostics)

    def test_strict_refuses_warnings(self):
        with self.assertRaises(IbogBundleError):
            export_bundle(read_example("inventory.whole"), strict=True)

    def test_unparseable_source_refused(self):
        with self.assertRaises(IbogBundleError) as ctx:
            export_bundle("product {")
        self.assertEqual(ctx.exception.code, "IBOG001")

    def test_tampered_graph_refused_at_import(self):
        bundle = export_bundle(read_example("inventory.whole"))
        tampered = copy.deepcopy(bundle)
        tampered["graph"]["nodes"][0]["fields"]["outcome"] = "free money"
        result = validate_bundle(tampered)
        self.assertFalse(result["ok"])
        self.assertIn("IBOG005", [e["code"] for e in result["errors"]])
        with self.assertRaises(IbogBundleError):
            import_bundle(tampered)

    def test_manifest_drift_refused_even_with_fresh_hashes(self):
        # An attacker who recomputes hashes still cannot smuggle an
        # operation the graph does not declare: manifest/graph
        # cross-checks are semantic, not just cryptographic.
        bundle = export_bundle(read_example("inventory.whole"))
        drifted = copy.deepcopy(bundle)
        drifted["operations_manifest"]["operations"].append({
            "name": "StealStock", "actor": "Cashier", "input": [],
            "input_types": {}, "effect": "create Order",
            "failure": "x", "offline": None, "money": False,
            "consent_required": False, "consent_nodes": []})
        result = validate_bundle(drifted)
        self.assertFalse(result["ok"])
        self.assertIn("IBOG004", [e["code"] for e in result["errors"]])

    def test_consent_summary_drift_refused(self):
        bundle = export_bundle(read_example("inventory.whole"))
        drifted = copy.deepcopy(bundle)
        drifted["consent_policy"]["consents"] = []
        drifted["consent_policy"]["default_deny"] = False
        result = validate_bundle(drifted)
        self.assertFalse(result["ok"])
        self.assertIn("IBOG004", [e["code"] for e in result["errors"]])

    def test_source_graph_mismatch_refused(self):
        bundle = export_bundle(read_example("inventory.whole"))
        drifted = copy.deepcopy(bundle)
        drifted["source"] = read_example("barbershop.whole")
        result = validate_bundle(drifted)
        self.assertFalse(result["ok"])

    def test_unknown_bundle_version_refused(self):
        bundle = export_bundle(read_example("inventory.whole"))
        bundle["bundle_version"] = 99
        result = validate_bundle(bundle)
        self.assertFalse(result["ok"])
        self.assertIn("IBOG003", [e["code"] for e in result["errors"]])

    def test_malformed_bundles_never_raise_in_validate(self):
        for bad in (None, [], "nope", {}, {"format": BUNDLE_FORMAT},
                    {"format": BUNDLE_FORMAT, "bundle_version": 1,
                     "graph": {"nodes": [{"id": 1}]}}):
            result = validate_bundle(bad)
            self.assertFalse(result["ok"], bad)
            self.assertTrue(result["errors"])

    def test_raw_secret_in_demo_data_refused(self):
        with self.assertRaises(IbogBundleError) as ctx:
            export_bundle(read_example("inventory.whole"),
                          demo_data={"Product": [
                              {"sku": "x", "api_key": "sk-live-123"}]})
        self.assertEqual(ctx.exception.code, "IBOG005")

    def test_secret_reference_is_allowed(self):
        bundle = export_bundle(
            read_example("inventory.whole"),
            demo_data={"Product": [{"sku": "env:DEMO_SKU"}]})
        self.assertTrue(validate_bundle(bundle)["ok"])

    def test_non_json_demo_data_refused(self):
        with self.assertRaises(IbogBundleError):
            export_bundle(read_example("inventory.whole"),
                          demo_data={"Product": [{"sku": object()}]})
        with self.assertRaises(IbogBundleError):
            export_bundle(read_example("inventory.whole"),
                          demo_data={"Product": [{"price": float("nan")}]})

    def test_demo_data_for_undeclared_entity_refused(self):
        bundle = export_bundle(
            read_example("inventory.whole"),
            demo_data={"Spaceship": [{"sku": "x"}]})
        self.assertFalse(validate_bundle(bundle)["ok"])


class TestFilesAndCliEntry(unittest.TestCase):
    def test_file_round_trip_and_cli_main(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle_path = os.path.join(tmp, "cornershop.ibog.json")
            graph_path = os.path.join(tmp, "graph.json")
            source_path = os.path.join(EXAMPLES, "inventory.whole")

            bundle = export_file(source_path, bundle_path)
            self.assertTrue(os.path.isfile(bundle_path))
            imported = import_file(bundle_path)
            self.assertEqual(imported["graph"]["nodes"],
                             bundle["graph"]["nodes"])

            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(
                    main(["export", source_path, "--out", bundle_path]), 0)
            summary = json.loads(out.getvalue())
            self.assertEqual(summary["product"], "CornerShop")
            self.assertEqual(summary["operations"], 4)

            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(main(["validate", bundle_path]), 0)
            self.assertTrue(json.loads(out.getvalue())["ok"])

            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(
                    main(["import", bundle_path, "--out", graph_path]), 0)
            with open(graph_path, encoding="utf-8") as f:
                graph = json.load(f)
            self.assertEqual(
                [n["name"] for n in by_kind(graph, "operation")],
                ["AddProduct", "SellItem", "TakePayment",
                 "ArchiveProduct"])

    def test_cli_refuses_broken_and_tampered(self):
        with tempfile.TemporaryDirectory() as tmp:
            err = io.StringIO()
            with redirect_stderr(err):
                self.assertEqual(main(
                    ["export", os.path.join(EXAMPLES, "broken.whole")]), 1)
            self.assertIn("IBOG002", err.getvalue())

            bundle = export_bundle(read_example("inventory.whole"))
            bundle["product"]["name"] = "NotCornerShop"
            path = os.path.join(tmp, "tampered.json")
            with open(path, "w", encoding="utf-8") as f:
                f.write(bundle_to_json(bundle))
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(main(["validate", path]), 1)
            self.assertFalse(json.loads(out.getvalue())["ok"])

    def test_cli_usage_error(self):
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(main([]), 2)
            self.assertEqual(main(["frobnicate", "x"]), 2)


if __name__ == "__main__":
    unittest.main()
