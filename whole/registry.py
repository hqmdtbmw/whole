"""Verified capability registry: reusable graph fragments, checked before use.

A capability module is a directory (the canonical form)::

    registry/<name>/
      manifest.json    SBOM-style manifest (see below)
      fragment.whole   graph fragment: blocks, but no `product`, no `unknown`
      README.md        optional; any extra regular file is hashed too

or a single-file bundle ``<name>.capability.json`` holding the same
manifest fields plus ``"fragment": "<.whole source>"``.  Publishing a
bundle normalises it to the directory form in the registry.

Manifest (schema ``whole-capability/1``)::

    {
      "schema": "whole-capability/1",
      "name": "booking", "version": "1.0.0",
      "description": "...", "author": "...", "license": "MIT",
      "dependencies": [{"name": "payments", "version": "1.0.0"}],
      "contracts": {
        "provides": {"entities": ["Booking"],
                     "operations": ["BookHaircut", "CancelBooking"]},
        "requires": {"actors": ["Barber", "Customer"], "policies": []}
      },
      "files": [{"path": "fragment.whole", "sha256": "...", "bytes": 123}],
      "evidence": {"checker": {"errors": 0, "warnings": 0, "codes": []},
                   "simulator": {"passed": 9, "total": 9},
                   "host": "registry-host/1"},
      "provenance": {"algorithm": "sha256", "content_hash": "...",
                     "covers": "fragment.whole bytes + NUL + canonical JSON "
                               "of manifest without provenance"}
    }

``contracts.provides`` must exactly match the fragment's nodes, by kind
(plural keys: actors/entities/operations/journeys/designs/surfaces/
policies/workflows/integrations/consents/budgets/logics).
``contracts.requires`` names what the host product (or another used
module) must supply; supported kinds are actors/policies/entities/
operations.  Requirements are never silently injected into a product:
the host declares its own actors and policies, or expansion refuses.

Verification gate: a module is listed, installed, published or expanded
only if (1) every file hash and the provenance content hash recompute
exactly (tampering fails), (2) the contract matches the fragment, and
(3) wrapping the fragment (plus its dependencies) in a synthetic host
product checks with 0 checker errors and passes every simulator
scenario.  The host declares stubs only for the module's declared
``requires``; anything else the fragment references but neither
provides nor requires fails the gate, forcing an honest contract.

Use syntax in a ``.whole`` product (a preprocessor line, expanded by
:func:`expand_use` before parsing; the parser itself never sees it)::

    use booking
    use payments@1.0.0

Expansion is deterministic: use lines in source order, dependencies
depth-first before their dependent, each module once.  A node id
provided by two modules, or by a module and the host, is a collision
error (R002), never a silent override.  Diagnostics mirror the
checker's shape: ``{code, severity, node, line, message, impact,
repair}`` with registry codes R001-R008 (see :class:`RegistryError`).

Local only, zero dependencies: a registry is just a directory.

Signing (v0.4): publish_local(..., signing_key=key) adds an HMAC
``signature`` over the final manifest; verify_module(...,
signing_key=key) then requires a valid signature, so a tampered signed
module is rejected even if its hashes were recomputed. Without a key,
verification is hash/provenance only (existing unsigned modules keep
working). Keys come from whole.security.load_key, never the repo.
HMAC is symmetric: anyone who can verify can also forge, so this is a
shared-secret integrity gate, not public-key maintainer identity (see
docs/REGISTRY-THREAT-MODEL.md).

Public-registry readiness (rc3): :func:`validate_module_name` (shape,
length, reserved names, typosquat-similarity warnings against existing
names), :func:`check_rollback` (a consumer-side version floor / pinned
content hash; without a known floor a rollback is undetectable, and
that limit is stated rather than hidden), and :func:`sbom_report`
(structured signature/provenance/file-hash/evidence summary). The
hosted publish/fetch path enforcing these lives in whole/hosted.py.
No public Whole registry exists yet; all of this is local/LAN.
"""
import hashlib
import json
import os
import re
import shutil
import tempfile

from .parser import parse, ParseError
from .checker import check, errors as _checker_errors
from .simulator import simulate

SCHEMA = "whole-capability/1"
HOST_VERSION = "registry-host/1"
FRAGMENT_NAME = "fragment.whole"
MANIFEST_NAME = "manifest.json"

_NAME_RE = re.compile(r"^[a-z][a-z0-9-]*$")
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
_NODE_NAME_RE = re.compile(r"^[A-Z][A-Za-z0-9_]*$")
_USE_RE = re.compile(
    r"^use\s+([a-z][a-z0-9-]*)(?:@(\d+\.\d+\.\d+))?\s*(?:#.*|//.*)?$")

_PLURAL = {
    "actor": "actors", "entity": "entities", "operation": "operations",
    "journey": "journeys", "design": "designs", "surface": "surfaces",
    "policy": "policies", "workflow": "workflows",
    "integration": "integrations", "consent": "consents",
    "budget": "budgets", "logic": "logics", "unknown": "unknowns",
    "product": "products", "view": "views",
    "algorithm": "algorithms", "notification": "notifications",
    "subscription": "subscriptions", "clock": "clocks",
}
_REQUIRES_KINDS = ("actors", "policies", "entities", "operations")
_SINGULAR = {v: k for k, v in _PLURAL.items()}


#: Names a public registry must never hand to a third party: they imply
#: official status or collide with registry/CLI vocabulary.
RESERVED_NAMES = frozenset({
    "whole", "whole-lang", "registry", "admin", "official", "system",
    "support", "security", "core", "stdlib", "std", "builtin",
    "builtins", "internal", "private", "root", "moderator",
})
MIN_NAME_LENGTH = 2
MAX_NAME_LENGTH = 64


class RegistryError(Exception):
    """Registry refusal with structured diagnostic(s), checker-shaped.

    Codes: R001 missing module/version, R002 name collision,
    R003 unsatisfied requirement, R004 hash/provenance mismatch,
    R005 invalid manifest/contract/fragment, R006 verification gate
    (checker/simulator) failed, R007 duplicate/cycle/conflict,
    R008 invalid `use` syntax, R009 rollback / pin mismatch refused.
    """

    def __init__(self, code, message, impact, repair, line=None, node=None):
        self.diagnostic = {
            "code": code, "severity": "error", "node": node, "line": line,
            "message": message, "impact": list(impact), "repair": repair,
        }
        self.diagnostics = [self.diagnostic]
        super().__init__(f"{code}: {message}")


def _err(code, message, impact, repair, **kw):
    return RegistryError(code, message, impact, repair, **kw)


# ---------------------------------------------------------------- hashing

