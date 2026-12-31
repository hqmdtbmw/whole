"""Lane 1 (v0.6): identity wired into the runtime, attacked over
real HTTP.

Forged/expired/revoked person tokens, grant scope escalation,
delegation exceeding the delegator, cross-owner read/write,
read-share attempting write, amount over the grant limit, plus
persistence across restart and backward-compatible actor flow.
"""
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole.identity import TestAuthenticator
from whole.parser import parse
from whole.runtime import WholeRuntime, make_server

ADMIN = "admin-test-token"

GRAPH = parse("""
product Shop {
  outcome: "Customers book and pay; staff complete and refund."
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
entity Invoice {
  fields: [amount, status]
  lifecycle: [draft, issued, paid]
  invariant: "amount is locked at issue"
  privacy: "visible to the customer"
}
operation BookHaircut {
  actor: Customer
  input: [service, price]
  effect: "create Booking with status confirmed"
  failure: "SlotTaken: offer nearest free slots"
}
operation CancelBooking {
  actor: Customer
  input: [booking]
  effect: "move Booking to cancelled"
  failure: "NotFound: explain and offer to rebook"
}
operation PurgeBooking {
  actor: Customer
  input: [booking]
  effect: "move Booking to cancelled"
  failure: "NotFound: explain"
}
operation CompleteBooking {
  actor: Barber
  input: [booking]
  effect: "move Booking to completed"
  failure: "NotFound: explain and offer to rebook"
}
operation Pay {
  actor: Customer
  input: [booking, method, amount, currency]
  effect: "mark Booking paid"
  failure: "PaymentFailed: keep the booking, offer retry"
}
operation Refund {
  actor: Barber
  input: [booking, amount, currency]
  effect: "mark Booking refunded"
  failure: "RefundFailed: keep the booking, offer retry"
}
operation IssueInvoice {
  actor: Customer
  input: [amount]
  effect: "create Invoice with status issued"
  failure: "Invalid: explain"
}
policy Money {
  rule: "every payment audited; idempotent charges"
}
""")


