"""Lane 8 (v1.0.0-rc1): interchange with everything existing.

Importers: SQL DDL, GraphQL SDL, Protocol Buffers, JSON Schema, CSV.
Exporters: OpenAPI 3, GraphQL SDL, SQL DDL, TypeScript, MCP, A2A.
Legacy adapter: ADAPT0xx validation, .whole rendering, call stub.
Round-trips asserted: SQL->whole->SQL, GraphQL->whole->GraphQL,
JSON Schema->whole->TypeScript, whole->OpenAPI->whole.
"""
import json
import os
import unittest

from whole import interchange as ix
from whole.checker import check
from whole.interop import import_openapi
from whole.parser import parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def checker_errors(source):
    return [d for d in check(parse(source)) if d["severity"] == "error"]


def entities_of(graph):
    return {n["name"]: n for n in graph["nodes"] if n["kind"] == "entity"}


def operations_of(graph):
    return {n["name"]: n for n in graph["nodes"]
            if n["kind"] == "operation"}


SQL = """
CREATE TABLE users (
  id INTEGER PRIMARY KEY,
  email VARCHAR(255) NOT NULL UNIQUE,
  display_name TEXT,
  status TEXT CHECK (status IN ('active', 'suspended', 'archived')),
  created_at TIMESTAMP NOT NULL
);
CREATE TABLE posts (
  id INTEGER PRIMARY KEY,
  author_id INTEGER NOT NULL REFERENCES users(id),
  title TEXT NOT NULL,
  price NUMERIC(10, 2),
  UNIQUE (title)
);
CREATE UNIQUE INDEX idx_users_email2 ON users (email);
INSERT INTO users VALUES (1, 'a@example.com');
"""


class TestSqlImport(unittest.TestCase):
    def test_tables_columns_constraints(self):
        result = ix.import_sql(SQL)
        self.assertEqual(result["entities"], ["User", "Post"])
        self.assertEqual(checker_errors(result["source"]), [])
        user = entities_of(result["graph"])["User"]
        self.assertEqual(user["fields"]["fields"],
                         ["id", "email", "display_name", "status",
                          "created_at"])
        self.assertEqual(user["field_types"]["email"], "Email")
        self.assertIn("unique", user["field_modifiers"]["email"])
        self.assertIn("required", user["field_modifiers"]["email"])
        self.assertEqual(user["fields"]["lifecycle"],
                         ["active", "suspended", "archived"])
        self.assertEqual(user["fields"]["primary_key"], "id")
        post = entities_of(result["graph"])["Post"]
        self.assertEqual(post["field_types"]["author_id"], "User")
        self.assertIn("unique", post["field_modifiers"]["title"])
        self.assertEqual(post["field_types"]["price"], "Money")
        self.assertIn("author_id -> User.id",
                      post["fields"]["references"])

    def test_non_ddl_statement_warns_not_silent(self):
        result = ix.import_sql(SQL)
        codes = [d["code"] for d in result["diagnostics"]]
        self.assertIn("IX002", codes)  # the INSERT

    def test_composite_pk_and_fk_clause(self):
        result = ix.import_sql(
            "CREATE TABLE memberships (user_id INTEGER, team_id INTEGER,"
            " role TEXT, PRIMARY KEY (user_id, team_id),"
            " FOREIGN KEY (team_id) REFERENCES teams(id));"
            "CREATE TABLE teams (id INTEGER PRIMARY KEY, name TEXT);")
        self.assertEqual(checker_errors(result["source"]), [])
        membership = entities_of(result["graph"])["Membership"]
        self.assertEqual(membership["fields"]["primary_key"],
                         "user_id, team_id")
        self.assertEqual(membership["field_types"]["team_id"], "Team")

    def test_enum_column_and_lossy_type(self):
        result = ix.import_sql(
            "CREATE TABLE jobs (id INTEGER PRIMARY KEY,"
            " kind ENUM('full_time','part_time') NOT NULL,"
            " payload JSONB);")
        job = entities_of(result["graph"])["Job"]
        self.assertEqual(job["field_types"]["kind"],
                         "Enum[full_time, part_time]")
        self.assertEqual(job["field_types"]["payload"], "Text")
        self.assertTrue(any(d["code"] == "IX007"
                            for d in result["diagnostics"]))

    def test_malformed_is_structured_error(self):
        for bad in ("", "SELECT 1;", "CREATE TABLE;"):
            result = ix.import_sql(bad)
            self.assertEqual(result["source"], "")
            self.assertIsNone(result["graph"])
            self.assertTrue(any(d["severity"] == "error"
                                for d in result["diagnostics"]))

    def test_round_trip_sql_whole_sql(self):
        first = ix.import_sql(SQL)
        ddl = ix.export_sql(first["graph"])
        self.assertIn('CREATE TABLE "users"', ddl)
        self.assertIn('CREATE TABLE "posts"', ddl)
        self.assertIn('"email" TEXT UNIQUE NOT NULL', ddl)
        self.assertIn('"author_id" INTEGER NOT NULL '
                      'REFERENCES "users"(id)', ddl)
        second = ix.import_sql(ddl)
        self.assertEqual(second["entities"], first["entities"])
        for name in first["entities"]:
            before = entities_of(first["graph"])[name]
            after = entities_of(second["graph"])[name]
            self.assertEqual(after["fields"]["fields"],
                             before["fields"]["fields"], name)
            for field, mods in before["field_modifiers"].items():
                if "unique" in mods:
                    self.assertIn(
                        "unique",
                        after["field_modifiers"].get(field, []),
                        f"{name}.{field} lost uniqueness")
        self.assertEqual(
            entities_of(second["graph"])["User"]["fields"]["lifecycle"],
            ["active", "suspended", "archived"])


