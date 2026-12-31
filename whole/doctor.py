"""Doctor (v0.8, Lane 6): environment diagnosis that never crashes.

``diagnose()`` runs independent checks and returns a structured
report::

    {"ok": bool,                      # no fail-status check
     "status": "ok" | "warn" | "fail",  # worst check status
     "summary": {"ok": n, "warn": n, "fail": n},
     "checks": [{"check": name, "status": "ok"|"warn"|"fail",
                 "detail": str, "fix": str}, ...]}

Checks: Python version (>= 3.10 per pyproject), Node presence/version
(optional: only the browser-verify DOM harness wants it, so missing
Node is a warning, never a failure), package import, version
consistency (``whole.__version__`` vs ``pyproject.toml``), writable
directories (temp dir must work; repo root / cwd are warnings, an
installed read-only tree is legitimate), examples parse, and registry
verification (every module must pass the registry gate).

Every check is isolated: a missing tool, a timeout, a broken import or
a missing directory becomes a warn/fail entry with a concrete ``fix``,
never an exception out of ``diagnose()``. Node is probed with
``shutil.which`` + ``subprocess.run([node, "--version"], timeout=...)``;
``which``/``run`` are injectable so tests can simulate a machine
without Node (or with a hanging one) without touching PATH.

CLI wiring (coordinator to add in whole/cli.py)::

    whole --version            -> print(f"whole {whole.__version__}")
    whole doctor [--json] [--root DIR]
                               -> report = whole.doctor.diagnose(root)
                                  print JSON if --json else
                                  whole.doctor.format_report(report);
                                  exit 0 iff report["ok"]

Until wired: ``python3 -m whole.doctor [--json] [--root DIR]``.
Companion release commands are documented in whole/release.py.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

__all__ = ["diagnose", "format_report", "main"]

_MIN_PYTHON = (3, 10)
_MIN_NODE_MAJOR = 18  # DOM harness / modern JS; older Node only warns


def _repo_root():
    return Path(__file__).resolve().parent.parent


def _entry(check, status, detail, fix=""):
    return {"check": check, "status": status,
            "detail": detail, "fix": fix}


def _check_python():
    version = sys.version_info
    detail = (f"Python {version.major}.{version.minor}.{version.micro} "
              f"at {sys.executable}")
    if version[:2] < _MIN_PYTHON:
        return _entry("python_version", "fail", detail,
                      "Install Python >= 3.10 (pyproject requires-python) "
                      "and re-run with it.")
    return _entry("python_version", "ok", detail)


def _check_node(which, run, timeout):
    node = which("node")
    if not node:
        return _entry(
            "node", "warn", "node not found on PATH",
            "Optional: install Node.js LTS (>= 18) only if you need "
            "`whole browser-verify`; the compiler itself is Python-only.")
    try:
        proc = run([node, "--version"], capture_output=True, text=True,
                   timeout=timeout)
    except subprocess.TimeoutExpired:
        return _entry("node", "warn",
                      f"{node} --version timed out after {timeout}s",
                      "Check the Node install is not hanging; or ignore "
                      "if you do not use browser-verify.")
    except Exception as exc:
        return _entry("node", "warn",
                      f"could not run {node} --version: {exc}",
                      "Reinstall Node.js LTS, or ignore if you do not "
                      "use browser-verify.")
    out = (getattr(proc, "stdout", "") or "").strip()
    if getattr(proc, "returncode", 1) != 0 or not out:
        return _entry("node", "warn",
                      f"{node} --version exited "
                      f"{getattr(proc, 'returncode', '?')}: {out!r}",
                      "Reinstall Node.js LTS, or ignore if you do not "
                      "use browser-verify.")
    match = re.match(r"v(\d+)\.(\d+)\.(\d+)", out)
    if not match:
        return _entry("node", "warn",
                      f"{node} --version output unparseable: {out!r}",
                      "Reinstall Node.js LTS, or ignore if you do not "
                      "use browser-verify.")
    if int(match.group(1)) < _MIN_NODE_MAJOR:
        return _entry("node", "warn",
                      f"Node {out} at {node} (older than "
                      f"{_MIN_NODE_MAJOR})",
                      "Upgrade to a current Node.js LTS for "
                      "browser-verify.")
    return _entry("node", "ok", f"Node {out} at {node}")


def _check_package_import():
    try:
        import whole
        from . import checker, parser  # noqa: F401  (import is the check)
        return _entry("package_import", "ok",
                      f"whole {whole.__version__} imports "
                      f"({Path(whole.__file__).parent})")
    except Exception as exc:
        return _entry("package_import", "fail",
                      f"importing whole failed: "
                      f"{type(exc).__name__}: {exc}",
                      "Run from the repo root (or reinstall whole-lang) "
                      "so the `whole` package is on sys.path.")


def _check_version_consistency(root):
    pyproject = Path(root) / "pyproject.toml"
    if not pyproject.is_file():
        return _entry("version_consistency", "warn",
                      f"no pyproject.toml under {root}",
                      "Expected in an installed tree; in a repo checkout, "
                      "restore pyproject.toml.")
    try:
        text = pyproject.read_text(encoding="utf-8")
        match = re.search(r'(?m)^version\s*=\s*"([^"]+)"', text)
        declared = match.group(1) if match else None
        from . import __version__
        if declared is None:
            return _entry("version_consistency", "warn",
                          "pyproject.toml declares no version",
                          "Add version = \"X.Y.Z\" under [project].")
        if declared != __version__:
            return _entry(
                "version_consistency", "warn",
                f"pyproject version {declared} != "
                f"whole.__version__ {__version__}",
                "Bump both together before releasing "
                "(pyproject.toml and whole/__init__.py).")
        return _entry("version_consistency", "ok",
                      f"version {declared} agrees in pyproject.toml "
                      "and whole/__init__.py")
    except Exception as exc:
        return _entry("version_consistency", "warn",
                      f"could not compare versions: {exc}",
                      "Check pyproject.toml is readable UTF-8.")


def _check_writable(label, path, required):
    path = Path(path)
    check = f"writable:{label}"
    if not path.is_dir():
        status = "fail" if required else "warn"
        return _entry(check, status, f"{path} does not exist",
                      f"Create {path} or point the tool at an existing "
                      "directory.")
    try:
        with tempfile.NamedTemporaryFile(
                dir=path, prefix=".whole-doctor-", delete=True) as probe:
            probe.write(b"ok")
        return _entry(check, "ok", f"{path} is writable")
    except Exception as exc:
        status = "fail" if required else "warn"
        return _entry(check, status, f"{path} is not writable: {exc}",
                      f"Fix permissions on {path}"
                      + (" (builds/temp files need it)." if required
                         else ", or work from a writable checkout; a "
                              "read-only installed tree is fine."))


def _check_examples(root):
    examples = Path(root) / "examples"
    if not examples.is_dir():
        return _entry("examples_parse", "warn",
                      f"no examples directory at {examples}",
                      "Expected in an installed tree; in a repo checkout, "
                      "restore examples/.")
    files = sorted(examples.glob("*.whole"))
    if not files:
        return _entry("examples_parse", "warn",
                      f"no .whole files in {examples}",
                      "Restore the shipped examples.")
    try:
        from .parser import parse
    except Exception as exc:
        return _entry("examples_parse", "fail",
                      f"parser unimportable: {exc}",
                      "Fix the whole package install first.")
    failures = []
    for path in files:
        try:
            source = path.read_text(encoding="utf-8")
            if any(line.strip().startswith("use ")
                   for line in source.splitlines()):
                from .registry import expand_use
                source = expand_use(source, str(Path(root) / "registry"))
            parse(source)
        except Exception as exc:
            failures.append(f"{path.name}: {exc}")
    if failures:
        return _entry("examples_parse", "fail",
                      f"{len(files) - len(failures)}/{len(files)} examples "
                      f"parse; failing: {'; '.join(failures)}",
                      "Fix the example syntax (whole check <file> shows "
                      "the diagnostic and repair).")
    return _entry("examples_parse", "ok",
                  f"{len(files)}/{len(files)} examples parse "
                  "(checker-cleanliness is `whole check`'s job; "
                  "broken.whole parses and is refused by design)")


def _check_registry(root):
    registry = Path(root) / "registry"
    if not registry.is_dir():
        return _entry("registry_verification", "warn",
                      f"no registry directory at {registry}",
                      "Expected in an installed tree without bundled "
                      "modules; in a repo checkout, restore registry/.")
    try:
        from .registry import list_modules
        modules = list_modules(str(registry), include_unverified=True)
    except Exception as exc:
        return _entry("registry_verification", "fail",
                      f"registry verification crashed: "
                      f"{type(exc).__name__}: {exc}",
                      "Run `whole registry-list` for the module "
                      "diagnostics.")
    if not modules:
        return _entry("registry_verification", "warn",
                      f"no registry modules under {registry}",
                      "Publish modules with `whole registry-publish`, "
                      "or ignore if unused.")
    unverified = [m for m in modules if not m.get("verified")]
    names = ", ".join(f"{m.get('name')}@{m.get('version')}"
                      for m in modules)
    if unverified:
        bad = ", ".join(str(m.get("name")) for m in unverified)
        return _entry("registry_verification", "fail",
                      f"{len(modules) - len(unverified)}/{len(modules)} "
                      f"modules verified; unverified: {bad}",
                      "Run `whole registry-verify <name>`; do not ship "
                      "a release with unverified/tampered modules.")
    return _entry("registry_verification", "ok",
                  f"{len(modules)}/{len(modules)} modules verified: "
                  f"{names}")


def diagnose(root=None, node_timeout=5.0, which=None, run=None):
    """Run all doctor checks; never raises. See module docstring."""
    root = Path(root) if root is not None else _repo_root()
    which = which or shutil.which
    run = run or subprocess.run
    planned = [
        ("python_version", _check_python),
        ("node", lambda: _check_node(which, run, node_timeout)),
        ("package_import", _check_package_import),
        ("version_consistency", lambda: _check_version_consistency(root)),
        ("writable:temp",
         lambda: _check_writable("temp", tempfile.gettempdir(), True)),
        ("writable:root",
         lambda: _check_writable("root", root, False)),
        ("writable:cwd",
         lambda: _check_writable("cwd", os.getcwd(), False)),
        ("examples_parse", lambda: _check_examples(root)),
        ("registry_verification", lambda: _check_registry(root)),
    ]
    checks = []
    for name, fn in planned:
        try:
            checks.append(fn())
        except Exception as exc:  # last-resort guard: doctor never crashes
            checks.append(_entry(name, "fail",
                                 f"check crashed: "
                                 f"{type(exc).__name__}: {exc}",
                                 "Report this as a doctor bug with the "
                                 "detail above."))
    summary = {status: sum(1 for c in checks if c["status"] == status)
               for status in ("ok", "warn", "fail")}
    status = "fail" if summary["fail"] else \
        "warn" if summary["warn"] else "ok"
    return {"ok": summary["fail"] == 0, "status": status,
            "summary": summary, "checks": checks}


def format_report(report):
    """Human-readable doctor report for the CLI."""
    lines = [f"whole doctor: {report['status']} "
             f"({report['summary']['ok']} ok, "
             f"{report['summary']['warn']} warn, "
             f"{report['summary']['fail']} fail)"]
    for check in report["checks"]:
        lines.append(f"  [{check['status']:4}] {check['check']}: "
                     f"{check['detail']}")
        if check["status"] != "ok" and check.get("fix"):
            lines.append(f"         fix: {check['fix']}")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="whole.doctor")
    ap.add_argument("--root", default=None)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    report = diagnose(root=args.root)
    print(json.dumps(report, indent=2) if args.json
          else format_report(report))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
