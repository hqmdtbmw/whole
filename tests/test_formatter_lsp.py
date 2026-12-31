"""Formatter + LSP + VS Code skeleton tests (Whole v0.5, lane 3)."""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from whole.formatter import format_source, is_formatted, main as fmt_main
from whole.lsp import (
    COMPLETION_KEYS, LanguageServer, completions, definition,
    diagnostics_for, document_symbols, formatting_edits, hover,
    read_message, serve_stdio, write_message,
)
from whole.parser import KINDS, ParseError, parse

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = sorted((ROOT / "examples").glob("*.whole"))

MESSY = """\
#Shop header
//second line

product   Shop {
targets:[web,ios]
    outcome:   "Sell things fast"
    non_goals: [ marketplace ]
}
actor Owner
actor Cashier   extends   Owner
entity Product {
privacy: "visible to Owner"
invariant: "sku is unique"
fields: [ sku:Text   unique , price:Money,stock: Quantity ]
invariant: "stock never goes below zero"
# note about lifecycle
lifecycle: [active,archived]
}
operation Sell {
effect: "create Product"
actor: Cashier
input: [ sku : Text ]
failure: "Nope: try again"
}
policy Money {
rule: every payment audited
}
actor Empty {
}
use booking
"""

MESSY_FORMATTED = """\
# Shop header
// second line

product Shop {
  outcome: "Sell things fast"
  non_goals: [marketplace]
  targets: [web, ios]
}

actor Owner
actor Cashier extends Owner

entity Product {
  fields: [sku: Text unique, price: Money, stock: Quantity]
  # note about lifecycle
  lifecycle: [active, archived]
  invariant: "sku is unique"
  invariant: "stock never goes below zero"
  privacy: "visible to Owner"
}

operation Sell {
  actor: Cashier
  input: [sku: Text]
  effect: "create Product"
  failure: "Nope: try again"
}

policy Money {
  rule: "every payment audited"
}

actor Empty

use booking
"""


def strip_lines(graph):
    return [{k: v for k, v in node.items() if k != "line"}
            for node in graph["nodes"]]


def position_of(source, needle, occurrence=1, offset=1):
    """LSP position inside the nth occurrence of needle."""
    index = -1
    for _ in range(occurrence):
        index = source.index(needle, index + 1)
    index += offset
    line = source.count("\n", 0, index)
    character = index - (source.rfind("\n", 0, index) + 1)
    return {"line": line, "character": character}


class FormatterTests(unittest.TestCase):
    def test_examples_format_idempotently(self):
        self.assertGreaterEqual(len(EXAMPLES), 4)
        for path in EXAMPLES:
            source = path.read_text(encoding="utf-8")
            with self.subTest(example=path.name):
                once = format_source(source)
                self.assertEqual(format_source(once), once)
                self.assertTrue(is_formatted(once))

    def test_examples_round_trip_to_same_graph(self):
        for path in EXAMPLES:
            source = path.read_text(encoding="utf-8")
            with self.subTest(example=path.name):
                self.assertEqual(strip_lines(parse(format_source(source))),
                                 strip_lines(parse(source)))

    def test_messy_fixture_exact_output(self):
        self.assertEqual(format_source(MESSY), MESSY_FORMATTED)

    def test_messy_idempotent_and_round_trips(self):
        once = format_source(MESSY)
        self.assertEqual(format_source(once), once)
        # `use` lines are registry syntax; strip for the graph compare.
        strip_use = lambda s: "\n".join(  # noqa: E731
            line for line in s.splitlines()
            if not line.strip().startswith("use "))
        self.assertEqual(strip_lines(parse(strip_use(once))),
                         strip_lines(parse(strip_use(MESSY))))

    def test_comments_preserved(self):
        formatted = format_source(MESSY)
        for comment in ("# Shop header", "// second line",
                        "# note about lifecycle"):
            self.assertIn(comment, formatted)
        messy_comments = [l.strip() for l in MESSY.splitlines()
                          if l.strip().startswith(("#", "//"))]
        formatted_comments = [l.strip() for l in formatted.splitlines()
                              if l.strip().startswith(("#", "//"))]
        self.assertEqual(len(messy_comments), len(formatted_comments))

    def test_trailing_comments_and_blank_collapse(self):
        source = "actor A\n\n\n\nactor B\n\n# trailing note\n"
        self.assertEqual(format_source(source),
                         "actor A\nactor B\n# trailing note\n")

    def test_crlf_and_missing_trailing_newline(self):
        source = "actor A\r\nactor B extends A"
        formatted = format_source(source)
        self.assertEqual(formatted, "actor A\nactor B extends A\n")
        self.assertEqual(format_source(formatted), formatted)

    def test_unknown_keys_sort_after_known_alphabetically(self):
        source = ("budget B {\n  zeta: \"1\"\n  limit: \"5MB\"\n"
                  "  alpha: \"2\"\n  metric: \"size\"\n}\n")
        self.assertEqual(
            format_source(source),
            "budget B {\n  metric: \"size\"\n  limit: \"5MB\"\n"
            "  alpha: \"2\"\n  zeta: \"1\"\n}\n")

    def test_inline_hash_is_value_text_not_comment(self):
        # The parser has no inline comments; the formatter must not
        # drop the text, it quotes it as the value it already is.
        source = "policy P {\n  rule: audited # always\n}\n"
        formatted = format_source(source)
        self.assertIn('rule: "audited # always"', formatted)
        self.assertEqual(strip_lines(parse(formatted)),
                         strip_lines(parse(source)))

    def test_use_line_version_pin_preserved(self):
        source = "use payments@1.0.0\n\nactor Customer\n"
        self.assertEqual(format_source(source), source)

    def test_empty_and_comment_only(self):
        self.assertEqual(format_source(""), "")
        self.assertEqual(format_source("\n\n"), "")
        self.assertEqual(format_source("# just a note"),
                         "# just a note\n")

    def test_unparseable_source_refused(self):
        with self.assertRaises(ParseError):
            format_source("entity {\n  fields: [sku]\n}\n")
        with self.assertRaises(ParseError):
            format_source("widget Thing\n")


