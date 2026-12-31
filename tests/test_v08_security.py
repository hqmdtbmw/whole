"""Whole v0.8 Lane 4: security-debt closure (D3/D5/H12 residual).

Covers whole/app_crypto.py only: body-token policy, CSP generation,
authenticated health detail, and the AES-256-GCM/PBKDF2 envelope
(pure-Python reference proven against FIPS-197 / NIST SP 800-38D
vectors, cross-checked against WebCrypto via Node when available).
"""
import base64
import json
import shutil
import subprocess
import unittest
from email.message import Message

from whole.app_crypto import (
    DEFAULT_PBKDF2_ITERATIONS, WEBCRYPTO_JS, aes_encrypt_block,
    aes_gcm_decrypt, aes_gcm_encrypt, build_csp, build_health_payload,
    classify_token, csp_allows_unsafe_inline, csp_header, csp_meta_tag,
    decide_token_source, decrypt_bytes, decrypt_json, decrypt_text,
    encrypt_bytes, encrypt_json, encrypt_text, envelope_from_json,
    envelope_to_json, extract_header_token, health_response,
    parse_authorization_header, strip_body_token_fields,
    validate_token_shape,
)

ACTOR = "whole_" + "A" * 43
PERSON = "whole_person_" + "B" * 43
PASS = "correct horse battery staple"
FAST = 100_000  # encrypt-side floor; keeps the suite quick


