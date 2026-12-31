"""LSP completeness tests (Whole v0.6, lane 2).

Registry expansion in diagnostics/hover/definition/completion,
workspace symbols, rename, and code actions -- pure functions plus a
real subprocess stdio session. The registry fixture is a copy of the
repo's booking/payments modules in a temp workspace, so discovery
(file beside registry/, workspace root) is exercised for real.
"""
import json
import os
import select
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from whole.lsp import (
    LanguageServer, RenameError, code_actions, completions, definition,
    diagnostics_for, hover, prepare_rename, read_message, rename,
    workspace_symbols, write_message,
)
from whole.registry import publish_local

ROOT = Path(__file__).resolve().parent.parent

HOST = """\
use booking
use payments

product Shop {
  outcome: "Book and pay for a haircut"
  targets: [web]
}
actor Customer
actor Barber
journey Book {
  steps: [BookHaircut, Pay]
  empty: "no slots: offer the next day"
  error: "booking failed: keep the slot, offer retry"
  offline: "queue on device and reconcile"
}
design ShopDesign {
  palette: "white ground, ink text, one green accent; bright"
  type: "one grotesque for headlines, one sans for body"
  voice: "direct and exact"
  motion: "fast and physical"
  background: "#FFFFFF"
  ink: "#111111"
  accent: "#1F7A44"
}
surface App {
  journeys: [Book]
  design: ShopDesign
  actors: [Customer]
}
"""

# Host with two host-side faults; BookHaircut/Pay/Booking only exist
# through expansion, so their absence from diagnostics proves it ran.
HOST_FAULTY = HOST.replace(
    "actor Barber\n",
    "actor Barber\nentity Note {\n"
    "  fields: [text: Text, status: Status]\n"
    "  lifecycle: [active, archived]\n"
    '  invariant: "a note belongs to one booking"\n'
    "}\n").replace("steps: [BookHaircut, Pay]",
                   "steps: [BookHaircut, Pay, MissingOp]")


def position_of(source, needle, occurrence=1, offset=1):
    index = -1
    for _ in range(occurrence):
        index = source.index(needle, index + 1)
    index += offset
    line = source.count("\n", 0, index)
    return {"line": line,
            "character": index - (source.rfind("\n", 0, index) + 1)}


def apply_edits(source, edits):
    """Apply LSP TextEdits (ASCII fixtures: UTF-16 == code points)."""
    lines = source.split("\n")

    def offset(pos):
        return sum(len(l) + 1 for l in lines[:pos["line"]]) \
            + pos["character"]

    for edit in sorted(edits, key=lambda e: offset(e["range"]["start"]),
                       reverse=True):
        start, end = offset(edit["range"]["start"]), \
            offset(edit["range"]["end"])
        source = source[:start] + edit["newText"] + source[end:]
    return source


def apply_action(source, uri, action):
    return apply_edits(source, action["edit"]["changes"][uri])


class WorkspaceFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.workspace = Path(self.tmp.name)
        registry = self.workspace / "registry"
        registry.mkdir()
        for module in ("booking", "payments"):
            shutil.copytree(ROOT / "registry" / module, registry / module)
        self.registry = str(registry)
        self.host_path = self.workspace / "shop.whole"
        self.host_path.write_text(HOST, encoding="utf-8")
        self.uri = self.host_path.as_uri()
        self.root_uri = self.workspace.as_uri()


