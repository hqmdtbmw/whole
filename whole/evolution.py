"""Evolution (v0.5 lane): dependency resolution, graph diff, data migration.

Three cooperating pieces, zero-dependency stdlib, local only:

1. **Dependency resolution** over capability-module manifests.
   A requirement is ``name``, ``name@1.0.0`` (exact pin),
   ``name@>=1.0.0,<2.0.0`` (comma = AND), ``name@^1.2.0`` (compatible:
   ``>=1.2.0 <2.0.0``; ``^0.2.0`` is ``<0.3.0``, ``^0.0.3`` is ``<0.0.4``),
   ``name@~1.2.0`` (``>=1.2.0 <1.3.0``), ``name@1.x`` / ``name@1.2.x`` /
   ``name@*`` (wildcards), or ``!=``/``>``/``<=`` clauses.  A bare partial
   version (``1``, ``1.2``) means that release line.  Manifests declare
   dependencies in the registry shape ``"dependencies": [{"name": ...,
   "version": <spec>}]`` (a list-valued ``"requires"`` of the same shape,
   or ``"name@spec"`` strings, are also accepted).  Resolution is a
   deterministic backtracking search, highest satisfying version first,
   so a version whose own dependencies conflict or cycle is skipped in
   favour of an older one that resolves.  Failures are structured
   :class:`EvolutionError` diagnostics (checker-shaped
   ``{code, severity, node, line, message, impact, repair}`` plus a
   ``details`` dict): EV001 missing module/version, EV002 incompatible
   requirements (conflict), EV003 dependency cycle, EV004 invalid
   spec/manifest/hint, EV005 hosted fetch/install failure, EV006
   migration refused, EV008 rollback with no snapshot.

   :func:`fetch_plan` turns a resolution into ordered fetch/skip/replace
   steps (dependencies first).  :func:`install_from_hosted` lists a
   hosted registry (``whole.hosted.registry_list_http``), resolves
   against that catalog, and installs in dependency order via
   ``registry_install_http`` -- order matters, because the hosted
   install verifies each module against what is already in the
   destination registry.  ``list_fn``/``install_fn`` are injectable for
   fake transports in tests.  Known hosted limit: the hosted endpoint
   serves one version per name (no ``?version=`` selector), so a
   resolution needing a version the hosted list does not offer is
   EV005, never a silent substitution.

2. **Graph diff** between two ``.whole`` versions (:func:`diff_graphs` /
   :func:`diff_sources`): nodes added/removed/changed, per-entity field
   add/remove/rename/type/modifier changes, lifecycle state
   add/remove/remap/order changes, operation changes, and a structured
   ``breaking_changes`` list.

   Field-rename heuristic (documented, deliberately conservative):
   a removed field and an added field on the same entity are paired
   only if their declared types do not conflict (both typed and
   different = ineligible) and a score reaches 0.55, where
   ``score = 0.45 * name_similarity`` (difflib ratio)
   ``+ 0.30`` if both typed with the same type (``+0.10`` if both
   untyped) ``+ 0.25`` for the same field position (decaying with
   distance) ``+ 0.10`` if one name contains the other as a token.
   A pair is ineligible outright when name similarity is below 0.35
   with no shared token (same type + same position alone is just a
   replaced field, not a rename).  Pairing is greedy
   best-score-first, one-to-one, deterministic
   tie-break by name.  This can still false-positive (``note`` ->
   ``notes`` when the author meant drop+add), so an explicit hint
   always wins and is validated: ``rename_hints={"Booking":
   {"phone": "contact_phone"}}`` (also ``"entity:Booking"`` keys or
   ``["Booking.phone->contact_phone"]``).  Lifecycle state renames are
   only auto-detected at similarity >= 0.8 in the same/adjacent
   position (``cancelled`` -> ``canceled``); anything else needs an
   explicit ``state_remap={"Booking": {"requested": "pending"}}``
   (or a flat ``{"requested": "pending"}`` for every entity).

3. **Generated data migration** (:func:`build_migration` ->
   :class:`Migration`): an executable plan applying field add (with a
   default), field remove, field rename, and lifecycle state remap to
   record dicts (``{Entity: [record, ...]}`` or runtime
   ``list_records`` rows) and to the runtime SQLite store
   (``records(entity, id, data_json, created_at)``) in one transaction
   with a pre-migration snapshot and an applied-migration marker, so
   re-running is a safe no-op (``already_applied``) and
   :meth:`Migration.rollback_sqlite` restores the snapshot exactly.
   Record-dict application is idempotent by construction (renames move
   only when the old key is present, adds use setdefault, state remap
   targets may not themselves be remap sources -- chained remaps are
   refused at build time, split them into two migrations).  A record
   whose status is a removed state with no remap, a rename where both
   keys hold different values, or records for a removed entity (unless
   ``drop_removed_entities=True``) refuse the whole migration rather
   than corrupting data.  ``Migration.to_python()`` emits a standalone
   executable Python migration (plan + ``migrate_records``).

Honest limits: type changes are reported, never coerced; operation
changes are diffed, not migrated (no data transform can know what a new
effect means for old rows); entity renames are remove+add (records for
a removed entity refuse unless dropped); defaults for added fields are
type-shaped (Quantity/Money/Integer/Decimal/Duration 0, Boolean False,
Text-like "", List [], Status first lifecycle state, optional fields
None) unless ``defaults={"Entity.field": value}`` overrides them.
"""
import copy
import difflib
import hashlib
import json
import os
import re
import sqlite3
from datetime import datetime, timezone

from . import typed as _typed
from .checker import check as _check, errors as _checker_errors
from .parser import parse as _parse
from .registry import RegistryError, load_module
from .simulator import simulate as _simulate

__all__ = [
    "EvolutionError", "parse_version", "satisfies", "parse_requirement",
    "catalog_from_manifests", "catalog_from_registry_dir",
    "catalog_from_hosted_list", "resolve_dependencies",
    "resolution_report", "fetch_plan", "install_resolution_local",
    "install_from_hosted", "diff_graphs", "diff_sources",
    "build_migration", "generate_migration", "Migration",
    "migrate_records", "snapshot_records", "snapshot_sqlite",
    "restore_sqlite_snapshot", "verify_migration",
]

_NAME_RE = re.compile(r"^[a-z][a-z0-9-]*$")
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")


class EvolutionError(Exception):
    """Structured refusal, checker-shaped diagnostics + details.

    Codes: EV001 missing module/version, EV002 requirement conflict,
    EV003 dependency cycle, EV004 invalid spec/manifest/hint,
    EV005 hosted fetch/install, EV006 migration refused,
    EV008 rollback without a snapshot.
    """

    def __init__(self, code, message, impact, repair, details=None):
        self.diagnostic = {
            "code": code, "severity": "error", "node": None, "line": None,
            "message": message, "impact": list(impact), "repair": repair,
            "details": details or {},
        }
        self.diagnostics = [self.diagnostic]
        self.code = code
        self.details = details or {}
        super().__init__(f"{code}: {message}")


def _err(code, message, impact, repair, details=None):
    return EvolutionError(code, message, impact, repair, details)


# ------------------------------------------------------------- versions

def parse_version(text):
    """'1.2.3' -> (1, 2, 3). Raises EvolutionError EV004 otherwise."""
    text = str(text or "").strip()
    if not _VERSION_RE.match(text):
        raise _err("EV004", f"version {text!r} is not MAJOR.MINOR.PATCH",
                   ["versions cannot be ordered or compared"],
                   "Use a semantic version, e.g. \"1.0.0\".",
                   {"version": text})
    return tuple(int(p) for p in text.split("."))


def _partial(text):
    """Version prefix -> (tuple of given parts, is_wildcard)."""
    parts = str(text).strip().split(".")
    out, wildcard = [], False
    for part in parts:
        if part in ("x", "X", "*"):
            wildcard = True
            break
        if not part.isdigit():
            raise _err("EV004", f"bad version component {part!r} in {text!r}",
                       ["the requirement cannot be interpreted"],
                       "Use MAJOR.MINOR.PATCH, a partial (1, 1.2), or a "
                       "wildcard (1.x, 1.2.x, *).", {"spec": str(text)})
        out.append(int(part))
    if len(out) > 3:
        raise _err("EV004", f"version {text!r} has more than 3 components",
                   ["the requirement cannot be interpreted"],
                   "Use MAJOR.MINOR.PATCH.", {"spec": str(text)})
    return tuple(out), wildcard


