"""Lane 4 (v0.9): production-shaped identity.

Real WebAuthn verification (CBOR/COSE/ES256/EdDSA/RS256) and per-node
Ed25519 identity, stdlib only. Vector sources:

- CBOR examples: RFC 8949 Appendix A.
- Ed25519: RFC 8032 section 7.1, TEST 1 (empty message).
- ES256/RS256: locally generated keys (deterministic RFC 6979 ECDSA;
  RSA from the known Mersenne primes 2^521-1 and 2^607-1, so no slow
  key generation; 1128-bit modulus, hence explicit min_rsa_bits=1024
  in fixtures -- the production default of 2048 refuses it, tested).

Tamper cases are first-class: every field an attacker can flip must
be rejected.
"""
import hashlib
import json
import math
import os
import stat
import struct
import tempfile
import unittest
from pathlib import Path

from whole.node_identity import (NodeIdentity, NodeIdentityError,
                                 create_rotation_statement, fingerprint,
                                 sign_node_envelope, sign_registry_manifest,
                                 sign_sync_envelope,
                                 verify_node_envelope,
                                 verify_registry_manifest,
                                 verify_rotation_statement,
                                 verify_sync_envelope)
from whole.webauthn import (CBOR_UNDEFINED, CBORSimple, CBORTag,
                            WebAuthnError, b64url_decode, b64url_encode,
                            decode_cbor, decode_cbor_prefix, ecdsa_p256_public_key,
                            ecdsa_p256_sign, ed25519_public_key,
                            ed25519_sign, ed25519_verify, encode_cbor,
                            legacy_mode_policy, legacy_mode_warnings,
                            parse_attestation_object,
                            parse_authenticator_data,
                            parse_client_data_json, parse_cose_key,
                            verify_assertion, verify_cose_signature,
                            verify_es256, verify_registration,
                            verify_rs256, webauthn_limitations)

RP_ID = "shop.example.com"
ORIGIN = "https://shop.example.com"
CHALLENGE = bytes(range(32))


def code_of(fn, error=WebAuthnError):
    try:
        fn()
    except error as exc:
        return exc.code
    raise AssertionError(f"expected {error.__name__}")


