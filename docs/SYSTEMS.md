# Whole Systems edition

Whole can describe a system — services, daemons, drivers, kernel
modules and foreign-function bindings — in the same whole-product
graph it uses for web and native products, validate the capability
shape of that system, and eject skeletons for C, Rust, WebAssembly
and FFI.

Read the honest-limits section before believing any of that means
"Whole builds operating systems." It does not, yet, and the distance
between this slice and a bootable kernel is measured in years, not
releases. What is real is stated exactly, below.

## The design choice: no new constructs

A systems component is an existing `logic` node carrying a
`system_role:` field, and the product declares the target:

```text
product TinyOS {
  outcome: "A tiny operating system shape: tasks are scheduled, ..."
  non_goals: [bootable_kernel_claim, hardware_support_matrix]
  targets: [systems, wasm]
}

logic SchedulerService {
  system_role: service
  input: [name: Text, priority: Integer, memory_pages: Quantity]
  output: [next_task: Text]
  capabilities: [scheduling, memory, process, time]
  bounds: [memory:256MiB, scheduling:64_tasks]
  operations: [SpawnTask, ScheduleNext, TerminateTask]
  depends_on: [TimerKernelModule]
  privilege: user
  entry: "owns the run queue; picks the highest priority runnable task"
}
```

No `service` / `daemon` / `driver` parser kinds were added. That is
deliberate: the construct list is frozen for v1.0, and new kinds
would ripple through the checker, the quality/mutation gates, the
formatter, the LSP and every golden file. Riding on `logic` +
`policy` + `operation` + `entity` means a systems graph is judged by
the existing checker (W000–W038) and simulator exactly like any other
product — `examples/tinyos.whole` checks with **0 errors and
0 warnings** and simulates green — while `whole/systems.py` adds a
second, systems-only validation pass on top.

Roles: `service`, `daemon`, `driver`, `kernel_module`, `ffi`.
Plain `logic` nodes without `system_role:` are still declarative
rules and are ignored by the systems pass.

## Capability / permission model

Capabilities are declared per component, and optionally per operation
(`capabilities:` + `component:` fields the existing checker already
tolerates). The vocabulary:

`memory`, `io`, `network`, `filesystem`, `scheduling`, `process`,
`device`, `ipc`, `time`, `randomness`, `power`, `display`
(aliases `fs`, `net`, `sched`, `mmio`, `rng`, `clock`, `gpu` … are
normalised).

A capability without a bound is a blank cheque, so components declare
bounds as `capability:value` pairs: `bounds: [io:0x3F8-0x3FF,
memory:256MiB, filesystem:/tinyos/data]`. The ejected C and Rust
carry these as comments next to the capability mask, and every
operation stub checks the caller's capability set before its body.

### SYS diagnostics

Same shape as checker diagnostics (`{code, severity, node, line,
message, impact, repair}`), so an agent repairs them the same way:

| Code | Severity | Rule |
|---|---|---|
| SYS001 | error / warning | `systems` target with no components (error); components but no `systems` target (warning) |
| SYS002 | error | unknown `system_role` |
| SYS003 | error | unknown capability (component or operation) |
| SYS004 | error | driver with no capabilities, or a capability with no declared bound |
| SYS005 | error | `kernel_module` without a `safety_contract` |
| SYS006 | warning / error | daemon without `restart_policy` (warning); policy outside `always/on_failure/never/manual` (error) |
| SYS007 | warning | privileged capability (`device`/`memory`/`io`/`power`) held unbounded by a non-driver; `kernel_module` holding `network`/`filesystem` |
| SYS008 | error | operation naming an undeclared component, or needing a capability its component does not hold |
| SYS009 | error | `operations:`/`depends_on:` referencing undeclared nodes, or a `depends_on` cycle |
| SYS010 | error | FFI binding missing `symbol`/`ownership`/`nullability`/`unsafe_boundary`/`safety_contract` |
| SYS011 | error | FFI ownership/nullability, or `privilege`, outside its vocabulary |
| SYS012 | error | malformed bound, or a bound for an undeclared capability |
| SYS013 | warning | component with no operations (dead scope); service/daemon claiming `privilege: kernel` |

