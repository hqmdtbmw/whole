"""Hosted operations: backup/restore drill, dashboard, preflight (rc6).

The hosted runtime (``whole/hosted.py`` + ``whole/runtime.py``) keeps
all of its durable state in exactly two places:

- one SQLite file -- records, the append-only audit/event log, actor
  tokens, consents, the per-person identity store
  (``identity_*`` tables, same database by design) and the sync log
  (``sync_*`` tables); and
- one registry directory -- published module directories with
  ``manifest.json`` provenance.

This module makes that state operable without any new dependency:

``backup_hosted(db_path, out_dir, registry_dir=None, ...)``
    Consistent snapshot via the SQLite backup API (safe while the
    server is running; a plain file copy of a live WAL database is
    not), a copy of the registry tree, and a ``manifest.json`` with a
    SHA-256 + byte count for every file, per-table row counts and an
    integrity verdict. With ``signing_key=`` the manifest is
    HMAC-SHA256 signed (symmetric: anyone who can verify can forge --
    it proves the backup was made by a key holder and not altered
    since, it is not public-key identity).
``verify_backup(backup_dir, ...)``
    Re-checks a backup directory end to end and returns a report;
    never raises for a bad backup. Detects missing/extra/altered
    files, path traversal in the manifest, a corrupt snapshot, row
    counts that no longer match, and signature problems.
``restore_hosted(backup_dir, dest_dir, ...)``
    Verifies first and refuses a corrupt/tampered backup outright.
    Refuses to restore over a non-empty destination unless
    ``overwrite=True``, and even then the old destination is moved
    aside to ``<dest>.pre-restore`` rather than deleted. After the
    copy, the restored tree is re-verified (checksums, SQLite
    integrity, table counts, registry module verification) before
    success is reported. The restored directory contains
    ``runtime.db``, ``registry/`` (when backed up), ``identity.db``
    (only when a separate identity database was backed up) and the
    backup ``manifest.json``, so a restored tree itself verifies as
    a backup until the server starts writing to it.
``dashboard_payload(...)`` / ``render_dashboard_html(payload)``
    Observability JSON built from the runtime audit log + telemetry
    (request/error counts, money-rule refusals, consent denials,
    budget status, sync lag against named peer vectors) and a static
    HTML rendering with inline CSS only -- no scripts, no external
    assets. No new server route: the coordinator wires a CLI command
    that writes the JSON/HTML wherever the deployer serves it.
``deployment_preflight(...)``
    The executable half of docs/HOSTED.md: environment secrets
    present and long enough (values never reported), database and
    registry paths sane, bind host vs token posture, disk headroom.
    Returns structured checks; never raises for a bad environment.

Honest limits: there is no public Whole hosting service and no
public registry; this is readiness for a deployer running the hosted
server themselves, behind their own TLS-terminating reverse proxy
(the hosted server is plain HTTP). Backups are not encrypted --
anyone with the backup directory has the records, token hashes and
identity data, so store and transport them like the database itself.
HMAC signing detects tampering only for verifiers holding the key.

Errors are structured: :class:`HostedOpsError` carries a
``diagnostic`` dict ``{code, severity, message, impact, repair}``
(codes ``HOPS001``-``HOPS099``), matching the checker/resilience
diagnostic shape.

Module CLI (until the coordinator wires ``whole backup`` etc. into
``whole/cli.py``)::

    python3 -m whole.hosted_ops backup  --db whole.db --registry registry --out backups/2026-12-31
    python3 -m whole.hosted_ops verify  backups/2026-12-31
    python3 -m whole.hosted_ops restore backups/2026-12-31 --dest restored/
    python3 -m whole.hosted_ops dashboard app.whole --db whole.db --html dashboard.html
    python3 -m whole.hosted_ops preflight --db whole.db --registry registry

Signing keys come from an environment variable (default
``WHOLE_BACKUP_KEY``; hex or raw, at least 16 bytes) and are never
printed.
"""
import argparse
import hashlib
import hmac
import html
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import pathname2url

from . import __version__

__all__ = [
    "HostedOpsError", "BACKUP_FORMAT", "DASHBOARD_SCHEMA",
    "backup_hosted", "verify_backup", "restore_hosted",
    "dashboard_payload", "render_dashboard_html",
    "deployment_preflight", "main",
]

BACKUP_FORMAT = "whole-hosted-backup/1"
DASHBOARD_SCHEMA = "whole-hosted-dashboard/1"
_MANIFEST = "manifest.json"
_MIN_KEY_BYTES = 16
_SQLITE_HEADER = b"SQLite format 3\x00"

# Audit error codes grouped for the dashboard. Money-rule refusals are
# the runtime's money_rule_violation (the W039-W043 invariant detail
# rides inside error.invariant); consent denials are the consent gate.
_MONEY_CODES = {"money_rule_violation", "W039", "W040", "W041",
                "W042", "W043"}
_CONSENT_CODES = {"consent_required", "consent_limit_exceeded",
                  "consent_denied", "notification_consent_denied"}
_PERMISSION_CODES = {"permission_denied", "unauthenticated"}
_INVARIANT_CODES = {"invariant_violation", "idempotency_conflict"}


class HostedOpsError(Exception):
    """Structured hosted-ops refusal (diagnostic with repair)."""

    def __init__(self, code, message, impact, repair, **extra):
        self.diagnostic = {
            "code": code, "severity": "error", "message": message,
            "impact": list(impact), "repair": repair,
        }
        self.diagnostic.update(extra)
        self.code = code
        super().__init__(f"{code}: {message}")


def _raise(code, message, impact, repair, **extra):
    raise HostedOpsError(code, message, impact, repair, **extra)


def _now_iso(now=None):
    if now is None:
        return datetime.now(timezone.utc).isoformat()
    if isinstance(now, datetime):
        aware = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
        return aware.isoformat()
    return str(now)


def _key_bytes(signing_key):
    """Normalise a signing key; None stays None, short keys refuse."""
    if signing_key is None:
        return None
    if isinstance(signing_key, str):
        raw = signing_key.strip()
        try:
            key = bytes.fromhex(raw)
        except ValueError:
            key = raw.encode("utf-8")
    elif isinstance(signing_key, (bytes, bytearray)):
        key = bytes(signing_key)
    else:
        _raise("HOPS001", "signing_key must be bytes, str or None",
               ["backup was not created or verified"],
               "Pass the key as bytes/str, or load it from an "
               "environment variable with load_key-style handling.")
    if len(key) < _MIN_KEY_BYTES:
        _raise("HOPS001",
               f"signing key is {len(key)} bytes; at least "
               f"{_MIN_KEY_BYTES} are required",
               ["a short key would make the manifest signature "
                "brute-forceable"],
               "Generate a 32-byte key (whole.security.generate_key) "
               "and store it in the environment, never in the repo.")
    return key


