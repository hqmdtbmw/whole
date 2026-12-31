"""Lane 6 (v0.8 release engineering): bundle, doctor, migration, guard.

Migration path under test: whole.evolution (verify_migration /
build_migration) -- it is importable and usable, so the helper must
use it and say so in ``path_used``; the record-shape fallback is
tested directly as the documented import-failure path.
"""
import copy
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole.doctor import diagnose, format_report
from whole.release import (
    build_release, capture_baselines, compare, load_baselines,
    migrate_records_fallback, run_upgrade_migration, verify_bundle,
    write_baselines,
)

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
EXAMPLES = os.path.join(ROOT, "examples")
BASELINES = os.path.join(ROOT, "benchmark", "BASELINES.json")


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def synthetic_root(base):
    """Minimal Whole tree: package, example, docs, registry, top files."""
    write(os.path.join(base, "whole", "__init__.py"),
          '__version__ = "9.9.9"\n')
    write(os.path.join(base, "whole", "cli.py"), "# cli\n")
    write(os.path.join(base, "whole", "__pycache__", "cli.pyc"), "junk")
    write(os.path.join(base, "examples", "demo.whole"), "actor Customer\n")
    write(os.path.join(base, "docs", "GUIDE.md"), "# guide\n")
    write(os.path.join(base, "registry", "demo", "fragment.whole"),
          "actor Customer\n")
    write(os.path.join(base, "registry", "demo", "manifest.json"),
          json.dumps({"name": "demo", "version": "1.0.0"}))
    for name in ("README.md", "CHANGELOG.md", "AGENTS.md",
                 "BENCHMARK.md"):
        write(os.path.join(base, name), f"# {name}\n")
    write(os.path.join(base, "pyproject.toml"),
          '[project]\nname = "whole-lang"\nversion = "9.9.9"\n')
    return base


def read_members(tarball):
    with tarfile.open(tarball, "r:*") as tar:
        return {m.name: tar.extractfile(m).read()
                for m in tar.getmembers() if m.isfile()}


def rewrite_tarball(path, members):
    with tarfile.open(path, "w:gz") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))


class ReleaseBundleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = synthetic_root(os.path.join(self.tmp.name, "tree"))

    def build(self, out="out", version="9.9.9", **kwargs):
        return build_release(version, os.path.join(self.tmp.name, out),
                             root=self.root, **kwargs)

    def test_bundle_contents_manifest_sbom_checksums(self):
        result = self.build()
        self.assertTrue(result["ok"])
        members = read_members(result["tarball"])
        names = set(members)
        for expected in (
                "whole-9.9.9/whole/__init__.py",
                "whole-9.9.9/whole/cli.py",
                "whole-9.9.9/examples/demo.whole",
                "whole-9.9.9/docs/GUIDE.md",
                "whole-9.9.9/registry/demo/manifest.json",
                "whole-9.9.9/README.md", "whole-9.9.9/CHANGELOG.md",
                "whole-9.9.9/AGENTS.md", "whole-9.9.9/pyproject.toml",
                "whole-9.9.9/SHA256SUMS", "whole-9.9.9/SBOM.spdx.json",
                "whole-9.9.9/RELEASE-MANIFEST.json"):
            self.assertIn(expected, names)
        self.assertNotIn("whole-9.9.9/whole/__pycache__/cli.pyc", names)

        manifest = json.loads(members["whole-9.9.9/RELEASE-MANIFEST.json"])
        self.assertEqual(manifest["version"], "9.9.9")
        self.assertIsNone(manifest["test_count"])  # placeholder, not guessed
        self.assertIn("placeholder", manifest["test_count_status"])
        self.assertEqual(manifest["dependencies"], [])
        self.assertTrue(all(len(f["sha256"]) == 64
                            for f in manifest["files"]))
        sbom = json.loads(members["whole-9.9.9/SBOM.spdx.json"])
        self.assertEqual(sbom["spdxVersion"], "SPDX-2.3")
        self.assertTrue(sbom["packages"])
        sums = members["whole-9.9.9/SHA256SUMS"].decode()
        self.assertIn("  whole/cli.py\n", sums)
        self.assertNotIn("SHA256SUMS", sums)  # sums never list themselves
        for sidecar in ("checksums_path", "manifest_path", "sbom_path",
                        "tarball_sha256_path"):
            self.assertTrue(os.path.isfile(result[sidecar]), sidecar)

    def test_deterministic_bytes_and_member_metadata(self):
        first, second = self.build("a"), self.build("b")
        self.assertEqual(first["sha256"], second["sha256"])
        with open(first["tarball"], "rb") as f:
            a = f.read()
        with open(second["tarball"], "rb") as f:
            self.assertEqual(a, f.read())
        with tarfile.open(first["tarball"], "r:*") as tar:
            members = tar.getmembers()
        self.assertEqual([m.name for m in members],
                         sorted(m.name for m in members))
        for m in members:
            self.assertEqual((m.mtime, m.uid, m.gid, m.uname, m.gname),
                             (0, 0, 0, "", ""))

    def test_verify_ok_then_tamper_detected(self):
        result = self.build()
        report = verify_bundle(result["tarball"])
        self.assertTrue(report["ok"], report["errors"])
        self.assertEqual(report["version"], "9.9.9")
        self.assertGreater(report["checked"], 0)

        members = read_members(result["tarball"])
        members["whole-9.9.9/README.md"] = b"# tampered\n"
        tampered = os.path.join(self.tmp.name, "tampered.tar.gz")
        rewrite_tarball(tampered, members)
        report = verify_bundle(tampered)
        self.assertFalse(report["ok"])
        self.assertTrue(any("checksum mismatch: README.md" in e
                            for e in report["errors"]), report["errors"])

    def test_verify_refuses_traversal_and_links(self):
        evil = os.path.join(self.tmp.name, "evil.tar.gz")
        rewrite_tarball(evil, {
            "whole-9.9.9/SHA256SUMS": b"",
            "../escape.txt": b"pwned",
            "/absolute.txt": b"pwned",
        })
        report = verify_bundle(evil)
        self.assertFalse(report["ok"])
        self.assertTrue(any("traversal" in e or "unsafe" in e
                            for e in report["errors"]), report["errors"])

        link = os.path.join(self.tmp.name, "link.tar.gz")
        with tarfile.open(link, "w:gz") as tar:
            info = tarfile.TarInfo("whole-9.9.9/link")
            info.type = tarfile.SYMTYPE
            info.linkname = "/etc/passwd"
            tar.addfile(info)
        report = verify_bundle(link)
        self.assertFalse(report["ok"])
        self.assertTrue(any("link member" in e for e in report["errors"]))

    def test_verify_missing_and_corrupt_never_raise(self):
        self.assertFalse(verify_bundle(
            os.path.join(self.tmp.name, "nope.tar.gz"))["ok"])
        corrupt = os.path.join(self.tmp.name, "corrupt.tar.gz")
        write(corrupt, "this is not a tarball")
        self.assertFalse(verify_bundle(corrupt)["ok"])

    def test_invalid_version_and_symlink_refused(self):
        for bad in ("../evil", "1.0/x", "", "a..b"):
            with self.assertRaises(ValueError):
                self.build(version=bad)
        os.symlink("/etc/hostname",
                   os.path.join(self.root, "docs", "linked.md"))
        with self.assertRaises(ValueError):
            self.build()

    def test_real_tree_bundle_verifies(self):
        result = build_release("0.8.0", os.path.join(self.tmp.name, "real"),
                               root=ROOT, test_count=123)
        self.assertEqual(result["manifest"]["test_count"], 123)
        self.assertEqual(result["manifest"]["missing_optional"], [])
        names = set(read_members(result["tarball"]))
        for expected in ("whole-0.8.0/whole/release.py",
                         "whole-0.8.0/whole/doctor.py",
                         "whole-0.8.0/examples/barbershop.whole",
                         "whole-0.8.0/registry/booking/manifest.json",
                         "whole-0.8.0/docs/REFERENCE.md"):
            self.assertIn(expected, names)
        report = verify_bundle(result["tarball"])
        self.assertTrue(report["ok"], report["errors"])


