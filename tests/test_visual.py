"""Visual verification tests: each check fires on crafted bad HTML,
generated examples pass, slop fixture scores high vs example low."""
import os
import tempfile
import unittest

from whole.parser import parse
from whole.generator import web_app
from whole.visual import verify_visual, verify_file, find_browser

ROOT = os.path.join(os.path.dirname(__file__), "..")
EXAMPLES = ["barbershop.whole", "inventory.whole", "clinic.whole"]

GOOD_CSS = """
:root{--bg:#F2EFE3;--ink:#14231A;--accent:#1F7A44}
body{margin:0;font-family:Georgia,serif;background:var(--bg);color:var(--ink)}
main{max-width:880px;margin:auto;padding:24px}
h1{font-size:40px}p{font-size:16px}
button{padding:12px 16px;background:var(--accent);color:#FFFFFF;
border:2px solid var(--ink);font-size:16px}
:focus-visible{outline:3px solid var(--accent);outline-offset:2px}
@media (max-width:600px){h1{font-size:32px}}
"""


def page(css=GOOD_CSS, body="<main><h1>Shop</h1><p>Open.</p>"
                            "<button>Book</button></main>",
         head='<meta name="viewport" content="width=device-width, '
              'initial-scale=1">'):
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
            f"{head}<title>Shop</title><style>{css}</style></head>"
            f"<body>{body}</body></html>")


def codes(result, severity=None):
    return [d["code"] for d in result["diagnostics"]
            if severity is None or d["severity"] == severity]


class TestGeneratedExamples(unittest.TestCase):
    def test_examples_pass_with_low_slop(self):
        for name in EXAMPLES:
            with self.subTest(example=name):
                with open(os.path.join(ROOT, "examples", name),
                          encoding="utf-8") as f:
                    graph = parse(f.read())
                result = verify_visual(graph, web_app(graph))
                self.assertTrue(result["passed"], result["diagnostics"])
                self.assertEqual(result["error_count"], 0)
                self.assertLess(result["slop_score"], 0.2)
                self.assertEqual(result["method"], "static"
                                 if find_browser() is None
                                 else result["method"])
                # generator spacing is on the 4px grid (v0.3 integration)
                self.assertNotIn("V003", codes(result, "warning"))

    def test_verify_file_on_dist(self):
        path = os.path.join(ROOT, "dist", "barbershop", "index.html")
        if not os.path.exists(path):
            self.skipTest("dist not built")
        with open(os.path.join(ROOT, "examples", "barbershop.whole"),
                  encoding="utf-8") as f:
            graph = parse(f.read())
        result = verify_file(path, graph)
        self.assertTrue(result["passed"], result["diagnostics"])

    def test_diagnostic_shape(self):
        result = verify_visual(None, page(css="body{color:#AAAAAA;"
                                             "background:#BBBBBB}"))
        self.assertTrue(result["diagnostics"])
        for d in result["diagnostics"]:
            self.assertEqual(set(d), {"code", "severity", "node",
                                      "message", "impact", "repair"})
            self.assertRegex(d["code"], r"^V0\d\d$")
            self.assertIsInstance(d["impact"], list)


class TestContrast(unittest.TestCase):
    def test_ink_background_error(self):
        r = verify_visual(None, page(css=GOOD_CSS.replace(
            "--ink:#14231A", "--ink:#C9C4AE")))
        self.assertIn("V001", codes(r, "error"))
        self.assertFalse(r["passed"])

    def test_button_text_error_and_accent_warning(self):
        css = GOOD_CSS.replace("color:#FFFFFF", "color:#9FD8B4")
        r = verify_visual(None, page(css=css))
        self.assertIn("V002", codes(r))
        css = GOOD_CSS.replace("--accent:#1F7A44", "--accent:#E8E2C8") \
                      .replace("background:var(--accent);color:#FFFFFF",
                               "background:var(--ink);color:#FFFFFF")
        r = verify_visual(None, page(css=css))
        self.assertIn("V002", codes(r, "warning"))


