"""Lane 6 (rc4 quality): coverage-targeted tests, mutation survivors,
docs-drift pins.

Coverage: the rc4 bounded workload (all 9 examples check/simulate/
build + ``whole.quality.default_workload`` targeted calls, measured
with ``sys.monitoring`` over every ``whole/*.py``; see
benchmark/QUALITY-RC4.md) left 41 modules at 0.0%.  The tests below
target three of the weakest *reachable* ones -- bootimage (95
executable lines), formatter (219) and doctor (231) -- with edge
branches the existing suites do not exercise, so running them raises
those modules measurably under the same workload.  Two tests exposed
real bugs, fixed minimally alongside this file:

- formatter corrupted ``Enum[win, draw, loss]`` typed fields
  (naive comma split in list values), changing the parsed graph;
- doctor reported a Node whose ``--version`` output is unparseable
  as ``ok`` instead of ``warn``.

Mutation: 12 hand mutations in wasm_encode / driver_sandbox /
interchange_behaviour / c_runtime were run against the existing
relevant tests in a temp copy; 7 killed, 5 survived.  The
``TestMutationSurvivors`` class kills each survivor (public API
where reachable; ``_clean``/``_c_string`` are private helpers with
no public route to the mutated line, pinned directly).

Docs drift: pins the rc4 measurement (quality.docs_drift clean,
REFERENCE.md W-codes == checker codes, every ```whole sample in the
named guides parses/checks as its fence promises).
"""
import contextlib
import hashlib
import io
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from collections import namedtuple
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole import bootimage, c_runtime, doctor
from whole import interchange_behaviour as bx
from whole.formatter import format_source, format_value, is_formatted
from whole.formatter import main as fmt_main
from whole.parser import parse

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def strip_lines(graph):
    return [{k: v for k, v in node.items() if k != "line"}
            for node in graph["nodes"]]


# ------------------------------------------------------------- bootimage

class TestBootimageEdges(unittest.TestCase):
    def test_all_known_flag_combinations_satisfy_invariant(self):
        for flags in range(8):
            header = bootimage.multiboot_header(flags)
            self.assertEqual(len(header), 12)
            magic, got_flags, checksum = struct.unpack("<III", header)
            self.assertEqual(magic, bootimage.MULTIBOOT_MAGIC)
            self.assertEqual(got_flags, flags)
            self.assertEqual((magic + flags + checksum) & 0xFFFFFFFF, 0)
            self.assertEqual(bootimage.validate_multiboot_header(header),
                             [])

    def test_bad_flag_types_refused_structured(self):
        for bad in (True, -1, 0x8, "3", 3.0, None):
            with self.assertRaises(bootimage.BootImageError) as ctx:
                bootimage.multiboot_header(bad)
            diag = ctx.exception.diagnostics[0]
            self.assertEqual(diag["code"], "BOOT001")
            self.assertEqual(diag["severity"], "error")
            self.assertIn("FLAG_ALIGN_MODULES", diag["repair"])

    def test_validate_reports_each_problem(self):
        self.assertEqual(
            bootimage.validate_multiboot_header(b"\x00" * 11),
            ["header too short: 11 byte(s), need 12"])
        # Bad magic + unknown flags + broken checksum: all three.
        blob = struct.pack("<III", 0xDEADBEEF, 0x10000, 0)
        problems = bootimage.validate_multiboot_header(blob)
        self.assertEqual(len(problems), 3, problems)
        self.assertIn("bad magic", problems[0])
        self.assertIn("unknown flag bits", problems[1])
        self.assertIn("checksum invariant broken", problems[2])
        # Trailing payload after the 12-byte header is not its concern,
        # and bytearray input is accepted.
        good = bytearray(bootimage.multiboot_header()) + b"label\n"
        self.assertEqual(bootimage.validate_multiboot_header(good), [])

    def test_files_without_graph_manifest_hashes_recompute(self):
        files = bootimage.bootimage_files(
            None, flags=bootimage.FLAG_VIDEO_MODE)
        self.assertEqual(sorted(files), [
            os.path.join("boot", "README-BOOTIMAGE.md"),
            os.path.join("boot", "linker.ld"),
            os.path.join("boot", "manifest.json"),
            os.path.join("boot", "multiboot_header.bin")])
        manifest = json.loads(files[os.path.join("boot",
                                                 "manifest.json")])
        self.assertEqual(manifest["product"], "Whole")
        self.assertIs(manifest["bootable"], False)
        self.assertEqual(manifest["multiboot"]["flags"],
                         bootimage.FLAG_VIDEO_MODE)
        self.assertEqual(manifest["multiboot"]["magic"], "0x1BADB002")
        # Manifest hashes cover the other three files, not itself.
        self.assertEqual(sorted(manifest["files"]),
                         sorted(k for k in files
                                if not k.endswith("manifest.json")))
        for relative, meta in manifest["files"].items():
            content = files[relative]
            raw = content if isinstance(content, bytes) \
                else content.encode("utf-8")
            self.assertEqual(meta["bytes"], len(raw))
            self.assertEqual(meta["sha256"],
                             hashlib.sha256(raw).hexdigest())
        readme = files[os.path.join("boot", "README-BOOTIMAGE.md")]
        self.assertIn("0x00000004", readme)
        self.assertIn("NOT A BOOTABLE KERNEL", readme)
        binary = files[os.path.join("boot", "multiboot_header.bin")]
        self.assertTrue(binary.endswith(
            bootimage.NOT_BOOTABLE_LABEL.encode("ascii") + b"\n"))

    def test_files_with_graph_use_product_name(self):
        graph = parse('product TinyOs {\n  outcome: "Boot a toy"\n'
                      '  targets: [windows]\n}\nactor Operator\n')
        files = bootimage.bootimage_files(graph)
        manifest = json.loads(files[os.path.join("boot",
                                                 "manifest.json")])
        self.assertEqual(manifest["product"], "TinyOs")
        self.assertIn("TinyOs linker script",
                      files[os.path.join("boot", "linker.ld")])

    def test_write_creates_nested_dirs_and_refusal_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "deep", "deeper")
            result = bootimage.write_bootimage(None, out)
            self.assertIs(result["bootable"], False)
            self.assertEqual(result["files"], sorted(result["files"]))
            for relative in result["files"]:
                self.assertTrue(os.path.isfile(os.path.join(out,
                                                            relative)))
            refused = os.path.join(tmp, "refused")
            with self.assertRaises(bootimage.BootImageError):
                bootimage.write_bootimage(None, refused, flags=0x10000)
            self.assertFalse(os.path.exists(refused))

    def test_linker_script_shape(self):
        script = bootimage.emit_linker_script("Acme")
        self.assertIn("Acme linker script", script)
        self.assertIn("ENTRY(_start)", script)
        self.assertIn(". = 1M;", script)
        self.assertLess(script.index(".multiboot"),
                        script.index(".text"))


