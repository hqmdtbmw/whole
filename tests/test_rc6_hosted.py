"""rc6 Lane 4: hosted backup/restore drill, dashboard, preflight.

The drill is the real thing in temp dirs: seed a file-backed runtime
(records, audit, identity person+role, consent, sync node) and a
registry with a real published module, back it up signed, destroy
the originals, restore into a fresh directory, and prove records /
audit / identity / registry survived. Corrupt, tampered, unsigned-
when-required and restore-over-existing backups must refuse with
structured diagnostics and write nothing.
"""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole import hosted_ops
from whole.hosted_ops import (HostedOpsError, backup_hosted,
                              dashboard_payload, deployment_preflight,
                              render_dashboard_html, restore_hosted,
                              verify_backup)
from whole.parser import parse
from whole.registry import list_modules
from whole.runtime import WholeRuntime
from whole.sync import SyncNode

ROOT = os.path.join(os.path.dirname(__file__), "..")
KEY = b"rc6-drill-signing-key-0123456789abcdef"
NOW = "2026-12-31T03:00:00+00:00"


def load_barbershop():
    with open(os.path.join(ROOT, "examples", "barbershop.whole"),
              encoding="utf-8") as f:
        return parse(f.read())


GRAPH = load_barbershop()


def seed(data_dir):
    """A hosted deployment's durable state, as the server leaves it."""
    os.makedirs(data_dir)
    db_path = os.path.join(data_dir, "whole.db")
    registry_dir = os.path.join(data_dir, "registry")
    shutil.copytree(os.path.join(ROOT, "registry", "booking"),
                    os.path.join(registry_dir, "booking"))
    runtime = WholeRuntime(GRAPH, db_path=db_path)
    node = SyncNode(runtime, node_id="node-drill")
    booked = runtime.execute(
        "BookHaircut", actor="Customer",
        inputs={"barber": "Ada", "service": "Cut", "slot": "10:00"})
    assert booked["ok"], booked
    denied = runtime.execute(
        "BookHaircut", actor="Barber",
        inputs={"barber": "Ada", "service": "Cut", "slot": "11:00"})
    assert not denied["ok"], denied
    runtime.create_person("Ada Lovelace", person_id="person-ada")
    runtime.assign_person_role("person-ada", "Customer")
    grant = runtime.grant_consent("Customer", "Pay",
                                  {"max_amount": 10000})
    assert grant["ok"], grant
    audit_before = runtime.audit_log()
    node.close()
    return db_path, registry_dir, audit_before


class BackupRestoreDrillTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = os.path.join(self.tmp.name, "data")
        self.db, self.registry, self.audit_before = seed(self.data)
        self.backup = os.path.join(self.tmp.name, "backup")

    def make_backup(self, **kw):
        kw.setdefault("signing_key", KEY)
        kw.setdefault("now", NOW)
        return backup_hosted(self.db, self.backup,
                             registry_dir=self.registry, **kw)

    def test_full_drill_seed_backup_destroy_restore_verify(self):
        report = self.make_backup(label="rc6 drill")
        self.assertTrue(report["ok"])
        self.assertTrue(report["signed"])
        self.assertEqual(report["created_at"], NOW)
        # Identity + sync live in the runtime DB: their tables are
        # in the manifest counts, not a separate file.
        tables = report["database_tables"]
        for table in ("records", "events", "consents",
                      "identity_persons", "identity_role_assignments",
                      "sync_meta", "sync_events"):
            self.assertIn(table, tables)
        self.assertEqual(tables["records"], 1)
        self.assertEqual(tables["identity_persons"], 1)
        self.assertEqual([m["name"] for m in
                          report["registry_modules"]], ["booking"])

        verified = verify_backup(self.backup, signing_key=KEY,
                                 require_signature=True)
        self.assertTrue(verified["ok"], verified["errors"])
        self.assertTrue(verified["signature_verified"])
        self.assertGreaterEqual(verified["files_checked"], 3)

        # Destroy the originals: the backup is now the only copy.
        shutil.rmtree(self.data)
        dest = os.path.join(self.tmp.name, "restored")
        restored = restore_hosted(self.backup, dest, signing_key=KEY,
                                  require_signature=True)
        self.assertTrue(restored["ok"], restored)
        self.assertEqual(restored["registry"]["verified"], 1)
        self.assertEqual(restored["registry"]["unverified"], 0)
        self.assertEqual(restored["warnings"], [])

        # A restored tree verifies as a backup until served from.
        self.assertTrue(verify_backup(dest, signing_key=KEY)["ok"])
        runtime = WholeRuntime(GRAPH, db_path=restored["db_path"])
        try:
            node = SyncNode(runtime, node_id="node-drill")
            records = runtime.list_records("Booking")
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["data"]["barber"], "Ada")
            audit = runtime.audit_log()
            self.assertEqual(
                [(e["seq"], e["operation"],
                  e["result"].get("ok")) for e in audit],
                [(e["seq"], e["operation"],
                  e["result"].get("ok"))
                 for e in self.audit_before])
            self.assertEqual(runtime.person_roles("person-ada"),
                             ["Customer"])
            self.assertEqual(node.node_id, "node-drill")
            self.assertTrue(node.vector())
        finally:
            runtime.close()
        modules = list_modules(restored["registry_dir"])
        self.assertEqual([m["name"] for m in modules], ["booking"])

    def test_corrupt_backup_refused_and_nothing_written(self):
        self.make_backup()
        victim = os.path.join(self.backup, "runtime.db")
        with open(victim, "r+b") as f:
            f.seek(200)
            original = f.read(1)
            f.seek(200)
            f.write(bytes([original[0] ^ 0xFF]))
        verified = verify_backup(self.backup, signing_key=KEY)
        self.assertFalse(verified["ok"])
        self.assertIn("HOPS013",
                      [e["code"] for e in verified["errors"]])
        dest = os.path.join(self.tmp.name, "restored")
        with self.assertRaises(HostedOpsError) as ctx:
            restore_hosted(self.backup, dest, signing_key=KEY)
        self.assertEqual(ctx.exception.code, "HOPS013")
        self.assertTrue(ctx.exception.diagnostic["repair"])
        self.assertFalse(os.path.exists(dest))

    def test_tampered_manifest_breaks_signature(self):
        self.make_backup()
        manifest_path = os.path.join(self.backup, "manifest.json")
        with open(manifest_path, encoding="utf-8") as f:
            manifest = json.load(f)
        manifest["label"] = "edited after signing"
        with open(manifest_path, "w") as f:
            json.dump(manifest, f)
        verified = verify_backup(self.backup, signing_key=KEY)
        self.assertFalse(verified["ok"])
        self.assertIn("HOPS011",
                      [e["code"] for e in verified["errors"]])

    def test_extra_and_missing_files_refused(self):
        self.make_backup()
        with open(os.path.join(self.backup, "stray.txt"), "w") as f:
            f.write("not in the manifest")
        verified = verify_backup(self.backup, signing_key=KEY)
        self.assertFalse(verified["ok"])
        os.remove(os.path.join(self.backup, "stray.txt"))
        os.remove(os.path.join(self.backup, "registry", "booking",
                               "fragment.whole"))
        verified = verify_backup(self.backup, signing_key=KEY)
        self.assertFalse(verified["ok"])
        self.assertIn("HOPS012",
                      [e["code"] for e in verified["errors"]])

    def test_signature_policy(self):
        # Unsigned backup + required signature / provided key: refuse.
        backup_hosted(self.db, self.backup, registry_dir=self.registry,
                      now=NOW)
        self.assertFalse(verify_backup(
            self.backup, require_signature=True)["ok"])
        self.assertFalse(verify_backup(
            self.backup, signing_key=KEY)["ok"])
        self.assertTrue(verify_backup(self.backup)["ok"])
        # Signed backup verified without a key: ok, but warned.
        signed = os.path.join(self.tmp.name, "signed")
        backup_hosted(self.db, signed, registry_dir=self.registry,
                      signing_key=KEY, now=NOW)
        verified = verify_backup(signed)
        self.assertTrue(verified["ok"], verified["errors"])
        self.assertFalse(verified["signature_verified"])
        self.assertTrue(verified["warnings"])
        self.assertFalse(verify_backup(
            signed, require_signature=True)["ok"])
        # Wrong key: refuse.
        self.assertFalse(verify_backup(
            signed, signing_key=b"wrong-key-wrong-key-wrong-key-00")
            ["ok"])

    def test_restore_over_existing_refused_then_explicit_overwrite(self):
        self.make_backup()
        dest = os.path.join(self.tmp.name, "live")
        os.makedirs(dest)
        with open(os.path.join(dest, "keep.txt"), "w") as f:
            f.write("newer live data")
        with self.assertRaises(HostedOpsError) as ctx:
            restore_hosted(self.backup, dest, signing_key=KEY)
        self.assertEqual(ctx.exception.code, "HOPS020")
        self.assertTrue(os.path.isfile(os.path.join(dest, "keep.txt")))
        restored = restore_hosted(self.backup, dest, signing_key=KEY,
                                  overwrite=True)
        self.assertTrue(restored["ok"])
        # Old destination moved aside, not deleted.
        self.assertTrue(os.path.isfile(
            os.path.join(dest + ".pre-restore", "keep.txt")))
        self.assertTrue(os.path.isfile(
            os.path.join(dest, "runtime.db")))

    def test_backup_destination_and_source_guards(self):
        self.make_backup()
        with self.assertRaises(HostedOpsError) as ctx:
            self.make_backup()
        self.assertEqual(ctx.exception.code, "HOPS004")
        with self.assertRaises(HostedOpsError) as ctx:
            backup_hosted(":memory:", os.path.join(self.tmp.name, "x"))
        self.assertEqual(ctx.exception.code, "HOPS002")
        with self.assertRaises(HostedOpsError) as ctx:
            backup_hosted(os.path.join(self.tmp.name, "nope.db"),
                          os.path.join(self.tmp.name, "y"))
        self.assertEqual(ctx.exception.code, "HOPS002")
        with self.assertRaises(HostedOpsError) as ctx:
            backup_hosted(self.db, os.path.join(self.tmp.name, "z"),
                          signing_key=b"short")
        self.assertEqual(ctx.exception.code, "HOPS001")
        for bad in ("x", "y", "z"):
            self.assertFalse(
                os.path.exists(os.path.join(self.tmp.name, bad)))