class IdentityHttpTest(unittest.TestCase):
    """Identity-mode server; setup itself goes through the admin API."""

    def setUp(self):
        self.server = make_server(
            GRAPH, host="127.0.0.1", port=0, require_identity=True,
            identity_admin_token=ADMIN, read_override_roles=["Owner"])
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()
        self.tokens = {}
        self.grants = {}
        for person_id, name, role in [
                ("ada", "Ada Owner", "Owner"),
                ("bola", "Bola Barber", "Barber"),
                ("chidi", "Chidi Customer", "Customer"),
                ("dara", "Dara Customer", "Customer")]:
            status, payload = self.request(
                "POST", "/api/identity/persons",
                {"display_name": name, "person_id": person_id}, admin=True)
            self.assertEqual(status, 201, payload)
            status, payload = self.request(
                "POST", "/api/identity/roles",
                {"person_id": person_id, "actor_role": role}, admin=True)
            self.assertEqual(status, 201, payload)
            status, payload = self.request(
                "POST", "/api/identity/person-sessions",
                {"person_id": person_id}, admin=True)
            self.assertEqual(status, 201, payload)
            self.assertTrue(payload["token"].startswith("whole_person_"))
            self.tokens[person_id] = payload["token"]
        for person_id in ("chidi", "dara"):
            self.grant(person_id, "BookHaircut", entity="Booking")
            self.grant(person_id, "CancelBooking", entity="Booking")
            self.grant(person_id, "Pay", entity="Booking",
                       max_amount_minor=5000, currency="NGN")
        self.grant("bola", "CompleteBooking", entity="Booking")
        self.grant("ada", "CompleteBooking", entity="Booking")
        self.grants["ada_refund"] = self.grant(
            "ada", "Refund", entity="Booking", max_amount_minor=100000,
            currency="NGN", ttl_seconds=3600, delegable=True)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.server.runtime.close()
        self.thread.join(timeout=5)

    # -- helpers -------------------------------------------------------

    def request(self, method, path, body=None, person=None, admin=False,
                headers=None, token=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", data=data,
            method=method, headers={"Content-Type": "application/json"})
        if person:
            req.add_header("X-Person-Token", self.tokens[person])
        if token:
            req.add_header("X-Person-Token", token)
        if admin:
            req.add_header("X-Identity-Admin-Token",
                           ADMIN if admin is True else admin)
        for key, value in (headers or {}).items():
            req.add_header(key, value)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode())

    def grant(self, person_id, operation, **kw):
        status, payload = self.request(
            "POST", "/api/identity/grants",
            {"person_id": person_id, "operation": operation, **kw},
            admin=True)
        self.assertEqual(status, 201, payload)
        return payload["grant"]

    def book(self, person="chidi", **inputs):
        body = {"inputs": {"service": "Cut", "price": 3000, **inputs}}
        status, payload = self.request(
            "POST", "/api/operations/BookHaircut", body, person=person)
        self.assertEqual(status, 200, payload)
        return payload

    def pay(self, booking_id, amount=5000, currency="NGN",
            person="chidi", **extra):
        return self.request(
            "POST", "/api/operations/Pay",
            {"inputs": {"booking": booking_id, "method": "card",
                        "amount": amount, "currency": currency, **extra},
             "idempotency_key": f"pay-{booking_id}-{amount}-{currency}-"
                                f"{extra.get('amount_minor')}"},
            person=person)

    # -- happy path + audit ---------------------------------------------

    def test_person_auth_owner_stamp_and_audit_identity(self):
        # No actor claim needed; a spoofed owner_id input is overridden.
        payload = self.book(owner_id="dara")
        record = payload["record"]
        self.assertEqual(record["data"]["owner_id"], "chidi")
        self.assertEqual(payload["actor"], "Customer")
        identity = payload["identity"]
        self.assertEqual(identity["person_id"], "chidi")
        self.assertEqual(identity["product"], "Shop")
        self.assertEqual(identity["actor_role"], "Customer")
        self.assertTrue(identity["grant_id"].startswith("grant-"))

        status, payload = self.request("GET", "/api/identity/me",
                                       person="chidi")
        self.assertEqual(status, 200)
        self.assertEqual(payload["roles"], ["Customer"])
        self.assertEqual(len(payload["grants"]), 3)

        status, payload = self.request("GET", "/api/records/Booking",
                                       person="chidi")
        self.assertEqual([r["id"] for r in payload["records"]],
                         [record["id"]])
        status, payload = self.request("GET", "/api/records/Booking",
                                       person="dara")
        self.assertEqual(payload["records"], [])

        # Audit is person-scoped and identity-stamped.
        status, payload = self.request("GET", "/api/audit", person="chidi")
        self.assertEqual(len(payload["audit"]), 1)
        self.assertEqual(payload["audit"][0]["identity"]["person_id"],
                         "chidi")
        status, payload = self.request("GET", "/api/audit", person="dara")
        self.assertEqual(payload["audit"], [])

    # -- token attacks ----------------------------------------------------

    def test_forged_expired_revoked_and_missing_person_token(self):
        body = {"inputs": {"service": "Cut", "price": 3000}}
        status, payload = self.request(
            "POST", "/api/operations/BookHaircut", body,
            token="whole_person_forged-value")
        self.assertEqual(status, 401)
        self.assertEqual(payload["error"]["code"], "person_token_invalid")

        # An actor-role token is not a person token.
        actor_token = self.server.runtime.issue_token("Customer")
        status, payload = self.request(
            "POST", "/api/operations/BookHaircut", body, token=actor_token)
        self.assertEqual(status, 401)
        self.assertEqual(payload["error"]["code"], "person_token_invalid")

        # A person token in the actor-token slot does not authenticate.
        status, payload = self.request(
            "POST", "/api/operations/BookHaircut",
            {**body, "actor": "Customer", "token": self.tokens["chidi"]})
        self.assertEqual(status, 401)
        self.assertEqual(payload["error"]["code"],
                         "person_token_required")

        # Missing token: operations and reads both fail closed.
        status, payload = self.request(
            "POST", "/api/operations/BookHaircut",
            {"actor": "Customer", **body})
        self.assertEqual(status, 401)
        self.assertEqual(payload["error"]["code"],
                         "person_token_required")
        status, payload = self.request("GET", "/api/records/Booking")
        self.assertEqual(status, 401)

        # Expired session (issued already-expired by the coordinator;
        # the HTTP admin endpoint clamps TTLs to a sane range).
        expired = self.server.runtime.issue_person_token(
            "chidi", ttl_seconds=-5)
        status, payload = self.request(
            "POST", "/api/operations/BookHaircut", body,
            token=expired["token"])
        self.assertEqual(status, 401)
        self.assertEqual(payload["error"]["code"], "person_token_expired")

        # Revoked session (logout), then reuse.
        status, payload = self.request(
            "POST", "/api/identity/person-sessions",
            {"person_id": "chidi"}, admin=True)
        session_token = payload["token"]
        status, payload = self.request(
            "DELETE", "/api/identity/person-sessions",
            token=session_token)
        self.assertEqual(status, 200)
        self.assertTrue(payload["revoked"])
        status, payload = self.request(
            "POST", "/api/operations/BookHaircut", body,
            token=session_token)
        self.assertEqual(status, 401)
        self.assertEqual(payload["error"]["code"], "person_token_revoked")

        # None of the attacks created a record.
        status, payload = self.request("GET", "/api/records/Booking",
                                       person="ada")  # Owner read override
        self.assertEqual(payload["records"], [])

    # -- grant scope escalation -------------------------------------------

    def test_grant_scope_escalation_rejected(self):
        booking = self.book()["record_id"]
        # Same role, operation outside the grant scope.
        status, payload = self.request(
            "POST", "/api/operations/PurgeBooking",
            {"inputs": {"booking": booking}}, person="chidi")
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"]["code"], "capability_denied")

        # Entity scope: a grant for Invoice does not cover Booking.
        self.request("POST", "/api/identity/persons",
                     {"display_name": "Efe", "person_id": "efe"},
                     admin=True)
        self.request("POST", "/api/identity/roles",
                     {"person_id": "efe", "actor_role": "Customer"},
                     admin=True)
        self.grant("efe", "BookHaircut", entity="Invoice")
        status, payload = self.request(
            "POST", "/api/identity/person-sessions",
            {"person_id": "efe"}, admin=True)
        self.tokens["efe"] = payload["token"]
        status, payload = self.request(
            "POST", "/api/operations/BookHaircut",
            {"inputs": {"service": "Cut", "price": 3000}}, person="efe")
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"]["code"], "capability_denied")

        # Claiming a role the person does not hold.
        status, payload = self.request(
            "POST", "/api/operations/BookHaircut",
            {"actor": "Owner",
             "inputs": {"service": "Cut", "price": 3000}}, person="chidi")
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"]["code"], "permission_denied")

        # Self-minting authority: root grant / person / session / role
        # endpoints refuse a person token and a wrong admin token.
        for path, body in [
                ("/api/identity/grants",
                 {"person_id": "chidi", "operation": "Refund",
                  "max_amount_minor": 999999999}),
                ("/api/identity/persons",
                 {"display_name": "Mallory", "person_id": "mallory"}),
                ("/api/identity/person-sessions", {"person_id": "ada"}),
                ("/api/identity/roles",
                 {"person_id": "chidi", "actor_role": "Owner"})]:
            status, payload = self.request("POST", path, body,
                                           person="chidi")
            self.assertEqual(status, 403, (path, payload))
            self.assertEqual(payload["error"]["code"],
                             "identity_admin_required")
            status, payload = self.request("POST", path, body,
                                           admin="wrong-admin-token")
            self.assertEqual(status, 403, (path, payload))

        # Listing another person's grants is refused.
        status, payload = self.request(
            "GET", "/api/identity/grants?person_id=ada", person="chidi")
        self.assertEqual(status, 403)

    def test_amount_over_grant_limit_and_wrong_currency(self):
        booking = self.book()["record_id"]
        status, payload = self.pay(booking, amount=5001)
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"]["code"],
                         "capability_amount_exceeded")
        # amount_minor cannot be used to slip under a capped amount.
        status, payload = self.pay(booking, amount=100,
                                   amount_minor=999999)
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"]["code"],
                         "capability_amount_exceeded")
        # Currency scope: an NGN grant does not cover USD.
        status, payload = self.pay(booking, amount=5000, currency="USD")
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"]["code"], "capability_denied")
        # The booking was not marked paid by any attack.
        status, payload = self.request(
            "GET", f"/api/records/Booking/{booking}", person="chidi")
        self.assertNotIn("paid", payload["record"]["data"])
        # At the cap, in currency: allowed.
        status, payload = self.pay(booking, amount=5000)
        self.assertEqual(status, 200, payload)
        self.assertTrue(payload["record"]["data"]["paid"])

    # -- delegation ---------------------------------------------------------

    def test_delegation_cannot_exceed_delegator_and_cascade(self):
        booking = self.book()["record_id"]
        # Owner shares write so the delegate can act on the record.
        status, payload = self.request(
            "POST", "/api/identity/shares",
            {"entity": "Booking", "record_id": booking,
             "grantee_id": "bola", "access": "write"}, person="chidi")
        self.assertEqual(status, 201, payload)

        # Legitimate subset delegation.
        status, payload = self.request(
            "POST", "/api/identity/delegate",
            {"grantee_id": "bola", "operation": "Refund",
             "entity": "Booking", "max_amount_minor": 20000},
            person="ada")
        self.assertEqual(status, 201, payload)
        child = payload["grant"]
        self.assertEqual(child["parent_grant_id"],
                         self.grants["ada_refund"]["id"])
        self.assertEqual(child["currency"], "NGN")  # inherited

        # Every widening attack is refused.
        attacks = [
            {"grantee_id": "bola", "operation": "Refund",
             "entity": "Booking", "max_amount_minor": 100001},
            {"grantee_id": "bola", "operation": "Pay",
             "entity": "Booking", "max_amount_minor": 1},
            {"grantee_id": "bola", "operation": "Refund",
             "entity": "Invoice", "max_amount_minor": 1},
            {"grantee_id": "bola", "operation": "Refund",
             "entity": "Booking", "max_amount_minor": 1,
             "currency": "USD"},
            {"grantee_id": "bola", "operation": "Refund",
             "entity": "Booking", "max_amount_minor": 1,
             "ttl_seconds": 7200},
            {"grantee_id": "bola", "operation": "*",
             "max_amount_minor": 1},
        ]
        for attack in attacks:
            status, payload = self.request(
                "POST", "/api/identity/delegate", attack, person="ada")
            self.assertEqual(status, 403, attack)
            self.assertEqual(payload["error"]["code"],
                             "delegation_exceeds_scope", attack)
        # Delegating as someone else.
        status, payload = self.request(
            "POST", "/api/identity/delegate",
            {"grantor_id": "ada", "grantee_id": "chidi",
             "operation": "Refund", "entity": "Booking",
             "max_amount_minor": 1}, person="bola")
        self.assertEqual(status, 403)

        # Delegate acts within the delegated cap, not beyond it.
        status, payload = self.request(
            "POST", "/api/operations/Refund",
            {"inputs": {"booking": booking, "amount": 20001,
                        "currency": "NGN"}}, person="bola")
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"]["code"],
                         "capability_amount_exceeded")
        status, payload = self.request(
            "POST", "/api/operations/Refund",
            {"inputs": {"booking": booking, "amount": 20000,
                        "currency": "NGN"}}, person="bola")
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["identity"]["person_id"], "bola")
        self.assertEqual(payload["identity"]["grant_id"], child["id"])

        # Revoking the delegator's grant cascades live to the delegate.
        status, payload = self.request(
            "DELETE",
            f"/api/identity/grants/{self.grants['ada_refund']['id']}",
            admin=True)
        self.assertEqual(status, 200)
        self.assertEqual(set(payload["revoked"]),
                         {self.grants["ada_refund"]["id"], child["id"]})
        status, payload = self.request(
            "POST", "/api/operations/Refund",
            {"inputs": {"booking": booking, "amount": 100,
                        "currency": "NGN"}}, person="bola")
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"]["code"], "grant_revoked")

    # -- record privacy -----------------------------------------------------

    def test_cross_owner_read_write_and_read_share_never_write(self):
        booking = self.book()["record_id"]

        # Cross-owner read: list hides it, single read is a 404.
        status, payload = self.request("GET", "/api/records/Booking",
                                       person="dara")
        self.assertEqual(payload["records"], [])
        status, payload = self.request(
            "GET", f"/api/records/Booking/{booking}", person="dara")
        self.assertEqual(status, 404)
        self.assertEqual(payload["error"]["code"], "record_not_found")

        # Cross-owner write: denied, record unchanged.
        status, payload = self.request(
            "POST", "/api/operations/CancelBooking",
            {"inputs": {"booking": booking}}, person="dara")
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"]["code"], "record_access_denied")
        status, payload = self.request(
            "GET", f"/api/records/Booking/{booking}", person="chidi")
        self.assertEqual(payload["record"]["status"], "confirmed")

        # Sharing someone else's record is refused.
        status, payload = self.request(
            "POST", "/api/identity/shares",
            {"entity": "Booking", "record_id": booking,
             "grantee_id": "dara", "access": "write"}, person="dara")
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"]["code"], "share_not_owner")

        # Read share: read yes, write never.
        status, payload = self.request(
            "POST", "/api/identity/shares",
            {"entity": "Booking", "record_id": booking,
             "grantee_id": "dara", "access": "read"}, person="chidi")
        self.assertEqual(status, 201, payload)
        share_id = payload["share"]["id"]
        status, payload = self.request(
            "GET", f"/api/records/Booking/{booking}", person="dara")
        self.assertEqual(status, 200)
        status, payload = self.request(
            "POST", "/api/operations/CancelBooking",
            {"inputs": {"booking": booking}}, person="dara")
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"]["code"], "record_access_denied")

        # Revoking the share closes the read again.
        status, payload = self.request(
            "DELETE", f"/api/identity/shares/{share_id}", person="chidi")
        self.assertEqual(status, 200)
        status, payload = self.request(
            "GET", f"/api/records/Booking/{booking}", person="dara")
        self.assertEqual(status, 404)

        # Owner read-override role reads but does not write.
        status, payload = self.request(
            "GET", f"/api/records/Booking/{booking}", person="ada")
        self.assertEqual(status, 200)
        status, payload = self.request(
            "POST", "/api/operations/CompleteBooking",
            {"inputs": {"booking": booking}}, person="ada")
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"]["code"], "record_access_denied")

        # Write share does allow the write.
        status, payload = self.request(
            "POST", "/api/identity/shares",
            {"entity": "Booking", "record_id": booking,
             "grantee_id": "dara", "access": "write"}, person="chidi")
        self.assertEqual(status, 201, payload)
        status, payload = self.request(
            "POST", "/api/operations/CancelBooking",
            {"inputs": {"booking": booking}}, person="dara")
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["record"]["status"], "cancelled")

    def test_ownerless_record_fails_closed(self):
        # A legacy/ownerless row planted directly in the store.
        runtime = self.server.runtime
        with runtime._lock:
            cur = runtime._db.execute(
                "INSERT INTO records (entity, data_json, created_at)"
                " VALUES ('Booking', ?, '2026-01-01T00:00:00+00:00')",
                (json.dumps({"service": "Legacy", "status": "confirmed"}),))
            runtime._db.commit()
            orphan_id = cur.lastrowid
        for person in ("chidi", "dara", "bola"):
            status, payload = self.request("GET", "/api/records/Booking",
                                           person=person)
            self.assertNotIn(orphan_id,
                             [r["id"] for r in payload["records"]])
            status, payload = self.request(
                "GET", f"/api/records/Booking/{orphan_id}", person=person)
            self.assertEqual(status, 404)
        # Only the explicit read-override role sees it, and even that
        # role cannot write it.
        status, payload = self.request(
            "GET", f"/api/records/Booking/{orphan_id}", person="ada")
        self.assertEqual(status, 200)
        status, payload = self.request(
            "POST", "/api/operations/CompleteBooking",
            {"inputs": {"booking": orphan_id}}, person="ada")
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"]["code"], "record_access_denied")

    # -- live revocation / expiry -------------------------------------------

    def test_grant_expiry_role_revocation_and_disable_are_live(self):
        # Expired grant.
        self.request("POST", "/api/identity/persons",
                     {"display_name": "Funmi", "person_id": "funmi"},
                     admin=True)
        self.request("POST", "/api/identity/roles",
                     {"person_id": "funmi", "actor_role": "Customer"},
                     admin=True)
        self.grant("funmi", "BookHaircut", entity="Booking",
                   expires_at=time.time() - 1)
        status, payload = self.request(
            "POST", "/api/identity/person-sessions",
            {"person_id": "funmi"}, admin=True)
        self.tokens["funmi"] = payload["token"]
        status, payload = self.request(
            "POST", "/api/operations/BookHaircut",
            {"inputs": {"service": "Cut", "price": 3000}}, person="funmi")
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"]["code"], "grant_expired")

        # Role revocation takes effect on the next call.
        self.book()
        status, payload = self.request(
            "DELETE", "/api/identity/roles",
            {"person_id": "chidi", "actor_role": "Customer"}, admin=True)
        self.assertEqual(status, 200)
        self.assertEqual(payload["revoked"], 1)
        status, payload = self.request(
            "POST", "/api/operations/BookHaircut",
            {"inputs": {"service": "Cut", "price": 3000}}, person="chidi")
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"]["code"], "permission_denied")
        self.request("POST", "/api/identity/roles",
                     {"person_id": "chidi", "actor_role": "Customer"},
                     admin=True)
        self.book()  # grant survived; role restored

        # Disabling kills the session; re-enabling does not revive it.
        status, payload = self.request(
            "POST", "/api/identity/persons/dara/disable", {}, admin=True)
        self.assertEqual(status, 200)
        status, payload = self.request(
            "POST", "/api/operations/BookHaircut",
            {"inputs": {"service": "Cut", "price": 3000}}, person="dara")
        self.assertEqual(status, 401)
        self.request("POST", "/api/identity/persons/dara/enable", {},
                     admin=True)
        status, payload = self.request(
            "POST", "/api/operations/BookHaircut",
            {"inputs": {"service": "Cut", "price": 3000}}, person="dara")
        self.assertEqual(status, 401)
        status, payload = self.request(
            "POST", "/api/identity/person-sessions",
            {"person_id": "dara"}, admin=True)
        self.tokens["dara"] = payload["token"]
        self.book(person="dara")

    def test_idempotent_replay_is_person_bound(self):
        body = {"inputs": {"service": "Cut", "price": 3000},
                "idempotency_key": "book-once"}
        status, first = self.request(
            "POST", "/api/operations/BookHaircut", body, person="chidi")
        self.assertEqual(status, 200, first)
        status, replay = self.request(
            "POST", "/api/operations/BookHaircut", body, person="chidi")
        self.assertEqual(status, 200)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["record_id"], first["record_id"])
        # Another person replaying the key gets a conflict, not the
        # original person's record.
        status, payload = self.request(
            "POST", "/api/operations/BookHaircut", body, person="dara")
        self.assertEqual(status, 409)
        self.assertEqual(payload["error"]["code"], "idempotency_conflict")
        self.assertNotIn("record", payload)
        # A forged token cannot replay either.
        status, payload = self.request(
            "POST", "/api/operations/BookHaircut", body,
            token="whole_person_forged")
        self.assertEqual(status, 401)

    def test_passkey_shaped_session_flow(self):
        authenticator = TestAuthenticator(secret=b"chidi-device")
        credential = authenticator.create_credential("chidi")
        status, payload = self.request(
            "POST", "/api/identity/credentials",
            {"credential": credential}, admin=True)
        self.assertEqual(status, 201, payload)
        self.assertIn("TEST-ONLY", payload["authenticator"])
        status, payload = self.request(
            "POST", "/api/identity/challenge", {"person_id": "chidi"})
        self.assertEqual(status, 201, payload)
        assertion = authenticator.sign(payload["challenge"])
        status, payload = self.request(
            "POST", "/api/identity/session", {"assertion": assertion})
        self.assertEqual(status, 201, payload)
        self.assertTrue(payload["token"].startswith("whole_person_"))
        status, me = self.request("GET", "/api/identity/me",
                                  token=payload["token"])
        self.assertEqual(status, 200)
        self.assertEqual(me["person_id"], "chidi")
        # Replay of the same assertion is refused.
        status, payload = self.request(
            "POST", "/api/identity/session", {"assertion": assertion})
        self.assertEqual(status, 401)
        self.assertEqual(payload["error"]["code"], "challenge_replayed")