class ExpansionDiagnosticsTests(WorkspaceFixture):
    def test_expanded_graph_checks_clean(self):
        # Without expansion BookHaircut/Pay steps and the Money policy
        # would all be unresolved; expanded, there is nothing to say.
        self.assertEqual(diagnostics_for(HOST, self.uri), [])

    def test_host_faults_only_with_host_ranges(self):
        diags = diagnostics_for(HOST_FAULTY, self.uri)
        self.assertEqual([d["code"] for d in diags], ["W002", "W012", "W022"])
        w002, w012, w022 = diags
        self.assertEqual(
            HOST_FAULTY.splitlines()[w002["range"]["start"]["line"]],
            "entity Note {")
        self.assertEqual(
            HOST_FAULTY.splitlines()[w012["range"]["start"]["line"]],
            "journey Book {")
        self.assertNotIn("origin", w002["data"])

    def test_unsatisfied_requirement_maps_to_use_line(self):
        source = HOST.replace("actor Barber\n", "")
        diags = diagnostics_for(source, self.uri)
        self.assertEqual(len(diags), 1)
        diag = diags[0]
        self.assertEqual(diag["code"], "R003")
        self.assertEqual(diag["range"]["start"]["line"], 0)  # use booking
        self.assertIn("requires actor Barber", diag["message"])
        self.assertEqual(diag["data"]["origin"], "registry")
        # And the quickfix declares exactly what the module requires.
        actions = code_actions(source, self.uri, diagnostics=diags)
        self.assertEqual(len(actions), 1)
        self.assertIn("actor Barber", actions[0]["title"])
        fixed = apply_action(source, self.uri, actions[0])
        self.assertIn("actor Barber", fixed)
        self.assertEqual(diagnostics_for(fixed, self.uri), [])

    def test_missing_module_and_malformed_use(self):
        source = "use nosuchmodule\n\nactor Customer\n"
        diags = diagnostics_for(source, self.uri)
        self.assertEqual([d["code"] for d in diags], ["R001"])
        self.assertEqual(diags[0]["range"]["start"]["line"], 0)

        source = "use Booking\n\nactor Customer\n"
        diags = diagnostics_for(source, self.uri)
        self.assertEqual([d["code"] for d in diags], ["R008"])
        self.assertEqual(diags[0]["range"]["start"]["line"], 0)

    def test_collision_maps_to_use_line(self):
        source = HOST + "\nentity Booking {\n  fields: [status]\n}\n"
        diags = diagnostics_for(source, self.uri)
        self.assertEqual([d["code"] for d in diags], ["R002"])
        self.assertEqual(diags[0]["range"]["start"]["line"], 0)
        self.assertIn("entity:Booking", diags[0]["message"])

    def test_module_node_diagnostic_maps_to_use_line_with_related(self):
        # A published module whose fragment earns a checker warning:
        # the diagnostic belongs to the fragment node, so it ranges
        # over the use line and points into fragment.whole.
        source_dir = self.workspace / "pricing-src"
        source_dir.mkdir()
        (source_dir / "fragment.whole").write_text(
            'logic PricingRule {\n  rule: "price locked"\n}\n')
        (source_dir / "manifest.json").write_text(json.dumps({
            "schema": "whole-capability/1", "name": "pricing",
            "version": "1.0.0", "description": "pricing logic",
            "author": "test", "license": "MIT", "dependencies": [],
            "contracts": {"provides": {"logics": ["PricingRule"]},
                          "requires": {}}}))
        publish_local(str(source_dir), self.registry)
        source = ("use pricing\n\nproduct P {\n"
                  '  outcome: "price things"\n  targets: [web]\n}\n'
                  "actor Customer\n")
        diags = diagnostics_for(source, self.uri)
        self.assertEqual([d["code"] for d in diags], ["W015"])
        diag = diags[0]
        self.assertEqual(diag["range"]["start"]["line"], 0)
        self.assertTrue(diag["message"].startswith("[pricing@1.0.0] "))
        self.assertEqual(diag["data"]["module"], "pricing")
        related = diag["relatedInformation"][0]["location"]
        self.assertTrue(related["uri"].endswith(
            "registry/pricing/fragment.whole"))
        self.assertEqual(related["range"]["start"]["line"], 0)
        # No host code action: the fix belongs in the fragment.
        self.assertEqual(code_actions(source, self.uri,
                                      diagnostics=diags), [])