# ------------------------------------------------------------- formatter

ENUM_SOURCE = (
    "entity Session {\n"
    "  fields: [result: Enum[win, draw, loss] optional, "
    "name: Text unique]\n"
    "  lifecycle: [open, closed]\n"
    "  invariant: \"result is final once closed\"\n"
    "  privacy: \"visible to members\"\n"
    "}\n")


class TestFormatterEdges(unittest.TestCase):
    def test_enum_typed_field_round_trips(self):
        # Regression: naive comma-splitting corrupted Enum[...] types,
        # changing field_types on re-parse.
        formatted = format_source(ENUM_SOURCE)
        self.assertIn("result: Enum[win, draw, loss] optional",
                      formatted)
        self.assertEqual(strip_lines(parse(formatted)),
                         strip_lines(parse(ENUM_SOURCE)))
        self.assertEqual(parse(formatted)["nodes"][0]["field_types"],
                         {"result": "Enum[win, draw, loss]",
                          "name": "Text"})
        self.assertTrue(is_formatted(formatted))

    def test_format_value_list_edges(self):
        self.assertEqual(format_value("[]"), "[]")
        self.assertEqual(format_value("[  ]"), "[]")
        self.assertEqual(format_value("[a,,b,]"), "[a, b]")
        self.assertEqual(
            format_value('[sku:Text unique, "two words", plain]'),
            '[sku: Text unique, "two words", plain]')
        self.assertEqual(format_value("[x: Text?]"), "[x: Text?]")
        self.assertEqual(format_value("[x?: Text]"), "[x?: Text]")
        self.assertEqual(format_value("[tags: List<Text>]"),
                         "[tags: List<Text>]")
        self.assertEqual(
            format_value("[r: Enum[win,draw] optional]"),
            "[r: Enum[win, draw] optional]")
        # A quoted comma inside a list item stays one item.
        self.assertEqual(format_value('["a, b", c]'), '["a, b", c]')

    def test_format_value_scalar_edges(self):
        self.assertEqual(format_value('"  keep  spaces "'),
                         '"  keep  spaces "')
        self.assertEqual(format_value("a/b@c+d-e_f.1"), "a/b@c+d-e_f.1")
        self.assertEqual(format_value("hello   world"), '"hello world"')
        self.assertEqual(format_value("123"), "123")

    def test_comments_inside_and_around_blocks(self):
        source = ("# header note\n"
                  "\n"
                  "actor Owner\n"
                  "entity Thing {\n"
                  "  # about fields\n"
                  "  fields: [sku: Text]\n"
                  "  lifecycle: [active]\n"
                  "  invariant: \"sku is unique\"\n"
                  "  privacy: \"visible to Owner\"\n"
                  "  # trailing inside\n"
                  "}\n"
                  "# final note\n")
        formatted = format_source(source)
        self.assertIn("# header note\n\nactor Owner\n", formatted)
        self.assertIn("  # about fields\n  fields:", formatted)
        self.assertIn("  # trailing inside\n}\n", formatted)
        self.assertTrue(formatted.endswith("# final note\n"))
        self.assertEqual(format_source(formatted), formatted)
        self.assertEqual(strip_lines(parse(formatted)),
                         strip_lines(parse(source)))

    def test_bare_comment_markers_and_use_grouping(self):
        self.assertEqual(format_source("#\n//\nactor A\n"),
                         "#\n//\nactor A\n")
        # Consecutive use lines stay grouped; a blank line separates
        # the group from the first block.
        source = "use booking\nuse payments@1.0.0\nactor Customer\n"
        self.assertEqual(format_source(source),
                         "use booking\nuse payments@1.0.0\n"
                         "\nactor Customer\n")
        mixed = "actor A\nuse booking\nactor B\n"
        formatted = format_source(mixed)
        self.assertEqual(format_source(formatted), formatted)
        self.assertIn("use booking", formatted)

    def test_main_write_needs_file_and_missing_file(self):
        out, err = io.StringIO(), io.StringIO()
        self.assertEqual(fmt_main(["--write", "-"],
                                  stdin=io.StringIO("actor A\n"),
                                  stdout=out, stderr=err), 2)
        self.assertIn("--write needs a file path", err.getvalue())
        err = io.StringIO()
        self.assertEqual(fmt_main(["/nonexistent/nope.whole"],
                                  stdout=out, stderr=err), 2)
        self.assertIn("cannot read", err.getvalue())

    def test_main_check_file_and_stdin_dash(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "a.whole")
            with open(path, "w", encoding="utf-8") as f:
                f.write("actor   A\n")
            err = io.StringIO()
            self.assertEqual(fmt_main(["--check", path],
                                      stdout=io.StringIO(),
                                      stderr=err), 1)
            self.assertIn("not formatted", err.getvalue())
            # --check wins over --write: file untouched.
            self.assertEqual(fmt_main(["--check", "--write", path],
                                      stdout=io.StringIO(),
                                      stderr=io.StringIO()), 1)
            with open(path, encoding="utf-8") as f:
                self.assertEqual(f.read(), "actor   A\n")
        out = io.StringIO()
        self.assertEqual(fmt_main(["-"], stdin=io.StringIO("actor   A\n"),
                                  stdout=out, stderr=io.StringIO()), 0)
        self.assertEqual(out.getvalue(), "actor A\n")


