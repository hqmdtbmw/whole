"""Lane 2 (v1.0.0-rc2): compatibility behaviour.

Behaviour-carrying imports (SQL CHECK/DEFAULT/FK actions, GraphQL
directives, proto field numbers/reserved, OpenAPI security schemes),
the legacy HTTP runtime against a localhost mock (consent before any
call, idempotency, rollback on failure, complete audit), and
exporter conformance round-trips with documented losses.
Local only: the mock binds 127.0.0.1 on an ephemeral port.
"""
import copy
import json
import os
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from whole import interchange as ix
from whole import interchange_behaviour as bx
from whole import legacy_runtime as lr
from whole.checker import check
from whole.interop import import_openapi
from whole.parser import parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def checker_errors(source):
    return [d for d in check(parse(source)) if d["severity"] == "error"]


def entities_of(graph):
    return {n["name"]: n for n in graph["nodes"] if n["kind"] == "entity"}


def nodes_of(graph, kind):
    return {n["name"]: n for n in graph["nodes"] if n["kind"] == kind}


def codes(result):
    return [d["code"] for d in result["diagnostics"]]


SQL = """
CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT NOT NULL);
CREATE TABLE posts (
  id INTEGER PRIMARY KEY,
  author_id INTEGER NOT NULL REFERENCES users(id)
    ON DELETE CASCADE ON UPDATE RESTRICT,
  qty INTEGER CHECK (qty >= 0),
  price NUMERIC(10, 2) CHECK (price BETWEEN 1 AND 999),
  title TEXT CHECK (length(title) >= 3),
  status TEXT DEFAULT 'draft'
    CHECK (status IN ('draft', 'published', 'archived')),
  created_at TIMESTAMP DEFAULT now(),
  starts_at TIMESTAMP,
  ends_at TIMESTAMP,
  CHECK (ends_at > starts_at),
  CHECK (qty * price < 10000)
);
CREATE TABLE comments (
  id INTEGER PRIMARY KEY,
  post_id INTEGER NOT NULL,
  body TEXT DEFAULT 'pending review',
  FOREIGN KEY (post_id) REFERENCES posts(id) ON DELETE SET NULL
);
"""