class HoverDefinitionExpansionTests(WorkspaceFixture):
    def test_hover_module_provided_operation(self):
        result = hover(HOST, position_of(HOST, "steps: [BookHaircut",
                                         offset=10), self.uri)
        value = result["contents"]["value"]
        self.assertIn("**operation BookHaircut**", value)
        self.assertIn("Provided by registry module `booking@1.0.0`",
                      value)
        self.assertIn("actor: Customer", value)

    def test_hover_use_line_shows_contract(self):
        result = hover(HOST, position_of(HOST, "use booking", offset=5),
                       self.uri)
        value = result["contents"]["value"]
        self.assertIn("**use booking@1.0.0**", value)
        self.assertIn("entity Booking", value)
        self.assertIn("Host must declare: actor Barber, actor Customer",
                      value)

    def test_hover_unresolvable_module_is_graceful(self):
        source = "use nosuchmodule\n\nactor Customer\n"
        result = hover(source, position_of(source, "use nosuchmodule",
                                           offset=5), self.uri)
        self.assertIn("not resolvable", result["contents"]["value"])

    def test_definition_jumps_into_fragment(self):
        result = definition(HOST, self.uri,
                            position_of(HOST, "steps: [BookHaircut",
                                        offset=10))
        self.assertTrue(result["uri"].endswith(
            "registry/booking/fragment.whole"))
        fragment = Path(self.registry, "booking",
                        "fragment.whole").read_text()
        line = fragment.splitlines()[result["range"]["start"]["line"]]
        self.assertTrue(line.startswith("operation BookHaircut"))
        name = line[result["range"]["start"]["character"]:
                    result["range"]["end"]["character"]]
        self.assertEqual(name, "BookHaircut")

    def test_definition_on_use_name_jumps_to_fragment(self):
        result = definition(HOST, self.uri,
                            position_of(HOST, "use payments", offset=5))
        self.assertTrue(result["uri"].endswith(
            "registry/payments/fragment.whole"))

    def test_definition_bundle_module_falls_back_to_use_line(self):
        # A single-file .capability.json bundle has no fragment file
        # to jump into: definition lands on the use line instead.
        source_dir = self.workspace / "pricing-src"
        source_dir.mkdir()
        fragment = 'logic PricingRule {\n  rule: "price locked"\n}\n'
        (source_dir / "fragment.whole").write_text(fragment)
        (source_dir / "manifest.json").write_text(json.dumps({
            "schema": "whole-capability/1", "name": "pricing",
            "version": "1.0.0", "description": "pricing logic",
            "author": "test", "license": "MIT", "dependencies": [],
            "contracts": {"provides": {"logics": ["PricingRule"]},
                          "requires": {}}}))
        manifest = publish_local(str(source_dir),
                                 str(self.workspace / "elsewhere"))
        bundle_registry = self.workspace / "bundle-registry"
        bundle_registry.mkdir()
        bundle = dict(manifest, fragment=fragment)
        (bundle_registry / "pricing.capability.json").write_text(
            json.dumps(bundle))
        source = ("use pricing\n\nproduct P {\n"
                  '  outcome: "price things"\n  targets: [web]\n}\n'
                  "actor Customer\n"
                  "unknown Q {\n  blocks: [PricingRule]\n"
                  '  question: "which price?"\n}\n')
        result = definition(
            source, self.uri,
            position_of(source, "blocks: [PricingRule]", offset=10),
            registry_dir=str(bundle_registry))
        self.assertEqual(result["uri"], self.uri)
        self.assertEqual(result["range"]["start"]["line"], 0)

    def test_completion_includes_module_names_and_provided_refs(self):
        labels = [i["label"] for i in completions(
            "use \n", {"line": 0, "character": 4}, self.uri)]
        self.assertIn("booking", labels)
        self.assertIn("payments", labels)
        labels = [i["label"] for i in completions(
            HOST, position_of(HOST, "steps: [", offset=8), self.uri)]
        self.assertIn("BookHaircut", labels)
        self.assertIn("Pay", labels)


class WorkspaceSymbolTests(WorkspaceFixture):
    def test_open_document_and_module_symbols(self):
        symbols = workspace_symbols({self.uri: HOST}, "book",
                                    roots=[self.root_uri])
        by_name = {s["name"]: s for s in symbols}
        self.assertIn("Book", by_name)          # host journey
        self.assertIn("BookHaircut", by_name)   # via use booking
        self.assertIn("Booking", by_name)
        self.assertEqual(by_name["Book"]["location"]["uri"], self.uri)
        self.assertTrue(by_name["Booking"]["location"]["uri"].endswith(
            "registry/booking/fragment.whole"))
        self.assertIn("via use booking",
                      by_name["Booking"]["containerName"])
        # The on-disk copy of the open document is not duplicated.
        books = [s for s in symbols if s["name"] == "Book"]
        self.assertEqual(len(books), 1)

    def test_disk_files_under_root_and_empty_query(self):
        other = self.workspace / "other.whole"
        other.write_text("actor Solo\nentity Widget {\n}\n")
        symbols = workspace_symbols({}, "", roots=[self.root_uri])
        names = [s["name"] for s in symbols]
        self.assertIn("Widget", names)
        self.assertIn("Solo", names)
        self.assertIn("Shop", names)  # shop.whole from disk
        widget = next(s for s in symbols if s["name"] == "Widget")
        self.assertEqual(widget["location"]["uri"], other.as_uri())
        self.assertEqual(workspace_symbols({}, "zzz-no-match",
                                           roots=[self.root_uri]), [])