# ---------------------------------------------------------------- doctor

class TestDoctorEdges(unittest.TestCase):
    def test_node_unparseable_version_warns(self):
        # Regression: garbage --version output used to report ok.
        def garbage(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 0, stdout="hello\n")
        entry = doctor._check_node(lambda name: "/bin/node", garbage, 1)
        self.assertEqual(entry["status"], "warn")
        self.assertIn("unparseable", entry["detail"])
        self.assertTrue(entry["fix"])

    def test_node_nonzero_and_oserror_warn(self):
        def fail(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 3, stdout="boom\n")
        entry = doctor._check_node(lambda name: "/bin/node", fail, 1)
        self.assertEqual(entry["status"], "warn")
        self.assertIn("exited 3", entry["detail"])

        def boom(cmd, **kwargs):
            raise OSError("exec format error")
        entry = doctor._check_node(lambda name: "/bin/node", boom, 1)
        self.assertEqual(entry["status"], "warn")
        self.assertIn("exec format error", entry["detail"])

    def test_python_too_old_fails(self):
        version = namedtuple("V", "major minor micro")(3, 9, 1)
        with mock.patch.object(sys, "version_info", version):
            entry = doctor._check_python()
        self.assertEqual(entry["status"], "fail")
        self.assertIn("Python 3.9.1", entry["detail"])
        self.assertIn(">= 3.10", entry["fix"])

    def test_writable_missing_and_file_paths(self):
        self.assertEqual(
            doctor._check_writable("temp", "/nonexistent-xyz-rc4",
                                   True)["status"], "fail")
        self.assertEqual(
            doctor._check_writable("root", "/nonexistent-xyz-rc4",
                                   False)["status"], "warn")
        with tempfile.NamedTemporaryFile() as f:
            entry = doctor._check_writable("root", f.name, False)
            self.assertEqual(entry["status"], "warn")
            self.assertIn("does not exist", entry["detail"])

    def test_version_consistency_branches(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "pyproject.toml")
            with open(path, "w", encoding="utf-8") as f:
                f.write('[project]\nname = "x"\n')
            entry = doctor._check_version_consistency(tmp)
            self.assertEqual(entry["status"], "warn")
            self.assertIn("declares no version", entry["detail"])
            with open(path, "w", encoding="utf-8") as f:
                f.write('version = "9.9.9"\n')
            entry = doctor._check_version_consistency(tmp)
            self.assertEqual(entry["status"], "warn")
            self.assertIn("9.9.9 !=", entry["detail"])
            with open(path, "wb") as f:
                f.write(b'version = "\xff"\n')
            entry = doctor._check_version_consistency(tmp)
            self.assertEqual(entry["status"], "warn")
            self.assertIn("could not compare", entry["detail"])

    def test_examples_and_registry_branches(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "examples"))
            entry = doctor._check_examples(tmp)
            self.assertEqual(entry["status"], "warn")
            self.assertIn("no .whole files", entry["detail"])
            with open(os.path.join(tmp, "examples", "bad.whole"),
                      "w", encoding="utf-8") as f:
                f.write("widget Thing\n")
            entry = doctor._check_examples(tmp)
            self.assertEqual(entry["status"], "fail")
            self.assertIn("bad.whole", entry["detail"])
            # A use-line example with no registry to expand from fails
            # as an example failure, never as a doctor crash.
            with open(os.path.join(tmp, "examples", "bad.whole"),
                      "w", encoding="utf-8") as f:
                f.write("use booking\nactor A\n")
            entry = doctor._check_examples(tmp)
            self.assertEqual(entry["status"], "fail")

            os.makedirs(os.path.join(tmp, "registry"))
            entry = doctor._check_registry(tmp)
            self.assertEqual(entry["status"], "warn")
            self.assertIn("no registry modules", entry["detail"])
            os.makedirs(os.path.join(tmp, "registry", "bogus"))
            with open(os.path.join(tmp, "registry", "bogus",
                                   "manifest.json"),
                      "w", encoding="utf-8") as f:
                f.write("{not json")
            entry = doctor._check_registry(tmp)
            self.assertEqual(entry["status"], "fail")
            self.assertIn("unverified", entry["detail"])

    def test_diagnose_never_crashes_on_broken_which(self):
        def explode(name):
            raise RuntimeError("which exploded")
        report = doctor.diagnose(root=ROOT, which=explode)
        node = {c["check"]: c for c in report["checks"]}["node"]
        self.assertEqual(node["status"], "fail")
        self.assertIn("check crashed", node["detail"])
        self.assertFalse(report["ok"])
        self.assertEqual(report["status"], "fail")

    def test_format_report_fix_lines_and_main_json(self):
        report = {"status": "warn",
                  "summary": {"ok": 1, "warn": 1, "fail": 0},
                  "checks": [
                      {"check": "a", "status": "ok", "detail": "fine",
                       "fix": ""},
                      {"check": "b", "status": "warn", "detail": "meh",
                       "fix": "do the thing"}]}
        text = doctor.format_report(report)
        self.assertIn("whole doctor: warn (1 ok, 1 warn, 0 fail)", text)
        self.assertEqual(text.count("fix:"), 1)
        self.assertIn("fix: do the thing", text)

        with tempfile.TemporaryDirectory() as tmp:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = doctor.main(["--root", tmp, "--json"])
            parsed = json.loads(out.getvalue())
            self.assertEqual(code, 0 if parsed["ok"] else 1)
            self.assertEqual(
                parsed["summary"]["ok"] + parsed["summary"]["warn"]
                + parsed["summary"]["fail"], len(parsed["checks"]))