## What ejects

`whole.systems.eject_systems(graph, out_dir)` refuses on SYS errors
(warnings eject and are returned) and writes:

| File | What it is |
|---|---|
| `c/whole_systems.h` + `c/whole_systems.c` | C11 component lifecycle + operation stubs. Capability bitmask, `whole_capability_check`, per-component capability macros, bounds/safety contracts as comments. Compiles clean under `cc -std=c11 -Wall -Wextra -Werror` (tested, including a runtime probe: a call without the declared capabilities returns `WHOLE_ERR_CAPABILITY`, with them `WHOLE_ERR_NOT_IMPLEMENTED`). |
| `c/whole_ffi.h` + `ffi/ffi.json` | FFI declarations with ownership, nullability, unsafe boundary and safety contract attached, as a C header and a machine-readable manifest. |
| `rust/src/lib.rs` | `no_std`-shaped Rust: `CapabilitySet` bitflags type, `Component` trait, one struct per component, capability-checked operation functions returning `Result<(), WholeError>`, and an `extern "C"` block whose items carry `# Safety` docs from the declared contract. |
| `wasm/module.wat` | WebAssembly text module: exported linear memory, FFI bindings as `whole_ffi` imports, one exported function per operation with typed params (`Text`→`i32` pointer, `Integer`/`Quantity`/`Money`/`Id`→`i64`, `Decimal`→`f64`, `Boolean`/`Status`→`i32`). Result is an `i32` status code unless the operation declares a single typed `output:`, which becomes the result type. |
| `README-systems.md` | What the bundle is and is not. |

Individual emitters are public too: `emit_c_header`, `emit_c_source`,
`emit_rust`, `emit_wat`, `emit_ffi_header`, `ffi_manifest`,
`validate_wat` (structural sanity: balanced forms, exported memory,
well-formed exports — explicitly not a WASM validator).

### CLI wiring (coordinator)

This lane did not edit `cli.py`. The wiring snippet lives in
`whole.systems.CLI_WIRING`: add `systems-check` / `systems-eject` to
the argparse choices and dispatch to `validate_systems` /
`eject_systems`, printing JSON diagnostics like `check` does. Until
that lands, drive it from Python:

```python
from whole.parser import parse
from whole.checker import check, errors
from whole.systems import validate_systems, eject_systems

graph = parse(open("examples/tinyos.whole").read())
assert not errors(check(graph) + validate_systems(graph))
print(eject_systems(graph, "dist-systems"))
```

## The proof graph

`examples/tinyos.whole` is a tiny OS shape in one graph: scheduler,
filesystem and permission services; a log daemon with a restart
policy; a bounded serial driver; a timer kernel module with a safety
contract; two FFI bindings (clock, serial write); permission
grant/revoke operations; a boot journey, design, surface, budget and
boot workflow. It is a *shape proof*: the graph, checker, simulator,
capability validation and all four ejectors run green on it. It does
not boot, schedule a real task, or touch a real serial port.

## Honest limits

What is real today:

- The graph/compiler layer: declaration format, capability model,
  SYS validation with repairs, and deterministic skeleton emission
  for C, Rust, WAT and FFI, all covered by
  `tests/test_v10_systems.py` (the C skeleton is compiled and run in
  the test suite when `cc` is present).
- The same whole-scope discipline as the rest of Whole: a driver
  without bounds or a kernel module without a safety contract is
  refused with a structured repair, not silently generated.

What is **not** real, and must not be claimed:

- **No bootable kernel.** Booting needs a bootloader path, CPU mode
  transitions, paging, interrupt tables, a memory allocator, context
  switching and a target triple with a linker script — none of which
  a graph skeleton provides. That is a multi-year toolchain and
  hardware effort, and most of it is not code generation at all: it
  is hardware bring-up, driver work per device family, and years of
  correctness/security hardening.
- **No real drivers.** `SerialDriver` ejects a bounded stub. Talking
  to hardware means datasheets, timing, DMA, interrupt semantics and
  testing on the device.