RENAME_SOURCE = """\
product Shop {
  outcome: "Sell things"
  targets: [web]
}
actor Customer
actor Owner extends Customer
entity Order {
  fields: [customer: Customer, status: Status]
  lifecycle: [placed, shipped]
  invariant: "one Order per checkout"
  privacy: "visible to Customer"
}
operation PlaceOrder {
  actor: Customer
  input: [order: Order]
  effect: "create Order with status placed; decrement Order.stock by 1"
  failure: "OrderFailed: the Order was not placed, offer retry"
}
journey Checkout {
  steps: [PlaceOrder]
  empty: "cart empty: offer the catalogue"
  error: "failed: retry"
  offline: "queue"
}
design ShopDesign {
  palette: "white ground, ink text, one green accent; bright"
  type: "grotesque headlines, sans body"
  voice: "direct"
  motion: "fast"
  background: "#FFFFFF"
  ink: "#111111"
  accent: "#1F7A44"
}
surface App {
  journeys: [Checkout]
  design: ShopDesign
  actors: [Customer, Owner]
}
consent OrderConsent {
  actor: Customer
  operations: [PlaceOrder]
  limits: "up to the locked price, revocable anytime"
}
unknown Pricing {
  blocks: [PlaceOrder]
  question: "flat or per-item pricing?"
}
"""
RENAME_URI = "file:///rename.whole"