def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def content_hash(fragment: bytes, manifest: dict) -> str:
    """Provenance hash: fragment bytes + canonical manifest (sans provenance).

    Covers the evidence and file hashes too, so editing any manifest
    field after publishing breaks verification.
    """
    covered = {k: v for k, v in manifest.items()
               if k not in ("provenance", "signature")}
    return _sha256(fragment + b"\x00" + _canonical(covered))


# ------------------------------------------- names, versions, rollback

def parse_version(version):
    """``"1.2.3"`` -> ``(1, 2, 3)``; raises ValueError otherwise."""
    if not isinstance(version, str) or not _VERSION_RE.match(version):
        raise ValueError(f"not a MAJOR.MINOR.PATCH version: {version!r}")
    return tuple(int(part) for part in version.split("."))


def compare_versions(a, b):
    """-1/0/1 comparing two MAJOR.MINOR.PATCH version strings."""
    ta, tb = parse_version(a), parse_version(b)
    return (ta > tb) - (ta < tb)


def _normalise_name(name):
    """Confusable-folded form for typosquat comparison only.

    Folds the substitutions a squatter actually uses: hyphen removal,
    0->o, 1->l, 5->s, rn->m, vv->w. Never used as an identity; module
    identity stays the exact name.
    """
    folded = str(name).lower().replace("-", "")
    folded = folded.replace("rn", "m").replace("vv", "w")
    return folded.translate(str.maketrans({"0": "o", "1": "l", "5": "s"}))


def _edit_distance(a, b):
    """Damerau (optimal string alignment) distance: a transposition
    such as ``bokoking`` for ``booking`` counts as one edit."""
    la, lb = len(a), len(b)
    d = [[0] * (lb + 1) for _ in range(la + 1)]
    for i in range(la + 1):
        d[i][0] = i
    for j in range(lb + 1):
        d[0][j] = j
    for i in range(1, la + 1):
        for j in range(1, lb + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1,
                          d[i - 1][j - 1] + cost)
            if (i > 1 and j > 1 and a[i - 1] == b[j - 2]
                    and a[i - 2] == b[j - 1]):
                d[i][j] = min(d[i][j], d[i - 2][j - 2] + 1)
    return d[la][lb]


def typosquat_warnings(name, existing_names):
    """Similarity warnings for ``name`` against existing module names.

    Returns [{name, similar_to, distance, reason}]. The exact same
    name is not a warning (that is a new version of an existing
    module; ownership of that is a separate, unsolved problem -- see
    the threat model). Warnings are advisory: a hosted registry may
    require explicit acknowledgement before accepting the publish.
    """
    warnings = []
    folded = _normalise_name(name)
    for existing in sorted({str(n) for n in existing_names}):
        if existing == name:
            continue
        other = _normalise_name(existing)
        distance = _edit_distance(folded, other)
        reason = None
        if folded == other:
            reason = "confusable with existing name (hyphen/digit/" \
                     "letter-shape folding makes them identical)"
        elif distance == 1:
            reason = "one edit away from existing name"
        elif distance == 2 and min(len(folded), len(other)) >= 7:
            reason = "two edits away from existing name"
        elif (folded.startswith(other) or other.startswith(folded)) \
                and min(len(folded), len(other)) >= 4:
            reason = "extends or is extended by existing name"
        if reason:
            warnings.append({"name": name, "similar_to": existing,
                             "distance": distance, "reason": reason})
    return warnings


def validate_module_name(name, existing_names=()):
    """Public-registry name gate: {ok, name, errors, warnings}.

    Stricter than the local manifest check (which stays permissive so
    existing local modules keep verifying): length bounds, no
    leading/trailing/doubled hyphens, reserved names refused, plus
    typosquat-similarity warnings against ``existing_names``.
    """
    errors = []
    if not isinstance(name, str) or not _NAME_RE.match(name or ""):
        errors.append(f"name {name!r} must match [a-z][a-z0-9-]*")
    else:
        if not MIN_NAME_LENGTH <= len(name) <= MAX_NAME_LENGTH:
            errors.append(
                f"name length {len(name)} outside "
                f"{MIN_NAME_LENGTH}-{MAX_NAME_LENGTH}")
        if name.endswith("-") or "--" in name:
            errors.append("name must not end with or double a hyphen")
        if name in RESERVED_NAMES:
            errors.append(f"name {name!r} is reserved")
    warnings = [] if errors else typosquat_warnings(name, existing_names)
    return {"ok": not errors, "name": name, "errors": errors,
            "warnings": warnings}


def check_rollback(name, candidate_version, floor_version=None,
                   pinned_content_hash=None, candidate_content_hash=None):
    """Refuse a rolled-back or pin-mismatching candidate (R009).

    ``floor_version`` is the lowest version the consumer accepts
    (from a lockfile/pin/previous install); ``pinned_content_hash``
    pins the exact provenance hash. With neither supplied this is a
    no-op by design: a fresh consumer with no prior knowledge cannot
    detect that a registry served it an old version, and pretending
    otherwise would be a false claim.
    """
    if floor_version is not None:
        try:
            below = compare_versions(candidate_version, floor_version) < 0
        except ValueError as exc:
            raise _err("R009", f"cannot check rollback for {name!r}: {exc}",
                       ["version comparison would be a guess"],
                       "Use MAJOR.MINOR.PATCH versions for the module "
                       "and the floor.") from None
        if below:
            raise _err(
                "R009",
                f"module {name!r} version {candidate_version} is below "
                f"the accepted floor {floor_version}: rollback refused",
                ["an old version may carry a known-fixed flaw; serving "
                 "it silently undoes the fix"],
                f"Install {name}>={floor_version}, or lower the floor "
                "deliberately in the lockfile/pin.")
    if pinned_content_hash is not None \
            and candidate_content_hash != pinned_content_hash:
        raise _err(
            "R009",
            f"module {name!r}@{candidate_version} provenance hash "
            f"{candidate_content_hash!r} does not match the pinned "
            f"hash: pin mismatch refused",
            ["same name+version with different contents is a "
             "substitution, not an update"],
            "Restore the pinned module, or update the pin deliberately "
            "after reviewing the change.")


# ---------------------------------------------------------------- loading

class Module:
    """A loaded capability module (directory or single-file bundle)."""

    def __init__(self, path, manifest, fragment, files):
        self.path = str(path)          # directory, or bundle file path
        self.manifest = manifest
        self.fragment = fragment       # str, the .whole fragment source
        self.files = files             # {relative path: bytes}, no manifest

    @property
    def name(self):
        return self.manifest.get("name")

    @property
    def version(self):
        return self.manifest.get("version")

    @property
    def provides(self):
        return _normalise_contract(
            (self.manifest.get("contracts") or {}).get("provides"))

    @property
    def requires(self):
        return _normalise_contract(
            (self.manifest.get("contracts") or {}).get("requires"))

    @property
    def dependencies(self):
        deps = []
        for dep in self.manifest.get("dependencies") or []:
            if isinstance(dep, str):
                name, _, version = dep.partition("@")
                deps.append({"name": name, "version": version or None})
            elif isinstance(dep, dict):
                deps.append({"name": dep.get("name"),
                             "version": dep.get("version")})
        return deps

    def provided_ids(self):
        return {f"{_SINGULAR[kind]}:{name}"
                for kind, names in self.provides.items() for name in names}


