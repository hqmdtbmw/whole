"""Whole Systems edition: services, daemons, drivers, kernel modules, FFI.

Design choice (v1.0.0-rc1, Lane 7): **no parser change.** A systems
component is an existing ``logic`` node carrying a ``system_role:``
field, and the product declares ``targets: [systems, ...]``. That keeps
the frozen construct list, the checker (W000-W038) and the quality /
mutation gates completely untouched: a systems graph is still an
ordinary Whole graph that the existing checker and simulator judge,
and this module adds a second, systems-only validation pass
(``SYS0xx`` diagnostics, same shape as checker diagnostics) plus
skeleton ejectors for C, Rust (``no_std``-shaped), WebAssembly text
(WAT) and FFI declarations.

Declaration format (all fields are ordinary ``key: value`` fields)::

    product TinyOS {
      outcome: "..."
      targets: [systems, wasm]
    }

    logic SchedulerService {
      system_role: service          # service|daemon|driver|kernel_module|ffi
      input: [name: Text, priority: Integer]
      output: [next_task: Text]
      capabilities: [scheduling, memory, process]
      bounds: [memory:256MiB, scheduling:64_tasks]
      operations: [SpawnTask, ScheduleNext]
      depends_on: [TimerKernelModule]
      privilege: kernel             # kernel|user (default user)
      entry: "owns the run queue"
    }

    logic SerialDriver {
      system_role: driver
      input: [port: Integer]
      output: [written: Integer]
      capabilities: [device, io]
      bounds: [io:0x3F8-0x3FF, device:serial0]   # required for drivers
      safety_contract: "touches only the declared port range; ..."
    }

    logic ClockFfi {
      system_role: ffi
      input: [clock_id: Integer]
      output: [now_ns: Integer]
      capabilities: [time]
      symbol: whole_clock_now
      library: libtinyos_clock
      ownership: borrowed           # borrowed|owned|transferred
      nullability: non_null         # non_null|nullable
      unsafe_boundary: "caller must pass a valid clock_id; ..."
      safety_contract: "pure, thread-safe, negative return is an error"
    }

Operations opt into the capability model with two optional fields the
existing checker already tolerates::

    operation SpawnTask {
      actor: Operator
      input: [name: Text]
      effect: "create Task with status runnable"
      failure: "OutOfMemory: refuse, never overcommit"
      capabilities: [scheduling, memory]
      component: SchedulerService
    }

Honest limits: this module validates the declared shape and ejects
compilable-shaped skeletons with capability checks. It does **not**
produce a bootable kernel, a scheduler that runs, device drivers that
touch hardware, or a WASM binary. See docs/SYSTEMS.md.
"""
import json
import os
import re

from .parser import by_kind
from . import typed as _typed

# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------

#: Canonical capabilities a component / operation may declare.
CAPABILITIES = (
    "memory", "io", "network", "filesystem", "scheduling", "process",
    "device", "ipc", "time", "randomness", "power", "display",
)
_CAPABILITY_SET = frozenset(CAPABILITIES)
CAPABILITY_ALIASES = {
    "fs": "filesystem", "file_system": "filesystem",
    "net": "network", "sched": "scheduling", "scheduler": "scheduling",
    "mmio": "device", "hardware": "device", "rng": "randomness",
    "random": "randomness", "clock": "time", "gpu": "display",
    "screen": "display",
}
#: Capabilities that reach hardware / raw memory. Holding one without a
#: declared bound is exactly how a "tiny" component becomes unbounded.
PRIVILEGED_CAPABILITIES = frozenset({"device", "memory", "io", "power"})

ROLES = ("service", "daemon", "driver", "kernel_module", "ffi")
ROLE_ALIASES = {
    "kernel-module": "kernel_module", "kernelmodule": "kernel_module",
    "module": "kernel_module", "ffi_binding": "ffi", "binding": "ffi",
    "foreign": "ffi",
}
RESTART_POLICIES = ("always", "on_failure", "never", "manual")
OWNERSHIP_KINDS = ("borrowed", "owned", "transferred")
NULLABILITY_KINDS = ("non_null", "nullable")
PRIVILEGE_KINDS = ("kernel", "user")

#: Targets this edition understands on ``product.targets``.
SYSTEMS_TARGETS = ("systems", "c", "rust", "wasm")


class SystemsError(ValueError):
    """Raised by eject_systems when SYS validation has errors."""

    def __init__(self, diagnostics):
        self.diagnostics = diagnostics
        codes = ", ".join(sorted({d["code"] for d in diagnostics}))
        super().__init__(
            f"systems validation failed ({codes}); fix the SYS "
            "diagnostics before ejecting")


# ---------------------------------------------------------------------------
# Small helpers (mirroring checker.py conventions)
# ---------------------------------------------------------------------------

def _list(value):
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    text = str(value).strip()
    if not text:
        return []
    if "," in text:
        return [p.strip() for p in text.split(",") if p.strip()]
    return [text]


def _text(value):
    if isinstance(value, list):
        return " ".join(str(v) for v in value)
    return str(value or "").strip()


def _diag(code, node, message, impact, repair, severity="error"):
    return {
        "code": code, "severity": severity,
        "node": node["id"] if node else None,
        "line": node.get("line") if node else None,
        "message": message, "impact": impact, "repair": repair,
    }


def normalize_capability(raw):
    """Canonical capability name, or None if not in the vocabulary."""
    text = str(raw or "").strip().lower().replace("-", "_")
    if text in _CAPABILITY_SET:
        return text
    return CAPABILITY_ALIASES.get(text)


def normalize_role(raw):
    text = str(raw or "").strip().lower()
    if text in ROLES:
        return text
    return ROLE_ALIASES.get(text) or ROLE_ALIASES.get(
        text.replace("-", "_"))


def _snake(name):
    s = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", str(name))
    s = re.sub(r"[^A-Za-z0-9_]+", "_", s).strip("_").lower()
    return s or "component"


def _c_ident(name, fallback="value"):
    s = re.sub(r"[^A-Za-z0-9_]+", "_", str(name)).strip("_")
    if not s or s[0].isdigit():
        s = fallback + ("_" + s if s else "")
    return s


def _comment(text):
    """One-line, comment-safe rendering of declared prose."""
    return re.sub(r"\s+", " ", str(text or "")).replace("*/", "* /").strip()


