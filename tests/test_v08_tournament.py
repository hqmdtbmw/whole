"""Whole v0.8 lane 3: tournament completeness.

Brackets (seeded single/double elimination, Berger round robin),
tiebreak standings with hand-computed values, largest-remainder prize
splitting, bracket declaration parsing (W031), and the extended
registry/swiss module verification gate.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from whole.checker import check, errors
from whole.parser import parse
from whole.registry import expand_use, list_modules, verify_module
from whole.tournament import (
    TournamentError, champion_of, compute_tiebreaks,
    double_elimination, generate_bracket, generate_from_spec,
    next_matches, parse_bracket_spec, record_result, record_results,
    round_robin, seed_order, single_elimination, split_prizes,
    standings, validate_bracket_spec,
)

ROOT = os.path.join(os.path.dirname(__file__), "..")
REGISTRY = os.path.join(ROOT, "registry")


def seeds(n):
    return [f"s{i}" for i in range(1, n + 1)]


def play_favourites(bracket):
    """Record every ready match for the lower seed number; return losses."""
    while next_matches(bracket):
        for match in list(next_matches(bracket)):
            if match["status"] != "ready":
                continue
            winner = min(match["player_a"], match["player_b"],
                         key=lambda p: bracket["seeds"][p])
            record_result(bracket, match["id"], winner)
    losses = {}
    for match in bracket["matches"]:
        if match["status"] == "complete":
            losses[match["loser"]] = losses.get(match["loser"], 0) + 1
    return losses


class TestSingleElimination(unittest.TestCase):
    def test_standard_seeding_order(self):
        self.assertEqual(seed_order(2), [1, 2])
        self.assertEqual(seed_order(8), [1, 8, 4, 5, 2, 7, 3, 6])
        self.assertEqual(seed_order(16),
                         [1, 16, 8, 9, 4, 13, 5, 12, 2, 15, 7, 10,
                          3, 14, 6, 11])
        with self.assertRaises(TournamentError):
            seed_order(6)

    def test_power_of_two_bracket_and_chalk_semifinals(self):
        bracket = single_elimination(seeds(8))
        first = [(m["player_a"], m["player_b"])
                 for m in bracket["rounds"][0]["matches"]]
        self.assertEqual(first, [("s1", "s8"), ("s4", "s5"),
                                 ("s2", "s7"), ("s3", "s6")])
        self.assertEqual(bracket["byes"], [])
        self.assertEqual([r["name"] for r in bracket["rounds"]],
                         ["Quarterfinal", "Semifinal", "Final"])
        losses = play_favourites(bracket)
        semis = [(m["player_a"], m["player_b"])
                 for m in bracket["rounds"][1]["matches"]]
        self.assertEqual(semis, [("s1", "s4"), ("s2", "s3")])
        self.assertEqual(champion_of(bracket), "s1")
        self.assertEqual(losses, {f"s{i}": 1 for i in range(2, 9)})

    def test_byes_go_to_top_seeds_and_advance(self):
        bracket = single_elimination(seeds(5))  # size 8, three byes
        self.assertEqual(bracket["size"], 8)
        self.assertEqual(bracket["byes"], ["s1", "s2", "s3"])
        ready = [(m["id"], m["player_a"], m["player_b"])
                 for m in next_matches(bracket)]
        # s2 v s3 is already a semifinal: both had byes
        self.assertEqual(ready, [("R1M2", "s4", "s5"),
                                 ("R2M2", "s2", "s3")])
        semi = bracket["rounds"][1]["matches"][0]
        self.assertEqual((semi["player_a"], semi["player_b"],
                          semi["status"]), ("s1", None, "pending"))
        record_result(bracket, "R1M2", "s5")  # upset
        self.assertEqual((semi["player_a"], semi["player_b"],
                          semi["status"]), ("s1", "s5", "ready"))
        self.assertEqual(
            bracket["rounds"][0]["matches"][1]["winner_feeds_into"],
            {"match": "R2M1", "slot": "b"})

    def test_bye_counts_for_non_power_counts(self):
        for n, byes in ((3, ["s1"]), (6, ["s1", "s2"]),
                        (7, ["s1"]), (12, ["s1", "s2", "s3", "s4"])):
            bracket = single_elimination(seeds(n))
            self.assertEqual(sorted(bracket["byes"]), byes, n)
            play_favourites(bracket)
            self.assertEqual(champion_of(bracket), "s1", n)
            played = [m for m in bracket["matches"]
                      if m["status"] == "complete"]
            self.assertEqual(len(played), n - 1, n)

    def test_one_and_two_players(self):
        solo = single_elimination(["only"])
        self.assertEqual(champion_of(solo), "only")
        self.assertEqual(solo["matches"], [])
        pair = single_elimination(["a", "b"])
        self.assertEqual([(m["player_a"], m["player_b"])
                          for m in pair["matches"]], [("a", "b")])
        record_result(pair, "R1M1", "b")
        self.assertEqual(champion_of(pair), "b")

    def test_unseeded_pairs_draw_order_adjacently(self):
        bracket = single_elimination(["a", "b", "c", "d", "e"],
                                     seeded=False)
        self.assertEqual(bracket["byes"], ["a", "b", "c"])
        ready = [(m["player_a"], m["player_b"])
                 for m in next_matches(bracket)]
        self.assertIn(("d", "e"), ready)
        self.assertIn(("a", "b"), ready)  # two bye recipients meet

    def test_explicit_seeds_and_validation(self):
        bracket = single_elimination(
            [{"id": "low", "seed": 2}, {"id": "top", "seed": 1},
             {"id": "mid", "seed": 3}])
        self.assertEqual(bracket["players"], ["top", "low", "mid"])
        self.assertEqual(bracket["byes"], ["top"])
        with self.assertRaises(TournamentError):
            single_elimination(["a", "a"])
        with self.assertRaises(TournamentError):
            single_elimination([])
        with self.assertRaises(TournamentError):
            single_elimination([{"id": "a", "seed": 2},
                                {"id": "b", "seed": 2}])

    def test_record_result_refusals_and_correction(self):
        bracket = single_elimination(["a", "b", "c", "d"])
        with self.assertRaises(TournamentError):
            record_result(bracket, "R2M1", "a")      # not ready
        with self.assertRaises(TournamentError):
            record_result(bracket, "R1M1", "b")      # not playing
        with self.assertRaises(TournamentError):
            record_result(bracket, "R9M9", "a")      # no such match
        record_result(bracket, "R1M1", "d")
        record_result(bracket, "R1M1", "d")          # idempotent
        record_result(bracket, "R1M1", "a")          # correction
        final = bracket["matches"][-1]
        self.assertEqual(final["player_a"], "a")
        record_results(bracket, {"R1M2": "b", "R2M1": "a"})
        self.assertEqual(champion_of(bracket), "a")
        with self.assertRaises(TournamentError):
            record_result(bracket, "R1M1", "d")      # downstream played


class TestDoubleElimination(unittest.TestCase):
    def test_topology_eight_players(self):
        bracket = double_elimination(seeds(8))
        self.assertEqual([len(r["matches"])
                          for r in bracket["winners_rounds"]], [4, 2, 1])
        self.assertEqual([len(r["matches"])
                          for r in bracket["losers_rounds"]], [2, 2, 1, 1])
        self.assertEqual(bracket["grand_final"]["id"], "GF")
        self.assertEqual(bracket["reset_match"]["status"], "conditional")
        # losers round 1: WB R1 losers meet adjacently
        lb1 = bracket["losers_rounds"][0]["matches"]
        self.assertEqual(
            [(m["source_a"], m["source_b"]) for m in lb1],
            [({"type": "loser_of", "match": "W1M1"},
              {"type": "loser_of", "match": "W1M2"}),
             ({"type": "loser_of", "match": "W1M3"},
              {"type": "loser_of", "match": "W1M4"})])
        losses = play_favourites(bracket)
        self.assertEqual(champion_of(bracket), "s1")
        self.assertEqual(losses, {f"s{i}": 2 for i in range(2, 9)})
        self.assertEqual(bracket["reset_match"]["status"], "not_needed")
        played = [m for m in bracket["matches"]
                  if m["status"] == "complete"]
        self.assertEqual(len(played), 14)  # 2n - 2, no reset needed

    def test_every_non_champion_loses_twice_with_byes(self):
        for n in range(2, 14):
            bracket = double_elimination(seeds(n))
            losses = play_favourites(bracket)
            self.assertEqual(champion_of(bracket), "s1", n)
            self.assertEqual(losses, {f"s{i}": 2
                                      for i in range(2, n + 1)}, n)
            played = [m for m in bracket["matches"]
                      if m["status"] == "complete"]
            self.assertEqual(len(played), 2 * n - 2, n)

    def _chalk_to_grand_final(self, bracket):
        while True:
            ready = [m for m in next_matches(bracket) if m["id"] != "GF"]
            if not ready:
                return bracket["grand_final"]
            for match in ready:
                winner = min(match["player_a"], match["player_b"],
                             key=lambda p: bracket["seeds"][p])
                record_result(bracket, match["id"], winner)

    def test_bracket_reset_must_be_won_twice(self):
        bracket = double_elimination(seeds(8))
        grand = self._chalk_to_grand_final(bracket)
        self.assertEqual((grand["player_a"], grand["player_b"]),
                         ("s1", "s2"))
        record_result(bracket, "GF", "s2")   # losers champion wins once
        self.assertIsNone(champion_of(bracket))
        reset = bracket["reset_match"]
        self.assertEqual((reset["status"], reset["player_a"],
                          reset["player_b"]), ("ready", "s2", "s1"))
        record_result(bracket, "GFR", "s1")  # winners champion recovers
        self.assertEqual(champion_of(bracket), "s1")

    def test_no_reset_variant_and_two_players(self):
        bracket = double_elimination(seeds(4), bracket_reset=False)
        grand = self._chalk_to_grand_final(bracket)
        record_result(bracket, "GF", grand["player_b"])
        self.assertEqual(champion_of(bracket), grand["player_b"])
        self.assertIsNone(bracket["reset_match"])
        pair = double_elimination(["a", "b"])
        record_result(pair, "W1M1", "a")
        grand = pair["grand_final"]
        self.assertEqual((grand["player_a"], grand["player_b"],
                          grand["status"]), ("a", "b", "ready"))
        record_result(pair, "GF", "b")
        self.assertIsNone(champion_of(pair))
        record_result(pair, "GFR", "b")
        self.assertEqual(champion_of(pair), "b")


class TestRoundRobin(unittest.TestCase):
    def test_berger_all_pairs_once_balanced_rounds(self):
        for n in range(2, 13):
            table = round_robin(seeds(n))
            pairs = [tuple(sorted((m["white"], m["black"])))
                     for m in table["matches"]]
            self.assertEqual(len(pairs), n * (n - 1) // 2, n)
            self.assertEqual(len(set(pairs)), len(pairs), n)
            for rnd in table["rounds"]:
                playing = [p for m in rnd["matches"]
                           for p in (m["white"], m["black"])]
                self.assertEqual(len(playing), len(set(playing)), n)
                if n % 2:
                    self.assertEqual(len(playing), n - 1, n)
                    self.assertNotIn(rnd["bye"], playing)
                else:
                    self.assertEqual(sorted(playing), sorted(seeds(n)), n)
                    self.assertIsNone(rnd["bye"])
            if n % 2:
                self.assertEqual(sorted(table["byes"]),
                                 sorted(seeds(n)), n)
                self.assertEqual(len(table["rounds"]), n, n)
            else:
                self.assertEqual(len(table["rounds"]), n - 1, n)

    def test_colour_balance_bounds(self):
        for n, bound in ((6, 1), (8, 1), (10, 1), (7, 2), (9, 2)):
            table = round_robin(seeds(n))
            whites = {p: 0 for p in seeds(n)}
            blacks = {p: 0 for p in seeds(n)}
            for match in table["matches"]:
                whites[match["white"]] += 1
                blacks[match["black"]] += 1
            for player in seeds(n):
                self.assertLessEqual(
                    abs(whites[player] - blacks[player]), bound,
                    (n, player, whites[player], blacks[player]))

    def test_double_leg_swaps_colours(self):
        table = round_robin(seeds(6), legs=2)
        self.assertEqual(len(table["matches"]), 30)
        meetings = {}
        for match in table["matches"]:
            key = tuple(sorted((match["white"], match["black"])))
            meetings.setdefault(key, []).append(match["white"])
        for whites in meetings.values():
            self.assertEqual(len(whites), 2)
            self.assertNotEqual(whites[0], whites[1])  # colours swapped
        with self.assertRaises(TournamentError):
            round_robin(seeds(6), legs=3)
        with self.assertRaises(TournamentError):
            round_robin(["solo"])


# Hand-computed worked example. Results (White's score):
#   A-B 1-0, A-C 1/2, A-D 0-1, B-C 1-0, B-D 1/2, C-D 1-0,
#   E-F 1-0, E-A 1/2, F-B 1/2, E-C 0-1, F-D 1/2
# Points: A 2, B 2, C 2.5, D 2, E 1.5, F 1.
# Buchholz (opponents' points):
#   A: B2 + C2.5 + D2 + E1.5 = 8.0    B: A2 + C2.5 + D2 + F1 = 7.5
#   C: A2 + B2 + D2 + E1.5   = 7.5    D: A2 + B2 + C2.5 + F1 = 7.5
#   E: F1 + A2 + C2.5        = 5.5    F: E1.5 + B2 + D2      = 5.5
# Cut-1 drops the lowest opponent: A 6.5, B 6.5, C 6.0, D 6.5,
#   E 4.5, F 4.0.
# Sonneborn-Berger (beaten + half of drawn opponents' points):
#   A: beat B(2) + drew C(1.25) + drew E(0.75) = 4.0
#   B: beat C(2.5) + drew D(1) + drew F(0.5)   = 4.0
#   C: beat D(2) + beat E(1.5) + drew A(1)     = 4.5
#   D: beat A(2) + drew B(1) + drew F(0.5)     = 3.5
#   E: beat F(1) + drew A(1)                   = 2.0
#   F: drew B(1) + drew D(1)                   = 2.0
# Direct encounter inside {A,B,D}: A beat B, D beat A, B-D drawn, so
#   mini-league D 1.5, A 1, B 0.5.
WORKED_PLAYERS = list("ABCDEF")
WORKED_RESULTS = [
    {"white": "A", "black": "B", "score": 1},
    {"white": "A", "black": "C", "score": 0.5},
    {"white": "A", "black": "D", "score": 0},
    {"white": "B", "black": "C", "score": 1},
    {"white": "B", "black": "D", "score": 0.5},
    {"white": "C", "black": "D", "score": 1},
    {"white": "E", "black": "F", "score": 1},
    {"white": "E", "black": "A", "score": 0.5},
    {"white": "F", "black": "B", "score": 0.5},
    {"white": "E", "black": "C", "score": 0},
    {"white": "F", "black": "D", "score": 0.5},
]


class TestTiebreaks(unittest.TestCase):
    def test_hand_computed_values(self):
        values = compute_tiebreaks(WORKED_PLAYERS, WORKED_RESULTS)
        expected = {
            #        points wins buchholz cut-1  sonneborn-berger
            "A": (2.0, 1, 8.0, 6.5, 4.0),
            "B": (2.0, 1, 7.5, 6.5, 4.0),
            "C": (2.5, 2, 7.5, 6.0, 4.5),
            "D": (2.0, 1, 7.5, 6.5, 3.5),
            "E": (1.5, 1, 5.5, 4.5, 2.0),
            "F": (1.0, 0, 5.5, 4.0, 2.0),
        }
        for player, (points, wins, bh, cut1, sb) in expected.items():
            row = values[player]
            self.assertEqual(
                (row["points"], row["wins"], row["buchholz"],
                 row["buchholz_cut_1"], row["sonneborn_berger"]),
                (points, wins, bh, cut1, sb), player)

    def test_declared_sequence_orders_standings(self):
        def order(sequence):
            return [r["player"] for r in standings(
                WORKED_PLAYERS, WORKED_RESULTS, sequence)]
        # Buchholz lifts A; Sonneborn-Berger then separates B from D
        self.assertEqual(order(["buchholz", "sonneborn_berger"]),
                         list("CABDEF"))
        # direct encounter alone reverses the tied group: D, A, B
        self.assertEqual(order(["direct_encounter"]), list("CDABEF"))
        self.assertEqual(order(None), list("CABDEF"))  # LvnChess default
        rows = standings(WORKED_PLAYERS, WORKED_RESULTS,
                         ["direct_encounter"])
        self.assertEqual(
            {r["player"]: r["tiebreaks"]["direct_encounter"]
             for r in rows if r["player"] in "ABD"},
            {"A": 1.0, "B": 0.5, "D": 1.5})

    def test_still_tied_players_share_rank(self):
        # cut-1 leaves A=B=D on 6.5; SB leaves A=B on 4.0 above D
        rows = standings(WORKED_PLAYERS, WORKED_RESULTS,
                         ["buchholz_cut_1", "sonneborn_berger"])
        self.assertEqual([(r["rank"], r["player"], r["tied"])
                          for r in rows],
                         [(1, "C", False), (2, "A", True),
                          (2, "B", True), (4, "D", False),
                          (5, "E", False), (6, "F", False)])
        rows = standings(WORKED_PLAYERS, WORKED_RESULTS, [])
        self.assertEqual([(r["rank"], r["player"]) for r in rows],
                         [(1, "C"), (2, "A"), (2, "B"), (2, "D"),
                          (5, "E"), (6, "F")])

    def test_direct_encounter_needs_every_pair_to_have_met(self):
        # A and B tied on 1 point but never played each other
        results = [{"winner": "A", "loser": "C"},
                   {"winner": "B", "loser": "D"}]
        rows = standings(list("ABCD"), results, ["direct_encounter"])
        self.assertEqual([(r["rank"], r["player"], r["tied"])
                          for r in rows[:2]],
                         [(1, "A", True), (1, "B", True)])
        # wins tiebreak: A has a win, B only draws, both on 1 point
        results = [{"white": "A", "black": "C", "score": 1},
                   {"white": "B", "black": "C", "score": 0.5},
                   {"white": "B", "black": "D", "score": 0.5}]
        rows = standings(list("ABCD"), results, ["wins"])
        self.assertEqual([r["player"] for r in rows[:2]], ["A", "B"])

    def test_bye_scores_without_opponent_or_win(self):
        results = [{"player": "A", "bye": True, "score": 1},
                   {"white": "B", "black": "C", "score": 1}]
        values = compute_tiebreaks(list("ABC"), results)
        self.assertEqual(values["A"]["points"], 1.0)
        self.assertEqual(values["A"]["wins"], 0)
        self.assertEqual(values["A"]["buchholz"], 0.0)
        self.assertEqual(values["B"]["buchholz"], 0.0)  # C has 0 points

    def test_result_forms_and_refusals(self):
        values = compute_tiebreaks(
            None, [{"white": "A", "black": "B", "score": "1/2-1/2"},
                   {"a": "A", "b": "C", "score_a": 1}])
        self.assertEqual(values["A"]["points"], 1.5)
        with self.assertRaises(TournamentError):
            standings(["A"], [{"winner": "A", "loser": "Z"}])
        with self.assertRaises(TournamentError):
            standings(["A", "B"],
                      [{"white": "A", "black": "B", "score": 2}])
        with self.assertRaises(TournamentError):
            standings(["A", "B"], [], ["buchholz", "buchholz"])
        with self.assertRaises(TournamentError):
            standings(["A", "B"], [], ["coin_flip"])


class TestPrizeSplitting(unittest.TestCase):
    def test_ties_share_combined_places_largest_remainder(self):
        # pool 10001 minor; C alone 1st (50% = 5000.5), A/B tied over
        # places 2-3 share 30+20=50% -> 25% each = 2500.25, D 4th 0%.
        # Floors total 10000; the one leftover unit goes to the largest
        # remainder, C's 0.5.
        split = split_prizes(10001, [["C"], ["A", "B"], ["D"]],
                             [50, 30, 20], currency="NGN")
        self.assertEqual(
            [(s["player"], s["place"], s["percentage"],
              s["amount_minor"]) for s in split["shares"]],
            [("C", 1, 50.0, 5001), ("A", 2, 25.0, 2500),
             ("B", 2, 25.0, 2500), ("D", 4, 0.0, 0)])
        self.assertEqual(split["total_minor"], 10001)
        self.assertEqual(split["remainder_rule"], "largest_remainder")

    def test_equal_remainders_break_by_standings_order(self):
        # A/B tied for 1st share 100%: 50.5 each from 101; equal
        # remainders, so the earlier-listed A takes the extra unit.
        split = split_prizes(101, [["A", "B"]], [50, 50])
        self.assertEqual([s["amount_minor"] for s in split["shares"]],
                         [51, 50])
        self.assertEqual(split["total_minor"], 101)

    def test_total_always_equals_pool_exactly(self):
        groups = [["C"], ["A", "B"], ["D", "E", "F"]]
        for pool in range(0, 500):
            split = split_prizes(pool, groups, [40, 25, 15, 10, 6, 4])
            self.assertEqual(split["total_minor"], pool)
            self.assertTrue(all(s["amount_minor"] >= 0
                                for s in split["shares"]))

    def test_standings_rows_feed_split_directly(self):
        rows = standings(WORKED_PLAYERS, WORKED_RESULTS,
                         ["buchholz_cut_1", "sonneborn_berger"])
        # ranks C1, A=B2, D4, E5, F6; percentages pay 1st-3rd
        split = split_prizes(100000, rows, [50, 30, 20])
        amounts = {s["player"]: s["amount_minor"]
                   for s in split["shares"]}
        self.assertEqual(amounts, {"C": 50000, "A": 25000, "B": 25000,
                                   "D": 0, "E": 0, "F": 0})
        self.assertEqual(split["total_minor"], 100000)

    def test_refusals_never_invent_money(self):
        with self.assertRaises(TournamentError):
            split_prizes(1000, ["A", "B"], [50, 30])      # sums to 80
        with self.assertRaises(TournamentError):
            split_prizes(1000, ["A", "B"], [50, 30, 20])  # 3rd unoccupied
        with self.assertRaises(TournamentError):
            split_prizes(10.5, ["A"], [100])              # not minor units
        with self.assertRaises(TournamentError):
            split_prizes(-5, ["A"], [100])
        with self.assertRaises(TournamentError):
            split_prizes(1000, [["A"], ["A"]], [50, 50])
        # zero-percent tail places are fine, dict form too
        split = split_prizes(999, ["A", "B", "C"],
                             {1: 60, 2: 40, 3: 0})
        self.assertEqual(split["total_minor"], 999)


class TestBracketDeclaration(unittest.TestCase):
    def test_parse_declared_spec(self):
        parsed = parse_bracket_spec("bracket: single_elimination seeded")
        self.assertEqual(parsed["diagnostics"], [])
        self.assertEqual((parsed["format"], parsed["seeding"]),
                         ("single_elimination", "seeded"))
        parsed = parse_bracket_spec(
            "double_elimination seeded bracket_reset=false "
            "tiebreaks=buchholz,sonneborn_berger,direct_encounter,wins "
            "prizes=50,30,20")
        self.assertEqual(parsed["diagnostics"], [])
        self.assertFalse(parsed["bracket_reset"])
        self.assertEqual(parsed["tiebreaks"],
                         ["buchholz", "sonneborn_berger",
                          "direct_encounter", "wins"])
        self.assertEqual(parsed["prize_percentages"], [50.0, 30.0, 20.0])
        parsed = parse_bracket_spec("round_robin unseeded legs=2")
        self.assertEqual((parsed["format"], parsed["legs"]),
                         ("round_robin", 2))

    def test_parse_node_and_fields_forms(self):
        node = {"kind": "logic", "name": "BracketRule", "fields": {
            "bracket": "single_elimination seeded",
            "tiebreaks": ["buchholz", "wins"],
            "prize_split": "50, 30, 20"}}
        parsed = parse_bracket_spec(node)
        self.assertEqual(parsed["diagnostics"], [])
        self.assertEqual(parsed["tiebreaks"], ["buchholz", "wins"])
        self.assertEqual(parsed["prize_percentages"], [50.0, 30.0, 20.0])

    def test_validation_diagnostics_are_checker_shaped(self):
        diags = validate_bracket_spec("knockout random legs=2")
        self.assertTrue(all(d["code"] == "W031" for d in diags))
        self.assertTrue(all(set(d) == {"code", "severity", "node",
                                       "line", "message", "impact",
                                       "repair"} for d in diags))
        messages = " ".join(d["message"] for d in diags)
        self.assertIn("random draw", messages)
        self.assertIn("legs= applies to round_robin", messages)
        # missing seeding warns and assumes seeded, never silently
        diags = validate_bracket_spec("single_elimination")
        self.assertEqual([(d["severity"]) for d in diags], ["warning"])
        self.assertIn("seeded assumed", diags[0]["message"])
        # unknown format / token / tiebreak / prize sum are errors
        for spec in ("seeded", "single_elimination seeded magic",
                     "swiss tiebreaks=coin_flip",
                     "single_elimination seeded prizes=50,30",
                     "double_elimination seeded bracket_reset=maybe"):
            diags = validate_bracket_spec(spec)
            self.assertTrue(any(d["severity"] == "error" for d in diags),
                            spec)
        diags = validate_bracket_spec("round_robin legs=1",
                                      player_count=1)
        self.assertEqual([d["severity"] for d in diags], ["warning"])
        diags = validate_bracket_spec(
            "single_elimination seeded prizes=50,30,20", player_count=2)
        self.assertTrue(any("beyond the field" in d["message"]
                            for d in diags))

    def test_generate_from_spec(self):
        bracket = generate_from_spec("bracket: single_elimination seeded",
                                     seeds(5))
        self.assertEqual(bracket["byes"], ["s1", "s2", "s3"])
        table = generate_from_spec("round_robin unseeded legs=2", seeds(4))
        self.assertEqual(len(table["matches"]), 12)
        with self.assertRaises(TournamentError):
            generate_from_spec("single_elimination random", seeds(4))
        with self.assertRaises(TournamentError):
            generate_bracket("swiss", seeds(4))  # pair per round instead


class TestRegistrySwissModule(unittest.TestCase):
    def test_swiss_module_verified_with_tournament_records(self):
        report = verify_module("swiss", registry_dir=REGISTRY)
        self.assertTrue(report["ok"], report["diagnostics"])
        self.assertEqual(report["evidence"]["checker"]["errors"], 0)
        self.assertEqual(report["evidence"]["simulator"]["passed"],
                         report["evidence"]["simulator"]["total"])
        names = [m["name"] for m in list_modules(REGISTRY)]
        self.assertIn("swiss", names)

    def test_expansion_brings_bracket_and_prize_records(self):
        host = """product Host {
  outcome: "A chess club using the swiss capability."
  targets: [web, agent_mcp]
}

actor Arbiter

use swiss

journey Main {
  steps: [PublishSwissPairing, RecordBracketMatch, RecordPrizeShare]
  empty: "nothing yet: pair the first round"
  error: "failed: keep records proposed and name the violation"
  offline: "record on the arbiter device, publish on reconnect"
}

design HostDesign {
  palette: "white ground, ink text, one green accent; bright"
  type: "one grotesque for headlines, one sans for body"
  voice: "direct and exact"
  motion: "fast and physical"
  background: "#FFFFFF"
  ink: "#111111"
  accent: "#1F7A44"
  font: "Inter, system-ui, sans-serif"
}

surface HostApp {
  journeys: [Main]
  design: HostDesign
}
"""
        expanded = expand_use(host, REGISTRY)
        for name in ("BracketMatch", "PrizeShare", "BracketTopology",
                     "TournamentTiebreaks", "PrizeSplit"):
            self.assertIn(name, expanded)
        graph = parse(expanded)
        self.assertEqual(errors(check(graph)), [])


if __name__ == "__main__":
    unittest.main()