- **Rust/WAT are skeletons, unverified by their toolchains here.**
  The Rust is `no_std`-shaped but ships no target, panic handler,
  allocator or boot path; the WAT is structurally validated
  (`validate_wat`) but assembling it needs `wat2wasm`/WABT and a host
  that supplies the `whole_ffi` imports. Neither `rustc` nor
  `wat2wasm` was available in the environment this slice was built
  in, so both are shape-tested, not toolchain-tested. The test suite
  compiles the Rust automatically where `rustc` exists.
- **Capabilities are checked at stub entry, not enforced by
  hardware.** Real enforcement needs memory protection / an MMU
  story, syscall boundaries and privilege separation in running
  code. The declaration is the contract those mechanisms would
  enforce; it is not itself enforcement.
- **Bounds are declared, not proven.** `memory:256MiB` is carried
  into the skeletons as a comment/mask; nothing yet proves a filled
  stub stays inside it.

## Roadmap (in dependency order)

1. CLI wiring (`systems-check` / `systems-eject`) and AGENTS.md
   construct-table entry for `system_role` — coordinator-owned.
2. Toolchain-verified emission: assemble the WAT with WABT in CI,
   compile the Rust for a real `no_std` target, and keep the C
   compile-and-probe test as the floor.
3. A hosted runtime slice: run the ejected services/daemon as
   ordinary user-space processes under a supervisor that enforces
   restart policies and capability checks at an IPC boundary. This
   is where "systems" first becomes runnable without kernel work.
4. WASM component execution: run operation functions in a WASM host
   with the `whole_ffi` imports supplied by the host, capability
   masks checked host-side.
5. Only then, kernel territory: one target (e.g. x86_64 via an
   existing bootloader, or a RISC-V board), timer + serial first,
   driven by the same graph. Each device family is its own driver
   project; budget accordingly and claim nothing ahead of hardware
   evidence.

## rc2 systems depth (Lane 1)

rc2 deepens each skeleton one honest step. Everything below is
covered by `tests/test_rc2_systems.py`; the environment it was built
in had node v24 and gcc 13, and **rustc was absent** — that fact
shapes what is claimed for Rust.

### WASM: a real binary, not just WAT (`whole/wasm_encode.py`)

`encode_module(functions)` encodes an actual `.wasm` binary — magic/
version, type, function, optional memory, export and code sections,
unsigned/signed LEB128 — from function specs (i32/i64 params, locals,
integer arithmetic/comparison, `block`/`loop`/`if`/`else`/`end`,
`br`/`br_if`, `call`, `drop`, `select`, wrap/extend), with a
stack-type check that refuses malformed input with structured
`WASM001` diagnostics. `encode_wat_subset(text)` assembles a flat
WAT subset (named/anonymous params and locals, exported functions);
imports, memory declarations, globals and folded forms are refused,
not guessed. `encode_arithmetic_module()` ships add/sub/mul/div_s/
rem_s plus `dispatch(op, a, b)`; `encode_graph_operations(graph)`
exports one capability gate per graph operation (`Op(caps) -> 0`
allowed / `1` capability refused) plus `dispatch(index, caps)`
(`3` for an unknown index) and an exported memory. The test suite
instantiates these binaries in Node (`WebAssembly.instantiate`) and
asserts the exported results — so the binary is host-validated, not
just plausible bytes. This supersedes the rc1 note that assembling
needs `wat2wasm` **for this subset only**: floats, memory load/store
instructions, imports, tables, globals, multi-value and SIMD are out
of subset, and operation *bodies* are still not lowered — the graph
module is the capability gate and dispatch, nothing more.

### C: a runtime that runs (`whole/c_runtime.py`)

`write_c_runtime(graph, out_dir)` ejects `c/whole_runtime.h/.c` plus
a self-checking probe: a capability table (the graph's components
baked in with their masks and bounds as comments; register/lookup/
check, denial as a status), a priority scheduler queue (higher
priority first, FIFO ties, cancel, fixed capacity), and a
filesystem-shaped in-memory store (absolute paths, `..` refused,
put/get/delete/exists, fixed capacity/value size). Plain C11, no
allocation. Tests compile it with `gcc -std=c11 -Wall -Wextra
-Werror` and **run** the probe: scheduler order, capability denial
and store put/get are asserted at runtime, including denial against
the baked-in TinyOS table. It is a user-space slice — it schedules
array entries, not processes, and the store is memory, not a disk.

