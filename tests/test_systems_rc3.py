"""v1.0.0-rc3 SYSTEMS depth (Lane 3): WASM floats/memory/imports,
operation lowering vs a Python evaluator, C runtime persistence
across process restarts, driver sandbox fault injection.

Environment honesty: node + gcc are exercised for real when present.
WASM results come from Node's WebAssembly.instantiate, never from
re-reading our own bytes. Lowered-operation expectations come from
evaluate_operation_spec (WASM semantics in Python) and, for the
subset where semantics coincide, whole.primitives.evaluate_expression.
"""
import json
import math
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole import c_runtime, driver_sandbox, primitives, wasm_encode
from whole.parser import parse

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def load_tinyos():
    with open(os.path.join(ROOT, "examples", "tinyos.whole"),
              encoding="utf-8") as f:
        return parse(f.read())


def i64(value):
    """JSON marker the Node helper revives to a BigInt."""
    return {"$i64": str(value)}


_NODE_SCRIPT = (
    "const fs=require('fs');"
    "const revive=v=>Array.isArray(v)?v.map(revive):"
    "(v&&typeof v==='object'&&'$i64'in v)?BigInt(v.$i64):v;"
    "const show=v=>typeof v==='bigint'?v.toString():"
    "(typeof v==='number'&&!Number.isFinite(v))?String(v):v;"
    "(async()=>{const {instance}=await WebAssembly.instantiate("
    "fs.readFileSync(process.argv[1]),"
    "{env:{host_double:x=>x*2,host_add:(a,b)=>a+b,"
    "host_scale:x=>x*1.5}});"
    "const calls=revive(JSON.parse(process.argv[2]));"
    "const out=calls.map(([name,args])=>{"
    "try{return show(instance.exports[name](...args));}"
    "catch(e){return 'trap:'+e.message;}});"
    "console.log(JSON.stringify({exports:"
    "Object.keys(instance.exports),results:out}));})()"
    ".catch(e=>{console.error(String(e));process.exit(1)});")


def run_wasm(blob, calls):
    """Instantiate in Node (env imports supplied), run calls.

    i64 results come back as strings, non-finite floats as
    "NaN"/"Infinity"/"-Infinity", traps as "trap:<message>".
    """
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "module.wasm")
        with open(path, "wb") as f:
            f.write(blob)
        proc = subprocess.run(
            ["node", "-e", _NODE_SCRIPT, path, json.dumps(calls)],
            check=True, capture_output=True, text=True)
        return json.loads(proc.stdout)


