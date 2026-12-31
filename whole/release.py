"""Release engineering (v0.8, Lane 6): deterministic release bundle,
upgrade/migration helper, and benchmark regression guard.

Stdlib only, zero external dependencies, local only: nothing here
publishes, uploads, or contacts a network. Building a bundle only
writes files under the ``out_dir`` you pass.

Public API
----------
``build_release(version, out_dir, root=None, test_count=None)``
    Deterministic ``whole-<version>.tar.gz`` (sorted members, fixed
    mtime/uid/gid/uname/gname/mode, gzip mtime pinned) containing the
    ``whole/`` package, ``examples/``, ``docs/``, ``registry/``,
    ``schema/``, README/CHANGELOG/AGENTS/BENCHMARK and
    ``pyproject.toml``, plus three generated members at the bundle
    root: ``SHA256SUMS`` (covers every other member),
    ``SBOM.spdx.json`` and ``RELEASE-MANIFEST.json``. Sidecars with
    the same content are written next to the tarball in ``out_dir``.
    Returns a report dict (paths, tarball sha256, manifest, ...).

``verify_bundle(path)``
    Re-checks a bundle without extracting it: tar member safety (no
    absolute paths, no ``..`` traversal, no symlinks/hardlinks/devices,
    one top-level ``whole-<version>/`` prefix, no duplicates), every
    ``SHA256SUMS`` entry present and matching, no unlisted members,
    and the release manifest agreeing with the payload. Returns
    ``{ok, version, members, checked, errors, warnings, manifest}``;
    a corrupt/unsafe bundle yields ``ok: False``, never an exception.

``run_upgrade_migration(records, old_source, new_source, ...)``
    Upgrade/migration helper. Path used: ``whole.evolution``
    (``verify_migration`` -> ``build_migration``), which is importable
    and usable, so old records are migrated by the real evolution
    engine (field rename/add-with-default/remove, lifecycle state
    remap) and the new graph is checker- + simulator-verified. Only
    if ``whole.evolution`` cannot be imported at all does it fall back
    to the local record-shape migration
    (``migrate_records_fallback``); the report's ``path_used`` field
    always says which path ran. A migration the evolution engine
    *refuses* (e.g. unmapped lifecycle state) propagates as its
    ``EvolutionError`` -- it is never silently downgraded to fallback.

``capture_baselines(examples_dir)`` / ``compare(current, baselines)``
    Benchmark regression guard over ``whole.benchmark.run_benchmark``:
    per-example authored/generated lines, ratio, simulator pass/total,
    completeness, checker errors. ``compare`` returns structured
    regressions (completeness drop, simulator loss, ratio/generated
    drop beyond tolerance, new checker errors, build refusal, missing
    example); authored-line drift and new examples are reported as
    non-regression ``changes``. Committed baselines live in
    ``benchmark/BASELINES.json``; regenerate deliberately, never to
    silence a regression you have not explained.

SBOM: reuses ``whole.hardening.generate_sbom`` when importable (the
payload is staged to a temp dir so its product-file hashes are the
bundle bytes; registry modules are passed through for provenance).
If hardening is unavailable or fails, an SPDX-lite document covering
exactly the payload files is generated instead; ``sbom_source`` in the
manifest/report records which happened. Note the hardening SBOM's
toolchain section describes the *running* ``whole/`` package, which
is the bundled one when ``root`` is this repo (the normal case).

CLI wiring (coordinator to add in whole/cli.py; each maps 1:1 and
prints the returned dict as JSON, exit 0 iff ``ok`` where present)::

    whole --version                     -> print(f"whole {__version__}")
    whole doctor [--json] [--root DIR]  -> whole.doctor.diagnose()
    whole release <version> [--out DIR] [--test-count N]
                                        -> build_release(version, out)
    whole release-verify <tarball>      -> verify_bundle(tarball)
    whole benchmark-guard [--examples DIR]
                          [--baselines benchmark/BASELINES.json]
                          [--update]    -> compare(capture_baselines(..),
                                             load_baselines(..));
                                           --update rewrites baselines
                                           via write_baselines(..)

Until wired: ``python3 -m whole.release build|verify|baselines|guard``
and ``python3 -m whole.doctor`` provide the same surfaces.
"""
import argparse
import copy
import gzip
import hashlib
import io
import json
import os
import re
import sys
import tarfile
import tempfile
from pathlib import Path

