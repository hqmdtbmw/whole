"""v0.9 Lane 1 runtime wiring: tenancy, federation, notifications,
live SSE, clock/schedule execution."""
import http.client
import json
import os
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole import federation
from whole.identity import IdentityError
from whole.parser import parse
from whole.runtime import WholeRuntime, make_server
from whole.sync import SyncNode
from whole.tenancy import TenancyError

SHOP = parse("""
product Shop {
  outcome: "Customers book and pay."
  targets: [web, server, agent_mcp]
}
actor Customer
actor Barber
actor Owner extends Barber
entity Booking {
  fields: [customer, service, price, email, status]
  lifecycle: [requested, confirmed, completed, cancelled]
}
operation Book {
  actor: Customer
  input: [customer, service, price, email]
  effect: "create Booking with status confirmed"
  failure: "SlotTaken: offer alternatives"
}
operation Complete {
  actor: Barber
  input: [booking]
  effect: "move Booking to completed"
  failure: "NotFound: explain"
}
operation Reprice {
  actor: Barber
  input: [booking, price]
  effect: "set Booking.price to price"
  failure: "NotFound: explain"
}
operation Pay {
  actor: Customer
  input: [booking, amount]
  effect: "mark Booking paid"
  failure: "PaymentFailed: retry"
}
consent AgentPayments {
  scope: payments
  operations: [Pay]
}
notification BookingConfirmed {
  actor: Customer
  channel: email
  operation: Book
  recipient_field: email
  consent: "opted in at booking; revocable"
  subject: "Booked: {service}"
  template: "Hi {customer}, your {service} is booked (#{record_id})."
}
subscription BookingsLive {
  actor: Barber
  channel: bookings
  entity: Booking
  events: [created, updated]
  empty: "no bookings yet"
}
view BookingCount {
  entity: Booking
  group_by: [service]
  aggregate: ["count as bookings"]
  actor: Barber
  empty: "none"
}
""")

BOOK = {"customer": "Ada", "service": "Cut", "price": 5000,
        "email": "ada@example.com"}


def book(rt, tenant="acme", **kw):
    args = dict(actor="Customer", inputs=dict(BOOK), tenant_id=tenant)
    args.update(kw)
    return rt.execute("Book", **args)