# ---------------------------------------------------------- migration

_HEAD = """
product TrimBook {
  outcome: "Customers book haircuts without double-booking."
  non_goals: [selling_products]
  targets: [web, agent_mcp]
}
actor Customer
actor Barber
"""
_TAIL = """
journey Book {
  steps: [choose_slot, BookHaircut, confirmation]
  empty: "no slots: show the next free day"
  error: "slot taken: offer nearest free slots"
  offline: "browse cached slots, queue the booking"
}
design TrimDesign {
  palette: "warm cream ground, ink text, one yellow accent; bright daylight"
  type: "one strong grotesque for headlines, one readable sans for body"
  voice: "direct and warm; every label says what happens next"
  motion: "fast and physical; confirmation lands with weight"
  background: "#EEE2B2"
  ink: "#111212"
  accent: "#8A6100"
  font: "Georgia, serif"
}
surface CustomerApp {
  actors: [Customer]
  journeys: [Book]
  design: TrimDesign
}
policy Access {
  rule: "customers see only their own bookings unless Barber"
}
"""
# v0.7-shaped graph: phone + legacy_code, lifecycle starts "requested".
OLD_GRAPH = _HEAD + """
entity Booking {
  fields: [customer: Text, phone: Text, legacy_code: Text, status: Status]
  lifecycle: [requested, confirmed, completed, cancelled]
  invariant: "phone is unique"
  privacy: "visible to the booking customer and the barber"
}
operation BookHaircut {
  actor: Customer
  input: [customer: Text, phone: Text]
  effect: "create Booking with status requested"
  failure: "SlotTaken: offer nearest free slots, never double-book"
  offline: "queue the request and confirm on reconnect"
}
""" + _TAIL
# v0.8 graph: phone renamed, legacy_code dropped, priority/email added,
# lifecycle state requested -> pending.
NEW_GRAPH = _HEAD + """
entity Booking {
  fields: [customer: Text, contact_phone: Text, priority: Quantity, email: Email optional, status: Status]
  lifecycle: [pending, confirmed, completed, cancelled]
  invariant: "contact_phone is unique"
  privacy: "visible to the booking customer and the barber"
}
operation BookHaircut {
  actor: Customer
  input: [customer: Text, contact_phone: Text]
  effect: "create Booking with status pending"
  failure: "SlotTaken: offer nearest free slots, never double-book"
  offline: "queue the request and confirm on reconnect"
}
""" + _TAIL
V07_RECORDS = {"Booking": [
    {"customer": "Ada", "phone": "+2341", "legacy_code": "L1",
     "status": "requested"},
    {"customer": "Tunde", "phone": "+2342", "legacy_code": "L2",
     "status": "confirmed"},
]}