from . import __version__

__all__ = [
    "build_release", "verify_bundle", "collect_payload",
    "run_upgrade_migration", "migrate_upgrade", "migrate_records_fallback",
    "capture_baselines", "compare", "write_baselines", "load_baselines",
    "DEFAULT_TOLERANCES", "main",
]

_VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.+\-]*$")
# Directories bundled recursively (payload-relative), and top files.
_BUNDLE_DIRS = ("whole", "examples", "docs", "registry", "schema")
_BUNDLE_FILES = ("README.md", "CHANGELOG.md", "AGENTS.md",
                 "BENCHMARK.md", "pyproject.toml")
_SKIP_DIRS = {"__pycache__", ".git", ".venv", "node_modules"}
_GENERATED = ("SHA256SUMS", "SBOM.spdx.json", "RELEASE-MANIFEST.json")


def _repo_root():
    return Path(__file__).resolve().parent.parent


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _epoch():
    raw = os.environ.get("SOURCE_DATE_EPOCH")
    return int(raw) if raw and raw.isdigit() else 0


# ------------------------------------------------------------- payload

def collect_payload(root=None):
    """{relative_posix_path: bytes} for everything the bundle ships.

    Sorted insertion order. ``whole/`` contributes ``*.py`` only (no
    ``__pycache__``/``.pyc``); other bundled dirs contribute every
    non-hidden file. A symlinked file/dir raises ``ValueError``: a
    release must be self-contained, never a pointer outside the tree.
    Missing optional pieces are simply absent (``build_release``
    records them in the manifest); a missing ``whole/__init__.py``
    is a hard error.
    """
    root = Path(root) if root is not None else _repo_root()
    if not (root / "whole" / "__init__.py").is_file():
        raise ValueError(f"not a Whole tree (no whole/__init__.py): {root}")
    payload = {}
    for dirname in _BUNDLE_DIRS:
        base = root / dirname
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(
                d for d in dirnames
                if d not in _SKIP_DIRS and not d.startswith("."))
            for name in dirnames:
                if os.path.islink(os.path.join(dirpath, name)):
                    raise ValueError(
                        f"symlinked directory in bundle tree: "
                        f"{os.path.relpath(os.path.join(dirpath, name), root)}")
            for name in sorted(filenames):
                if name.startswith(".") or name.endswith((".pyc", ".pyo")):
                    continue
                if dirname == "whole" and not name.endswith(".py"):
                    continue
                full = Path(dirpath) / name
                if full.is_symlink():
                    raise ValueError(
                        f"symlinked file in bundle tree: "
                        f"{full.relative_to(root).as_posix()}")
                payload[full.relative_to(root).as_posix()] = \
                    full.read_bytes()
    for name in _BUNDLE_FILES:
        full = root / name
        if full.is_file():
            if full.is_symlink():
                raise ValueError(f"symlinked file in bundle tree: {name}")
            payload[name] = full.read_bytes()
    return dict(sorted(payload.items()))


def _missing_pieces(root, payload):
    missing = []
    for dirname in _BUNDLE_DIRS:
        if not any(p.startswith(dirname + "/") for p in payload):
            missing.append(dirname + "/")
    for name in _BUNDLE_FILES:
        if name not in payload:
            missing.append(name)
    return missing


# ---------------------------------------------------------------- SBOM

