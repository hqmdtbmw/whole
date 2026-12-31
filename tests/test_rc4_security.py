"""rc4 Lane 4: SBOM attestation chain (whole.attestation).

Covers in-toto/SLSA-shaped statement building, Ed25519 (via
whole.node_identity) and HMAC (via whole.security) signing,
bundle -> SBOM -> attestation -> signature chain verification,
tamper / wrong-key / missing-subject rejection, the signed-release
demo on a temp-built mini bundle, a read-only check against the
rc3 bundle in release/ when present, and the three local
threat-model gap closures: expiry/replay nonce, count/size caps,
and canonical-JSON digest stability. Local only, stdlib only.
"""
import copy
import gzip
import hashlib
import io
import json
import os
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole.attestation import (
    MAX_ATTESTATION_BYTES, MAX_MATERIALS, MAX_SUBJECTS,
    AttestationError, attest_bundle, build_attestation,
    canonical_json_bytes, compare_release_versions, dumps_envelope,
    load_envelope, main, parse_attestation_json,
    read_bundle_members, sign_attestation, signed_release_demo,
    statement_digest, verify_attestation, verify_chain)
from whole.node_identity import NodeIdentity, canonical_bytes
from whole.release import build_release

ROOT = os.path.join(os.path.dirname(__file__), "..")
ISSUED = 1_700_000_000
NOW = ISSUED + 10
HMAC_KEY = b"rc4-test-hmac-key-0123456789abcdef"
WRONG_HMAC_KEY = b"rc4-wrong-hmac-key-0123456789abcde"


def codes(report):
    return [e["code"] for e in report["errors"]]


def write_tar(path, prefix, members):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as raw:
        with gzip.GzipFile(filename="", mode="wb", mtime=0,
                           fileobj=raw) as gz:
            with tarfile.open(fileobj=gz, mode="w",
                              format=tarfile.USTAR_FORMAT) as tar:
                for rel in sorted(members):
                    data = members[rel]
                    info = tarfile.TarInfo(f"{prefix}/{rel}")
                    info.size = len(data)
                    info.mtime = 0
                    info.mode = 0o644
                    tar.addfile(info, io.BytesIO(data))
    return path


