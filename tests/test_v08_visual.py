"""Whole v0.8 Lane 5 tests: dark/density/RTL/reduced-motion/print
variants for the five skins (whole/visual_variants.py).

Contrast is recomputed here from first principles (independent
luminance implementation) so a bug in the module's math cannot
validate itself.
"""
import colorsys
import re
import unittest

from whole import components as comp
from whole import visual_variants as vv

SKINS = ["editorial", "soft", "technical", "brutalist", "warm"]


def independent_contrast(a, b):
    def lum(hexv):
        h = hexv.lstrip("#")
        rgb = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
        rgb = [c / 12.92 if c <= 0.03928
               else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
        return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]
    la, lb = lum(a), lum(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def hue(hexv):
    h = hexv.lstrip("#")
    rgb = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    return colorsys.rgb_to_hls(*rgb)[0] * 360


def hue_delta(a, b):
    d = abs(hue(a) - hue(b)) % 360
    return min(d, 360 - d)


class ContrastMath(unittest.TestCase):
    def test_known_ratios(self):
        self.assertAlmostEqual(vv.contrast_ratio("#000000", "#FFFFFF"),
                               21.0, places=2)
        self.assertAlmostEqual(vv.contrast_ratio("#FFFFFF", "#FFFFFF"),
                               1.0, places=6)
        self.assertAlmostEqual(vv.contrast_ratio("#000", "#FFF"),
                               21.0, places=2)
        for a, b in [("#9A3412", "#FBF6E9"), ("#8080FF", "#000000")]:
            self.assertAlmostEqual(vv.contrast_ratio(a, b),
                                   independent_contrast(a, b), places=6)

    def test_invalid_colour_raises(self):
        for bad in ["red-ish", "#12", "", None, 42]:
            with self.assertRaises(ValueError):
                vv.parse_color(bad)


class DarkVariants(unittest.TestCase):
    def test_all_five_skins_both_modes_pass_every_pair(self):
        self.assertEqual(sorted(comp.SKINS), sorted(SKINS))
        for skin in SKINS:
            report = vv.contrast_report(skin)
            self.assertTrue(report["passed"], skin)
            for mode in ("light", "dark"):
                for pair in report[mode]["pairs"]:
                    ratio = independent_contrast(pair["foreground"],
                                                 pair["background"])
                    self.assertGreaterEqual(
                        ratio, pair["minimum"],
                        f"{skin}/{mode} {pair['pair']} {ratio:.2f}")
                    if pair["kind"] == "text":
                        self.assertGreaterEqual(ratio, 4.5)

    def test_border_is_the_only_sub_45_exception(self):
        for skin in SKINS:
            for mode in ("light", "dark"):
                for pair in vv.contrast_report(skin)[mode]["pairs"]:
                    if pair["minimum"] < 4.5:
                        self.assertEqual(pair["kind"], "non-text")
                        self.assertIn("border", pair["pair"])
                        self.assertEqual(pair["minimum"], 3.0)

    def test_dark_is_actually_dark_and_light_is_unchanged(self):
        for skin in SKINS:
            light, dark = vv.light_tokens(skin), vv.dark_tokens(skin)
            # Light skin tokens are byte-identical to components.py.
            for key in ("background", "ink", "accent", "font"):
                self.assertEqual(light[key],
                                 comp.SKINS[skin]["tokens"][key])
            self.assertLess(vv.relative_luminance(dark["background"]),
                            0.05, skin)
            self.assertGreater(vv.relative_luminance(dark["ink"]), 0.5)
            self.assertEqual(dark["font"], light["font"])

    def test_accent_hue_identity_kept_in_dark(self):
        for skin in SKINS:
            light, dark = vv.light_tokens(skin), vv.dark_tokens(skin)
            self.assertLess(hue_delta(light["accent"], dark["accent"]),
                            6, f"{skin} accent hue drifted")

    def test_brutalist_override_is_pure(self):
        dark = vv.dark_tokens("brutalist")
        self.assertEqual(dark["background"], "#000000")
        self.assertEqual(dark["ink"], "#FFFFFF")
        self.assertEqual(dark["accent"], "#8080FF")
        self.assertIn("brutalist", vv.DARK_OVERRIDES)

    def test_derivation_is_programmatic_for_product_tokens(self):
        # A product palette (yellow accent on cream) derives a
        # passing dark set without any per-skin override.
        dark = vv.derive_dark_tokens(
            {"background": "#EEE2B2", "ink": "#111212",
             "accent": "#F5C518", "font": "Georgia, serif"})
        for pair in vv.contrast_pairs(dark):
            self.assertTrue(pair["passed"], pair)
        self.assertLess(hue_delta("#F5C518", dark["accent"]), 6)

    def test_already_dark_tokens_are_completed_not_inverted(self):
        dark = vv.derive_dark_tokens(
            {"background": "#101418", "ink": "#E8ECEF",
             "accent": "#4DA3FF", "font": "sans-serif"})
        self.assertEqual(dark["background"], "#101418")
        self.assertTrue(all(p["passed"]
                            for p in vv.contrast_pairs(dark)))

    def test_dark_css_auto_and_always(self):
        auto = vv.dark_css("editorial")
        self.assertIn("@media (prefers-color-scheme:dark)", auto)
        self.assertIn(':root[data-theme="dark"]', auto)
        # Light reset must restore light tokens, not just scheme.
        self.assertIn(':root[data-theme="light"]{--bg:#FBF6E9', auto)
        self.assertIn("color-scheme:dark", auto)
        always = vv.dark_css("editorial", mode="always")
        self.assertNotIn("@media", always)
        self.assertIn("--bg:#1A150A", always)
        with self.assertRaises(ValueError):
            vv.dark_css("editorial", mode="sometimes")
        with self.assertRaises(ValueError):
            vv.dark_tokens("nope")

    def test_normalize_dark_and_error(self):
        self.assertEqual(vv.normalize_dark("auto"), "auto")
        self.assertEqual(vv.normalize_dark(True), "always")
        self.assertEqual(vv.normalize_dark("false"), "never")
        self.assertIsNone(vv.normalize_dark("dim"))
        self.assertIsNone(vv.dark_error({}))
        self.assertIsNone(vv.dark_error({"dark": "auto"}))
        self.assertIn("dark: auto", vv.dark_error({"dark": "dim"}))


class DensityVariants(unittest.TestCase):
    def test_compact_tap_floor_never_below_40(self):
        for skin in SKINS:
            compact = vv.density_vars(skin, "compact")
            px = int(compact["--w-control-h"].rstrip("px"))
            self.assertGreaterEqual(px, 40, skin)
            self.assertEqual(compact["--w-tap-target"],
                             compact["--w-control-h"])
        # Technical is the binding case: 44 * 0.875 = 38.5 -> 40.
        self.assertEqual(
            vv.density_vars("technical", "compact")["--w-control-h"],
            "40px")

    def test_density_ordering_and_multipliers(self):
        for skin in SKINS:
            heights = [int(vv.density_vars(skin, d)["--w-control-h"]
                           .rstrip("px")) for d in
                       ("compact", "comfortable", "spacious")]
            self.assertLessEqual(heights[0], heights[1])
            self.assertLess(heights[1], heights[2])
            self.assertEqual(
                vv.density_vars(skin, "comfortable")["--w-control-h"],
                comp.SKINS[skin]["vars"]["--w-control-h"])
            self.assertEqual(
                vv.density_vars(skin, "compact")["--w-font-scale"],
                "0.9375")
            self.assertEqual(
                vv.density_vars(skin, "spacious")["--w-font-scale"],
                "1.0625")

    def test_spacing_stays_on_4px_grid(self):
        for skin in SKINS:
            for density in vv.DENSITIES:
                vars_ = vv.density_vars(skin, density)
                for var in ("--w-pad", "--w-pad-x", "--w-gap",
                            "--w-control-h"):
                    px = int(vars_[var].rstrip("px"))
                    self.assertEqual(px % 4, 0, (skin, density, var))
                for part in vars_["--w-cell-pad"].split():
                    self.assertEqual(int(part.rstrip("px")) % 4, 0)

    def test_shape_vars_untouched_and_input_not_mutated(self):
        base = dict(comp.SKINS["soft"]["vars"])
        scaled = vv.apply_density(base, "compact")
        self.assertEqual(scaled["--w-radius"], "999px")
        self.assertEqual(base, comp.SKINS["soft"]["vars"])
        self.assertNotIn("--w-tap-target", base)

    def test_aliases_errors_and_css(self):
        self.assertEqual(vv.normalize_density("dense"), "compact")
        self.assertEqual(vv.normalize_density("roomy"), "spacious")
        self.assertIsNone(vv.normalize_density("huge"))
        self.assertIn("density: compact",
                      vv.density_error({"density": "huge"}))
        css = vv.density_css("technical", "compact")
        self.assertIn(':root[data-density="compact"]', css)
        self.assertIn("--w-control-h:40px", css)
        with self.assertRaises(ValueError):
            vv.density_vars("technical", "huge")


class RtlSupport(unittest.TestCase):
    def test_property_conversions(self):
        css = (".a{margin-left:8px;padding-right:4px;left:0;"
               "border-left:2px solid #000;"
               "border-top-left-radius:4px;text-align:left;"
               "float:right}")
        out = vv.convert_rtl(css)
        for want in ("margin-inline-start:8px",
                     "padding-inline-end:4px",
                     "inset-inline-start:0",
                     "border-inline-start:2px solid #000",
                     "border-start-start-radius:4px",
                     "text-align:start", "float:inline-end"):
            self.assertIn(want, out)
        self.assertEqual(vv.find_physical_properties(out), [])

    def test_asymmetric_shorthand_becomes_block_inline(self):
        out = vv.convert_rtl(".a{margin:0 8px 0 0;padding:4px 8px}")
        self.assertIn("margin-block:0 0", out)
        self.assertIn("margin-inline:0 8px", out)
        # Symmetric shorthand is already direction-safe, untouched.
        self.assertIn("padding:4px 8px", out)

    def test_full_component_bundle_converts_clean(self):
        for skin in SKINS:
            plan = {"skin": skin, "used": set(comp.COMPONENTS),
                    "native_override": True, "declared": [],
                    "time_step": comp.DEFAULT_TIME_STEP}
            bundle = comp.css(plan)
            self.assertTrue(vv.find_physical_properties(bundle), skin)
            converted = vv.convert_rtl(bundle)
            self.assertEqual(vv.find_physical_properties(converted),
                             [], skin)
            self.assertEqual(vv.convert_rtl(converted), converted,
                             "conversion must be idempotent")

    def test_allowlist_and_comments_and_strings_untouched(self):
        css = ('.w-skip{left:16px}/* margin-left:99px */'
               '.a{content:"left:0";margin-left:4px}')
        out = vv.convert_rtl(css)
        self.assertIn(".w-skip{left:16px}", out)
        self.assertIn("/* margin-left:99px */", out)
        self.assertIn('content:"left:0"', out)
        self.assertIn("margin-inline-start:4px", out)
        # Without the allowlist the skip link is flagged.
        findings = vv.find_physical_properties(css, allowlist=())
        self.assertTrue(any(f["selector"] == ".w-skip"
                            for f in findings))

    def test_media_nesting_and_inline_style(self):
        css = "@media (max-width:600px){.a{right:8px}}"
        self.assertIn("inset-inline-end:8px", vv.convert_rtl(css))
        self.assertEqual(
            vv.convert_rtl("margin-left:8px;text-align:right"),
            "margin-inline-start:8px;text-align:end")

    def test_background_position_flagged_not_rewritten(self):
        css = ".a{background-position:left top}"
        self.assertEqual(vv.convert_rtl(css), css)
        findings = vv.find_physical_properties(css)
        self.assertEqual(len(findings), 1)
        self.assertIn("no logical keyword", findings[0]["suggestion"])

    def test_rtl_css_and_language_direction(self):
        css = vv.rtl_css()
        self.assertIn('[dir="rtl"]', css)
        self.assertIn("scaleX(-1)", css)
        self.assertIn("translateX(-24px)", css)  # toggle knob flip
        self.assertEqual(vv.direction_for_language("ar-EG"), "rtl")
        self.assertEqual(vv.direction_for_language("he"), "rtl")
        self.assertEqual(vv.direction_for_language("en-NG"), "ltr")
        self.assertEqual(vv.normalize_rtl(True), "rtl")
        self.assertEqual(vv.normalize_rtl("auto"), "auto")
        self.assertIn("direction: rtl",
                      vv.rtl_error({"rtl": "sideways"}))


class ReducedMotion(unittest.TestCase):
    def test_css_block_disables_motion(self):
        css = vv.reduced_motion_css()
        self.assertIn("@media (prefers-reduced-motion:reduce)", css)
        self.assertIn("--w-motion:0ms", css)
        self.assertIn("transition-duration:0.01ms!important", css)
        self.assertIn("animation-iteration-count:1!important", css)
        self.assertTrue(vv.has_reduced_motion_guard(css))

    def test_js_snippet_is_live_matchmedia(self):
        js = vv.reduced_motion_js()
        self.assertIn('matchMedia("(prefers-reduced-motion: reduce)")',
                      js)
        self.assertIn("WholeMotion", js)
        self.assertIn("addEventListener", js)
        self.assertIn("onChange", js)

    def test_unguarded_detection(self):
        motion = ".a{transition:opacity 200ms;animation:w-in 160ms}"
        self.assertTrue(vv.unguarded_motion(motion))
        self.assertEqual(
            vv.unguarded_motion(motion + vv.reduced_motion_css()), [])
        self.assertEqual(vv.unguarded_motion(".a{color:red}"), [])
        self.assertEqual(
            vv.unguarded_motion(".a{transition:none}"), [])
        # A guard block that does not disable anything is no guard.
        fake = ("@media (prefers-reduced-motion:reduce)"
                "{.a{color:red}}" + motion)
        self.assertFalse(vv.has_reduced_motion_guard(fake))
        self.assertTrue(vv.unguarded_motion(fake))

    def test_component_bundle_is_guarded_chunk_alone_is_not(self):
        plan = {"skin": "editorial", "used": set(comp.COMPONENTS),
                "native_override": True, "declared": [],
                "time_step": comp.DEFAULT_TIME_STEP}
        self.assertEqual(vv.unguarded_motion(comp.css(plan)), [])
        self.assertTrue(vv.unguarded_motion(comp._CSS["modal"]))

    def test_js_motion_needs_matchmedia_guard(self):
        js = "requestAnimationFrame(tick); el.animate(frames);"
        self.assertTrue(vv.unguarded_motion("", js))
        self.assertEqual(
            vv.unguarded_motion("", vv.reduced_motion_js() + js), [])


class PrintStylesheet(unittest.TestCase):
    def test_print_css_contract(self):
        for skin in SKINS:
            css = vv.print_css(skin)
            self.assertIn("@media print", css)
            self.assertIn("@page{margin:16mm}", css)
            self.assertIn("background:#FFFFFF;color:#000000", css)
            self.assertRegex(css, r"nav[^{]*\{display:none!important\}")
            self.assertIn(".w-table-wrap{overflow:visible}", css)
            self.assertIn("thead{display:table-header-group}", css)
            self.assertIn("break-inside:avoid", css)
            self.assertIn('a[href^="http"]::after', css)
            self.assertTrue(vv.has_print_stylesheet(css), skin)
            self.assertEqual(vv.print_gaps(css), [])

    def test_print_uses_skin_font_and_border(self):
        css = vv.print_css("brutalist")
        self.assertIn("Courier New", css)
        self.assertIn("border:4px solid #000000", css)

    def test_gaps_named(self):
        self.assertEqual(vv.print_gaps(""), ["no @media print block"])
        gaps = vv.print_gaps("@media print{body{color:#000}}")
        self.assertTrue(any("nav" in g for g in gaps))
        self.assertTrue(any("page-break" in g for g in gaps))
        self.assertFalse(vv.has_print_stylesheet(""))


class CheckerRules(unittest.TestCase):
    def test_v013_dark_contrast(self):
        for skin in SKINS:
            self.assertEqual(vv.check_dark_contrast(skin=skin), [])
        bad = vv.dark_tokens("editorial")
        bad["ink"] = bad["background"]  # invisible text
        diags = vv.check_dark_contrast(tokens=bad)
        self.assertTrue(diags)
        self.assertTrue(all(d["code"] == "V013"
                            and d["severity"] == "error" for d in diags))
        self.assertTrue(all(d["impact"] and d["repair"]
                            for d in diags))
        with self.assertRaises(ValueError):
            vv.check_dark_contrast(tokens={"background": "#000"})

    def test_v014_density_floor(self):
        self.assertEqual(
            vv.check_density(skin="technical", density="compact"), [])
        diags = vv.check_density({"--w-control-h": "32px"})
        self.assertEqual([(d["code"], d["severity"]) for d in diags],
                         [("V014", "error")])
        warn = vv.check_density({"--w-control-h": "40px"})
        self.assertEqual(warn[0]["severity"], "warning")
        # 40px is the declared compact tradeoff: no warning there.
        self.assertEqual(
            vv.check_density({"--w-control-h": "40px",
                              "--w-density": "compact"}), [])
        css_diags = vv.check_density("button{min-height:36px}")
        self.assertEqual(css_diags[0]["code"], "V014")

    def test_v015_rtl_severity_by_declaration(self):
        css = ".a{margin-left:8px}"
        self.assertEqual(vv.check_rtl(css)[0]["severity"], "warning")
        declared = vv.check_rtl(css, declared=True)
        self.assertEqual(declared[0]["code"], "V015")
        self.assertEqual(declared[0]["severity"], "error")
        self.assertEqual(vv.check_rtl(vv.convert_rtl(css),
                                      declared=True), [])

    def test_v016_v017(self):
        motion = vv.check_reduced_motion(".a{animation:x 1s}")
        self.assertEqual((motion[0]["code"], motion[0]["severity"]),
                         ("V016", "error"))
        self.assertEqual(
            vv.check_reduced_motion(vv.reduced_motion_css()), [])
        self.assertEqual(vv.check_print("")[0]["severity"], "warning")
        required = vv.check_print("", required=True)
        self.assertEqual((required[0]["code"],
                          required[0]["severity"]), ("V017", "error"))
        self.assertEqual(
            vv.check_print(vv.print_css("warm"), required=True), [])

    def test_aggregate_clean_bundle_and_dirty_bundle(self):
        plan = {"skin": "warm", "used": set(comp.COMPONENTS),
                "native_override": True, "declared": [],
                "time_step": comp.DEFAULT_TIME_STEP}
        clean = vv.variant_css("warm", density="compact", rtl="rtl",
                               base_css=comp.css(plan))
        self.assertEqual(
            vv.check_visual_variants(clean, skin="warm",
                                     density="compact",
                                     rtl_declared=True,
                                     print_required=True), [])
        dirty = ".a{margin-left:8px;animation:x 1s}button{min-height:30px}"
        codes = {d["code"] for d in vv.check_visual_variants(
            dirty, skin="warm", rtl_declared=True,
            print_required=True)}
        self.assertTrue({"V014", "V015", "V016", "V017"} <= codes)


class WiringSurface(unittest.TestCase):
    def test_parse_variant_fields_defaults_and_errors(self):
        self.assertEqual(
            vv.parse_variant_fields({}),
            {"dark": "auto", "density": "comfortable",
             "rtl": "auto", "errors": []})
        parsed = vv.parse_variant_fields(
            {"dark": "true", "density": "dense", "rtl": "true"})
        self.assertEqual((parsed["dark"], parsed["density"],
                          parsed["rtl"]),
                         ("always", "compact", "rtl"))
        bad = vv.parse_variant_fields(
            {"dark": "dim", "density": "huge", "rtl": "sideways"})
        self.assertEqual(len(bad["errors"]), 3)
        conflict = vv.parse_variant_fields(
            {"rtl": "true", "direction": "ltr"})
        self.assertTrue(any("disagree" in e
                            for e in conflict["errors"]))

    def test_variant_css_assembly(self):
        css = vv.variant_css("soft", density="spacious", rtl="auto")
        for marker in ("/*w:variant:dark*/",
                       "/*w:variant:density:spacious*/",
                       "/*w:variant:rtl*/",
                       "/*w:variant:reduced-motion*/",
                       "/*w:variant:print*/"):
            self.assertIn(marker, css)
        minimal = vv.variant_css("soft", dark="false", rtl="ltr",
                                 reduced_motion=False, print_=False)
        self.assertNotIn("variant:dark", minimal)
        self.assertNotIn("variant:rtl", minimal)

    def test_gallery_sections_carry_measured_numbers(self):
        html = vv.gallery_variant_sections()
        for skin in SKINS:
            self.assertIn(f'data-variant-skin="{skin}"', html)
        self.assertIn('data-variant-mode="dark"', html)
        self.assertRegex(html, r"ink/bg \d+\.\d\d:1")
        self.assertIn("compact floored at 40px", html)

    def test_coordinator_wiring_documented(self):
        wiring = vv.COORDINATOR_WIRING
        for needle in ("checker.py", "variant_css", "check_visual_"
                       "variants", "gallery_variant_sections",
                       "dark: auto", "density: compact", "V013",
                       "V017", "Known limits"):
            self.assertIn(needle, wiring)


if __name__ == "__main__":
    unittest.main()
