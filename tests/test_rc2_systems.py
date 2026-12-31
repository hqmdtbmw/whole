"""v1.0.0-rc2 SYSTEMS depth (Lane 1): real WASM binary, runnable C
runtime, Rust skeleton shape, boot-image-shaped artifact, driver
capability sandbox simulation.

Environment honesty: node + gcc are exercised for real when present;
rustc is ABSENT in the build environment, so the Rust skeleton is
structurally checked only (and compiled automatically where rustc
exists). Nothing here boots; the boot artifact says so in every file.
"""
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole import bootimage, c_runtime, driver_sandbox, wasm_encode
from whole.parser import parse

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def load_tinyos():
    with open(os.path.join(ROOT, "examples", "tinyos.whole"),
              encoding="utf-8") as f:
        return parse(f.read())


def run_wasm(blob, calls):
    """Instantiate blob in Node and evaluate export calls.

    calls: [(export, [args...]), ...] -> [result, ...] via JSON.
    """
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "module.wasm")
        with open(path, "wb") as f:
            f.write(blob)
        script = (
            "const fs=require('fs');"
            "(async()=>{const {instance}=await "
            "WebAssembly.instantiate(fs.readFileSync(process.argv[1]),{});"
            "const calls=JSON.parse(process.argv[2]);"
            "const out=calls.map(([name,args])=>"
            "instance.exports[name](...args));"
            "console.log(JSON.stringify({exports:"
            "Object.keys(instance.exports),results:out}));})()"
            ".catch(e=>{console.error(String(e));process.exit(1)});")
        proc = subprocess.run(
            ["node", "-e", script, path, json.dumps(calls)],
            check=True, capture_output=True, text=True)
        return json.loads(proc.stdout)


class TestLeb128(unittest.TestCase):
    def test_unsigned(self):
        self.assertEqual(wasm_encode.encode_u32(0), b"\x00")
        self.assertEqual(wasm_encode.encode_u32(63), b"\x3f")
        self.assertEqual(wasm_encode.encode_u32(64), b"\x40")
        self.assertEqual(wasm_encode.encode_u32(624485),
                         b"\xe5\x8e\x26")  # canonical LEB128 example
        self.assertEqual(wasm_encode.encode_u32(0xFFFFFFFF),
                         b"\xff\xff\xff\xff\x0f")

    def test_signed(self):
        self.assertEqual(wasm_encode.encode_sleb(0, 32), b"\x00")
        self.assertEqual(wasm_encode.encode_sleb(-1, 32), b"\x7f")
        self.assertEqual(wasm_encode.encode_sleb(-123456, 32),
                         b"\xc0\xbb\x78")  # canonical example
        self.assertEqual(wasm_encode.encode_sleb(-2147483648, 32),
                         b"\x80\x80\x80\x80\x78")

    def test_out_of_range_is_structured(self):
        for bad in (lambda: wasm_encode.encode_u32(-1),
                    lambda: wasm_encode.encode_u32(2 ** 32),
                    lambda: wasm_encode.encode_sleb(2 ** 31, 32),
                    lambda: wasm_encode.encode_sleb("x", 32)):
            with self.assertRaises(wasm_encode.WasmEncodeError) as ctx:
                bad()
            diag = ctx.exception.diagnostics[0]
            self.assertEqual(diag["code"], "WASM001")
            self.assertTrue(diag["repair"])


