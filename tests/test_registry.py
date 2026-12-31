import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole import registry
from whole.parser import parse
from whole.checker import check, errors
from whole.registry import (RegistryError, expand_use, expand_file,
                            install, list_modules, load_module,
                            publish_local, verify_module)
from whole.simulator import simulate

ROOT = os.path.join(os.path.dirname(__file__), "..")
REGISTRY = os.path.join(ROOT, "registry")

HOST = """product Host {
  outcome: "A host product using capabilities."
  targets: [web, agent_mcp]
}

actor Customer
actor Barber

__USES__
journey Main {
  steps: [__STEPS__]
  empty: "nothing yet: offer the first step"
  error: "failed: keep the work, offer a retry"
  offline: "queue and reconcile on reconnect"
}

design HostDesign {
  palette: "white ground, ink text, one green accent; bright"
  type: "one grotesque for headlines, one sans for body"
  voice: "direct and exact"
  motion: "fast and physical"
  background: "#FFFFFF"
  ink: "#111111"
  accent: "#1F7A44"
  font: "Inter, system-ui, sans-serif"
}

surface HostApp {
  journeys: [Main]
  design: HostDesign
}
"""


def host(uses, steps="open_host"):
    return HOST.replace("__USES__", uses).replace("__STEPS__", steps)


def write_module(base, name, fragment, provides, requires=None,
                 dependencies=None, version="1.0.0", extra=None):
    path = os.path.join(base, name)
    os.makedirs(path, exist_ok=True)
    manifest = {
        "schema": "whole-capability/1", "name": name, "version": version,
        "description": f"test module {name}", "author": "Tests",
        "license": "MIT", "dependencies": dependencies or [],
        "contracts": {"provides": provides, "requires": requires or {}},
    }
    if extra:
        manifest.update(extra)
    with open(os.path.join(path, "manifest.json"), "w") as f:
        json.dump(manifest, f)
    with open(os.path.join(path, "fragment.whole"), "w") as f:
        f.write(fragment)
    return path


NOTE_FRAGMENT = """entity Note {
  fields: [title, status]
  lifecycle: [draft, published, archived]
  invariant: "title is unique among published notes"
  privacy: "visible to Customer only"
}

operation WriteNote {
  actor: Customer
  input: [title]
  effect: "create Note with status draft"
  failure: "DuplicateTitle: open the existing note instead"
  offline: "queue and reconcile on reconnect"
}
"""


class TestShippedRegistry(unittest.TestCase):
    def test_shipped_modules_list_verified_with_evidence(self):
        entries = list_modules(REGISTRY)
        self.assertEqual([e["name"] for e in entries],
                         ["booking", "curriculum", "fees", "inventory", "mentorship",
                          "payments", "swiss", "tracking"])
        for entry in entries:
            self.assertTrue(entry["verified"], entry)
            self.assertEqual(entry["version"], "1.0.0")
            self.assertTrue(entry["author"] and entry["license"])
            self.assertEqual(entry["evidence"]["checker"]["errors"], 0)
            sim = entry["evidence"]["simulator"]
            self.assertGreater(sim["total"], 0)
            self.assertEqual(sim["passed"], sim["total"])

    def test_manifest_is_sbom_with_hashes_and_contracts(self):
        for name in ("booking", "payments"):
            module = load_module(os.path.join(REGISTRY, name))
            m = module.manifest
            self.assertEqual(m["schema"], "whole-capability/1")
            paths = {f["path"] for f in m["files"]}
            self.assertIn("fragment.whole", paths)
            for f in m["files"]:
                self.assertRegex(f["sha256"], r"^[0-9a-f]{64}$")
                self.assertEqual(f["bytes"],
                                 len(module.files[f["path"]]))
            self.assertRegex(m["provenance"]["content_hash"],
                             r"^[0-9a-f]{64}$")
            self.assertEqual(
                m["provenance"]["content_hash"],
                registry.content_hash(module.fragment.encode(), m))
            self.assertTrue(m["contracts"]["provides"])
            report = verify_module(name, registry_dir=REGISTRY)
            self.assertTrue(report["ok"], report)

    def test_demo_product_expands_checks_and_simulates_clean(self):
        source = expand_file(os.path.join(REGISTRY, "demo.whole"), REGISTRY)
        self.assertNotIn("\nuse ", "\n" + source)
        self.assertIn("# --- use booking@1.0.0", source)
        self.assertIn("# --- use payments@1.0.0", source)
        graph = parse(source)
        names = {n["id"] for n in graph["nodes"]}
        self.assertTrue({"entity:Booking", "operation:BookHaircut",
                         "operation:CancelBooking", "entity:Payment",
                         "operation:Pay", "policy:Money"} <= names)
        diags = check(graph)
        self.assertEqual(errors(diags), [], diags)
        self.assertEqual(diags, [], diags)  # no warnings either
        results = simulate(graph)
        self.assertTrue(results and all(r["passed"] for r in results),
                        results)

    def test_demo_not_in_examples_so_benchmark_skips_it(self):
        self.assertFalse(os.path.exists(
            os.path.join(ROOT, "examples", "registry-demo.whole")))