def _pad(parts):
    return tuple(parts) + (0,) * (3 - len(parts))


def _clause_ok(version, clause):
    clause = clause.strip()
    if clause in ("", "*"):
        return True
    m = re.match(r"^(==|!=|>=|<=|>|<|=|\^|~)?\s*(\S+)$", clause)
    if not m:
        raise _err("EV004", f"bad requirement clause {clause!r}",
                   ["the requirement cannot be interpreted"],
                   "Clauses look like >=1.0.0, ^1.2.0, ~1.2.0, 1.x, "
                   "or a bare pin 1.0.0.", {"clause": clause})
    op, raw = m.group(1) or "=", m.group(2)
    parts, wildcard = _partial(raw)
    if wildcard or (op in ("=", "==", "!=") and len(parts) < 3):
        # Release-line match: 1, 1.2, 1.x, 1.2.x (and != of those).
        if not parts:
            return op != "!="
        match = version[:len(parts)] == parts
        return (not match) if op == "!=" else match
    bound = _pad(parts)
    if op in ("=", "=="):
        return version == bound
    if op == "!=":
        return version != bound
    if op == ">=":
        return version >= bound
    if op == "<=":
        return version <= bound
    if op == ">":
        return version > bound
    if op == "<":
        return version < bound
    if op == "^":
        major, minor, patch = bound
        if major > 0:
            upper = (major + 1, 0, 0)
        elif minor > 0:
            upper = (0, minor + 1, 0)
        else:
            upper = (0, 0, patch + 1)
        return bound <= version < upper
    if op == "~":
        if len(parts) >= 2:
            upper = (bound[0], bound[1] + 1, 0)
        else:
            upper = (bound[0] + 1, 0, 0)
        return bound <= version < upper
    raise AssertionError(op)  # pragma: no cover


def satisfies(version, spec):
    """True if ``version`` ('1.2.3' or tuple) satisfies ``spec``.

    Spec: comma-separated AND of clauses (see module docstring).
    ``None``/``""``/``"*"`` accept any version.
    """
    if isinstance(version, str):
        version = parse_version(version)
    spec = str(spec or "*").strip() or "*"
    return all(_clause_ok(version, c) for c in spec.split(","))


def parse_requirement(req, source="root", chain=()):
    """Normalise one requirement to {name, spec, source, chain}.

    Accepts "name", "name@spec", (name, spec), or a manifest-style
    dict {"name": ..., "version"|"spec"|"range"|"constraint": ...}.
    """
    name = spec = None
    if isinstance(req, str):
        name, at, spec = req.partition("@")
        name, spec = name.strip(), (spec.strip() if at else "*")
    elif isinstance(req, (tuple, list)) and len(req) == 2:
        name, spec = str(req[0]).strip(), str(req[1]).strip()
    elif isinstance(req, dict):
        name = str(req.get("name") or "").strip()
        for key in ("spec", "range", "constraint", "version", "requires"):
            if req.get(key) not in (None, ""):
                spec = str(req[key]).strip()
                break
        spec = spec or "*"
    if not name or not _NAME_RE.match(name):
        raise _err("EV004", f"requirement {req!r} has no valid module name",
                   ["the requirement cannot be resolved"],
                   "Requirements look like \"booking\", \"booking@1.0.0\" "
                   "or \"booking@>=1.0.0,<2.0.0\".", {"requirement": str(req)})
    spec = spec or "*"
    # Validate the spec now so typos fail before any search.
    satisfies((0, 0, 0), spec)
    return {"name": name, "spec": spec, "source": source,
            "chain": list(chain)}


def _manifest_dict(entry):
    """Manifest dict from a dict, registry Module, or hosted list entry."""
    if isinstance(entry, dict):
        return entry
    manifest = getattr(entry, "manifest", None)
    if isinstance(manifest, dict):
        return manifest
    raise _err("EV004", f"catalog entry {entry!r} is not a manifest",
               ["the catalog cannot be resolved against"],
               "Pass manifest dicts, registry Module objects, or hosted "
               "list entries.", {"entry": str(entry)})


def _manifest_deps(manifest):
    deps = []
    for key in ("dependencies", "depends_on"):
        raw = manifest.get(key)
        if isinstance(raw, list):
            deps.extend(raw)
    raw = manifest.get("requires")  # list form only; contracts dict ignored
    if isinstance(raw, list):
        deps.extend(raw)
    return deps


def catalog_from_manifests(manifests):
    """{name: [manifest, ...] sorted newest-first} from manifest dicts.

    Duplicate name+version with different dependencies is EV004:
    silently picking one would make resolution depend on input order.
    """
    catalog = {}
    for entry in manifests or []:
        manifest = _manifest_dict(entry)
        name = str(manifest.get("name") or "")
        version = str(manifest.get("version") or "")
        if not _NAME_RE.match(name):
            raise _err("EV004", f"manifest name {name!r} is invalid",
                       ["the module cannot be required by name"],
                       "Module names match [a-z][a-z0-9-]*.",
                       {"manifest": name})
        parse_version(version)
        bucket = catalog.setdefault(name, [])
        for existing in bucket:
            if existing["version"] == version:
                if _manifest_deps(existing) != _manifest_deps(manifest):
                    raise _err(
                        "EV004",
                        f"catalog has two different {name}@{version} "
                        "manifests (dependencies differ)",
                        ["resolution would depend on catalog order"],
                        "Remove one, or bump a version.",
                        {"name": name, "version": version})
                break
        else:
            bucket.append({"name": name, "version": version,
                           "dependencies": _manifest_deps(manifest),
                           "manifest": manifest})
    for bucket in catalog.values():
        bucket.sort(key=lambda m: parse_version(m["version"]), reverse=True)
    return catalog


def catalog_from_registry_dir(registry_dir):
    """Catalog from a local registry directory (all versions present).

    Reads module directories and ``.capability.json`` bundles via
    ``whole.registry.load_module``; unverified/tampered entries still
    catalog (resolution is about versions -- install/expand verify).
    A broken entry is EV004 rather than silently skipped.
    """
    registry_dir = str(registry_dir)
    manifests = []
    if os.path.isdir(registry_dir):
        for entry in sorted(os.listdir(registry_dir)):
            full = os.path.join(registry_dir, entry)
            is_module = (os.path.isdir(full) and os.path.isfile(
                os.path.join(full, "manifest.json"))) or (
                os.path.isfile(full) and entry.endswith(".capability.json"))
            if not is_module:
                continue
            try:
                manifests.append(load_module(full).manifest)
            except RegistryError as exc:
                raise _err("EV004",
                           f"registry entry {full} cannot be read: {exc}",
                           ["its version/dependencies are unknown, so "
                            "resolution against this registry is unsafe"],
                           "Repair or remove the entry, then resolve again.",
                           {"path": full,
                            "diagnostics": exc.diagnostics}) from None
    return catalog_from_manifests(manifests)


def catalog_from_hosted_list(entries):
    """Catalog from ``registry_list_http`` entries (name/version/deps)."""
    return catalog_from_manifests(entries or [])


def _normalise_requirements(requirements):
    if requirements is None:
        return []
    if isinstance(requirements, str):
        requirements = [requirements]
    if isinstance(requirements, dict):
        requirements = [{"name": k, "spec": v}
                        for k, v in requirements.items()]
    return [parse_requirement(r) for r in requirements]