GRAPHQL = """
enum PetStatus { available adopted }
type Pet {
  id: ID!
  name: String!
  status: PetStatus
  email: String @unique
  friend: Pet
}
input CreatePetInput { name: String! email: String }
type Query { pets: [Pet!]! pet(id: ID!): Pet }
type Mutation { createPet(input: CreatePetInput!): Pet! }
"""


class TestGraphqlImport(unittest.TestCase):
    def test_types_and_operations(self):
        result = ix.import_graphql(GRAPHQL)
        self.assertEqual(checker_errors(result["source"]), [])
        self.assertIn("Pet", result["entities"])
        self.assertIn("CreatePetInput", result["entities"])
        pet = entities_of(result["graph"])["Pet"]
        self.assertEqual(pet["fields"]["lifecycle"],
                         ["available", "adopted"])
        self.assertIn("unique", pet["field_modifiers"]["email"])
        ops = operations_of(result["graph"])
        self.assertIn("Pets", ops)
        self.assertIn("CreatePet", ops)
        self.assertEqual(ops["CreatePet"]["input_types"]["input"],
                         "CreatePetInput")

    def test_union_and_scalar_warn(self):
        result = ix.import_graphql(
            "scalar Weird union SearchResult = Pet | Owner "
            "type Pet { id: ID! tag: Weird } "
            "type Owner { id: ID! } type Query { pets: [Pet!]! }")
        codes = [d["code"] for d in result["diagnostics"]]
        self.assertIn("IX011", codes)
        self.assertIn("IX012", codes)
        self.assertEqual(checker_errors(result["source"]), [])

    def test_malformed_is_structured_error(self):
        result = ix.import_graphql("hello world")
        self.assertEqual(result["source"], "")
        self.assertTrue(any(d["code"] == "IX010"
                            for d in result["diagnostics"]))

    def test_round_trip_graphql_whole_graphql(self):
        first = ix.import_graphql(GRAPHQL)
        sdl = ix.export_graphql(first["graph"])
        self.assertIn("type Pet {", sdl)
        self.assertIn("input CreatePetInput {", sdl)
        self.assertIn("enum PetStatus {", sdl)
        self.assertIn("pets: [Pet!]!", sdl)
        self.assertIn("createPet(input: CreatePetInput!): Pet!", sdl)
        second = ix.import_graphql(sdl)
        self.assertEqual(sorted(second["entities"]),
                         sorted(first["entities"]))
        self.assertEqual(sorted(second["operations"]),
                         sorted(first["operations"]))
        pet = entities_of(second["graph"])["Pet"]
        self.assertIn("unique", pet["field_modifiers"]["email"])


