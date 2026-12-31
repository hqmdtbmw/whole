"""SBOM attestation chain for Whole release bundles (rc4, Lane 4).

Dependency-free (stdlib only), local only: nothing here publishes,
uploads, or contacts a network. This module binds a release bundle
built by :mod:`whole.release` to a signed in-toto/SLSA-*shaped*
attestation so a consumer can verify, in one call, the whole chain::

    bundle bytes -> member digests (subjects)
                 -> SBOM.spdx.json (cross-checked against members
                    and RELEASE-MANIFEST.json)
                 -> attestation statement (builder, materials incl.
                    every ``.whole`` graph hash, nonce, expiry)
                 -> signature (Ed25519 via whole.node_identity, or
                    HMAC-SHA256 via whole.security)

"Shaped" is deliberate, not marketing: the statement uses the
in-toto Statement v1 envelope fields (``_type``, ``subject``,
``predicateType``) and the SLSA provenance v1 predicate layout
(``buildDefinition`` / ``runDetails.builder.id`` /
``resolvedDependencies``), plus a signed ``predicate.whole``
extension carrying the fields SLSA has no slot for (bundle digest,
SBOM digest, issued/expiry, replay nonce). It is **not** a DSSE
envelope (the statement is plain JSON, not base64 payload bytes)
and has not been validated against an external in-toto/SLSA
verifier. See ``docs/ATTESTATION.md`` for the honest gap list.

Crypto is reused, never reinvented:

- Ed25519 signing/verification and key fingerprints come from
  :class:`whole.node_identity.NodeIdentity` (pure Python, not
  constant-time -- see that module's limits). The verifier must
  pin the builder's public key out-of-band; a key embedded in the
  envelope is informational and is never trusted on its own.
- HMAC-SHA256 signing/verification is
  :func:`whole.security.sign_manifest` /
  :func:`whole.security.verify_manifest`, the same machinery the
  registry uses. HMAC is symmetric: anyone who can verify can
  forge, so it is a shared-secret integrity gate, not maintainer
  identity (docs/REGISTRY-THREAT-MODEL.md, threat 3).

Threat-model gaps closed locally in this module (rc4):

1. **Expiry / replay** (registry threat 4: "signatures do not
   expire, so an old signed version verifies forever"). Statements
   carry ``issued_at`` / ``expires_at`` and a random replay
   ``nonce`` (also the SLSA ``invocationId``). Verification
   enforces expiry and not-before (with a clock-skew allowance),
   rejects a nonce the caller has already seen, can require an
   expected nonce, and can refuse non-expiring attestations
   (``require_expiry=True``) for freshness-sensitive uses.
   Archival release verification may still accept no-expiry
   statements deliberately -- that choice is explicit, not silent.
2. **Count/size caps** (registry threat 6, DoS/abuse). Subject,
   material, member, name-length, total-uncompressed and
   attestation-byte caps are enforced on build *and* on verify,
   before signature work where possible, so a hostile attestation
   or bundle cannot make the verifier hash unbounded input.
3. **Canonical-JSON digest stability** (parser differentials).
   Signing/digest bytes come from a strict canonical form: sorted
   keys, fixed separators, UTF-8, and refusal of values whose JSON
   spelling is ambiguous (floats incl. NaN/Infinity, non-string
   keys, tuples/bytes/sets, lone surrogates, over-deep nesting).
   Parsing an attestation file rejects duplicate object keys and
   non-finite numbers instead of silently keeping the last value.
   For every value this module emits, the strict form is byte-equal
   to ``whole.node_identity.canonical_bytes`` /
   ``whole.security`` canonicalisation (tested), so the reused
   HMAC machinery signs exactly the bytes documented here.

Structured errors: every refusal is a diagnostic dict
``{code, severity, node, line, message, impact, repair}`` (checker
shape), returned in a report's ``errors`` list; verification
functions return ``ok: False`` rather than raising on hostile or
tampered input. Codes: A001 malformed, A002 signature missing,
A003 signature invalid, A004 untrusted/wrong key, A005 expired,
A006 not yet valid, A007 replayed nonce, A008 nonce mismatch,
A009 missing subject, A010 unexpected subject, A011 subject digest
mismatch, A012 bundle invalid, A013 SBOM mismatch, A014 material
missing/mismatch, A015 cap exceeded, A016 version pin/floor
refused, A017 non-canonical value, A018 trust-anchor/signing-key
configuration error. :class:`AttestationError` carries the same
diagnostic for build-time programmer errors.

CLI wiring (coordinator to add in whole/cli.py; each prints the
returned dict as JSON, exit 0 iff ``ok``)::

    whole attest <tarball> --out <attestation.json>
        [--builder-id ID] [--ttl-seconds N]
        (--identity-key-file PATH | --hmac-key-env VAR)
                                        -> attest_bundle(...)
    whole attest-verify <tarball> <attestation.json>
        (--public-key HEX_OR_B64URL | --hmac-key-env VAR)
        [--expected-version V] [--min-version V]
        [--expected-bundle-sha256 HEX] [--require-expiry]
        [--seen-nonce NONCE ...]        -> verify_chain(...)
    whole attest-demo [--work-dir DIR]  -> signed_release_demo(...)

Until wired: ``python3 -m whole.attestation attest|verify|demo``.
Keys come from a 0600 node-identity key file
(``whole.node_identity.NodeIdentity.load``) or an environment
variable / 0600 file via ``whole.security.load_key`` -- never from
the repo, never logged.
"""
import argparse
import hashlib
import hmac
import json
import re
import secrets
import sys
import tarfile
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .node_identity import NodeIdentity, canonical_bytes, fingerprint
from .release import verify_bundle
from .security import load_key, sign_manifest, verify_manifest
from .webauthn import b64url_decode, b64url_encode

__all__ = [
    "AttestationError", "ATTESTATION_FORMAT", "STATEMENT_TYPE",
    "PREDICATE_TYPE", "BUILD_TYPE", "DEFAULT_BUILDER_ID",
    "MAX_SUBJECTS", "MAX_MATERIALS", "MAX_MEMBERS", "MAX_NAME_BYTES",
    "MAX_ATTESTATION_BYTES", "MAX_MEMBER_BYTES",
    "MAX_TOTAL_MEMBER_BYTES", "MAX_JSON_DEPTH",
    "canonical_json_bytes", "statement_digest",
    "parse_attestation_json", "load_envelope", "dumps_envelope",
    "read_bundle_members", "build_attestation",
    "build_attestation_from_members", "sign_attestation",
    "verify_attestation", "verify_chain", "attest_bundle",
    "signed_release_demo", "compare_release_versions", "main",
]

ATTESTATION_FORMAT = "whole-attestation/1"
STATEMENT_TYPE = "https://in-toto.io/Statement/v1"
PREDICATE_TYPE = "https://slsa.dev/provenance/v1"
BUILD_TYPE = "https://whole.invalid/build/release-bundle/v1"
DEFAULT_BUILDER_ID = "https://whole.invalid/builder/release/v1"
_PAYLOAD_TYPE = "application/vnd.in-toto+json"
_DOMAIN = ATTESTATION_FORMAT.encode("ascii")

# Caps (gap closure 2). The rc3 bundle has 124 members; these bounds
# leave two orders of magnitude of headroom while keeping verifier
# work finite and predictable.
MAX_SUBJECTS = 10_000
MAX_MATERIALS = 10_000
MAX_MEMBERS = 10_000
MAX_NAME_BYTES = 512
MAX_ATTESTATION_BYTES = 4 * 1024 * 1024
MAX_MEMBER_BYTES = 64 * 1024 * 1024
MAX_TOTAL_MEMBER_BYTES = 256 * 1024 * 1024
MAX_JSON_DEPTH = 64
_MAX_TTL_SECONDS = 10 * 365 * 24 * 3600

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_NONCE_RE = re.compile(r"^[A-Za-z0-9._-]{16,128}$")
_VERSION_RE = re.compile(
    r"^(\d+)\.(\d+)\.(\d+)(?:-rc(\d+))?(?:\+[0-9A-Za-z.-]+)?$")


