"""v0.8 coordinator integration: lanes wired into parser/checker/
runtime/hosted/generator/CLI, LvnChess declarations."""
import json
import threading
import unittest
import urllib.request

from whole.parser import parse
from whole.checker import check, errors
from whole.generator import web_app
from whole.cli import main as cli_main


def codes(graph):
    return {d["code"] for d in check(graph)}


class ParserCheckerV08Test(unittest.TestCase):
    def test_enum_field_parses_and_checks(self):
        src = open("examples/lvnchess.whole").read()
        graph = parse(src)
        match = next(n for n in graph["nodes"] if n["name"] == "Match")
        self.assertIn("Enum[white_win", match["field_types"]["result_code"])
        self.assertEqual(errors(check(graph)), [])

    def test_new_kinds_parse(self):
        graph = parse(open("examples/lvnchess.whole").read())
        kinds = {n["kind"] for n in graph["nodes"]}
        self.assertTrue({"notification", "subscription", "clock"} <= kinds)

    def test_bad_bracket_and_guard_flagged(self):
        src = open("examples/barbershop.whole").read()
        bad = src + ('\nlogic BadBracket {\n  input: [x]\n  output: [y]\n'
                     '  bracket: "single_elimination banana"\n}\n')
        self.assertIn("W038", codes(parse(bad)))


class GeneratorV08Test(unittest.TestCase):
    def test_variants_csp_realtime_emitted(self):
        graph = parse(open("examples/lvnchess.whole").read())
        page = web_app(graph)
        for marker in ("Content-Security-Policy", "prefers-color-scheme",
                       "prefers-reduced-motion", "@media print",
                       "EventSource", "/api/events?channel="):
            self.assertIn(marker, page)


class RuntimeV08Test(unittest.TestCase):
    def _server(self, **kw):
        from whole.runtime import make_server
        graph = parse(open("examples/barbershop.whole").read())
        server = make_server(graph, port=0, **kw)
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, f"http://127.0.0.1:{server.server_address[1]}"

    def test_health_public_shape_and_sse(self):
        _, base = self._server()
        with urllib.request.urlopen(base + "/health", timeout=5) as r:
            self.assertEqual(json.load(r), {"status": "ok"})
        with urllib.request.urlopen(base + "/api/events", timeout=5) as r:
            self.assertIn("text/event-stream",
                          r.headers["Content-Type"])
            self.assertIn(b":", r.read())

    def test_body_token_refused_by_default_legacy_flag(self):
        from whole.app_crypto import decide_token_source
        d = decide_token_source({}, {"token": "whole_" + "A" * 43})
        self.assertFalse(d.accepted)


class CliV08Test(unittest.TestCase):
    def test_version_and_doctor(self):
        self.assertEqual(cli_main(["--version"]), 0)
        self.assertEqual(cli_main(["doctor"]), 0)


if __name__ == "__main__":
    unittest.main()