def _normalise_contract(contract):
    out = {}
    if isinstance(contract, dict):
        for kind, names in contract.items():
            if isinstance(names, list):
                out[kind] = sorted({str(n) for n in names})
    return out


def load_module(path) -> Module:
    """Load a module directory or ``.capability.json`` bundle (unverified)."""
    path = str(path)
    if os.path.isdir(path):
        manifest_path = os.path.join(path, MANIFEST_NAME)
        if not os.path.isfile(manifest_path):
            raise _err("R005", f"no {MANIFEST_NAME} in module directory {path}",
                       ["module cannot be identified or verified"],
                       f"Add {MANIFEST_NAME} (schema {SCHEMA}) beside "
                       f"{FRAGMENT_NAME}.")
        with open(manifest_path, "rb") as f:
            manifest = _read_json(f.read(), manifest_path)
        files = {}
        for entry in sorted(os.listdir(path)):
            full = os.path.join(path, entry)
            if entry == MANIFEST_NAME:
                continue
            if not os.path.isfile(full) or os.path.islink(full):
                raise _err("R005",
                           f"module {path} contains non-file entry {entry!r}",
                           ["nested or linked content cannot be hashed "
                            "into the SBOM manifest"],
                           "Keep a module flat: fragment.whole plus "
                           "optional regular files (e.g. README.md).")
            with open(full, "rb") as f:
                files[entry] = f.read()
        if FRAGMENT_NAME not in files:
            raise _err("R005", f"module {path} has no {FRAGMENT_NAME}",
                       ["there is no graph fragment to verify or expand"],
                       f"Add {FRAGMENT_NAME} with the capability's blocks.")
        fragment = files[FRAGMENT_NAME].decode("utf-8")
        return Module(path, manifest, fragment, files)
    if os.path.isfile(path):
        with open(path, "rb") as f:
            bundle = _read_json(f.read(), path)
        fragment = bundle.pop("fragment", None)
        if not isinstance(fragment, str):
            raise _err("R005", f"bundle {path} has no string 'fragment'",
                       ["there is no graph fragment to verify or expand"],
                       "Add \"fragment\": \"<.whole source>\" to the bundle.")
        files = {FRAGMENT_NAME: fragment.encode("utf-8")}
        return Module(path, bundle, fragment, files)
    raise _err("R001", f"module not found: {path}",
               ["nothing to verify, install or expand"],
               "Check the path, or publish the module first.")


def _read_json(raw, where):
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise _err("R005", f"{where} is not valid JSON: {exc}",
                   ["manifest cannot be read"],
                   "Fix the JSON; publish_local rewrites hashes/evidence.")
    if not isinstance(obj, dict):
        raise _err("R005", f"{where} must contain a JSON object",
                   ["manifest cannot be read"],
                   f"Use the {SCHEMA} manifest shape.")
    return obj


def _registry_entries(registry_dir):
    """[(name_hint, path)] for module dirs/bundles directly in a registry."""
    registry_dir = str(registry_dir)
    if not os.path.isdir(registry_dir):
        return []
    entries = []
    for entry in sorted(os.listdir(registry_dir)):
        full = os.path.join(registry_dir, entry)
        if os.path.isdir(full) and os.path.isfile(
                os.path.join(full, MANIFEST_NAME)):
            entries.append((entry, full))
        elif os.path.isfile(full) and entry.endswith(".capability.json"):
            entries.append((entry[:-len(".capability.json")], full))
    return entries


def find_module(registry_dir, name, version=None) -> Module:
    """Load ``name[@version]`` from a local registry directory."""
    candidates = []
    for _hint, path in _registry_entries(registry_dir):
        try:
            module = load_module(path)
        except RegistryError:
            continue  # broken entry: not a match; list/verify reports it
        if module.name == name:
            candidates.append(module)
    if not candidates:
        raise _err("R001",
                   f"module {name!r} not found in registry {registry_dir}",
                   ["the product cannot be expanded or checked"],
                   f"Publish or install {name!r} into {registry_dir} "
                   f"(see list_modules), or remove the `use {name}` line.")
    if version is not None:
        for module in candidates:
            if module.version == version:
                return module
        have = sorted({str(m.version) for m in candidates})
        raise _err("R001",
                   f"module {name!r} version {version} not in registry "
                   f"{registry_dir} (have: {', '.join(have)})",
                   ["expanding a different version than pinned would "
                    "silently change the product"],
                   f"Install {name}@{version}, or change the pin to a "
                   f"version that is present.")
    if len(candidates) > 1:
        versions = sorted({str(m.version) for m in candidates})
        raise _err("R007",
                   f"module {name!r} has multiple versions in "
                   f"{registry_dir} ({', '.join(versions)}) and no pin",
                   ["which capability the product gets would be ambiguous"],
                   f"Pin it: `use {name}@<version>`.")
    return candidates[0]


# ------------------------------------------------------------- validation