class AttestationError(Exception):
    """Structured refusal: stable ``code`` + checker-shaped diagnostic."""

    def __init__(self, code, message, impact, repair, **details):
        self.code = code
        self.diagnostic = {
            "code": code, "severity": "error", "node": None,
            "line": None, "message": message,
            "impact": list(impact), "repair": repair, **details,
        }
        super().__init__(f"{code}: {message}")

    def to_dict(self):
        return dict(self.diagnostic)


def _diag(code, message, impact, repair, **details):
    return AttestationError(code, message, impact, repair,
                            **details).to_dict()


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ------------------------------------------------- canonical JSON (gap 3)

def _check_canonical(value, depth=0):
    """Refuse values whose JSON spelling is ambiguous or unstable."""
    if depth > MAX_JSON_DEPTH:
        raise AttestationError(
            "A017", f"JSON nesting deeper than {MAX_JSON_DEPTH}",
            ["deeply nested input is a parser-exhaustion shape"],
            "Flatten the document; attestations are shallow by design.")
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, int):
        return
    if isinstance(value, float):
        raise AttestationError(
            "A017", f"float {value!r} has no stable canonical JSON "
                    "spelling in this format",
            ["two honest verifiers could digest different bytes"],
            "Use integers (epoch seconds, byte counts) or strings.")
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise AttestationError(
                "A017", "string contains lone surrogates and is not "
                        "encodable as UTF-8",
                ["the signed bytes would not round-trip"],
                "Replace surrogate code points with real characters."
            ) from None
        return
    if isinstance(value, list):
        for item in value:
            _check_canonical(item, depth + 1)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise AttestationError(
                    "A017", f"object key {key!r} is not a string",
                    ["JSON object keys are strings; coercion is a "
                     "parser differential"],
                    "Use string keys only.")
            _check_canonical(key, depth + 1)
            _check_canonical(item, depth + 1)
        return
    raise AttestationError(
        "A017", f"value of type {type(value).__name__} is not strict "
                "JSON data",
        ["default=str style coercion would sign bytes no other "
         "verifier reproduces"],
        "Convert to dict/list/str/int/bool/None before signing.")


def canonical_json_bytes(obj) -> bytes:
    """Strict canonical JSON bytes: sorted keys, ``(",", ":")``
    separators, UTF-8, no floats/non-string keys/exotic types.

    Byte-equal to ``whole.node_identity.canonical_bytes`` (and the
    ``whole.security`` HMAC canonicalisation) for every value this
    function accepts -- that equality is what lets the reused
    signing machinery sign exactly these bytes.
    """
    _check_canonical(obj)
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False) \
        .encode("utf-8")


def statement_digest(statement) -> str:
    """SHA-256 hex of the statement's canonical bytes."""
    return _sha256(canonical_json_bytes(statement))


def parse_attestation_json(data):
    """Parse attestation JSON strictly; raise AttestationError.

    Rejects oversize input (A015), duplicate object keys and
    non-finite numbers (A017), and malformed JSON (A001) -- the
    shapes where two parsers would disagree about what was signed.
    """
    if isinstance(data, str):
        raw = data.encode("utf-8")
    elif isinstance(data, (bytes, bytearray)):
        raw = bytes(data)
    else:
        raise AttestationError(
            "A001", "attestation JSON must be str or bytes",
            ["nothing to verify"], "Pass the file contents.")
    if len(raw) > MAX_ATTESTATION_BYTES:
        raise AttestationError(
            "A015", f"attestation is {len(raw)} bytes, cap is "
                    f"{MAX_ATTESTATION_BYTES}",
            ["unbounded input makes verifier work unbounded"],
            "Refuse the file; a real attestation is far smaller.")

    def no_duplicates(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise AttestationError(
                    "A017", f"duplicate object key {key!r}",
                    ["parsers disagree on which value was signed"],
                    "Re-emit the attestation with each key once.")
            obj[key] = value
        return obj

    def no_floats(text):
        raise AttestationError(
            "A017", f"number {text!r} is not an integer; floats have "
                    "no stable canonical spelling here",
            ["two honest verifiers could digest different bytes"],
            "Use integers (epoch seconds, byte counts) or strings.")

    try:
        parsed = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=no_duplicates,
            parse_float=no_floats,
            parse_constant=no_floats)
    except AttestationError:
        raise
    except (ValueError, UnicodeDecodeError) as exc:
        raise AttestationError(
            "A001", f"attestation is not valid UTF-8 JSON: {exc}",
            ["nothing in it can be trusted"],
            "Restore the attestation file as emitted by attest."
        ) from None
    _check_canonical(parsed)
    return parsed


def dumps_envelope(envelope) -> str:
    """Deterministic pretty JSON for an envelope file (sorted keys)."""
    _check_canonical(envelope)
    return json.dumps(envelope, indent=2, sort_keys=True,
                      ensure_ascii=False) + "\n"


def load_envelope(path):
    """Read + strictly parse an attestation envelope file."""
    path = Path(path)
    if not path.is_file():
        raise AttestationError(
            "A001", f"attestation file not found: {path}",
            ["the bundle has no attestation to verify against"],
            "Pass the .attestation.json emitted beside the bundle.")
    return parse_attestation_json(path.read_bytes())


# ------------------------------------------------------------ bundle input

def _member_problem(name):
    if not name or name.startswith("/") or "\\" in name \
            or "\x00" in name:
        return f"unsafe member name: {name!r}"
    if any(p in ("", ".", "..") for p in name.rstrip("/").split("/")):
        return f"path traversal in member name: {name!r}"
    if len(name.encode("utf-8")) > MAX_NAME_BYTES:
        return f"member name over {MAX_NAME_BYTES} bytes: {name!r}"
    return None


def read_bundle_members(path):
    """``(prefix, {relative_path: bytes})`` for a bundle, with caps.

    Never extracts to disk. Raises :class:`AttestationError` (A012
    bundle invalid / A015 cap) on unsafe, duplicate, oversize or
    unreadable members -- checked from tar headers before the bytes
    of an oversize member are read.
    """
    path = Path(path)
    if not path.is_file():
        raise AttestationError(
            "A012", f"bundle not found: {path}",
            ["there is nothing to attest or verify"],
            "Pass the whole-<version>.tar.gz release bundle.")
    contents = {}
    total = 0
    try:
        with tarfile.open(path, "r:*") as tar:
            members = tar.getmembers()
            if len(members) > MAX_MEMBERS:
                raise AttestationError(
                    "A015", f"bundle has {len(members)} members, cap "
                            f"is {MAX_MEMBERS}",
                    ["unbounded member counts make verifier work "
                     "unbounded"],
                    "Refuse the bundle; real releases are far smaller.")
            seen = set()
            for member in members:
                problem = _member_problem(member.name)
                if problem or member.issym() or member.islnk() \
                        or not (member.isfile() or member.isdir()):
                    raise AttestationError(
                        "A012", problem or
                        f"non-regular member refused: {member.name!r}",
                        ["links/devices in a release bundle are a "
                         "substitution shape"],
                        "Rebuild the bundle with whole.release.")
                if member.name in seen:
                    raise AttestationError(
                        "A012", f"duplicate member: {member.name!r}",
                        ["two members with one name make the subject "
                         "set ambiguous"],
                        "Rebuild the bundle with whole.release.")
                seen.add(member.name)
                if not member.isfile():
                    continue
                if member.size > MAX_MEMBER_BYTES:
                    raise AttestationError(
                        "A015", f"member {member.name!r} is "
                                f"{member.size} bytes, cap is "
                                f"{MAX_MEMBER_BYTES}",
                        ["a single member must not exhaust the "
                         "verifier"],
                        "Refuse the bundle or raise the cap "
                        "deliberately in code review.")
                total += member.size
                if total > MAX_TOTAL_MEMBER_BYTES:
                    raise AttestationError(
                        "A015", f"bundle members total over "
                                f"{MAX_TOTAL_MEMBER_BYTES} bytes "
                                "uncompressed",
                        ["decompression bombs must fail before "
                         "hashing, not during"],
                        "Refuse the bundle.")
                extracted = tar.extractfile(member)
                contents[member.name] = \
                    extracted.read() if extracted else b""
    except AttestationError:
        raise
    except Exception as exc:
        raise AttestationError(
            "A012", f"unreadable tarball: {exc}",
            ["member digests cannot be recomputed"],
            "Restore the bundle bytes; a flipped byte in the gzip "
            "stream lands here.") from None
    prefixes = {name.split("/")[0] for name in contents}
    if len(prefixes) != 1:
        raise AttestationError(
            "A012", f"expected one top-level prefix, found "
                    f"{sorted(prefixes)}",
            ["subject names would be ambiguous"],
            "Rebuild the bundle with whole.release.")
    prefix = prefixes.pop()
    rel = {name[len(prefix) + 1:]: data
           for name, data in contents.items() if "/" in name}
    if len(rel) != len(contents):
        raise AttestationError(
            "A012", "bundle has members outside the top-level prefix",
            ["subject names would be ambiguous"],
            "Rebuild the bundle with whole.release.")
    return prefix, dict(sorted(rel.items()))