class DashboardTest(unittest.TestCase):
    def test_payload_from_seeded_runtime_activity(self):
        with tempfile.TemporaryDirectory() as tmp:
            runtime = WholeRuntime(
                GRAPH, db_path=os.path.join(tmp, "whole.db"))
            node = SyncNode(runtime, node_id="node-dash")
            try:
                booked = runtime.execute(
                    "BookHaircut", actor="Customer",
                    inputs={"barber": "Ada", "service": "Cut",
                            "slot": "10:00"})
                self.assertTrue(booked["ok"], booked)
                # Consent denial: Pay is consent-covered, no grant yet.
                blocked = runtime.execute(
                    "Pay", actor="Customer",
                    inputs={"booking": booked["record_id"],
                            "method": "card", "amount": 5000})
                self.assertEqual(blocked["error"]["code"],
                                 "consent_required")
                runtime.grant_consent("Customer", "Pay",
                                      {"max_amount": 10000})
                paid = runtime.execute(
                    "Pay", actor="Customer",
                    inputs={"booking": booked["record_id"],
                            "method": "card", "amount": 5000})
                self.assertTrue(paid["ok"], paid)
                denied = runtime.execute(
                    "BookHaircut", actor="Barber",
                    inputs={"barber": "Ada", "service": "Cut",
                            "slot": "11:00"})
                self.assertEqual(denied["error"]["code"],
                                 "permission_denied")
                payload = dashboard_payload(
                    runtime, sync_node=node,
                    peer_vectors={"behind-peer": {},
                                  "ahead-peer": {"node-dash": 99,
                                                 "other": 3}},
                    now=NOW)
            finally:
                runtime.close()
        self.assertEqual(payload["schema"],
                         "whole-hosted-dashboard/1")
        self.assertEqual(payload["generated_at"], NOW)
        self.assertEqual(payload["product"], "Barbershop")
        req = payload["requests"]
        self.assertEqual((req["total"], req["ok"], req["errors"]),
                         (4, 2, 2))
        self.assertEqual(req["error_rate"], 0.5)
        self.assertEqual(req["by_operation"]["BookHaircut"]["total"], 2)
        self.assertEqual(req["by_error_code"],
                         {"consent_required": 1,
                          "permission_denied": 1})
        self.assertEqual(payload["refusals"]["consent"]["count"], 1)
        self.assertEqual(payload["refusals"]["permission"]["count"], 1)
        self.assertEqual(payload["refusals"]["money_rule"]["count"], 0)
        self.assertEqual(payload["telemetry"]["operations"], 4)
        self.assertEqual(payload["budgets"]["status"], "none_declared")
        sync = payload["sync"]
        self.assertTrue(sync["available"])
        self.assertEqual(sync["node_id"], "node-dash")
        peers = {p["peer"]: p for p in sync["peers"]}
        self.assertGreater(peers["behind-peer"]
                           ["events_peer_missing"], 0)
        self.assertEqual(peers["behind-peer"]
                         ["events_local_missing"], 0)
        self.assertGreater(peers["ahead-peer"]
                           ["events_local_missing"], 0)
        self.assertEqual(sync["max_lag_events"],
                         max(p["lag_events"] for p in peers.values()))
        self.assertEqual(payload["health"]["status"], "degraded")
        self.assertEqual(payload["audit"]["entries"], 4)
        json.dumps(payload)  # payload is JSON-serialisable as-is

    def test_money_refusals_and_budgets_from_audit_data(self):
        audit = [
            {"seq": 1, "ts": NOW, "actor": "Buyer",
             "operation": "PayIntoEscrow",
             "result": {"ok": False, "http_status": 409,
                        "error": {"code": "money_rule_violation",
                                  "invariant": {"code": "W039"}}}},
            {"seq": 2, "ts": NOW, "actor": "Buyer",
             "operation": "PayIntoEscrow",
             "result": {"ok": True}},
            {"seq": 3, "ts": NOW, "actor": None,
             "operation": "__notification__:Receipt",
             "result": {"ok": True}},
        ]
        telemetry = {
            "operations": 2, "per_operation": {"PayIntoEscrow": 2},
            "latency_ms": {"count": 2, "p95": 12.0},
            "budgets": [{"name": "Ops", "metric": "operations",
                         "limit": 1, "observed": 2, "remaining": -1,
                         "blown": True, "enforced": True,
                         "unsupported": False, "node": "budget:Ops"}],
        }
        payload = dashboard_payload(audit=audit, telemetry=telemetry,
                                    now=NOW)
        self.assertEqual(payload["requests"]["total"], 2)
        self.assertEqual(payload["audit"]["system_entries"], 1)
        self.assertEqual(payload["refusals"]["money_rule"]["count"], 1)
        self.assertEqual(
            payload["refusals"]["money_rule"]["by_operation"],
            {"PayIntoEscrow": 1})
        self.assertEqual(payload["budgets"]["status"], "blown")
        self.assertEqual(payload["health"]["status"], "degraded")
        self.assertFalse(payload["sync"]["available"])
        self.assertIsNone(payload["sync"]["max_lag_events"])

    def test_html_is_static_escaped_and_asset_free(self):
        payload = dashboard_payload(
            audit=[{"seq": 1, "ts": NOW, "actor": "Customer",
                    "operation": "BookHaircut",
                    "result": {"ok": True}}],
            product="<script>alert(1)</script>", now=NOW)
        page = render_dashboard_html(payload)
        self.assertIn("BookHaircut", page)
        self.assertNotIn("<script>alert", page)
        self.assertIn("&lt;script&gt;", page)
        self.assertNotIn("http://", page)
        self.assertNotIn("https://", page)
        self.assertNotIn("<script", page)
        self.assertNotIn("src=", page)


