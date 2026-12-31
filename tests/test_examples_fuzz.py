"""Fuzz/property tests over the example products (Whole v0.5 lane 4).

Deterministic, seeded mutations of the example sources and graphs:
delete lines/fields, corrupt values, duplicate nodes, rename references.
The contract under test: the parser either parses or raises the
structured ParseError (whose diagnostic() carries code/severity/
message/repair), and the checker never raises an unhandled exception
on a parser-shaped graph -- every diagnostic it returns is structured.

One known checker bug is carved out of the mutation generators and
pinned separately as an expected failure below: an operation whose
``actor`` value is a list (repeated ``actor:`` lines, or
``actor: [Customer]``) crashes check() with
``TypeError: unhashable type: 'list'`` at checker.py's actor lookup.
The generators avoid manufacturing that one shape so the rest of the
surface stays covered; when the checker is fixed, the expected-failure
tests flip to unexpected successes and the carve-out can be removed.
"""
import copy
import os
import random
import re
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole.parser import parse, ParseError
from whole.checker import check, errors
from whole.simulator import simulate
from whole.generator import web_app
from whole.native import generate_native
from whole.visual import verify_visual

ROOT = os.path.join(os.path.dirname(__file__), "..")
EXAMPLES = ["barbershop", "inventory", "clinic", "school-fees", "logistics"]
NEW_EXAMPLES = ["school-fees", "logistics"]
SEED = 20261231
SOURCE_CASES = 520
GRAPH_CASES = 320

SOURCES = {}
for _name in EXAMPLES:
    with open(os.path.join(ROOT, "examples", _name + ".whole"),
              encoding="utf-8") as _f:
        SOURCES[_name] = _f.read()


def assert_diag_shape(test, diag):
    test.assertIsInstance(diag, dict)
    test.assertTrue(
        {"code", "severity", "message", "repair"} <= set(diag),
        f"diagnostic missing structured keys: {diag!r}")
    test.assertRegex(diag["code"], r"^W\d{3}$")
    test.assertIn(diag["severity"], ("error", "warning"))
    test.assertIsInstance(diag["message"], str)
    test.assertTrue(diag["message"].strip())
    test.assertIsInstance(diag["repair"], str)
    test.assertTrue(diag["repair"].strip())


def check_source(test, source):
    """Parse+check one mutated source; only ParseError may escape."""
    try:
        graph = parse(source)
    except ParseError as exc:
        assert_diag_shape(test, exc.diagnostic())
        return None
    diags = check(graph)  # must not raise
    test.assertIsInstance(diags, list)
    for diag in diags:
        assert_diag_shape(test, diag)
    return diags


def _has_list_actor(source):
    """True if some operation block declares actor twice or as a list.

    That shape is the known checker crash pinned below; the fuzz
    generators skip it so one bug does not mask the rest of the surface.
    """
    in_operation = False
    actor_lines = 0
    for raw in source.splitlines():
        line = raw.strip()
        if re.match(r"^operation\s+\w+\s*\{$", line):
            in_operation, actor_lines = True, 0
        elif in_operation and line == "}":
            in_operation = False
        elif in_operation and line.startswith("actor:"):
            actor_lines += 1
            if actor_lines > 1 or line.startswith("actor: ["):
                return True
    return False


_CORRUPT_TOKENS = ["Parent", "Customer", "Courier", "Invoice", "Delivery",
                   "Booking", "Pay", "web", "Money", "Text", "}", ":",
                   "[", "]", '"', "actor", "entity", "journey", "unique"]
_GARBAGE_LINES = ["garbage", "entity", "entity X {", "  fields: [", "}",
                  "actor", "  design: [X]", "  outcome:", "x" * 300,
                  "operation Op {", "  steps: [Nope, AlsoNope]",
                  "unknown U {", "  limits: \"\""]
_RENAMES = ["Parent", "Bursar", "Customer", "Courier", "Dispatcher",
            "Invoice", "Delivery", "Parcel", "Payment", "Mandate",
            "PayInstalment", "BookParcel", "AssignDelivery",
            "LedgerDesign", "RouteDesign", "BookHaircut"]


