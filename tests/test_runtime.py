import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole.parser import parse
from whole.runtime import WholeRuntime, make_server

ROOT = os.path.join(os.path.dirname(__file__), "..")


def load_barbershop():
    with open(os.path.join(ROOT, "examples", "barbershop.whole"),
              encoding="utf-8") as f:
        return parse(f.read())


CONSENT_GRAPH = parse("""
product Shop {
  outcome: "Customers pay for goods with explicit consent."
  targets: [web, server, agent_mcp]
}
actor Customer
actor Barber
actor Owner extends Barber
entity Booking {
  fields: [customer, service, price, status]
  lifecycle: [requested, confirmed, completed, cancelled]
  invariant: "price is locked at confirmation"
  privacy: "visible to the customer and the owner"
}
operation BookHaircut {
  actor: Customer
  input: [service, price]
  effect: "create Booking with status confirmed"
  failure: "SlotTaken: offer nearest free slots"
}
operation CompleteBooking {
  actor: Barber
  input: [booking]
  effect: "move Booking to completed"
  failure: "NotFound: explain and offer to rebook"
}
operation Pay {
  actor: Customer
  input: [booking, method, amount]
  effect: "charge the locked price and mark Booking paid"
  failure: "PaymentFailed: keep the booking, offer retry"
}
consent AgentPayments {
  scope: payments
  operations: [Pay]
}
policy Money {
  rule: "every payment audited; idempotent charges"
}
""")