class TenancyTest(unittest.TestCase):
    def setUp(self):
        self.rt = WholeRuntime(SHOP, multi_tenant=True)

    def tearDown(self):
        self.rt.close()

    def test_records_stamped_and_isolated_everywhere(self):
        a = book(self.rt, "acme", idempotency_key="req-1")
        # Same idempotency key in another tenant is a fresh execution,
        # not a replay and not a conflict.
        b = book(self.rt, "beta", idempotency_key="req-1",
                 inputs={**BOOK, "customer": "Bee",
                         "email": "bee@example.com"})
        self.assertTrue(a["ok"], a)
        self.assertTrue(b["ok"], b)
        self.assertFalse(b["replayed"])
        self.assertNotEqual(a["record_id"], b["record_id"])
        self.assertEqual(a["record"]["tenant_id"], "acme")
        self.assertEqual(a["record"]["data"]["tenant_id"], "acme")
        self.assertEqual(a["tenant_id"], "acme")
        # Replay inside the tenant still replays.
        again = book(self.rt, "acme", idempotency_key="req-1")
        self.assertTrue(again["replayed"])
        self.assertEqual(again["record_id"], a["record_id"])
        # List / get / view / audit filtered.
        self.assertEqual(
            [r["data"]["customer"]
             for r in self.rt.list_records("Booking", tenant_id="acme")],
            ["Ada"])
        self.assertIsNone(self.rt.get_record(
            "Booking", a["record_id"], tenant_id="beta"))
        self.assertIsNotNone(self.rt.get_record(
            "Booking", a["record_id"], tenant_id="acme"))
        view = self.rt.evaluate_view("BookingCount", tenant_id="beta")
        self.assertEqual(view["rows"][0]["bookings"], 1)
        audit_a = self.rt.audit_log(tenant_id="acme")
        self.assertTrue(audit_a)
        self.assertTrue(all(e.get("tenant_id") == "acme"
                            for e in audit_a))
        self.assertEqual(
            {e["idempotency_key"] for e in audit_a
             if e["operation"] == "Book"}, {"req-1"})
        # Untagged scope sees neither tenant's records.
        self.assertEqual(self.rt.list_records("Booking"), [])

    def test_cross_tenant_operation_target_is_404_not_403(self):
        a = book(self.rt, "acme")
        rid = a["record_id"]
        for op, inputs in (("Complete", {"booking": rid}),
                           ("Reprice", {"booking": rid, "price": 1}),
                           ("Complete", {"booking": 999999, "customer": "Ada"})):
            result = self.rt.execute(op, actor="Barber", inputs=inputs,
                                     tenant_id="beta")
            self.assertFalse(result["ok"], result)
            self.assertEqual(result["http_status"], 404, result)
            self.assertEqual(result["error"]["code"],
                             "record_not_found")
            self.assertNotIn("acme", json.dumps(result))
        # The record is untouched; the owning tenant can complete it.
        self.assertEqual(self.rt.get_record(
            "Booking", rid, tenant_id="acme")["status"], "confirmed")
        done = self.rt.execute("Complete", actor="Barber",
                               inputs={"booking": rid},
                               tenant_id="acme")
        self.assertTrue(done["ok"], done)

    def test_input_tenant_id_spoof_overridden(self):
        result = book(self.rt, "acme",
                      inputs={**BOOK, "tenant_id": "beta"})
        self.assertEqual(result["record"]["data"]["tenant_id"], "acme")
        self.assertEqual(self.rt.list_records("Booking",
                                              tenant_id="beta"), [])

    def test_consent_and_token_tenant_scoped(self):
        a = book(self.rt, "acme")
        grant = self.rt.grant_consent("Customer", "payments",
                                      tenant_id="acme")
        denied = self.rt.execute(
            "Pay", actor="Customer",
            inputs={"booking": a["record_id"], "amount": 5000},
            tenant_id="beta")
        self.assertEqual(denied["error"]["code"], "consent_required")
        # Cross-tenant revoke is indistinguishable from missing.
        self.assertFalse(self.rt.revoke_consent(
            grant["id"], tenant_id="beta")["ok"])
        paid = self.rt.execute(
            "Pay", actor="Customer",
            inputs={"booking": a["record_id"], "amount": 5000},
            tenant_id="acme")
        self.assertTrue(paid["ok"], paid)
        self.assertTrue(self.rt.revoke_consent(
            grant["id"], tenant_id="acme")["ok"])

        rt = WholeRuntime(SHOP, multi_tenant=True, require_auth=True)
        try:
            token = rt.issue_token("Customer", tenant_id="acme")
            bad = book(rt, "beta", token=token)
            self.assertEqual(bad["http_status"], 401)
            self.assertTrue(book(rt, "acme", token=token)["ok"])
        finally:
            rt.close()

    def test_require_tenant_and_invalid_tenant(self):
        rt = WholeRuntime(SHOP, require_tenant=True)
        try:
            missing = rt.execute("Book", actor="Customer",
                                 inputs=dict(BOOK))
            self.assertEqual(missing["http_status"], 400)
            self.assertEqual(missing["error"]["code"],
                             "tenant_required")
            invalid = book(rt, "Bad Tenant!")
            self.assertEqual(invalid["error"]["code"], "invalid_tenant")
            with self.assertRaises(TenancyError):
                rt.list_records("Booking")
            self.assertTrue(book(rt, "acme")["ok"])
        finally:
            rt.close()

    def test_disabled_tenancy_unchanged(self):
        rt = WholeRuntime(SHOP)
        try:
            result = rt.execute("Book", actor="Customer",
                                inputs=dict(BOOK), tenant_id="acme")
            self.assertTrue(result["ok"], result)
            self.assertNotIn("tenant_id", result)
            self.assertNotIn("tenant_id", result["record"])
            self.assertNotIn("tenant_id", result["record"]["data"])
            self.assertEqual(len(rt.list_records("Booking")), 1)
        finally:
            rt.close()

    def test_identity_roles_grants_sessions_tenant_scoped(self):
        rt = WholeRuntime(SHOP, multi_tenant=True,
                          require_identity=True)
        try:
            person = rt.create_person("Ada", person_id="ada")
            rt.assign_person_role("ada", "Customer", tenant_id="acme")
            rt.grant_capability("ada", "Book", entity="Booking",
                                tenant_id="acme")
            self.assertEqual(rt.person_roles("ada", tenant_id="acme"),
                             ["Customer"])
            self.assertEqual(rt.person_roles("ada", tenant_id="beta"),
                             [])
            self.assertEqual(len(rt.capability_grants(
                "ada", tenant_id="acme")), 1)
            self.assertEqual(rt.capability_grants(
                "ada", tenant_id="beta"), [])
            bound = rt.issue_person_token("ada", tenant_id="acme")
            ok = rt.execute("Book", inputs=dict(BOOK),
                            person_token=bound["token"],
                            tenant_id="acme")
            self.assertTrue(ok["ok"], ok)
            # Tenant-bound session under another tenant: invalid token,
            # no existence leak.
            cross = rt.execute("Book", inputs=dict(BOOK),
                               person_token=bound["token"],
                               tenant_id="beta")
            self.assertEqual(cross["http_status"], 401)
            self.assertEqual(cross["error"]["code"],
                             "person_token_invalid")
            # Unbound session: authenticated, but no beta role/grant.
            unbound = rt.issue_person_token("ada")
            denied = rt.execute("Book", inputs=dict(BOOK),
                                person_token=unbound["token"],
                                tenant_id="beta")
            self.assertEqual(denied["http_status"], 403)
            # Sharing another tenant's record reads as missing.
            with self.assertRaises(IdentityError) as ctx:
                rt.share_record("Booking", ok["record_id"],
                                owner_id="ada", grantee_id="bee",
                                tenant_id="beta")
            self.assertEqual(ctx.exception.code, "record_unknown")
        finally:
            rt.close()

    def test_sync_tenant_tagging_export_import(self):
        node_a = SyncNode(self.rt, node_id="node-a", tenant_id="acme")
        book(self.rt, "acme")
        book(self.rt, "beta", inputs={**BOOK, "customer": "Bee"})
        envelope = node_a.export_events()
        self.assertEqual(envelope["tenant_id"], "acme")
        self.assertTrue(envelope["events"])
        self.assertTrue(all(e.get("tenant_id") == "acme"
                            for e in envelope["events"]))
        rt_b = WholeRuntime(SHOP, multi_tenant=True)
        try:
            node_b = SyncNode(rt_b, node_id="node-b", tenant_id="acme")
            report = node_b.import_events(envelope)
            self.assertGreaterEqual(report["applied"], 1)
            self.assertEqual(
                [r["data"]["customer"] for r in
                 rt_b.list_records("Booking", tenant_id="acme")],
                ["Ada"])
            self.assertEqual(rt_b.list_records("Booking",
                                               tenant_id="beta"), [])
            # A beta envelope is rejected event-by-event by an acme node.
            beta_env = node_a.export_events(tenant_id="beta")
            report2 = node_b.import_events(beta_env)
            self.assertEqual(report2["applied"], 0)
            self.assertTrue(report2["rejected"])
        finally:
            rt_b.close()