@unittest.skipUnless(shutil.which("node"), "no node")
class TestWasmFloatsMemoryImports(unittest.TestCase):
    def test_float_arithmetic_and_conversions_in_node(self):
        blob = wasm_encode.encode_module([
            {"name": "fadd32", "params": ["f32", "f32"],
             "results": ["f32"],
             "body": [("local.get", 0), ("local.get", 1), "f32.add"]},
            {"name": "fmul64", "params": ["f64", "f64"],
             "results": ["f64"],
             "body": [("local.get", 0), ("local.get", 1), "f64.mul"]},
            {"name": "flt", "params": ["f64", "f64"],
             "results": ["i32"],
             "body": [("local.get", 0), ("local.get", 1), "f64.lt"]},
            {"name": "fsqrt", "params": ["f64"], "results": ["f64"],
             "body": [("local.get", 0), "f64.sqrt"]},
            {"name": "trunc", "params": ["f64"], "results": ["i32"],
             "body": [("local.get", 0), "i32.trunc_f64_s"]},
            {"name": "convert", "params": ["i32"], "results": ["f64"],
             "body": [("local.get", 0), "f64.convert_i32_s"]},
            {"name": "demote_promote", "params": ["f64"],
             "results": ["f64"],
             "body": [("local.get", 0), "f32.demote_f64",
                      "f64.promote_f32"]},
            {"name": "reinterpret", "params": ["f32"],
             "results": ["i32"],
             "body": [("local.get", 0), "i32.reinterpret_f32"]},
            {"name": "fconst", "params": [], "results": ["f64"],
             "body": [("f64.const", -0.25)]},
        ])
        out = run_wasm(blob, [["fadd32", [1.5, 2.25]],
                              ["fmul64", [2.5, 4.0]],
                              ["flt", [1.0, 2.0]], ["flt", [2.0, 1.0]],
                              ["fsqrt", [81.0]], ["trunc", [-3.75]],
                              ["convert", [-7]],
                              ["demote_promote", [0.5]],
                              ["reinterpret", [1.0]],
                              ["fconst", []]])
        # 1.0f32 bit pattern is 0x3F800000 = 1065353216.
        self.assertEqual(out["results"],
                         [3.75, 10.0, 1, 0, 9.0, -3, -7.0, 0.5,
                          1065353216, -0.25])

    def test_linear_memory_load_store_grow_size_in_node(self):
        blob = wasm_encode.encode_module([
            {"name": "store_load32", "params": ["i32", "i32"],
             "results": ["i32"],
             "body": [("local.get", 0), ("local.get", 1), "i32.store",
                      ("local.get", 0), ("i32.load", 0)]},
            {"name": "store_load64", "params": ["i32", "i64"],
             "results": ["i64"],
             "body": [("local.get", 0), ("local.get", 1), "i64.store",
                      ("local.get", 0), "i64.load"]},
            {"name": "store_load_f64", "params": ["f64"],
             "results": ["f64"],
             "body": [("i32.const", 0), ("local.get", 0),
                      ("f64.store", {"offset": 16, "align": 3}),
                      ("i32.const", 0),
                      ("f64.load", (3, 16))]},
            {"name": "byte_roundtrip", "params": ["i32"],
             "results": ["i32"],
             "body": [("i32.const", 100), ("local.get", 0),
                      "i32.store8",
                      ("i32.const", 100), "i32.load8_u"]},
            {"name": "memsize", "params": [], "results": ["i32"],
             "body": ["memory.size"]},
            {"name": "grow", "params": ["i32"], "results": ["i32"],
             "body": [("local.get", 0), "memory.grow"]},
            {"name": "load_at", "params": ["i32"], "results": ["i32"],
             "body": [("local.get", 0), "i32.load"]},
        ], memory_pages=1, memory_max_pages=2)
        out = run_wasm(blob, [
            ["store_load32", [0, 12345]],
            ["store_load64", [8, i64(5000000000)]],
            ["store_load_f64", [3.25]],
            ["byte_roundtrip", [200]],
            ["memsize", []], ["grow", [1]], ["memsize", []],
            ["grow", [1]],          # beyond max: -1, size unchanged
            ["memsize", []],
            ["load_at", [131072]],  # out of bounds: trap, not garbage
        ])
        self.assertEqual(out["results"][:9],
                         [12345, "5000000000", 3.25, 200, 1, 1, 2,
                          -1, 2])
        self.assertTrue(out["results"][9].startswith("trap:"),
                        out["results"][9])
        self.assertIn("memory", out["exports"])

    def test_host_function_imports_in_node(self):
        blob = wasm_encode.encode_module(
            [{"name": "via_host", "params": ["i32"],
              "results": ["i32"],
              "body": [("local.get", 0), ("call", "host_double")]},
             {"name": "via_host_add", "params": ["i32", "i32"],
              "results": ["i32"],
              "body": [("local.get", 0), ("local.get", 1),
                       ("call", "add")]},
             {"name": "via_host_scale", "params": ["f64"],
              "results": ["f64"],
              "body": [("local.get", 0), ("call", "host_scale")]}],
            imports=[
                {"module": "env", "name": "host_double",
                 "params": ["i32"], "results": ["i32"]},
                {"module": "env", "name": "host_add", "alias": "add",
                 "params": ["i32", "i32"], "results": ["i32"]},
                {"module": "env", "name": "host_scale",
                 "params": ["f64"], "results": ["f64"]},
            ],
            exports=["via_host", "via_host_add", "via_host_scale",
                     "host_double"])
        out = run_wasm(blob, [["via_host", [21]],
                              ["via_host_add", [19, 23]],
                              ["via_host_scale", [4.0]],
                              ["host_double", [5]]])  # re-exported
        self.assertEqual(out["results"], [42, 42, 6.0, 10])

    def test_missing_import_fails_instantiation(self):
        blob = wasm_encode.encode_module(
            [{"name": "f", "params": [], "results": ["i32"],
              "body": [("i32.const", 1), ("call", "nope")]}],
            imports=[{"module": "env", "name": "nope",
                      "params": ["i32"], "results": ["i32"]}])
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "m.wasm")
            with open(path, "wb") as f:
                f.write(blob)
            proc = subprocess.run(
                ["node", "-e",
                 "const fs=require('fs');"
                 "WebAssembly.instantiate(fs.readFileSync("
                 "process.argv[1]),{}).then(()=>process.exit(0))"
                 ".catch(()=>process.exit(3));", path],
                capture_output=True, text=True)
            self.assertEqual(proc.returncode, 3)

    def test_wat_subset_rc3_in_node(self):
        blob = wasm_encode.encode_wat_subset("""
            (module
              (import "env" "host_double"
                (func $dbl (param i32) (result i32)))
              (memory (export "memory") 1 2)
              (func (export "f") (param $x f64) (result f64)
                i32.const 0
                local.get $x
                f64.store offset=8 align=8
                i32.const 0
                f64.load offset=8)
              (func (export "g") (param i32) (result i32)
                local.get 0
                call $dbl)
              (func (export "sz") (result i32) memory.size)
              (func (export "half") (result f32)
                f32.const 0.5))
        """)
        out = run_wasm(blob, [["f", [2.5]], ["g", [21]], ["sz", []],
                              ["half", []]])
        self.assertEqual(out["results"], [2.5, 42, 1, 0.5])
        self.assertIn("memory", out["exports"])