class RenameTests(WorkspaceFixture):
    def renamed(self, source, needle, new_name, offset=1, uri=RENAME_URI):
        edit = rename(source, uri, position_of(source, needle,
                                               offset=offset), new_name)
        return apply_edits(source, edit["changes"][uri]), edit

    def test_prepare_rename_range_and_placeholder(self):
        result = prepare_rename(
            RENAME_SOURCE,
            position_of(RENAME_SOURCE, "actor Customer", offset=8))
        self.assertEqual(result["placeholder"], "Customer")
        line = RENAME_SOURCE.splitlines()[
            result["range"]["start"]["line"]]
        self.assertEqual(
            line[result["range"]["start"]["character"]:
                 result["range"]["end"]["character"]], "Customer")

    def test_rename_actor_across_references(self):
        fixed, edit = self.renamed(RENAME_SOURCE, "actor Customer",
                                   "Client", offset=8)
        # declaration, extends, typed field, operation actor, surface
        # actors, consent actor -- but not the privacy prose.
        self.assertEqual(len(edit["changes"][RENAME_URI]), 6)
        self.assertIn("actor Client", fixed)
        self.assertIn("actor Owner extends Client", fixed)
        self.assertIn("customer: Client", fixed)
        self.assertIn("actors: [Client, Owner]", fixed)
        self.assertIn('privacy: "visible to Customer"', fixed)
        self.assertNotIn("Customer", fixed.replace(
            'privacy: "visible to Customer"', ""))

    def test_rename_entity_effect_and_typed_refs_not_prose(self):
        fixed, edit = self.renamed(RENAME_SOURCE, "entity Order",
                                   "Purchase", offset=8)
        # declaration, typed input, create + decrement effect targets.
        self.assertEqual(len(edit["changes"][RENAME_URI]), 4)
        self.assertIn("entity Purchase", fixed)
        self.assertIn("order: Purchase", fixed)
        self.assertIn("create Purchase", fixed)
        self.assertIn("decrement Purchase.stock", fixed)
        # Invariant/failure prose mentions are not references.
        self.assertIn('"one Order per checkout"', fixed)
        self.assertIn("the Order was not placed", fixed)

    def test_rename_operation_steps_blocks_consent(self):
        fixed, edit = self.renamed(RENAME_SOURCE, "operation PlaceOrder",
                                   "SubmitOrder", offset=11)
        self.assertEqual(len(edit["changes"][RENAME_URI]), 4)
        self.assertIn("steps: [SubmitOrder]", fixed)
        self.assertIn("operations: [SubmitOrder]", fixed)
        self.assertIn("blocks: [SubmitOrder]", fixed)

    def test_rename_from_a_reference(self):
        fixed, _ = self.renamed(RENAME_SOURCE, "journeys: [Checkout]",
                                "Buy", offset=12)
        self.assertIn("journey Buy", fixed)
        self.assertIn("journeys: [Buy]", fixed)

    def test_invalid_and_duplicate_names_refused(self):
        pos = position_of(RENAME_SOURCE, "actor Customer", offset=8)
        for bad in ("client", "Two Words", "9Lives", "", "Text", None):
            with self.assertRaises(RenameError, msg=repr(bad)):
                rename(RENAME_SOURCE, RENAME_URI, pos, bad)
        with self.assertRaises(RenameError):  # already declared
            rename(RENAME_SOURCE, RENAME_URI, pos, "Owner")
        # Same name is a no-op empty edit, not an error.
        self.assertEqual(
            rename(RENAME_SOURCE, RENAME_URI, pos, "Customer"),
            {"changes": {}})

    def test_unrenameable_positions(self):
        # Construct keyword, field key, and prose are not node names.
        self.assertIsNone(prepare_rename(
            RENAME_SOURCE, position_of(RENAME_SOURCE, "entity Order")))
        self.assertIsNone(prepare_rename(
            RENAME_SOURCE, position_of(RENAME_SOURCE, "invariant:")))
        self.assertIsNone(prepare_rename(
            RENAME_SOURCE,
            position_of(RENAME_SOURCE, '"one Order per', offset=6)))
        with self.assertRaises(RenameError):
            rename(RENAME_SOURCE, RENAME_URI,
                   position_of(RENAME_SOURCE, "entity Order"), "Thing")

    def test_unresolved_reference_refused(self):
        source = RENAME_SOURCE.replace("actor: Customer",
                                       "actor: Ghost", 1)
        pos = position_of(source, "actor: Ghost", offset=8)
        self.assertIsNone(prepare_rename(source, pos))
        with self.assertRaises(RenameError):
            rename(source, RENAME_URI, pos, "Specter")

    def test_registry_provided_and_required_names_refused(self):
        # BookHaircut is provided by booking: rename in the fragment.
        pos = position_of(HOST, "steps: [BookHaircut", offset=10)
        self.assertIsNone(prepare_rename(HOST, pos, self.uri))
        with self.assertRaises(RenameError) as ctx:
            rename(HOST, self.uri, pos, "CutHair")
        self.assertIn("registry module booking", str(ctx.exception))
        # Customer is host-declared but required by both modules.
        pos = position_of(HOST, "actor Customer", offset=8)
        self.assertIsNone(prepare_rename(HOST, pos, self.uri))
        with self.assertRaises(RenameError) as ctx:
            rename(HOST, self.uri, pos, "Client")
        self.assertIn("required by", str(ctx.exception))
        # Renaming a host node onto a provided name collides.
        pos = position_of(HOST, "journey Book", offset=9)
        with self.assertRaises(RenameError):
            rename(HOST, self.uri, pos, "Booking")