def _sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical(obj):
    return json.dumps(obj, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def _sign_manifest(manifest, key):
    payload = {k: v for k, v in manifest.items() if k != "signature"}
    return hmac.new(key, _canonical(payload),
                    hashlib.sha256).hexdigest()


# ------------------------------------------------------------ sqlite bits

def _probe_sqlite_file(path, label):
    """Refuse (structured) anything that is not a real SQLite file."""
    if str(path) == ":memory:":
        _raise("HOPS002", f"{label} is :memory:; there is nothing "
                          "durable to back up",
               ["an in-memory database vanishes with the process"],
               "Run the hosted server with a file --db path, then "
               "back that file up.")
    p = Path(path)
    if p.is_dir():
        _raise("HOPS002", f"{label} path is a directory: {path}",
               ["no snapshot was taken"],
               "Pass the database file inside that directory.")
    if not p.is_file():
        _raise("HOPS002", f"{label} file does not exist: {path}",
               ["no snapshot was taken"],
               "Check the --db path against the running server's "
               "configuration; nothing was created for you.")
    if p.stat().st_size == 0:
        _raise("HOPS002", f"{label} file is empty (0 bytes): {path}",
               ["an empty file is a fresh database to SQLite, not a "
                "hosted runtime worth backing up"],
               "Start the server once so it creates its schema, or "
               "point at the real database file.")
    with open(p, "rb") as handle:
        header = handle.read(len(_SQLITE_HEADER))
    if header != _SQLITE_HEADER:
        _raise("HOPS002", f"{label} file is not a SQLite database: "
                          f"{path}",
               ["refusing to snapshot a file the runtime itself "
                "would refuse to open"],
               "Restore the real database from an earlier backup, "
               "or fix the path; the file was not modified.")
    return p


def _connect_ro(path):
    uri = "file:" + pathname2url(str(Path(path).resolve())) + "?mode=ro"
    return sqlite3.connect(uri, uri=True)


def _sqlite_facts(path):
    """Integrity verdict + per-table row counts for a snapshot file."""
    conn = _connect_ro(path)
    try:
        row = conn.execute("PRAGMA integrity_check(1)").fetchone()
        integrity = row[0] if row else "no result"
        tables = {}
        names = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        for name in names:
            tables[name] = conn.execute(
                f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
        user_version = conn.execute("PRAGMA user_version").fetchone()[0]
        return {"integrity": integrity, "tables": tables,
                "user_version": user_version}
    finally:
        conn.close()


def _snapshot_sqlite(source, dest):
    """Consistent snapshot via the SQLite backup API."""
    src = _connect_ro(source)
    try:
        dst = sqlite3.connect(str(dest))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


# ----------------------------------------------------------------- backup

def _registry_files(registry_dir):
    """Sorted relative file list of a registry tree; refuse symlinks."""
    root = Path(registry_dir)
    if not root.is_dir():
        _raise("HOPS003", f"registry directory does not exist: "
                          f"{registry_dir}",
               ["no backup was created"],
               "Pass the registry directory the hosted server "
               "serves, or omit registry_dir for a database-only "
               "backup.")
    rels = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(dirnames):
            if os.path.islink(os.path.join(dirpath, name)):
                _raise("HOPS003",
                       "registry contains a symlinked directory: "
                       + os.path.relpath(os.path.join(dirpath, name),
                                         root),
                       ["following symlinks could pull files from "
                        "outside the registry into the backup"],
                       "Replace the symlink with a real copy of the "
                       "module, then back up again.")
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            if os.path.islink(full):
                _raise("HOPS003",
                       "registry contains a symlinked file: "
                       + os.path.relpath(full, root),
                       ["following symlinks could pull files from "
                        "outside the registry into the backup"],
                       "Replace the symlink with a real copy, then "
                       "back up again.")
            rels.append(os.path.relpath(full, root).replace(os.sep, "/"))
    return sorted(rels)


def _registry_module_index(registry_root):
    """[{name, version, path}] from manifest.json files, no gate run.

    Backup records what is there; verification of module evidence is
    the registry gate's job and is reported at restore time.
    """
    modules = []
    root = Path(registry_root)
    if not root.is_dir():
        return modules
    for entry in sorted(os.listdir(root)):
        manifest_path = root / entry / "manifest.json"
        if not manifest_path.is_file():
            continue
        try:
            manifest = json.loads(
                manifest_path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            modules.append({"name": entry.split("@", 1)[0],
                            "version": None, "path": entry,
                            "manifest_parseable": False})
            continue
        modules.append({
            "name": manifest.get("name", entry.split("@", 1)[0]),
            "version": manifest.get("version"),
            "path": entry, "manifest_parseable": True})
    return modules


def backup_hosted(db_path, out_dir, registry_dir=None,
                  identity_db_path=None, signing_key=None,
                  label=None, now=None, overwrite=False):
    """Back up hosted state to ``out_dir``; returns a report dict.

    The runtime SQLite file already contains the identity store and
    sync log; pass ``identity_db_path`` only for a deployment that
    keeps identity in a separate SQLite file. Refuses a non-empty
    ``out_dir`` unless ``overwrite=True`` (the old backup is moved
    aside to ``<out>.pre-backup``, never silently deleted). The
    backup is assembled in a temporary sibling directory and renamed
    into place, so a crashed backup never looks complete.
    """
    key = _key_bytes(signing_key)
    db = _probe_sqlite_file(db_path, "runtime database")
    identity_db = None
    if identity_db_path is not None:
        if Path(identity_db_path).resolve() == db.resolve():
            _raise("HOPS002",
                   "identity_db_path is the same file as db_path",
                   ["the identity store already lives in the runtime "
                    "database; snapshotting it twice would corrupt "
                    "the manifest's meaning"],
                   "Omit identity_db_path unless identity really is "
                   "a separate SQLite file.")
        identity_db = _probe_sqlite_file(identity_db_path,
                                         "identity database")
    registry_rels = (_registry_files(registry_dir)
                     if registry_dir is not None else [])

    out = Path(out_dir)
    moved_aside = None
    if out.exists() and any(out.iterdir()):
        if not overwrite:
            _raise("HOPS004",
                   f"backup destination is not empty: {out_dir}",
                   ["refusing to mix two backups in one directory"],
                   "Choose a fresh destination (e.g. one directory "
                   "per date), or pass overwrite=True to move the "
                   "old backup aside first.")
        aside = Path(str(out) + ".pre-backup")
        if aside.exists():
            _raise("HOPS004",
                   f"cannot move old backup aside: {aside} exists",
                   ["nothing was overwritten"],
                   "Move or delete the .pre-backup directory "
                   "yourself, then retry.")
        os.replace(out, aside)
        moved_aside = str(aside)
    out.parent.mkdir(parents=True, exist_ok=True)

    staging = Path(tempfile.mkdtemp(prefix=".whole-backup-",
                                    dir=str(out.parent)))
    try:
        _snapshot_sqlite(db, staging / "runtime.db")
        database = _sqlite_facts(staging / "runtime.db")
        if database["integrity"] != "ok":
            _raise("HOPS005",
                   "runtime snapshot failed its integrity check: "
                   + str(database["integrity"]),
                   ["the source database may be corrupt; a backup "
                    "of it would restore corruption"],
                   "Stop the server, run PRAGMA integrity_check on "
                   "the database, and restore from an earlier "
                   "verified backup if it is corrupt.")
        identity_facts = None
        if identity_db is not None:
            _snapshot_sqlite(identity_db, staging / "identity.db")
            identity_facts = _sqlite_facts(staging / "identity.db")
            if identity_facts["integrity"] != "ok":
                _raise("HOPS005",
                       "identity snapshot failed its integrity "
                       "check: " + str(identity_facts["integrity"]),
                       ["the identity database may be corrupt"],
                       "Check the identity database before backing "
                       "it up; see the runtime-database repair.")
        for rel in registry_rels:
            dest = staging / "registry" / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(Path(registry_dir) / rel, dest)

        files = []
        for dirpath, dirnames, filenames in os.walk(staging):
            dirnames.sort()
            for name in sorted(filenames):
                full = Path(dirpath) / name
                rel = full.relative_to(staging).as_posix()
                kind = ("runtime-db" if rel == "runtime.db" else
                        "identity-db" if rel == "identity.db" else
                        "registry")
                files.append({
                    "path": rel, "kind": kind,
                    "bytes": full.stat().st_size,
                    "sha256": _sha256_file(full)})
        files.sort(key=lambda f: f["path"])
        manifest = {
            "format": BACKUP_FORMAT,
            "created_at": _now_iso(now),
            "whole_version": __version__,
            "label": label,
            "database": database,
            "identity_database": identity_facts,
            "registry": {
                "included": registry_dir is not None,
                "modules": (_registry_module_index(
                    staging / "registry")
                    if registry_dir is not None else []),
            },
            "files": files,
        }
        if key is not None:
            manifest["signature"] = {
                "algorithm": "hmac-sha256",
                "value": _sign_manifest(manifest, key)}
        (staging / _MANIFEST).write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n",
            encoding="utf-8")
        if out.exists():
            out.rmdir()  # only reachable when empty
        os.replace(staging, out)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return {
        "ok": True, "backup_dir": str(out),
        "created_at": manifest["created_at"],
        "whole_version": __version__, "label": label,
        "signed": key is not None,
        "files": len(files),
        "bytes": sum(f["bytes"] for f in files),
        "database_tables": database["tables"],
        "registry_modules": manifest["registry"]["modules"],
        "moved_aside": moved_aside,
    }


# ----------------------------------------------------------------- verify

def _diag(code, message, impact, repair, **extra):
    entry = {"code": code, "severity": "error", "message": message,
             "impact": list(impact), "repair": repair}
    entry.update(extra)
    return entry


def _safe_rel(path):
    return (isinstance(path, str) and path
            and not path.startswith(("/", "\\"))
            and "\\" not in path and "\x00" not in path
            and all(part not in ("", ".", "..")
                    for part in path.split("/")))


def verify_backup(backup_dir, signing_key=None,
                  require_signature=False):
    """Verify a backup directory; report dict, never raises.

    ``ok`` is False if any file is missing, extra, resized or
    rehashed differently, if the manifest is malformed or points
    outside the backup, if the snapshot fails SQLite integrity or
    its table counts drifted from the manifest, or if signature
    policy is not met. A signed backup verified without a key is
    reported with a warning, not silently trusted; pass the key, or
    ``require_signature=True`` to make that a failure.
    """
    errors, warnings = [], []
    report = {"ok": False, "backup_dir": str(backup_dir),
              "errors": errors, "warnings": warnings,
              "manifest": None, "signed": False,
              "signature_verified": False, "files_checked": 0}
    root = Path(backup_dir)
    if not root.is_dir():
        errors.append(_diag(
            "HOPS010", f"backup directory does not exist: {backup_dir}",
            ["nothing can be restored from it"],
            "Point at a directory produced by backup_hosted / "
            "`whole backup`."))
        return report
    manifest_path = root / _MANIFEST
    if not manifest_path.is_file():
        errors.append(_diag(
            "HOPS010", f"no {_MANIFEST} in {backup_dir}",
            ["without the manifest there are no checksums to trust"],
            "This is not a Whole hosted backup directory; restore "
            "from one that contains manifest.json."))
        return report
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (ValueError, OSError) as exc:
        errors.append(_diag(
            "HOPS010", f"manifest is not readable JSON: {exc}",
            ["the backup cannot be verified"],
            "Treat the backup as corrupt; use an earlier verified "
            "backup."))
        return report
    if not isinstance(manifest, dict) \
            or manifest.get("format") != BACKUP_FORMAT:
        errors.append(_diag(
            "HOPS010",
            f"manifest format is not {BACKUP_FORMAT!r}",
            ["the backup cannot be verified by this version"],
            "Restore with the Whole version that wrote the backup, "
            "or use a backup in the current format."))
        return report
    report["manifest"] = {
        k: manifest.get(k) for k in
        ("format", "created_at", "whole_version", "label")}

    # Signature policy.
    signature = manifest.get("signature")
    report["signed"] = bool(signature)
    key = None
    if signing_key is not None:
        try:
            key = _key_bytes(signing_key)
        except HostedOpsError as exc:
            errors.append(exc.diagnostic)
    if signature:
        if not isinstance(signature, dict) \
                or signature.get("algorithm") != "hmac-sha256" \
                or not isinstance(signature.get("value"), str):
            errors.append(_diag(
                "HOPS011", "manifest signature is malformed",
                ["tampering cannot be ruled out"],
                "Treat the backup as tampered; use an earlier "
                "verified backup."))
        elif key is not None:
            expected = _sign_manifest(manifest, key)
            if hmac.compare_digest(expected, signature["value"]):
                report["signature_verified"] = True
            else:
                errors.append(_diag(
                    "HOPS011",
                    "manifest signature does not match the "
                    "provided key",
                    ["the manifest was altered after signing, or "
                     "the wrong key was provided"],
                    "Check the key first; if it is right, treat "
                    "the backup as tampered and use an earlier "
                    "verified backup."))
        elif require_signature:
            errors.append(_diag(
                "HOPS011",
                "backup is signed but no key was provided and "
                "require_signature=True",
                ["the signature cannot be checked"],
                "Provide the backup signing key (environment "
                "variable, never a file in the backup)."))
        else:
            warnings.append(
                "backup is signed but no key was provided; "
                "checksums were verified, the signature was not")
    elif require_signature or key is not None:
        errors.append(_diag(
            "HOPS011",
            "backup is unsigned but a signature was required"
            + (" (a key was provided)" if key is not None else ""),
            ["anyone could have assembled this backup"],
            "Restore only from a signed backup, or explicitly "
            "accept an unsigned one by dropping the key / "
            "require_signature."))

    # File inventory vs manifest.
    entries = manifest.get("files")
    if not isinstance(entries, list) or not entries:
        errors.append(_diag(
            "HOPS012", "manifest lists no files",
            ["the backup cannot be verified"],
            "Treat the backup as corrupt; use an earlier verified "
            "backup."))
        return report
    listed = {}
    for entry in entries:
        if not isinstance(entry, dict) \
                or not _safe_rel(entry.get("path")):
            errors.append(_diag(
                "HOPS012",
                f"manifest file entry is unsafe or malformed: "
                f"{entry!r}",
                ["a manifest must never point outside the backup"],
                "Treat the backup as tampered; use an earlier "
                "verified backup."))
            continue
        if entry["path"] in listed:
            errors.append(_diag(
                "HOPS012",
                f"manifest lists {entry['path']} twice",
                ["the backup inventory is ambiguous"],
                "Treat the backup as tampered; use an earlier "
                "verified backup."))
        listed[entry["path"]] = entry
    on_disk = set()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in filenames:
            rel = (Path(dirpath) / name).relative_to(root).as_posix()
            if rel != _MANIFEST:
                on_disk.add(rel)
    for rel in sorted(on_disk - set(listed)):
        errors.append(_diag(
            "HOPS012", f"unexpected file in backup: {rel}",
            ["files the manifest does not vouch for must not be "
             "restored"],
            "Remove the stray file only if you can explain it; "
            "otherwise treat the backup as tampered.", path=rel))
    for rel, entry in sorted(listed.items()):
        full = root / rel
        if full.is_symlink() or not full.is_file():
            errors.append(_diag(
                "HOPS012", f"backed-up file is missing: {rel}",
                ["the restore would be incomplete"],
                "Use a complete backup; do not patch one by hand.",
                path=rel))
            continue
        size = full.stat().st_size
        if size != entry.get("bytes"):
            errors.append(_diag(
                "HOPS013",
                f"{rel} is {size} bytes, manifest says "
                f"{entry.get('bytes')}",
                ["the file changed after backup"],
                "Treat the backup as corrupt/tampered; use an "
                "earlier verified backup.", path=rel))
            continue
        if _sha256_file(full) != entry.get("sha256"):
            errors.append(_diag(
                "HOPS013", f"{rel} checksum mismatch",
                ["the file changed after backup"],
                "Treat the backup as corrupt/tampered; use an "
                "earlier verified backup.", path=rel))
            continue
        report["files_checked"] += 1

    # Snapshot integrity + counts (only if the file itself checked out).
    for rel, facts_key in (("runtime.db", "database"),
                           ("identity.db", "identity_database")):
        expected = manifest.get(facts_key)
        if expected is None:
            if rel in listed:
                errors.append(_diag(
                    "HOPS012",
                    f"manifest has {rel} but no {facts_key} facts",
                    ["the snapshot cannot be cross-checked"],
                    "Treat the backup as tampered; use an earlier "
                    "verified backup.", path=rel))
            continue
        if rel not in listed or not (root / rel).is_file():
            continue  # already reported above
        try:
            facts = _sqlite_facts(root / rel)
        except sqlite3.Error as exc:
            errors.append(_diag(
                "HOPS014", f"{rel} is not an openable SQLite "
                           f"database: {exc}",
                ["restoring it would hand the runtime a corrupt "
                 "database"],
                "Use an earlier verified backup.", path=rel))
            continue
        if facts["integrity"] != "ok":
            errors.append(_diag(
                "HOPS014",
                f"{rel} failed SQLite integrity_check: "
                f"{facts['integrity']}",
                ["restoring it would hand the runtime a corrupt "
                 "database"],
                "Use an earlier verified backup.", path=rel))
        if facts["tables"] != expected.get("tables"):
            errors.append(_diag(
                "HOPS014",
                f"{rel} table row counts differ from the manifest",
                ["the snapshot changed after backup, or the "
                 "manifest was edited"],
                "Treat the backup as tampered; use an earlier "
                "verified backup.", path=rel,
                expected=expected.get("tables"),
                actual=facts["tables"]))
    report["ok"] = not errors
    return report


# ---------------------------------------------------------------- restore

def restore_hosted(backup_dir, dest_dir, signing_key=None,
                   require_signature=False, overwrite=False):
    """Restore a verified backup into ``dest_dir``; report dict.

    Refuses (structured, nothing written) a backup that fails
    verification and a non-empty destination without
    ``overwrite=True``. With ``overwrite=True`` the old destination
    is moved to ``<dest>.pre-restore`` first. The restored tree is
    re-verified before success: checksums, SQLite integrity, table
    counts, and registry modules through the registry gate
    (unverified modules are reported as warnings, because a backup
    faithfully restoring a registry that already contained a broken
    module is not itself corrupt -- but you are told).
    """
    verification = verify_backup(
        backup_dir, signing_key=signing_key,
        require_signature=require_signature)
    if not verification["ok"]:
        first = verification["errors"][0]
        _raise(first["code"],
               "restore refused, backup failed verification: "
               + first["message"],
               first["impact"] + ["nothing was restored"],
               first["repair"],
               errors=verification["errors"])
    root = Path(backup_dir)
    manifest = json.loads(
        (root / _MANIFEST).read_text(encoding="utf-8"))

    dest = Path(dest_dir)
    moved_aside = None
    if dest.exists() and any(dest.iterdir()):
        if not overwrite:
            _raise("HOPS020",
                   f"restore destination is not empty: {dest_dir}",
                   ["restoring over live data could destroy the "
                    "only copy of newer records"],
                   "Restore into a fresh directory and swap it in "
                   "deliberately, or pass overwrite=True (the old "
                   "destination is moved to <dest>.pre-restore, "
                   "not deleted).")
        aside = Path(str(dest) + ".pre-restore")
        if aside.exists():
            _raise("HOPS020",
                   f"cannot move destination aside: {aside} exists",
                   ["nothing was overwritten"],
                   "Move or delete the .pre-restore directory "
                   "yourself, then retry.")
        os.replace(dest, aside)
        moved_aside = str(aside)
    dest.parent.mkdir(parents=True, exist_ok=True)

    staging = Path(tempfile.mkdtemp(prefix=".whole-restore-",
                                    dir=str(dest.parent)))
    try:
        for entry in manifest["files"]:
            target = staging / entry["path"]
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(root / entry["path"], target)
        shutil.copyfile(root / _MANIFEST, staging / _MANIFEST)
        if dest.exists():
            dest.rmdir()  # only reachable when empty
        os.replace(staging, dest)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise

    # Post-restore integrity: the restored tree must verify as a
    # backup in its own right, and its registry must face the gate.
    post = verify_backup(dest, signing_key=signing_key,
                         require_signature=require_signature)
    warnings = list(verification["warnings"]) + list(post["warnings"])
    registry_report = None
    if (dest / "registry").is_dir():
        from .registry import list_modules
        modules = list_modules(str(dest / "registry"),
                               include_unverified=True)
        registry_report = {
            "modules": [{"name": m["name"], "version": m["version"],
                         "verified": m["verified"]}
                        for m in modules],
            "verified": sum(1 for m in modules if m["verified"]),
            "unverified": sum(1 for m in modules
                              if not m["verified"]),
        }
        if registry_report["unverified"]:
            warnings.append(
                f"{registry_report['unverified']} restored registry "
                "module(s) fail the registry verification gate; "
                "they were already broken in the backup -- do not "
                "serve them until repaired")
    if not post["ok"]:
        first = post["errors"][0]
        _raise("HOPS021",
               "restored tree failed post-restore verification: "
               + first["message"],
               ["the restored directory is left in place for "
                "inspection but must not be served"],
               "Do not point the server at it. Re-restore from "
               "the backup into another fresh directory; if it "
               "fails again the backup or disk is faulty.",
               errors=post["errors"], dest_dir=str(dest))
    return {
        "ok": True, "dest_dir": str(dest),
        "db_path": str(dest / "runtime.db"),
        "registry_dir": (str(dest / "registry")
                         if (dest / "registry").is_dir() else None),
        "identity_db_path": (str(dest / "identity.db")
                             if (dest / "identity.db").is_file()
                             else None),
        "backup_created_at": manifest.get("created_at"),
        "backup_whole_version": manifest.get("whole_version"),
        "signed": verification["signed"],
        "signature_verified": verification["signature_verified"],
        "files_restored": len(manifest["files"]),
        "database_tables": manifest["database"]["tables"],
        "registry": registry_report,
        "moved_aside": moved_aside,
        "warnings": warnings,
    }


# -------------------------------------------------------------- dashboard

def _rate(errors, total):
    return round(errors / total, 6) if total else 0.0


def dashboard_payload(runtime=None, *, audit=None, telemetry=None,
                      budget_diagnostics=None, sync_node=None,
                      peer_vectors=None, product=None, now=None):
    """Observability payload from audit + telemetry (+ sync state).

    Pass a live ``runtime`` (audit/telemetry/budgets are read from
    it) or plain ``audit``/``telemetry`` data (e.g. captured from
    ``GET /api/audit`` + ``GET /api/telemetry``). Request counts are
    audit entries: every ``execute`` appends exactly one, refusals
    included, so error rates are honest. Entries whose operation
    starts with ``__`` (federation/notification bookkeeping) are
    counted separately as system entries, not requests.

    ``peer_vectors`` maps a peer name to the vector that peer last
    reported (``GET /sync/vector``); lag is events each side is
    missing relative to the other. Without a ``sync_node`` the sync
    section says so instead of inventing numbers.
    """
    if runtime is not None:
        if audit is None:
            audit = runtime.audit_log()
        if telemetry is None:
            telemetry = runtime.telemetry()
        if budget_diagnostics is None:
            budget_diagnostics = runtime.budget_diagnostics()
        if product is None:
            product = getattr(runtime, "_product", None)
    audit = list(audit or [])
    telemetry = dict(telemetry or {})
    budget_diagnostics = list(budget_diagnostics or [])

    requests = [e for e in audit
                if not str(e.get("operation") or "").startswith("__")]
    system_entries = len(audit) - len(requests)
    total = len(requests)
    ok_count = sum(1 for e in requests
                   if (e.get("result") or {}).get("ok"))
    error_count = total - ok_count

    by_operation = {}
    by_error_code = Counter()
    by_http_status = Counter()
    by_actor = Counter()
    refusal_groups = {
        "money_rule": [], "consent": [], "permission": [],
        "invariant": []}
    for entry in requests:
        op = str(entry.get("operation") or "(unknown)")
        result = entry.get("result") or {}
        slot = by_operation.setdefault(
            op, {"total": 0, "ok": 0, "errors": 0})
        slot["total"] += 1
        if entry.get("actor"):
            by_actor[str(entry["actor"])] += 1
        if result.get("ok"):
            slot["ok"] += 1
            continue
        slot["errors"] += 1
        error = result.get("error") or {}
        code = str(error.get("code") or "(no code)")
        by_error_code[code] += 1
        status = result.get("http_status")
        if status is not None:
            by_http_status[str(status)] += 1
        invariant_code = str((error.get("invariant") or {})
                             .get("code") or "")
        if code in _MONEY_CODES or invariant_code in _MONEY_CODES:
            refusal_groups["money_rule"].append((op, code))
        if code in _CONSENT_CODES:
            refusal_groups["consent"].append((op, code))
        if code in _PERMISSION_CODES:
            refusal_groups["permission"].append((op, code))
        if code in _INVARIANT_CODES:
            refusal_groups["invariant"].append((op, code))
    for slot in by_operation.values():
        slot["error_rate"] = _rate(slot["errors"], slot["total"])

    def refusal_summary(pairs):
        return {
            "count": len(pairs),
            "by_code": dict(sorted(Counter(c for _o, c in pairs)
                                   .items())),
            "by_operation": dict(sorted(Counter(o for o, _c in pairs)
                                        .items())),
        }

    budgets = []
    for budget in telemetry.get("budgets") or []:
        budgets.append({k: budget.get(k) for k in (
            "name", "metric", "limit", "observed", "remaining",
            "blown", "enforced", "unsupported")})
    blown = [b["name"] for b in budgets if b.get("blown")]
    near = [d for d in budget_diagnostics
            if d.get("severity") == "warning"]
    if blown:
        budget_status = "blown"
    elif near:
        budget_status = "warning"
    elif budgets and all(b.get("unsupported") or not b.get("enforced")
                         for b in budgets):
        budget_status = "unenforced"
    elif budgets:
        budget_status = "ok"
    else:
        budget_status = "none_declared"

    if sync_node is not None:
        vector = dict(sync_node.vector())
        peers = []
        for name in sorted(peer_vectors or {}):
            peer_vector = dict(peer_vectors[name] or {})
            peer_missing = sync_node.pending_for(peer_vector)
            local_missing = sum(
                max(0, int(seq) - int(vector.get(origin, 0)))
                for origin, seq in peer_vector.items())
            peers.append({
                "peer": name, "vector": peer_vector,
                "events_peer_missing": peer_missing,
                "events_local_missing": local_missing,
                "lag_events": peer_missing + local_missing})
        sync = {
            "available": True,
            "node_id": getattr(sync_node, "node_id", None),
            "vector": vector,
            "state_hash": sync_node.state_hash(),
            "local_events": sync_node.pending_for({}),
            "peers": peers,
            "max_lag_events": max((p["lag_events"] for p in peers),
                                  default=0),
        }
    else:
        sync = {"available": False,
                "reason": "no sync node supplied; a bare runtime "
                          "has no vector or state hash",
                "peers": [], "max_lag_events": None}

    reasons = []
    if blown:
        reasons.append("declared budget blown: " + ", ".join(
            str(b) for b in blown))
    if total >= 20 and _rate(error_count, total) > 0.25:
        reasons.append(
            f"error rate {_rate(error_count, total):.0%} over "
            f"{total} audited requests")
    if sync.get("max_lag_events"):
        reasons.append(
            f"sync lag up to {sync['max_lag_events']} event(s) "
            "against a named peer")
    seqs = [e["seq"] for e in audit if isinstance(e.get("seq"), int)]
    stamps = [e["ts"] for e in audit if e.get("ts")]
    return {
        "schema": DASHBOARD_SCHEMA,
        "generated_at": _now_iso(now),
        "whole_version": __version__,
        "product": product,
        "health": {"status": "degraded" if reasons else "ok",
                   "reasons": reasons},
        "requests": {
            "source": "runtime audit log (one entry per execute, "
                      "refusals included)",
            "total": total, "ok": ok_count, "errors": error_count,
            "error_rate": _rate(error_count, total),
            "by_operation": dict(sorted(by_operation.items())),
            "by_error_code": dict(sorted(by_error_code.items())),
            "by_http_status": dict(sorted(by_http_status.items())),
            "by_actor": dict(sorted(by_actor.items())),
        },
        "refusals": {name: refusal_summary(pairs)
                     for name, pairs in refusal_groups.items()},
        "telemetry": {
            "source": "runtime budget tracker (in-memory; resets "
                      "on restart, so a dashboard generated by a "
                      "fresh process reports zero counters -- the "
                      "audit-derived requests section is durable)",
            "operations": telemetry.get("operations"),
            "per_operation": telemetry.get("per_operation") or {},
            "latency_ms": telemetry.get("latency_ms"),
            "elapsed_s": telemetry.get("elapsed_s"),
        },
        "budgets": {"status": budget_status, "budgets": budgets,
                    "diagnostics": budget_diagnostics},
        "sync": sync,
        "audit": {
            "entries": len(audit),
            "system_entries": system_entries,
            "first_seq": min(seqs) if seqs else None,
            "last_seq": max(seqs) if seqs else None,
            "first_ts": min(stamps) if stamps else None,
            "last_ts": max(stamps) if stamps else None,
        },
    }


def render_dashboard_html(payload):
    """Static HTML for a dashboard payload: inline CSS, no scripts,
    no external assets, everything escaped. Safe to serve as a file
    behind the deployer's own auth; it contains counts, never record
    contents or secrets."""
    esc = lambda v: html.escape("" if v is None else str(v))
    req = payload.get("requests") or {}
    refusals = payload.get("refusals") or {}
    budgets = payload.get("budgets") or {}
    sync = payload.get("sync") or {}
    health = payload.get("health") or {}

    def table(headers, rows):
        head = "".join(f"<th>{esc(h)}</th>" for h in headers)
        body = "".join(
            "<tr>" + "".join(f"<td>{esc(c)}</td>" for c in row)
            + "</tr>" for row in rows) or \
            f'<tr><td colspan="{len(headers)}">none</td></tr>'
        return (f"<table><thead><tr>{head}</tr></thead>"
                f"<tbody>{body}</tbody></table>")

    op_rows = [(op, s["total"], s["ok"], s["errors"],
                f"{s['error_rate']:.1%}")
               for op, s in (req.get("by_operation") or {}).items()]
    refusal_rows = [(name, (refusals.get(name) or {}).get("count", 0),
                     ", ".join(f"{c}: {n}" for c, n in
                               ((refusals.get(name) or {})
                                .get("by_code") or {}).items()))
                    for name in ("money_rule", "consent",
                                 "permission", "invariant")]
    budget_rows = [(b.get("name"), b.get("metric"), b.get("limit"),
                    b.get("observed"), b.get("remaining"),
                    "BLOWN" if b.get("blown") else
                    "unenforced" if b.get("unsupported") else "ok")
                   for b in budgets.get("budgets") or []]
    if sync.get("available"):
        peer_rows = [(p["peer"], p["events_peer_missing"],
                      p["events_local_missing"], p["lag_events"])
                     for p in sync.get("peers") or []]
        sync_html = (
            f"<p>Node {esc(sync.get('node_id'))} · local events "
            f"{esc(sync.get('local_events'))} · state "
            f"<code>{esc(str(sync.get('state_hash'))[:16])}…</code></p>"
            + table(["peer", "peer missing", "local missing", "lag"],
                    peer_rows))
    else:
        sync_html = f"<p>Sync unavailable: {esc(sync.get('reason'))}</p>"
    reasons = "".join(f"<li>{esc(r)}</li>"
                      for r in health.get("reasons") or [])
    latency = (payload.get("telemetry") or {}).get("latency_ms") or {}
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Whole hosted dashboard — {esc(payload.get('product') or 'runtime')}</title>
<style>
body{{font-family:system-ui,sans-serif;margin:2rem auto;max-width:56rem;
padding:0 1rem;color:#1a1a1a;background:#fff}}
table{{border-collapse:collapse;margin:.5rem 0 1.5rem;width:100%}}
th,td{{border:1px solid #ccc;padding:.35rem .6rem;text-align:left}}
th{{background:#f3f3f3}} .degraded{{color:#b00020}} .ok{{color:#146c2e}}
code{{font-family:ui-monospace,monospace}}
</style></head><body>
<h1>Whole hosted dashboard</h1>
<p>Product {esc(payload.get('product'))} · Whole
{esc(payload.get('whole_version'))} · generated
{esc(payload.get('generated_at'))}</p>
<p>Health: <strong class="{esc(health.get('status'))}">
{esc(health.get('status'))}</strong></p>
<ul>{reasons}</ul>
<h2>Requests (audit log)</h2>
<p>{esc(req.get('total'))} total · {esc(req.get('ok'))} ok ·
{esc(req.get('errors'))} errors · error rate
{esc(f"{req.get('error_rate', 0):.1%}")} · latency p95
{esc(latency.get('p95'))} ms</p>
{table(["operation", "total", "ok", "errors", "error rate"], op_rows)}
<h2>Refusals</h2>
{table(["kind", "count", "by code"], refusal_rows)}
<h2>Budgets — {esc(budgets.get('status'))}</h2>
{table(["budget", "metric", "limit", "observed", "remaining", "state"],
       budget_rows)}
<h2>Sync</h2>
{sync_html}
<p><small>Counts only: no record contents, no secrets. Source:
{esc(req.get('source'))}.</small></p>
</body></html>
"""


# -------------------------------------------------------------- preflight

def deployment_preflight(db_path=None, registry_dir=None,
                         host="127.0.0.1", env=None,
                         include_doctor=False):
    """Executable deployment checklist (docs/HOSTED.md); never raises.

    Checks secret presence/length (never values), database and
    registry path posture, bind host vs token, and disk headroom.
    ``ok`` means no failing check; warnings are the honest gates
    (plain HTTP behind your proxy, unsigned sync, and so on).
    """
    env = dict(os.environ if env is None else env)
    checks = []

    def add(check, status, detail, fix=""):
        checks.append({"check": check, "status": status,
                       "detail": detail, "fix": fix})

    import platform
    version = platform.python_version_tuple()
    if tuple(int(v) for v in version[:2]) >= (3, 10):
        add("python_version", "ok",
            f"Python {platform.python_version()} (>= 3.10)")
    else:
        add("python_version", "fail",
            f"Python {platform.python_version()} is below 3.10",
            "Run Whole on Python 3.10 or newer.")

    loopback = host in ("127.0.0.1", "localhost", "::1")
    token = env.get("WHOLE_HOSTED_TOKEN") or ""
    if token and len(token) >= _MIN_KEY_BYTES:
        add("hosted_token", "ok",
            "WHOLE_HOSTED_TOKEN is set (>= 16 chars; value not shown)")
    elif token:
        add("hosted_token", "fail",
            "WHOLE_HOSTED_TOKEN is set but shorter than 16 chars",
            "Mint a long random token and inject it via the "
            "environment or your secret manager.")
    elif loopback:
        add("hosted_token", "warn",
            "WHOLE_HOSTED_TOKEN is not set; the hosted server is "
            "open to anyone who can reach it (loopback bind only)",
            "Set WHOLE_HOSTED_TOKEN before exposing the server "
            "beyond this machine; publishing is disabled without it.")
    else:
        add("hosted_token", "fail",
            f"WHOLE_HOSTED_TOKEN is not set but host {host} is not "
            "loopback",
            "Set WHOLE_HOSTED_TOKEN, or bind loopback and let the "
            "reverse proxy be the only way in.")

    for var, label, missing_fix in (
            ("WHOLE_SYNC_KEY", "sync signing key",
             "Set WHOLE_SYNC_KEY (hex or raw, >= 16 bytes) so sync "
             "events are HMAC-signed and forged imports refused."),
            ("WHOLE_IDENTITY_ADMIN_TOKEN", "identity admin token",
             "Set WHOLE_IDENTITY_ADMIN_TOKEN if identity "
             "administration over HTTP is needed; without it those "
             "endpoints stay disabled (the safer default)."),
            ("WHOLE_BACKUP_KEY", "backup signing key",
             "Set WHOLE_BACKUP_KEY so backup manifests are signed "
             "and tampering is detectable.")):
        raw = env.get(var) or ""
        if not raw:
            add(var.lower(), "warn", f"{var} is not set ({label})",
                missing_fix)
            continue
        try:
            key = _key_bytes(raw)
            add(var.lower(), "ok",
                f"{var} is set ({len(key)} bytes; value not shown)")
        except HostedOpsError:
            add(var.lower(), "fail",
                f"{var} decodes to fewer than {_MIN_KEY_BYTES} bytes",
                "Generate a 32-byte key (whole.security."
                "generate_key) and inject it via the environment.")

    add("tls", "warn",
        "the hosted/runtime servers are plain HTTP; TLS is not "
        "provided by Whole",
        "Terminate TLS at a reverse proxy you operate and bind "
        "Whole to loopback behind it (docs/HOSTED.md).")

    if db_path:
        db = Path(db_path)
        if db.is_dir():
            add("database", "fail", f"db path is a directory: {db}",
                "Point --db at a file inside that directory.")
        elif not db.parent.exists():
            add("database", "fail",
                f"db parent directory does not exist: {db.parent}",
                "Create the data directory (owned by the service "
                "user) before starting.")
        elif db.is_file() and db.stat().st_size > 0:
            with open(db, "rb") as handle:
                header = handle.read(len(_SQLITE_HEADER))
            if header != _SQLITE_HEADER:
                add("database", "fail",
                    f"db file is not SQLite: {db}",
                    "Restore from a verified backup; do not let "
                    "the server start over a corrupt file.")
            else:
                mode = db.stat().st_mode & 0o777
                if mode & 0o004:
                    add("database", "warn",
                        f"database {db} is world-readable "
                        f"(mode {mode:o})",
                        "chmod 600 the database and its directory; "
                        "it holds records and token hashes.")
                else:
                    add("database", "ok",
                        f"database {db} exists and is SQLite")
        else:
            add("database", "warn",
                f"database {db} does not exist yet; first start "
                "creates it",
                "Expected on first deploy only; on an upgrade this "
                "means the path is wrong and history would restart.")
        anchor = db.parent if db.parent.exists() else Path(".")
        try:
            free = shutil.disk_usage(anchor).free
            if free < 10 * 1024 * 1024:
                add("disk_space", "fail",
                    f"only {free // (1024 * 1024)} MiB free near "
                    f"{anchor}",
                    "Free space before starting; SQLite writes and "
                    "backups need headroom.")
            elif free < 100 * 1024 * 1024:
                add("disk_space", "warn",
                    f"{free // (1024 * 1024)} MiB free near {anchor}",
                    "Plan capacity: database + one backup + logs.")
            else:
                add("disk_space", "ok",
                    f"{free // (1024 * 1024)} MiB free near {anchor}")
        except OSError as exc:
            add("disk_space", "warn", f"cannot stat disk: {exc}")

    if registry_dir:
        reg = Path(registry_dir)
        if not reg.is_dir():
            add("registry", "fail",
                f"registry directory does not exist: {reg}",
                "Create it (service-user owned) or drop --registry "
                "for a sync-only server.")
        elif not os.access(reg, os.W_OK):
            add("registry", "warn",
                f"registry {reg} is not writable by this user; "
                "publishing will fail",
                "Give the service user write access, or accept a "
                "read-only registry deliberately.")
        else:
            add("registry", "ok",
                f"registry {reg} exists with "
                f"{len(_registry_module_index(reg))} module(s)")

    if include_doctor:
        from .doctor import diagnose
        report = diagnose()
        add("doctor", "ok" if report["ok"] else "fail",
            f"whole doctor: {report['status']} "
            f"({report['summary']['ok']} ok, "
            f"{report['summary']['warn']} warn, "
            f"{report['summary']['fail']} fail)",
            "" if report["ok"] else
            "Run `whole doctor` and fix each failing check.")

    summary = {status: sum(1 for c in checks if c["status"] == status)
               for status in ("ok", "warn", "fail")}
    return {"ok": summary["fail"] == 0,
            "status": ("fail" if summary["fail"] else
                       "warn" if summary["warn"] else "ok"),
            "summary": summary, "checks": checks}


# -------------------------------------------------------------------- CLI

def _env_key(env_var):
    raw = os.environ.get(env_var)
    return _key_bytes(raw) if raw else None


def main(argv=None):
    """Module CLI; the coordinator may wire these as whole commands."""
    parser = argparse.ArgumentParser(
        prog="whole.hosted_ops",
        description="Hosted backup/restore/dashboard/preflight "
                    "(docs/HOSTED.md).")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("backup", help="snapshot db + registry")
    p.add_argument("--db", required=True)
    p.add_argument("--registry", default=None)
    p.add_argument("--identity-db", default=None)
    p.add_argument("--out", required=True)
    p.add_argument("--label", default=None)
    p.add_argument("--overwrite", action="store_true")
    p.add_argument("--key-env", default="WHOLE_BACKUP_KEY")

    p = sub.add_parser("verify", help="verify a backup directory")
    p.add_argument("backup_dir")
    p.add_argument("--require-signature", action="store_true")
    p.add_argument("--key-env", default="WHOLE_BACKUP_KEY")

    p = sub.add_parser("restore", help="restore a verified backup")
    p.add_argument("backup_dir")
    p.add_argument("--dest", required=True)
    p.add_argument("--overwrite", action="store_true")
    p.add_argument("--require-signature", action="store_true")
    p.add_argument("--key-env", default="WHOLE_BACKUP_KEY")

    p = sub.add_parser("dashboard",
                       help="dashboard JSON/HTML from a runtime db")
    p.add_argument("file", help=".whole product file")
    p.add_argument("--db", required=True)
    p.add_argument("--html", default=None,
                   help="also write static HTML here")
    p.add_argument("--peer-vector", action="append", default=[],
                   metavar="NAME=JSON",
                   help="peer name and its /sync/vector JSON")

    p = sub.add_parser("preflight", help="deployment checklist")
    p.add_argument("--db", default=None)
    p.add_argument("--registry", default=None)
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--doctor", action="store_true")

    args = parser.parse_args(argv)
    try:
        if args.command == "backup":
            report = backup_hosted(
                args.db, args.out, registry_dir=args.registry,
                identity_db_path=args.identity_db,
                signing_key=_env_key(args.key_env),
                label=args.label, overwrite=args.overwrite)
        elif args.command == "verify":
            report = verify_backup(
                args.backup_dir, signing_key=_env_key(args.key_env),
                require_signature=args.require_signature)
        elif args.command == "restore":
            report = restore_hosted(
                args.backup_dir, args.dest,
                signing_key=_env_key(args.key_env),
                require_signature=args.require_signature,
                overwrite=args.overwrite)
        elif args.command == "dashboard":
            from .parser import parse
            from .runtime import WholeRuntime
            from .sync import SyncNode
            with open(args.file, encoding="utf-8") as handle:
                graph = parse(handle.read())
            # Snapshot first: generating a dashboard must never
            # write to (or lock against) the live database.
            _probe_sqlite_file(args.db, "runtime database")
            with tempfile.TemporaryDirectory() as tmp:
                snapshot = os.path.join(tmp, "dashboard.db")
                _snapshot_sqlite(args.db, snapshot)
                runtime = WholeRuntime(graph, db_path=snapshot)
                try:
                    node = SyncNode(runtime)
                    peers = {}
                    for item in args.peer_vector:
                        name, _, raw = item.partition("=")
                        peers[name] = json.loads(raw)
                    report = dashboard_payload(
                        runtime, sync_node=node, peer_vectors=peers)
                finally:
                    runtime.close()
            if args.html:
                Path(args.html).write_text(
                    render_dashboard_html(report), encoding="utf-8")
        else:  # preflight
            report = deployment_preflight(
                db_path=args.db, registry_dir=args.registry,
                host=args.host, include_doctor=args.doctor)
    except HostedOpsError as exc:
        print(json.dumps({"ok": False, "diagnostic": exc.diagnostic},
                         indent=2))
        return 1
    print(json.dumps(report, indent=2, default=str))
    return 0 if report.get("ok", True) else 1


if __name__ == "__main__":
    sys.exit(main())