class TokenPolicyTest(unittest.TestCase):
    def test_header_only_by_default_body_refused_structured(self):
        d = decide_token_source({}, {"token": ACTOR})
        self.assertFalse(d.accepted)
        self.assertEqual(d.status, 401)
        self.assertEqual(d.error["code"], "body_token_not_accepted")
        self.assertIn("X-Whole-Token", d.error["message"])
        self.assertNotIn(ACTOR, json.dumps(d.public_dict()))

    def test_person_body_token_refused_names_person_header(self):
        d = decide_token_source({}, {"person_token": PERSON},
                                kind="person")
        self.assertEqual(d.error["code"], "body_token_not_accepted")
        self.assertIn("X-Person-Token", d.error["message"])

    def test_legacy_flag_accepts_body_and_marks_deprecated(self):
        d = decide_token_source({}, {"token": ACTOR},
                                allow_body_token=True)
        self.assertTrue(d.accepted)
        self.assertEqual((d.token, d.source, d.deprecated),
                         (ACTOR, "body", True))

    def test_bearer_and_named_headers(self):
        for headers, source in [
                ({"Authorization": f"Bearer {ACTOR}"}, "authorization"),
                ({"authorization": f"bearer {ACTOR}"}, "authorization"),
                ({"X-Whole-Token": ACTOR}, "x-whole-token"),
                ({"x-whole-token": f"  {ACTOR} "}, "x-whole-token")]:
            d = decide_token_source(headers, {})
            self.assertTrue(d.accepted, headers)
            self.assertEqual((d.token, d.source, d.deprecated),
                             (ACTOR, source, False))

    def test_person_routing_by_prefix_and_header(self):
        d = decide_token_source({"Authorization": f"Bearer {PERSON}"},
                                {}, kind="person")
        self.assertEqual(d.token, PERSON)
        # A person bearer is not an actor token, and vice versa.
        d = decide_token_source({"Authorization": f"Bearer {PERSON}"},
                                {}, kind="actor")
        self.assertFalse(d.accepted)
        self.assertEqual(d.error["code"], "token_required")
        d = decide_token_source({"X-Person-Token": PERSON}, {},
                                kind="person")
        self.assertEqual((d.token, d.source), (PERSON, "x-person-token"))

    def test_no_token_anywhere(self):
        d = decide_token_source({}, {})
        self.assertEqual((d.accepted, d.status, d.error["code"]),
                         (False, 401, "token_required"))

    def test_header_wins_over_identical_body_conflict_refused(self):
        headers = {"X-Whole-Token": ACTOR}
        self.assertTrue(decide_token_source(
            headers, {"token": ACTOR}).accepted)
        d = decide_token_source(headers, {"token": "whole_" + "C" * 43})
        self.assertEqual((d.accepted, d.status, d.error["code"]),
                         (False, 400, "ambiguous_token_sources"))

    def test_conflicting_headers_refused(self):
        d = decide_token_source(
            {"X-Whole-Token": ACTOR,
             "Authorization": "Bearer whole_" + "C" * 43}, {})
        self.assertEqual(d.error["code"], "ambiguous_token_sources")

    def test_duplicate_authorization_headers_refused(self):
        msg = Message()
        msg["Authorization"] = f"Bearer {ACTOR}"
        msg["Authorization"] = f"Bearer {ACTOR}"
        d = decide_token_source(msg, {})
        self.assertEqual(d.error["code"], "ambiguous_token_sources")

    def test_malformed_authorization_fails_closed(self):
        for value in ["Basic abc", "Bearer", "Bearer a b",
                      "Bearer tok\ren", ACTOR]:
            token, error = parse_authorization_header(value)
            self.assertIsNone(token, value)
            self.assertIsNotNone(error, value)
            d = decide_token_source({"Authorization": value}, {})
            self.assertFalse(d.accepted, value)
            self.assertEqual(d.status, 400, value)
        self.assertEqual(parse_authorization_header(None), (None, None))
        self.assertEqual(parse_authorization_header("  "), (None, None))

    def test_invalid_shapes_refused_without_echo(self):
        for bad in ["", "has space", "tok\nen", "x" * 513, 123, None]:
            self.assertIsNotNone(validate_token_shape(bad), bad)
        d = decide_token_source({}, {"token": 123},
                                allow_body_token=True)
        self.assertEqual(d.error["code"], "invalid_token_shape")
        d = decide_token_source({"X-Whole-Token": "bad token"}, {})
        self.assertEqual(d.error["code"], "invalid_token_shape")

    def test_wrong_kind_body_field_not_accepted_even_legacy(self):
        d = decide_token_source({}, {"token": PERSON},
                                allow_body_token=True)
        self.assertFalse(d.accepted)

    def test_extract_and_classify_and_strip(self):
        self.assertEqual(classify_token(PERSON), "person")
        self.assertEqual(classify_token(ACTOR), "actor")
        d = extract_header_token({}, "actor")
        self.assertEqual((d.accepted, d.error), (False, None))
        with self.assertRaises(ValueError):
            extract_header_token({}, "admin")
        body = {"token": ACTOR, "person_token": PERSON, "x": 1}
        self.assertEqual(strip_body_token_fields(body), {"x": 1})
        self.assertIn("token", body)  # original untouched