class MiniBundleCase(unittest.TestCase):
    """One temp-built mini release bundle shared by the class."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="whole-rc4-")
        base = cls.tmp.name
        root = os.path.join(base, "tree")
        os.makedirs(os.path.join(root, "whole"))
        os.makedirs(os.path.join(root, "examples"))
        with open(os.path.join(root, "whole", "__init__.py"),
                  "w", encoding="utf-8") as f:
            f.write('__version__ = "1.2.3-rc1"\n')
        with open(os.path.join(root, "examples", "demo.whole"),
                  "w", encoding="utf-8") as f:
            f.write('product Demo {\n  outcome: "attest me"\n'
                    "  targets: [web]\n}\n")
        with open(os.path.join(root, "README.md"), "w",
                  encoding="utf-8") as f:
            f.write("# mini\n")
        built = build_release("1.2.3-rc1", os.path.join(base, "rel"),
                              root=root)
        cls.bundle = built["tarball"]
        cls.identity = NodeIdentity.from_seed(
            "rc4-builder", bytes(range(32)))
        cls.other_identity = NodeIdentity.from_seed(
            "rc4-other", bytes(range(32, 64)))
        cls.statement = build_attestation(
            cls.bundle, builder_id="whole-node:rc4-builder",
            issued_at=ISSUED, ttl_seconds=3600,
            nonce="rc4-test-nonce-0001")
        cls.envelope = sign_attestation(cls.statement,
                                        identity=cls.identity)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def verify(self, envelope=None, bundle=None, **kwargs):
        kwargs.setdefault("public_key", self.identity.public_key)
        kwargs.setdefault("now", NOW)
        return verify_chain(bundle or self.bundle,
                            envelope if envelope is not None
                            else self.envelope, **kwargs)


class StatementShapeTests(MiniBundleCase):
    def test_in_toto_slsa_shape_subjects_builder_materials(self):
        st = self.statement
        self.assertEqual(st["_type"],
                         "https://in-toto.io/Statement/v1")
        self.assertEqual(st["predicateType"],
                         "https://slsa.dev/provenance/v1")
        names = [s["name"] for s in st["subject"]]
        self.assertEqual(names, sorted(names))
        self.assertIn("whole-1.2.3-rc1.tar.gz", names)
        self.assertIn("whole-1.2.3-rc1/examples/demo.whole", names)
        self.assertIn("whole-1.2.3-rc1/SBOM.spdx.json", names)
        for subject in st["subject"]:
            self.assertRegex(subject["digest"]["sha256"],
                             r"^[0-9a-f]{64}$")
        predicate = st["predicate"]
        self.assertEqual(
            predicate["runDetails"]["builder"]["id"],
            "whole-node:rc4-builder")
        materials = predicate["buildDefinition"][
            "resolvedDependencies"]
        uris = [m["uri"] for m in materials]
        self.assertIn("file:examples/demo.whole", uris)  # graph hash
        self.assertIn("file:SBOM.spdx.json", uris)
        self.assertEqual(predicate["buildDefinition"]
                         ["externalParameters"]["dependencies"], [])
        ext = predicate["whole"]
        self.assertEqual(ext["issued_at"], ISSUED)
        self.assertEqual(ext["expires_at"], ISSUED + 3600)
        self.assertEqual(ext["nonce"], "rc4-test-nonce-0001")
        self.assertEqual(
            predicate["runDetails"]["metadata"]["invocationId"],
            ext["nonce"])

    def test_extra_materials_are_signed_claims(self):
        digest = hashlib.sha256(b"input").hexdigest()
        st = build_attestation(
            self.bundle, issued_at=ISSUED, nonce="rc4-test-nonce-0002",
            extra_materials=[{"uri": "https://example.invalid/in",
                              "digest": {"sha256": digest}}])
        uris = [m["uri"] for m in st["predicate"]["buildDefinition"]
                ["resolvedDependencies"]]
        self.assertIn("https://example.invalid/in", uris)
        with self.assertRaises(AttestationError):
            build_attestation(
                self.bundle, issued_at=ISSUED,
                extra_materials=[{"uri": "x",
                                  "digest": {"sha256": "nope"}}])


class CanonicalJsonTests(unittest.TestCase):
    def test_key_order_and_unicode_are_stable(self):
        a = {"b": [1, {"d": "caf\u00e9", "c": None}], "a": True}
        b = {"a": True, "b": [1, {"c": None, "d": "caf\u00e9"}]}
        self.assertEqual(canonical_json_bytes(a),
                         canonical_json_bytes(b))
        # Byte-equal to the reused node_identity canonicalisation,
        # so HMAC/Ed25519 sign exactly these bytes.
        self.assertEqual(canonical_json_bytes(a), canonical_bytes(a))
        self.assertEqual(
            statement_digest(a),
            hashlib.sha256(canonical_json_bytes(a)).hexdigest())

    def test_ambiguous_values_refused_a017(self):
        for bad in ({"x": 1.5}, {"x": float("nan")}, {1: "x"},
                    {"x": (1, 2)}, {"x": b"bytes"}, {"x": "\ud800"}):
            with self.assertRaises(AttestationError) as ctx:
                canonical_json_bytes(bad)
            self.assertEqual(ctx.exception.code, "A017")
            self.assertTrue(ctx.exception.diagnostic["repair"])

    def test_parse_rejects_duplicates_floats_and_oversize(self):
        for text, code in (('{"a": 1, "a": 2}', "A017"),
                           ('{"a": 1.5}', "A017"),
                           ('{"a": NaN}', "A017"),
                           ('{"a": ', "A001")):
            with self.assertRaises(AttestationError) as ctx:
                parse_attestation_json(text)
            self.assertEqual(ctx.exception.code, code, text)
        with self.assertRaises(AttestationError) as ctx:
            parse_attestation_json(b"x" * (MAX_ATTESTATION_BYTES + 1))
        self.assertEqual(ctx.exception.code, "A015")
        deep = current = {}
        for _ in range(80):
            current["x"] = {}
            current = current["x"]
        with self.assertRaises(AttestationError) as ctx:
            parse_attestation_json(json.dumps(deep))
        self.assertEqual(ctx.exception.code, "A017")


class SignatureTests(MiniBundleCase):
    def test_ed25519_verify_ok_by_pin_and_by_builder_map(self):
        report = verify_attestation(
            self.envelope, public_key=self.identity.public_key,
            now=NOW, require_expiry=True)
        self.assertTrue(report["ok"], report["errors"])
        self.assertEqual(report["scheme"], "ed25519")
        self.assertEqual(report["keyid"], self.identity.fingerprint)
        by_map = verify_attestation(
            self.envelope, now=NOW,
            trusted_public_keys={
                "whole-node:rc4-builder":
                    self.identity.public_key.hex()})
        self.assertTrue(by_map["ok"], by_map["errors"])

    def test_wrong_key_and_untrusted_builder_refused(self):
        wrong = verify_attestation(
            self.envelope,
            public_key=self.other_identity.public_key, now=NOW)
        self.assertFalse(wrong["ok"])
        self.assertIn("A004", codes(wrong))
        untrusted = verify_attestation(self.envelope, now=NOW)
        self.assertIn("A018", codes(untrusted))
        wrong_builder = verify_attestation(
            self.envelope, now=NOW,
            trusted_public_keys={"someone-else":
                                 self.identity.public_key})
        self.assertIn("A018", codes(wrong_builder))

    def test_tampered_statement_and_embedded_key_refused(self):
        tampered = copy.deepcopy(self.envelope)
        tampered["statement"]["subject"][0]["digest"]["sha256"] = \
            "0" * 64
        report = verify_attestation(
            tampered, public_key=self.identity.public_key, now=NOW)
        self.assertIn("A003", codes(report))
        swapped = copy.deepcopy(self.envelope)
        from whole.webauthn import b64url_encode
        swapped["signatures"][0]["public_key_b64url"] = \
            b64url_encode(self.other_identity.public_key)
        report = verify_attestation(
            swapped, public_key=self.identity.public_key, now=NOW)
        self.assertIn("A004", codes(report))
        unsigned = copy.deepcopy(self.envelope)
        unsigned["signatures"] = []
        report = verify_attestation(
            unsigned, public_key=self.identity.public_key, now=NOW)
        self.assertIn("A002", codes(report))

    def test_hmac_roundtrip_wrong_key_and_key_config(self):
        envelope = sign_attestation(self.statement, hmac_key=HMAC_KEY,
                                    key_id="ci-shared")
        self.assertEqual(envelope["signatures"][0]["scheme"],
                         "hmac-sha256")
        ok = verify_attestation(envelope, hmac_key=HMAC_KEY, now=NOW)
        self.assertTrue(ok["ok"], ok["errors"])
        wrong = verify_attestation(envelope,
                                   hmac_key=WRONG_HMAC_KEY, now=NOW)
        self.assertIn("A003", codes(wrong))
        no_key = verify_attestation(envelope, now=NOW)
        self.assertIn("A018", codes(no_key))
        with self.assertRaises(AttestationError) as ctx:
            sign_attestation(self.statement, identity=self.identity,
                             hmac_key=HMAC_KEY)
        self.assertEqual(ctx.exception.code, "A018")
        with self.assertRaises(AttestationError):
            sign_attestation(self.statement, hmac_key=b"short")
        with self.assertRaises(AttestationError):
            sign_attestation(self.statement)


class ExpiryReplayTests(MiniBundleCase):
    def test_expired_and_future_refused(self):
        expired = verify_attestation(
            self.envelope, public_key=self.identity.public_key,
            now=ISSUED + 3600 + 301)
        self.assertIn("A005", codes(expired))
        future = verify_attestation(
            self.envelope, public_key=self.identity.public_key,
            now=ISSUED - 301)
        self.assertIn("A006", codes(future))
        within_skew = verify_attestation(
            self.envelope, public_key=self.identity.public_key,
            now=ISSUED + 3600 + 60)
        self.assertTrue(within_skew["ok"], within_skew["errors"])

    def test_no_expiry_warns_and_require_expiry_refuses(self):
        statement = build_attestation(
            self.bundle, issued_at=ISSUED,
            nonce="rc4-test-nonce-0003")
        envelope = sign_attestation(statement,
                                    identity=self.identity)
        report = verify_attestation(
            envelope, public_key=self.identity.public_key, now=NOW)
        self.assertTrue(report["ok"], report["errors"])
        self.assertTrue(any("no expiry" in w
                            for w in report["warnings"]))
        strict = verify_attestation(
            envelope, public_key=self.identity.public_key, now=NOW,
            require_expiry=True)
        self.assertIn("A005", codes(strict))

    def test_replay_and_expected_nonce(self):
        replay = verify_attestation(
            self.envelope, public_key=self.identity.public_key,
            now=NOW, seen_nonces={"rc4-test-nonce-0001"})
        self.assertIn("A007", codes(replay))
        mismatch = verify_attestation(
            self.envelope, public_key=self.identity.public_key,
            now=NOW, expected_nonce="some-other-nonce-000")
        self.assertIn("A008", codes(mismatch))
        match = verify_attestation(
            self.envelope, public_key=self.identity.public_key,
            now=NOW, expected_nonce="rc4-test-nonce-0001",
            seen_nonces=set())
        self.assertTrue(match["ok"], match["errors"])


class CapTests(MiniBundleCase):
    def test_subject_and_material_caps_on_verify(self):
        statement = copy.deepcopy(self.statement)
        statement["subject"] = [
            {"name": f"f{i}.txt", "digest": {"sha256": "0" * 64}}
            for i in range(MAX_SUBJECTS + 1)]
        envelope = {"format": "whole-attestation/1",
                    "payloadType": "application/vnd.in-toto+json",
                    "statement": statement,
                    "signatures": [{"scheme": "ed25519",
                                    "keyid": "x", "sig": "x"}]}
        report = verify_attestation(
            envelope, public_key=self.identity.public_key, now=NOW)
        self.assertIn("A015", codes(report))
        statement = copy.deepcopy(self.statement)
        statement["predicate"]["buildDefinition"][
            "resolvedDependencies"] = [
            {"uri": f"file:f{i}", "digest": {"sha256": "0" * 64}}
            for i in range(MAX_MATERIALS + 1)]
        envelope["statement"] = statement
        report = verify_attestation(
            envelope, public_key=self.identity.public_key, now=NOW)
        self.assertIn("A015", codes(report))

    def test_subject_cap_on_build_and_member_cap_on_read(self):
        from whole.attestation import build_attestation_from_members
        members = {f"f{i}.txt": b"x"
                   for i in range(MAX_SUBJECTS)}
        with self.assertRaises(AttestationError) as ctx:
            build_attestation_from_members(
                members, version="1.0.0", bundle_name="b.tar.gz",
                bundle_sha256="0" * 64, issued_at=ISSUED)
        self.assertEqual(ctx.exception.code, "A015")
        with mock.patch("whole.attestation.MAX_MEMBER_BYTES", 10):
            with self.assertRaises(AttestationError) as ctx:
                read_bundle_members(self.bundle)
            self.assertEqual(ctx.exception.code, "A015")
        with mock.patch("whole.attestation.MAX_MEMBERS", 2):
            with self.assertRaises(AttestationError) as ctx:
                read_bundle_members(self.bundle)
            self.assertEqual(ctx.exception.code, "A015")


class ChainTests(MiniBundleCase):
    def test_full_chain_ok(self):
        report = self.verify(require_expiry=True,
                             expected_version="1.2.3-rc1",
                             min_version="1.2.3-rc1")
        self.assertTrue(report["ok"], report["errors"])
        self.assertEqual(report["subjects_checked"],
                         report["members"] + 1)
        self.assertGreaterEqual(report["materials_checked"], 3)
        self.assertEqual(report["sbom"]["payload_missing_from_sbom"],
                         [])
        self.assertGreater(report["sbom"]["checked"], 0)
        self.assertTrue(report["signature"]["ok"])

    def test_missing_and_unexpected_subjects(self):
        # Re-signed statement with one subject dropped: signature is
        # valid, the chain must still refuse (A009).
        statement = copy.deepcopy(self.statement)
        dropped = statement["subject"].pop()
        envelope = sign_attestation(statement,
                                    identity=self.identity)
        report = self.verify(envelope)
        self.assertFalse(report["ok"])
        self.assertIn("A009", codes(report))
        self.assertTrue(any(e.get("subject") == dropped["name"]
                            for e in report["errors"]))
        # Extra member added after signing: unattested (A009),
        # same tarball filename so only the member set changes.
        prefix, members = read_bundle_members(self.bundle)
        members["examples/extra.whole"] = b"product Extra {}\n"
        path = write_tar(os.path.join(
            self.tmp.name, "extra", os.path.basename(self.bundle)),
            prefix, members)
        report = self.verify(bundle=path)
        self.assertIn("A009", codes(report))
        # Member removed after signing: attested but absent (A010).
        prefix, members = read_bundle_members(self.bundle)
        del members["README.md"]
        path = write_tar(os.path.join(
            self.tmp.name, "missing", os.path.basename(self.bundle)),
            prefix, members)
        report = self.verify(bundle=path)
        self.assertIn("A010", codes(report))

    def test_flipped_member_byte_and_raw_tarball_byte(self):
        prefix, members = read_bundle_members(self.bundle)
        data = bytearray(members["examples/demo.whole"])
        data[0] ^= 0x01
        members["examples/demo.whole"] = bytes(data)
        path = write_tar(os.path.join(
            self.tmp.name, "flip", os.path.basename(self.bundle)),
            prefix, members)
        report = self.verify(bundle=path)
        self.assertFalse(report["ok"])
        self.assertIn("A011", codes(report))   # subject digest
        self.assertIn("A014", codes(report))   # graph material
        for error in report["errors"]:
            self.assertTrue(error["impact"] and error["repair"])
        # One raw byte flipped in the .tar.gz itself.
        with open(self.bundle, "rb") as f:
            raw = bytearray(f.read())
        raw[len(raw) // 2] ^= 0x01
        path = os.path.join(self.tmp.name, "rawflip",
                            os.path.basename(self.bundle))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(raw)
        report = self.verify(bundle=path)
        self.assertFalse(report["ok"])
        self.assertTrue(report["errors"])

    def test_sbom_and_material_mismatch_isolated(self):
        # Tamper an SBOM digest, then attest the tampered bundle:
        # subjects/signature agree, SBOM cross-check must refuse.
        prefix, members = read_bundle_members(self.bundle)
        sbom = json.loads(members["SBOM.spdx.json"])
        for entry in sbom["files"]:
            if entry["fileName"] == "./README.md":
                entry["checksums"][0]["checksumValue"] = "0" * 64
        members["SBOM.spdx.json"] = (
            json.dumps(sbom, indent=2, sort_keys=True) + "\n"
        ).encode()
        path = write_tar(os.path.join(
            self.tmp.name, "sbom", os.path.basename(self.bundle)),
            prefix, members)
        attested = attest_bundle(path, identity=self.identity,
                                 issued_at=ISSUED, ttl_seconds=3600)
        report = verify_chain(path, attested["envelope"],
                              public_key=self.identity.public_key,
                              now=NOW)
        self.assertIn("A013", codes(report))
        # Re-signed statement with a wrong graph material digest.
        statement = copy.deepcopy(self.statement)
        for entry in statement["predicate"]["buildDefinition"][
                "resolvedDependencies"]:
            if entry["uri"] == "file:examples/demo.whole":
                entry["digest"]["sha256"] = "0" * 64
        envelope = sign_attestation(statement,
                                    identity=self.identity)
        self.assertIn("A014", codes(self.verify(envelope)))

    def test_version_pin_floor_and_bundle_pin(self):
        self.assertIn("A016", codes(self.verify(
            expected_version="1.2.3")))
        self.assertIn("A016", codes(self.verify(
            min_version="1.2.3")))
        self.assertTrue(self.verify(min_version="1.2.3-rc1")["ok"])
        self.assertIn("A016", codes(self.verify(
            expected_bundle_sha256="0" * 64)))
        self.assertEqual(compare_release_versions(
            "1.0.0-rc3", "1.0.0"), -1)
        self.assertEqual(compare_release_versions(
            "1.0.0", "1.0.0-rc9"), 1)
        self.assertEqual(compare_release_versions(
            "1.0.0-rc10", "1.0.0-rc2"), 1)
        with self.assertRaises(AttestationError):
            compare_release_versions("1.0", "1.0.0")

    def test_hostile_envelope_shapes_never_raise(self):
        for bad in ("not json", "[]", "{}", 42, None,
                    {"format": "whole-attestation/1"}):
            report = verify_chain(self.bundle, bad,
                                  public_key=self.identity.public_key,
                                  now=NOW)
            self.assertFalse(report["ok"], bad)
            self.assertTrue(report["errors"])


class DemoAndRc3Tests(unittest.TestCase):
    def test_signed_release_demo(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = signed_release_demo(tmp)
        self.assertTrue(report["ok"], report)
        self.assertTrue(report["verify"]["ok"])
        self.assertFalse(report["tampered_verify"]["ok"])
        self.assertIn("A011",
                      codes(report["tampered_verify"]))

    def test_rc3_bundle_read_only_if_present(self):
        bundle = os.path.join(
            ROOT, "release", "whole-1.0.0-rc3.tar.gz")
        if not os.path.isfile(bundle):
            self.skipTest("rc3 bundle not present")
        # Ephemeral key attesting the existing bundle read-only:
        # proves the format/chain fits rc3, not maintainer signing.
        identity = NodeIdentity.from_seed("rc3-check",
                                          bytes(range(32)))
        attested = attest_bundle(bundle, identity=identity,
                                 ttl_seconds=3600)
        report = verify_chain(
            bundle, attested["envelope"],
            public_key=identity.public_key, require_expiry=True,
            expected_version="1.0.0-rc3", min_version="1.0.0-rc1")
        self.assertTrue(report["ok"], report["errors"])
        self.assertEqual(report["subjects_checked"],
                         report["members"] + 1)
        self.assertEqual(report["sbom"]["payload_missing_from_sbom"],
                         [])


class FileAndCliTests(MiniBundleCase):
    def test_envelope_file_roundtrip(self):
        path = os.path.join(self.tmp.name, "att.json")
        with open(path, "w", encoding="utf-8") as f:
            f.write(dumps_envelope(self.envelope))
        self.assertEqual(load_envelope(path), self.envelope)
        report = self.verify(envelope=path)
        self.assertTrue(report["ok"], report["errors"])

    def test_cli_attest_verify_demo_hmac(self):
        out = os.path.join(self.tmp.name, "cli.attestation.json")
        env = {"WHOLE_ATTESTATION_KEY": HMAC_KEY.hex()}
        with mock.patch.dict(os.environ, env):
            with mock.patch("sys.stdout", io.StringIO()) as stdout:
                rc = main(["attest", self.bundle, "--out", out,
                           "--hmac-key-env", "WHOLE_ATTESTATION_KEY",
                           "--ttl-seconds", "3600"])
            self.assertEqual(rc, 0, stdout.getvalue())
            self.assertTrue(json.loads(stdout.getvalue())["ok"])
            with mock.patch("sys.stdout", io.StringIO()) as stdout:
                rc = main(["verify", self.bundle, out,
                           "--hmac-key-env", "WHOLE_ATTESTATION_KEY",
                           "--require-expiry",
                           "--expected-version", "1.2.3-rc1"])
            self.assertEqual(rc, 0, stdout.getvalue())
            with mock.patch("sys.stdout", io.StringIO()) as stdout:
                rc = main(["verify", self.bundle, out,
                           "--hmac-key-env", "WHOLE_ATTESTATION_KEY",
                           "--min-version", "9.9.9"])
            self.assertEqual(rc, 1)
            self.assertIn("A016", stdout.getvalue())
        with mock.patch("sys.stdout", io.StringIO()) as stdout:
            rc = main(["demo"])
        self.assertEqual(rc, 0, stdout.getvalue())
        demo = json.loads(stdout.getvalue())
        self.assertTrue(demo["verify_ok"])
        self.assertFalse(demo["tampered_ok"])


if __name__ == "__main__":
    unittest.main()