PROTO = """
syntax = "proto3";
package shop;
import "other.proto";
enum OrderStatus { PLACED = 0; SHIPPED = 1; DELIVERED = 2; }
message Order {
  string id = 1;
  double total = 2;
  OrderStatus status = 3;
  repeated string tags = 4;
  map<string, string> labels = 5;
  oneof contact { string email = 6; string phone = 7; }
}
message CreateOrderRequest { double total = 1; }
service Orders {
  rpc CreateOrder(CreateOrderRequest) returns (Order);
  rpc WatchOrders(stream CreateOrderRequest) returns (stream Order);
}
"""


class TestProtobufImport(unittest.TestCase):
    def test_message_enum_service(self):
        result = ix.import_protobuf(PROTO)
        self.assertEqual(checker_errors(result["source"]), [])
        self.assertEqual(result["entities"], ["Order"])
        order = entities_of(result["graph"])["Order"]
        self.assertEqual(order["fields"]["lifecycle"],
                         ["placed", "shipped", "delivered"])
        self.assertEqual(order["field_types"]["total"], "Money")
        self.assertEqual(order["field_types"]["tags"], "List<Text>")
        self.assertIn("CreateOrder", result["operations"])
        self.assertIn("WatchOrders", result["operations"])
        codes = [d["code"] for d in result["diagnostics"]]
        self.assertIn("IX021", codes)   # unresolved import
        self.assertIn("IX023", codes)   # map flattened
        self.assertIn("IX024", codes)   # streaming

    def test_nested_message(self):
        result = ix.import_protobuf(
            "message Outer { message Inner { string name = 1; }"
            " Inner inner = 1; }")
        self.assertIn("OuterInner", result["entities"])
        self.assertEqual(checker_errors(result["source"]), [])

    def test_malformed_is_structured_error(self):
        result = ix.import_protobuf("syntax = \"proto3\";")
        self.assertEqual(result["source"], "")
        self.assertTrue(any(d["code"] == "IX020"
                            for d in result["diagnostics"]))


JSON_SCHEMA = {
    "title": "Customer",
    "type": "object",
    "required": ["email"],
    "properties": {
        "id": {"type": "integer"},
        "email": {"type": "string", "format": "email"},
        "tier": {"enum": ["free", "pro"]},
        "balance": {"type": "number"},
        "address": {"type": "object",
                    "properties": {"city": {"type": "string"}}},
        "tags": {"type": "array", "items": {"type": "string"}},
    },
    "$defs": {"Note": {"type": "object",
                       "properties": {"body": {"type": "string"}}}},
}


class TestJsonSchemaImport(unittest.TestCase):
    def test_object_required_enum_nested(self):
        result = ix.import_json_schema(JSON_SCHEMA)
        self.assertEqual(checker_errors(result["source"]), [])
        self.assertIn("Customer", result["entities"])
        self.assertIn("CustomerAddress", result["entities"])
        self.assertIn("Note", result["entities"])
        customer = entities_of(result["graph"])["Customer"]
        self.assertEqual(customer["field_types"]["email"], "Email")
        self.assertIn("required", customer["field_modifiers"]["email"])
        self.assertEqual(customer["field_types"]["tier"],
                         "Enum[free, pro]")
        self.assertEqual(customer["field_types"]["balance"], "Money")
        self.assertEqual(customer["field_types"]["tags"], "List<Text>")

    def test_accepts_json_string_and_ref(self):
        doc = {"title": "Team", "type": "object",
               "properties": {"lead": {"$ref": "#/$defs/Person"}},
               "$defs": {"Person": {"type": "object", "properties": {
                   "name": {"type": "string"}}}}}
        result = ix.import_json_schema(json.dumps(doc))
        self.assertEqual(checker_errors(result["source"]), [])
        team = entities_of(result["graph"])["Team"]
        self.assertEqual(team["field_types"]["lead"], "Person")

    def test_non_object_is_structured_error(self):
        for bad in ('{"type": "string"}', "not json", 42):
            result = ix.import_json_schema(bad)
            self.assertEqual(result["source"], "")
            self.assertTrue(any(d["severity"] == "error"
                                for d in result["diagnostics"]))

    def test_round_trip_json_schema_whole_typescript(self):
        result = ix.import_json_schema(JSON_SCHEMA)
        dts = ix.export_typescript(result["graph"])
        self.assertIn("export interface Customer {", dts)
        for field in ("id", "email", "tier", "balance", "address",
                      "tags"):
            self.assertIn(field, dts)
        self.assertIn('tier?: "free" | "pro";', dts)
        self.assertIn("email: string;", dts)      # required: no ?
        self.assertIn("tags?: Array<string>;", dts)
        self.assertIn("export interface CreateCustomerInput {", dts)


