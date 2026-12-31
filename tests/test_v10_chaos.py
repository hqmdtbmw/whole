"""Lane 5 (v1.0.0-rc1 hardening round 2): chaos / failure tests.

Covers whole/resilience.py guards around corrupt DBs, simulated
disk-full, sync clock skew + duplicate storms, huge inputs, and the
resource-limits / error-message / accessibility audits. Temp dirs
only, no network, deterministic, well under 60s.
"""
import copy
import errno
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole import resilience as R
from whole.parser import parse
from whole.playground import SAMPLE
from whole.runtime import WholeRuntime
from whole.sync import SyncNode, _hash

ROOT = os.path.join(os.path.dirname(__file__), "..")


def barbershop():
    with open(os.path.join(ROOT, "examples", "barbershop.whole"),
              encoding="utf-8") as f:
        return parse(f.read())


GRAPH = barbershop()
BOOK = {"barber": "Ada", "service": "Cut", "slot": "10:00"}


def make_node(node_id):
    return SyncNode(WholeRuntime(GRAPH), node_id=node_id)


def assert_structured(test, diag):
    for key in ("code", "severity", "node", "message", "impact",
                "repair"):
        test.assertIn(key, diag)
    test.assertTrue(diag["code"])
    test.assertTrue(diag["impact"])
    test.assertTrue(diag["repair"])


