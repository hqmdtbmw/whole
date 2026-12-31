"""v1.0.0-rc1 SYSTEMS edition: components, capabilities, ejectors.

The systems slice deliberately adds no parser kinds: components are
`logic` nodes with `system_role:`, validated by whole.systems SYS0xx
diagnostics and ejected to C / Rust / WAT / FFI skeletons. These tests
pin that contract, the tinyos proof graph (0 checker errors, green
simulation, 0 SYS diagnostics), and each SYS rule.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole import systems
from whole.checker import check, errors
from whole.parser import KINDS, parse
from whole.simulator import simulate

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def load_tinyos():
    with open(os.path.join(ROOT, "examples", "tinyos.whole"),
              encoding="utf-8") as f:
        return parse(f.read())


BASE = """
product Mini {
  outcome: "A tiny system shape."
  targets: [systems, wasm]
}
actor Operator
entity Task {
  fields: [name: Text, status: Status]
  lifecycle: [created, running, exited]
  invariant: "a running task holds one processor slot"
  privacy: "operator only"
}
operation SpawnTask {
  actor: Operator
  input: [name: Text]
  effect: "create Task with status running"
  failure: "OutOfMemory: refuse, never overcommit"
  offline: "local only"
  capabilities: [scheduling]
  component: SchedulerService
}
logic SchedulerService {
  system_role: service
  input: [name: Text]
  output: [next_task: Text]
  capabilities: [scheduling]
  operations: [SpawnTask]
}
"""


def codes(source, severity=None):
    diags = systems.validate_systems(parse(source))
    return [d["code"] for d in diags
            if severity is None or d["severity"] == severity]


class TestNoParserChange(unittest.TestCase):
    def test_no_new_kinds(self):
        # The systems edition must not disturb the frozen construct
        # list / checker / quality mutations.
        for kind in ("service", "daemon", "driver", "kernel_module",
                     "ffi"):
            self.assertNotIn(kind, KINDS)

    def test_plain_logic_is_not_a_component(self):
        graph = parse(BASE + """
logic PlainRule {
  input: [x]
  output: [y]
  rule: "a declarative rule, not a component"
}
""")
        self.assertEqual([c["name"] for c in systems.components(graph)],
                         ["SchedulerService"])


class TestTinyOSProof(unittest.TestCase):
    def test_checks_zero_errors_zero_warnings(self):
        self.assertEqual(check(load_tinyos()), [])

    def test_simulates_green(self):
        results = simulate(load_tinyos())
        failed = [r for r in results if not r["passed"]]
        self.assertEqual(failed, [])
        self.assertGreaterEqual(len(results), 35)

    def test_systems_validation_clean(self):
        self.assertEqual(systems.validate_systems(load_tinyos()), [])

    def test_component_roles_and_capabilities(self):
        comps = {c["name"]: c for c in systems.components(load_tinyos())}
        self.assertEqual(
            {name: c["role"] for name, c in comps.items()},
            {"SchedulerService": "service",
             "FilesystemService": "service",
             "PermissionService": "service",
             "LogDaemon": "daemon",
             "SerialDriver": "driver",
             "TimerKernelModule": "kernel_module",
             "ClockFfi": "ffi",
             "SerialFfi": "ffi"})
        self.assertEqual(comps["SerialDriver"]["bounds"]["io"],
                         ["0x3F8-0x3FF"])
        self.assertEqual(comps["LogDaemon"]["restart_policy"],
                         "on_failure")
        self.assertTrue(comps["TimerKernelModule"]["safety_contract"])


class TestSysDiagnostics(unittest.TestCase):
    def test_base_graph_is_clean(self):
        self.assertEqual(codes(BASE), [])
        self.assertEqual(errors(check(parse(BASE))), [])

    def test_sys001_target_without_components(self):
        src = BASE.replace("system_role: service", "rule: \"x\"")
        self.assertIn("SYS001", codes(src, "error"))

    def test_sys001_components_without_target_warns(self):
        src = BASE.replace("targets: [systems, wasm]", "targets: [web]")
        diags = systems.validate_systems(parse(src))
        self.assertIn(("SYS001", "warning"),
                      [(d["code"], d["severity"]) for d in diags])

    def test_sys002_unknown_role(self):
        src = BASE.replace("system_role: service", "system_role: wizard")
        self.assertIn("SYS002", codes(src, "error"))

    def test_sys003_unknown_capability(self):
        src = BASE.replace("capabilities: [scheduling]\n  operations",
                           "capabilities: [scheduling, telepathy]\n"
                           "  operations")
        self.assertIn("SYS003", codes(src, "error"))

    def test_sys004_driver_without_bounds(self):
        src = BASE + """