### Rust: skeleton, structurally checked only

`emit_rust_runtime(graph)` mirrors the C runtime as `no_std`-shaped
Rust (capability set, component table, scheduler, store).
`validate_rust_skeleton` checks shape: balanced delimiters outside
strings/comments, required items, no `std::` paths. **rustc was
absent from the build environment, so this Rust has never been
compiled here.** The test suite compiles it automatically where
rustc exists; until then it is a checked shape, not verified code,
and it still has no target, panic handler, allocator or boot path.

### Boot image: shaped like one, is not one (`whole/bootimage.py`)

`write_bootimage(graph, out_dir)` writes `boot/multiboot_header.bin`
(a 12-byte Multiboot v1 header — magic `0x1BADB002`, flags, checksum
satisfying the `(magic + flags + checksum) mod 2^32 == 0` invariant —
followed by an ASCII `WHOLE-NOT-A-BOOTABLE-KERNEL` label; there is
no executable code), `boot/linker.ld` (1MiB load, `.multiboot` first,
`ENTRY(_start)` that nobody provides), `boot/README-BOOTIMAGE.md`
and a hashed `boot/manifest.json` with `"bootable": false`. Every
file is labelled NOT A BOOTABLE KERNEL. Entry code, stack, paging,
interrupt tables, allocator, drivers and hardware bring-up remain
exactly as far away as the honest-limits section says.

### Driver sandbox: the contract, simulated (`whole/driver_sandbox.py`)

`DriverSandbox.from_graph(graph, "SerialDriver")` simulates driver
calls against the declared capabilities and bounds: `io_read`/
`io_write` against port ranges (`io:0x3F8-0x3FF`), `memory_read`/
`memory_write` against size bounds (`memory:256MiB`), `device_open`
against declared devices, `fs_open` against path roots. Undeclared
capabilities, unbounded capabilities and out-of-bounds targets are
denied with reasons; every call, allowed or denied, is audit-logged
(`audit_log()`, `summary()`, `simulate_calls(...)`). This proves the
declared contract is executable and testable; it is a Python
simulation, not hardware enforcement — no MMU is programmed and no
device is touched.

### CLI wiring suggestions (coordinator)

This lane did not edit `cli.py`. Each module carries a `CLI_WIRING`
snippet: `wasm-encode` (graph operations to `module.wasm`),
`systems-runtime` (C runtime + probe, Rust runtime skeleton),
`systems-bootimage` (help text must say NOT a bootable kernel) and
`systems-sandbox` (simulate calls from a JSON list, print the audit).
Until wired, drive them from Python:

```python
from whole.parser import parse
from whole.wasm_encode import encode_graph_operations
from whole.c_runtime import write_c_runtime, emit_rust_runtime
from whole.bootimage import write_bootimage
from whole.driver_sandbox import DriverSandbox, simulate_calls

graph = parse(open("examples/tinyos.whole").read())
blob = encode_graph_operations(graph)          # real .wasm bytes
write_c_runtime(graph, "dist-systems")         # + probe to compile/run
rust = emit_rust_runtime(graph)                # shape-checked only
write_bootimage(graph, "dist-systems")         # NOT bootable, labelled
sandbox = DriverSandbox.from_graph(graph, "SerialDriver")
print(simulate_calls(sandbox, [("io_write",
                                {"port": 0x3F8, "value": 65})]))
```

## rc3 systems depth (Lane 3)

rc3 deepens the rc2 slice again. Everything below is covered by
`tests/test_systems_rc3.py` (Node-instantiated WASM, gcc-compiled C
run as separate processes, sandbox fault injection). The rc2
assertions that floats, memory instructions, imports and WAT
memory/import forms are *refused* are superseded by this section.

### WASM: floats, linear memory, host imports (`whole/wasm_encode.py`)

`encode_module(functions, memory_pages=None, exports=None,
imports=None, memory_max_pages=None, export_memory=True)` now also
encodes:

- **f32/f64** params/locals/results, `f32.const`/`f64.const`, float
  arithmetic (`abs neg ceil floor trunc nearest sqrt add sub mul div
  min max copysign`), float comparisons, and the numeric conversion
  family (trunc/convert/demote/promote/reinterpret, wrap/extend).