class CodeActionTests(WorkspaceFixture):
    URI = "file:///actions.whole"

    def actions_for(self, source, uri=None):
        return code_actions(source, uri or self.URI)

    def test_add_missing_required_key(self):
        actions = self.actions_for(HOST_FAULTY, self.uri)
        privacy = next(a for a in actions if "privacy" in a["title"])
        self.assertEqual(privacy["kind"], "quickfix")
        fixed = apply_action(HOST_FAULTY, self.uri, privacy)
        self.assertIn('privacy: "TODO:', fixed)
        codes = [d["code"] for d in diagnostics_for(fixed, self.uri)]
        self.assertNotIn("W002", codes)

    def test_add_all_missing_keys_at_once(self):
        source = ("product P {\n  outcome: \"x\"\n  targets: [web]\n}\n"
                  "entity Thing {\n  fields: [name: Text]\n}\n")
        actions = self.actions_for(source)
        action = next(a for a in actions if "lifecycle" in a["title"])
        fixed = apply_action(source, self.URI, action)
        for key in ("lifecycle:", "invariant:", "privacy:"):
            self.assertIn(key, fixed)
        # Only W022 remains: Thing is complete but no operation writes it.
        self.assertEqual([d["code"] for d in
                          diagnostics_for(fixed, self.URI)], ["W022"])

    def test_create_missing_referenced_blocks(self):
        source = """\
product P {
  outcome: "x"
  targets: [web]
}
operation DoThing {
  actor: Ghost
  input: [reference]
  effect: "create Widget with status new"
  failure: "Nope: retry"
}
journey Go {
  steps: [DoThing, MissingOp]
  empty: "none: offer"
  error: "failed: retry"
  offline: "queue"
}
surface App {
  journeys: [Go, MissingJourney]
  design: MissingDesign
}
"""
        actions = self.actions_for(source)
        titles = [a["title"] for a in actions]
        for expected in ("Create actor Ghost", "Create entity Widget",
                         "Create operation MissingOp",
                         "Create journey MissingJourney",
                         "Create design MissingDesign"):
            self.assertTrue(any(t.startswith(expected) for t in titles),
                            titles)
        fixed = source
        for action in actions:
            fixed = apply_action(fixed, self.URI, action)
        errors = [d for d in diagnostics_for(fixed, self.URI)
                  if d["severity"] == 1]
        self.assertEqual(errors, [], fixed)

    def test_whole_node_repairs(self):
        # No product at all.
        source = "actor Customer\n"
        actions = self.actions_for(source)
        action = next(a for a in actions if "product" in a["title"])
        fixed = apply_action(source, self.URI, action)
        self.assertNotIn("W001",
                         [d["code"] for d in diagnostics_for(fixed,
                                                             self.URI)])
        # Money operation without policy Money / consent.
        source = """\
product P {
  outcome: "x"
  targets: [web]
}
actor Customer
operation PayNow {
  actor: Customer
  input: [amount: Money]
  effect: "charge the locked amount"
  failure: "Declined: offer another method"
}
"""
        actions = self.actions_for(source)
        titles = [a["title"] for a in actions]
        self.assertTrue(any("policy Money" in t for t in titles), titles)
        self.assertTrue(any("consent" in t for t in titles), titles)
        fixed = source
        for action in actions:
            fixed = apply_action(fixed, self.URI, action)
        self.assertIn("operations: [PayNow]", fixed)
        self.assertEqual(diagnostics_for(fixed, self.URI), [])
        # Native target without a budget.
        source = source.replace("targets: [web]", "targets: [ios]") \
            .replace("PayNow", "DoNow").replace(
                "charge the locked amount", "record the thing")
        actions = self.actions_for(source)
        action = next(a for a in actions if "budget" in a["title"])
        fixed = apply_action(source, self.URI, action)
        self.assertNotIn("W011",
                         [d["code"] for d in diagnostics_for(fixed,
                                                             self.URI)])

    def test_missing_reference_key_creates_target_too(self):
        source = """\
product P {
  outcome: "x"
  targets: [web]
}
actor Customer
surface App {
  journeys: [Go]
}
journey Go {
  steps: [start]
  empty: "none: offer"
  error: "failed: retry"
  offline: "queue"
}
"""
        actions = self.actions_for(source)
        action = next(a for a in actions if "design" in a["title"])
        fixed = apply_action(source, self.URI, action)
        self.assertIn("design: TodoDesign", fixed)
        self.assertIn("design TodoDesign", fixed)
        self.assertEqual(diagnostics_for(fixed, self.URI), [])

    def test_range_filtering_and_client_diagnostics(self):
        diags = diagnostics_for(HOST_FAULTY, self.uri)
        w002 = next(d for d in diags if d["code"] == "W002")
        # Client passes the diagnostics it has: only those get actions.
        actions = code_actions(HOST_FAULTY, self.uri,
                               diagnostics=[w002])
        self.assertEqual(len(actions), 1)
        self.assertIn("privacy", actions[0]["title"])
        # No client diagnostics: range selects overlapping ones.
        actions = code_actions(HOST_FAULTY, self.uri,
                               range_=w002["range"])
        self.assertEqual(len(actions), 1)


