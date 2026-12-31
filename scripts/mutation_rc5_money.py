#!/usr/bin/env python3
"""Mutation spot-checks on whole/money.py (rc5 lane 6 quality).

Each mutant is one exact string replacement in whole/money.py,
asserted to match exactly once. Mutants are applied only inside a
throwaway copy of the tree under the system temp dir; the real tree
is never mutated. A mutant is *killed* when the chosen test suites
fail against it, *survived* when they still pass.

Usage (from the repo root):

    python3 scripts/mutation_rc5_money.py                 # rc5 money tests
    python3 scripts/mutation_rc5_money.py --with-quality  # + rc5 quality tests
    python3 scripts/mutation_rc5_money.py --only M05,M17

Exit code 0 when every selected mutant is killed, 1 on any survivor,
2 when the unmutated baseline itself fails in the copy.
Stdlib only, local only, no network.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

# (id, description, old, new) -- old must occur exactly once.
MUTANTS = [
    ("M01", "ledger: drop distinct-account check",
     "elif str(debit_acct) == str(credit_acct):",
     "elif False:"),
    ("M02", "ledger: balance comparison flipped (!= to ==)",
     "elif debit != credit:",
     "elif debit == credit:"),
    ("M03", "ledger: zero amounts allowed (<=0 to <0)",
     "elif debit <= 0 or credit <= 0:",
     "elif debit < 0 or credit < 0:"),
    ("M04", "ledger: missing-account check or->and",
     'if debit_acct in (None, "") or credit_acct in (None, ""):',
     'if debit_acct in (None, "") and credit_acct in (None, ""):'),
    ("M05", "split: largest-remainder leftover off by one",
     "for i in order[:leftover]:",
     "for i in order[:leftover - 1]:"),
    ("M06", "split: largest-remainder order inverted (smallest first)",
     "key=lambda i: (-shares[i][1], -shares[i][2], i))",
     "key=lambda i: (shares[i][1], -shares[i][2], i))"),
    ("M07", "split: remainder tie-break percent inverted",
     "key=lambda i: (-shares[i][1], -shares[i][2], i))",
     "key=lambda i: (-shares[i][1], shares[i][2], i))"),
    ("M08", "minor_units: bool accepted as amount",
     "if isinstance(value, bool) or value is None:",
     "if value is None:"),
    ("M09", "minor_units: fractional float truncated, not refused",
     "return int(value) if value.is_integer() and abs(value) < 2 ** 53 \\\n"
     "            else None",
     "return int(value)"),
    ("M10", "minor_units: negative digit-string rejected",
     'if re.fullmatch(r"-?\\d+", text):',
     'if re.fullmatch(r"\\d+", text):'),
    ("M11", "escrow: release bound > to >= (full release refused)",
     "elif amount > remaining:",
     "elif amount >= remaining:"),
    ("M12", "escrow: remaining = held + released (sign flip)",
     "remaining = held - released",
     "remaining = held + released"),
    ("M13", "escrow: release_from membership flipped",
     'if str(status) not in rule["release_from"]:',
     'if str(status) in rule["release_from"]:'),
    ("M14", "escrow: zero release amount allowed (<=0 to <0)",
     "if amount is None or amount <= 0:",
     "if amount is None or amount < 0:"),
    ("M15", "split: supplied-part comparison flipped (!= to ==)",
     "if supplied != expected:",
     "if supplied == expected:"),
    ("M16", "split: zero total allowed (<=0 to <0)",
     "if total is None or total <= 0:",
     "if total is None or total < 0:"),
    ("M17", "rotation: membership order inverted",
     "order = [name for _, name in sorted(positioned)]",
     "order = [name for _, name in sorted(positioned, reverse=True)]"),
    ("M18", "rotation: next-recipient search flipped (not in paid)",
     "if name not in paid), None)",
     "if name in paid), None)"),
    ("M19", "rotation: void payout consumes the turn",
     '"void", "cancelled", "canceled", "archived",',
     '"cancelled", "canceled", "archived",'),
    ("M20", "rotation: duplicate-position check dropped",
     "if position in seen_positions:",
     "if False:"),
    ("M21", "rotation: unknown-paid-recipient check dropped",
     "if unknown_paid:",
     "if False:"),
    ("M22", "deposit: threshold >= weakened to > (exact deposit refused)",
     "elif recorded < required:",
     "elif recorded <= required:"),
    ("M23", "deposit: accepted-states filter dropped",
     '            accepted = rule.get("accepted") or []\n'
     '            status_field = rule.get("status_field", "status")',
     '            accepted = []\n'
     '            status_field = rule.get("status_field", "status")'),
    ("M24", "deposit: zero-amount deposit treated as corrupt",
     "if amount is None or amount < 0:",
     "if amount is None or amount <= 0:"),
    ("M25", "checker W041: split sum !=100 weakened to >100",
     "if total_bp != 10000:",
     "if total_bp > 10000:"),
    ("M26", "checker W040: release_from covers-all >= weakened to >",
     'elif set(rule["release_from"]) >= set(lifecycle):',
     'elif set(rule["release_from"]) > set(lifecycle):'),
    ("M27", "parser: unknown money keys silently accepted",
     'unknown = set(rule) - _ALLOWED[kind] - {"kind"}',
     "unknown = set()"),
    ("M28", "checker W042: order-source exclusivity flipped (== to !=)",
     "if has_order == has_members:",
     "if has_order != has_members:"),
]

IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", "dist",
                                "release", ".git")


def run_suites(tree, suites):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1",
               PYTHONPATH=tree)
    proc = subprocess.run(
        [sys.executable, "-B", "-m", "unittest", *suites],
        cwd=tree, env=env, capture_output=True, text=True, timeout=300)
    tail = (proc.stdout + proc.stderr).strip().splitlines()
    return proc.returncode, tail[-3:] if tail else []


def main(argv=None):
    parser = argparse.ArgumentParser(prog="mutation_rc5_money")
    parser.add_argument("--with-quality", action="store_true",
                        help="also run tests.test_rc5_quality")
    parser.add_argument("--only", default="",
                        help="comma-separated mutant ids, e.g. M05,M17")
    parser.add_argument("--json", action="store_true",
                        help="print a JSON summary as the last line")
    args = parser.parse_args(argv)

    suites = ["tests.test_rc5_money"]
    if args.with_quality:
        suites.append("tests.test_rc5_quality")
    selected = [m for m in MUTANTS
                if not args.only or m[0] in args.only.split(",")]
    if not selected:
        print("no mutants selected")
        return 2

    source = open(os.path.join(ROOT, "whole", "money.py"),
                  encoding="utf-8").read()
    for mid, _desc, old, _new in selected:
        count = source.count(old)
        if count != 1:
            print(f"{mid}: pattern matches {count} times, expected 1; "
                  "money.py has drifted from the mutant table")
            return 2

    results = []
    with tempfile.TemporaryDirectory(prefix="whole-mutation-") as tmp:
        tree = os.path.join(tmp, "tree")
        shutil.copytree(ROOT, tree, ignore=IGNORE)
        money_path = os.path.join(tree, "whole", "money.py")
        code, tail = run_suites(tree, suites)
        print(f"baseline (unmutated copy): exit {code} "
              f"({' | '.join(tail)})")
        if code != 0:
            print("baseline fails; mutation results would be meaningless")
            return 2
        for mid, desc, old, new in selected:
            with open(money_path, "w", encoding="utf-8") as f:
                f.write(source.replace(old, new, 1))
            try:
                code, _tail = run_suites(tree, suites)
            finally:
                with open(money_path, "w", encoding="utf-8") as f:
                    f.write(source)
            killed = code != 0
            results.append({"id": mid, "description": desc,
                            "killed": killed})
            print(f"{mid} {'killed  ' if killed else 'SURVIVED'}  {desc}")
    killed = sum(1 for r in results if r["killed"])
    print(f"score: {killed}/{len(results)} killed by "
          f"{' + '.join(suites)}")
    if args.json:
        print(json.dumps({"suites": suites, "killed": killed,
                          "total": len(results), "results": results}))
    return 0 if killed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