class FormatterMainTests(unittest.TestCase):
    def test_stdin_to_stdout(self):
        out, err = io.StringIO(), io.StringIO()
        code = fmt_main([], stdin=io.StringIO(MESSY), stdout=out,
                        stderr=err)
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue(), MESSY_FORMATTED)

    def test_check_exit_codes(self):
        err = io.StringIO()
        self.assertEqual(fmt_main(
            ["--check"], stdin=io.StringIO(MESSY),
            stdout=io.StringIO(), stderr=err), 1)
        self.assertEqual(fmt_main(
            ["--check"], stdin=io.StringIO(MESSY_FORMATTED),
            stdout=io.StringIO(), stderr=err), 0)

    def test_write_in_place_and_parse_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "shop.whole")
            Path(path).write_text(MESSY, encoding="utf-8")
            self.assertEqual(fmt_main(
                ["--write", path], stdout=io.StringIO(),
                stderr=io.StringIO()), 0)
            self.assertEqual(Path(path).read_text(encoding="utf-8"),
                             MESSY_FORMATTED)
            Path(path).write_text("widget Thing\n", encoding="utf-8")
            err = io.StringIO()
            self.assertEqual(fmt_main(
                ["--write", path], stdout=io.StringIO(), stderr=err), 2)
            self.assertIn("W000", err.getvalue())
            # Refused input is left untouched.
            self.assertEqual(Path(path).read_text(encoding="utf-8"),
                             "widget Thing\n")


class DiagnosticsTests(unittest.TestCase):
    def test_broken_example_ranged_structured_errors(self):
        source = (ROOT / "examples" / "broken.whole").read_text()
        diags = diagnostics_for(source)
        codes = [d["code"] for d in diags]
        for expected in ("W001", "W002", "W003", "W004", "W005",
                         "W006", "W008"):
            self.assertIn(expected, codes)
        for diag in diags:
            self.assertEqual(diag["source"], "whole")
            self.assertIn(diag["severity"], (1, 2))
            self.assertIn("Repair:", diag["message"])
            self.assertEqual(diag["data"]["code"], diag["code"])
            self.assertTrue(diag["data"]["repair"])
            self.assertGreaterEqual(diag["range"]["end"]["character"],
                                    diag["range"]["start"]["character"])
        # W002 ranges over the entity header line.
        w002 = next(d for d in diags if d["code"] == "W002")
        header_line = source.splitlines()[w002["range"]["start"]["line"]]
        self.assertIn("entity Booking", header_line)

    def test_warnings_are_severity_2(self):
        source = (ROOT / "examples" / "barbershop.whole").read_text()
        diags = diagnostics_for(source)
        self.assertTrue(diags)  # open unknown etc. warn, never error
        self.assertTrue(all(d["severity"] == 2 for d in diags))
        self.assertIn("W007", [d["code"] for d in diags])

    def test_parse_error_is_single_w000(self):
        diags = diagnostics_for("product Shop {\n  outcome \"x\"\n}\n")
        self.assertEqual(len(diags), 1)
        self.assertEqual(diags[0]["code"], "W000")
        self.assertEqual(diags[0]["severity"], 1)
        self.assertEqual(diags[0]["range"]["start"]["line"], 1)

    def test_use_line_is_not_a_parse_error(self):
        diags = diagnostics_for("use booking\n\nactor Customer\n")
        self.assertNotIn("W000", [d["code"] for d in diags])