# ------------------------------------------------- mutation survivors

class TestMutationSurvivors(unittest.TestCase):
    """Each test kills one rc4 hand mutation that survived the
    existing relevant suites (see benchmark/QUALITY-RC4.md)."""

    def test_i1_singular_ies_becomes_y(self):
        result = bx.import_sql_behaviour(
            "CREATE TABLE categories "
            "(id INTEGER PRIMARY KEY, label TEXT NOT NULL);")
        entities = [n["name"] for n in result["graph"]["nodes"]
                    if n["kind"] == "entity"]
        self.assertIn("Category", entities)
        self.assertNotIn("Categorie", entities)
        # The public route is masked by the base importer's
        # provenance name; _singular is the fallback when provenance
        # is absent, so pin it directly (rc4 mutation I1 survived
        # the public assertion alone).
        self.assertEqual(bx._singular("categories"), "category")
        self.assertEqual(bx._singular("boxes"), "box")
        self.assertEqual(bx._singular("classes"), "class")
        self.assertEqual(bx._singular("status"), "statu")
        self.assertEqual(bx._singular("glass"), "glass")

    def test_i2_clean_truncates_to_limit_with_ellipsis(self):
        cleaned = bx._clean("x" * 300)
        self.assertEqual(len(cleaned), 280)
        self.assertTrue(cleaned.endswith("…"))
        self.assertEqual(bx._clean("x" * 280), "x" * 280)
        self.assertEqual(bx._clean('a  "b" \\ c'), "a 'b' / c")

    def test_i3_pascal_digit_prefix(self):
        result = bx.import_sql_behaviour(
            'CREATE TABLE "2fa_tokens" (id INTEGER PRIMARY KEY);')
        entities = [n["name"] for n in result["graph"]["nodes"]
                    if n["kind"] == "entity"]
        self.assertIn("Imported2FaToken", entities)
        # As I1: provenance masks the fallback; pin _pascal directly.
        self.assertEqual(bx._pascal("2fa_tokens"), "Imported2FaTokens")
        self.assertEqual(bx._pascal(""), "Imported")
        self.assertEqual(bx._pascal("order_items"), "OrderItems")

    def test_c2_c_string_escapes_quotes_and_backslashes(self):
        self.assertEqual(c_runtime._c_string('say "hi" \\ path\nnext'),
                         '"say \\"hi\\" \\\\ path next"')

    def test_c3_rust_validator_flags_std_path(self):
        rust = c_runtime.emit_rust_runtime()
        self.assertEqual(c_runtime.validate_rust_skeleton(rust), [])
        problems = c_runtime.validate_rust_skeleton(
            rust + "\npub fn f() { let _v = std::vec::Vec::<i32>::new();"
                   " }\n")
        self.assertEqual(problems,
                         ["std:: path in a no_std skeleton"])