def _spdx_lite(payload, version):
    """Fallback SPDX-2.3-shaped SBOM covering exactly the payload."""
    files = [{
        "SPDXID": "SPDXRef-File-" + _sha256(rel.encode())[:16],
        "fileName": f"./{rel}",
        "checksums": [{"algorithm": "SHA256",
                       "checksumValue": _sha256(data)}],
        "fileTypes": ["SOURCE" if rel.endswith(".py") else "OTHER"],
    } for rel, data in sorted(payload.items())]
    return {
        "spdxVersion": "SPDX-2.3",
        "dataLicense": "CC0-1.0",
        "SPDXID": "SPDXRef-DOCUMENT",
        "name": f"whole-lang-{version}-sbom",
        "documentNamespace": "https://whole.invalid/spdx/release-"
        + _sha256(json.dumps(
            {r: _sha256(d) for r, d in sorted(payload.items())},
            sort_keys=True).encode())[:32],
        "creationInfo": {
            "created": "1970-01-01T00:00:00Z",
            "creators": [f"Tool: whole-release-{__version__}"],
            "comment": "SPDX-lite fallback (whole.hardening unavailable); "
                       "fixed epoch for byte-reproducibility.",
        },
        "comment": "Zero external dependencies (Python stdlib only).",
        "packages": [{
            "SPDXID": "SPDXRef-Package-whole-lang",
            "name": "whole-lang",
            "versionInfo": version,
            "downloadLocation": "NOASSERTION",
            "filesAnalyzed": True,
            "licenseConcluded": "Apache-2.0",
            "hasFiles": [f["SPDXID"] for f in files],
        }],
        "files": files,
        "relationships": [{
            "spdxElementId": "SPDXRef-DOCUMENT",
            "relatedSpdxElement": "SPDXRef-Package-whole-lang",
            "relationshipType": "DESCRIBES",
        }],
        "hasExtractedLicensingInfos": [],
    }


def _make_sbom(payload, version, root):
    """(sbom_dict, source) reusing hardening.generate_sbom if usable."""
    try:
        from .hardening import generate_sbom
    except Exception as exc:  # import failure only -> fallback
        return _spdx_lite(payload, version), \
            f"spdx-lite-fallback: hardening import failed ({exc})"
    try:
        registry_dir = Path(root) / "registry"
        modules = []
        if registry_dir.is_dir():
            modules = sorted(
                d.name for d in registry_dir.iterdir()
                if d.is_dir() and (d / "manifest.json").is_file())
        with tempfile.TemporaryDirectory(prefix="whole-release-") as tmp:
            stage = Path(tmp)
            for rel, data in payload.items():
                dest = stage / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
            sbom = generate_sbom(
                stage, product_name=f"whole-lang-{version}",
                registry_dir=str(registry_dir) if modules else None,
                registry_modules=modules)
        return sbom, "whole.hardening.generate_sbom"
    except Exception as exc:
        return _spdx_lite(payload, version), \
            f"spdx-lite-fallback: hardening.generate_sbom failed ({exc})"


# --------------------------------------------------------- build bundle

