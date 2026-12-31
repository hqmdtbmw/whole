#!/usr/bin/env python3
"""Line coverage for the rc5 modules under their own test files.

Method: whole.quality.measure_coverage (sys.monitoring LINE events on
Python 3.12+, denominator = executable lines from code objects,
docstrings excluded). Each measurement runs in a fresh subprocess so
import-time lines of the target modules count and no earlier import
contaminates the result; the workload is exactly the named unittest
suites, run to completion (a failing suite aborts the measurement).

    python3 scripts/coverage_rc5.py            # all measurements
    python3 scripts/coverage_rc5.py money      # one measurement

Stdlib only, local only (payments tests use a 127.0.0.1 mock).
"""
import json
import os
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)

# name -> (suites, modules measured)
MEASUREMENTS = {
    "money": (["tests.test_rc5_money"], ["money"]),
    "money+quality": (["tests.test_rc5_money",
                       "tests.test_rc5_quality"], ["money"]),
    "payments": (["tests.test_rc5_payments"],
                 ["payments_adapters", "payments_base"]),
    "ibog": (["tests.test_rc5_ibog"], ["ibog_hook"]),
    "combined": (["tests.test_rc5_money", "tests.test_rc5_quality",
                  "tests.test_rc5_payments", "tests.test_rc5_ibog"],
                 ["money", "payments_adapters", "payments_base",
                  "ibog_hook"]),
}


def run_one(name):
    suites, modules = MEASUREMENTS[name]
    from whole.quality import measure_coverage

    def workload():
        import io
        import unittest
        loader = unittest.TestLoader()
        suite = unittest.TestSuite(
            loader.loadTestsFromName(s) for s in suites)
        result = unittest.TextTestRunner(
            stream=io.StringIO(), verbosity=0).run(suite)
        return {"tests": result.testsRun,
                "failures": len(result.failures),
                "errors": len(result.errors),
                "skipped": len(result.skipped)}

    report = measure_coverage(workload, modules=modules, root=ROOT)
    outcome = report.pop("result")
    if outcome["failures"] or outcome["errors"]:
        raise SystemExit(f"{name}: suite not green: {outcome}")
    return {"measurement": name, "suites": suites, **outcome,
            "engine": report["engine"], "modules": report["modules"],
            "total": report["total"]}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["--run"]:
        print(json.dumps(run_one(argv[1])))
        return 0
    names = argv or list(MEASUREMENTS)
    for name in names:
        if name not in MEASUREMENTS:
            print(f"unknown measurement {name!r}; "
                  f"choose from {sorted(MEASUREMENTS)}")
            return 2
        proc = subprocess.run(
            [sys.executable, "-B", os.path.abspath(__file__),
             "--run", name],
            cwd=ROOT, capture_output=True, text=True, timeout=300)
        if proc.returncode != 0:
            print(proc.stdout)
            print(proc.stderr, file=sys.stderr)
            return proc.returncode
        data = json.loads(proc.stdout.strip().splitlines()[-1])
        print(f"{name}: {data['tests']} tests "
              f"({data['skipped']} skipped), engine {data['engine']}")
        for module, stats in data["modules"].items():
            missed = stats["missed"]
            print(f"  whole/{module}.py: {stats['covered']}/"
                  f"{stats['executable']} = {stats['pct']}%  "
                  f"missed {len(missed)} lines: {missed}")
        total = data["total"]
        print(f"  total: {total['covered']}/{total['executable']} "
              f"= {total['pct']}%")
    return 0


if __name__ == "__main__":
    sys.exit(main())