class PreflightTest(unittest.TestCase):
    def test_non_loopback_without_token_fails(self):
        report = deployment_preflight(host="0.0.0.0", env={})
        self.assertFalse(report["ok"])
        by_check = {c["check"]: c for c in report["checks"]}
        self.assertEqual(by_check["hosted_token"]["status"], "fail")
        self.assertEqual(by_check["tls"]["status"], "warn")

    def test_loopback_with_secrets_warns_but_passes(self):
        env = {"WHOLE_HOSTED_TOKEN": "t" * 32,
               "WHOLE_SYNC_KEY": "ab" * 16,
               "WHOLE_BACKUP_KEY": "cd" * 16}
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "whole.db")
            registry = os.path.join(tmp, "registry")
            os.makedirs(registry)
            report = deployment_preflight(
                db_path=db, registry_dir=registry, env=env)
        self.assertTrue(report["ok"], report["checks"])
        rendered = json.dumps(report)
        for secret in env.values():
            self.assertNotIn(secret, rendered)

    def test_corrupt_database_fails_preflight(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "whole.db")
            with open(db, "wb") as f:
                f.write(b"not a database at all")
            report = deployment_preflight(db_path=db, env={})
        self.assertFalse(report["ok"])
        by_check = {c["check"]: c for c in report["checks"]}
        self.assertEqual(by_check["database"]["status"], "fail")