class CborRfc8949Test(unittest.TestCase):
    # RFC 8949 Appendix A examples (hex -> value).
    VECTORS = [
        ("00", 0), ("01", 1), ("0a", 10), ("17", 23),
        ("1818", 24), ("190100", 256), ("1a000f4240", 1000000),
        ("1b000000e8d4a51000", 1000000000000),
        ("20", -1), ("29", -10), ("3863", -100), ("3903e7", -1000),
        ("40", b""), ("4401020304", b"\x01\x02\x03\x04"),
        ("60", ""), ("6449455446", "IETF"),
        ("62225c", '"\\'), ("62c3bc", "ü"), ("63e6b0b4", "水"),
        ("80", []), ("83010203", [1, 2, 3]),
        ("8301820203820405", [1, [2, 3], [4, 5]]),
        ("a0", {}), ("a201020304", {1: 2, 3: 4}),
        ("a56161614161626142616361436164614461656145",
         {"a": "A", "b": "B", "c": "C", "d": "D", "e": "E"}),
        ("826161a161626163", ["a", {"b": "c"}]),
        ("5f42010243030405ff", b"\x01\x02\x03\x04\x05"),
        ("7f657374726561646d696e67ff", "streaming"),
        ("9fff", []), ("9f018202039f0405ffff", [1, [2, 3], [4, 5]]),
        ("83018202039f0405ff", [1, [2, 3], [4, 5]]),
        ("83019f0203ff820405", [1, [2, 3], [4, 5]]),
        ("9f01820203820405ff", [1, [2, 3], [4, 5]]),
        ("bf61610161629f0203ffff", {"a": 1, "b": [2, 3]}),
        ("f4", False), ("f5", True), ("f6", None),
        ("f93c00", 1.0), ("f9bc00", -1.0), ("fa47c35000", 100000.0),
        ("fb3ff199999999999a", 1.1),
    ]

    def test_rfc8949_appendix_a(self):
        for hex_input, expected in self.VECTORS:
            self.assertEqual(decode_cbor(bytes.fromhex(hex_input)),
                             expected, hex_input)

    def test_special_values(self):
        self.assertIs(decode_cbor(bytes.fromhex("f7")), CBOR_UNDEFINED)
        self.assertEqual(decode_cbor(bytes.fromhex("f820")),
                         CBORSimple(32))
        self.assertTrue(math.isnan(decode_cbor(bytes.fromhex("f97e00"))))
        self.assertEqual(decode_cbor(bytes.fromhex("f97c00")), math.inf)
        self.assertEqual(decode_cbor(bytes.fromhex("f9fc00")), -math.inf)
        # Tag 1 (epoch date/time) and tag 32 (URI).
        self.assertEqual(decode_cbor(bytes.fromhex("c11a514b67b0")),
                         CBORTag(1, 1363896240))
        self.assertEqual(
            decode_cbor(bytes.fromhex(
                "d82076687474703a2f2f7777772e6578616d706c652e636f6d")),
            CBORTag(32, "http://www.example.com"))

    def test_encoder_fixtures_and_round_trip(self):
        self.assertEqual(encode_cbor({1: 2, 3: 4}).hex(), "a201020304")
        self.assertEqual(encode_cbor("IETF").hex(), "6449455446")
        self.assertEqual(encode_cbor(-1000).hex(), "3903e7")
        self.assertEqual(encode_cbor(1000000).hex(), "1a000f4240")
        self.assertEqual(encode_cbor(1.0).hex(), "f93c00")
        self.assertEqual(encode_cbor(1.1).hex(), "fb3ff199999999999a")
        self.assertEqual(encode_cbor(math.inf).hex(), "f97c00")
        for value in (0, -1, 2 ** 64 - 1, b"\x00\xff", "héllo",
                      [1, [2, {"x": None}]], {1: b"a", -7: True},
                      CBORTag(1, 123), 3.5, False):
            self.assertEqual(decode_cbor(encode_cbor(value)), value)

    def test_prefix_decode_reports_consumption(self):
        value, consumed = decode_cbor_prefix(
            encode_cbor({1: 2}) + b"trailing")
        self.assertEqual((value, consumed), ({1: 2}, 3))

    def test_strict_rejections(self):
        cases = [
            ("a201010102", "cbor_duplicate_key"),   # {1:1, 1:2}
            ("a2016161f56162", "cbor_duplicate_key"),  # 1 vs true
            ("0102", "cbor_trailing_bytes"),
            ("ff", "cbor_invalid"),                  # stray break
            ("1c", "cbor_invalid"),                  # reserved info
            ("f820".replace("20", "10"), "cbor_invalid"),  # simple <32
            ("62fffe", "cbor_invalid"),              # invalid UTF-8
            ("5f6100ff", "cbor_invalid"),            # text chunk in bytes
            ("5f5f420102ffff", "cbor_invalid"),      # nested indefinite
            ("8201", "cbor_truncated"),
            ("9f0102", "cbor_truncated"),            # no break
            ("bf6161", "cbor_truncated"),
            ("a1810102", "cbor_invalid"),            # array as map key
            ("", "cbor_truncated"),
        ]
        for hex_input, code in cases:
            self.assertEqual(
                code_of(lambda h=hex_input: decode_cbor(bytes.fromhex(h))),
                code, hex_input)

    def test_limits_depth_size_items_and_lying_headers(self):
        deep = b"\x81" * 100 + b"\x00"
        self.assertEqual(code_of(lambda: decode_cbor(deep)),
                         "cbor_too_deep")
        self.assertEqual(
            code_of(lambda: decode_cbor(b"\x40" * 300000)),
            "cbor_too_large")
        self.assertEqual(
            code_of(lambda: decode_cbor(encode_cbor(list(range(50))),
                                        max_items=10)),
            "cbor_too_large")
        # Headers claiming astronomical lengths must fail fast, not
        # allocate: array/bytes/text/map with 2^64-1 items.
        for hex_input in ("9bffffffffffffffff", "5bffffffffffffffff",
                          "7bffffffffffffffff", "bbffffffffffffffff"):
            self.assertIn(
                code_of(lambda h=hex_input:
                        decode_cbor(bytes.fromhex(h))),
                ("cbor_too_large", "cbor_truncated"), hex_input)


