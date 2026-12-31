import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole.parser import parse
from whole.native_assets import (
    ICON_SIZES, MASKABLE_SIZES, assess_platforms, derive_store_listing,
    generate_desktop_scaffold, generate_icon_set, generate_native_assets,
    generate_store_assets, privacy_declaration, probe_toolchains,
    render_icon_png, screenshot_spec, verify_png,
)

ROOT = os.path.join(os.path.dirname(__file__), "..")


def load(name):
    with open(os.path.join(ROOT, "examples", name), encoding="utf-8") as f:
        return parse(f.read())


def parse_png_independently(data):
    """Test-side PNG re-parse: signature, chunk CRCs, IHDR, pixels.

    Deliberately does not call the module's verify_png for the core
    assertions, so encoder and checker cannot share a blind spot.
    Returns (width, height, {(x, y): (r, g, b, a)} sampler fn).
    """
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "bad signature"
    pos, idat, width, height = 8, b"", None, None
    tags = []
    while pos < len(data):
        (length,) = struct.unpack(">I", data[pos:pos + 4])
        tag = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + length]
        (crc,) = struct.unpack(">I", data[pos + 8 + length:
                                            pos + 12 + length])
        assert zlib.crc32(tag + body) & 0xFFFFFFFF == crc, tag
        tags.append(tag)
        if tag == b"IHDR":
            width, height, depth, colour = struct.unpack(
                ">IIBB", body[:10])
            assert (depth, colour) == (8, 6), (depth, colour)
        elif tag == b"IDAT":
            idat += body
        pos += 12 + length
    assert tags[0] == b"IHDR" and tags[-1] == b"IEND", tags
    raw = zlib.decompress(idat)
    stride = 1 + width * 4
    assert len(raw) == stride * height
    assert all(raw[y * stride] == 0 for y in range(height)), "filters"

    def pixel(x, y):
        off = y * stride + 1 + x * 4
        return tuple(raw[off:off + 4])

    return width, height, pixel


def fake_probe(present, system="Linux", sdk=False):
    tools = {}
    for name in ("node", "npm", "java", "gradle", "swift", "dotnet",
                 "cargo", "rustc", "electron", "tauri", "xcodebuild",
                 "adb"):
        tools[name] = {"present": name in present,
                       "path": f"/fake/{name}" if name in present else None,
                       "version": "1.0.0" if name in present else None,
                       "version_line": None, "source": "PATH",
                       "error": None}
    return {"platform": {"system": system, "machine": "x86_64",
                         "python": "3.12"},
            "tools": tools,
            "android_sdk": {"env_var_set": sdk, "path": "/sdk" if sdk
                            else None, "exists": sdk},
            "notes": []}


