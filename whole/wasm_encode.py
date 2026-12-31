"""Whole Systems rc3: a real WebAssembly binary encoder (stdlib only).

rc1 ejected WAT *text* and said assembling it needed ``wat2wasm``;
rc2 encoded a real binary for integer arithmetic and capability
gates. rc3 widens the subset, still deliberately small and honest:
it encodes an actual ``.wasm`` binary (magic/version, type, import,
function, optional memory, export and code sections, unsigned/signed
LEB128) from either

- a function-spec list (i32/i64/f32/f64 arithmetic and comparison,
  conversions, linear-memory load/store + ``memory.size``/``grow``,
  imported host functions, structured control flow),
- a WAT subset (flat instructions, ``(param ...)``/``(result ...)``/
  ``(local ...)``, ``(memory ...)``, ``(import ...)``,
  ``block``/``loop``/``if``/``else``/``end``),
- a Whole graph's operations (capability-checked dispatch returning
  status codes: 0 allowed, 1 capability refused, 3 unknown operation), or
- a lowered operation spec (:func:`lower_operation`): a defined
  arithmetic/guard subset of Whole operation expressions compiled to
  a real WASM function body, with :func:`evaluate_operation_spec` as
  the Python-side evaluator of the same semantics.

It is **not** a general WAT assembler: no globals, tables, imported
memory/globals, multi-value results, SIMD, threads or tail calls.
Anything outside the subset is refused with a structured
:class:`WasmEncodeError` (``.diagnostics`` in the usual Whole shape;
``WASM001`` encoding, ``WASM002`` lowering), never silently
mis-encoded. Validation here is a stack-type check for the supported
instructions; the authoritative validator is the host (Node's
``WebAssembly.instantiate`` in the test suite).
"""
import re
import struct

from . import systems as _systems

MAGIC = b"\x00asm"
VERSION = b"\x01\x00\x00\x00"

_VALUE_TYPES = {"i32": 0x7F, "i64": 0x7E, "f32": 0x7D, "f64": 0x7C}
# opcode, (pops in order, pushes); "T" = the instruction's own type.
_INSTRUCTIONS = {}
for _t in ("i32", "i64"):
    _base = 0x45 if _t == "i32" else 0x50
    for _i, _name in enumerate((
            "eqz", "eq", "ne", "lt_s", "lt_u", "gt_s", "gt_u",
            "le_s", "le_u", "ge_s", "ge_u")):
        pops = (_t,) if _name == "eqz" else (_t, _t)
        _INSTRUCTIONS[f"{_t}.{_name}"] = (_base + _i, pops, ("i32",))
    _base = 0x67 if _t == "i32" else 0x79
    for _i, _name in enumerate((
            "clz", "ctz", "popcnt", "add", "sub", "mul", "div_s",
            "div_u", "rem_s", "rem_u", "and", "or", "xor", "shl",
            "shr_s", "shr_u", "rotl", "rotr")):
        pops = (_t,) if _name in ("clz", "ctz", "popcnt") else (_t, _t)
        _INSTRUCTIONS[f"{_t}.{_name}"] = (_base + _i, pops, (_t,))
for _t, _cmp_base, _arith_base in (("f32", 0x5B, 0x8B),
                                   ("f64", 0x61, 0x99)):
    for _i, _name in enumerate(("eq", "ne", "lt", "gt", "le", "ge")):
        _INSTRUCTIONS[f"{_t}.{_name}"] = (
            _cmp_base + _i, (_t, _t), ("i32",))
    for _i, _name in enumerate((
            "abs", "neg", "ceil", "floor", "trunc", "nearest", "sqrt",
            "add", "sub", "mul", "div", "min", "max", "copysign")):
        pops = (_t,) if _i < 7 else (_t, _t)
        _INSTRUCTIONS[f"{_t}.{_name}"] = (_arith_base + _i, pops, (_t,))
_INSTRUCTIONS.update({
    "unreachable": (0x00, (), ()),
    "nop": (0x01, (), ()),
    "return": (0x0F, (), ()),
    "drop": (0x1A, ("any",), ()),
    "select": (0x1B, ("any", "any", "i32"), ("any",)),
    "i32.wrap_i64": (0xA7, ("i64",), ("i32",)),
    "i32.trunc_f32_s": (0xA8, ("f32",), ("i32",)),
    "i32.trunc_f32_u": (0xA9, ("f32",), ("i32",)),
    "i32.trunc_f64_s": (0xAA, ("f64",), ("i32",)),
    "i32.trunc_f64_u": (0xAB, ("f64",), ("i32",)),
    "i64.extend_i32_s": (0xAC, ("i32",), ("i64",)),
    "i64.extend_i32_u": (0xAD, ("i32",), ("i64",)),
    "i64.trunc_f32_s": (0xAE, ("f32",), ("i64",)),
    "i64.trunc_f32_u": (0xAF, ("f32",), ("i64",)),
    "i64.trunc_f64_s": (0xB0, ("f64",), ("i64",)),
    "i64.trunc_f64_u": (0xB1, ("f64",), ("i64",)),
    "f32.convert_i32_s": (0xB2, ("i32",), ("f32",)),
    "f32.convert_i32_u": (0xB3, ("i32",), ("f32",)),
    "f32.convert_i64_s": (0xB4, ("i64",), ("f32",)),
    "f32.convert_i64_u": (0xB5, ("i64",), ("f32",)),
    "f32.demote_f64": (0xB6, ("f64",), ("f32",)),
    "f64.convert_i32_s": (0xB7, ("i32",), ("f64",)),
    "f64.convert_i32_u": (0xB8, ("i32",), ("f64",)),
    "f64.convert_i64_s": (0xB9, ("i64",), ("f64",)),
    "f64.convert_i64_u": (0xBA, ("i64",), ("f64",)),
    "f64.promote_f32": (0xBB, ("f32",), ("f64",)),
    "i32.reinterpret_f32": (0xBC, ("f32",), ("i32",)),
    "i64.reinterpret_f64": (0xBD, ("f64",), ("i64",)),
    "f32.reinterpret_i32": (0xBE, ("i32",), ("f32",)),
    "f64.reinterpret_i64": (0xBF, ("i64",), ("f64",)),
    # Sign-extension ops (0xC0..) are deliberately out of subset.
})
# Linear-memory access: opcode, value type, natural alignment (log2
# bytes), is_store. The memarg argument is None (natural alignment,
# offset 0), an int offset, an (align_log2, offset) pair, or
# {"align": log2, "offset": n}. Alignment above natural is refused,
# matching host validation.
_MEMORY_INSTRUCTIONS = {}
for _op, _code, _t, _align, _store in (
        ("i32.load", 0x28, "i32", 2, False),
        ("i64.load", 0x29, "i64", 3, False),
        ("f32.load", 0x2A, "f32", 2, False),
        ("f64.load", 0x2B, "f64", 3, False),
        ("i32.load8_s", 0x2C, "i32", 0, False),
        ("i32.load8_u", 0x2D, "i32", 0, False),
        ("i32.load16_s", 0x2E, "i32", 1, False),
        ("i32.load16_u", 0x2F, "i32", 1, False),
        ("i64.load8_s", 0x30, "i64", 0, False),
        ("i64.load8_u", 0x31, "i64", 0, False),
        ("i64.load16_s", 0x32, "i64", 1, False),
        ("i64.load16_u", 0x33, "i64", 1, False),
        ("i64.load32_s", 0x34, "i64", 2, False),
        ("i64.load32_u", 0x35, "i64", 2, False),
        ("i32.store", 0x36, "i32", 2, True),
        ("i64.store", 0x37, "i64", 3, True),
        ("f32.store", 0x38, "f32", 2, True),
        ("f64.store", 0x39, "f64", 3, True),
        ("i32.store8", 0x3A, "i32", 0, True),
        ("i32.store16", 0x3B, "i32", 1, True),
        ("i64.store8", 0x3C, "i64", 0, True),
        ("i64.store16", 0x3D, "i64", 1, True),
        ("i64.store32", 0x3E, "i64", 2, True)):
    _MEMORY_INSTRUCTIONS[_op] = (_code, _t, _align, _store)
_BLOCK_OPS = {"block": 0x02, "loop": 0x03, "if": 0x04}
_EXPORT_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")


class WasmEncodeError(ValueError):
    """Structured refusal: ``.diagnostics`` mirrors checker shape."""

    def __init__(self, message, repair, code="WASM001", node=None):
        self.diagnostics = [{
            "code": code, "severity": "error", "node": node,
            "line": None, "message": message,
            "impact": ["no .wasm binary was produced"],
            "repair": repair,
        }]
        super().__init__(message)


def _fail(message, repair, code="WASM001", node=None):
    raise WasmEncodeError(message, repair, code=code, node=node)


# ---------------------------------------------------------------------------
# LEB128
# ---------------------------------------------------------------------------

def encode_u32(value):
    if not isinstance(value, int) or isinstance(value, bool) \
            or not 0 <= value <= 0xFFFFFFFF:
        _fail(f"unsigned LEB128 value out of range: {value!r}",
              "Pass an int in 0..4294967295.")
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def encode_sleb(value, bits):
    lo, hi = -(1 << (bits - 1)), (1 << (bits - 1)) - 1
    if not isinstance(value, int) or isinstance(value, bool) \
            or not lo <= value <= hi:
        _fail(f"signed LEB128 value out of {bits}-bit range: {value!r}",
              f"Pass an int in {lo}..{hi}.")
    out = bytearray()
    remaining = value
    while True:
        byte = remaining & 0x7F
        remaining >>= 7  # arithmetic shift keeps the sign
        sign_bit = byte & 0x40
        if (remaining == 0 and not sign_bit) or \
                (remaining == -1 and sign_bit):
            out.append(byte)
            return bytes(out)
        out.append(byte | 0x80)