def build_release(version, out_dir, root=None, test_count=None):
    """Build the deterministic release bundle; see module docstring.

    ``test_count`` is a placeholder slot: pass the full-suite count
    from the release run, or leave ``None`` and the manifest records
    ``test_count: null`` with an explicit placeholder note -- never a
    guessed number. Returns the report dict described above.
    """
    version = str(version).strip().lstrip("v")
    if not _VERSION_RE.match(version) or ".." in version:
        raise ValueError(f"invalid release version: {version!r}")
    root = Path(root) if root is not None else _repo_root()
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    prefix = f"whole-{version}"

    payload = collect_payload(root)
    sbom, sbom_source = _make_sbom(payload, version, root)
    sbom_bytes = (json.dumps(sbom, indent=2, sort_keys=True) + "\n") \
        .encode("utf-8")

    manifest = {
        "format": "whole-release-manifest/1",
        "name": "whole-lang",
        "version": version,
        "toolchain_version": __version__,
        "dependencies": [],
        "python_requires": ">=3.10",
        "test_count": test_count,
        "test_count_status": (
            "reported" if test_count is not None else
            "placeholder: coordinator fills from the full test run "
            "before publishing"),
        "sbom": {"path": "SBOM.spdx.json", "sha256": _sha256(sbom_bytes),
                 "source": sbom_source},
        "checksums_file": "SHA256SUMS",
        "missing_optional": _missing_pieces(root, payload),
        "file_count": len(payload),
        "total_bytes": sum(len(d) for d in payload.values()),
        "files": [{"path": rel, "sha256": _sha256(data),
                   "bytes": len(data)}
                  for rel, data in sorted(payload.items())],
    }
    manifest_bytes = (json.dumps(manifest, indent=2, sort_keys=True)
                      + "\n").encode("utf-8")

    members = dict(payload)
    members["SBOM.spdx.json"] = sbom_bytes
    members["RELEASE-MANIFEST.json"] = manifest_bytes
    sums = "".join(f"{_sha256(data)}  {rel}\n"
                   for rel, data in sorted(members.items()))
    members["SHA256SUMS"] = sums.encode("utf-8")

    tarball = out_dir / f"{prefix}.tar.gz"
    epoch = _epoch()
    # Write to a temp file in out_dir, then rename: a crashed build
    # never leaves a half-written tarball under the release name.
    fd, tmp_name = tempfile.mkstemp(dir=out_dir, prefix=".whole-",
                                    suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as raw:
            with gzip.GzipFile(filename="", mode="wb", compresslevel=9,
                               mtime=epoch, fileobj=raw) as gz:
                with tarfile.open(fileobj=gz, mode="w",
                                  format=tarfile.USTAR_FORMAT) as tar:
                    for rel in sorted(members):
                        data = members[rel]
                        info = tarfile.TarInfo(f"{prefix}/{rel}")
                        info.size = len(data)
                        info.mtime = epoch
                        info.uid = info.gid = 0
                        info.uname = info.gname = ""
                        info.mode = 0o644
                        tar.addfile(info, io.BytesIO(data))
        os.replace(tmp_name, tarball)
    except BaseException:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise

    tarball_bytes = tarball.read_bytes()
    tarball_sha = _sha256(tarball_bytes)
    sidecars = {
        "checksums_path": out_dir / f"{prefix}.SHA256SUMS",
        "manifest_path": out_dir / f"{prefix}.manifest.json",
        "sbom_path": out_dir / f"{prefix}.sbom.spdx.json",
        "tarball_sha256_path": out_dir / f"{prefix}.tar.gz.sha256",
    }
    sidecars["checksums_path"].write_bytes(members["SHA256SUMS"])
    sidecars["manifest_path"].write_bytes(manifest_bytes)
    sidecars["sbom_path"].write_bytes(sbom_bytes)
    sidecars["tarball_sha256_path"].write_text(
        f"{tarball_sha}  {tarball.name}\n", encoding="utf-8")

    return {
        "ok": True,
        "version": version,
        "tarball": str(tarball),
        "path": str(tarball),
        "sha256": tarball_sha,
        "bytes": len(tarball_bytes),
        "file_count": len(payload),
        "member_count": len(members),
        "sbom_source": sbom_source,
        "manifest": manifest,
        **{k: str(v) for k, v in sidecars.items()},
    }


# -------------------------------------------------------- verify bundle

def _member_problem(member):
    """Safety problem string for a tar member, or None if safe."""
    name = member.name
    if not name or name.startswith("/") or "\\" in name:
        return f"unsafe member name: {name!r}"
    parts = name.rstrip("/").split("/")
    if any(p in ("", ".", "..") for p in parts):
        return f"path traversal in member name: {name!r}"
    if member.issym() or member.islnk():
        return f"link member refused: {name!r}"
    if not (member.isfile() or member.isdir()):
        return f"non-regular member refused: {name!r} ({member.type!r})"
    return None


def verify_bundle(path):
    """Verify a release bundle in place (never extracts); see docstring."""
    path = Path(path)
    report = {"ok": False, "path": str(path), "version": None,
              "members": 0, "checked": 0, "errors": [], "warnings": [],
              "manifest": None}
    if not path.is_file():
        report["errors"].append(f"bundle not found: {path}")
        return report

    # Adjacent tarball checksum sidecar, when present, must agree.
    sidecar = Path(str(path) + ".sha256")
    if sidecar.is_file():
        try:
            expected = sidecar.read_text(encoding="utf-8").split()[0]
            if expected != _sha256(path.read_bytes()):
                report["errors"].append(
                    "tarball sha256 does not match adjacent "
                    f"{sidecar.name}")
        except Exception as exc:
            report["warnings"].append(f"unreadable sidecar: {exc}")

    contents = {}
    try:
        with tarfile.open(path, "r:*") as tar:
            members = tar.getmembers()
            report["members"] = len(members)
            seen = set()
            for member in members:
                problem = _member_problem(member)
                if problem:
                    report["errors"].append(problem)
                    continue
                if member.name in seen:
                    report["errors"].append(
                        f"duplicate member: {member.name!r}")
                    continue
                seen.add(member.name)
                if member.isfile():
                    extracted = tar.extractfile(member)
                    contents[member.name] = \
                        extracted.read() if extracted else b""
    except Exception as exc:
        report["errors"].append(f"unreadable tarball: {exc}")
        return report

    prefixes = {name.split("/")[0] for name in contents}
    if len(prefixes) != 1:
        report["errors"].append(
            f"expected one top-level prefix, found {sorted(prefixes)}")
        return report
    prefix = prefixes.pop()
    if not prefix.startswith("whole-"):
        report["errors"].append(f"unexpected top-level prefix: {prefix!r}")
    version = prefix[len("whole-"):]
    report["version"] = version
    rel_contents = {name[len(prefix) + 1:]: data
                    for name, data in contents.items()}

    for generated in _GENERATED:
        if generated not in rel_contents:
            report["errors"].append(f"missing generated member: {generated}")
    if "SHA256SUMS" not in rel_contents:
        return report

    listed = {}
    for line in rel_contents["SHA256SUMS"].decode(
            "utf-8", "replace").splitlines():
        if not line.strip():
            continue
        parts = line.split(None, 1)
        if len(parts) != 2 or not re.fullmatch(r"[0-9a-f]{64}", parts[0]):
            report["errors"].append(f"malformed SHA256SUMS line: {line!r}")
            continue
        listed[parts[1].strip().lstrip("*")] = parts[0]

    for rel, expected in sorted(listed.items()):
        if rel not in rel_contents:
            report["errors"].append(f"SHA256SUMS lists missing file: {rel}")
        elif _sha256(rel_contents[rel]) != expected:
            report["errors"].append(f"checksum mismatch: {rel}")
        else:
            report["checked"] += 1
    for rel in sorted(rel_contents):
        if rel != "SHA256SUMS" and rel not in listed:
            report["errors"].append(f"member not in SHA256SUMS: {rel}")

    if "RELEASE-MANIFEST.json" in rel_contents:
        try:
            manifest = json.loads(rel_contents["RELEASE-MANIFEST.json"])
            report["manifest"] = manifest
            if manifest.get("version") != version:
                report["errors"].append(
                    f"manifest version {manifest.get('version')!r} != "
                    f"bundle prefix version {version!r}")
            manifest_files = {f["path"]: f["sha256"]
                              for f in manifest.get("files", [])}
            payload = {rel for rel in rel_contents
                       if rel not in _GENERATED}
            if set(manifest_files) != payload:
                report["errors"].append(
                    "manifest file list disagrees with bundle payload: "
                    f"only-in-manifest={sorted(set(manifest_files)-payload)} "
                    f"only-in-bundle={sorted(payload-set(manifest_files))}")
            for rel, expected in sorted(manifest_files.items()):
                if rel in rel_contents and \
                        _sha256(rel_contents[rel]) != expected:
                    report["errors"].append(
                        f"manifest hash mismatch: {rel}")
        except Exception as exc:
            report["errors"].append(f"unreadable release manifest: {exc}")

    if "SBOM.spdx.json" in rel_contents:
        try:
            sbom = json.loads(rel_contents["SBOM.spdx.json"])
            if sbom.get("spdxVersion") != "SPDX-2.3" or \
                    not sbom.get("packages"):
                report["errors"].append(
                    "SBOM is not an SPDX-2.3 document with packages")
        except Exception as exc:
            report["errors"].append(f"unreadable SBOM: {exc}")

    report["ok"] = not report["errors"]
    return report


# ------------------------------------------- upgrade / migration helper

def migrate_records_fallback(records, renames=None, defaults=None,
                             state_remap=None, drop_fields=None):
    """Record-shape migration without whole.evolution (fallback path).

    ``records`` is ``{Entity: [record, ...]}``. ``renames`` /
    ``state_remap`` are ``{Entity: {old: new}}`` (state_remap may also
    be a flat ``{old_state: new_state}``); ``defaults`` is
    ``{Entity: {field: value}}`` or ``{"Entity.field": value}``;
    ``drop_fields`` is ``{Entity: [field, ...]}``. Input is never
    mutated; unknown entities/fields are carried through untouched.
    This proves shape survival only -- it does not check the new
    graph, which is why the evolution engine is the primary path.
    """
    renames = renames or {}
    state_remap = state_remap or {}
    drop_fields = drop_fields or {}
    nested_defaults = {}
    for key, value in (defaults or {}).items():
        if isinstance(value, dict):
            nested_defaults.setdefault(key, {}).update(value)
        elif "." in key:
            entity, field = key.split(".", 1)
            nested_defaults.setdefault(entity, {})[field] = value
    flat_remap = state_remap if state_remap and not any(
        isinstance(v, dict) for v in state_remap.values()) else {}
    out = {}
    for entity, rows in (records or {}).items():
        migrated = []
        for record in rows:
            row = copy.deepcopy(record)
            for old, new in (renames.get(entity) or {}).items():
                if old in row and new not in row:
                    row[new] = row.pop(old)
                elif old in row:
                    row.pop(old)
            for field in drop_fields.get(entity) or []:
                row.pop(field, None)
            for field, value in (nested_defaults.get(entity)
                                 or {}).items():
                row.setdefault(field, copy.deepcopy(value))
            remap = flat_remap or (state_remap.get(entity) or {})
            for key in ("status", "state"):
                if row.get(key) in remap:
                    row[key] = remap[row[key]]
            migrated.append(row)
        out[entity] = migrated
    return out


def run_upgrade_migration(records, old_source, new_source, defaults=None,
                          rename_hints=None, state_remap=None,
                          renames=None, drop_fields=None):
    """Migrate v0.7-shaped records across a graph upgrade; see docstring.

    Primary path: ``whole.evolution.verify_migration`` (builds the
    migration from the old/new graphs, applies it, and proves the new
    graph checks clean and simulates). ``renames``/``drop_fields`` are
    only used by the import-failure fallback. Returns a report with
    ``path_used``, record counts, migrated records, and (evolution
    path) checker/simulator proof. Evolution refusals propagate.
    """
    def count(value):
        if isinstance(value, list):
            return len(value)
        return sum(len(rows) for rows in (value or {}).values())

    try:
        from .evolution import verify_migration
    except Exception as exc:
        migrated = migrate_records_fallback(
            records, renames=renames, defaults=defaults,
            state_remap=state_remap, drop_fields=drop_fields)
        return {
            "ok": count(migrated) == count(records),
            "path_used": f"fallback record-shape migration "
                         f"(whole.evolution unimportable: {exc})",
            "records_before": count(records),
            "records_after": count(migrated),
            "migrated_records": migrated,
            "checker": None, "simulator": None, "migration_id": None,
        }
    report = verify_migration(
        old_source, new_source, records, defaults=defaults,
        rename_hints=rename_hints, state_remap=state_remap)
    return {
        "ok": report["ok"],
        "path_used": "whole.evolution.verify_migration "
                     "(build_migration + checker + simulator proof)",
        "migration_id": report["migration_id"],
        "plan": report["plan"],
        "records_before": report["records_before"],
        "records_after": report["records_after"],
        "migrated_records": report["migrated_records"],
        "checker": {"errors": report["checker"]["errors"],
                    "warnings": report["checker"]["warnings"]},
        "simulator": {"passed": report["simulator"]["passed"],
                      "total": report["simulator"]["total"]},
    }


migrate_upgrade = run_upgrade_migration


# --------------------------------------------- benchmark regression guard

DEFAULT_TOLERANCES = {
    # completeness may wobble this many points before it is a regression
    "completeness_points": 0.5,
    # ratio / generated lines may drop this relative % before flagging
    "ratio_drop_pct": 5.0,
    "generated_drop_pct": 5.0,
    # any simulator loss / new checker error is a regression
    "simulator_passed_drop": 0,
    "checker_errors_increase": 0,
}


def capture_baselines(examples_dir="examples"):
    """Baseline metrics per example via whole.benchmark.run_benchmark.

    Deterministic (no timestamp) so ``benchmark/BASELINES.json`` diffs
    only when the numbers move.
    """
    from .benchmark import run_benchmark
    bench = run_benchmark(str(examples_dir))
    examples = {}
    for row in bench["results"]:
        examples[row["name"]] = {
            "file": row["file"],
            "authored_lines": row["authored_lines"],
            "generated_lines": row["generated_lines"],
            "ratio": row["ratio"],
            "simulator_passed": row["simulator_passed"],
            "simulator_total": row["simulator_total"],
            "completeness": row["completeness_score"],
            "checker_errors": row["checker_errors"],
            "checker_warnings": row["checker_warnings"],
            "nodes": row["nodes_total"],
            "build_ok": row["build_ok"],
        }
    return {
        "format": "whole-benchmark-baselines/1",
        "toolchain_version": __version__,
        "tolerances": dict(DEFAULT_TOLERANCES),
        "examples": dict(sorted(examples.items())),
        "summary": bench["summary"],
    }


def _normalise_metrics(data):
    """{name: metrics} from a capture, a run_benchmark dict, or raw map."""
    if not isinstance(data, dict):
        return {}
    if isinstance(data.get("examples"), dict):
        raw = data["examples"]
    elif isinstance(data.get("results"), list):
        raw = {r["name"]: r for r in data["results"]}
    else:
        raw = data
    out = {}
    for name, row in raw.items():
        if not isinstance(row, dict):
            continue
        sim_passed = row.get("simulator_passed")
        sim_total = row.get("simulator_total")
        sim = row.get("simulator")
        if sim_passed is None and isinstance(sim, str) and "/" in sim:
            a, b = sim.split("/", 1)
            sim_passed, sim_total = int(a), int(b)
        elif sim_passed is None and isinstance(sim, dict):
            sim_passed, sim_total = sim.get("passed"), sim.get("total")
        out[name] = {
            "authored_lines": row.get("authored_lines", row.get("authored")),
            "generated_lines": row.get("generated_lines",
                                       row.get("generated")),
            "ratio": row.get("ratio"),
            "simulator_passed": sim_passed,
            "simulator_total": sim_total,
            "completeness": row.get("completeness",
                                    row.get("completeness_score")),
            "checker_errors": row.get("checker_errors"),
            "build_ok": row.get("build_ok"),
        }
    return out


def compare(current, baselines, tolerances=None):
    """Structured regression report: current metrics vs baselines.

    Both sides accept a ``capture_baselines`` dict, a
    ``run_benchmark`` dict, or a plain ``{name: metrics}`` map.
    Regressions: example missing; build_ok True->False; checker
    errors up; completeness down beyond ``completeness_points``;
    simulator passed/total down; ratio or generated lines down beyond
    the relative-% tolerances (a baseline ratio that vanishes counts).
    Authored-line drift, new examples and improvements are ``changes``,
    not regressions -- editing an example is not a failure, losing
    generated output/completeness/simulation silently is.
    """
    tol = dict(DEFAULT_TOLERANCES)
    if isinstance(baselines, dict) and isinstance(
            baselines.get("tolerances"), dict):
        tol.update(baselines["tolerances"])
    if tolerances:
        tol.update(tolerances)
    cur = _normalise_metrics(current)
    base = _normalise_metrics(baselines)
    regressions, changes = [], []

    def regress(example, metric, baseline, value, tolerance, message):
        regressions.append({
            "example": example, "metric": metric, "baseline": baseline,
            "current": value,
            "delta": (round(value - baseline, 4)
                      if isinstance(value, (int, float))
                      and isinstance(baseline, (int, float)) else None),
            "tolerance": tolerance, "message": message})

    for name in sorted(base):
        b, c = base[name], cur.get(name)
        if c is None:
            regress(name, "presence", "present", "missing", None,
                    f"{name}: example missing from current run")
            continue
        if b["build_ok"] and c["build_ok"] is False:
            regress(name, "build_ok", True, False, None,
                    f"{name}: build now refused/failing")
        if None not in (b["checker_errors"], c["checker_errors"]) and \
                c["checker_errors"] > b["checker_errors"] \
                + tol["checker_errors_increase"]:
            regress(name, "checker_errors", b["checker_errors"],
                    c["checker_errors"], tol["checker_errors_increase"],
                    f"{name}: checker errors {b['checker_errors']} -> "
                    f"{c['checker_errors']}")
        if None not in (b["completeness"], c["completeness"]) and \
                c["completeness"] < b["completeness"] \
                - tol["completeness_points"]:
            regress(name, "completeness", b["completeness"],
                    c["completeness"], tol["completeness_points"],
                    f"{name}: completeness {b['completeness']} -> "
                    f"{c['completeness']}")
        for metric in ("simulator_passed", "simulator_total"):
            if None not in (b[metric], c[metric]) and \
                    c[metric] < b[metric] - tol["simulator_passed_drop"]:
                regress(name, metric, b[metric], c[metric],
                        tol["simulator_passed_drop"],
                        f"{name}: {metric} {b[metric]} -> {c[metric]}")
        if b["ratio"] is not None:
            if c["ratio"] is None:
                regress(name, "ratio", b["ratio"], None,
                        tol["ratio_drop_pct"],
                        f"{name}: ratio {b['ratio']} -> none "
                        "(no generated output)")
            elif b["ratio"] > 0 and c["ratio"] < b["ratio"] * (
                    1 - tol["ratio_drop_pct"] / 100.0):
                regress(name, "ratio", b["ratio"], c["ratio"],
                        tol["ratio_drop_pct"],
                        f"{name}: ratio {b['ratio']} -> {c['ratio']} "
                        f"(> {tol['ratio_drop_pct']}% drop)")
        if b["generated_lines"] and c["generated_lines"] is not None and \
                c["generated_lines"] < b["generated_lines"] * (
                    1 - tol["generated_drop_pct"] / 100.0):
            regress(name, "generated_lines", b["generated_lines"],
                    c["generated_lines"], tol["generated_drop_pct"],
                    f"{name}: generated lines {b['generated_lines']} -> "
                    f"{c['generated_lines']} "
                    f"(> {tol['generated_drop_pct']}% drop)")
        if None not in (b["authored_lines"], c["authored_lines"]) and \
                b["authored_lines"] != c["authored_lines"]:
            changes.append({
                "example": name, "metric": "authored_lines",
                "baseline": b["authored_lines"],
                "current": c["authored_lines"],
                "message": f"{name}: authored lines "
                           f"{b['authored_lines']} -> "
                           f"{c['authored_lines']} (example edited; "
                           "regenerate baselines deliberately)"})
    for name in sorted(set(cur) - set(base)):
        changes.append({"example": name, "metric": "presence",
                        "baseline": "missing", "current": "present",
                        "message": f"{name}: new example, no baseline yet"})
    return {"ok": not regressions, "regressions": regressions,
            "changes": changes, "checked": len(base),
            "tolerances": tol}


def write_baselines(path="benchmark/BASELINES.json",
                    examples_dir="examples"):
    """Capture current baselines and write them deterministically."""
    baselines = capture_baselines(examples_dir)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(baselines, indent=2, sort_keys=True)
                    + "\n", encoding="utf-8")
    return {"written": str(path), "examples": len(baselines["examples"]),
            "baselines": baselines}


