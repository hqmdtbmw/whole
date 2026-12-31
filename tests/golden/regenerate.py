#!/usr/bin/env python3
"""Golden hashes for generated output of the 8 clean examples.

For each clean example (every ``examples/*.whole`` except the
deliberately broken one) this records SHA-256 + byte length of:

- the example source itself (so an example edit is distinguishable
  from a generator change),
- ``whole.generator.web_app(graph)`` -- the generated web app, and
- ``whole.generator.manifests(graph)`` -- API + MCP manifests,
  serialised canonically (``json.dumps(..., sort_keys=True,
  indent=2)`` plus a trailing newline).

Generation is deterministic (no timestamps, no randomness, no dict
ordering leaks), so the hashes in ``manifest.json`` either match
exactly or something real changed.

Regenerate after an *intentional* example/generator change:

    python3 tests/golden/regenerate.py

Check without writing (exit 1 and print the drift on mismatch):

    python3 tests/golden/regenerate.py --check

Never hand-edit hashes in ``manifest.json``. If another change lane
touches an example (for example crownry) or generator seeding, rerun
the regeneration command, review the manifest diff like code, and
commit it with that change. ``tests/test_v10_compat.py`` asserts the
committed manifest matches a fresh computation.
"""
import hashlib
import json
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)

from whole.checker import check, errors  # noqa: E402
from whole.compat import SCHEMA_VERSION  # noqa: E402
from whole.generator import manifests, web_app  # noqa: E402
from whole.parser import parse  # noqa: E402

MANIFEST_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "manifest.json")
# The 8 clean examples; broken.whole is the refusal fixture, excluded.
EXAMPLES = ["barbershop", "clinic", "crownry", "inventory",
            "logistics", "lvnchess", "school-fees", "tinyos"]


def _digest(data):
    return {"sha256": hashlib.sha256(data).hexdigest(),
            "bytes": len(data)}


def canonical_manifests(graph):
    """Canonical byte serialisation of manifests(graph) for hashing."""
    return (json.dumps(manifests(graph), sort_keys=True, indent=2)
            + "\n").encode("utf-8")


def compute_golden(root=ROOT):
    """Fresh golden manifest dict for the 8 clean examples."""
    examples = {}
    for name in EXAMPLES:
        rel = os.path.join("examples", name + ".whole")
        with open(os.path.join(root, rel), "rb") as f:
            source = f.read()
        graph = parse(source.decode("utf-8"))
        errs = errors(check(graph))
        if errs:
            raise SystemExit(
                f"{rel} no longer checks clean ({len(errs)} errors); "
                "fix the example before regenerating golden hashes")
        examples[name] = {
            "source": rel.replace(os.sep, "/"),
            "source_sha256": _digest(source)["sha256"],
            "source_bytes": len(source),
            "node_count": len(graph["nodes"]),
            "web_app": _digest(web_app(graph).encode("utf-8")),
            "manifests": _digest(canonical_manifests(graph)),
        }
    return {
        "schema_version": SCHEMA_VERSION,
        "algorithm": "sha256",
        "generated_by": "tests/golden/regenerate.py",
        "regenerate": "python3 tests/golden/regenerate.py",
        "examples": examples,
    }


def render(manifest):
    return json.dumps(manifest, sort_keys=True, indent=2) + "\n"


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    fresh = render(compute_golden())
    if "--check" in argv:
        try:
            with open(MANIFEST_PATH, encoding="utf-8") as f:
                committed = f.read()
        except OSError:
            committed = ""
        if committed == fresh:
            print(f"golden manifest OK ({len(EXAMPLES)} examples)")
            return 0
        old = json.loads(committed).get("examples", {}) if committed else {}
        new = json.loads(fresh)["examples"]
        for name in EXAMPLES:
            if old.get(name) != new[name]:
                print(f"golden drift: {name} "
                      f"(committed={old.get(name)} fresh={new[name]})")
        print("regenerate with: python3 tests/golden/regenerate.py")
        return 1
    with open(MANIFEST_PATH, "w", encoding="utf-8") as f:
        f.write(fresh)
    print(f"wrote {MANIFEST_PATH} ({len(EXAMPLES)} examples)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