class TestWasmRc3Refusals(unittest.TestCase):
    def assert_refused(self, fn, code="WASM001"):
        with self.assertRaises(wasm_encode.WasmEncodeError) as ctx:
            fn()
        diag = ctx.exception.diagnostics[0]
        self.assertEqual(diag["code"], code)
        self.assertEqual(diag["severity"], "error")
        self.assertTrue(diag["repair"])

    def test_memory_instruction_without_memory(self):
        self.assert_refused(lambda: wasm_encode.encode_module([
            {"name": "f", "params": ["i32"], "results": ["i32"],
             "body": [("local.get", 0), "i32.load"]}]))
        self.assert_refused(lambda: wasm_encode.encode_module([
            {"name": "f", "params": [], "results": ["i32"],
             "body": ["memory.size"]}]))

    def test_bad_memarg_and_memory_bounds(self):
        self.assert_refused(lambda: wasm_encode.encode_module(
            [{"name": "f", "params": ["i32"], "results": ["i32"],
              "body": [("local.get", 0), ("i32.load", (3, 0))]}],
            memory_pages=1))  # align 8 > natural 4 for i32.load
        self.assert_refused(lambda: wasm_encode.encode_module(
            [{"name": "f", "params": [], "results": [],
              "body": []}], memory_pages=2, memory_max_pages=1))
        self.assert_refused(lambda: wasm_encode.encode_module(
            [{"name": "f", "params": [], "results": [],
              "body": []}], memory_max_pages=2))

    def test_import_refusals(self):
        fn = [{"name": "f", "params": [], "results": [], "body": []}]
        self.assert_refused(lambda: wasm_encode.encode_module(
            fn, imports=[{"module": "env", "name": "mem",
                          "kind": "memory", "params": [],
                          "results": []}]))
        self.assert_refused(lambda: wasm_encode.encode_module(
            fn, imports=[{"module": "env", "name": "f",
                          "params": [], "results": []}]))  # alias clash
        self.assert_refused(lambda: wasm_encode.encode_module(
            fn, imports=[{"module": "", "name": "x",
                          "params": [], "results": []}]))

    def test_still_out_of_subset(self):
        self.assert_refused(lambda: wasm_encode.encode_module([
            {"name": "f", "params": ["v128"], "results": [],
             "body": []}]))
        self.assert_refused(lambda: wasm_encode.encode_module([
            {"name": "f", "params": [], "results": ["i32", "i32"],
             "body": [("i32.const", 1), ("i32.const", 2)]}]))
        self.assert_refused(lambda: wasm_encode.encode_module([
            {"name": "f", "params": [], "results": [],
             "body": ["global.get"]}]))
        self.assert_refused(lambda: wasm_encode.encode_wat_subset(
            '(module (global $g i32 (i32.const 0)))'))
        self.assert_refused(lambda: wasm_encode.encode_wat_subset(
            '(module (memory 1) (memory 1))'))
        self.assert_refused(lambda: wasm_encode.encode_wat_subset(
            '(module (func (export "f") (result f64) '
            'f64.const nan:0x123))'))


SPECS = [
    {"name": "IntArith", "params": [("a", "i32"), ("b", "i32")],
     "result": "i32", "guard": "b != 0",
     "expr": "(a + b) * (a - b) / b + a % b"},
    {"name": "GuardShortCircuit", "params": [("a", "i32"),
                                             ("b", "i32")],
     "result": "i32", "guard": "b != 0 and a / b > 2",
     "guard_return": -99, "expr": "a / b"},
    {"name": "FloatMix", "params": [("amount", "i64"),
                                    ("rate", "f64")],
     "result": "f64", "guard": "amount > 0 and rate >= 0.0",
     "expr": "amount * rate + 1.5"},
    {"name": "F32Op", "params": [("x", "f32"), ("y", "f32")],
     "result": "f32", "guard": "x >= 0.0", "expr": "x * y + 0.5"},
    {"name": "CompareLogic",
     "params": [("a", "i32"), ("b", "i32"), ("c", "i32")],
     "result": "i32", "expr": "a < b and b <= c or a = c"},
    {"name": "InList", "params": [("a", "i32")], "result": "i32",
     "expr": "a in [1, 2, 3]"},
    {"name": "CapOp", "params": [("a", "i32")], "result": "i32",
     "guard": "a > 0", "expr": "a * 3", "capability_mask": 8},
]


