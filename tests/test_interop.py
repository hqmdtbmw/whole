import json
import os
import py_compile
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole.parser import parse
from whole.checker import check, errors
from whole.interop import eject, import_openapi, OpenAPIImportError

ROOT = os.path.join(os.path.dirname(__file__), "..")
FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures",
                       "paws_clinic_openapi.json")
MALFORMED = os.path.join(os.path.dirname(__file__), "fixtures",
                         "malformed_openapi.json")


def load_example(name):
    with open(os.path.join(ROOT, "examples", name), encoding="utf-8") as f:
        return parse(f.read())


def read(out_dir, relative):
    with open(os.path.join(out_dir, relative), encoding="utf-8") as f:
        return f.read()


def load_ejected(out_dir):
    """Import an ejected domain.py/server.py pair from its directory."""
    for name in ("domain", "server"):
        sys.modules.pop(name, None)
    sys.path.insert(0, out_dir)
    try:
        import domain
        import server
    finally:
        sys.path.remove(out_dir)
    return domain, server


class TestImportOpenAPI(unittest.TestCase):
    def test_fixture_imports_and_checks_with_zero_errors(self):
        source = import_openapi(FIXTURE)
        graph = parse(source)
        diags = check(graph)
        self.assertEqual(errors(diags), [], diags)
        # the only warnings are the honest open unknowns
        self.assertEqual({d["code"] for d in diags
                          if d["severity"] == "warning"}, {"W007"})
        by_kind = {}
        for node in graph["nodes"]:
            by_kind.setdefault(node["kind"], set()).add(node["name"])
        self.assertEqual(by_kind["product"], {"PawsClinicAPI"})
        self.assertEqual(by_kind["entity"],
                         {"Pet", "Appointment", "Payment"})
        self.assertEqual(by_kind["operation"],
                         {"ListPets", "CreatePet", "GetPet",
                          "CreateAppointment", "CancelAppointment",
                          "CreatePayment"})
        self.assertIn("ApiUser", by_kind["actor"])
        self.assertIn("Money", by_kind["policy"])
        self.assertEqual(by_kind["unknown"],
                         {"AuthModel", "ReviewImportedDefaults",
                          "PaymentProvider"})
        # spec facts carried over, defaults labelled, routes preserved
        self.assertIn("create Pet with status registered", source)
        self.assertIn('source: "POST /pets"', source)
        self.assertIn("imported default", source)
        self.assertIn("owner_name", source)       # ownerName renamed
        self.assertNotIn("entity Error", source)  # error envelope skipped

    def test_import_accepts_dict_and_json_string(self):
        with open(FIXTURE, encoding="utf-8") as f:
            spec = json.load(f)
        from_dict = import_openapi(spec)
        from_string = import_openapi(json.dumps(spec))
        self.assertEqual(from_dict, from_string)
        self.assertEqual(errors(check(parse(from_dict))), [])

    def test_import_without_operation_ids_derives_names(self):
        spec = {
            "openapi": "3.1.0",
            "info": {"title": "Shelf API", "version": "1"},
            "paths": {"/books": {"get": {"responses": {"200": {
                "description": "ok"}}},
                "post": {"responses": {"201": {"description": "ok"}}}}},
        }
        graph = parse(import_openapi(spec))
        names = {n["name"] for n in graph["nodes"]
                 if n["kind"] == "operation"}
        self.assertEqual(names, {"ListBooks", "CreateBook"})
        self.assertEqual(errors(check(graph)), [])

    def test_malformed_openapi_gives_clear_errors(self):
        cases = [
            (MALFORMED, "info.title"),
            ({}, "OpenAPI 3"),
            ({"swagger": "2.0", "info": {"title": "Old"},
              "paths": {"/x": {"get": {}}}}, "converted to OpenAPI 3"),
            ({"openapi": "3.0.0", "info": {"title": "Empty"},
              "paths": {}}, "no paths"),
            ({"openapi": "3.0.0", "info": {"title": "NoOps"},
              "paths": {"/x": {"summary": "nothing"}}},
             "no HTTP operations"),
            ({"openapi": "3.0.0", "info": {"title": "Refs"},
              "paths": {"/x": {"get": {"parameters": [
                  {"$ref": "https://example.com/params.json#/Id"}],
                  "responses": {"200": {"description": "ok"}}}}}},
             "only local refs"),
            (["not", "a", "dict"], "dict or a path"),
            (os.path.join(ROOT, "no_such_spec.json"), "cannot read"),
        ]
        for spec, message in cases:
            with self.subTest(message=message):
                with self.assertRaises(OpenAPIImportError) as caught:
                    import_openapi(spec)
                self.assertIn(message, str(caught.exception))
                self.assertIsInstance(caught.exception, ValueError)