# ---------------------------------------------------------------------------
# Reading the systems declaration out of the graph
# ---------------------------------------------------------------------------

def product_targets(graph):
    products = by_kind(graph, "product")
    if not products:
        return []
    return [t.lower() for t in _list(products[0]["fields"].get("targets"))]


def _parse_bounds(raw):
    """``[memory:256MiB, io:0x3F8-0x3FF]`` -> ({cap: [bound, ...]}, [bad]).

    A bound without ``capability:value`` shape is reported, not guessed.
    """
    bounds, bad = {}, []
    for item in _list(raw):
        if ":" not in item:
            bad.append(item)
            continue
        cap_raw, value = item.split(":", 1)
        cap = normalize_capability(cap_raw)
        if cap is None or not value.strip():
            bad.append(item)
            continue
        bounds.setdefault(cap, []).append(value.strip())
    return bounds, bad


def _typed_io(node, key):
    """[(name, canonical_type_or_None)] for a logic/operation io field.

    ``input:`` items are type-parsed by the parser into ``input_types``;
    ``output:`` items keep their ``name: Type`` spelling, so both paths
    are normalised here through whole.typed.
    """
    names = _typed.input_names(node) if key == "input" else [
        _typed.parse_field_spec(item)[0]
        for item in _list(node["fields"].get(key))]
    recorded = node.get("input_types", {}) if key == "input" else {}
    out = []
    raw_items = _list(node["fields"].get(key))
    for i, name in enumerate(names):
        type_name = recorded.get(name)
        if not type_name and i < len(raw_items):
            type_name = _typed.parse_field_spec(raw_items[i])[1]
        out.append((name, _typed.canonical_type(type_name) if type_name
                    else None))
    return out


def components(graph):
    """Systems components declared in the graph, in declaration order.

    A component is a ``logic`` node with a ``system_role:`` field.
    Plain logic nodes (rules) are not components and are ignored here,
    exactly as the existing checker treats them.
    """
    result = []
    for node in by_kind(graph, "logic"):
        fields = node["fields"]
        if "system_role" not in fields:
            continue
        raw_role = _text(fields.get("system_role"))
        caps_raw = _list(fields.get("capabilities"))
        bounds, bad_bounds = _parse_bounds(fields.get("bounds"))
        result.append({
            "name": node["name"],
            "node_id": node["id"],
            "line": node.get("line"),
            "node": node,
            "role": normalize_role(raw_role),
            "raw_role": raw_role,
            "capabilities": [normalize_capability(c) for c in caps_raw],
            "capabilities_raw": caps_raw,
            "bounds": bounds,
            "bad_bounds": bad_bounds,
            "operations": _list(fields.get("operations")),
            "depends_on": _list(fields.get("depends_on")),
            "privilege": _text(fields.get("privilege")) or "user",
            "restart_policy": _text(fields.get("restart_policy")),
            "safety_contract": _text(fields.get("safety_contract")),
            "entry": _text(fields.get("entry")),
            "input": _typed_io(node, "input"),
            "output": _typed_io(node, "output"),
            # FFI-only fields (empty for other roles)
            "symbol": _text(fields.get("symbol")),
            "library": _text(fields.get("library")),
            "ownership": _text(fields.get("ownership")).lower(),
            "nullability": _text(fields.get("nullability")).lower()
                           .replace("-", "_"),
            "unsafe_boundary": _text(fields.get("unsafe_boundary")),
        })
    return result


def ffi_declarations(graph):
    """FFI bindings as plain dicts (the validated safety contract)."""
    return [{
        "name": c["name"], "symbol": c["symbol"], "library": c["library"],
        "ownership": c["ownership"], "nullability": c["nullability"],
        "unsafe_boundary": c["unsafe_boundary"],
        "safety_contract": c["safety_contract"],
        "capabilities": [x for x in c["capabilities"] if x],
        "bounds": c["bounds"],
        "input": [{"name": n, "type": t} for n, t in c["input"]],
        "output": [{"name": n, "type": t} for n, t in c["output"]],
    } for c in components(graph) if c["role"] == "ffi"]


def _operation_info(graph):
    info = []
    for node in by_kind(graph, "operation"):
        fields = node["fields"]
        caps_raw = _list(fields.get("capabilities"))
        info.append({
            "name": node["name"], "node": node,
            "actor": _text(fields.get("actor")),
            "input": _typed_io(node, "input"),
            "output": _typed_io(node, "output"),
            "capabilities": [normalize_capability(c) for c in caps_raw],
            "capabilities_raw": caps_raw,
            "component": _text(fields.get("component")),
            "effect": _text(fields.get("effect")),
            "failure": _text(fields.get("failure")),
        })
    return info


# ---------------------------------------------------------------------------
# Validation: SYS0xx diagnostics (same shape as checker diagnostics)
#
# SYS001 error/warning  systems target with no components (error);
#                       components but no systems target (warning)
# SYS002 error          unknown system_role
# SYS003 error          unknown capability (component or operation)
# SYS004 error          driver with no capabilities, or a capability
#                       with no declared bound
# SYS005 error          kernel_module without a safety_contract
# SYS006 warning/error  daemon without restart_policy (warning);
#                       restart_policy outside the vocabulary (error)
# SYS007 warning        privileged capability (device/memory/io/power)
#                       held without a bound by a non-driver, or a
#                       kernel_module reaching for network/filesystem
# SYS008 error          operation naming an undeclared component, or
#                       needing a capability its component does not hold
# SYS009 error          component operations/depends_on referencing an
#                       undeclared operation/component, or a depends_on
#                       cycle
# SYS010 error          FFI binding missing symbol / ownership /
#                       nullability / unsafe_boundary / safety_contract
# SYS011 error          FFI ownership/nullability outside the vocabulary,
#                       or privilege outside kernel|user
# SYS012 error          malformed bound, or a bound for a capability the
#                       component does not declare
# SYS013 warning        component with no operations (dead scope), or a
#                       service/daemon claiming kernel privilege
# ---------------------------------------------------------------------------

