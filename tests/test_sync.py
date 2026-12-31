import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole.parser import parse
from whole.runtime import WholeRuntime
from whole.sync import SyncNode, export_events, import_events, state_hash, \
    sync_nodes

ROOT = os.path.join(os.path.dirname(__file__), "..")


def load_barbershop():
    with open(os.path.join(ROOT, "examples", "barbershop.whole"),
              encoding="utf-8") as f:
        return parse(f.read())


GRAPH = load_barbershop()

CONSENT_GRAPH = parse("""
product Shop {
  outcome: "Customers pay for goods with explicit consent."
  targets: [web, server, agent_mcp]
}
actor Customer
actor Barber
actor Owner extends Barber
entity Booking {
  fields: [customer, barber, service, slot, price, status]
  lifecycle: [requested, confirmed, completed, cancelled]
  invariant: "no two confirmed bookings overlap for one barber"
  privacy: "visible to the customer and the owner"
}
operation BookHaircut {
  actor: Customer
  input: [barber, service, slot, price]
  effect: "create Booking with status confirmed"
  failure: "SlotTaken: offer nearest free slots"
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


def make_node(node_id, graph=GRAPH, db_path=":memory:"):
    return SyncNode(WholeRuntime(graph, db_path=db_path), node_id=node_id)


def book(node, barber="Ada", slot="10:00", service="Cut", **kw):
    inputs = {"barber": barber, "service": service, "slot": slot}
    inputs.update(kw.pop("inputs", {}))
    result = node.execute("BookHaircut", actor="Customer", inputs=inputs,
                          **kw)
    assert result["ok"], result
    return result


def bookings(node):
    return node.records("Booking")


def by_uid(node):
    return {r["data"]["_sync"]["record_uid"]: r for r in bookings(node)}


def slot_records(node, barber="Ada", slot="10:00"):
    return [r for r in bookings(node)
            if r["data"].get("barber") == barber
            and r["data"].get("slot") == slot]


class ConvergenceTest(unittest.TestCase):
    def setUp(self):
        self.a = make_node("node-a")
        self.b = make_node("node-b")

    def tearDown(self):
        self.a.close()
        self.b.close()

    def test_double_booking_converges_one_winner_loser_auditable(self):
        # Partitioned: both book Ada 10:00, plus non-conflicting work.
        book(self.a, slot="10:00", service="Cut")
        book(self.a, slot="11:00", service="Beard")
        book(self.b, slot="10:00", service="Shave")
        book(self.b, barber="Ben", slot="10:00", service="Cut")

        # Before sync each node honestly believes its booking confirmed.
        self.assertEqual(
            [r["status"] for r in slot_records(self.a)], ["confirmed"])
        self.assertEqual(
            [r["status"] for r in slot_records(self.b)], ["confirmed"])
        self.assertNotEqual(self.a.state_hash(), self.b.state_hash())

        report = sync_nodes(self.a, self.b)

        self.assertTrue(report["converged"], report)
        self.assertEqual(self.a.state_hash(), self.b.state_hash())
        self.assertEqual(state_hash(self.a), state_hash(self.b))
        self.assertEqual(set(by_uid(self.a)), set(by_uid(self.b)))
        self.assertEqual(len(bookings(self.a)), 4)
        self.assertEqual(len(bookings(self.b)), 4)

        for node in (self.a, self.b):
            contested = slot_records(node)
            self.assertEqual(len(contested), 2)
            confirmed = [r for r in contested
                         if r["status"] == "confirmed"]
            cancelled = [r for r in contested
                         if r["status"] == "cancelled"]
            # Exactly one winner: both creates are lamport 1, so the
            # node-id tiebreak makes node-a's booking the winner.
            self.assertEqual(len(confirmed), 1)
            self.assertEqual(len(cancelled), 1)
            self.assertEqual(
                confirmed[0]["data"]["_sync"]["record_uid"], "node-a:1")
            loser = cancelled[0]
            self.assertEqual(
                loser["data"]["_sync"]["record_uid"], "node-b:1")
            conflict = loser["data"]["_sync"]["conflict"]
            self.assertEqual(conflict["winner_record_uid"], "node-a:1")
            self.assertEqual(conflict["key"],
                             {"barber": "Ada", "slot": "10:00"})
            self.assertEqual(
                loser["data"]["_sync"]["intended_status"], "confirmed")
            # Loser is auditable on BOTH nodes, never silently lost.
            audit = node.runtime.audit_log()
            conflict_entries = [e for e in audit
                                if e["operation"] == "__sync_conflict__"]
            self.assertEqual(len(conflict_entries), 1)
            self.assertEqual(
                conflict_entries[0]["inputs"]["loser_record_uid"],
                "node-b:1")
            self.assertEqual(
                conflict_entries[0]["inputs"]["winner_record_uid"],
                "node-a:1")
            # Non-conflicting bookings survive confirmed on both nodes.
            others = [r for r in bookings(node)
                      if r["data"]["_sync"]["record_uid"]
                      in ("node-a:2", "node-b:2")]
            self.assertEqual([r["status"] for r in others],
                             ["confirmed", "confirmed"])
        self.assertEqual(len(report["conflicts"]), 1)

    def test_earliest_logical_timestamp_wins_not_node_name(self):
        # node-b books the contested slot first (lamport 1); node-a does
        # unrelated work first, so its contested booking is lamport 3
        # and loses despite the node-id tiebreak favouring node-a.
        book(self.b, slot="10:00")
        book(self.a, barber="Ben", slot="09:00")
        book(self.a, barber="Cid", slot="09:00")
        book(self.a, slot="10:00")
        sync_nodes(self.a, self.b)
        self.assertEqual(self.a.state_hash(), self.b.state_hash())
        confirmed = [r for r in slot_records(self.a)
                     if r["status"] == "confirmed"]
        self.assertEqual(len(confirmed), 1)
        self.assertEqual(confirmed[0]["data"]["_sync"]["record_uid"],
                         "node-b:1")

    def test_non_conflicting_offline_work_converges(self):
        book(self.a, slot="10:00")
        book(self.b, slot="11:00")
        book(self.b, barber="Ben", slot="10:00")
        report = sync_nodes(self.a, self.b)
        self.assertTrue(report["converged"])
        self.assertEqual(report["conflicts"], [])
        for node in (self.a, self.b):
            self.assertEqual(len(bookings(node)), 3)
            self.assertTrue(all(r["status"] == "confirmed"
                                for r in bookings(node)))

    def test_arrival_order_does_not_change_outcome(self):
        book(self.a, slot="10:00")
        book(self.b, slot="10:00")
        export_a, export_b = export_events(self.a), export_events(self.b)
        c, d = make_node("node-c"), make_node("node-d")
        try:
            import_events(c, export_b)
            import_events(c, export_a)
            import_events(d, export_a)
            import_events(d, export_b)
            sync_nodes(self.a, self.b)
            hashes = {n.state_hash() for n in (self.a, self.b, c, d)}
            self.assertEqual(len(hashes), 1)
            for node in (c, d):
                confirmed = [r for r in slot_records(node)
                             if r["status"] == "confirmed"]
                self.assertEqual(
                    confirmed[0]["data"]["_sync"]["record_uid"], "node-a:1")
        finally:
            c.close()
            d.close()

    def test_winner_cancellation_frees_slot_for_loser(self):
        winner = book(self.a, slot="10:00")
        book(self.b, slot="10:00")
        sync_nodes(self.a, self.b)
        before = {r["data"]["_sync"]["record_uid"]: r["status"]
                  for r in slot_records(self.b)}
        self.assertEqual(before,
                         {"node-a:1": "confirmed", "node-b:1": "cancelled"})
        cancelled = self.a.execute(
            "CancelBooking", actor="Customer",
            inputs={"booking": winner["record_id"]})
        self.assertTrue(cancelled["ok"], cancelled)
        sync_nodes(self.a, self.b)
        self.assertEqual(self.a.state_hash(), self.b.state_hash())
        statuses = {r["data"]["_sync"]["record_uid"]: r["status"]
                    for r in slot_records(self.b)}
        self.assertEqual(statuses,
                         {"node-a:1": "cancelled", "node-b:1": "confirmed"})
        audit_ops = [e["operation"] for e in self.b.runtime.audit_log()]
        self.assertIn("__sync_conflict_resolved__", audit_ops)


class IdempotencyTest(unittest.TestCase):
    def setUp(self):
        self.a = make_node("node-a")
        self.b = make_node("node-b")
        book(self.a, slot="10:00")
        book(self.b, slot="10:00")

    def tearDown(self):
        self.a.close()
        self.b.close()

    def test_resync_is_noop(self):
        first = sync_nodes(self.a, self.b)
        self.assertTrue(first["converged"])
        snapshot = (len(bookings(self.a)), len(bookings(self.b)),
                    len(self.a.runtime.audit_log()),
                    len(self.b.runtime.audit_log()),
                    self.a.state_hash(), self.b.state_hash())
        second = sync_nodes(self.a, self.b)
        self.assertEqual(second["a_to_b"]["applied"], 0)
        self.assertEqual(second["b_to_a"]["applied"], 0)
        self.assertTrue(second["converged"])
        self.assertEqual(snapshot,
                         (len(bookings(self.a)), len(bookings(self.b)),
                          len(self.a.runtime.audit_log()),
                          len(self.b.runtime.audit_log()),
                          self.a.state_hash(), self.b.state_hash()))

    def test_reimport_same_export_is_noop(self):
        payload = export_events(self.a)
        first = import_events(self.b, payload)
        self.assertEqual(first["applied"], 1)
        hash_after_first = self.b.state_hash()
        audit_len = len(self.b.runtime.audit_log())
        # JSON round-trip, as a file/HTTP transport would deliver it.
        again = import_events(self.b, json.loads(json.dumps(payload)))
        self.assertEqual(again["applied"], 0)
        self.assertEqual(again["skipped_duplicates"], 1)
        self.assertEqual(self.b.state_hash(), hash_after_first)
        self.assertEqual(len(self.b.runtime.audit_log()), audit_len)
        self.assertEqual(len(bookings(self.b)), 2)


class OfflineQueueAndTransportTest(unittest.TestCase):
    def test_partitioned_events_queue_then_reconcile_via_file(self):
        a, b = make_node("node-a"), make_node("node-b")
        try:
            # Direct runtime use (bypassing SyncNode.execute) is still
            # discovered as offline queue at export time.
            a.runtime.execute(
                "BookHaircut", actor="Customer",
                inputs={"barber": "Ada", "service": "Cut", "slot": "10:00"})
            book(b, slot="10:00")
            book(b, slot="12:00")
            self.assertEqual(a.pending_for(b.vector()), 1)
            self.assertEqual(b.pending_for(a.vector()), 2)

            with tempfile.TemporaryDirectory() as tmp:
                path_a = os.path.join(tmp, "a-sync.json")
                path_b = os.path.join(tmp, "b-sync.json")
                a.export_to_file(path_a)
                b.export_to_file(path_b)
                report_b = b.import_from_file(path_a)
                report_a = a.import_from_file(path_b)
            self.assertEqual(report_b["applied"], 1)
            self.assertEqual(report_a["applied"], 2)
            self.assertEqual(a.state_hash(), b.state_hash())
            self.assertEqual(a.pending_for(b.vector()), 0)
            self.assertEqual(b.pending_for(a.vector()), 0)
            confirmed = [r for r in slot_records(a)
                         if r["status"] == "confirmed"]
            self.assertEqual(len(confirmed), 1)
        finally:
            a.close()
            b.close()

    def test_delta_export_since_vector(self):
        a, b = make_node("node-a"), make_node("node-b")
        try:
            book(a, slot="10:00")
            sync_nodes(a, b)
            book(a, slot="11:00")
            delta = a.export_events(since=b.vector())
            self.assertEqual([e["event_id"] for e in delta["events"]],
                             ["node-a:2"])
            report = b.import_events(delta)
            self.assertEqual(report["applied"], 1)
            self.assertEqual(a.state_hash(), b.state_hash())
        finally:
            a.close()
            b.close()

    def test_persistent_node_identity_and_clock(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "node.db")
            first = make_node("shop-tablet", db_path=path)
            book(first, slot="10:00")
            first.close()
            reopened = SyncNode(WholeRuntime(GRAPH, db_path=path))
            try:
                self.assertEqual(reopened.node_id, "shop-tablet")
                result = book(reopened, slot="11:00")
                self.assertEqual(result["sync"]["event_id"],
                                 "shop-tablet:2")
                self.assertEqual(result["sync"]["lamport"], 2)
            finally:
                reopened.close()
            with self.assertRaises(ValueError):
                make_node("impostor", db_path=path)


class UpdateReplicationTest(unittest.TestCase):
    def setUp(self):
        self.a = make_node("node-a")
        self.b = make_node("node-b")

    def tearDown(self):
        self.a.close()
        self.b.close()

    def test_cancel_and_pay_replicate_across_nodes(self):
        booked = book(self.a, slot="10:00")
        other = book(self.a, slot="11:00")
        sync_nodes(self.a, self.b)
        # B acts on its local ids; identity travels by record_uid.
        b_records = {r["data"]["slot"]: r for r in bookings(self.b)}
        cancelled = self.b.execute(
            "CancelBooking", actor="Customer",
            inputs={"booking": b_records["10:00"]["id"]})
        self.assertTrue(cancelled["ok"], cancelled)
        self.b.grant_consent("Customer", "PaymentConsent")
        paid = self.b.execute(
            "Pay", actor="Customer",
            inputs={"booking": b_records["11:00"]["id"], "method": "cash"},
            idempotency_key="pay-1")
        self.assertTrue(paid["ok"], paid)
        sync_nodes(self.a, self.b)
        self.assertEqual(self.a.state_hash(), self.b.state_hash())
        a_records = {r["data"]["slot"]: r for r in bookings(self.a)}
        self.assertEqual(a_records["10:00"]["status"], "cancelled")
        self.assertTrue(a_records["11:00"]["data"]["paid"])
        self.assertEqual(a_records["11:00"]["status"], "confirmed")
        self.assertEqual(booked["sync"]["record_uid"], "node-a:1")
        self.assertEqual(other["sync"]["record_uid"], "node-a:2")

    def test_denied_event_replicates_as_audit_only(self):
        denied = self.a.execute(
            "BookHaircut", actor="Barber",
            inputs={"barber": "Ada", "service": "Cut", "slot": "10:00"})
        self.assertFalse(denied["ok"])
        sync_nodes(self.a, self.b)
        self.assertEqual(bookings(self.b), [])
        audit = self.b.runtime.audit_log()
        self.assertEqual(len(audit), 1)
        self.assertEqual(audit[0]["actor"], "Barber")
        self.assertFalse(audit[0]["result"]["ok"])
        self.assertEqual(audit[0]["result"]["error"]["code"],
                         "permission_denied")
        self.assertEqual(audit[0]["result"]["sync"]["origin_node"],
                         "node-a")

    def test_local_double_booking_refused_not_silently_confirmed(self):
        # The runtime enforces the invariant locally; sync resolution
        # is for conflicts created across a partition, where neither
        # node could see the other (covered by ConvergenceTest).
        book(self.a, slot="10:00")
        second = self.a.execute(
            "BookHaircut", actor="Customer",
            inputs={"barber": "Ada", "service": "Shave", "slot": "10:00"})
        self.assertFalse(second["ok"])
        self.assertEqual(second["error"]["code"], "invariant_violation")
        self.assertEqual(len(slot_records(self.a)), 1)
        self.assertEqual(slot_records(self.a)[0]["status"], "confirmed")
        # The refusal is itself a replicated audit event.
        sync_nodes(self.a, self.b)
        self.assertEqual(self.a.state_hash(), self.b.state_hash())
        denied = [e for e in self.b.runtime.audit_log() if not e["result"]["ok"]]
        self.assertEqual(len(denied), 1)


class ConsentMetadataTest(unittest.TestCase):
    def test_consent_snapshot_travels_with_event(self):
        a = make_node("node-a", graph=CONSENT_GRAPH)
        b = make_node("node-b", graph=CONSENT_GRAPH)
        try:
            booked = a.execute(
                "BookHaircut", actor="Customer",
                inputs={"barber": "Ada", "service": "Cut", "slot": "10:00",
                        "price": 5000})
            self.assertTrue(booked["ok"], booked)
            grant = a.runtime.grant_consent("Customer", "payments",
                                            {"max_amount": 10000})
            paid = a.execute(
                "Pay", actor="Customer",
                inputs={"booking": booked["record_id"], "method": "card",
                        "amount": 5000},
                idempotency_key="pay-9", consent=grant["id"])
            self.assertTrue(paid["ok"], paid)

            payload = export_events(a)
            pay_event = [e for e in payload["events"]
                         if e["operation"] == "Pay"][0]
            self.assertEqual(pay_event["actor"], "Customer")
            self.assertEqual(pay_event["idempotency_key"], "pay-9")
            self.assertEqual(pay_event["consent"]["ref"], grant["id"])
            self.assertEqual(pay_event["consent"]["grants"],
                             [{"scope": "payments",
                               "limits": {"max_amount": 10000},
                               "revoked": False}])

            # B holds no consent grant, yet converges: the origin node
            # authorised the payment, and the metadata proves it.
            sync_nodes(a, b)
            self.assertEqual(a.state_hash(), b.state_hash())
            self.assertTrue(bookings(b)[0]["data"]["paid"])
            audit = [e for e in b.runtime.audit_log()
                     if e["operation"] == "Pay"]
            self.assertEqual(
                audit[0]["result"]["sync"]["consent"]["grants"][0]["scope"],
                "payments")
        finally:
            a.close()
            b.close()


class SafetyTest(unittest.TestCase):
    def setUp(self):
        self.a = make_node("node-a")
        self.b = make_node("node-b")
        book(self.a, slot="10:00")

    def tearDown(self):
        self.a.close()
        self.b.close()

    def test_tampered_event_rejected_not_stored(self):
        payload = export_events(self.a)
        payload["events"][0]["inputs"]["slot"] = "23:59"
        payload["events"][0]["effect"]["snapshot"]["slot"] = "23:59"
        report = import_events(self.b, payload)
        self.assertEqual(report["applied"], 0)
        self.assertEqual(len(report["rejected"]), 1)
        self.assertIn("hash", report["rejected"][0]["reason"])
        self.assertEqual(bookings(self.b), [])
        # A clean re-send still applies (rejection stored nothing).
        clean = import_events(self.b, export_events(self.a))
        self.assertEqual(clean["applied"], 1)

    def test_graph_mismatch_and_same_node_id_refused(self):
        other_graph = parse("""
product Other {
  outcome: "Something else entirely."
  targets: [web]
}
actor Customer
entity Booking {
  fields: [barber, slot, status]
  lifecycle: [requested, confirmed, cancelled]
  invariant: "no two confirmed bookings overlap for one barber"
  privacy: "owner only"
}
operation BookHaircut {
  actor: Customer
  input: [barber, slot]
  effect: "create Booking with status confirmed"
  failure: "SlotTaken: offer another slot"
}
""")
        stranger = make_node("node-c", graph=other_graph)
        try:
            with self.assertRaises(ValueError):
                stranger.import_events(export_events(self.a))
        finally:
            stranger.close()
        twin = make_node("node-a")
        try:
            with self.assertRaises(ValueError):
                sync_nodes(self.a, twin)
        finally:
            twin.close()


class TestIntervalOverlapSync(unittest.TestCase):
    def test_overlapping_timeranges_conflict_deterministically(self):
        a, b = make_node("node-a"), make_node("node-b")
        try:
            book(a, slot="10:00-11:00")
            book(b, slot="10:30-11:30")
            report = sync_nodes(a, b)
            self.assertTrue(report["converged"])
            for node in (a, b):
                statuses = sorted(r["data"]["status"]
                                  for r in node.records("Booking"))
                self.assertEqual(statuses, ["cancelled", "confirmed"])
            self.assertEqual(len(report["conflicts"]), 1)
        finally:
            a.close(); b.close()


if __name__ == "__main__":
    unittest.main()
