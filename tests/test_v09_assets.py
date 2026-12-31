"""v0.9 external assets: split generated apps, strict CSP, SRI,
byte budgets, precache, write_external_build, native PWA mode."""
import base64
import gzip
import hashlib
import html as html_mod
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole.parser import parse, by_kind
from whole.generator import web_app, manifests
from whole.assets import (
    AssetError, asset_manifest, byte_budget, integrity_sha384,
    precache_js, precache_list, split_web_app, strict_csp,
    write_external_build)
from whole import native as native_mod
from whole.native import generate_native

ROOT = os.path.join(os.path.dirname(__file__), "..")
EXAMPLES = ["barbershop.whole", "clinic.whole", "inventory.whole",
            "logistics.whole", "school-fees.whole", "lvnchess.whole"]


def load(name):
    with open(os.path.join(ROOT, "examples", name), encoding="utf-8") as f:
        return parse(f.read())


def csp_of(index_html):
    match = re.search(
        r'<meta http-equiv="Content-Security-Policy" content="([^"]*)">',
        index_html)
    assert match, "no CSP meta"
    return html_mod.unescape(match.group(1))


def directives(policy):
    out = {}
    for part in policy.split(";"):
        part = part.strip()
        if part:
            name, _, sources = part.partition(" ")
            out[name] = sources.split()
    return out