def _vec(items):
    return encode_u32(len(items)) + b"".join(items)


def _name(text):
    raw = str(text).encode("utf-8")
    return encode_u32(len(raw)) + raw


def _section(section_id, payload):
    return bytes([section_id]) + encode_u32(len(payload)) + payload


# ---------------------------------------------------------------------------
# Function-spec validation + code emission
# ---------------------------------------------------------------------------

def _check_types(types, what, fn_name):
    types = list(types or [])
    for t in types:
        if t not in _VALUE_TYPES:
            _fail(f"function {fn_name}: unsupported {what} type {t!r}",
                  "This encoder supports i32, i64, f32 and f64; "
                  "vectors and references are out of subset.")
    return types


def _normalise_instruction(raw, fn_name):
    """Accept 'i32.add', ('local.get', 0), {'op': ..., 'arg': ...}."""
    if isinstance(raw, str):
        return raw.strip(), None
    if isinstance(raw, (list, tuple)) and 1 <= len(raw) <= 2:
        return str(raw[0]).strip(), (raw[1] if len(raw) == 2 else None)
    if isinstance(raw, dict) and "op" in raw:
        return str(raw["op"]).strip(), raw.get("arg")
    _fail(f"function {fn_name}: malformed instruction {raw!r}",
          "Use 'i32.add', ('local.get', 0) or {'op': ..., 'arg': ...}.")


def _encode_body(fn, fn_index_by_name, fn_types, has_memory=False):
    """Validate (stack types + control nesting) and encode one body."""
    name = fn["name"]
    params, results, locals_ = fn["params"], fn["results"], fn["locals"]
    local_types = params + locals_
    stack = []          # value types, or "unknown" after unreachable/br
    frames = [{"kind": "func", "height": 0, "result": None,
               "else_seen": True, "unreachable": False}]
    code = bytearray()

    def frame():
        return frames[-1]

    def push(t):
        stack.append(t)

    def pop(expect=None):
        if len(stack) <= frame()["height"]:
            if frame()["unreachable"]:
                return expect or "unknown"
            _fail(f"function {name}: stack underflow",
                  "An instruction pops more values than are on the "
                  "stack in this block.")
        actual = stack.pop()
        if expect and actual not in (expect, "unknown") \
                and expect != "any":
            _fail(f"function {name}: type mismatch, expected {expect} "
                  f"but stack holds {actual}",
                  "Match instruction operand types (i32 vs i64); use "
                  "i32.wrap_i64 / i64.extend_i32_s to convert.")
        return actual

    def close_frame(op):
        fr = frame()
        if fr["kind"] == "func":
            _fail(f"function {name}: '{op}' with no open block",
                  "Balance block/loop/if with end.")
        if fr["kind"] == "if" and fr["result"] and not fr["else_seen"]:
            _fail(f"function {name}: if with a result needs an else arm",
                  "Add else producing the same result type, or drop "
                  "the block result.")
        want = fr["height"] + (1 if fr["result"] else 0)
        if not fr["unreachable"] and len(stack) != want:
            _fail(f"function {name}: block leaves {len(stack) - fr['height']} "
                  f"value(s), expected {1 if fr['result'] else 0}",
                  "Leave exactly the block's declared result (or "
                  "nothing) on the stack at end.")
        if fr["result"] and not fr["unreachable"]:
            pop(fr["result"])
        elif fr["result"]:
            if len(stack) > fr["height"]:
                stack.pop()
        del stack[fr["height"]:]
        frames.pop()
        if fr["result"]:
            push(fr["result"])

    for raw in fn["body"]:
        op, arg = _normalise_instruction(raw, name)
        if op in _BLOCK_OPS:
            result = arg  # None or a value type
            if result is not None and result not in _VALUE_TYPES:
                _fail(f"function {name}: bad block result {result!r}",
                      "Block result must be None, 'i32', 'i64', "
                      "'f32' or 'f64'.")
            if op == "if":
                pop("i32")
            code.append(_BLOCK_OPS[op])
            code.append(_VALUE_TYPES[result] if result else 0x40)
            frames.append({"kind": op, "height": len(stack),
                           "result": result, "else_seen": False,
                           "unreachable": False})
        elif op == "else":
            fr = frame()
            if fr["kind"] != "if" or fr["else_seen"]:
                _fail(f"function {name}: else without a matching if",
                      "else belongs to the innermost open if, once.")
            want = fr["height"] + (1 if fr["result"] else 0)
            if not fr["unreachable"] and len(stack) != want:
                _fail(f"function {name}: then-arm leaves the wrong "
                      "number of values",
                      "Both arms must leave the block result (or "
                      "nothing).")
            if fr["result"] and not fr["unreachable"]:
                pop(fr["result"])
            del stack[fr["height"]:]
            fr["else_seen"] = True
            fr["unreachable"] = False
            code.append(0x05)
        elif op == "end":
            close_frame(op)
            code.append(0x0B)
        elif op in ("br", "br_if"):
            if not isinstance(arg, int) or isinstance(arg, bool) \
                    or not 0 <= arg < len(frames):
                _fail(f"function {name}: {op} depth {arg!r} out of range",
                      f"Depth must be 0..{len(frames) - 1} here.")
            if op == "br_if":
                pop("i32")
            target = frames[-1 - arg]
            if target["kind"] != "loop" and target["result"]:
                # Branching out of a result block carries its result.
                if len(stack) <= frame()["height"] \
                        and not frame()["unreachable"]:
                    _fail(f"function {name}: {op} to a result block "
                          "with nothing on the stack",
                          "Push the block result before branching.")
            code.append(0x0C if op == "br" else 0x0D)
            code += encode_u32(arg)
            if op == "br":
                frame()["unreachable"] = True
                del stack[frame()["height"]:]
        elif op == "local.get":
            if not isinstance(arg, int) or isinstance(arg, bool) \
                    or not 0 <= arg < len(local_types):
                _fail(f"function {name}: local.get {arg!r} out of range",
                      f"Locals are 0..{len(local_types) - 1} "
                      "(params first).")
            code.append(0x20)
            code += encode_u32(arg)
            push(local_types[arg])
        elif op in ("local.set", "local.tee"):
            if not isinstance(arg, int) or isinstance(arg, bool) \
                    or not 0 <= arg < len(local_types):
                _fail(f"function {name}: {op} {arg!r} out of range",
                      f"Locals are 0..{len(local_types) - 1}.")
            pop(local_types[arg])
            code.append(0x21 if op == "local.set" else 0x22)
            code += encode_u32(arg)
            if op == "local.tee":
                push(local_types[arg])
        elif op in ("i32.const", "i64.const"):
            bits = 32 if op.startswith("i32") else 64
            code.append(0x41 if bits == 32 else 0x42)
            code += encode_sleb(arg, bits)
            push("i32" if bits == 32 else "i64")
        elif op in ("f32.const", "f64.const"):
            if isinstance(arg, bool) \
                    or not isinstance(arg, (int, float)):
                _fail(f"function {name}: {op} needs a number, "
                      f"got {arg!r}",
                      f"Write ({op!r}, 1.5) with an int or float.")
            if op == "f32.const":
                code.append(0x43)
                code += struct.pack("<f", float(arg))
                push("f32")
            else:
                code.append(0x44)
                code += struct.pack("<d", float(arg))
                push("f64")
        elif op in _MEMORY_INSTRUCTIONS:
            opcode, value_type, natural, is_store = \
                _MEMORY_INSTRUCTIONS[op]
            if not has_memory:
                _fail(f"function {name}: {op} with no linear memory",
                      "Pass memory_pages=1 (or more) to "
                      "encode_module, or drop the memory access.")
            align, offset = natural, 0
            if isinstance(arg, dict):
                align = arg.get("align", natural)
                offset = arg.get("offset", 0)
            elif isinstance(arg, (list, tuple)):
                if len(arg) != 2:
                    _fail(f"function {name}: {op} memarg {arg!r}",
                          "Memarg is an offset int, an "
                          "(align_log2, offset) pair, or "
                          "{'align': log2, 'offset': n}.")
                align, offset = arg
            elif arg is not None:
                offset = arg
            if not isinstance(align, int) or isinstance(align, bool) \
                    or not 0 <= align <= natural:
                _fail(f"function {name}: {op} align {align!r} "
                      f"exceeds natural alignment 2^{natural}",
                      f"Align (log2 bytes) must be 0..{natural} "
                      f"for {op}; hosts reject larger.")
            if not isinstance(offset, int) \
                    or isinstance(offset, bool) \
                    or not 0 <= offset <= 0xFFFFFFFF:
                _fail(f"function {name}: {op} offset {offset!r}",
                      "Offset must be an int in 0..4294967295.")
            if is_store:
                pop(value_type)
                pop("i32")
            else:
                pop("i32")
            code.append(opcode)
            code += encode_u32(align)
            code += encode_u32(offset)
            if not is_store:
                push(value_type)
        elif op in ("memory.size", "memory.grow"):
            if arg is not None:
                _fail(f"function {name}: {op} takes no argument",
                      f"Write it as plain '{op}'.")
            if not has_memory:
                _fail(f"function {name}: {op} with no linear memory",
                      "Pass memory_pages=1 (or more) to "
                      "encode_module.")
            if op == "memory.grow":
                pop("i32")
            code.append(0x3F if op == "memory.size" else 0x40)
            code.append(0x00)  # reserved memory index byte
            push("i32")
        elif op == "call":
            target = arg if isinstance(arg, int) else \
                fn_index_by_name.get(arg)
            if target is None or not 0 <= target < len(fn_types):
                _fail(f"function {name}: call to unknown function {arg!r}",
                      "Call a function declared in this module, by "
                      "name or index.")
            callee_params, callee_results = fn_types[target]
            for t in reversed(callee_params):
                pop(t)
            code.append(0x10)
            code += encode_u32(target)
            for t in callee_results:
                push(t)
        elif op in _INSTRUCTIONS:
            if arg is not None:
                _fail(f"function {name}: {op} takes no argument",
                      f"Write it as plain '{op}'.")
            opcode, pops, pushes = _INSTRUCTIONS[op]
            popped = [pop(t) for t in reversed(pops)]
            code.append(opcode)
            if op == "unreachable":
                frame()["unreachable"] = True
                del stack[frame()["height"]:]
            elif op == "return":
                for t in reversed(results):
                    pop(t)
                frame()["unreachable"] = True
                del stack[frame()["height"]:]
            elif op == "select":
                # popped = [cond, b, a]; a and b must agree.
                a, b = popped[2], popped[1]
                if a != "unknown" and b != "unknown" and a != b:
                    _fail(f"function {name}: select arms disagree "
                          f"({a} vs {b})",
                          "Both select values must share a type.")
                push(a if a != "unknown" else b)
            else:
                for t in pushes:
                    push(t)
        else:
            _fail(f"function {name}: unsupported instruction {op!r}",
                  "Supported: i32/i64/f32/f64 arithmetic and "
                  "comparison, conversions, local.get/set/tee, "
                  "consts, linear-memory load/store, memory.size/"
                  "grow, block/loop/if/else/end, br/br_if, call, "
                  "drop, select, return, unreachable, nop. Globals, "
                  "tables, SIMD and sign-extension ops are out of "
                  "subset.")
    if len(frames) != 1:
        _fail(f"function {name}: {len(frames) - 1} block(s) never closed",
              "Add an end for every block/loop/if.")
    if not frame()["unreachable"]:
        if len(stack) != len(results):
            _fail(f"function {name}: leaves {len(stack)} value(s), "
                  f"declared results are {results}",
                  "Leave exactly the declared results on the stack.")
        for t in reversed(results):
            pop(t)
    code.append(0x0B)  # function end
    # Local declarations, run-length grouped.
    groups = []
    for t in locals_:
        if groups and groups[-1][1] == t:
            groups[-1][0] += 1
        else:
            groups.append([1, t])
    local_decl = _vec([encode_u32(n) + bytes([_VALUE_TYPES[t]])
                       for n, t in groups])
    body = local_decl + bytes(code)
    return encode_u32(len(body)) + body