# ------------------------------------------------------------- validation

def _validate_name(name, what="subject"):
    if not isinstance(name, str) or not name \
            or name.startswith("/") or "\\" in name or "\x00" in name \
            or any(p in ("", ".", "..") for p in name.split("/")) \
            or len(name.encode("utf-8")) > MAX_NAME_BYTES:
        raise AttestationError(
            "A001", f"unsafe {what} name: {name!r}",
            ["names are lookup keys; traversal/ambiguity here "
             "breaks the subject set"],
            "Use bundle-relative POSIX paths, no '..', no leading '/'.")
    return name


def _digest_of(entry, what):
    digest = entry.get("digest") if isinstance(entry, dict) else None
    value = digest.get("sha256") if isinstance(digest, dict) else None
    if not isinstance(value, str) or not _HEX64_RE.match(value):
        raise AttestationError(
            "A001", f"{what} digest must be lowercase sha256 hex, "
                    f"got {value!r}",
            ["an unparseable digest cannot be checked"],
            "Emit digest: {sha256: <64 lowercase hex chars>}.")
    return value


def _iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc) \
        .strftime("%Y-%m-%dT%H:%M:%SZ")


def compare_release_versions(a, b):
    """-1/0/1 for ``MAJOR.MINOR.PATCH[-rcN]`` (release > its rcs).

    ``whole.registry.compare_versions`` covers plain MAJOR.MINOR.
    PATCH module versions; release bundles carry ``-rcN``, so the
    floor check needs this ordering. Raises AttestationError A016
    on anything else rather than guessing an order.
    """
    def key(version):
        match = _VERSION_RE.match(version) \
            if isinstance(version, str) else None
        if not match:
            raise AttestationError(
                "A016", f"not a MAJOR.MINOR.PATCH[-rcN] version: "
                        f"{version!r}",
                ["version ordering would be a guess"],
                "Use a release version like 1.0.0 or 1.0.0-rc3.")
        major, minor, patch, rc = match.groups()
        return (int(major), int(minor), int(patch),
                1 if rc is None else 0, int(rc) if rc else 0)
    ka, kb = key(a), key(b)
    return (ka > kb) - (ka < kb)


# ------------------------------------------------------------------ build

def build_attestation_from_members(members, *, version, bundle_name,
                                   bundle_sha256, builder_id=None,
                                   issued_at=None, ttl_seconds=None,
                                   nonce=None, extra_materials=()):
    """Statement dict for already-read bundle ``members``.

    ``members`` is ``{relative_path: bytes}`` (as returned by
    :func:`read_bundle_members`); subjects are every member under
    the ``whole-<version>/`` prefix plus the tarball itself, so
    adding, removing or flipping any member breaks verification.
    Materials are every ``.whole`` graph in the bundle plus the
    SBOM and release manifest, each with its sha256.
    """
    if not isinstance(members, dict) or not members:
        raise AttestationError(
            "A012", "bundle has no members to attest",
            ["an empty subject set attests nothing"],
            "Build the bundle with whole.release first.")
    if len(members) + 1 > MAX_SUBJECTS:
        raise AttestationError(
            "A015", f"{len(members) + 1} subjects exceeds cap "
                    f"{MAX_SUBJECTS}",
            ["unbounded subject lists make verifier work unbounded"],
            "Split the release or raise the cap deliberately.")
    compare_release_versions(version, version)  # shape check (A016)
    if not _HEX64_RE.match(bundle_sha256 or ""):
        raise AttestationError(
            "A001", "bundle_sha256 must be lowercase sha256 hex",
            ["the tarball subject cannot be checked"],
            "Hash the exact tarball bytes being attested.")
    _validate_name(bundle_name, "bundle")
    builder_id = builder_id or DEFAULT_BUILDER_ID
    if not isinstance(builder_id, str) or not builder_id.strip() \
            or len(builder_id.encode("utf-8")) > MAX_NAME_BYTES:
        raise AttestationError(
            "A001", f"builder_id must be a short non-empty string, "
                    f"got {builder_id!r}",
            ["an unnamed builder cannot be pinned by verifiers"],
            "Pass a stable builder URI/id, e.g. whole-node:<node_id>.")
    issued = int(time.time()) if issued_at is None else issued_at
    if not isinstance(issued, int) or isinstance(issued, bool) \
            or issued < 0:
        raise AttestationError(
            "A001", "issued_at must be epoch seconds (int)",
            ["expiry arithmetic needs an unambiguous clock"],
            "Pass int(time.time()) or leave None for now.")
    expires = None
    if ttl_seconds is not None:
        if not isinstance(ttl_seconds, int) \
                or isinstance(ttl_seconds, bool) \
                or not 0 < ttl_seconds <= _MAX_TTL_SECONDS:
            raise AttestationError(
                "A001", f"ttl_seconds must be in "
                        f"1..{_MAX_TTL_SECONDS}, got {ttl_seconds!r}",
                ["a non-positive or absurd ttl defeats expiry"],
                "Pass a deliberate freshness window, or None for an "
                "archival (non-expiring) attestation.")
        expires = issued + ttl_seconds
    nonce = nonce if nonce is not None else secrets.token_hex(16)
    if not isinstance(nonce, str) or not _NONCE_RE.match(nonce):
        raise AttestationError(
            "A001", "nonce must be 16-128 chars of [A-Za-z0-9._-]",
            ["short/guessable nonces do not stop replay"],
            "Leave nonce=None to mint a random one.")

    prefix = f"whole-{version}"
    subjects = [{"name": bundle_name,
                 "digest": {"sha256": bundle_sha256}}]
    for rel in sorted(members):
        _validate_name(rel, "member")
        subjects.append({"name": f"{prefix}/{rel}",
                         "digest": {"sha256": _sha256(members[rel])}})
    subjects.sort(key=lambda s: s["name"])

    materials = []
    for rel in sorted(members):
        if rel.endswith(".whole") or rel in (
                "SBOM.spdx.json", "RELEASE-MANIFEST.json",
                "SHA256SUMS"):
            materials.append({
                "uri": f"file:{rel}",
                "digest": {"sha256": _sha256(members[rel])},
                "annotations": {
                    "kind": "graph" if rel.endswith(".whole")
                    else "release-metadata"},
            })
    for extra in extra_materials or ():
        if not isinstance(extra, dict) \
                or not isinstance(extra.get("uri"), str) \
                or not extra["uri"] \
                or len(extra["uri"].encode("utf-8")) > MAX_NAME_BYTES:
            raise AttestationError(
                "A001", f"extra material needs a short uri: {extra!r}",
                ["unnamed materials cannot be audited"],
                "Pass {uri, digest: {sha256}} entries.")
        materials.append({"uri": extra["uri"],
                          "digest": {"sha256": _digest_of(
                              extra, "extra material")}})
    if len(materials) > MAX_MATERIALS:
        raise AttestationError(
            "A015", f"{len(materials)} materials exceeds cap "
                    f"{MAX_MATERIALS}",
            ["unbounded material lists make verifier work unbounded"],
            "Attest fewer inputs or raise the cap deliberately.")
    materials.sort(key=lambda m: m["uri"])

    sbom_sha = _sha256(members["SBOM.spdx.json"]) \
        if "SBOM.spdx.json" in members else None
    manifest_sha = _sha256(members["RELEASE-MANIFEST.json"]) \
        if "RELEASE-MANIFEST.json" in members else None
    statement = {
        "_type": STATEMENT_TYPE,
        "subject": subjects,
        "predicateType": PREDICATE_TYPE,
        "predicate": {
            "buildDefinition": {
                "buildType": BUILD_TYPE,
                "externalParameters": {
                    "name": "whole-lang",
                    "version": version,
                    "toolchain_version": __version__,
                    "dependencies": [],
                },
                "internalParameters": {},
                "resolvedDependencies": materials,
            },
            "runDetails": {
                "builder": {"id": builder_id},
                "metadata": {
                    "invocationId": nonce,
                    "startedOn": _iso(issued),
                    "finishedOn": _iso(issued),
                },
                "byproducts": [],
            },
            # Signed Whole extension: fields SLSA has no slot for.
            "whole": {
                "format": ATTESTATION_FORMAT,
                "version": version,
                "bundle": {"name": bundle_name,
                           "sha256": bundle_sha256},
                "sbom": {"path": "SBOM.spdx.json", "sha256": sbom_sha},
                "manifest": {"path": "RELEASE-MANIFEST.json",
                             "sha256": manifest_sha},
                "member_count": len(members),
                "issued_at": issued,
                "expires_at": expires,
                "nonce": nonce,
            },
        },
    }
    canonical_json_bytes(statement)  # strictness proof at build time
    return statement