def resolve_dependencies(requirements, catalog=None, registry_dir=None,
                         manifests=None, hosted_entries=None):
    """Resolve requirements to one version per module, transitively.

    ``catalog`` is from :func:`catalog_from_manifests` (or pass
    ``manifests=``, ``registry_dir=``, or ``hosted_entries=`` instead).
    Returns a JSON-serialisable resolution::

        {"ok": True, "requirements": [...], "resolved": {name: version},
         "order": [names, dependencies first],
         "modules": [{name, version, dependencies:
                      [{name, spec, resolved_version}]}... in order],
         "fetch_plan": [steps]}

    Raises EvolutionError EV001 (missing), EV002 (conflict),
    EV003 (cycle), EV004 (invalid input).  Deterministic: candidates
    are tried newest-first with backtracking.
    """
    if catalog is None:
        if manifests is not None:
            catalog = catalog_from_manifests(manifests)
        elif hosted_entries is not None:
            catalog = catalog_from_hosted_list(hosted_entries)
        elif registry_dir is not None:
            catalog = catalog_from_registry_dir(registry_dir)
        else:
            catalog = {}
    roots = _normalise_requirements(requirements)
    failures = []  # (depth, EvolutionError)

    def record(depth, err):
        failures.append((depth, err))

    def search(constraints, order, assignment):
        name = next((n for n in order if n not in assignment), None)
        if name is None:
            cycle = _find_cycle(assignment)
            if cycle:
                record(len(assignment), _err(
                    "EV003",
                    "dependency cycle: " + " -> ".join(cycle),
                    ["capabilities cannot be ordered, fetched or expanded"],
                    "Break the cycle; dependencies form a DAG.",
                    {"cycle": cycle}))
                return None
            return dict(assignment)
        reqs = constraints[name]
        bucket = catalog.get(name)
        if not bucket:
            req = reqs[0]
            record(len(assignment), _err(
                "EV001",
                f"module {name!r} not found (required by {req['source']}"
                + (f" via {' -> '.join(req['chain'])}" if req["chain"]
                   else "") + ")",
                ["the transitive closure cannot be fetched or expanded"],
                f"Publish/install {name!r} into the registry, or drop "
                f"the requirement from {req['source']}.",
                {"name": name, "spec": req["spec"], "source": req["source"],
                 "chain": req["chain"], "available": []}))
            return None
        candidates = [m for m in bucket
                      if all(satisfies(m["version"], r["spec"])
                             for r in reqs)]
        if not candidates:
            available = [m["version"] for m in bucket]
            individually = [r for r in reqs if any(
                satisfies(m["version"], r["spec"]) for m in bucket)]
            if len(reqs) > 1 and len(individually) == len(reqs):
                record(len(assignment), _err(
                    "EV002",
                    f"conflicting requirements for {name!r}: " + "; ".join(
                        f"{r['source']} requires {name}@{r['spec']}"
                        for r in reqs)
                    + f" (available: {', '.join(available)})",
                    ["one product cannot use two versions of one "
                     "capability; picking either breaks the other side"],
                    "Align the requirements on one compatible range, or "
                    "upgrade the module that pins the older version.",
                    {"name": name, "available": available,
                     "requirements": [
                         {"spec": r["spec"], "source": r["source"],
                          "chain": r["chain"]} for r in reqs]}))
            else:
                bad = next((r for r in reqs if r not in individually),
                           reqs[0])
                record(len(assignment), _err(
                    "EV001",
                    f"module {name!r} has no version satisfying "
                    f"{bad['spec']!r} (required by {bad['source']}; "
                    f"available: {', '.join(available)})",
                    ["the pinned/ranged version cannot be fetched"],
                    f"Publish {name} at a version matching {bad['spec']}, "
                    "or relax the requirement.",
                    {"name": name, "spec": bad["spec"],
                     "source": bad["source"], "chain": bad["chain"],
                     "available": available}))
            return None
        for module in candidates:
            new_constraints = {k: list(v) for k, v in constraints.items()}
            new_order = list(order)
            ok = True
            for raw_dep in module["dependencies"]:
                dep = parse_requirement(
                    raw_dep, source=f"{name}@{module['version']}",
                    chain=(reqs[0]["chain"] + [name]))
                if dep["name"] == name:
                    record(len(assignment) + 1, _err(
                        "EV003",
                        f"dependency cycle: {name} -> {name} "
                        f"({name}@{module['version']} depends on itself)",
                        ["capabilities cannot be ordered or expanded"],
                        "Remove the self-dependency.",
                        {"cycle": [name, name]}))
                    ok = False
                    break
                new_constraints.setdefault(dep["name"], []).append(dep)
                if dep["name"] not in new_order:
                    new_order.append(dep["name"])
                chosen = assignment.get(dep["name"])
                if chosen is not None and not satisfies(
                        chosen["version"], dep["spec"]):
                    record(len(assignment) + 1, _err(
                        "EV002",
                        f"conflicting requirements for {dep['name']!r}: "
                        + "; ".join(
                            f"{r['source']} requires "
                            f"{dep['name']}@{r['spec']}"
                            for r in new_constraints[dep["name"]]),
                        ["one product cannot use two versions of one "
                         "capability"],
                        "Align the requirements on one compatible range.",
                        {"name": dep["name"],
                         "requirements": [
                             {"spec": r["spec"], "source": r["source"],
                              "chain": r["chain"]}
                             for r in new_constraints[dep["name"]]]}))
                    ok = False
                    break
            if not ok:
                continue
            assignment[name] = module
            solved = search(new_constraints, new_order, assignment)
            if solved is not None:
                return solved
            del assignment[name]
        return None

    constraints, order = {}, []
    for req in roots:
        constraints.setdefault(req["name"], []).append(req)
        if req["name"] not in order:
            order.append(req["name"])
    assignment = search(constraints, order, {})
    if assignment is None:
        if failures:
            # Deepest failure is the most specific explanation.
            raise max(failures, key=lambda f: f[0])[1]
        raise _err("EV002", "requirements cannot be resolved",
                   ["no version assignment satisfies every requirement"],
                   "Relax a requirement and resolve again.", {})
    topo = _topo_order(roots, assignment)
    modules = []
    for name in topo:
        module = assignment[name]
        deps = []
        for raw_dep in module["dependencies"]:
            dep = parse_requirement(raw_dep)
            deps.append({"name": dep["name"], "spec": dep["spec"],
                         "resolved_version":
                             assignment[dep["name"]]["version"]})
        modules.append({"name": name, "version": module["version"],
                        "dependencies": deps})
    resolution = {
        "ok": True,
        "requirements": [{"name": r["name"], "spec": r["spec"]}
                         for r in roots],
        "resolved": {name: assignment[name]["version"] for name in topo},
        "order": topo,
        "modules": modules,
    }
    resolution["fetch_plan"] = fetch_plan(resolution)
    return resolution


def _find_cycle(assignment):
    """One cycle (list of names, first repeated) in the chosen graph."""
    graph = {}
    for name, module in assignment.items():
        graph[name] = [parse_requirement(d)["name"]
                       for d in module["dependencies"]
                       if parse_requirement(d)["name"] in assignment]
    state, stack = {}, []

    def visit(node):
        state[node] = 1
        stack.append(node)
        for nxt in graph.get(node, []):
            if state.get(nxt) == 1:
                return stack[stack.index(nxt):] + [nxt]
            if state.get(nxt, 0) == 0:
                found = visit(nxt)
                if found:
                    return found
        stack.pop()
        state[node] = 2
        return None

    for node in sorted(graph):
        if state.get(node, 0) == 0:
            found = visit(node)
            if found:
                return found
    return None


def _topo_order(roots, assignment):
    order, done = [], set()

    def visit(name):
        if name in done or name not in assignment:
            return
        done.add(name)
        for raw_dep in assignment[name]["dependencies"]:
            visit(parse_requirement(raw_dep)["name"])
        order.append(name)

    for req in roots:
        visit(req["name"])
    for name in sorted(assignment):  # unreachable safety net
        visit(name)
    return order


def resolution_report(requirements, **kwargs):
    """Non-raising resolve: {ok, resolution} or {ok: False, diagnostics}."""
    try:
        return {"ok": True,
                "resolution": resolve_dependencies(requirements, **kwargs),
                "diagnostics": []}
    except EvolutionError as exc:
        return {"ok": False, "resolution": None,
                "diagnostics": exc.diagnostics}


def _installed_map(installed=None, installed_dir=None):
    if installed_dir is not None:
        catalog = catalog_from_registry_dir(installed_dir)
        return {name: bucket[0]["version"]
                for name, bucket in catalog.items() if bucket}
    if installed is None:
        return {}
    if isinstance(installed, dict):
        return {str(k): str(v) for k, v in installed.items()}
    out = {}
    for entry in installed:
        manifest = _manifest_dict(entry)
        out[str(manifest.get("name"))] = str(manifest.get("version"))
    return out