class TestSqlBehaviour(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = bx.import_sql_behaviour(SQL)

    def test_checks_become_invariants_and_nonneg(self):
        result = self.result
        self.assertEqual(checker_errors(result["source"]), [])
        post = entities_of(result["graph"])["Post"]
        invariants = post["fields"]["invariant"]
        self.assertIn("qty is at least 0 (CHECK constraint, imported)",
                      invariants)
        self.assertIn("price is between 1 and 999 inclusive "
                      "(CHECK constraint, imported)", invariants)
        self.assertIn("ends_at is greater than starts_at "
                      "(CHECK constraint, imported)", invariants)
        self.assertIn("title length is at least 3 characters "
                      "(CHECK constraint, imported)", invariants)
        self.assertIn("nonneg", post["field_modifiers"]["qty"])
        self.assertIn("nonneg", post["field_modifiers"]["price"])
        # status IN list still drives the lifecycle (rc1 behaviour)
        self.assertEqual(post["fields"]["lifecycle"],
                         ["draft", "published", "archived"])
        checks = result["behaviour"]["checks"]["posts"]
        self.assertEqual(len(checks), 6)
        self.assertTrue(all(c["understood"] for c in checks
                            if "qty * price" not in c["expression"]))

    def test_ununderstood_check_warns_never_silent(self):
        self.assertIn("BX001", codes(self.result))
        post = entities_of(self.result["graph"])["Post"]
        self.assertTrue(any("qty * price < 10000" in inv
                            for inv in post["fields"]["invariant"]))
        # the rc1 IX005 'dropped' warning is gone: it is carried now
        self.assertNotIn("IX005", codes(self.result))

    def test_defaults_and_fk_actions(self):
        result = self.result
        self.assertEqual(result["behaviour"]["defaults"]["posts"]
                         ["status"], "'draft'")
        self.assertEqual(result["behaviour"]["defaults"]["comments"]
                         ["body"], "'pending review'")
        post = entities_of(result["graph"])["Post"]
        self.assertTrue(any("status defaults to 'draft'" in inv
                            for inv in post["fields"]["invariant"]))
        self.assertTrue(any("ON DELETE CASCADE" in inv
                            for inv in post["fields"]["invariant"]))
        self.assertTrue(any("ON UPDATE RESTRICT" in inv
                            for inv in post["fields"]["invariant"]))
        comment = entities_of(result["graph"])["Comment"]
        self.assertTrue(any("ON DELETE SET NULL" in inv
                            for inv in comment["fields"]["invariant"]))
        fks = {(f["table"], f["column"]): f
               for f in result["behaviour"]["foreign_keys"]}
        self.assertEqual(fks[("posts", "author_id")]["on_delete"],
                         "cascade")
        self.assertEqual(fks[("comments", "post_id")]["on_delete"],
                         "set null")
        # function default + NOT NULL/SET NULL conflict both warn
        self.assertIn("BX003", codes(result))   # DEFAULT now()
        self.assertIn("BX004", codes(result))   # post_id conflict

    def test_malformed_still_structured(self):
        result = bx.import_sql_behaviour("SELECT 1;")
        self.assertEqual(result["source"], "")
        self.assertIn("behaviour", result)


GRAPHQL = """
directive @auth(role: String) on FIELD_DEFINITION | OBJECT
directive @tag(name: String) on FIELD_DEFINITION
type Pet @key(fields: "id") {
  id: ID!
  name: String @deprecated(reason: "use title")
  email: String @pii
  owner: String @external
  greeting: String @requires(fields: "name")
}
type Query { pets: [Pet!]! @auth(role: "admin") }
type Mutation {
  chargePet(id: ID!): Pet @consent @experimental(level: 2)
}
"""


class TestGraphqlBehaviour(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = bx.import_graphql_behaviour(GRAPHQL)

    def test_directives_map_to_nodes(self):
        result = self.result
        self.assertEqual(checker_errors(result["source"]), [])
        policies = nodes_of(result["graph"], "policy")
        self.assertIn("GraphqlAuthPolicy", policies)
        self.assertIn("@auth(role: 'admin') on Query.pets",
                      policies["GraphqlAuthPolicy"]["fields"]["rule"])
        self.assertIn("DeprecatedGraphqlFields", policies)
        self.assertIn("Pet.name", policies["DeprecatedGraphqlFields"]
                      ["fields"]["rule"])
        consents = nodes_of(result["graph"], "consent")
        self.assertIn("GraphqlConsent", consents)
        self.assertEqual(consents["GraphqlConsent"]["fields"]
                         ["operations"], ["ChargePet"])
        unknowns = nodes_of(result["graph"], "unknown")
        self.assertIn("GraphqlFederationBehaviour", unknowns)
        self.assertIn("GraphqlDirectiveExperimental", unknowns)
        for code in ("BX010", "BX012", "BX013", "BX014"):
            self.assertIn(code, codes(result))

    def test_field_level_invariants(self):
        pet = entities_of(self.result["graph"])["Pet"]
        invariants = pet["fields"]["invariant"]
        self.assertTrue(any("name is deprecated" in inv
                            for inv in invariants))
        self.assertTrue(any("email needs consent/privacy" in inv
                            for inv in invariants))
        self.assertTrue(any("@key" in inv for inv in invariants))
        behaviour = self.result["behaviour"]
        self.assertEqual(behaviour["directive_definitions"]["auth"],
                         ["FIELD_DEFINITION", "OBJECT"])
        self.assertTrue(any("@external" in d
                            for d in behaviour["federation"]))

    def test_plain_sdl_adds_nothing(self):
        result = bx.import_graphql_behaviour(
            "type Pet { id: ID! } type Query { pets: [Pet!]! }")
        self.assertEqual(checker_errors(result["source"]), [])
        self.assertNotIn("GraphqlAuthPolicy", result["source"])
        self.assertEqual(result["behaviour"]["directives"], [])


PROTO = """
syntax = "proto3";
package shop.v1;
enum OrderStatus { PLACED = 0; SHIPPED = 1; reserved 2;
                   reserved "OLD_STATUS"; }
message Order {
  string id = 1;
  double total = 2 [deprecated = true];
  OrderStatus status = 3;
  reserved 4, 9 to 11;
  reserved "legacy_code";
  oneof contact { string email = 6; string phone = 7; }
  repeated string tags = 8;
  map<string, string> labels = 12;
}
message CreateOrderRequest { double total = 1; }
service Orders {
  rpc CreateOrder(CreateOrderRequest) returns (Order);
}
"""


class TestProtoBehaviour(unittest.TestCase):
    def test_manifest_preserves_wire_identity(self):
        result = bx.import_protobuf_behaviour(PROTO)
        self.assertEqual(checker_errors(result["source"]), [])
        manifest = result["behaviour"]["proto_manifest"]
        self.assertEqual(manifest["package"], "shop.v1")
        order = manifest["messages"]["Order"]
        self.assertEqual(
            [(f["name"], f["number"]) for f in order["fields"]],
            [("id", 1), ("total", 2), ("status", 3), ("email", 6),
             ("phone", 7), ("tags", 8), ("labels", 12)])
        self.assertEqual(order["reserved"],
                         [{"start": 4, "end": 4},
                          {"start": 9, "end": 11}])
        self.assertEqual(order["reserved_names"], ["legacy_code"])
        self.assertEqual(order["fields"][1]["options"],
                         {"deprecated": "true"})
        self.assertEqual(order["fields"][3]["oneof"], "contact")
        self.assertEqual(manifest["enums"]["OrderStatus"]["reserved"],
                         [{"start": 2, "end": 2}])
        # manifest is plain JSON data (storable beside the graph)
        json.dumps(manifest)

    def test_round_trip_export_restores_numbers_and_reserved(self):
        result = bx.import_protobuf_behaviour(PROTO)
        manifest = result["behaviour"]["proto_manifest"]
        exported = bx.export_proto(result["graph"], manifest)
        self.assertIn("reserved 9 to 11;", exported["proto"])
        self.assertIn('reserved "legacy_code";', exported["proto"])
        self.assertIn("oneof contact {", exported["proto"])
        reparsed = bx.proto_manifest(exported["proto"])
        for name, spec in manifest["messages"].items():
            self.assertEqual(
                [(f["name"], f["number"], f["type"], f["oneof"])
                 for f in reparsed["messages"][name]["fields"]],
                [(f["name"], f["number"], f["type"], f["oneof"])
                 for f in spec["fields"]], name)
            self.assertEqual(reparsed["messages"][name]["reserved"],
                             spec["reserved"], name)
            self.assertEqual(
                reparsed["messages"][name]["reserved_names"],
                spec["reserved_names"], name)
        # rpc DTO message survives with a warning, not silently
        self.assertIn("CreateOrderRequest", reparsed["messages"])
        self.assertIn("BX025",
                      [d["code"] for d in exported["diagnostics"]])
        # and the exported proto re-imports as the same entity
        back = bx.import_protobuf_behaviour(exported["proto"])
        self.assertEqual(back["entities"], ["Order"])

    def test_wire_identity_violations_are_diagnostics(self):
        manifest = bx.proto_manifest(
            "message Bad { string a = 1; string b = 1; "
            "string c = 5; reserved 5; string d = 19000; }")
        found = [d["code"] for d in manifest["diagnostics"]]
        self.assertIn("BX021", found)   # duplicate number
        self.assertIn("BX023", found)   # reserved reuse
        self.assertIn("BX022", found)   # implementation band

    def test_export_without_manifest_warns_and_renumbers(self):
        result = bx.import_protobuf_behaviour(PROTO)
        exported = bx.export_proto(result["graph"])
        self.assertIn("BX024",
                      [d["code"] for d in exported["diagnostics"]])
        self.assertIn("string id = 1;", exported["proto"])


OPENAPI = {
    "openapi": "3.0.3",
    "info": {"title": "Shop", "version": "1"},
    "components": {
        "securitySchemes": {
            "oauth": {"type": "oauth2", "flows": {
                "authorizationCode": {
                    "authorizationUrl": "https://example.invalid/a",
                    "tokenUrl": "https://example.invalid/t",
                    "scopes": {"read": "read", "write": "write"}}}},
            "apiKey": {"type": "apiKey", "in": "header",
                       "name": "X-Api-Key"},
        },
        "schemas": {"Pet": {"type": "object", "properties": {
            "id": {"type": "integer"}, "name": {"type": "string"}}}},
    },
    "security": [{"oauth": ["read"]}],
    "paths": {
        "/pets": {
            "get": {"operationId": "ListPets",
                    "responses": {"200": {"description": "ok"}}},
            "post": {"operationId": "CreatePet",
                     "security": [{"oauth": ["write"]}],
                     "responses": {"200": {"description": "ok"}}},
        },
        "/health": {"get": {"operationId": "Health", "security": [],
                            "responses": {"200": {
                                "description": "ok"}}}},
    },
}


class TestOpenApiBehaviour(unittest.TestCase):
    def test_schemes_become_policy_and_consent(self):
        result = bx.import_openapi_behaviour(copy.deepcopy(OPENAPI))
        self.assertEqual(checker_errors(result["source"]), [])
        policies = nodes_of(result["graph"], "policy")
        self.assertIn("ApiSecurity", policies)
        rule = policies["ApiSecurity"]["fields"]["rule"]
        self.assertIn("oauth: oauth2", rule)
        self.assertIn("apiKey: apiKey in header named X-Api-Key", rule)
        consents = nodes_of(result["graph"], "consent")
        self.assertIn("ApiAccessConsent", consents)
        self.assertEqual(sorted(consents["ApiAccessConsent"]
                                ["fields"]["operations"]),
                         ["CreatePet", "ListPets"])
        self.assertIn("read, write", consents["ApiAccessConsent"]
                      ["fields"]["limits"])
        behaviour = result["behaviour"]
        self.assertEqual(behaviour["secured_operations"]["CreatePet"],
                         ["oauth"])
        self.assertEqual(behaviour["unauthenticated_operations"],
                         ["Health"])
        self.assertEqual(behaviour["scopes"]["oauth"],
                         ["read", "write"])
        for code in ("BX031", "BX032", "BX034"):
            self.assertIn(code, codes(result))

    def test_machine_only_scheme_gets_no_invented_consent(self):
        spec = copy.deepcopy(OPENAPI)
        del spec["components"]["securitySchemes"]["oauth"]
        spec["security"] = [{"apiKey": []}]
        spec["paths"]["/pets"]["post"]["security"] = [{"apiKey": []}]
        result = bx.import_openapi_behaviour(spec)
        self.assertEqual(checker_errors(result["source"]), [])
        self.assertIn("ApiSecurity",
                      nodes_of(result["graph"], "policy"))
        self.assertNotIn("ApiAccessConsent",
                         nodes_of(result["graph"], "consent"))

    def test_no_schemes_and_malformed(self):
        spec = copy.deepcopy(OPENAPI)
        del spec["components"]["securitySchemes"]
        del spec["security"]
        result = bx.import_openapi_behaviour(spec)
        self.assertIn("BX033", codes(result))
        bad = bx.import_openapi_behaviour({"openapi": "2.0"})
        self.assertEqual(bad["source"], "")
        self.assertIn("BX030", codes(bad))


# ---------------------------------------------------------------------------
# Legacy runtime against a localhost mock
# ---------------------------------------------------------------------------

class _MockLegacy(BaseHTTPRequestHandler):
    requests = []

    def log_message(self, *args):
        pass

    def _handle(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw) if raw else {}
        except ValueError:
            body = {"raw": raw.decode("utf-8", "replace")}
        type(self).requests.append({
            "method": self.command, "path": self.path, "body": body,
            "headers": dict(self.headers)})
        if self.path == "/slow":
            time.sleep(0.3)
        if self.path == "/charge" and \
                float(body.get("amount") or 0) > 100:
            status, payload = 500, {"error": "card declined upstream"}
        elif self.path in ("/broken", "/refund-broken"):
            status, payload = 500, {"error": "legacy exploded"}
        elif self.path == "/charge":
            status, payload = 201, {"charged": body.get("amount"),
                                    "receipt": "rcpt-1"}
        elif self.path == "/refund":
            status, payload = 200, {"refunded": body.get("amount")}
        else:
            status, payload = 200, {"ok": True, "path": self.path}
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = _handle
    do_POST = _handle


ADAPTER_SPEC = {
    "name": "LegacyBilling",
    "system": "BillingCo service",
    "protocol": "https",
    "endpoint": "https://billing.example.invalid/api",
    "auth": {"type": "api_key", "secret_ref": "env:WHOLE_TEST_KEY",
             "header": "X-Api-Key"},
    "actors": ["Customer", "Owner"],
    "permissions": {"billing_admin": "Owner",
                    "billing_user": "Customer"},
    "consent": {"actor": "Customer",
                "limits": "only the confirmed amount; revocable"},
    "audit": {"sink": "audit_log", "retain_days": 365},
    "entities": [{"name": "Invoice",
                  "fields": [{"name": "amount", "type": "Money"}]}],
    "operations": [{
        "name": "ChargeCard", "actor": "Customer",
        "permission": "billing:charge",
        "input": [{"name": "amount", "type": "Money"},
                  {"name": "card_token", "type": "Text"}],
        "effect": "create Invoice with status issued",
        "failure": "CardDeclined: offer another card or cash",
        "offline": "do not charge offline; queue and confirm",
        "consent": True, "idempotent": True, "timeout_ms": 5000,
        "http": {"method": "POST", "path": "/charge"},
        "rollback": {"operation": "RefundCharge"},
    }, {
        "name": "RefundCharge", "actor": "Customer",
        "permission": "billing:refund",
        "input": [{"name": "amount", "type": "Money"},
                  {"name": "card_token", "type": "Text"}],
        "effect": "record the refund against the legacy system",
        "failure": "RefundFailed: escalate to Owner",
        "offline": "queue the refund and confirm on reconnect",
        "consent": True, "idempotent": True, "timeout_ms": 5000,
        "http": {"method": "POST", "path": "/refund"},
        "rollback": {"method": "POST", "path": "/refund"},
    }, {
        "name": "GetInvoice", "actor": "Owner",
        "permission": "billing:read",
        "input": [{"name": "invoice_id", "type": "Id"}],
        "effect": "read Invoice records and return them",
        "failure": "NotFound: say so and offer search",
        "offline": "show last synced copy, marked stale",
        "timeout_ms": 3000,
        "http": {"method": "GET", "path": "/invoice"},
    }],
}


class TestLegacyRuntime(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _MockLegacy)
        cls.server.daemon_threads = True
        cls.thread = threading.Thread(target=cls.server.serve_forever,
                                      daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        _MockLegacy.requests = []
        os.environ["WHOLE_TEST_KEY"] = "test-secret-value"
        self.addCleanup(os.environ.pop, "WHOLE_TEST_KEY", None)
        self.sink = []
        self.runtime = lr.LegacyHttpRuntime(
            copy.deepcopy(ADAPTER_SPEC), base_url=self.base_url,
            audit_sink=self.sink.append)

    def paths(self):
        return [r["path"] for r in _MockLegacy.requests]

    def test_consent_denial_makes_no_http_call(self):
        result = self.runtime.call(
            "ChargeCard", "Customer",
            {"amount": 10, "card_token": "tok"}, consent_granted=False)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "consent_required")
        self.assertEqual(_MockLegacy.requests, [])
        self.assertEqual([e["outcome"] for e in self.runtime.audit_log],
                         ["refused"])

    def test_permission_and_validation_make_no_http_call(self):
        denied = self.runtime.call(
            "ChargeCard", "Owner", {"amount": 10, "card_token": "tok"},
            consent_granted=True)
        self.assertEqual(denied["error"]["code"], "permission_denied")
        invalid = self.runtime.call(
            "ChargeCard", "Customer",
            {"amount": "lots", "card_token": "tok"},
            consent_granted=True)
        self.assertEqual(invalid["error"]["code"], "validation_failed")
        unknown = self.runtime.call("Nope", "Customer", {})
        self.assertEqual(unknown["error"]["code"], "unknown_operation")
        self.assertEqual(_MockLegacy.requests, [])
        self.assertEqual(len(self.runtime.audit_log), 3)

    def test_success_auth_header_and_audit(self):
        result = self.runtime.call(
            "ChargeCard", "Customer",
            {"amount": 10, "card_token": "tok_secret"},
            consent_granted=True, idempotency_key="k1")
        self.assertTrue(result["ok"])
        self.assertEqual(result["http_status"], 201)
        self.assertEqual(result["result"]["receipt"], "rcpt-1")
        request = _MockLegacy.requests[0]
        self.assertEqual(request["headers"]["X-Api-Key"],
                         "test-secret-value")
        self.assertEqual(request["headers"]["Idempotency-Key"], "k1")
        self.assertEqual(request["headers"]["X-Whole-Actor"],
                         "Customer")
        audit_text = json.dumps(self.runtime.audit_log)
        self.assertNotIn("test-secret-value", audit_text)
        self.assertNotIn("tok_secret", audit_text)
        entry = self.runtime.audit_log[-1]
        self.assertEqual(entry["outcome"], "applied")
        self.assertEqual(entry["input_keys"], ["amount", "card_token"])
        self.assertTrue(entry["payload_hash"])
        self.assertEqual(self.sink, self.runtime.audit_log)

    def test_idempotent_replay_and_conflict_make_no_second_call(self):
        first = self.runtime.call(
            "ChargeCard", "Customer",
            {"amount": 10, "card_token": "tok"},
            consent_granted=True, idempotency_key="k2")
        replay = self.runtime.call(
            "ChargeCard", "Customer",
            {"amount": 10, "card_token": "tok"},
            consent_granted=True, idempotency_key="k2")
        self.assertTrue(replay["ok"])
        self.assertTrue(replay["idempotent_replay"])
        self.assertEqual(replay["result"], first["result"])
        conflict = self.runtime.call(
            "ChargeCard", "Customer",
            {"amount": 99, "card_token": "tok"},
            consent_granted=True, idempotency_key="k2")
        self.assertEqual(conflict["error"]["code"],
                         "idempotency_conflict")
        self.assertEqual(self.paths(), ["/charge"])
        self.assertEqual([e["outcome"] for e in self.runtime.audit_log],
                         ["applied", "replayed", "refused"])

    def test_failure_triggers_rollback_and_audit_is_complete(self):
        result = self.runtime.call(
            "ChargeCard", "Customer",
            {"amount": 999, "card_token": "tok"},
            consent_granted=True, idempotency_key="k3")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "legacy_call_failed")
        self.assertIn("CardDeclined", result["error"]["message"])
        self.assertEqual(self.paths(), ["/charge", "/refund"])
        rollback_request = _MockLegacy.requests[1]
        self.assertEqual(rollback_request["headers"]
                         ["Idempotency-Key"], "k3:rollback")
        self.assertEqual(rollback_request["body"]["amount"], 999)
        self.assertTrue(result["rollback"]["ok"])
        self.assertEqual(result["rollback"]["operation"],
                         "RefundCharge")
        self.assertEqual([e["outcome"] for e in self.runtime.audit_log],
                         ["failed", "rollback_applied"])
        self.assertEqual([e["phase"] for e in self.runtime.audit_log],
                         ["primary", "rollback"])
        # replaying the failed key does not re-charge or re-refund
        replay = self.runtime.call(
            "ChargeCard", "Customer",
            {"amount": 999, "card_token": "tok"},
            consent_granted=True, idempotency_key="k3")
        self.assertTrue(replay["idempotent_replay"])
        self.assertEqual(self.paths(), ["/charge", "/refund"])

    def test_rollback_failure_is_reported_not_hidden(self):
        spec = copy.deepcopy(ADAPTER_SPEC)
        spec["operations"][0]["rollback"] = {
            "method": "POST", "path": "/refund-broken"}
        runtime = lr.LegacyHttpRuntime(spec, base_url=self.base_url)
        result = runtime.call(
            "ChargeCard", "Customer",
            {"amount": 999, "card_token": "tok"},
            consent_granted=True, idempotency_key="k4")
        self.assertFalse(result["ok"])
        self.assertFalse(result["rollback"]["ok"])
        self.assertEqual([e["outcome"] for e in runtime.audit_log],
                         ["failed", "rollback_failed"])

    def test_read_operation_and_generated_key(self):
        result = self.runtime.call("GetInvoice", "Owner",
                                   {"invoice_id": "inv_1"})
        self.assertTrue(result["ok"])
        self.assertIn("/invoice?invoice_id=inv_1", self.paths())
        charged = self.runtime.call(
            "ChargeCard", "Customer",
            {"amount": 5, "card_token": "tok"}, consent_granted=True)
        self.assertTrue(charged["idempotency_key"])  # generated

    def test_unreachable_legacy_fails_with_rollback_attempt(self):
        runtime = lr.LegacyHttpRuntime(
            copy.deepcopy(ADAPTER_SPEC),
            base_url="http://127.0.0.1:1")
        result = runtime.call(
            "ChargeCard", "Customer",
            {"amount": 10, "card_token": "tok"},
            consent_granted=True, idempotency_key="k5")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "legacy_call_failed")
        self.assertFalse(result["rollback"]["ok"])
        self.assertEqual([e["outcome"] for e in runtime.audit_log],
                         ["failed", "rollback_failed"])

    def test_runtime_validation(self):
        spec = copy.deepcopy(ADAPTER_SPEC)
        spec["endpoint"] = "http://billing.example.com/api"
        found = [d["code"] for d in lr.validate_runtime_spec(spec)]
        self.assertIn("RT001", found)      # plain http, non-local
        spec = copy.deepcopy(ADAPTER_SPEC)
        spec["operations"][0]["rollback"] = {"operation": "Nope"}
        found = [d["code"] for d in lr.validate_runtime_spec(spec)]
        self.assertIn("RT003", found)
        with self.assertRaises(ix.InterchangeError):
            lr.LegacyHttpRuntime(spec, base_url=self.base_url)
        spec = copy.deepcopy(ADAPTER_SPEC)
        del spec["operations"][0]["rollback"]
        spec["auth"] = {"type": "api_key",
                        "secret_ref": "vault:billing/key"}
        found = [d["code"] for d in lr.validate_runtime_spec(spec)]
        self.assertIn("RT004", found)      # no rollback on a write
        self.assertIn("RT005", found)      # unresolvable secret_ref
        # vault ref: call refuses before any HTTP
        runtime = lr.LegacyHttpRuntime(spec, base_url=self.base_url)
        result = runtime.call(
            "ChargeCard", "Customer",
            {"amount": 10, "card_token": "tok"}, consent_granted=True)
        self.assertEqual(result["error"]["code"],
                         "transport_not_configured")
        self.assertEqual(_MockLegacy.requests, [])

    def test_transport_bridge_for_rc1_stub(self):
        transport = lr.make_http_transport(
            copy.deepcopy(ADAPTER_SPEC), base_url=self.base_url)
        adapter = ix.LegacyAdapter(copy.deepcopy(ADAPTER_SPEC),
                                   transport=transport)
        result = adapter.call("ChargeCard", "Customer",
                              {"amount": 10, "card_token": "tok"},
                              consent_granted=True,
                              idempotency_key="k6")
        self.assertTrue(result["ok"])
        self.assertEqual(self.paths(), ["/charge"])


