"""Tests for the Whole MCP server (whole.mcp_server), AGENTS.md guide
and schema/whole-graph.schema.json.

Run from the repo root: python3 -m unittest discover -s tests -v
"""
import io
import json
import os
import tempfile
import unittest

from whole.mcp_server import TOOLS, handle_message, propose_patch, serve_stdio
from whole.parser import KINDS, parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXAMPLES = os.path.join(ROOT, "examples")

EXPECTED_TOOLS = {
    "whole_read_graph", "whole_check", "whole_diagnostics",
    "whole_propose_patch", "whole_apply_patch", "whole_simulate",
    "whole_build", "whole_author_guide", "whole_views",
    "whole_algorithm",
}


def read_example(name):
    with open(os.path.join(EXAMPLES, name), encoding="utf-8") as f:
        return f.read()


def call_tool(name, arguments=None, msg_id=1):
    response = handle_message({
        "jsonrpc": "2.0", "id": msg_id, "method": "tools/call",
        "params": {"name": name, "arguments": arguments or {}},
    })
    assert response is not None and "result" in response, response
    result = response["result"]
    text = result["content"][0]["text"]
    return result, text


def call_tool_json(name, arguments=None):
    result, text = call_tool(name, arguments)
    return result, json.loads(text)


class TestProtocol(unittest.TestCase):
    def test_initialize(self):
        response = handle_message({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                       "clientInfo": {"name": "test", "version": "0"}},
        })
        result = response["result"]
        self.assertEqual(result["protocolVersion"], "2024-11-05")
        self.assertIn("tools", result["capabilities"])
        self.assertEqual(result["serverInfo"]["name"], "whole")
        self.assertTrue(result["serverInfo"]["version"])

    def test_initialized_notification_has_no_response(self):
        self.assertIsNone(handle_message(
            {"jsonrpc": "2.0", "method": "notifications/initialized"}))

    def test_ping(self):
        response = handle_message({"jsonrpc": "2.0", "id": 7, "method": "ping"})
        self.assertEqual(response["id"], 7)
        self.assertEqual(response["result"], {})

    def test_tools_list(self):
        response = handle_message(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tools = response["result"]["tools"]
        self.assertEqual({t["name"] for t in tools}, EXPECTED_TOOLS)
        for tool in tools:
            self.assertTrue(tool["description"], tool["name"])
            schema = tool["inputSchema"]
            self.assertEqual(schema["type"], "object", tool["name"])
            self.assertIn("properties", schema, tool["name"])

    def test_unknown_method_is_jsonrpc_error(self):
        response = handle_message(
            {"jsonrpc": "2.0", "id": 3, "method": "resources/list"})
        self.assertIn("error", response)
        self.assertEqual(response["error"]["code"], -32601)

    def test_unknown_tool_is_jsonrpc_error(self):
        response = handle_message({
            "jsonrpc": "2.0", "id": 4, "method": "tools/call",
            "params": {"name": "whole_nope", "arguments": {}},
        })
        self.assertIn("error", response)
        self.assertIn("whole_nope", response["error"]["message"])

    def test_serve_stdio_round_trip(self):
        requests = "\n".join([
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                        "params": {}}),
            json.dumps({"jsonrpc": "2.0",
                        "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
            "not json",
            "",
        ])
        out = io.StringIO()
        serve_stdio(stdin=io.StringIO(requests), stdout=out)
        lines = [json.loads(line) for line in out.getvalue().splitlines()]
        # initialize + ping + parse error; notification answered with silence
        self.assertEqual(len(lines), 3)
        self.assertEqual(lines[0]["result"]["serverInfo"]["name"], "whole")
        self.assertEqual(lines[1]["result"], {})
        self.assertEqual(lines[2]["error"]["code"], -32700)


class TestCheckTools(unittest.TestCase):
    def test_check_barbershop_zero_errors(self):
        result, payload = call_tool_json(
            "whole_check", {"source": read_example("barbershop.whole")})
        self.assertFalse(result["isError"])
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["error_count"], 0)
        # the open unknown (and any advisory rules) warn, not error
        self.assertGreaterEqual(payload["warning_count"], 1)

    def test_check_by_path(self):
        _, payload = call_tool_json(
            "whole_check", {"path": os.path.join(EXAMPLES, "barbershop.whole")})
        self.assertEqual(payload["error_count"], 0)

    def test_check_broken_source_reports_errors_with_repairs(self):
        result, payload = call_tool_json(
            "whole_check", {"source": read_example("broken.whole")})
        self.assertTrue(result["isError"])
        self.assertGreater(payload["error_count"], 0)
        for diag in payload["diagnostics"]:
            for key in ("code", "node", "impact", "repair"):
                self.assertIn(key, diag)

    def test_diagnostics_returns_only_errors(self):
        _, payload = call_tool_json(
            "whole_diagnostics", {"source": read_example("barbershop.whole")})
        self.assertEqual(payload["errors"], [])
        self.assertGreaterEqual(payload["warning_count"], 1)
        _, payload = call_tool_json(
            "whole_diagnostics", {"source": read_example("broken.whole")})
        self.assertGreater(payload["error_count"], 0)
        self.assertTrue(all(d["severity"] == "error" for d in payload["errors"]))
        self.assertTrue(all(d["repair"] for d in payload["errors"]))

    def test_read_graph(self):
        _, graph = call_tool_json(
            "whole_read_graph",
            {"path": os.path.join(EXAMPLES, "barbershop.whole")})
        self.assertEqual(graph["version"], "0.1")
        ids = {n["id"] for n in graph["nodes"]}
        self.assertIn("product:Barbershop", ids)
        self.assertIn("entity:Booking", ids)

    def test_missing_file_is_tool_error_not_crash(self):
        result, payload = call_tool_json(
            "whole_check", {"path": os.path.join(EXAMPLES, "nope.whole")})
        self.assertTrue(result["isError"])
        self.assertIn("repair", payload)