@unittest.skipUnless(shutil.which("node"), "no node")
class TestOperationLowering(unittest.TestCase):
    def test_generated_cases_match_python_evaluator(self):
        rng = random.Random(20261231)
        cases = []  # (spec, args dict, caps, node args)
        for _ in range(40):
            a, b = rng.randint(-50, 50), rng.choice(
                [n for n in range(-9, 10) if n != 0])
            cases.append((SPECS[0], {"a": a, "b": b}, None, [a, b]))
            a, b = rng.randint(-20, 20), rng.randint(-5, 5)
            cases.append((SPECS[1], {"a": a, "b": b}, None, [a, b]))
            amount = rng.randint(-5, 1000)
            rate = rng.choice([0.0, 0.25, 1.5, 2.75, -1.0])
            cases.append((SPECS[2], {"amount": amount, "rate": rate},
                          None, [i64(amount), rate]))
            x = rng.choice([0.0, 0.5, 1.25, 2.5, -1.0])
            y = rng.choice([0.25, 2.0, 4.5])
            cases.append((SPECS[3], {"x": x, "y": y}, None, [x, y]))
            a, b, c = (rng.randint(0, 5) for _ in range(3))
            cases.append((SPECS[4], {"a": a, "b": b, "c": c},
                          None, [a, b, c]))
            a = rng.randint(0, 5)
            cases.append((SPECS[5], {"a": a}, None, [a]))
            a = rng.randint(-3, 20)
            caps = rng.choice([0, 8, 9, 7])
            cases.append((SPECS[6], {"a": a}, caps, [caps, a]))
        blob = wasm_encode.encode_lowered_operations(SPECS)
        out = run_wasm(blob, [[spec["name"], node_args]
                              for spec, _, _, node_args in cases])
        self.assertEqual(len(out["results"]), len(cases))
        for (spec, args, caps, _), result in zip(cases,
                                                 out["results"]):
            expected = wasm_encode.evaluate_operation_spec(
                spec, args, caps=caps)
            label = f"{spec['name']} {args} caps={caps}"
            if isinstance(expected, float) and math.isnan(expected):
                self.assertEqual(result, "NaN", label)
            elif spec["result"] == "i64":
                self.assertEqual(result, str(expected), label)
            else:
                self.assertEqual(result, expected, label)

    def test_primitives_cross_check_where_semantics_coincide(self):
        spec = {"name": "Poly", "params": [("a", "i32"),
                                           ("b", "i32")],
                "result": "i32", "guard": "a >= 0",
                "expr": "a * a + 2 * b - 3"}
        blob = wasm_encode.encode_lowered_operations([spec])
        rng = random.Random(7)
        cases = [(rng.randint(-5, 20), rng.randint(-10, 10))
                 for _ in range(25)]
        out = run_wasm(blob, [["Poly", [a, b]] for a, b in cases])
        for (a, b), result in zip(cases, out["results"]):
            if primitives.evaluate_expression("a >= 0",
                                              {"a": a, "b": b}):
                expected = primitives.evaluate_expression(
                    "a * a + 2 * b - 3", {"a": a, "b": b})
            else:
                expected = -1  # guard_return default
            self.assertEqual(result, expected, f"a={a} b={b}")

    def test_guard_trap_and_arithmetic_trap(self):
        specs = [
            {"name": "TrapOp", "params": [("a", "i32")],
             "result": "i32", "guard": "a > 0",
             "guard_failure": "trap", "expr": "a * 2"},
            {"name": "DivOp", "params": [("a", "i32"), ("b", "i32")],
             "result": "i32", "expr": "a / b"},
        ]
        blob = wasm_encode.encode_lowered_operations(specs)
        out = run_wasm(blob, [["TrapOp", [3]], ["TrapOp", [-1]],
                              ["DivOp", [7, 2]], ["DivOp", [7, 0]],
                              ["DivOp", [-2147483648, -1]]])
        self.assertEqual(out["results"][0], 6)
        self.assertTrue(out["results"][1].startswith("trap:"))
        self.assertEqual(out["results"][2], 3)  # truncating division
        self.assertTrue(out["results"][3].startswith("trap:"))
        self.assertTrue(out["results"][4].startswith("trap:"))
        with self.assertRaises(wasm_encode.OperationTrap) as ctx:
            wasm_encode.evaluate_operation_spec(specs[0], {"a": -1})
        self.assertEqual(ctx.exception.kind, "guard")
        with self.assertRaises(wasm_encode.OperationTrap):
            wasm_encode.evaluate_operation_spec(
                specs[1], {"a": 7, "b": 0})

    def test_graph_operation_bodies(self):
        graph = parse("""
product Demo {
  outcome: "demo"
  targets: [systems, wasm]
}
actor Operator
entity Thing {
  fields: [name: Text, status: Status]
  lifecycle: [created, done]
  invariant: "name never goes below zero"
  privacy: "operator only"
}
operation ChargeFee {
  actor: Operator
  input: [amount: Money, rate: Decimal]
  effect: "create Thing with status created"
  failure: "BadAmount: refuse"
  guard: "amount > 0"
  compute: "amount * rate"
  output: [charged: Decimal]
  capabilities: [filesystem]
}
operation ProseOnly {
  actor: Operator
  input: [name: Text]
  effect: "create Thing with status created"
  failure: "Nope: refuse"
}
""")
        # Whole-graph lowering refuses, naming the prose operation:
        # never a partial module.
        with self.assertRaises(wasm_encode.WasmEncodeError) as ctx:
            wasm_encode.encode_graph_operation_bodies(graph)
        diag = ctx.exception.diagnostics[0]
        self.assertEqual(diag["code"], "WASM002")
        self.assertIn("ProseOnly", diag["message"])
        # Named subset lowers: (caps, amount i64, rate f64) -> f64.
        # filesystem capability bit is 1 << 3 = 8.
        blob = wasm_encode.encode_graph_operation_bodies(
            graph, names=["ChargeFee"])
        out = run_wasm(blob, [["ChargeFee", [8, i64(200), 1.5]],
                              ["ChargeFee", [0, i64(200), 1.5]],
                              ["ChargeFee", [8, i64(-1), 1.5]]])
        self.assertEqual(out["results"][0], 300.0)
        self.assertEqual(out["results"][1], "NaN")  # capability
        self.assertEqual(out["results"][2], "NaN")  # guard
        # TinyOS operations declare no compute: all refused by name.
        with self.assertRaises(wasm_encode.WasmEncodeError) as ctx:
            wasm_encode.graph_operation_specs(load_tinyos())
        self.assertIn("SpawnTask", ctx.exception.diagnostics[0]
                      ["message"])