# ------------------------------------------------------------ docs drift

class TestDocsDriftPins(unittest.TestCase):
    def test_quality_docs_drift_clean(self):
        from whole import quality
        report = quality.docs_drift(ROOT)
        self.assertEqual(report["drift"], [])
        self.assertTrue(report["ok"])
        # REFERENCE.md is the language reference: it must mention
        # every CLI command and every checker W-code itself.
        gaps = report["per_doc_gaps"]
        self.assertEqual(gaps["cli_commands"]["docs/REFERENCE.md"], [])
        self.assertEqual(gaps["w_codes"]["docs/REFERENCE.md"], [])

    def test_reference_w_codes_equal_checker_codes(self):
        from whole import quality
        with open(os.path.join(ROOT, "docs", "REFERENCE.md"),
                  encoding="utf-8") as f:
            mentioned = quality._mentioned_codes(f.read())
        self.assertEqual(mentioned, set(quality.checker_codes(ROOT)))

    def test_doc_samples_parse_and_check_as_promised(self):
        from whole.checker import check, errors
        from whole.docs_site import extract_whole_samples
        total = 0
        for guide in ("TUTORIAL.md", "REFERENCE.md", "MIGRATION.md",
                      "FAQ.md", "COOKBOOK.md"):
            with open(os.path.join(ROOT, "docs", guide),
                      encoding="utf-8") as f:
                samples = extract_whole_samples(f.read())
            for sample in samples:
                total += 1
                with self.subTest(guide=guide, line=sample["line"]):
                    graph = parse(sample["code"])
                    diags = check(graph)
                    if sample["kind"] == "whole":
                        self.assertEqual(errors(diags), [])
                    codes = [d["code"] for d in diags]
                    for expected in sample["expect"]:
                        self.assertIn(expected, codes)
        self.assertGreaterEqual(total, 30)


if __name__ == "__main__":
    unittest.main()
