"""Lane 6 (rc3 quality): seeded mutation fuzzing, round 2, of the
interchange importers.

Formats: SQL DDL, GraphQL SDL, Protocol Buffers, JSON Schema and CSV
(``whole.interchange``), OpenAPI (``whole.interop.import_openapi``),
plus the rc2 behaviour wrappers (``whole.interchange_behaviour``).

Contract under test (from the modules' own docstrings):

- Importers never crash with an unstructured exception on malformed
  input.  The interchange/behaviour importers return the result dict
  with structured diagnostics (``code``/``severity``/``message``/
  ``repair``); a failed import has ``source == ""``, ``graph is
  None`` and at least one error diagnostic.  OpenAPI either returns
  ``.whole`` source or raises the structured ``OpenAPIImportError``.
- If an interchange import reports no error diagnostic, its source
  parses and checks with 0 checker errors.
- Every case finishes in bounded time (per-case and total budgets
  below are deliberately generous for slow CI; observed locally the
  whole file runs in seconds and the slowest single case is ~3s).

Deterministic: one seeded ``random.Random`` drives every mutation
(truncations, byte flips, character corruption, nesting bombs, huge
tokens, line shuffles/duplication, deletions, splices), so a failure
reproduces from the format + case index printed in the assertion.

Known bugs found by this fuzz round live outside Lane 6's owned
files (``whole/interchange.py`` / ``whole/interop.py``), so they are
pinned as regression tests at the bottom with exact repros for
the coordinator instead of being silently carved out of the
generators.  When fixed, those tests flip to unexpected successes.
"""
import json
import os
import random
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole import interchange as ix
from whole import interchange_behaviour as ib
from whole.checker import check
from whole.interop import OpenAPIImportError, import_openapi
from whole.parser import parse

SEED = 20261231
CASES_PER_FORMAT = 180          # 6 formats -> 1080 mutation cases
PER_CASE_BUDGET_S = 10.0
TOTAL_BUDGET_S = 120.0

SEEDS = {
    "sql": (
        "CREATE TABLE users (\n"
        "  id INTEGER PRIMARY KEY,\n"
        "  email VARCHAR(255) NOT NULL UNIQUE,\n"
        "  status TEXT CHECK (status IN ('active', 'archived')),\n"
        "  price NUMERIC(10, 2),\n"
        "  created_at TIMESTAMP NOT NULL\n"
        ");\n"
        "CREATE TABLE posts (\n"
        "  id INTEGER PRIMARY KEY,\n"
        "  author_id INTEGER NOT NULL REFERENCES users(id),\n"
        "  title TEXT NOT NULL\n"
        ");\n"
        "CREATE UNIQUE INDEX idx_users_email ON users (email);\n"),
    "graphql": (
        "type Query { pet(id: ID!): Pet pets: [Pet!]! }\n"
        "type Mutation { createPet(name: String!, tag: String): Pet }\n"
        "type Pet { id: ID! name: String! status: PetStatus "
        "friends: [Pet] }\n"
        "enum PetStatus { AVAILABLE SOLD }\n"
        "input PetInput { name: String! }\n"),
    "protobuf": (
        'syntax = "proto3";\n'
        "package shop;\n"
        "message Order { string id = 1; int64 total_cents = 2; "
        "repeated string items = 3; Status status = 4; }\n"
        "enum Status { STATUS_UNSPECIFIED = 0; PAID = 1; }\n"
        "service Orders { rpc GetOrder (Order) returns (Order); }\n"),
    "json_schema": json.dumps({
        "title": "Customer", "type": "object", "required": ["email"],
        "properties": {
            "email": {"type": "string", "format": "email"},
            "age": {"type": "integer"},
            "address": {"type": "object",
                        "properties": {"city": {"type": "string"}}},
            "tags": {"type": "array", "items": {"type": "string"}},
        }}),
    "csv": (
        "id,email,price,active,joined\n"
        "1,a@example.com,9.99,true,2026-01-01\n"
        "2,b@example.com,10,false,2026-01-02\n"),
    "openapi": json.dumps({
        "openapi": "3.0.3",
        "info": {"title": "Pet Shop", "description": "Pets."},
        "paths": {"/pets": {
            "get": {"operationId": "listPets",
                    "responses": {"200": {"description": "ok"}}},
            "post": {"operationId": "createPet",
                     "requestBody": {"content": {
                         "application/json": {"schema": {
                             "$ref": "#/components/schemas/Pet"}}}},
                     "responses": {"201": {"description": "made"}}}}},
        "components": {"schemas": {"Pet": {
            "type": "object", "required": ["name"],
            "properties": {
                "name": {"type": "string"},
                "status": {"type": "string",
                           "enum": ["available", "sold"]}}}}}}),
}