class TestExpandUse(unittest.TestCase):
    def test_no_use_lines_returns_source_unchanged(self):
        source = host("")
        self.assertEqual(expand_use(source, "/nonexistent"), source)

    def test_missing_module_and_version_are_r001(self):
        with self.assertRaises(RegistryError) as cm:
            expand_use(host("use nope\n"), REGISTRY)
        self.assertEqual(cm.exception.diagnostic["code"], "R001")
        with self.assertRaises(RegistryError) as cm:
            expand_use(host("use booking@9.9.9\n"), REGISTRY)
        self.assertEqual(cm.exception.diagnostic["code"], "R001")
        self.assertIn("1.0.0", cm.exception.diagnostic["message"])

    def test_malformed_and_duplicate_use(self):
        for source, code in [(host("use Booking\n"), "R008"),
                             (host("use booking extra\n"), "R008"),
                             (host("use booking\nuse booking\n"), "R007")]:
            with self.assertRaises(RegistryError) as cm:
                expand_use(source, REGISTRY)
            self.assertEqual(cm.exception.diagnostic["code"], code, source)

    def test_collision_with_host_is_r002_not_override(self):
        source = host("use booking\n").replace(
            "actor Barber\n",
            "actor Barber\n\nentity Booking {\n"
            "  fields: [slot, status]\n"
            "  lifecycle: [requested, cancelled]\n"
            '  invariant: "slot is unique"\n'
            '  privacy: "visible to Customer"\n}\n')
        with self.assertRaises(RegistryError) as cm:
            expand_use(source, REGISTRY)
        self.assertEqual(cm.exception.diagnostic["code"], "R002")
        self.assertIn("entity:Booking",
                      cm.exception.diagnostic["message"])

    def test_unsatisfied_requirement_is_r003(self):
        source = host("use booking\n").replace("actor Barber\n", "")
        with self.assertRaises(RegistryError) as cm:
            expand_use(source, REGISTRY)
        self.assertEqual(cm.exception.diagnostic["code"], "R003")
        self.assertIn("actor Barber", cm.exception.diagnostic["message"])
        self.assertIn("Declare", cm.exception.diagnostic["repair"])

    def test_expansion_is_deterministic(self):
        source = host("use payments\nuse booking\n",
                      steps="BookHaircut, Pay")
        self.assertEqual(expand_use(source, REGISTRY),
                         expand_use(source, REGISTRY))