def build_attestation(bundle_path, **kwargs):
    """Statement dict for a release bundle file (read-only)."""
    bundle_path = Path(bundle_path)
    prefix, members = read_bundle_members(bundle_path)
    version = kwargs.pop("version", None) \
        or (prefix[len("whole-"):] if prefix.startswith("whole-")
            else None)
    if not version:
        raise AttestationError(
            "A012", f"bundle prefix {prefix!r} is not whole-<version>",
            ["the attested version would be a guess"],
            "Attest a bundle built by whole.release.")
    return build_attestation_from_members(
        members, version=version, bundle_name=bundle_path.name,
        bundle_sha256=_sha256(bundle_path.read_bytes()), **kwargs)


# ------------------------------------------------------------------- sign

def _signing_bytes(statement):
    return _DOMAIN + b"\x00" + canonical_json_bytes(statement)


def sign_attestation(statement, *, identity=None, hmac_key=None,
                     key_id=None):
    """Signed envelope for ``statement``; exactly one signing key.

    ``identity`` is a :class:`whole.node_identity.NodeIdentity`
    (Ed25519; ``keyid`` is its public-key fingerprint).
    ``hmac_key`` is bytes from ``whole.security.load_key``
    (HMAC-SHA256 via ``whole.security.sign_manifest`` over the
    envelope core, so the format/payload-type act as domain
    separation; ``key_id`` is a caller label, never key material).
    """
    if (identity is None) == (hmac_key is None):
        raise AttestationError(
            "A018", "pass exactly one of identity= (Ed25519) or "
                    "hmac_key= (HMAC-SHA256)",
            ["ambiguous signing keys produce unverifiable claims"],
            "Choose Ed25519 for maintainer identity; HMAC only "
            "inside a shared-secret circle.")
    _validate_statement(statement)
    if identity is not None:
        signature = {
            "scheme": "ed25519",
            "keyid": identity.fingerprint,
            "sig": b64url_encode(identity.sign(
                _signing_bytes(statement))),
            # Informational only: verifiers pin the real key.
            "public_key_b64url": b64url_encode(identity.public_key),
        }
    else:
        if not isinstance(hmac_key, (bytes, bytearray)) \
                or len(hmac_key) < 16:
            raise AttestationError(
                "A018", "hmac_key must be at least 16 bytes",
                ["short shared secrets are brute-forceable"],
                "Mint one with whole.security.generate_key() and "
                "load it via load_key (env or 0600 file).")
        core = {"format": ATTESTATION_FORMAT,
                "payloadType": _PAYLOAD_TYPE, "statement": statement}
        signature = {
            "scheme": "hmac-sha256",
            "keyid": key_id or "hmac-sha256",
            "sig": sign_manifest(core, bytes(hmac_key))["signature"],
        }
    return {"format": ATTESTATION_FORMAT, "payloadType": _PAYLOAD_TYPE,
            "statement": statement, "signatures": [signature]}


def attest_bundle(bundle_path, out_path=None, *, identity=None,
                  hmac_key=None, key_id=None, **build_kwargs):
    """Build + sign an attestation for a bundle; optionally write it.

    Returns ``{ok, bundle, attestation_path, builder_id, scheme,
    keyid, subject_count, statement_digest, envelope}``. With an
    ``identity`` and no explicit ``builder_id``, the builder id is
    ``whole-node:<node_id>`` so verifiers can pin by builder.
    """
    if identity is not None and not build_kwargs.get("builder_id"):
        build_kwargs["builder_id"] = f"whole-node:{identity.node_id}"
    statement = build_attestation(bundle_path, **build_kwargs)
    envelope = sign_attestation(statement, identity=identity,
                                hmac_key=hmac_key, key_id=key_id)
    written = None
    if out_path is not None:
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(dumps_envelope(envelope), encoding="utf-8")
        written = str(out_path)
    sig = envelope["signatures"][0]
    return {"ok": True, "bundle": str(bundle_path),
            "attestation_path": written,
            "builder_id": _builder_id(statement),
            "scheme": sig["scheme"], "keyid": sig["keyid"],
            "subject_count": len(statement["subject"]),
            "statement_digest": statement_digest(statement),
            "envelope": envelope}


# ----------------------------------------------------------------- verify

def _builder_id(statement):
    try:
        return statement["predicate"]["runDetails"]["builder"]["id"]
    except (KeyError, TypeError):
        return None


def _whole_ext(statement):
    try:
        ext = statement["predicate"]["whole"]
        return ext if isinstance(ext, dict) else {}
    except (KeyError, TypeError):
        return {}