class TestEjectBarbershop(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = os.path.join(self.tmp.name, "barbershop")
        self.result = eject(load_example("barbershop.whole"), self.out)

    def test_files_and_contents(self):
        self.assertEqual(self.result["product"], "Barbershop")
        for relative in ("README.md", "domain.py", "server.py",
                         os.path.join("static", "index.html"),
                         os.path.join("static", "styles.css"),
                         os.path.join("static", "app.js"),
                         "whole-graph.json"):
            self.assertTrue(os.path.isfile(os.path.join(self.out, relative)),
                            relative)
        domain = read(self.out, "domain.py")
        server = read(self.out, "server.py")
        index = read(self.out, os.path.join("static", "index.html"))
        readme = read(self.out, "README.md")
        for needle in ("BookHaircut", "Pay", "Booking"):
            for text in (domain, server, index, readme):
                self.assertIn(needle, text)
        # named functions per operation and entity, not a dump
        for needle in ("def book_haircut(", "def cancel_booking(",
                       "def pay(", "def validate_booking(",
                       "def create_booking_record(",
                       "def list_booking_records(",
                       "def ensure_no_duplicate_booking(",
                       "def require_actor(", "def record_audit("):
            self.assertIn(needle, domain)
        # human decisions are marked; nothing depends on Whole
        self.assertIn("TODO(owner)", domain)
        self.assertIn("TODO(owner)", readme)
        self.assertNotIn("import whole", domain + server)
        self.assertNotIn("from whole", domain + server)
        # readable: no minified lines
        for text in (domain, server):
            self.assertLessEqual(max(len(line) for line in
                                     text.splitlines()), 100)
        py_compile.compile(os.path.join(self.out, "domain.py"),
                           doraise=True)
        py_compile.compile(os.path.join(self.out, "server.py"),
                           doraise=True)

    def test_ejected_server_actually_runs(self):
        domain, server = load_ejected(self.out)
        httpd = server.make_server("127.0.0.1", 0)   # ephemeral port
        self.addCleanup(httpd.server_close)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(httpd.shutdown)
        base = f"http://127.0.0.1:{httpd.server_address[1]}"

        def call(method, path, body=None):
            request = urllib.request.Request(
                base + path, method=method,
                data=json.dumps(body).encode() if body is not None else None,
                headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(request, timeout=5) as resp:
                    return resp.status, json.loads(resp.read())
            except urllib.error.HTTPError as exc:
                return exc.code, json.loads(exc.read())

        status, payload = call("POST", "/api/operations/BookHaircut", {
            "actor": "Customer",
            "inputs": {"barber": "Ada", "service": "Cut",
                       "slot": "10:00"}})
        self.assertEqual(status, 201)
        self.assertEqual(payload["record"]["status"], "confirmed")
        booking_id = payload["record"]["id"]

        # duplicate guard from the declared invariant
        status, payload = call("POST", "/api/operations/BookHaircut", {
            "actor": "Customer",
            "inputs": {"barber": "Ada", "service": "Cut",
                       "slot": "10:00"}})
        self.assertEqual(status, 409)
        self.assertIn("SlotTaken", payload["error"]["message"])

        # permission: Barber may not do Customer's operation
        status, payload = call("POST", "/api/operations/BookHaircut", {
            "actor": "Barber",
            "inputs": {"barber": "Ada", "service": "Cut",
                       "slot": "11:00"}})
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"]["code"], "permission_denied")

        # validation: missing inputs are named
        status, payload = call("POST", "/api/operations/BookHaircut", {
            "actor": "Customer", "inputs": {"barber": "Ada"}})
        self.assertEqual(status, 422)
        self.assertIn("service", payload["error"]["message"])

        # Pay is covered by PaymentConsent: ejected code must refuse
        # before a recorded grant, never silently charge/pay.
        status, payload = call("POST", "/api/operations/Pay", {
            "actor": "Customer",
            "inputs": {"booking": booking_id, "method": "cash"}})
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"]["code"], "consent_required")

        status, payload = call("POST", "/api/consents", {
            "actor": "Customer", "scope": "Pay"})
        self.assertEqual(status, 201)
        self.assertEqual(payload["consent"]["scope"], "Pay")

        # With consent recorded, Pay marks the booking paid and
        # honestly charges nothing.
        status, payload = call("POST", "/api/operations/Pay", {
            "actor": "Customer",
            "inputs": {"booking": booking_id, "method": "cash"}})
        self.assertEqual(status, 200)
        self.assertTrue(payload["record"]["paid"])
        self.assertEqual(payload["payment"]["status"],
                         "not_charged_stub")

        status, payload = call("GET", "/api/records/Booking")
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["records"]), 1)

        status, payload = call("GET", "/api/audit")
        self.assertEqual([a["outcome"] for a in payload["audit"]],
                         ["ok", "failed", "failed", "failed",
                          "failed", "ok"])

        status, _ = call("POST", "/api/operations/Nope",
                         {"actor": "Customer", "inputs": {}})
        self.assertEqual(status, 404)

        with urllib.request.urlopen(base + "/", timeout=5) as resp:
            page = resp.read().decode("utf-8")
        self.assertIn("BookHaircut", page)
        with urllib.request.urlopen(base + "/static/app.js",
                                    timeout=5) as resp:
            self.assertEqual(resp.status, 200)