def _normalise_imports(imports):
    """Import specs -> [{module, name, alias, params, results}].

    Each spec: {"module": "env", "name": "host_log", "params": [...],
    "results": [...], "alias": optional call name (defaults to name)}.
    Host functions only: imported memory/globals/tables are refused.
    """
    out = []
    for spec in imports or []:
        if not isinstance(spec, dict):
            _fail(f"malformed import spec {spec!r}",
                  "Each import needs module, name, params, results.")
        kind = spec.get("kind", "function")
        if kind != "function":
            _fail(f"unsupported import kind {kind!r}",
                  "Only host-function imports are in subset; "
                  "imported memory, globals and tables are refused.")
        module, name = spec.get("module"), spec.get("name")
        for what, value in (("module", module), ("name", name)):
            if not isinstance(value, str) or not value \
                    or len(value.encode("utf-8")) > 256:
                _fail(f"bad import {what} {value!r}",
                      f"Import {what} is a non-empty string of at "
                      "most 256 UTF-8 bytes.")
        alias = str(spec.get("alias") or name)
        if not _EXPORT_NAME.match(alias):
            _fail(f"bad import alias {alias!r}",
                  "Give the import an alias matching "
                  "[A-Za-z_][A-Za-z0-9_.-]* so bodies can call it.")
        results = _check_types(spec.get("results"), "result", alias)
        if len(results) > 1:
            _fail(f"import {alias}: {len(results)} results",
                  "Multi-value results are out of subset.")
        out.append({
            "module": module, "name": name, "alias": alias,
            "params": _check_types(spec.get("params"), "param", alias),
            "results": results,
        })
    return out


def encode_module(functions, memory_pages=None, exports=None,
                  imports=None, memory_max_pages=None,
                  export_memory=True):
    """Encode function specs to a real ``.wasm`` binary (bytes).

    Each function: ``{name, params, results, locals, body}`` where
    params/results/locals are ``"i32"``/``"i64"``/``"f32"``/``"f64"``
    lists and body is a list of instructions (see module docstring).
    ``imports`` declares host functions (see :func:`_normalise_imports`);
    they occupy the first function indices and bodies call them by
    alias, exactly like defined functions. Every defined function is
    exported under its name unless ``exports`` (a name list, which may
    also name import aliases to re-export them) narrows it.
    ``memory_pages`` adds a linear memory (exported as ``"memory"``
    unless ``export_memory`` is false); ``memory_max_pages`` caps
    ``memory.grow``. Memory instructions require a memory.
    """
    functions = list(functions or [])
    imps = _normalise_imports(imports)
    if not functions and not imps:
        _fail("no functions to encode",
              "Pass at least one function spec or host import.")
    fns, seen = [], set()
    for imp in imps:
        if imp["alias"] in seen:
            _fail(f"duplicate import alias {imp['alias']!r}",
                  "Import aliases (call names) must be unique.")
        seen.add(imp["alias"])
    for spec in functions:
        if not isinstance(spec, dict) or not spec.get("name"):
            _fail(f"malformed function spec {spec!r}",
                  "Each spec needs a name, params, results and body.")
        name = str(spec["name"])
        if not _EXPORT_NAME.match(name):
            _fail(f"bad function/export name {name!r}",
                  "Names: letters, digits, '_', '.', '-', not "
                  "starting with a digit.")
        if name in seen:
            _fail(f"duplicate function name {name!r}",
                  "Function names must be unique and must not "
                  "collide with an import alias.")
        seen.add(name)
        results = _check_types(spec.get("results"), "result", name)
        if len(results) > 1:
            _fail(f"function {name}: {len(results)} results",
                  "Multi-value results are out of subset; return one "
                  "value or none.")
        fns.append({
            "name": name,
            "params": _check_types(spec.get("params"), "param", name),
            "results": results,
            "locals": _check_types(spec.get("locals"), "local", name),
            "body": list(spec.get("body") or []),
        })
    export_names = [f["name"] for f in fns] if exports is None \
        else [str(e) for e in exports]
    for e in export_names:
        if e not in seen:
            _fail(f"export {e!r} is not a declared function or import",
                  "Export only functions/imports in this module.")
    if len(set(export_names)) != len(export_names):
        _fail("duplicate export names", "Export each name once.")
    if memory_max_pages is not None and memory_pages is None:
        _fail("memory_max_pages without memory_pages",
              "Declare memory_pages (initial) alongside the maximum.")
    if memory_pages is not None:
        for what, value in (("memory_pages", memory_pages),
                            ("memory_max_pages", memory_max_pages)):
            if value is None:
                continue
            if not isinstance(value, int) or isinstance(value, bool) \
                    or not 1 <= value <= 65536:
                _fail(f"bad {what} {value!r}",
                      "Memory is 1..65536 pages of 64KiB.")
        if memory_max_pages is not None \
                and memory_max_pages < memory_pages:
            _fail(f"memory_max_pages {memory_max_pages} below "
                  f"memory_pages {memory_pages}",
                  "The maximum must be at least the initial size.")
        if export_memory and "memory" in export_names:
            _fail("export name 'memory' collides with the memory export",
                  "Rename the function or drop memory_pages.")

    # Function index space: imports first, then defined functions.
    index_by_name = {}
    fn_types = []
    for imp in imps:
        index_by_name[imp["alias"]] = len(fn_types)
        fn_types.append((imp["params"], imp["results"]))
    for fn in fns:
        index_by_name[fn["name"]] = len(fn_types)
        fn_types.append((fn["params"], fn["results"]))

    types, type_index = [], {}
    for params, results in fn_types:
        key = (tuple(params), tuple(results))
        if key not in type_index:
            type_index[key] = len(types)
            types.append(key)
    type_section = _section(1, _vec([
        b"\x60" + _vec([bytes([_VALUE_TYPES[t]]) for t in params])
        + _vec([bytes([_VALUE_TYPES[t]]) for t in results])
        for params, results in types]))
    import_section = b""
    if imps:
        import_section = _section(2, _vec([
            _name(imp["module"]) + _name(imp["name"]) + b"\x00"
            + encode_u32(type_index[(tuple(imp["params"]),
                                     tuple(imp["results"]))])
            for imp in imps]))
    function_section = b""
    if fns:
        function_section = _section(3, _vec([
            encode_u32(type_index[(tuple(f["params"]),
                                   tuple(f["results"]))])
            for f in fns]))
    memory_section = b""
    if memory_pages is not None:
        if memory_max_pages is None:
            limits = b"\x00" + encode_u32(memory_pages)
        else:
            limits = (b"\x01" + encode_u32(memory_pages)
                      + encode_u32(memory_max_pages))
        memory_section = _section(5, _vec([limits]))
    export_entries = [
        _name(e) + b"\x00" + encode_u32(index_by_name[e])
        for e in export_names]
    if memory_pages is not None and export_memory:
        export_entries.append(_name("memory") + b"\x02" + encode_u32(0))
    export_section = _section(7, _vec(export_entries)) \
        if export_entries else b""
    code_section = b""
    if fns:
        code_section = _section(10, _vec([
            _encode_body(f, index_by_name, fn_types,
                         has_memory=memory_pages is not None)
            for f in fns]))
    return (MAGIC + VERSION + type_section + import_section
            + function_section + memory_section + export_section
            + code_section)