class TestPngIcons(unittest.TestCase):
    def test_rendered_icon_is_valid_png_with_branded_pixels(self):
        data = render_icon_png(512, "#EEE2B2", "#F5C518", "#111212", "B")
        width, height, pixel = parse_png_independently(data)
        self.assertEqual((width, height), (512, 512))
        self.assertEqual(pixel(2, 2), (0xEE, 0xE2, 0xB2, 255))  # ground
        # Accent square present away from the letter (top area).
        self.assertEqual(pixel(256, 80), (0xF5, 0xC5, 0x18, 255))
        # Ink initial present somewhere in the centre band.
        ink = (0x11, 0x12, 0x12, 255)
        self.assertTrue(any(pixel(x, y) == ink
                            for y in range(150, 362, 7)
                            for x in range(150, 362, 7)))
        self.assertTrue(verify_png(data)["valid"])

    def test_verify_png_rejects_corruption(self):
        data = bytearray(render_icon_png(64))
        data[-20] ^= 0xFF
        self.assertFalse(verify_png(bytes(data))["valid"])
        self.assertFalse(verify_png(b"not a png")["valid"])

    def test_icon_set_sizes_maskable_and_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = generate_icon_set(load("clinic.whole"), tmp)
            self.assertEqual(result["initial"], "C")
            self.assertEqual(result["tokens"]["accent"], "#1B8FA6")
            for size in ICON_SIZES:
                path = os.path.join(tmp, f"icons/icon-{size}.png")
                with open(path, "rb") as f:
                    width, height, _ = parse_png_independently(f.read())
                self.assertEqual((width, height), (size, size))
            self.assertIn(48, ICON_SIZES)
            self.assertIn(1024, ICON_SIZES)
            for size in MASKABLE_SIZES:
                path = os.path.join(
                    tmp, f"icons/icon-maskable-{size}.png")
                with open(path, "rb") as f:
                    data = f.read()
                width, height, pixel = parse_png_independently(data)
                self.assertEqual((width, height), (size, size))
                # Maskable: corners are full-bleed background, and the
                # accent stays inside the safe zone (no accent at the
                # 11% inset a normal icon would use at top-centre).
                self.assertEqual(pixel(1, 1), (0xF4, 0xF8, 0xF7, 255))
                self.assertNotEqual(pixel(size // 2, int(size * 0.12)),
                                    (0x1B, 0x8F, 0xA6, 255))
            with open(os.path.join(tmp, "icons/icons.json"),
                      encoding="utf-8") as f:
                index = json.load(f)
            purposes = {e["purpose"] for e in index["manifest_icons"]}
            self.assertEqual(purposes, {"any", "maskable"})
            self.assertTrue(all(e["type"] == "image/png"
                                for e in index["manifest_icons"]))
            for relative in result["files"]:
                self.assertTrue(os.path.isfile(
                    os.path.join(tmp, relative)), relative)


class TestProbeAndAssessment(unittest.TestCase):
    def test_probe_structure_with_injected_tools(self):
        present = {"node": "/fake/node", "java": "/fake/java"}
        versions = {"/fake/node": (0, "v20.11.0\n", ""),
                    "/fake/java": (0, "", 'openjdk version "17.0.9"\n')}

        def runner(argv, timeout):
            self.assertGreater(timeout, 0)
            return versions[argv[0]]

        probe = probe_toolchains(which=present.get, runner=runner,
                                 environ={}, system="Linux")
        self.assertEqual(probe["platform"]["system"], "Linux")
        self.assertTrue(probe["tools"]["node"]["present"])
        self.assertEqual(probe["tools"]["node"]["version"], "20.11.0")
        # java prints its version to stderr; still parsed.
        self.assertEqual(probe["tools"]["java"]["version"], "17.0.9")
        for absent in ("npm", "gradle", "swift", "dotnet", "cargo",
                       "electron", "tauri"):
            entry = probe["tools"][absent]
            self.assertFalse(entry["present"], absent)
            self.assertIsNone(entry["path"])
            self.assertIsNone(entry["version"])
        self.assertFalse(probe["android_sdk"]["exists"])

    def test_probe_timeout_and_project_packages(self):
        def runner(argv, timeout):
            raise subprocess.TimeoutExpired(argv, timeout)

        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "package.json"), "w",
                      encoding="utf-8") as f:
                json.dump({"devDependencies": {"electron": "^31.0.0"}},
                           f)
            probe = probe_toolchains(
                which=lambda n: "/fake/node" if n == "node" else None,
                runner=runner, environ={}, system="Linux",
                project_dir=tmp)
        self.assertTrue(probe["tools"]["node"]["present"])
        self.assertIn("timed out", probe["tools"]["node"]["error"])
        electron = probe["tools"]["electron"]
        self.assertTrue(electron["present"])
        self.assertIn("declared", electron["source"])

    def test_real_probe_structure(self):
        probe = probe_toolchains(timeout=5)
        for name in ("node", "npm", "java", "gradle", "swift",
                     "dotnet", "cargo", "electron", "tauri"):
            entry = probe["tools"][name]
            self.assertIsInstance(entry["present"], bool, name)
            if entry["present"]:
                self.assertTrue(entry["path"], name)
        assessment = assess_platforms(probe)
        self.assertEqual(set(assessment),
                         {"pwa", "ios", "android", "windows", "macos",
                          "linux"})
        for platform_name, entry in assessment.items():
            self.assertIn(entry["level"],
                          {"assets", "scaffold", "buildable"})
            self.assertTrue(entry["furthest_artifact"], platform_name)

    def test_assessment_is_honest_without_toolchains(self):
        assessment = assess_platforms(fake_probe(set()))
        self.assertEqual(assessment["ios"]["level"], "assets")
        self.assertTrue(any("macOS" in b
                            for b in assessment["ios"]["blockers"]))
        self.assertEqual(assessment["android"]["level"], "assets")
        self.assertTrue(any("JDK" in b
                            for b in assessment["android"]["blockers"]))
        for desktop in ("windows", "macos", "linux"):
            self.assertEqual(assessment[desktop]["level"], "scaffold")
            self.assertIn("no desktop binary",
                          assessment[desktop]["furthest_artifact"])
            self.assertTrue(assessment[desktop]["account_gated"])

    def test_assessment_buildable_only_with_real_toolchains(self):
        mac = assess_platforms(
            fake_probe({"swift", "xcodebuild", "node", "electron"},
                       system="Darwin"))
        self.assertEqual(mac["ios"]["level"], "buildable")
        self.assertIn("signing", mac["ios"]["furthest_artifact"])
        self.assertEqual(mac["macos"]["level"], "buildable")
        android = assess_platforms(
            fake_probe({"java", "gradle"}, sdk=True))
        self.assertEqual(android["android"]["level"], "buildable")
        self.assertIn("unsigned", android["android"]
                      ["furthest_artifact"])
        # java+gradle without the SDK is not buildable.
        no_sdk = assess_platforms(fake_probe({"java", "gradle"}))
        self.assertEqual(no_sdk["android"]["level"], "assets")


