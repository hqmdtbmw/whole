"""v0.6 modules library: inventory, fees, tracking registry modules.

The three modules are extracted from the proof products
(examples/inventory.whole, examples/school-fees.whole,
examples/logistics.whole).  fees carries a real dependency on
payments; demo2.whole composes inventory + payments + tracking.
"""
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole import registry
from whole.checker import check, errors
from whole.evolution import (catalog_from_registry_dir,
                             resolve_dependencies)
from whole.parser import parse
from whole.registry import (RegistryError, expand_file, expand_use,
                            install, list_modules, load_module,
                            verify_module)
from whole.simulator import simulate

ROOT = os.path.join(os.path.dirname(__file__), "..")
REGISTRY = os.path.join(ROOT, "registry")
NEW_MODULES = ("fees", "inventory", "tracking")

EXPECTED_CONTRACTS = {
    "inventory": {
        "dependencies": [],
        "provides": {
            "budgets": ["MonthlyStock"],
            "consents": ["AgentRestock"],
            "entities": ["Order", "Product"],
            "operations": ["AddProduct", "ArchiveProduct", "SellItem"],
            "workflows": ["WeeklyCount"],
        },
        "requires": {"actors": ["Cashier", "Owner"]},
    },
    "fees": {
        "dependencies": [{"name": "payments", "version": "1.0.0"}],
        "provides": {
            "consents": ["InstalmentMandate"],
            "entities": ["Invoice", "Mandate", "Student"],
            "logics": ["InstalmentPlan"],
            "operations": ["EnrolStudent", "GrantMandate",
                           "IssueInvoice", "PayInstalment",
                           "RevokeMandate", "SendFeeReminder"],
            "policies": ["Reminders"],
            "workflows": ["FeeReminders", "InstalmentSchedule"],
        },
        # Payment / Pay / Money are required of, and supplied by,
        # the payments dependency -- fees provides none of them.
        "requires": {"actors": ["Bursar", "Customer", "Parent"],
                     "entities": ["Payment"],
                     "operations": ["Pay"],
                     "policies": ["Money"]},
    },
    "tracking": {
        "dependencies": [],
        "provides": {
            "consents": ["LocationSharing"],
            "entities": ["Courier", "Delivery", "Parcel"],
            "logics": ["AssignmentRule"],
            "operations": ["AssignDelivery", "BookParcel",
                           "CancelDelivery", "ConfirmDelivered",
                           "GoOffDuty", "MarkFailed", "MarkInTransit",
                           "MarkOutForDelivery", "MarkPickedUp",
                           "RegisterCourier", "ScheduleReturn"],
            "policies": ["Custody"],
            "workflows": ["FailedDeliveryRetry"],
        },
        "requires": {"actors": ["Courier", "Customer", "Dispatcher"]},
    },
}

HOST = """product Host {
  outcome: "A host product using v0.6 capability modules."
  targets: [web, agent_mcp]
}

__ACTORS__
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

policy Access {
  rule: "actors see only their own data"
}
"""


def host(actors, uses, steps="open_host"):
    return (HOST.replace("__ACTORS__",
                         "".join(f"actor {a}\n" for a in actors))
                .replace("__USES__", uses)
                .replace("__STEPS__", steps))


def scenario(results, name):
    matches = [r for r in results if r["scenario"] == name]
    assert len(matches) == 1, (name, [r["scenario"] for r in results])
    return matches[0]