def fetch_plan(resolution, installed=None, installed_dir=None):
    """Ordered fetch steps for a resolution, dependencies first.

    Each step: {order, name, version, action, from_version} where
    action is "fetch" (not installed), "skip" (same version already
    installed) or "replace" (different version installed).
    """
    have = _installed_map(installed, installed_dir)
    steps = []
    for i, module in enumerate(resolution["modules"]):
        current = have.get(module["name"])
        action = ("skip" if current == module["version"]
                  else "replace" if current else "fetch")
        steps.append({"order": i, "name": module["name"],
                      "version": module["version"], "action": action,
                      "from_version": current})
    return steps


def install_resolution_local(resolution, registry_dir, dest_dir,
                             overwrite=False, signing_key=None):
    """Install a resolution from a local registry, dependencies first.

    Uses ``whole.registry.install`` per module (full verification gate
    each time; already-installed identical modules are no-ops).
    """
    from .registry import install as _install
    installed = []
    for step in fetch_plan(resolution, installed_dir=dest_dir
                           if os.path.isdir(str(dest_dir)) else None):
        path = _install(step["name"], registry_dir, dest_dir,
                        version=step["version"], overwrite=overwrite,
                        signing_key=signing_key)
        installed.append(dict(step, path=path))
    return {"ok": True, "installed": installed,
            "order": resolution["order"]}


def install_from_hosted(base_url, requirements, dest_dir,
                        auth_token=None, timeout=10, signing_key=None,
                        list_fn=None, install_fn=None):
    """Resolve + install from a hosted registry, dependencies first.

    Default transport is ``whole.hosted.registry_list_http`` /
    ``registry_install_http`` (which verifies each download against
    the destination registry -- hence dependency order).  Inject
    ``list_fn() -> entries`` and ``install_fn(name, version, dest_dir)
    -> path`` for a fake transport.  Already-installed same versions
    are skipped.  Raises EvolutionError EV001/EV002/EV003 from
    resolution, EV005 for transport/hosted failures.
    """
    from .hosted import (HostedError, registry_install_http,
                         registry_list_http)
    try:
        entries = list_fn() if list_fn is not None else registry_list_http(
            base_url, auth_token=auth_token, timeout=timeout)
    except HostedError as exc:
        raise _err("EV005", f"hosted registry list failed: {exc}",
                   ["nothing was resolved or installed"],
                   "Check the hosted URL/token and retry.",
                   {"status": exc.status}) from None
    resolution = resolve_dependencies(requirements, hosted_entries=entries)
    offered = {(e.get("name"), e.get("version")) for e in entries
               if isinstance(e, dict)}
    for module in resolution["modules"]:
        if (module["name"], module["version"]) not in offered:
            raise _err(
                "EV005",
                f"hosted registry does not offer "
                f"{module['name']}@{module['version']} as an installable "
                "version (the hosted endpoint serves one version per "
                "name, with no version selector)",
                ["installing a different version would silently change "
                 "the product"],
                "Pin the requirement to the hosted version, or host "
                "the resolved version.",
                {"name": module["name"], "version": module["version"],
                 "offered": sorted(f"{n}@{v}" for n, v in offered)})
    plan = fetch_plan(resolution, installed_dir=dest_dir
                      if os.path.isdir(str(dest_dir)) else None)
    installed = []
    for step in plan:
        if step["action"] == "skip":
            installed.append(dict(step, path=os.path.join(
                str(dest_dir), step["name"])))
            continue
        try:
            if install_fn is not None:
                path = install_fn(step["name"], step["version"], dest_dir)
            else:
                path = registry_install_http(
                    base_url, step["name"], dest_dir,
                    version=step["version"],
                    auth_token=auth_token, timeout=timeout,
                    signing_key=signing_key)
        except HostedError as exc:
            raise _err(
                "EV005",
                f"hosted install of {step['name']}@{step['version']} "
                f"failed: {exc} (earlier steps already installed: "
                f"{[s['name'] for s in installed]})",
                ["the destination registry is partially installed; "
                 "installed modules are verified and safe to keep"],
                "Fix the cause and re-run; completed steps will skip.",
                {"status": exc.status, "name": step["name"],
                 "installed": [s["name"] for s in installed]}) from None
        installed.append(dict(step, path=path))
    return {"ok": True, "resolution": resolution, "plan": plan,
            "installed": installed}


# ------------------------------------------------------------- graph diff

def _coerce_graph(value):
    if isinstance(value, dict) and "nodes" in value:
        return value
    if isinstance(value, str):
        return _parse(value)
    raise _err("EV004", f"cannot diff {type(value).__name__}; expected "
                        "a parsed graph dict or .whole source string",
               ["there is nothing to compare"],
               "Pass whole.parser.parse(source) or the source itself.",
               {})


def _node_map(graph):
    return {n["id"]: n for n in graph["nodes"]}


def _as_list(value):
    if value is None:
        return []
    return [str(v) for v in value] if isinstance(value, list) else [str(value)]


def _normalise_hints(rename_hints):
    """{entity_name: {old_field: new_field}} from flexible hint shapes."""
    hints = {}
    if not rename_hints:
        return hints
    if isinstance(rename_hints, (list, tuple)):
        for item in rename_hints:
            if isinstance(item, str):
                m = re.match(r"^(?:entity:)?([A-Z]\w*)\.(\w+)\s*->\s*(\w+)$",
                             item.strip())
                if not m:
                    raise _err("EV004", f"bad rename hint {item!r}",
                               ["the hint cannot be applied"],
                               "Hints look like \"Booking.phone->"
                               "contact_phone\".", {"hint": item})
                hints.setdefault(m.group(1), {})[m.group(2)] = m.group(3)
            elif isinstance(item, dict):
                entity = str(item.get("entity") or "").removeprefix("entity:")
                hints.setdefault(entity, {})[str(item.get("from"))] = \
                    str(item.get("to"))
            else:
                raise _err("EV004", f"bad rename hint {item!r}",
                           ["the hint cannot be applied"],
                           "Use a dict or \"Entity.old->new\" strings.",
                           {"hint": str(item)})
        return hints
    if isinstance(rename_hints, dict):
        for entity, mapping in rename_hints.items():
            name = str(entity).removeprefix("entity:")
            if not isinstance(mapping, dict):
                raise _err("EV004",
                           f"rename hints for {entity!r} must be a dict "
                           "of old_field -> new_field",
                           ["the hint cannot be applied"],
                           "Use {\"Booking\": {\"phone\": \"contact_phone\"}}.",
                           {"hint": str(entity)})
            hints[name] = {str(k): str(v) for k, v in mapping.items()}
        return hints
    raise _err("EV004", "rename_hints must be a dict or list",
               ["the hint cannot be applied"],
               "Use {\"Booking\": {\"phone\": \"contact_phone\"}}.", {})


def _normalise_state_remap(state_remap, entity_names, old_lifecycles):
    """{entity: {old_state: new_state}}; flat maps apply where relevant."""
    out = {name: {} for name in entity_names}
    if not state_remap:
        return out
    if not isinstance(state_remap, dict):
        raise _err("EV004", "state_remap must be a dict",
                   ["the remap cannot be applied"],
                   "Use {\"Booking\": {\"requested\": \"pending\"}} or a "
                   "flat {\"requested\": \"pending\"}.", {})
    nested = any(isinstance(v, dict) for v in state_remap.values())
    if nested:
        for entity, mapping in state_remap.items():
            name = str(entity).removeprefix("entity:")
            if not isinstance(mapping, dict):
                raise _err("EV004", f"state_remap for {entity!r} must "
                                    "be a dict of old -> new state",
                           ["the remap cannot be applied"],
                           "Use {\"Booking\": {\"requested\": \"pending\"}}.",
                           {"entity": str(entity)})
            out.setdefault(name, {}).update(
                {str(k): str(v) for k, v in mapping.items()})
    else:
        flat = {str(k): str(v) for k, v in state_remap.items()}
        for name in entity_names:
            for old_state, new_state in flat.items():
                if old_state in old_lifecycles.get(name, []):
                    out[name][old_state] = new_state
    return out