class CspTest(unittest.TestCase):
    def test_external_mode_is_strict(self):
        policy = build_csp("external")
        self.assertIn("default-src 'none'", policy)
        self.assertIn("script-src 'self'", policy)
        self.assertIn("style-src 'self'", policy)
        self.assertNotIn("unsafe-inline", policy)
        self.assertNotIn("unsafe-eval", policy)
        self.assertFalse(csp_allows_unsafe_inline(policy))
        self.assertIn("frame-ancestors 'none'", policy)
        self.assertIn("object-src 'none'", policy)
        self.assertIn("base-uri 'none'", policy)

    def test_inline_mode_only_script_and_style_relaxed(self):
        policy = build_csp("inline")
        self.assertIn("script-src 'self' 'unsafe-inline'", policy)
        self.assertIn("style-src 'self' 'unsafe-inline'", policy)
        self.assertNotIn("unsafe-eval", policy)
        self.assertEqual(policy.count("unsafe-inline"), 2)

    def test_extra_sources_validated(self):
        policy = build_csp("external",
                           connect_src=["https://api.example.com:8443"],
                           img_src=["blob:"])
        self.assertIn("connect-src 'self' https://api.example.com:8443",
                      policy)
        self.assertIn("img-src 'self' data: blob:", policy)
        for kwargs in [
                {"connect_src": ["'unsafe-inline'"]},
                {"connect_src": ["*"]},
                {"connect_src": ["https://x.example; script-src *"]},
                {"connect_src": ["http://api.example.com"]},
                {"connect_src": ["data:"]},
                {"img_src": ['https://x.example" onerror="x']},
                {"extra_directives": {"script-src": ["'self'"]}},
                {"extra_directives": {"Bad Name": ["'self'"]}},
                {"extra_directives": {"media-src": []}},
                {"extra_directives": {"media-src": ["'unsafe-eval'"]}}]:
            with self.assertRaises(ValueError, msg=str(kwargs)):
                build_csp("external", **kwargs)
        ok = build_csp("external",
                       extra_directives={"media-src": ["'self'"]})
        self.assertIn("media-src 'self'", ok)
        self.assertNotIn("unsafe-inline", ok)

    def test_meta_and_header_forms(self):
        policy = build_csp("external")
        self.assertEqual(csp_header(policy),
                         ("Content-Security-Policy", policy))
        meta = csp_meta_tag(policy)
        self.assertTrue(meta.startswith(
            '<meta http-equiv="Content-Security-Policy" content="'))
        self.assertNotIn("frame-ancestors", meta)  # ignored in meta
        self.assertNotIn("unsafe-inline", meta)
        with self.assertRaises(ValueError):
            csp_header("default-src 'none'\r\nX-Evil: 1")
        with self.assertRaises(ValueError):
            build_csp("permissive")


class HealthTest(unittest.TestCase):
    DETAIL = dict(node_id="node-1", state_hash="abc123",
                  version="0.8.0", counts={"records": 3, "events": 9})

    def test_public_is_status_only(self):
        self.assertEqual(build_health_payload(False, **self.DETAIL),
                         {"status": "ok"})
        self.assertEqual(build_health_payload(**self.DETAIL),
                         {"status": "ok"})

    def test_truthy_non_bool_fails_closed(self):
        for fake in ["yes", 1, {"authed": True}]:
            self.assertEqual(build_health_payload(fake, **self.DETAIL),
                             {"status": "ok"})

    def test_detailed_constant_shape(self):
        payload = build_health_payload(True, **self.DETAIL)
        self.assertEqual(payload, {"status": "ok", **self.DETAIL})
        empty = build_health_payload(True)
        self.assertEqual(list(empty), list(payload))
        self.assertEqual(empty["counts"], {})
        self.assertIsNone(empty["node_id"])

    def test_counts_copied_and_validated(self):
        counts = {"records": 1}
        payload = build_health_payload(True, counts=counts)
        counts["records"] = 99
        self.assertEqual(payload["counts"], {"records": 1})
        for bad in [{"records": -1}, {"records": True},
                    {"records": 1.5}, {"": 1}]:
            with self.assertRaises(ValueError, msg=str(bad)):
                build_health_payload(True, counts=bad)
        with self.assertRaises(ValueError):
            build_health_payload(True, node_id=42)
        with self.assertRaises(ValueError):
            build_health_payload(False, status="fine")

    def test_health_response_codes_and_headers(self):
        code, payload, headers = health_response(False, **self.DETAIL)
        self.assertEqual((code, payload), (200, {"status": "ok"}))
        self.assertEqual(headers["Cache-Control"], "no-store")
        code, payload, _ = health_response(True, status="down",
                                           **self.DETAIL)
        self.assertEqual(code, 503)
        self.assertEqual(payload["node_id"], "node-1")
        code, _, _ = health_response(False, status="degraded")
        self.assertEqual(code, 200)