def _validate_statement(statement):
    """Shape/cap validation; raises AttestationError."""
    if not isinstance(statement, dict):
        raise AttestationError(
            "A001", "statement must be a JSON object",
            ["nothing in it can be trusted"],
            "Re-emit with build_attestation.")
    canonical_json_bytes(statement)
    if statement.get("_type") != STATEMENT_TYPE \
            or statement.get("predicateType") != PREDICATE_TYPE:
        raise AttestationError(
            "A001", "statement _type/predicateType are not the "
                    "in-toto v1 / SLSA provenance v1 identifiers "
                    "this verifier understands",
            ["verifying an unknown predicate shape would be a guess"],
            "Re-emit with build_attestation.")
    subjects = statement.get("subject")
    if not isinstance(subjects, list) or not subjects:
        raise AttestationError(
            "A001", "statement subject must be a non-empty list",
            ["an attestation about nothing proves nothing"],
            "Re-emit with build_attestation.")
    if len(subjects) > MAX_SUBJECTS:
        raise AttestationError(
            "A015", f"{len(subjects)} subjects exceeds cap "
                    f"{MAX_SUBJECTS}",
            ["unbounded subject lists make verifier work unbounded"],
            "Refuse the attestation.")
    names = []
    for entry in subjects:
        if not isinstance(entry, dict):
            raise AttestationError(
                "A001", f"subject entry is not an object: {entry!r}",
                ["the subject set cannot be checked"],
                "Emit {name, digest: {sha256}} entries.")
        names.append(_validate_name(entry.get("name")))
        _digest_of(entry, "subject")
    if len(set(names)) != len(names):
        raise AttestationError(
            "A001", "duplicate subject names in statement",
            ["two digests for one name make verification ambiguous"],
            "Emit each subject once.")
    predicate = statement.get("predicate")
    if not isinstance(predicate, dict):
        raise AttestationError(
            "A001", "statement predicate must be an object",
            ["builder/materials cannot be checked"],
            "Re-emit with build_attestation.")
    builder_id = _builder_id(statement)
    if not isinstance(builder_id, str) or not builder_id.strip() \
            or len(builder_id.encode("utf-8")) > MAX_NAME_BYTES:
        raise AttestationError(
            "A001", "predicate.runDetails.builder.id is missing or "
                    "oversize",
            ["an unnamed builder cannot be pinned"],
            "Re-emit with an explicit builder_id.")
    try:
        materials = predicate["buildDefinition"][
            "resolvedDependencies"]
    except (KeyError, TypeError):
        materials = None
    if not isinstance(materials, list):
        raise AttestationError(
            "A001", "predicate.buildDefinition.resolvedDependencies "
                    "must be a list",
            ["materials cannot be checked"],
            "Re-emit with build_attestation.")
    if len(materials) > MAX_MATERIALS:
        raise AttestationError(
            "A015", f"{len(materials)} materials exceeds cap "
                    f"{MAX_MATERIALS}",
            ["unbounded material lists make verifier work unbounded"],
            "Refuse the attestation.")
    for entry in materials:
        if not isinstance(entry, dict) \
                or not isinstance(entry.get("uri"), str) \
                or not entry["uri"] \
                or len(entry["uri"].encode("utf-8")) > MAX_NAME_BYTES:
            raise AttestationError(
                "A001", f"material entry needs a short uri: {entry!r}",
                ["unnamed materials cannot be audited"],
                "Emit {uri, digest: {sha256}} entries.")
        _digest_of(entry, "material")
    ext = _whole_ext(statement)
    if ext.get("format") != ATTESTATION_FORMAT:
        raise AttestationError(
            "A001", "predicate.whole extension is missing or not "
                    f"{ATTESTATION_FORMAT}",
            ["expiry/nonce/bundle binding cannot be checked"],
            "Re-emit with build_attestation.")
    nonce = ext.get("nonce")
    if not isinstance(nonce, str) or not _NONCE_RE.match(nonce):
        raise AttestationError(
            "A001", "predicate.whole.nonce is missing or malformed",
            ["replay cannot be detected without a nonce"],
            "Re-emit with build_attestation (random nonce by default).")
    for field in ("issued_at", "expires_at"):
        value = ext.get(field)
        if value is not None and (not isinstance(value, int)
                                  or isinstance(value, bool)):
            raise AttestationError(
                "A001", f"predicate.whole.{field} must be epoch "
                        "seconds (int) or null",
                ["expiry arithmetic needs an unambiguous clock"],
                "Re-emit with build_attestation.")
    if ext.get("issued_at") is None:
        raise AttestationError(
            "A001", "predicate.whole.issued_at is required",
            ["freshness cannot be judged without an issue time"],
            "Re-emit with build_attestation.")


def _coerce_envelope(envelope):
    if isinstance(envelope, (str, Path)):
        path = Path(envelope)
        if path.is_file():
            return load_envelope(path)
        return parse_attestation_json(str(envelope))
    if isinstance(envelope, (bytes, bytearray)):
        return parse_attestation_json(bytes(envelope))
    if isinstance(envelope, dict):
        _check_canonical(envelope)
        return envelope
    raise AttestationError(
        "A001", "envelope must be a dict, JSON text/bytes, or a path",
        ["nothing to verify"], "Pass the attestation file or dict.")