# ---------------------------------------------------------------------------
# Ready-made modules: arithmetic + graph operation dispatch
# ---------------------------------------------------------------------------

def arithmetic_functions():
    """add/sub/mul/div_s/rem_s + dispatch(op, a, b) -> i32.

    dispatch: 0 add, 1 sub, 2 mul, 3 div_s (divisor 0 -> -2147483648
    sentinel instead of trapping), anything else -> -1.
    """
    def binop(name, op):
        return {"name": name, "params": ["i32", "i32"],
                "results": ["i32"],
                "body": [("local.get", 0), ("local.get", 1), op]}
    dispatch_body = []
    # Nested if/else chain on local 0 (op); a=1, b=2.
    cases = [
        (0, [("local.get", 1), ("local.get", 2), "i32.add"]),
        (1, [("local.get", 1), ("local.get", 2), "i32.sub"]),
        (2, [("local.get", 1), ("local.get", 2), "i32.mul"]),
        (3, [("local.get", 2), "i32.eqz", ("if", "i32"),
             ("i32.const", -2147483648), "else",
             ("local.get", 1), ("local.get", 2), "i32.div_s", "end"]),
    ]
    for value, body in cases:
        dispatch_body += [("local.get", 0), ("i32.const", value),
                          "i32.eq", ("if", "i32")] + body + ["else"]
    dispatch_body += [("i32.const", -1)] + ["end"] * len(cases)
    return [binop("add", "i32.add"), binop("sub", "i32.sub"),
            binop("mul", "i32.mul"), binop("div_s", "i32.div_s"),
            binop("rem_s", "i32.rem_s"),
            {"name": "dispatch", "params": ["i32", "i32", "i32"],
             "results": ["i32"], "body": dispatch_body}]


def encode_arithmetic_module(memory_pages=None):
    return encode_module(arithmetic_functions(),
                         memory_pages=memory_pages)


def _cap_mask(caps):
    mask = 0
    for cap in caps:
        if cap in _systems.CAPABILITIES:
            mask |= 1 << _systems.CAPABILITIES.index(cap)
    return mask


def graph_operation_functions(graph):
    """One exported capability gate per graph operation + dispatch.

    Each operation ``Op(caps: i32) -> i32`` returns 0 when the caller's
    capability mask covers the operation's declared capabilities,
    else 1 (capability refused, matching WHOLE_ERR_CAPABILITY).
    ``dispatch(index, caps)`` routes by declaration order and returns
    3 for an unknown index. This is the capability *gate* only: the
    operation body itself is not lowered to WASM (see SYSTEMS.md).
    """
    from .parser import by_kind
    ops = []
    for node in by_kind(graph, "operation"):
        raw = node["fields"].get("capabilities")
        caps = []
        items = raw if isinstance(raw, list) else \
            ([raw] if raw else [])
        for item in items:
            canon = _systems.normalize_capability(item)
            if canon is None:
                _fail(f"operation {node['name']} declares unknown "
                      f"capability {item!r}",
                      f"Use one of {list(_systems.CAPABILITIES)}; "
                      "run systems validation first.")
            caps.append(canon)
        ops.append((node["name"], _cap_mask(caps)))
    if not ops:
        _fail("graph declares no operations to dispatch",
              "Add operation nodes, or encode arithmetic_functions().")
    fns = []
    for op_name, mask in ops:
        # (caps & mask) == mask ? 0 : 1
        fns.append({
            "name": op_name, "params": ["i32"], "results": ["i32"],
            "body": [("local.get", 0), ("i32.const", mask), "i32.and",
                     ("i32.const", mask), "i32.eq",
                     ("if", "i32"), ("i32.const", 0), "else",
                     ("i32.const", 1), "end"]})
    dispatch_body = []
    for i, (op_name, _mask) in enumerate(ops):
        dispatch_body += [("local.get", 0), ("i32.const", i), "i32.eq",
                          ("if", "i32"), ("local.get", 1),
                          ("call", op_name), "else"]
    dispatch_body += [("i32.const", 3)] + ["end"] * len(ops)
    fns.append({"name": "dispatch", "params": ["i32", "i32"],
                "results": ["i32"], "body": dispatch_body})
    fns.append({"name": "operation_count", "params": [],
                "results": ["i32"],
                "body": [("i32.const", len(ops))]})
    return fns


def encode_graph_operations(graph, memory_pages=1):
    """Graph operations -> .wasm binary with exported memory."""
    return encode_module(graph_operation_functions(graph),
                         memory_pages=memory_pages)



# ---------------------------------------------------------------------------
# Operation lowering (rc3): a defined arithmetic/guard subset of Whole
# operation expressions -> real WASM function bodies.
#
# Spec shape:
#   {"name": "ChargeFee",
#    "params": [("amount", "i64"), ("rate", "f64")],   # or dict/list forms
#    "result": "i64",
#    "guard": "amount > 0 and rate >= 0.0",            # str or list, optional
#    "guard_failure": "return" | "trap",               # default "return"
#    "guard_return": -1,                               # return-mode value
#    "capability_mask": 49,                            # optional; adds a
#                                                      # leading i32 caps
#    "expr": "amount * 2 + 1"}                         # or "compute"
#
# Expression subset (whole.primitives grammar): bare parameter
# references, int/float/bool literals, + - * / (integer division is
# truncating div_s and traps on zero / INT_MIN/-1, like WASM), %
# (integer rem_s only), comparisons (= == != < <= > >=), and/or/not
# (short-circuit, i32 operands), `in` over a list, unary -, parens.
# Promotion: i32 -> i64 -> f64, f32 stays f32 with i32/f32 operands
# and promotes to f64 with i64/f64. Result coercion is widening only.
# Everything else -- dotted references, strings, null, floor division
# //, float %, unknown names, narrowing results -- is a structured
# WASM002 diagnostic. Nothing is silently approximated.
# ---------------------------------------------------------------------------

class OperationTrap(Exception):
    """Python-evaluator mirror of a WASM trap / guard refusal.

    ``kind`` is "guard", "capability" or "arithmetic" (division by
    zero, INT_MIN / -1). Raised by evaluate_operation_spec where the
    lowered WASM would trap (guard_failure="trap", or arithmetic).
    """

    def __init__(self, kind, message):
        self.kind = kind
        super().__init__(message)


_PARAM_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _lower_fail(message, repair, node=None):
    _fail(message, repair, code="WASM002", node=node)


def _normalise_operation_spec(spec):
    if not isinstance(spec, dict):
        _lower_fail(f"malformed operation spec {spec!r}",
                    "Pass a dict with name, params, result, expr "
                    "(and optional guard).")
    name = str(spec.get("name") or "")
    node = f"operation:{name}" if name else None
    if not _EXPORT_NAME.match(name):
        _lower_fail(f"bad operation name {name!r}",
                    "Names: letters, digits, '_', '.', '-'.", node)
    raw_params = spec.get("params") or []
    if isinstance(raw_params, dict):
        raw_params = list(raw_params.items())
    params, seen = [], set()
    for item in raw_params:
        if isinstance(item, dict):
            pname, ptype = item.get("name"), item.get("type")
        elif isinstance(item, (list, tuple)) and len(item) == 2:
            pname, ptype = item
        else:
            _lower_fail(f"operation {name}: malformed param {item!r}",
                        "Params are (name, type) pairs with type in "
                        "i32/i64/f32/f64.", node)
        pname = str(pname)
        if not _PARAM_NAME.match(pname) or pname in seen:
            _lower_fail(f"operation {name}: bad/duplicate param "
                        f"{pname!r}",
                        "Param names are unique identifiers.", node)
        if ptype not in _VALUE_TYPES:
            _lower_fail(f"operation {name}: param {pname} type "
                        f"{ptype!r} not lowerable",
                        "Numeric params only: i32, i64, f32, f64. "
                        "Text/entity inputs stay in the host.", node)
        seen.add(pname)
        params.append((pname, ptype))
    result = spec.get("result")
    if result is None and spec.get("results"):
        results = list(spec["results"])
        result = results[0] if len(results) == 1 else None
        if result is None:
            _lower_fail(f"operation {name}: {len(results)} results",
                        "Lowered operations return one value.", node)
    if result not in _VALUE_TYPES:
        _lower_fail(f"operation {name}: result type {result!r} "
                    "not lowerable",
                    "Declare result as i32, i64, f32 or f64.", node)
    expr = None
    for key in ("expr", "compute", "return_expr", "body_expr"):
        if spec.get(key) is not None:
            expr = spec[key]
            break
    if isinstance(expr, list):
        if len(expr) != 1:
            _lower_fail(f"operation {name}: multiple compute "
                        "expressions",
                        "One compute expression per operation.", node)
        expr = expr[0]
    if not isinstance(expr, str) or not expr.strip():
        _lower_fail(f"operation {name}: no compute expression to "
                    "lower",
                    "Add expr/compute with an arithmetic expression "
                    "over the params; prose effects are not lowered.",
                    node)
    guard = spec.get("guard", spec.get("guards"))
    guards = []
    if guard is not None:
        guards = guard if isinstance(guard, list) else [guard]
        guards = [str(g).strip() for g in guards if str(g).strip()]
    guard_failure = str(spec.get("guard_failure") or "return").lower()
    if guard_failure not in ("return", "trap"):
        _lower_fail(f"operation {name}: guard_failure "
                    f"{guard_failure!r}",
                    "Use 'return' (guard_return value) or 'trap' "
                    "(unreachable).", node)
    guard_return = spec.get("guard_return")
    if guard_return is None:
        guard_return = -1 if result in ("i32", "i64") else float("nan")
    if isinstance(guard_return, bool) \
            or not isinstance(guard_return, (int, float)):
        _lower_fail(f"operation {name}: guard_return "
                    f"{guard_return!r} is not numeric",
                    "guard_return must match the result type.", node)
    if result in ("i32", "i64"):
        bits = 32 if result == "i32" else 64
        if not isinstance(guard_return, int) \
                or not -(1 << (bits - 1)) <= guard_return \
                <= (1 << (bits - 1)) - 1:
            _lower_fail(f"operation {name}: guard_return "
                        f"{guard_return!r} outside {result} range",
                        f"Pass an int in {result} range.", node)
    mask = spec.get("capability_mask")
    if mask is not None and (not isinstance(mask, int)
                             or isinstance(mask, bool)
                             or not 0 <= mask <= 0xFFFFFFFF):
        _lower_fail(f"operation {name}: capability_mask {mask!r}",
                    "Mask is an int in 0..4294967295, or omitted.",
                    node)
    return {"name": name, "node": node, "params": params,
            "result": result, "expr": expr.strip(), "guards": guards,
            "guard_failure": guard_failure,
            "guard_return": guard_return, "capability_mask": mask}