class RuntimeDirectTest(unittest.TestCase):
    def setUp(self):
        self.rt = WholeRuntime(load_barbershop())

    def tearDown(self):
        self.rt.close()

    def book(self, **kw):
        args = dict(actor="Customer",
                    inputs={"barber": "Ada", "service": "Cut",
                            "slot": "10:00"})
        args.update(kw)
        return self.rt.execute("BookHaircut", **args)

    def test_create_record_with_lifecycle_status(self):
        result = self.book()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["record"]["entity"], "Booking")
        self.assertEqual(result["record"]["status"], "confirmed")
        self.assertEqual(result["record"]["data"]["barber"], "Ada")
        records = self.rt.list_records("Booking")
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["id"], result["record_id"])

    def test_permission_deny_and_allow(self):
        denied = self.book(actor="Barber")
        self.assertFalse(denied["ok"])
        self.assertEqual(denied["http_status"], 403)
        self.assertEqual(denied["error"]["code"], "permission_denied")
        self.assertEqual(denied["error"]["required_actor"], "Customer")
        self.assertEqual(self.rt.list_records("Booking"), [])
        self.assertTrue(self.book()["ok"])

    def test_actor_inheritance_owner_extends_barber(self):
        rt = WholeRuntime(CONSENT_GRAPH)
        try:
            booked = rt.execute("BookHaircut", actor="Customer",
                                inputs={"service": "Cut", "price": 5000})
            rid = booked["record_id"]
            # Owner extends Barber, so Owner may run a Barber operation.
            done = rt.execute("CompleteBooking", actor="Owner",
                              inputs={"booking": rid})
            self.assertTrue(done["ok"], done)
            self.assertEqual(done["record"]["status"], "completed")
            # ...but Barber may not run a Customer operation.
            denied = rt.execute("BookHaircut", actor="Barber",
                                inputs={"service": "Cut", "price": 5000})
            self.assertEqual(denied["error"]["code"], "permission_denied")
        finally:
            rt.close()

    def test_validation_lists_missing_inputs(self):
        result = self.rt.execute("BookHaircut", actor="Customer",
                                 inputs={"barber": "Ada"})
        self.assertFalse(result["ok"])
        self.assertEqual(result["http_status"], 422)
        self.assertEqual(result["error"]["code"], "validation_failed")
        self.assertEqual(result["error"]["missing"], ["service", "slot"])

    def test_unknown_operation_is_structured(self):
        result = self.rt.execute("Dance", actor="Customer", inputs={})
        self.assertFalse(result["ok"])
        self.assertEqual(result["http_status"], 404)
        self.assertEqual(result["error"]["code"], "unknown_operation")

    def test_token_scoped_to_actor(self):
        token = self.rt.issue_token("Customer")
        self.assertTrue(self.book(token=token)["ok"])
        bad = self.book(token="whole_not_a_real_token")
        self.assertEqual(bad["http_status"], 401)
        self.assertEqual(bad["error"]["code"], "unauthenticated")
        # A Customer token does not authenticate a different actor.
        other = self.rt.execute("BookHaircut", actor="Barber",
                                inputs={"barber": "Ada", "service": "Cut",
                                        "slot": "11:00"}, token=token)
        self.assertEqual(other["error"]["code"], "unauthenticated")
        with self.assertRaises(ValueError):
            self.rt.issue_token("Nobody")

    def test_require_auth_rejects_tokenless(self):
        rt = WholeRuntime(load_barbershop(), require_auth=True)
        try:
            denied = rt.execute("BookHaircut", actor="Customer",
                                inputs={"barber": "Ada", "service": "Cut",
                                        "slot": "10:00"})
            self.assertEqual(denied["http_status"], 401)
            token = rt.issue_token("Customer")
            allowed = rt.execute("BookHaircut", actor="Customer",
                                 inputs={"barber": "Ada", "service": "Cut",
                                         "slot": "10:00"}, token=token)
            self.assertTrue(allowed["ok"], allowed)
        finally:
            rt.close()

    def test_idempotency_replay_no_duplicate(self):
        first = self.book(idempotency_key="req-1")
        replay = self.book(idempotency_key="req-1")
        self.assertTrue(first["ok"] and replay["ok"])
        self.assertFalse(first["replayed"])
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["record_id"], first["record_id"])
        self.assertEqual(len(self.rt.list_records("Booking")), 1)
        # Replay appends no second event.
        self.assertEqual(len(self.rt.audit_log()), 1)
        # Same key, different operation: conflict, not silent replay.
        conflict = self.rt.execute("CancelBooking", actor="Customer",
                                   inputs={"booking": first["record_id"]},
                                   idempotency_key="req-1")
        self.assertEqual(conflict["http_status"], 409)
        self.assertEqual(conflict["error"]["code"], "idempotency_conflict")

    def test_cancel_moves_record_to_cancelled(self):
        booked = self.book()
        cancelled = self.rt.execute(
            "CancelBooking", actor="Customer",
            inputs={"booking": booked["record_id"]})
        self.assertTrue(cancelled["ok"], cancelled)
        self.assertEqual(cancelled["record"]["status"], "cancelled")
        self.assertEqual(self.rt.list_records("Booking")[0]["status"],
                         "cancelled")

    def test_audit_log_grows_on_success_and_denial(self):
        self.book()
        self.book(actor="Barber")                      # denied
        self.rt.execute("BookHaircut", actor="Customer", inputs={})  # invalid
        log = self.rt.audit_log()
        self.assertEqual(len(log), 3)
        self.assertEqual([e["seq"] for e in log], [1, 2, 3])
        self.assertTrue(log[0]["result"]["ok"])
        self.assertEqual(log[1]["result"]["error"]["code"],
                         "permission_denied")
        self.assertEqual(log[2]["result"]["error"]["code"],
                         "validation_failed")

    def test_money_operation_warns_without_idempotency_key(self):
        self.rt.grant_consent("Customer", "PaymentConsent")
        booked = self.book()
        paid = self.rt.execute("Pay", actor="Customer",
                               inputs={"booking": booked["record_id"],
                                       "method": "cash"})
        self.assertTrue(paid["ok"], paid)
        self.assertTrue(any("idempotency" in w
                            for w in paid.get("warnings", [])))
        # mark Booking paid sets the flag, keeps lifecycle status.
        record = self.rt.list_records("Booking")[0]
        self.assertTrue(record["data"]["paid"])
        self.assertEqual(record["status"], "confirmed")