class TestLoweringRefusals(unittest.TestCase):
    def assert_lower_refused(self, spec):
        with self.assertRaises(wasm_encode.WasmEncodeError) as ctx:
            wasm_encode.lower_operation(spec)
        diag = ctx.exception.diagnostics[0]
        self.assertEqual(diag["code"], "WASM002")
        self.assertTrue(diag["repair"])

    def base(self, **overrides):
        spec = {"name": "Op", "params": [("a", "i32"),
                                         ("b", "f64")],
                "result": "i32", "expr": "a + 1"}
        spec.update(overrides)
        return spec

    def test_unsupported_constructs_are_diagnostics(self):
        self.assert_lower_refused(self.base(expr="a // 2"))
        self.assert_lower_refused(self.base(expr="b % 2.0",
                                            result="f64"))
        self.assert_lower_refused(self.base(expr="member.status"))
        self.assert_lower_refused(self.base(expr="unknown + 1"))
        self.assert_lower_refused(self.base(expr="'text'"))
        self.assert_lower_refused(self.base(expr="null"))
        self.assert_lower_refused(self.base(expr=None))
        self.assert_lower_refused(self.base(expr="b + 1.0"))  # narrow
        self.assert_lower_refused(self.base(
            params=[("a", "i64")], expr="a + 1"))  # i64 -> i32 narrow
        self.assert_lower_refused(self.base(guard="b"))  # not a guard
        self.assert_lower_refused(self.base(
            params=[("name", "Text")], expr="1"))
        self.assert_lower_refused(self.base(guard_failure="explode"))
        self.assert_lower_refused(self.base(capability_mask=-1))

    def test_evaluator_refuses_bad_arguments(self):
        spec = self.base()
        for args in ({"a": 1}, {"a": 1, "b": 2.0, "c": 3},
                     {"a": 1.5, "b": 2.0}, {"a": "x", "b": 2.0}):
            with self.assertRaises(wasm_encode.WasmEncodeError):
                wasm_encode.evaluate_operation_spec(spec, args)
        cap_spec = self.base(capability_mask=8)
        with self.assertRaises(wasm_encode.WasmEncodeError):
            wasm_encode.evaluate_operation_spec(
                cap_spec, {"a": 1, "b": 2.0})  # caps missing