def _validate_manifest(module: Module):
    """Structural manifest + contract checks. Returns diagnostic list."""
    diags = []

    def add(code, message, repair):
        diags.append({"code": code, "severity": "error", "node": None,
                      "line": None, "message": message,
                      "impact": ["module cannot be trusted or expanded"],
                      "repair": repair})

    m = module.manifest
    if m.get("schema") != SCHEMA:
        add("R005", f"manifest schema {m.get('schema')!r} != {SCHEMA!r}",
            f"Set \"schema\": \"{SCHEMA}\".")
    if not _NAME_RE.match(str(m.get("name") or "")):
        add("R005", f"manifest name {m.get('name')!r} must match "
                    f"[a-z][a-z0-9-]* (it is the `use` name)",
            "Rename the module to lowercase-with-hyphens.")
    if not _VERSION_RE.match(str(m.get("version") or "")):
        add("R005", f"manifest version {m.get('version')!r} must be "
                    f"MAJOR.MINOR.PATCH",
            "Set a semantic version, e.g. \"1.0.0\".")
    for field in ("author", "license"):
        if not str(m.get(field) or "").strip():
            add("R005", f"manifest missing {field!r} (SBOM provenance)",
                f"Declare {field} in manifest.json.")
    if not isinstance(m.get("dependencies"), list):
        add("R005", "manifest dependencies must be a list (possibly empty)",
            "Use \"dependencies\": [{\"name\": ..., \"version\": ...}].")
    for dep in module.dependencies:
        if not _NAME_RE.match(str(dep["name"] or "")):
            add("R005", f"dependency {dep!r} has no valid module name",
                "Dependencies are {\"name\": ..., \"version\": ...}.")
        elif dep["version"] is not None:
            from .evolution import parse_requirement, EvolutionError
            try:
                parse_requirement(f"{dep['name']}@{dep['version']}")
            except EvolutionError:
                add("R005", f"dependency {dep['name']!r} version "
                            f"{dep['version']!r} is not a valid version "
                            "or range (e.g. 1.0.0, ^1.0.0, >=1.0.0,<2.0.0)",
                    "Use an exact version or a valid semver range.")
    contracts = m.get("contracts")
    if not isinstance(contracts, dict) or not isinstance(
            contracts.get("provides"), dict) or not isinstance(
            contracts.get("requires"), dict):
        add("R005", "manifest contracts must declare provides and requires "
                    "objects (possibly empty)",
            "Declare contracts.provides/requires explicitly; defaults "
            "do not compile.")
        return diags
    for side in ("provides", "requires"):
        for kind, names in _normalise_contract(contracts[side]).items():
            if kind not in _SINGULAR:
                add("R005", f"contracts.{side} kind {kind!r} is not a "
                            f"plural Whole kind {sorted(_SINGULAR)}",
                    "Use plural kind keys, e.g. \"operations\".")
            if side == "requires" and kind not in _REQUIRES_KINDS:
                add("R005", f"contracts.requires kind {kind!r} unsupported; "
                            f"only {list(_REQUIRES_KINDS)} can be required "
                            f"of a host",
                    "Provide it in the fragment or via a dependency "
                    "module instead.")
            for name in names:
                if not _NODE_NAME_RE.match(name):
                    add("R005", f"contracts.{side}.{kind} name {name!r} "
                                f"is not a PascalCase node name",
                        "Node names are PascalCase, e.g. BookHaircut.")
    # Fragment must parse, hold no product/unknown/use, match provides.
    for lineno, line in enumerate(module.fragment.splitlines(), 1):
        if re.match(r"^\s*use\b", line):
            add("R005", f"fragment line {lineno} uses `use`; fragments "
                        f"declare dependencies in the manifest instead",
                "Move it to manifest dependencies.")
            break
    try:
        graph = parse(module.fragment)
    except ParseError as exc:
        add("R005", f"fragment does not parse: {exc.message} "
                    f"(line {exc.line})",
            "Fix the fragment to the canonical .whole form.")
        return diags
    actual = {}
    for node in graph["nodes"]:
        if node["kind"] in ("product", "unknown"):
            add("R005", f"fragment contains {node['kind']} {node['name']}; "
                        f"a capability is neither a whole product nor an "
                        f"open question",
                "Remove it; the host owns product scope and unknowns.")
        actual.setdefault(_PLURAL[node["kind"]], []).append(node["name"])
    actual = {k: sorted(v) for k, v in actual.items()}
    declared = {k: v for k, v in module.provides.items() if v}
    if actual != declared:
        add("R005", f"contracts.provides {declared} does not exactly "
                    f"match fragment nodes {actual}",
            "List every fragment node under contracts.provides, by "
            "plural kind; publish refuses a lying contract.")
    return diags


def _check_hashes(module: Module):
    """File hashes, unlisted files, provenance. Returns diagnostic list."""
    diags = []

    def add(message, repair):
        diags.append({"code": "R004", "severity": "error", "node": None,
                      "line": None, "message": message,
                      "impact": ["module contents differ from what was "
                                 "published and verified"],
                      "repair": repair})

    listed = module.manifest.get("files")
    if not isinstance(listed, list) or not listed:
        add("manifest has no files[] SBOM entries",
            "Re-publish with publish_local to record file hashes.")
        listed = []
    seen = set()
    for entry in listed:
        if not isinstance(entry, dict):
            add(f"files[] entry {entry!r} is not an object",
                "Re-publish with publish_local.")
            continue
        rel = str(entry.get("path") or "")
        if rel in seen or rel.startswith("/") or ".." in rel.split("/"):
            add(f"files[] path {rel!r} is duplicated or escapes the module",
                "Re-publish with publish_local.")
            continue
        seen.add(rel)
        data = module.files.get(rel)
        if data is None:
            add(f"listed file {rel!r} is missing from the module",
                "Restore the published file or re-publish.")
        elif entry.get("sha256") != _sha256(data) or \
                entry.get("bytes") != len(data):
            add(f"file {rel!r} hash mismatch: content was changed after "
                f"publishing (tampered or stale)",
                "Restore the published bytes, or bump the version and "
                "re-publish deliberately.")
    for rel in sorted(set(module.files) - seen):
        add(f"file {rel!r} is present but not in manifest files[]",
            "Remove it, or re-publish so it is hashed into the SBOM.")
    provenance = module.manifest.get("provenance") or {}
    expected = content_hash(module.fragment.encode("utf-8"), module.manifest)
    if provenance.get("algorithm") != "sha256" or \
            provenance.get("content_hash") != expected:
        add("provenance content_hash mismatch: fragment or manifest was "
            "changed after publishing",
            "Restore the published module, or bump the version and "
            "re-publish deliberately.")
    return diags


# ------------------------------------------------------------ host + gate

def _free_name(base, taken):
    name, n = base, 2
    while name in taken:
        name, n = f"{base}{n}", n + 1
    return name


