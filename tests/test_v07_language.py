"""Whole v0.7 lane 1: computed fields, views, composite invariants,
guard composition fix, algorithm capability + Swiss registry module."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole.parser import parse
from whole.checker import check, errors
from whole.simulator import simulate
from whole.registry import verify_module, expand_use, list_modules
from whole import query
from whole.query import (
    ComputedError, check_language, computed_specs, evaluate_all,
    evaluate_computed, evaluate_record, evaluate_view,
    evaluate_view_result, elo_expected, elo_update, enforce_composite,
    extract_constructs, language_manifests, parse_algorithm,
    parse_composite_invariant, parse_computed_field_spec, parse_view,
    run_algorithm, simulate_language, swiss_pairings,
    verify_swiss_contract, view_specs,
)

ROOT = os.path.join(os.path.dirname(__file__), "..")

CLUB = """
product Club {
  outcome: "Members play rated matches and see standings they can trust."
  targets: [web, agent_mcp]
}

actor Player
actor Arbiter
actor Spectator

entity Member {
  fields: [member_code: Text unique, full_name: Text, rating: Integer, games_played: Quantity, points: Decimal, status: Status]
  lifecycle: [active, lapsed]
  invariant: "member_code is unique for every member"
  privacy: "name and rating public, contact details private"
  computed: "rating = elo(matches, base=1200, k=32, status=confirmed)"
  computed: "games_played = count(matches where status = confirmed)"
  computed: "points = sum(matches.score, status=confirmed)"
}

entity Match {
  fields: [match_reference: Text unique, white: Member, black: Member, score: Decimal, opponent_rating: Integer, result_code: Text optional, round_number: Quantity, status: Status]
  lifecycle: [paired, confirmed, disputed]
  invariant: "match_reference is unique for every match"
  privacy: "pairings and confirmed results public"
}

entity Entry {
  fields: [entry_reference: Text unique, member: Member, tournament: Text, fee_due: Money, fee_paid: Money, balance: Money, credits: Money, debits: Money, slot: TimeRange, coach: Text, status: Status]
  lifecycle: [entered, checked_in, withdrawn, cancelled]
  invariant: "entry_reference is unique for every entry"
  invariant: "composite: distinct [member, tournament] where status in [entered, checked_in]; disjoint slot for coach; bounded fee_paid <= fee_due; balanced balance = credits - debits"
  privacy: "visible to the member and the Arbiter"
}

operation RegisterMember {
  actor: Player
  input: [member_code: Text, full_name: Text]
  effect: "create Member with status active"
  failure: "DuplicateMember: open the existing member"
  offline: "queue and confirm on reconnect"
}

journey Follow {
  steps: [RegisterMember, view_standings]
  empty: "no members yet: register first"
  error: "standings unavailable: show last published list"
  offline: "show cached standings with timestamp"
}

design ClubDesign {
  palette: "bone ground, walnut ink, one green accent"
  type: "serif headings, plain sans labels"
  voice: "calm and exact"
  motion: "still and deliberate"
  background: "#F7F1DF"
  ink: "#241A10"
  accent: "#14532D"
  font: "Georgia, serif"
}

surface ClubApp {
  journeys: [Follow]
  design: ClubDesign
  actors: [Player, Spectator]
}
"""

VIEW_AND_ALGORITHM = """
view Standings {
  entity: Match
  filter: "status = confirmed"
  group_by: [white]
  aggregate: [count as games, sum(score) as points, average(score) as avg_score]
  sort: [points desc, white asc]
  actor: Spectator
  empty: "no confirmed results yet: pairings publish first"
}