class PersistenceRestartTest(unittest.TestCase):
    def test_identity_survives_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "whole.db")

            def start():
                server = make_server(
                    GRAPH, host="127.0.0.1", port=0,
                    db_path=db_path, require_identity=True,
                    identity_admin_token=ADMIN)
                thread = threading.Thread(target=server.serve_forever,
                                          daemon=True)
                thread.start()
                return server, thread

            def request(server, method, path, body=None, person_token=None,
                        admin=False):
                data = json.dumps(body).encode() if body is not None \
                    else None
                req = urllib.request.Request(
                    f"http://127.0.0.1:{server.server_address[1]}{path}",
                    data=data, method=method,
                    headers={"Content-Type": "application/json"})
                if person_token:
                    req.add_header("X-Person-Token", person_token)
                if admin:
                    req.add_header("X-Identity-Admin-Token", ADMIN)
                try:
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        return resp.status, json.loads(resp.read().decode())
                except urllib.error.HTTPError as exc:
                    return exc.code, json.loads(exc.read().decode())

            server, thread = start()
            rt = server.runtime
            rt.create_person("Ada", person_id="ada")
            rt.create_person("Chidi", person_id="chidi")
            rt.create_person("Dara", person_id="dara")
            rt.assign_person_role("ada", "Owner")
            rt.assign_person_role("chidi", "Customer")
            rt.assign_person_role("dara", "Customer")
            root = rt.grant_capability(
                "ada", "Refund", entity="Booking",
                max_amount_minor=100000, currency="NGN", delegable=True)
            rt.grant_capability("chidi", "BookHaircut", entity="Booking")
            rt.grant_capability("chidi", "CancelBooking", entity="Booking")
            doomed = rt.grant_capability("chidi", "Pay", entity="Booking",
                                         max_amount_minor=5000,
                                         currency="NGN")
            child = rt.delegate_capability(
                "ada", "chidi", "Refund", entity="Booking",
                max_amount_minor=1000)
            # Refund requires Barber; chidi is Customer, so the child
            # grant is for persistence/cascade proof, not execution.
            chidi_token = rt.issue_person_token("chidi")["token"]
            dara_token = rt.issue_person_token("dara")["token"]
            status, booked = request(
                server, "POST", "/api/operations/BookHaircut",
                {"inputs": {"service": "Cut", "price": 3000}},
                person_token=chidi_token)
            self.assertEqual(status, 200, booked)
            booking_id = booked["record_id"]
            rt.share_record("Booking", booking_id, owner_id="chidi",
                            grantee_id="dara", access="read")
            rt.revoke_capability_grant(doomed["id"], revoked_by="ada")
            server.shutdown()
            server.server_close()
            rt.close()
            thread.join(timeout=5)

            # Identity really is in SQLite alongside the runtime tables.
            conn = sqlite3.connect(db_path)
            try:
                counts = {table: conn.execute(
                    f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                    for table in ("identity_persons",
                                  "identity_role_assignments",
                                  "identity_grants", "identity_shares",
                                  "identity_person_sessions", "records",
                                  "events")}
            finally:
                conn.close()
            self.assertEqual(counts["identity_persons"], 3)
            self.assertEqual(counts["identity_role_assignments"], 3)
            self.assertEqual(counts["identity_grants"], 5)
            self.assertEqual(counts["identity_shares"], 1)
            self.assertEqual(counts["identity_person_sessions"], 2)

            server, thread = start()
            try:
                # Session, role, grant, record ownership and share all
                # survive; the revoked grant stays revoked.
                status, payload = request(
                    server, "GET", f"/api/records/Booking/{booking_id}",
                    person_token=dara_token)
                self.assertEqual(status, 200, payload)  # read share
                status, payload = request(
                    server, "POST", "/api/operations/CancelBooking",
                    {"inputs": {"booking": booking_id}},
                    person_token=chidi_token)
                self.assertEqual(status, 200, payload)
                status, payload = request(
                    server, "POST", "/api/operations/Pay",
                    {"inputs": {"booking": booking_id, "method": "card",
                                "amount": 100, "currency": "NGN"}},
                    person_token=chidi_token)
                self.assertEqual(status, 403)
                self.assertEqual(payload["error"]["code"], "grant_revoked")
                # Delegation tree survived: revoking the root after
                # restart cascades to the child.
                revoked = server.runtime.revoke_capability_grant(
                    root["id"], revoked_by="ada")
                self.assertEqual(set(revoked), {root["id"], child["id"]})
                status, payload = request(
                    server, "GET", "/api/audit", person_token=chidi_token)
                self.assertTrue(all(
                    e["identity"]["person_id"] == "chidi"
                    for e in payload["audit"]))
            finally:
                server.shutdown()
                server.server_close()
                server.runtime.close()
                thread.join(timeout=5)


class BackwardCompatTest(unittest.TestCase):
    def test_actor_flow_unchanged_and_person_token_opts_in(self):
        server = make_server(GRAPH, host="127.0.0.1", port=0)
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        port = server.server_address[1]

        def request(method, path, body=None, headers=None):
            data = json.dumps(body).encode() if body is not None else None
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}{path}", data=data, method=method,
                headers={"Content-Type": "application/json",
                         **(headers or {})})
            try:
                with urllib.request.urlopen(req, timeout=5) as resp:
                    return resp.status, json.loads(resp.read().decode())
            except urllib.error.HTTPError as exc:
                return exc.code, json.loads(exc.read().decode())

        try:
            # Legacy actor-token flow, unfiltered reads, no identity.
            status, payload = request("POST", "/api/tokens",
                                      {"actor": "Customer"})
            self.assertEqual(status, 201)
            status, payload = request(
                "POST", "/api/operations/BookHaircut",
                {"actor": "Customer",
                 "inputs": {"service": "Cut", "price": 3000}},
                headers={"Authorization": f"Bearer {payload['token']}"})
            self.assertEqual(status, 200, payload)
            self.assertNotIn("identity", payload)
            status, payload = request("GET", "/api/records/Booking")
            self.assertEqual(len(payload["records"]), 1)
            status, payload = request("GET", "/api/audit")
            self.assertIsNone(payload["audit"][0]["identity"])

            # Presenting a person token opts that call into identity
            # enforcement even in legacy mode.
            rt = server.runtime
            rt.create_person("Chidi", person_id="chidi")
            rt.assign_person_role("chidi", "Customer")
            rt.grant_capability("chidi", "BookHaircut", entity="Booking")
            person_token = rt.issue_person_token("chidi")["token"]
            status, payload = request(
                "POST", "/api/operations/BookHaircut",
                {"inputs": {"service": "Beard", "price": 2000}},
                headers={"X-Person-Token": person_token})
            self.assertEqual(status, 200, payload)
            self.assertEqual(payload["record"]["data"]["owner_id"],
                             "chidi")
            # ...and a forged person token is rejected, not ignored.
            status, payload = request(
                "POST", "/api/operations/BookHaircut",
                {"actor": "Customer",
                 "inputs": {"service": "Beard", "price": 2000}},
                headers={"X-Person-Token": "whole_person_forged"})
            self.assertEqual(status, 401)
            # Identity reads filter; legacy reads still see everything.
            status, payload = request(
                "GET", "/api/records/Booking",
                headers={"X-Person-Token": person_token})
            self.assertEqual(len(payload["records"]), 1)
            status, payload = request("GET", "/api/records/Booking")
            self.assertEqual(len(payload["records"]), 2)
        finally:
            server.shutdown()
            server.server_close()
            server.runtime.close()
            thread.join(timeout=5)

    def test_python_api_identity_round_trip(self):
        rt = WholeRuntime(GRAPH, require_identity=True)
        try:
            rt.create_person("Chidi", person_id="chidi")
            rt.assign_person_role("chidi", "Customer")
            rt.grant_capability("chidi", "BookHaircut", entity="Booking")
            token = rt.issue_person_token("chidi")["token"]
            result = rt.execute(
                "BookHaircut", inputs={"service": "Cut", "price": 3000},
                person_token=token)
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["identity"]["person_id"], "chidi")
            self.assertEqual(
                rt.list_records("Booking", person_token=token)[0]
                ["data"]["owner_id"], "chidi")
            denied = rt.execute(
                "BookHaircut", actor="Customer",
                inputs={"service": "Cut", "price": 3000})
            self.assertEqual(denied["error"]["code"],
                             "person_token_required")
        finally:
            rt.close()