class UpgradeMigrationTest(unittest.TestCase):
    def migrate(self, records):
        return run_upgrade_migration(
            records, OLD_GRAPH, NEW_GRAPH,
            defaults={"Booking.priority": 1},
            state_remap={"Booking": {"requested": "pending"}})

    def test_v07_records_survive_via_evolution(self):
        original = copy.deepcopy(V07_RECORDS)
        report = self.migrate(V07_RECORDS)
        self.assertEqual(V07_RECORDS, original)  # input untouched
        self.assertIn("whole.evolution", report["path_used"])
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["checker"]["errors"], 0)
        self.assertEqual(report["simulator"]["passed"],
                         report["simulator"]["total"])
        self.assertGreater(report["simulator"]["total"], 0)
        self.assertEqual((report["records_before"],
                          report["records_after"]), (2, 2))
        ada, tunde = report["migrated_records"]["Booking"]
        self.assertEqual(ada["contact_phone"], "+2341")   # rename
        self.assertNotIn("phone", ada)
        self.assertNotIn("legacy_code", ada)              # removed field
        self.assertEqual(ada["priority"], 1)              # added default
        self.assertIsNone(ada["email"])                   # optional add
        self.assertEqual(ada["status"], "pending")        # lifecycle remap
        self.assertEqual(tunde["status"], "confirmed")    # kept state
        self.assertEqual(tunde["customer"], "Tunde")      # data survives

    def test_migration_is_idempotent(self):
        once = self.migrate(V07_RECORDS)["migrated_records"]
        twice = self.migrate(once)["migrated_records"]
        self.assertEqual(once, twice)

    def test_fallback_record_shape_migration(self):
        migrated = migrate_records_fallback(
            V07_RECORDS,
            renames={"Booking": {"phone": "contact_phone"}},
            defaults={"Booking.priority": 1},
            state_remap={"Booking": {"requested": "pending"}},
            drop_fields={"Booking": ["legacy_code"]})
        ada = migrated["Booking"][0]
        self.assertEqual(ada, {"customer": "Ada",
                               "contact_phone": "+2341",
                               "status": "pending", "priority": 1})
        self.assertEqual(V07_RECORDS["Booking"][0]["phone"], "+2341")


# -------------------------------------------------------------- doctor

class DoctorTest(unittest.TestCase):
    def by_name(self, report):
        return {c["check"]: c for c in report["checks"]}

    def assert_well_formed(self, report):
        self.assertIn(report["status"], ("ok", "warn", "fail"))
        self.assertEqual(report["ok"], report["summary"]["fail"] == 0)
        for check in report["checks"]:
            self.assertEqual(set(check),
                             {"check", "status", "detail", "fix"})
            self.assertIn(check["status"], ("ok", "warn", "fail"))
            if check["status"] != "ok":
                self.assertTrue(check["fix"], check)

    def test_real_tree_is_healthy(self):
        report = diagnose(root=ROOT)
        self.assert_well_formed(report)
        checks = self.by_name(report)
        for name in ("python_version", "package_import",
                     "examples_parse", "registry_verification",
                     "writable:temp"):
            self.assertEqual(checks[name]["status"], "ok", checks[name])
        self.assertIn("modules verified",
                      checks["registry_verification"]["detail"])
        self.assertTrue(report["ok"], format_report(report))
        self.assertIn("whole doctor:", format_report(report))

    def test_missing_node_warns_never_crashes(self):
        report = diagnose(root=ROOT, which=lambda name: None)
        self.assert_well_formed(report)
        node = self.by_name(report)["node"]
        self.assertEqual(node["status"], "warn")
        self.assertIn("browser-verify", node["fix"])
        self.assertTrue(report["ok"])  # node is optional

    def test_node_timeout_and_old_version_warn(self):
        def hang(cmd, **kwargs):
            raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout"))
        report = diagnose(root=ROOT, which=lambda name: "/bin/node",
                          run=hang, node_timeout=0.01)
        self.assertEqual(self.by_name(report)["node"]["status"], "warn")
        self.assertIn("timed out", self.by_name(report)["node"]["detail"])

        def old(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 0, stdout="v16.0.0\n")
        report = diagnose(root=ROOT, which=lambda name: "/bin/node",
                          run=old)
        self.assertEqual(self.by_name(report)["node"]["status"], "warn")

        def current(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 0, stdout="v22.1.0\n")
        report = diagnose(root=ROOT, which=lambda name: "/bin/node",
                          run=current)
        self.assertEqual(self.by_name(report)["node"]["status"], "ok")

    def test_empty_root_degrades_gracefully(self):
        with tempfile.TemporaryDirectory() as empty:
            report = diagnose(root=empty, which=lambda name: None)
        self.assert_well_formed(report)
        checks = self.by_name(report)
        self.assertEqual(checks["examples_parse"]["status"], "warn")
        self.assertEqual(checks["registry_verification"]["status"], "warn")
        self.assertEqual(checks["version_consistency"]["status"], "warn")
        self.assertEqual(checks["python_version"]["status"], "ok")