def _parse_lowered_expr(text, spec, what):
    from . import primitives as _prim
    try:
        return _prim.parse_expression(text)
    except Exception as exc:  # PrimitiveError carries a diagnostic
        diag = getattr(exc, "diagnostic", None) or {}
        _lower_fail(
            f"operation {spec['name']}: {what} expression {text!r} "
            f"does not parse: {diag.get('message', exc)}",
            diag.get("repair",
                     "Use comparisons, and/or/not and arithmetic "
                     "over the declared params."),
            spec["node"])


def _promote_type(a, b):
    if "f64" in (a, b):
        return "f64"
    if "f32" in (a, b):
        return "f64" if "i64" in (a, b) else "f32"
    if "i64" in (a, b):
        return "i64"
    return "i32"


_CONVERSIONS = {
    ("i32", "i64"): "i64.extend_i32_s",
    ("i32", "f32"): "f32.convert_i32_s",
    ("i32", "f64"): "f64.convert_i32_s",
    ("i64", "f32"): "f32.convert_i64_s",
    ("i64", "f64"): "f64.convert_i64_s",
    ("f32", "f64"): "f64.promote_f32",
}


def _resolve_floatlit(type_, instrs, other):
    """A float literal adopts f32 beside an f32 operand, else f64."""
    if type_ != "floatlit":
        return type_, instrs
    if other == "f32":
        return "f32", [("f32.const", instrs[0][1])]
    return "f64", instrs


class _Lowerer:
    def __init__(self, spec):
        self.spec = spec
        offset = 1 if spec["capability_mask"] is not None else 0
        self.env = {pname: (offset + i, ptype)
                    for i, (pname, ptype) in enumerate(spec["params"])}

    def fail(self, message, repair):
        _lower_fail(f"operation {self.spec['name']}: {message}",
                    repair, self.spec["node"])

    def lower(self, node):
        """AST -> (type, instructions). Type may be 'floatlit'."""
        kind = node.get("kind")
        if kind == "literal":
            value = node.get("value")
            if isinstance(value, bool):
                return "i32", [("i32.const", 1 if value else 0)]
            if isinstance(value, int):
                if -(1 << 31) <= value <= (1 << 31) - 1:
                    return "i32", [("i32.const", value)]
                if -(1 << 63) <= value <= (1 << 63) - 1:
                    return "i64", [("i64.const", value)]
                self.fail(f"integer literal {value} out of i64 range",
                          "Literals must fit i64 (note: the "
                          "expression parser reads numbers as "
                          "floats, so very large literals lose "
                          "precision before lowering).")
            if isinstance(value, float):
                return "floatlit", [("f64.const", value)]
            self.fail(f"literal {value!r} is not numeric",
                      "Only int/float/bool literals lower; strings "
                      "and null stay in the host.")
        if kind == "ref":
            ref = node.get("name", "")
            if "." in ref:
                self.fail(f"dotted reference {ref!r} cannot lower",
                          "Only bare parameter names lower; pass "
                          "record fields in as params.")
            if ref not in self.env:
                self.fail(f"unknown reference {ref!r}",
                          f"Declared params: "
                          f"{[p for p, _ in self.spec['params']]}. "
                          "Quote it if it was meant as a literal "
                          "(strings do not lower).")
            index, type_ = self.env[ref]
            return type_, [("local.get", index)]
        if kind == "neg":
            type_, instrs = self.lower(node["operand"])
            if type_ == "floatlit":
                return "floatlit", [("f64.const", -instrs[0][1])]
            if type_ in ("f32", "f64"):
                return type_, instrs + [f"{type_}.neg"]
            zero = ("i32.const", 0) if type_ == "i32" \
                else ("i64.const", 0)
            return type_, [zero] + instrs + [f"{type_}.sub"]
        if kind == "not":
            type_, instrs = self.lower(node["operand"])
            if type_ != "i32":
                self.fail(f"'not' over {type_} cannot lower",
                          "'not' needs a comparison or i32 operand.")
            return "i32", instrs + ["i32.eqz"]
        if kind in ("and", "or"):
            lt, li = self.lower(node["left"])
            rt, ri = self.lower(node["right"])
            if lt != "i32" or rt != "i32":
                self.fail(f"'{kind}' over {lt}/{rt} cannot lower",
                          f"'{kind}' needs comparison or i32 "
                          "operands on both sides.")
            ri = ri + ["i32.eqz", "i32.eqz"]
            if kind == "and":
                # Short-circuit: a trapping right side is skipped
                # when the left side already decides the guard.
                return "i32", li + [("if", "i32")] + ri + \
                    ["else", ("i32.const", 0), "end"]
            return "i32", li + [("if", "i32"), ("i32.const", 1),
                                "else"] + ri + ["end"]
        if kind == "arith":
            return self._arith(node)
        if kind == "compare":
            lt, li = self.lower(node["left"])
            rt, ri = self.lower(node["right"])
            lt, li = _resolve_floatlit(lt, li, rt)
            rt, ri = _resolve_floatlit(rt, ri, lt)
            target = _promote_type(lt, rt)
            li = self._convert(li, lt, target)
            ri = self._convert(ri, rt, target)
            op = node["op"]
            if target in ("i32", "i64"):
                suffix = {"==": "eq", "!=": "ne", "<": "lt_s",
                          "<=": "le_s", ">": "gt_s", ">=": "ge_s"}[op]
            else:
                suffix = {"==": "eq", "!=": "ne", "<": "lt",
                          "<=": "le", ">": "gt", ">=": "ge"}[op]
            return "i32", li + ri + [f"{target}.{suffix}"]
        if kind == "in":
            items = node.get("items") or []
            if not items:
                value = 1 if node.get("negated") else 0
                return "i32", [("i32.const", value)]
            # eq-chain with short-circuit or; the left expression is
            # pure (no calls/effects in this subset), so re-lowering
            # it per item cannot change observable behaviour.
            instrs = None
            for item in reversed(items):
                eq = {"kind": "compare", "op": "==",
                      "left": node["left"], "right": item}
                _, eq_instrs = self.lower(eq)
                if instrs is None:
                    instrs = eq_instrs
                else:
                    instrs = eq_instrs + [("if", "i32"),
                                          ("i32.const", 1), "else"] \
                        + instrs + ["end"]
            if node.get("negated"):
                instrs = instrs + ["i32.eqz"]
            return "i32", instrs
        self.fail(f"expression node {kind!r} cannot lower",
                  "Supported: literals, param refs, + - * / %, "
                  "comparisons, and/or/not, in, unary -, parens.")

    def _convert(self, instrs, from_type, to_type):
        if from_type == to_type:
            return instrs
        op = _CONVERSIONS.get((from_type, to_type))
        if op is None:
            self.fail(f"cannot widen {from_type} to {to_type}",
                      "Narrowing conversions are refused, never "
                      "silently truncated.")
        return instrs + [op]

    def _arith(self, node):
        op = node["op"]
        if op == "//":
            self.fail("floor division // cannot lower",
                      "Use / for truncating integer division "
                      "(div_s) or float division; floor semantics "
                      "differ for negative operands and are not "
                      "approximated.")
        lt, li = self.lower(node["left"])
        rt, ri = self.lower(node["right"])
        lt, li = _resolve_floatlit(lt, li, rt)
        rt, ri = _resolve_floatlit(rt, ri, lt)
        target = _promote_type(lt, rt)
        if op == "%" and target in ("f32", "f64"):
            self.fail("float % cannot lower",
                      "% is integer rem_s only in this subset.")
        li = self._convert(li, lt, target)
        ri = self._convert(ri, rt, target)
        suffix = {"+": "add", "-": "sub", "*": "mul"}.get(op)
        if suffix is None:
            suffix = "div_s" if op == "/" and target in ("i32", "i64") \
                else "rem_s" if op == "%" else "div"
        return target, li + ri + [f"{target}.{suffix}"]

    def coerce_result(self, type_, instrs):
        target = self.spec["result"]
        if type_ == "floatlit":
            if target in ("f32", "f64"):
                type_, instrs = _resolve_floatlit(type_, instrs, target)
            else:
                self.fail(f"float expression for {target} result",
                          "Declare a float result; float-to-int "
                          "truncation is refused.")
        if type_ == target:
            return instrs
        return self._convert(instrs, type_, target)