class TestNewModulesShipped(unittest.TestCase):
    def test_registry_lists_eight_verified_modules(self):
        entries = list_modules(REGISTRY)
        self.assertEqual([e["name"] for e in entries],
                         ["booking", "curriculum", "fees", "inventory",
                          "mentorship", "payments", "swiss", "tracking"])
        for entry in entries:
            self.assertTrue(entry["verified"], entry)
            self.assertEqual(entry["version"], "1.0.0")
            self.assertEqual(entry["evidence"]["checker"],
                             {"errors": 0, "warnings": 0, "codes": []})
            sim = entry["evidence"]["simulator"]
            self.assertGreater(sim["total"], 0)
            self.assertEqual(sim["passed"], sim["total"])

    def test_contracts_dependencies_and_provenance(self):
        for name in NEW_MODULES:
            with self.subTest(module=name):
                module = load_module(os.path.join(REGISTRY, name))
                manifest = module.manifest
                expected = EXPECTED_CONTRACTS[name]
                self.assertEqual(manifest["schema"],
                                 "whole-capability/1")
                self.assertEqual(manifest["author"],
                                 "Whole contributors")
                self.assertEqual(manifest["license"], "Apache-2.0")
                self.assertEqual(manifest["dependencies"],
                                 expected["dependencies"])
                self.assertEqual(module.provides, expected["provides"])
                self.assertEqual(module.requires, expected["requires"])
                # provides exactly matches the fragment's nodes.
                graph = parse(module.fragment)
                self.assertNotIn("product",
                                 {n["kind"] for n in graph["nodes"]})
                # SBOM files + provenance recompute exactly.
                self.assertEqual({f["path"] for f in manifest["files"]},
                                 {"README.md", "fragment.whole"})
                for entry in manifest["files"]:
                    self.assertRegex(entry["sha256"], r"^[0-9a-f]{64}$")
                    self.assertEqual(entry["bytes"],
                                     len(module.files[entry["path"]]))
                self.assertEqual(
                    manifest["provenance"]["content_hash"],
                    registry.content_hash(module.fragment.encode(),
                                          manifest))
                # Recorded evidence is the gate evidence: clean.
                self.assertEqual(manifest["evidence"]["checker"]
                                 ["errors"], 0)
                recorded = manifest["evidence"]["simulator"]
                self.assertEqual(recorded["passed"], recorded["total"])
                report = verify_module(name, registry_dir=REGISTRY)
                self.assertTrue(report["ok"], report)
                self.assertEqual(report["evidence"]["checker"]
                                 ["errors"], 0)
                fresh = report["evidence"]["simulator"]
                self.assertEqual(fresh["passed"], fresh["total"])

    def test_tampered_new_module_fails_verification(self):
        tmp = tempfile.mkdtemp(prefix="whole-modules-v06-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        copied = os.path.join(tmp, "inventory")
        shutil.copytree(os.path.join(REGISTRY, "inventory"), copied)
        with open(os.path.join(copied, "fragment.whole"), "a") as f:
            f.write("\n# silently changed after publishing\n")
        report = verify_module(copied, registry_dir=tmp)
        self.assertFalse(report["ok"])
        self.assertIn("R004",
                      {d["code"] for d in report["diagnostics"]})


class TestDemo2Composition(unittest.TestCase):
    def test_demo2_expands_checks_and_simulates_clean(self):
        source = expand_file(os.path.join(REGISTRY, "demo2.whole"),
                             REGISTRY)
        self.assertNotIn("\nuse ", "\n" + source)
        for name in ("inventory", "payments", "tracking"):
            self.assertIn(f"# --- use {name}@1.0.0", source)
        graph = parse(source)
        names = {n["id"] for n in graph["nodes"]}
        self.assertTrue(
            {"entity:Product", "entity:Order",
             "operation:SellItem", "entity:Payment",
             "operation:Pay", "policy:Money", "entity:Parcel",
             "entity:Delivery", "operation:AssignDelivery",
             "operation:ConfirmDelivered"} <= names)
        diags = check(graph)
        self.assertEqual(errors(diags), [], diags)
        self.assertEqual(diags, [], diags)  # no warnings either
        results = simulate(graph)
        self.assertTrue(results
                        and all(r["passed"] for r in results), results)
        # The extracted behaviours are exercised, not just declared:
        # oversell guard, stock decrement, courier capacity moves.
        for name in ("SellItem decrements Product.stock",
                     "SellItem oversell rejected "
                     "(stock never negative)",
                     "AssignDelivery increments "
                     "Courier.active_deliveries",
                     "ConfirmDelivered decrements "
                     "Courier.active_deliveries",
                     "MarkFailed increments Delivery.attempts"):
            self.assertTrue(scenario(results, name)["passed"], name)


class TestFeesDependency(unittest.TestCase):
    FEES_HOST_ACTORS = ["Parent", "Bursar", "Customer", "Barber"]

    def test_use_fees_pulls_payments_first_exactly_once(self):
        source = expand_use(
            host(self.FEES_HOST_ACTORS, "use fees\nuse booking\n",
                 steps="EnrolStudent, IssueInvoice, GrantMandate, "
                       "PayInstalment, BookHaircut, receipt"),
            REGISTRY)
        self.assertLess(source.index("# --- use payments@1.0.0"),
                        source.index("# --- use fees@1.0.0"))
        self.assertEqual(source.count("entity Payment {"), 1)
        self.assertEqual(source.count("policy Money {"), 1)
        graph = parse(source)
        self.assertEqual(check(graph), [])
        results = simulate(graph)
        self.assertTrue(all(r["passed"] for r in results), results)
        for name in ("PayInstalment creates Payment",
                     "PayInstalment increments Invoice.paid_total",
                     "GrantMandate creates Mandate",
                     "RevokeMandate moves Mandate to revoked"):
            self.assertTrue(scenario(results, name)["passed"], name)

    def test_explicit_payments_and_fees_do_not_double_expand(self):
        source = expand_use(
            host(self.FEES_HOST_ACTORS, "use payments\nuse fees\n",
                 steps="GrantMandate, PayInstalment"),
            REGISTRY)
        self.assertEqual(source.count("# --- use payments@1.0.0"), 1)
        self.assertEqual(source.count("entity Payment {"), 1)
        self.assertEqual(check(parse(source)), [])

    def test_evolution_resolver_resolves_the_dependency(self):
        catalog = catalog_from_registry_dir(REGISTRY)
        self.assertEqual(sorted(catalog),
                         ["booking", "curriculum", "fees", "inventory",
                          "mentorship", "payments", "swiss", "tracking"])
        res = resolve_dependencies(["fees@^1.0.0"],
                                   registry_dir=REGISTRY)
        self.assertTrue(res["ok"])
        self.assertEqual(res["resolved"],
                         {"payments": "1.0.0", "fees": "1.0.0"})
        self.assertLess(res["order"].index("payments"),
                        res["order"].index("fees"))
        fees = [m for m in res["modules"] if m["name"] == "fees"][0]
        self.assertEqual(fees["dependencies"],
                         [{"name": "payments", "spec": "1.0.0",
                           "resolved_version": "1.0.0"}])
        closure = resolve_dependencies(
            ["inventory", "tracking", "fees"], registry_dir=REGISTRY)
        self.assertEqual(set(closure["resolved"]),
                         {"inventory", "tracking", "fees", "payments"})
        self.assertLess(closure["order"].index("payments"),
                        closure["order"].index("fees"))

    def test_install_fees_installs_payments_recursively(self):
        tmp = tempfile.mkdtemp(prefix="whole-modules-v06-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        dest = os.path.join(tmp, "app-registry")
        install("fees", REGISTRY, dest)
        self.assertTrue(os.path.isdir(os.path.join(dest, "fees")))
        self.assertTrue(os.path.isdir(os.path.join(dest, "payments")))
        source = expand_use(
            host(["Parent", "Bursar", "Customer"], "use fees\n",
                 steps="GrantMandate, PayInstalment"), dest)
        self.assertEqual(errors(check(parse(source))), [])


class TestCollisionsAndRequirements(unittest.TestCase):
    def test_host_node_colliding_with_module_is_r002(self):
        source = host(["Owner", "Cashier"], "use inventory\n",
                      steps="SellItem")
        source = source.replace(
            "use inventory\n",
            "entity Product {\n"
            "  fields: [sku, status]\n"
            "  lifecycle: [active, archived]\n"
            '  invariant: "sku is unique"\n'
            '  privacy: "visible to Owner"\n}\n\nuse inventory\n')
        with self.assertRaises(RegistryError) as cm:
            expand_use(source, REGISTRY)
        self.assertEqual(cm.exception.diagnostic["code"], "R002")
        self.assertIn("entity:Product",
                      cm.exception.diagnostic["message"])

    def test_host_money_policy_collides_with_fees_dependency(self):
        # fees itself provides no Money, but its payments dependency
        # does: a host Money policy is a collision, never an override.
        source = host(["Parent", "Bursar", "Customer"], "use fees\n",
                      steps="PayInstalment")
        source += ('\npolicy Money {\n'
                   '  rule: "host money rule"\n}\n')
        with self.assertRaises(RegistryError) as cm:
            expand_use(source, REGISTRY)
        self.assertEqual(cm.exception.diagnostic["code"], "R002")
        self.assertIn("policy:Money",
                      cm.exception.diagnostic["message"])

    def test_unsatisfied_requirements_are_r003(self):
        # tracking without a Dispatcher actor.
        with self.assertRaises(RegistryError) as cm:
            expand_use(host(["Customer", "Courier"], "use tracking\n",
                            steps="BookParcel"), REGISTRY)
        self.assertEqual(cm.exception.diagnostic["code"], "R003")
        self.assertIn("actor Dispatcher",
                      cm.exception.diagnostic["message"])
        # fees without the Customer actor its payments dependency
        # requires: the requirement surfaces, it is not injected.
        with self.assertRaises(RegistryError) as cm:
            expand_use(host(["Parent", "Bursar"], "use fees\n",
                            steps="PayInstalment"), REGISTRY)
        self.assertEqual(cm.exception.diagnostic["code"], "R003")
        self.assertIn("actor Customer",
                      cm.exception.diagnostic["message"])

    def test_whole_library_composes_without_collisions(self):
        actors = ["Customer", "Barber", "Owner", "Cashier", "Parent",
                  "Bursar", "Courier", "Dispatcher"]
        uses = "".join(f"use {name}\n" for name in
                       ("booking", "inventory", "fees", "tracking"))
        source = expand_use(
            host(actors, uses,
                 steps="BookHaircut, SellItem, PayInstalment, "
                       "BookParcel, ConfirmDelivered"),
            REGISTRY)
        # payments arrives once, as the fees dependency.
        self.assertEqual(source.count("# --- use payments@1.0.0"), 1)
        graph = parse(source)
        self.assertEqual(check(graph), [])
        results = simulate(graph)
        self.assertTrue(all(r["passed"] for r in results),
                        [r for r in results if not r["passed"]])


if __name__ == "__main__":
    unittest.main()