- **Linear memory**: memory section with optional maximum,
  load/store for i32/i64/f32/f64 including sub-width forms
  (`i32.load8_u`, `i64.store32`, …) with memarg offset/alignment
  (alignment above natural is refused, matching host validation),
  and `memory.size`/`memory.grow`. Memory instructions without a
  declared memory are a structured `WASM001`, never encoded blind.
- **Imports section**: host functions only
  (`{"module": "env", "name": "host_double", "params": [...],
  "results": [...], "alias": optional}`); imports take the first
  function indices, bodies `call` them by alias, and exports may
  re-export them. Imported memory/globals/tables are refused.

The WAT subset grew with it: `(memory [(export "memory")] min
[max])`, `(import "mod" "name" (func $alias (param ...) (result
...)))`, f32/f64 types and consts (decimal/hex/`inf`/`nan`; payload
NaNs refused), memory instructions with `offset=`/`align=`,
`memory.size`/`grow`, and `call $name` (forward references work).
Still out of subset: globals, tables, multi-value, SIMD, threads,
tail calls, sign-extension ops, folded instruction forms.

### Operation lowering: arithmetic/guard subset to real bodies

`lower_operation(spec)` / `encode_lowered_operations(specs)` /
`evaluate_operation_spec(spec, args, caps=None)` compile a defined
subset of Whole operation expressions (the `whole.primitives`
grammar) to a WASM function `Op([caps: i32] params...) -> result`:

```python
spec = {"name": "ChargeFee",
        "params": [("amount", "i64"), ("rate", "f64")],
        "result": "f64",
        "guard": "amount > 0 and rate >= 0.0",
        "guard_failure": "return",        # or "trap"
        "guard_return": -1,               # return-mode value
        "capability_mask": 8,             # optional caps parameter
        "expr": "amount * rate + 1.5"}    # or "compute"
```

Subset: bare parameter references, int/float/bool literals,
`+ - * /` (integer division is truncating `div_s` and traps on zero
and `INT_MIN / -1`, exactly like WASM), `%` (integer `rem_s` only),
comparisons (`= == != < <= > >=`), `and`/`or`/`not` over i32
operands with **short-circuit** evaluation (a guard like
`b != 0 and a / b > 2` does not trap), `in`/`not in` over a list,
unary `-`, parentheses. Promotion is widening only
(i32 → i64 → f64; f32 stays f32 beside i32/f32 and promotes beside
i64/f64); a float literal adopts f32 beside an f32 operand.
Capability refusal and guard failure share one failure path:
`guard_return` (default `-1` for integer results, `NaN` for float)
in return mode, `unreachable` in trap mode.

Everything else is a structured **`WASM002`** diagnostic with a
repair, never silent wrong code: dotted references
(`member.status`), string/null literals, floor division `//`
(floor semantics differ from `div_s` for negatives and are not
approximated), float `%`, unknown references, non-comparison
guards, and narrowing result coercions (i64 → i32, float → int).

Graph operations opt in with a numeric compute expression:

```text
operation ChargeFee {
  input: [amount: Money, rate: Decimal]
  guard: "amount > 0"
  compute: "amount * rate"
  output: [charged: Decimal]
  capabilities: [filesystem]
  guard_failure: return
  guard_return: -1
}
```

`encode_graph_operation_bodies(graph, names=None)` lowers
`Op(caps, inputs...) -> result` (Integer/Quantity/Money/Id → i64,
Decimal → f64, Boolean/Status → i32, following the WAT type map).
An operation without `compute`, or with non-numeric inputs/output,
is refused **by name together with every other non-lowerable
operation** — partial lowering is never silent; pass `names=[...]`
to lower a named subset. TinyOS operations declare no `compute`,
so whole-graph body lowering of TinyOS refuses and lists them; the
rc2 capability-gate module (`encode_graph_operations`) is unchanged.