@unittest.skipUnless(shutil.which("node"), "no node")
class TestWasmBinary(unittest.TestCase):
    def test_arithmetic_module_runs_in_node(self):
        blob = wasm_encode.encode_arithmetic_module()
        self.assertEqual(blob[:4], b"\x00asm")
        self.assertEqual(blob[4:8], b"\x01\x00\x00\x00")
        out = run_wasm(blob, [["add", [2, 3]], ["sub", [2, 3]],
                              ["mul", [6, 7]], ["div_s", [7, 2]],
                              ["rem_s", [7, 3]],
                              ["dispatch", [0, 2, 3]],
                              ["dispatch", [1, 2, 3]],
                              ["dispatch", [2, 6, 7]],
                              ["dispatch", [3, 7, 2]],
                              ["dispatch", [3, 7, 0]],
                              ["dispatch", [9, 1, 1]]])
        self.assertEqual(out["results"],
                         [5, -1, 42, 3, 1, 5, -1, 42, 3,
                          -2147483648, -1])
        self.assertEqual(sorted(out["exports"]),
                         ["add", "dispatch", "div_s", "mul", "rem_s",
                          "sub"])

    def test_graph_operations_dispatch_in_node(self):
        blob = wasm_encode.encode_graph_operations(load_tinyos())
        # SpawnTask needs scheduling|memory|process = 16|1|32 = 49.
        # BindDevice needs device|io = 64|2 = 66.
        out = run_wasm(blob, [["operation_count", []],
                              ["SpawnTask", [49]], ["SpawnTask", [48]],
                              ["SpawnTask", [0]], ["BindDevice", [66]],
                              ["dispatch", [0, 49]],
                              ["dispatch", [0, 0]],
                              ["dispatch", [99, 0]],
                              ["dispatch", [-1, 0]]])
        self.assertEqual(out["results"], [10, 0, 1, 1, 0, 0, 1, 3, 3])
        self.assertIn("memory", out["exports"])
        self.assertIn("RotateLog", out["exports"])

    def test_wat_subset_runs_in_node(self):
        blob = wasm_encode.encode_wat_subset("""
            (module
              (func (export "add") (param $a i32) (param $b i32)
                    (result i32)
                local.get $a
                local.get $b
                i32.add)
              (func (export "clamp_nonneg") (param i32) (result i32)
                local.get 0
                i32.const 0
                i32.lt_s
                if (result i32)
                  i32.const 0
                else
                  local.get 0
                end))
        """)
        out = run_wasm(blob, [["add", [20, 22]],
                              ["clamp_nonneg", [-5]],
                              ["clamp_nonneg", [7]]])
        self.assertEqual(out["results"], [42, 0, 7])

    def test_i64_and_locals_and_call(self):
        blob = wasm_encode.encode_module([
            {"name": "double64", "params": ["i64"], "results": ["i64"],
             "body": [("local.get", 0), ("local.get", 0), "i64.add"]},
            {"name": "quad", "params": ["i32"], "results": ["i32"],
             "locals": ["i64"],
             "body": [("local.get", 0), "i64.extend_i32_s",
                      ("call", "double64"), ("local.set", 1),
                      ("local.get", 1), ("call", "double64"),
                      "i32.wrap_i64"]},
        ])
        out = run_wasm(blob, [["quad", [10]]])
        self.assertEqual(out["results"], [40])

    def test_loop_sum(self):
        # sum 1..n with block/loop/br_if
        body = [
            ("i32.const", 0), ("local.set", 1),      # acc = 0
            ("block", None), ("loop", None),
            ("local.get", 0), "i32.eqz", ("br_if", 1),
            ("local.get", 1), ("local.get", 0), "i32.add",
            ("local.set", 1),
            ("local.get", 0), ("i32.const", 1), "i32.sub",
            ("local.set", 0),
            ("br", 0), "end", "end",
            ("local.get", 1),
        ]
        blob = wasm_encode.encode_module([
            {"name": "sum_to", "params": ["i32"], "results": ["i32"],
             "locals": ["i32"], "body": body}])
        out = run_wasm(blob, [["sum_to", [10]], ["sum_to", [0]]])
        self.assertEqual(out["results"], [55, 0])


class TestWasmMalformed(unittest.TestCase):
    def assert_refused(self, fn):
        with self.assertRaises(wasm_encode.WasmEncodeError) as ctx:
            fn()
        self.assertEqual(ctx.exception.diagnostics[0]["severity"],
                         "error")

    def test_no_functions_and_duplicates(self):
        self.assert_refused(lambda: wasm_encode.encode_module([]))
        spec = {"name": "f", "params": [], "results": ["i32"],
                "body": [("i32.const", 1)]}
        self.assert_refused(
            lambda: wasm_encode.encode_module([spec, dict(spec)]))

    def test_unsupported_type_and_instruction(self):
        # rc3 supports f64/i32.load (see test_systems_rc3); SIMD and
        # globals remain refused.
        self.assert_refused(lambda: wasm_encode.encode_module([
            {"name": "f", "params": ["v128"], "results": [],
             "body": []}]))
        self.assert_refused(lambda: wasm_encode.encode_module([
            {"name": "f", "params": [], "results": [],
             "body": ["global.get"]}]))

    def test_stack_and_type_errors(self):
        # underflow
        self.assert_refused(lambda: wasm_encode.encode_module([
            {"name": "f", "params": ["i32"], "results": ["i32"],
             "body": [("local.get", 0), "i32.add"]}]))
        # i32/i64 mismatch
        self.assert_refused(lambda: wasm_encode.encode_module([
            {"name": "f", "params": ["i32", "i64"], "results": ["i32"],
             "body": [("local.get", 0), ("local.get", 1), "i32.add"]}]))
        # leaves wrong count
        self.assert_refused(lambda: wasm_encode.encode_module([
            {"name": "f", "params": [], "results": ["i32"],
             "body": []}]))
        # local out of range
        self.assert_refused(lambda: wasm_encode.encode_module([
            {"name": "f", "params": [], "results": ["i32"],
             "body": [("local.get", 3)]}]))

    def test_unbalanced_control(self):
        self.assert_refused(lambda: wasm_encode.encode_module([
            {"name": "f", "params": [], "results": [],
             "body": [("block", None)]}]))
        self.assert_refused(lambda: wasm_encode.encode_module([
            {"name": "f", "params": [], "results": [],
             "body": ["end"]}]))
        self.assert_refused(lambda: wasm_encode.encode_module([
            {"name": "f", "params": ["i32"], "results": ["i32"],
             "body": [("local.get", 0), ("if", "i32"),
                      ("i32.const", 1), "end"]}]))  # no else

    def test_wat_subset_refusals(self):
        for bad in ("",
                    "(module (global i32 (i32.const 0)))",
                    "(module (table 1 funcref))",
                    "(module (func (param i32) (result i32) "
                    "local.get 0))",  # no export
                    '(module (func (export "f") (result v128) '
                    "v128.const 0))",
                    '(module (func (export "f") (result i32) '
                    "local.get $nope))",
                    "(module (func (export \"f\") (result i32) "
                    "(i32.add (i32.const 1) (i32.const 2))))",
                    "(module (func (export \"f\") (result i32) "
                    "i32.const 1)"):
            self.assert_refused(
                lambda bad=bad: wasm_encode.encode_wat_subset(bad))