FED_GRAPH = parse("""
product Store {
  outcome: "Checkout charges through Payments."
  targets: [web, server]
}
actor Customer
entity Order {
  fields: [item, amount, status]
  lifecycle: [placed, paid]
}
operation Checkout {
  actor: Customer
  input: [item, amount]
  effect: "create Order with status placed"
  failure: "ChargeFailed: keep the cart"
  federation_product: Payments
  federation_operation: Charge
  federation_inputs: [amount]
}
""")

CALLEE_GRAPH = parse("""
product Payments {
  outcome: "Charge cards."
  targets: [server]
}
actor Cashier
entity Charge {
  fields: [amount, status]
  lifecycle: [pending, settled]
}
operation Charge {
  actor: Cashier
  input: [amount]
  effect: "create Charge with status settled"
  failure: "Declined: explain"
}
""")

CONTRACT = {"product": "Payments", "operation": "Charge",
            "inputs": {"amount": "Money"},
            "outputs": {"ok": "Boolean", "record_id": "Id optional"},
            "consent_required": True, "consent_scope": "payments"}


class FederationTest(unittest.TestCase):
    def _pair(self, callee_consent=True, **runtime_kw):
        callee = WholeRuntime(CALLEE_GRAPH)
        self.addCleanup(callee.close)
        endpoint = federation.runtime_endpoint(
            callee, [CONTRACT], actor_map={"Customer": "Cashier"},
            consent_hook=lambda ctx: callee_consent)
        rt = WholeRuntime(FED_GRAPH, federation_contracts=[CONTRACT],
                          federation_transport=endpoint, **runtime_kw)
        self.addCleanup(rt.close)
        return rt, callee, endpoint

    def test_success_dual_audit_and_outputs(self):
        rt, callee, endpoint = self._pair()
        rt.grant_consent("Customer", "payments")
        result = rt.execute("Checkout", actor="Customer",
                            inputs={"item": "Shoes", "amount": 7000})
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["federation"]["ok"])
        self.assertEqual(result["federation"]["outputs"]["ok"], True)
        self.assertEqual(len(rt.list_records("Order")), 1)
        self.assertEqual(len(callee.list_records("Charge")), 1)
        ops = [e["operation"] for e in rt.audit_log()]
        self.assertIn("__federation__:Charge", ops)
        self.assertIn("Checkout", ops)
        self.assertEqual(len(endpoint.audit.entries()), 1)
        self.assertEqual(len(rt.federation_audit()), 1)

    def test_caller_consent_denied_atomic(self):
        rt, callee, endpoint = self._pair()
        result = rt.execute("Checkout", actor="Customer",
                            inputs={"item": "Shoes", "amount": 7000})
        self.assertFalse(result["ok"])
        self.assertEqual(result["http_status"], 403)
        self.assertEqual(result["error"]["code"],
                         "federation_consent_denied")
        self.assertEqual(rt.list_records("Order"), [])
        self.assertEqual(callee.list_records("Charge"), [])
        self.assertEqual(endpoint.audit.entries(), [])

    def test_callee_consent_denied_atomic(self):
        rt, callee, _ = self._pair(callee_consent=False)
        rt.grant_consent("Customer", "payments")
        result = rt.execute("Checkout", actor="Customer",
                            inputs={"item": "Shoes", "amount": 7000})
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"],
                         "federation_consent_denied")
        self.assertEqual(rt.list_records("Order"), [])
        self.assertEqual(callee.list_records("Charge"), [])
        ops = [e["operation"] for e in rt.audit_log()]
        self.assertIn("__federation__:Charge", ops)

    def test_transport_failure_atomic_and_optional_continues(self):
        def boom(request):
            return {"ok": False,
                    "error": {"code": "callee_failure",
                              "message": "secret internals"}}
        rt = WholeRuntime(FED_GRAPH, federation_contracts=[CONTRACT],
                          federation_transport=boom)
        self.addCleanup(rt.close)
        rt.grant_consent("Customer", "payments")
        result = rt.execute("Checkout", actor="Customer",
                            inputs={"item": "Shoes", "amount": 7000})
        self.assertFalse(result["ok"])
        self.assertEqual(result["http_status"], 502)
        self.assertEqual(rt.list_records("Order"), [])

        optional_graph = parse(FED_GRAPH_SRC_OPTIONAL)
        rt2 = WholeRuntime(optional_graph,
                           federation_contracts=[CONTRACT],
                           federation_transport=boom)
        self.addCleanup(rt2.close)
        rt2.grant_consent("Customer", "payments")
        result2 = rt2.execute("Checkout", actor="Customer",
                              inputs={"item": "Shoes", "amount": 7000})
        self.assertTrue(result2["ok"], result2)
        self.assertFalse(result2["federation"]["ok"])
        self.assertEqual(len(rt2.list_records("Order")), 1)