class AesGcmVectorTest(unittest.TestCase):
    def test_fips197_block_vectors(self):
        pt = bytes.fromhex("00112233445566778899aabbccddeeff")
        vectors = {
            16: "69c4e0d86a7b0430d8cdb78070b4c55a",
            24: "dda97ca4864cdfe06eaf70a0ec0d7191",
            32: "8ea2b7ca516745bfeafc49904b496089",
        }
        for klen, expected in vectors.items():
            self.assertEqual(
                aes_encrypt_block(bytes(range(klen)), pt).hex(),
                expected, f"AES-{klen * 8}")

    def test_nist_gcm_vectors(self):
        # SP 800-38D / McGrew-Viega zero-key, zero-IV cases.
        self.assertEqual(
            aes_gcm_encrypt(bytes(16), bytes(12), b"").hex(),
            "58e2fccefa7e3061367f1d57a4e7455a")
        self.assertEqual(
            aes_gcm_encrypt(bytes(16), bytes(12), bytes(16)).hex(),
            "0388dace60b6a392f328c2b971b2fe78"
            "ab6e47d42cec13bdf53a67b21257bddf")
        self.assertEqual(
            aes_gcm_encrypt(bytes(32), bytes(12), b"").hex(),
            "530f8afbc74536b9a963b4f1c4cb738b")
        self.assertEqual(
            aes_gcm_encrypt(bytes(32), bytes(12), bytes(16)).hex(),
            "cea7403d4d606b6e074ec5d3baf39d18"
            "d0d1c8a799996bf0265b98b5d48ab919")

    def test_gcm_round_trip_and_tamper(self):
        key, iv = bytes(range(32)), bytes(range(12))
        sealed = aes_gcm_encrypt(key, iv, b"hello whole", aad=b"meta")
        self.assertEqual(
            aes_gcm_decrypt(key, iv, sealed, aad=b"meta"),
            b"hello whole")
        for mutated in [sealed[:-1] + bytes([sealed[-1] ^ 1]),
                        bytes([sealed[0] ^ 1]) + sealed[1:]]:
            with self.assertRaises(ValueError):
                aes_gcm_decrypt(key, iv, mutated, aad=b"meta")
        with self.assertRaises(ValueError):  # wrong AAD
            aes_gcm_decrypt(key, iv, sealed, aad=b"other")
        with self.assertRaises(ValueError):  # wrong key
            aes_gcm_decrypt(bytes(32), iv, sealed, aad=b"meta")
        with self.assertRaises(ValueError):
            aes_gcm_encrypt(key, b"short-iv", b"x")
        with self.assertRaises(ValueError):
            aes_encrypt_block(b"short", bytes(16))