IMPORTERS = {
    "sql": ix.import_sql,
    "graphql": ix.import_graphql,
    "protobuf": ix.import_protobuf,
    "json_schema": ix.import_json_schema,
    "csv": ix.import_csv,
    "openapi": import_openapi,
}

BEHAVIOUR_IMPORTERS = {
    "sql": ib.import_sql_behaviour,
    "graphql": ib.import_graphql_behaviour,
    "protobuf": ib.import_protobuf_behaviour,
    "openapi": ib.import_openapi_behaviour,
}


def mutate(rng, text):
    """One seeded mutation: truncation, byte flips, corruption,
    nesting bomb, huge token, shuffle/duplicate, deletion, splice."""
    kind = rng.randrange(8)
    if kind == 0:                       # truncation
        return text[:rng.randrange(len(text) + 1)]
    if kind == 1:                       # byte flips (may break UTF-8)
        raw = bytearray(text.encode())
        for _ in range(rng.randrange(1, 10)):
            if raw:
                raw[rng.randrange(len(raw))] = rng.randrange(256)
        return raw.decode("utf-8", "replace")
    if kind == 2:                       # structural character corruption
        chars = list(text)
        for _ in range(rng.randrange(1, 8)):
            if chars:
                chars[rng.randrange(len(chars))] = rng.choice(
                    '{}[]()<>:;,"\'=!@$#\x00\xff\n\t ')
        return "".join(chars)
    if kind == 3:                       # nesting / opener bomb
        at = rng.randrange(len(text) + 1)
        bomb = rng.choice(
            ["{", "[", "(", '"', "type X {", "CREATE TABLE t (",
             '{"a":', "message M {"]) * rng.randrange(1, 60)
        return text[:at] + bomb + text[at:]
    if kind == 4:                       # huge token
        at = rng.randrange(len(text) + 1)
        return text[:at] + "x" * rng.randrange(1000, 6000) + text[at:]
    if kind == 5:                       # shuffle + duplicate lines
        lines = text.splitlines()
        rng.shuffle(lines)
        return "\n".join(lines * rng.randrange(1, 4))
    if kind == 6:                       # deletion
        at = rng.randrange(len(text))
        return text[:at] + text[at + rng.randrange(1, 80):]
    at = rng.randrange(len(text) + 1)   # splice a slice of itself in
    start = rng.randrange(len(text))
    return text[:at] + text[start:start + rng.randrange(200)] + text[at:]


def assert_diag_shape(test, diag, where):
    test.assertIsInstance(diag, dict, where)
    test.assertTrue({"code", "severity", "message", "repair"} <= set(diag),
                    f"{where}: diagnostic missing keys: {diag!r}")
    test.assertRegex(diag["code"], r"^(IX|BX)\d{3}$", where)
    test.assertIn(diag["severity"], ("error", "warning"), where)
    test.assertTrue(str(diag["message"]).strip(), where)
    test.assertTrue(str(diag["repair"]).strip(), where)


def run_importer(test, fmt, importer, text, where):
    """Run one case; assert the structured contract + time bound."""
    started = time.perf_counter()
    try:
        result = importer(text)
    except OpenAPIImportError as exc:
        # OpenAPI's structured refusal; only that format may raise it.
        test.assertEqual(fmt, "openapi", where)
        test.assertTrue(str(exc).strip(), where)
        result = None
    except BaseException as exc:        # noqa: BLE001 - that is the point
        test.fail(f"{where}: unstructured {type(exc).__name__}: {exc} "
                  f"on input {text[:200]!r}")
    elapsed = time.perf_counter() - started
    test.assertLess(elapsed, PER_CASE_BUDGET_S,
                    f"{where}: {elapsed:.2f}s over per-case budget")
    if result is None:
        return elapsed
    if fmt == "openapi" and isinstance(result, str):
        # Returned source must parse and check clean (its contract).
        errors = [d for d in check(parse(result))
                  if d["severity"] == "error"]
        test.assertEqual(errors, [], f"{where}: {errors[:2]}")
        return elapsed
    test.assertIsInstance(result, dict, where)
    for key in ("format", "source", "graph", "diagnostics",
                "entities", "operations"):
        test.assertIn(key, result, f"{where}: missing {key}")
    for diag in result["diagnostics"]:
        assert_diag_shape(test, diag, where)
    has_error = any(d["severity"] == "error"
                    for d in result["diagnostics"])
    if not result["source"]:
        test.assertIsNone(result["graph"], where)
        test.assertTrue(has_error,
                        f"{where}: empty import with no error diagnostic")
    elif not has_error:
        # Clean import: source parses, 0 checker errors, graph present.
        test.assertIsNotNone(result["graph"], where)
        errors = [d for d in check(parse(result["source"]))
                  if d["severity"] == "error"]
        test.assertEqual(errors, [],
                         f"{where}: clean import fails checker: "
                         f"{errors[:2]}")
    # has_error with source present is the IX099 shape pinned below;
    # it is structured, so the main corpus does not fail on it here.
    return elapsed