def verify_attestation(envelope, *, trusted_public_keys=None,
                       public_key=None, hmac_key=None, now=None,
                       seen_nonces=None, expected_nonce=None,
                       require_expiry=False, clock_skew_seconds=300):
    """Verify signature + expiry + replay nonce of an envelope.

    Trust anchor (exactly the applicable one): ``public_key`` pins
    one Ed25519 key, or ``trusted_public_keys`` maps builder_id ->
    pinned key (bytes/hex/base64url, as in
    ``whole.node_identity.verify_node_envelope``), or ``hmac_key``
    for HMAC envelopes. The key embedded in an envelope is never
    trusted; a pinned key whose fingerprint differs from the
    signature ``keyid`` is a wrong-key refusal (A004).

    ``seen_nonces`` is the caller's persisted set of already-accepted
    nonces; it is read, never mutated -- record ``report["nonce"]``
    after a successful verification. Returns a report dict; hostile
    input yields ``ok: False`` with diagnostics, never an exception.
    """
    report = {"ok": False, "errors": [], "warnings": [],
              "builder_id": None, "scheme": None, "keyid": None,
              "nonce": None, "issued_at": None, "expires_at": None,
              "subject_count": 0, "statement_digest": None,
              "version": None}
    try:
        envelope = _coerce_envelope(envelope)
    except AttestationError as exc:
        report["errors"].append(exc.to_dict())
        return report
    if not isinstance(envelope, dict) \
            or envelope.get("format") != ATTESTATION_FORMAT \
            or envelope.get("payloadType") != _PAYLOAD_TYPE:
        report["errors"].append(_diag(
            "A001", f"envelope format/payloadType must be "
                    f"{ATTESTATION_FORMAT} / {_PAYLOAD_TYPE}",
            ["verifying an unknown envelope shape would be a guess"],
            "Re-emit with sign_attestation."))
        return report
    statement = envelope.get("statement")
    try:
        _validate_statement(statement)
    except AttestationError as exc:
        report["errors"].append(exc.to_dict())
        return report
    ext = _whole_ext(statement)
    report.update({
        "builder_id": _builder_id(statement), "nonce": ext["nonce"],
        "issued_at": ext["issued_at"], "expires_at": ext["expires_at"],
        "subject_count": len(statement["subject"]),
        "statement_digest": statement_digest(statement),
        "version": ext.get("version"),
    })
    signatures = envelope.get("signatures")
    if not isinstance(signatures, list) or len(signatures) != 1 \
            or not isinstance(signatures[0], dict):
        report["errors"].append(_diag(
            "A002", "envelope must carry exactly one signature",
            ["unsigned or multi-signed claims have no defined "
             "trust rule here"],
            "Re-sign with sign_attestation (one key)."))
        return report
    signature = signatures[0]
    scheme = signature.get("scheme")
    report["scheme"] = scheme
    report["keyid"] = signature.get("keyid")
    sig = signature.get("sig")
    if not isinstance(sig, str) or not sig:
        report["errors"].append(_diag(
            "A002", "signature value is missing",
            ["an unsigned attestation proves nothing"],
            "Re-sign with sign_attestation."))
        return report

    if scheme == "ed25519":
        pinned = public_key
        if pinned is None and isinstance(trusted_public_keys, dict):
            pinned = trusted_public_keys.get(report["builder_id"])
        if pinned is None:
            report["errors"].append(_diag(
                "A018", f"no pinned Ed25519 public key for builder "
                        f"{report['builder_id']!r}; refusing to trust "
                        "the key embedded in the envelope",
                ["a self-signed attestation from an unknown builder "
                 "proves nothing"],
                "Pin the builder's public key out-of-band "
                "(public_key= or trusted_public_keys={builder_id: "
                "key})."))
            return report
        try:
            pinned_bytes = pinned if isinstance(
                pinned, (bytes, bytearray)) else None
            if pinned_bytes is None:
                for decoder in (bytes.fromhex, b64url_decode):
                    try:
                        candidate = decoder(pinned)
                    except Exception:
                        continue
                    if len(candidate) == 32:
                        pinned_bytes = candidate
                        break
            if pinned_bytes is None or len(pinned_bytes) != 32:
                raise ValueError("not a 32-byte key")
        except Exception:
            report["errors"].append(_diag(
                "A018", "pinned public key is not 32 bytes "
                        "(raw, hex or base64url)",
                ["the trust anchor itself is malformed"],
                "Pin the builder's Ed25519 public key exactly."))
            return report
        if signature.get("keyid") != fingerprint(bytes(pinned_bytes)):
            report["errors"].append(_diag(
                "A004", "signature keyid does not match the pinned "
                        "public key fingerprint (wrong key or "
                        "substituted signer)",
                ["the attestation was not signed by the pinned "
                 "builder key"],
                "Restore the attestation signed by the pinned key, "
                "or re-pin deliberately after out-of-band checks."))
            return report
        embedded = signature.get("public_key_b64url")
        if embedded is not None:
            try:
                embedded_bytes = b64url_decode(embedded)
            except Exception:
                embedded_bytes = b""
            if not hmac.compare_digest(embedded_bytes,
                                       bytes(pinned_bytes)):
                report["errors"].append(_diag(
                    "A004", "embedded public key does not match the "
                            "pinned key",
                    ["the envelope is trying to redirect trust"],
                    "Refuse the envelope; re-issue from the pinned "
                    "builder."))
                return report
        try:
            sig_bytes = b64url_decode(sig)
        except Exception:
            sig_bytes = b""
        if not NodeIdentity.verify(bytes(pinned_bytes),
                                   _signing_bytes(statement),
                                   sig_bytes):
            report["errors"].append(_diag(
                "A003", "Ed25519 signature does not verify "
                        "(tampered statement or wrong key)",
                ["the statement is not what the builder signed"],
                "Restore the signed attestation; do not edit "
                "subjects, materials, expiry or nonce by hand."))
            return report
    elif scheme == "hmac-sha256":
        if not hmac_key:
            report["errors"].append(_diag(
                "A018", "HMAC attestation but no hmac_key supplied",
                ["without the shared secret nothing can be checked"],
                "Load the key via whole.security.load_key (env or "
                "0600 file). Remember: HMAC verify == forge "
                "capability."))
            return report
        core = {"format": ATTESTATION_FORMAT,
                "payloadType": _PAYLOAD_TYPE, "statement": statement,
                "signature": sig}
        if not verify_manifest(core, bytes(hmac_key)):
            report["errors"].append(_diag(
                "A003", "HMAC signature does not verify (tampered "
                        "statement or wrong key)",
                ["the statement is not what the key holder signed"],
                "Restore the signed attestation or use the correct "
                "shared key."))
            return report
    else:
        report["errors"].append(_diag(
            "A001", f"unknown signature scheme: {scheme!r}",
            ["verifying an unknown scheme would be a guess"],
            "Use ed25519 (preferred) or hmac-sha256."))
        return report

    moment = int(time.time()) if now is None else now
    skew = clock_skew_seconds
    if ext["issued_at"] > moment + skew:
        report["errors"].append(_diag(
            "A006", f"attestation issued_at {ext['issued_at']} is "
                    f"in the future (now {moment}, skew {skew}s)",
            ["a future-dated attestation cannot be judged fresh"],
            "Check clocks; re-issue if the builder clock was wrong."))
    if ext["expires_at"] is None:
        if require_expiry:
            report["errors"].append(_diag(
                "A005", "attestation has no expiry and this "
                        "verification requires one",
                ["a non-expiring attestation can be replayed "
                 "forever (registry threat 4)"],
                "Re-issue with ttl_seconds, or verify without "
                "require_expiry only for archival checks."))
        else:
            report["warnings"].append(
                "attestation has no expiry: it verifies forever; "
                "use ttl_seconds + require_expiry for freshness-"
                "sensitive checks")
    elif moment > ext["expires_at"] + skew:
        report["errors"].append(_diag(
            "A005", f"attestation expired at {ext['expires_at']} "
                    f"(now {moment}, skew {skew}s)",
            ["an expired attestation may describe a superseded or "
             "rolled-back release"],
            "Fetch a freshly issued attestation for the current "
            "bundle."))
    if expected_nonce is not None and ext["nonce"] != expected_nonce:
        report["errors"].append(_diag(
            "A008", "attestation nonce does not match the expected "
                    "nonce",
            ["this is not the attestation issued for this request"],
            "Use the attestation carrying the challenge nonce."))
    if seen_nonces is not None and ext["nonce"] in seen_nonces:
        report["errors"].append(_diag(
            "A007", "attestation nonce has already been accepted "
                    "(replay refused)",
            ["replaying an old attestation can resurrect a "
             "superseded release"],
            "Fetch a fresh attestation; keep persisting accepted "
            "nonces."))
    report["ok"] = not report["errors"]
    return report


def _sbom_cross_check(members, errors):
    """SBOM <-> members <-> manifest agreement; returns summary."""
    summary = {"present": "SBOM.spdx.json" in members,
               "sha256": None, "entries": 0, "checked": 0,
               "duplicate_entries": 0, "not_in_bundle": 0,
               "payload_missing_from_sbom": []}
    if not summary["present"]:
        errors.append(_diag(
            "A013", "bundle has no SBOM.spdx.json member",
            ["the SBOM link of the chain is missing"],
            "Rebuild the bundle with whole.release."))
        return summary
    summary["sha256"] = _sha256(members["SBOM.spdx.json"])
    manifest = {}
    if "RELEASE-MANIFEST.json" in members:
        try:
            manifest = json.loads(members["RELEASE-MANIFEST.json"])
        except ValueError:
            manifest = {}
    claimed = (manifest.get("sbom") or {}).get("sha256") \
        if isinstance(manifest, dict) else None
    if claimed is not None and claimed != summary["sha256"]:
        errors.append(_diag(
            "A013", "RELEASE-MANIFEST.json sbom.sha256 does not "
                    "match the SBOM.spdx.json member",
            ["manifest and SBOM describe different documents"],
            "Rebuild the bundle; do not hand-edit either file."))
    try:
        sbom = json.loads(members["SBOM.spdx.json"])
        files = sbom.get("files") if isinstance(sbom, dict) else None
    except ValueError:
        files = None
    if not isinstance(files, list):
        errors.append(_diag(
            "A013", "SBOM.spdx.json is not an SPDX document with a "
                    "files list",
            ["SBOM entries cannot be cross-checked"],
            "Rebuild the bundle with whole.release."))
        return summary
    if len(files) > MAX_MATERIALS:
        errors.append(_diag(
            "A015", f"SBOM has {len(files)} file entries, cap is "
                    f"{MAX_MATERIALS}",
            ["unbounded SBOM entries make verifier work unbounded"],
            "Refuse the bundle."))
        return summary
    summary["entries"] = len(files)
    seen = {}
    for entry in files:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("fileName") or "")
        rel = name[2:] if name.startswith("./") else name
        digest = None
        for checksum in entry.get("checksums") or []:
            if isinstance(checksum, dict) \
                    and checksum.get("algorithm") == "SHA256":
                digest = checksum.get("checksumValue")
        if rel in seen:
            summary["duplicate_entries"] += 1
            if seen[rel] != digest:
                errors.append(_diag(
                    "A013", f"SBOM lists {rel!r} twice with "
                            "different digests",
                    ["conflicting SBOM entries make the chain "
                     "ambiguous"],
                    "Regenerate the SBOM; one name, one digest."))
            continue
        seen[rel] = digest
        if rel not in members:
            # Toolchain/registry entries describe inputs that are
            # not bundle members; counted, not silently trusted.
            summary["not_in_bundle"] += 1
        elif digest != _sha256(members[rel]):
            errors.append(_diag(
                "A013", f"SBOM digest for {rel!r} does not match "
                        "the bundle member",
                ["the SBOM describes different bytes than the "
                 "bundle ships"],
                "Rebuild the bundle so SBOM and payload agree."))
        else:
            summary["checked"] += 1
    generated = {"SHA256SUMS", "SBOM.spdx.json",
                 "RELEASE-MANIFEST.json"}
    summary["payload_missing_from_sbom"] = sorted(
        rel for rel in members
        if rel not in generated and rel not in seen)
    if summary["payload_missing_from_sbom"]:
        errors.append(_diag(
            "A013", "payload members missing from SBOM: "
                    + ", ".join(
                        summary["payload_missing_from_sbom"][:10]),
            ["unlisted payload is unaccounted supply chain"],
            "Regenerate the SBOM covering every payload file."))
    return summary


