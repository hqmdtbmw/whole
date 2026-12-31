import json
import os
import sys
import tempfile
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole.hosted import (HostedError, make_hosted_server,
                          registry_install_http, registry_list_http,
                          sync_via_http)
from whole.parser import parse
from whole.runtime import WholeRuntime
from whole.sync import SyncNode

ROOT = os.path.join(os.path.dirname(__file__), "..")
REGISTRY = os.path.join(ROOT, "registry")


def load_barbershop():
    with open(os.path.join(ROOT, "examples", "barbershop.whole"),
              encoding="utf-8") as f:
        return parse(f.read())


GRAPH = load_barbershop()


def book(node, barber="Ada", slot="10:00"):
    result = node.execute(
        "BookHaircut", actor="Customer",
        inputs={"barber": barber, "service": "Cut", "slot": slot})
    assert result["ok"], result
    return result


class HostedSyncTest(unittest.TestCase):
    def setUp(self):
        self.server = make_hosted_server(
            GRAPH, auth_token="peer-secret", registry_dir=REGISTRY,
            node_id="node-hosted").start()
        self.client = SyncNode(WholeRuntime(GRAPH), node_id="node-client")

    def tearDown(self):
        self.client.close()
        self.server.stop()

    def test_two_node_convergence_over_http_both_ways(self):
        book(self.server.node, slot="10:00")
        report = sync_via_http(self.client, self.server.url,
                               auth_token="peer-secret")
        self.assertTrue(report["converged"], report)
        self.assertEqual(self.client.state_hash(),
                         self.server.node.state_hash())
        self.assertEqual(len(self.client.records("Booking")), 1)

        book(self.client, barber="Tunde", slot="11:00")
        report = sync_via_http(self.client, self.server.url,
                               auth_token="peer-secret")
        self.assertTrue(report["converged"], report)
        self.assertEqual(len(self.server.node.records("Booking")), 2)

        # Idempotent: a third sync moves nothing.
        report = sync_via_http(self.client, self.server.url,
                               auth_token="peer-secret")
        self.assertTrue(report["converged"], report)
        self.assertEqual(report["pulled"]["applied"], 0)

    def test_auth_required_except_health(self):
        with urllib.request.urlopen(self.server.url + "/health",
                                    timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertTrue(json.loads(resp.read())["ok"])
        with self.assertRaises(HostedError) as ctx:
            sync_via_http(self.client, self.server.url)  # no token
        self.assertEqual(ctx.exception.status, 401)
        with self.assertRaises(HostedError) as ctx:
            sync_via_http(self.client, self.server.url,
                          auth_token="wrong")
        self.assertEqual(ctx.exception.status, 401)

    def test_unknown_route_and_malformed_body(self):
        req = urllib.request.Request(
            self.server.url + "/nope",
            headers={"Authorization": "Bearer peer-secret"})
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(ctx.exception.code, 404)

        req = urllib.request.Request(
            self.server.url + "/sync/events", data=b"{not json",
            headers={"Authorization": "Bearer peer-secret",
                     "Content-Type": "application/json"}, method="POST")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(ctx.exception.code, 400)


class HostedRegistryTest(unittest.TestCase):
    def setUp(self):
        self.server = make_hosted_server(
            GRAPH, auth_token="peer-secret", registry_dir=REGISTRY,
            node_id="node-registry").start()

    def tearDown(self):
        self.server.stop()

    def test_list_and_install_over_http(self):
        modules = registry_list_http(self.server.url,
                                     auth_token="peer-secret")
        names = {m["name"] for m in modules}
        self.assertTrue({"booking", "payments"} <= names, names)
        with tempfile.TemporaryDirectory() as dest:
            installed = registry_install_http(
                self.server.url, "booking", dest, auth_token="peer-secret")
            self.assertTrue(os.path.isfile(
                os.path.join(installed, "fragment.whole")))
            self.assertTrue(os.path.isfile(
                os.path.join(installed, "manifest.json")))
            # Re-install identical bytes is a no-op, not an error.
            again = registry_install_http(
                self.server.url, "booking", dest, auth_token="peer-secret")
            self.assertEqual(installed, again)

    def test_registry_requires_auth_and_known_name(self):
        with self.assertRaises(HostedError) as ctx:
            registry_list_http(self.server.url)
        self.assertEqual(ctx.exception.status, 401)
        with tempfile.TemporaryDirectory() as dest:
            with self.assertRaises(HostedError) as ctx:
                registry_install_http(self.server.url, "nope", dest,
                                      auth_token="peer-secret")
            self.assertEqual(ctx.exception.status, 404)


if __name__ == "__main__":
    unittest.main()