class ModuleCliTest(unittest.TestCase):
    def run_cli(self, argv, env_key=None):
        old = os.environ.get("WHOLE_BACKUP_KEY")
        if env_key is None:
            os.environ.pop("WHOLE_BACKUP_KEY", None)
        else:
            os.environ["WHOLE_BACKUP_KEY"] = env_key
        try:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = hosted_ops.main(argv)
            return code, json.loads(out.getvalue())
        finally:
            if old is None:
                os.environ.pop("WHOLE_BACKUP_KEY", None)
            else:
                os.environ["WHOLE_BACKUP_KEY"] = old

    def test_backup_verify_restore_dashboard_preflight(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, registry, _audit = seed(os.path.join(tmp, "data"))
            backup = os.path.join(tmp, "backup")
            code, report = self.run_cli(
                ["backup", "--db", db, "--registry", registry,
                 "--out", backup], env_key=KEY.decode())
            self.assertEqual(code, 0, report)
            self.assertTrue(report["signed"])
            code, report = self.run_cli(
                ["verify", backup, "--require-signature"],
                env_key=KEY.decode())
            self.assertEqual(code, 0, report)
            dest = os.path.join(tmp, "restored")
            code, report = self.run_cli(
                ["restore", backup, "--dest", dest],
                env_key=KEY.decode())
            self.assertEqual(code, 0, report)
            html_path = os.path.join(tmp, "dashboard.html")
            code, report = self.run_cli(
                ["dashboard",
                 os.path.join(ROOT, "examples", "barbershop.whole"),
                 "--db", report["db_path"], "--html", html_path])
            self.assertEqual(code, 0, report)
            self.assertEqual(report["requests"]["total"], 2)
            self.assertTrue(os.path.isfile(html_path))
            code, report = self.run_cli(
                ["preflight", "--db", db, "--registry", registry])
            self.assertIn(code, (0, 1))
            self.assertIn("checks", report)
            # Structured refusal exits 1 with a diagnostic.
            code, report = self.run_cli(
                ["restore", backup, "--dest", dest],
                env_key=KEY.decode())
            self.assertEqual(code, 1)
            self.assertEqual(report["diagnostic"]["code"], "HOPS020")


if __name__ == "__main__":
    unittest.main()
