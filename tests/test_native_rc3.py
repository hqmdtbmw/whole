"""rc3 native depth: scaffold / PWA / operation-stub audits.

The audits are programmatic completeness checks over generated
output. These tests assert they pass on real generated examples,
that they fail on the known pre-fix gaps (SVG-only PWA icons,
scaffold without its PWA/icons, tampered version/consent/precache),
and that typed parameters + consent gates match the graph exactly.
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole.parser import parse
from whole.native import (audit_operation_stubs, audit_pwa, consent_gates,
                          generate_native, kotlin_type_for, swift_type_for)
from whole.native_assets import (audit_desktop_scaffold,
                                 generate_desktop_scaffold,
                                 generate_native_assets, probe_toolchains)

ROOT = Path(__file__).resolve().parent.parent
NO_TOOLS = probe_toolchains(which=lambda _name: None)


def load(name):
    return parse((ROOT / "examples" / name).read_text(encoding="utf-8"))


def generate_combined(graph, out, external_assets=True):
    """The CLI order: native first, then native assets, same dir."""
    generate_native(graph, out, external_assets=external_assets)
    return generate_native_assets(graph, out, probe=NO_TOOLS)


class TestDesktopScaffoldAudit(unittest.TestCase):
    def test_audit_passes_on_combined_example(self):
        graph = load("barbershop.whole")
        with tempfile.TemporaryDirectory() as tmp:
            generate_combined(graph, tmp)
            audit = audit_desktop_scaffold(tmp, graph)
        self.assertTrue(audit["ok"], audit["errors"])
        self.assertEqual(audit["errors"], [])
        # One version, one bundle id, across both wrappers.
        self.assertEqual(set(audit["versions"].values()), {"0.1.0"})
        self.assertEqual(set(audit["bundle_ids"].values()),
                         {"com.example.barbershop"})
        for section in ("electron", "tauri", "sync"):
            self.assertTrue(all(audit["checks"][section].values()),
                            (section, audit["checks"][section]))
        # Honest gates stay warnings, never silent passes.
        warnings = " ".join(audit["warnings"])
        self.assertIn("com.example placeholder", warnings)
        self.assertIn("unpinned", warnings)
        self.assertIn("src-tauri-shaped", warnings)

    def test_required_files_exist(self):
        graph = load("barbershop.whole")
        with tempfile.TemporaryDirectory() as tmp:
            generate_combined(graph, tmp)
            for relative in (
                    "desktop/electron/package.json",
                    "desktop/electron/main.js",
                    "desktop/electron/preload.js",
                    "desktop/electron/entitlements.mac.plist",
                    "desktop/tauri/tauri.conf.json",
                    "desktop/tauri/Cargo.toml",
                    "desktop/tauri/build.rs",
                    "desktop/tauri/capabilities/default.json",
                    "desktop/tauri/package.json",
                    "desktop/tauri/src/main.rs"):
                self.assertTrue((Path(tmp) / relative).is_file(), relative)
            capabilities = json.loads(
                (Path(tmp) / "desktop/tauri/capabilities/default.json")
                .read_text(encoding="utf-8"))
            self.assertEqual(capabilities["windows"], ["main"])
            self.assertEqual(capabilities["permissions"], ["core:default"])
            package = json.loads(
                (Path(tmp) / "desktop/electron/package.json")
                .read_text(encoding="utf-8"))
            self.assertEqual(package["build"]["extraResources"][0]["to"],
                             "pwa")
            self.assertTrue(package["build"]["mac"]["hardenedRuntime"])

    def test_scaffold_alone_fails_audit_honestly(self):
        # No PWA, no icons: entry points and icons cannot resolve.
        graph = load("barbershop.whole")
        with tempfile.TemporaryDirectory() as tmp:
            generate_desktop_scaffold(graph, tmp)
            audit = audit_desktop_scaffold(tmp, graph)
        self.assertFalse(audit["ok"])
        joined = " ".join(audit["errors"])
        self.assertIn("frontendDist", joined)
        self.assertIn("icon", joined)

    def test_version_drift_and_missing_capability_fail(self):
        graph = load("barbershop.whole")
        with tempfile.TemporaryDirectory() as tmp:
            generate_combined(graph, tmp)
            conf_path = Path(tmp) / "desktop/tauri/tauri.conf.json"
            conf = json.loads(conf_path.read_text(encoding="utf-8"))
            conf["version"] = "9.9.9"
            conf_path.write_text(json.dumps(conf), encoding="utf-8")
            (Path(tmp) / "desktop/tauri/capabilities/default.json").unlink()
            audit = audit_desktop_scaffold(tmp, graph)
        self.assertFalse(audit["ok"])
        joined = " ".join(audit["errors"])
        self.assertIn("versions drift", joined)
        self.assertIn("capabilities/default.json", joined)

    def test_graph_version_and_bundle_id_sync(self):
        graph = parse(
            'product CornerShop {\n'
            '  outcome: "Sell things."\n'
            '  targets: [web, windows]\n'
            '  version: "2.3.4"\n'
            '  bundle_id: "com.acme.cornershop"\n'
            '}\n'
            'actor Owner\n'
            'operation Sell {\n'
            '  actor: Owner\n'
            '  input: [sku: Text]\n'
            '  effect: "sell one"\n'
            '}\n')
        with tempfile.TemporaryDirectory() as tmp:
            generate_combined(graph, tmp)
            audit = audit_desktop_scaffold(tmp, graph)
        self.assertTrue(audit["ok"], audit["errors"])
        self.assertEqual(set(audit["versions"].values()), {"2.3.4"})
        self.assertEqual(set(audit["bundle_ids"].values()),
                         {"com.acme.cornershop"})
        self.assertNotIn("com.example placeholder",
                         " ".join(audit["warnings"]))


class TestPwaAudit(unittest.TestCase):
    def test_native_only_fails_png_icons_then_merge_fixes(self):
        graph = load("barbershop.whole")
        with tempfile.TemporaryDirectory() as tmp:
            generate_native(graph, tmp, external_assets=True)
            before = audit_pwa(tmp, graph)
            self.assertFalse(before["ok"])
            self.assertIn("192x192", " ".join(before["errors"]))
            self.assertIn("512x512", " ".join(before["errors"]))

            manifest = generate_native_assets(graph, tmp, probe=NO_TOOLS)
            self.assertTrue(manifest["sections"]["pwa_icons"]["merged"])
            after = audit_pwa(tmp, graph)
            self.assertTrue(after["ok"], after["errors"])
            self.assertTrue(all(after["checks"].values()),
                            after["checks"])
            # Precache covers every emitted asset, icons included.
            for asset in after["assets"]:
                self.assertIn("./" + asset, after["precache"] + ["./"])
            png = {icon["src"]: icon["dimensions"]
                   for icon in after["icons"]
                   if icon["src"].endswith(".png")}
            self.assertEqual(png["icon-192.png"], [192, 192])
            self.assertEqual(png["icon-512.png"], [512, 512])
            self.assertEqual(png["icon-maskable-512.png"], [512, 512])

    def test_single_file_mode_also_installable(self):
        graph = load("clinic.whole")
        with tempfile.TemporaryDirectory() as tmp:
            generate_combined(graph, tmp, external_assets=False)
            audit = audit_pwa(tmp, graph)
        self.assertTrue(audit["ok"], audit["errors"])
        self.assertEqual(audit["manifest"]["name"], "ClinicDesk")
        self.assertEqual(audit["manifest"]["display"], "standalone")
        self.assertTrue(audit["manifest"]["start_url"])
        self.assertTrue(audit["manifest"]["theme_color"])
        self.assertTrue(audit["manifest"]["background_color"])

    def test_tampered_precache_and_manifest_fail(self):
        graph = load("barbershop.whole")
        with tempfile.TemporaryDirectory() as tmp:
            generate_combined(graph, tmp)
            sw_path = Path(tmp) / "pwa/sw.js"
            sw = sw_path.read_text(encoding="utf-8").replace(
                '"./app.js",\n', "")
            sw_path.write_text(sw, encoding="utf-8")
            manifest_path = Path(tmp) / "pwa/manifest.webmanifest"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["display"] = "browser"
            manifest_path.write_text(json.dumps(manifest),
                                     encoding="utf-8")
            audit = audit_pwa(tmp, graph)
        self.assertFalse(audit["ok"])
        joined = " ".join(audit["errors"])
        self.assertIn("precache does not cover", joined)
        self.assertIn("display", joined)


class TestOperationStubAudit(unittest.TestCase):
    def test_typed_parameters_and_consent_clinic(self):
        graph = load("clinic.whole")
        with tempfile.TemporaryDirectory() as tmp:
            generate_native(graph, tmp)
            audit = audit_operation_stubs(graph, tmp)
            swift = (Path(tmp) / "ios/AppIntents.swift").read_text(
                encoding="utf-8")
            kotlin = (Path(tmp) / "android/AppFunctions.kt").read_text(
                encoding="utf-8")
        self.assertTrue(audit["ok"], audit["errors"])
        book = audit["operations"]["BookAppointment"]
        self.assertEqual(book["consent_gated"], ["ShareRecords"])
        self.assertEqual(book["swift"]["params"],
                         {"patient": "String", "doctor": "String",
                          "day": "Date", "slot": "String"})
        self.assertEqual(book["kotlin"]["params"]["day"], "LocalDate")
        self.assertIn('@ConsentGated("ShareRecords")', kotlin)
        self.assertIn('wholeConsentGates: [String] = ["ShareRecords"]',
                      swift)
        self.assertIn("CONSENT GATE", swift)
        self.assertIn("CONSENT GATE", kotlin)
        # Ungated operations are explicitly ungated, not unmarked.
        self.assertEqual(
            audit["operations"]["RegisterPatient"]["swift"]
            ["consent_gates"], [])

    def test_money_and_quantity_types_inventory(self):
        graph = load("inventory.whole")
        with tempfile.TemporaryDirectory() as tmp:
            generate_native(graph, tmp)
            audit = audit_operation_stubs(graph, tmp)
        self.assertTrue(audit["ok"], audit["errors"])
        add = audit["operations"]["AddProduct"]
        self.assertEqual(add["consent_gated"], ["AgentRestock"])
        self.assertEqual(add["swift"]["params"]["price"], "Decimal")
        self.assertEqual(add["swift"]["params"]["stock"], "Int")
        self.assertEqual(add["kotlin"]["params"]["price"], "Long")
        self.assertEqual(add["kotlin"]["params"]["stock"], "Int")

    def test_type_mapping_table(self):
        cases = {
            "Text": ("String", "String"),
            "Money": ("Decimal", "Long"),
            "Quantity": ("Int", "Int"),
            "Decimal": ("Double", "Double"),
            "Boolean": ("Bool", "Boolean"),
            "Date": ("Date", "LocalDate"),
            "DateTime": ("Date", "LocalDateTime"),
            "Url": ("URL", "String"),
            "List<Quantity>": ("[Int]", "List<Int>"),
            "Patient": ("String", "String"),   # entity reference id
            None: ("String", "String"),        # untyped
        }
        for whole_type, (swift, kotlin) in cases.items():
            self.assertEqual(swift_type_for(whole_type), swift, whole_type)
            self.assertEqual(kotlin_type_for(whole_type), kotlin, whole_type)
        self.assertEqual(swift_type_for("Quantity", optional=True), "Int?")
        self.assertEqual(kotlin_type_for("Quantity", optional=True), "Int?")

    def test_optional_and_list_inputs_in_stubs(self):
        graph = parse(
            'product Solo {\n'
            '  outcome: "One thing."\n'
            '  targets: [ios, android]\n'
            '}\n'
            'actor Owner\n'
            'operation Adjust {\n'
            '  actor: Owner\n'
            '  input: [amounts: List<Money>, note: Text optional, '
            'flag: Boolean]\n'
            '  effect: "adjust"\n'
            '}\n')
        with tempfile.TemporaryDirectory() as tmp:
            generate_native(graph, tmp)
            audit = audit_operation_stubs(graph, tmp)
        self.assertTrue(audit["ok"], audit["errors"])
        params = audit["operations"]["Adjust"]
        self.assertEqual(params["swift"]["params"],
                         {"amounts": "[Decimal]", "note": "String?",
                          "flag": "Bool"})
        self.assertEqual(params["kotlin"]["params"],
                         {"amounts": "List<Long>", "note": "String?",
                          "flag": "Boolean"})

    def test_removed_consent_marking_fails_audit(self):
        graph = load("clinic.whole")
        with tempfile.TemporaryDirectory() as tmp:
            generate_native(graph, tmp)
            kotlin_path = Path(tmp) / "android/AppFunctions.kt"
            kotlin = kotlin_path.read_text(encoding="utf-8").replace(
                '    @ConsentGated("ShareRecords")\n', "")
            kotlin_path.write_text(kotlin, encoding="utf-8")
            audit = audit_operation_stubs(graph, tmp)
        self.assertFalse(audit["ok"])
        self.assertIn("BookAppointment", " ".join(audit["errors"]))

    def test_consent_gates_helper(self):
        gates = consent_gates(load("clinic.whole"))
        self.assertEqual([gate["name"] for gate in gates["BookAppointment"]],
                         ["ShareRecords"])
        # Barbershop Pay is covered by PaymentConsent (W046 audit);
        # it must appear as a native consent gate, not vanish.
        barber_gates = consent_gates(load("barbershop.whole"))
        self.assertEqual([gate["name"] for gate in barber_gates["Pay"]],
                         ["PaymentConsent"])


class TestAllExamplesAuditClean(unittest.TestCase):
    def test_every_example_passes_all_three_audits(self):
        for path in sorted((ROOT / "examples").glob("*.whole")):
            if path.name == "broken.whole":
                continue
            graph = parse(path.read_text(encoding="utf-8"))
            with tempfile.TemporaryDirectory() as tmp:
                generate_combined(graph, tmp)
                for name, audit in (
                        ("pwa", audit_pwa(tmp, graph)),
                        ("desktop", audit_desktop_scaffold(tmp, graph)),
                        ("stubs", audit_operation_stubs(graph, tmp))):
                    self.assertTrue(
                        audit["ok"],
                        f"{path.name} {name}: {audit['errors']}")


if __name__ == "__main__":
    unittest.main()
