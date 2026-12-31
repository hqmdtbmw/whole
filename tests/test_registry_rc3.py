"""rc3 registry/hosted readiness: threat-model mitigations in code.

Covers signed publish->install end to end (whole.hosted
.signed_registry_demo), typosquat/name validation, rollback floors
and pins, SBOM reporting, and hosted publish/fetch rate + payload +
module-count limits with structured 429/413 errors. Localhost only.
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole.hosted import (HostedError, make_hosted_server,
                          registry_install_http, registry_list_http,
                          registry_publish_http, signed_registry_demo)
from whole.parser import parse
from whole.registry import (RegistryError, check_rollback, install,
                            publish_local, sbom_report,
                            typosquat_warnings, validate_module_name)

ROOT = os.path.join(os.path.dirname(__file__), "..")
REGISTRY = os.path.join(ROOT, "registry")
TOKEN = "rc3-test-token"

with open(os.path.join(ROOT, "examples", "barbershop.whole"),
          encoding="utf-8") as f:
    GRAPH = parse(f.read())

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


def write_module(base, name, version="1.0.0", extra_files=None):
    path = os.path.join(base, name)
    os.makedirs(path, exist_ok=True)
    manifest = {
        "schema": "whole-capability/1", "name": name, "version": version,
        "description": f"rc3 test module {name}", "author": "Tests",
        "license": "MIT", "dependencies": [],
        "contracts": {"provides": {"entities": ["Note"],
                                   "operations": ["WriteNote"]},
                      "requires": {"actors": ["Customer"]}},
    }
    with open(os.path.join(path, "manifest.json"), "w") as f:
        json.dump(manifest, f)
    with open(os.path.join(path, "fragment.whole"), "w") as f:
        f.write(NOTE_FRAGMENT)
    for rel, text in (extra_files or {}).items():
        with open(os.path.join(path, rel), "w") as f:
            f.write(text)
    return path


def raw_post(url, payload, token=TOKEN):
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {token}",
                 "Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.headers, json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers, json.loads(exc.read())


class TestNameValidation(unittest.TestCase):
    def test_valid_and_invalid_shapes(self):
        self.assertTrue(validate_module_name("booking")["ok"])
        self.assertTrue(validate_module_name("note-tags2")["ok"])
        for bad in ("Booking", "a", "x" * 65, "booking-", "book--ing",
                    "-booking", "book_ing", "", None, 42):
            result = validate_module_name(bad)
            self.assertFalse(result["ok"], bad)
            self.assertTrue(result["errors"], bad)

    def test_reserved_names_refused(self):
        for name in ("whole", "registry", "official", "admin", "core"):
            result = validate_module_name(name)
            self.assertFalse(result["ok"], name)
            self.assertIn("reserved", " ".join(result["errors"]))

    def test_typosquat_similarity_warnings(self):
        existing = ["booking", "payments", "fees"]
        for squat in ("bookingg", "bokoking", "b0oking", "paymets",
                      "payments-secure", "fee"):
            warnings = typosquat_warnings(squat, existing)
            self.assertTrue(warnings, squat)
            self.assertEqual(warnings[0]["name"], squat)
        # Exact name = new version, not a squat; unrelated = clean.
        self.assertEqual(typosquat_warnings("booking", existing), [])
        self.assertEqual(typosquat_warnings("zebra-notes", existing), [])
        checked = validate_module_name("bookingg", existing)
        self.assertTrue(checked["ok"])  # warning, not a shape error
        self.assertEqual(checked["warnings"][0]["similar_to"], "booking")


class TestRollbackAndSbom(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="whole-rc3-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_check_rollback_floor_pin_and_noop(self):
        check_rollback("notes", "1.0.0")  # no floor known: honest no-op
        check_rollback("notes", "1.1.0", floor_version="1.1.0")
        with self.assertRaises(RegistryError) as cm:
            check_rollback("notes", "1.0.0", floor_version="1.1.0")
        self.assertEqual(cm.exception.diagnostic["code"], "R009")
        with self.assertRaises(RegistryError) as cm:
            check_rollback("notes", "1.1.0",
                           pinned_content_hash="a" * 64,
                           candidate_content_hash="b" * 64)
        self.assertEqual(cm.exception.diagnostic["code"], "R009")

    def test_local_install_respects_floor(self):
        src = write_module(os.path.join(self.tmp, "src"), "notes")
        reg = os.path.join(self.tmp, "registry")
        publish_local(src, reg)
        with self.assertRaises(RegistryError) as cm:
            install("notes", reg, os.path.join(self.tmp, "dest"),
                    min_version="2.0.0")
        self.assertEqual(cm.exception.diagnostic["code"], "R009")

    def test_sbom_report_unsigned_shipped_module(self):
        report = sbom_report("booking", registry_dir=REGISTRY)
        self.assertTrue(report["verified"], report)
        self.assertTrue(report["files_ok"])
        self.assertTrue(report["provenance"]["ok"])
        self.assertFalse(report["signature"]["present"])
        # No key supplied: verification state is unknown, not claimed.
        self.assertIsNone(report["signature"]["verified"])
        self.assertEqual(report["evidence"]["checker"]["errors"], 0)

    def test_sbom_report_signed_module_wrong_key(self):
        src = write_module(os.path.join(self.tmp, "src"), "notes")
        reg = os.path.join(self.tmp, "registry")
        publish_local(src, reg, signing_key=b"rc3-key")
        good = sbom_report("notes", registry_dir=reg,
                           signing_key=b"rc3-key")
        self.assertTrue(good["verified"] and good["signature"]["verified"])
        bad = sbom_report("notes", registry_dir=reg,
                          signing_key=b"other-key")
        self.assertFalse(bad["verified"])
        self.assertTrue(bad["signature"]["present"])
        self.assertFalse(bad["signature"]["verified"])


class TestSignedDemo(unittest.TestCase):
    def test_signed_registry_demo_end_to_end(self):
        with tempfile.TemporaryDirectory() as work:
            report = signed_registry_demo(work_dir=work)
        self.assertTrue(report["ok"], report["steps"])
        self.assertTrue(all(s["ok"] for s in report["steps"]))
        sbom = report["sbom"]
        self.assertTrue(sbom["verified"] and sbom["files_ok"])
        self.assertTrue(sbom["provenance"]["ok"])
        self.assertTrue(sbom["signature"]["present"])
        self.assertTrue(sbom["signature"]["verified"])
        self.assertEqual(sbom["evidence"]["checker"]["errors"], 0)
        sim = sbom["evidence"]["simulator"]
        self.assertEqual(sim["passed"], sim["total"])
        self.assertGreater(sim["total"], 0)
        self.assertEqual(report["rejections"]["rollback"]["code"],
                         "rollback_rejected")
        self.assertEqual(report["rejections"]["rollback"]["status"], 409)
        for label in ("wrong_key", "tampered"):
            self.assertEqual(report["rejections"][label]["code"],
                             "verification_failed", label)
            self.assertEqual(report["rejections"][label]["status"], 502)


class HostedPublishBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="whole-rc3-hosted-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.src = os.path.join(self.tmp, "src")
        self.reg = os.path.join(self.tmp, "registry")
        os.makedirs(self.src)
        os.makedirs(self.reg)
        self.servers = []
        self.addCleanup(self._stop_servers)

    def _stop_servers(self):
        for server in self.servers:
            server.stop()

    def serve(self, **kwargs):
        kwargs.setdefault("auth_token", TOKEN)
        kwargs.setdefault("registry_dir", self.reg)
        server = make_hosted_server(GRAPH, **kwargs).start()
        self.servers.append(server)
        return server


class TestHostedPublish(HostedPublishBase):
    def test_publish_install_and_no_overwrite(self):
        server = self.serve()
        src = write_module(self.src, "notes")
        published = registry_publish_http(server.url, src,
                                          auth_token=TOKEN)
        self.assertTrue(published["ok"])
        self.assertFalse(published["signed"])  # no server signing key
        self.assertTrue(any("unsigned" in w["reason"]
                            for w in published["warnings"]))
        dest = os.path.join(self.tmp, "consumer")
        installed = registry_install_http(server.url, "notes", dest,
                                          auth_token=TOKEN,
                                          version="1.0.0",
                                          min_version="1.0.0")
        self.assertTrue(os.path.isfile(
            os.path.join(installed, "fragment.whole")))
        # Same name+version again: refused, never a silent replace.
        with self.assertRaises(HostedError) as cm:
            registry_publish_http(server.url, src, auth_token=TOKEN)
        self.assertEqual(cm.exception.status, 409)
        self.assertEqual(cm.exception.code, "publish_refused")

    def test_publish_requires_auth_and_configured_token(self):
        server = self.serve()
        src = write_module(self.src, "notes")
        with self.assertRaises(HostedError) as cm:
            registry_publish_http(server.url, src, auth_token="wrong")
        self.assertEqual(cm.exception.status, 401)
        open_server = self.serve(auth_token=None,
                                 registry_dir=os.path.join(
                                     self.tmp, "open-registry"))
        with self.assertRaises(HostedError) as cm:
            registry_publish_http(open_server.url, src)
        self.assertEqual(cm.exception.status, 403)
        self.assertEqual(cm.exception.code, "publish_disabled")

    def test_invalid_and_reserved_names_structured_400(self):
        server = self.serve()
        for name in ("Bad_Name", "official", "x"):
            status, _headers, body = raw_post(
                server.url + "/registry/modules",
                {"manifest": {"name": name, "version": "1.0.0"},
                 "files": {"fragment.whole": "eA=="}})
            self.assertEqual(status, 400, name)
            self.assertEqual(body["code"], "invalid_name", name)
            self.assertFalse(body["ok"])

    def test_typosquat_warning_requires_acknowledgement(self):
        server = self.serve()
        registry_publish_http(server.url,
                              write_module(self.src, "booking"),
                              auth_token=TOKEN)
        squat = write_module(os.path.join(self.tmp, "src2"), "bokoking")
        with self.assertRaises(HostedError) as cm:
            registry_publish_http(server.url, squat, auth_token=TOKEN)
        self.assertEqual(cm.exception.status, 409)
        self.assertEqual(cm.exception.code, "typosquat_warning")
        self.assertEqual(
            cm.exception.details["warnings"][0]["similar_to"], "booking")
        published = registry_publish_http(
            server.url, squat, auth_token=TOKEN,
            acknowledge_similar=True)
        self.assertTrue(published["ok"])
        self.assertTrue(published["warnings"])

    def test_pinned_hash_mismatch_rejected_before_install(self):
        server = self.serve()
        registry_publish_http(server.url,
                              write_module(self.src, "notes"),
                              auth_token=TOKEN)
        dest = os.path.join(self.tmp, "consumer")
        with self.assertRaises(HostedError) as cm:
            registry_install_http(server.url, "notes", dest,
                                  auth_token=TOKEN,
                                  pinned_content_hash="0" * 64)
        self.assertEqual(cm.exception.status, 409)
        self.assertEqual(cm.exception.code, "rollback_rejected")
        self.assertFalse(os.path.exists(os.path.join(dest, "notes")))


class TestHostedLimits(HostedPublishBase):
    def test_publish_rate_limit_structured_429(self):
        server = self.serve(rate_limit=None, publish_rate_limit=2)
        for name in ("alpha-notes", "zebra-notes"):
            registry_publish_http(
                server.url,
                write_module(os.path.join(self.tmp, name), name),
                auth_token=TOKEN)
        with self.assertRaises(HostedError) as cm:
            registry_publish_http(
                server.url,
                write_module(os.path.join(self.tmp, "third"),
                             "third-notes"),
                auth_token=TOKEN)
        self.assertEqual(cm.exception.status, 429)
        self.assertEqual(cm.exception.code, "rate_limited")
        self.assertEqual(cm.exception.details["limit_kind"], "publish")
        self.assertIn("retry_after_seconds", cm.exception.details)

    def test_fetch_rate_limit_separate_from_publish(self):
        server = self.serve(rate_limit=None, fetch_rate_limit=2)
        registry_publish_http(server.url,
                              write_module(self.src, "notes"),
                              auth_token=TOKEN)
        self.assertEqual(len(registry_list_http(server.url,
                                                auth_token=TOKEN)), 1)
        self.assertEqual(len(registry_list_http(server.url,
                                                auth_token=TOKEN)), 1)
        with self.assertRaises(HostedError) as cm:
            registry_list_http(server.url, auth_token=TOKEN)
        self.assertEqual(cm.exception.status, 429)
        self.assertEqual(cm.exception.code, "rate_limited")
        self.assertEqual(cm.exception.details["limit_kind"], "fetch")
        # Publish window is separate: still allowed.
        published = registry_publish_http(
            server.url,
            write_module(os.path.join(self.tmp, "src2"), "zebra-notes"),
            auth_token=TOKEN)
        self.assertTrue(published["ok"])

    def test_payload_and_module_size_caps_413(self):
        small_payload = self.serve(registry_max_payload_bytes=512)
        with self.assertRaises(HostedError) as cm:
            registry_publish_http(small_payload.url,
                                  write_module(self.src, "notes"),
                                  auth_token=TOKEN)
        self.assertEqual(cm.exception.status, 413)
        self.assertEqual(cm.exception.code, "payload_too_large")

        small_module = self.serve(
            registry_dir=os.path.join(self.tmp, "reg2"),
            registry_max_module_bytes=10)
        with self.assertRaises(HostedError) as cm:
            registry_publish_http(
                small_module.url,
                write_module(os.path.join(self.tmp, "src2"), "notes"),
                auth_token=TOKEN)
        self.assertEqual(cm.exception.status, 413)
        self.assertEqual(cm.exception.code, "payload_too_large")

    def test_file_count_and_module_count_caps_413(self):
        few_files = self.serve(registry_max_files=1)
        src = write_module(self.src, "notes",
                           extra_files={"README.md": "hello\n"})
        with self.assertRaises(HostedError) as cm:
            registry_publish_http(few_files.url, src, auth_token=TOKEN)
        self.assertEqual(cm.exception.status, 413)
        self.assertEqual(cm.exception.code, "payload_too_large")

        one_module = self.serve(
            registry_dir=os.path.join(self.tmp, "reg2"),
            registry_max_modules=1)
        registry_publish_http(
            one_module.url,
            write_module(os.path.join(self.tmp, "src2"), "alpha-notes"),
            auth_token=TOKEN)
        with self.assertRaises(HostedError) as cm:
            registry_publish_http(
                one_module.url,
                write_module(os.path.join(self.tmp, "src3"),
                             "zebra-notes"),
                auth_token=TOKEN)
        self.assertEqual(cm.exception.status, 413)
        self.assertEqual(cm.exception.code, "module_limit_exceeded")
        # A new version of the existing module is not a new module.
        published = registry_publish_http(
            one_module.url,
            write_module(os.path.join(self.tmp, "src4"), "alpha-notes",
                         version="1.1.0"),
            auth_token=TOKEN)
        self.assertTrue(published["ok"])


if __name__ == "__main__":
    unittest.main()