class ConsentTest(unittest.TestCase):
    def setUp(self):
        self.rt = WholeRuntime(CONSENT_GRAPH)
        booked = self.rt.execute("BookHaircut", actor="Customer",
                                 inputs={"service": "Cut", "price": 5000})
        self.booking_id = booked["record_id"]

    def tearDown(self):
        self.rt.close()

    def pay(self, amount=5000, **kw):
        return self.rt.execute(
            "Pay", actor="Customer",
            inputs={"booking": self.booking_id, "method": "card",
                    "amount": amount}, **kw)

    def test_consent_blocks_then_grant_allows(self):
        blocked = self.pay(idempotency_key="pay-1")
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["http_status"], 403)
        self.assertEqual(blocked["error"]["code"], "consent_required")
        # Non-consent operations are unaffected.
        self.assertTrue(self.rt.execute(
            "BookHaircut", actor="Customer",
            inputs={"service": "Beard", "price": 3000})["ok"])
        grant = self.rt.grant_consent("Customer", "payments",
                                      {"max_amount": 10000})
        self.assertTrue(grant["ok"])
        # Denied attempt did not claim the idempotency key.
        allowed = self.pay(idempotency_key="pay-1")
        self.assertTrue(allowed["ok"], allowed)
        self.assertFalse(allowed["replayed"])
        replay = self.pay(idempotency_key="pay-1")
        self.assertTrue(replay["replayed"])

    def test_consent_limit_and_revoke(self):
        grant = self.rt.grant_consent("Customer", "Pay",
                                      {"max_amount": 4000})
        over = self.pay(amount=5000)
        self.assertEqual(over["error"]["code"], "consent_limit_exceeded")
        self.assertTrue(self.pay(amount=3500)["ok"])
        self.rt.revoke_consent(grant["id"])
        blocked = self.pay(amount=100)
        self.assertEqual(blocked["error"]["code"], "consent_required")


class HttpServerTest(unittest.TestCase):
    def setUp(self):
        self.server = make_server(load_barbershop(), host="127.0.0.1",
                                  port=0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.server.runtime.close()
        self.thread.join(timeout=5)

    def request(self, method, path, body=None, token=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", data=data, method=method,
            headers={"Content-Type": "application/json"})
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                raw = resp.read().decode()
                ctype = resp.headers.get_content_type()
                return resp.status, (json.loads(raw)
                                     if ctype == "application/json" else raw)
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode()
            try:
                return exc.code, json.loads(raw)
            except ValueError:
                return exc.code, raw

    def test_root_serves_web_app(self):
        status, page = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("Barbershop", page)

    def test_graph_and_operations_endpoints(self):
        status, payload = self.request("GET", "/api/graph")
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        names = {n["name"] for n in payload["graph"]["nodes"]}
        self.assertIn("BookHaircut", names)

        status, payload = self.request("GET", "/api/operations")
        self.assertEqual(status, 200)
        ops = {o["name"]: o for o in payload["operations"]}
        self.assertEqual(set(ops), {"BookHaircut", "CancelBooking", "Pay"})
        self.assertEqual(ops["BookHaircut"]["actor"], "Customer")
        self.assertEqual(ops["BookHaircut"]["input"],
                         ["barber", "service", "slot"])

    def test_token_permission_and_create_over_http(self):
        status, payload = self.request("POST", "/api/tokens",
                                       {"actor": "Customer"})
        self.assertEqual(status, 201)
        token = payload["token"]

        # Wrong actor: 403 structured error.
        status, payload = self.request(
            "POST", "/api/operations/BookHaircut",
            {"actor": "Barber",
             "inputs": {"barber": "Ada", "service": "Cut", "slot": "10:00"}})
        self.assertEqual(status, 403)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["code"], "permission_denied")

        # Bad token: 401.
        status, payload = self.request(
            "POST", "/api/operations/BookHaircut",
            {"actor": "Customer",
             "inputs": {"barber": "Ada", "service": "Cut", "slot": "10:00"}},
            token="whole_bogus")
        self.assertEqual(status, 401)
        self.assertEqual(payload["error"]["code"], "unauthenticated")

        # Right actor + token: creates the record.
        status, payload = self.request(
            "POST", "/api/operations/BookHaircut",
            {"actor": "Customer",
             "inputs": {"barber": "Ada", "service": "Cut", "slot": "10:00"},
             "idempotency_key": "http-1"}, token=token)
        self.assertEqual(status, 200, payload)
        self.assertTrue(payload["ok"])
        record_id = payload["record_id"]

        # Idempotent replay over HTTP: same record, flagged.
        status, payload = self.request(
            "POST", "/api/operations/BookHaircut",
            {"actor": "Customer",
             "inputs": {"barber": "Ada", "service": "Cut", "slot": "10:00"},
             "idempotency_key": "http-1"}, token=token)
        self.assertEqual(status, 200)
        self.assertTrue(payload["replayed"])
        self.assertEqual(payload["record_id"], record_id)

    def test_validation_and_unknown_routes_over_http(self):
        status, payload = self.request(
            "POST", "/api/operations/BookHaircut",
            {"actor": "Customer", "inputs": {"barber": "Ada"}})
        self.assertEqual(status, 422)
        self.assertEqual(payload["error"]["missing"], ["service", "slot"])

        status, payload = self.request("POST", "/api/operations/Nope",
                                       {"actor": "Customer", "inputs": {}})
        self.assertEqual(status, 404)
        self.assertEqual(payload["error"]["code"], "unknown_operation")

        status, payload = self.request("GET", "/api/records/Nope")
        self.assertEqual(status, 404)
        self.assertEqual(payload["error"]["code"], "unknown_entity")

        status, payload = self.request("GET", "/api/nowhere")
        self.assertEqual(status, 404)
        self.assertFalse(payload["ok"])

    def test_records_and_audit_endpoints(self):
        self.request("POST", "/api/operations/BookHaircut",
                     {"actor": "Customer",
                      "inputs": {"barber": "Ada", "service": "Cut",
                                 "slot": "10:00"}})
        status, payload = self.request("GET", "/api/records/Booking")
        self.assertEqual(status, 200)
        self.assertEqual(payload["entity"], "Booking")
        self.assertEqual(len(payload["records"]), 1)
        self.assertEqual(payload["records"][0]["status"], "confirmed")

        status, payload = self.request("GET", "/api/audit")
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["audit"]), 1)
        self.assertEqual(payload["audit"][0]["operation"], "BookHaircut")
        self.assertTrue(payload["audit"][0]["result"]["ok"])