def lower_operation(spec):
    """Lower one operation spec to an encode_module function spec.

    Signature: ``[caps: i32] param... -> result`` (caps only when
    ``capability_mask`` is declared). Capability refusal and guard
    failure share the failure path: ``guard_return`` value in return
    mode, ``unreachable`` (trap) in trap mode.
    """
    spec = _normalise_operation_spec(spec)
    lowerer = _Lowerer(spec)
    if spec["guard_failure"] == "trap":
        failure = ["unreachable"]
    else:
        const = {"i32": "i32.const", "i64": "i64.const",
                 "f32": "f32.const", "f64": "f64.const"}[spec["result"]]
        failure = [(const, spec["guard_return"]), "return"]
    body = []
    mask = spec["capability_mask"]
    if mask:
        signed = mask - (1 << 32) if mask >= (1 << 31) else mask
        body += [("local.get", 0), ("i32.const", signed), "i32.and",
                 ("i32.const", signed), "i32.eq", "i32.eqz",
                 ("if", None)] + failure + ["end"]
    for guard in spec["guards"]:
        ast = _parse_lowered_expr(guard, spec, "guard")
        type_, instrs = lowerer.lower(ast)
        if type_ != "i32":
            _lower_fail(f"operation {spec['name']}: guard {guard!r} "
                        f"is {type_}, not a comparison",
                        "Guards must be comparisons / and/or/not "
                        "over i32, e.g. \"amount > 0\".",
                        spec["node"])
        body += instrs + ["i32.eqz", ("if", None)] + failure + ["end"]
    ast = _parse_lowered_expr(spec["expr"], spec, "compute")
    type_, instrs = lowerer.lower(ast)
    body += lowerer.coerce_result(type_, instrs)
    params = (["i32"] if mask is not None else []) + \
        [t for _, t in spec["params"]]
    return {"name": spec["name"], "params": params,
            "results": [spec["result"]], "locals": [], "body": body}


def lowered_operation_functions(specs):
    return [lower_operation(spec) for spec in specs]


def encode_lowered_operations(specs, memory_pages=None, imports=None,
                              memory_max_pages=None):
    """Operation specs -> .wasm binary of lowered bodies."""
    return encode_module(lowered_operation_functions(specs),
                         memory_pages=memory_pages, imports=imports,
                         memory_max_pages=memory_max_pages)


# -- Python evaluator of the same semantics (test oracle) -------------------

def _wrap_int(value, bits):
    value %= 1 << bits
    return value - (1 << bits) if value >= (1 << (bits - 1)) else value


def _round_f32(value):
    try:
        return struct.unpack("<f", struct.pack("<f", value))[0]
    except OverflowError:
        return float("inf") if value > 0 else float("-inf")


def _convert_value(value, from_type, to_type):
    if from_type == to_type:
        return value
    if to_type == "f32":
        return _round_f32(float(value))
    if to_type == "f64":
        return float(value)
    return value  # i32 -> i64 widening


def _eval_lowered(node, env, spec):
    """AST + typed env -> (type, value), mirroring _Lowerer."""
    kind = node.get("kind")
    if kind == "literal":
        value = node.get("value")
        if isinstance(value, bool):
            return "i32", 1 if value else 0
        if isinstance(value, int):
            return ("i32" if -(1 << 31) <= value <= (1 << 31) - 1
                    else "i64"), value
        return "floatlit", float(value)
    if kind == "ref":
        return env[node["name"]]
    if kind == "neg":
        type_, value = _eval_lowered(node["operand"], env, spec)
        if type_ == "floatlit":
            return "floatlit", -value
        if type_ == "f32":
            return "f32", _round_f32(-value)
        if type_ == "f64":
            return "f64", -value
        return type_, _wrap_int(-value, 32 if type_ == "i32" else 64)
    if kind == "not":
        _, value = _eval_lowered(node["operand"], env, spec)
        return "i32", 1 if value == 0 else 0
    if kind == "and":
        _, left = _eval_lowered(node["left"], env, spec)
        if left == 0:
            return "i32", 0
        _, right = _eval_lowered(node["right"], env, spec)
        return "i32", 1 if right != 0 else 0
    if kind == "or":
        _, left = _eval_lowered(node["left"], env, spec)
        if left != 0:
            return "i32", 1
        _, right = _eval_lowered(node["right"], env, spec)
        return "i32", 1 if right != 0 else 0
    if kind == "in":
        for item in node.get("items") or []:
            eq = {"kind": "compare", "op": "==",
                  "left": node["left"], "right": item}
            _, value = _eval_lowered(eq, env, spec)
            if value:
                return "i32", 0 if node.get("negated") else 1
        return "i32", 1 if node.get("negated") else 0
    if kind in ("arith", "compare"):
        lt, lv = _eval_lowered(node["left"], env, spec)
        rt, rv = _eval_lowered(node["right"], env, spec)
        if lt == "floatlit":
            lt = "f32" if rt == "f32" else "f64"
            lv = _round_f32(lv) if lt == "f32" else lv
        if rt == "floatlit":
            rt = "f32" if lt == "f32" else "f64"
            rv = _round_f32(rv) if rt == "f32" else rv
        target = _promote_type(lt, rt)
        lv = _convert_value(lv, lt, target)
        rv = _convert_value(rv, rt, target)
        op = node["op"]
        if kind == "compare":
            result = {"==": lv == rv, "!=": lv != rv, "<": lv < rv,
                      "<=": lv <= rv, ">": lv > rv,
                      ">=": lv >= rv}[op]
            return "i32", 1 if result else 0
        if target in ("i32", "i64"):
            bits = 32 if target == "i32" else 64
            if op in ("/", "%"):
                if rv == 0:
                    raise OperationTrap(
                        "arithmetic",
                        f"operation {spec['name']}: integer "
                        f"{'division' if op == '/' else 'remainder'} "
                        "by zero traps")
                if op == "/" and lv == -(1 << (bits - 1)) and rv == -1:
                    raise OperationTrap(
                        "arithmetic",
                        f"operation {spec['name']}: INT_MIN / -1 "
                        "traps")
                quotient = abs(lv) // abs(rv)
                if (lv < 0) != (rv < 0):
                    quotient = -quotient
                value = quotient if op == "/" else lv - quotient * rv
                return target, _wrap_int(value, bits)
            value = {"+": lv + rv, "-": lv - rv, "*": lv * rv}[op]
            return target, _wrap_int(value, bits)
        if op == "/" and rv == 0.0:
            if lv == 0.0 or lv != lv:  # 0/0 or nan/0
                value = float("nan")
            else:
                sign = 1.0
                if (lv < 0) != (str(rv).startswith("-")):
                    sign = -1.0
                value = sign * float("inf")
        elif op == "+":
            value = lv + rv
        elif op == "-":
            value = lv - rv
        elif op == "*":
            value = lv * rv
        else:
            value = lv / rv
        if target == "f32":
            value = _round_f32(value)
        return target, value
    raise OperationTrap("arithmetic",
                        f"unsupported node {kind!r}")  # validated earlier


def evaluate_operation_spec(spec, args=None, caps=None):
    """Evaluate an operation spec in Python with WASM semantics.

    ``args`` is a dict by param name or a positional sequence (caps
    excluded; pass ``caps=`` separately when the spec declares a
    capability mask). Integer results wrap to the result width,
    integer division truncates and traps (OperationTrap) exactly
    where WASM traps, f32 arithmetic rounds to single precision
    (via an f64 intermediate, so rare double-rounding differences
    from hardware f32 are possible). Guard/capability failure
    returns ``guard_return`` in return mode and raises
    OperationTrap in trap mode.
    """
    normalised = _normalise_operation_spec(spec)
    lower_operation(normalised)  # same refusals as lowering
    spec = normalised
    if isinstance(args, dict):
        values = []
        for pname, _ in spec["params"]:
            if pname not in args:
                _lower_fail(f"operation {spec['name']}: missing "
                            f"argument {pname!r}",
                            "Pass every declared param.",
                            spec["node"])
            values.append(args[pname])
        extra = set(args) - {p for p, _ in spec["params"]}
        if extra:
            _lower_fail(f"operation {spec['name']}: unknown "
                        f"arguments {sorted(extra)}",
                        "Pass only declared params.", spec["node"])
    else:
        values = list(args or [])
        if len(values) != len(spec["params"]):
            _lower_fail(f"operation {spec['name']}: "
                        f"{len(values)} arguments for "
                        f"{len(spec['params'])} params",
                        "Pass one value per declared param.",
                        spec["node"])
    env = {}
    for (pname, ptype), value in zip(spec["params"], values):
        if isinstance(value, bool):
            if ptype != "i32":
                _lower_fail(f"operation {spec['name']}: bool for "
                            f"{ptype} param {pname}",
                            "Pass a number.", spec["node"])
            value = 1 if value else 0
        if not isinstance(value, (int, float)):
            _lower_fail(f"operation {spec['name']}: non-numeric "
                        f"argument {pname}={value!r}",
                        "Pass numbers only.", spec["node"])
        if ptype in ("i32", "i64"):
            if not isinstance(value, int):
                _lower_fail(f"operation {spec['name']}: float for "
                            f"{ptype} param {pname}",
                            "Pass an int; floats are not truncated.",
                            spec["node"])
            value = _wrap_int(value, 32 if ptype == "i32" else 64)
        elif ptype == "f32":
            value = _round_f32(float(value))
        else:
            value = float(value)
        env[pname] = (ptype, value)

    def failure(kind, message):
        if spec["guard_failure"] == "trap":
            raise OperationTrap(kind, message)
        result = spec["guard_return"]
        if spec["result"] == "f32":
            result = _round_f32(float(result))
        elif spec["result"] == "f64":
            result = float(result)
        return result

    mask = spec["capability_mask"]
    if mask is not None:
        if caps is None or not isinstance(caps, int) \
                or isinstance(caps, bool):
            _lower_fail(f"operation {spec['name']}: caps argument "
                        "required (spec declares a capability mask)",
                        "Pass caps=<int mask>.", spec["node"])
        if caps & mask != mask:
            return failure("capability",
                           f"operation {spec['name']}: capability "
                           f"mask {mask} not held by {caps}")
    for guard in spec["guards"]:
        ast = _parse_lowered_expr(guard, spec, "guard")
        _, holds = _eval_lowered(ast, env, spec)
        if holds == 0:
            return failure("guard",
                           f"operation {spec['name']}: guard "
                           f"{guard!r} refused")
    ast = _parse_lowered_expr(spec["expr"], spec, "compute")
    type_, value = _eval_lowered(ast, env, spec)
    if type_ == "floatlit":
        type_ = spec["result"]
        value = _round_f32(value) if type_ == "f32" else float(value)
    return _convert_value(value, type_, spec["result"])


