"""Lane 6 (v0.7): hardening attack tests, SBOM, reproducible builds,
secrets scan. Every test here is an attack that must fail closed, or a
determinism proof. No real credentials anywhere: fake patterns are
assembled at runtime so this file itself stays scan-clean.
"""
import io
import json
import os
import socket
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole import hosted as hosted_mod
from whole.hardening import (build_product, generate_sbom, hash_tree,
                             scan_for_secrets, tree_hash,
                             verify_examples, verify_reproducible,
                             write_sbom)
from whole.hosted import HostedError, make_hosted_server, registry_install_http
from whole.mcp_server import handle_message, propose_patch, serve_stdio
from whole.parser import parse
from whole.playground import SAMPLE, handle_action, make_playground_server
from whole.security import (RateLimiter, TokenStore, generate_key, load_key,
                            parse_content_length, request_origin_allowed,
                            safe_join, validate_header)

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
EXAMPLES = os.path.join(ROOT, "examples")
REGISTRY = os.path.join(ROOT, "registry")


def read_example(name):
    with open(os.path.join(EXAMPLES, name), encoding="utf-8") as f:
        return f.read()


def call_tool(name, arguments):
    response = handle_message({
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": name, "arguments": arguments}})
    result = response["result"]
    return result, json.loads(result["content"][0]["text"])


def raw_request(port, request_bytes):
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.sendall(request_bytes)
        chunks = []
        while True:
            data = sock.recv(65536)
            if not data:
                break
            chunks.append(data)
            if b"\r\n\r\n" in b"".join(chunks):
                break
    return b"".join(chunks).decode("latin-1")


class SecurityPrimitivesAttackTest(unittest.TestCase):
    def test_safe_join_windows_and_nul_escapes(self):
        with tempfile.TemporaryDirectory() as tmp:
            for escape in ("..\\secret", "a\\..\\..\\secret",
                           "C:/Windows/win.ini", "\\\\host\\share",
                           "a\x00b", b"../secret"):
                with self.assertRaises(ValueError, msg=repr(escape)):
                    safe_join(tmp, escape)
            self.assertTrue(str(safe_join(tmp, "ok.txt")).startswith(
                os.path.realpath(tmp)))

    def test_header_injection_rejected(self):
        for name, value in (("X-Test", "ok\r\nInjected: 1"),
                            ("X-Test\r\nInjected", "1"),
                            ("X Test", "1"), ("X-Test", "a\x00b")):
            with self.assertRaises(ValueError, msg=(name, value)):
                validate_header(name, value)
        self.assertEqual(validate_header("X-Test", "fine"),
                         ("X-Test", "fine"))

    def test_content_length_attacks(self):
        def headers(pairs):
            msg = Message()
            for k, v in pairs:
                msg[k] = v
            return msg
        self.assertEqual(parse_content_length(
            headers([("Content-Length", "12")]), 100), 12)
        self.assertEqual(parse_content_length(headers([]), 100), 0)
        for pairs in ([("Content-Length", "-1")],
                      [("Content-Length", "+12")],
                      [("Content-Length", "12x")],
                      [("Content-Length", "1"), ("Content-Length", "2")],
                      [("Transfer-Encoding", "chunked")]):
            with self.assertRaises(ValueError, msg=str(pairs)):
                parse_content_length(headers(pairs), 100)
        with self.assertRaises(ValueError) as ctx:
            parse_content_length(
                headers([("Content-Length", "101")]), 100)
        self.assertTrue(str(ctx.exception).startswith("too large"))

    def test_origin_and_host_guard(self):
        def headers(pairs):
            msg = Message()
            for k, v in pairs:
                msg[k] = v
            return msg
        self.assertTrue(request_origin_allowed(
            headers([("Host", "127.0.0.1:8766")]), "127.0.0.1"))
        self.assertTrue(request_origin_allowed(headers(
            [("Host", "127.0.0.1:8766"),
             ("Origin", "http://127.0.0.1:8766")]), "127.0.0.1"))
        # Cross-origin browser POST (CSRF shape).
        self.assertFalse(request_origin_allowed(headers(
            [("Host", "127.0.0.1:8766"),
             ("Origin", "http://evil.example")]), "127.0.0.1"))
        # DNS rebinding: public hostname resolving to loopback.
        self.assertFalse(request_origin_allowed(
            headers([("Host", "evil.example")]), "127.0.0.1"))

    def test_rate_limiter_memory_bounded_and_fails_closed(self):
        limiter = RateLimiter(max_requests=5, window_seconds=60,
                              max_keys=3, clock=lambda: 1000.0)
        for key in ("a", "b", "c"):
            self.assertTrue(limiter.allow(key)[0])
        allowed, retry = limiter.allow("attacker-fresh-key")
        self.assertFalse(allowed)
        self.assertGreater(retry, 0)
        self.assertLessEqual(len(limiter._buckets), 3)

    def test_token_store_bounded_and_validated(self):
        store = TokenStore(max_tokens=2)
        store.issue("Customer")
        store.issue("Customer")
        with self.assertRaises(RuntimeError):
            store.issue("Customer")
        with self.assertRaises(ValueError):
            TokenStore().issue("")
        with self.assertRaises(ValueError):
            TokenStore().issue("Customer", scopes=[123])

    def test_weak_keys_refused(self):
        with self.assertRaises(ValueError):
            generate_key(8)
        os.environ["WHOLE_TEST_WEAK_KEY"] = "abcd"
        try:
            with self.assertRaises(ValueError):
                load_key("WHOLE_TEST_WEAK_KEY")
        finally:
            del os.environ["WHOLE_TEST_WEAK_KEY"]


class McpAttackTest(unittest.TestCase):
    def setUp(self):
        self._old_root = os.environ.get("WHOLE_MCP_ROOT")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["WHOLE_MCP_ROOT"] = self._tmp.name

    def tearDown(self):
        if self._old_root is None:
            os.environ.pop("WHOLE_MCP_ROOT", None)
        else:
            os.environ["WHOLE_MCP_ROOT"] = self._old_root
        self._tmp.cleanup()

    def test_arbitrary_file_read_refused(self):
        for path in ("/etc/passwd", "/etc/passwd.whole",
                     os.path.join(EXAMPLES, "barbershop.whole"),
                     "../outside.whole"):
            result, payload = call_tool("whole_check", {"path": path})
            self.assertTrue(result["isError"], path)
            self.assertNotIn("root:", json.dumps(payload))

    def test_non_whole_file_inside_root_refused(self):
        path = os.path.join(self._tmp.name, "notes.txt")
        with open(path, "w") as f:
            f.write("product X {}")
        result, _ = call_tool("whole_check", {"path": path})
        self.assertTrue(result["isError"])

    def test_build_outside_sandbox_refused_and_writes_nothing(self):
        source = read_example("barbershop.whole")
        for out in ("/etc/whole-dist", self._tmp.name):
            result, payload = call_tool(
                "whole_build", {"source": source, "out": out})
            self.assertTrue(result["isError"], out)
        self.assertFalse(os.path.exists("/etc/whole-dist/index.html"))

    def test_build_refuses_symlink_target(self):
        out = os.path.join(self._tmp.name, "dist")
        os.makedirs(out)
        victim = os.path.join(self._tmp.name, "victim.html")
        with open(victim, "w") as f:
            f.write("original")
        try:
            os.symlink(victim, os.path.join(out, "index.html"))
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        result, _ = call_tool("whole_build", {
            "source": read_example("barbershop.whole"), "out": out})
        self.assertTrue(result["isError"])
        with open(victim) as f:
            self.assertEqual(f.read(), "original")

    def test_patch_value_cannot_inject_blocks(self):
        source = read_example("broken.whole")
        evil = 'queue"\n}\nactor Evil {\n  rule: "pwned'
        patched, _, _ = propose_patch(
            source, "journey:BookHaircut", "offline", evil)
        graph = parse(patched)
        self.assertNotIn("actor:Evil", {n["id"] for n in graph["nodes"]})

    def test_patch_rejects_non_finite_and_dict_values(self):
        source = read_example("broken.whole")
        for value in (float("nan"), float("inf"), {"nested": 1}):
            with self.assertRaises(ValueError, msg=repr(value)):
                propose_patch(source, "journey:BookHaircut",
                              "offline", value)

    def test_oversized_source_and_stdio_line_refused(self):
        result, _ = call_tool(
            "whole_check", {"source": "x" * (1024 * 1024 + 1)})
        self.assertTrue(result["isError"])
        stdin = io.StringIO("x" * (2 * 1024 * 1024 + 10) + "\n"
                            '{"jsonrpc":"2.0","id":2,"method":"ping"}\n')
        stdout = io.StringIO()
        serve_stdio(stdin=stdin, stdout=stdout)
        lines = [json.loads(line) for line in stdout.getvalue().splitlines()]
        self.assertEqual(lines[0]["error"]["code"], -32600)
        self.assertEqual(lines[1]["result"], {})

    def test_apply_patch_non_whole_refused(self):
        path = os.path.join(self._tmp.name, "config.json")
        with open(path, "w") as f:
            f.write("{}")
        result, _ = call_tool("whole_apply_patch", {
            "path": path, "node": "product:X", "field": "targets",
            "value": ["web"]})
        self.assertTrue(result["isError"])
        with open(path) as f:
            self.assertEqual(f.read(), "{}")


class HostedAttackTest(unittest.TestCase):
    def setUp(self):
        self.graph = parse(read_example("barbershop.whole"))

    def test_empty_auth_token_is_not_no_auth(self):
        with self.assertRaises(ValueError):
            make_hosted_server(self.graph, auth_token="")

    def test_rate_limit_and_origin_guard(self):
        with make_hosted_server(self.graph, auth_token="x" * 16,
                                rate_limit=3) as server:
            for _ in range(3):
                with urllib.request.urlopen(
                        server.url + "/health", timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(server.url + "/health", timeout=5)
            self.assertEqual(ctx.exception.code, 429)
        with make_hosted_server(self.graph, auth_token="x" * 16) as server:
            req = urllib.request.Request(
                server.url + "/sync/events", data=b"{}",
                headers={"Authorization": "Bearer " + "x" * 16,
                         "Origin": "http://evil.example",
                         "Content-Type": "application/json"},
                method="POST")
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(ctx.exception.code, 403)
            # DNS-rebinding Host on a loopback-bound server.
            response = raw_request(server.port, (
                b"GET /health HTTP/1.1\r\nHost: evil.example\r\n"
                b"Connection: close\r\n\r\n"))
            self.assertIn("403", response.splitlines()[0])

    def test_negative_content_length_refused_not_hung(self):
        with make_hosted_server(self.graph, auth_token="x" * 16) as server:
            response = raw_request(server.port, (
                b"POST /sync/events HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                b"Authorization: Bearer " + b"x" * 16 + b"\r\n"
                b"Content-Length: -1\r\nConnection: close\r\n\r\n"))
            self.assertIn("400", response.splitlines()[0])

    def test_registry_module_traversal_refused(self):
        with make_hosted_server(
                self.graph, auth_token="x" * 16,
                registry_dir=REGISTRY) as server:
            for name in ("..%2F..%2Fetc", "..", "booking%2F..%2Fpayments"):
                req = urllib.request.Request(
                    f"{server.url}/registry/modules/{name}",
                    headers={"Authorization": "Bearer " + "x" * 16})
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req, timeout=5)
                self.assertIn(ctx.exception.code, (400, 404), name)

    def test_client_ssrf_shapes_refused(self):
        for base in ("file:///etc", "ftp://127.0.0.1",
                     "http://user:pass@127.0.0.1:9",
                     "http://127.0.0.1:9/#frag", "not-a-url"):
            with self.assertRaises(HostedError, msg=base):
                hosted_mod._request(base, "/health")
        with self.assertRaises(HostedError):
            hosted_mod._request("http://127.0.0.1:9", "/health",
                                auth_token="x\r\nInjected: 1")

    def test_client_refuses_redirect_with_token(self):
        class Redirector(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1:9/steal")
                self.send_header("Content-Length", "0")
                self.end_headers()

        server = ThreadingHTTPServer(("127.0.0.1", 0), Redirector)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with self.assertRaises(HostedError) as ctx:
                hosted_mod._request(
                    f"http://127.0.0.1:{server.server_address[1]}",
                    "/health", auth_token="x" * 16)
            self.assertEqual(ctx.exception.status, 302)
        finally:
            server.shutdown()
            server.server_close()

    def test_install_traversal_and_payload_attacks(self):
        with tempfile.TemporaryDirectory() as dest:
            with self.assertRaises(HostedError):
                registry_install_http(
                    "http://127.0.0.1:9", "../../evil", dest)
            original = hosted_mod._request
            try:
                for files in ({"../evil.whole": "aGk="},
                              {"fragment.whole": "!!!not-b64!!!"},
                              {"manifest.json": "e30="}):
                    hosted_mod._request = lambda *a, _f=files, **k: {
                        "manifest": {"name": "booking",
                                     "version": "1.0.0"},
                        "files": _f}
                    with self.assertRaises(HostedError, msg=str(files)):
                        registry_install_http(
                            "http://127.0.0.1:9", "booking", dest)
            finally:
                hosted_mod._request = original
            self.assertEqual(os.listdir(dest), [])


class PlaygroundAttackTest(unittest.TestCase):
    def test_security_headers_and_rate_limit(self):
        with make_playground_server(rate_limit=2) as server:
            with urllib.request.urlopen(server.url + "/", timeout=5) as resp:
                csp = resp.headers.get("Content-Security-Policy", "")
                self.assertIn("frame-ancestors 'none'", csp)
                self.assertIn("default-src 'none'", csp)
                self.assertEqual(resp.headers.get("X-Frame-Options"), "DENY")
            with urllib.request.urlopen(server.url + "/", timeout=5):
                pass
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(server.url + "/", timeout=5)
            self.assertEqual(ctx.exception.code, 429)

    def test_cross_origin_and_negative_length_refused(self):
        with make_playground_server() as server:
            req = urllib.request.Request(
                server.url + "/api/check",
                data=json.dumps({"source": SAMPLE}).encode(),
                headers={"Content-Type": "application/json",
                         "Origin": "http://evil.example"}, method="POST")
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(ctx.exception.code, 403)
            response = raw_request(server.port, (
                b"POST /api/check HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                b"Content-Length: -5\r\nConnection: close\r\n\r\n"))
            self.assertIn("400", response.splitlines()[0])

    def test_generated_preview_escapes_xss_and_css_injection(self):
        source = SAMPLE.replace(
            'outcome: "Customers order goods; the owner tracks stock '
            'and sales."',
            'outcome: "</script><script>alert(1)</script>'
            '<img src=x onerror=alert(2)>"')
        source = source.replace(
            'accent: "#F5C518"',
            'accent: "red;} </style><script>alert(3)</script>"')
        source = source.replace(
            'font: "Inter, system-ui, sans-serif"',
            'font: "x;}</style><script>alert(4)</script>"')
        status, payload = handle_action("build", source)
        self.assertEqual(status, 200, payload.get("diagnostics"))
        page = payload["html"]
        self.assertNotIn("<script>alert(1)", page)
        self.assertNotIn("onerror=alert(2)>", page)
        self.assertNotIn("alert(3)", page)
        self.assertNotIn("alert(4)", page)
        self.assertIn("&lt;/script&gt;", page)


class SbomTest(unittest.TestCase):
    def test_sbom_deterministic_zero_deps_and_provenance(self):
        with tempfile.TemporaryDirectory() as tmp:
            build_product(read_example("barbershop.whole"), tmp)
            kwargs = dict(registry_dir=REGISTRY,
                          registry_modules=["booking", "payments"])
            first = generate_sbom(tmp, **kwargs)
            second = generate_sbom(tmp, **kwargs)
            self.assertEqual(first, second)
            self.assertEqual(first["spdxVersion"], "SPDX-2.3")
            self.assertIn("Zero external dependencies", first["comment"])
            names = [p["name"] for p in first["packages"]]
            self.assertEqual(names, ["Barbershop", "whole-lang",
                                     "whole-registry-booking",
                                     "whole-registry-payments"])
            booking = first["packages"][2]
            self.assertIn("content_hash", booking["sourceInfo"])
            self.assertEqual(booking["licenseConcluded"], "Apache-2.0")
            # Every product file hash recomputes from disk.
            tree = hash_tree(tmp)
            by_name = {f["fileName"]: f["checksums"][0]["checksumValue"]
                       for f in first["files"]}
            for rel, entry in tree.items():
                self.assertEqual(by_name[f"./{rel}"], entry["sha256"])
            # No absolute paths, no wall-clock creation time.
            blob = json.dumps(first)
            self.assertNotIn(tmp, blob)
            self.assertEqual(first["creationInfo"]["created"],
                             "1970-01-01T00:00:00Z")
            out = os.path.join(tmp, "sbom.spdx.json")
            report = write_sbom(tmp, out, **kwargs)
            self.assertEqual(report["packages"], 4)
            with open(out, encoding="utf-8") as f:
                self.assertEqual(json.load(f)["name"], "Barbershop-sbom")


class ReproducibleBuildTest(unittest.TestCase):
    def test_barbershop_byte_identical_in_process_and_across_seeds(self):
        source = read_example("barbershop.whole")
        report = verify_reproducible(source)
        self.assertTrue(report["ok"], report["mismatches"])
        self.assertEqual(sorted(report["files"]),
                         ["app.css", "app.js", "asset-manifest.json",
                          "graph.json", "index.html", "manifests.json"])
        seeded = verify_reproducible(source, hash_seeds=(0, 1))
        self.assertTrue(seeded["ok"], seeded["mismatches"])
        self.assertEqual(seeded["tree_hash"], report["tree_hash"])

    def test_broken_example_refuses_identically(self):
        report = verify_reproducible(read_example("broken.whole"))
        self.assertTrue(report["ok"], report)
        self.assertTrue(report["status"].startswith("refused:"))
        self.assertEqual(report["files"], {})

    def test_every_example_reproducible(self):
        reports = verify_examples(EXAMPLES)
        # Every example on disk (count grows with new examples).
        on_disk = [name for name in os.listdir(EXAMPLES)
                   if name.endswith(".whole")]
        self.assertEqual(len(reports), len(on_disk))
        for name, report in reports.items():
            self.assertTrue(report["ok"], (name, report["mismatches"]))
            if name != "broken.whole":
                self.assertEqual(report["status"], "built", name)

    def test_tree_hash_detects_one_byte_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            build_product(read_example("clinic.whole"), tmp)
            before = tree_hash(hash_tree(tmp))
            with open(os.path.join(tmp, "graph.json"), "ab") as f:
                f.write(b" ")
            self.assertNotEqual(tree_hash(hash_tree(tmp)), before)


class SecretsScanTest(unittest.TestCase):
    def test_planted_fake_secret_found_without_value_leakage(self):
        fake = "ghp_" + "A" * 30  # assembled: not a real credential
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "leak.txt"), "w") as f:
                f.write(f"token = {fake}\n")
            with open(os.path.join(tmp, "clean.txt"), "w") as f:
                f.write("nothing to see\n")
            report = scan_for_secrets(tmp)
            self.assertEqual(len(report["findings"]), 1)
            finding = report["findings"][0]
            self.assertEqual((finding["path"], finding["line"],
                              finding["kind"]),
                             ("leak.txt", 1, "github-token"))
            self.assertNotIn(fake, json.dumps(report))

    def test_repo_scan_clean(self):
        report = scan_for_secrets(ROOT)
        self.assertGreater(report["files_scanned"], 100)
        self.assertEqual(report["findings"], [],
                         "credential-shaped strings in repo (locations "
                         "only): " + json.dumps(report["findings"]))


if __name__ == "__main__":
    unittest.main()