class HoverCompletionDefinitionTests(unittest.TestCase):
    SOURCE = (ROOT / "examples" / "barbershop.whole").read_text()
    URI = "file:///barbershop.whole"

    def test_hover_kind_key_and_reference(self):
        kind = hover(self.SOURCE, position_of(self.SOURCE, "entity Booking"))
        self.assertIn("**entity**", kind["contents"]["value"])
        self.assertIn("Required: fields, lifecycle, invariant, privacy",
                      kind["contents"]["value"])
        key = hover(self.SOURCE, position_of(self.SOURCE, "invariant:"))
        self.assertIn("entity.invariant", key["contents"]["value"])
        ref = hover(self.SOURCE,
                    position_of(self.SOURCE, "actor: Customer", offset=9))
        self.assertIn("**actor Customer**", ref["contents"]["value"])
        self.assertIsNone(hover(self.SOURCE, {"line": 2, "character": 0}))

    def test_hover_type_name(self):
        result = hover(self.SOURCE,
                       position_of(self.SOURCE, "slot: TimeRange", offset=8))
        self.assertIn("field type", result["contents"]["value"])

    def test_completion_top_level_kinds(self):
        labels = [i["label"] for i in completions(
            self.SOURCE + "\n", {"line": len(self.SOURCE.splitlines()),
                                 "character": 0})]
        for kind in KINDS:
            self.assertIn(kind, labels)
        self.assertIn("use", labels)

    def test_completion_keys_inside_block(self):
        source = "entity Booking {\n  fields: [sku]\n  \n}\n"
        labels = [i["label"] for i in completions(
            source, {"line": 2, "character": 2})]
        self.assertEqual(labels, ["lifecycle", "invariant", "privacy"])
        # invariant is repeatable: offered even when present.
        source = ("entity Booking {\n  invariant: \"a\"\n  \n}\n")
        labels = [i["label"] for i in completions(
            source, {"line": 2, "character": 2})]
        self.assertIn("invariant", labels)
        self.assertNotIn("fields", labels[:0])

    def test_completion_references(self):
        actor_src = "actor Customer\nactor Barber\noperation Pay {\n  actor: \n}\n"
        labels = [i["label"] for i in completions(
            actor_src, {"line": 3, "character": 9})]
        self.assertEqual(labels, ["Customer", "Barber"])

        steps_src = ("operation Pay {\n}\njourney Book {\n"
                     "  steps: [choose, ]\n}\n")
        labels = [i["label"] for i in completions(
            steps_src, position_of(steps_src, "steps: [choose, ",
                                   offset=len("steps: [choose, ")))]
        self.assertEqual(labels, ["Pay"])

        surface_src = ("journey Book {\n}\ndesign ShopDesign {\n}\n"
                       "surface App {\n  journeys: []\n  design: \n}\n")
        labels = [i["label"] for i in completions(
            surface_src, {"line": 6, "character": 10})]
        self.assertEqual(labels, ["ShopDesign"])

        extends_src = "actor Barber\nactor Owner extends \n"
        labels = [i["label"] for i in completions(
            extends_src, {"line": 1, "character": 20})]
        self.assertEqual(labels, ["Barber"])

    def test_completion_targets_types_modifiers(self):
        targets = [i["label"] for i in completions(
            "product P {\n  targets: []\n}\n", {"line": 1, "character": 12})]
        self.assertIn("web", targets)
        self.assertIn("agent_mcp", targets)

        type_src = "entity E {\n  fields: [sku: ]\n}\n"
        labels = [i["label"] for i in completions(
            type_src, {"line": 1, "character": 16})]
        self.assertIn("Text", labels)
        self.assertIn("TimeRange", labels)
        self.assertIn("E", labels)  # declared entity as reference type

        mod_src = "entity E {\n  fields: [sku: Text ]\n}\n"
        labels = [i["label"] for i in completions(
            mod_src, {"line": 1, "character": 21})]
        self.assertIn("unique", labels)

    def test_definition_reference_to_declaration(self):
        result = definition(
            self.SOURCE, self.URI,
            position_of(self.SOURCE, "actor: Customer", offset=9))
        self.assertEqual(result["uri"], self.URI)
        decl_line = self.SOURCE.splitlines()[result["range"]["start"]["line"]]
        self.assertEqual(decl_line, "actor Customer")

        step = definition(
            self.SOURCE, self.URI,
            position_of(self.SOURCE, "steps: [choose_barber, choose_service, choose_slot, BookHaircut",
                        offset=len("steps: [choose_barber, choose_service, choose_slot, ")))
        decl_line = self.SOURCE.splitlines()[step["range"]["start"]["line"]]
        self.assertTrue(decl_line.startswith("operation BookHaircut"))

        parent = definition(
            self.SOURCE, self.URI,
            position_of(self.SOURCE, "actor Owner extends Barber",
                        offset=len("actor Owner extends ")))
        decl_line = self.SOURCE.splitlines()[parent["range"]["start"]["line"]]
        self.assertEqual(decl_line, "actor Barber")

        effect = definition(
            self.SOURCE, self.URI,
            position_of(self.SOURCE, 'effect: "create Booking',
                        offset=len('effect: "create ')))
        decl_line = self.SOURCE.splitlines()[effect["range"]["start"]["line"]]
        self.assertTrue(decl_line.startswith("entity Booking"))

    def test_definition_unresolved_is_none(self):
        broken = (ROOT / "examples" / "broken.whole").read_text()
        self.assertIsNone(definition(
            broken, self.URI,
            position_of(broken, "actor: Ghost", offset=9)))

    def test_document_symbols(self):
        symbols = document_symbols(self.SOURCE)
        names = [s["name"] for s in symbols]
        self.assertIn("Barbershop", names)
        self.assertIn("Booking", names)
        booking = next(s for s in symbols if s["name"] == "Booking")
        self.assertEqual(booking["detail"], "entity")
        self.assertEqual(
            [c["name"] for c in booking["children"]],
            ["fields", "lifecycle", "invariant", "invariant", "privacy"])

    def test_formatting_edits(self):
        edits = formatting_edits(MESSY)
        self.assertEqual(len(edits), 1)
        self.assertEqual(edits[0]["newText"], MESSY_FORMATTED)
        self.assertEqual(edits[0]["range"]["start"],
                         {"line": 0, "character": 0})
        self.assertEqual(formatting_edits(MESSY_FORMATTED), [])
        self.assertEqual(formatting_edits("widget Thing\n"), [])


