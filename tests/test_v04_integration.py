"""v0.4 integration/attack tests: security wiring across MCP, sync,
registry, runtime tokens, and the new CLI commands."""
import copy
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from whole.cli import main as cli_main
from whole.mcp_server import handle_message
from whole.parser import parse
from whole.registry import publish_local, verify_module
from whole.runtime import WholeRuntime
from whole.sync import open_node, sync_nodes

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXAMPLES = os.path.join(ROOT, "examples")
REGISTRY = os.path.join(ROOT, "registry")
KEY = b"whole-test-signing-key-0123456789"


def barbershop():
    with open(os.path.join(EXAMPLES, "barbershop.whole"),
              encoding="utf-8") as f:
        return parse(f.read())


def call_tool(name, arguments):
    response = handle_message({
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": name, "arguments": arguments}})
    result = response["result"]
    return result, json.loads(result["content"][0]["text"])


class McpSandboxTest(unittest.TestCase):
    def test_apply_patch_inside_root_and_escape_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            inside = os.path.join(tmp, "shop.whole")
            with open(os.path.join(EXAMPLES, "broken.whole"),
                      encoding="utf-8") as f:
                source = f.read()
            with open(inside, "w", encoding="utf-8") as f:
                f.write(source)
            with mock.patch.dict(os.environ, {"WHOLE_MCP_ROOT": tmp}):
                result, payload = call_tool("whole_apply_patch", {
                    "path": "shop.whole", "node": "product:HalfShop",
                    "field": "targets", "value": ["web", "agent_mcp"]})
                self.assertFalse(result["isError"], payload)
                self.assertTrue(payload["written"])
                # Absolute escape and .. escape both refused, unchanged.
                outside = os.path.join(EXAMPLES, "broken.whole")
                with open(outside, encoding="utf-8") as f:
                    before = f.read()
                for bad in (outside, "../outside.whole",
                            "/etc/whole-escape.whole"):
                    result, payload = call_tool("whole_apply_patch", {
                        "path": bad, "node": "product:HalfShop",
                        "field": "targets", "value": ["web"]})
                    self.assertTrue(result["isError"], (bad, payload))
                    self.assertIn("sandbox", payload["error"])
                with open(outside, encoding="utf-8") as f:
                    self.assertEqual(f.read(), before)


class SignedSyncTest(unittest.TestCase):
    def test_signed_sync_converges_forged_and_unsigned_rejected(self):
        graph = barbershop()
        a = open_node(graph, ":memory:", node_id="node-a",
                      signing_key=KEY)
        b = open_node(graph, ":memory:", node_id="node-b",
                      signing_key=KEY)
        try:
            a.execute("BookHaircut", actor="Customer",
                      inputs={"barber": "Ada", "service": "Cut",
                              "slot": "10:00-11:00"})
            report = sync_nodes(a, b)
            self.assertTrue(report["converged"], report)

            envelope = a.export_events()
            self.assertTrue(all("signature" in e
                                for e in envelope["events"]))
            # Forged: tamper after signing.
            forged = copy.deepcopy(envelope)
            forged["events"][0]["actor"] = "Mallory"
            c = open_node(graph, ":memory:", node_id="node-c",
                          signing_key=KEY)
            try:
                result = c.import_events(forged)
                self.assertEqual(result["applied"], 0)
                self.assertTrue(any("signature" in r["reason"]
                                    for r in result["rejected"]))
                # Unsigned envelope rejected too.
                unsigned = copy.deepcopy(envelope)
                for event in unsigned["events"]:
                    event.pop("signature", None)
                result = c.import_events(unsigned)
                self.assertEqual(result["applied"], 0)
                self.assertTrue(result["rejected"])
            finally:
                c.close()
        finally:
            a.close(); b.close()


class SignedRegistryTest(unittest.TestCase):
    def test_signed_publish_verify_and_tamper_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "src-booking")
            shutil.copytree(os.path.join(REGISTRY, "booking"), src)
            reg = os.path.join(tmp, "registry")
            # payments is a dependency-free sibling the gate may need;
            # copy the whole shipped registry as the publish target base.
            shutil.copytree(REGISTRY, reg)
            manifest = publish_local(src, reg, overwrite=True,
                                     signing_key=KEY)
            self.assertIn("signature", manifest)
            ok = verify_module("booking", registry_dir=reg,
                               signing_key=KEY)
            self.assertTrue(ok["ok"], ok["diagnostics"])
            wrong = verify_module("booking", registry_dir=reg,
                                  signing_key=b"wrong-key")
            self.assertFalse(wrong["ok"])
            # Tamper with the signed manifest: signature must catch it
            # even though the field edited is cosmetic.
            path = os.path.join(reg, "booking", "manifest.json")
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            data["description"] = "tampered description"
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, sort_keys=True)
            tampered = verify_module("booking", registry_dir=reg,
                                     signing_key=KEY)
            self.assertFalse(tampered["ok"])
            self.assertTrue(any("signature" in d["message"]
                                for d in tampered["diagnostics"]))


class RuntimeTokenTest(unittest.TestCase):
    def test_expiry_and_revocation(self):
        graph = barbershop()
        runtime = WholeRuntime(graph, require_auth=True)
        try:
            token = runtime.issue_token("Customer", ttl_seconds=3600)
            ok = runtime.execute(
                "BookHaircut", actor="Customer", token=token,
                inputs={"barber": "Ada", "service": "Cut",
                        "slot": "10:00-11:00"})
            self.assertTrue(ok["ok"], ok)
            self.assertTrue(runtime.revoke_token(token))
            denied = runtime.execute(
                "BookHaircut", actor="Customer", token=token,
                inputs={"barber": "Ada", "service": "Cut",
                        "slot": "11:00-12:00"})
            self.assertFalse(denied["ok"])
            expired = runtime.issue_token("Customer", ttl_seconds=-1) \
                if False else None
            # ttl<=0 is refused at issue; expiry path is covered by
            # TokenStore tests and by direct expires_at manipulation:
            token2 = runtime.issue_token("Customer", ttl_seconds=3600)
            runtime._db.execute(
                "UPDATE tokens SET expires_at = 0 WHERE actor = ?",
                ("Customer",))
            runtime._db.commit()
            denied2 = runtime.execute(
                "BookHaircut", actor="Customer", token=token2,
                inputs={"barber": "Ada", "service": "Cut",
                        "slot": "12:00-13:00"})
            self.assertFalse(denied2["ok"])
            self.assertIsNone(expired)
        finally:
            runtime.close()


class CliV04Test(unittest.TestCase):
    def test_docs_and_repair_trial_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = os.getcwd()
            os.chdir(ROOT)
            try:
                out = os.path.join(tmp, "docs-site")
                self.assertEqual(cli_main(["docs", "--out", out]), 0)
                self.assertTrue(os.path.isfile(
                    os.path.join(out, "index.html")))
                trial = os.path.join(tmp, "trial")
                self.assertEqual(
                    cli_main(["repair-trial", "--out", trial]), 0)
                with open(os.path.join(trial, "REPAIR-TRIAL.md"),
                          encoding="utf-8") as f:
                    text = f.read()
                self.assertIn("NOT small-vs-frontier", text)
            finally:
                os.chdir(cwd)


if __name__ == "__main__":
    unittest.main()