class TestPatchTools(unittest.TestCase):
    def test_propose_patch_fixes_missing_field_and_recheck_improves(self):
        broken = read_example("broken.whole")
        _, before = call_tool_json("whole_check", {"source": broken})
        result, payload = call_tool_json("whole_propose_patch", {
            "source": broken,
            "node_id": "product:HalfShop",
            "field": "targets",
            "value": ["web"],
        })
        self.assertFalse(result["isError"])
        self.assertEqual(payload["action"], "inserted")
        self.assertIn("targets: [web]", payload["source"])
        self.assertLess(payload["error_count"], before["error_count"])
        # patched source still parses, and the original is untouched
        parse(payload["source"])
        self.assertNotIn("targets", broken)

    def test_propose_patch_replaces_existing_field_and_quotes_strings(self):
        source = read_example("barbershop.whole")
        _, payload = call_tool_json("whole_propose_patch", {
            "source": source,
            "node": "journey BookAndPay",
            "field": "offline",
            "value": "queue everything and reconcile later",
        })
        self.assertEqual(payload["action"], "replaced")
        self.assertIn('offline: "queue everything and reconcile later"',
                      payload["source"])
        self.assertEqual(payload["error_count"], 0)

    def test_propose_patch_creates_missing_block(self):
        source = read_example("broken.whole")
        _, before = call_tool_json("whole_check", {"source": source})
        _, payload = call_tool_json("whole_propose_patch", {
            "source": source,
            "node": "policy:Money",
            "field": "rule",
            "value": "every payment audited; idempotent charges",
        })
        self.assertEqual(payload["action"], "created_block")
        self.assertIn("policy Money {", payload["source"])
        self.assertLess(payload["error_count"], before["error_count"])

    def test_propose_patch_expands_braceless_block(self):
        patched, action, node_id = propose_patch(
            "actor Customer\n", "actor:Customer", "role", "books haircuts")
        self.assertEqual(action, "expanded_block")
        self.assertEqual(node_id, "actor:Customer")
        graph = parse(patched)
        self.assertEqual(graph["nodes"][0]["fields"]["role"], "books haircuts")

    def test_propose_patch_unknown_bare_node_is_tool_error(self):
        result, payload = call_tool_json("whole_propose_patch", {
            "source": read_example("barbershop.whole"),
            "node": "NoSuchNode",
            "field": "offline",
            "value": "queue",
        })
        self.assertTrue(result["isError"])
        self.assertIn("kind:Name", payload["error"])

    def test_apply_patch_writes_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "shop.whole")
            with open(path, "w", encoding="utf-8") as f:
                f.write(read_example("broken.whole"))
            old_root = os.environ.get("WHOLE_MCP_ROOT")
            os.environ["WHOLE_MCP_ROOT"] = tmp
            try:
                _, payload = call_tool_json("whole_apply_patch", {
                    "path": path,
                    "node": "product:HalfShop",
                    "field": "targets",
                    "value": ["web", "agent_mcp"],
                })
            finally:
                if old_root is None:
                    os.environ.pop("WHOLE_MCP_ROOT", None)
                else:
                    os.environ["WHOLE_MCP_ROOT"] = old_root
            self.assertTrue(payload["written"])
            with open(path, encoding="utf-8") as f:
                on_disk = f.read()
            self.assertIn("targets: [web, agent_mcp]", on_disk)