def validate_systems(graph):
    """Systems-only validation pass. Returns [diagnostic, ...].

    This never replaces the main checker: run ``whole.checker.check``
    for scope (W0xx) and this for the systems shape (SYS0xx).
    """
    diags = []
    comps = components(graph)
    ops = _operation_info(graph)
    op_names = {o["name"] for o in ops}
    comp_by_name = {c["name"]: c for c in comps}
    targets = product_targets(graph)
    products = by_kind(graph, "product")
    product = products[0] if products else None

    # SYS001 -- target/component agreement
    if "systems" in targets and not comps:
        diags.append(_diag(
            "SYS001", product,
            "product targets systems but declares no systems components "
            "(logic nodes with system_role:)",
            ["the systems target would eject an empty skeleton"],
            "Add at least one logic node with system_role: service "
            "(or daemon/driver/kernel_module/ffi), or drop systems "
            "from targets."))
    if comps and "systems" not in targets:
        diags.append(_diag(
            "SYS001", product,
            f"{len(comps)} systems component(s) declared but product "
            "targets does not include systems",
            ["components exist that no declared target will eject"],
            "Add systems to product targets, e.g. "
            "targets: [systems, wasm].",
            severity="warning"))

    for comp in comps:
        node = comp["node"]
        role = comp["role"]

        # SYS002 -- role vocabulary
        if role is None:
            diags.append(_diag(
                "SYS002", node,
                f"component {comp['name']} has unknown system_role "
                f"{comp['raw_role']!r}",
                ["the ejectors cannot tell what this component is"],
                f"Use one of {list(ROLES)} as system_role."))
            continue

        # SYS003 -- capability vocabulary
        for raw, canon in zip(comp["capabilities_raw"],
                              comp["capabilities"]):
            if canon is None:
                diags.append(_diag(
                    "SYS003", node,
                    f"component {comp['name']} declares unknown "
                    f"capability {raw!r}",
                    ["an unknown capability cannot be checked or ejected"],
                    f"Use one of {list(CAPABILITIES)} "
                    f"(aliases: {sorted(CAPABILITY_ALIASES)})."))
        held = {c for c in comp["capabilities"] if c}

        # SYS012 -- bound shape and agreement
        for bad in comp["bad_bounds"]:
            diags.append(_diag(
                "SYS012", node,
                f"component {comp['name']} bound {bad!r} is not "
                "capability:value",
                ["an unparseable bound bounds nothing"],
                "Write bounds as bounds: [memory:256MiB, "
                "io:0x3F8-0x3FF]."))
        for cap in sorted(comp["bounds"]):
            if cap not in held:
                diags.append(_diag(
                    "SYS012", node,
                    f"component {comp['name']} bounds capability "
                    f"{cap!r} it does not declare",
                    ["the bound and the capability list disagree"],
                    f"Add {cap} to capabilities, or remove its bound."))

        # SYS004 -- drivers are bounded or refused
        if role == "driver":
            if not held:
                diags.append(_diag(
                    "SYS004", node,
                    f"driver {comp['name']} declares no capabilities",
                    ["a driver with no declared reach can touch "
                     "anything"],
                    "Declare capabilities and a bound for each, e.g. "
                    "capabilities: [device, io] bounds: "
                    "[io:0x3F8-0x3FF, device:serial0]."))
            for cap in sorted(held - set(comp["bounds"])):
                diags.append(_diag(
                    "SYS004", node,
                    f"driver {comp['name']} holds capability {cap!r} "
                    "with no declared bound",
                    [f"unbounded {cap} access from a driver"],
                    f"Add a {cap}:<bound> entry to bounds, e.g. "
                    f"bounds: [{cap}:<limit>]."))

        # SYS005 -- kernel modules carry a safety contract
        if role == "kernel_module" and not comp["safety_contract"]:
            diags.append(_diag(
                "SYS005", node,
                f"kernel_module {comp['name']} has no safety_contract",
                ["kernel code with no stated safety obligations"],
                "Add safety_contract: \"...\" stating allocation, "
                "blocking and interrupt-context obligations."))

        # SYS006 -- daemons declare how they come back
        if role == "daemon" and not comp["restart_policy"]:
            diags.append(_diag(
                "SYS006", node,
                f"daemon {comp['name']} declares no restart_policy",
                ["when it dies, nobody knows whether it returns"],
                "Add restart_policy: on_failure (or always / never / "
                "manual).",
                severity="warning"))
        if comp["restart_policy"] and \
                comp["restart_policy"] not in RESTART_POLICIES:
            diags.append(_diag(
                "SYS006", node,
                f"component {comp['name']} restart_policy "
                f"{comp['restart_policy']!r} is not one of "
                f"{list(RESTART_POLICIES)}",
                ["a supervisor cannot honour an unknown policy"],
                f"Use one of {list(RESTART_POLICIES)}."))

        # SYS007 -- privileged reach without a bound / kernel attack surface
        if role != "driver":
            for cap in sorted((held & PRIVILEGED_CAPABILITIES)
                              - set(comp["bounds"])):
                diags.append(_diag(
                    "SYS007", node,
                    f"{role} {comp['name']} holds privileged capability "
                    f"{cap!r} with no declared bound",
                    [f"unbounded {cap} access outside a driver"],
                    f"Add a {cap}:<bound> entry to bounds, or drop "
                    f"{cap} from capabilities.",
                    severity="warning"))
        if role == "kernel_module":
            for cap in sorted(held & {"network", "filesystem"}):
                diags.append(_diag(
                    "SYS007", node,
                    f"kernel_module {comp['name']} holds {cap!r}: a "
                    "large attack surface in kernel context",
                    ["kernel compromise through a complex subsystem"],
                    f"Move {cap} work to a user-privilege service and "
                    "talk to it over ipc, or record why it must stay.",
                    severity="warning"))

        # SYS009 -- component references resolve
        for ref in comp["operations"]:
            if ref not in op_names:
                diags.append(_diag(
                    "SYS009", node,
                    f"component {comp['name']} operations references "
                    f"undeclared operation {ref!r}",
                    ["the component claims work that does not exist"],
                    f"Add operation {ref}, or fix the name."))
        for ref in comp["depends_on"]:
            if ref not in comp_by_name:
                diags.append(_diag(
                    "SYS009", node,
                    f"component {comp['name']} depends_on undeclared "
                    f"component {ref!r}",
                    ["boot order cannot be derived"],
                    f"Add a logic node {ref} with a system_role, or "
                    "fix the name."))

        # SYS010 / SYS011 -- FFI safety contract
        if role == "ffi":
            missing = [f for f in ("symbol", "ownership", "nullability",
                                   "unsafe_boundary", "safety_contract")
                       if not comp[f]]
            if missing:
                diags.append(_diag(
                    "SYS010", node,
                    f"ffi binding {comp['name']} missing {missing}",
                    ["foreign code with an unstated safety contract"],
                    "Declare symbol, ownership (borrowed|owned|"
                    "transferred), nullability (non_null|nullable), "
                    "unsafe_boundary and safety_contract."))
            if comp["ownership"] and \
                    comp["ownership"] not in OWNERSHIP_KINDS:
                diags.append(_diag(
                    "SYS011", node,
                    f"ffi binding {comp['name']} ownership "
                    f"{comp['ownership']!r} is not one of "
                    f"{list(OWNERSHIP_KINDS)}",
                    ["nobody knows who frees what crosses the boundary"],
                    f"Use one of {list(OWNERSHIP_KINDS)}."))
            if comp["nullability"] and \
                    comp["nullability"] not in NULLABILITY_KINDS:
                diags.append(_diag(
                    "SYS011", node,
                    f"ffi binding {comp['name']} nullability "
                    f"{comp['nullability']!r} is not one of "
                    f"{list(NULLABILITY_KINDS)}",
                    ["a null crossing the boundary is undefined behaviour"],
                    f"Use one of {list(NULLABILITY_KINDS)}."))

        # SYS011 -- privilege vocabulary
        if comp["privilege"] not in PRIVILEGE_KINDS:
            diags.append(_diag(
                "SYS011", node,
                f"component {comp['name']} privilege "
                f"{comp['privilege']!r} is not kernel or user",
                ["privilege separation cannot be ejected"],
                "Use privilege: kernel or privilege: user."))

        # SYS013 -- dead scope / privilege smell
        if role in ("service", "daemon", "driver", "kernel_module") \
                and not comp["operations"]:
            diags.append(_diag(
                "SYS013", node,
                f"{role} {comp['name']} declares no operations",
                ["dead scope: a component that does nothing declared"],
                "List the operations it owns, or remove the component.",
                severity="warning"))
        if role in ("service", "daemon") \
                and comp["privilege"] == "kernel":
            diags.append(_diag(
                "SYS013", node,
                f"{role} {comp['name']} claims kernel privilege",
                ["a service bug becomes a kernel compromise"],
                "Run it at privilege: user and reach the kernel "
                "through a bounded driver/kernel_module, or record "
                "why it must be kernel-resident.",
                severity="warning"))

    # SYS009 -- depends_on cycles
    reported = set()
    for comp in comps:
        chain, index, current = [], {}, comp["name"]
        while current in comp_by_name and current not in index:
            index[current] = len(chain)
            chain.append(current)
            deps = [d for d in comp_by_name[current]["depends_on"]
                    if d in comp_by_name]
            current = deps[0] if deps else None
        if current in index:
            cycle = frozenset(chain[index[current]:])
            if cycle not in reported:
                reported.add(cycle)
                diags.append(_diag(
                    "SYS009", comp_by_name[chain[index[current]]]["node"],
                    "depends_on cycle: " + " -> ".join(
                        chain[index[current]:] + [current]),
                    ["no boot order satisfies a cycle"],
                    "Break the cycle: one component must start without "
                    "the other."))

    # SYS003 / SYS008 -- operation capability claims
    for op in ops:
        node = op["node"]
        for raw, canon in zip(op["capabilities_raw"], op["capabilities"]):
            if canon is None:
                diags.append(_diag(
                    "SYS003", node,
                    f"operation {op['name']} declares unknown "
                    f"capability {raw!r}",
                    ["an unknown capability cannot be checked"],
                    f"Use one of {list(CAPABILITIES)}."))
        needed = {c for c in op["capabilities"] if c}
        if op["component"]:
            owner = comp_by_name.get(op["component"])
            if owner is None:
                diags.append(_diag(
                    "SYS008", node,
                    f"operation {op['name']} names undeclared component "
                    f"{op['component']!r}",
                    ["the operation runs nowhere declared"],
                    f"Add logic {op['component']} with a system_role, "
                    "or fix the component name."))
            else:
                held = {c for c in owner["capabilities"] if c}
                for cap in sorted(needed - held):
                    diags.append(_diag(
                        "SYS008", node,
                        f"operation {op['name']} needs capability "
                        f"{cap!r} that component {owner['name']} does "
                        "not hold",
                        ["the capability check would refuse every call"],
                        f"Add {cap} to {owner['name']} capabilities "
                        "(with a bound), or move the operation."))
        elif needed and comps:
            held_anywhere = set()
            for comp in comps:
                held_anywhere |= {c for c in comp["capabilities"] if c}
            for cap in sorted(needed - held_anywhere):
                diags.append(_diag(
                    "SYS008", node,
                    f"operation {op['name']} needs capability {cap!r} "
                    "that no declared component holds",
                    ["nothing in the system may perform this operation"],
                    f"Declare a component holding {cap}, and name it "
                    f"with component: on {op['name']}."))
    return diags


