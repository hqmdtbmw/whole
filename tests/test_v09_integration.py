"""v0.9 coordinator integration: checker survivors, encrypted
storage wiring in generated apps, external-asset CLI/runtime,
WebAuthn credential registration, registry fragment kinds."""
import json
import os
import sys
import tempfile
import unittest
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole.checker import check
from whole.cli import main as cli_main
from whole.generator import web_app
from whole.identity import IdentityStore
from whole.parser import parse
from whole.quality import mutation_spot_checks
from whole.registry import _PLURAL
from whole.runtime import make_server

ROOT = os.path.join(os.path.dirname(__file__), "..")


def codes(source):
    return {d["code"] for d in check(parse(source))}


class CheckerSurvivorsTest(unittest.TestCase):
    def test_all_mutations_killed(self):
        result = mutation_spot_checks()
        self.assertEqual(result["survived"], 0, result)
        self.assertEqual(result["killed"], result["total"])

    def test_handles_exhaustive_ok(self):
        src = open(os.path.join(ROOT, "examples", "lvnchess.whole"),
                   encoding="utf-8").read()
        self.assertNotIn("W032", codes(src))


class EncryptedStorageWiringTest(unittest.TestCase):
    def test_declared_encrypt_storage_wires_envelope(self):
        src = open(os.path.join(ROOT, "examples", "clinic.whole"),
                   encoding="utf-8").read()
        src = src.replace("skin:", "encrypt_storage: true\n  skin:", 1)
        page = web_app(parse(src))
        self.assertIn("WholeStorage", page)
        self.assertIn("whole:storage-unlocked", page)
        self.assertIn("data-whole-locked", page)
        self.assertNotIn("localStorage.getItem(keyFor(part))", page)

    def test_undeclared_keeps_plaintext_storage(self):
        src = open(os.path.join(ROOT, "examples", "clinic.whole"),
                   encoding="utf-8").read()
        page = web_app(parse(src))
        self.assertIn("localStorage.getItem(keyFor(part))", page)


class ExternalAssetCliRuntimeTest(unittest.TestCase):
    def test_cli_build_external_default_and_single_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "dist")
            self.assertEqual(cli_main(
                ["build", os.path.join(ROOT, "examples",
                                       "barbershop.whole"),
                 "--out", out]), 0)
            for name in ("index.html", "app.css", "app.js",
                         "asset-manifest.json"):
                self.assertTrue(os.path.isfile(os.path.join(out, name)),
                                name)
            index = open(os.path.join(out, "index.html"),
                         encoding="utf-8").read()
            self.assertNotIn("unsafe-inline", index)
            self.assertIn("integrity=", index)
            out2 = os.path.join(tmp, "single")
            self.assertEqual(cli_main(
                ["build", os.path.join(ROOT, "examples",
                                       "barbershop.whole"),
                 "--out", out2, "--single-file"]), 0)
            self.assertFalse(os.path.exists(os.path.join(out2,
                                                         "app.js")))

    def test_runtime_serves_assets_with_strict_csp(self):
        graph = parse(open(os.path.join(
            ROOT, "examples", "barbershop.whole"),
            encoding="utf-8").read())
        server = make_server(graph, host="127.0.0.1", port=0)
        import threading
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/") as resp:
                csp = resp.headers.get("Content-Security-Policy", "")
                body = resp.read().decode()
            self.assertNotIn("unsafe-inline", csp)
            self.assertIn("app.js", body)
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/app.js") as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn("javascript",
                              resp.headers.get("Content-Type", ""))
        finally:
            server.shutdown()
            server.server_close()
            server.runtime.close()


class WebAuthnCredentialTest(unittest.TestCase):
    def test_es256_credential_registers_with_sign_count(self):
        store = IdentityStore()
        store.create_person("Ada", person_id="ada")
        cred = store.register_credential({
            "credential_id": "cred-es256", "person_id": "ada",
            "rp_id": "whole.local", "algorithm": "ES256",
            "public_key": "ab" * 40, "sign_count": 7,
            "cose_alg": -7, "attestation_fmt": "none"})
        self.assertEqual(cred["algorithm"], "ES256")
        self.assertEqual(cred["sign_count"], 7)
        self.assertEqual(cred["cose_alg"], -7)


class RegistryKindsTest(unittest.TestCase):
    def test_fragment_kinds_cover_v08_constructs(self):
        for kind in ("view", "algorithm", "notification",
                     "subscription", "clock"):
            self.assertIn(kind, _PLURAL)


if __name__ == "__main__":
    unittest.main()