def verify_chain(bundle_path, envelope, *, expected_version=None,
                 min_version=None, expected_bundle_sha256=None,
                 **verify_kwargs):
    """Verify bundle -> SBOM -> attestation -> signature end to end.

    ``envelope`` is a dict, JSON text/bytes, or attestation path.
    Signature/expiry/nonce kwargs are forwarded to
    :func:`verify_attestation`. ``expected_version`` pins the exact
    release, ``min_version`` is a rollback floor (A016 below it),
    ``expected_bundle_sha256`` pins the exact tarball -- the pins a
    fresh consumer needs, since without prior knowledge a rollback
    is undetectable (registry threat 4, stated not hidden).

    Returns ``{ok, version, bundle, bundle_sha256, members,
    subjects_checked, materials_checked, sbom, signature, errors,
    warnings}``; tampered input yields ``ok: False`` with
    diagnostics, never an exception.
    """
    bundle_path = Path(bundle_path)
    report = {"ok": False, "bundle": str(bundle_path),
              "version": None, "bundle_sha256": None, "members": 0,
              "subjects_checked": 0, "materials_checked": 0,
              "sbom": None, "signature": None, "errors": [],
              "warnings": []}
    sig_report = verify_attestation(envelope, **verify_kwargs)
    report["signature"] = sig_report
    report["errors"].extend(sig_report["errors"])
    report["warnings"].extend(sig_report["warnings"])
    # Re-coerce for the statement even if the signature failed, so
    # subject checks still report every problem in one pass. A
    # statement that does not parse/shape-check stops here.
    try:
        coerced = _coerce_envelope(envelope)
        statement = coerced.get("statement") \
            if isinstance(coerced, dict) else None
        _validate_statement(statement)
    except AttestationError:
        return report
    ext = _whole_ext(statement)
    report["version"] = ext.get("version")

    bundle_report = verify_bundle(bundle_path)
    if not bundle_report["ok"]:
        report["errors"].append(_diag(
            "A012", "release bundle failed whole.release "
                    "verification: "
                    + "; ".join(bundle_report["errors"][:10]),
            ["member checksums/manifest inside the bundle do not "
             "agree; nothing downstream can be trusted"],
            "Restore the exact bundle bytes (a flipped member byte "
             "lands here) or rebuild the release."))
    try:
        prefix, members = read_bundle_members(bundle_path)
    except AttestationError as exc:
        report["errors"].append(exc.to_dict())
        return report
    report["members"] = len(members)
    bundle_sha = _sha256(bundle_path.read_bytes())
    report["bundle_sha256"] = bundle_sha
    version = prefix[len("whole-"):] \
        if prefix.startswith("whole-") else None
    if version != ext.get("version"):
        report["errors"].append(_diag(
            "A016", f"attestation version {ext.get('version')!r} "
                    f"!= bundle version {version!r}",
            ["the attestation describes a different release"],
            "Use the attestation issued for this bundle."))
    report["version"] = version or ext.get("version")

    # Subjects: exact set, exact digests (missing/unexpected/flipped).
    expected_subjects = {bundle_path.name: bundle_sha}
    for rel in sorted(members):
        expected_subjects[f"{prefix}/{rel}"] = _sha256(members[rel])
    claimed_subjects = {s["name"]: s["digest"]["sha256"]
                        for s in statement["subject"]}
    for name in sorted(set(expected_subjects) - set(claimed_subjects)):
        report["errors"].append(_diag(
            "A009", f"bundle member not attested (missing subject): "
                    f"{name}",
            ["unattested members are unaccounted supply chain"],
            "Re-attest the exact bundle; do not add members after "
            "signing.", subject=name))
    for name in sorted(set(claimed_subjects) - set(expected_subjects)):
        report["errors"].append(_diag(
            "A010", f"attested subject not in bundle (unexpected "
                    f"subject): {name}",
            ["the attestation describes a different bundle"],
            "Use the attestation issued for this bundle, or "
            "restore the missing member.", subject=name))
    for name in sorted(set(claimed_subjects)
                       & set(expected_subjects)):
        if claimed_subjects[name] != expected_subjects[name]:
            report["errors"].append(_diag(
                "A011", f"subject digest mismatch: {name} "
                        "(member bytes changed after signing)",
                ["the shipped bytes are not the signed bytes"],
                "Restore the signed member bytes; a single flipped "
                "byte lands here.", subject=name))
        else:
            report["subjects_checked"] += 1

    # Materials: file: materials must match bundle members exactly.
    for entry in statement["predicate"]["buildDefinition"][
            "resolvedDependencies"]:
        uri = entry["uri"]
        if not uri.startswith("file:"):
            continue  # external material: signed claim, not checked
        rel = uri[len("file:"):]
        if rel not in members:
            report["errors"].append(_diag(
                "A014", f"material not in bundle: {uri}",
                ["a claimed graph/input is absent from the release"],
                "Restore the material or re-attest the exact bundle.",
                material=uri))
        elif entry["digest"]["sha256"] != _sha256(members[rel]):
            report["errors"].append(_diag(
                "A014", f"material digest mismatch: {uri} "
                        "(graph/input changed after signing)",
                ["the build inputs are not the signed inputs"],
                "Restore the signed graph/input bytes.",
                material=uri))
        else:
            report["materials_checked"] += 1

    report["sbom"] = _sbom_cross_check(members, report["errors"])
    sbom_ext = ext.get("sbom") if isinstance(ext.get("sbom"), dict) \
        else {}
    if sbom_ext.get("sha256") not in (None, report["sbom"]["sha256"]):
        report["errors"].append(_diag(
            "A013", "attested SBOM digest does not match the bundle "
                    "SBOM member",
            ["the signed statement and the shipped SBOM diverge"],
            "Re-attest the exact bundle."))
    bundle_ext = ext.get("bundle") \
        if isinstance(ext.get("bundle"), dict) else {}
    if bundle_ext.get("sha256") != bundle_sha:
        report["errors"].append(_diag(
            "A011", "attested bundle sha256 does not match the "
                    "tarball bytes",
            ["the tarball is not the signed tarball"],
            "Restore the exact tarball bytes."))
    if expected_bundle_sha256 is not None \
            and bundle_sha != expected_bundle_sha256:
        report["errors"].append(_diag(
            "A016", "bundle sha256 does not match the pinned "
                    "expected_bundle_sha256",
            ["same version, different bytes is a substitution"],
            "Restore the pinned bundle or update the pin "
            "deliberately after review."))
    if expected_version is not None \
            and report["version"] != expected_version:
        report["errors"].append(_diag(
            "A016", f"bundle version {report['version']!r} != "
                    f"expected {expected_version!r}",
            ["a different release was served than the one pinned"],
            "Fetch the pinned release."))
    if min_version is not None and report["version"] is not None:
        try:
            below = compare_release_versions(
                report["version"], min_version) < 0
        except AttestationError as exc:
            report["errors"].append(exc.to_dict())
        else:
            if below:
                report["errors"].append(_diag(
                    "A016", f"bundle version {report['version']} is "
                            f"below the accepted floor {min_version}: "
                            "rollback refused",
                    ["an old release may carry a known-fixed flaw"],
                    "Install a release at or above the floor, or "
                    "lower the floor deliberately in the pin."))
    report["ok"] = not report["errors"]
    return report