class PrimitiveVectorTest(unittest.TestCase):
    def test_ed25519_rfc8032_test1(self):
        seed = bytes.fromhex(
            "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031"
            "cae7f60")
        public = bytes.fromhex(
            "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f"
            "707511a")
        signature = bytes.fromhex(
            "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e0652"
            "24901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655"
            "141438e7a100b")
        self.assertEqual(ed25519_public_key(seed), public)
        self.assertEqual(ed25519_sign(seed, b""), signature)
        self.assertTrue(ed25519_verify(public, b"", signature))
        self.assertFalse(ed25519_verify(public, b"x", signature))
        # S malleability: S + L must be refused.
        order = 2 ** 252 + 27742317777372353535851937790883648493
        s = int.from_bytes(signature[32:], "little")
        forged = signature[:32] + (s + order).to_bytes(32, "little")
        self.assertFalse(ed25519_verify(public, b"", forged))
        # Small-order / identity public key refused.
        identity = (1).to_bytes(32, "little")
        self.assertFalse(ed25519_verify(identity, b"", signature))

    def test_es256_generated_key_and_der_strictness(self):
        private = 0x1234567890ABCDEF1234567890ABCDEF1234567890ABCDEF1234
        x, y = ecdsa_p256_public_key(private)
        signature = ecdsa_p256_sign(private, b"hello webauthn")
        self.assertTrue(verify_es256((x, y), b"hello webauthn", signature))
        self.assertFalse(verify_es256((x, y), b"hello webauthX", signature))
        # Deterministic (RFC 6979): same input, same signature.
        self.assertEqual(signature, ecdsa_p256_sign(private,
                                                    b"hello webauthn"))
        # Off-curve public key and loose DER are refused.
        self.assertFalse(verify_es256((x, y + 1), b"hello webauthn",
                                      signature))
        self.assertFalse(verify_es256((x, y), b"hello webauthn",
                                      signature + b"\x00"))
        self.assertFalse(verify_es256((x, y), b"hello webauthn",
                                      b"\x30\x06\x02\x01\x01\x02\x01\x01"
                                      b"\x00"))
        # Private key 1 -> generator point.
        gx, gy = ecdsa_p256_public_key(1)
        self.assertEqual(gx, int(
            "6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D"
            "898C296", 16))


# ----------------------------------------------------------------------
# Software-authenticator fixtures for the three algorithms
# ----------------------------------------------------------------------

ES256_PRIVATE = 0xC0FFEE1234567890ABCDEF1234567890ABCDEF1234567890AB
ED_SEED = bytes(range(32, 64))
# Known Mersenne primes; 1128-bit modulus, fast deterministic fixture.
RSA_P, RSA_Q, RSA_E = 2 ** 521 - 1, 2 ** 607 - 1, 65537
RSA_N = RSA_P * RSA_Q
RSA_D = pow(RSA_E, -1, (RSA_P - 1) * (RSA_Q - 1))
CRED_ID = b"credential-id-0123456789"


def cose_key_map(alg):
    if alg == "ES256":
        x, y = ecdsa_p256_public_key(ES256_PRIVATE)
        return {1: 2, 3: -7, -1: 1,
                -2: x.to_bytes(32, "big"), -3: y.to_bytes(32, "big")}
    if alg == "EdDSA":
        return {1: 1, 3: -8, -1: 6, -2: ed25519_public_key(ED_SEED)}
    size = (RSA_N.bit_length() + 7) // 8
    return {1: 3, 3: -257, -1: RSA_N.to_bytes(size, "big"),
            -2: RSA_E.to_bytes(3, "big")}


def sign_with(alg, message):
    if alg == "ES256":
        return ecdsa_p256_sign(ES256_PRIVATE, message)
    if alg == "EdDSA":
        return ed25519_sign(ED_SEED, message)
    size = (RSA_N.bit_length() + 7) // 8
    tail = bytes.fromhex("3031300d060960864801650304020105000420") \
        + hashlib.sha256(message).digest()
    encoded = b"\x00\x01" + b"\xff" * (size - len(tail) - 3) \
        + b"\x00" + tail
    return pow(int.from_bytes(encoded, "big"), RSA_D,
               RSA_N).to_bytes(size, "big")


def min_bits(alg):
    return 1024 if alg == "RS256" else 2048


def client_data(ceremony="webauthn.create", challenge=CHALLENGE,
                origin=ORIGIN, cross_origin=False):
    return json.dumps({
        "type": ceremony, "challenge": b64url_encode(challenge),
        "origin": origin, "crossOrigin": cross_origin}).encode()