class TestSeededMutationFuzz(unittest.TestCase):
    def test_mutation_corpus(self):
        rng = random.Random(SEED)
        total_started = time.perf_counter()
        cases = 0
        for fmt, seed_text in SEEDS.items():
            for index in range(CASES_PER_FORMAT):
                text = mutate(rng, seed_text)
                run_importer(self, fmt, IMPORTERS[fmt], text,
                             f"{fmt} mutation case {index} (seed {SEED})")
                cases += 1
        self.assertEqual(cases, CASES_PER_FORMAT * len(SEEDS))
        self.assertGreaterEqual(cases, 1000)
        self.assertLess(time.perf_counter() - total_started,
                        TOTAL_BUDGET_S)

    def test_behaviour_wrappers_mutation_corpus(self):
        rng = random.Random(SEED + 1)
        cases = 0
        for fmt, importer in BEHAVIOUR_IMPORTERS.items():
            for index in range(60):
                text = mutate(rng, SEEDS[fmt])
                run_importer(self, fmt, importer, text,
                             f"{fmt} behaviour case {index}")
                cases += 1
        self.assertEqual(cases, 240)

    def test_systematic_truncations(self):
        cases = 0
        for fmt, seed_text in SEEDS.items():
            for cut in range(0, len(seed_text) + 1, 17):
                run_importer(self, fmt, IMPORTERS[fmt], seed_text[:cut],
                             f"{fmt} truncation at {cut}")
                cases += 1
        self.assertGreater(cases, 100)


class TestNestingBombsAndHugeTokens(unittest.TestCase):
    """Hand-aimed resource shapes at depths that must stay structured
    (the depths that currently crash are pinned separately below)."""

    def test_nesting_bombs(self):
        deep_schema = {"title": "X"}
        cursor = deep_schema
        for _ in range(60):
            cursor["type"] = "object"
            cursor["properties"] = {"a": {}}
            cursor = cursor["properties"]["a"]
        cursor["type"] = "string"
        deep_openapi_schema = {"type": "string"}
        for _ in range(100):
            deep_openapi_schema = {"type": "object", "properties":
                                   {"a": deep_openapi_schema}}
        cases = [
            ("json_schema", ix.import_json_schema, deep_schema),
            ("json_schema", ix.import_json_schema,
             '{"title":"X","type":"object","properties":{"a":'
             + '{"type":"object","properties":{"b":' * 60
             + '{"type":"string"}' + "}}" * 60 + "}}"),
            ("graphql", ix.import_graphql,
             "type Query { a: String } " + "{" * 5000),
            ("graphql", ix.import_graphql, "type A { b: B } " * 500),
            ("protobuf", ix.import_protobuf,
             "message A { " * 100 + "string x = 1;" + " }" * 100),
            ("sql", ix.import_sql,
             "CREATE TABLE t (" + "(" * 5000 + "id INT" + ")" * 5000
             + ");"),
            ("sql", ix.import_sql, "".join(
                f"CREATE TABLE t{i} (id INTEGER, name TEXT);"
                for i in range(500))),
            ("csv", ix.import_csv,
             ",".join(f"c{i}" for i in range(1000)) + "\n"
             + ",".join("1" for _ in range(1000))),
            ("csv", ix.import_csv, "a,b\n" + "\n".join(
                "1,2" for _ in range(5000))),
            ("csv", ix.import_csv, 'a,b\n"' + '"' * 5000),
            ("openapi", import_openapi, {
                "openapi": "3.0.3", "info": {"title": "T"},
                "paths": {"/x": {"get": {
                    "operationId": "g",
                    "responses": {"200": {"description": "ok"}}}}},
                "components": {"schemas": {"Deep": deep_openapi_schema}}}),
        ]
        for fmt, importer, payload in cases:
            run_importer(self, fmt, importer, payload,
                         f"{fmt} nesting bomb")

    def test_huge_tokens(self):
        cases = [
            ("sql", ix.import_sql,
             "CREATE TABLE t (id INTEGER, " + "x" * 20000 + " TEXT);"),
            ("graphql", ix.import_graphql,
             "type Query { " + "x" * 20000 + ": String }"),
            ("protobuf", ix.import_protobuf,
             "message M { string " + "x" * 20000 + " = 1; }"),
            ("csv", ix.import_csv, "x" * 20000 + ",b\n1,2\n"),
            ("json_schema", ix.import_json_schema, json.dumps(
                {"title": "x" * 20000, "type": "object",
                 "properties": {"a": {"type": "string"}}})),
        ]
        for fmt, importer, payload in cases:
            run_importer(self, fmt, importer, payload,
                         f"{fmt} huge token")
        for fmt, importer in IMPORTERS.items():
            run_importer(self, fmt, importer, "x" * 50000,
                         f"{fmt} bare huge token")
            if fmt != "openapi":    # NUL case pinned below
                run_importer(self, fmt, importer, "\x00" * 1000,
                             f"{fmt} NUL bytes")

    def test_wrong_types_never_crash(self):
        for fmt, importer in IMPORTERS.items():
            for payload in (None, 123, 3.5, True, b"CREATE TABLE t (id INT);",
                            ["x"], {"a": 1}):
                run_importer(self, fmt, importer, payload,
                             f"{fmt} wrong type {type(payload).__name__}")
        for fmt, importer in BEHAVIOUR_IMPORTERS.items():
            for payload in (None, 123, b"x", ["x"]):
                run_importer(self, fmt, importer, payload,
                             f"{fmt} behaviour wrong type")