class TestStoreAssets(unittest.TestCase):
    def test_listing_derivation_per_example(self):
        cases = {"barbershop.whole": ("Barbershop", "Lifestyle"),
                 "clinic.whole": ("Clinic Desk", "Medical"),
                 "inventory.whole": ("Corner Shop", "Business")}
        for filename, (name, category) in cases.items():
            listing = derive_store_listing(load(filename))
            self.assertEqual(listing["name"], name, filename)
            self.assertEqual(listing["category"]["label"], category,
                             filename)
            self.assertTrue(listing["category"]["matched_keywords"],
                            filename)
            self.assertIn("guess", listing["category"]["confidence"])
            self.assertLessEqual(len(listing["short_description"]), 80)
            self.assertTrue(listing["keywords"], filename)
            play = listing["stores"]["google_play"]
            self.assertLessEqual(len(play["short_description"]), 80)
            self.assertLessEqual(len(play["title"]), 30)
            apple = listing["stores"]["app_store"]
            self.assertLessEqual(len(apple["subtitle"]), 30)
            self.assertLessEqual(len(apple["keywords"]), 100)
            self.assertEqual(apple["icon"], "icons/icon-1024.png")
            self.assertEqual(play["icon"], "icons/icon-512.png")

    def test_full_description_comes_from_graph(self):
        listing = derive_store_listing(load("barbershop.whole"))
        full = listing["full_description"]
        self.assertIn("Customers book and pay for haircuts", full)
        self.assertIn("Book Haircut", full)
        self.assertIn("Deliberately not: marketplace", full)
        self.assertTrue(listing["human_must_supply"])

    def test_screenshot_spec_scenes_from_journeys(self):
        spec = screenshot_spec(load("clinic.whole"))
        self.assertIn("spec only", spec["status"])
        self.assertEqual(
            spec["stores"]["app_store"]["iphone_6_7"]["size"],
            "1290x2796")
        self.assertEqual(
            spec["stores"]["google_play"]["feature_graphic"]["size"],
            "1024x500")
        ids = [scene["id"] for scene in spec["scenes"]]
        self.assertEqual(ids[0], "hero")
        for expected in ("bookvisit-main", "bookvisit-empty",
                         "bookvisit-error", "bookvisit-offline"):
            self.assertIn(expected, ids)
        main = next(s for s in spec["scenes"]
                    if s["id"] == "bookvisit-main")
        self.assertIn("BookAppointment", main["steps"])

    def test_privacy_declaration_derivation(self):
        clinic = privacy_declaration(load("clinic.whole"))
        self.assertIn("DRAFT", clinic["status"])
        self.assertIn("Patient.condition",
                      clinic["categories"]["health data"])
        self.assertIn("Patient.phone",
                      clinic["categories"]["contact info"])
        self.assertIn("visible to Receptionist",
                      clinic["entity_privacy"]["Patient"])
        self.assertEqual(clinic["consent"][0]["name"], "ShareRecords")
        self.assertTrue(any("shared with third parties" in q
                            for q in clinic["open_questions"]))
        for entry in clinic["data_collected"]:
            self.assertIn("UNKNOWN", entry["shared_with_third_parties"])
        shop = privacy_declaration(load("inventory.whole"))
        self.assertIn("Product.price",
                      shop["categories"]["financial info"])
        # Product.name is catalogue content, not personal data.
        self.assertNotIn("Product.name",
                         shop["categories"].get(
                             "identifiers / user content", []))

    def test_store_assets_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = generate_store_assets(load("barbershop.whole"), tmp)
            for relative in ("store/listing.json",
                             "store/screenshots.json",
                             "store/privacy.json",
                             "store/release-notes.md"):
                self.assertIn(relative, result["files"])
                self.assertTrue(os.path.isfile(
                    os.path.join(tmp, relative)), relative)
            with open(os.path.join(tmp, "store/release-notes.md"),
                      encoding="utf-8") as f:
                notes = f.read()
            self.assertIn("template", notes.lower())
            self.assertIn("<x.y.z>", notes)
            self.assertIn("Book Haircut", notes)