def auth_data(alg="ES256", *, flags=0x01 | 0x04 | 0x40, sign_count=0,
              rp_id=RP_ID, credential_id=CRED_ID, cose=None,
              extensions=None):
    if extensions is not None:
        flags |= 0x80
    data = hashlib.sha256(rp_id.encode()).digest() \
        + bytes([flags]) + struct.pack(">I", sign_count)
    if flags & 0x40:
        data += b"\x00" * 16 + struct.pack(">H", len(credential_id)) \
            + credential_id + encode_cbor(
                cose if cose is not None else cose_key_map(alg))
    if extensions is not None:
        data += encode_cbor(extensions)
    return data


def attestation(alg="ES256", *, fmt="none", auth=None,
                client=None, att_stmt=None):
    auth = auth_data(alg) if auth is None else auth
    client = client_data() if client is None else client
    if att_stmt is None:
        if fmt == "none":
            att_stmt = {}
        else:  # packed self-attestation
            cose_alg = {"ES256": -7, "EdDSA": -8, "RS256": -257}[alg]
            att_stmt = {"alg": cose_alg, "sig": sign_with(
                alg, auth + hashlib.sha256(client).digest())}
    return encode_cbor({"fmt": fmt, "authData": auth,
                        "attStmt": att_stmt})


def register(alg="ES256", **overrides):
    kwargs = dict(expected_challenge=CHALLENGE, allowed_origins=[ORIGIN],
                  rp_id=RP_ID, person_id="ada",
                  min_rsa_bits=min_bits(alg))
    kwargs.update(overrides.pop("verify_kwargs", {}))
    att = overrides.pop("attestation", None)
    if att is None:
        att = attestation(alg, **overrides)
    return verify_registration(
        att, overrides.pop("client", client_data()), **kwargs)


def assertion(alg="ES256", *, sign_count=1, flags=0x01 | 0x04,
              client=None, auth=None, signature=None):
    client = client_data("webauthn.get") if client is None else client
    auth = auth_data(alg, flags=flags, sign_count=sign_count) \
        if auth is None else auth
    if signature is None:
        signature = sign_with(alg, auth + hashlib.sha256(client).digest())
    return auth, client, signature


def verify_assert(alg, credential, parts, **overrides):
    kwargs = dict(expected_challenge=CHALLENGE, allowed_origins=[ORIGIN],
                  min_rsa_bits=min_bits(alg))
    kwargs.update(overrides)
    return verify_assertion(parts[0], parts[1], parts[2], credential,
                            **kwargs)