class HttpConsentTest(unittest.TestCase):
    def test_consent_block_grant_and_revoke_over_http(self):
        server = make_server(CONSENT_GRAPH, host="127.0.0.1", port=0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def request(method, path, body=None):
            data = json.dumps(body).encode() if body is not None else None
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}{path}", data=data, method=method,
                headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=5) as resp:
                    return resp.status, json.loads(resp.read().decode())
            except urllib.error.HTTPError as exc:
                return exc.code, json.loads(exc.read().decode())

        try:
            _, booked = request("POST", "/api/operations/BookHaircut",
                                {"actor": "Customer",
                                 "inputs": {"service": "Cut", "price": 5000}})
            pay_body = {"actor": "Customer",
                        "inputs": {"booking": booked["record_id"],
                                   "method": "card", "amount": 5000},
                        "idempotency_key": "pay-http-1"}
            status, payload = request("POST", "/api/operations/Pay", pay_body)
            self.assertEqual(status, 403)
            self.assertEqual(payload["error"]["code"], "consent_required")

            status, payload = request(
                "POST", "/api/consents",
                {"actor": "Customer", "scope": "payments",
                 "limits": {"max_amount": 10000}})
            self.assertEqual(status, 201)
            consent_id = payload["consent_id"]

            status, payload = request("POST", "/api/operations/Pay", pay_body)
            self.assertEqual(status, 200, payload)
            self.assertTrue(payload["ok"])

            status, payload = request("DELETE",
                                      f"/api/consents/{consent_id}")
            self.assertEqual(status, 200)
            self.assertTrue(payload["revoked"])

            pay_body["idempotency_key"] = "pay-http-2"
            status, payload = request("POST", "/api/operations/Pay", pay_body)
            self.assertEqual(status, 403)
            self.assertEqual(payload["error"]["code"], "consent_required")
        finally:
            server.shutdown()
            server.server_close()
            server.runtime.close()
            thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