class TestDesktopScaffold(unittest.TestCase):
    def test_scaffold_files_and_honesty(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = generate_desktop_scaffold(
                load("barbershop.whole"), tmp)
            self.assertEqual(result["status"], "scaffold")
            self.assertFalse(result["built"])
            self.assertFalse(result["downloaded"])
            for relative in result["files"]:
                self.assertTrue(os.path.isfile(
                    os.path.join(tmp, relative)), relative)

            def read(relative):
                with open(os.path.join(tmp, relative),
                          encoding="utf-8") as f:
                    return f.read()

            package = json.loads(read("desktop/electron/package.json"))
            self.assertEqual(package["name"], "barbershop")
            self.assertIn("com.example", package["build"]["appId"])
            self.assertIn("SCAFFOLD ONLY", package["_whole_scaffold"])
            main_js = read("desktop/electron/main.js")
            self.assertIn("contextIsolation: true", main_js)
            self.assertIn("nodeIntegration: false", main_js)
            self.assertIn("sandbox: true", main_js)
            self.assertIn("../../pwa/index.html", main_js)
            conf = json.loads(read("desktop/tauri/tauri.conf.json"))
            self.assertEqual(conf["productName"], "Barbershop")
            self.assertIn("com.example", conf["identifier"])
            self.assertEqual(conf["build"]["frontendDist"],
                             "../../pwa")
            self.assertIn("../../icons/icon-512.png",
                          conf["bundle"]["icon"])
            self.assertIn("SCAFFOLD ONLY", read("desktop/README.md"))
            self.assertIn("tauri::Builder",
                          read("desktop/tauri/src/main.rs"))


class TestGenerateNativeAssets(unittest.TestCase):
    def test_end_to_end_with_fake_probe(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest = generate_native_assets(
                load("barbershop.whole"), tmp,
                probe=fake_probe({"node", "npm"}))
            self.assertEqual(manifest["product"], "Barbershop")
            self.assertFalse(manifest["build"]["attempted"])
            self.assertIn("scaffold", manifest["build"]["reason"])
            self.assertTrue(manifest["toolchain"]["node"]["present"])
            self.assertFalse(manifest["toolchain"]["cargo"]["present"])
            self.assertEqual(
                manifest["assessment"]["windows"]["level"], "scaffold")
            self.assertTrue(manifest["honest_limits"])
            for relative in manifest["files"]:
                self.assertTrue(os.path.isfile(
                    os.path.join(tmp, relative)), relative)
            with open(os.path.join(tmp, "toolchain-report.json"),
                      encoding="utf-8") as f:
                report = json.load(f)
            self.assertIn("probe", report)
            self.assertIn("assessment", report)

    def test_minimal_graph_still_generates(self):
        graph = {"version": "0.1", "nodes": [
            {"id": "product:Solo", "kind": "product", "name": "Solo",
             "extends": None, "line": 1,
             "fields": {"targets": ["web"],
                        "outcome": "One person tracks one thing."}}]}
        with tempfile.TemporaryDirectory() as tmp:
            manifest = generate_native_assets(
                graph, tmp, probe=fake_probe(set()))
            self.assertEqual(manifest["product"], "Solo")
            self.assertTrue(os.path.isfile(
                os.path.join(tmp, "icons/icon-512.png")))
            listing = derive_store_listing(graph)
            self.assertEqual(listing["category"]["label"],
                             "Productivity")  # documented fallback
            self.assertEqual(listing["category"]["matched_keywords"],
                             [])


if __name__ == "__main__":
    unittest.main()