class CorruptDatabaseTest(unittest.TestCase):
    def test_garbage_file_structured_and_unmodified(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "x.db")
            garbage = b"GARBAGE-NOT-SQLITE" * 200
            with open(path, "wb") as f:
                f.write(garbage)
            result = R.try_open_runtime(GRAPH, path)
            self.assertFalse(result["ok"])
            self.assertIsNone(result["runtime"])
            assert_structured(self, result["diagnostic"])
            self.assertEqual(result["diagnostic"]["code"], "R001")
            with open(path, "rb") as f:
                self.assertEqual(f.read(), garbage)  # never mutated
            with self.assertRaises(R.ResilienceError) as ctx:
                R.open_runtime(GRAPH, path)
            self.assertEqual(ctx.exception.code, "R001")

    def test_truncated_valid_db_structured(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "x.db")
            runtime = WholeRuntime(GRAPH, path)
            runtime.execute("BookHaircut", actor="Customer",
                            inputs=BOOK)
            runtime.close()
            with open(path, "rb") as f:
                data = f.read()
            for cut in (100, 1000, len(data) // 2):
                trunc = os.path.join(td, f"t{cut}.db")
                with open(trunc, "wb") as f:
                    f.write(data[:cut])
                result = R.try_open_runtime(GRAPH, trunc)
                self.assertFalse(result["ok"], cut)
                self.assertEqual(result["diagnostic"]["code"],
                                 "R001", cut)

    def test_directory_missing_parent_and_zero_byte(self):
        with tempfile.TemporaryDirectory() as td:
            result = R.try_open_runtime(GRAPH, td)
            self.assertFalse(result["ok"])
            self.assertEqual(result["diagnostic"]["code"], "R002")
            result = R.try_open_runtime(
                GRAPH, os.path.join(td, "nope", "x.db"))
            self.assertFalse(result["ok"])
            self.assertEqual(result["diagnostic"]["code"], "R002")
            self.assertFalse(os.path.exists(os.path.join(td, "nope")))
            zero = os.path.join(td, "zero.db")
            open(zero, "wb").close()
            result = R.try_open_runtime(GRAPH, zero)
            self.assertTrue(result["ok"], result["diagnostic"])
            result["runtime"].close()

    def test_locked_and_readonly_classified_structured(self):
        # Fault injection: runtime open raises the sqlite errors a
        # locked / read-only DB produces; both must come back as
        # structured diagnostics, not tracebacks or hangs.
        for message in ("database is locked",
                        "attempt to write a readonly database",
                        "unable to open database file"):
            with mock.patch(
                    "whole.runtime.WholeRuntime",
                    side_effect=sqlite3.OperationalError(message)):
                result = R.try_open_runtime(GRAPH, ":memory:")
            self.assertFalse(result["ok"], message)
            self.assertEqual(result["diagnostic"]["code"], "R002",
                             message)
            assert_structured(self, result["diagnostic"])

    def test_invalid_graph_structured(self):
        result = R.try_open_runtime(None)
        self.assertFalse(result["ok"])
        self.assertEqual(result["diagnostic"]["code"], "R008")
        result = R.try_open_runtime({"nodes": "nope"})
        self.assertFalse(result["ok"])

    def test_healthy_db_opens_and_roundtrips(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "ok.db")
            runtime = R.open_runtime(GRAPH, path)
            result = R.execute_resilient(
                runtime, "BookHaircut", actor="Customer", inputs=BOOK)
            self.assertTrue(result["ok"], result)
            runtime.close()
            runtime = R.open_runtime(GRAPH, path)
            self.assertEqual(len(runtime.list_records("Booking")), 1)
            runtime.close()


class DiskFullTest(unittest.TestCase):
    def test_sqlite_disk_full_is_structured_and_atomic(self):
        # Real ENOSPC shape: cap the DB at its current page count so
        # the next write hits "database or disk is full".
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "x.db")
            runtime = R.open_runtime(GRAPH, path)
            first = R.execute_resilient(
                runtime, "BookHaircut", actor="Customer", inputs=BOOK)
            self.assertTrue(first["ok"], first)
            pages = runtime._db.execute(
                "PRAGMA page_count").fetchone()[0]
            runtime._db.execute(f"PRAGMA max_page_count={pages}")
            result = R.execute_resilient(
                runtime, "BookHaircut", actor="Customer",
                inputs={"barber": "Bo", "service": "Cut",
                        "slot": "11:00", "note": "x" * 20000})
            self.assertFalse(result["ok"])
            self.assertEqual(result["http_status"], 507)
            self.assertEqual(result["error"]["code"], "R003")
            assert_structured(self, result["diagnostic"])
            # Atomic: neither the record nor an audit event landed.
            self.assertEqual(len(runtime.list_records("Booking")), 1)
            self.assertEqual(len(runtime.audit_log()), 1)
            runtime.close()
            reopened = R.open_runtime(GRAPH, path)
            self.assertEqual(
                len(reopened.list_records("Booking")), 1)
            reopened.close()

    def test_atomic_write_disk_full_preserves_original(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "out.txt")
            R.atomic_write_text(path, "original")

            class FailingWriter:
                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    return False

                def write(self, data):
                    raise OSError(errno.ENOSPC,
                                  "No space left on device")

                def flush(self):
                    pass

            report = R.try_atomic_write_bytes(
                path, b"replacement that must not land",
                opener=lambda p, mode: FailingWriter())
            self.assertFalse(report["ok"])
            self.assertEqual(report["diagnostic"]["code"], "R003")
            with open(path, encoding="utf-8") as f:
                self.assertEqual(f.read(), "original")
            self.assertEqual(os.listdir(td), ["out.txt"])  # no litter

    def test_atomic_write_success_and_missing_dir(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "a.txt")
            report = R.atomic_write_text(path, "hello")
            self.assertTrue(report["ok"])
            self.assertEqual(report["bytes"], 5)
            with open(path, encoding="utf-8") as f:
                self.assertEqual(f.read(), "hello")
            report = R.try_atomic_write_bytes(
                os.path.join(td, "nope", "a.txt"), b"x")
            self.assertFalse(report["ok"])
            self.assertEqual(report["diagnostic"]["code"], "R007")

    def test_corrupt_row_execute_is_structured(self):
        runtime = WholeRuntime(GRAPH)
        runtime.execute("BookHaircut", actor="Customer", inputs=BOOK)
        runtime._db.execute(
            "UPDATE records SET data_json='not json{{'")
        runtime._db.commit()
        result = R.execute_resilient(
            runtime, "BookHaircut", actor="Customer",
            inputs={"barber": "Bo", "service": "Cut",
                    "slot": "11:00"})
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "R001")
        runtime.close()