logic SerialDriver {
  system_role: driver
  input: [port: Integer]
  output: [written: Integer]
  capabilities: [device, io]
  operations: [SpawnTask]
}
"""
        self.assertEqual(codes(src, "error").count("SYS004"), 2)

    def test_sys004_driver_with_bounds_is_clean(self):
        src = BASE + """
logic SerialDriver {
  system_role: driver
  input: [port: Integer]
  output: [written: Integer]
  capabilities: [device, io]
  bounds: [io:0x3F8-0x3FF, device:serial0]
  operations: [SpawnTask]
}
"""
        self.assertNotIn("SYS004", codes(src))

    def test_sys005_kernel_module_without_safety_contract(self):
        src = BASE + """
logic TimerModule {
  system_role: kernel_module
  input: [tick_ms: Integer]
  output: [ticks: Integer]
  capabilities: [time]
  operations: [SpawnTask]
  privilege: kernel
}
"""
        self.assertIn("SYS005", codes(src, "error"))

    def test_sys006_daemon_without_restart_policy_warns(self):
        src = BASE + """
logic LogDaemon {
  system_role: daemon
  input: [message: Text]
  output: [logged: Boolean]
  capabilities: [time]
  operations: [SpawnTask]
}
"""
        diags = systems.validate_systems(parse(src))
        self.assertIn(("SYS006", "warning"),
                      [(d["code"], d["severity"]) for d in diags])

    def test_sys006_bad_restart_policy_is_error(self):
        src = BASE + """
logic LogDaemon {
  system_role: daemon
  input: [message: Text]
  output: [logged: Boolean]
  capabilities: [time]
  operations: [SpawnTask]
  restart_policy: sometimes
}
"""
        self.assertIn("SYS006", codes(src, "error"))

    def test_sys007_unbounded_privileged_capability_warns(self):
        src = BASE.replace("capabilities: [scheduling]\n  operations",
                           "capabilities: [scheduling, memory]\n"
                           "  operations")
        self.assertIn("SYS007", codes(src, "warning"))

    def test_sys008_operation_component_undeclared(self):
        src = BASE.replace("component: SchedulerService",
                           "component: GhostService")
        self.assertIn("SYS008", codes(src, "error"))

    def test_sys008_operation_needs_capability_component_lacks(self):
        src = BASE.replace(
            "capabilities: [scheduling]\n  component: SchedulerService",
            "capabilities: [scheduling, network]\n"
            "  component: SchedulerService")
        self.assertIn("SYS008", codes(src, "error"))

    def test_sys009_undeclared_operation_and_dependency(self):
        src = BASE.replace("operations: [SpawnTask]",
                           "operations: [SpawnTask, GhostOp]\n"
                           "  depends_on: [GhostComponent]")
        self.assertEqual(codes(src, "error").count("SYS009"), 2)

    def test_sys009_depends_on_cycle(self):
        src = BASE.replace("operations: [SpawnTask]",
                           "operations: [SpawnTask]\n"
                           "  depends_on: [OtherService]") + """
logic OtherService {
  system_role: service
  input: [name: Text]
  output: [next_task: Text]
  capabilities: [scheduling]
  operations: [SpawnTask]
  depends_on: [SchedulerService]
}
"""
        self.assertIn("SYS009", codes(src, "error"))

    def test_sys010_ffi_missing_contract(self):
        src = BASE + """
