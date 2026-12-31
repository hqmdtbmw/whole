import copy
import json
import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole.checker import check, errors
from whole.evolution import (
    EvolutionError, build_migration, catalog_from_manifests,
    catalog_from_registry_dir, diff_graphs, diff_sources, fetch_plan,
    install_from_hosted, install_resolution_local, migrate_records,
    parse_requirement, parse_version, resolution_report,
    resolve_dependencies, restore_sqlite_snapshot, satisfies,
    snapshot_records, snapshot_sqlite, verify_migration,
)
from whole.hosted import make_hosted_server
from whole.parser import parse
from whole.registry import expand_use, publish_local
from whole.runtime import WholeRuntime
from whole.simulator import simulate

ROOT = os.path.join(os.path.dirname(__file__), "..")
REGISTRY = os.path.join(ROOT, "registry")


def manifest(name, version="1.0.0", deps=None):
    return {"name": name, "version": version,
            "dependencies": [{"name": d[0], "version": d[1]}
                             for d in (deps or [])]}


HEAD = """product TrimBook {
  outcome: "Customers book haircuts."
  targets: [web, agent_mcp]
}
actor Customer
actor Barber
"""

TAIL = """
journey Book {
  steps: [choose_slot, BookHaircut, confirmation]
  empty: "no slots: offer tomorrow"
  error: "slot taken: offer nearest"
  offline: "queue and confirm on reconnect"
}
design TrimDesign {
  palette: "warm cream ground, ink text, one yellow accent; bright daylight"
  type: "one grotesque for headlines, one sans for body"
  voice: "direct and warm"
  motion: "fast and physical"
  background: "#EEE2B2"
  ink: "#111212"
  accent: "#8A6100"
  font: "Inter, system-ui, sans-serif"
}
surface CustomerApp {
  journeys: [Book]
  design: TrimDesign
}
"""

V1 = HEAD + """
entity Booking {
  fields: [customer: Text, phone: Text, note: Text, legacy_code: Text, status: Status]
  lifecycle: [requested, confirmed, completed, cancelled]
  invariant: "phone is unique"
  privacy: "visible to the customer and barber"
}
operation BookHaircut {
  actor: Customer
  input: [customer: Text, phone: Text, note: Text]
  effect: "create Booking with status requested"
  failure: "SlotTaken: offer nearest free slots"
  offline: "queue on device"
}
""" + TAIL

# v2: phone -> contact_phone (rename), legacy_code removed,
# priority + email added, requested -> pending (state remap),
# CancelBooking added, BookHaircut input/effect changed.
V2 = HEAD + """
entity Booking {
  fields: [customer: Text, contact_phone: Text, note: Text, priority: Quantity, email: Email optional, status: Status]
  lifecycle: [pending, confirmed, completed, cancelled]
  invariant: "contact_phone is unique"
  privacy: "visible to the customer and barber"
}
operation BookHaircut {
  actor: Customer
  input: [customer: Text, contact_phone: Text, note: Text]
  effect: "create Booking with status pending"
  failure: "SlotTaken: offer nearest free slots"
  offline: "queue on device"
}
operation CancelBooking {
  actor: Customer
  input: [booking]
  effect: "move Booking to cancelled"
  failure: "AlreadyCompleted: offer to book again"
  offline: "queue cancellation"
}
""" + TAIL

RECORDS = {"Booking": [
    {"customer": "Ada", "phone": "+2341", "note": "fade",
     "legacy_code": "L1", "status": "requested"},
    {"customer": "Tunde", "phone": "+2342", "note": "",
     "legacy_code": "L2", "status": "confirmed"},
]}

REMAP = {"Booking": {"requested": "pending"}}


