"""Whole v0.8 tournament completeness: brackets, tiebreaks, prizes.

Closes the executable half of benchmark/LVNCHESS-GAPS.md gap 8
(bracket / round-robin topology) and gap 14 (prize fund splitting),
and gives the declared ``TiebreakRule`` in examples/lvnchess.whole an
implementation. Swiss pairing itself stays in ``whole.query``
(``swiss_pairings`` / ``verify_swiss_contract``, registry/swiss);
this module is the topology/standings/money layer around it.

Everything is plain JSON-shaped dicts, deterministic, stdlib only.
Players are ids (strings) or dicts ``{id|name, seed?}``; input order
is seed order unless every player carries an explicit ``seed``.

Bracket topology
----------------
``single_elimination(players, seeded=True)`` -- standard seeded
bracket. Bracket size is the next power of two; the seeding order is
the recursive standard order (size 8: 1,8,4,5,2,7,3,6, so chalk
semifinals are 1v4 and 2v3). Missing seeds are byes and fall to the
top seeds automatically (seed ``s`` is paired with ``size+1-s``).
A bye match is pre-resolved (status ``bye``) and its winner already
occupies the next slot. ``seeded=False`` pairs the draw order
adjacently (1v2, 3v4, ...) with byes to the first-listed entrants.

``double_elimination(players, seeded=True, bracket_reset=True)`` --
winners bracket as above; losers bracket in alternating minor
(losers-bracket winners meet) and major (winners-bracket losers drop
in, order reversed to delay rematches) rounds; grand final is
winners champion vs losers champion. With ``bracket_reset`` (the
default, and the honest double-elimination rule) a losers champion
who wins the grand final must win a reset match too, because the
winners champion has only lost once; without it one grand-final win
takes the title. Byes propagate as walkovers: a losers-bracket slot
fed by a bye match is empty, so its opponent advances (status
``bye``) and a match fed by two empty slots is ``void``. Every
non-champion therefore still collects exactly two losses.

``record_result(bracket, match_id, winner)`` records (or corrects) a
result and propagates the winner -- and, in double elimination, the
loser -- into the next slots. Correction is refused once any
downstream match has a recorded result, because that result was
played against the wrong opponent. ``champion_of(bracket)`` is the
champion id or ``None`` while undecided; ``next_matches`` lists the
matches ready to play.

``round_robin(players, legs=1)`` -- Berger/circle table: every pair
meets once per leg, rounds are balanced (every player plays at most
once per round; odd fields give each player exactly one bye).
``legs=2`` repeats the table with colours swapped. White assignment
balances colour counts (difference at most 1 for even fields, at
most 2 for odd fields) with no colour streak longer than 3 in the
tested range; it is not the printed FIDE Berger colour sequence.

Match dicts: ``{id, bracket, round, round_name, index, player_a,
player_b, seed_a, seed_b, source_a, source_b, winner, loser, status,
winner_feeds_into, loser_feeds_into}`` where a source is
``{type: seed|winner_of|loser_of, ...}`` and status is one of
``pending`` (a slot undecided), ``ready``, ``complete``, ``bye``
(walkover, winner set), ``void`` (both slots empty),
``conditional`` / ``not_needed`` (grand-final reset only).

Tiebreaks and standings
-----------------------
``standings(players, results, tiebreaks=[...])`` orders by points,
then the declared tiebreak sequence. Results are
``{white, black, score}`` (score is White's: 1, 0.5 or 0),
``{a, b, score_a}``, ``{winner, loser}``, or an unplayed bye
``{player, bye: True, score: 1}``. Canonical tiebreak names (aliases
in parentheses): ``buchholz`` (sum of opponents' points, each meeting
counted), ``buchholz_cut_1`` (``cut1``; Buchholz minus the lowest
opponent score), ``sonneborn_berger`` (``sb``; beaten opponents'
points plus half of drawn opponents' points), ``direct_encounter``
(``head_to_head``; mini-league points inside the still-tied group,
applied only when every pair in that group has met, otherwise the
group stays tied), ``wins``. Unplayed bye rounds score their points
but contribute no opponent to Buchholz/Sonneborn-Berger and no win --
a documented club simplification, not the FIDE virtual-opponent
rule. Rows carry competition ranks (1, 2, 2, 4) and a ``tied`` flag;
players still equal after the whole sequence share a rank, which is
what prize splitting consumes. ``compute_tiebreaks`` exposes the raw
per-player values.

Prize splitting
---------------
``split_prizes(pool_minor, standings, percentages)`` splits an
integer minor-unit pool (kobo, cents) by declared place percentages.
Tied players share the combined percentages of the places they
occupy, equally. Shares are exact fractions floored to minor units;
the remaining units go one each to the largest fractional
remainders, ties broken by better place then standings order (the
largest-remainder rule), so ``total_minor == pool_minor`` always.
Equal tied players can therefore differ by one minor unit -- that is
unavoidable in integer money and is declared, not hidden.
Percentages must sum to exactly 100 and every declared place that
carries money must be occupied; anything else is refused rather than
silently redistributed.

Bracket declaration
-------------------
``parse_bracket_spec`` / ``validate_bracket_spec`` parse the declared
construct, e.g. ``bracket: single_elimination seeded`` (quoted in a
.whole field, since values with spaces are strings), with options
``legs=2``, ``bracket_reset=false``, ``tiebreaks=buchholz,wins`` and
``prizes=50,30,20``. Diagnostics mirror the checker shape
``{code, severity, node, line, message, impact, repair}`` under the
proposed code W031 (coordinator to register; W030 is the last taken).

How LvnChess should declare and use this (exact snippets for the
coordinator; examples/lvnchess.whole is coordinator-owned)::

    # on entity Tournament, add fields:
    #   format: Text, tiebreak_sequence: Text, prize_split: Text
    # and declare the rules once, before the first round:
    logic BracketRule {
      input: [entrants, seeds, results]
      output: [bracket, champion]
      rule: "knockout sections use the declared bracket; winner of each board feeds the next slot; champion is the final winner"
      bracket: "single_elimination seeded"
      complexity: "O(n)"
      contract: [deterministic, terminates, pure]
    }

    logic TiebreakRule {
      input: [scores, opponent_scores, head_to_head]
      output: [standings_order]
      rule: "order by score, then Buchholz, then Sonneborn-Berger, then head-to-head, declared before the first round"
      tiebreaks: [buchholz, sonneborn_berger, direct_encounter, wins]
      complexity: "O(n^2)"
      contract: [deterministic, terminates, pure]
    }

    logic PrizeSplitRule {
      input: [prize_pool, standings, prize_percentages]
      output: [prize_shares]
      rule: "ties share the combined places; integer minor units; largest remainder; shares total the pool exactly; each share is paid under the existing mandate and consent machinery"
      prize_split: "50, 30, 20"
      complexity: "O(n log n)"
      contract: [deterministic, terminates, pure]
    }

    # small junior sections instead declare, on the tournament record:
    #   bracket: "round_robin unseeded legs=1"
    # double-elimination club cup:
    #   bracket: "double_elimination seeded bracket_reset=true"
    # and resolve unknown PairingFormat: format is per-tournament data
    # (swiss | single_elimination | double_elimination | round_robin),
    # not one club-wide choice. ``use swiss`` additionally brings the
    # BracketMatch / PrizeShare records (registry/swiss) to persist
    # slots and shares; payouts stay ordinary Payment operations.

Coordinator integration (not done here, ownership): register W031 in
checker.py and call ``check_bracket_declaration`` for logic/entity
nodes carrying a ``bracket:`` field; add ``"tournament"`` to
``whole.query.IMPLEMENTATIONS`` (and contract terms such as
``seeded_bracket``, ``advancement``, ``prize_total_exact`` to
``CONTRACT_TERMS`` with checkers delegating here) so
``implementation: tournament`` declarations verify; expose
``standings`` as the Standings view's ordering and ``split_prizes``
behind the payout operation.
"""
import re
from fractions import Fraction