class RegistrationTest(unittest.TestCase):
    def test_none_attestation_all_algorithms_and_storage_shape(self):
        for alg in ("ES256", "EdDSA", "RS256"):
            credential = register(alg)
            # Shape compatible with identity.register_credential fields.
            self.assertEqual(credential["credential_id"],
                             b64url_encode(CRED_ID))
            self.assertEqual(credential["person_id"], "ada")
            self.assertEqual(credential["rp_id"], RP_ID)
            self.assertEqual(credential["algorithm"], alg)
            raw = bytes.fromhex(credential["public_key"])
            self.assertGreaterEqual(len(raw), 16)
            self.assertEqual(parse_cose_key(
                raw, min_rsa_bits=min_bits(alg))["alg_name"], alg)
            self.assertEqual(credential["attestation_fmt"], "none")
            self.assertTrue(credential["user_verified"])

    def test_packed_self_attestation_all_algorithms(self):
        for alg in ("ES256", "EdDSA", "RS256"):
            credential = register(alg, fmt="packed")
            self.assertEqual(credential["attestation_fmt"], "packed")

    def test_rsa_below_2048_refused_by_default(self):
        self.assertEqual(
            code_of(lambda: register(
                "RS256", verify_kwargs={"min_rsa_bits": 2048})),
            "cose_key_weak")

    def test_registration_tamper_cases(self):
        good_client = client_data()
        cases = [
            # Wrong challenge / origin / ceremony / cross-origin.
            (dict(client=client_data(challenge=b"\xff" * 32)),
             "challenge_mismatch"),
            (dict(client=client_data(origin="https://evil.example")),
             "origin_not_allowed"),
            (dict(client=client_data("webauthn.get")),
             "client_data_type_mismatch"),
            (dict(client=client_data(cross_origin=True)),
             "cross_origin_not_allowed"),
            # No user presence; UV required but absent.
            (dict(auth=auth_data(flags=0x04 | 0x40)),
             "user_presence_required"),
            (dict(auth=auth_data(flags=0x01 | 0x40),
                  verify_kwargs={"require_user_verification": True}),
             "user_verification_required"),
            # rpIdHash for a different relying party.
            (dict(auth=auth_data(rp_id="evil.example")), "rp_mismatch"),
            # No attested credential data in a registration.
            (dict(auth=auth_data(flags=0x01 | 0x04)),
             "attestation_invalid"),
            # fmt=none with a statement; unknown format; x5c chain.
            (dict(att_stmt={"sig": b"x"}), "attestation_invalid"),
            (dict(fmt="tpm", att_stmt={}), "attestation_unsupported"),
            (dict(fmt="packed",
                  att_stmt={"alg": -7, "sig": b"x", "x5c": [b"cert"]}),
             "attestation_unsupported"),
        ]
        for overrides, code in cases:
            self.assertEqual(code_of(lambda o=overrides: register(**o)),
                             code, overrides.keys())
        self.assertTrue(good_client)  # fixture sanity
        # Packed signature over a different clientDataJSON.
        forged = attestation("ES256", fmt="packed",
                             client=client_data(challenge=b"\x09" * 32))
        self.assertEqual(
            code_of(lambda: register(attestation=forged)),
            "attestation_signature_invalid")
        # Empty origin allowlist refuses everything.
        self.assertEqual(
            code_of(lambda: register(
                verify_kwargs={"allowed_origins": []})),
            "origin_not_allowed")

    def test_cose_key_validation(self):
        good = cose_key_map("ES256")
        self.assertEqual(parse_cose_key(encode_cbor(good))["alg"], -7)
        bad_maps = [
            ({**good, -4: b"\x01" * 32}, "cose_key_private"),
            ({**good, 3: -8}, "cose_key_invalid"),       # alg/kty mismatch
            ({**good, -1: 2}, "cose_key_invalid"),       # wrong curve
            ({**good, -2: b"\x01" * 31}, "cose_key_invalid"),
            ({**good, -3: (12345).to_bytes(32, "big")},
             "cose_key_invalid"),                        # off-curve
            ({1: 1, 3: -8, -1: 6, -2: b"\xff" * 32},
             "cose_key_invalid"),                        # bad Ed point
            ({1: 3, 3: -257, -1: b"\x00" + b"\x01" * 256,
              -2: b"\x01\x00\x01"}, "cose_key_invalid"),  # leading zero
            ({1: 99, 3: -7}, "cose_key_invalid"),
            ({"kty": 2}, "cose_key_invalid"),
        ]
        for bad, code in bad_maps:
            self.assertEqual(code_of(lambda b=bad: parse_cose_key(b)),
                             code, bad.keys())

    def test_auth_data_and_client_data_parsing(self):
        parsed = parse_authenticator_data(auth_data(
            sign_count=7, extensions={"credProtect": 2}))
        self.assertEqual(parsed["sign_count"], 7)
        self.assertEqual(parsed["credential_id"], CRED_ID)
        self.assertEqual(parsed["extensions"], {"credProtect": 2})
        self.assertTrue(parsed["flags"]["user_present"])
        # Trailing bytes, reserved flags, BS without BE, truncation.
        for bad in (auth_data() + b"\x00",
                    auth_data(flags=0x01 | 0x02 | 0x40),
                    auth_data(flags=0x01 | 0x10 | 0x40),
                    auth_data()[:36],
                    auth_data(credential_id=b"")):
            self.assertEqual(
                code_of(lambda b=bad: parse_authenticator_data(b)),
                "auth_data_invalid")
        # Duplicate JSON keys and malformed challenge in clientData.
        duplicate = (b'{"type":"webauthn.get","type":"webauthn.get",'
                     b'"challenge":"' + b64url_encode(CHALLENGE).encode()
                     + b'","origin":"' + ORIGIN.encode() + b'"}')
        self.assertEqual(code_of(lambda: parse_client_data_json(
            duplicate, expected_type="webauthn.get",
            expected_challenge=CHALLENGE, allowed_origins=[ORIGIN])),
            "client_data_invalid")
        self.assertEqual(code_of(lambda: parse_client_data_json(
            client_data("webauthn.get", challenge=b"short"),
            expected_type="webauthn.get", expected_challenge=CHALLENGE,
            allowed_origins=[ORIGIN])), "challenge_mismatch")
        # Attestation object shape.
        self.assertEqual(code_of(lambda: parse_attestation_object(
            encode_cbor({"fmt": "none"}))), "attestation_invalid")