def source_mutations(count, seed=SEED):
    """Yield (label, mutated_source) deterministically."""
    rng = random.Random(seed)
    produced, attempts = 0, 0
    while produced < count:
        attempts += 1
        assert attempts < count * 20, "mutation generator starved"
        name = rng.choice(EXAMPLES)
        lines = SOURCES[name].splitlines()
        kind = rng.randrange(8)
        if kind == 0:  # delete one line
            lines.pop(rng.randrange(len(lines)))
        elif kind == 1:  # duplicate one line
            lines.insert(rng.randrange(len(lines) + 1), rng.choice(lines))
        elif kind == 2:  # corrupt one token on one line
            j = rng.randrange(len(lines))
            lines[j] = lines[j].replace(rng.choice(_CORRUPT_TOKENS), "ZZZ", 1)
        elif kind == 3:  # replace one line with garbage
            lines[rng.randrange(len(lines))] = rng.choice(_GARBAGE_LINES)
        elif kind == 4:  # truncate the source
            src = "\n".join(lines)
            lines = src[:rng.randrange(len(src) + 1)].splitlines()
        elif kind == 5:  # delete a contiguous chunk
            j = rng.randrange(len(lines))
            del lines[j:j + rng.randrange(1, 7)]
        elif kind == 6:  # rename one reference in one place
            j = rng.randrange(len(lines))
            lines[j] = lines[j].replace(rng.choice(_RENAMES),
                                        "RenamedThing", 1)
        else:  # duplicate a contiguous chunk (duplicate nodes/fields)
            j = rng.randrange(len(lines))
            lines[j:j] = lines[j:j + rng.randrange(1, 9)]
        source = "\n".join(lines)
        if _has_list_actor(source):
            continue  # known-bug shape, pinned separately below
        produced += 1
        yield f"{name}/kind{kind}#{produced}", source


_FIELD_VALUES = ["", "ZZZ", "Pay", "RenamedThing", "not a hex", "#123456",
                 "create Nope with status x", "move Nope to y",
                 "decrement Nope.field by amount", "unique", "overlap",
                 "never goes below zero", [], ["x"], ["Pay", "ZZZ"],
                 ["RenamedThing"], ["a", "b", "c"]]


def graph_mutations(count, seed=SEED + 1):
    """Yield (label, mutated_graph) deterministically.

    Mutations stay inside parser-shaped values (strings, lists of
    strings, string-keyed type/modifier dicts): delete/duplicate/
    shuffle nodes, delete fields, corrupt field values, rename nodes
    and references, corrupt declared types and modifiers.
    """
    rng = random.Random(seed)
    base = {name: parse(SOURCES[name]) for name in EXAMPLES}
    for i in range(count):
        name = rng.choice(EXAMPLES)
        graph = copy.deepcopy(base[name])
        nodes = graph["nodes"]
        kind = rng.randrange(8)
        if kind == 0 and nodes:  # delete a node
            nodes.pop(rng.randrange(len(nodes)))
        elif kind == 1 and nodes:  # duplicate a node
            nodes.append(copy.deepcopy(rng.choice(nodes)))
        elif kind == 2 and nodes:  # delete a field
            node = rng.choice(nodes)
            if node["fields"]:
                node["fields"].pop(rng.choice(list(node["fields"])), None)
        elif kind == 3 and nodes:  # corrupt a field value
            node = rng.choice(nodes)
            if node["fields"]:
                field = rng.choice(list(node["fields"]))
                value = copy.deepcopy(rng.choice(_FIELD_VALUES))
                if node["kind"] == "operation" and field == "actor" \
                        and isinstance(value, list):
                    value = "ZZZ"  # known-bug shape, pinned below
                node["fields"][field] = value
        elif kind == 4 and nodes:  # rename a node (breaks references)
            node = rng.choice(nodes)
            node["name"] = rng.choice(["ZZZ", "RenamedThing", "Pay", ""])
            node["id"] = f"{node['kind']}:{node['name']}"
        elif kind == 5 and nodes:  # corrupt extends / typed metadata
            node = rng.choice(nodes)
            node["extends"] = rng.choice(["ZZZ", None, "Parent", "Courier"])
            for key in ("field_types", "input_types"):
                if isinstance(node.get(key), dict) and node[key]:
                    node[key][rng.choice(list(node[key]))] = rng.choice(
                        ["ZZZ", "Money", "Text", "List<ZZZ>", ""])
            for key in ("field_modifiers", "input_modifiers"):
                if isinstance(node.get(key), dict) and node[key]:
                    node[key][rng.choice(list(node[key]))] = rng.choice(
                        [["unique"], ["bogus"], [], ["required", "nope"]])
        elif kind == 6:  # shuffle node order
            rng.shuffle(nodes)
        elif nodes:  # add a bogus field
            node = rng.choice(nodes)
            node["fields"]["bogus_field"] = copy.deepcopy(
                rng.choice(_FIELD_VALUES))
        yield f"{name}/kind{kind}#{i + 1}", graph