#: Alias matching checker.check naming.
check_systems = validate_systems


def systems_errors(diags):
    return [d for d in diags if d["severity"] == "error"]


# ---------------------------------------------------------------------------
# Type lowering (one table per target; untyped inputs lower to the
# target's opaque integer handle and are marked TODO(owner) in output)
# ---------------------------------------------------------------------------

_C_TYPES = {
    "Text": "const char *", "Email": "const char *", "Phone": "const char *",
    "Url": "const char *", "Integer": "int64_t", "Quantity": "int64_t",
    "Money": "int64_t", "Id": "uint64_t", "Decimal": "double",
    "Boolean": "bool", "Status": "int32_t", "Date": "int64_t",
    "Time": "int64_t", "DateTime": "int64_t", "Duration": "int64_t",
    "TimeRange": "whole_time_range_t",
}
_RUST_TYPES = {
    "Text": "&str", "Email": "&str", "Phone": "&str", "Url": "&str",
    "Integer": "i64", "Quantity": "i64", "Money": "i64", "Id": "u64",
    "Decimal": "f64", "Boolean": "bool", "Status": "i32", "Date": "i64",
    "Time": "i64", "DateTime": "i64", "Duration": "i64",
    "TimeRange": "(i64, i64)",
}
_RUST_FFI_TYPES = {
    "Text": "*const core::ffi::c_char", "Email": "*const core::ffi::c_char",
    "Phone": "*const core::ffi::c_char", "Url": "*const core::ffi::c_char",
    "Integer": "i64", "Quantity": "i64", "Money": "i64", "Id": "u64",
    "Decimal": "f64", "Boolean": "bool", "Status": "i32", "Date": "i64",
    "Time": "i64", "DateTime": "i64", "Duration": "i64",
    "TimeRange": "i64",
}
_WAT_TYPES = {
    "Text": "i32", "Email": "i32", "Phone": "i32", "Url": "i32",
    "Integer": "i64", "Quantity": "i64", "Money": "i64", "Id": "i64",
    "Decimal": "f64", "Boolean": "i32", "Status": "i32", "Date": "i64",
    "Time": "i64", "DateTime": "i64", "Duration": "i64",
    "TimeRange": "i64",
}