def rpc(method, params=None, msg_id=None):
    msg = {"jsonrpc": "2.0", "method": method, "params": params or {}}
    if msg_id is not None:
        msg["id"] = msg_id
    return msg


class ProtocolTests(unittest.TestCase):
    URI = "file:///shop.whole"

    def initialized_server(self):
        server = LanguageServer()
        out = server.handle_message(rpc("initialize", {}, msg_id=1))
        self.assertEqual(out[0]["id"], 1)
        caps = out[0]["result"]["capabilities"]
        self.assertTrue(caps["hoverProvider"])
        self.assertTrue(caps["definitionProvider"])
        self.assertTrue(caps["documentFormattingProvider"])
        self.assertEqual(caps["textDocumentSync"]["change"], 1)
        self.assertEqual(server.handle_message(rpc("initialized")), [])
        return server

    def test_request_before_initialize_refused(self):
        server = LanguageServer()
        out = server.handle_message(rpc(
            "textDocument/hover",
            {"textDocument": {"uri": self.URI},
             "position": {"line": 0, "character": 0}}, msg_id=9))
        self.assertEqual(out[0]["error"]["code"], -32002)

    def test_open_change_save_close_publish_diagnostics(self):
        server = self.initialized_server()
        broken = (ROOT / "examples" / "broken.whole").read_text()
        out = server.handle_message(rpc("textDocument/didOpen", {
            "textDocument": {"uri": self.URI, "languageId": "whole",
                             "version": 1, "text": broken}}))
        self.assertEqual(out[0]["method"],
                         "textDocument/publishDiagnostics")
        self.assertTrue(out[0]["params"]["diagnostics"])
        self.assertEqual(out[0]["params"]["version"], 1)

        clean = (ROOT / "examples" / "barbershop.whole").read_text()
        out = server.handle_message(rpc("textDocument/didChange", {
            "textDocument": {"uri": self.URI, "version": 2},
            "contentChanges": [{"text": clean}]}))
        codes = [d["code"] for d in out[0]["params"]["diagnostics"]]
        self.assertNotIn("W001", codes)

        # Incremental range change is applied too.
        out = server.handle_message(rpc("textDocument/didChange", {
            "textDocument": {"uri": self.URI, "version": 3},
            "contentChanges": [{
                "range": {"start": {"line": 0, "character": 0},
                          "end": {"line": 0, "character": 0}},
                "text": "# edited\n"}]}))
        self.assertTrue(server.documents[self.URI]["text"]
                        .startswith("# edited\n"))

        out = server.handle_message(rpc("textDocument/didSave", {
            "textDocument": {"uri": self.URI}, "text": broken}))
        self.assertTrue(out[0]["params"]["diagnostics"])

        out = server.handle_message(rpc("textDocument/didClose", {
            "textDocument": {"uri": self.URI}}))
        self.assertEqual(out[0]["params"]["diagnostics"], [])
        self.assertNotIn(self.URI, server.documents)

    def test_feature_requests_and_unknown_method(self):
        server = self.initialized_server()
        source = (ROOT / "examples" / "barbershop.whole").read_text()
        server.handle_message(rpc("textDocument/didOpen", {
            "textDocument": {"uri": self.URI, "languageId": "whole",
                             "version": 1, "text": source}}))
        out = server.handle_message(rpc("textDocument/hover", {
            "textDocument": {"uri": self.URI},
            "position": position_of(source, "entity Booking")}, msg_id=2))
        self.assertIn("entity", out[0]["result"]["contents"]["value"])
        out = server.handle_message(rpc("textDocument/completion", {
            "textDocument": {"uri": self.URI},
            "position": {"line": 0, "character": 0}}, msg_id=3))
        self.assertIn("items", out[0]["result"])
        out = server.handle_message(rpc("textDocument/nope", {}, msg_id=4))
        self.assertEqual(out[0]["error"]["code"], -32601)
        self.assertEqual(server.handle_message(
            rpc("workspace/didChangeConfiguration", {})), [])

    def test_shutdown_exit_codes(self):
        server = self.initialized_server()
        out = server.handle_message(rpc("shutdown", {}, msg_id=5))
        self.assertIsNone(out[0]["result"])
        out = server.handle_message(rpc("textDocument/hover", {
            "textDocument": {"uri": self.URI},
            "position": {"line": 0, "character": 0}}, msg_id=6))
        self.assertEqual(out[0]["error"]["code"], -32600)
        server.handle_message(rpc("exit"))
        self.assertEqual(server.exit_code, 0)

        server = self.initialized_server()
        server.handle_message(rpc("exit"))
        self.assertEqual(server.exit_code, 1)

    def test_framed_protocol_over_bytesio(self):
        stdin = io.BytesIO()
        source = (ROOT / "examples" / "broken.whole").read_text()
        for msg in (rpc("initialize", {}, msg_id=1),
                    rpc("initialized"),
                    rpc("textDocument/didOpen", {
                        "textDocument": {"uri": self.URI,
                                         "languageId": "whole",
                                         "version": 1, "text": source}}),
                    rpc("shutdown", {}, msg_id=2),
                    rpc("exit")):
            write_message(stdin, msg)
        stdin.seek(0)
        stdout = io.BytesIO()
        self.assertEqual(serve_stdio(stdin, stdout), 0)
        stdout.seek(0)
        messages = []
        while True:
            msg = read_message(stdout)
            if msg is None:
                break
            messages.append(msg)
        self.assertEqual(messages[0]["id"], 1)
        self.assertIn("capabilities", messages[0]["result"])
        publish = next(m for m in messages
                       if m.get("method")
                       == "textDocument/publishDiagnostics")
        self.assertTrue(publish["params"]["diagnostics"])
        self.assertEqual(messages[-1]["id"], 2)
        self.assertIsNone(messages[-1]["result"])

    def test_framed_protocol_subprocess(self):
        stdin = io.BytesIO()
        for msg in (rpc("initialize", {}, msg_id=1),
                    rpc("initialized"),
                    rpc("shutdown", {}, msg_id=2),
                    rpc("exit")):
            write_message(stdin, msg)
        proc = subprocess.run(
            [sys.executable, "-m", "whole.lsp", "--stdio"],
            input=stdin.getvalue(), capture_output=True,
            cwd=str(ROOT), timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())
        stdout = io.BytesIO(proc.stdout)
        first = read_message(stdout)
        self.assertEqual(first["result"]["serverInfo"]["name"],
                         "whole-lsp")
        second = read_message(stdout)
        self.assertEqual(second["id"], 2)