FED_GRAPH_SRC_OPTIONAL = """
product Store {
  outcome: "Checkout charges through Payments."
  targets: [web, server]
}
actor Customer
entity Order {
  fields: [item, amount, status]
  lifecycle: [placed, paid]
}
operation Checkout {
  actor: Customer
  input: [item, amount]
  effect: "create Order with status placed"
  failure: "ChargeFailed: keep the cart"
  federation_product: Payments
  federation_operation: Charge
  federation_inputs: [amount]
  federation_optional: true
}
"""


class NotificationTest(unittest.TestCase):
    def test_consent_denied_then_delivered_tenant_scoped(self):
        rt = WholeRuntime(SHOP, multi_tenant=True)
        self.addCleanup(rt.close)
        denied = book(rt, "acme")
        self.assertTrue(denied["ok"], denied)  # operation not rolled back
        entry = denied["notifications"][0]
        self.assertEqual(entry["status"], "failed")
        self.assertEqual(entry["reason"], "consent_denied")
        self.assertEqual(len(rt.list_records("Booking",
                                             tenant_id="acme")), 1)
        ops = [e["operation"] for e in rt.audit_log(tenant_id="acme")]
        self.assertIn("__notification__:BookingConfirmed", ops)

        rt.grant_notification_consent("ada@example.com", ["email"],
                                      tenant_id="acme")
        sent = book(rt, "acme", inputs={**BOOK, "service": "Shave"})
        entry = sent["notifications"][0]
        self.assertEqual(entry["status"], "sent")
        self.assertIn("Ada", entry["body"])
        self.assertIn("Shave", entry["body"])
        # Consent in acme does not carry to beta.
        beta = book(rt, "beta")
        self.assertEqual(beta["notifications"][0]["reason"],
                         "consent_denied")
        ledger = rt.notification_ledger(tenant_id="acme")
        self.assertEqual([d["status"] for d in ledger],
                         ["failed", "sent"])
        self.assertTrue(all(d["tenant_id"] == "acme" for d in ledger))
        self.assertTrue(rt.notification_audit(tenant_id="acme"))
        # Revoke blocks the next delivery (re-checked at deliver time).
        rt.revoke_notification_consent("ada@example.com", ["email"],
                                       tenant_id="acme")
        again = book(rt, "acme")
        self.assertEqual(again["notifications"][0]["reason"],
                         "consent_denied")

    def test_required_notification_preflights(self):
        graph = parse("""
product Shop {
  outcome: "Book."
  targets: [web, server]
}
actor Customer
entity Booking {
  fields: [customer, email, status]
  lifecycle: [requested, confirmed]
}
operation Book {
  actor: Customer
  input: [customer, email]
  effect: "create Booking with status confirmed"
  failure: "Nope"
}
notification MustSend {
  actor: Customer
  channel: email
  operation: Book
  recipient_field: email
  required: true
  consent: "opted in"
  subject: "Hi"
  template: "Hi {customer}"
}
""")
        rt = WholeRuntime(graph)
        self.addCleanup(rt.close)
        inputs = {"customer": "Ada", "email": "ada@example.com"}
        denied = rt.execute("Book", actor="Customer", inputs=inputs)
        self.assertFalse(denied["ok"])
        self.assertEqual(denied["error"]["code"],
                         "notification_consent_denied")
        self.assertEqual(rt.list_records("Booking"), [])
        rt.grant_notification_consent("ada@example.com", ["email"])
        ok = rt.execute("Book", actor="Customer", inputs=inputs)
        self.assertTrue(ok["ok"], ok)
        self.assertEqual(ok["notifications"][0]["status"], "sent")