class TestCsvImport(unittest.TestCase):
    def test_inferred_types(self):
        result = ix.import_csv(
            "id,email,age,score,active,joined\n"
            "1,a@example.com,30,9.5,true,2026-01-01\n"
            "2,b@example.com,41,7,false,2026-02-01\n",
            entity_name="Member")
        self.assertEqual(checker_errors(result["source"]), [])
        member = entities_of(result["graph"])["Member"]
        types = member["field_types"]
        self.assertEqual(types["id"], "Id")
        self.assertEqual(types["email"], "Email")
        self.assertEqual(types["age"], "Integer")
        self.assertEqual(types["score"], "Decimal")
        self.assertEqual(types["active"], "Boolean")
        self.assertEqual(types["joined"], "Date")
        self.assertIn("unique", member["field_modifiers"]["id"])
        self.assertIn("required", member["field_modifiers"]["age"])

    def test_mixed_and_empty_columns_warn(self):
        result = ix.import_csv(
            "name,note,empty\nAda,hello,\nGrace,42,\n",
            entity_name="Person")
        codes = [d["code"] for d in result["diagnostics"]]
        self.assertIn("IX044", codes)   # mixed Text/Integer
        self.assertIn("IX043", codes)   # all-empty column
        self.assertEqual(checker_errors(result["source"]), [])

    def test_header_only_and_empty(self):
        result = ix.import_csv("a,b\n", entity_name="Thing")
        self.assertTrue(any(d["code"] == "IX041"
                            for d in result["diagnostics"]))
        self.assertEqual(checker_errors(result["source"]), [])
        bad = ix.import_csv("")
        self.assertEqual(bad["source"], "")