def load_baselines(path="benchmark/BASELINES.json"):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# ------------------------------------------------------------------ CLI

def main(argv=None):
    """python3 -m whole.release build|verify|baselines|guard ..."""
    ap = argparse.ArgumentParser(prog="whole.release")
    sub = ap.add_subparsers(dest="command", required=True)
    p = sub.add_parser("build")
    p.add_argument("version")
    p.add_argument("--out", default="dist-release")
    p.add_argument("--root", default=None)
    p.add_argument("--test-count", type=int, default=None)
    p = sub.add_parser("verify")
    p.add_argument("tarball")
    p = sub.add_parser("baselines")
    p.add_argument("--examples", default="examples")
    p.add_argument("--out", default="benchmark/BASELINES.json")
    p = sub.add_parser("guard")
    p.add_argument("--examples", default="examples")
    p.add_argument("--baselines", default="benchmark/BASELINES.json")
    args = ap.parse_args(argv)
    if args.command == "build":
        result = build_release(args.version, args.out, root=args.root,
                               test_count=args.test_count)
        result = {k: v for k, v in result.items() if k != "manifest"}
    elif args.command == "verify":
        result = verify_bundle(args.tarball)
        result = {k: v for k, v in result.items() if k != "manifest"}
    elif args.command == "baselines":
        result = write_baselines(args.out, args.examples)
        result = {k: v for k, v in result.items() if k != "baselines"}
    else:
        result = compare(capture_baselines(args.examples),
                         load_baselines(args.baselines))
    print(json.dumps(result, indent=2, sort_keys=True, default=str))
    return 0 if result.get("ok", True) else 1


if __name__ == "__main__":
    sys.exit(main())