class AssertionTest(unittest.TestCase):
    def test_assertion_all_algorithms(self):
        for alg in ("ES256", "EdDSA", "RS256"):
            credential = register(alg)
            verdict = verify_assert(alg, credential,
                                    assertion(alg, sign_count=1))
            self.assertTrue(verdict["ok"])
            self.assertEqual(verdict["auth_method"], "webauthn")
            self.assertEqual(verdict["algorithm"], alg)
            self.assertEqual(verdict["sign_count"], 1)
            self.assertTrue(verdict["user_verified"])

    def test_assertion_from_persisted_shape_only(self):
        # Coordinator persists the registration dict (minus parsed
        # cose_key); verification must work from hex public_key.
        credential = register("ES256")
        persisted = {k: credential[k] for k in
                     ("credential_id", "person_id", "rp_id", "algorithm",
                      "public_key", "sign_count")}
        verdict = verify_assert("ES256", persisted, assertion("ES256"))
        self.assertTrue(verdict["ok"])

    def test_sign_count_clone_detection(self):
        credential = register("ES256")  # stored count 0
        first = verify_assert("ES256", credential,
                              assertion(sign_count=5))
        credential["sign_count"] = first["sign_count"]
        # Equal and regressed counts: cloned authenticator.
        for count in (5, 4, 0):
            self.assertEqual(
                code_of(lambda c=count: verify_assert(
                    "ES256", credential, assertion(sign_count=c))),
                "sign_count_regressed")
        # Zero-count authenticator tolerated while stored stays 0.
        fresh = register("EdDSA")
        verdict = verify_assert("EdDSA", fresh,
                                assertion("EdDSA", sign_count=0))
        self.assertEqual(verdict["sign_count"], 0)

    def test_assertion_tamper_cases(self):
        credential = register("ES256")
        auth, client, signature = assertion("ES256", sign_count=1)
        flipped = bytes([signature[0] ^ 1]) + signature[1:]
        tampered_auth = bytearray(auth)
        tampered_auth[33] ^= 1  # signCount byte: breaks signature
        cases = [
            ((auth, client, flipped), {}, "signature_invalid"),
            ((bytes(tampered_auth), client, signature), {},
             "signature_invalid"),
            # Signature replayed against a fresh challenge.
            ((auth, client, signature),
             {"expected_challenge": b"\x07" * 32}, "challenge_mismatch"),
            # Registration ceremony presented as assertion.
            ((auth, client_data("webauthn.create"), signature), {},
             "client_data_type_mismatch"),
            # Wrong origin; cross-origin.
            assertion("ES256", client=client_data(
                "webauthn.get", origin="https://evil.example")),
            assertion("ES256", client=client_data(
                "webauthn.get", cross_origin=True)),
            # UP missing; UV policy; wrong RP; AT in assertion.
            assertion("ES256", flags=0x04),
            (assertion("ES256", flags=0x01),
             {"require_user_verification": True},
             "user_verification_required"),
            assertion("ES256", auth=auth_data(
                flags=0x01 | 0x04, sign_count=1, rp_id="evil.example")),
            assertion("ES256", flags=0x01 | 0x04 | 0x40, sign_count=1),
        ]
        expected = ["signature_invalid", "signature_invalid",
                    "challenge_mismatch", "client_data_type_mismatch",
                    "origin_not_allowed", "cross_origin_not_allowed",
                    "user_presence_required",
                    "user_verification_required", "rp_mismatch",
                    "auth_data_invalid"]
        normalised = []
        for case in cases:
            if len(case) == 3 and isinstance(case[1], dict):
                normalised.append(case)
            else:
                normalised.append((case, {}, None))
        for (parts, overrides, _), code in zip(normalised, expected):
            self.assertEqual(
                code_of(lambda p=parts, o=overrides: verify_assert(
                    "ES256", credential, p, **o)), code, code)

    def test_wrong_key_and_legacy_credential_refused(self):
        credential = register("EdDSA")
        other_seed = bytes(range(64, 96))
        auth, client, _ = assertion("EdDSA")
        forged = ed25519_sign(
            other_seed, auth + hashlib.sha256(client).digest())
        self.assertEqual(
            code_of(lambda: verify_assert(
                "EdDSA", credential, (auth, client, forged))),
            "signature_invalid")
        legacy = {"credential_id": "cred-1", "person_id": "ada",
                  "rp_id": RP_ID, "algorithm": "HMAC-SHA256-TEST-ONLY",
                  "public_key": (b"\x01" * 32).hex(), "sign_count": 0}
        self.assertEqual(
            code_of(lambda: verify_assert("ES256", legacy,
                                          assertion("ES256"))),
            "credential_legacy")

    def test_rs256_strict_emsa(self):
        message = b"registry manifest"
        signature = sign_with("RS256", message)
        self.assertTrue(verify_rs256(RSA_N, RSA_E, message, signature))
        self.assertFalse(verify_rs256(RSA_N, RSA_E, message + b"!",
                                      signature))
        self.assertFalse(verify_rs256(RSA_N, RSA_E, message,
                                      signature[:-1]))
        self.assertFalse(verify_rs256(RSA_N, RSA_E, message,
                                      RSA_N.to_bytes(
                                          len(signature), "big")))
        # Forged padding: valid RSA block, wrong DigestInfo tail.
        size = len(signature)
        bad_block = b"\x00\x01" + b"\xff" * (size - 54) \
            + b"\x00" + b"\x00" * 51
        forged = pow(int.from_bytes(bad_block, "big"), RSA_D,
                     RSA_N).to_bytes(size, "big")
        self.assertFalse(verify_rs256(RSA_N, RSA_E, message, forged))
        self.assertTrue(verify_cose_signature(
            cose_key_map("RS256"), message, signature,
            min_rsa_bits=1024))