class TestExporters(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(os.path.join(ROOT, "examples", "barbershop.whole"),
                  encoding="utf-8") as handle:
            cls.source = handle.read()
        cls.graph = parse(cls.source)

    def test_openapi_shape(self):
        doc = ix.export_openapi(self.graph)
        self.assertEqual(doc["openapi"], "3.0.3")
        self.assertEqual(doc["info"]["title"], "Barbershop")
        self.assertIn("Booking", doc["components"]["schemas"])
        operation_ids = {op["operationId"]
                         for item in doc["paths"].values()
                         for op in item.values()}
        self.assertEqual(operation_ids,
                         {"BookHaircut", "CancelBooking", "Pay"})

    def test_round_trip_whole_openapi_whole(self):
        doc = ix.export_openapi(self.graph)
        back = import_openapi(doc)
        self.assertEqual(checker_errors(back), [])
        self.assertEqual(sorted(operations_of(parse(back))),
                         ["BookHaircut", "CancelBooking", "Pay"])
        book = operations_of(parse(back))["BookHaircut"]
        self.assertEqual(sorted(book["fields"]["input"]),
                         ["barber", "service", "slot"])

    def test_graphql_export(self):
        sdl = ix.export_graphql(self.source)   # source text accepted
        self.assertIn("type Booking {", sdl)
        self.assertIn("enum BookingStatus {", sdl)
        self.assertIn("bookHaircut(", sdl)
        self.assertIn("type Query {", sdl)
        result = ix.import_graphql(sdl)
        self.assertEqual(checker_errors(result["source"]), [])

    def test_sql_export(self):
        ddl = ix.export_sql(self.graph)
        self.assertIn('CREATE TABLE "booking"', ddl)
        self.assertIn('"price" NUMERIC(12, 2) NOT NULL', ddl)
        self.assertIn("CHECK (\"status\" IN ('requested'", ddl)
        result = ix.import_sql(ddl)
        self.assertEqual(result["entities"], ["Booking"])

    def test_typescript_export(self):
        dts = ix.export_typescript(self.graph)
        self.assertIn("export interface Booking {", dts)
        self.assertIn('status: "requested" | "confirmed"', dts)
        self.assertIn("export type WholeActor = "
                      '"Customer" | "Barber" | "Owner";', dts)
        self.assertIn("BookHaircutOperation", dts)

    def test_mcp_manifest(self):
        manifest = ix.export_mcp_manifest(self.graph)
        self.assertEqual(manifest["name"], "barbershop")
        tools = {t["name"]: t for t in manifest["tools"]}
        self.assertEqual(sorted(tools),
                         ["BookHaircut", "CancelBooking", "Pay"])
        book = tools["BookHaircut"]
        self.assertEqual(book["inputSchema"]["required"],
                         ["barber", "service", "slot"])
        self.assertEqual(book["annotations"]["actor"], "Customer")
        self.assertEqual(book["x-whole-creates"], "Booking")

    def test_a2a_agent_card(self):
        card = ix.export_a2a_agent_card(
            self.graph, base_url="https://shop.example.com")
        self.assertEqual(card["name"], "Barbershop")
        self.assertEqual(card["url"], "https://shop.example.com/a2a")
        skill_ids = [s["id"] for s in card["skills"]]
        self.assertEqual(skill_ids,
                         ["book_haircut", "cancel_booking", "pay"])
        pay = card["skills"][2]
        self.assertIn("money", pay["tags"])
        self.assertIn("Customer", pay["tags"])

    def test_exporter_rejects_non_graph(self):
        with self.assertRaises(ix.InterchangeError):
            ix.export_sql(42)
        with self.assertRaises(ix.InterchangeError):
            ix.export_format("yaml", self.graph)

    def test_format_dispatch(self):
        result = ix.import_format("sql", SQL)
        self.assertEqual(result["format"], "sql")
        bad = ix.import_format("yaml", "a: b")
        self.assertTrue(any(d["code"] == "IX000"
                            for d in bad["diagnostics"]))
        self.assertIsInstance(ix.export_format("graphql", self.graph),
                              str)
        self.assertIsInstance(ix.export_format("mcp", self.graph), dict)


ADAPTER_SPEC = {
    "name": "LegacyBilling",
    "system": "BillingCo SOAP service",
    "protocol": "https",
    "endpoint": "https://billing.example.com/api",
    "auth": {"type": "api_key", "secret_ref": "env:BILLING_KEY"},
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
    }, {
        "name": "GetInvoice", "actor": "Owner",
        "permission": "billing:read",
        "input": [{"name": "invoice_id", "type": "Id"}],
        "effect": "read Invoice records and return them",
        "failure": "NotFound: say so and offer search",
        "offline": "show last synced copy, marked stale",
        "timeout_ms": 3000,
    }],
}