class TestSimulateBuildGuide(unittest.TestCase):
    def test_simulate_barbershop(self):
        result, payload = call_tool_json(
            "whole_simulate", {"source": read_example("barbershop.whole")})
        self.assertFalse(result["isError"])
        self.assertTrue(payload["ok"])
        self.assertGreater(payload["passed"], 0)
        self.assertEqual(payload["failed"], 0)

    def test_build_to_temp_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "dist")
            result, payload = call_tool_json("whole_build", {
                "path": os.path.join(EXAMPLES, "barbershop.whole"),
                "out": out,
            })
            self.assertFalse(result["isError"])
            self.assertTrue(payload["built"])
            for filename in ("index.html", "manifests.json", "graph.json"):
                self.assertTrue(os.path.isfile(os.path.join(out, filename)),
                                filename)
            with open(os.path.join(out, "manifests.json"),
                      encoding="utf-8") as f:
                manifests = json.load(f)
            self.assertIn("mcp_tools", manifests)
            self.assertIn("api", manifests)

    def test_build_refuses_broken_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "dist")
            result, payload = call_tool_json("whole_build", {
                "path": os.path.join(EXAMPLES, "broken.whole"),
                "out": out,
            })
            self.assertTrue(result["isError"])
            self.assertFalse(payload["built"])
            self.assertGreater(payload["error_count"], 0)
            self.assertFalse(os.path.exists(os.path.join(out, "index.html")))

    def test_author_guide_returns_agents_md(self):
        result, text = call_tool("whole_author_guide", {})
        self.assertFalse(result["isError"])
        self.assertIn("whole_check", text)
        self.assertIn("whole_propose_patch", text)
        self.assertIn("invariant", text)


class TestSchema(unittest.TestCase):
    def test_schema_parses_and_kind_enum_matches_parser(self):
        with open(os.path.join(ROOT, "schema", "whole-graph.schema.json"),
                  encoding="utf-8") as f:
            schema = json.load(f)
        self.assertEqual(schema["$schema"],
                         "https://json-schema.org/draft/2020-12/schema")
        kind_enum = schema["$defs"]["kind"]["enum"]
        self.assertEqual(set(kind_enum), KINDS)
        self.assertEqual(len(kind_enum), len(KINDS))
        node = schema["$defs"]["node"]
        self.assertEqual(set(node["required"]),
                         {"id", "kind", "name", "extends", "fields", "line"})
        self.assertEqual(schema["properties"]["version"]["const"], "0.1")

    def test_tools_constant_matches_expected(self):
        self.assertEqual({t["name"] for t in TOOLS}, EXPECTED_TOOLS)


if __name__ == "__main__":
    unittest.main()