# -- Graph operations -> lowered specs --------------------------------------
# An operation opts into body lowering with a compute expression:
#   operation ChargeFee {
#     input: [amount: Money, rate: Decimal]
#     guard: "amount > 0"
#     compute: "amount * 2"
#     output: [charged: Money]
#     capabilities: [filesystem]
#     guard_failure: return        # optional, trap also accepted
#     guard_return: -1             # optional
#   }
# Type map follows systems._WAT_TYPES: Integer/Quantity/Money/Id ->
# i64, Decimal -> f64, Boolean/Status -> i32. The lowered signature
# is (caps, inputs...) -> result. Operations without compute, or with
# non-numeric inputs, are collected and refused together (WASM002):
# partial lowering is never silent.

_WHOLE_TO_WASM = {
    "Integer": "i64", "Quantity": "i64", "Money": "i64", "Id": "i64",
    "Decimal": "f64", "Boolean": "i32", "Status": "i32",
}


def graph_operation_specs(graph, names=None):
    """Lowerable operation specs from a graph, or WASM002 listing
    every operation that cannot lower and why."""
    from .parser import by_kind
    ops = by_kind(graph, "operation")
    if names is not None:
        wanted = [str(n) for n in names]
        known = {op["name"] for op in ops}
        unknown = [n for n in wanted if n not in known]
        if unknown:
            _lower_fail(f"unknown operation(s) {unknown}",
                        f"Graph operations: {sorted(known)}.")
        ops = [op for op in ops if op["name"] in wanted]
    if not ops:
        _lower_fail("graph declares no operations to lower",
                    "Add operation nodes with compute expressions.")
    specs, refused = [], []
    for node in ops:
        fields = node["fields"]
        reasons = []
        compute = fields.get("compute", fields.get("expr"))
        if isinstance(compute, list):
            compute = compute[0] if len(compute) == 1 else None
            if compute is None:
                reasons.append("multiple compute expressions")
        if not compute:
            reasons.append("no compute expression (prose effect is "
                           "not lowered)")
        params = []
        for pname, ptype in _systems._typed_io(node, "input"):
            wasm_type = _WHOLE_TO_WASM.get(ptype or "")
            if wasm_type is None:
                reasons.append(f"input {pname}: {ptype or 'untyped'} "
                               "is not numeric")
            else:
                params.append((pname, wasm_type))
        outputs = _systems._typed_io(node, "output")
        if len(outputs) > 1:
            reasons.append("multiple outputs")
            result = "i64"
        elif outputs:
            result = _WHOLE_TO_WASM.get(outputs[0][1] or "")
            if result is None:
                reasons.append(f"output {outputs[0][0]}: "
                               f"{outputs[0][1] or 'untyped'} is "
                               "not numeric")
                result = "i64"
        else:
            result = "i64"
        caps_raw = fields.get("capabilities")
        caps_items = caps_raw if isinstance(caps_raw, list) else \
            ([caps_raw] if caps_raw else [])
        caps = []
        for item in caps_items:
            canon = _systems.normalize_capability(item)
            if canon is None:
                reasons.append(f"unknown capability {item!r}")
            else:
                caps.append(canon)
        if reasons:
            refused.append(f"{node['name']} ({'; '.join(reasons)})")
            continue
        guard_return = fields.get("guard_return")
        if isinstance(guard_return, str):
            try:
                guard_return = int(guard_return)
            except ValueError:
                try:
                    guard_return = float(guard_return)
                except ValueError:
                    refused.append(f"{node['name']} (guard_return "
                                   f"{guard_return!r} not numeric)")
                    continue
        specs.append({
            "name": node["name"], "params": params, "result": result,
            "expr": str(compute),
            "guard": fields.get("guard", fields.get("guards")),
            "guard_failure": fields.get("guard_failure") or "return",
            "guard_return": guard_return,
            "capability_mask": _cap_mask(caps),
        })
    if refused:
        _lower_fail("operations that cannot lower: "
                    + "; ".join(refused),
                    "Add a numeric compute expression (and numeric "
                    "inputs/output) to each, or lower a named "
                    "subset with names=[...]. Nothing was encoded.")
    return specs


def encode_graph_operation_bodies(graph, names=None, memory_pages=None,
                                  imports=None):
    """Graph operations with compute expressions -> .wasm binary.

    Each exported function is ``Op(caps, inputs...) -> result`` with
    capability + guard checks before the lowered body.
    """
    return encode_lowered_operations(
        graph_operation_specs(graph, names=names),
        memory_pages=memory_pages, imports=imports)



# ---------------------------------------------------------------------------
# WAT subset parser: (module (func (export "add") (param i32 i32)
#   (result i32) local.get 0 local.get 1 i32.add) ...)
# Flat instructions only; named params/locals ($x) resolve to indices.
# ---------------------------------------------------------------------------

def _tokenise_wat(text):
    tokens, i, n = [], 0, len(text)
    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
        elif text.startswith(";;", i):
            while i < n and text[i] != "\n":
                i += 1
        elif ch in "()":
            tokens.append(ch)
            i += 1
        elif ch == '"':
            j = text.find('"', i + 1)
            if j < 0:
                _fail("unterminated string in WAT",
                      "Close the quoted export name.")
            tokens.append(text[i:j + 1])
            i = j + 1
        else:
            j = i
            while j < n and not text[j].isspace() and text[j] not in "()":
                j += 1
            tokens.append(text[i:j])
            i = j
    return tokens


def _parse_sexpr(tokens, pos=0):
    if pos >= len(tokens):
        _fail("unexpected end of WAT", "Balance the parentheses.")
    if tokens[pos] == "(":
        items, pos = [], pos + 1
        while pos < len(tokens) and tokens[pos] != ")":
            item, pos = _parse_sexpr(tokens, pos)
            items.append(item)
        if pos >= len(tokens):
            _fail("unbalanced '(' in WAT", "Balance the parentheses.")
        return items, pos + 1
    if tokens[pos] == ")":
        _fail("unbalanced ')' in WAT", "Balance the parentheses.")
    return tokens[pos], pos + 1


def _wat_int(token, what):
    try:
        return int(str(token).replace("_", ""), 0)
    except ValueError:
        _fail(f"bad {what} in WAT: {token!r}",
              f"Write {what} as a decimal or 0x integer.")


def _wat_float(token, what):
    text = str(token).replace("_", "")
    lowered = text.lower()
    try:
        if lowered in ("inf", "+inf"):
            return float("inf")
        if lowered == "-inf":
            return float("-inf")
        if lowered.startswith(("nan", "+nan", "-nan")):
            # Payload NaNs (nan:0x...) are out of subset.
            if ":" in lowered:
                _fail(f"payload NaN in WAT: {token!r}",
                      "Write plain nan; payload bit patterns are "
                      "out of subset.")
            return float("nan")
        if lowered.lstrip("+-").startswith("0x"):
            return float.fromhex(text)
        return float(text)
    except ValueError:
        _fail(f"bad {what} in WAT: {token!r}",
              f"Write {what} as a decimal/hex float, inf or nan.")


def _wat_signature(items, what):
    """(param ...)/(result ...) forms -> (params, results, $names)."""
    params, results, names = [], [], {}
    for item in items:
        if not isinstance(item, list) or not item \
                or item[0] not in ("param", "result"):
            _fail(f"unsupported form in WAT {what}: {item!r}",
                  f"Only (param ...) and (result ...) in {what}.")
        head, rest = item[0], item[1:]
        named = rest and isinstance(rest[0], str) \
            and rest[0].startswith("$")
        types = rest[1:] if named else rest
        if not types or any(t not in _VALUE_TYPES for t in types):
            _fail(f"bad ({head} ...) in WAT: {item!r}",
                  "Types are i32/i64/f32/f64 in this subset.")
        if named and len(types) != 1:
            _fail(f"named {head} takes one type: {item!r}",
                  f"Write ({head} $name i32).")
        if named and head == "param":
            names[rest[0]] = len(params)
        (params if head == "param" else results).extend(types)
    return params, results, names