class TestSpacingAndType(unittest.TestCase):
    def test_off_grid_spacing(self):
        r = verify_visual(None, page(css=GOOD_CSS +
                                     "p{margin:7px 13px;padding:5px}"))
        self.assertIn("V003", codes(r))

    def test_mostly_off_grid_is_error(self):
        css = ("body{margin:0;background:#FFFFFF;color:#111111}"
               "div{margin:7px;padding:13px;gap:5px}"
               "p{margin:11px;padding:3px}"
               ":focus-visible{outline:2px solid #111111}")
        r = verify_visual(None, page(css=css))
        self.assertIn("V003", codes(r, "error"))

    def test_too_many_font_sizes(self):
        css = GOOD_CSS + "".join(
            f".s{i}{{font-size:{12 + i * 2}px}}" for i in range(6))
        r = verify_visual(None, page(css=css))
        self.assertIn("V004", codes(r, "error"))

    def test_declared_max_from_graph(self):
        graph = parse(
            'product P {\n outcome: "x"\n targets: [web]\n}\n'
            'design D {\n palette: "paper and ink"\n'
            ' type: "one grotesque; three sizes maximum"\n'
            ' voice: "plain"\n motion: "fast"\n'
            ' background: "#F2EFE3"\n ink: "#14231A"\n'
            ' accent: "#1F7A44"\n}\n')
        css = GOOD_CSS + ".a{font-size:20px}.b{font-size:24px}"
        r = verify_visual(graph, page(css=css))
        self.assertEqual(r["metrics"]["declared_max_font_sizes"], 3)
        self.assertIn("V004", codes(r, "error"))

    def test_tiny_font_warning(self):
        r = verify_visual(None, page(css=GOOD_CSS + "small{font-size:9px}"))
        self.assertIn("V004", codes(r, "warning"))


class TestOverflowAndResponsive(unittest.TestCase):
    def test_fixed_width_error(self):
        r = verify_visual(None, page(css=GOOD_CSS +
                                     ".wrap{width:1200px}"))
        self.assertIn("V005", codes(r, "error"))

    def test_max_width_is_not_fixed(self):
        r = verify_visual(None, page())
        self.assertNotIn("V005", codes(r))

    def test_long_unbroken_string(self):
        body = "<main><p>" + "x" * 60 + "</p></main>"
        r = verify_visual(None, page(body=body))
        self.assertIn("V005", codes(r, "warning"))
        r = verify_visual(None, page(
            css=GOOD_CSS + "p{overflow-wrap:anywhere}", body=body))
        self.assertNotIn("V005", codes(r))

    def test_missing_viewport_error(self):
        r = verify_visual(None, page(head=""))
        self.assertIn("V006", codes(r, "error"))

    def test_no_responsive_rules_warning(self):
        css = ("body{margin:0;background:#FFFFFF;color:#111111}"
               "button{padding:12px;background:#111111;color:#FFFFFF}"
               ":focus-visible{outline:2px solid #111111}")
        r = verify_visual(None, page(css=css))
        self.assertIn("V006", codes(r, "warning"))


class TestTapFocusLabels(unittest.TestCase):
    def test_tiny_tap_target_error(self):
        r = verify_visual(None, page(css=GOOD_CSS +
                                     "button{padding:2px 4px;"
                                     "font-size:12px}"))
        self.assertIn("V007", codes(r, "error"))

    def test_focus_removed_error(self):
        css = GOOD_CSS.replace(
            ":focus-visible{outline:3px solid var(--accent);"
            "outline-offset:2px}", "*:focus{outline:none}")
        r = verify_visual(None, page(css=css))
        self.assertIn("V008", codes(r, "error"))

    def test_no_focus_style_warning(self):
        css = GOOD_CSS.replace(
            ":focus-visible{outline:3px solid var(--accent);"
            "outline-offset:2px}", "")
        r = verify_visual(None, page(css=css))
        self.assertIn("V008", codes(r, "warning"))

    def test_img_alt_and_labels_and_names(self):
        body = ('<main><img src="hero.png">'
                '<input id="email" placeholder="Email">'
                '<button></button><a href="#x"></a></main>')
        r = verify_visual(None, page(body=body))
        self.assertGreaterEqual(codes(r, "error").count("V009"), 4)

    def test_labelled_controls_pass(self):
        body = ('<main><img src="hero.png" alt="The shop front">'
                '<label for="email">Email</label>'
                '<input id="email" type="email">'
                '<label>Name <input type="text"></label>'
                '<button>Book</button></main>')
        r = verify_visual(None, page(body=body))
        self.assertNotIn("V009", codes(r, "error"))