class TestNewProofExamples(unittest.TestCase):
    """The two v0.5 proof products hold the full compiler contract."""

    def test_check_zero_errors_one_open_unknown_warning(self):
        for name in NEW_EXAMPLES:
            with self.subTest(example=name):
                diags = check(parse(SOURCES[name]))
                self.assertEqual(errors(diags), [])
                self.assertEqual(
                    [(d["code"], d["severity"]) for d in diags],
                    [("W007", "warning")],
                    "only the declared open unknown may warn")

    def test_simulate_all_pass(self):
        for name in NEW_EXAMPLES:
            with self.subTest(example=name):
                results = simulate(parse(SOURCES[name]))
                self.assertTrue(results)
                self.assertEqual([r for r in results if not r["passed"]], [])

    def test_visual_passes_with_zero_slop(self):
        for name in NEW_EXAMPLES:
            with self.subTest(example=name):
                graph = parse(SOURCES[name])
                result = verify_visual(graph, web_app(graph),
                                       use_headless=False)
                self.assertTrue(result["passed"], result["diagnostics"])
                self.assertEqual(result["slop_score"], 0)
                self.assertEqual(result["error_count"], 0)
                self.assertEqual(result["warning_count"], 0)

    def test_native_package_builds(self):
        for name in NEW_EXAMPLES:
            with self.subTest(example=name), \
                    tempfile.TemporaryDirectory() as tmp:
                result = generate_native(parse(SOURCES[name]),
                                         os.path.join(tmp, "native"))
                self.assertEqual(len(result["files"]), 14)
                for rel in result["files"]:
                    self.assertTrue(
                        os.path.isfile(os.path.join(tmp, "native", rel)),
                        rel)


class TestTargetedMutations(unittest.TestCase):
    """Named authoring mistakes produce the named structured refusal."""

    def codes(self, source):
        diags = check_source(self, source)
        self.assertIsNotNone(diags, "mutation should still parse")
        return {d["code"] for d in errors(diags)}

    def test_delete_journey_offline_branch_is_w004(self):
        src = SOURCES["school-fees"].replace(
            '  offline: "show the last synced invoice and balance '
            'honestly, queue payment intent, never charge offline"\n', "")
        self.assertIn("W004", self.codes(src))

    def test_delete_money_policy_is_w006(self):
        src = re.sub(r"policy Money \{[^}]*\}\n", "",
                     SOURCES["school-fees"], count=1)
        self.assertIn("W006", self.codes(src))

    def test_rename_operation_actor_reference_is_w003(self):
        src = SOURCES["logistics"].replace(
            "operation MarkPickedUp {\n  actor: Courier",
            "operation MarkPickedUp {\n  actor: Rider")
        self.assertIn("W003", self.codes(src))

    def test_duplicate_entity_block_is_w008(self):
        block = re.search(r"entity Parcel \{[^}]*\}\n",
                          SOURCES["logistics"]).group(0)
        self.assertIn("W008", self.codes(SOURCES["logistics"] + "\n" + block))

    def test_corrupt_accent_token_is_w013_warning(self):
        src = SOURCES["logistics"].replace('accent: "#C2410C"',
                                           'accent: "burnt orange"')
        diags = check_source(self, src)
        self.assertTrue(any(d["code"] == "W013"
                            and d["severity"] == "warning" for d in diags))

    def test_delete_entity_invariant_is_w002(self):
        src = SOURCES["school-fees"].replace(
            '  invariant: "balance never goes below zero"\n', "")
        # other invariants remain, so instead strip them all from Invoice
        src = re.sub(r'  invariant: "(reference is unique for every '
                     r'invoice|paid_total[^"]*)"\n', "", src)
        self.assertIn("W002", self.codes(src))