def host_wrap(module: Module, dependency_modules=()) -> str:
    """Wrap a fragment (+ dependencies) in a synthetic host product.

    The host supplies stubs only for declared ``requires`` (union over
    the module and its dependencies, minus anything provided), plus a
    product/journey/design/surface so checker and simulator can judge
    the fragment as part of a whole product.
    """
    modules = list(dependency_modules) + [module]
    provided = {}
    for mod in modules:
        for kind, names in mod.provides.items():
            provided.setdefault(kind, set()).update(names)
    required = {}
    for mod in modules:
        for kind, names in mod.requires.items():
            required.setdefault(kind, set()).update(names)
    for kind in required:
        required[kind] -= provided.get(kind, set())
    taken = {name for names in provided.values() for name in names}
    taken |= {name for names in required.values() for name in names}
    product = _free_name("RegistryHost", taken)
    journey = _free_name("RegistryHostJourney", taken)
    design = _free_name("RegistryHostDesign", taken)
    surface = _free_name("RegistryHostSurface", taken)
    actors = sorted(required.get("actors", set()) | provided.get("actors", set()))
    stub_actor = actors[0] if actors else None

    lines = [
        "# Synthetic host generated by whole.registry.host_wrap; "
        "not a product.",
        f"product {product} {{",
        '  outcome: "Host product that exercises one capability module."',
        "  targets: [web, agent_mcp]",
        "}",
        "",
    ]
    for name in sorted(required.get("actors", set())):
        lines.append(f"actor {name}")
    for name in sorted(required.get("policies", set())):
        lines += [f"policy {name} {{",
                  f'  rule: "host-provided {name} policy; the host '
                  f'product owns its rule"',
                  "}"]
    for name in sorted(required.get("entities", set())):
        lines += [f"entity {name} {{",
                  "  fields: [name, status]",
                  "  lifecycle: [active, archived]",
                  '  invariant: "name is unique in the host"',
                  '  privacy: "visible to the host actors only"',
                  "}"]
    for name in sorted(required.get("operations", set())):
        lines += [f"operation {name} {{",
                  f"  actor: {stub_actor or 'RegistryHostActor'}",
                  "  input: [reference]",
                  f'  effect: "record {name} as an audited host event"',
                  f'  failure: "{name}Failed: explain and offer a retry"',
                  '  offline: "queue and reconcile on reconnect"',
                  "}"]
    if required.get("operations") and not stub_actor:
        lines.append("actor RegistryHostActor")
    for mod in modules:
        lines += ["", f"# --- capability {mod.name}@{mod.version} ---",
                  mod.fragment.rstrip()]
    operations = []
    for mod in modules:
        for name in mod.provides.get("operations", []):
            if name not in operations:
                operations.append(name)
    steps = operations or ["open_registry_host"]
    lines += [
        "",
        f"journey {journey} {{",
        f"  steps: [{', '.join(steps)}]",
        '  empty: "nothing here yet: offer the first step, never a dead end"',
        '  error: "step failed: keep the work, offer a retry"',
        '  offline: "queue on device and reconcile on reconnect"',
        "}",
        f"design {design} {{",
        '  palette: "white ground, ink text, one green accent; bright"',
        '  type: "one grotesque for headlines, one sans for body"',
        '  voice: "direct and exact; every label says what happens next"',
        '  motion: "fast and physical; confirmation lands with weight"',
        '  background: "#FFFFFF"',
        '  ink: "#111111"',
        '  accent: "#1F7A44"',
        '  font: "Inter, system-ui, sans-serif"',
        "}",
        f"surface {surface} {{",
        f"  journeys: [{journey}]",
        f"  design: {design}",
        "}",
        "",
    ]
    return "\n".join(lines)


def _gate(module: Module, dependency_modules=()):
    """Checker + simulator on the host-wrapped fragment.

    Returns (evidence, diagnostics).  Gate passes iff 0 checker errors
    and every simulator scenario passes (and at least one ran).
    """
    source = host_wrap(module, dependency_modules)
    try:
        graph = parse(source)
    except ParseError as exc:
        diag = exc.diagnostic()
        diag["code"] = "R006"
        return None, [diag]
    diags = check(graph)
    errs = _checker_errors(diags)
    evidence = {
        "checker": {"errors": len(errs),
                    "warnings": len(diags) - len(errs),
                    "codes": sorted({d["code"] for d in diags})},
        "simulator": {"passed": 0, "total": 0},
        "host": HOST_VERSION,
    }
    if errs:
        return evidence, [dict(d, code="R006",
                               message=f"host-wrapped checker {d['code']}: "
                                       f"{d['message']}")
                          for d in errs]
    results = simulate(graph)
    if isinstance(results, dict):
        results = results.get("results") or []
    passed = sum(1 for r in results if r.get("passed"))
    evidence["simulator"] = {"passed": passed, "total": len(results)}
    if not results or passed != len(results):
        failed = [r for r in results if not r.get("passed")]
        return evidence, [{
            "code": "R006", "severity": "error", "node": None, "line": None,
            "message": f"simulator failed {len(failed)}/{len(results)} "
                       f"host scenario(s): "
                       + "; ".join(str(r.get("scenario")) for r in failed),
            "impact": ["capability does not behave as declared"],
            "repair": "Fix the fragment until every host scenario passes; "
                      "details: " + "; ".join(
                          f"{r.get('scenario')}: {r.get('detail')}"
                          for r in failed),
        }]
    return evidence, []


def _resolve_dependencies(module, registry_dir, seen):
    """Verified dependency modules, depth-first, cycle-checked."""
    resolved = []
    for dep in module.dependencies:
        key = (dep["name"], dep["version"])
        if dep["name"] in seen:
            raise _err("R007",
                       f"dependency cycle through {dep['name']!r} "
                       f"(chain: {' -> '.join(seen + [dep['name']])})",
                       ["capabilities cannot be ordered or expanded"],
                       "Break the cycle; dependencies form a DAG.")
        if registry_dir is None:
            raise _err("R001",
                       f"module {module.name!r} depends on "
                       f"{dep['name']!r} but no registry_dir was given",
                       ["dependency cannot be resolved or verified"],
                       "Pass registry_dir containing the dependency.")
        dep_module = find_module(registry_dir, dep["name"], dep["version"])
        report = _verify(dep_module, registry_dir, seen + [dep["name"]])
        if not report["ok"]:
            raise _gate_error(dep_module, report)
        for sub in report["_dependencies"]:
            if (sub.name, sub.version) not in {
                    (m.name, m.version) for m in resolved}:
                resolved.append(sub)
        if key not in {(m.name, m.version) for m in resolved}:
            resolved.append(dep_module)
    return resolved


def _gate_error(module, report):
    err = RegistryError(
        report["diagnostics"][0]["code"] if report["diagnostics"] else "R006",
        f"module {module.name}@{module.version} failed verification: "
        + "; ".join(d["message"] for d in report["diagnostics"]),
        ["unverified capabilities are never listed, installed or expanded"],
        report["diagnostics"][0]["repair"] if report["diagnostics"]
        else "Fix the module and re-publish.")
    err.diagnostics = report["diagnostics"]
    return err