__all__ = [
    "TournamentError", "DIAGNOSTIC_CODES", "FORMATS", "TIEBREAKS",
    "seed_order", "single_elimination", "double_elimination",
    "round_robin", "generate_bracket", "generate_from_spec",
    "record_result", "record_results", "champion_of", "next_matches",
    "bracket_matches", "compute_tiebreaks", "standings",
    "split_prizes", "parse_bracket_spec", "validate_bracket_spec",
    "check_bracket_declaration",
]

DIAGNOSTIC_CODES = {
    "W031": "bracket declaration invalid",
}

FORMATS = ("single_elimination", "double_elimination", "round_robin",
           "swiss")
_FORMAT_ALIASES = {
    "single_elimination": "single_elimination", "knockout": "single_elimination",
    "se": "single_elimination",
    "double_elimination": "double_elimination", "de": "double_elimination",
    "round_robin": "round_robin", "rr": "round_robin",
    "berger": "round_robin", "swiss": "swiss",
}
TIEBREAKS = ("buchholz", "buchholz_cut_1", "sonneborn_berger",
             "direct_encounter", "wins")
_TIEBREAK_ALIASES = {
    "buchholz": "buchholz", "bh": "buchholz",
    "buchholz_cut_1": "buchholz_cut_1", "buchholz_cut1": "buchholz_cut_1",
    "cut_1": "buchholz_cut_1", "cut1": "buchholz_cut_1",
    "sonneborn_berger": "sonneborn_berger", "sb": "sonneborn_berger",
    "direct_encounter": "direct_encounter",
    "head_to_head": "direct_encounter", "de": "direct_encounter",
    "wins": "wins", "number_of_wins": "wins",
}
DEFAULT_TIEBREAKS = ["buchholz", "sonneborn_berger", "direct_encounter",
                     "wins"]


class TournamentError(ValueError):
    """Refusal with a human repair in the message; never a guess."""


def _diag(message, impact, repair, severity="error", node=None):
    return {"code": "W031", "severity": severity, "node": node,
            "line": None, "message": message, "impact": [impact],
            "repair": repair}


# ---------------------------------------------------------------- players

def _normalise_players(players, seeded=True):
    """[{id, seed}] in seed order (seeded) or draw order (unseeded)."""
    entries = []
    for pos, player in enumerate(players or [], 1):
        if isinstance(player, dict):
            pid = player.get("id", player.get("name",
                                             player.get("member")))
            if pid is None:
                raise TournamentError(
                    f"player {player!r} has no id/name; declare one")
            seed = player.get("seed")
        else:
            pid, seed = player, None
        entries.append({"id": str(pid), "seed": seed, "pos": pos})
    if not entries:
        raise TournamentError("a bracket needs at least one player")
    ids = [e["id"] for e in entries]
    if len(set(ids)) != len(ids):
        raise TournamentError(f"duplicate player ids in {ids}")
    if seeded and all(e["seed"] is not None for e in entries):
        seeds = [e["seed"] for e in entries]
        if sorted(seeds) != list(range(1, len(entries) + 1)):
            raise TournamentError(
                f"seeds must be a permutation of 1..{len(entries)}, "
                f"got {seeds}")
        entries.sort(key=lambda e: e["seed"])
    for i, entry in enumerate(entries, 1):
        entry["seed"] = i
    return entries


def seed_order(size):
    """Standard seeding order for a bracket of ``size`` slots.

    seed_order(8) == [1, 8, 4, 5, 2, 7, 3, 6]: adjacent entries meet
    in round 1, and chalk semifinals are 1v4 / 2v3.
    """
    if size < 1 or size & (size - 1):
        raise TournamentError(f"bracket size {size} is not a power of two")
    order = [1]
    while len(order) < size:
        doubled = len(order) * 2
        order = [seed for s in order for seed in (s, doubled + 1 - s)]
    return order


def _bracket_size(count):
    size = 1
    while size < count:
        size *= 2
    return size


def _round_name(matches_in_round, is_final_bracket=True):
    if matches_in_round == 1:
        return "Final"
    if matches_in_round == 2:
        return "Semifinal"
    if matches_in_round == 4:
        return "Quarterfinal"
    return f"Round of {matches_in_round * 2}"


def _match(mid, bracket, rnd, index, source_a, source_b, round_name=None,
           conditional=False):
    return {
        "id": mid, "bracket": bracket, "round": rnd, "index": index,
        "round_name": round_name or f"Round {rnd}",
        "source_a": source_a, "source_b": source_b,
        "player_a": None, "player_b": None,
        "seed_a": None, "seed_b": None,
        "winner": None, "loser": None, "status": "pending",
        "conditional": conditional,
        "winner_feeds_into": None, "loser_feeds_into": None,
    }


