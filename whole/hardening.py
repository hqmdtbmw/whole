"""Hardening lane (v0.7): SBOM, reproducible-build verification and a
secrets-hygiene scan. Stdlib only, zero external dependencies, local only.

Nothing here publishes, pushes or contacts a network. The three public
surfaces are pure/local functions so the CLI (owned by the coordinator)
can wire them in without importing anything heavy:

    # Proposed CLI hook (coordinator to add in whole/cli.py):
    #   whole sbom <build_dir> [--out sbom.spdx.json]
    #              [--registry registry] [--module booking ...]
    #   whole verify-reproducible <file.whole> [--hash-seeds 0,1]
    #   whole scan-secrets [root]
    # Each maps 1:1 onto write_sbom / verify_reproducible /
    # scan_for_secrets below and prints the returned dict as JSON.
    # Until then: python3 -m whole.hardening sbom|verify|scan ...

Reproducibility contract: SBOM output and build output contain no
wall-clock timestamps, no absolute paths, no random ids and no
filesystem mtimes. The SPDX ``created`` field is derived from
``SOURCE_DATE_EPOCH`` when set, else the fixed epoch, so two runs over
the same inputs are byte-identical.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from . import __version__

# ---------------------------------------------------------------- hashing

def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def hash_tree(root) -> dict:
    """{relative_posix_path: {sha256, bytes}} for every file under root.

    Sorted, symlink files are hashed by target content but flagged;
    symlinked directories are not followed (a build tree must be
    self-contained). Raises ValueError on a symlinked directory entry
    so a tree that escapes itself cannot pass as reproducible.
    """
    root = Path(root)
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in list(dirnames):
            if os.path.islink(os.path.join(dirpath, name)):
                raise ValueError(
                    f"symlinked directory in tree: "
                    f"{os.path.relpath(os.path.join(dirpath, name), root)}")
        for name in sorted(filenames):
            full = Path(dirpath) / name
            rel = full.relative_to(root).as_posix()
            out[rel] = {"sha256": _sha256_file(full),
                        "bytes": full.stat().st_size,
                        "symlink": full.is_symlink()}
    return out


def tree_hash(tree: dict) -> str:
    """One digest over a hash_tree() mapping (paths + sizes + hashes)."""
    digest = hashlib.sha256()
    for rel in sorted(tree):
        entry = tree[rel]
        digest.update(rel.encode("utf-8") + b"\x00"
                      + str(entry["bytes"]).encode() + b"\x00"
                      + entry["sha256"].encode() + b"\x00")
    return digest.hexdigest()


# ---------------------------------------------------------------- building

def build_product(source: str, out_dir) -> dict:
    """Build one .whole source exactly as the CLI build does.

    Writes the CLI external-asset build (index.html + app.css/app.js
    + manifests.json + graph.json + asset-manifest.json, strict CSP). Refuses checker-error graphs, writing nothing.
    Returns {built, out, files, node_count} or raises ValueError with
    the diagnostic count. Imported lazily to keep this module cheap
    and cycle-free.
    """
    from .checker import check, errors
    from .generator import manifests, web_app
    from .parser import ParseError, parse

    try:
        graph = parse(source)
    except ParseError as e:
        raise ValueError(f"parse error: {e.diagnostic()['message']}") from None
    diags = check(graph)
    errs = errors(diags)
    if errs:
        raise ValueError(
            f"refusing to build a fragment: {len(errs)} checker error(s); "
            f"first: {errs[0]['code']} {errs[0]['message']}")
    from .assets import write_external_build
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    summary = write_external_build(graph, str(out))
    return {"built": True, "out": str(out),
            "files": sorted(summary["files"]),
            "node_count": len(graph["nodes"])}


def _build_once(source, out_dir):
    """(status, tree) where status is 'built' or 'refused:<reason>'."""
    try:
        build_product(source, out_dir)
    except ValueError as e:
        return f"refused: {e}", {}
    return "built", hash_tree(out_dir)


def verify_reproducible(source: str, hash_seeds=None) -> dict:
    """Prove same graph -> byte-identical output, building twice.

    Default: two in-process builds into fresh temp dirs, hash trees
    compared file by file. With ``hash_seeds`` (e.g. (0, 1)) each build
    runs in a subprocess under that PYTHONHASHSEED, which also proves
    no set/dict hash-order nondeterminism leaks into the output.
    A checker-refused source is reproducible iff both builds refuse
    identically and write nothing.
    """
    results = []
    with tempfile.TemporaryDirectory(prefix="whole-repro-") as tmp:
        for i in range(2):
            out = Path(tmp) / f"build-{i}"
            out.mkdir()
            if hash_seeds:
                seed = hash_seeds[i % len(hash_seeds)]
                status, tree = _build_in_subprocess(source, out, seed)
            else:
                status, tree = _build_once(source, out)
            results.append((status, tree))
    (status_a, tree_a), (status_b, tree_b) = results
    mismatches = []
    if status_a != status_b:
        mismatches.append(f"status differs: {status_a!r} vs {status_b!r}")
    for rel in sorted(set(tree_a) | set(tree_b)):
        if tree_a.get(rel) != tree_b.get(rel):
            mismatches.append(rel)
    return {
        "ok": not mismatches,
        "status": status_a,
        "files": tree_a,
        "tree_hash": tree_hash(tree_a),
        "mismatches": mismatches,
        "hash_seeds": list(hash_seeds) if hash_seeds else None,
    }


def _build_in_subprocess(source, out_dir, seed):
    package_parent = str(Path(__file__).resolve().parent.parent)
    with tempfile.NamedTemporaryFile(
            "w", suffix=".whole", delete=False, encoding="utf-8") as f:
        f.write(source)
        source_path = f.name
    code = (
        "import sys\n"
        "from whole.hardening import build_product\n"
        "source = open(sys.argv[1], encoding='utf-8').read()\n"
        "try:\n"
        "    build_product(source, sys.argv[2])\n"
        "except ValueError as e:\n"
        "    print(f'refused: {e}')\n"
        "else:\n"
        "    print('built')\n"
    )
    env = dict(os.environ, PYTHONHASHSEED=str(seed))
    try:
        proc = subprocess.run(
            [sys.executable, "-c", code, source_path, str(out_dir)],
            capture_output=True, text=True, timeout=120,
            cwd=package_parent, env=env)
    finally:
        os.unlink(source_path)
    if proc.returncode != 0:
        raise RuntimeError(
            f"reproducibility subprocess failed (seed {seed}): "
            f"{proc.stderr.strip()[-500:]}")
    status = proc.stdout.strip().splitlines()[-1]
    tree = hash_tree(out_dir) if status == "built" else {}
    return status, tree


def verify_examples(examples_dir) -> dict:
    """verify_reproducible over every *.whole in a directory.

    Returns {example_name: report}; refused examples (checker errors)
    report ok=True only when both builds refuse identically.
    """
    reports = {}
    for path in sorted(Path(examples_dir).glob("*.whole")):
        reports[path.name] = verify_reproducible(
            path.read_text(encoding="utf-8"))
    return reports


# ---------------------------------------------------------------- SBOM

def _spdx_id(prefix, key):
    return f"SPDXRef-{prefix}-" + hashlib.sha256(
        key.encode("utf-8")).hexdigest()[:16]


def _created(source_date_epoch=None):
    epoch = source_date_epoch
    if epoch is None:
        raw = os.environ.get("SOURCE_DATE_EPOCH")
        epoch = int(raw) if raw and raw.isdigit() else 0
    return datetime.fromtimestamp(
        int(epoch), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _toolchain_files():
    """(relpath, abspath) for the whole package sources, sorted."""
    package = Path(__file__).resolve().parent
    out = []
    for path in sorted(package.glob("*.py")):
        out.append((f"toolchain/whole/{path.name}", path))
    return out


def _registry_module_package(registry_dir, name):
    """SPDX package dict + file entries for one registry module.

    Provenance is the manifest's declared content hash plus the
    presence (never the value) of a signature; file hashes are
    recomputed here from disk, not trusted from the manifest.
    """
    from .registry import load_module

    module_dir = Path(registry_dir) / name
    module = load_module(str(module_dir))
    manifest = module.manifest
    provenance = manifest.get("provenance") or {}
    pkg_id = _spdx_id("Package", f"registry:{name}@{manifest.get('version')}")
    files = []
    for rel in sorted(module.files):
        data = module.files[rel]
        files.append({
            "SPDXID": _spdx_id("File", f"registry:{name}/{rel}"),
            "fileName": f"./registry/{name}/{rel}",
            "checksums": [{"algorithm": "SHA256",
                           "checksumValue": _sha256_bytes(data)}],
            "fileTypes": ["SOURCE"],
        })
    manifest_bytes = (module_dir / "manifest.json").read_bytes()
    files.append({
        "SPDXID": _spdx_id("File", f"registry:{name}/manifest.json"),
        "fileName": f"./registry/{name}/manifest.json",
        "checksums": [{"algorithm": "SHA256",
                       "checksumValue": _sha256_bytes(manifest_bytes)}],
        "fileTypes": ["OTHER"],
    })
    package = {
        "SPDXID": pkg_id,
        "name": f"whole-registry-{name}",
        "versionInfo": str(manifest.get("version") or "unknown"),
        "downloadLocation": "NOASSERTION",
        "filesAnalyzed": True,
        "licenseConcluded": manifest.get("license") or "NOASSERTION",
        "supplier": f"Organization: {manifest.get('author') or 'unknown'}",
        "description": manifest.get("description") or "",
        "sourceInfo": (
            f"registry module {name}; provenance algorithm "
            f"{provenance.get('algorithm', 'unknown')}, content_hash "
            f"{provenance.get('content_hash', 'none')}; signed: "
            f"{'yes' if manifest.get('signature') else 'no'} "
            "(signature value not embedded)"),
        "checksums": [{"algorithm": "SHA256",
                       "checksumValue": provenance.get("content_hash", "")}]
        if provenance.get("content_hash") else [],
        "hasFiles": [f["SPDXID"] for f in files],
    }
    deps = [d.get("name") for d in module.dependencies if d.get("name")]
    return package, files, deps


def generate_sbom(build_dir, product_name=None, registry_dir=None,
                  registry_modules=(), source_date_epoch=None) -> dict:
    """Dependency-free SPDX-JSON-shaped SBOM for a built product.

    Covers: the product build tree (every file, SHA-256), the Whole
    toolchain package (every ``whole/*.py``, SHA-256), and any named
    registry modules (manifest provenance + recomputed file hashes).
    External dependencies are stated explicitly as zero: the product
    and toolchain run on the Python standard library only
    (pyproject ``dependencies = []``).

    Deterministic: sorted walks, hash-derived SPDX ids, no absolute
    paths, ``created`` from SOURCE_DATE_EPOCH or the fixed epoch.
    """
    build_dir = Path(build_dir)
    if not build_dir.is_dir():
        raise ValueError(f"build directory not found: {build_dir}")
    if product_name is None:
        graph_path = build_dir / "graph.json"
        product_name = "whole-product"
        if graph_path.is_file():
            try:
                graph = json.loads(graph_path.read_text(encoding="utf-8"))
                for node in graph.get("nodes", []):
                    if node.get("kind") == "product":
                        product_name = node.get("name") or product_name
                        break
            except (ValueError, UnicodeDecodeError):
                pass

    tree = hash_tree(build_dir)
    product_id = _spdx_id("Package", f"product:{product_name}")
    toolchain_id = _spdx_id("Package", f"toolchain:whole-lang@{__version__}")

    files, relationships = [], []
    product_files = []
    for rel in sorted(tree):
        file_id = _spdx_id("File", f"product:{rel}")
        product_files.append(file_id)
        files.append({
            "SPDXID": file_id,
            "fileName": f"./{rel}",
            "checksums": [{"algorithm": "SHA256",
                           "checksumValue": tree[rel]["sha256"]}],
            "fileTypes": ["OTHER"],
        })
        relationships.append({"spdxElementId": product_id,
                              "relatedSpdxElement": file_id,
                              "relationshipType": "CONTAINS"})

    toolchain_files = []
    for rel, path in _toolchain_files():
        file_id = _spdx_id("File", rel)
        toolchain_files.append(file_id)
        files.append({
            "SPDXID": file_id,
            "fileName": f"./{rel}",
            "checksums": [{"algorithm": "SHA256",
                           "checksumValue": _sha256_file(path)}],
            "fileTypes": ["SOURCE"],
        })
        relationships.append({"spdxElementId": toolchain_id,
                              "relatedSpdxElement": file_id,
                              "relationshipType": "CONTAINS"})

    packages = [
        {
            "SPDXID": product_id,
            "name": product_name,
            "downloadLocation": "NOASSERTION",
            "filesAnalyzed": True,
            "licenseConcluded": "NOASSERTION",
            "description": "Product built by Whole from one .whole graph.",
            "hasFiles": product_files,
            "comment": ("Zero external dependencies: generated app and "
                        "runtime use the Python standard library only."),
        },
        {
            "SPDXID": toolchain_id,
            "name": "whole-lang",
            "versionInfo": __version__,
            "downloadLocation": "NOASSERTION",
            "filesAnalyzed": True,
            "licenseConcluded": "Apache-2.0",
            "description": ("Whole compiler/runtime toolchain; "
                            "pyproject dependencies = [] (stdlib only)."),
            "hasFiles": toolchain_files,
            "comment": "Zero external dependencies (stdlib only).",
        },
    ]
    relationships += [
        {"spdxElementId": "SPDXRef-DOCUMENT",
         "relatedSpdxElement": product_id,
         "relationshipType": "DESCRIBES"},
        {"spdxElementId": product_id,
         "relatedSpdxElement": toolchain_id,
         "relationshipType": "GENERATED_FROM"},
    ]

    if registry_modules and not registry_dir:
        raise ValueError("registry_modules requires registry_dir")
    module_ids = {}
    for name in sorted(registry_modules or ()):
        package, module_files, deps = _registry_module_package(
            registry_dir, name)
        module_ids[name] = package["SPDXID"]
        packages.append(package)
        files.extend(module_files)
        relationships.append({"spdxElementId": product_id,
                              "relatedSpdxElement": package["SPDXID"],
                              "relationshipType": "DEPENDS_ON"})
        for dep in deps:
            if dep in module_ids:
                relationships.append(
                    {"spdxElementId": package["SPDXID"],
                     "relatedSpdxElement": module_ids[dep],
                     "relationshipType": "DEPENDS_ON"})

    doc_key = tree_hash(tree) + product_name + __version__
    return {
        "spdxVersion": "SPDX-2.3",
        "dataLicense": "CC0-1.0",
        "SPDXID": "SPDXRef-DOCUMENT",
        "name": f"{product_name}-sbom",
        "documentNamespace": "https://whole.invalid/spdx/"
        + hashlib.sha256(doc_key.encode()).hexdigest()[:32],
        "creationInfo": {
            "created": _created(source_date_epoch),
            "creators": [f"Tool: whole-hardening-{__version__}"],
            "comment": ("created is SOURCE_DATE_EPOCH or the fixed epoch "
                        "for byte-reproducible SBOMs, not wall-clock."),
        },
        "comment": ("Zero external dependencies: product and toolchain "
                    "use the Python standard library only; registry "
                    "modules, if any, are listed as packages with "
                    "manifest provenance."),
        "packages": packages,
        "files": sorted(files, key=lambda f: f["fileName"]),
        "relationships": relationships,
        "hasExtractedLicensingInfos": [],
    }


def write_sbom(build_dir, out_path, **kwargs) -> dict:
    """generate_sbom + write deterministic JSON (sorted keys, newline)."""
    sbom = generate_sbom(build_dir, **kwargs)
    text = json.dumps(sbom, indent=2, sort_keys=True) + "\n"
    with open(out_path, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    return {"written": str(out_path), "packages": len(sbom["packages"]),
            "files": len(sbom["files"]),
            "sha256": _sha256_bytes(text.encode("utf-8"))}


# ---------------------------------------------------------------- secrets scan

# Pattern kinds only; matched values are NEVER returned or printed.
_SECRET_PATTERNS = [
    ("private-key", re.compile(
        r"-----BEGIN (?:RSA |EC |OPENSSH |PGP )?PRIVATE KEY-----")),
    ("aws-access-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github-token", re.compile(
        r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"
        r"|\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("slack-token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("stripe-live-key", re.compile(r"\b[rs]k_live_[A-Za-z0-9]{16,}\b")),
    ("jwt", re.compile(
        r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    ("bearer-token", re.compile(
        r"(?i)\bbearer\s+[A-Za-z0-9._\-]{24,}\b")),
    ("credential-assignment", re.compile(
        r"(?i)\b(?:password|passwd|api[_-]?key|secret|auth[_-]?token|"
        r"access[_-]?token|private[_-]?key)\s*[:=]\s*"
        r"['\"][^'\"]{8,}['\"]")),
]

# Obvious placeholders / test fixtures: not real credentials. A line is
# only allowlisted when it also carries one of these markers, so a real
# secret beside the word "test" in a comment still needs human review
# via the raw pattern list above (see SECURITY-REVIEW.md limits).
_PLACEHOLDER_MARKERS = (
    "test", "example", "dummy", "fake", "placeholder", "redacted",
    "changeme", "your-", "your_", "<", "os.environ", "getenv",
    "token_urlsafe", "token_bytes", "secrets.", "whole-test",
    "not-a-real", "sample",
)

_SKIP_DIRS = {".git", "__pycache__", ".venv", "node_modules"}
_SKIP_SUFFIXES = {".pyc", ".png", ".jpg", ".jpeg", ".gif", ".ico",
                  ".pdf", ".zip", ".gz", ".woff", ".woff2", ".db",
                  ".sqlite", ".sqlite3"}
_MAX_SCAN_BYTES = 2 * 1024 * 1024


def scan_for_secrets(root, include_placeholders=False) -> dict:
    """Scan a tree for credential-shaped strings. Locations only.

    Returns {root, files_scanned, findings: [{path, line, kind,
    placeholder}]}. Matched values are never included. Lines carrying
    an obvious placeholder marker (test/example/dummy/env lookup...)
    are classified ``placeholder=True`` (as are credential
    assignments inside ``tests/`` fixtures) and excluded unless
    ``include_placeholders`` is set, so CI can fail on real findings
    while the review can still count fixtures.
    """
    root = Path(root)
    findings, scanned = [], 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        for name in sorted(filenames):
            path = Path(dirpath) / name
            if path.suffix.lower() in _SKIP_SUFFIXES or path.is_symlink():
                continue
            try:
                if path.stat().st_size > _MAX_SCAN_BYTES:
                    continue
                text = path.read_text(encoding="utf-8", errors="strict")
            except (OSError, UnicodeDecodeError):
                continue
            scanned += 1
            rel = path.relative_to(root).as_posix()
            for lineno, line in enumerate(text.splitlines(), 1):
                for kind, pattern in _SECRET_PATTERNS:
                    if pattern.search(line):
                        lowered = line.lower()
                        placeholder = any(
                            marker in lowered
                            for marker in _PLACEHOLDER_MARKERS) or (
                            kind == "credential-assignment"
                            and (rel.startswith("tests/")
                                 or "/tests/" in rel))
                        if placeholder and not include_placeholders:
                            continue
                        findings.append({"path": rel, "line": lineno,
                                         "kind": kind,
                                         "placeholder": placeholder})
    return {"root": str(root), "files_scanned": scanned,
            "findings": findings}


# ---------------------------------------------------------------- CLI shim

def main(argv=None) -> int:
    """python3 -m whole.hardening sbom|verify|scan ... (local only)."""
    parser = argparse.ArgumentParser(prog="whole-hardening")
    sub = parser.add_subparsers(dest="command", required=True)
    p_sbom = sub.add_parser("sbom", help="write an SPDX-JSON SBOM")
    p_sbom.add_argument("build_dir")
    p_sbom.add_argument("--out", default="sbom.spdx.json")
    p_sbom.add_argument("--registry")
    p_sbom.add_argument("--module", action="append", default=[])
    p_verify = sub.add_parser("verify", help="reproducible-build check")
    p_verify.add_argument("file")
    p_verify.add_argument("--hash-seeds", default="")
    p_scan = sub.add_parser("scan", help="secrets-hygiene scan")
    p_scan.add_argument("root", nargs="?", default=".")
    args = parser.parse_args(argv)

    if args.command == "sbom":
        print(json.dumps(write_sbom(
            args.build_dir, args.out, registry_dir=args.registry,
            registry_modules=args.module), indent=2, sort_keys=True))
        return 0
    if args.command == "verify":
        seeds = [int(s) for s in args.hash_seeds.split(",") if s.strip()] \
            or None
        report = verify_reproducible(
            Path(args.file).read_text(encoding="utf-8"), hash_seeds=seeds)
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0 if report["ok"] else 1
    report = scan_for_secrets(args.root)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 1 if report["findings"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
