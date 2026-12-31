import json
import os
import sys
import tempfile
import tomllib
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole.docs_site import build_docs, markdown_to_html
from whole.playground import SAMPLE, handle_action, make_playground_server

ROOT = os.path.join(os.path.dirname(__file__), "..")


def post(url, payload):
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


class PlaygroundHttpTest(unittest.TestCase):
    def setUp(self):
        self.server = make_playground_server(port=0).start()

    def tearDown(self):
        self.server.stop()

    def test_ui_and_check_simulate_build(self):
        with urllib.request.urlopen(self.server.url + "/",
                                    timeout=5) as resp:
            page = resp.read().decode()
        self.assertIn("<textarea", page)
        self.assertIn("playground", page)

        status, data = post(self.server.url + "/api/check",
                            {"source": SAMPLE})
        self.assertEqual(status, 200)
        self.assertEqual(data["error_count"], 0, data["diagnostics"])
        self.assertGreater(data["graph"]["nodes"], 5)

        status, data = post(self.server.url + "/api/simulate",
                            {"source": SAMPLE})
        self.assertEqual(status, 200)
        self.assertEqual(data["passed"], data["total"], data)

        status, data = post(self.server.url + "/api/build",
                            {"source": SAMPLE})
        self.assertEqual(status, 200)
        self.assertIn("CornerShop", data["html"])

    def test_broken_source_gets_repairs_and_blocks_build(self):
        broken = "product Half {\n  outcome: \"x\"\n}\n"
        status, data = post(self.server.url + "/api/check",
                            {"source": broken})
        self.assertEqual(status, 200)
        self.assertGreater(data["error_count"], 0)
        self.assertTrue(all(d["repair"] for d in data["diagnostics"]))
        status, data = post(self.server.url + "/api/build",
                            {"source": broken})
        self.assertEqual(status, 422)

    def test_malformed_and_oversized(self):
        req = urllib.request.Request(
            self.server.url + "/api/check", data=b"{nope",
            headers={"Content-Type": "application/json"}, method="POST")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(ctx.exception.code, 400)
        status, _ = handle_action("check", "x" * (201 * 1024))
        self.assertEqual(status, 413)
        status, _ = handle_action("check", None)
        self.assertEqual(status, 400)


class DocsSiteTest(unittest.TestCase):
    def test_build_docs_and_escaping(self):
        with tempfile.TemporaryDirectory() as out:
            written = build_docs(out, root=ROOT)
            names = {os.path.basename(p) for p in written}
            self.assertIn("index.html", names)
            self.assertIn("readme.html", names)
            self.assertIn("agents.html", names)
            self.assertTrue(any(n.startswith("example-") for n in names))
            with open(os.path.join(out, "index.html"),
                      encoding="utf-8") as f:
                self.assertIn("Whole", f.read())
        html = markdown_to_html("# Hi <script>alert(1)</script>\n\n- a **b**")
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("<strong>b</strong>", html)


class PackagingTest(unittest.TestCase):
    def test_pyproject_entry_point(self):
        with open(os.path.join(ROOT, "pyproject.toml"), "rb") as f:
            data = tomllib.load(f)
        self.assertEqual(data["project"]["name"], "whole-lang")
        from whole import __version__
        self.assertEqual(data["project"]["version"], __version__)
        self.assertEqual(data["project"]["dependencies"], [])
        self.assertEqual(data["project"]["scripts"]["whole"],
                         "whole.cli:main")
        from whole.cli import main
        self.assertTrue(callable(main))


if __name__ == "__main__":
    unittest.main()