class HugeInputTest(unittest.TestCase):
    def test_oversized_source_rejected_before_parse(self):
        source = "# " + "x" * (2 * 1024 * 1024) + "\nactor A\n"
        start = time.monotonic()
        with self.assertRaises(R.ResilienceError) as ctx:
            R.parse_bounded(source)
        self.assertLess(time.monotonic() - start, 5)
        self.assertEqual(ctx.exception.code, "R004")
        assert_structured(self, ctx.exception.diagnostic())

    def test_many_nodes_list_bomb_deep_nesting_long_line(self):
        cases = {
            "many_nodes": "actor A\n" * 20000,
            "list_bomb": "entity E {\n  fields: ["
                         + ",".join(f"f{i}" for i in range(5000))
                         + "]\n}\n",
            "deep_nesting": "entity E {\n  fields: ["
                            + "[" * 500 + "x" + "]" * 500 + "]\n}\n",
            "long_line": "entity E {\n  fields: ["
                         + "x" * 50000 + "]\n}\n",
        }
        for name, source in cases.items():
            with self.assertRaises(R.ResilienceError, msg=name) as ctx:
                R.parse_bounded(source)
            self.assertEqual(ctx.exception.code, "R004", name)

    def test_legit_sources_still_parse_and_check(self):
        for name in ("barbershop", "clinic", "inventory"):
            with open(os.path.join(ROOT, "examples",
                                   f"{name}.whole"),
                      encoding="utf-8") as f:
                graph = R.parse_bounded(f.read())
            report = R.check_bounded(graph)
            self.assertTrue(report["ok"], (name, report))
        graph = R.parse_bounded(SAMPLE)
        self.assertTrue(R.check_bounded(graph)["ok"])

    def test_parse_error_keeps_w000_diagnostic(self):
        with self.assertRaises(R.ResilienceError) as ctx:
            R.parse_bounded("nonsense here\n")
        self.assertEqual(ctx.exception.code, "W000")

    def test_check_bounded_node_cap_and_truncation(self):
        big = {"version": "0.1", "nodes": [
            {"id": f"actor:A{i}", "kind": "actor", "name": f"A{i}",
             "extends": None, "fields": {}, "line": 1}
            for i in range(20000)]}
        report = R.check_bounded(big)
        self.assertFalse(report["ok"])
        self.assertEqual(report["diagnostic"]["code"], "R004")
        # Duplicate actors: diagnostics truncated, counts honest.
        dup = {"version": "0.1", "nodes": [
            {"id": "actor:A", "kind": "actor", "name": "A",
             "extends": None, "fields": {}, "line": 1}
            for _ in range(3000)]}
        report = R.check_bounded(dup, max_diagnostics=50)
        self.assertEqual(len(report["diagnostics"]), 50)
        self.assertTrue(report["truncated"])
        self.assertGreater(report["total_diagnostics"], 50)
        self.assertEqual(report["error_count"],
                         report["total_diagnostics"]
                         - report["warning_count"])

    def test_check_bounded_deep_graph_rejected(self):
        node = {"id": "actor:A", "kind": "actor", "name": "A",
                "extends": None, "fields": {}, "line": 1}
        deep = node
        for _ in range(100):
            deep = {"nested": deep}
        node["fields"] = deep
        report = R.check_bounded({"version": "0.1", "nodes": [node]})
        self.assertFalse(report["ok"])
        self.assertEqual(report["diagnostic"]["code"], "R004")

    def test_playground_caps_structured(self):
        status, payload = R.playground_action(
            "check", "x" * (300 * 1024))
        self.assertEqual(status, 413)
        assert_structured(self, payload["diagnostic"])
        deep = ("entity E {\n  fields: [" + "[" * 5000 + "x"
                + "]" * 5000 + "]\n}\n")
        status, payload = R.playground_action("check", deep)
        self.assertEqual(status, 413)
        self.assertEqual(payload["diagnostic"]["code"], "R004")
        bomb = ("entity E {\n  fields: ["
                + ",".join(f"f{i}" for i in range(5000)) + "]\n}\n")
        status, payload = R.playground_action("check", bomb)
        self.assertEqual(status, 413)
        status, payload = R.playground_action("check", SAMPLE)
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"], payload)
        status, payload = R.playground_action("nope", SAMPLE)
        self.assertEqual(status, 404)
        assert_structured(self, payload["diagnostic"])

    def test_execute_input_caps(self):
        runtime = WholeRuntime(GRAPH)
        result = R.execute_resilient(
            runtime, "BookHaircut", actor="Customer",
            inputs={"barber": "x" * (300 * 1024)})
        self.assertFalse(result["ok"])
        self.assertEqual(result["http_status"], 413)
        deep = current = {}
        for _ in range(100):
            current["n"] = {}
            current = current["n"]
        result = R.execute_resilient(
            runtime, "BookHaircut", actor="Customer",
            inputs={"barber": deep})
        self.assertFalse(result["ok"])
        self.assertEqual(len(runtime.list_records("Booking")), 0)
        runtime.close()


