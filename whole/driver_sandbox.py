"""Whole Systems rc3: driver capability sandbox simulation + faults.

A driver declares capabilities and bounds in the graph
(``capabilities: [device, io]``, ``bounds: [io:0x3F8-0x3FF,
device:serial0]``). rc1 validated that declaration and carried it
into skeletons as comments. This module *simulates calls against it*:
every simulated io/memory/device/filesystem access is checked against
the declared capability set and bounds, out-of-bounds calls are
denied with a reason, and every call — allowed or denied — lands in
an audit log.

This is a simulation in Python, not enforcement: no hardware is
touched, no MMU is programmed, and a real driver binary could still
do anything its privilege allows. What it proves is that the
*declared contract* is executable and testable before any driver
code exists. See docs/SYSTEMS.md.

rc3 adds fault injection (:meth:`DriverSandbox.call_with_fault`):
simulated timeout, oversized buffer, capability violation mid-op
(the first step lands, then an undeclared capability is attempted
and the partial state is rolled back) and repeated failure (a
circuit breaker opens after a threshold of consecutive faults and
refuses further calls until reset). Every fault produces a
structured report with before/after state digests; containment
means the simulated device state (registers, open devices/files,
memory regions) is exactly as it was before the faulted call. The
audit log always grows — recording the fault is the point. Timeouts
are simulated elapsed time, never a real sleep.
"""
import hashlib
import json
import re

from . import systems as _systems

_SIZE = re.compile(r"^(\d+(?:\.\d+)?)\s*(B|KiB|MiB|GiB|KB|MB|GB)?$",
                   re.IGNORECASE)
_SIZE_MULTIPLIERS = {
    None: 1, "b": 1, "kib": 1024, "mib": 1024 ** 2, "gib": 1024 ** 3,
    "kb": 1000, "mb": 1000 ** 2, "gb": 1000 ** 3,
}
_RANGE = re.compile(r"^(0x[0-9a-fA-F]+|\d+)\s*-\s*(0x[0-9a-fA-F]+|\d+)$")

#: Hard cap for an explicit buffer_size on a simulated call.
MAX_BUFFER_BYTES = 65536
#: Fault kinds call_with_fault can inject.
FAULT_KINDS = ("timeout", "oversized_buffer",
               "capability_violation_mid_op", "repeated_failure")


class DriverSandboxError(ValueError):
    """Malformed sandbox declaration (calls themselves never raise;
    they are denied and audited). Diagnostics are checker-shaped."""

    def __init__(self, message, repair):
        self.diagnostics = [{
            "code": "DRV001", "severity": "error", "node": None,
            "line": None, "message": message,
            "impact": ["no sandbox was created"],
            "repair": repair,
        }]
        super().__init__(message)


def parse_size(text):
    """'256MiB' -> bytes, or None if not a size."""
    match = _SIZE.match(str(text).strip())
    if not match:
        return None
    value = float(match.group(1))
    unit = match.group(2).lower() if match.group(2) else None
    return int(value * _SIZE_MULTIPLIERS[unit])


def parse_range(text):
    """'0x3F8-0x3FF' -> (0x3F8, 0x3FF) inclusive, or None."""
    match = _RANGE.match(str(text).strip())
    if not match:
        return None
    lo, hi = int(match.group(1), 0), int(match.group(2), 0)
    return (lo, hi) if lo <= hi else None


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