class VsCodeSkeletonTests(unittest.TestCase):
    VSCODE = ROOT / "editors" / "vscode"

    def load_json(self, relative):
        return json.loads((self.VSCODE / relative).read_text(
            encoding="utf-8"))

    def test_package_json_valid_and_paths_exist(self):
        package = self.load_json("package.json")
        self.assertEqual(package["main"], "./extension.js")
        self.assertTrue((self.VSCODE / "extension.js").exists())
        languages = package["contributes"]["languages"]
        self.assertEqual(languages[0]["id"], "whole")
        self.assertIn(".whole", languages[0]["extensions"])
        self.assertTrue((self.VSCODE
                         / languages[0]["configuration"]).exists())
        grammars = package["contributes"]["grammars"]
        self.assertEqual(grammars[0]["scopeName"], "source.whole")
        self.assertTrue((self.VSCODE / grammars[0]["path"]).exists())
        properties = package["contributes"]["configuration"]["properties"]
        for setting in ("whole.lsp.enabled", "whole.lsp.command",
                        "whole.lsp.args", "whole.lsp.cwd"):
            self.assertIn(setting, properties)
        self.assertEqual(properties["whole.lsp.args"]["default"], ["lsp"])

    def test_language_configuration_valid(self):
        config = self.load_json("language-configuration.json")
        self.assertEqual(config["comments"]["lineComment"], "#")
        self.assertIn(["{", "}"], config["brackets"])
        for pattern in config["indentationRules"].values():
            re.compile(pattern)

    def test_grammar_covers_kinds_keys_strings_comments(self):
        grammar = self.load_json("syntaxes/whole.tmLanguage.json")
        self.assertEqual(grammar["scopeName"], "source.whole")
        text = json.dumps(grammar)
        for kind in KINDS:
            self.assertIn(kind, text)
        for keys in COMPLETION_KEYS.values():
            for key in keys:
                self.assertIn(key, text)
        for scope in ("comment.line", "string.quoted.double",
                      "storage.type.construct",
                      "support.type.property-name",
                      "entity.name.type", "keyword.control.extends",
                      "support.class.type"):
            self.assertIn(scope, text)

        def check_patterns(node):
            if isinstance(node, dict):
                for field in ("match", "begin", "end"):
                    if field in node:
                        re.compile(node[field])
                for value in node.values():
                    check_patterns(value)
            elif isinstance(node, list):
                for value in node:
                    check_patterns(value)

        check_patterns(grammar)

    def test_extension_js_syntax_and_wiring(self):
        source = (self.VSCODE / "extension.js").read_text(encoding="utf-8")
        for needle in ("activate", "deactivate",
                       "textDocument/publishDiagnostics",
                       "registerHoverProvider",
                       "registerCompletionItemProvider",
                       "registerDefinitionProvider",
                       "registerDocumentFormattingEditProvider",
                       "whole.restartLspServer", "Content-Length"):
            self.assertIn(needle, source)
        node = shutil.which("node")
        if node:
            proc = subprocess.run(
                [node, "--check", str(self.VSCODE / "extension.js")],
                capture_output=True, timeout=30)
            self.assertEqual(proc.returncode, 0,
                             proc.stderr.decode())

    def test_readme_documents_settings_and_limits(self):
        readme = (self.VSCODE / "README.md").read_text(encoding="utf-8")
        for needle in ("whole.lsp.command", "extensionDevelopmentPath",
                       "Honest limits", "not a published extension"):
            self.assertIn(needle, readme)


if __name__ == "__main__":
    unittest.main()
