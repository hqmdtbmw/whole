"""v0.7 docs lane: guides exist, every code sample is verified, the
REFERENCE diagnostic table cannot drift from checker.py, and the
docs site builds with the new pages and no external assets.

Sample convention (whole.docs_site.extract_whole_samples):
  ```whole                     complete program: parse + check, 0 errors
  ```whole-fragment            fragment: must parse
  ```whole-fragment expect=W002,W004
                               fragment: must parse and produce at
                               least the named diagnostic codes
"""
import os
import re
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole import components, typed
from whole.checker import check, errors
from whole.cli import main as cli_main
from whole.docs_site import (build_docs, extract_w_codes,
                             extract_whole_samples,
                             generate_w_code_table, markdown_to_html,
                             refresh_reference_w_table)
from whole.parser import KINDS, parse
from whole.simulator import simulate

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
GUIDES = ["TUTORIAL.md", "REFERENCE.md", "MIGRATION.md", "FAQ.md",
          "COOKBOOK.md", "MONEY.md"]  # rc6: money samples checked too


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


def all_samples():
    samples = []
    for guide in GUIDES:
        for sample in extract_whole_samples(read("docs", guide)):
            sample = dict(sample, guide=guide)
            samples.append(sample)
    return samples


class GuidesExistTest(unittest.TestCase):
    def test_four_guides_present_and_substantial(self):
        for guide in GUIDES:
            text = read("docs", guide)
            self.assertTrue(text.startswith("# "), guide)
            self.assertGreater(len(text), 4000, guide)

    def test_tutorial_covers_the_whole_loop(self):
        text = read("docs", "TUTORIAL.md")
        for command in ("whole check", "whole simulate",
                        "whole build", "whole serve"):
            self.assertIn(command, text)
        self.assertIn("15 minutes", text)

    def test_migration_maps_imports_and_ejects(self):
        text = read("docs", "MIGRATION.md")
        for phrase in ("React", "whole import", "whole eject",
                       "unknown", "does not map"):
            self.assertIn(phrase, text)

    def test_faq_answers_honestly(self):
        text = read("docs", "FAQ.md").lower()
        # The five required honest answers, in so many words.
        self.assertIn("unproven", text)          # small-model claim
        self.assertIn("gated", text)             # native binaries
        self.assertIn("sandbox only", text)      # payments
        self.assertIn("open source or closed", text)
        self.assertIn("codename", text)          # name undecided
        self.assertGreaterEqual(text.count("undecided"), 2)

    def test_v07_features_named_conservatively(self):
        combined = "\n".join(read("docs", g) for g in GUIDES).lower()
        for feature in ("computed fields", "views", "swiss",
                        "identity sync", "five skins", "gallery",
                        "byte budget", "browser verification",
                        "sbom", "reproducible"):
            self.assertIn(feature, combined, feature)


class DocSamplesTest(unittest.TestCase):
    def test_every_fence_is_extracted(self):
        for guide in GUIDES:
            text = read("docs", guide)
            fences = len(re.findall(r"^```whole(?:-fragment)?\b",
                                    text, re.M))
            self.assertEqual(
                fences, len(extract_whole_samples(text)),
                "%s: a whole/whole-fragment fence escaped extraction"
                % guide)

    def test_sample_inventory(self):
        samples = all_samples()
        whole = [s for s in samples if s["kind"] == "whole"]
        fragments = [s for s in samples
                     if s["kind"] == "whole-fragment"]
        self.assertGreaterEqual(len(whole), 3)
        self.assertGreaterEqual(len(fragments), 10)
        # Each guide shows at least one verified sample.
        for guide in GUIDES:
            self.assertTrue(any(s["guide"] == guide for s in samples),
                            guide)

    def test_whole_samples_check_with_zero_errors(self):
        for sample in all_samples():
            if sample["kind"] != "whole":
                continue
            where = "%s:%d" % (sample["guide"], sample["line"])
            graph = parse(sample["code"])  # raises on syntax error
            diags = check(graph)
            self.assertEqual(errors(diags), [],
                             "%s must check with 0 errors: %s"
                             % (where, diags))

    def test_fragments_parse_and_match_expected_diagnostics(self):
        for sample in all_samples():
            if sample["kind"] != "whole-fragment":
                continue
            where = "%s:%d" % (sample["guide"], sample["line"])
            graph = parse(sample["code"])  # fragments must parse
            if sample["expect"]:
                codes = {d["code"] for d in check(graph)}
                self.assertLessEqual(
                    set(sample["expect"]), codes,
                    "%s documents %s but checker produced %s"
                    % (where, sample["expect"], sorted(codes)))

    def test_tutorial_example_end_to_end(self):
        samples = [s for s in extract_whole_samples(
            read("docs", "TUTORIAL.md")) if s["kind"] == "whole"]
        self.assertEqual(len(samples), 1,
                         "tutorial has exactly one complete program")
        source = samples[0]["code"]
        graph = parse(source)
        self.assertEqual(errors(check(graph)), [])
        results = simulate(graph)
        self.assertTrue(results)
        self.assertTrue(all(r["passed"] for r in results), results)
        with tempfile.TemporaryDirectory() as tmp:
            program = os.path.join(tmp, "bookclub.whole")
            with open(program, "w", encoding="utf-8") as f:
                f.write(source)
            self.assertEqual(cli_main(["check", program]), 0)
            self.assertEqual(cli_main(["simulate", program]), 0)
            out = os.path.join(tmp, "dist", "bookclub")
            self.assertEqual(
                cli_main(["build", program, "--out", out]), 0)
            for name in ("index.html", "manifests.json", "graph.json"):
                path = os.path.join(out, name)
                self.assertTrue(os.path.isfile(path), path)
                self.assertGreater(os.path.getsize(path), 0, path)
            with open(os.path.join(out, "index.html"),
                      encoding="utf-8") as f:
                self.assertIn("BookClub", f.read())