class EnvelopeTest(unittest.TestCase):
    def test_round_trips(self):
        env = encrypt_bytes(PASS, b"\x00binary\xff", iterations=FAST)
        self.assertEqual(decrypt_bytes(PASS, env), b"\x00binary\xff")
        env = encrypt_text(PASS, "héllo — records", iterations=FAST)
        self.assertEqual(decrypt_text(PASS, env), "héllo — records")
        records = [{"_id": "r1", "name": "Ada", "amount": 500}]
        env = encrypt_json(PASS, records, iterations=FAST)
        self.assertEqual(decrypt_json(PASS, env), records)
        self.assertEqual(decrypt_json(PASS, envelope_from_json(
            envelope_to_json(env))), records)

    def test_envelope_shape_and_randomness(self):
        a = encrypt_text(PASS, "same", iterations=FAST)
        b = encrypt_text(PASS, "same", iterations=FAST)
        self.assertEqual(set(a), {"v", "alg", "kdf", "iter", "salt",
                                  "iv", "ct"})
        self.assertEqual((a["v"], a["alg"], a["kdf"], a["iter"]),
                         (1, "AES-256-GCM", "PBKDF2-HMAC-SHA256", FAST))
        self.assertEqual(len(base64.b64decode(a["salt"])), 16)
        self.assertEqual(len(base64.b64decode(a["iv"])), 12)
        self.assertNotEqual((a["salt"], a["iv"], a["ct"]),
                            (b["salt"], b["iv"], b["ct"]))
        self.assertNotIn("same", envelope_to_json(a))

    def test_default_iterations(self):
        self.assertGreaterEqual(DEFAULT_PBKDF2_ITERATIONS, 600_000)
        self.assertIn("iter: 600000", WEBCRYPTO_JS)

    def test_wrong_passphrase_and_tampering_refused(self):
        env = encrypt_text(PASS, "secret records", iterations=FAST)
        with self.assertRaises(ValueError):
            decrypt_text("wrong passphrase entirely", env)
        for field, mutate in [
                ("ct", lambda v: base64.b64encode(
                    bytes([base64.b64decode(v)[0] ^ 1])
                    + base64.b64decode(v)[1:]).decode()),
                ("iter", lambda v: v + 1),
                ("salt", lambda v: base64.b64encode(bytes(16)).decode()),
                ("iv", lambda v: base64.b64encode(bytes(12)).decode()),
                ("alg", lambda v: "AES-128-GCM"),
                ("v", lambda v: 2)]:
            bad = dict(env, **{field: mutate(env[field])})
            with self.assertRaises(ValueError, msg=field):
                decrypt_text(PASS, bad)
        for bad in [dict(env, extra="x"),
                    {k: v for k, v in env.items() if k != "ct"},
                    dict(env, ct="!!!not-base64!!!"),
                    dict(env, iter=10 ** 9),
                    "not a dict"]:
            with self.assertRaises(ValueError, msg=str(bad)[:60]):
                decrypt_text(PASS, bad)

    def test_weak_inputs_refused(self):
        with self.assertRaises(ValueError):
            encrypt_text("short", "x", iterations=FAST)
        with self.assertRaises(ValueError):
            encrypt_text(PASS, "x", iterations=1_000)
        with self.assertRaises(ValueError):
            encrypt_bytes(PASS, "not bytes", iterations=FAST)
        with self.assertRaises(ValueError):
            envelope_from_json("{nope")


@unittest.skipUnless(shutil.which("node"),
                     "node not available for WebCrypto cross-check")
class WebCryptoCrossCheckTest(unittest.TestCase):
    """The JS snippet is the real browser path: prove it round-trips
    and that Python and WebCrypto read each other's envelopes."""

    def _node(self, script):
        proc = subprocess.run(["node", "-e", script],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout.strip()

    def test_js_round_trip_and_python_reads_js_envelope(self):
        script = WEBCRYPTO_JS + f"""
(async () => {{
  const env = await wholeEncrypt({json.dumps(PASS)},
                                 "records from the browser");
  const back = await wholeDecrypt({json.dumps(PASS)}, env);
  if (back !== "records from the browser") throw new Error("mismatch");
  try {{
    await wholeDecrypt("wrong passphrase entirely", env);
    throw new Error("wrong passphrase accepted");
  }} catch (e) {{ if (e.message === "wrong passphrase accepted") throw e; }}
  console.log(JSON.stringify(env));
}})().catch(e => {{ console.error(e); process.exit(1); }});
"""
        env = json.loads(self._node(script))
        self.assertEqual(env["iter"], DEFAULT_PBKDF2_ITERATIONS)
        self.assertEqual(decrypt_text(PASS, env),
                         "records from the browser")

    def test_js_reads_python_envelope(self):
        env = encrypt_text(PASS, "records from python", iterations=FAST)
        script = WEBCRYPTO_JS + f"""
(async () => {{
  const pt = await wholeDecrypt({json.dumps(PASS)},
                                {json.dumps(env)});
  console.log(pt);
}})().catch(e => {{ console.error(e); process.exit(1); }});
"""
        self.assertEqual(self._node(script), "records from python")


if __name__ == "__main__":
    unittest.main()