class VersionSpecTest(unittest.TestCase):
    def test_parse_version(self):
        self.assertEqual(parse_version("1.2.3"), (1, 2, 3))
        with self.assertRaises(EvolutionError) as ctx:
            parse_version("1.2")
        self.assertEqual(ctx.exception.code, "EV004")
        self.assertEqual(ctx.exception.diagnostic["severity"], "error")
        self.assertTrue(ctx.exception.diagnostic["repair"])

    def test_spec_forms(self):
        cases = [
            ("1.0.0", "1.0.0", True), ("1.0.1", "1.0.0", False),
            ("1.5.0", ">=1.0.0,<2.0.0", True),
            ("2.0.0", ">=1.0.0,<2.0.0", False),
            ("1.9.9", "^1.2.0", True), ("2.0.0", "^1.2.0", False),
            ("1.1.0", "^1.2.0", False),
            ("0.2.9", "^0.2.0", True), ("0.3.0", "^0.2.0", False),
            ("0.0.3", "^0.0.3", True), ("0.0.4", "^0.0.3", False),
            ("1.2.9", "~1.2.0", True), ("1.3.0", "~1.2.0", False),
            ("1.9.0", "1.x", True), ("2.0.0", "1.x", False),
            ("1.2.9", "1.2.x", True), ("1.3.0", "1.2.x", False),
            ("9.9.9", "*", True), ("9.9.9", None, True),
            ("1.2.0", "!=1.2.0", False), ("1.2.1", "!=1.2.0", True),
            ("1.2.5", "1.2", True), ("1.3.0", "1.2", False),
            ("1.0.0", ">0.9.0,<=1.0.0", True),
        ]
        for version, spec, expected in cases:
            self.assertEqual(satisfies(version, spec), expected,
                             f"{version} vs {spec}")

    def test_parse_requirement_forms_and_invalid(self):
        self.assertEqual(parse_requirement("booking")["spec"], "*")
        self.assertEqual(parse_requirement("booking@^1.0.0")["spec"],
                         "^1.0.0")
        self.assertEqual(
            parse_requirement({"name": "booking", "version": "1.0.0"})
            ["spec"], "1.0.0")
        for bad in ("Booking@1.0.0", "booking@=>1.0.0", "@1.0.0", ""):
            with self.assertRaises(EvolutionError) as ctx:
                parse_requirement(bad)
            self.assertEqual(ctx.exception.code, "EV004", bad)