algorithm SwissPairing {
  input: [players, previous_opponents, byes]
  output: [pairings, bye]
  contract: [deterministic, no_rematch, score_groups, bye_rotation, every_player_paired_or_bye, colour_balance]
  complexity: "O(n^2)"
  implementation: swiss
}
"""


def graph():
    return parse(CLUB)


class TestComputedFields(unittest.TestCase):
    def test_canonical_syntax_and_inline_spelling(self):
        member = next(e for e in graph()["nodes"] if e["name"] == "Member")
        self.assertEqual([s["field"] for s in computed_specs(member)],
                         ["rating", "games_played", "points"])
        inline = parse_computed_field_spec(
            "rating: Integer computed from matches")
        self.assertEqual(inline["field"], "rating")
        self.assertEqual(inline["type"], "Integer")
        self.assertIsNone(parse_computed_field_spec("rating: Integer"))

    def test_check_clean_and_evaluation_aggregates_and_elo(self):
        g = graph()
        self.assertEqual(errors(check(g)), [])
        self.assertEqual(check_language(g), [])
        member = next(e for e in g["nodes"] if e["name"] == "Member")
        record = {"member_code": "M1", "full_name": "Ada"}
        matches = [
            {"white": "M1", "black": "M2", "score": 1,
             "opponent_rating": 1200, "result_code": "white_win",
             "round_number": 1, "status": "confirmed"},
            {"white": "M3", "black": "M1", "score": 0.5,
             "opponent_rating": 1400, "result_code": "draw",
             "round_number": 2, "status": "confirmed"},
            {"white": "M1", "black": "M4", "score": 1,
             "opponent_rating": 1200, "result_code": "white_win",
             "round_number": 3, "status": "paired"},
            {"white": "M8", "black": "M9", "score": 1,
             "opponent_rating": 1200, "result_code": "white_win",
             "round_number": 1, "status": "confirmed"},
        ]
        values = evaluate_computed(member, record, {"Match": matches}, g)
        self.assertEqual(values["games_played"], 2)
        self.assertEqual(values["points"], 1.5)
        # sequential Elo: 1200 -> +16 (beat 1200) -> draw vs 1400
        expected = int(round(elo_update(
            elo_update(1200, 1200, 1, 32), 1400, 0.5, 32)))
        self.assertEqual(values["rating"], expected)
        merged = evaluate_record(member, record, {"Match": matches}, g)
        self.assertEqual(merged["rating"], expected)
        self.assertEqual(merged["full_name"], "Ada")

    def test_elo_primitives(self):
        self.assertAlmostEqual(elo_expected(1200, 1200), 0.5)
        self.assertAlmostEqual(elo_update(1200, 1200, 1, 32), 1216.0)
        self.assertAlmostEqual(elo_update(1200, 1200, 0, 32), 1184.0)

    def test_average_min_max_and_dependency_order(self):
        src = CLUB.replace(
            'computed: "points = sum(matches.score, status=confirmed)"',
            'computed: "points = sum(matches.score, status=confirmed)"\n'
            '  computed: "rating = games_played + points"')
        # rating now derives from other computed fields (order-free)
        g = parse(src)
        member = next(e for e in g["nodes"] if e["name"] == "Member")
        values = evaluate_computed(
            member, {"member_code": "M1"},
            {"Match": [{"white": "M1", "black": "M2", "score": 1,
                        "status": "confirmed"}]}, g)
        self.assertEqual(values["rating"], 2)

    def test_average_min_max_aggregates(self):
        src = CLUB.replace(
            'computed: "points = sum(matches.score, status=confirmed)"',
            'computed: "points = average(matches.score, status=confirmed)"')
        g = parse(src)
        member = next(e for e in g["nodes"] if e["name"] == "Member")
        rows = [{"white": "M1", "black": "M2", "score": s,
                 "status": "confirmed"} for s in (1, 0.5, 0)]
        self.assertEqual(evaluate_computed(
            member, {"member_code": "M1"}, {"Match": rows}, g)["points"],
            0.5)
        for func, want in (("min", 0), ("max", 1), ("sum", 1.5)):
            g2 = parse(src.replace("average(", f"{func}("))
            member2 = next(e for e in g2["nodes"]
                           if e["name"] == "Member")
            self.assertEqual(evaluate_computed(
                member2, {"member_code": "M1"}, {"Match": rows},
                g2)["points"], want)

    def test_unknown_dependency_cycle_and_type_mismatch(self):
        unknown = parse(CLUB.replace("count(matches where",
                                     "count(games where"))
        codes = [d["code"] for d in check_language(unknown)]
        self.assertIn("W023", codes)

        cyclic = parse(CLUB.replace(
            'computed: "rating = elo(matches, base=1200, k=32, status=confirmed)"',
            'computed: "rating = games_played + 1"').replace(
            'computed: "games_played = count(matches where status = confirmed)"',
            'computed: "games_played = rating + 1"'))
        diags = check_language(cyclic)
        self.assertIn("W024", [d["code"] for d in diags])
        member = next(e for e in cyclic["nodes"] if e["name"] == "Member")
        with self.assertRaises(ComputedError) as ctx:
            evaluate_computed(member, {"member_code": "M1"}, {}, cyclic)
        self.assertEqual(ctx.exception.diagnostic["code"], "W024")
        for d in diags:
            self.assertEqual(
                set(d), {"code", "severity", "node", "line", "message",
                         "impact", "repair"})

        typed_wrong = parse(CLUB.replace("rating: Integer",
                                         "rating: Text"))
        self.assertIn("W025",
                      [d["code"] for d in check_language(typed_wrong)])

    def test_evaluate_all(self):
        g = graph()
        out = evaluate_all(g, {"Member": [{"member_code": "M1"}],
                               "Match": [], "Entry": []})
        self.assertEqual(out["Member"][0]["rating"], 1200)
        self.assertEqual(out["Member"][0]["games_played"], 0)


class TestViews(unittest.TestCase):
    def test_extract_blocks_and_parser_ready_source(self):
        extracted = extract_constructs(CLUB + VIEW_AND_ALGORITHM)
        self.assertEqual([v["name"] for v in extracted["views"]],
                         ["Standings"])
        self.assertEqual([a["name"] for a in extracted["algorithms"]],
                         ["SwissPairing"])
        self.assertEqual(extracted["diagnostics"], [])
        parse(extracted["source"])  # cleaned source parses today
        self.assertEqual(
            check_language(graph(), CLUB + VIEW_AND_ALGORITHM), [])

    def test_filter_group_aggregate_sort(self):
        view = extract_constructs(VIEW_AND_ALGORITHM)["views"][0]
        rows = [
            {"white": "Ada", "score": 1, "status": "confirmed"},
            {"white": "Ada", "score": 0.5, "status": "confirmed"},
            {"white": "Bola", "score": 1, "status": "confirmed"},
            {"white": "Bola", "score": 1, "status": "paired"},
            {"white": "Chidi", "score": 0, "status": "confirmed"},
        ]
        result = evaluate_view(view, rows)
        self.assertEqual(
            [(r["white"], r["games"], r["points"]) for r in result],
            [("Ada", 2, 1.5), ("Bola", 1, 1), ("Chidi", 1, 0)])
        self.assertAlmostEqual(result[0]["avg_score"], 0.75)
        # deterministic: same input, same rows, any input order for ties
        self.assertEqual(evaluate_view(view, list(reversed(rows))),
                         result)

    def test_filter_operators_params_projection_limit_empty(self):
        view = parse_view({"name": "Recent", "fields": {
            "entity": "Match",
            "filter": "status = confirmed and (score >= 1 or white = $who)",
            "sort": ["score desc"], "fields": ["white", "score"],
            "limit": "2", "actor": "Spectator",
            "empty": "nothing confirmed yet"}})
        rows = [{"white": "Ada", "score": 0.5, "status": "confirmed"},
                {"white": "Bola", "score": 1, "status": "confirmed"},
                {"white": "Chidi", "score": 1, "status": "paired"}]
        self.assertEqual(
            evaluate_view(view, rows, params={"who": "Ada"}),
            [{"white": "Bola", "score": 1},
             {"white": "Ada", "score": 0.5}])
        empty = evaluate_view_result(view, [])
        self.assertTrue(empty["empty"])
        self.assertEqual(empty["empty_message"],
                         "nothing confirmed yet")

    def test_view_specs_ui_api_mcp(self):
        view = extract_constructs(VIEW_AND_ALGORITHM)["views"][0]
        specs = view_specs(view, graph())
        self.assertEqual(specs["ui_section"]["columns"],
                         ["white", "games", "points", "avg_score"])
        self.assertEqual(specs["ui_section"]["empty_text"],
                         "no confirmed results yet: pairings publish first")
        self.assertEqual(specs["api_endpoint"]["method"], "GET")
        self.assertEqual(specs["api_endpoint"]["path"],
                         "/views/standings")
        self.assertEqual(specs["api_endpoint"]["actor"], "Spectator")
        self.assertEqual(specs["mcp_tool"]["name"], "view_standings")
        self.assertIn("input_schema", specs["mcp_tool"])

    def test_view_diagnostics(self):
        bad = VIEW_AND_ALGORITHM.replace("entity: Match",
                                         "entity: Ghost").replace(
            "group_by: [white]", "group_by: [nobody]")
        codes = [d["code"] for d in check_language(graph(), bad)]
        self.assertIn("W026", codes)


class TestCompositeInvariants(unittest.TestCase):
    def setUp(self):
        self.g = graph()
        self.entry = next(e for e in self.g["nodes"]
                          if e["name"] == "Entry")
        self.existing = [{
            "entry_reference": "E1", "member": "M1", "tournament": "T1",
            "fee_due": 100, "fee_paid": 40, "balance": 60,
            "credits": 100, "debits": 40, "slot": "10:00-11:00",
            "coach": "CoachA", "status": "entered", "_id": "entry-1"}]

    def candidate(self, **over):
        base = {"entry_reference": "E2", "member": "M2",
                "tournament": "T1", "fee_due": 100, "fee_paid": 40,
                "balance": 60, "credits": 100, "debits": 40,
                "slot": "11:00-12:00", "coach": "CoachA",
                "status": "entered", "_id": "entry-2"}
        base.update(over)
        return base

    def test_parse_all_clause_kinds(self):
        clauses = parse_composite_invariant(
            "composite: unique [member, tournament]; overlap slot for "
            "coach; quantity fee_paid <= fee_due; balance total = a - b")
        self.assertEqual([c["kind"] for c in clauses],
                         ["unique", "overlap", "quantity", "balance"])
        self.assertIsNone(parse_composite_invariant(
            "member_code is unique for every member"))

    def test_all_clauses_hold_together(self):
        self.assertEqual(enforce_composite(
            self.entry, self.candidate(), self.existing, self.g), [])

    def test_each_clause_failure_is_named_and_all_reported(self):
        bad = self.candidate(member="M1", slot="10:30-11:30",
                             fee_paid=140, balance=999)
        violations = enforce_composite(self.entry, bad, self.existing,
                                       self.g)
        self.assertEqual([v["kind"] for v in violations],
                         ["unique", "overlap", "quantity", "balance"])
        self.assertEqual([v["clause_index"] for v in violations],
                         [0, 1, 2, 3])
        for v in violations:
            self.assertIn("clause", v["message"])

    def test_status_scope_and_terminal_records_free_the_guard(self):
        withdrawn = self.candidate(member="M1", status="withdrawn")
        self.assertEqual(enforce_composite(
            self.entry, withdrawn, self.existing, self.g), [])
        cancelled_existing = [dict(self.existing[0],
                                   status="cancelled")]
        self.assertEqual(enforce_composite(
            self.entry, self.candidate(member="M1"),
            cancelled_existing, self.g), [])

    def test_composite_diagnostic_for_unknown_field(self):
        bad = parse(CLUB.replace("distinct [member, tournament]",
                                 "distinct [member, nowhere]"))
        self.assertIn("W027",
                      [d["code"] for d in check_language(bad)])


LESSON_CLUB = """
product Lessons {
  outcome: "Students book lessons with coaches without double-booking."
  targets: [web]
}