class SyncChaosTest(unittest.TestCase):
    def setUp(self):
        self.a = make_node("node-a")
        self.b = make_node("node-b")
        result = self.a.execute("BookHaircut", actor="Customer",
                                inputs=BOOK)
        assert result["ok"], result
        self.envelope = self.a.export_events()

    def tearDown(self):
        self.a.close()
        self.b.close()

    def mutated(self, mutate):
        payload = copy.deepcopy(self.envelope)
        for event in payload["events"]:
            mutate(event)
            event.pop("hash", None)
            event["hash"] = _hash({k: v for k, v in event.items()
                                   if k not in ("hash", "signature")})
        return payload

    def test_duplicate_storm_idempotent_and_bounded(self):
        start = time.monotonic()
        for _ in range(200):
            report = R.import_events_bounded(
                self.b, copy.deepcopy(self.envelope))
        self.assertLess(time.monotonic() - start, 20)
        self.assertEqual(report["applied"], 0)
        self.assertEqual(report["skipped_duplicates"], 1)
        self.assertEqual(len(self.b.records("Booking")), 1)
        self.assertEqual(len(self.b.runtime.audit_log()), 1)
        self.assertEqual(self.a.state_hash(), self.b.state_hash())

    def test_one_envelope_duplicate_bomb_deduped(self):
        payload = copy.deepcopy(self.envelope)
        payload["events"] = self.envelope["events"] * 5000
        report = R.import_events_bounded(self.b, payload)
        self.assertEqual(report["applied"], 1)
        self.assertEqual(report["duplicates_in_envelope"], 4999)
        self.assertEqual(len(self.b.records("Booking")), 1)

    def test_oversized_envelope_refused_wholesale(self):
        payload = copy.deepcopy(self.envelope)
        payload["events"] = self.envelope["events"] * 10001
        report = R.import_events_bounded(self.b, payload)
        self.assertFalse(report["ok"])
        self.assertEqual(report["diagnostic"]["code"], "R006")
        self.assertEqual(len(self.b.records("Booking")), 0)

    def test_future_timestamp_rejected_clock_not_poisoned(self):
        payload = self.mutated(
            lambda e: e.update(ts="2999-01-01T00:00:00+00:00"))
        report = R.import_events_bounded(self.b, payload)
        self.assertFalse(report["ok"])
        self.assertEqual(report["applied"], 0)
        self.assertEqual(len(report["rejected"]), 1)
        assert_structured(self, report["rejected"][0]["diagnostic"])
        self.assertEqual(len(self.b.records("Booking")), 0)
        # The honest envelope still applies afterwards.
        report = R.import_events_bounded(self.b, self.envelope)
        self.assertEqual(report["applied"], 1)

    def test_lamport_poison_and_type_crashes_rejected(self):
        # Each of these previously crashed import or poisoned the
        # persisted local clock (see resilience docstring).
        cases = {
            "lamport_1e18": lambda e: e.update(lamport=10 ** 18),
            "lamport_str": lambda e: e.update(lamport="999"),
            "lamport_negative": lambda e: e.update(lamport=-5),
            "lamport_bool": lambda e: e.update(lamport=True),
            "ts_huge_int": lambda e: e.update(ts=10 ** 30),
            "ts_garbage": lambda e: e.update(ts="not-a-date"),
            "seq_huge": lambda e: e.update(sync_seq=10 ** 18),
            "forged_id": lambda e: e.update(event_id="node-z:1"),
        }
        for name, mutate in cases.items():
            node = make_node("node-d")
            try:
                report = R.import_events_bounded(
                    node, self.mutated(mutate))
                self.assertFalse(report["ok"], name)
                self.assertEqual(report["applied"], 0, name)
                self.assertEqual(len(node.records("Booking")), 0,
                                 name)
                # Local clock unpoisoned: next local event is small.
                result = node.execute(
                    "BookHaircut", actor="Customer",
                    inputs={"barber": "Bo", "service": "Cut",
                            "slot": "11:00"})
                self.assertTrue(result["ok"], (name, result))
                self.assertLess(result["sync"]["lamport"], 100, name)
            finally:
                node.close()

    def test_tampered_duplicate_rejected(self):
        payload = copy.deepcopy(self.envelope)
        evil = copy.deepcopy(self.envelope["events"][0])
        evil["effect"]["snapshot"]["barber"] = "Mallory"
        evil.pop("hash", None)
        evil["hash"] = _hash({k: v for k, v in evil.items()
                              if k not in ("hash", "signature")})
        payload["events"] = [self.envelope["events"][0], evil]
        report = R.import_events_bounded(self.b, payload)
        self.assertEqual(report["applied"], 1)
        self.assertEqual(len(report["rejected"]), 1)
        records = self.b.records("Booking")
        self.assertEqual(records[0]["data"]["barber"], "Ada")

    def test_malformed_envelope_structured(self):
        for payload in (None, {}, {"format": "nope", "events": []},
                        {"format": "whole-sync/1",
                         "events": "nope"}):
            report = R.import_events_bounded(self.b, payload)
            self.assertFalse(report["ok"], payload)
            assert_structured(self, report["diagnostic"])

    def test_past_timestamp_and_normal_sync_still_work(self):
        payload = self.mutated(
            lambda e: e.update(ts="2020-01-01T00:00:00+00:00"))
        report = R.import_events_bounded(self.b, payload)
        self.assertEqual(report["applied"], 1, report)