class NodeIdentityTest(unittest.TestCase):
    def setUp(self):
        self.node = NodeIdentity.from_seed("node-a", bytes(range(32)))
        self.trusted = {"node-a": self.node.public_key}

    def test_identity_sign_verify_fingerprint(self):
        self.assertEqual(self.node.fingerprint,
                         fingerprint(self.node.public_key))
        self.assertTrue(self.node.fingerprint.startswith("SHA256:"))
        signature = self.node.sign(b"sync batch 1")
        self.assertTrue(NodeIdentity.verify(
            self.node.public_key, b"sync batch 1", signature))
        self.assertFalse(NodeIdentity.verify(
            self.node.public_key, b"sync batch 2", signature))
        public = self.node.to_public_dict()
        self.assertEqual(b64url_decode(public["public_key_b64url"]),
                         self.node.public_key)
        self.assertNotIn(bytes(range(32)).hex(), json.dumps(public))
        self.assertNotIn("seed", repr(self.node))
        generated = NodeIdentity.generate("node-b")
        self.assertNotEqual(generated.public_key, self.node.public_key)
        self.assertEqual(
            code_of(lambda: NodeIdentity.from_seed("x", b"short"),
                    NodeIdentityError), "invalid_key")

    def test_signed_envelopes_sync_and_registry(self):
        payload = {"events": [{"id": 1, "operation": "BookHaircut"}]}
        envelope = sign_sync_envelope(payload, self.node,
                                      issued_at=1000.0,
                                      ttl_seconds=600)
        self.assertEqual(verify_sync_envelope(
            envelope, self.trusted, now=1200.0), payload)
        # Trusted keys may be pinned as hex/base64url from config.
        self.assertEqual(verify_sync_envelope(
            envelope, {"node-a": self.node.public_key.hex()},
            now=1200.0), payload)
        manifest = sign_registry_manifest({"name": "booking"},
                                          self.node)
        self.assertEqual(verify_registry_manifest(
            manifest, self.trusted), {"name": "booking"})
        # Purpose confusion: sync envelope is not a registry manifest.
        self.assertEqual(code_of(lambda: verify_registry_manifest(
            envelope, self.trusted), NodeIdentityError),
            "envelope_purpose_mismatch")

    def test_envelope_tamper_untrusted_and_expiry(self):
        envelope = sign_node_envelope({"amount": 100}, self.node,
                                      purpose="sync", issued_at=1000.0,
                                      ttl_seconds=60)
        tampered = json.loads(json.dumps(envelope))
        tampered["payload"]["amount"] = 1000000
        self.assertEqual(code_of(lambda: verify_sync_envelope(
            tampered, self.trusted, now=1010.0), NodeIdentityError),
            "envelope_signature_invalid")
        # Unknown node: embedded key alone proves nothing.
        self.assertEqual(code_of(lambda: verify_sync_envelope(
            envelope, {}, now=1010.0), NodeIdentityError),
            "node_untrusted")
        # Pinned key differs from embedded key (key substitution).
        impostor = NodeIdentity.from_seed("node-a", bytes(range(32, 64)))
        forged = sign_sync_envelope({"amount": 100}, impostor)
        self.assertEqual(code_of(lambda: verify_sync_envelope(
            forged, self.trusted), NodeIdentityError),
            "node_key_mismatch")
        self.assertEqual(code_of(lambda: verify_sync_envelope(
            envelope, self.trusted, now=2000.0), NodeIdentityError),
            "envelope_expired")

    def test_key_file_0600_round_trip_and_permissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "node-a.key"
            self.node.save(path)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            loaded = NodeIdentity.load(path)
            self.assertEqual(loaded.public_key, self.node.public_key)
            self.assertEqual(loaded.node_id, "node-a")
            # No silent overwrite of an existing identity.
            self.assertEqual(code_of(lambda: self.node.save(path),
                                     NodeIdentityError),
                             "key_file_exists")
            # Group/world-readable key files are refused at load.
            os.chmod(path, 0o644)
            self.assertEqual(code_of(lambda: NodeIdentity.load(path),
                                     NodeIdentityError),
                             "key_file_permissions")
            os.chmod(path, 0o600)
            # Tampered fingerprint does not match the seed.
            data = json.loads(path.read_text())
            data["fingerprint"] = "SHA256:" + "0" * 64
            path.write_text(json.dumps(data))
            os.chmod(path, 0o600)
            self.assertEqual(code_of(lambda: NodeIdentity.load(path),
                                     NodeIdentityError),
                             "key_file_invalid")

    def test_rotation_statement(self):
        new_node = NodeIdentity.from_seed("node-a", bytes(range(32, 64)))
        statement = create_rotation_statement(
            self.node, new_node, reason="scheduled", issued_at=1000.0)
        verdict = verify_rotation_statement(statement,
                                            self.node.public_key)
        self.assertEqual(verdict["new_fingerprint"],
                         new_node.fingerprint)
        self.assertEqual(b64url_decode(verdict["new_public_key_b64url"]),
                         new_node.public_key)
        # After rotation, envelopes verify under the new pinned key.
        envelope = sign_sync_envelope({"ok": True}, new_node)
        self.assertEqual(verify_sync_envelope(
            envelope, {"node-a": verdict["new_public_key_b64url"]}),
            {"ok": True})
        # Self-appointment: attacker statement not signed by old key.
        attacker = NodeIdentity.from_seed("node-a", bytes(range(64, 96)))
        forged = create_rotation_statement(attacker, attacker.__class__
                                           .from_seed("node-a",
                                                      bytes(range(96, 128))))
        self.assertEqual(code_of(lambda: verify_rotation_statement(
            forged, self.node.public_key), NodeIdentityError),
            "node_key_mismatch")
        # Tampering with the new key breaks the old signature.
        tampered = json.loads(json.dumps(statement))
        tampered["new_public_key_b64url"] = b64url_encode(
            attacker.public_key)
        tampered["new_fingerprint"] = attacker.fingerprint
        self.assertEqual(code_of(lambda: verify_rotation_statement(
            tampered, self.node.public_key), NodeIdentityError),
            "rotation_signature_invalid")
        self.assertEqual(code_of(lambda: create_rotation_statement(
            self.node, self.node), NodeIdentityError),
            "rotation_invalid")