@unittest.skipUnless(shutil.which("gcc"), "no gcc")
class TestCRuntime(unittest.TestCase):
    def compile_and_run_probe(self, graph):
        with tempfile.TemporaryDirectory() as tmp:
            result = c_runtime.write_c_runtime(graph, tmp)
            self.assertIn(os.path.join("c", "whole_runtime.c"),
                          result["files"])
            exe = os.path.join(tmp, "probe")
            subprocess.run(
                ["gcc", "-std=c11", "-Wall", "-Wextra", "-Werror",
                 "-I", os.path.join(tmp, "c"),
                 os.path.join(tmp, "c", "whole_runtime.c"),
                 os.path.join(tmp, "c", "whole_runtime_probe.c"),
                 "-o", exe],
                check=True, capture_output=True, text=True)
            proc = subprocess.run([exe], check=True,
                                  capture_output=True, text=True)
            return proc.stdout

    def test_probe_passes_with_tinyos_table(self):
        out = self.compile_and_run_probe(load_tinyos())
        for needle in ("PASS capability denial",
                       "PASS scheduler order 1 high-a",
                       "PASS scheduler order 2 high-b fifo",
                       "PASS scheduler order 3 low",
                       "PASS store put", "PASS store get",
                       "PASS store traversal refused", "PASS all"):
            self.assertIn(needle, out)
        self.assertNotIn("FAIL", out)

    def test_probe_passes_without_graph(self):
        out = self.compile_and_run_probe(None)
        self.assertIn("PASS all", out)

    def test_graph_table_baked_in(self):
        source = c_runtime.emit_c_runtime_source(load_tinyos())
        self.assertIn('"SerialDriver", "driver"', source)
        self.assertIn("bounds: device:serial0; io:0x3F8-0x3FF", source)
        header = c_runtime.emit_c_runtime_header(load_tinyos())
        self.assertIn("WHOLE_RT_CAP_SCHEDULING", header)
        self.assertIn("not a kernel", header)

    def test_declared_component_capability_check_runs(self):
        # The baked-in table must actually deny: SerialDriver holds
        # io|device, so requiring network must be refused at runtime.
        with tempfile.TemporaryDirectory() as tmp:
            c_runtime.write_c_runtime(load_tinyos(), tmp)
            main = os.path.join(tmp, "main.c")
            with open(main, "w", encoding="utf-8") as f:
                f.write(
                    '#include "whole_runtime.h"\n#include <stdio.h>\n'
                    "int main(void) {\n"
                    "    static whole_rt_t rt;\n"
                    "    whole_rt_init(&rt);\n"
                    '    printf("%zu %d %d\\n",\n'
                    "        whole_rt_component_count(&rt),\n"
                    '        whole_rt_check_capability(&rt, '
                    '"SerialDriver", WHOLE_RT_CAP_IO),\n'
                    '        whole_rt_check_capability(&rt, '
                    '"SerialDriver", WHOLE_RT_CAP_NETWORK));\n'
                    "    return 0;\n}\n")
            exe = os.path.join(tmp, "check")
            subprocess.run(
                ["gcc", "-std=c11", "-Wall", "-Wextra", "-Werror",
                 "-I", os.path.join(tmp, "c"), main,
                 os.path.join(tmp, "c", "whole_runtime.c"), "-o", exe],
                check=True, capture_output=True, text=True)
            out = subprocess.run([exe], check=True, capture_output=True,
                                 text=True).stdout.split()
            # 8 components, io allowed (0), network denied (1)
            self.assertEqual(out, ["8", "0", "1"])