class ResolverTest(unittest.TestCase):
    def test_transitive_closure_highest_version_deps_first(self):
        catalog = [
            manifest("app", "1.0.0", [("booking", ">=1.0.0,<2.0.0"),
                                      ("payments", "^1.0.0")]),
            manifest("booking", "1.0.0", [("calendar", "~1.1.0")]),
            manifest("booking", "1.2.0", [("calendar", "~1.1.0")]),
            manifest("booking", "2.0.0"),
            manifest("payments", "1.0.0"),
            manifest("payments", "1.1.0"),
            manifest("calendar", "1.1.0"),
            manifest("calendar", "1.1.5"),
            manifest("calendar", "1.2.0"),
        ]
        res = resolve_dependencies(["app"], manifests=catalog)
        self.assertEqual(res["resolved"], {
            "app": "1.0.0", "booking": "1.2.0", "payments": "1.1.0",
            "calendar": "1.1.5"})
        self.assertLess(res["order"].index("calendar"),
                        res["order"].index("booking"))
        self.assertLess(res["order"].index("booking"),
                        res["order"].index("app"))
        json.dumps(res)  # JSON-serialisable

    def test_backtracking_picks_older_version_that_resolves(self):
        catalog = [
            manifest("a", "2.0.0", [("c", "2.0.0")]),
            manifest("a", "1.0.0", [("c", "1.0.0")]),
            manifest("c", "1.0.0"), manifest("c", "2.0.0"),
        ]
        res = resolve_dependencies(["a", "c@1.0.0"], manifests=catalog)
        self.assertEqual(res["resolved"], {"a": "1.0.0", "c": "1.0.0"})

    def test_conflict_two_incompatible_pins(self):
        catalog = [
            manifest("a", deps=[("c", "1.0.0")]),
            manifest("b", deps=[("c", "2.0.0")]),
            manifest("c", "1.0.0"), manifest("c", "2.0.0"),
        ]
        with self.assertRaises(EvolutionError) as ctx:
            resolve_dependencies(["a", "b"], manifests=catalog)
        err = ctx.exception
        self.assertEqual(err.code, "EV002")
        self.assertEqual(err.details["name"], "c")
        sources = {r["source"] for r in err.details["requirements"]}
        self.assertEqual(sources, {"a@1.0.0", "b@1.0.0"})
        self.assertIn("a@1.0.0 requires c@1.0.0", str(err))
        report = resolution_report(["a", "b"], manifests=catalog)
        self.assertFalse(report["ok"])
        self.assertEqual(report["diagnostics"][0]["code"], "EV002")

    def test_conflict_incompatible_ranges(self):
        catalog = [manifest("c", "1.5.0"), manifest("c", "2.5.0")]
        with self.assertRaises(EvolutionError) as ctx:
            resolve_dependencies(["c@^1.0.0", "c@^2.0.0"],
                                 manifests=catalog)
        self.assertEqual(ctx.exception.code, "EV002")

    def test_missing_module_and_transitive_chain(self):
        with self.assertRaises(EvolutionError) as ctx:
            resolve_dependencies(["ghost"], manifests=[])
        self.assertEqual(ctx.exception.code, "EV001")
        catalog = [manifest("a", deps=[("ghost", ">=1.0.0")])]
        with self.assertRaises(EvolutionError) as ctx:
            resolve_dependencies(["a"], manifests=catalog)
        err = ctx.exception
        self.assertEqual(err.code, "EV001")
        self.assertEqual(err.details["chain"], ["a"])
        self.assertEqual(err.details["source"], "a@1.0.0")

    def test_missing_version_lists_available(self):
        catalog = [manifest("c", "1.0.0"), manifest("c", "1.1.0")]
        with self.assertRaises(EvolutionError) as ctx:
            resolve_dependencies(["c@3.0.0"], manifests=catalog)
        err = ctx.exception
        self.assertEqual(err.code, "EV001")
        self.assertEqual(err.details["available"], ["1.1.0", "1.0.0"])

    def test_cycle_and_self_cycle(self):
        catalog = [manifest("a", deps=[("b", "*")]),
                   manifest("b", deps=[("a", "*")])]
        with self.assertRaises(EvolutionError) as ctx:
            resolve_dependencies(["a"], manifests=catalog)
        self.assertEqual(ctx.exception.code, "EV003")
        self.assertEqual(ctx.exception.details["cycle"], ["a", "b", "a"])
        with self.assertRaises(EvolutionError) as ctx:
            resolve_dependencies(
                ["a"], manifests=[manifest("a", deps=[("a", "*")])])
        self.assertEqual(ctx.exception.code, "EV003")

    def test_cycle_avoided_by_older_version(self):
        catalog = [
            manifest("a", "2.0.0", [("b", "*")]),
            manifest("a", "1.0.0"),
            manifest("b", "1.0.0", [("a", "*")]),
        ]
        res = resolve_dependencies(["a"], manifests=catalog)
        self.assertEqual(res["resolved"], {"a": "1.0.0"})

    def test_requires_list_form_and_dict_requirements(self):
        catalog = [{"name": "a", "version": "1.0.0",
                    "requires": ["b@^1.0.0"]},
                   manifest("b", "1.3.0")]
        res = resolve_dependencies({"a": "*"}, manifests=catalog)
        self.assertEqual(res["resolved"], {"a": "1.0.0", "b": "1.3.0"})

    def test_duplicate_catalog_entry_with_different_deps(self):
        with self.assertRaises(EvolutionError) as ctx:
            catalog_from_manifests([
                manifest("a", deps=[("b", "*")]), manifest("a")])
        self.assertEqual(ctx.exception.code, "EV004")
        # Identical duplicates are fine.
        catalog_from_manifests([manifest("a"), manifest("a")])

    def test_fetch_plan_skip_replace_fetch(self):
        catalog = [manifest("a", deps=[("b", "*")]), manifest("b"),
                   manifest("c", "2.0.0")]
        res = resolve_dependencies(["a", "c"], manifests=catalog)
        plan = fetch_plan(res, installed={"b": "1.0.0", "c": "1.0.0"})
        by_name = {s["name"]: s for s in plan}
        self.assertEqual(by_name["b"]["action"], "skip")
        self.assertEqual(by_name["c"]["action"], "replace")
        self.assertEqual(by_name["c"]["from_version"], "1.0.0")
        self.assertEqual(by_name["a"]["action"], "fetch")
        self.assertEqual([s["order"] for s in plan],
                         list(range(len(plan))))

    def test_shipped_registry_resolves(self):
        catalog = catalog_from_registry_dir(REGISTRY)
        self.assertEqual(sorted(catalog), ["booking", "curriculum", "fees", "inventory", "mentorship",
                          "payments", "swiss", "tracking"])
        res = resolve_dependencies(["booking", "payments@1.0.0"],
                                   registry_dir=REGISTRY)
        self.assertEqual(res["resolved"],
                         {"booking": "1.0.0", "payments": "1.0.0"})