class LegacyPolicyTest(unittest.TestCase):
    def test_off_by_default_no_warnings(self):
        policy = legacy_mode_policy()
        self.assertFalse(policy["allow_test_authenticator"])
        self.assertFalse(policy["allow_body_tokens"])
        self.assertTrue(policy["production_safe"])
        self.assertEqual(policy["warnings"], [])
        self.assertEqual(legacy_mode_warnings(), [])

    def test_explicit_flags_warn_loudly(self):
        policy = legacy_mode_policy(allow_test_authenticator=True,
                                    allow_body_tokens=True)
        self.assertTrue(policy["allow_test_authenticator"])
        self.assertTrue(policy["allow_body_tokens"])
        self.assertFalse(policy["production_safe"])
        self.assertEqual(len(policy["warnings"]), 2)
        self.assertIn("NOT production WebAuthn", policy["warnings"][0])
        self.assertIn("untrusted networks", policy["warnings"][0])
        self.assertIn("--allow-body-tokens", policy["warnings"][1])
        local = legacy_mode_policy(allow_body_tokens=True,
                                   production=False)
        self.assertIn("local development only", local["warnings"][0])

    def test_limitations_are_stated(self):
        limits = " ".join(webauthn_limitations())
        self.assertIn("not constant-time", limits)
        self.assertIn("no attestation trust chain", limits)
        self.assertIn("no platform authenticator", limits)


if __name__ == "__main__":
    unittest.main()