class TestPublishVerifyInstall(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="whole-registry-test-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.src = os.path.join(self.tmp, "src")
        self.reg = os.path.join(self.tmp, "registry")
        os.makedirs(self.src)
        os.makedirs(self.reg)

    def publish_note(self, **kw):
        path = write_module(
            self.src, "notes", NOTE_FRAGMENT,
            {"entities": ["Note"], "operations": ["WriteNote"]},
            requires={"actors": ["Customer"]}, **kw)
        return publish_local(path, self.reg)

    def test_publish_verify_install_expand_roundtrip(self):
        manifest = self.publish_note()
        self.assertEqual(manifest["evidence"]["checker"]["errors"], 0)
        self.assertTrue(os.path.isfile(
            os.path.join(self.reg, "notes", "manifest.json")))
        self.assertTrue(verify_module("notes", registry_dir=self.reg)["ok"])
        self.assertEqual([e["name"] for e in list_modules(self.reg)],
                         ["notes"])
        # Republishing the same name+version refuses without overwrite.
        with self.assertRaises(RegistryError) as cm:
            self.publish_note()
        self.assertEqual(cm.exception.diagnostic["code"], "R007")
        dest = os.path.join(self.tmp, "app-registry")
        installed = install("notes", self.reg, dest)
        self.assertEqual(installed, os.path.join(dest, "notes"))
        # Idempotent re-install of identical bytes.
        self.assertEqual(install("notes", self.reg, dest), installed)
        expanded = expand_use(host("use notes\n", steps="WriteNote"), dest)
        graph = parse(expanded)
        self.assertEqual(errors(check(graph)), [])
        self.assertTrue(all(r["passed"] for r in simulate(graph)))

    def test_tampered_fragment_fails_verify_list_install_expand(self):
        self.publish_note()
        fragment = os.path.join(self.reg, "notes", "fragment.whole")
        with open(fragment, "a") as f:
            f.write("\n# silently changed after publishing\n")
        report = verify_module("notes", registry_dir=self.reg)
        self.assertFalse(report["ok"])
        self.assertIn("R004", {d["code"] for d in report["diagnostics"]})
        self.assertEqual(list_modules(self.reg), [])
        listed = list_modules(self.reg, include_unverified=True)
        self.assertEqual(len(listed), 1)
        self.assertFalse(listed[0]["verified"])
        with self.assertRaises(RegistryError):
            install("notes", self.reg, os.path.join(self.tmp, "dest"))
        with self.assertRaises(RegistryError) as cm:
            expand_use(host("use notes\n", steps="WriteNote"), self.reg)
        self.assertEqual(cm.exception.diagnostic["code"], "R004")

    def test_tampered_manifest_field_fails_provenance(self):
        self.publish_note()
        path = os.path.join(self.reg, "notes", "manifest.json")
        with open(path) as f:
            manifest = json.load(f)
        manifest["author"] = "Someone Else"
        with open(path, "w") as f:
            json.dump(manifest, f)
        report = verify_module("notes", registry_dir=self.reg)
        self.assertFalse(report["ok"])
        self.assertIn("R004", {d["code"] for d in report["diagnostics"]})

    def test_gate_rejects_broken_module_and_writes_nothing(self):
        broken = NOTE_FRAGMENT.replace(
            '  failure: "DuplicateTitle: open the existing note instead"\n',
            "")
        path = write_module(
            self.src, "notes", broken,
            {"entities": ["Note"], "operations": ["WriteNote"]},
            requires={"actors": ["Customer"]})
        with self.assertRaises(RegistryError) as cm:
            publish_local(path, self.reg)
        self.assertEqual(cm.exception.diagnostic["code"], "R006")
        self.assertFalse(os.path.exists(os.path.join(self.reg, "notes")))
        self.assertEqual(list_modules(self.reg), [])

    def test_gate_rejects_simulator_failure(self):
        path = write_module(
            self.src, "notes", NOTE_FRAGMENT,
            {"entities": ["Note"], "operations": ["WriteNote"]},
            requires={"actors": ["Customer"]})
        failing = [{"scenario": "forced failure", "passed": False,
                    "detail": "test double"}]
        with mock.patch.object(registry, "simulate", return_value=failing):
            with self.assertRaises(RegistryError) as cm:
                publish_local(path, self.reg)
        self.assertEqual(cm.exception.diagnostic["code"], "R006")
        self.assertIn("simulator", cm.exception.diagnostic["message"])
        self.assertFalse(os.path.exists(os.path.join(self.reg, "notes")))

    def test_contract_mismatch_and_product_fragment_rejected(self):
        path = write_module(
            self.src, "notes", NOTE_FRAGMENT,
            {"entities": ["Note"]},  # WriteNote undeclared: lying contract
            requires={"actors": ["Customer"]})
        with self.assertRaises(RegistryError) as cm:
            publish_local(path, self.reg)
        self.assertEqual(cm.exception.diagnostic["code"], "R005")
        path = write_module(
            self.src, "wholething",
            'product WholeThing {\n  outcome: "x"\n  targets: [web]\n}\n',
            {"products": ["WholeThing"]})
        with self.assertRaises(RegistryError) as cm:
            publish_local(path, self.reg)
        self.assertEqual(cm.exception.diagnostic["code"], "R005")

    def test_undeclared_actor_reference_fails_gate(self):
        # Operation actor neither provided nor required: contract is
        # incomplete, so the host wrap cannot satisfy the checker.
        path = write_module(
            self.src, "notes", NOTE_FRAGMENT,
            {"entities": ["Note"], "operations": ["WriteNote"]},
            requires={})
        with self.assertRaises(RegistryError) as cm:
            publish_local(path, self.reg)
        self.assertEqual(cm.exception.diagnostic["code"], "R006")

    def test_dependencies_expand_first_and_install_recursively(self):
        self.publish_note()
        reminder = """operation RemindNote {
  actor: Customer
  input: [note]
  effect: "move Note to published"
  failure: "AlreadyPublished: show the published note"
  offline: "queue and reconcile on reconnect"
}
"""
        path = write_module(
            self.src, "reminders", reminder,
            {"operations": ["RemindNote"]},
            requires={"actors": ["Customer"], "entities": ["Note"]},
            dependencies=[{"name": "notes", "version": "1.0.0"}])
        publish_local(path, self.reg)
        expanded = expand_use(host("use reminders\n", steps="RemindNote"),
                              self.reg)
        self.assertLess(expanded.index("entity Note"),
                        expanded.index("operation RemindNote"))
        self.assertEqual(expanded.count("entity Note {"), 1)
        graph = parse(expanded)
        self.assertEqual(errors(check(graph)), [])
        dest = os.path.join(self.tmp, "app-registry")
        install("reminders", self.reg, dest)
        self.assertTrue(os.path.isdir(os.path.join(dest, "notes")))
        self.assertTrue(os.path.isdir(os.path.join(dest, "reminders")))

    def test_dependency_cycle_is_r007(self):
        for name, dep in (("alpha", "beta"), ("beta", "alpha")):
            write_module(
                self.reg, name,
                f"policy {name.title()}Rule {{\n"
                f'  rule: "{name} rule"\n}}\n',
                {"policies": [f"{name.title()}Rule"]},
                dependencies=[{"name": dep, "version": "1.0.0"}])
        with self.assertRaises(RegistryError) as cm:
            expand_use(host("use alpha\n"), self.reg)
        self.assertEqual(cm.exception.diagnostic["code"], "R007")

    def test_collision_between_two_modules_is_r002(self):
        self.publish_note()
        other = NOTE_FRAGMENT.replace("WriteNote", "DraftNote")
        path = write_module(
            self.src, "other-notes", other,
            {"entities": ["Note"], "operations": ["DraftNote"]},
            requires={"actors": ["Customer"]})
        publish_local(path, self.reg)
        with self.assertRaises(RegistryError) as cm:
            expand_use(host("use notes\nuse other-notes\n"), self.reg)
        self.assertEqual(cm.exception.diagnostic["code"], "R002")
        self.assertIn("entity:Note", cm.exception.diagnostic["message"])

    def test_single_file_bundle_publishes_to_directory(self):
        bundle = {
            "schema": "whole-capability/1", "name": "notes",
            "version": "1.0.0", "description": "bundle", "author": "Tests",
            "license": "MIT", "dependencies": [],
            "contracts": {
                "provides": {"entities": ["Note"],
                              "operations": ["WriteNote"]},
                "requires": {"actors": ["Customer"]}},
            "fragment": NOTE_FRAGMENT,
        }
        path = os.path.join(self.src, "notes.capability.json")
        with open(path, "w") as f:
            json.dump(bundle, f)
        publish_local(path, self.reg)
        self.assertTrue(os.path.isfile(
            os.path.join(self.reg, "notes", "fragment.whole")))
        self.assertTrue(verify_module("notes", registry_dir=self.reg)["ok"])


if __name__ == "__main__":
    unittest.main()