def _product_name(graph):
    products = by_kind(graph, "product")
    return products[0]["name"] if products else "WholeSystems"


def _cap_mask(caps):
    mask = 0
    for cap in caps:
        if cap in _CAPABILITY_SET:
            mask |= 1 << CAPABILITIES.index(cap)
    return mask


def _cap_expr(caps, prefix):
    names = [f"{prefix}{c.upper()}" for c in caps if c]
    return " | ".join(names) if names else "0"


# ---------------------------------------------------------------------------
# C skeleton: header + stubs with capability checks.
# The emitted C is plain C11 and compiles as-is (stubs return
# WHOLE_ERR_NOT_IMPLEMENTED); filling a stub is the owner's work.
# ---------------------------------------------------------------------------

def _c_params(io, first="whole_capability_set_t caps"):
    parts = [first] if first else []
    for name, type_name in io:
        c_type = _C_TYPES.get(type_name, "int64_t")
        sep = "" if c_type.endswith("*") else " "
        parts.append(f"{c_type}{sep}{_c_ident(name)}")
    return ", ".join(parts) if parts else "void"


def emit_c_header(graph):
    product = _product_name(graph)
    guard = _snake(product).upper() + "_SYSTEMS_H"
    comps = components(graph)
    ops = _operation_info(graph)
    lines = [
        f"/* {product} systems skeleton, ejected by Whole.",
        " * Capability-checked stubs only: this is not a kernel, a",
        " * driver, or a scheduler until the owner fills the stubs.",
        " * See docs/SYSTEMS.md in the Whole repository. */",
        f"#ifndef {guard}",
        f"#define {guard}",
        "",
        "#include <stdbool.h>",
        "#include <stdint.h>",
        "",
        "#ifdef __cplusplus",
        'extern "C" {',
        "#endif",
        "",
        "typedef struct { int64_t start; int64_t end; } whole_time_range_t;",
        "",
        "typedef enum {",
        "    WHOLE_OK = 0,",
        "    WHOLE_ERR_CAPABILITY = 1,  /* caller lacks a declared capability */",
        "    WHOLE_ERR_NOT_IMPLEMENTED = 2,",
        "    WHOLE_ERR_INVALID = 3",
        "} whole_status_t;",
        "",
        "/* Capability bits: one per declared Whole capability. */",
        "typedef uint32_t whole_capability_set_t;",
    ]
    for i, cap in enumerate(CAPABILITIES):
        lines.append(f"#define WHOLE_CAP_{cap.upper()} "
                     f"((whole_capability_set_t)1u << {i})")
    lines += [
        "",
        "/* True when `held` covers every bit in `required`. */",
        "bool whole_capability_check(whole_capability_set_t held,",
        "                            whole_capability_set_t required);",
        "",
        "/* Declared capability set of a component, by name; 0 if unknown. */",
        "whole_capability_set_t whole_component_capabilities(",
        "    const char *component_name);",
    ]
    for comp in comps:
        if comp["role"] == "ffi":
            continue
        stem = _snake(comp["name"])
        lines += [
            "",
            f"/* {comp['role']} {comp['name']} "
            f"(privilege: {comp['privilege']})"
            + (f": {_comment(comp['entry'])}" if comp["entry"] else "")
            + " */",
        ]
        for cap in sorted({c for c in comp["capabilities"] if c}):
            for bound in comp["bounds"].get(cap, []):
                lines.append(f"/*   bound {cap}: {_comment(bound)} */")
        if comp["safety_contract"]:
            lines.append("/*   safety contract: "
                         f"{_comment(comp['safety_contract'])} */")
        if comp["restart_policy"]:
            lines.append(f"/*   restart policy: {comp['restart_policy']} */")
        lines.append(f"#define WHOLE_{stem.upper()}_CAPABILITIES "
                     f"({_cap_expr([c for c in comp['capabilities'] if c], 'WHOLE_CAP_')})")
        lines.append(f"whole_status_t whole_{stem}_init("
                     "whole_capability_set_t caps);")
        lines.append(f"whole_status_t whole_{stem}_start("
                     "whole_capability_set_t caps);")
        lines.append(f"whole_status_t whole_{stem}_stop(void);")
    lines += ["", "/* Operations. Each stub checks the caller's capability",
              " * set against the operation's declared capabilities first. */"]
    for op in ops:
        needed = [c for c in op["capabilities"] if c]
        lines.append(
            f"/* {op['name']} (actor {op['actor'] or '?'}, component "
            f"{op['component'] or 'unassigned'}, requires "
            f"{', '.join(needed) or 'no capability'}): "
            f"{_comment(op['effect'])} */")
        lines.append(f"whole_status_t whole_op_{_snake(op['name'])}"
                     f"({_c_params(op['input'])});")
    lines += ["", '#include "whole_ffi.h"', "",
              "#ifdef __cplusplus", "}", "#endif", "",
              f"#endif /* {guard} */", ""]
    return "\n".join(lines)