# ---------------------------------------------------------------------------
# Exporter conformance
# ---------------------------------------------------------------------------

class TestExporterConformance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(os.path.join(ROOT, "examples", "barbershop.whole"),
                  encoding="utf-8") as handle:
            cls.source = handle.read()
        cls.graph = parse(cls.source)

    def test_openapi_round_trip(self):
        doc = ix.export_openapi(self.graph)
        back = parse(import_openapi(doc))
        self.assertEqual(checker_errors(import_openapi(doc)), [])
        self.assertEqual(sorted(entities_of(back)), ["Booking"])
        self.assertEqual(
            sorted(entities_of(back)["Booking"]["fields"]["fields"]),
            ["barber", "customer", "price", "service", "slot",
             "status"])
        self.assertEqual(sorted(nodes_of(back, "operation")),
                         ["BookHaircut", "CancelBooking", "Pay"])

    def test_graphql_round_trip(self):
        sdl = ix.export_graphql(self.graph)
        back = ix.import_graphql(sdl)
        self.assertEqual(checker_errors(back["source"]), [])
        self.assertIn("Booking", back["entities"])
        self.assertEqual(
            sorted(entities_of(back["graph"])["Booking"]
                   ["fields"]["fields"]),
            ["barber", "customer", "price", "service", "slot",
             "status"])
        # Original operations survive; the importer additionally
        # synthesizes CreateBooking (no create-verb mutation), which
        # is the documented GraphQL loss, not a silent rename.
        self.assertTrue({"BookHaircut", "CancelBooking", "Pay"}
                        <= set(back["operations"]))

    def test_sql_round_trip(self):
        ddl = ix.export_sql(self.graph)
        back = bx.import_sql_behaviour(ddl)
        self.assertEqual(checker_errors(back["source"]), [])
        self.assertEqual(back["entities"], ["Booking"])
        self.assertEqual(
            sorted(entities_of(back["graph"])["Booking"]
                   ["fields"]["fields"]),
            ["barber", "customer", "price", "service", "slot",
             "status"])
        # status lifecycle survives as CHECK ... IN
        self.assertIn("requested", entities_of(back["graph"])
                      ["Booking"]["fields"]["lifecycle"])

    def test_typescript_declarations_survive(self):
        dts = ix.export_typescript(self.graph)
        self.assertIn("export interface Booking {", dts)
        for field in ("customer", "barber", "service", "slot",
                      "price", "status"):
            self.assertIn(field, dts)
        for operation in ("BookHaircut", "CancelBooking", "Pay"):
            self.assertIn(f"export type {operation}Operation =", dts)

    def test_conformance_report(self):
        report = bx.conformance_report(self.graph)
        for fmt in ("openapi", "graphql", "sql", "typescript",
                    "proto_manifest"):
            self.assertTrue(report[fmt]["ok"], fmt)
            self.assertEqual(report[fmt]["entities"], ["Booking"], fmt)
            self.assertTrue(report[fmt]["losses"], fmt)
        self.assertEqual(report["openapi"]["operations"],
                         ["BookHaircut", "CancelBooking", "Pay"])
        # SQL legitimately synthesizes operations; documented loss
        self.assertEqual(report["sql"]["operations"], [])
        self.assertTrue(any("synthesizes" in loss
                            for loss in report["sql"]["losses"]))

    def test_conformance_with_proto_manifest(self):
        result = bx.import_protobuf_behaviour(PROTO)
        report = bx.conformance_report(
            result["graph"],
            manifest=result["behaviour"]["proto_manifest"])
        self.assertTrue(report["proto_manifest"]["ok"])
        self.assertTrue(report["proto_manifest"]
                        ["field_numbers_preserved"])
        self.assertEqual(report["proto_manifest"]["operations"],
                         ["CreateOrder"])


if __name__ == "__main__":
    unittest.main()