def _rename_score(old, new, old_idx, new_idx, old_type, new_type):
    """Heuristic field-rename score in [0, 1], or None if ineligible.

    See module docstring for the formula and its false-positive risk.
    """
    if old_type and new_type and \
            _typed.canonical_type(old_type) != _typed.canonical_type(new_type):
        return None
    similarity = difflib.SequenceMatcher(None, old, new).ratio()
    old_tokens, new_tokens = set(old.split("_")), set(new.split("_"))
    contained = bool(old_tokens & new_tokens) or old in new or new in old
    if similarity < 0.35 and not contained:
        return None  # same type/position alone is a replaced field
    score = 0.45 * similarity
    if old_type and new_type:
        score += 0.30
    elif not old_type and not new_type:
        score += 0.10
    distance = abs(old_idx - new_idx)
    score += 0.25 if distance == 0 else max(0.0, 0.25 - 0.07 * distance)
    if contained:
        score += 0.10
    return min(score, 1.0)


def _entity_diff(old_node, new_node, hints, remap):
    old_fields = _typed.field_names(old_node) if old_node else []
    new_fields = _typed.field_names(new_node) if new_node else []
    old_types = _typed.field_types(old_node) if old_node else {}
    new_types = _typed.field_types(new_node) if new_node else {}
    old_mods = _typed.field_modifiers(old_node) if old_node else {}
    new_mods = _typed.field_modifiers(new_node) if new_node else {}
    removed = [f for f in old_fields if f not in new_fields]
    added = [f for f in new_fields if f not in old_fields]
    renamed = []
    for old_field, new_field in sorted(hints.items()):
        if old_field not in removed or new_field not in added:
            raise _err(
                "EV004",
                f"rename hint {old_node['name']}.{old_field} -> "
                f"{new_field} does not match the diff (removed: "
                f"{removed}, added: {added})",
                ["applying a wrong hint would move data into the "
                 "wrong field"],
                "Hint only a removed field renamed to an added field "
                "on the same entity.",
                {"entity": old_node["name"], "from": old_field,
                 "to": new_field, "removed": removed, "added": added})
        renamed.append({"from": old_field, "to": new_field,
                        "basis": "hint", "score": 1.0})
        removed.remove(old_field)
        added.remove(new_field)
    scored = []
    for old_field in removed:
        for new_field in added:
            score = _rename_score(
                old_field, new_field, old_fields.index(old_field),
                new_fields.index(new_field), old_types.get(old_field),
                new_types.get(new_field))
            if score is not None and score >= 0.55:
                scored.append((-score, old_field, new_field))
    for neg_score, old_field, new_field in sorted(scored):
        if old_field in removed and new_field in added:
            renamed.append({"from": old_field, "to": new_field,
                            "basis": "heuristic",
                            "score": round(-neg_score, 3)})
            removed.remove(old_field)
            added.remove(new_field)
    renamed.sort(key=lambda r: (r["from"], r["to"]))

    type_changes, modifier_changes = {}, {}
    pairs = [(f, f) for f in old_fields if f in new_fields] + \
        [(r["from"], r["to"]) for r in renamed]
    for old_field, new_field in pairs:
        if old_types.get(old_field) != new_types.get(new_field):
            type_changes[new_field] = {"from": old_types.get(old_field),
                                       "to": new_types.get(new_field)}
        if sorted(old_mods.get(old_field, [])) != \
                sorted(new_mods.get(new_field, [])):
            modifier_changes[new_field] = {
                "from": sorted(old_mods.get(old_field, [])),
                "to": sorted(new_mods.get(new_field, []))}

    old_life = _as_list(old_node["fields"].get("lifecycle")) \
        if old_node else []
    new_life = _as_list(new_node["fields"].get("lifecycle")) \
        if new_node else []
    for old_state, new_state in sorted(remap.items()):
        if old_state not in old_life or new_state not in new_life:
            raise _err(
                "EV004",
                f"state remap {old_node['name']}: {old_state!r} -> "
                f"{new_state!r} does not match the lifecycles "
                f"(old: {old_life}, new: {new_life})",
                ["records in that state would be stranded"],
                "Remap only an old lifecycle state to a new one.",
                {"entity": old_node["name"], "from": old_state,
                 "to": new_state, "old_lifecycle": old_life,
                 "new_lifecycle": new_life})
    state_removed = [s for s in old_life
                     if s not in new_life and s not in remap]
    state_added = [s for s in new_life
                   if s not in old_life and s not in remap.values()]
    remapped = [{"from": k, "to": v, "basis": "explicit"}
                for k, v in sorted(remap.items())]
    # Conservative state-rename heuristic: near-identical spelling in
    # the same/adjacent lifecycle position (cancelled -> canceled).
    scored_states = []
    for old_state in state_removed:
        for new_state in state_added:
            similarity = difflib.SequenceMatcher(
                None, old_state, new_state).ratio()
            if similarity >= 0.8 and abs(old_life.index(old_state)
                                         - new_life.index(new_state)) <= 1:
                scored_states.append((-similarity, old_state, new_state))
    for neg_sim, old_state, new_state in sorted(scored_states):
        if old_state in state_removed and new_state in state_added:
            remapped.append({"from": old_state, "to": new_state,
                             "basis": "heuristic",
                             "score": round(-neg_sim, 3)})
            state_removed.remove(old_state)
            state_added.remove(new_state)
    common_old = [s for s in old_life if s in new_life]
    common_new = [s for s in new_life if s in old_life]
    return {
        "fields": {
            "added": added, "removed": removed, "renamed": renamed,
            "type_changes": type_changes,
            "modifier_changes": modifier_changes,
            "added_types": {f: new_types.get(f) for f in added},
            "added_modifiers": {f: sorted(new_mods.get(f, []))
                                for f in added},
        },
        "lifecycle": {
            "from": old_life, "to": new_life,
            "added": state_added, "removed": state_removed,
            "remapped": sorted(remapped, key=lambda r: r["from"]),
            "order_changed": common_old != common_new,
        },
    }