class TestRustSkeleton(unittest.TestCase):
    def test_shape_is_sane(self):
        rust = c_runtime.emit_rust_runtime(load_tinyos())
        self.assertEqual(c_runtime.validate_rust_skeleton(rust), [])
        for needle in ("#![no_std]", "pub struct Scheduler",
                       "pub struct Store", '"SerialDriver"',
                       "structurally checked only", "not a kernel"):
            self.assertIn(needle, rust)
        self.assertNotIn("std::", rust)

    def test_validator_catches_breakage(self):
        rust = c_runtime.emit_rust_runtime(load_tinyos())
        self.assertTrue(c_runtime.validate_rust_skeleton(
            rust + "\npub fn broken( {\n"))
        self.assertTrue(c_runtime.validate_rust_skeleton(
            rust.replace("#![no_std]", "use std::vec::Vec;")))
        self.assertTrue(c_runtime.validate_rust_skeleton(""))

    @unittest.skipUnless(shutil.which("rustc"),
                         "rustc absent: structural check only")
    def test_rust_compiles_where_rustc_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "runtime.rs")
            with open(path, "w", encoding="utf-8") as f:
                f.write(c_runtime.emit_rust_runtime(load_tinyos()))
            subprocess.run(
                ["rustc", "--edition=2021", "--crate-type", "lib",
                 path, "-o", os.path.join(tmp, "libwhole_rt.rlib")],
                check=True, capture_output=True, text=True)