logic ClockFfi {
  system_role: ffi
  input: [clock_id: Integer]
  output: [now_ns: Integer]
  capabilities: [time]
  symbol: whole_clock_now
}
"""
        self.assertIn("SYS010", codes(src, "error"))

    def test_sys011_ffi_bad_ownership_and_nullability(self):
        src = BASE + """
logic ClockFfi {
  system_role: ffi
  input: [clock_id: Integer]
  output: [now_ns: Integer]
  capabilities: [time]
  symbol: whole_clock_now
  ownership: whoever
  nullability: maybe
  unsafe_boundary: "caller passes a valid clock_id"
  safety_contract: "pure and thread-safe"
}
"""
        self.assertEqual(codes(src, "error").count("SYS011"), 2)

    def test_sys012_malformed_and_undeclared_bounds(self):
        src = BASE.replace(
            "capabilities: [scheduling]\n  operations",
            "capabilities: [scheduling]\n"
            "  bounds: [memory, network:10Mbps]\n  operations")
        self.assertEqual(codes(src, "error").count("SYS012"), 2)

    def test_sys013_dead_component_warns(self):
        src = BASE + """
logic IdleService {
  system_role: service
  input: [name: Text]
  output: [next_task: Text]
  capabilities: [time]
}
"""
        self.assertIn("SYS013", codes(src, "warning"))

    def test_capability_aliases_normalise(self):
        self.assertEqual(systems.normalize_capability("fs"), "filesystem")
        self.assertEqual(systems.normalize_capability("net"), "network")
        self.assertIsNone(systems.normalize_capability("telepathy"))


class TestEjectors(unittest.TestCase):
    def setUp(self):
        self.graph = load_tinyos()

    def test_c_skeleton_shape(self):
        header = systems.emit_c_header(self.graph)
        source = systems.emit_c_source(self.graph)
        for needle in ("WHOLE_CAP_SCHEDULING", "whole_capability_check",
                       "whole_scheduler_service_init",
                       "whole_serial_driver_start",
                       "whole_op_spawn_task", "whole_op_grant_permission",
                       "bound io: 0x3F8-0x3FF", "restart policy: on_failure"):
            self.assertIn(needle, header)
        self.assertIn("WHOLE_ERR_CAPABILITY", source)
        self.assertIn("TODO(owner)", source)
        self.assertIn("not a kernel", header)

    @unittest.skipUnless(shutil.which("cc"), "no C compiler")
    def test_c_skeleton_compiles_and_checks_capabilities(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = systems.eject_systems(self.graph, tmp)
            self.assertEqual(result["warnings"], [])
            main = os.path.join(tmp, "main.c")
            with open(main, "w", encoding="utf-8") as f:
                f.write(
                    '#include "whole_systems.h"\n'
                    "#include <stdio.h>\n"
                    "int main(void) {\n"
                    "    whole_status_t denied = whole_op_spawn_task(\n"
                    "        WHOLE_CAP_TIME, \"init\", 1, 4);\n"
                    "    whole_status_t allowed = whole_op_spawn_task(\n"
                    "        WHOLE_CAP_SCHEDULING | WHOLE_CAP_MEMORY |\n"
                    "        WHOLE_CAP_PROCESS, \"init\", 1, 4);\n"
                    "    printf(\"%d %d %u\\n\", denied, allowed,\n"
                    "        whole_component_capabilities(\n"
                    "            \"SerialDriver\"));\n"
                    "    return 0;\n}\n")
            exe = os.path.join(tmp, "probe")
            subprocess.run(
                ["cc", "-std=c11", "-Wall", "-Wextra", "-Werror",
                 "-I", os.path.join(tmp, "c"), main,
                 os.path.join(tmp, "c", "whole_systems.c"), "-o", exe],
                check=True, capture_output=True, text=True)
            out = subprocess.run([exe], check=True, capture_output=True,
                                 text=True).stdout.split()
            # denied=capability(1), allowed=not-implemented(2),
            # SerialDriver mask = io(2) | device(64) = 66
            self.assertEqual(out, ["1", "2", "66"])

    def test_rust_skeleton_shape(self):
        rust = systems.emit_rust(self.graph)
        for needle in ("#![no_std]", "pub struct CapabilitySet",
                       "pub trait Component", "impl Component for "
                       "SchedulerService", "pub fn op_spawn_task",
                       "WholeError::Capability", 'extern "C"',
                       "pub fn whole_clock_now", "# Safety",
                       "ownership: borrowed"):
            self.assertIn(needle, rust)
        self.assertIn("not a", rust)  # honest-limit banner

    @unittest.skipUnless(shutil.which("rustc"), "no rustc")
    def test_rust_skeleton_compiles_as_no_std_lib(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "lib.rs")
            with open(path, "w", encoding="utf-8") as f:
                f.write(systems.emit_rust(self.graph))
            subprocess.run(
                ["rustc", "--edition=2021", "--crate-type", "lib",
                 path, "-o", os.path.join(tmp, "libwhole.rlib")],
                check=True, capture_output=True, text=True)

    def test_wat_module_shape(self):
        wat = systems.emit_wat(self.graph)
        self.assertEqual(systems.validate_wat(wat), [])
        for needle in ('(module', '(memory (export "memory") 1)',
                       '(export "SpawnTask")', "(param $priority i64)",
                       "(param $name i32)", "(result i32)",
                       '(import "whole_ffi" "whole_clock_now"'):
            self.assertIn(needle, wat)
        # one exported func per operation
        self.assertEqual(wat.count('(export "'), 1 + 10)

    def test_wat_typed_output_becomes_result(self):
        src = BASE.replace(
            '  component: SchedulerService\n}',
            '  component: SchedulerService\n  output: [pid: Integer]\n}')
        wat = systems.emit_wat(parse(src))
        self.assertIn("(result i64)", wat)
        self.assertIn("i64.const 0", wat)
        self.assertEqual(systems.validate_wat(wat), [])

    def test_validate_wat_catches_imbalance(self):
        self.assertTrue(systems.validate_wat("(module (memory 1)"))
        self.assertTrue(systems.validate_wat("not a module"))

    def test_ffi_header_and_manifest(self):
        header = systems.emit_ffi_header(self.graph)
        for needle in ("int64_t whole_clock_now(int64_t clock_id);",
                       "int64_t whole_serial_write(int64_t port, "
                       "int64_t byte_value);",
                       "ownership: transferred", "nullability: non_null",
                       "unsafe boundary:"):
            self.assertIn(needle, header)
        manifest = systems.ffi_manifest(self.graph)
        self.assertEqual(manifest["product"], "TinyOS")
        self.assertEqual([d["symbol"] for d in manifest["ffi"]],
                         ["whole_clock_now", "whole_serial_write"])
        json.dumps(manifest)  # machine-readable, no node objects

    def test_eject_bundle_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = systems.eject_systems(self.graph, tmp)
            self.assertEqual(result["product"], "TinyOS")
            for rel in ("c/whole_systems.h", "c/whole_systems.c",
                        "c/whole_ffi.h", "rust/src/lib.rs",
                        "wasm/module.wat", "ffi/ffi.json",
                        "README-systems.md"):
                self.assertIn(rel, result["files"])
                self.assertTrue(os.path.isfile(os.path.join(tmp, rel)))
            with open(os.path.join(tmp, "ffi", "ffi.json"),
                      encoding="utf-8") as f:
                self.assertEqual(json.load(f)["product"], "TinyOS")

    def test_eject_refuses_on_sys_errors(self):
        src = BASE + """
logic SerialDriver {
  system_role: driver
  input: [port: Integer]
  output: [written: Integer]
  capabilities: [device]
  operations: [SpawnTask]
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(systems.SystemsError) as ctx:
                systems.eject_systems(parse(src),
                                      os.path.join(tmp, "out"))
            self.assertIn("SYS004",
                          [d["code"] for d in ctx.exception.diagnostics])
            self.assertFalse(os.path.exists(os.path.join(tmp, "out")))

    def test_cli_wiring_snippet_present(self):
        self.assertIn("systems-eject", systems.CLI_WIRING)
        self.assertIn("eject_systems", systems.CLI_WIRING)


if __name__ == "__main__":
    unittest.main()
