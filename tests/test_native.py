import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole.parser import parse
from whole.native import generate_native

ROOT = os.path.join(os.path.dirname(__file__), "..")

EXPECTED_FILES = {
    "pwa/index.html",
    "pwa/manifest.webmanifest",
    "pwa/sw.js",
    "pwa/icon.svg",
    "pwa/offline.html",
    "deeplinks.json",
    "ios/AppIntents.swift",
    "android/AppFunctions.kt",
    "checklists/windows.md",
    "checklists/macos.md",
    "checklists/linux.md",
    "checklists/ios.md",
    "checklists/android.md",
    "native-manifest.json",
}

OPERATIONS = {"BookHaircut", "CancelBooking", "Pay"}


def load(name):
    with open(os.path.join(ROOT, "examples", name), encoding="utf-8") as f:
        return parse(f.read())


class TestNative(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = os.path.join(self.tmp.name, "native")
        self.result = generate_native(load("barbershop.whole"), self.out)

    def read(self, relative):
        with open(os.path.join(self.out, relative), encoding="utf-8") as f:
            return f.read()

    def test_all_files_generated_and_reported(self):
        self.assertEqual(set(self.result["files"]), EXPECTED_FILES)
        self.assertEqual(self.result["product"], "Barbershop")
        self.assertIn("ios", self.result["targets"])
        self.assertIn("android", self.result["targets"])
        for relative in EXPECTED_FILES:
            self.assertTrue(
                os.path.isfile(os.path.join(self.out, relative)), relative)

    def test_pwa_manifest_valid_with_design_tokens(self):
        manifest = json.loads(self.read("pwa/manifest.webmanifest"))
        self.assertEqual(manifest["name"], "Barbershop")
        self.assertEqual(manifest["short_name"], "Barbershop")
        self.assertEqual(manifest["start_url"], ".")
        self.assertEqual(manifest["display"], "standalone")
        self.assertEqual(manifest["background_color"], "#EEE2B2")
        self.assertEqual(manifest["theme_color"], "#F5C518")
        self.assertTrue(manifest["icons"])
        self.assertTrue(all(icon["src"] == "icon.svg"
                            for icon in manifest["icons"]))

    def test_pwa_index_links_manifest_and_registers_service_worker(self):
        index = self.read("pwa/index.html")
        self.assertIn("Barbershop", index)
        self.assertIn('rel="manifest"', index)
        self.assertIn("manifest.webmanifest", index)
        self.assertIn("serviceWorker", index)
        self.assertIn("sw.js", index)

    def test_service_worker_cache_first_with_offline_fallback(self):
        sw = self.read("pwa/sw.js")
        self.assertIn("barbershop-pwa-v1", sw)  # versioned cache name
        self.assertIn("caches.open", sw)
        self.assertIn("caches.match", sw)
        self.assertIn("offline.html", sw)

    def test_icon_and_offline_page_use_tokens(self):
        icon = self.read("pwa/icon.svg")
        self.assertIn("#F5C518", icon)
        self.assertIn("#111212", icon)
        self.assertIn(">B<", icon)
        offline = self.read("pwa/offline.html")
        self.assertIn("Barbershop", offline)
        self.assertIn("offline", offline.lower())

    def test_deeplinks_cover_operations_journeys_surfaces(self):
        links = json.loads(self.read("deeplinks.json"))
        self.assertEqual(set(links["operations"]), OPERATIONS)
        for name in OPERATIONS:
            entry = links["operations"][name]
            self.assertEqual(entry["path"], f"/operations/{name}")
            self.assertEqual(
                entry["url"], f"whole://barbershop/operations/{name}")
        self.assertEqual(links["journeys"]["BookAndPay"]["path"],
                         "/journeys/BookAndPay")
        self.assertEqual(links["surfaces"]["CustomerApp"]["path"],
                         "/surfaces/CustomerApp")
        self.assertEqual(links["scheme"], "whole://barbershop")
        self.assertTrue(links["universal_links"]["notes"])
        self.assertTrue(links["app_links"]["notes"])

    def test_swift_app_intent_stubs_are_honest(self):
        swift = self.read("ios/AppIntents.swift")
        self.assertIn("AppIntent", swift)
        self.assertIn("Xcode", swift)
        self.assertIn("NOT compiled", swift)
        for name in OPERATIONS:
            self.assertIn(name, swift)
            self.assertIn(f"struct {name}Intent: AppIntent", swift)
        self.assertIn("@Parameter", swift)
        self.assertIn("var barber: String", swift)
        self.assertIn("func perform()", swift)
        self.assertIn("IntentResult", swift)
        self.assertIn("TODO", swift)
        self.assertIn("create Booking with status confirmed", swift)

    def test_kotlin_app_function_stubs_are_honest(self):
        kotlin = self.read("android/AppFunctions.kt")
        self.assertIn("NOT compiled", kotlin)
        self.assertIn("suspend fun bookHaircut(barber: String", kotlin)
        for name in OPERATIONS:
            self.assertIn(name, kotlin)
        self.assertEqual(kotlin.count("suspend fun"), len(OPERATIONS))
        self.assertIn("TODO(", kotlin)
        self.assertIn("SlotTaken", kotlin)  # failure branch in KDoc

    def test_checklists_mention_signing_store_account_honestly(self):
        for target in ("windows", "macos", "linux", "ios", "android"):
            text = self.read(f"checklists/{target}.md").lower()
            for needle in ("signing", "store", "account", "not done"):
                self.assertIn(needle, text, f"{target}: {needle}")

    def test_native_manifest_status_is_honest(self):
        manifest = json.loads(self.read("native-manifest.json"))
        self.assertEqual(manifest["product"], "Barbershop")
        self.assertEqual(set(manifest["operations"]), OPERATIONS)
        self.assertEqual(set(manifest["files"]), EXPECTED_FILES)
        self.assertEqual(manifest["status"]["pwa"]["status"], "generated")
        self.assertEqual(manifest["status"]["ios"]["status"],
                         "stubs+checklist")
        self.assertEqual(manifest["status"]["android"]["status"],
                         "stubs+checklist")
        for desktop in ("windows", "macos", "linux"):
            self.assertIn("checklist", manifest["status"][desktop]["status"])
            self.assertIn("PWA-install",
                          manifest["status"][desktop]["status"])
        self.assertTrue(manifest["honest_limits"])

    def test_identifier_escaping_for_awkward_names(self):
        graph = {"version": "0.1", "nodes": [
            {"id": "product:9 Lives!", "kind": "product",
             "name": "9 Lives!", "extends": None, "line": 1,
             "fields": {"targets": ["ios", "android"]}},
            {"id": "operation:123 pay-now", "kind": "operation",
             "name": "123 pay-now", "extends": None, "line": 2,
             "fields": {"actor": "Customer",
                        "input": ["class", "unit price", "unit-price"],
                        "effect": 'say "hi" \\ now',
                        "failure": "Nope: try again"}},
        ]}
        with tempfile.TemporaryDirectory() as tmp:
            result = generate_native(graph, tmp)
            self.assertEqual(result["product"], "9 Lives!")
            with open(os.path.join(tmp, "ios/AppIntents.swift"),
                      encoding="utf-8") as f:
                swift = f.read()
            with open(os.path.join(tmp, "android/AppFunctions.kt"),
                      encoding="utf-8") as f:
                kotlin = f.read()
            with open(os.path.join(tmp, "deeplinks.json"),
                      encoding="utf-8") as f:
                links = json.load(f)
        # Sanitised type/function names, reserved words dodged, dupes split.
        self.assertIn("struct Operation123PayNowIntent: AppIntent", swift)
        self.assertIn("var classValue: String", swift)
        self.assertIn("var unitPrice: String", swift)
        self.assertIn("var unitPrice2: String", swift)
        self.assertIn('say \\"hi\\" \\\\ now', swift)
        self.assertIn("suspend fun operation123PayNow(", kotlin)
        self.assertIn("classValue: String", kotlin)
        self.assertIn("unitPrice2: String", kotlin)
        self.assertEqual(links["scheme"], "whole://9-lives")
        self.assertEqual(
            links["operations"]["123 pay-now"]["path"],
            "/operations/123%20pay-now")

    def test_graph_without_operations_still_generates(self):
        graph = {"version": "0.1", "nodes": [
            {"id": "product:Solo", "kind": "product", "name": "Solo",
             "extends": None, "line": 1, "fields": {"targets": ["web"]}},
        ]}
        with tempfile.TemporaryDirectory() as tmp:
            result = generate_native(graph, tmp)
            self.assertEqual(set(result["files"]), EXPECTED_FILES)
            for relative in EXPECTED_FILES:
                self.assertTrue(
                    os.path.isfile(os.path.join(tmp, relative)), relative)


if __name__ == "__main__":
    unittest.main()