CONSENT_GRAPH = parse("""
product Shop {
  outcome: "Customers pay with explicit consent."
  targets: [web, server, agent_mcp]
}
actor Customer
entity Booking {
  fields: [service, price, status]
  lifecycle: [requested, confirmed, completed, cancelled]
  invariant: "price is locked at confirmation"
  privacy: "visible to the customer"
}
operation BookHaircut {
  actor: Customer
  input: [service, price]
  effect: "create Booking with status confirmed"
  failure: "SlotTaken: offer nearest free slots"
}
operation Pay {
  actor: Customer
  input: [booking, method, amount, currency]
  effect: "mark Booking paid"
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


class ConsentAndSharingConfigTest(unittest.TestCase):
    def _runtime(self, graph=GRAPH, **kw):
        rt = WholeRuntime(graph, require_identity=True, **kw)
        tokens = {}
        for person_id, role in [("ada", "Owner"), ("chidi", "Customer"),
                                ("dara", "Customer")]:
            if role in rt._actors:
                rt.create_person(person_id.title(), person_id=person_id)
                rt.assign_person_role(person_id, role)
                tokens[person_id] = rt.issue_person_token(person_id)["token"]
        return rt, tokens

    def test_consent_is_person_bound_in_identity_mode(self):
        rt, tokens = self._runtime(CONSENT_GRAPH)
        try:
            for person_id in ("chidi", "dara"):
                rt.grant_capability(person_id, "BookHaircut",
                                    entity="Booking")
                rt.grant_capability(person_id, "Pay", entity="Booking",
                                    max_amount_minor=10000, currency="NGN")
            bookings = {}
            for person_id in ("chidi", "dara"):
                result = rt.execute(
                    "BookHaircut",
                    inputs={"service": "Cut", "price": 3000},
                    person_token=tokens[person_id])
                self.assertTrue(result["ok"], result)
                bookings[person_id] = result["record_id"]
            # Chidi's consent does not satisfy Dara's payment, and an
            # actor-wide consent satisfies neither person.
            rt.grant_consent("Customer", "payments",
                             {"max_amount": 10000}, person_id="chidi")
            rt.grant_consent("Customer", "payments",
                             {"max_amount": 10000})
            pay = {"method": "card", "amount": 3000, "currency": "NGN"}
            result = rt.execute(
                "Pay", inputs={"booking": bookings["dara"], **pay},
                person_token=tokens["dara"],
                idempotency_key="dara-pay")
            self.assertEqual(result["error"]["code"], "consent_required")
            result = rt.execute(
                "Pay", inputs={"booking": bookings["chidi"], **pay},
                person_token=tokens["chidi"],
                idempotency_key="chidi-pay")
            self.assertTrue(result["ok"], result)
        finally:
            rt.close()

    def test_shared_entities_and_per_entity_overrides_are_opt_in(self):
        # Default: strict. Invoice is owner-scoped like Booking.
        rt, tokens = self._runtime()
        try:
            rt.grant_capability("chidi", "IssueInvoice", entity="Invoice")
            result = rt.execute("IssueInvoice", inputs={"amount": 100},
                                person_token=tokens["chidi"])
            self.assertTrue(result["ok"], result)
            self.assertEqual(
                rt.list_records("Invoice", person_token=tokens["dara"]),
                [])
        finally:
            rt.close()

        # Opt-in shared read for Invoice only; Booking stays private.
        # Per-entity read override: Owner reads Booking, not Invoice
        # beyond the shared rule, and still cannot write either.
        rt, tokens = self._runtime(
            shared_read_entities=["Invoice"],
            read_override_roles={"Booking": ["Owner"]})
        try:
            rt.grant_capability("chidi", "IssueInvoice", entity="Invoice")
            rt.grant_capability("chidi", "BookHaircut", entity="Booking")
            rt.grant_capability("ada", "CompleteBooking",
                                entity="Booking")
            invoice = rt.execute("IssueInvoice", inputs={"amount": 100},
                                 person_token=tokens["chidi"])
            booking = rt.execute(
                "BookHaircut", inputs={"service": "Cut", "price": 3000},
                person_token=tokens["chidi"])
            self.assertEqual(len(rt.list_records(
                "Invoice", person_token=tokens["dara"])), 1)
            self.assertEqual(rt.list_records(
                "Booking", person_token=tokens["dara"]), [])
            self.assertEqual(len(rt.list_records(
                "Booking", person_token=tokens["ada"])), 1)
            denied = rt.execute(
                "CompleteBooking",
                inputs={"booking": booking["record_id"]},
                person_token=tokens["ada"])
            self.assertEqual(denied["error"]["code"],
                             "record_access_denied")
            self.assertTrue(invoice["ok"])
        finally:
            rt.close()


if __name__ == "__main__":
    unittest.main()
