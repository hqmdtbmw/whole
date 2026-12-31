"""rc4 interop depth: TS eject, SQL migration, Docker generation.

The node tests actually run the ejected server.mjs and POST an
operation to it (skipped when node is absent). The SQL tests apply a
forward+rollback pair to a real sqlite database for the DDL subset
sqlite supports; Postgres-only ALTER forms are asserted as text.
Docker is validated structurally only -- no daemon, no downloads.
"""
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole.parser import parse
from whole.interop_rc4 import (
    InteropRc4Error, docker_files, eject_typescript_server,
    sql_migration, sql_migration_plan, validate_compose_yaml,
    validate_dockerfile, write_generated,
)

ROOT = os.path.join(os.path.dirname(__file__), "..")
NODE = shutil.which("node")


def load_example(name):
    with open(os.path.join(ROOT, "examples", name), encoding="utf-8") as f:
        return parse(f.read())


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def http(method, url, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


class RunningServer:
    """Context manager: write ejected files, run server.mjs, stop it."""

    def __init__(self, files):
        self.files = files
        self.port = free_port()
        self.base = f"http://127.0.0.1:{self.port}"

    def __enter__(self):
        self.tmp = tempfile.TemporaryDirectory()
        write_generated(self.files, self.tmp.name)
        env = {**os.environ, "PORT": str(self.port), "HOST": "127.0.0.1"}
        self.proc = subprocess.Popen(
            [NODE, "server.mjs"], cwd=self.tmp.name, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        deadline = time.time() + 10
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise AssertionError(
                    f"server exited early: {self.proc.stdout.read()}")
            try:
                status, _ = http("GET", self.base + "/health")
                if status == 200:
                    return self
            except Exception:
                time.sleep(0.05)
        raise AssertionError("server did not become healthy in 10s")

    def __exit__(self, *exc):
        self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.tmp.cleanup()
        return False


class TestEjectShape(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = eject_typescript_server(load_example("inventory.whole"))

    def test_file_set(self):
        self.assertEqual(set(self.files),
                         {"server.ts", "server.mjs", "package.json",
                          "tsconfig.json", "README.md"})

    def test_package_and_tsconfig_are_valid_json_zero_runtime_deps(self):
        package = json.loads(self.files["package.json"])
        self.assertEqual(package["dependencies"], {})
        self.assertEqual(package["name"], "corner-shop-server")
        self.assertEqual(package["scripts"]["start"], "node server.mjs")
        tsconfig = json.loads(self.files["tsconfig.json"])
        self.assertTrue(tsconfig["compilerOptions"]["strict"])

    def test_typescript_has_typed_interfaces_from_entities(self):
        ts = self.files["server.ts"]
        self.assertIn("export interface Product {", ts)
        self.assertIn("export interface Order {", ts)
        self.assertIn("sku: string;", ts)
        self.assertIn('"active" | "low_stock"', ts)  # status union
        self.assertIn("export interface SellItemInput {", ts)
        self.assertIn("export type WholeActor =", ts)
        self.assertIn("WholeOperationSpec", ts)
        # the .mjs twin carries no type annotations
        self.assertNotIn("export interface", self.files["server.mjs"])

    def test_stubs_are_marked_in_both_twins(self):
        for name in ("server.ts", "server.mjs"):
            body = self.files[name]
            for marker in ("STUB(auth)", "STUB(consent)", "STUB(effect)",
                           "actorCan", "consentGranted",
                           "executeOperation", "/api/operations",
                           "x-whole-actor", "x-whole-consent"):
                self.assertIn(marker, body, f"{marker} missing in {name}")

    def test_readme_is_honest_about_stubs(self):
        readme = self.files["README.md"]
        for phrase in ("self-asserted", "never executed",
                       "not a production server"):
            self.assertIn(phrase, readme)

    def test_source_text_input_and_bad_input(self):
        files = eject_typescript_server(
            "product Tiny {\n  outcome: \"x\"\n"
            "  targets: [server]\n}\nactor User\n")
        self.assertIn("Tiny", files["server.mjs"])
        with self.assertRaises(InteropRc4Error):
            eject_typescript_server(42)
        with self.assertRaises(InteropRc4Error):
            eject_typescript_server(load_example("inventory.whole"),
                                    port=0)

    def test_deterministic(self):
        again = eject_typescript_server(load_example("inventory.whole"))
        self.assertEqual(again, self.files)


@unittest.skipUnless(NODE, "node not installed")
class TestEjectRuns(unittest.TestCase):
    def test_node_check_mjs_and_ts_where_supported(self):
        files = eject_typescript_server(load_example("barbershop.whole"))
        with tempfile.TemporaryDirectory() as tmp:
            write_generated(files, tmp)
            check = subprocess.run([NODE, "--check", "server.mjs"],
                                   cwd=tmp, capture_output=True, text=True)
            self.assertEqual(check.returncode, 0, check.stderr)
            version = subprocess.run([NODE, "--version"], capture_output=True,
                                     text=True).stdout.strip()
            major = int(version.lstrip("v").split(".")[0])
            if major >= 22:  # type stripping: --check parses the .ts
                check_ts = subprocess.run([NODE, "--check", "server.ts"],
                                          cwd=tmp, capture_output=True,
                                          text=True)
                self.assertEqual(check_ts.returncode, 0, check_ts.stderr)

    def test_operation_round_trip_and_gates(self):
        files = eject_typescript_server(load_example("inventory.whole"))
        with RunningServer(files) as srv:
            status, body = http("GET", srv.base + "/health")
            self.assertEqual((status, body["product"]), (200, "CornerShop"))

            url = srv.base + "/api/operations/SellItem"
            payload = {"product": "SKU1", "quantity": 2, "customer": "Ada"}
            # no actor header -> 401; wrong actor -> 403
            self.assertEqual(http("POST", url, payload)[0], 401)
            self.assertEqual(http("POST", url, payload,
                                  {"x-whole-actor": "Customer"})[0], 403)
            # invalid input -> 400 with named error
            status, body = http("POST", url,
                                {**payload, "quantity": -1},
                                {"x-whole-actor": "Cashier"})
            self.assertEqual(status, 400)
            self.assertIn("quantity", body["errors"][0])
            # unknown input key -> 400
            status, _ = http("POST", url, {**payload, "bogus": 1},
                             {"x-whole-actor": "Cashier"})
            self.assertEqual(status, 400)
            # happy path -> 200 stub result + audit id
            status, body = http("POST", url, payload,
                                {"x-whole-actor": "Cashier"})
            self.assertEqual(status, 200)
            self.assertTrue(body["result"]["stub"])
            self.assertTrue(body["auditId"])

            # consent-gated operation (consent node names AddProduct)
            add_url = srv.base + "/api/operations/AddProduct"
            add = {"sku": "S1", "name": "Rice", "price": 500, "stock": 10}
            status, body = http("POST", add_url, add,
                                {"x-whole-actor": "Owner"})
            self.assertEqual((status, body["error"]),
                             (403, "consent_required"))
            status, _ = http("POST", add_url, add,
                             {"x-whole-actor": "Owner",
                              "x-whole-consent": "granted"})
            self.assertEqual(status, 200)

            # money operation is consent-gated too
            status, body = http(
                "POST", srv.base + "/api/operations/TakePayment",
                {"order": "O1", "method": "cash"},
                {"x-whole-actor": "Cashier"})
            self.assertEqual((status, body["error"]),
                             (403, "consent_required"))

            # audit log recorded attempts, keys only, never values
            status, body = http("GET", srv.base + "/api/audit",
                                headers={"x-whole-actor": "Owner"})
            self.assertEqual(status, 200)
            outcomes = [e["outcome"] for e in body["audit"]]
            self.assertIn("accepted_stub", outcomes)
            self.assertIn("denied", outcomes)
            self.assertNotIn("Ada", json.dumps(body["audit"]))

    def test_actor_extends_inheritance(self):
        source = """
product Shop {
  outcome: "cuts"
  targets: [server]
}
actor Barber
actor Owner extends Barber
entity Booking {
  fields: [customer: Text, status: Status]
  lifecycle: [requested, done]
  invariant: "one booking per slot"
  privacy: "owner and barber"
}
operation ConfirmBooking {
  actor: Barber
  input: [booking: Text]
  effect: "move Booking to done"
  failure: "Gone: offer to rebook"
}
"""
        with RunningServer(eject_typescript_server(source)) as srv:
            url = srv.base + "/api/operations/ConfirmBooking"
            status, _ = http("POST", url, {"booking": "B1"},
                             {"x-whole-actor": "Owner"})
            self.assertEqual(status, 200)  # Owner extends Barber


OLD_SHOP = """
product Shop {
  outcome: "sell things"
  targets: [server]
}
actor Owner
entity Product {
  fields: [sku: Text unique, name: Text, price: Text, legacy_code: Text optional, status: Status]
  lifecycle: [active, archived]
  invariant: "sku is unique"
  privacy: "owner"
}
entity Coupon {
  fields: [code: Text unique, percent: Quantity]
  lifecycle: [live, expired]
  invariant: "code is unique"
  privacy: "owner"
}
operation AddProduct {
  actor: Owner
  input: [sku: Text, name: Text]
  effect: "create Product with status active"
  failure: "Duplicate: edit instead"
}
"""

NEW_SHOP = """
product Shop {
  outcome: "sell things"
  targets: [server]
}
actor Owner
entity Product {
  fields: [sku: Text unique, name: Text, price: Money, note: Text optional, tax_rate: Decimal, status: Status]
  lifecycle: [active, paused, archived]
  invariant: "sku is unique"
  privacy: "owner"
}
entity Review {
  fields: [product: Product, rating: Quantity, status: Status]
  lifecycle: [pending, published]
  invariant: "rating is honest"
  privacy: "owner"
}
operation AddProduct {
  actor: Owner
  input: [sku: Text, name: Text]
  effect: "create Product with status active"
  failure: "Duplicate: edit instead"
}
"""


class TestSqlMigration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plan = sql_migration_plan(
            OLD_SHOP, NEW_SHOP, defaults={"Product.tax_rate": 0})
        cls.forward = "\n".join(cls.plan["forward"])
        cls.rollback = "\n".join(cls.plan["rollback"])

    def test_create_and_drop_table(self):
        self.assertIn('CREATE TABLE "review"', self.forward)
        self.assertIn('REFERENCES "product"(id)', self.forward)
        self.assertIn('DROP TABLE "coupon";', self.forward)
        # rollback recreates coupon, drops review
        self.assertIn('CREATE TABLE "coupon"', self.rollback)
        self.assertIn('DROP TABLE "review";', self.rollback)

    def test_add_drop_column_and_type_map(self):
        self.assertIn('ADD COLUMN "note" TEXT;', self.forward)
        self.assertIn('ADD COLUMN "tax_rate" NUMERIC NOT NULL '
                      'DEFAULT 0;', self.forward)
        self.assertIn('DROP COLUMN "legacy_code";', self.forward)
        self.assertIn('ALTER COLUMN "price" TYPE NUMERIC(12, 2) '
                      'USING "price"::NUMERIC(12, 2);', self.forward)
        # inverses
        self.assertIn('DROP COLUMN "note";', self.rollback)
        self.assertIn('ADD COLUMN "legacy_code" TEXT;', self.rollback)
        self.assertIn('ALTER COLUMN "price" TYPE TEXT '
                      'USING "price"::TEXT;', self.rollback)

    def test_lifecycle_check_replaced(self):
        self.assertIn("CHECK (\"status\" IN ('active', 'paused', "
                      "'archived'))", self.forward)
        self.assertIn("CHECK (\"status\" IN ('active', 'archived'))",
                      self.rollback)

    def test_warnings_name_the_risks(self):
        joined = "\n".join(self.plan["warnings"])
        self.assertIn("legacy_code dropped", joined)
        self.assertIn("coupon", joined)
        self.assertIn("unnamed", joined)  # lifecycle CHECK caveat

    def test_required_column_without_default_warns(self):
        plan = sql_migration_plan(OLD_SHOP, NEW_SHOP)  # no defaults
        self.assertTrue(any("tax_rate is required with no default" in w
                            for w in plan["warnings"]))

    def test_rename_hint_becomes_rename_column(self):
        plan = sql_migration_plan(
            OLD_SHOP, NEW_SHOP,
            rename_hints={"Product": {"legacy_code": "note"}},
            defaults={"Product.tax_rate": 0})
        forward = "\n".join(plan["forward"])
        self.assertIn('RENAME COLUMN "legacy_code" TO "note";', forward)
        self.assertNotIn('DROP COLUMN "legacy_code"', forward)
        self.assertIn('RENAME COLUMN "note" TO "legacy_code";',
                      "\n".join(plan["rollback"]))

    def test_files_deterministic_and_no_change(self):
        files = sql_migration(OLD_SHOP, NEW_SHOP,
                              defaults={"Product.tax_rate": 0})
        self.assertEqual(set(files), {"forward.sql", "rollback.sql"})
        self.assertIn("-- WARNING:", files["forward.sql"])
        self.assertEqual(files, sql_migration(
            OLD_SHOP, NEW_SHOP, defaults={"Product.tax_rate": 0}))
        same = sql_migration(OLD_SHOP, OLD_SHOP)
        self.assertIn("-- no schema changes", same["forward.sql"])
        self.assertIn("-- no schema changes", same["rollback.sql"])

    def test_fk_target_created_before_dependent(self):
        files = sql_migration(load_example("barbershop.whole"),
                              load_example("inventory.whole"))
        forward = files["forward.sql"]
        self.assertLess(forward.index('CREATE TABLE "product"'),
                        forward.index('CREATE TABLE "order"'))
        rollback = files["rollback.sql"]
        self.assertLess(rollback.index('DROP TABLE "order"'),
                        rollback.index('DROP TABLE "product"'))

    def test_forward_then_rollback_on_sqlite(self):
        """Apply the sqlite-supported subset for real, both ways."""
        old = OLD_SHOP.replace(
            "fields: [sku: Text unique, name: Text, price: Text, "
            "legacy_code: Text optional, status: Status]",
            "fields: [sku: Text unique, name: Text, "
            "legacy_code: Text optional, status: Status]")
        new = NEW_SHOP.replace(
            "fields: [sku: Text unique, name: Text, price: Money, "
            "note: Text optional, tax_rate: Decimal, status: Status]",
            "fields: [sku: Text unique, name: Text, note: Text optional, "
            "tag: Text optional, status: Status]").replace(
            "lifecycle: [active, paused, archived]",
            "lifecycle: [active, archived]")
        plan = sql_migration_plan(
            old, new, rename_hints={"Product": {"legacy_code": "note"}})
        # Coupon removal is DROP TABLE (sqlite-ok); Review creation,
        # rename and add-column are sqlite-ok. Nothing else remains.
        conn = sqlite3.connect(":memory:")
        conn.executescript(
            'CREATE TABLE "product" ("sku" TEXT UNIQUE NOT NULL, '
            '"name" TEXT NOT NULL, "legacy_code" TEXT, '
            '"status" TEXT NOT NULL);'
            'CREATE TABLE "coupon" ("code" TEXT UNIQUE NOT NULL, '
            '"percent" INTEGER NOT NULL);'
            "INSERT INTO product VALUES ('S1', 'Rice', 'L9', 'active');")
        for stmt in plan["forward"]:
            conn.execute(stmt.rstrip(";"))
        cols = [r[1] for r in conn.execute(
            'PRAGMA table_info("product")')]
        # ADD COLUMN appends; declared field order is not column order
        self.assertEqual(cols, ["sku", "name", "note", "status", "tag"])
        self.assertEqual(conn.execute(
            "SELECT note FROM product").fetchone()[0], "L9")
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertEqual(tables, {"product", "review"})
        for stmt in plan["rollback"]:
            conn.execute(stmt.rstrip(";"))
        cols = [r[1] for r in conn.execute(
            'PRAGMA table_info("product")')]
        self.assertEqual(cols, ["sku", "name", "legacy_code", "status"])
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertEqual(tables, {"product", "coupon"})


class TestDocker(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = docker_files(load_example("inventory.whole"),
                                 source_file="examples/inventory.whole")

    def test_file_set_and_shape_valid(self):
        self.assertEqual(set(self.files),
                         {"Dockerfile", "compose.yaml", ".dockerignore"})
        self.assertEqual(validate_dockerfile(self.files["Dockerfile"]), [])
        self.assertEqual(validate_compose_yaml(self.files["compose.yaml"]),
                         [])

    def test_dockerfile_contents(self):
        df = self.files["Dockerfile"]
        self.assertIn("FROM python:3.12-slim", df)
        self.assertIn("USER whole", df)
        self.assertIn("HEALTHCHECK", df)
        self.assertIn("/health", df)
        self.assertIn("COPY examples/inventory.whole "
                      "./examples/inventory.whole", df)
        self.assertIn("python -m whole serve examples/inventory.whole",
                      df)
        self.assertIn("--db ${WHOLE_DB:-/app/data/whole.db}", df)
        self.assertIn("NOT digest-pinned", df)
        self.assertIn("--require-auth", df)  # honest auth note

    def test_compose_contents(self):
        compose = self.files["compose.yaml"]
        self.assertIn("name: corner-shop", compose)
        self.assertIn("corner-shop-data:/app/data", compose)
        self.assertIn('"${WHOLE_HOST_PORT:-8765}:8765"', compose)
        self.assertIn("read_only: true", compose)
        self.assertIn("no-new-privileges:true", compose)
        self.assertNotIn("\t", compose)

    def test_custom_port_and_product_slug(self):
        files = docker_files(load_example("barbershop.whole"), port=9000)
        self.assertIn("EXPOSE 9000", files["Dockerfile"])
        self.assertIn("name: barbershop", files["compose.yaml"])
        self.assertEqual(validate_compose_yaml(files["compose.yaml"]), [])

    def test_bad_inputs_refused(self):
        graph = load_example("inventory.whole")
        for kwargs in ({"source_file": "../etc/passwd"},
                       {"source_file": "/abs/path.whole"},
                       {"source_file": "has space.whole"},
                       {"port": 70000},
                       {"python_version": "latest"}):
            with self.assertRaises(InteropRc4Error, msg=str(kwargs)):
                docker_files(graph, **kwargs)

    def test_validators_catch_bad_shapes(self):
        self.assertTrue(validate_dockerfile("RUN echo hi\n"))
        self.assertTrue(any("root" in p for p in validate_dockerfile(
            "FROM python:3.12-slim\nUSER root\nEXPOSE 1\n"
            "HEALTHCHECK CMD true\nCMD [\"x\"]\n")))
        self.assertTrue(validate_compose_yaml("foo:\n\tbar: 1\n"))
        self.assertTrue(any("services" in p for p in
                            validate_compose_yaml("name: x\n")))


class TestWriteGenerated(unittest.TestCase):
    def test_writes_and_refuses_escape(self):
        with tempfile.TemporaryDirectory() as tmp:
            written = write_generated({"a.txt": "hi", "sub/b.txt": "yo"},
                                      tmp)
            self.assertEqual(len(written), 2)
            with open(os.path.join(tmp, "sub", "b.txt")) as f:
                self.assertEqual(f.read(), "yo")
            for bad in ("../escape.txt", "/abs.txt"):
                with self.assertRaises(InteropRc4Error):
                    write_generated({bad: "x"}, tmp)


if __name__ == "__main__":
    unittest.main()