def diff_graphs(old, new, rename_hints=None, state_remap=None):
    """Diff two graphs (dicts or .whole source strings).

    Returns a JSON-serialisable diff: nodes added/removed/changed
    (with per-field from/to), entities (field/lifecycle changes),
    operations (added/removed/changed), breaking_changes, summary.
    ``rename_hints``/``state_remap`` shapes: see module docstring.
    Invalid hints raise EvolutionError EV004.
    """
    old_graph, new_graph = _coerce_graph(old), _coerce_graph(new)
    old_nodes, new_nodes = _node_map(old_graph), _node_map(new_graph)
    added = sorted(set(new_nodes) - set(old_nodes))
    removed = sorted(set(old_nodes) - set(new_nodes))
    changed = []
    for node_id in sorted(set(old_nodes) & set(new_nodes)):
        o, n = old_nodes[node_id], new_nodes[node_id]
        field_changes = {}
        for key in sorted(set(o["fields"]) | set(n["fields"])):
            if o["fields"].get(key) != n["fields"].get(key):
                field_changes[key] = {"from": o["fields"].get(key),
                                      "to": n["fields"].get(key)}
        for key in ("field_types", "field_modifiers", "input_types",
                    "input_modifiers"):
            if o.get(key) != n.get(key):
                field_changes[key] = {"from": o.get(key), "to": n.get(key)}
        extends = None
        if o.get("extends") != n.get("extends"):
            extends = {"from": o.get("extends"), "to": n.get("extends")}
        if field_changes or extends:
            changed.append({"id": node_id, "kind": n["kind"],
                            "name": n["name"],
                            "field_changes": field_changes,
                            "extends": extends})

    hints = _normalise_hints(rename_hints)
    old_entities = {n["name"]: n for n in old_graph["nodes"]
                    if n["kind"] == "entity"}
    new_entities = {n["name"]: n for n in new_graph["nodes"]
                    if n["kind"] == "entity"}
    for entity in hints:
        if entity not in old_entities or entity not in new_entities:
            raise _err("EV004",
                       f"rename hints name entity {entity!r}, which is "
                       "not present in both versions",
                       ["the hint cannot be applied"],
                       "Hint renames only on entities present in both "
                       "versions.", {"entity": entity})
    old_lifecycles = {name: _as_list(node["fields"].get("lifecycle"))
                      for name, node in old_entities.items()}
    remaps = _normalise_state_remap(
        state_remap, sorted(set(old_entities) & set(new_entities)),
        old_lifecycles)
    entities = {}
    for name in sorted(set(old_entities) | set(new_entities)):
        entities[name] = _entity_diff(
            old_entities.get(name), new_entities.get(name),
            hints.get(name, {}), remaps.get(name, {}))
        entities[name]["status"] = (
            "added" if name not in old_entities
            else "removed" if name not in new_entities else "kept")

    old_ops = {n["name"]: n for n in old_graph["nodes"]
               if n["kind"] == "operation"}
    new_ops = {n["name"]: n for n in new_graph["nodes"]
               if n["kind"] == "operation"}
    op_changed = []
    for name in sorted(set(old_ops) & set(new_ops)):
        o, n = old_ops[name], new_ops[name]
        changes = {}
        for key in ("actor", "input", "effect", "failure", "offline",
                    "requires"):
            if o["fields"].get(key) != n["fields"].get(key):
                changes[key] = {"from": o["fields"].get(key),
                                "to": n["fields"].get(key)}
        if o.get("input_types") != n.get("input_types"):
            changes["input_types"] = {"from": o.get("input_types"),
                                      "to": n.get("input_types")}
        if changes:
            op_changed.append({"name": name, "changes": changes})
    operations = {
        "added": sorted(set(new_ops) - set(old_ops)),
        "removed": sorted(set(old_ops) - set(new_ops)),
        "changed": op_changed,
    }

    breaking = []
    for node_id in removed:
        breaking.append({"kind": "node_removed", "node": node_id,
                         "message": f"{node_id} removed"})
    for name, entity in sorted(entities.items()):
        if entity["status"] != "kept":
            continue
        for field in entity["fields"]["removed"]:
            breaking.append({
                "kind": "field_removed", "node": f"entity:{name}",
                "message": f"{name}.{field} removed (data dropped by "
                           "migration)"})
        for field, change in sorted(
                entity["fields"]["type_changes"].items()):
            breaking.append({
                "kind": "field_type_changed", "node": f"entity:{name}",
                "message": f"{name}.{field} type {change['from']} -> "
                           f"{change['to']} (values are not coerced)"})
        for state in entity["lifecycle"]["removed"]:
            breaking.append({
                "kind": "state_removed", "node": f"entity:{name}",
                "message": f"{name} lifecycle state {state!r} removed "
                           "with no remap (records in it block migration)"})
    for entry in op_changed:
        if "actor" in entry["changes"]:
            breaking.append({
                "kind": "operation_actor_changed",
                "node": f"operation:{entry['name']}",
                "message": f"operation {entry['name']} actor "
                           f"{entry['changes']['actor']['from']} -> "
                           f"{entry['changes']['actor']['to']}"})

    return {
        "nodes": {"added": added, "removed": removed, "changed": changed},
        "entities": entities,
        "operations": operations,
        "breaking_changes": breaking,
        "summary": {
            "nodes_added": len(added), "nodes_removed": len(removed),
            "nodes_changed": len(changed),
            "fields_added": sum(len(e["fields"]["added"])
                                for e in entities.values()
                                if e["status"] == "kept"),
            "fields_removed": sum(len(e["fields"]["removed"])
                                  for e in entities.values()
                                  if e["status"] == "kept"),
            "fields_renamed": sum(len(e["fields"]["renamed"])
                                  for e in entities.values()),
            "states_remapped": sum(len(e["lifecycle"]["remapped"])
                                   for e in entities.values()),
            "operations_added": len(operations["added"]),
            "operations_removed": len(operations["removed"]),
            "operations_changed": len(op_changed),
            "breaking": len(breaking),
        },
    }


def diff_sources(old_source, new_source, rename_hints=None,
                 state_remap=None):
    """Diff two .whole source strings (see diff_graphs)."""
    return diff_graphs(_parse(old_source), _parse(new_source),
                       rename_hints=rename_hints, state_remap=state_remap)


# ------------------------------------------------------------- migration

_TYPE_DEFAULTS = {
    "Quantity": 0, "Integer": 0, "Money": 0, "Decimal": 0, "Duration": 0,
    "Boolean": False, "Text": "", "Email": "", "Phone": "", "Url": "",
    "Id": "", "Date": "", "Time": "", "TimeRange": "", "Status": "",
}


def _default_for(entity, field, type_name, modifiers, lifecycle, defaults):
    if defaults:
        if f"{entity}.{field}" in defaults:
            return copy.deepcopy(defaults[f"{entity}.{field}"])
        nested = defaults.get(entity)
        if isinstance(nested, dict) and field in nested:
            return copy.deepcopy(nested[field])
    if "optional" in (modifiers or []):
        return None
    canon = _typed.canonical_type(type_name) if type_name else None
    if canon and canon.startswith("List<"):
        return []
    if field in ("status", "state") and lifecycle:
        return lifecycle[0]
    if canon in _TYPE_DEFAULTS:
        return copy.deepcopy(_TYPE_DEFAULTS[canon])
    return None


def build_migration(old, new=None, defaults=None, rename_hints=None,
                    state_remap=None, drop_removed_entities=False,
                    on_unmapped_state="error"):
    """Build an executable Migration from two graph versions.

    ``old``/``new`` are graph dicts or .whole source strings; or pass
    a single diff dict from :func:`diff_graphs` as ``old``.
    ``defaults``: {"Entity.field": value} or {"Entity": {field: value}}
    for added fields.  ``on_unmapped_state``: "error" (default; refuse
    records whose status is not in the new lifecycle) or "keep".
    """
    if isinstance(old, dict) and "entities" in old and "nodes" in old \
            and new is None:
        diff = old
    else:
        if new is None:
            raise _err("EV004", "build_migration needs old and new "
                                "graphs (or one diff dict)",
                       ["there is no evolution to migrate across"],
                       "Pass build_migration(old_source, new_source).", {})
        diff = diff_graphs(old, new, rename_hints=rename_hints,
                           state_remap=state_remap)
    if on_unmapped_state not in ("error", "keep"):
        raise _err("EV004", f"on_unmapped_state {on_unmapped_state!r} "
                            "must be \"error\" or \"keep\"",
                   ["the migration policy is undefined"],
                   "Use \"error\" (safe) or \"keep\" (explicit).", {})
    entities, warnings = {}, []
    for name, entity in sorted(diff["entities"].items()):
        if entity["status"] != "kept":
            continue
        remap = {r["from"]: r["to"]
                 for r in entity["lifecycle"]["remapped"]}
        chained = sorted(set(remap.values()) & set(remap))
        if chained:
            raise _err(
                "EV006",
                f"{name} state remap chains through {chained} "
                f"({remap}); a re-run would remap already-migrated "
                "records a second time",
                ["migration would not be idempotent"],
                "Split chained remaps into two migrations, or map "
                "directly to the final state.",
                {"entity": name, "remap": remap})
        lifecycle = entity["lifecycle"]["to"]
        fields_now = (set(entity["fields"]["added"])
                      | {r["to"] for r in entity["fields"]["renamed"]})
        status_field = "state" if "state" in fields_now else "status"
        entities[name] = {
            "add": [{"field": f,
                     "default": _default_for(
                         name, f, entity["fields"]["added_types"].get(f),
                         entity["fields"]["added_modifiers"].get(f),
                         lifecycle, defaults),
                     "type": entity["fields"]["added_types"].get(f)}
                    for f in entity["fields"]["added"]],
            "remove": list(entity["fields"]["removed"]),
            "rename": [{"from": r["from"], "to": r["to"],
                        "basis": r["basis"]}
                       for r in entity["fields"]["renamed"]],
            "state_remap": remap,
            "old_lifecycle": entity["lifecycle"]["from"],
            "new_lifecycle": lifecycle,
            "status_field": status_field,
        }
        for field, change in sorted(
                entity["fields"]["type_changes"].items()):
            warnings.append(f"{name}.{field} type {change['from']} -> "
                            f"{change['to']}: values carried over "
                            "uncoerced")
    for entry in diff["operations"]["changed"]:
        warnings.append(f"operation {entry['name']} changed "
                        f"({', '.join(sorted(entry['changes']))}): "
                        "no data transform generated")
    plan = {
        "entities": entities,
        "added_entities": sorted(
            n for n, e in diff["entities"].items()
            if e["status"] == "added"),
        "removed_entities": sorted(
            n for n, e in diff["entities"].items()
            if e["status"] == "removed"),
        "drop_removed_entities": bool(drop_removed_entities),
        "on_unmapped_state": on_unmapped_state,
        "warnings": warnings,
        "diff_summary": diff["summary"],
    }
    digest = hashlib.sha256(json.dumps(
        plan, sort_keys=True, separators=(",", ":"), default=str,
    ).encode("utf-8")).hexdigest()[:16]
    plan["id"] = f"whole-migration-{digest}"
    return Migration(plan, diff=diff)