def _seed_source(seed, by_seed):
    return {"type": "seed", "seed": seed, "player": by_seed.get(seed)}


def _winner_source(match):
    return {"type": "winner_of", "match": match["id"]}


def _loser_source(match):
    return {"type": "loser_of", "match": match["id"]}


def _winners_rounds(entries, seeded, prefix):
    """Seeded knockout rounds (also the winners bracket of double elim)."""
    count = len(entries)
    size = _bracket_size(count)
    by_seed = {e["seed"]: e["id"] for e in entries}
    if seeded:
        slots = seed_order(size)
    else:  # draw order adjacently; byes to the first-listed entrants
        slots = list(range(1, count + 1))
        slots += [None] * (size - count)
        # spread byes over the first (size-count) matches, one each
        paired = []
        byes = size - count
        body = slots[:count]
        for i in range(size // 2):
            if i < byes:
                paired.extend([body[i], None])
            else:
                j = byes + 2 * (i - byes)
                paired.extend([body[j], body[j + 1]])
        slots = paired
    rounds = []
    previous = None
    rnd = 1
    while True:
        matches_in_round = size // (2 ** rnd) if size > 1 else 0
        if matches_in_round == 0:
            break
        matches = []
        for index in range(1, matches_in_round + 1):
            if rnd == 1:
                seed_a, seed_b = slots[2 * index - 2], slots[2 * index - 1]
                source_a = _seed_source(seed_a, by_seed) if seed_a \
                    else {"type": "bye"}
                source_b = _seed_source(seed_b, by_seed) if seed_b \
                    else {"type": "bye"}
            else:
                source_a = _winner_source(previous[2 * index - 2])
                source_b = _winner_source(previous[2 * index - 1])
            matches.append(_match(
                f"{prefix}{rnd}M{index}",
                "winners" if prefix == "W" else "single",
                rnd, index, source_a, source_b,
                _round_name(matches_in_round)))
        rounds.append(matches)
        previous = matches
        rnd += 1
        if matches_in_round == 1:
            break
    return size, rounds


def _link_feeds(matches):
    by_id = {m["id"]: m for m in matches}
    for match in matches:
        for slot in ("a", "b"):
            source = match[f"source_{slot}"]
            if source["type"] in ("winner_of", "loser_of"):
                feeder = by_id[source["match"]]
                key = ("winner_feeds_into" if source["type"] == "winner_of"
                       else "loser_feeds_into")
                feeder[key] = {"match": match["id"], "slot": slot}


def _slot_state(match, slot, by_id, seed_of):
    """(resolved, player) for one slot; player None + resolved = empty."""
    source = match[f"source_{slot}"]
    kind = source["type"]
    if kind == "seed":
        return True, source["player"]
    if kind == "bye":
        return True, None
    feeder = by_id[source["match"]]
    if feeder["status"] in ("complete", "bye"):
        return True, feeder["winner" if kind == "winner_of" else "loser"]
    if feeder["status"] == "void":
        return True, None
    return False, None


def _resolve(bracket):
    """Propagate winners/losers, auto-advance walkovers, set champion."""
    matches = bracket["matches"]
    by_id = {m["id"]: m for m in matches}
    seed_of = bracket["seeds"]
    for _ in range(len(matches) + 2):
        changed = False
        for match in matches:
            if match["status"] in ("complete", "not_needed"):
                continue
            if match.get("conditional"):
                grand = by_id.get("GF")
                if grand is None or grand["status"] != "complete":
                    continue
                # reset is needed only if the losers champion won GF
                if grand["winner"] == grand["player_b"]:
                    match["conditional"] = False
                    changed = True
                else:
                    match["status"] = "not_needed"
                    match["conditional"] = False
                    changed = True
                    continue
            resolved_a, player_a = _slot_state(match, "a", by_id, seed_of)
            resolved_b, player_b = _slot_state(match, "b", by_id, seed_of)
            if resolved_a and resolved_b:
                if player_a and player_b:
                    status, winner, loser = "ready", None, None
                elif player_a or player_b:
                    status = "bye"
                    winner, loser = player_a or player_b, None
                else:
                    status, winner, loser = "void", None, None
            else:
                status, winner, loser = "pending", None, None
            new = (player_a, player_b, status, winner, loser)
            old = (match["player_a"], match["player_b"], match["status"],
                   match["winner"], match["loser"])
            if new != old:
                (match["player_a"], match["player_b"], match["status"],
                 match["winner"], match["loser"]) = new
                match["seed_a"] = seed_of.get(player_a)
                match["seed_b"] = seed_of.get(player_b)
                changed = True
        if not changed:
            break
    bracket["champion"] = _champion(bracket, by_id)
    return bracket


def _champion(bracket, by_id):
    if bracket["player_count"] == 1:
        return bracket["players"][0]
    if bracket["format"] == "single_elimination":
        final = bracket["matches"][-1]
        return final["winner"] if final["status"] == "complete" else None
    if bracket["format"] == "double_elimination":
        reset = by_id.get("GFR")
        if reset is not None and reset["status"] == "complete":
            return reset["winner"]
        grand = by_id["GF"]
        if grand["status"] != "complete":
            return None
        if grand["winner"] == grand["player_a"]:
            return grand["winner"]  # winners champion, still one loss max
        if not bracket["bracket_reset"]:
            return grand["winner"]
        return None  # reset match decides
    return None


def _base_bracket(fmt, entries, seeded):
    return {
        "format": fmt, "seeded": seeded,
        "player_count": len(entries),
        "players": [e["id"] for e in entries],
        "seeds": {e["id"]: e["seed"] for e in entries},
        "matches": [], "champion": None,
    }


def single_elimination(players, seeded=True):
    """Seeded (or draw-order) single-elimination bracket with byes."""
    entries = _normalise_players(players, seeded)
    bracket = _base_bracket("single_elimination", entries, seeded)
    size, rounds = _winners_rounds(entries, seeded, "R")
    bracket["size"] = size
    bracket["rounds"] = [
        {"round": i + 1, "name": matches[0]["round_name"],
         "matches": matches}
        for i, matches in enumerate(rounds)]
    bracket["matches"] = [m for matches in rounds for m in matches]
    _link_feeds(bracket["matches"])
    _resolve(bracket)
    bracket["byes"] = [m["winner"] for m in (rounds[0] if rounds else [])
                       if m["status"] == "bye"]
    return bracket


def double_elimination(players, seeded=True, bracket_reset=True):
    """Double-elimination bracket: winners + losers + grand final.

    ``bracket_reset=True`` adds the conditional reset match the
    losers champion must also win; see module docstring.
    """
    entries = _normalise_players(players, seeded)
    bracket = _base_bracket("double_elimination", entries, seeded)
    bracket["bracket_reset"] = bool(bracket_reset)
    size, winners = _winners_rounds(entries, seeded, "W")
    bracket["size"] = size
    bracket["winners_rounds"] = [
        {"round": i + 1, "name": matches[0]["round_name"],
         "matches": matches}
        for i, matches in enumerate(winners)]
    losers = []
    if len(entries) == 1:
        bracket["losers_rounds"] = []
        bracket["grand_final"] = None
        bracket["reset_match"] = None
        bracket["byes"] = []
        return _resolve(bracket)
    wb_rounds = len(winners)
    if wb_rounds == 1:
        losers_champion_source = _loser_source(winners[0][0])
    else:
        # minor round: winners-bracket round-1 losers meet adjacently
        previous = []
        first = winners[0]
        for index in range(1, len(first) // 2 + 1):
            previous.append(_match(
                f"L1M{index}", "losers", 1, index,
                _loser_source(first[2 * index - 2]),
                _loser_source(first[2 * index - 1]),
                "Losers round 1"))
        losers.append(previous)
        lb_round = 1
        for wb_round in range(2, wb_rounds + 1):
            # major round: drop-ins, reversed to delay rematches
            drop_ins = winners[wb_round - 1]
            lb_round += 1
            major = []
            for index, survivor in enumerate(previous, 1):
                major.append(_match(
                    f"L{lb_round}M{index}", "losers", lb_round, index,
                    _winner_source(survivor),
                    _loser_source(drop_ins[len(drop_ins) - index]),
                    f"Losers round {lb_round}"))
            losers.append(major)
            previous = major
            if wb_round < wb_rounds:
                lb_round += 1
                minor = []
                for index in range(1, len(previous) // 2 + 1):
                    minor.append(_match(
                        f"L{lb_round}M{index}", "losers", lb_round, index,
                        _winner_source(previous[2 * index - 2]),
                        _winner_source(previous[2 * index - 1]),
                        f"Losers round {lb_round}"))
                losers.append(minor)
                previous = minor
        losers_champion_source = _winner_source(previous[0])
    bracket["losers_rounds"] = [
        {"round": i + 1, "name": f"Losers round {i + 1}",
         "matches": matches}
        for i, matches in enumerate(losers)]
    grand = _match("GF", "grand_final", 1, 1,
                   _winner_source(winners[-1][0]),
                   losers_champion_source, "Grand final")
    bracket["grand_final"] = grand
    reset = None
    if bracket_reset:
        reset = _match("GFR", "grand_final", 2, 1,
                       _winner_source(grand), _loser_source(grand),
                       "Grand final reset", conditional=True)
        reset["status"] = "conditional"
    bracket["reset_match"] = reset
    bracket["matches"] = (
        [m for matches in winners for m in matches]
        + [m for matches in losers for m in matches]
        + [grand] + ([reset] if reset else []))
    _link_feeds(bracket["matches"])
    _resolve(bracket)
    bracket["byes"] = [m["winner"] for m in winners[0]
                       if m["status"] == "bye"]
    return bracket


def round_robin(players, legs=1):
    """Berger/circle round-robin table; every pair meets once per leg."""
    if legs not in (1, 2):
        raise TournamentError(f"legs must be 1 or 2, got {legs!r}")
    entries = _normalise_players(players, seeded=True)
    ids = [e["id"] for e in entries]
    count = len(ids)
    if count < 2:
        raise TournamentError("round robin needs at least two players")
    ring = list(range(count + (count % 2)))  # dummy index == count
    rounds = []
    round_number = 0
    for leg in range(1, legs + 1):
        order = list(ring)
        for r in range(len(ring) - 1):
            round_number += 1
            matches, bye = [], None
            for i in range(len(ring) // 2):
                a, b = order[i], order[len(ring) - 1 - i]
                if a == count or b == count:
                    bye = ids[a if b == count else b]
                    continue
                white, black = (a, b) if (a + r) % 2 == 0 else (b, a)
                if leg == 2:
                    white, black = black, white
                matches.append({
                    "id": f"R{round_number}M{len(matches) + 1}",
                    "bracket": "round_robin", "round": round_number,
                    "leg": leg, "index": len(matches) + 1,
                    "white": ids[white], "black": ids[black],
                    "player_a": ids[white], "player_b": ids[black],
                    "seed_a": white + 1, "seed_b": black + 1,
                    "winner": None, "loser": None, "status": "ready",
                })
            rounds.append({"round": round_number, "leg": leg,
                           "name": f"Round {round_number}",
                           "matches": matches, "bye": bye})
            order = [order[0]] + order[2:] + [order[1]]
    return {
        "format": "round_robin", "seeded": True, "legs": legs,
        "player_count": count, "players": ids,
        "seeds": {e["id"]: e["seed"] for e in entries},
        "rounds": rounds,
        "matches": [m for rnd in rounds for m in rnd["matches"]],
        "byes": [rnd["bye"] for rnd in rounds if rnd["bye"]],
        "champion": None,
    }


def generate_bracket(fmt, players, seeded=True, bracket_reset=True,
                     legs=1):
    """Dispatch on a canonical format name (swiss lives in whole.query)."""
    fmt = _FORMAT_ALIASES.get(str(fmt).strip().lower().replace("-", "_")
                              .replace(" ", "_"))
    if fmt is None:
        raise TournamentError(
            f"unknown format; use one of {sorted(_FORMAT_ALIASES)}")
    if fmt == "single_elimination":
        return single_elimination(players, seeded=seeded)
    if fmt == "double_elimination":
        return double_elimination(players, seeded=seeded,
                                  bracket_reset=bracket_reset)
    if fmt == "round_robin":
        return round_robin(players, legs=legs)
    raise TournamentError(
        "swiss has no fixed bracket topology; pair each round with "
        "whole.query.swiss_pairings and order with standings()")


def bracket_matches(bracket, bracket_name=None):
    return [m for m in bracket["matches"]
            if bracket_name is None or m["bracket"] == bracket_name]


def next_matches(bracket):
    """Matches ready to play now (both slots decided, no result yet)."""
    return [m for m in bracket["matches"] if m["status"] == "ready"]


def champion_of(bracket):
    return bracket.get("champion")


def _downstream(bracket, match):
    by_id = {m["id"]: m for m in bracket["matches"]}
    seen, stack = [], [match]
    while stack:
        current = stack.pop()
        for key in ("winner_feeds_into", "loser_feeds_into"):
            feed = current.get(key)
            if feed and feed["match"] not in [m["id"] for m in seen]:
                nxt = by_id[feed["match"]]
                seen.append(nxt)
                stack.append(nxt)
    return seen


def record_result(bracket, match_id, winner):
    """Record/correct a result; winner (and loser) advance at once."""
    by_id = {m["id"]: m for m in bracket["matches"]}
    match = by_id.get(match_id)
    if match is None:
        raise TournamentError(
            f"no match {match_id!r}; ids are {[m['id'] for m in bracket['matches']]}")
    winner = str(winner)
    if match["status"] == "complete" and match["winner"] == winner:
        return bracket
    if match["status"] not in ("ready", "complete"):
        raise TournamentError(
            f"match {match_id} is {match['status']}, not ready; "
            f"slots are {match['player_a']} vs {match['player_b']}")
    if winner not in (match["player_a"], match["player_b"]):
        raise TournamentError(
            f"{winner} is not playing {match_id} "
            f"({match['player_a']} vs {match['player_b']})")
    if match["status"] == "complete":
        played = [m["id"] for m in _downstream(bracket, match)
                  if m["status"] == "complete"]
        if played:
            raise TournamentError(
                f"cannot correct {match_id}: downstream match(es) "
                f"{played} already have results played against the "
                "recorded winner; void those first")
    match["winner"] = winner
    match["loser"] = (match["player_b"] if winner == match["player_a"]
                      else match["player_a"])
    match["status"] = "complete"
    return _resolve(bracket)


def record_results(bracket, results):
    """Record a {match_id: winner} mapping in the order given."""
    for match_id, winner in dict(results).items():
        record_result(bracket, match_id, winner)
    return bracket


# ------------------------------------------------------------- tiebreaks

def _canonical_tiebreak(name):
    key = str(name).strip().lower().replace("-", "_").replace(" ", "_")
    if key not in _TIEBREAK_ALIASES:
        raise TournamentError(
            f"unknown tiebreak {name!r}; use {list(TIEBREAKS)}")
    return _TIEBREAK_ALIASES[key]


def _normalise_results(players, results):
    """(player order, [(a, b, score_a)], [(player, bye points)])."""
    order, seen = [], set()
    if players:
        for entry in _normalise_players(players, seeded=True):
            order.append(entry["id"])
            seen.add(entry["id"])

    def note(pid):
        pid = str(pid)
        if players and pid not in seen:
            raise TournamentError(f"result names undeclared player {pid}")
        if pid not in seen:
            seen.add(pid)
            order.append(pid)
        return pid

    games, byes = [], []
    for result in results or []:
        if not isinstance(result, dict):
            raise TournamentError(f"result {result!r} is not a dict")
        if result.get("bye") or result.get("unplayed"):
            pid = note(result.get("player", result.get("id")))
            byes.append((pid, Fraction(str(result.get("score", 1)))))
            continue
        if "winner" in result and "loser" in result:
            a, b, score = result["winner"], result["loser"], Fraction(1)
        elif "white" in result and "black" in result:
            a, b = result["white"], result["black"]
            raw = result.get("score", result.get("result"))
            score = _score(raw, result)
        elif ("a" in result or "player_a" in result) and \
                ("b" in result or "player_b" in result):
            a = result.get("a", result.get("player_a"))
            b = result.get("b", result.get("player_b"))
            score = _score(result.get("score_a", result.get("score")),
                           result)
        else:
            raise TournamentError(
                f"result {result!r} needs white/black+score, "
                "a/b+score_a, winner/loser, or player+bye")
        a, b = note(a), note(b)
        if a == b:
            raise TournamentError(f"player {a} cannot play themselves")
        games.append((a, b, score))
    return order, games, byes


def _score(raw, result):
    if isinstance(raw, str):
        text = raw.strip().lower().replace(" ", "")
        table = {"1-0": 1, "0-1": 0, "1/2-1/2": Fraction(1, 2),
                 "0.5-0.5": Fraction(1, 2), "draw": Fraction(1, 2),
                 "1": 1, "0": 0, "0.5": Fraction(1, 2)}
        if text not in table:
            raise TournamentError(f"unreadable score {raw!r} in {result!r}")
        return Fraction(table[text])
    if raw is None or isinstance(raw, bool):
        raise TournamentError(f"result {result!r} declares no score")
    score = Fraction(str(raw))
    if score not in (Fraction(0), Fraction(1, 2), Fraction(1)):
        raise TournamentError(
            f"score {raw!r} is not 1, 0.5 or 0 (declare a points "
            "system before using other scores)")
    return score


def _tally(players, results):
    order, games, byes = _normalise_results(players, results)
    table = {pid: {"player": pid, "points": Fraction(0), "wins": 0,
                   "draws": 0, "losses": 0, "byes": 0, "games": 0,
                   "opponents": [], "beaten": [], "drawn": []}
             for pid in order}
    for a, b, score_a in games:
        score_b = 1 - score_a
        for pid, opp, score in ((a, b, score_a), (b, a, score_b)):
            row = table[pid]
            row["points"] += score
            row["games"] += 1
            row["opponents"].append(opp)
            if score == 1:
                row["wins"] += 1
                row["beaten"].append(opp)
            elif score == Fraction(1, 2):
                row["draws"] += 1
                row["drawn"].append(opp)
            else:
                row["losses"] += 1
    for pid, points in byes:
        table[pid]["points"] += points
        table[pid]["byes"] += 1
    for row in table.values():
        opp_points = [table[opp]["points"] for opp in row["opponents"]]
        buchholz = sum(opp_points, Fraction(0))
        row["buchholz"] = buchholz
        row["buchholz_cut_1"] = (buchholz - min(opp_points)
                                 if opp_points else Fraction(0))
        row["sonneborn_berger"] = (
            sum((table[opp]["points"] for opp in row["beaten"]),
                Fraction(0))
            + sum((table[opp]["points"] for opp in row["drawn"]),
                  Fraction(0)) / 2)
    return order, games, table


def compute_tiebreaks(players, results):
    """{player: {points, wins, draws, losses, byes, games, buchholz,
    buchholz_cut_1, sonneborn_berger}} with exact half/quarter points
    as floats. Direct encounter is group-relative; see standings()."""
    order, _games, table = _tally(players, results)
    return {pid: {
        "points": float(table[pid]["points"]),
        "wins": table[pid]["wins"], "draws": table[pid]["draws"],
        "losses": table[pid]["losses"], "byes": table[pid]["byes"],
        "games": table[pid]["games"],
        "buchholz": float(table[pid]["buchholz"]),
        "buchholz_cut_1": float(table[pid]["buchholz_cut_1"]),
        "sonneborn_berger": float(table[pid]["sonneborn_berger"]),
    } for pid in order}


def standings(players, results, tiebreaks=None):
    """Ordered standings rows: points, then the declared tiebreaks.

    ``tiebreaks=None`` uses the LvnChess declaration (Buchholz,
    Sonneborn-Berger, direct encounter, wins); pass ``[]`` for points
    only. Still-equal players share a competition rank and ``tied``.
    """
    sequence = [_canonical_tiebreak(t) for t in
                (DEFAULT_TIEBREAKS if tiebreaks is None else tiebreaks)]
    if len(set(sequence)) != len(sequence):
        raise TournamentError(f"tiebreak sequence repeats: {sequence}")
    order, games, table = _tally(players, results)
    position = {pid: i for i, pid in enumerate(order)}
    direct = {pid: None for pid in order}

    def split(group, key):
        values = {pid: key(pid) for pid in group}
        if len(set(values.values())) == 1:
            return [group]
        groups = {}
        for pid in group:
            groups.setdefault(values[pid], []).append(pid)
        return [groups[value] for value in
                sorted(groups, reverse=True)]

    groups = split(order, lambda pid: table[pid]["points"])
    for tiebreak in sequence:
        refined = []
        for group in groups:
            if len(group) == 1:
                refined.append(group)
            elif tiebreak == "direct_encounter":
                met = {(a, b) for a, b, _s in games} | \
                      {(b, a) for a, b, _s in games}
                complete = all((a, b) in met for a in group
                               for b in group if a != b)
                if not complete:
                    refined.append(group)  # stays tied, declared rule
                    continue
                mini = {pid: Fraction(0) for pid in group}
                for a, b, score_a in games:
                    if a in mini and b in mini:
                        mini[a] += score_a
                        mini[b] += 1 - score_a
                for pid in group:
                    direct[pid] = float(mini[pid])
                refined.extend(split(group, lambda pid: mini[pid]))
            elif tiebreak == "wins":
                refined.extend(split(group,
                                     lambda pid: table[pid]["wins"]))
            else:
                refined.extend(split(group,
                                     lambda pid: table[pid][tiebreak]))
        groups = refined

    rows, rank = [], 1
    for group in groups:
        group = sorted(group, key=lambda pid: position[pid])
        for pid in group:
            row = table[pid]
            rows.append({
                "rank": rank, "player": pid,
                "points": float(row["points"]),
                "wins": row["wins"], "draws": row["draws"],
                "losses": row["losses"], "byes": row["byes"],
                "games": row["games"],
                "tiebreaks": {
                    "buchholz": float(row["buchholz"]),
                    "buchholz_cut_1": float(row["buchholz_cut_1"]),
                    "sonneborn_berger": float(row["sonneborn_berger"]),
                    "direct_encounter": direct[pid],
                    "wins": row["wins"],
                },
                "tied": len(group) > 1,
            })
        rank += len(group)
    return rows


# ------------------------------------------------------------------ prizes

def _standings_groups(standings_input):
    """[[player, ...], ...] tied groups in place order."""
    items = list(standings_input or [])
    if not items:
        raise TournamentError("prize split needs at least one finisher")
    groups = []
    for item in items:
        if isinstance(item, dict):  # a standings() row
            if groups and groups[-1][0] == item.get("rank"):
                groups[-1][1].append(str(item["player"]))
            else:
                groups.append((item.get("rank"), [str(item["player"])]))
        elif isinstance(item, (list, tuple)):
            if not item:
                raise TournamentError("empty tied group in standings")
            groups.append((None, [str(p) for p in item]))
        else:
            groups.append((None, [str(item)]))
    players = [pid for _rank, group in groups for pid in group]
    if len(set(players)) != len(players):
        raise TournamentError(f"duplicate finisher in {players}")
    return [group for _rank, group in groups]


def _percentages(percentages):
    if isinstance(percentages, dict):
        places = sorted(int(place) for place in percentages)
        if places != list(range(1, len(places) + 1)):
            raise TournamentError(
                f"prize places must run 1..n without gaps, got {places}")
        values = [percentages[place] if place in percentages
                  else percentages[str(place)] for place in places]
    else:
        values = list(percentages or [])
    if not values:
        raise TournamentError("declare prize percentages, e.g. [50, 30, 20]")
    exact = []
    for value in values:
        if isinstance(value, bool):
            raise TournamentError(f"prize percentage {value!r} is not a number")
        pct = Fraction(str(value).rstrip("%"))
        if pct < 0:
            raise TournamentError(f"prize percentage {value!r} is negative")
        exact.append(pct)
    if sum(exact) != 100:
        raise TournamentError(
            f"prize percentages sum to {float(sum(exact))}, not 100; "
            "declare the whole pool, the remainder is never invented")
    return exact


def split_prizes(pool_minor, standings_input, percentages, currency=None):
    """Split an integer minor-unit pool by places; ties share places.

    Largest-remainder rounding (module docstring); the shares always
    total ``pool_minor`` exactly.
    """
    if isinstance(pool_minor, bool) or not isinstance(pool_minor, int):
        raise TournamentError(
            f"pool must be integer minor units, got {pool_minor!r}")
    if pool_minor < 0:
        raise TournamentError("prize pool cannot be negative")
    groups = _standings_groups(standings_input)
    exact_pcts = _percentages(percentages)
    finishers = sum(len(group) for group in groups)
    occupied = sum(exact_pcts[:finishers], Fraction(0))
    if occupied != 100:
        raise TournamentError(
            f"{finishers} finisher(s) occupy {float(occupied)}% of the "
            "declared percentages; places beyond the field carry money "
            "nobody won -- declare fewer places or more finishers")
    shares, place = [], 1
    for group in groups:
        combined = sum(exact_pcts[place - 1:place - 1 + len(group)],
                       Fraction(0))
        each_pct = combined / len(group)
        for pid in group:
            exact_amount = Fraction(pool_minor) * each_pct / 100
            shares.append({
                "player": pid, "place": place,
                "places": list(range(place, place + len(group))),
                "tied_with": len(group) - 1,
                "percentage": float(each_pct),
                "amount_minor": exact_amount.numerator
                // exact_amount.denominator,
                "_remainder": exact_amount - (exact_amount.numerator
                                              // exact_amount.denominator),
                "_order": len(shares),
            })
        place += len(group)
    leftover = pool_minor - sum(s["amount_minor"] for s in shares)
    ranked = sorted(shares, key=lambda s: (-s["_remainder"], s["place"],
                                           s["_order"]))
    for share in ranked[:leftover]:
        share["amount_minor"] += 1
    for share in shares:
        del share["_remainder"], share["_order"]
    return {
        "pool_minor": pool_minor, "currency": currency,
        "total_minor": sum(s["amount_minor"] for s in shares),
        "remainder_rule": "largest_remainder",
        "shares": shares,
    }


# ------------------------------------------------------- declaration spec

_SPEC_OPTIONS = ("legs", "rounds", "bracket_reset", "reset",
                 "tiebreaks", "prizes", "prize_split",
                 "prize_percentages")


def _spec_tokens(spec):
    """(tokens, node) from a string, token list, fields dict or node."""
    if isinstance(spec, dict):
        fields = spec.get("fields", spec)
        node = None
        if spec.get("name"):
            node = f"{spec.get('kind', 'logic')}:{spec['name']}"
        tokens = []
        raw = fields.get("bracket", fields.get("format"))
        if raw:
            tokens.extend(token.strip(",")
                          for token in str(raw).split())
        if fields.get("seeding"):
            tokens.append(str(fields["seeding"]))
        if fields.get("tiebreaks"):
            value = fields["tiebreaks"]
            tokens.append("tiebreaks=" + ",".join(
                str(v) for v in value) if isinstance(value, list)
                else f"tiebreaks={value}")
        if fields.get("prize_split") or fields.get("prizes"):
            value = fields.get("prize_split", fields.get("prizes"))
            tokens.append("prizes=" + (",".join(str(v) for v in value)
                                       if isinstance(value, list)
                                       else str(value).replace(" ", "")))
        for key in ("legs", "rounds", "bracket_reset"):
            if fields.get(key) is not None:
                tokens.append(f"{key}={fields[key]}")
        return tokens, node
    if isinstance(spec, (list, tuple)):
        return [str(t) for t in spec], None
    text = str(spec).strip().strip('"').strip("'")
    text = re.sub(r"^bracket\s*:\s*", "", text)
    # commas live inside option values (prizes=50,30,20); strip only
    # stray commas clinging to token ends
    return [token.strip(",") for token in text.split()], None


def parse_bracket_spec(spec, node=None):
    """Parse ``bracket: single_elimination seeded`` style declarations.

    Returns {format, seeding, legs, rounds, bracket_reset, tiebreaks,
    prize_percentages, diagnostics}. Invalid declarations come back
    as W031 diagnostics with repairs, never as a guessed spec.
    """
    tokens, spec_node = _spec_tokens(spec)
    node = node or spec_node
    parsed = {"format": None, "seeding": None, "legs": 1, "rounds": None,
              "bracket_reset": True, "tiebreaks": None,
              "prize_percentages": None, "diagnostics": []}
    diags = parsed["diagnostics"]
    seen_options = set()
    for token in tokens:
        low = token.lower()
        if "=" in token:
            key, _, value = token.partition("=")
            key = key.strip().lower()
            if key not in _SPEC_OPTIONS:
                diags.append(_diag(
                    f"bracket option {key!r} is not known",
                    "an unrecognised option would be silently ignored",
                    f"Use options from {list(_SPEC_OPTIONS)}.", node=node))
                continue
            if key in seen_options:
                diags.append(_diag(
                    f"bracket option {key!r} is declared twice",
                    "two declarations cannot both govern",
                    f"Declare {key}= once.", node=node))
                continue
            seen_options.add(key)
            _apply_option(parsed, key, value, node)
            continue
        canonical = _FORMAT_ALIASES.get(low.replace("-", "_"))
        if canonical:
            if parsed["format"]:
                diags.append(_diag(
                    f"bracket declares two formats: "
                    f"{parsed['format']} and {canonical}",
                    "one tournament section has one topology",
                    "Declare one format per bracket.", node=node))
            else:
                parsed["format"] = canonical
        elif low in ("seeded", "unseeded"):
            if parsed["seeding"]:
                diags.append(_diag(
                    "bracket declares seeding twice",
                    "seeded and unseeded draws pair differently",
                    "Declare seeded or unseeded, once.", node=node))
            else:
                parsed["seeding"] = low
        elif low in ("random", "random_draw", "drawn"):
            diags.append(_diag(
                "random draw is not a deterministic declaration",
                "the bracket could not be reproduced or audited",
                "Draw the order, then declare unseeded with entrants "
                "listed in draw order.", node=node))
        else:
            diags.append(_diag(
                f"bracket token {token!r} is not known",
                "an unrecognised token would be silently ignored",
                "Declare e.g. bracket: \"single_elimination seeded\", "
                "\"double_elimination seeded bracket_reset=true\" or "
                "\"round_robin unseeded legs=1\".", node=node))
    if not parsed["format"]:
        diags.append(_diag(
            "bracket declares no format",
            "pairing topology cannot be guessed",
            "Declare one of single_elimination, double_elimination, "
            "round_robin, swiss.", node=node))
    if parsed["format"] in ("single_elimination", "double_elimination") \
            and not parsed["seeding"]:
        parsed["seeding"] = "seeded"
        diags.append(_diag(
            "bracket declares no seeding; seeded assumed",
            "byes and first-round pairings depend on this choice",
            "Declare seeded or unseeded explicitly.",
            severity="warning", node=node))
    if parsed["seeding"] is None:
        parsed["seeding"] = "unseeded" if parsed["format"] == "round_robin" \
            else "seeded"
    _validate_spec(parsed, node)
    return parsed


def _apply_option(parsed, key, value, node):
    diags = parsed["diagnostics"]
    value = value.strip()
    if key in ("legs", "rounds"):
        try:
            number = int(value)
        except ValueError:
            diags.append(_diag(
                f"bracket {key}={value!r} is not a whole number",
                "the table size cannot be computed",
                f"Declare {key}=1 or {key}=2.", node=node))
            return
        parsed[key] = number
    elif key in ("bracket_reset", "reset"):
        if value.lower() in ("true", "yes", "1"):
            parsed["bracket_reset"] = True
        elif value.lower() in ("false", "no", "0"):
            parsed["bracket_reset"] = False
        else:
            diags.append(_diag(
                f"bracket_reset={value!r} is not true or false",
                "whether the losers champion must win twice is undecided",
                "Declare bracket_reset=true or bracket_reset=false.",
                node=node))
    elif key == "tiebreaks":
        names = [v for v in re.split(r"[,+]", value) if v]
        canonical = []
        for name in names:
            try:
                canonical.append(_canonical_tiebreak(name))
            except TournamentError:
                diags.append(_diag(
                    f"tiebreak {name!r} is not known",
                    "an unchecked tiebreak is prose, not a rule",
                    f"Use tiebreaks from {list(TIEBREAKS)}.", node=node))
        if len(set(canonical)) != len(canonical):
            diags.append(_diag(
                "tiebreak sequence repeats a tiebreak",
                "a repeated tiebreak can never separate anyone twice",
                "Declare each tiebreak once, in order.", node=node))
        parsed["tiebreaks"] = canonical
    elif key in ("prizes", "prize_split", "prize_percentages"):
        try:
            parsed["prize_percentages"] = [
                float(Fraction(part.rstrip("%")))
                for part in value.split(",") if part]
        except (ValueError, ZeroDivisionError):
            diags.append(_diag(
                f"prize percentages {value!r} are not numbers",
                "the pool cannot be split on unreadable percentages",
                "Declare prizes=50,30,20 style percentages.", node=node))
            return
        try:
            _percentages(parsed["prize_percentages"])
        except TournamentError as exc:
            diags.append(_diag(str(exc),
                               "the declared split does not cover the pool",
                               "Make the percentages sum to exactly 100.",
                               node=node))


def _validate_spec(parsed, node):
    diags, fmt = parsed["diagnostics"], parsed["format"]
    if parsed["legs"] not in (1, 2):
        diags.append(_diag(
            f"legs={parsed['legs']} is not supported",
            "only single and double round robin are implemented",
            "Declare legs=1 or legs=2.", node=node))
    if fmt and fmt != "round_robin" and parsed["legs"] != 1:
        diags.append(_diag(
            f"legs= applies to round_robin, not {fmt}",
            "the option would be silently ignored",
            "Remove legs= or declare round_robin.", node=node))
    if fmt and fmt != "double_elimination" and \
            parsed["bracket_reset"] is False:
        diags.append(_diag(
            f"bracket_reset=false applies to double_elimination, "
            f"not {fmt}",
            "the option would be silently ignored",
            "Remove bracket_reset= or declare double_elimination.",
            node=node))
    if fmt in ("single_elimination", "double_elimination") \
            and parsed["rounds"] is not None:
        diags.append(_diag(
            f"rounds= is derived from the field size in {fmt}",
            "a declared round count would contradict the bracket",
            "Remove rounds=; it is log2 of the bracket size.",
            severity="warning", node=node))
    if parsed["rounds"] is not None and parsed["rounds"] < 1:
        diags.append(_diag(
            "rounds= must be at least 1",
            "a tournament with no rounds crowns nobody",
            "Declare rounds=1 or more.", node=node))


def validate_bracket_spec(spec, player_count=None, node=None):
    """W031 diagnostics for a declaration (and field size, if known)."""
    parsed = parse_bracket_spec(spec, node=node)
    diags = list(parsed["diagnostics"])
    if player_count is not None:
        if player_count < 1:
            diags.append(_diag(
                "bracket has no entrants",
                "there is nobody to pair",
                "Enter at least two players before declaring a bracket.",
                node=node))
        elif player_count == 1:
            diags.append(_diag(
                "bracket has one entrant, who is champion by walkover",
                "no match will be played",
                "Confirm the section really has a single entrant.",
                severity="warning", node=node))
        if parsed["prize_percentages"] and \
                len(parsed["prize_percentages"]) > player_count and \
                any(p > 0 for p in
                    parsed["prize_percentages"][player_count:]):
            diags.append(_diag(
                "prize percentages pay places beyond the field",
                "money declared for places nobody can finish in",
                "Declare no more paid places than entrants.",
                node=node))
    return diags


def check_bracket_declaration(node):
    """Checker-shaped W031 diagnostics for a graph node with bracket:."""
    return validate_bracket_spec(node)


def generate_from_spec(spec, players):
    """Build the bracket a declaration describes; refuse on W031 errors."""
    parsed = parse_bracket_spec(spec)
    errors = [d for d in parsed["diagnostics"]
              if d["severity"] == "error"]
    if errors:
        raise TournamentError(
            "bracket declaration refused: "
            + "; ".join(d["message"] for d in errors))
    return generate_bracket(
        parsed["format"], players,
        seeded=parsed["seeding"] == "seeded",
        bracket_reset=parsed["bracket_reset"], legs=parsed["legs"])
