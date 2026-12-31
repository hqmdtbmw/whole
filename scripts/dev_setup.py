#!/usr/bin/env python3
"""First-contributor environment check for Whole.

Zero dependencies, standard library only. This script installs nothing
and touches no network: it reports whether this machine can run the
toolchain, then proves it with a smoke check + simulate of one example.

Usage (from the repository root):

    python3 scripts/dev_setup.py          # human-readable report
    python3 scripts/dev_setup.py --json   # structured report

Exit code is 0 when every required check passes. Optional tools
(Node, gcc) are reported as WARN when absent, never as failures:
they only unlock extra test lanes (generated-JS harnesses, the C
runtime), not the core toolchain.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

MIN_PYTHON = (3, 10)
SMOKE_EXAMPLE = "examples/clinic.whole"
OPTIONAL_TOOLS = (
    ("node", "generated-JS / WASM harness tests"),
    ("gcc", "C runtime compile-and-run tests"),
)


def python_check(version_info=None):
    """Required check: interpreter is at least MIN_PYTHON."""
    version = tuple((version_info or sys.version_info)[:3])
    ok = version[:2] >= MIN_PYTHON
    return {
        "name": "python",
        "required": True,
        "status": "pass" if ok else "fail",
        "detail": "Python {}.{}.{} (need >= {}.{})".format(
            version[0], version[1], version[2], MIN_PYTHON[0], MIN_PYTHON[1]
        ),
    }


def tool_check(name, purpose, which=shutil.which, runner=subprocess.run):
    """Optional check: is `name` on PATH, and what version does it claim?"""
    path = which(name)
    if not path:
        return {
            "name": name,
            "required": False,
            "status": "warn",
            "detail": "not found on PATH; optional, only needed for " + purpose,
        }
    detail = path
    try:
        proc = runner(
            [path, "--version"], capture_output=True, text=True, timeout=10
        )
        first = (proc.stdout or proc.stderr or "").strip().splitlines()
        if first:
            detail = "{} ({})".format(path, first[0].strip())
    except (OSError, subprocess.SubprocessError):
        pass  # presence is what matters; version string is decoration
    return {"name": name, "required": False, "status": "pass", "detail": detail}


def _run_whole(root, args, runner):
    return runner(
        [sys.executable, "-m", "whole"] + args,
        cwd=str(root),
        capture_output=True,
        text=True,
        timeout=120,
    )


def smoke_checks(root, runner=subprocess.run):
    """Required checks: the CLI checks and simulates the smoke example.

    Parses the CLI's own JSON output instead of trusting exit codes
    alone: check must report 0 errors (warnings are expected and
    honest -- the example carries an open unknown), simulate must
    report every scenario passed.
    """
    root = Path(root)
    results = []
    example = root / SMOKE_EXAMPLE
    if not example.is_file():
        return [
            {
                "name": "smoke-example",
                "required": True,
                "status": "fail",
                "detail": "{} not found under {}; run from a Whole checkout".format(
                    SMOKE_EXAMPLE, root
                ),
            }
        ]

    try:
        proc = _run_whole(root, ["check", SMOKE_EXAMPLE], runner)
        diagnostics = json.loads(proc.stdout)
        errors = sum(1 for d in diagnostics if d.get("severity") == "error")
        warnings = sum(1 for d in diagnostics if d.get("severity") == "warning")
        ok = proc.returncode == 0 and errors == 0
        results.append(
            {
                "name": "smoke-check",
                "required": True,
                "status": "pass" if ok else "fail",
                "detail": "whole check {}: {} error(s), {} warning(s), exit {}".format(
                    SMOKE_EXAMPLE, errors, warnings, proc.returncode
                ),
            }
        )
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        results.append(
            {
                "name": "smoke-check",
                "required": True,
                "status": "fail",
                "detail": "whole check {} could not run: {}".format(SMOKE_EXAMPLE, exc),
            }
        )

    try:
        proc = _run_whole(root, ["simulate", SMOKE_EXAMPLE], runner)
        scenarios = json.loads(proc.stdout)
        passed = sum(1 for s in scenarios if s.get("passed"))
        ok = proc.returncode == 0 and scenarios and passed == len(scenarios)
        results.append(
            {
                "name": "smoke-simulate",
                "required": True,
                "status": "pass" if ok else "fail",
                "detail": "whole simulate {}: {}/{} scenarios passed, exit {}".format(
                    SMOKE_EXAMPLE, passed, len(scenarios), proc.returncode
                ),
            }
        )
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        results.append(
            {
                "name": "smoke-simulate",
                "required": True,
                "status": "fail",
                "detail": "whole simulate {} could not run: {}".format(
                    SMOKE_EXAMPLE, exc
                ),
            }
        )
    return results


def collect_report(root, which=shutil.which, runner=subprocess.run,
                   version_info=None):
    """Full structured report. `ok` is True iff no required check failed."""
    checks = [python_check(version_info)]
    checks += [tool_check(name, purpose, which=which, runner=runner)
               for name, purpose in OPTIONAL_TOOLS]
    checks += smoke_checks(root, runner=runner)
    ok = all(c["status"] != "fail" for c in checks if c["required"])
    return {"ok": ok, "root": str(root), "checks": checks}


def format_report(report):
    lines = ["Whole dev setup (no installs, no network)"]
    for check in report["checks"]:
        lines.append(
            "[{}] {}: {}".format(
                check["status"].upper(), check["name"], check["detail"]
            )
        )
    if report["ok"]:
        lines.append(
            "Result: PASS -- try `python3 -m whole check examples/clinic.whole`, "
            "then docs/QUICKSTART.md"
        )
    else:
        lines.append(
            "Result: FAIL -- fix the [FAIL] line(s) above; "
            "docs/QUICKSTART.md lists what each step should print"
        )
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Check this machine can run Whole (installs nothing)."
    )
    parser.add_argument("--json", action="store_true",
                        help="print the structured report as JSON")
    parser.add_argument(
        "--root",
        default=str(Path(__file__).resolve().parent.parent),
        help="repository root (default: parent of scripts/)",
    )
    args = parser.parse_args(argv)
    report = collect_report(Path(args.root))
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(format_report(report))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