def write_module(base, name, fragment, provides, requires=None,
                 dependencies=None):
    path = os.path.join(base, name)
    os.makedirs(path)
    manifest_doc = {
        "schema": "whole-capability/1", "name": name, "version": "1.0.0",
        "description": f"test module {name}", "author": "Tests",
        "license": "MIT", "dependencies": dependencies or [],
        "contracts": {"provides": provides, "requires": requires or {}},
    }
    with open(os.path.join(path, "manifest.json"), "w") as f:
        json.dump(manifest_doc, f)
    with open(os.path.join(path, "fragment.whole"), "w") as f:
        f.write(fragment)
    return path


NOTE_FRAGMENT = """entity Note {
  fields: [title, status]
  lifecycle: [draft, published, archived]
  invariant: "title is unique"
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

TAG_FRAGMENT = """entity Tag {
  fields: [label, status]
  lifecycle: [active, archived]
  invariant: "label is unique"
  privacy: "visible to Customer only"
}
operation AddTag {
  actor: Customer
  input: [label]
  effect: "create Tag with status active"
  failure: "DuplicateLabel: reuse the existing tag"
  offline: "queue and reconcile on reconnect"
}
"""

HOST = """product Host {
  outcome: "A host product using capabilities."
  targets: [web, agent_mcp]
}
actor Customer
use note-tags
journey Main {
  steps: [WriteNote, AddTag]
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


class HostedInstallTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        src = os.path.join(self.tmp.name, "src")
        os.makedirs(src)
        self.hosted_registry = os.path.join(self.tmp.name, "hosted")
        publish_local(write_module(
            src, "note-core", NOTE_FRAGMENT,
            {"entities": ["Note"], "operations": ["WriteNote"]},
            requires={"actors": ["Customer"]}), self.hosted_registry)
        publish_local(write_module(
            src, "note-tags", TAG_FRAGMENT,
            {"entities": ["Tag"], "operations": ["AddTag"]},
            requires={"actors": ["Customer"]},
            dependencies=[{"name": "note-core", "version": "1.0.0"}]),
            self.hosted_registry)

    def test_install_from_hosted_dependencies_first(self):
        dest = os.path.join(self.tmp.name, "dest")
        with make_hosted_server(parse(V1), auth_token="secret",
                                registry_dir=self.hosted_registry) as srv:
            result = install_from_hosted(
                srv.url, ["note-tags@>=1.0.0,<2.0.0"], dest,
                auth_token="secret")
            self.assertEqual(result["resolution"]["order"],
                             ["note-core", "note-tags"])
            self.assertEqual([s["action"] for s in result["plan"]],
                             ["fetch", "fetch"])
            for name in ("note-core", "note-tags"):
                self.assertTrue(os.path.isfile(
                    os.path.join(dest, name, "manifest.json")))
            # Re-run skips everything already installed.
            again = install_from_hosted(srv.url, ["note-tags"], dest,
                                        auth_token="secret")
            self.assertEqual([s["action"] for s in again["plan"]],
                             ["skip", "skip"])
        # The installed closure expands and checks clean.
        expanded = expand_use(HOST, dest)
        self.assertEqual(errors(check(parse(expanded))), [])

    def test_install_from_hosted_auth_failure_is_ev005(self):
        dest = os.path.join(self.tmp.name, "dest2")
        with make_hosted_server(parse(V1), auth_token="secret",
                                registry_dir=self.hosted_registry) as srv:
            with self.assertRaises(EvolutionError) as ctx:
                install_from_hosted(srv.url, ["note-tags"], dest)
            self.assertEqual(ctx.exception.code, "EV005")
            self.assertEqual(ctx.exception.details["status"], 401)

    def test_install_from_hosted_fake_transport_order(self):
        entries = [manifest("a", deps=[("b", "^1.0.0")]),
                   manifest("b", "1.2.0")]
        calls = []

        def fake_install(name, version, dest_dir):
            calls.append((name, version))
            return os.path.join(dest_dir, name)

        result = install_from_hosted(
            "http://unused", ["a"], os.path.join(self.tmp.name, "fake"),
            list_fn=lambda: entries, install_fn=fake_install)
        self.assertEqual(calls, [("b", "1.2.0"), ("a", "1.0.0")])
        self.assertTrue(result["ok"])

    def test_install_resolution_local(self):
        dest = os.path.join(self.tmp.name, "local-dest")
        res = resolve_dependencies(["note-tags"],
                                   registry_dir=self.hosted_registry)
        result = install_resolution_local(res, self.hosted_registry, dest)
        self.assertEqual([s["name"] for s in result["installed"]],
                         ["note-core", "note-tags"])
        self.assertEqual(errors(check(parse(expand_use(HOST, dest)))), [])


class DiffTest(unittest.TestCase):
    def test_diff_v1_v2(self):
        diff = diff_sources(V1, V2, state_remap=REMAP)
        self.assertEqual(diff["nodes"]["added"], ["operation:CancelBooking"])
        self.assertEqual(diff["nodes"]["removed"], [])
        changed_ids = {c["id"] for c in diff["nodes"]["changed"]}
        self.assertEqual(changed_ids,
                         {"entity:Booking", "operation:BookHaircut"})
        booking = diff["entities"]["Booking"]
        self.assertEqual(booking["fields"]["renamed"], [{
            "from": "phone", "to": "contact_phone",
            "basis": "heuristic", "score": 0.9}])
        self.assertEqual(booking["fields"]["removed"], ["legacy_code"])
        self.assertEqual(booking["fields"]["added"],
                         ["priority", "email"])
        self.assertEqual(booking["lifecycle"]["remapped"], [{
            "from": "requested", "to": "pending", "basis": "explicit"}])
        self.assertEqual(booking["lifecycle"]["removed"], [])
        self.assertEqual(diff["operations"]["added"], ["CancelBooking"])
        op = diff["operations"]["changed"][0]
        self.assertEqual(op["name"], "BookHaircut")
        self.assertIn("effect", op["changes"])
        self.assertIn("input", op["changes"])
        self.assertEqual([b["kind"] for b in diff["breaking_changes"]],
                         ["field_removed"])
        json.dumps(diff)

    def test_diff_node_removed_and_operation_actor_change(self):
        v2 = V1.replace("actor: Customer\n  input: [customer",
                        "actor: Barber\n  input: [customer")
        diff = diff_sources(V1, v2)
        self.assertIn("operation_actor_changed",
                      [b["kind"] for b in diff["breaking_changes"]])
        diff = diff_sources(V2, V1, state_remap={"pending": "requested"})
        self.assertEqual(diff["nodes"]["removed"],
                         ["operation:CancelBooking"])
        self.assertEqual(diff["operations"]["removed"], ["CancelBooking"])

    def test_rename_hint_wins_over_heuristic(self):
        # name -> title is too dissimilar for the heuristic.
        old = V1.replace("customer: Text", "name: Text")
        new = V1.replace("customer: Text", "title: Text")
        plain = diff_sources(old, new)
        self.assertEqual(
            plain["entities"]["Booking"]["fields"]["renamed"], [])
        hinted = diff_sources(old, new,
                              rename_hints=["Booking.name->title"])
        self.assertEqual(
            hinted["entities"]["Booking"]["fields"]["renamed"],
            [{"from": "name", "to": "title", "basis": "hint",
              "score": 1.0}])
        self.assertEqual(
            hinted["entities"]["Booking"]["fields"]["removed"], [])

    def test_invalid_rename_hint_refused(self):
        with self.assertRaises(EvolutionError) as ctx:
            diff_sources(V1, V2,
                         rename_hints={"Booking": {"nope": "email"}})
        self.assertEqual(ctx.exception.code, "EV004")
        with self.assertRaises(EvolutionError):
            diff_sources(V1, V2, rename_hints={"Ghost": {"a": "b"}})

    def test_no_rename_across_type_conflict(self):
        old = V1.replace("legacy_code: Text", "legacy_code: Text")
        new = V1.replace("legacy_code: Text", "legacy_count: Quantity")
        diff = diff_sources(old, new)
        fields = diff["entities"]["Booking"]["fields"]
        self.assertEqual(fields["renamed"], [])
        self.assertEqual(fields["removed"], ["legacy_code"])
        self.assertEqual(fields["added"], ["legacy_count"])

    def test_lifecycle_add_remove_order_and_state_heuristic(self):
        old = V1
        new = V1.replace(
            "lifecycle: [requested, confirmed, completed, cancelled]",
            "lifecycle: [confirmed, requested, completed, canceled, "
            "refunded]")
        diff = diff_sources(old, new)
        life = diff["entities"]["Booking"]["lifecycle"]
        self.assertEqual(life["remapped"], [{
            "from": "cancelled", "to": "canceled",
            "basis": "heuristic", "score": life["remapped"][0]["score"]}])
        self.assertGreaterEqual(life["remapped"][0]["score"], 0.8)
        self.assertEqual(life["added"], ["refunded"])
        self.assertEqual(life["removed"], [])
        self.assertTrue(life["order_changed"])

    def test_type_change_reported_breaking(self):
        new = V1.replace("note: Text", "note: Quantity")
        diff = diff_sources(V1, new)
        self.assertEqual(
            diff["entities"]["Booking"]["fields"]["type_changes"],
            {"note": {"from": "Text", "to": "Quantity"}})
        self.assertIn("field_type_changed",
                      [b["kind"] for b in diff["breaking_changes"]])

    def test_diff_graphs_accepts_parsed_graphs(self):
        diff = diff_graphs(parse(V1), parse(V2), state_remap=REMAP)
        self.assertEqual(diff["summary"]["fields_renamed"], 1)


class MigrationRecordsTest(unittest.TestCase):
    def migration(self, **kwargs):
        kwargs.setdefault("state_remap", REMAP)
        kwargs.setdefault("defaults", {"Booking.priority": 1})
        return build_migration(V1, V2, **kwargs)

    def test_records_survive_rename_add_remove_remap(self):
        original = copy.deepcopy(RECORDS)
        migrated = self.migration().apply_records(RECORDS)
        self.assertEqual(RECORDS, original)  # input untouched
        ada, tunde = migrated["Booking"]
        self.assertEqual(ada["contact_phone"], "+2341")
        self.assertNotIn("phone", ada)
        self.assertNotIn("legacy_code", ada)
        self.assertEqual(ada["priority"], 1)      # explicit default
        self.assertIsNone(ada["email"])           # optional -> None
        self.assertEqual(ada["status"], "pending")  # remapped
        self.assertEqual(tunde["status"], "confirmed")
        self.assertEqual(len(migrated["Booking"]), 2)

    def test_type_defaults_without_explicit_defaults(self):
        mig = build_migration(V1, V2, state_remap=REMAP)
        migrated = mig.apply_records(RECORDS)
        self.assertEqual(migrated["Booking"][0]["priority"], 0)

    def test_idempotent_second_run_is_noop(self):
        mig = self.migration()
        once = mig.apply_records(RECORDS)
        self.assertEqual(mig.apply_records(once), once)

    def test_runtime_row_shape(self):
        rows = [{"id": 1, "entity": "Booking", "status": "requested",
                 "data": dict(RECORDS["Booking"][0])}]
        migrated = self.migration().apply_records(rows)
        self.assertEqual(migrated[0]["id"], 1)
        self.assertEqual(migrated[0]["status"], "pending")
        self.assertEqual(migrated[0]["data"]["contact_phone"], "+2341")

    def test_generated_python_is_executable_and_matches(self):
        mig = self.migration()
        namespace = {}
        exec(compile(mig.to_python(), "<migration>", "exec"), namespace)
        self.assertEqual(namespace["migrate_records"](RECORDS),
                         mig.apply_records(RECORDS))
        self.assertEqual(namespace["PLAN"]["id"], mig.id)

    def test_unmapped_state_refused(self):
        mig = build_migration(V1, V2)  # no remap for requested
        with self.assertRaises(EvolutionError) as ctx:
            mig.apply_records(RECORDS)
        self.assertEqual(ctx.exception.code, "EV006")
        self.assertEqual(ctx.exception.details["status"], "requested")
        kept = build_migration(V1, V2, on_unmapped_state="keep")
        self.assertEqual(
            kept.apply_records(RECORDS)["Booking"][0]["status"],
            "requested")

    def test_rename_both_keys_differ_refused(self):
        records = {"Booking": [dict(RECORDS["Booking"][0],
                                    contact_phone="+9999")]}
        with self.assertRaises(EvolutionError) as ctx:
            self.migration().apply_records(records)
        self.assertEqual(ctx.exception.code, "EV006")

    def test_chained_state_remap_refused_at_build(self):
        new = V2.replace("lifecycle: [pending, confirmed, completed, "
                         "cancelled]",
                         "lifecycle: [awaiting, confirmed, completed, "
                         "cancelled]")
        with self.assertRaises(EvolutionError) as ctx:
            build_migration(V1, new, state_remap={
                "Booking": {"requested": "pending",
                            "confirmed": "awaiting"}})
        # pending is not a new state here, so this is the hint check;
        # a true chain (target is also a source) is EV006:
        self.assertIn(ctx.exception.code, ("EV004", "EV006"))
        with self.assertRaises(EvolutionError) as ctx:
            build_migration(V1, V2, state_remap={
                "Booking": {"requested": "confirmed",
                            "confirmed": "pending"}})
        self.assertEqual(ctx.exception.code, "EV006")

    def test_removed_entity_records_refused_unless_dropped(self):
        old = V1 + """
entity Legacy {
  fields: [code, status]
  lifecycle: [active, archived]
  invariant: "code is unique"
  privacy: "visible to Barber only"
}
"""
        records = {"Booking": [], "Legacy": [{"code": "x",
                                              "status": "active"}]}
        with self.assertRaises(EvolutionError) as ctx:
            build_migration(old, V1).apply_records(records)
        self.assertEqual(ctx.exception.code, "EV006")
        dropped = build_migration(old, V1, drop_removed_entities=True)
        self.assertNotIn("Legacy", dropped.apply_records(records))

    def test_unknown_entity_refused(self):
        with self.assertRaises(EvolutionError) as ctx:
            self.migration().apply_records({"Ghost": [{"status": "x"}]})
        self.assertEqual(ctx.exception.code, "EV006")
        out = self.migration().apply_records(
            {"Ghost": [{"status": "x"}]}, allow_unknown_entities=True)
        self.assertEqual(out["Ghost"], [{"status": "x"}])

    def test_migrate_records_one_shot_and_snapshot(self):
        snap = snapshot_records(RECORDS)
        migrated = migrate_records(RECORDS, V1, V2, state_remap=REMAP)
        self.assertEqual(snap, RECORDS)
        self.assertEqual(migrated["Booking"][0]["status"], "pending")

    def test_proof_checker_and_simulator_pass_on_v2(self):
        report = verify_migration(V1, V2, RECORDS, state_remap=REMAP,
                                  defaults={"Booking.priority": 1})
        self.assertTrue(report["ok"], report["checker"])
        self.assertEqual(report["checker"]["errors"], 0)
        self.assertEqual(report["simulator"]["passed"],
                         report["simulator"]["total"])
        self.assertGreater(report["simulator"]["total"], 0)
        self.assertEqual(report["records_before"], 2)
        self.assertEqual(report["records_after"], 2)
        # And v1 itself was a valid starting point.
        self.assertEqual(errors(check(parse(V1))), [])
        self.assertTrue(all(r["passed"] for r in simulate(parse(V1))))


class MigrationSqliteTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "whole.db")
        runtime = WholeRuntime(parse(V1), db_path=self.db)
        result = runtime.execute(
            "BookHaircut", actor="Customer",
            inputs={"customer": "Ada", "phone": "+2341", "note": "fade"})
        self.assertTrue(result["ok"], result)
        runtime.close()
        # Seed a second, confirmed record carrying the legacy field.
        conn = sqlite3.connect(self.db)
        conn.execute(
            "INSERT INTO records (entity, data_json, created_at) "
            "VALUES (?, ?, ?)",
            ("Booking", json.dumps(RECORDS["Booking"][1]),
             "2026-01-01T00:00:00+00:00"))
        conn.execute(
            "UPDATE records SET data_json = ? WHERE id = 1",
            (json.dumps(dict(RECORDS["Booking"][0])),))
        conn.commit()
        conn.close()
        self.migration = build_migration(
            V1, V2, state_remap=REMAP, defaults={"Booking.priority": 1})

    def records(self, source):
        runtime = WholeRuntime(parse(source), db_path=self.db)
        try:
            return runtime.list_records("Booking")
        finally:
            runtime.close()

    def test_sqlite_migration_survival_rerun_and_rollback(self):
        report = self.migration.apply_sqlite(self.db)
        self.assertTrue(report["applied"])
        self.assertEqual(report["records_before"], 2)
        self.assertEqual(report["records_after"], 2)

        rows = self.records(V2)
        self.assertEqual([r["status"] for r in rows],
                         ["pending", "confirmed"])
        self.assertEqual(rows[0]["data"]["contact_phone"], "+2341")
        self.assertEqual(rows[0]["data"]["priority"], 1)
        self.assertNotIn("legacy_code", rows[0]["data"])
        self.assertNotIn("phone", rows[0]["data"])

        # Re-run refuses safely: already applied, nothing changes.
        again = self.migration.apply_sqlite(self.db)
        self.assertFalse(again["applied"])
        self.assertTrue(again["already_applied"])
        self.assertEqual(self.records(V2), rows)

        # Rollback restores the exact pre-migration rows.
        rolled = self.migration.rollback_sqlite(self.db)
        self.assertTrue(rolled["rolled_back"])
        self.assertEqual(rolled["records_restored"], 2)
        restored = self.records(V1)
        self.assertEqual([r["status"] for r in restored],
                         ["requested", "confirmed"])
        self.assertEqual(restored[0]["data"]["phone"], "+2341")
        self.assertEqual(restored[0]["data"]["legacy_code"], "L1")
        self.assertNotIn("contact_phone", restored[0]["data"])

        # After rollback the migration can apply again.
        self.assertTrue(self.migration.apply_sqlite(self.db)["applied"])

    def test_sqlite_refusal_is_atomic(self):
        bad = build_migration(V1, V2)  # requested has no remap
        before = self.records(V1)
        with self.assertRaises(EvolutionError) as ctx:
            bad.apply_sqlite(self.db)
        self.assertEqual(ctx.exception.code, "EV006")
        self.assertEqual(self.records(V1), before)
        conn = sqlite3.connect(self.db)
        markers = conn.execute(
            "SELECT COUNT(*) FROM whole_migrations").fetchone()[0]
        conn.close()
        self.assertEqual(markers, 0)

    def test_rollback_without_snapshot_is_ev008(self):
        with self.assertRaises(EvolutionError) as ctx:
            self.migration.rollback_sqlite(self.db)
        self.assertEqual(ctx.exception.code, "EV008")

    def test_snapshot_and_restore_file(self):
        snap = snapshot_sqlite(self.db,
                               os.path.join(self.tmp.name, "snap.db"))
        self.migration.apply_sqlite(self.db)
        self.assertEqual(self.records(V2)[0]["status"], "pending")
        restore_sqlite_snapshot(snap, self.db)
        self.assertEqual(self.records(V1)[0]["status"], "requested")

    def test_apply_sqlite_rejects_non_runtime_db(self):
        other = os.path.join(self.tmp.name, "other.db")
        sqlite3.connect(other).close()
        with self.assertRaises(EvolutionError) as ctx:
            self.migration.apply_sqlite(other)
        self.assertEqual(ctx.exception.code, "EV006")


if __name__ == "__main__":
    unittest.main()