@unittest.skipUnless(shutil.which("gcc"), "no gcc")
class TestCRuntimePersistence(unittest.TestCase):
    def compile_probes(self, tmp, graph=None):
        c_runtime.write_c_runtime(graph or load_tinyos(), tmp)
        exes = {}
        for name, source in (
                ("probe", "whole_runtime_probe.c"),
                ("persist", "whole_runtime_persistence_probe.c")):
            exe = os.path.join(tmp, name)
            subprocess.run(
                ["gcc", "-std=c11", "-Wall", "-Wextra", "-Werror",
                 "-I", os.path.join(tmp, "c"),
                 os.path.join(tmp, "c", "whole_runtime.c"),
                 os.path.join(tmp, "c", source), "-o", exe],
                check=True, capture_output=True, text=True)
            exes[name] = exe
        return exes

    def run_probe(self, exe, *args):
        proc = subprocess.run([exe, *args], capture_output=True,
                              text=True)
        return proc

    def test_save_then_load_across_processes(self):
        with tempfile.TemporaryDirectory() as tmp:
            exes = self.compile_probes(tmp)
            state = os.path.join(tmp, "state.txt")
            proc = self.run_probe(exes["persist"], "save", state)
            self.assertEqual(proc.returncode, 0, proc.stdout)
            self.assertIn("PASS saved", proc.stdout)
            self.assertTrue(os.path.exists(state))
            self.assertFalse(os.path.exists(state + ".tmp"))
            size = os.path.getsize(state)
            self.assertLess(size, 262144)  # WHOLE_RT_STATE_MAX_BYTES
            with open(state, encoding="utf-8") as f:
                text = f.read()
            self.assertTrue(text.startswith("WHOLE_RT_STATE 1\n"))
            self.assertIn("\nchecksum ", text)
            self.assertTrue(text.endswith("END\n"))
            proc = self.run_probe(exes["persist"], "load", state)
            self.assertEqual(proc.returncode, 0, proc.stdout)
            for needle in ("PASS load sentinel replaced",
                           "PASS load component restored",
                           "PASS load capability denial restored",
                           "PASS load order 1 high-a",
                           "PASS load order 2 high-b fifo",
                           "PASS load order 3 late sequence restored",
                           "PASS load store blob bytes",
                           "PASS restored"):
                self.assertIn(needle, proc.stdout)
            self.assertNotIn("FAIL", proc.stdout)

    def test_corrupt_state_refused_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            exes = self.compile_probes(tmp)
            state = os.path.join(tmp, "state.txt")
            self.run_probe(exes["persist"], "save", state)
            with open(state, "rb") as f:
                good = f.read()
            flipped = bytearray(good)
            flipped[len(flipped) // 2] ^= 0x01
            variants = {
                "flipped byte": bytes(flipped),
                "truncated": good[:len(good) // 2],
                "bad version": good.replace(b"WHOLE_RT_STATE 1",
                                            b"WHOLE_RT_STATE 2", 1),
                "trailing garbage": good + b"junk\n",
                "empty": b"",
                "oversized": b"x" * (262144 + 1),
                "count tamper": good.replace(b"tasks 3 3",
                                             b"tasks 99 3", 1),
                "checksum tamper": good.replace(
                    b"checksum ", b"checksum 00000000", 1)
                if b"checksum 00000000" not in good else
                good.replace(b"checksum ", b"checksum ffffffff", 1),
            }
            for label, blob in variants.items():
                path = os.path.join(tmp, "corrupt.txt")
                with open(path, "wb") as f:
                    f.write(blob)
                proc = self.run_probe(exes["persist"],
                                      "expect-corrupt", path)
                self.assertEqual(proc.returncode, 0,
                                 f"{label}: {proc.stdout}")
                self.assertIn("PASS corrupt refused", proc.stdout,
                              label)
                self.assertIn("PASS corrupt state unchanged queue",
                              proc.stdout, label)
                self.assertIn("PASS corrupt-refused", proc.stdout,
                              label)

    def test_missing_file_and_io_statuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            c_runtime.write_c_runtime(load_tinyos(), tmp)
            main = os.path.join(tmp, "main.c")
            with open(main, "w", encoding="utf-8") as f:
                f.write(
                    '#include "whole_runtime.h"\n#include <stdio.h>\n'
                    "int main(void) {\n"
                    "    static whole_rt_t rt;\n"
                    "    whole_rt_init(&rt);\n"
                    '    printf("%d %d %d\\n",\n'
                    '        whole_rt_load(&rt, "/nonexistent-dir-xyz/'
                    'state.txt"),\n'
                    '        whole_rt_save(&rt, "/nonexistent-dir-xyz/'
                    'state.txt"),\n'
                    "        whole_rt_load(&rt, NULL));\n"
                    "    return 0;\n}\n")
            exe = os.path.join(tmp, "statuses")
            subprocess.run(
                ["gcc", "-std=c11", "-Wall", "-Wextra", "-Werror",
                 "-I", os.path.join(tmp, "c"), main,
                 os.path.join(tmp, "c", "whole_runtime.c"), "-o", exe],
                check=True, capture_output=True, text=True)
            out = subprocess.run([exe], check=True,
                                 capture_output=True,
                                 text=True).stdout.split()
            # NOT_FOUND=3, IO=8, INVALID=2
            self.assertEqual(out, ["3", "8", "2"])

    def test_header_declares_persistence_bounds(self):
        header = c_runtime.emit_c_runtime_header(load_tinyos())
        for needle in ("WHOLE_RT_ERR_CORRUPT = 7",
                       "WHOLE_RT_ERR_IO = 8",
                       "WHOLE_RT_STATE_MAX_BYTES 262144",
                       "whole_rt_save", "whole_rt_load"):
            self.assertIn(needle, header)
        files = c_runtime.c_runtime_files(load_tinyos())
        self.assertIn(os.path.join(
            "c", "whole_runtime_persistence_probe.c"), files)


class TestDriverSandboxFaults(unittest.TestCase):
    def setUp(self):
        self.sandbox = driver_sandbox.DriverSandbox.from_graph(
            load_tinyos(), "SerialDriver")
        self.sandbox.io_write(0x3F8, 65)

    def assert_contained(self, result, kind):
        fault = result["fault"]
        self.assertEqual(fault["kind"], kind)
        self.assertTrue(fault["triggered"])
        self.assertTrue(fault["contained"])
        self.assertTrue(fault["state_unchanged"])
        self.assertEqual(fault["digest_before"],
                         fault["digest_after"])
        self.assertFalse(result["allowed"])
        return fault

    def test_timeout_contained(self):
        before = self.sandbox.state_snapshot()
        result = self.sandbox.call_with_fault(
            "io_write", "timeout", port=0x3F8, value=66)
        fault = self.assert_contained(result, "timeout")
        self.assertEqual(fault["deadline_ms"], 100)
        self.assertGreater(fault["elapsed_ms"], 100)
        self.assertEqual(self.sandbox.state_snapshot(), before)
        self.assertEqual(self.sandbox.state_snapshot()
                         ["registers"]["1016"], 65)
        self.assertIn("fault:timeout", result["reason"])
        # Within deadline: no fault, the call lands.
        result = self.sandbox.call_with_fault(
            "io_write", {"kind": "timeout", "deadline_ms": 100,
                         "elapsed_ms": 40},
            port=0x3F8, value=66)
        self.assertFalse(result["fault"]["triggered"])
        self.assertTrue(result["allowed"])
        self.assertEqual(self.sandbox.state_snapshot()
                         ["registers"]["1016"], 66)

    def test_oversized_buffer_contained(self):
        before = self.sandbox.state_digest()
        result = self.sandbox.call_with_fault(
            "io_write", {"kind": "oversized_buffer",
                         "buffer_size": 10 ** 6},
            port=0x3F8, value=66)
        fault = self.assert_contained(result, "oversized_buffer")
        self.assertEqual(fault["max_buffer_bytes"],
                         driver_sandbox.MAX_BUFFER_BYTES)
        self.assertEqual(self.sandbox.state_digest(), before)
        # The plain call path refuses oversized buffers too.
        denied = self.sandbox.call(
            "io_write", port=0x3F8, value=66,
            buffer_size=driver_sandbox.MAX_BUFFER_BYTES + 1)
        self.assertFalse(denied["allowed"])
        self.assertIn("oversized buffer", denied["reason"])
        self.assertEqual(self.sandbox.state_digest(), before)

    def test_capability_violation_mid_op_rolls_back(self):
        result = self.sandbox.call_with_fault(
            "io_write",
            {"kind": "capability_violation_mid_op",
             "capability": "network"},
            port=0x3F8, value=99)
        fault = self.assert_contained(
            result, "capability_violation_mid_op")
        self.assertEqual(fault["capability"], "network")
        self.assertEqual(fault["first_step_status"], 0)
        # Register restored to the pre-op value, not 99.
        self.assertEqual(self.sandbox.state_snapshot()
                         ["registers"]["1016"], 65)
        reasons = [e["reason"] for e in self.sandbox.audit_log()]
        self.assertTrue(any("capability_violation_mid_op" in r
                            for r in reasons))

    def test_repeated_failure_opens_circuit(self):
        result = self.sandbox.call_with_fault(
            "io_write", "repeated_failure", port=0x3F8, value=66)
        fault = self.assert_contained(result, "repeated_failure")
        self.assertEqual(fault["attempts"], 3)
        self.assertTrue(fault["circuit_open"])
        # Both dispatch and direct calls are refused while open.
        self.assertFalse(self.sandbox.call(
            "io_write", port=0x3F8, value=66)["allowed"])
        denied = self.sandbox.io_write(0x3F8, 66)
        self.assertFalse(denied["allowed"])
        self.assertIn("circuit breaker open", denied["reason"])
        self.assertEqual(self.sandbox.state_snapshot()
                         ["registers"]["1016"], 65)
        summary = self.sandbox.fault_summary()
        self.assertTrue(summary["circuit_open"])
        self.assertEqual(summary["uncontained"], 0)
        # Reset restores normal operation.
        self.sandbox.reset_circuit()
        self.assertTrue(self.sandbox.io_write(0x3F8, 66)["allowed"])

    def test_success_clears_consecutive_failures(self):
        sandbox = driver_sandbox.DriverSandbox(
            "SerialDriver", ["device", "io"],
            {"io": ["0x3F8-0x3FF"], "device": ["serial0"]},
            circuit_threshold=3)
        sandbox.call_with_fault("io_write", "timeout",
                                port=0x3F8, value=1)
        sandbox.call_with_fault("io_write", "timeout",
                                port=0x3F8, value=1)
        self.assertEqual(sandbox.fault_summary()
                         ["consecutive_failures"], 2)
        self.assertTrue(sandbox.io_write(0x3F8, 1)["allowed"])
        self.assertEqual(sandbox.fault_summary()
                         ["consecutive_failures"], 0)
        sandbox.call_with_fault("io_write", "timeout",
                                port=0x3F8, value=2)
        sandbox.call_with_fault("io_write", "timeout",
                                port=0x3F8, value=2)
        self.assertFalse(sandbox.fault_summary()["circuit_open"])
        self.assertTrue(sandbox.io_write(0x3F8, 2)["allowed"])

    def test_fault_report_and_malformed_specs(self):
        self.sandbox.call_with_fault("io_write", "timeout",
                                     port=0x3F8, value=66)
        self.sandbox.call_with_fault("io_write", "oversized_buffer",
                                     port=0x3F8, value=66)
        report = self.sandbox.fault_report()
        self.assertEqual([f["kind"] for f in report],
                         ["timeout", "oversized_buffer"])
        summary = self.sandbox.fault_summary()
        self.assertEqual(summary["triggered"], 2)
        self.assertEqual(summary["contained"], 2)
        self.assertEqual(summary["by_kind"],
                         {"timeout": 1, "oversized_buffer": 1})
        for bad in ("explode", {"kind": "timeout",
                                "deadline_ms": -1},
                    {"kind": "repeated_failure", "times": 0},
                    {"kind": "capability_violation_mid_op",
                     "capability": "telepathy"}, None):
            with self.assertRaises(
                    driver_sandbox.DriverSandboxError):
                self.sandbox.call_with_fault(
                    "io_write", bad, port=0x3F8, value=1)

    def test_state_snapshot_tracks_allowed_calls(self):
        sandbox = driver_sandbox.DriverSandbox(
            "FsDriver", ["memory", "filesystem", "device"],
            {"memory": ["64KiB"], "filesystem": ["/tinyos/data"],
             "device": ["serial0"]})
        sandbox.memory_write(0, 16)
        sandbox.fs_open("/tinyos/data/file.txt")
        sandbox.device_open("serial0")
        snapshot = sandbox.state_snapshot()
        self.assertEqual(snapshot["memory_regions"], [[0, 16]])
        self.assertEqual(snapshot["open_files"],
                         ["/tinyos/data/file.txt"])
        self.assertEqual(snapshot["open_devices"], ["serial0"])
        # Mid-op violation rolls back a memory region too.
        result = sandbox.call_with_fault(
            "memory_write",
            {"kind": "capability_violation_mid_op",
             "capability": "network"},
            address=32, size=16)
        self.assertTrue(result["fault"]["contained"])
        self.assertEqual(sandbox.state_snapshot()["memory_regions"],
                         [[0, 16]])


if __name__ == "__main__":
    unittest.main()