# -------------------------------------------------------------------- demo

def signed_release_demo(work_dir):
    """Signed-release verification demo on a temp-built mini bundle.

    Builds a minimal Whole tree under ``work_dir``, builds a real
    release bundle with ``whole.release.build_release``, attests and
    Ed25519-signs it with an *ephemeral* demo identity, verifies the
    full chain (must pass), then flips one byte in a bundle member,
    rewrites the tarball, and verifies again (must fail with
    structured A011/A012 diagnostics). The demo key proves the
    mechanics only -- it is generated on the spot, so it anchors no
    trust; production verifiers pin a builder key out-of-band.
    """
    from .release import build_release
    work_dir = Path(work_dir)
    root = work_dir / "mini-tree"
    (root / "whole").mkdir(parents=True, exist_ok=True)
    (root / "examples").mkdir(parents=True, exist_ok=True)
    (root / "whole" / "__init__.py").write_text(
        '__version__ = "0.0.1-rc1"\n', encoding="utf-8")
    (root / "examples" / "demo.whole").write_text(
        "product Demo {\n"
        '  outcome: "prove the attestation chain"\n'
        "  targets: [web]\n}\n", encoding="utf-8")
    (root / "README.md").write_text("# mini demo tree\n",
                                    encoding="utf-8")
    built = build_release("0.0.1-rc1", work_dir / "release",
                          root=root)
    bundle = Path(built["tarball"])
    identity = NodeIdentity.generate("demo-builder")
    attested = attest_bundle(
        bundle, work_dir / "release" / "whole-0.0.1-rc1"
        ".attestation.json",
        identity=identity, ttl_seconds=3600)
    verified = verify_chain(bundle, attested["attestation_path"],
                            public_key=identity.public_key,
                            require_expiry=True)

    # Flip one byte in one member, keep every name and the
    # attestation untouched: the chain must refuse it.
    prefix, members = read_bundle_members(bundle)
    tampered_members = dict(members)
    victim = "examples/demo.whole"
    data = bytearray(tampered_members[victim])
    data[0] ^= 0x01
    tampered_members[victim] = bytes(data)
    tampered = work_dir / "release" / "tampered.tar.gz"
    import gzip
    import io
    with open(tampered, "wb") as raw:
        with gzip.GzipFile(filename="", mode="wb", mtime=0,
                           fileobj=raw) as gz:
            with tarfile.open(fileobj=gz, mode="w",
                              format=tarfile.USTAR_FORMAT) as tar:
                for rel in sorted(tampered_members):
                    payload = tampered_members[rel]
                    info = tarfile.TarInfo(f"{prefix}/{rel}")
                    info.size = len(payload)
                    info.mtime = 0
                    info.mode = 0o644
                    tar.addfile(info, io.BytesIO(payload))
    # The tampered tarball has a different filename, which alone
    # would change the bundle subject; verify against a copy named
    # like the original so the refusal is about the flipped byte.
    named = work_dir / "tampered" / bundle.name
    named.parent.mkdir(parents=True, exist_ok=True)
    named.write_bytes(tampered.read_bytes())
    tampered_report = verify_chain(
        named, attested["attestation_path"],
        public_key=identity.public_key, require_expiry=True)
    return {
        "ok": verified["ok"] and not tampered_report["ok"],
        "bundle": str(bundle),
        "attestation_path": attested["attestation_path"],
        "builder_id": attested["builder_id"],
        "fingerprint": identity.fingerprint,
        "subject_count": attested["subject_count"],
        "verify": verified,
        "tampered_member": victim,
        "tampered_verify": tampered_report,
        "note": "ephemeral demo key: mechanics proof only, no "
                "trust anchor; pin a real builder key out-of-band",
    }


# --------------------------------------------------------------------- CLI

def main(argv=None):
    """python3 -m whole.attestation attest|verify|demo ..."""
    ap = argparse.ArgumentParser(prog="whole.attestation")
    sub = ap.add_subparsers(dest="command", required=True)
    p = sub.add_parser("attest")
    p.add_argument("tarball")
    p.add_argument("--out", required=True)
    p.add_argument("--builder-id", default=None)
    p.add_argument("--ttl-seconds", type=int, default=None)
    p.add_argument("--identity-key-file", default=None)
    p.add_argument("--hmac-key-env", default=None)
    p.add_argument("--hmac-key-file", default=None)
    p = sub.add_parser("verify")
    p.add_argument("tarball")
    p.add_argument("attestation")
    p.add_argument("--public-key", default=None,
                   help="pinned Ed25519 public key, hex or base64url")
    p.add_argument("--hmac-key-env", default=None)
    p.add_argument("--hmac-key-file", default=None)
    p.add_argument("--expected-version", default=None)
    p.add_argument("--min-version", default=None)
    p.add_argument("--expected-bundle-sha256", default=None)
    p.add_argument("--require-expiry", action="store_true")
    p.add_argument("--seen-nonce", action="append", default=[])
    p = sub.add_parser("demo")
    p.add_argument("--work-dir", default=None)
    args = ap.parse_args(argv)
    try:
        if args.command == "attest":
            identity = NodeIdentity.load(args.identity_key_file) \
                if args.identity_key_file else None
            hmac_key = load_key(args.hmac_key_env, args.hmac_key_file) \
                if (args.hmac_key_env or args.hmac_key_file) else None
            result = attest_bundle(
                args.tarball, args.out, identity=identity,
                hmac_key=hmac_key, builder_id=args.builder_id,
                ttl_seconds=args.ttl_seconds)
            result = {k: v for k, v in result.items()
                      if k != "envelope"}
        elif args.command == "verify":
            hmac_key = load_key(args.hmac_key_env, args.hmac_key_file) \
                if (args.hmac_key_env or args.hmac_key_file) else None
            result = verify_chain(
                args.tarball, args.attestation,
                public_key=args.public_key, hmac_key=hmac_key,
                expected_version=args.expected_version,
                min_version=args.min_version,
                expected_bundle_sha256=args.expected_bundle_sha256,
                require_expiry=args.require_expiry,
                seen_nonces=set(args.seen_nonce) or None)
        else:
            if args.work_dir:
                result = signed_release_demo(args.work_dir)
            else:
                with tempfile.TemporaryDirectory(
                        prefix="whole-attest-demo-") as tmp:
                    result = signed_release_demo(tmp)
            result = {
                "ok": result["ok"], "builder_id": result["builder_id"],
                "fingerprint": result["fingerprint"],
                "subject_count": result["subject_count"],
                "verify_ok": result["verify"]["ok"],
                "tampered_ok": result["tampered_verify"]["ok"],
                "tampered_errors": [
                    e["code"] for e in
                    result["tampered_verify"]["errors"]],
                "note": result["note"],
            }
    except AttestationError as exc:
        result = {"ok": False, "errors": [exc.to_dict()]}
    print(json.dumps(result, indent=2, sort_keys=True, default=str))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