SLOP = """<!DOCTYPE html><html lang="en"><head>
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>App</title><style>
body{margin:0;font-family:Inter,sans-serif;color:#111827;
background:linear-gradient(135deg,#6366f1,#a855f7)}
.hero{padding:80px 24px;text-align:center;color:#FFFFFF}
.card{background:rgba(255,255,255,0.15);backdrop-filter:blur(12px);
border-radius:16px;box-shadow:0 10px 30px rgba(0,0,0,0.10);padding:24px}
button{padding:12px 24px;border-radius:16px}
:focus-visible{outline:3px solid #FFFFFF}
</style></head><body>
<section class="hero"><h1>Supercharge your seamless workflow</h1>
<p>Unlock the power of cutting-edge AI.</p>
<button>Get Started</button> <a href="#more">Learn More</a></section>
<section>
<div class="card"><h2>\U0001F680 Fast</h2><p>Blazing.</p></div>
<div class="card"><h2>\u2728 Smart</h2><p>Magic.</p></div>
<div class="card"><h2>\U0001F512 Secure</h2><p>Safe.</p></div>
</section></body></html>"""


class TestSlop(unittest.TestCase):
    def test_slop_fixture_scores_high(self):
        r = verify_visual(None, SLOP)
        self.assertGreater(r["slop_score"], 0.6, r["tells"])
        self.assertIn("V010", codes(r, "error"))
        tell_names = {t["tell"] for t in r["tells"]}
        for expected in ("purple/indigo gradient", "glassmorphism",
                         "hero + three-card skeleton", "emoji icons",
                         "Inter everywhere, no type decision"):
            self.assertIn(expected, tell_names)

    def test_example_scores_low_by_contrast(self):
        with open(os.path.join(ROOT, "examples", "barbershop.whole"),
                  encoding="utf-8") as f:
            graph = parse(f.read())
        example = verify_visual(graph, web_app(graph))
        slop = verify_visual(None, SLOP)
        self.assertLess(example["slop_score"], 0.2)
        self.assertGreater(slop["slop_score"] - example["slop_score"], 0.5)

    def test_inter_with_declared_type_decision_is_not_a_tell(self):
        with open(os.path.join(ROOT, "examples", "clinic.whole"),
                  encoding="utf-8") as f:
            graph = parse(f.read())
        r = verify_visual(graph, web_app(graph))
        self.assertNotIn("Inter everywhere, no type decision",
                         {t["tell"] for t in r["tells"]})


class TestTokenDriftAndFile(unittest.TestCase):
    def test_token_drift_warning(self):
        with open(os.path.join(ROOT, "examples", "barbershop.whole"),
                  encoding="utf-8") as f:
            graph = parse(f.read())
        html = web_app(graph).replace("--bg:#EEE2B2", "--bg:#101828")
        r = verify_visual(graph, html)
        self.assertIn("V011", codes(r, "warning"))

    def test_verify_file_roundtrip(self):
        with tempfile.NamedTemporaryFile(
                "w", suffix=".html", delete=False, encoding="utf-8") as f:
            f.write(page())
            path = f.name
        try:
            r = verify_file(path)
            self.assertTrue(r["passed"], r["diagnostics"])
        finally:
            os.unlink(path)

    def test_headless_detection_is_honest(self):
        browser = find_browser()
        self.assertTrue(browser is None or os.path.exists(browser))
        r = verify_visual(None, page(), use_headless=False)
        self.assertEqual(r["method"], "static")


if __name__ == "__main__":
    unittest.main()