# --------------------------------------------------- benchmark guard

class BenchmarkGuardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.baselines = capture_baselines(EXAMPLES)

    def test_capture_shape(self):
        examples = self.baselines["examples"]
        self.assertIn("barbershop", examples)
        barber = examples["barbershop"]
        for key in ("authored_lines", "generated_lines", "ratio",
                    "simulator_passed", "simulator_total",
                    "completeness", "checker_errors", "build_ok"):
            self.assertIn(key, barber)
        self.assertGreater(barber["ratio"], 1)
        self.assertEqual(barber["simulator_passed"],
                         barber["simulator_total"])
        # The refused fragment earns no density credit.
        self.assertFalse(examples["broken"]["build_ok"])
        self.assertIsNone(examples["broken"]["ratio"])

    def test_identical_input_passes(self):
        report = compare(copy.deepcopy(self.baselines), self.baselines)
        self.assertTrue(report["ok"], report["regressions"])
        self.assertEqual(report["regressions"], [])
        self.assertEqual(report["checked"],
                         len(self.baselines["examples"]))

    def test_within_tolerance_passes(self):
        current = copy.deepcopy(self.baselines)
        current["examples"]["barbershop"]["completeness"] -= 0.1
        current["examples"]["barbershop"]["ratio"] *= 0.99
        self.assertTrue(compare(current, self.baselines)["ok"])

    def test_synthetic_regression_is_caught(self):
        current = copy.deepcopy(self.baselines)
        barber = current["examples"]["barbershop"]
        barber["completeness"] -= 10
        barber["simulator_passed"] -= 1
        barber["ratio"] /= 2
        barber["generated_lines"] //= 2
        barber["checker_errors"] += 1
        del current["examples"]["clinic"]
        report = compare(current, self.baselines)
        self.assertFalse(report["ok"])
        metrics = {(r["example"], r["metric"])
                   for r in report["regressions"]}
        for expected in (("barbershop", "completeness"),
                         ("barbershop", "simulator_passed"),
                         ("barbershop", "ratio"),
                         ("barbershop", "generated_lines"),
                         ("barbershop", "checker_errors"),
                         ("clinic", "presence")):
            self.assertIn(expected, metrics)
        for regression in report["regressions"]:
            self.assertIn("baseline", regression)
            self.assertIn("current", regression)
            self.assertTrue(regression["message"])

    def test_authored_drift_is_change_not_regression(self):
        current = copy.deepcopy(self.baselines)
        current["examples"]["barbershop"]["authored_lines"] += 5
        report = compare(current, self.baselines)
        self.assertTrue(report["ok"], report["regressions"])
        self.assertTrue(any(c["metric"] == "authored_lines"
                            for c in report["changes"]))

    def test_committed_baselines_file(self):
        # Structure + self-consistency only: asserting current == file
        # here would make every deliberate generator/example change a
        # test failure instead of a guard report. The guard CLI is
        # where current-vs-committed is judged.
        committed = load_baselines(BASELINES)
        self.assertEqual(committed["format"],
                         "whole-benchmark-baselines/1")
        self.assertIn("barbershop", committed["examples"])
        self.assertIn("broken", committed["examples"])
        self.assertTrue(compare(committed, committed)["ok"])

    def test_write_and_reload_baselines(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "BASELINES.json")
            result = write_baselines(path, EXAMPLES)
            self.assertEqual(result["examples"],
                             len(self.baselines["examples"]))
            self.assertEqual(load_baselines(path)["examples"],
                             self.baselines["examples"])


if __name__ == "__main__":
    unittest.main()