def generate_migration(old, new=None, **kwargs):
    """Alias for build_migration (the generated migration object)."""
    return build_migration(old, new, **kwargs)


def _transform_record(entity, record, spec, on_unmapped_state):
    out = dict(record)
    for rename in spec["rename"]:
        old_field, new_field = rename["from"], rename["to"]
        if old_field in out:
            if new_field in out and out[new_field] != out[old_field]:
                raise _err(
                    "EV006",
                    f"{entity} record has both {old_field!r}="
                    f"{out[old_field]!r} and {new_field!r}="
                    f"{out[new_field]!r}; refusing to pick one",
                    ["renaming would silently discard a value"],
                    "Reconcile the two fields, then re-run; nothing "
                    "was migrated.",
                    {"entity": entity, "from": old_field, "to": new_field})
            out[new_field] = out.pop(old_field)
    for field in spec["remove"]:
        out.pop(field, None)
    for add in spec["add"]:
        if add["field"] not in out:
            out[add["field"]] = copy.deepcopy(add["default"])
    status_field = spec["status_field"]
    # Runtime records always carry "status" even if the entity calls
    # the field something else; remap whichever key is present.
    for key in {status_field, "status"}:
        value = out.get(key)
        if value in (None, ""):
            continue
        if value in spec["state_remap"]:
            out[key] = spec["state_remap"][value]
        elif spec["new_lifecycle"] and value not in spec["new_lifecycle"]:
            if on_unmapped_state == "error":
                raise _err(
                    "EV006",
                    f"{entity} record status {value!r} is not in the "
                    f"new lifecycle {spec['new_lifecycle']} and has "
                    "no remap; refusing to strand it",
                    ["migrated records would hold a state the new "
                     "graph does not declare"],
                    "Pass state_remap={\"" + entity + "\": {\""
                    + str(value) + "\": \"<new state>\"}}, or "
                    "on_unmapped_state=\"keep\" explicitly.",
                    {"entity": entity, "status": value,
                     "new_lifecycle": spec["new_lifecycle"]})
    return out


class Migration:
    """An executable generated migration (plan + appliers).

    ``plan`` is JSON-serialisable; ``id`` fingerprints the plan, so
    the SQLite marker recognises exactly this migration on re-run.
    """

    def __init__(self, plan, diff=None):
        self.plan = plan
        self.diff = diff

    @property
    def id(self):
        return self.plan["id"]

    def __repr__(self):
        return f"<Migration {self.id} entities={sorted(self.plan['entities'])}>"

    # -- record dicts ---------------------------------------------------
    def apply_records(self, records, allow_unknown_entities=False):
        """Migrate records; returns a new structure, input untouched.

        Accepts ``{Entity: [record, ...]}`` or runtime
        ``list_records`` rows ``[{entity, data, ...}, ...]`` (wrapper
        keys preserved).  Idempotent: applying to already-migrated
        records returns them unchanged.  Refusals raise EV006 and
        migrate nothing.
        """
        if isinstance(records, list):
            grouped = {}
            for row in records:
                if not isinstance(row, dict) or "entity" not in row \
                        or not isinstance(row.get("data"), dict):
                    raise _err("EV006",
                               "list records must be runtime rows "
                               "{entity, data, ...}",
                               ["records cannot be grouped by entity"],
                               "Pass {Entity: [record, ...]} or "
                               "runtime.list_records() rows.", {})
                grouped.setdefault(row["entity"], []).append(row["data"])
            migrated = self._apply_grouped(grouped, allow_unknown_entities)
            # _apply_grouped preserves per-entity order/count (unless a
            # removed entity was dropped, handled below by index walk).
            counters, out = {}, []
            dropped = set(self.plan["removed_entities"]) \
                if self.plan["drop_removed_entities"] else set()
            for row in records:
                entity = row["entity"]
                if entity in dropped:
                    continue
                idx = counters.get(entity, 0)
                counters[entity] = idx + 1
                new_row = copy.deepcopy(row)
                new_row["data"] = migrated[entity][idx]
                if "status" in new_row:
                    new_row["status"] = new_row["data"].get("status")
                out.append(new_row)
            return out
        if isinstance(records, dict):
            return self._apply_grouped(records, allow_unknown_entities)
        raise _err("EV006", "records must be a dict by entity or a "
                            "list of runtime rows",
                   ["there is nothing well-formed to migrate"],
                   "Pass {Entity: [record, ...]}.", {})

    def _apply_grouped(self, records, allow_unknown_entities):
        plan = self.plan
        out = {}
        for entity, rows in records.items():
            if entity in plan["removed_entities"]:
                if rows and not plan["drop_removed_entities"]:
                    raise _err(
                        "EV006",
                        f"{len(rows)} record(s) exist for removed "
                        f"entity {entity}; refusing to drop data",
                        ["migrating would silently delete records"],
                        "Archive them first, or rebuild with "
                        "drop_removed_entities=True explicitly.",
                        {"entity": entity, "records": len(rows)})
                continue
            spec = plan["entities"].get(entity)
            if spec is None:
                if entity in plan["added_entities"]:
                    out[entity] = copy.deepcopy(rows)
                    continue
                if not allow_unknown_entities:
                    raise _err(
                        "EV006",
                        f"records for entity {entity!r}, which is in "
                        "neither graph version; refusing to guess",
                        ["unknown records might be silently mangled "
                         "or dropped"],
                        "Fix the entity name, or pass "
                        "allow_unknown_entities=True to carry them "
                        "through untouched.", {"entity": entity})
                out[entity] = copy.deepcopy(rows)
                continue
            out[entity] = [
                _transform_record(entity, copy.deepcopy(row), spec,
                                  plan["on_unmapped_state"])
                for row in rows]
        for entity in plan["added_entities"]:
            out.setdefault(entity, [])
        for entity in plan["entities"]:
            out.setdefault(entity, [])
        return out

    # -- SQLite (runtime store) -----------------------------------------
    def apply_sqlite(self, db):
        """Migrate the runtime SQLite store in one transaction.

        ``db`` is a path or an open sqlite3.Connection.  A snapshot of
        every record row is stored with the applied-migration marker
        (table ``whole_migrations``) before commit; re-running the
        same migration returns ``{applied: False, already_applied:
        True}`` and changes nothing.  Any refusal rolls back fully.
        """
        conn, owned = _connect(db)
        try:
            _require_records_table(conn)
            conn.execute(
                "CREATE TABLE IF NOT EXISTS whole_migrations ("
                "migration_id TEXT PRIMARY KEY, applied_at TEXT NOT NULL,"
                " plan_json TEXT NOT NULL, snapshot_json TEXT NOT NULL)")
            existing = conn.execute(
                "SELECT migration_id FROM whole_migrations "
                "WHERE migration_id = ?", (self.id,)).fetchone()
            rows = conn.execute(
                "SELECT entity, id, data_json, created_at FROM records "
                "ORDER BY id").fetchall()
            if existing:
                return {"applied": False, "already_applied": True,
                        "migration_id": self.id, "records": len(rows)}
            grouped, ids = {}, {}
            for entity, row_id, data_json, _created in rows:
                grouped.setdefault(entity, []).append(json.loads(data_json))
                ids.setdefault(entity, []).append(row_id)
            migrated = self._apply_grouped(grouped, False)
            snapshot = [{"entity": e, "id": i, "data_json": d,
                         "created_at": c} for e, i, d, c in rows]
            try:
                if not conn.in_transaction:
                    conn.execute("BEGIN IMMEDIATE")
                dropped = set(self.plan["removed_entities"]) \
                    if self.plan["drop_removed_entities"] else set()
                for entity in dropped:
                    conn.execute("DELETE FROM records WHERE entity = ?",
                                 (entity,))
                for entity, new_rows in migrated.items():
                    for row_id, record in zip(ids.get(entity, []),
                                              new_rows):
                        conn.execute(
                            "UPDATE records SET data_json = ? "
                            "WHERE id = ?",
                            (json.dumps(record, sort_keys=True), row_id))
                conn.execute(
                    "INSERT INTO whole_migrations VALUES (?, ?, ?, ?)",
                    (self.id, datetime.now(timezone.utc).isoformat(),
                     json.dumps(self.plan, sort_keys=True, default=str),
                     json.dumps(snapshot)))
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
            after = conn.execute(
                "SELECT COUNT(*) FROM records").fetchone()[0]
            return {"applied": True, "already_applied": False,
                    "migration_id": self.id,
                    "records_before": len(rows), "records_after": after,
                    "snapshot": True}
        finally:
            if owned:
                conn.close()

    def rollback_sqlite(self, db):
        """Restore the pre-migration snapshot exactly; drop the marker.

        WARNING: this discards any writes made after the migration.
        Raises EV008 when this migration has no stored snapshot.
        """
        return _rollback_sqlite(db, self.id)

    # -- generated code ---------------------------------------------------
    def to_python(self):
        """Standalone executable Python migration source (stdlib only)."""
        plan_json = json.dumps(self.plan, indent=2, sort_keys=True,
                               default=str)
        return f'''"""Generated Whole data migration {self.id}.

Plan: field add (with default) / remove / rename + lifecycle state
remap, generated by whole.evolution from a graph diff.  Idempotent:
applying migrate_records to already-migrated records is a no-op.
Refuses (ValueError) a rename where both keys differ, records for a
removed entity (unless the plan drops them), and a status outside
the new lifecycle with no remap (unless the plan keeps it).
"""
import copy
import json

PLAN = json.loads({plan_json!r})


def _transform(entity, record, spec):
    out = dict(record)
    for rename in spec["rename"]:
        old, new = rename["from"], rename["to"]
        if old in out:
            if new in out and out[new] != out[old]:
                raise ValueError(
                    f"{{entity}} record has both {{old!r}} and {{new!r}} "
                    "with different values; refusing to pick one")
            out[new] = out.pop(old)
    for field in spec["remove"]:
        out.pop(field, None)
    for add in spec["add"]:
        out.setdefault(add["field"], copy.deepcopy(add["default"]))
    for key in {{spec["status_field"], "status"}}:
        value = out.get(key)
        if value in (None, ""):
            continue
        if value in spec["state_remap"]:
            out[key] = spec["state_remap"][value]
        elif spec["new_lifecycle"] and value not in spec["new_lifecycle"]:
            if PLAN["on_unmapped_state"] == "error":
                raise ValueError(
                    f"{{entity}} record status {{value!r}} is not in "
                    f"the new lifecycle {{spec['new_lifecycle']}}")
    return out


def migrate_records(records):
    """{{Entity: [record, ...]}} -> migrated copy; input untouched."""
    out = {{}}
    for entity, rows in records.items():
        if entity in PLAN["removed_entities"]:
            if rows and not PLAN["drop_removed_entities"]:
                raise ValueError(
                    f"{{len(rows)}} record(s) for removed entity "
                    f"{{entity}}; refusing to drop data")
            continue
        spec = PLAN["entities"].get(entity)
        if spec is None:
            if entity in PLAN["added_entities"]:
                out[entity] = copy.deepcopy(rows)
                continue
            raise ValueError(f"records for unknown entity {{entity!r}}")
        out[entity] = [_transform(entity, copy.deepcopy(row), spec)
                       for row in rows]
    for entity in PLAN["added_entities"] + list(PLAN["entities"]):
        out.setdefault(entity, [])
    return out


if __name__ == "__main__":
    print(PLAN["id"], "entities:", sorted(PLAN["entities"]))
'''