class ReferenceCannotDriftTest(unittest.TestCase):
    def test_every_checker_w_code_appears_in_reference(self):
        checker_source = read("whole", "checker.py")
        codes_in_checker = set(re.findall(r"\bW\d{3}\b",
                                          checker_source))
        reference = read("docs", "REFERENCE.md")
        for code in sorted(codes_in_checker):
            self.assertIn(code, reference,
                          "%s is in checker.py but not REFERENCE.md"
                          % code)

    def test_docstring_table_covers_every_checker_code(self):
        checker_source = read("whole", "checker.py")
        codes_in_checker = set(re.findall(r"\bW\d{3}\b",
                                          checker_source))
        extracted = {row["code"] for row in
                     extract_w_codes(checker_source)}
        self.assertEqual(extracted, codes_in_checker,
                         "checker.py docstring table and code literals "
                         "disagree; document the new code")

    def test_reference_table_is_the_generated_table(self):
        reference = read("docs", "REFERENCE.md")
        self.assertEqual(
            refresh_reference_w_table(reference, root=ROOT), reference,
            "REFERENCE.md W table is stale; regenerate it with "
            "whole.docs_site.refresh_reference_w_table")

    def test_undocumented_new_code_refuses_to_generate(self):
        fake_checker = (
            '"""\n'
            "W001  error           product missing\n"
            "W099  error           a brand new rule\n"
            "\nSeverity policy: errors block.\n"
            '"""\n')
        rows = extract_w_codes(fake_checker)
        self.assertEqual([r["code"] for r in rows], ["W001", "W099"])
        with self.assertRaises(ValueError):
            generate_w_code_table(fake_checker)

    def test_every_construct_type_modifier_skin_component(self):
        reference = read("docs", "REFERENCE.md")
        for kind in sorted(KINDS):
            self.assertIn("### %s" % kind, reference, kind)
        for type_name in sorted(typed.TYPES):
            self.assertIn("`%s`" % type_name, reference, type_name)
        self.assertIn("List<T>", reference)
        for modifier in sorted(typed.MODIFIERS):
            self.assertIn("`%s`" % modifier, reference, modifier)
        for skin in sorted(components.SKINS):
            self.assertIn("`%s`" % skin, reference, skin)
        for component in components.COMPONENTS:
            self.assertIn("`%s`" % component, reference, component)


class DocsSiteTest(unittest.TestCase):
    def test_build_includes_guides_and_no_external_assets(self):
        with tempfile.TemporaryDirectory() as out:
            written = build_docs(out, root=ROOT)
            names = {os.path.basename(p) for p in written}
            for page in ("index.html", "tutorial.html",
                         "reference.html", "migration.html",
                         "faq.html", "readme.html", "agents.html",
                         "changelog.html", "benchmark.html"):
                self.assertIn(page, names)
            examples = [n for n in os.listdir(
                os.path.join(ROOT, "examples"))
                if n.endswith(".whole")]
            # index + 21 guides (incl. RFC 0001, money/payments/hosted/ibog,
            # attestation) + 4 docs + examples
            self.assertEqual(len(written), 1 + 21 + 4 + len(examples))
            external = re.compile(
                r"<link\b|<script\b|<img\b|src=\"https?://|"
                r"href=\"https?://|url\(\s*https?://|@import")
            for path in written:
                with open(path, encoding="utf-8") as f:
                    page = f.read()
                self.assertIsNone(
                    external.search(page),
                    "%s references an external asset" % path)
            with open(os.path.join(out, "index.html"),
                      encoding="utf-8") as f:
                index = f.read()
            for page in ("tutorial.html", "reference.html",
                         "migration.html", "faq.html"):
                self.assertIn('href="%s"' % page, index)
            with open(os.path.join(out, "reference.html"),
                      encoding="utf-8") as f:
                reference_page = f.read()
            for row in extract_w_codes(root=ROOT):
                self.assertIn(row["code"], reference_page)

    def test_markdown_links_lists_and_escaping(self):
        html = markdown_to_html(
            "# Title <script>alert(1)</script>\n\n"
            "See [the tutorial](TUTORIAL.md) and "
            "[the readme](../README.md).\n\n"
            "1. first\n2. second\n\n- bullet\n")
        self.assertNotIn("<script>", html)
        self.assertIn('href="tutorial.html"', html)
        self.assertIn('href="readme.html"', html)
        self.assertIn("<ol>", html)
        self.assertIn("<ul>", html)
        self.assertIn('id="title-script-alert-1-script"', html)


if __name__ == "__main__":
    unittest.main()