def rpc(method, params=None, msg_id=None):
    msg = {"jsonrpc": "2.0", "method": method, "params": params or {}}
    if msg_id is not None:
        msg["id"] = msg_id
    return msg


class ProtocolTests(WorkspaceFixture):
    def test_server_dispatch_new_methods(self):
        server = LanguageServer()
        out = server.handle_message(rpc(
            "initialize", {"rootUri": self.root_uri}, msg_id=1))
        caps = out[0]["result"]["capabilities"]
        self.assertTrue(caps["workspaceSymbolProvider"])
        self.assertEqual(caps["renameProvider"],
                         {"prepareProvider": True})
        self.assertEqual(caps["codeActionProvider"]["codeActionKinds"],
                         ["quickfix"])
        server.handle_message(rpc("initialized"))
        out = server.handle_message(rpc("textDocument/didOpen", {
            "textDocument": {"uri": self.uri, "languageId": "whole",
                             "version": 1, "text": HOST_FAULTY}}))
        diags = out[0]["params"]["diagnostics"]
        self.assertEqual([d["code"] for d in diags], ["W002", "W012", "W022"])

        out = server.handle_message(rpc(
            "workspace/symbol", {"query": "book"}, msg_id=2))
        self.assertIn("BookHaircut",
                      [s["name"] for s in out[0]["result"]])

        pos = position_of(HOST_FAULTY, "journey Book", offset=9)
        out = server.handle_message(rpc("textDocument/prepareRename", {
            "textDocument": {"uri": self.uri}, "position": pos},
            msg_id=3))
        self.assertEqual(out[0]["result"]["placeholder"], "Book")
        out = server.handle_message(rpc("textDocument/rename", {
            "textDocument": {"uri": self.uri}, "position": pos,
            "newName": "StartBook"}, msg_id=4))
        edits = out[0]["result"]["changes"][self.uri]
        self.assertEqual(len(edits), 2)  # declaration + surface journeys
        out = server.handle_message(rpc("textDocument/rename", {
            "textDocument": {"uri": self.uri}, "position": pos,
            "newName": "not pascal"}, msg_id=5))
        self.assertEqual(out[0]["error"]["code"], -32602)

        out = server.handle_message(rpc("textDocument/codeAction", {
            "textDocument": {"uri": self.uri},
            "range": diags[0]["range"],
            "context": {"diagnostics": diags}}, msg_id=6))
        titles = [a["title"] for a in out[0]["result"]]
        self.assertTrue(any("privacy" in t for t in titles), titles)
        self.assertTrue(any("MissingOp" in t for t in titles), titles)

    def test_subprocess_stdio_session(self):
        env = dict(os.environ, PYTHONPATH=str(ROOT))
        proc = subprocess.Popen(
            [sys.executable, "-m", "whole.lsp", "--stdio"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            cwd=str(self.workspace), env=env)
        self.addCleanup(proc.kill)
        client = _StdioClient(proc)

        result = client.request("initialize",
                                {"rootUri": self.root_uri,
                                 "workspaceFolders": [
                                     {"uri": self.root_uri,
                                      "name": "ws"}]})
        caps = result["capabilities"]
        self.assertTrue(caps["workspaceSymbolProvider"])
        self.assertTrue(caps["renameProvider"]["prepareProvider"])
        self.assertIn("quickfix",
                      caps["codeActionProvider"]["codeActionKinds"])
        client.notify("initialized")

        client.notify("textDocument/didOpen", {
            "textDocument": {"uri": self.uri, "languageId": "whole",
                             "version": 1, "text": HOST_FAULTY}})
        publish = client.wait_notification(
            "textDocument/publishDiagnostics")
        diags = publish["params"]["diagnostics"]
        # Expanded graph: only the two host faults, nothing about the
        # module-provided BookHaircut/Pay/Booking/Money nodes.
        self.assertEqual([d["code"] for d in diags], ["W002", "W012", "W022"])

        hover_result = client.request("textDocument/hover", {
            "textDocument": {"uri": self.uri},
            "position": position_of(HOST_FAULTY, "steps: [BookHaircut",
                                    offset=10)})
        self.assertIn("booking@1.0.0",
                      hover_result["contents"]["value"])

        definition_result = client.request("textDocument/definition", {
            "textDocument": {"uri": self.uri},
            "position": position_of(HOST_FAULTY, "steps: [BookHaircut",
                                    offset=10)})
        self.assertTrue(definition_result["uri"].endswith(
            "registry/booking/fragment.whole"))

        symbols = client.request("workspace/symbol", {"query": "book"})
        self.assertIn("BookHaircut", [s["name"] for s in symbols])

        pos = position_of(HOST_FAULTY, "journey Book", offset=9)
        prepared = client.request("textDocument/prepareRename", {
            "textDocument": {"uri": self.uri}, "position": pos})
        self.assertEqual(prepared["placeholder"], "Book")
        edit = client.request("textDocument/rename", {
            "textDocument": {"uri": self.uri}, "position": pos,
            "newName": "StartBook"})
        self.assertEqual(len(edit["changes"][self.uri]), 2)
        error = client.request_error("textDocument/rename", {
            "textDocument": {"uri": self.uri}, "position": pos,
            "newName": "Booking"})  # provided by the booking module
        self.assertEqual(error["code"], -32602)

        actions = client.request("textDocument/codeAction", {
            "textDocument": {"uri": self.uri},
            "range": diags[0]["range"],
            "context": {"diagnostics": diags}})
        titles = [a["title"] for a in actions]
        self.assertTrue(any("privacy" in t for t in titles), titles)
        self.assertTrue(any("MissingOp" in t for t in titles), titles)
        for action in actions:
            self.assertEqual(action["kind"], "quickfix")
            self.assertIn(self.uri, action["edit"]["changes"])

        self.assertIsNone(client.request("shutdown"))
        client.notify("exit")
        self.assertEqual(proc.wait(timeout=15), 0)
        proc.stdin.close()
        proc.stdout.close()


class _StdioClient:
    """Minimal framed JSON-RPC client over a subprocess's stdio."""

    def __init__(self, proc):
        self.proc = proc
        self.buffer = b""
        self.notifications = []
        self.next_id = 1

    def _send(self, msg):
        write_message(self.proc.stdin, msg)

    def _read_message(self, deadline):
        while True:
            header, sep, rest = self.buffer.partition(b"\r\n\r\n")
            if sep:
                length = None
                for line in header.split(b"\r\n"):
                    name, _, value = line.partition(b":")
                    if name.strip().lower() == b"content-length":
                        length = int(value.strip())
                if length is not None and len(rest) >= length:
                    body, self.buffer = rest[:length], rest[length:]
                    return json.loads(body.decode("utf-8"))
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("timed out waiting for LSP message; "
                                   f"buffer={self.buffer!r}")
            ready, _, _ = select.select([self.proc.stdout], [], [],
                                        remaining)
            if not ready:
                raise TimeoutError("timed out waiting for LSP message")
            chunk = os.read(self.proc.stdout.fileno(), 65536)
            if not chunk:
                raise EOFError("language server closed stdout")
            self.buffer += chunk

    def notify(self, method, params=None):
        self._send(rpc(method, params))

    def request(self, method, params=None):
        msg_id = self.next_id
        self.next_id += 1
        self._send(rpc(method, params, msg_id=msg_id))
        deadline = time.monotonic() + 20
        while True:
            msg = self._read_message(deadline)
            if msg.get("id") == msg_id:
                if "error" in msg:
                    raise AssertionError(f"{method} failed: {msg['error']}")
                return msg.get("result")
            self.notifications.append(msg)

    def request_error(self, method, params=None):
        msg_id = self.next_id
        self.next_id += 1
        self._send(rpc(method, params, msg_id=msg_id))
        deadline = time.monotonic() + 20
        while True:
            msg = self._read_message(deadline)
            if msg.get("id") == msg_id:
                assert "error" in msg, f"{method} unexpectedly succeeded"
                return msg["error"]
            self.notifications.append(msg)

    def wait_notification(self, method):
        for i, msg in enumerate(self.notifications):
            if msg.get("method") == method:
                return self.notifications.pop(i)
        deadline = time.monotonic() + 20
        while True:
            msg = self._read_message(deadline)
            if msg.get("method") == method:
                return msg
            self.notifications.append(msg)


if __name__ == "__main__":
    unittest.main()