def emit_c_source(graph):
    product = _product_name(graph)
    comps = components(graph)
    ops = _operation_info(graph)
    lines = [
        f"/* {product} systems stubs, ejected by Whole. */",
        '#include "whole_systems.h"',
        "#include <string.h>",
        "",
        "bool whole_capability_check(whole_capability_set_t held,",
        "                            whole_capability_set_t required) {",
        "    return (held & required) == required;",
        "}",
        "",
        "whole_capability_set_t whole_component_capabilities(",
        "        const char *component_name) {",
        "    if (component_name == NULL) { return 0; }",
    ]
    for comp in comps:
        if comp["role"] == "ffi":
            continue
        stem = _snake(comp["name"])
        lines.append(f'    if (strcmp(component_name, "{comp["name"]}")'
                     f" == 0) {{ return WHOLE_{stem.upper()}_CAPABILITIES; }}")
    lines += ["    return 0;", "}"]
    for comp in comps:
        if comp["role"] == "ffi":
            continue
        stem = _snake(comp["name"])
        macro = f"WHOLE_{stem.upper()}_CAPABILITIES"
        for verb in ("init", "start"):
            lines += [
                "",
                f"whole_status_t whole_{stem}_{verb}("
                "whole_capability_set_t caps) {",
                f"    if (!whole_capability_check(caps, {macro})) {{",
                "        return WHOLE_ERR_CAPABILITY;",
                "    }",
                f"    /* TODO(owner): {verb} {comp['name']} "
                f"({comp['role']}). */",
                "    return WHOLE_ERR_NOT_IMPLEMENTED;",
                "}",
            ]
        lines += [
            "",
            f"whole_status_t whole_{stem}_stop(void) {{",
            f"    /* TODO(owner): stop {comp['name']} cleanly. */",
            "    return WHOLE_ERR_NOT_IMPLEMENTED;",
            "}",
        ]
    for op in ops:
        needed = [c for c in op["capabilities"] if c]
        lines += ["", f"whole_status_t whole_op_{_snake(op['name'])}"
                      f"({_c_params(op['input'])}) {{"]
        for name, _t in op["input"]:
            lines.append(f"    (void){_c_ident(name)};")
        if needed:
            lines += [
                "    if (!whole_capability_check(caps, "
                f"{_cap_expr(needed, 'WHOLE_CAP_')})) {{",
                "        return WHOLE_ERR_CAPABILITY;",
                "    }",
            ]
        else:
            lines.append("    (void)caps;")
        lines += [
            f"    /* TODO(owner): {op['name']}: "
            f"{_comment(op['effect'])}",
            f"     * Failure branch: {_comment(op['failure'])} */",
            "    return WHOLE_ERR_NOT_IMPLEMENTED;",
            "}",
        ]
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# FFI declarations: C header + JSON manifest, safety contract attached.
# ---------------------------------------------------------------------------

def _ffi_c_signature(decl):
    params = []
    for item in decl["input"]:
        c_type = _C_TYPES.get(item["type"], "int64_t")
        sep = "" if c_type.endswith("*") else " "
        params.append(f"{c_type}{sep}{_c_ident(item['name'])}")
    ret = "int64_t"
    if decl["output"]:
        ret = _C_TYPES.get(decl["output"][0]["type"], "int64_t")
        ret = ret.replace("const char *", "const char *")
    return ret, ", ".join(params) if params else "void"


def emit_ffi_header(graph):
    product = _product_name(graph)
    guard = _snake(product).upper() + "_FFI_H"
    lines = [
        f"/* {product} foreign-function declarations, ejected by Whole.",
        " * Every declaration carries its declared safety contract.",
        " * The foreign library itself is the owner's to supply. */",
        f"#ifndef {guard}",
        f"#define {guard}",
        "",
        "#include <stdbool.h>",
        "#include <stdint.h>",
        "",
        "#ifdef __cplusplus",
        'extern "C" {',
        "#endif",
    ]
    for decl in ffi_declarations(graph):
        ret, params = _ffi_c_signature(decl)
        lines += [
            "",
            f"/* {decl['name']} from {decl['library'] or 'an unnamed library'}",
            f" * ownership: {decl['ownership']}; "
            f"nullability: {decl['nullability']}",
            f" * unsafe boundary: {_comment(decl['unsafe_boundary'])}",
            f" * safety contract: {_comment(decl['safety_contract'])} */",
            f"{ret} {decl['symbol']}({params});",
        ]
    if not ffi_declarations(graph):
        lines += ["", "/* No FFI bindings declared in this graph. */"]
    lines += ["", "#ifdef __cplusplus", "}", "#endif", "",
              f"#endif /* {guard} */", ""]
    return "\n".join(lines)


def ffi_manifest(graph):
    """JSON-able FFI manifest: the contract, machine-readable."""
    return {"product": _product_name(graph),
            "ffi": ffi_declarations(graph)}


# ---------------------------------------------------------------------------
# Rust skeleton: no_std-shaped, capability types, unsafe FFI boundary.
# ---------------------------------------------------------------------------