def _connect(db):
    if isinstance(db, sqlite3.Connection):
        return db, False
    return sqlite3.connect(str(db)), True


def _require_records_table(conn):
    found = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name='records'").fetchone()
    if not found:
        raise _err("EV006", "SQLite store has no records table; this "
                            "is not a Whole runtime database",
                   ["migrating the wrong database would corrupt it"],
                   "Point apply_sqlite at the runtime db_path.",
                   {})


def _rollback_sqlite(db, migration_id=None):
    conn, owned = _connect(db)
    try:
        _require_records_table(conn)
        has_marker = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name='whole_migrations'").fetchone()
        row = None
        if has_marker:
            if migration_id:
                row = conn.execute(
                    "SELECT migration_id, snapshot_json FROM "
                    "whole_migrations WHERE migration_id = ?",
                    (migration_id,)).fetchone()
            else:
                row = conn.execute(
                    "SELECT migration_id, snapshot_json FROM "
                    "whole_migrations ORDER BY applied_at DESC, "
                    "rowid DESC LIMIT 1").fetchone()
        if row is None:
            raise _err("EV008",
                       "no migration snapshot to roll back to"
                       + (f" for {migration_id}" if migration_id else ""),
                       ["rollback without a snapshot would guess at "
                        "the old data"],
                       "Apply the migration first (it snapshots), or "
                       "restore from a snapshot_sqlite backup.",
                       {"migration_id": migration_id})
        snapshot = json.loads(row[1])
        try:
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM records")
            conn.executemany(
                "INSERT INTO records (entity, id, data_json, created_at) "
                "VALUES (?, ?, ?, ?)",
                [(r["entity"], r["id"], r["data_json"], r["created_at"])
                 for r in snapshot])
            conn.execute("DELETE FROM whole_migrations "
                         "WHERE migration_id = ?", (row[0],))
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        return {"rolled_back": True, "migration_id": row[0],
                "records_restored": len(snapshot)}
    finally:
        if owned:
            conn.close()


def migrate_records(records, old, new=None, **kwargs):
    """One-shot: build a migration old->new and apply it to records."""
    return build_migration(old, new, **kwargs).apply_records(records)


def snapshot_records(records):
    """Deep-copy snapshot of record dicts (rollback = use the copy)."""
    return copy.deepcopy(records)


def snapshot_sqlite(db_path, dest=None):
    """File-level SQLite backup via the sqlite3 backup API.

    Returns the snapshot path (default ``<db_path>.snapshot``).
    """
    dest = str(dest) if dest else f"{db_path}.snapshot"
    source = sqlite3.connect(str(db_path))
    try:
        target = sqlite3.connect(dest)
        try:
            source.backup(target)
        finally:
            target.close()
    finally:
        source.close()
    return dest


def restore_sqlite_snapshot(snapshot_path, db_path):
    """Restore a snapshot_sqlite backup over ``db_path``. Returns path."""
    source = sqlite3.connect(str(snapshot_path))
    try:
        target = sqlite3.connect(str(db_path))
        try:
            source.backup(target)
        finally:
            target.close()
    finally:
        source.close()
    return str(db_path)


def verify_migration(old, new, records=None, **kwargs):
    """Proof report: migrate records, check + simulate the new graph.

    ok iff the new graph has 0 checker errors, every simulator
    scenario passes, and (when records are given) the record count
    survives migration.
    """
    migration = build_migration(old, new, **kwargs)
    new_graph = _coerce_graph(new)
    diags = _check(new_graph)
    errs = _checker_errors(diags)
    results = _simulate(new_graph)
    passed = sum(1 for r in results if r.get("passed"))
    report = {
        "migration_id": migration.id,
        "plan": migration.plan,
        "checker": {"errors": len(errs), "warnings": len(diags) - len(errs),
                    "diagnostics": diags},
        "simulator": {"passed": passed, "total": len(results),
                      "results": results},
        "records_before": None, "records_after": None,
        "migrated_records": None,
    }
    counts_ok = True
    if records is not None:
        def count(value):
            if isinstance(value, list):
                return len(value)
            return sum(len(rows) for rows in value.values())
        migrated = migration.apply_records(records)
        report["records_before"] = count(records)
        report["records_after"] = count(migrated)
        report["migrated_records"] = migrated
        counts_ok = (report["records_before"] == report["records_after"]
                     or migration.plan["drop_removed_entities"])
    report["ok"] = bool(not errs and results and passed == len(results)
                        and counts_ok)
    return report