class TestSplitGeneratedExamples(unittest.TestCase):
    def test_split_every_example_strict_and_intact(self):
        for name in EXAMPLES:
            with self.subTest(example=name):
                graph = load(name)
                page = web_app(graph)
                result = split_web_app(page)
                index = result["index_html"]
                self.assertEqual(result["mode"], "external")
                self.assertEqual(result["files"],
                                 ["index.html", "app.css", "app.js"])
                self.assertEqual(result["warnings"], [])
                # No inline blocks, no unsafe-inline anywhere.
                self.assertNotIn("<style", index)
                self.assertNotIn("unsafe-inline", index)
                self.assertNotIn("unsafe-eval", index)
                scripts = re.findall(r"<script\b[^>]*>", index)
                self.assertEqual(len(scripts), 1)
                self.assertIn('src="app.js"', scripts[0])
                self.assertIn("defer", scripts[0])
                links = re.findall(r'<link rel="stylesheet"[^>]*>', index)
                self.assertEqual(len(links), 1)
                self.assertIn('href="app.css"', links[0])
                # Integrity attributes verify against the asset bytes.
                for tag, asset in ((links[0], "app.css"),
                                   (scripts[0], "app.js")):
                    integrity = re.search(
                        r'integrity="(sha384-[^"]+)"', tag).group(1)
                    raw = result["assets"][asset].encode("utf-8")
                    expected = "sha384-" + base64.b64encode(
                        hashlib.sha384(raw).digest()).decode("ascii")
                    self.assertEqual(integrity, expected)
                    entry = result["asset_manifest"][asset]
                    self.assertEqual(entry["integrity"], expected)
                    self.assertEqual(entry["bytes"], len(raw))
                    self.assertEqual(
                        entry["sha256"],
                        hashlib.sha256(raw).hexdigest())
                    self.assertEqual(
                        entry["gzip_bytes"],
                        len(gzip.compress(raw, compresslevel=9, mtime=0)))
                # Content survived the move; page body untouched.
                product = by_kind(graph, "product")[0]
                self.assertIn(product["name"], index)
                self.assertIn("Audit log", index)
                self.assertIn("localStorage", result["assets"]["app.js"])
                design = by_kind(graph, "design")[0]["fields"]
                self.assertIn(str(design["background"]),
                              result["assets"]["app.css"])
                # Original inline blocks are exactly the assets
                # (modulo the ensured trailing newline).
                inline_css = re.search(
                    r"<style>(.*)</style>", page, re.S).group(1)
                inline_js = re.search(
                    r"<script>(.*)</script>", page, re.S).group(1)
                self.assertEqual(result["assets"]["app.css"],
                                 inline_css.rstrip("\n") + "\n")
                self.assertEqual(result["assets"]["app.js"],
                                 inline_js.rstrip("\n") + "\n")

    def test_csp_is_strict(self):
        result = split_web_app(web_app(load("barbershop.whole")))
        policy = result["csp"]
        self.assertEqual(csp_of(result["index_html"]), policy)
        self.assertEqual(result["csp_header"],
                         ("Content-Security-Policy", policy))
        self.assertIn(policy, html_mod.unescape(result["csp_meta"]))
        d = directives(policy)
        self.assertEqual(d["default-src"], ["'none'"])
        self.assertEqual(d["script-src"], ["'self'"])
        self.assertEqual(d["style-src"], ["'self'"])
        self.assertEqual(d["connect-src"], ["'self'"])
        self.assertEqual(d["img-src"], ["'self'", "data:"])
        self.assertEqual(d["font-src"], ["'self'"])
        self.assertEqual(d["worker-src"], ["'self'"])
        self.assertEqual(d["manifest-src"], ["'self'"])
        self.assertEqual(d["base-uri"], ["'self'"])
        self.assertEqual(d["form-action"], ["'self'"])
        self.assertEqual(d["frame-ancestors"], ["'none'"])
        self.assertEqual(d["object-src"], ["'none'"])
        self.assertNotIn("unsafe-inline", policy)
        self.assertNotIn("unsafe-eval", policy)
        self.assertNotIn("*", policy)

    def test_csp_extra_sources_validated(self):
        policy = strict_csp(connect_src=["https://api.example.com:8443"],
                            img_src=["blob:"])
        d = directives(policy)
        self.assertEqual(d["connect-src"],
                         ["'self'", "https://api.example.com:8443"])
        self.assertEqual(d["img-src"], ["'self'", "data:", "blob:"])
        for bad in ("'unsafe-inline'", "'unsafe-eval'", "*",
                    "https://x.example; script-src *", "http://x.example",
                    "data:"):
            with self.subTest(bad=bad):
                with self.assertRaises(AssetError):
                    strict_csp(connect_src=[bad])

    def test_byte_budget_reported_and_consistent(self):
        page = web_app(load("clinic.whole"))
        result = split_web_app(page)
        budget = result["budget"]
        self.assertEqual(budget["html_bytes"],
                         len(result["index_html"].encode("utf-8")))
        self.assertEqual(budget["css_bytes"],
                         len(result["assets"]["app.css"].encode()))
        self.assertEqual(budget["js_bytes"],
                         len(result["assets"]["app.js"].encode()))
        self.assertEqual(budget["total_bytes"],
                         budget["html_bytes"] + budget["css_bytes"]
                         + budget["js_bytes"])
        self.assertEqual(budget["total_gzip_bytes"],
                         budget["html_gzip_bytes"]
                         + budget["css_gzip_bytes"]
                         + budget["js_gzip_bytes"])
        self.assertEqual(budget["original_bytes"], len(page.encode()))
        self.assertLess(budget["total_gzip_bytes"],
                        budget["total_bytes"] // 2)
        # byte_budget/asset_manifest agree as standalone helpers.
        self.assertEqual(
            byte_budget(result["index_html"], result["assets"]),
            {k: v for k, v in budget.items()
             if not k.startswith("original_")})
        self.assertEqual(asset_manifest(result["assets"]),
                         result["asset_manifest"])
        self.assertEqual(integrity_sha384("x"),
                         integrity_sha384(b"x"))

    def test_determinism_and_hashed_names(self):
        page = web_app(load("inventory.whole"))
        first, second = split_web_app(page), split_web_app(page)
        self.assertEqual(first, second)
        hashed = split_web_app(page, hashed=True)
        css_name, js_name = hashed["files"][1], hashed["files"][2]
        self.assertRegex(css_name, r"^app\.[0-9a-f]{12}\.css$")
        self.assertRegex(js_name, r"^app\.[0-9a-f]{12}\.js$")
        self.assertIn(hashlib.sha256(
            hashed["assets"][css_name].encode()).hexdigest()[:12],
            css_name)
        self.assertEqual(hashed, split_web_app(page, hashed=True))
        self.assertIn(f'href="{css_name}"', hashed["index_html"])
        self.assertIn(f'src="{js_name}"', hashed["index_html"])
        self.assertEqual(hashed["precache"],
                         ["./", "./index.html", "./" + css_name,
                          "./" + js_name])
        changed = split_web_app(page.replace("Audit log", "Audit Log"),
                                hashed=True)
        self.assertEqual(changed["files"][1], css_name)  # css unchanged
        self.assertEqual(changed["files"][2], js_name)   # js unchanged

    @unittest.skipUnless(shutil.which("node"), "node not available")
    def test_external_js_is_valid(self):
        result = split_web_app(web_app(load("barbershop.whole")))
        with tempfile.NamedTemporaryFile(
                "w", suffix=".js", delete=False) as f:
            f.write(result["assets"]["app.js"])
            path = f.name
        try:
            proc = subprocess.run(["node", "--check", path],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
        finally:
            os.unlink(path)


class TestSplitRefusalsAndEdges(unittest.TestCase):
    PAGE = ("<!DOCTYPE html>\n<html><head><meta charset=\"utf-8\">"
            "<style>body{color:#111}</style></head>"
            "<body><h1>Hi &amp; bye</h1>"
            "<script>var x = \"\\u003c\";</script></body></html>")

    def test_escaping_preserved_and_csp_inserted(self):
        result = split_web_app(self.PAGE)
        self.assertIn("Hi &amp; bye", result["index_html"])
        self.assertIn(r'var x = "\u003c";', result["assets"]["app.js"])
        self.assertEqual(csp_of(result["index_html"]), strict_csp())
        self.assertEqual(result["assets"]["app.css"],
                         "body{color:#111}\n")

    def test_multiple_blocks_concatenated_in_order(self):
        page = ("<html><head><style>a{color:red}</style>"
                "<style>b{color:blue}</style></head><body>"
                "<script>var a = 1</script><p>x</p>"
                "<script>(function(){})()</script></body></html>")
        result = split_web_app(page)
        self.assertEqual(result["assets"]["app.css"],
                         "a{color:red}\nb{color:blue}\n")
        self.assertEqual(result["assets"]["app.js"],
                         "var a = 1\n;\n(function(){})()\n")
        self.assertEqual(result["index_html"].count("app.css"), 1)
        self.assertEqual(result["index_html"].count("app.js"), 1)
        self.assertNotIn("<style", result["index_html"])

    def test_ambiguous_input_refused(self):
        cases = {
            "media style": self.PAGE.replace(
                "<style>", '<style media="print">'),
            "module script": self.PAGE.replace(
                "<script>", '<script type="module">'),
            "script id": self.PAGE.replace(
                "<script>", '<script id="app">'),
            "src with body": self.PAGE.replace(
                "<script>", '<script src="x.js">'),
            "inline handler": self.PAGE.replace(
                "<h1>", '<h1 onclick="go()">'),
            "style attribute": self.PAGE.replace(
                "<h1>", '<h1 style="color:red">'),
            "javascript url": self.PAGE.replace(
                "<h1>Hi", '<a href="javascript:go()">Hi'),
            "unclosed style": self.PAGE.replace("</style>", ""),
            "unclosed script": self.PAGE.replace("</script>", ""),
            "bad css name": None,
        }
        for label, page in cases.items():
            with self.subTest(case=label):
                with self.assertRaises(AssetError):
                    if page is None:
                        split_web_app(self.PAGE, css_name="../app.css")
                    else:
                        split_web_app(page)
        with self.assertRaises(AssetError):
            split_web_app("")
        with self.assertRaises(AssetError):
            split_web_app(None)

    def test_external_and_data_scripts_left_with_warnings(self):
        page = self.PAGE.replace(
            "</body>",
            '<script src="https://cdn.example.com/x.js"></script>'
            '<script type="application/json">{"a":1}</script></body>')
        result = split_web_app(page)
        self.assertIn("cdn.example.com", result["index_html"])
        self.assertIn('{"a":1}', result["index_html"])
        self.assertEqual(len(result["warnings"]), 2)
        self.assertIn("app.js", result["assets"])

    def test_no_inline_assets_still_gets_strict_csp(self):
        page = ("<html><head><title>t</title></head>"
                "<body><p>static</p></body></html>")
        result = split_web_app(page)
        self.assertEqual(result["assets"], {})
        self.assertEqual(result["files"], ["index.html"])
        self.assertEqual(csp_of(result["index_html"]), strict_csp())
        self.assertTrue(result["warnings"])

    def test_precache_helpers(self):
        self.assertEqual(precache_list(["app.css", "app.js"]),
                         ["./", "./index.html", "./app.css", "./app.js"])
        self.assertEqual(
            precache_list(["app.css"], extra=["offline.html", "app.css"]),
            ["./", "./index.html", "./app.css", "./offline.html"])
        self.assertIn('"./app.js"', precache_js(["app.js"]))
        with self.assertRaises(AssetError):
            precache_list(["../secret.txt"])
        with self.assertRaises(AssetError):
            precache_list(["https://evil.example/x.js"])


class TestWriteExternalBuild(unittest.TestCase):
    def read(self, out, name):
        with open(os.path.join(out, name), "rb") as f:
            return f.read()

    def test_graph_build_writes_everything(self):
        graph = load("barbershop.whole")
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "dist")
            summary = write_external_build(graph, out)
            self.assertEqual(summary["mode"], "external")
            self.assertEqual(
                summary["files"],
                ["index.html", "app.css", "app.js", "manifests.json",
                 "graph.json", "asset-manifest.json"])
            for name in summary["files"]:
                self.assertTrue(os.path.isfile(os.path.join(out, name)),
                                name)
            index = self.read(out, "index.html").decode()
            self.assertNotIn("unsafe-inline", index)
            self.assertIn('href="app.css"', index)
            self.assertIn('src="app.js"', index)
            asset_manifest = json.loads(
                self.read(out, "asset-manifest.json"))
            self.assertEqual(asset_manifest["csp"], strict_csp())
            self.assertEqual(
                asset_manifest["csp_header"],
                {"Content-Security-Policy": strict_csp()})
            self.assertEqual(asset_manifest["precache"],
                             ["./", "./index.html", "./app.css",
                              "./app.js"])
            for name in ("app.css", "app.js"):
                raw = self.read(out, name)
                entry = asset_manifest["assets"][name]
                self.assertEqual(entry["bytes"], len(raw))
                self.assertEqual(entry["sha256"],
                                 hashlib.sha256(raw).hexdigest())
                self.assertEqual(entry["integrity"],
                                 integrity_sha384(raw))
            self.assertEqual(json.loads(self.read(out, "manifests.json")),
                             manifests(graph))
            self.assertEqual(json.loads(self.read(out, "graph.json")),
                             graph)
            self.assertGreater(asset_manifest["budget"]["total_bytes"], 0)

    def test_html_build_with_optional_sidecars(self):
        page = web_app(load("clinic.whole"))
        with tempfile.TemporaryDirectory() as tmp:
            summary = write_external_build(page, tmp)
            self.assertEqual(summary["files"],
                             ["index.html", "app.css", "app.js",
                              "asset-manifest.json"])
            self.assertFalse(os.path.exists(
                os.path.join(tmp, "manifests.json")))
            summary = write_external_build(
                page, tmp, manifests={"api": []}, graph={"nodes": []},
                hashed=True)
            self.assertIn("manifests.json", summary["files"])
            self.assertTrue(any(re.match(r"app\.[0-9a-f]{12}\.css", f)
                                for f in summary["files"]))
            # Stale deterministic assets from the previous build are
            # cleaned up, hashed ones remain.
            self.assertFalse(os.path.exists(os.path.join(tmp, "app.css")))
            self.assertFalse(os.path.exists(os.path.join(tmp, "app.js")))

    def test_single_file_passthrough_and_stale_cleanup(self):
        graph = load("inventory.whole")
        page = web_app(graph)
        with tempfile.TemporaryDirectory() as tmp:
            write_external_build(graph, tmp)
            self.assertTrue(os.path.isfile(os.path.join(tmp, "app.js")))
            summary = write_external_build(graph, tmp, single_file=True)
            self.assertEqual(summary["mode"], "single-file")
            self.assertEqual(self.read(tmp, "index.html").decode(), page)
            self.assertFalse(os.path.exists(os.path.join(tmp, "app.css")))
            self.assertFalse(os.path.exists(os.path.join(tmp, "app.js")))
            self.assertEqual(set(summary["removed_stale"]),
                             {"app.css", "app.js"})
            # Honest record: the inline CSP it kept allows unsafe-inline.
            self.assertIn("'unsafe-inline'", summary["csp"])
            self.assertEqual(summary["budget"]["css_bytes"], 0)
            self.assertEqual(summary["precache"],
                             ["./", "./index.html"])

    def test_write_determinism_byte_identical(self):
        graph = load("logistics.whole")
        with tempfile.TemporaryDirectory() as a, \
                tempfile.TemporaryDirectory() as b:
            summary_a = write_external_build(graph, a)
            summary_b = write_external_build(graph, b)
            self.assertEqual(summary_a["files"], summary_b["files"])
            for name in summary_a["files"]:
                self.assertEqual(self.read(a, name), self.read(b, name),
                                 name)

    def test_bad_inputs_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(AssetError):
                write_external_build({"nope": []}, tmp)
            with self.assertRaises(AssetError):
                write_external_build(42, tmp)


class TestNativeExternalAssets(unittest.TestCase):
    def generate(self, tmp, **kwargs):
        out = os.path.join(tmp, "native")
        result = generate_native(load("barbershop.whole"), out, **kwargs)
        return out, result

    def read(self, out, relative):
        with open(os.path.join(out, relative), encoding="utf-8") as f:
            return f.read()

    def test_default_native_stays_inline(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, result = self.generate(tmp)
            self.assertFalse(result["external_assets"])
            self.assertEqual(result["warnings"], [])
            self.assertEqual(len(result["files"]), 14)
            self.assertNotIn("pwa/app.css", result["files"])
            index = self.read(out, "pwa/index.html")
            self.assertIn("<style>", index)
            self.assertIn("unsafe-inline", index)
            sw = self.read(out, "pwa/sw.js")
            self.assertIn("barbershop-pwa-v1", sw)
            self.assertNotIn("./app.css", sw)

    def test_external_native_references_and_precaches_assets(self):
        with tempfile.TemporaryDirectory() as inline_tmp, \
                tempfile.TemporaryDirectory() as tmp:
            inline_out, _ = self.generate(inline_tmp)
            out, result = self.generate(tmp, external_assets=True)
            self.assertTrue(result["external_assets"])
            self.assertEqual(result["warnings"], [])
            self.assertEqual(len(result["files"]), 16)
            for relative in ("pwa/app.css", "pwa/app.js"):
                self.assertIn(relative, result["files"])
                self.assertTrue(os.path.isfile(os.path.join(out, relative)))
            index = self.read(out, "pwa/index.html")
            self.assertIn('<link rel="stylesheet" href="app.css" '
                          'integrity="sha384-', index)
            self.assertIn('<script src="app.js" defer '
                          'integrity="sha384-', index)
            self.assertNotIn("<style", index)
            self.assertNotIn("unsafe-inline", index)
            self.assertIn('rel="manifest"', index)
            self.assertEqual(csp_of(index), strict_csp())
            # SW registration moved into app.js with the app code.
            app_js = self.read(out, "pwa/app.js")
            self.assertIn("serviceWorker", app_js)
            self.assertIn('register("sw.js")', app_js)
            self.assertIn("localStorage", app_js)
            # Integrity in the index verifies against files on disk.
            for name in ("app.css", "app.js"):
                raw = self.read(out, "pwa/" + name).encode()
                self.assertIn(integrity_sha384(raw), index)
            # Service worker precaches the assets, content-hashed cache.
            sw = self.read(out, "pwa/sw.js")
            for url in ('"./index.html"', '"./app.css"', '"./app.js"',
                        '"./offline.html"', '"./manifest.webmanifest"',
                        '"./icon.svg"'):
                self.assertIn(url, sw)
            cache = re.search(r'CACHE_NAME = "([^"]+)"', sw).group(1)
            self.assertRegex(cache, r"^barbershop-pwa-[0-9a-f]{12}$")
            # Web app manifest unchanged between modes.
            self.assertEqual(
                self.read(out, "pwa/manifest.webmanifest"),
                self.read(inline_out, "pwa/manifest.webmanifest"))
            # Native manifest records assets/budget/CSP/precache.
            manifest = json.loads(self.read(out, "native-manifest.json"))
            self.assertEqual(set(manifest["files"]), set(result["files"]))
            external = manifest["external_assets"]
            self.assertEqual(set(external["assets"]),
                             {"app.css", "app.js"})
            self.assertEqual(external["csp"], strict_csp())
            self.assertIn("./app.css", external["precache"])
            self.assertGreater(external["budget"]["total_bytes"], 0)

    def test_external_native_deterministic(self):
        with tempfile.TemporaryDirectory() as a, \
                tempfile.TemporaryDirectory() as b:
            out_a, result_a = self.generate(a, external_assets=True)
            out_b, _ = self.generate(b, external_assets=True)
            for relative in result_a["files"]:
                self.assertEqual(self.read(out_a, relative),
                                 self.read(out_b, relative), relative)

    def test_split_refusal_falls_back_inline_with_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(
                    native_mod, "split_web_app",
                    side_effect=AssetError("inline onclick present")):
                out, result = self.generate(tmp, external_assets=True)
            self.assertFalse(result["external_assets"])
            self.assertEqual(len(result["files"]), 14)
            self.assertTrue(any("refused" in w
                                for w in result["warnings"]))
            index = self.read(out, "pwa/index.html")
            self.assertIn("<style>", index)
            manifest = json.loads(self.read(out, "native-manifest.json"))
            self.assertTrue(manifest["warnings"])
            self.assertNotIn("external_assets", manifest)


if __name__ == "__main__":
    unittest.main()