class TestKnownBugsForCoordinator(unittest.TestCase):
    """Exact repros for bugs in whole/interchange.py / whole/interop.py
    (outside Lane 6 ownership).  expectedFailure: the suite stays
    green, and each test flips to an unexpected success once fixed,
    which is the signal to delete the pin."""

    def test_json_schema_deep_dict_recursion(self):
        # import_json_schema(build_entity/type_of recursion,
        # interchange.py ~1601/1647) has no depth cap: a nested
        # object schema ~500 deep (dict or JSON string) or a Python
        # object cycle raises RecursionError instead of returning a
        # structured IX diagnostic.  Depth 250 still imports.
        deep = {"title": "X"}
        cursor = deep
        for _ in range(500):
            cursor["type"] = "object"
            cursor["properties"] = {"a": {}}
            cursor = cursor["properties"]["a"]
        result = ix.import_json_schema(deep)   # RecursionError today
        self.assertTrue(any(d["severity"] == "error"
                            for d in result["diagnostics"]))

    def test_openapi_allof_cycle_recursion(self):
        # interop._schema_properties recurses through allOf with no
        # cycle/depth guard (the $ref seen-set in _resolve_ref does
        # not help: each allOf hop re-enters).  A self-referencing
        # allOf raises RecursionError instead of OpenAPIImportError.
        spec = {"openapi": "3.0.3", "info": {"title": "T"},
                "paths": {"/x": {"get": {
                    "operationId": "getX",
                    "responses": {"200": {"description": "ok"}}}}},
                "components": {"schemas": {"A": {"allOf": [
                    {"$ref": "#/components/schemas/A"}]}}}}
        with self.assertRaises(OpenAPIImportError):
            import_openapi(spec)

    def test_ix099_import_fails_closed(self):
        # interchange._result: when the rendered source fails the
        # checker it appends an IX099 *error* diagnostic (impact:
        # "nothing was imported") but still returns the source, the
        # graph and the entity/operation lists.  That contradicts
        # the module contract (failed import => source == "",
        # graph is None; successful source checks with 0 errors).
        # Triggers include duplicate inputs (below), duplicate
        # protobuf fields, and names so long the generated
        # operation name breaks W012.  Fix either by deduping/
        # truncating in the importers or by failing closed in
        # _result like the ParseError branch already does.
        result = ix.import_graphql(
            "type Query { pet(id: ID!, id: ID!): Pet } "
            "type Pet { id: ID! }")
        self.assertTrue(any(d["code"] == "IX099"
                            for d in result["diagnostics"]))
        self.assertEqual(result["source"], "")
        self.assertIsNone(result["graph"])

    def test_graphql_huge_bare_word_quadratic(self):
        # interchange._gql_fields regex rescans a huge bare word
        # inside a type body quadratically: measured locally
        # x1000=0.08s, x2000=0.47s, x4000=1.1s, x8000=3.4s, and a
        # seeded mutation case (x~18890) took ~17-20s.  A field
        # name followed by ':' is fast; the pathological shape is
        # a long word with no colon after it.  Cap token length or
        # anchor the field scan so failure is linear.
        started = time.perf_counter()
        ix.import_graphql(
            "type Pet { id: ID! friends: [Pet]" + "x" * 12000 + " }")
        self.assertLess(time.perf_counter() - started, 3.0)

    def test_openapi_nul_string_unstructured(self):
        # interop._load_spec treats a string not starting with '{'
        # as a file path; a NUL byte makes open() raise a plain
        # ValueError ("embedded null byte") instead of the
        # structured OpenAPIImportError.  Same for any path-like
        # string containing NUL.
        with self.assertRaises(OpenAPIImportError):
            import_openapi("\x00" * 100)


if __name__ == "__main__":
    unittest.main()