class TestLegacyAdapter(unittest.TestCase):
    def test_valid_spec_has_no_errors(self):
        diagnostics = ix.validate_adapter(ADAPTER_SPEC)
        self.assertEqual(
            [d for d in diagnostics if d["severity"] == "error"], [])

    def test_adapter_to_whole_checks_clean(self):
        result = ix.adapter_to_whole(ADAPTER_SPEC)
        self.assertEqual(checker_errors(result["source"]), [])
        self.assertIn("integration LegacyBilling {", result["source"])
        self.assertIn("consent LegacyBillingConsent {", result["source"])
        self.assertIn("policy Money {", result["source"])
        self.assertIn("billing_admin -> Owner", result["source"])
        self.assertNotIn("BILLING_KEY", result["source"]
                         .replace("env:BILLING_KEY", ""))
        ops = operations_of(result["graph"])
        self.assertEqual(sorted(ops), ["ChargeCard", "GetInvoice"])

    def test_validation_diagnostics(self):
        spec = json.loads(json.dumps(ADAPTER_SPEC))
        spec["auth"] = {"type": "api_key", "api_key": "sk-live-123"}
        spec["operations"][0].pop("failure")
        spec["operations"][0]["actor"] = "Stranger"
        del spec["consent"]
        spec["operations"][0]["consent"] = False
        codes = {d["code"] for d in ix.validate_adapter(spec)
                 if d["severity"] == "error"}
        self.assertIn("ADAPT006", codes)   # raw secret
        self.assertIn("ADAPT004", codes)   # no failure branch
        self.assertIn("ADAPT003", codes)   # undeclared actor
        self.assertIn("ADAPT005", codes)   # money without consent
        result = ix.adapter_to_whole(spec)
        self.assertEqual(result["source"], "")   # refused, not guessed

    def test_more_validation_codes(self):
        diagnostics = ix.validate_adapter({
            "name": "X", "system": "Y", "protocol": "carrier_pigeon",
            "endpoint": "http://example.com",
            "operations": [{"name": "charge_card",
                            "input": [{"name": "a", "type": "Banana"}],
                            "effect": "create Thing",
                            "retry": True}]})
        codes = {d["code"] for d in diagnostics}
        self.assertTrue({"ADAPT002", "ADAPT003", "ADAPT009", "ADAPT010",
                         "ADAPT011", "ADAPT012"} <= codes)

    def test_call_stub_permission_consent_audit(self):
        calls = []

        def transport(operation, payload, meta):
            calls.append((operation, payload, meta))
            return {"charged": payload["amount"]}

        adapter = ix.LegacyAdapter(ADAPTER_SPEC, transport=transport)
        refused = adapter.call("ChargeCard", "Customer",
                               {"amount": 10, "card_token": "tok"})
        self.assertFalse(refused["ok"])
        self.assertEqual(refused["error"]["code"], "consent_required")
        self.assertEqual(calls, [])       # transport never touched

        denied = adapter.call("ChargeCard", "Owner",
                              {"amount": 10, "card_token": "tok"},
                              consent_granted=True)
        self.assertEqual(denied["error"]["code"], "permission_denied")

        invalid = adapter.call("ChargeCard", "Customer",
                               {"amount": "lots", "card_token": "tok"},
                               consent_granted=True)
        self.assertEqual(invalid["error"]["code"], "validation_failed")

        applied = adapter.call("ChargeCard", "Customer",
                               {"amount": 10, "card_token": "tok"},
                               consent_granted=True,
                               idempotency_key="k1")
        self.assertTrue(applied["ok"])
        self.assertEqual(applied["result"], {"charged": 10})
        self.assertEqual(calls[0][2]["auth_ref"], "env:BILLING_KEY")
        self.assertEqual(calls[0][2]["idempotency_key"], "k1")
        self.assertEqual(len(adapter.audit_log), 4)
        self.assertEqual([e["outcome"] for e in adapter.audit_log],
                         ["refused", "refused", "refused", "applied"])

    def test_call_stub_no_transport_no_network(self):
        adapter = ix.LegacyAdapter(ADAPTER_SPEC)
        result = adapter.call("GetInvoice", "Owner",
                              {"invoice_id": "inv_1"})
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"],
                         "transport_not_configured")

    def test_call_stub_transport_failure_uses_failure_branch(self):
        def boom(operation, payload, meta):
            raise RuntimeError("legacy system down")

        adapter = ix.LegacyAdapter(ADAPTER_SPEC, transport=boom)
        result = adapter.call("ChargeCard", "Customer",
                              {"amount": 10, "card_token": "tok"},
                              consent_granted=True)
        self.assertEqual(result["error"]["code"], "legacy_call_failed")
        self.assertIn("CardDeclined", result["error"]["message"])

    def test_invalid_spec_refused_by_stub(self):
        with self.assertRaises(ix.InterchangeError):
            ix.LegacyAdapter({"name": "X"})

    def test_adapter_from_graph_round_trip(self):
        result = ix.adapter_to_whole(ADAPTER_SPEC)
        spec = ix.adapter_from_graph(result["graph"])
        self.assertEqual(spec["name"], "LegacyBilling")
        self.assertEqual(spec["system"], "BillingCo SOAP service")
        self.assertEqual([op["name"] for op in spec["operations"]],
                         ["ChargeCard", "GetInvoice"])


if __name__ == "__main__":
    unittest.main()