class DriverSandbox:
    """Simulate one driver's calls against its declared bounds.

    ``bounds`` maps capability -> list of bound strings, exactly as
    ``whole.systems.components`` reports them, e.g.
    ``{"io": ["0x3F8-0x3FF"], "device": ["serial0"],
    "memory": ["256MiB"], "filesystem": ["/tinyos/data"]}``.

    Denial rules, in order: capability not held; no bound declared
    for a held capability (unbounded is refused, never simulated as
    allowed); target outside every declared bound; malformed call.
    """

    def __init__(self, name, capabilities, bounds=None, role="driver",
                 circuit_threshold=3):
        self.name = str(name)
        self.role = role
        self.capabilities = set()
        for raw in capabilities or []:
            canon = _systems.normalize_capability(raw)
            if canon is None:
                raise DriverSandboxError(
                    f"driver {self.name} declares unknown capability "
                    f"{raw!r}",
                    f"Use one of {list(_systems.CAPABILITIES)}.")
            self.capabilities.add(canon)
        self.bounds = {}
        for cap, values in (bounds or {}).items():
            canon = _systems.normalize_capability(cap)
            if canon is None:
                raise DriverSandboxError(
                    f"driver {self.name} bounds unknown capability "
                    f"{cap!r}",
                    f"Use one of {list(_systems.CAPABILITIES)}.")
            if isinstance(values, str):
                values = [values]
            self.bounds.setdefault(canon, []).extend(
                str(v) for v in values)
        if not _is_int(circuit_threshold) or circuit_threshold < 1:
            raise DriverSandboxError(
                f"driver {self.name} circuit_threshold "
                f"{circuit_threshold!r} is not a positive int",
                "Pass circuit_threshold >= 1 (consecutive faults "
                "before the breaker opens).")
        self.circuit_threshold = circuit_threshold
        self._audit = []
        self._seq = 0
        # Simulated device state: what fault containment protects.
        self._registers = {}       # port -> last byte written
        self._open_devices = set()
        self._open_files = set()
        self._memory_regions = set()  # (address, size) written
        self._faults = []
        self._consecutive_failures = 0
        self._circuit_open = False

    @classmethod
    def from_graph(cls, graph, component_name):
        """Build from a graph component (driver or any role)."""
        for comp in _systems.components(graph):
            if comp["name"] == component_name:
                return cls(comp["name"],
                           [c for c in comp["capabilities"] if c],
                           comp["bounds"], role=comp["role"])
        raise DriverSandboxError(
            f"no systems component named {component_name!r} in graph",
            "Name a logic node with a system_role, e.g. SerialDriver.")

    # -- audit ------------------------------------------------------
    def _record(self, action, target, allowed, reason):
        self._seq += 1
        entry = {"seq": self._seq, "driver": self.name,
                 "action": action, "target": target,
                 "allowed": allowed, "reason": reason}
        self._audit.append(entry)
        if allowed:
            self._consecutive_failures = 0
        return dict(entry, status=0 if allowed else 1)

    def audit_log(self):
        """Copy of every simulated call, allowed and denied."""
        return [dict(e) for e in self._audit]

    def summary(self):
        allowed = sum(1 for e in self._audit if e["allowed"])
        return {"driver": self.name, "calls": len(self._audit),
                "allowed": allowed,
                "denied": len(self._audit) - allowed}

    # -- gate helpers -------------------------------------------------
    def _gate(self, action, target, capability):
        """None if the capability+bounds gate passes, else a denial
        result already recorded in the audit log."""
        if self._circuit_open:
            return self._record(
                action, target, False,
                "circuit breaker open after repeated faults; "
                "call refused until reset_circuit()")
        if capability not in self.capabilities:
            return self._record(
                action, target, False,
                f"capability {capability!r} not declared by "
                f"{self.name}")
        if not self.bounds.get(capability):
            return self._record(
                action, target, False,
                f"capability {capability!r} held with no declared "
                "bound; unbounded access is refused")
        return None

    # -- simulated calls ------------------------------------------------
    def io_read(self, port):
        return self._io("io_read", port, None)

    def io_write(self, port, value):
        return self._io("io_write", port, value)

    def _io(self, action, port, value):
        target = f"io:0x{port:X}" if _is_int(port) else f"io:{port!r}"
        denial = self._gate(action, target, "io")
        if denial:
            return denial
        if not _is_int(port) or port < 0:
            return self._record(action, target, False,
                                f"malformed port {port!r}")
        if action == "io_write" and not (_is_int(value)
                                         and 0 <= value <= 255):
            return self._record(action, target, False,
                                f"byte value out of range: {value!r}")
        ranges = [r for r in (parse_range(b)
                              for b in self.bounds["io"]) if r]
        if not ranges:
            return self._record(
                action, target, False,
                f"io bounds {self.bounds['io']} declare no port range")
        if any(lo <= port <= hi for lo, hi in ranges):
            if action == "io_write":
                self._registers[port] = value
            return self._record(action, target, True,
                                "inside declared io bound")
        pretty = ", ".join(f"0x{lo:X}-0x{hi:X}" for lo, hi in ranges)
        return self._record(action, target, False,
                            f"port 0x{port:X} outside declared io "
                            f"bound {pretty}")

    def memory_read(self, address, size):
        return self._memory("memory_read", address, size)

    def memory_write(self, address, size):
        return self._memory("memory_write", address, size)

    def _memory(self, action, address, size):
        target = (f"memory:{address}+{size}" if _is_int(address)
                  else f"memory:{address!r}")
        denial = self._gate(action, target, "memory")
        if denial:
            return denial
        if not _is_int(address) or not _is_int(size) \
                or address < 0 or size <= 0:
            return self._record(action, target, False,
                                "malformed address/size")
        limits = [s for s in (parse_size(b)
                              for b in self.bounds["memory"])
                  if s is not None]
        if not limits:
            return self._record(
                action, target, False,
                f"memory bounds {self.bounds['memory']} declare no size")
        limit = min(limits)
        if address + size <= limit:
            if action == "memory_write":
                self._memory_regions.add((address, size))
            return self._record(action, target, True,
                                f"inside declared memory bound {limit}")
        return self._record(
            action, target, False,
            f"range {address}..{address + size} exceeds declared "
            f"memory bound {limit} bytes")

    def device_open(self, device):
        target = f"device:{device}"
        denial = self._gate("device_open", target, "device")
        if denial:
            return denial
        if str(device) in self.bounds["device"]:
            self._open_devices.add(str(device))
            return self._record("device_open", target, True,
                                "declared device")
        return self._record(
            "device_open", target, False,
            f"device {device!r} not in declared bound "
            f"{self.bounds['device']}")

    def fs_open(self, path):
        target = f"filesystem:{path}"
        denial = self._gate("fs_open", target, "filesystem")
        if denial:
            return denial
        text = str(path)
        if not text.startswith("/") or "/../" in text \
                or text.endswith("/.."):
            return self._record("fs_open", target, False,
                                "malformed or escaping path")
        roots = [b for b in self.bounds["filesystem"]
                 if b.startswith("/")]
        if any(text == root or text.startswith(root.rstrip("/") + "/")
               for root in roots):
            self._open_files.add(text)
            return self._record("fs_open", target, True,
                                "inside declared filesystem bound")
        return self._record(
            "fs_open", target, False,
            f"path outside declared filesystem bound {roots}")

    _ACTIONS = ("io_read", "io_write", "memory_read", "memory_write",
                "device_open", "fs_open")

    def call(self, action, **kwargs):
        """Generic dispatch: call('io_write', port=0x3F8, value=65).

        An explicit ``buffer_size`` kwarg above MAX_BUFFER_BYTES is
        refused before the call runs. While the circuit breaker is
        open (repeated faults), every call is refused fast until
        reset_circuit(). A successful call clears the consecutive
        fault count; ordinary capability denials do not count as
        faults.
        """
        handlers = {
            "io_read": lambda: self.io_read(kwargs.get("port")),
            "io_write": lambda: self.io_write(kwargs.get("port"),
                                              kwargs.get("value")),
            "memory_read": lambda: self.memory_read(
                kwargs.get("address"), kwargs.get("size")),
            "memory_write": lambda: self.memory_write(
                kwargs.get("address"), kwargs.get("size")),
            "device_open": lambda: self.device_open(
                kwargs.get("device")),
            "fs_open": lambda: self.fs_open(kwargs.get("path")),
        }
        if action not in handlers:
            return self._record(str(action), str(kwargs), False,
                                f"unknown simulated action {action!r}")
        if self._circuit_open:
            return self._record(
                str(action), str(kwargs), False,
                "circuit breaker open after repeated faults; "
                "call refused until reset_circuit()")
        buffer_size = kwargs.get("buffer_size")
        if buffer_size is not None and (
                not _is_int(buffer_size) or buffer_size < 0
                or buffer_size > MAX_BUFFER_BYTES):
            return self._record(
                str(action), str(kwargs), False,
                f"oversized buffer {buffer_size!r}: limit is "
                f"{MAX_BUFFER_BYTES} bytes")
        result = handlers[action]()
        if result["allowed"]:
            self._consecutive_failures = 0
        return result

    # -- device state / fault injection (rc3) -------------------------
    def state_snapshot(self):
        """JSON-able copy of the simulated device state."""
        return {
            "registers": {str(port): self._registers[port]
                          for port in sorted(self._registers)},
            "open_devices": sorted(self._open_devices),
            "open_files": sorted(self._open_files),
            "memory_regions": [list(region) for region in
                               sorted(self._memory_regions)],
        }

    def state_digest(self):
        """SHA-256 of the canonical state snapshot (audit excluded:
        recording a fault must not itself count as corruption)."""
        payload = json.dumps(self.state_snapshot(), sort_keys=True)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def _snapshot_state(self):
        return (dict(self._registers), set(self._open_devices),
                set(self._open_files), set(self._memory_regions))

    def _restore_state(self, snapshot):
        (self._registers, self._open_devices, self._open_files,
         self._memory_regions) = (dict(snapshot[0]), set(snapshot[1]),
                                  set(snapshot[2]), set(snapshot[3]))

    def fault_report(self):
        """Copy of every structured fault report, in order."""
        return [dict(f) for f in self._faults]

    def fault_summary(self):
        by_kind = {}
        for fault in self._faults:
            if fault["triggered"]:
                by_kind[fault["kind"]] = by_kind.get(fault["kind"], 0) + 1
        return {
            "driver": self.name,
            "faults": len(self._faults),
            "triggered": sum(1 for f in self._faults if f["triggered"]),
            "contained": sum(1 for f in self._faults if f["contained"]),
            "uncontained": sum(1 for f in self._faults
                               if not f["contained"]),
            "by_kind": by_kind,
            "circuit_open": self._circuit_open,
            "consecutive_failures": self._consecutive_failures,
            "circuit_threshold": self.circuit_threshold,
        }

    def reset_circuit(self):
        """Close the circuit breaker and clear the fault count."""
        self._circuit_open = False
        self._consecutive_failures = 0
        return self.fault_summary()

    def _note_failure(self):
        self._consecutive_failures += 1
        if self._consecutive_failures >= self.circuit_threshold:
            self._circuit_open = True

    def _finish_fault(self, result, kind, action, triggered,
                      digest_before, detail, extra=None):
        digest_after = self.state_digest()
        report = {
            "kind": kind,
            "driver": self.name,
            "action": action,
            "triggered": triggered,
            # Contained: a triggered fault left device state exactly
            # as it was; an untriggered fault is contained by
            # definition (the call ran under normal rules).
            "contained": (digest_after == digest_before) or not triggered,
            "state_unchanged": digest_after == digest_before,
            "digest_before": digest_before,
            "digest_after": digest_after,
            "detail": detail,
            "circuit_open": self._circuit_open,
            "consecutive_failures": self._consecutive_failures,
            "audit_seq": result.get("seq") if result else None,
        }
        if extra:
            report.update(extra)
        self._faults.append(report)
        result = dict(result) if result else {}
        result["fault"] = dict(report)
        return result

    def call_with_fault(self, action, fault=None, **kwargs):
        """Run one simulated call with an injected fault.

        ``fault`` is a kind string or ``{"kind": ..., ...params}``:

        - ``timeout``: params ``deadline_ms`` (100), ``elapsed_ms``
          (deadline + 50). Elapsed over deadline: the call is
          contained before any state change. Simulated time only.
        - ``oversized_buffer``: params ``buffer_size``
          (MAX_BUFFER_BYTES + 1), ``max_buffer_bytes``
          (MAX_BUFFER_BYTES). Over the limit: refused pre-call.
        - ``capability_violation_mid_op``: param ``capability``
          (default: first capability the driver does not hold). The
          call runs; if it lands, the undeclared capability attempt
          is denied and the partial state is rolled back.
        - ``repeated_failure``: param ``times`` (circuit threshold).
          Each attempt fails without touching state; the circuit
          breaker opens at the threshold and later calls (faulted
          or not) are refused until reset_circuit().

        Returns the usual call result plus ``result["fault"]``, the
        structured report also available via fault_report(). A
        malformed fault spec raises DriverSandboxError; the faulted
        call itself never raises.
        """
        if isinstance(fault, str):
            fault = {"kind": fault}
        if not isinstance(fault, dict) or fault.get("kind") not in \
                FAULT_KINDS:
            raise DriverSandboxError(
                f"malformed fault spec {fault!r}",
                f"Pass a kind in {list(FAULT_KINDS)} or a dict "
                "with that kind plus params.")
        kind = fault["kind"]
        digest_before = self.state_digest()
        snapshot = self._snapshot_state()

        if action not in self._ACTIONS:
            result = self.call(action, **kwargs)
            return self._finish_fault(
                result, kind, str(action), False, digest_before,
                "unknown action; fault not triggered")

        if kind == "timeout":
            deadline = fault.get("deadline_ms", 100)
            elapsed = fault.get("elapsed_ms", None)
            if elapsed is None and _is_int(deadline):
                elapsed = deadline + 50
            if not _is_int(deadline) or deadline <= 0 \
                    or not _is_int(elapsed) or elapsed < 0:
                raise DriverSandboxError(
                    f"malformed timeout fault {fault!r}",
                    "deadline_ms is a positive int, elapsed_ms a "
                    "non-negative int (simulated, never slept).")
            if elapsed <= deadline:
                result = self.call(action, **kwargs)
                return self._finish_fault(
                    result, kind, action, False, digest_before,
                    f"elapsed {elapsed}ms within deadline "
                    f"{deadline}ms; no timeout",
                    {"deadline_ms": deadline, "elapsed_ms": elapsed})
            self._note_failure()
            result = self._record(
                action, str(kwargs), False,
                f"fault:timeout elapsed {elapsed}ms exceeded "
                f"deadline {deadline}ms; call contained, no state "
                "change")
            return self._finish_fault(
                result, kind, action, True, digest_before,
                "timeout contained before any state change",
                {"deadline_ms": deadline, "elapsed_ms": elapsed})

        if kind == "oversized_buffer":
            limit = fault.get("max_buffer_bytes", MAX_BUFFER_BYTES)
            buffer_size = fault.get("buffer_size", None)
            if buffer_size is None and _is_int(limit):
                buffer_size = limit + 1
            if not _is_int(limit) or limit < 0 \
                    or not _is_int(buffer_size) or buffer_size < 0:
                raise DriverSandboxError(
                    f"malformed oversized_buffer fault {fault!r}",
                    "buffer_size and max_buffer_bytes are "
                    "non-negative ints.")
            if buffer_size <= limit:
                result = self.call(action, buffer_size=buffer_size,
                                   **kwargs)
                return self._finish_fault(
                    result, kind, action, False, digest_before,
                    f"buffer {buffer_size} within limit {limit}; "
                    "no fault",
                    {"buffer_size": buffer_size,
                     "max_buffer_bytes": limit})
            self._note_failure()
            result = self._record(
                action, str(kwargs), False,
                f"fault:oversized_buffer {buffer_size} bytes over "
                f"limit {limit}; refused before the call ran")
            return self._finish_fault(
                result, kind, action, True, digest_before,
                "oversized buffer refused pre-call",
                {"buffer_size": buffer_size,
                 "max_buffer_bytes": limit})

        if kind == "capability_violation_mid_op":
            capability = fault.get("capability")
            if capability is None:
                capability = next(
                    (c for c in _systems.CAPABILITIES
                     if c not in self.capabilities), None)
            canon = _systems.normalize_capability(capability) \
                if capability else None
            if canon is None:
                raise DriverSandboxError(
                    f"malformed capability fault {fault!r}",
                    "capability must name a known capability the "
                    "driver does not hold.")
            result = self.call(action, **kwargs)
            if not result["allowed"]:
                return self._finish_fault(
                    result, kind, action, False, digest_before,
                    "first step already denied; violation never "
                    "reached", {"capability": canon})
            if canon in self.capabilities:
                return self._finish_fault(
                    result, kind, action, False, digest_before,
                    f"capability {canon!r} is actually held; no "
                    "violation to inject", {"capability": canon})
            # The partial op landed; the violation attempt is denied
            # and the partial state rolled back.
            self._restore_state(snapshot)
            self._note_failure()
            denied = self._record(
                action, f"capability:{canon}", False,
                f"fault:capability_violation_mid_op attempted "
                f"undeclared capability {canon!r} mid-op; partial "
                "state rolled back")
            return self._finish_fault(
                denied, kind, action, True, digest_before,
                "mid-op capability violation denied and rolled back",
                {"capability": canon,
                 "first_step_status": result["status"]})

        # repeated_failure
        times = fault.get("times", self.circuit_threshold)
        if not _is_int(times) or times < 1:
            raise DriverSandboxError(
                f"malformed repeated_failure fault {fault!r}",
                "times is a positive int.")
        result = None
        attempts = 0
        for _ in range(times):
            if self._circuit_open:
                break
            attempts += 1
            self._note_failure()
            result = self._record(
                action, str(kwargs), False,
                f"fault:repeated_failure attempt {attempts} failed "
                "without touching state"
                + ("; circuit breaker opened"
                   if self._circuit_open else ""))
        if result is None:
            result = self._record(
                action, str(kwargs), False,
                "circuit breaker already open; call refused")
            return self._finish_fault(
                result, kind, action, False, digest_before,
                "circuit already open; no new failure injected",
                {"attempts": 0, "times": times})
        return self._finish_fault(
            result, kind, action, True, digest_before,
            f"{attempts} consecutive failure(s) contained; circuit "
            f"{'open' if self._circuit_open else 'closed'}",
            {"attempts": attempts, "times": times})



def simulate_calls(sandbox, calls):
    """Run [(action, kwargs), ...]; return results + audit + summary."""
    results = [sandbox.call(action, **kwargs) for action, kwargs in calls]
    return {"results": results, "audit": sandbox.audit_log(),
            "summary": sandbox.summary()}


CLI_WIRING = '''\
# Coordinator: add "systems-sandbox" to cli.py choices; dispatch:
#   from .driver_sandbox import DriverSandbox, simulate_calls
#   graph = _load(args.file, args.registry)
#   sandbox = DriverSandbox.from_graph(graph, args.component)
#   # calls come from a JSON file arg: [["io_write", {"port": 1016, "value": 65}]]
#   print(json.dumps(simulate_calls(sandbox, calls), indent=2))
# rc3 optional: fault entries in the JSON list, e.g.
#   ["io_write", {"port": 1016, "value": 65}, {"kind": "timeout"}]
#   dispatch those via sandbox.call_with_fault(action, fault, **kwargs)
#   and include sandbox.fault_report() / fault_summary() in the JSON.
'''