def emit_rust(graph):
    product = _product_name(graph)
    comps = components(graph)
    ops = _operation_info(graph)
    lines = [
        f"//! {product} systems skeleton, ejected by Whole.",
        "//!",
        "//! `no_std`-shaped capability-checked stubs. This is not a",
        "//! kernel, a driver, or a scheduler until the owner fills the",
        "//! stubs and supplies a target, a linker script and a boot",
        "//! path. See docs/SYSTEMS.md in the Whole repository.",
        "#![no_std]",
        "",
        "/// One bit per declared Whole capability.",
        "#[derive(Clone, Copy, PartialEq, Eq, Debug)]",
        "pub struct CapabilitySet(pub u32);",
        "",
        "impl CapabilitySet {",
        "    pub const EMPTY: Self = CapabilitySet(0);",
    ]
    for i, cap in enumerate(CAPABILITIES):
        lines.append(f"    pub const {cap.upper()}: Self = "
                     f"CapabilitySet(1 << {i});")
    lines += [
        "",
        "    /// True when `self` covers every capability in `required`.",
        "    pub const fn covers(self, required: CapabilitySet) -> bool {",
        "        (self.0 & required.0) == required.0",
        "    }",
        "",
        "    pub const fn union(self, other: CapabilitySet) -> Self {",
        "        CapabilitySet(self.0 | other.0)",
        "    }",
        "}",
        "",
        "#[derive(Clone, Copy, PartialEq, Eq, Debug)]",
        "pub enum WholeError {",
        "    /// Caller lacks a declared capability.",
        "    Capability,",
        "    NotImplemented,",
        "    Invalid,",
        "}",
        "",
        "pub type WholeResult<T> = Result<T, WholeError>;",
        "",
        "/// A systems component: declared capabilities, checked at entry.",
        "pub trait Component {",
        "    const NAME: &'static str;",
        "    const CAPABILITIES: CapabilitySet;",
        "    fn init(caps: CapabilitySet) -> WholeResult<()> {",
        "        if caps.covers(Self::CAPABILITIES) {",
        "            Err(WholeError::NotImplemented)",
        "        } else {",
        "            Err(WholeError::Capability)",
        "        }",
        "    }",
        "    fn stop() -> WholeResult<()> {",
        "        Err(WholeError::NotImplemented)",
        "    }",
        "}",
    ]
    for comp in comps:
        if comp["role"] == "ffi":
            continue
        caps = [c for c in comp["capabilities"] if c]
        expr = ".union(".join(
            f"CapabilitySet::{c.upper()}" for c in caps) \
            + (")" * (len(caps) - 1) if len(caps) > 1 else "") \
            if caps else "CapabilitySet::EMPTY"
        lines += [
            "",
            f"/// {comp['role']} {comp['name']} "
            f"(privilege: {comp['privilege']})"
            + (f": {_comment(comp['entry'])}" if comp["entry"] else ""),
        ]
        for cap in sorted({c for c in caps}):
            for bound in comp["bounds"].get(cap, []):
                lines.append(f"/// Bound {cap}: {_comment(bound)}")
        if comp["safety_contract"]:
            lines.append("/// Safety contract: "
                         f"{_comment(comp['safety_contract'])}")
        if comp["restart_policy"]:
            lines.append(f"/// Restart policy: {comp['restart_policy']}")
        lines += [
            f"pub struct {comp['name']};",
            "",
            f"impl Component for {comp['name']} {{",
            f"    const NAME: &'static str = \"{comp['name']}\";",
            f"    const CAPABILITIES: CapabilitySet = {expr};",
            "}",
        ]
    lines += ["", "/// Operations. Each checks capabilities before the",
              "/// (unimplemented) body, mirroring the C skeleton."]
    for op in ops:
        needed = [c for c in op["capabilities"] if c]
        params = ["caps: CapabilitySet"] + [
            f"{_snake(name)}: {_RUST_TYPES.get(t, 'i64')}"
            for name, t in op["input"]]
        lines += [
            "",
            f"/// {op['name']} (actor {op['actor'] or '?'}, component "
            f"{op['component'] or 'unassigned'}): "
            f"{_comment(op['effect'])}",
            f"/// Failure branch: {_comment(op['failure'])}",
            f"pub fn op_{_snake(op['name'])}({', '.join(params)}) "
            "-> WholeResult<()> {",
        ]
        for name, _t in op["input"]:
            lines.append(f"    let _ = {_snake(name)};")
        if needed:
            expr = ".union(".join(
                f"CapabilitySet::{c.upper()}" for c in needed) \
                + (")" * (len(needed) - 1) if len(needed) > 1 else "")
            lines += [
                f"    if !caps.covers({expr}) {{",
                "        return Err(WholeError::Capability);",
                "    }",
            ]
        else:
            lines.append("    let _ = caps;")
        lines += ["    // TODO(owner): implement the declared effect.",
                  "    Err(WholeError::NotImplemented)", "}"]
    decls = ffi_declarations(graph)
    if decls:
        lines += ["", "/// Foreign functions. Every declaration is",
                  "/// `unsafe`: the declared contract is the caller's",
                  "/// obligation, stated on each item.", "extern \"C\" {"]
        for decl in decls:
            params = ", ".join(
                f"{_snake(i['name'])}: "
                f"{_RUST_FFI_TYPES.get(i['type'], 'i64')}"
                for i in decl["input"])
            ret = _RUST_FFI_TYPES.get(
                decl["output"][0]["type"], "i64") if decl["output"] \
                else "()"
            lines += [
                f"    /// {decl['name']} from "
                f"{decl['library'] or 'an unnamed library'}; ownership: "
                f"{decl['ownership']}; nullability: {decl['nullability']}.",
                "    ///",
                "    /// # Safety",
                f"    /// {_comment(decl['unsafe_boundary'])}",
                f"    /// Contract: {_comment(decl['safety_contract'])}",
                f"    pub fn {decl['symbol']}({params}) -> {ret};",
            ]
        lines.append("}")
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# WASM target emission: WAT text module.
# Operations become exported functions with typed params; the result is
# an i32 status code (0 = ok) unless the operation declares a single
# typed output, which becomes the result type. Text-like inputs lower
# to an i32 pointer into the exported linear memory (length handling
# is the owner's runtime concern, stated in the module comment).
# ---------------------------------------------------------------------------

def emit_wat(graph):
    product = _product_name(graph)
    ops = _operation_info(graph)
    lines = [
        f";; {product} WASM skeleton, ejected by Whole (WAT text).",
        ";; Exported operation functions with typed params. Result is",
        ";; an i32 status code (0 = ok) unless the operation declares",
        ";; a single typed output. Text-like params are i32 pointers",
        ";; into the exported memory. Bodies are stubs returning a",
        ";; not-implemented status (2) / zero: assembling this with",
        ";; wat2wasm gives a loadable module, not a working system.",
        "(module",
        f'  ;; product {product}; targets: '
        f"{', '.join(product_targets(graph)) or 'undeclared'}",
        '  (memory (export "memory") 1)',
        "  ;; status codes: 0 ok, 1 capability refused, "
        "2 not implemented, 3 invalid",
    ]
    for decl in ffi_declarations(graph):
        params = " ".join(
            f"(param {_WAT_TYPES.get(i['type'], 'i64')})"
            for i in decl["input"])
        result = _WAT_TYPES.get(decl["output"][0]["type"], "i64") \
            if decl["output"] else "i32"
        lines += [
            f"  ;; FFI {decl['name']} ({decl['library'] or 'unnamed'}; "
            f"ownership {decl['ownership']}; nullability "
            f"{decl['nullability']}): host must supply this import.",
            f'  (import "whole_ffi" "{decl["symbol"]}" '
            f"(func ${decl['symbol']}"
            + (f" {params}" if params else "")
            + f" (result {result})))",
        ]
    for op in ops:
        params = " ".join(
            f"(param ${_snake(name)} {_WAT_TYPES.get(t, 'i64')})"
            for name, t in op["input"])
        if len(op["output"]) == 1 and op["output"][0][1]:
            result_type = _WAT_TYPES.get(op["output"][0][1], "i64")
            zero = {"i32": "i32.const 0", "i64": "i64.const 0",
                    "f64": "f64.const 0"}[result_type]
        else:
            result_type, zero = "i32", "i32.const 2"
        needed = [c for c in op["capabilities"] if c]
        lines += [
            f"  ;; {op['name']} (actor {op['actor'] or '?'}, component "
            f"{op['component'] or 'unassigned'}, requires "
            f"{', '.join(needed) or 'no capability'}, mask "
            f"{_cap_mask(needed)}): {_comment(op['effect'])}",
            f'  (func ${_snake(op["name"])} '
            f'(export "{op["name"]}")'
            + (f" {params}" if params else "")
            + f" (result {result_type})",
            f"    {zero})",
        ]
    lines += [")", ""]
    return "\n".join(lines)