class SseTest(unittest.TestCase):
    def _server(self, **kw):
        server = make_server(SHOP, port=0, multi_tenant=True, **kw)
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(server.runtime.close)
        return server, server.server_address[1]

    def test_events_since_tenant_channel_filter_monotonic(self):
        rt = WholeRuntime(SHOP, multi_tenant=True)
        self.addCleanup(rt.close)
        book(rt, "acme")
        book(rt, "beta")
        acme = rt.events_since(0, channel="bookings", tenant_id="acme")
        self.assertEqual(len(acme), 1)
        self.assertEqual(acme[0]["type"], "created")
        self.assertEqual(acme[0]["tenant_id"], "acme")
        all_events = rt.events_since(0, channel="operations",
                                     tenant_id="beta")
        # created + notification outcome, both beta-scoped.
        self.assertEqual([e["type"] for e in all_events],
                         ["notification", "created"])
        ids = [e["id"] for e in rt.events_since(0, tenant_id="acme")]
        self.assertEqual(ids, sorted(ids))
        self.assertEqual(rt.events_since(ids[-1], tenant_id="acme"), [])

    def test_http_replay_resume_and_tenant_filter(self):
        server, port = self._server()
        book(server.runtime, "acme")
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/api/events?channel=bookings&since=0"
                            "&timeout=0.3&heartbeat=0.1",
                     headers={"X-Whole-Tenant": "acme"})
        body = conn.getresponse().read().decode()
        conn.close()
        self.assertIn("event: created", body)
        self.assertIn('"tenant_id": "acme"', body)
        self.assertIn(": heartbeat", body)
        # Beta sees none of acme's events.
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/api/events?channel=bookings&since=0"
                            "&timeout=0.3&heartbeat=0.1",
                     headers={"X-Whole-Tenant": "beta"})
        body = conn.getresponse().read().decode()
        conn.close()
        self.assertNotIn("created", body)
        # Last-Event-ID resume: nothing after the last id.
        last = server.runtime.events_since(
            0, channel="bookings", tenant_id="acme")[-1]["id"]
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/api/events?channel=bookings"
                            "&timeout=0.3&heartbeat=0.1",
                     headers={"X-Whole-Tenant": "acme",
                              "Last-Event-ID": str(last)})
        body = conn.getresponse().read().decode()
        conn.close()
        self.assertNotIn("event: created", body)

    def test_http_live_push(self):
        server, port = self._server()
        received = []

        def reader():
            conn = http.client.HTTPConnection("127.0.0.1", port,
                                              timeout=5)
            conn.request("GET", "/api/events?channel=bookings&live=1"
                                "&timeout=3&heartbeat=0.2",
                         headers={"X-Whole-Tenant": "acme"})
            resp = conn.getresponse()
            deadline = time.time() + 4
            while time.time() < deadline:
                line = resp.readline().decode()
                if not line:
                    break
                received.append(line)
                if "created" in line:
                    break
            conn.close()

        thread = threading.Thread(target=reader, daemon=True)
        thread.start()
        # Deterministic subscribe barrier (rc7 flake hunt): wait
        # for the first heartbeat line instead of sleeping a fixed
        # 0.3s and hoping the reader connected before the booking.
        deadline = time.time() + 4
        while time.time() < deadline and not received:
            time.sleep(0.01)
        self.assertTrue(received, "SSE reader never connected")
        book(server.runtime, "acme")
        thread.join(timeout=5)
        self.assertTrue(any("created" in line for line in received),
                        received)