def _verify(module: Module, registry_dir, seen=(), signing_key=None):
    diags = _validate_manifest(module) + _check_hashes(module)
    if signing_key:
        from .security import verify_manifest
        if not verify_manifest(module.manifest, signing_key):
            diags = diags + [{
                "code": "R004", "severity": "error", "node": None,
                "line": None,
                "message": "manifest signature missing or invalid: "
                           "signed module was tampered with or signed "
                           "with a different key",
                "impact": ["module contents are not the signed release"],
                "repair": "Restore the signed module, or re-publish "
                          "and re-sign deliberately with the right key.",
            }]
    report = {
        "ok": False, "name": module.name, "version": module.version,
        "path": module.path, "diagnostics": diags, "evidence": None,
        "_dependencies": [],
    }
    if diags:
        return report
    try:
        deps = _resolve_dependencies(module, registry_dir, list(seen))
    except RegistryError as exc:
        report["diagnostics"] = exc.diagnostics
        return report
    report["_dependencies"] = deps
    # Collision between module and its dependencies is a gate failure.
    owner = {}
    collisions = []
    for mod in deps + [module]:
        for node_id in sorted(mod.provided_ids()):
            if node_id in owner:
                collisions.append(
                    f"{node_id} provided by both {owner[node_id]} and "
                    f"{mod.name}@{mod.version}")
            owner[node_id] = f"{mod.name}@{mod.version}"
    if collisions:
        report["diagnostics"] = [{
            "code": "R002", "severity": "error", "node": None, "line": None,
            "message": "name collision: " + "; ".join(sorted(collisions)),
            "impact": ["ambiguous references everywhere"],
            "repair": "Rename one side; collisions are never overridden.",
        }]
        return report
    evidence, gate_diags = _gate(module, deps)
    report["evidence"] = evidence
    # Recorded evidence must claim a pass; the content hash proves it is
    # the evidence recorded at publish time, and the fresh gate above
    # proves the module still passes under today's checker/simulator
    # (exact counts may legitimately drift as those evolve).
    recorded = module.manifest.get("evidence") or {}
    rec_checker = recorded.get("checker") or {}
    rec_sim = recorded.get("simulator") or {}
    if not gate_diags and not (
            rec_checker.get("errors") == 0
            and isinstance(rec_sim.get("total"), int)
            and rec_sim.get("total", 0) > 0
            and rec_sim.get("passed") == rec_sim.get("total")):
        gate_diags = [{
            "code": "R004", "severity": "error", "node": None, "line": None,
            "message": f"recorded evidence {recorded!r} does not claim "
                       f"0 checker errors and a full simulator pass",
            "impact": ["published evidence does not describe a verified "
                       "module"],
            "repair": "Re-publish with publish_local to record fresh "
                      "checker/simulator evidence.",
        }]
    report["diagnostics"] = gate_diags
    report["ok"] = not gate_diags
    return report


def verify_module(path_or_name, registry_dir=None,
                  signing_key=None) -> dict:
    """Verify a module; returns a report, never raises for a bad module.

    ``path_or_name`` is a module directory/bundle path, or a module
    name resolved inside ``registry_dir``.  Dependencies resolve from
    ``registry_dir`` (default: the module's parent directory).
    Report: ``{ok, name, version, path, diagnostics, evidence}``.
    """
    try:
        if registry_dir is not None and not os.path.exists(str(path_or_name)):
            module = find_module(registry_dir, str(path_or_name))
        else:
            module = load_module(path_or_name)
            if registry_dir is None:
                registry_dir = os.path.dirname(
                    os.path.abspath(module.path))
    except RegistryError as exc:
        return {"ok": False, "name": None, "version": None,
                "path": str(path_or_name), "diagnostics": exc.diagnostics,
                "evidence": None}
    report = _verify(module, registry_dir, signing_key=signing_key)
    report.pop("_dependencies", None)
    return report


def sbom_report(path_or_name, registry_dir=None, signing_key=None,
                verify=True) -> dict:
    """Structured SBOM/provenance/signature summary for one module.

    Recomputes every file hash and the provenance content hash from
    the bytes on disk (never trusting the manifest's own claims), and
    reports signature state honestly: ``verified`` is True/False when
    a key is supplied, None when no key was supplied to check with.
    With ``verify=True`` (default) the full checker/simulator gate
    also runs and ``verified`` is its verdict.
    """
    if registry_dir is not None and not os.path.exists(str(path_or_name)):
        module = find_module(registry_dir, str(path_or_name))
    else:
        module = load_module(path_or_name)
        if registry_dir is None:
            registry_dir = os.path.dirname(os.path.abspath(module.path))
    manifest = module.manifest
    files = []
    listed = {str(e.get("path")): e for e in manifest.get("files") or []
              if isinstance(e, dict)}
    for rel in sorted(set(listed) | set(module.files)):
        data = module.files.get(rel)
        entry = listed.get(rel) or {}
        files.append({
            "path": rel,
            "sha256": entry.get("sha256"),
            "bytes": entry.get("bytes"),
            "ok": data is not None
                  and entry.get("sha256") == _sha256(data)
                  and entry.get("bytes") == len(data),
        })
    provenance = manifest.get("provenance") or {}
    expected_hash = content_hash(module.fragment.encode("utf-8"), manifest)
    signature_present = isinstance(manifest.get("signature"), str) \
        and bool(manifest.get("signature"))
    if signing_key:
        from .security import verify_manifest
        signature_verified = verify_manifest(manifest, signing_key)
    else:
        signature_verified = None
    report = {
        "name": module.name, "version": module.version,
        "author": manifest.get("author"),
        "license": manifest.get("license"),
        "description": manifest.get("description"),
        "dependencies": module.dependencies,
        "contracts": manifest.get("contracts"),
        "files": files,
        "files_ok": bool(files) and all(f["ok"] for f in files),
        "provenance": {
            "algorithm": provenance.get("algorithm"),
            "content_hash": provenance.get("content_hash"),
            "ok": provenance.get("algorithm") == "sha256"
                  and provenance.get("content_hash") == expected_hash,
        },
        "signature": {"present": signature_present,
                      "verified": signature_verified,
                      "scheme": "hmac-sha256 (symmetric)"},
        "evidence": manifest.get("evidence"),
        "verified": None, "diagnostics": [],
    }
    if verify:
        gate = verify_module(module.path, registry_dir=registry_dir,
                             signing_key=signing_key)
        report["verified"] = gate["ok"]
        report["diagnostics"] = gate["diagnostics"]
        report["evidence"] = gate["evidence"] or report["evidence"]
    return report


# ------------------------------------------------------- publish / install

def _finalise_manifest(module: Module, evidence,
                       signing_key=None) -> dict:
    manifest = {k: v for k, v in module.manifest.items()
                if k not in ("files", "evidence", "provenance",
                             "fragment", "signature")}
    manifest["files"] = [
        {"path": rel, "sha256": _sha256(data), "bytes": len(data)}
        for rel, data in sorted(module.files.items())]
    manifest["evidence"] = evidence
    manifest["provenance"] = {
        "algorithm": "sha256",
        "content_hash": content_hash(
            module.fragment.encode("utf-8"), manifest),
        "covers": "fragment.whole bytes + NUL + canonical JSON of "
                  "manifest without provenance",
    }
    if signing_key:
        from .security import sign_manifest
        manifest = sign_manifest(manifest, signing_key)
    return manifest


