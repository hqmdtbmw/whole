"""Search-engine emission: meta/OG/JSON-LD/sitemap/robots from graph."""
import json
import os
import re
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole.parser import parse
from whole.generator import web_app, seo_files
from whole.assets import write_external_build

ROOT = os.path.join(os.path.dirname(__file__), "..")


def load(name):
    with open(os.path.join(ROOT, "examples", name), encoding="utf-8") as f:
        return parse(f.read())


class TestSeoEmission(unittest.TestCase):
    def test_landing_head_recognised(self):
        page = web_app(load("landing.whole"))
        self.assertIn('<meta name="description" content="Visitors join '
                      'the waitlist', page)
        self.assertIn('<meta name="robots" content="index,follow">', page)
        self.assertIn('property="og:title"', page)
        self.assertIn('property="og:description"', page)
        self.assertIn('property="og:type" content="website"', page)
        self.assertIn('name="twitter:card" content="summary"', page)
        # no declared url -> no invented canonical
        self.assertNotIn('rel="canonical"', page)
        match = re.search(
            r'<script type="application/ld\+json">(.*?)</script>',
            page, re.S)
        self.assertIsNotNone(match)
        data = json.loads(match.group(1))
        self.assertEqual(data["@type"], "WebApplication")
        self.assertEqual(data["name"], "Landing")
        self.assertIn("waitlist", data["description"])

    def test_semantics_one_h1_and_landmarks(self):
        page = web_app(load("landing.whole"))
        self.assertEqual(page.count("<h1"), 1)
        for tag in ("<header", "<nav", "<main"):
            self.assertIn(tag, page)

    def test_build_emits_sitemap_and_robots(self):
        with tempfile.TemporaryDirectory() as out:
            summary = write_external_build(load("landing.whole"), out)
            for name in ("index.html", "sitemap.xml", "robots.txt"):
                self.assertIn(name, summary["files"])
                self.assertTrue(os.path.isfile(os.path.join(out, name)))
            with open(os.path.join(out, "robots.txt")) as f:
                self.assertIn("Allow: /", f.read())
            with open(os.path.join(out, "sitemap.xml")) as f:
                self.assertIn("<loc>/</loc>", f.read())
            with open(os.path.join(out, "index.html")) as f:
                index = f.read()
            self.assertIn('name="description"', index)
            self.assertIn("application/ld+json", index)

    def test_declared_url_becomes_canonical_and_sitemap(self):
        graph = load("landing.whole")
        for node in graph["nodes"]:
            if node["kind"] == "product":
                node["fields"]["url"] = "https://example.com/landing"
        page = web_app(graph)
        self.assertIn('<link rel="canonical" '
                      'href="https://example.com/landing">', page)
        files = seo_files(graph)
        self.assertIn("<loc>https://example.com/landing</loc>",
                      files["sitemap.xml"])
        self.assertIn("Sitemap: https://example.com/landing/sitemap.xml",
                      files["robots.txt"])

    def test_quotes_in_outcome_escaped(self):
        graph = load("landing.whole")
        for node in graph["nodes"]:
            if node["kind"] == "product":
                node["fields"]["outcome"] = (
                    'Say "hello" </script><script>alert(1)</script> now')
        page = web_app(graph)
        self.assertIn("&quot;hello&quot;", page)
        self.assertNotIn("<script>alert(1)</script>", page)
        match = re.search(
            r'<script type="application/ld\+json">(.*?)</script>',
            page, re.S)
        data = json.loads(match.group(1))
        self.assertIn('"hello"', data["description"])

    def test_long_outcome_truncated(self):
        graph = load("landing.whole")
        for node in graph["nodes"]:
            if node["kind"] == "product":
                node["fields"]["outcome"] = "word " * 80
        page = web_app(graph)
        match = re.search(r'name="description" content="([^"]*)"', page)
        self.assertLessEqual(len(match.group(1)), 160)
        self.assertTrue(match.group(1).endswith("…"))


if __name__ == "__main__":
    unittest.main()