The test suite generates seeded cases across seven specs
(integer/float/f32 arithmetic, guards, comparisons, `in`, capability
mask) and compares Node execution against
`evaluate_operation_spec`, plus a `whole.primitives` cross-check
where semantics coincide. Honest limits: the Python evaluator
rounds f32 through an f64 intermediate (rare double-rounding
differences from hardware f32 are possible), integer literals pass
through the expression parser's float reading (very large literals
lose precision before lowering and out-of-i64 values are refused),
and prose effects, entity state and journeys are not lowered —
only the declared compute expression and guards.

### C runtime: persistence across restarts (`whole/c_runtime.py`)

`whole_rt_save(rt, path)` / `whole_rt_load(rt, path)` serialise the
whole runtime — component table, scheduler queue **including its
FIFO sequence counter**, and the store (binary values included) —
to a bounded text state file:

```text
WHOLE_RT_STATE 1
components <n>            C <hexname> <hexrole> <caps>
tasks <n> <next_sequence> T <id> <priority> <sequence> <hexname>
store <n>                 S <hexpath> <length> <hexdata|->
checksum <8 hex digits>   (FNV-1a over every preceding byte)
END
```

Save writes `<path>.tmp` and renames over `<path>`. Load is strict
and all-or-nothing: magic/version, counts against the fixed
capacities, duplicate components/tasks/paths, task sequence
uniqueness and `< next_sequence`, store path rules and value
lengths, checksum, exact `END` with no trailing bytes, and a hard
size bound (`WHOLE_RT_STATE_MAX_BYTES`, 262144) are all validated
into a scratch runtime first. Corrupt, truncated, tampered or
oversized state returns `WHOLE_RT_ERR_CORRUPT` (7) and the live
runtime is byte-for-byte unchanged; a missing file is
`WHOLE_RT_ERR_NOT_FOUND`, unwritable paths `WHOLE_RT_ERR_IO` (8).
`c/whole_runtime_persistence_probe.c` (`save|load|expect-corrupt
<path>`) proves restore across separate processes in the tests,
including that a task enqueued after restore queues behind restored
same-priority tasks. Persistence is hosted file I/O (`stdio`) and
load/save are not reentrant or thread-safe, like the rest of the
runtime; the Rust skeleton has no filesystem and no equivalent —
it remains structurally checked only where rustc is absent.

### Driver sandbox: fault injection (`whole/driver_sandbox.py`)

`DriverSandbox.call_with_fault(action, fault, **kwargs)` injects a
fault into one simulated call and returns the usual result plus a
structured `result["fault"]` report (also `fault_report()` /
`fault_summary()`):

- **`timeout`** (`deadline_ms`, `elapsed_ms`; simulated time, never
  a real sleep): over deadline, the call is contained before any
  state change.
- **`oversized_buffer`** (`buffer_size`, `max_buffer_bytes`, default
  cap `MAX_BUFFER_BYTES` = 65536): refused pre-call. A plain
  `call(..., buffer_size=...)` over the cap is refused too.
- **`capability_violation_mid_op`** (`capability`): the call lands,
  then an undeclared capability is attempted, denied, and the
  partial device state (registers, open devices/files, memory
  regions) is **rolled back** to the pre-call snapshot.
- **`repeated_failure`** (`times`): each attempt fails without
  touching state; after `circuit_threshold` consecutive faults
  (default 3) the circuit breaker opens and every later call —
  dispatched or direct — is refused fast until `reset_circuit()`.
  A successful call clears the consecutive count; ordinary
  capability denials do not count as faults.

Every report carries `triggered`, `contained`, `state_unchanged`
and before/after SHA-256 state digests (the audit log is excluded:
recording the fault is the point, and it always grows). A malformed
fault spec raises `DriverSandboxError`; the faulted call itself
never raises. This is still a Python simulation of the declared
contract — containment here proves the contract and the rollback
discipline, not hardware isolation.

### CLI wiring suggestions (coordinator, rc3)

No CLI change is required for rc3. Optional: a `--bodies` flag on
`wasm-encode` dispatching to `encode_graph_operation_bodies`
(snippet in `whole.wasm_encode.CLI_WIRING`), fault entries in the
`systems-sandbox` JSON list (snippet in
`whole.driver_sandbox.CLI_WIRING`). `systems-runtime` already emits
the persistence probe with the rest of the C runtime.