def _write_module(module: Module, manifest, dest_dir):
    """Write module directory dest_dir atomically-ish (temp + rename)."""
    parent = os.path.dirname(os.path.abspath(dest_dir)) or "."
    os.makedirs(parent, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix=".whole-registry-", dir=parent)
    try:
        for rel, data in sorted(module.files.items()):
            with open(os.path.join(tmp, rel), "wb") as f:
                f.write(data)
        with open(os.path.join(tmp, MANIFEST_NAME), "w",
                  encoding="utf-8") as f:
            json.dump(manifest, f, indent=2, sort_keys=True,
                      ensure_ascii=False)
            f.write("\n")
        if os.path.isdir(dest_dir):
            shutil.rmtree(dest_dir)
        elif os.path.exists(dest_dir):
            os.remove(dest_dir)
        os.rename(tmp, dest_dir)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def _dest_for(registry_dir, name, version):
    """Canonical dest: <registry>/<name>, or <name>@<version> if the
    plain slot already holds a different version."""
    plain = os.path.join(str(registry_dir), name)
    if os.path.isdir(plain) and os.path.isfile(
            os.path.join(plain, MANIFEST_NAME)):
        try:
            existing = load_module(plain)
        except RegistryError:
            existing = None
        if existing is not None and existing.version != version:
            return os.path.join(str(registry_dir), f"{name}@{version}")
    return plain


def publish_local(source_path, registry_dir, overwrite=False,
                  signing_key=None) -> dict:
    """Verify-gate and publish a module into a local registry.

    Source is a module directory (manifest may omit files/evidence/
    provenance; they are computed) or a ``.capability.json`` bundle.
    Dependencies must already be published in ``registry_dir``.
    Nothing is written unless the gate passes.  Refuses to replace an
    existing same name+version unless ``overwrite=True`` (publishing
    in place, source inside the registry, needs overwrite=True).
    Returns the final manifest.
    """
    module = load_module(source_path)
    diags = _validate_manifest(module)
    if diags:
        err = RegistryError(diags[0]["code"],
                            f"cannot publish {source_path}: "
                            + "; ".join(d["message"] for d in diags),
                            ["invalid modules never enter the registry"],
                            diags[0]["repair"])
        err.diagnostics = diags
        raise err
    deps = _resolve_dependencies(module, registry_dir, [module.name])
    evidence, gate_diags = _gate(module, deps)
    if gate_diags:
        err = RegistryError(
            "R006",
            f"cannot publish {module.name}@{module.version}: "
            "verification gate failed: "
            + "; ".join(d["message"] for d in gate_diags),
            ["unverified capabilities never enter the registry"],
            gate_diags[0]["repair"])
        err.diagnostics = gate_diags
        raise err
    manifest = _finalise_manifest(module, evidence,
                                  signing_key=signing_key)
    dest = _dest_for(registry_dir, module.name, module.version)
    if os.path.exists(dest) and not overwrite:
        raise _err("R007",
                   f"{module.name}@{module.version} already exists at "
                   f"{dest}",
                   ["replacing a published capability in place would "
                    "break its provenance for existing users"],
                   "Bump the version, or pass overwrite=True deliberately.")
    _write_module(module, manifest, dest)
    return manifest


def install(name, registry_dir, dest_dir, version=None,
            overwrite=False, signing_key=None, min_version=None,
            pinned_content_hash=None) -> str:
    """Install a verified module (and its dependencies) into dest_dir.

    ``dest_dir`` is another local registry (e.g. a project's
    ``registry/``) that :func:`expand_use` then reads.  The source
    module must pass the full verification gate first.  Re-installing
    identical bytes is a no-op; different bytes under the same
    name+version refuse unless ``overwrite=True``.  ``min_version``
    is a consumer rollback floor and ``pinned_content_hash`` pins the
    exact provenance hash (see :func:`check_rollback`).  Returns the
    installed module directory path.
    """
    module = find_module(registry_dir, name, version)
    check_rollback(
        name, module.version, floor_version=min_version,
        pinned_content_hash=pinned_content_hash,
        candidate_content_hash=(module.manifest.get("provenance")
                                or {}).get("content_hash"))
    report = _verify(module, registry_dir, signing_key=signing_key)
    if not report["ok"]:
        raise _gate_error(module, report)
    for dep in report["_dependencies"]:
        install(dep.name, registry_dir, dest_dir, version=dep.version,
                overwrite=overwrite, signing_key=signing_key)
    dest = _dest_for(dest_dir, module.name, module.version)
    if os.path.isdir(dest):
        try:
            existing = load_module(dest)
            same = (existing.manifest == module.manifest
                    and existing.files == module.files)
        except RegistryError:
            same = False
        if same:
            return dest
        if not overwrite:
            raise _err("R007",
                       f"{module.name}@{module.version} already installed "
                       f"at {dest} with different contents",
                       ["silently swapping a capability changes the "
                        "product under the same version"],
                       "Pass overwrite=True deliberately, or remove "
                       f"{dest} first.")
    _write_module(module, module.manifest, dest)
    return dest


def list_modules(registry_dir, include_unverified=False) -> list:
    """List registry modules, sorted by (name, version).

    By default only modules passing the full verification gate are
    listed.  ``include_unverified=True`` also returns broken/tampered
    entries with ``verified: False`` and their diagnostics, for repair.
    Each entry: name, version, description, author, license, provides,
    requires, dependencies, path, verified, evidence, diagnostics.
    """
    entries = []
    for _hint, path in _registry_entries(registry_dir):
        report = verify_module(path, registry_dir=registry_dir)
        try:
            module = load_module(path)
            manifest = module.manifest
        except RegistryError:
            manifest = {}
        entry = {
            "name": manifest.get("name"), "version": manifest.get("version"),
            "description": manifest.get("description"),
            "author": manifest.get("author"),
            "license": manifest.get("license"),
            "provides": _normalise_contract(
                (manifest.get("contracts") or {}).get("provides")),
            "requires": _normalise_contract(
                (manifest.get("contracts") or {}).get("requires")),
            "dependencies": manifest.get("dependencies") or [],
            "path": path, "verified": report["ok"],
            "evidence": report["evidence"],
            "diagnostics": report["diagnostics"],
        }
        if report["ok"] or include_unverified:
            entries.append(entry)
    entries.sort(key=lambda e: (str(e["name"]), str(e["version"])))
    return entries


# ---------------------------------------------------------------- expansion