class AuditTest(unittest.TestCase):
    def test_resource_limits_inventory(self):
        report = R.resource_limits()
        by_key = {(s["surface"], s["limit"]): s["value"]
                  for s in report["surfaces"]}
        self.assertEqual(by_key[("playground", "source bytes")],
                         200 * 1024)
        self.assertEqual(
            by_key[("runtime http", "request body bytes")], 1000000)
        self.assertEqual(by_key[("mcp", "source/file bytes")],
                         1024 * 1024)
        self.assertEqual(
            by_key[("realtime broker", "per-subscriber queue")], 100)
        unbounded = {u["surface"] for u in report["unbounded"]}
        for surface in ("parser.parse", "checker.check",
                        "sync.import_events", "lsp.read_message",
                        "runtime direct API"):
            self.assertIn(surface, unbounded)
        for entry in report["unbounded"]:
            self.assertTrue(entry["risk"])
            self.assertTrue(entry["repair"])
        json.dumps(report)  # inventory is serialisable evidence

    def test_error_message_audit(self):
        report = R.error_message_audit()
        self.assertGreaterEqual(report["files_scanned"], 50)
        classes = report["raises_by_classification"]
        # _err factories + diagnostic errors are full-diagnostic,
        # not builtin noise.
        self.assertGreater(classes["full_diagnostic"], 100)
        self.assertGreater(classes["code_only"], 100)
        self.assertGreater(classes["builtin_unstructured"], 50)
        self.assertGreater(
            report["message_dicts_by_classification"]
            ["message_only"], 10)
        self.assertGreater(
            report["runtime_error_calls_code_message"], 10)
        findings = report["findings"]
        self.assertTrue(findings)
        for finding in findings[:50]:
            self.assertIn("path", finding)
            self.assertIn("line", finding)
            self.assertIn("classification", finding)
        # Known user-facing gap: playground bare {ok, message} dicts.
        self.assertTrue(any(
            f["path"].endswith("playground.py")
            and f["classification"] == "message_only"
            for f in findings))
        # No full-diagnostic site is reported as a finding.
        self.assertFalse(any(
            f["classification"] == "full_diagnostic"
            for f in findings))

    def test_contrast_ratio(self):
        self.assertAlmostEqual(R.contrast_ratio("#000000", "#FFFFFF"),
                               21.0, places=1)
        self.assertAlmostEqual(R.contrast_ratio("#111212", "#111212"),
                               1.0, places=6)
        self.assertIsNone(R.contrast_ratio("red", "#FFFFFF"))

    def test_accessibility_audit_bad_page(self):
        bad = ("<html><head></head><body><h2>Hi</h2>"
               "<img src='x.png'><input id='name'>"
               "<button></button><iframe src='y'></iframe>"
               "<p id='dup'></p><p id='dup'></p>"
               "<style>body{background:#FFFFFF;color:#EEEEEE}"
               "a{outline:none;transition:all 1s}</style>"
               "</body></html>")
        audit = R.accessibility_audit(bad, surface="bad")
        self.assertFalse(audit["ok"])
        codes = {f["code"] for f in audit["findings"]}
        for code in ("A003", "A004", "A006", "A008", "A009",
                     "A010", "A011", "A012", "A013", "A015",
                     "A018"):
            self.assertIn(code, codes)
        for finding in audit["findings"]:
            assert_structured(self, finding)

    def test_accessibility_audit_good_page(self):
        good = (
            "<!DOCTYPE html><html lang='en'><head>"
            "<meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width'>"
            "<title>Good page</title><style>"
            ":root{--bg:#FFFFFF;--ink:#111212;--accent:#9A3412;"
            "--on-accent:#FFFFFF}"
            "body{background:var(--bg);color:var(--ink)}"
            ":focus-visible{outline:3px solid var(--ink)}"
            "@media (prefers-reduced-motion:reduce)"
            "{*{transition:none}}"
            "</style></head><body>"
            "<a href='#main'>Skip to content</a>"
            "<header><nav><a href='/'>Home</a></nav></header>"
            "<main id='main'><h1>Good</h1>"
            "<label for='name'>Name</label><input id='name'>"
            "<img src='x.png' alt='A thing'>"
            "<button>Save</button>"
            "<iframe title='Preview' src='y'></iframe></main>"
            "<footer>Done</footer></body></html>")
        audit = R.accessibility_audit(good, surface="good")
        self.assertTrue(audit["ok"], audit["findings"])
        self.assertEqual(audit["findings"], [])

    def test_generated_html_surfaces(self):
        report = R.audit_generated_html()
        surfaces = report["surfaces"]
        for name in ("playground", "docs", "skins_gallery",
                     "generated_app", "runtime_fallback"):
            self.assertIn(name, surfaces)
        self.assertTrue(any(name.startswith("skins_gallery_srcdoc")
                            for name in surfaces))
        # Every surface declares lang/title (no A003/A004 anywhere).
        for finding in report["findings"]:
            self.assertNotIn(finding["code"], ("A003", "A004"),
                             finding)
        # Known findings the coordinator owns (documented, not
        # silently fixed here): playground/docs/gallery-outer have
        # no focus style of their own; the runtime fallback page
        # has no <main> landmark.
        def codes(surface):
            return {f["code"] for f in surfaces[surface]["findings"]}
        # rc3: playground/docs/runtime-fallback a11y fixed.
        self.assertNotIn("A015", codes("playground"))
        self.assertNotIn("A015", codes("docs"))
        self.assertIn("A015", codes("skins_gallery"))
        self.assertNotIn("A006", codes("runtime_fallback"))
        self.assertTrue(surfaces["runtime_fallback"]["ok"],
                        surfaces["runtime_fallback"]["findings"])
        # The skin srcdoc document itself is clean of errors.
        srcdoc = next(v for k, v in surfaces.items()
                      if k.startswith("skins_gallery_srcdoc"))
        self.assertTrue(srcdoc["ok"], srcdoc["findings"])


if __name__ == "__main__":
    unittest.main()