class TestRoundTrip(unittest.TestCase):
    def test_import_check_eject_exercise(self):
        source = import_openapi(FIXTURE)
        graph = parse(source)
        self.assertEqual(errors(check(graph)), [])
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "paws")
            result = eject(graph, out)
            self.assertEqual(result["product"], "PawsClinicAPI")
            domain_text = read(out, "domain.py")
            server_text = read(out, "server.py")
            index_text = read(out, os.path.join("static", "index.html"))
            for needle in ("CreatePet", "ListPets", "GetPet",
                           "CreateAppointment", "CancelAppointment",
                           "CreatePayment", "Pet", "Appointment",
                           "Payment"):
                self.assertIn(needle, domain_text)
                self.assertIn(needle, server_text + index_text)
            py_compile.compile(os.path.join(out, "domain.py"),
                               doraise=True)
            py_compile.compile(os.path.join(out, "server.py"),
                               doraise=True)

            domain, _server = load_ejected(out)
            store = domain.Store()
            created = domain.create_pet(store, "ApiUser", {
                "name": "Rex", "species": "dog", "owner_name": "Ada",
                "microchip": "MC1"})
            self.assertEqual(created["record"]["status"], "registered")
            listed = domain.list_pets(store, "ApiUser",
                                      {"species": "dog"})
            self.assertEqual([r["name"] for r in listed["records"]],
                             ["Rex"])
            fetched = domain.get_pet(
                store, "ApiUser",
                {"pet_id": created["record"]["id"]})
            self.assertEqual(fetched["record"]["name"], "Rex")

            appointment = domain.create_appointment(store, "ApiUser", {
                "pet_id": created["record"]["id"], "vet_name": "Dr B",
                "starts_at": "2027-01-05T09:00"})
            cancelled = domain.cancel_appointment(store, "ApiUser", {
                "appointment_id": appointment["record"]["id"],
                "status": "cancelled"})
            self.assertEqual(cancelled["record"]["status"], "cancelled")

            # money operation is consent-gated, then stub-charged
            with self.assertRaises(domain.DomainError) as caught:
                domain.create_payment(store, "ApiUser", {
                    "appointment_id": appointment["record"]["id"],
                    "amount": 50, "method": "card"})
            self.assertEqual(caught.exception.code, "consent_required")
            domain.grant_consent(store, "ApiUser", "CreatePayment")
            paid = domain.create_payment(store, "ApiUser", {
                "appointment_id": appointment["record"]["id"],
                "amount": 50, "method": "card"})
            self.assertEqual(paid["record"]["status"], "pending")
            self.assertEqual(paid["payment"]["status"],
                             "not_charged_stub")
            self.assertTrue(store.audit)


class TestEjectGenerality(unittest.TestCase):
    def test_all_examples_eject_and_compile(self):
        for name in ("barbershop.whole", "inventory.whole",
                     "clinic.whole"):
            with self.subTest(example=name), \
                    tempfile.TemporaryDirectory() as tmp:
                graph = load_example(name)
                out = os.path.join(tmp, "out")
                eject(graph, out)
                py_compile.compile(os.path.join(out, "domain.py"),
                                   doraise=True)
                py_compile.compile(os.path.join(out, "server.py"),
                                   doraise=True)
                domain_text = read(out, "domain.py")
                for node in graph["nodes"]:
                    if node["kind"] in ("operation", "entity"):
                        self.assertIn(node["name"], domain_text)

    def test_actor_inheritance_and_prose_effect(self):
        source = """
product Desk {
  outcome: "Staff log visits; managers can do anything staff can."
  targets: [web, server]
}
actor Staff
actor Manager extends Staff
entity Visit {
  fields: [visitor, status]
  lifecycle: [open, closed]
  invariant: "visitor is unique among open visits"
  privacy: "visible to Staff and Manager"
}
operation LogVisit {
  actor: Staff
  input: [visitor]
  effect: "create Visit with status open"
  failure: "AlreadyLogged: open the existing visit instead"
  offline: "queue and reconcile on reconnect"
}
operation Announce {
  actor: Manager
  input: [message]
  effect: "tell everyone in the building"
  failure: "NoSpeakers: show the message on screen instead"
  offline: "show on screen until reconnect"
}
"""
        graph = parse(source)
        self.assertEqual(errors(check(graph)), [])
        with tempfile.TemporaryDirectory() as tmp:
            eject(graph, tmp)
            domain, _server = load_ejected(tmp)
            store = domain.Store()
            # Manager inherits Staff's operation
            result = domain.log_visit(store, "Manager",
                                      {"visitor": "Ada"})
            self.assertEqual(result["record"]["status"], "open")
            # duplicate guard on the named invariant field
            with self.assertRaises(domain.DomainError):
                domain.log_visit(store, "Staff", {"visitor": "Ada"})
            # prose effect: audited event, TODO in the generated code
            result = domain.announce(store, "Manager",
                                     {"message": "Lunch"})
            self.assertTrue(result["ok"])
            self.assertIn("TODO(owner)", read(tmp, "domain.py"))

    def test_eject_rejects_non_graph(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                eject({"nope": True}, tmp)
            with self.assertRaises(ValueError):
                eject("barbershop", tmp)


if __name__ == "__main__":
    unittest.main()