actor Coach
actor Student

entity Lesson {
  fields: [lesson_reference: Text unique, coach: Coach, student: Text, slot: TimeRange, fee: Money, status: Status]
  lifecycle: [requested, scheduled, completed, cancelled]
  invariant: "lesson_reference is unique for every lesson"
  invariant: "fee never goes below zero"
  invariant: "no two scheduled lessons overlap for one coach"
  invariant: "composite: distinct [lesson_reference]; disjoint slot for coach"
  privacy: "visible to the student and the coach"
}

operation ScheduleLesson {
  actor: Coach
  input: [lesson_reference: Text, coach: Coach, student: Text, slot: TimeRange, fee: Money]
  effect: "create Lesson with status scheduled"
  failure: "CoachSlotTaken: offer the nearest free slots"
  offline: "queue the hold and confirm on reconnect"
}

journey Book {
  steps: [ScheduleLesson, confirmation]
  empty: "no lessons yet: book the first slot"
  error: "slot taken: offer nearest free slots"
  offline: "show cached lessons and queue holds"
}

design LessonDesign {
  palette: "bone ground, walnut ink, one green accent"
  type: "serif headings, plain sans labels"
  voice: "calm and exact"
  motion: "still and deliberate"
  background: "#F7F1DF"
  ink: "#241A10"
  accent: "#14532D"
  font: "Georgia, serif"
}