def encode_wat_subset(text):
    """Assemble the supported WAT subset to a .wasm binary.

    Supported: one ``(module ...)`` of ``(func ...)`` forms with
    ``(export "name")``, ``(param ...)``/``(result ...)``/
    ``(local ...)`` (named or anonymous, i32/i64/f32/f64) and flat
    instructions from the encoder's subset (including memory
    load/store with ``offset=``/``align=``, ``memory.size``/``grow``
    and ``call $name``), one ``(memory [(export "memory")] min
    [max])`` form, and ``(import "mod" "name" (func [$alias]
    (param ...) (result ...)))`` host-function imports. Globals,
    tables, imported memory and folded instruction forms are
    refused, not guessed.
    """
    tokens = _tokenise_wat(str(text))
    if not tokens:
        _fail("empty WAT input", "Pass a (module (func ...)) text.")
    tree, pos = _parse_sexpr(tokens)
    if pos != len(tokens):
        _fail("trailing content after the WAT module",
              "One (module ...) form only.")
    if not isinstance(tree, list) or not tree or tree[0] != "module":
        _fail("WAT must start with (module ...)",
              "Wrap functions in a single module form.")
    functions, imports = [], []
    memory_pages = memory_max = None
    export_memory = False
    func_names = {}  # $name -> export name / import alias, for call
    pending_calls = []  # (body list, index, $name) resolved at end
    for form in tree[1:]:
        if not isinstance(form, list) or not form:
            _fail(f"unsupported WAT form {form!r}",
                  "Only (func ...), (import ...) and (memory ...) "
                  "forms are in the subset.")
        if form[0] == "memory":
            if memory_pages is not None:
                _fail("second (memory ...) in WAT",
                      "One linear memory in this subset.")
            items = form[1:]
            if items and isinstance(items[0], list):
                if items[0] != ["export", '"memory"']:
                    _fail(f"unsupported memory export {items[0]!r}",
                          'Use (memory (export "memory") 1).')
                export_memory = True
                items = items[1:]
            if not 1 <= len(items) <= 2:
                _fail(f"malformed (memory ...) in WAT: {form!r}",
                      "Use (memory min) or (memory min max), "
                      "pages of 64KiB.")
            memory_pages = _wat_int(items[0], "memory pages")
            if len(items) == 2:
                memory_max = _wat_int(items[1], "memory max pages")
            continue
        if form[0] == "import":
            if len(form) != 4 or not str(form[1]).startswith('"') \
                    or not str(form[2]).startswith('"') \
                    or not isinstance(form[3], list) \
                    or form[3][:1] != ["func"]:
                _fail(f"unsupported import in WAT: {form!r}",
                      'Use (import "mod" "name" (func $alias '
                      "(param ...) (result ...))); only host "
                      "functions import in this subset.")
            items = form[3][1:]
            alias = None
            if items and isinstance(items[0], str) \
                    and items[0].startswith("$"):
                alias = items[0][1:]
                func_names[items[0]] = alias
                items = items[1:]
            params, results, _ = _wat_signature(items, "import")
            imports.append({"module": str(form[1])[1:-1],
                            "name": str(form[2])[1:-1],
                            "alias": alias or str(form[2])[1:-1],
                            "params": params, "results": results})
            continue
        if form[0] != "func":
            _fail(f"unsupported WAT form {form!r}",
                  "Only (func ...), (import ...) and (memory ...) "
                  "forms are in the subset; globals and tables "
                  "are refused.")
        items = form[1:]
        export, params, results, locals_ = None, [], [], []
        names = {}  # $name -> local index
        body = []
        i = 0
        internal_name = None
        if items and isinstance(items[0], str) \
                and items[0].startswith("$"):
            internal_name = items[0]
            i = 1
        while i < len(items):
            item = items[i]
            if isinstance(item, list):
                if not item:
                    _fail("empty () form in WAT function",
                          "Remove it or write a real declaration.")
                head = item[0]
                if head == "export":
                    if len(item) != 2 or not str(item[1]).startswith('"'):
                        _fail(f"malformed export {item!r}",
                              'Use (export "name").')
                    export = str(item[1])[1:-1]
                elif head in ("param", "local", "result"):
                    rest = item[1:]
                    named = rest and isinstance(rest[0], str) \
                        and rest[0].startswith("$")
                    types = rest[1:] if named else rest
                    if not types or any(t not in _VALUE_TYPES
                                        for t in types):
                        _fail(f"bad ({head} ...) in WAT: {item!r}",
                              "Types are i32/i64/f32/f64 in this "
                              "subset.")
                    if named and len(types) != 1:
                        _fail(f"named {head} takes one type: {item!r}",
                              f"Write ({head} $name i32).")
                    target = {"param": params, "local": locals_,
                              "result": results}[head]
                    if named and head != "result":
                        names[rest[0]] = len(params) + len(locals_) \
                            if head == "local" else len(params)
                    target.extend(types)
                else:
                    _fail(f"unsupported folded form ({head} ...) in WAT",
                          "Flat instructions only in this subset.")
                i += 1
                continue
            op = item
            if op in ("local.get", "local.set", "local.tee",
                      "i32.const", "i64.const", "f32.const",
                      "f64.const", "br", "br_if", "call"):
                if i + 1 >= len(items) or isinstance(items[i + 1], list):
                    _fail(f"{op} needs an argument in WAT",
                          f"Write {op} <value>.")
                arg_token = items[i + 1]
                if op.startswith("local."):
                    if str(arg_token).startswith("$"):
                        if arg_token not in names:
                            _fail(f"unknown local {arg_token} in WAT",
                                  "Declare it in (param $x i32) or "
                                  "(local $x i32).")
                        arg = names[arg_token]
                    else:
                        arg = _wat_int(arg_token, "local index")
                elif op == "call":
                    if str(arg_token).startswith("$"):
                        # Resolved after the whole module is read,
                        # so forward references work.
                        pending_calls.append(
                            (body, len(body), arg_token))
                        arg = arg_token
                    else:
                        arg = _wat_int(arg_token, "function index")
                elif op in ("f32.const", "f64.const"):
                    arg = _wat_float(arg_token, f"{op} argument")
                else:
                    arg = _wat_int(arg_token, f"{op} argument")
                body.append((op, arg))
                i += 2
            elif op in _MEMORY_INSTRUCTIONS:
                memarg = {}
                i += 1
                while i < len(items) and isinstance(items[i], str) \
                        and ("=" in items[i]) \
                        and items[i].split("=", 1)[0] in (
                            "offset", "align"):
                    key, _, raw = items[i].partition("=")
                    value = _wat_int(raw, f"{op} {key}")
                    if key == "align":
                        if value <= 0 or value & (value - 1):
                            _fail(f"bad align {value} in WAT {op}",
                                  "align= is a power-of-two byte "
                                  "alignment.")
                        memarg["align"] = value.bit_length() - 1
                    else:
                        memarg["offset"] = value
                    i += 1
                body.append((op, memarg or None))
            elif op in _BLOCK_OPS:
                # Optional inline (result <type>) follows the keyword.
                result = None
                if i + 1 < len(items) and isinstance(items[i + 1], list) \
                        and items[i + 1][:1] == ["result"]:
                    if len(items[i + 1]) != 2 \
                            or items[i + 1][1] not in _VALUE_TYPES:
                        _fail(f"bad block result {items[i + 1]!r}",
                              "Use (result i32/i64/f32/f64).")
                    result = items[i + 1][1]
                    i += 1
                body.append((op, result))
                i += 1
            elif op in _INSTRUCTIONS or op in ("else", "end",
                                               "memory.size",
                                               "memory.grow"):
                body.append(op)
                i += 1
            else:
                _fail(f"unsupported instruction {op!r} in WAT subset",
                      "Numeric arithmetic, locals, consts, memory "
                      "load/store, call and block/loop/if/else/end/"
                      "br only.")
        if not export:
            _fail("WAT function without (export \"name\")",
                  "Every function in the subset is exported; name it.")
        if internal_name:
            func_names[internal_name] = export
        functions.append({"name": export, "params": params,
                          "results": results, "locals": locals_,
                          "body": body})
    for body, index, ref in pending_calls:
        if ref not in func_names:
            _fail(f"call to unknown function {ref} in WAT",
                  "Call a declared (func $name ...) or imported "
                  "alias.")
        body[index] = ("call", func_names[ref])
    return encode_module(functions, memory_pages=memory_pages,
                         imports=imports,
                         memory_max_pages=memory_max,
                         export_memory=export_memory)


CLI_WIRING = '''\
# Coordinator: add "wasm-encode" to cli.py choices; dispatch:
#   from .wasm_encode import encode_graph_operations, WasmEncodeError
#   graph = _load(args.file, args.registry)  # check + systems-check first
#   try: blob = encode_graph_operations(graph)
#   except WasmEncodeError as exc: print(json.dumps(exc.diagnostics)); return 1
#   out = args.out or "module.wasm"; open(out, "wb").write(blob)
#   print(json.dumps({"out": out, "bytes": len(blob)}))
# rc3 optional flag: --bodies lowers operations that declare a numeric
# compute expression instead of capability gates:
#   from .wasm_encode import encode_graph_operation_bodies
#   blob = encode_graph_operation_bodies(graph)  # WASM002 lists any
#   # operation that cannot lower; never a partial module.
'''