class TestBootImage(unittest.TestCase):
    def test_header_invariant(self):
        header = bootimage.multiboot_header()
        self.assertEqual(len(header), 12)
        magic, flags, checksum = struct.unpack("<III", header)
        self.assertEqual(magic, 0x1BADB002)
        self.assertEqual((magic + flags + checksum) & 0xFFFFFFFF, 0)
        self.assertEqual(bootimage.validate_multiboot_header(header), [])

    def test_bad_flags_and_bad_header_refused(self):
        with self.assertRaises(bootimage.BootImageError):
            bootimage.multiboot_header(0x10000)  # a.out kludge bit
        self.assertTrue(bootimage.validate_multiboot_header(b"\x00" * 12))
        self.assertTrue(bootimage.validate_multiboot_header(b"short"))
        corrupted = bytearray(bootimage.multiboot_header())
        corrupted[8] ^= 0xFF
        self.assertTrue(bootimage.validate_multiboot_header(
            bytes(corrupted)))

    def test_artifact_is_labelled_not_bootable_everywhere(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = bootimage.write_bootimage(load_tinyos(), tmp)
            self.assertIs(result["bootable"], False)
            with open(os.path.join(tmp, "boot",
                                   "multiboot_header.bin"), "rb") as f:
                binary = f.read()
            self.assertEqual(
                bootimage.validate_multiboot_header(binary), [])
            self.assertIn(b"NOT-A-BOOTABLE-KERNEL", binary)
            with open(os.path.join(tmp, "boot", "linker.ld"),
                      encoding="utf-8") as f:
                linker = f.read()
            self.assertIn("ENTRY(_start)", linker)
            self.assertIn("NOT A BOOTABLE KERNEL", linker)
            self.assertIn(".multiboot", linker)
            with open(os.path.join(tmp, "boot", "README-BOOTIMAGE.md"),
                      encoding="utf-8") as f:
                readme = f.read()
            self.assertIn("NOT A BOOTABLE KERNEL", readme)
            self.assertIn("TinyOS", readme)
            with open(os.path.join(tmp, "boot", "manifest.json"),
                      encoding="utf-8") as f:
                manifest = json.load(f)
            self.assertIs(manifest["bootable"], False)
            entry = manifest["files"][os.path.join(
                "boot", "multiboot_header.bin")]
            self.assertEqual(entry["sha256"],
                             hashlib.sha256(binary).hexdigest())
            self.assertEqual(entry["bytes"], len(binary))


class TestDriverSandbox(unittest.TestCase):
    def setUp(self):
        self.sandbox = driver_sandbox.DriverSandbox.from_graph(
            load_tinyos(), "SerialDriver")

    def test_declared_bounds_from_graph(self):
        self.assertEqual(self.sandbox.capabilities, {"device", "io"})
        self.assertEqual(self.sandbox.bounds["io"], ["0x3F8-0x3FF"])

    def test_io_inside_and_outside_bound(self):
        self.assertTrue(self.sandbox.io_write(0x3F8, 65)["allowed"])
        self.assertTrue(self.sandbox.io_read(0x3FF)["allowed"])
        denied = self.sandbox.io_write(0x400, 65)
        self.assertFalse(denied["allowed"])
        self.assertIn("outside declared io bound", denied["reason"])
        self.assertFalse(self.sandbox.io_read(0x3F7)["allowed"])
        self.assertFalse(self.sandbox.io_write(0x3F8, 256)["allowed"])

    def test_undeclared_capability_and_device_denied(self):
        denied = self.sandbox.memory_read(0, 16)
        self.assertFalse(denied["allowed"])
        self.assertIn("not declared", denied["reason"])
        self.assertTrue(self.sandbox.device_open("serial0")["allowed"])
        self.assertFalse(self.sandbox.device_open("serial1")["allowed"])
        self.assertFalse(self.sandbox.fs_open("/etc/passwd")["allowed"])

    def test_audit_log_records_everything(self):
        outcome = driver_sandbox.simulate_calls(self.sandbox, [
            ("io_write", {"port": 0x3F8, "value": 65}),
            ("io_write", {"port": 0x999, "value": 65}),
            ("device_open", {"device": "serial0"}),
            ("teleport", {}),
        ])
        self.assertEqual(outcome["summary"],
                         {"driver": "SerialDriver", "calls": 4,
                          "allowed": 2, "denied": 2})
        self.assertEqual([e["seq"] for e in outcome["audit"]],
                         [1, 2, 3, 4])
        self.assertEqual([r["status"] for r in outcome["results"]],
                         [0, 1, 0, 1])

    def test_memory_and_filesystem_bounds(self):
        sandbox = driver_sandbox.DriverSandbox(
            "FsDriver", ["memory", "filesystem"],
            {"memory": ["64KiB"], "filesystem": ["/tinyos/data"]})
        self.assertTrue(sandbox.memory_write(0, 65536)["allowed"])
        self.assertFalse(sandbox.memory_write(65530, 16)["allowed"])
        self.assertFalse(sandbox.memory_read(-1, 4)["allowed"])
        self.assertTrue(
            sandbox.fs_open("/tinyos/data/file.txt")["allowed"])
        self.assertFalse(sandbox.fs_open("/tinyos/secret")["allowed"])
        self.assertFalse(
            sandbox.fs_open("/tinyos/data/../secret")["allowed"])
        self.assertFalse(sandbox.fs_open("/tinyos/database")["allowed"])

    def test_unbounded_capability_is_refused(self):
        sandbox = driver_sandbox.DriverSandbox("Wild", ["io"], {})
        denied = sandbox.io_read(0x3F8)
        self.assertFalse(denied["allowed"])
        self.assertIn("no declared bound", denied["reason"])

    def test_malformed_declaration_is_structured(self):
        with self.assertRaises(driver_sandbox.DriverSandboxError):
            driver_sandbox.DriverSandbox("X", ["telepathy"], {})
        with self.assertRaises(driver_sandbox.DriverSandboxError):
            driver_sandbox.DriverSandbox.from_graph(
                load_tinyos(), "NoSuchDriver")

    def test_size_and_range_parsing(self):
        self.assertEqual(driver_sandbox.parse_size("256MiB"),
                         256 * 1024 * 1024)
        self.assertEqual(driver_sandbox.parse_size("64KiB"), 65536)
        self.assertIsNone(driver_sandbox.parse_size("64_tasks"))
        self.assertEqual(driver_sandbox.parse_range("0x3F8-0x3FF"),
                         (0x3F8, 0x3FF))
        self.assertIsNone(driver_sandbox.parse_range("serial0"))


class TestCliWiringSnippets(unittest.TestCase):
    def test_snippets_present_for_coordinator(self):
        self.assertIn("wasm-encode", wasm_encode.CLI_WIRING)
        self.assertIn("systems-runtime", c_runtime.CLI_WIRING)
        self.assertIn("systems-bootimage", bootimage.CLI_WIRING)
        self.assertIn("NOT a bootable kernel", bootimage.CLI_WIRING)
        self.assertIn("systems-sandbox", driver_sandbox.CLI_WIRING)


if __name__ == "__main__":
    unittest.main()