def expand_use(source: str, registry_dir, verify=True) -> str:
    """Expand ``use name[@version]`` lines into capability fragments.

    Returns graph-ready ``.whole`` source with each use line replaced
    by a provenance comment plus the fragment (dependencies first).
    Raises :class:`RegistryError`: R001 missing module/version, R002
    collision with the host or another module, R003 requirement the
    host/other modules do not satisfy, R004/R006 module fails
    verification (when ``verify=True``, the default), R007 duplicate
    explicit use or dependency cycle, R008 malformed use line.
    Source with no use lines is returned unchanged.
    """
    lines = source.splitlines()
    uses = []          # (lineno, name, version)
    depth = 0
    for lineno, line in enumerate(lines, 1):
        stripped = line.strip()
        if depth == 0 and re.match(r"^use\b", stripped):
            match = _USE_RE.match(stripped)
            if not match:
                raise _err("R008",
                           f"line {lineno}: malformed use line "
                           f"{stripped!r}; expected `use name` or "
                           f"`use name@MAJOR.MINOR.PATCH`",
                           ["the capability cannot be resolved"],
                           "Write e.g. `use booking` or "
                           "`use payments@1.0.0` on its own line.",
                           line=lineno)
            uses.append((lineno, match.group(1), match.group(2)))
            continue
        if depth > 0 and re.match(r"^use\b", stripped):
            raise _err("R008",
                       f"line {lineno}: `use` inside a block; use lines "
                       f"are top-level only",
                       ["the capability cannot be resolved"],
                       "Move the use line outside any block.", line=lineno)
        if stripped and not stripped.startswith(("#", "//")):
            depth += stripped.count("{") - stripped.count("}")
            depth = max(depth, 0)
    if not uses:
        return source
    seen_explicit = set()
    for lineno, name, version in uses:
        if name in seen_explicit:
            raise _err("R007",
                       f"line {lineno}: duplicate `use {name}`",
                       ["expanding twice would collide with itself"],
                       f"Keep one `use {name}` line.", line=lineno)
        seen_explicit.add(name)

    # Resolve modules depth-first (dependencies before dependents).
    ordered = []       # Module, in expansion order
    by_name = {}

    def add(module, chain):
        if module.name in chain:
            raise _err("R007",
                       "dependency cycle: "
                       + " -> ".join(chain + [module.name]),
                       ["capabilities cannot be ordered or expanded"],
                       "Break the cycle; dependencies form a DAG.")
        existing = by_name.get(module.name)
        if existing is not None:
            if existing.version != module.version:
                raise _err("R007",
                           f"module {module.name!r} needed at both "
                           f"{existing.version} and {module.version}",
                           ["one product cannot expand two versions of "
                            "one capability"],
                           "Align the pins/dependencies on one version.")
            return
        by_name[module.name] = module
        for dep in module.dependencies:
            add(find_module(registry_dir, dep["name"], dep["version"]),
                chain + [module.name])
        ordered.append(module)

    roots = {}
    for _lineno, name, version in uses:
        module = find_module(registry_dir, name, version)
        roots[name] = module
        add(module, [])

    if verify:
        for module in ordered:
            report = _verify(module, registry_dir)
            if not report["ok"]:
                raise _gate_error(module, report)

    # Host nodes (use lines stripped) for collision/requirement checks.
    use_lines = {lineno for lineno, _n, _v in uses}
    host_source = "\n".join(
        "" if i in use_lines else line
        for i, line in enumerate(lines, 1))
    try:
        host_graph = parse(host_source)
    except ParseError as exc:
        err = RegistryError("R008",
                            f"host source does not parse once use lines "
                            f"are removed: {exc.message} (line {exc.line})",
                            ["expansion cannot be checked for collisions"],
                            "Fix the host .whole source first.",
                            line=exc.line)
        raise err
    host_ids = {n["id"] for n in host_graph["nodes"]}
    owner = {node_id: "the host product" for node_id in host_ids}
    collisions = []
    for module in ordered:
        for node_id in sorted(module.provided_ids()):
            if node_id in owner:
                collisions.append(
                    f"{node_id} from {module.name}@{module.version} "
                    f"collides with {owner[node_id]}")
            else:
                owner[node_id] = f"{module.name}@{module.version}"
    if collisions:
        raise _err("R002",
                   "name collision on expansion: "
                   + "; ".join(sorted(collisions)),
                   ["ambiguous references everywhere; silent override "
                    "would change the product's meaning"],
                   "Rename the host node, or drop one of the modules; "
                   "collisions are never merged automatically.")

    provided = {}
    for module in ordered:
        for kind, names in module.provides.items():
            provided.setdefault(kind, set()).update(names)
    host_by_kind = {}
    for node in host_graph["nodes"]:
        host_by_kind.setdefault(_PLURAL[node["kind"]], set()).add(node["name"])
    unsatisfied = []
    for module in ordered:
        for kind, names in sorted(module.requires.items()):
            have = provided.get(kind, set()) | host_by_kind.get(kind, set())
            for name in names:
                if name not in have:
                    unsatisfied.append(
                        f"{module.name}@{module.version} requires "
                        f"{_SINGULAR[kind]} {name}")
    if unsatisfied:
        raise _err("R003",
                   "unsatisfied capability requirement(s): "
                   + "; ".join(sorted(unsatisfied)),
                   ["the expanded product would reference actors/"
                    "policies/entities/operations nobody declares"],
                   "Declare the required node in the host product "
                   "(e.g. `actor Customer`, `policy Money { ... }`), "
                   "or `use` a module that provides it.")

    # Splice: each root use line expands to its not-yet-emitted subtree.
    emitted = set()

    def subtree(module):
        parts = []
        for dep in module.dependencies:
            parts.extend(subtree(by_name[dep["name"]]))
        if module.name not in emitted:
            emitted.add(module.name)
            digest = (module.manifest.get("provenance") or {}).get(
                "content_hash", "unverified")
            parts.append(
                f"# --- use {module.name}@{module.version} "
                f"(sha256:{digest}) ---")
            parts.append(module.fragment.rstrip())
            parts.append(f"# --- end use {module.name} ---")
        return parts

    out = []
    for lineno, line in enumerate(lines, 1):
        match = next((u for u in uses if u[0] == lineno), None)
        if match is None:
            out.append(line)
        else:
            parts = subtree(roots[match[1]])
            out.extend(parts if parts else
                       [f"# use {match[1]} already expanded above"])
    return "\n".join(out) + ("\n" if source.endswith("\n") else "")


def expand_file(path, registry_dir, verify=True) -> str:
    """Read a .whole file and expand its use lines (see expand_use)."""
    with open(path, encoding="utf-8") as f:
        return expand_use(f.read(), registry_dir, verify=verify)


__all__ = [
    "SCHEMA", "HOST_VERSION", "RESERVED_NAMES", "MIN_NAME_LENGTH",
    "MAX_NAME_LENGTH", "Module", "RegistryError", "content_hash",
    "parse_version", "compare_versions", "typosquat_warnings",
    "validate_module_name", "check_rollback", "sbom_report",
    "load_module", "find_module", "host_wrap", "verify_module",
    "publish_local", "install", "list_modules", "expand_use",
    "expand_file",
]
