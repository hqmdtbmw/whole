"""v1.0.0-rc1 demo experience: landing, tour, playground mount,
examples, skins, registry, health. Local only, stdlib only."""
import http.client
import inspect
import json
import os
import re
import sys
import tempfile
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole import __version__
from whole.demo import (DEFAULT_PORT, TOUR_STEPS, discover_examples,
                        discover_registry, make_demo_server,
                        render_examples_index, render_landing,
                        render_registry, render_tour, serve_demo,
                        write_static_landing)
from whole.playground import SAMPLE

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def get(url):
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:
            return resp.status, resp.headers, resp.read().decode(
                "utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read().decode("utf-8", "replace")


def assert_accessible_basics(test, page):
    """lang, title, single h1, landmarks, skip link, focus, labels."""
    test.assertIn('<html lang="en">', page)
    title = re.search(r"<title>([^<]+)</title>", page)
    test.assertIsNotNone(title)
    test.assertTrue(title.group(1).strip())
    test.assertEqual(len(re.findall(r"<h1[\s>]", page)), 1)
    # Skip link lands on the main landmark.
    test.assertIn('<a class="skip-link" href="#main">', page)
    test.assertIn('<main id="main"', page)
    for landmark in ("<header", "<nav", "<main", "<footer"):
        test.assertIn(landmark, page)
    test.assertIn('aria-label="Demo sections"', page)
    # Visible keyboard focus is styled, motion can be reduced.
    test.assertIn(":focus-visible", page)
    test.assertIn("prefers-reduced-motion", page)
    # Every image (if any ever appears) must carry alt text.
    for img in re.findall(r"<img\b[^>]*>", page):
        test.assertIn("alt=", img)
    # Every form control (if any) must be labelled.
    labelled = set(re.findall(r'<label[^>]+for="([^"]+)"', page))
    for control in re.findall(r"<(?:input|textarea|select)\b[^>]*>",
                              page):
        ident = re.search(r'id="([^"]+)"', control)
        test.assertTrue(
            "aria-label=" in control
            or (ident and ident.group(1) in labelled),
            f"unlabelled control: {control}")
    # Heading levels never skip (h1 -> h3 would strand screen readers).
    levels = [int(n) for n in re.findall(r"<h([1-6])[\s>]", page)]
    for before, after in zip(levels, levels[1:]):
        test.assertLessEqual(after, before + 1,
                             f"heading jump h{before} -> h{after}")
    # Contrast-safe palette is the declared one: ink on cream/yellow.
    test.assertIn("#111212", page)
    test.assertIn("#EEE2B2", page)
    test.assertIn("#F5C518", page)


class RenderTest(unittest.TestCase):
    def test_landing_honesty_and_links(self):
        page = render_landing(
            examples=discover_examples(ROOT),
            registry_modules=discover_registry(ROOT))
        assert_accessible_basics(self, page)
        # The headline claim is labelled unproven, in those words.
        self.assertIn("unproven", page)
        self.assertIn("small-model", page)
        self.assertIn("not been tested with real models", page)
        # Codename, final name undecided; open source decided but
        # public launch not yet authorised, no public anything yet.
        self.assertIn("codename", page)
        self.assertIn("undecided", page)
        self.assertIn("open source is decided", page.lower())
        self.assertIn("public launch is not yet authorised", page)
        self.assertIn("no public registry service", page)
        # Local only, zero deps, no publishing.
        self.assertIn("local only", page.lower())
        self.assertIn("zero dependencies", page)
        self.assertIn("nothing here publishes", page.lower())
        # Native described as PWA + stubs/checklists, not binaries.
        self.assertIn("not store-ready binaries", page)
        self.assertIn("stubs", page)
        # Version shown is the real toolchain version.
        self.assertIn(__version__, page)
        # No overselling vocabulary.
        for banned in ("production-ready", "guaranteed",
                       "proven to match", "revolutionary",
                       "world-class", "seamless"):
            self.assertNotIn(banned, page.lower())
        # Sections/links to every demo surface.
        for href in ('href="/tour"', 'href="/playground"',
                     'href="/examples"', 'href="/skins"',
                     'href="/registry"', 'href="/docs"',
                     'href="/examples/barbershop"',
                     'href="/examples/barbershop.whole"'):
            self.assertIn(href, page)
        # Discovered registry modules are listed by name.
        self.assertIn("booking", page)
        self.assertIn("payments", page)

    def test_landing_pure_defaults(self):
        # No filesystem input: still a complete, honest page.
        page = render_landing()
        assert_accessible_basics(self, page)
        self.assertIn("unproven", page)
        self.assertIn("/examples/barbershop", page)

    def test_tour_render_and_accessibility(self):
        page = render_tour()
        assert_accessible_basics(self, page)
        self.assertIn("unproven", page)
        self.assertIn("nothing in this tour publishes", page.lower())
        for step in TOUR_STEPS:
            self.assertIn(step["command"], page)
            self.assertIn("What you should see", page)
        self.assertGreaterEqual(len(TOUR_STEPS), 8)

    def test_tour_commands_exist_in_cli_help_or_docs(self):
        """Anti-drift: every `python3 -m whole X` the tour shows must
        be a real CLI command (cli.py help/choices) or documented."""
        with open(os.path.join(ROOT, "whole", "cli.py"),
                  encoding="utf-8") as f:
            cli_text = f.read()
        docs_text = ""
        for rel in ("README.md", "AGENTS.md", "docs/TUTORIAL.md",
                    "docs/REFERENCE.md", "docs/FAQ.md"):
            path = os.path.join(ROOT, rel)
            if os.path.isfile(path):
                with open(path, encoding="utf-8") as f:
                    docs_text += f.read()
        page = render_tour()
        commands = re.findall(r"python3 -m whole (--version|[a-z][a-z-]*)",
                              page)
        self.assertGreaterEqual(len(commands), 8)
        for command in commands:
            self.assertTrue(
                command in cli_text or command in docs_text,
                f"tour command {command!r} not in CLI help or docs")
        # And the structured steps agree with the rendered page.
        for step in TOUR_STEPS:
            match = re.match(r"python3 -m whole (--version|[a-z-]+)",
                             step["command"])
            self.assertIsNotNone(match, step["command"])
            self.assertIn(match.group(1), cli_text)

    def test_examples_and_registry_renderers(self):
        examples_page = render_examples_index(discover_examples(ROOT))
        assert_accessible_basics(self, examples_page)
        self.assertIn("/examples/clinic", examples_page)
        self.assertIn("refuses fragments", examples_page)
        registry_page = render_registry(discover_registry(ROOT))
        assert_accessible_basics(self, registry_page)
        self.assertIn("booking", registry_page)
        self.assertIn("no public registry service", registry_page)
        self.assertIn("nothing here publishes", registry_page.lower())

    def test_api_shape_and_defaults(self):
        params = list(inspect.signature(make_demo_server).parameters)
        self.assertEqual(params[:3], ["host", "port", "root"])
        self.assertEqual(
            inspect.signature(make_demo_server).parameters["port"]
            .default, DEFAULT_PORT)
        self.assertEqual(DEFAULT_PORT, 8768)
        self.assertTrue(callable(serve_demo))

    def test_write_static_landing(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "demo", "index.html")
            report = write_static_landing(out, root=ROOT)
            self.assertEqual(report["path"], out)
            with open(out, encoding="utf-8") as f:
                page = f.read()
            self.assertEqual(report["bytes"],
                             len(page.encode("utf-8")))
            assert_accessible_basics(self, page)
            self.assertIn("unproven", page)
            self.assertIn("nothing here publishes", page.lower())


class DemoServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = make_demo_server("127.0.0.1", 0, ROOT).start()
        cls.base = cls.server.url

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()

    def test_landing_tour_health(self):
        status, headers, page = get(self.base + "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers["Content-Type"])
        assert_accessible_basics(self, page)
        self.assertIn("unproven", page)
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertIn("default-src 'none'",
                      headers["Content-Security-Policy"])

        status, _, page = get(self.base + "/tour")
        self.assertEqual(status, 200)
        assert_accessible_basics(self, page)
        self.assertIn("python3 -m whole check", page)

        status, headers, body = get(self.base + "/health")
        self.assertEqual(status, 200)
        self.assertIn("application/json", headers["Content-Type"])
        health = json.loads(body)
        self.assertTrue(health["ok"])
        self.assertEqual(health["service"], "whole-demo")
        self.assertEqual(health["version"], __version__)
        self.assertTrue(health["local_only"])
        self.assertFalse(health["publishes"])
        for route in ("/", "/tour", "/playground", "/examples",
                      "/skins", "/registry", "/health"):
            self.assertIn(route, health["routes"])

    def test_playground_mount_and_api(self):
        status, _, page = get(self.base + "/playground")
        self.assertEqual(status, 200)
        self.assertIn("<textarea", page)
        self.assertIn('for="src"', page)
        req = urllib.request.Request(
            self.base + "/api/check",
            data=json.dumps({"source": SAMPLE}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST")
        with urllib.request.urlopen(req, timeout=10) as resp:
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.read())
        self.assertEqual(data["error_count"], 0, data["diagnostics"])

    def test_examples_built_generated_source_and_refusal(self):
        status, _, page = get(self.base + "/examples")
        self.assertEqual(status, 200)
        assert_accessible_basics(self, page)
        self.assertIn("/examples/barbershop", page)

        # Built from dist/ when present, generated on the fly otherwise;
        # either way a real app page, never the refusal page.
        status, _, page = get(self.base + "/examples/barbershop")
        self.assertEqual(status, 200)
        self.assertIn("Barbershop", page)
        self.assertNotIn("The compiler <span>refused</span>", page)

        status, headers, source = get(
            self.base + "/examples/barbershop.whole")
        self.assertEqual(status, 200)
        self.assertIn("text/plain", headers["Content-Type"])
        self.assertIn("product Barbershop", source)

        # The deliberate fragment: diagnostics + repairs, no fake app.
        status, _, page = get(self.base + "/examples/broken")
        self.assertEqual(status, 200)
        self.assertIn("refused", page)
        self.assertIn("Repair:", page)
        assert_accessible_basics(self, page)

        status, _, body = get(self.base + "/api/examples")
        self.assertEqual(status, 200)
        names = [e["name"] for e in json.loads(body)["examples"]]
        self.assertIn("barbershop", names)
        self.assertIn("broken", names)

        # Built-app assets are confined to dist/<name>/.
        asset = os.path.join(ROOT, "dist", "barbershop", "app.css")
        if os.path.isfile(asset):
            status, headers, _ = get(
                self.base + "/examples/barbershop/app.css")
            self.assertEqual(status, 200)
            self.assertIn("text/css", headers["Content-Type"])

    def test_skins_registry_docs(self):
        status, _, page = get(self.base + "/skins")
        self.assertEqual(status, 200)
        self.assertIn("skins gallery", page.lower())
        self.assertIn("editorial", page)
        self.assertIn("<iframe", page)
        self.assertIn('title="Whole', page)

        status, _, page = get(self.base + "/registry")
        self.assertEqual(status, 200)
        assert_accessible_basics(self, page)
        self.assertIn("booking", page)
        self.assertIn("payments", page)

        status, _, body = get(self.base + "/api/registry")
        self.assertEqual(status, 200)
        modules = json.loads(body)["modules"]
        names = [m["name"] for m in modules]
        self.assertIn("booking", names)
        self.assertTrue(all(m["verified"] for m in modules))
        # No local filesystem paths leak into the listing.
        self.assertTrue(all("path" not in m for m in modules))

        status, _, page = get(self.base + "/docs")
        self.assertEqual(status, 200)
        self.assertIn("Whole", page)

    def test_generated_on_the_fly_and_empty_states(self):
        # A root with examples but no dist/, registry/ or docs-site/:
        # the app is generated on the fly, the rest degrade honestly.
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "examples"))
            with open(os.path.join(ROOT, "examples", "clinic.whole"),
                      encoding="utf-8") as f:
                source = f.read()
            with open(os.path.join(root, "examples", "clinic.whole"),
                      "w", encoding="utf-8") as f:
                f.write(source)
            server = make_demo_server("127.0.0.1", 0, root).start()
            try:
                status, _, page = get(server.url + "/examples/clinic")
                self.assertEqual(status, 200)
                self.assertIn("ClinicDesk", page)
                status, _, page = get(server.url + "/registry")
                self.assertEqual(status, 200)
                self.assertIn("No verified registry modules", page)
                status, _, page = get(server.url + "/docs")
                self.assertEqual(status, 200)
                self.assertIn("python3 -m whole docs", page)
                status, _, page = get(server.url + "/")
                self.assertEqual(status, 200)
                self.assertIn("generated on the fly", page)
            finally:
                server.stop()

    def test_404_head_traversal_and_methods(self):
        status, _, page = get(self.base + "/no-such-page")
        self.assertEqual(status, 404)
        assert_accessible_basics(self, page)
        status, _, body = get(self.base + "/api/nope")
        self.assertEqual(status, 404)
        self.assertFalse(json.loads(body)["ok"])

        conn = http.client.HTTPConnection(
            "127.0.0.1", self.server.port, timeout=10)
        try:
            conn.request("HEAD", "/")
            resp = conn.getresponse()
            resp.read()
            self.assertEqual(resp.status, 200)
            self.assertGreater(int(resp.getheader("Content-Length")), 0)
            # Raw traversal attempts must not escape dist/<name>/.
            for raw in ("/examples/barbershop/../../whole/cli.py",
                        "/examples/%2e%2e/%2e%2e/whole/cli.py",
                        "/docs/../whole/cli.py"):
                conn.request("GET", raw)
                resp = conn.getresponse()
                body = resp.read().decode("utf-8", "replace")
                self.assertEqual(resp.status, 404, raw)
                self.assertNotIn("whole CLI", body)
            conn.request("PUT", "/")
            resp = conn.getresponse()
            resp.read()
            self.assertEqual(resp.status, 405)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