surface LessonApp {
  journeys: [Book]
  design: LessonDesign
  actors: [Coach, Student]
}
"""


class TestGuardComposition(unittest.TestCase):
    """LVNCHESS-GAPS gap 5 regression: unique + overlap together."""

    def test_unique_and_overlap_guards_compose_in_simulator(self):
        g = parse(LESSON_CLUB)
        self.assertEqual(errors(check(g)), [])
        results = simulate(g)
        failed = [r for r in results if not r["passed"]]
        self.assertEqual(failed, [])
        by_name = {r["scenario"]: r["passed"] for r in results}
        # both rejections AND both allowed cases, simultaneously
        self.assertTrue(by_name[
            "ScheduleLesson duplicate rejected (invariant)"])
        self.assertTrue(by_name[
            "ScheduleLesson different lesson_reference allowed"])
        self.assertTrue(by_name[
            "ScheduleLesson overlapping slot rejected (interval)"])
        self.assertTrue(by_name[
            "ScheduleLesson adjacent slot allowed"])
        self.assertTrue(by_name[
            "cancel-like transition frees Lesson guard"])

    def test_lvnchess_keeps_both_guards_and_stays_green(self):
        with open(os.path.join(ROOT, "examples", "lvnchess.whole"),
                  encoding="utf-8") as f:
            source = f.read()
        self.assertIn("lesson_reference: Text unique", source)
        g = parse(source)
        self.assertEqual(errors(check(g)), [])
        self.assertEqual(check_language(g, source), [])
        results = simulate(g)
        self.assertEqual(len(results), 116)
        self.assertEqual([r for r in results if not r["passed"]], [])
        lesson = next(e for e in g["nodes"] if e["name"] == "Lesson")
        self.assertTrue(query.composite_clauses(lesson))


def players(specs):
    return [{"id": pid, "score": score, "rating": rating,
             "opponents": opponents, "colours": colours, "byes": byes}
            for pid, score, rating, opponents, colours, byes in specs]


class TestSwissPairing(unittest.TestCase):
    def test_score_groups_and_determinism(self):
        field = players([
            ("a", 2, 1800, [], [], 0), ("b", 2, 1700, [], [], 0),
            ("c", 1, 1750, [], [], 0), ("d", 1, 1650, [], [], 0),
            ("e", 0, 1600, [], [], 0), ("f", 0, 1500, [], [], 0),
        ])
        result = swiss_pairings(field)
        pairs = {frozenset((p["white"], p["black"]))
                 for p in result["pairings"]}
        self.assertEqual(pairs, {frozenset("ab"), frozenset("cd"),
                                 frozenset("ef")})
        self.assertTrue(all(p["score_difference"] == 0
                            for p in result["pairings"]))
        self.assertEqual(swiss_pairings(field), result)
        self.assertEqual(verify_swiss_contract(field, result), [])

    def test_no_rematch_where_avoidable(self):
        # a already played b; naive adjacent pairing would rematch them
        field = players([
            ("a", 1, 1800, ["b"], [], 0), ("b", 1, 1700, ["a"], [], 0),
            ("c", 1, 1750, ["d"], [], 0), ("d", 1, 1650, ["c"], [], 0),
        ])
        result = swiss_pairings(field)
        self.assertFalse(any(p["rematch"] for p in result["pairings"]))
        self.assertEqual(verify_swiss_contract(field, result), [])

    def test_rematch_only_when_unavoidable(self):
        field = players([
            ("a", 1, 1800, ["b"], [], 0), ("b", 1, 1700, ["a"], [], 0),
        ])
        result = swiss_pairings(field)
        self.assertTrue(result["pairings"][0]["rematch"])
        self.assertEqual(verify_swiss_contract(field, result), [])

    def test_bye_to_lowest_eligible_without_a_bye(self):
        field = players([
            ("a", 2, 1800, [], [], 0), ("b", 2, 1700, [], [], 0),
            ("c", 1, 1750, [], [], 0), ("d", 0, 1650, [], [], 0),
            ("e", 0, 1500, [], [], 1),  # lowest, but already had a bye
        ])
        result = swiss_pairings(field)
        self.assertEqual(result["bye"], "d")
        self.assertEqual(len(result["pairings"]), 2)
        self.assertEqual(verify_swiss_contract(field, result), [])

    def test_colour_balance(self):
        field = players([
            ("a", 1, 1800, [], ["white", "white"], 0),
            ("b", 1, 1700, [], ["black", "black"], 0),
        ])
        result = swiss_pairings(field)
        self.assertEqual(result["pairings"][0]["white"], "b")
        self.assertEqual(result["pairings"][0]["black"], "a")

    def test_previous_opponents_and_byes_arguments(self):
        field = [{"id": pid, "score": 0, "rating": 1600}
                 for pid in ("a", "b", "c", "d", "e")]
        result = swiss_pairings(field, previous_opponents=[("a", "b")],
                                byes=["e"])
        self.assertEqual(result["bye"], "d")
        self.assertFalse(any(p["rematch"] for p in result["pairings"]))

    def test_contract_violation_is_detected(self):
        field = players([
            ("a", 1, 1800, ["b"], [], 0), ("b", 1, 1700, ["a"], [], 0),
            ("c", 1, 1750, [], [], 0), ("d", 1, 1650, [], [], 0),
        ])
        bad = {"pairings": [
            {"board": 1, "white": "a", "black": "b", "rematch": True},
            {"board": 2, "white": "c", "black": "d", "rematch": False}],
            "bye": None, "unpaired": []}
        violations = verify_swiss_contract(field, bad)
        self.assertTrue(any("no_rematch" in v for v in violations))


class TestAlgorithmCapability(unittest.TestCase):
    def test_declaration_check_and_run_with_contract(self):
        algo = extract_constructs(VIEW_AND_ALGORITHM)["algorithms"][0]
        self.assertEqual(check_language(graph(), VIEW_AND_ALGORITHM), [])
        field = [{"id": f"p{i}", "score": 0, "rating": 1600 - i * 50}
                 for i in range(1, 10)]  # odd field: one bye
        run = run_algorithm(algo, {"players": field})
        self.assertEqual(run["contract_violations"], [])
        self.assertEqual(run["diagnostics"], [])
        self.assertIsNotNone(run["output"]["bye"])
        self.assertEqual(len(run["output"]["pairings"]), 4)
        spec = query.algorithm_spec(algo)
        self.assertEqual(spec["mcp_tool"]["name"],
                         "algorithm_swiss_pairing")
        self.assertEqual(spec["complexity"], "O(n^2)")

    def test_algorithm_diagnostics(self):
        bad = VIEW_AND_ALGORITHM.replace(
            "contract: [deterministic, no_rematch, score_groups, "
            "bye_rotation, every_player_paired_or_bye, colour_balance]",
            "contract: [magic]").replace("implementation: swiss",
                                          "implementation: guesswork")
        codes = [d["code"] for d in check_language(graph(), bad)]
        self.assertIn("W028", codes)

    def test_logic_node_declaration_in_lvnchess(self):
        with open(os.path.join(ROOT, "examples", "lvnchess.whole"),
                  encoding="utf-8") as f:
            g = parse(f.read())
        algorithms = query.constructs_from_graph(g)["algorithms"]
        self.assertEqual([a["name"] for a in algorithms],
                         ["SwissPairingRule", "TiebreakRule",
                          "BracketRule", "PrizeSplitRule",
                          "SwissPairing"])  # v0.8 tournament logic
        self.assertEqual(algorithms[0]["implementation"], "swiss")

    def test_registry_swiss_module_verified_and_usable(self):
        report = verify_module("swiss",
                               registry_dir=os.path.join(ROOT, "registry"))
        self.assertTrue(report["ok"], report["diagnostics"])
        self.assertEqual(report["evidence"]["checker"]["errors"], 0)
        self.assertEqual(report["evidence"]["simulator"]["passed"],
                         report["evidence"]["simulator"]["total"])
        names = [m["name"] for m in
                 list_modules(os.path.join(ROOT, "registry"))]
        self.assertIn("swiss", names)
        host = CLUB.replace("actor Arbiter\n", "actor Arbiter\n") \
            + "\nuse swiss\n"
        expanded = expand_use(host, os.path.join(ROOT, "registry"))
        g = parse(expanded)
        self.assertEqual(errors(check(g)), [])
        self.assertEqual(check_language(g), [])
        results = simulate(g)
        self.assertEqual([r for r in results if not r["passed"]], [])


class TestLanguageIntegrationSurface(unittest.TestCase):
    def test_manifests_and_simulate_language(self):
        source = CLUB + VIEW_AND_ALGORITHM
        g = graph()
        manifests = language_manifests(g, source)
        self.assertEqual([v["name"] for v in manifests["views"]],
                         ["Standings"])
        self.assertEqual([a["name"] for a in manifests["algorithms"]],
                         ["SwissPairing"])
        self.assertIn("Member", manifests["computed"])
        self.assertIn("Entry", manifests["composite_invariants"])
        scenarios = simulate_language(g, source=source)
        self.assertEqual([s for s in scenarios if not s["passed"]], [])

    def test_diagnostic_codes_documented(self):
        self.assertEqual(sorted(query.DIAGNOSTIC_CODES),
                         ["W023", "W024", "W025", "W026", "W027",
                          "W028", "W029"])


if __name__ == "__main__":
    unittest.main()