class TestSourceFuzz(unittest.TestCase):
    def test_seeded_source_mutations_never_crash(self):
        cases = 0
        for label, source in source_mutations(SOURCE_CASES):
            with self.subTest(case=label):
                check_source(self, source)
            cases += 1
        self.assertEqual(cases, SOURCE_CASES)
        self.assertGreaterEqual(cases, 500)

    def test_source_mutations_are_deterministic(self):
        first = [s for _, s in source_mutations(25)]
        second = [s for _, s in source_mutations(25)]
        self.assertEqual(first, second)


class TestGraphFuzz(unittest.TestCase):
    def test_seeded_graph_mutations_never_crash(self):
        cases = 0
        for label, graph in graph_mutations(GRAPH_CASES):
            with self.subTest(case=label):
                diags = check(graph)  # must not raise
                self.assertIsInstance(diags, list)
                for diag in diags:
                    assert_diag_shape(self, diag)
            cases += 1
        self.assertEqual(cases, GRAPH_CASES)
        self.assertGreaterEqual(cases, 300)

    def test_graph_mutations_are_deterministic(self):
        first = [g for _, g in graph_mutations(25)]
        second = [g for _, g in graph_mutations(25)]
        self.assertEqual(first, second)


class TestKnownCheckerCrashes(unittest.TestCase):
    """Bugs found by this lane's fuzzing, pinned until the checker fix.

    Each test asserts the desired contract (structured diagnostics, no
    unhandled exception); all currently fail inside check(), hence
    expectedFailure. Remove the marker when the fix lands.
    """

    def test_operation_actor_as_list(self):
        # Parser-producible: repeated actor: lines collect into a list,
        # and actor: [Customer] is a list literal. check() then does
        # `actor not in actor_names` on the list -> TypeError.
        for actor_lines in ("  actor: Customer\n  actor: Barber\n",
                            "  actor: [Customer]\n"):
            source = (
                'product P {\n  outcome: "x"\n  targets: [web]\n}\n'
                "actor Customer\nactor Barber\n"
                "operation Op {\n" + actor_lines +
                "  input: [slot]\n"
                '  effect: "create Booking"\n'
                '  failure: "Nope: retry"\n}\n')
            diags = check(parse(source))
            for diag in diags:
                assert_diag_shape(self, diag)

    def test_graph_node_name_not_a_string(self):
        # Type-corrupt graph JSON (not parser-producible): check()
        # concatenates op["name"] with a string -> TypeError.
        graph = parse(SOURCES["school-fees"])
        for node in graph["nodes"]:
            if node["kind"] == "operation":
                node["name"] = 123
                break
        diags = check(graph)
        for diag in diags:
            assert_diag_shape(self, diag)

    def test_graph_field_types_not_a_dict(self):
        # Type-corrupt graph JSON: typed._specs_from calls .items() on
        # field_types -> AttributeError when it is a list.
        graph = parse(SOURCES["school-fees"])
        for node in graph["nodes"]:
            if node["kind"] == "entity":
                node["field_types"] = ["amount"]
                break
        diags = check(graph)
        for diag in diags:
            assert_diag_shape(self, diag)


if __name__ == "__main__":
    unittest.main()
