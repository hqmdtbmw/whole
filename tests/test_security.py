import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole.security import (APP_HEADERS, SECURE_HEADERS, RateLimiter,
                            TokenStore, generate_key, load_key, safe_join,
                            sign_event, sign_manifest, verify_event,
                            verify_manifest)


class FakeClock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


class TokenTest(unittest.TestCase):
    def test_valid_expired_revoked(self):
        clock = FakeClock()
        store = TokenStore(clock=clock)
        token = store.issue("Customer", ttl_seconds=60, scopes=["book"])
        self.assertEqual(store.validate(token)["actor"], "Customer")
        self.assertIsNotNone(store.validate(token, required_scope="book"))
        self.assertIsNone(store.validate(token, required_scope="pay"))
        clock.now += 61
        self.assertIsNone(store.validate(token), "expired token accepted")

        token2 = store.issue("Customer", ttl_seconds=600)
        self.assertTrue(store.revoke(token2))
        self.assertIsNone(store.validate(token2), "revoked token accepted")
        self.assertFalse(store.revoke(token2))
        self.assertIsNone(store.validate("forged-token-value"))
        self.assertIsNone(store.validate(None))

    def test_revoke_actor_and_prune(self):
        clock = FakeClock()
        store = TokenStore(clock=clock)
        a = store.issue("Ada", ttl_seconds=10)
        b = store.issue("Ada", ttl_seconds=1000)
        c = store.issue("Tunde", ttl_seconds=1000)
        self.assertEqual(store.revoke_actor("Ada"), 2)
        self.assertIsNone(store.validate(a))
        self.assertIsNone(store.validate(b))
        self.assertIsNotNone(store.validate(c))
        clock.now += 2000
        self.assertEqual(store.prune_expired(), 3)


class SigningTest(unittest.TestCase):
    def setUp(self):
        self.key = generate_key()
        self.event = {"event_id": "e1", "origin_node": "node-a",
                      "sync_seq": 1, "operation": "BookHaircut",
                      "effect": {"kind": "create", "entity": "Booking"}}

    def test_event_roundtrip_and_forgery_rejected(self):
        signed = sign_event(self.event, self.key)
        self.assertTrue(verify_event(signed, self.key))
        forged = dict(signed, operation="Pay")
        self.assertFalse(verify_event(forged, self.key),
                         "tampered event accepted")
        self.assertFalse(verify_event(signed, generate_key()),
                         "wrong key accepted")
        self.assertFalse(verify_event(self.event, self.key),
                         "unsigned event accepted")
        self.assertFalse(verify_event(dict(signed, signature="00"),
                                      self.key))
        self.assertFalse(verify_event("not-a-dict", self.key))
        self.assertFalse(verify_event(signed, None))

    def test_manifest_tamper_rejected(self):
        manifest = {"name": "booking", "version": "1.0.0",
                    "provenance": {"content_hash": "abc"}}
        signed = sign_manifest(manifest, self.key)
        self.assertTrue(verify_manifest(signed, self.key))
        tampered = dict(signed, version="9.9.9")
        self.assertFalse(verify_manifest(tampered, self.key),
                         "tampered signed module accepted")

    def test_load_key_env_and_file(self):
        key = generate_key()
        os.environ["WHOLE_TEST_KEY"] = key.hex()
        try:
            self.assertEqual(load_key("WHOLE_TEST_KEY"), key)
        finally:
            del os.environ["WHOLE_TEST_KEY"]
        self.assertIsNone(load_key("WHOLE_TEST_KEY_MISSING_XYZ"))
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "key")
            with open(path, "w") as f:
                f.write(key.hex())
            os.chmod(path, 0o644)
            with self.assertRaises(PermissionError):
                load_key("WHOLE_TEST_KEY_MISSING_XYZ", key_file=path)
            os.chmod(path, 0o600)
            self.assertEqual(
                load_key("WHOLE_TEST_KEY_MISSING_XYZ", key_file=path), key)


class SandboxTest(unittest.TestCase):
    def test_safe_join_allows_inside_rejects_escape(self):
        with tempfile.TemporaryDirectory() as tmp:
            inside = safe_join(tmp, "examples", "app.whole")
            self.assertTrue(str(inside).startswith(
                os.path.realpath(tmp)))
            for escape in (("../secret",), ("a", "../../secret"),
                           ("/etc/passwd",)):
                with self.assertRaises(ValueError, msg=str(escape)):
                    safe_join(tmp, *escape)

    def test_symlink_escape_rejected(self):
        with tempfile.TemporaryDirectory() as tmp, \
                tempfile.TemporaryDirectory() as outside:
            link = os.path.join(tmp, "link")
            try:
                os.symlink(outside, link)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable")
            with self.assertRaises(ValueError):
                safe_join(tmp, "link", "secret.txt")


class RateLimitTest(unittest.TestCase):
    def test_limit_and_recovery(self):
        clock = FakeClock()
        limiter = RateLimiter(max_requests=3, window_seconds=60,
                              clock=clock)
        for _ in range(3):
            allowed, _retry = limiter.allow("ip1")
            self.assertTrue(allowed)
        allowed, retry = limiter.allow("ip1")
        self.assertFalse(allowed)
        self.assertGreater(retry, 0)
        self.assertTrue(limiter.allow("ip2")[0], "buckets must be per-key")
        clock.now += 61
        self.assertTrue(limiter.allow("ip1")[0])


class HeadersTest(unittest.TestCase):
    def test_headers_present(self):
        for headers in (SECURE_HEADERS, APP_HEADERS):
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
            self.assertEqual(headers["X-Frame-Options"], "DENY")
            self.assertIn("frame-ancestors 'none'",
                          headers["Content-Security-Policy"])


if __name__ == "__main__":
    unittest.main()