CLOCK_GRAPH = parse("""
product Shop {
  outcome: "Reminders fire."
  targets: [server]
}
actor Barber
entity Reminder {
  fields: [scheduled_for, status]
  lifecycle: [pending, sent]
}
operation SendReminder {
  actor: Barber
  input: [scheduled_for]
  effect: "create Reminder with status sent"
  failure: "Nope"
}
clock ReminderClock {
  duration: "10m"
  expiry: SendReminder
  start: "2026-01-01T09:00:00+00:00"
}
""")

SCHEDULE_GRAPH = parse("""
product Shop {
  outcome: "Daily digest."
  targets: [server]
}
actor Barber
entity Digest {
  fields: [scheduled_for, status]
  lifecycle: [pending, sent]
}
operation SendDigest {
  actor: Barber
  input: [scheduled_for]
  effect: "create Digest with status sent"
  failure: "Nope"
}
workflow DailyDigest {
  schedule: daily
  start: "2026-01-01T09:00:00+00:00"
  steps: [SendDigest]
}
""")


class ClockTest(unittest.TestCase):
    def test_duration_clock_fires_once_idempotent(self):
        rt = WholeRuntime(CLOCK_GRAPH)
        self.addCleanup(rt.close)
        early = rt.tick("2026-01-01T09:05:00+00:00")
        self.assertEqual(early["fired"], [])
        due = rt.tick("2026-01-01T09:10:00+00:00")
        self.assertEqual(len(due["fired"]), 1, due)
        self.assertTrue(due["fired"][0]["result"]["ok"])
        self.assertEqual(len(rt.list_records("Reminder")), 1)
        again = rt.tick("2026-01-01T09:10:00+00:00")
        self.assertEqual(again["fired"], [])
        self.assertEqual(len(rt.list_records("Reminder")), 1)
        ops = [e["operation"] for e in rt.audit_log()]
        self.assertIn("__clock__:ReminderClock", ops)
        self.assertIn("SendReminder", ops)
        clock_events = [e for e in rt.events_since(0)
                        if e["type"] == "clock"]
        self.assertTrue(clock_events)

    def test_schedule_recurrence_occurrences(self):
        rt = WholeRuntime(SCHEDULE_GRAPH)
        self.addCleanup(rt.close)
        result = rt.tick("2026-01-03T10:00:00+00:00")
        self.assertEqual(len(result["fired"]), 3, result)
        self.assertEqual(len(rt.list_records("Digest")), 3)
        again = rt.tick("2026-01-03T10:00:00+00:00")
        self.assertEqual(again["fired"], [])
        self.assertEqual(len(rt.list_records("Digest")), 3)
        nxt = rt.tick("2026-01-04T09:30:00+00:00")
        self.assertEqual(len(nxt["fired"]), 1, nxt)
        self.assertEqual(len(rt.list_records("Digest")), 4)

    def test_unanchored_clock_baselines_then_fires(self):
        graph = parse("""
product Shop {
  outcome: "Reminders fire."
  targets: [server]
}
actor Barber
entity Reminder {
  fields: [scheduled_for, status]
  lifecycle: [pending, sent]
}
operation SendReminder {
  actor: Barber
  input: [scheduled_for]
  effect: "create Reminder with status sent"
  failure: "Nope"
}
clock ReminderClock {
  duration: "10m"
  expiry: SendReminder
}
""")
        rt = WholeRuntime(graph)
        self.addCleanup(rt.close)
        t0 = datetime(2026, 1, 1, 9, 0, tzinfo=timezone.utc)
        self.assertEqual(rt.tick(t0)["fired"], [])
        self.assertEqual(
            len(rt.tick(t0 + timedelta(minutes=11))["fired"]), 1)

    def test_background_scheduler_flag(self):
        graph = parse("""
product Shop {
  outcome: "Reminders fire."
  targets: [server]
}
actor Barber
entity Reminder {
  fields: [scheduled_for, status]
  lifecycle: [pending, sent]
}
operation SendReminder {
  actor: Barber
  input: [scheduled_for]
  effect: "create Reminder with status sent"
  failure: "Nope"
}
clock ReminderClock {
  duration: "1s"
  expiry: SendReminder
  start: "2020-01-01T09:00:00+00:00"
}
""")
        server = make_server(graph, port=0, scheduler=True,
                             scheduler_interval=0.05)
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        try:
            deadline = time.time() + 5
            while time.time() < deadline:
                if server.runtime.list_records("Reminder"):
                    break
                time.sleep(0.05)
            self.assertEqual(
                len(server.runtime.list_records("Reminder")), 1)
        finally:
            server.shutdown()
            server.server_close()
            server.runtime.close()