def validate_wat(text):
    """Structural sanity for emitted WAT: balanced parens outside
    comments/strings, one module form, exports well-formed.

    This is deliberately not a WASM validator; assembling with
    wat2wasm / wasm-tools is the real check (docs/SYSTEMS.md).
    Returns a list of problem strings (empty = sane)."""
    problems = []
    depth = 0
    in_string = False
    for raw in str(text).splitlines():
        line = raw
        i = 0
        while i < len(line):
            ch = line[i]
            if in_string:
                if ch == '"':
                    in_string = False
            elif ch == '"':
                in_string = True
            elif line.startswith(";;", i):
                break
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth < 0:
                    problems.append("unbalanced closing paren")
                    depth = 0
            i += 1
    if depth != 0:
        problems.append(f"unbalanced parens: depth {depth} at end")
    if in_string:
        problems.append("unterminated string")
    if "(module" not in text:
        problems.append("no (module ...) form")
    if '(memory (export "memory")' not in text:
        problems.append("no exported linear memory")
    for m in re.finditer(r'\(export\s+([^)]*)\)', text):
        if not re.fullmatch(r'"[^"]+"', m.group(1).strip()):
            problems.append(f"malformed export {m.group(0)!r}")
    return problems


# ---------------------------------------------------------------------------
# Eject bundle (mirrors interop.eject: render a file map, write it out)
# ---------------------------------------------------------------------------

def _systems_readme(graph):
    product = _product_name(graph)
    comps = components(graph)
    lines = [
        f"# {product} — systems skeleton ejected by Whole",
        "",
        "Capability-checked skeletons, not a running system:",
        "",
        "- `c/whole_systems.h` / `c/whole_systems.c` — C11 component and",
        "  operation stubs; each checks the caller's capability set first",
        "  and returns `WHOLE_ERR_NOT_IMPLEMENTED` until filled in.",
        "- `c/whole_ffi.h` + `ffi/ffi.json` — foreign-function",
        "  declarations with their declared safety contracts.",
        "- `rust/src/lib.rs` — `no_std`-shaped Rust with capability",
        "  types and an `unsafe` FFI boundary. No target, linker script",
        "  or boot path is supplied; those are the owner's.",
        "- `wasm/module.wat` — WebAssembly text: exported operation",
        "  functions with typed params over an exported memory.",
        "  Assemble with `wat2wasm` (WABT) to get a loadable module;",
        "  bodies are stubs.",
        "",
        "Components declared in the graph:",
        "",
    ]
    for comp in comps:
        caps = ", ".join(c for c in comp["capabilities"] if c) or "none"
        lines.append(f"- `{comp['name']}` ({comp['role']}, "
                     f"privilege {comp['privilege']}): {caps}")
    lines += [
        "",
        "Honest limit: nothing here boots, schedules, or touches",
        "hardware. A bootable kernel is a multi-year toolchain,",
        "hardware and driver effort; see docs/SYSTEMS.md in the Whole",
        "repository for the roadmap and what each skeleton does prove.",
        "",
    ]
    return "\n".join(lines)


def systems_files(graph):
    """{relative_path: content} for the full systems eject bundle."""
    return {
        os.path.join("c", "whole_systems.h"): emit_c_header(graph),
        os.path.join("c", "whole_systems.c"): emit_c_source(graph),
        os.path.join("c", "whole_ffi.h"): emit_ffi_header(graph),
        os.path.join("rust", "src", "lib.rs"): emit_rust(graph),
        os.path.join("wasm", "module.wat"): emit_wat(graph),
        os.path.join("ffi", "ffi.json"):
            json.dumps(ffi_manifest(graph), indent=2) + "\n",
        "README-systems.md": _systems_readme(graph),
    }


def eject_systems(graph, out_dir):
    """Eject C / Rust / WAT / FFI skeletons for a systems graph.

    Refuses (SystemsError) when SYS validation has errors — warnings
    eject, and are returned so the caller can show them. The caller
    should also run the main checker first, exactly like ``build``.
    Returns {"product", "out_dir", "files": [relative paths],
    "warnings": [diagnostic, ...]}.
    """
    diags = validate_systems(graph)
    errs = systems_errors(diags)
    if errs:
        raise SystemsError(errs)
    files = systems_files(graph)
    out_dir = os.fspath(out_dir)
    for relative, content in files.items():
        path = os.path.join(out_dir, relative)
        os.makedirs(os.path.dirname(path) or out_dir, exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(content)
    return {"product": _product_name(graph), "out_dir": out_dir,
            "files": sorted(files),
            "warnings": [d for d in diags if d["severity"] == "warning"]}


#: Coordinator wiring snippet (cli.py is intentionally not edited by
#: this lane). Paste into whole/cli.py: add "systems-check" and
#: "systems-eject" to the command choices, then dispatch before the
#: generic file handling. JSON output matches check/simulate.
CLI_WIRING = '''\
# --- in the argparse choices list, add: "systems-check", "systems-eject"
# --- after args = ap.parse_args(argv), before other dispatch:
    if args.command in ("systems-check", "systems-eject"):
        from .systems import (validate_systems, systems_errors,
                              eject_systems, SystemsError)
        if not args.file:
            ap.error(f"{args.command} needs a .whole file")
        graph = _load(args.file, args.registry)
        diags = check(graph) + validate_systems(graph)
        if args.command == "systems-check":
            print(json.dumps(diags, indent=2))
            return 1 if errors(diags) else 0
        if errors(diags):
            print(json.dumps(diags, indent=2))
            return 1
        try:
            result = eject_systems(graph, args.out or "dist-systems")
        except SystemsError as exc:
            print(json.dumps(exc.diagnostics, indent=2))
            return 1
        print(json.dumps(result, indent=2))
        return 0
'''