class HttpTenantTest(unittest.TestCase):
    def _server(self, **kw):
        server = make_server(SHOP, port=0, **kw)
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(server.runtime.close)
        return server, f"http://127.0.0.1:{server.server_address[1]}"

    def _call(self, base, method, path, body=None, tenant=None,
              headers=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(base + path, data=data,
                                     method=method)
        req.add_header("Content-Type", "application/json")
        if tenant:
            req.add_header("X-Whole-Tenant", tenant)
        for key, value in (headers or {}).items():
            req.add_header(key, value)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.load(resp)
        except urllib.error.HTTPError as exc:
            return exc.code, json.load(exc)

    def test_http_tenant_header_paths(self):
        server, base = self._server(require_tenant=True)
        # Missing header on a data route.
        status, payload = self._call(base, "GET", "/api/records/Booking")
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"]["code"], "tenant_required")
        # Invalid header.
        status, payload = self._call(base, "GET", "/api/records/Booking",
                                     tenant="Bad Tenant!")
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"]["code"], "invalid_tenant")
        # Create in acme, read cross-tenant as 404.
        status, created = self._call(
            base, "POST", "/api/operations/Book",
            {"actor": "Customer", "inputs": BOOK}, tenant="acme")
        self.assertEqual(status, 200, created)
        rid = created["record_id"]
        status, _ = self._call(base, "GET", f"/api/records/Booking/{rid}",
                               tenant="beta")
        self.assertEqual(status, 404)
        status, payload = self._call(
            base, "GET", "/api/records/Booking", tenant="beta")
        self.assertEqual(payload["records"], [])
        status, payload = self._call(base, "GET", "/api/audit",
                                     tenant="beta")
        self.assertEqual(payload["audit"], [])
        # Body/header conflict refused.
        status, payload = self._call(
            base, "POST", "/api/operations/Book",
            {"actor": "Customer", "inputs": BOOK, "tenant_id": "beta"},
            tenant="acme")
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"]["code"], "tenant_mismatch")
        # Notification consent + ledger over HTTP, tenant filtered.
        status, _ = self._call(
            base, "POST", "/api/notifications/consent",
            {"recipient": "ada@example.com", "channels": ["email"]},
            tenant="acme")
        self.assertEqual(status, 201)
        status, payload = self._call(
            base, "POST", "/api/operations/Book",
            {"actor": "Customer", "inputs": BOOK}, tenant="acme")
        self.assertEqual(payload["notifications"][0]["status"], "sent")
        status, payload = self._call(base, "GET", "/api/notifications",
                                     tenant="beta")
        self.assertEqual(payload["notifications"], [])
        status, payload = self._call(base, "GET", "/api/notifications",
                                     tenant="acme")
        self.assertTrue(payload["notifications"])


class ExtraWiringTest(unittest.TestCase):
    def test_integration_node_and_mandate_both_sides(self):
        graph = parse("""
product Store {
  outcome: "Checkout."
  targets: [web, server]
}
actor Customer
entity Order {
  fields: [item, amount, status]
  lifecycle: [placed, paid]
}
operation Checkout {
  actor: Customer
  input: [item, amount]
  effect: "create Order with status placed"
  failure: "ChargeFailed"
}
integration PaymentsLink {
  operation: Checkout
  federation_product: Payments
  federation_operation: Charge
  federation_inputs: [amount]
}
""")
        callee = WholeRuntime(CALLEE_GRAPH)
        self.addCleanup(callee.close)
        # No callee consent hook: the mandate itself is checked by
        # the endpoint, and by the caller hook before transport.
        endpoint = federation.runtime_endpoint(
            callee, [CONTRACT], actor_map={"Customer": "Cashier"})
        rt = WholeRuntime(graph, federation_contracts=[CONTRACT],
                          federation_transport=endpoint)
        self.addCleanup(rt.close)
        denied = rt.execute("Checkout", actor="Customer",
                            inputs={"item": "Shoes", "amount": 7000})
        self.assertEqual(denied["error"]["code"],
                         "federation_consent_denied")
        self.assertEqual(rt.list_records("Order"), [])
        mandate = {"actor": "Customer", "product": "Payments",
                   "operations": ["Charge"], "scope": "payments",
                   "max_amount_minor": 10000}
        ok = rt.execute("Checkout", actor="Customer",
                        inputs={"item": "Shoes", "amount": 7000},
                        federation_mandate=mandate)
        self.assertTrue(ok["ok"], ok)
        self.assertEqual(len(callee.list_records("Charge")), 1)
        self.assertEqual(len(endpoint.audit.entries()), 1)

    def test_bounded_replay_and_tenant_tick(self):
        rt = WholeRuntime(CLOCK_GRAPH, multi_tenant=True,
                          sse_replay_limit=5)
        self.addCleanup(rt.close)
        for i in range(8):
            rt.publish_event("operations", "created",
                             {"n": i}, tenant_id="acme")
        events = rt.events_since(0, tenant_id="acme")
        self.assertEqual(len(events), 5)
        self.assertEqual([e["payload"]["n"] for e in events],
                         [3, 4, 5, 6, 7])
        due = rt.tick("2026-01-01T09:10:00+00:00", tenant_id="acme")
        self.assertEqual(len(due["fired"]), 1)
        self.assertEqual(
            rt.list_records("Reminder", tenant_id="acme")[0]
            ["data"]["tenant_id"], "acme")
        self.assertEqual(rt.list_records("Reminder",
                                         tenant_id="beta"), [])
        # Same clock occurrence fires independently for beta.
        due_beta = rt.tick("2026-01-01T09:10:00+00:00",
                           tenant_id="beta")
        self.assertEqual(len(due_beta["fired"]), 1)


if __name__ == "__main__":
    unittest.main()
