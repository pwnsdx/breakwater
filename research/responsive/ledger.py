#!/usr/bin/env python3
"""Check an integer abstraction of the responsive ledger with optional Z3.

The transition formulas model successful paced preparations, validated IP
records and in-order feedback. They exclude timers, packet authentication,
the OS and overflow. This is separate from tests of the Rust implementation.
"""

from argparse import ArgumentParser
import json
from pathlib import Path

import z3

Q = 1152
WINDOW = 24
POSITIONS = WINDOW + 8
WATER = Q * (WINDOW + 4)
PREVIEW = Q * (WINDOW - 1)
MAX = Q * 16
MIN = 128
HERE = Path(__file__).resolve().parent


def low(x, y):
    return z3.If(x < y, x, y)


def high(x, y):
    return z3.If(x > y, x, y)


def positive(x):
    return high(x, 0)


def between(lo, value, hi):
    return z3.And(lo <= value, value <= hi)


def valid(n, p, a, e, b):
    """n receipts, p pending bytes, a waiting IP, e reserved, b settled."""
    return z3.And(between(0, n, POSITIONS), between(MIN * n, p, Q * n),
                  p + (POSITIONS - n) * Q >= WATER,
                  between(0, e, low(a, PREVIEW)), between(-Q, b, MAX),
                  b + a - e <= MAX)


def check():
    results = []

    def prove(name, assumptions, conclusion):
        # A contradictory guard could otherwise make a theorem vacuous.
        solver = z3.SolverFor("QF_LIA")
        solver.add(assumptions)
        if solver.check() != z3.sat:
            raise ValueError(f"{name} has no confirmed input")
        solver.add(z3.Not(conclusion))
        verdict = solver.check()
        if verdict != z3.unsat:
            witness = str(solver.model()) if verdict == z3.sat else "inconclusive"
            raise ValueError(f"{name}: {witness}")
        results.append(name)

    n, p, a, e, b = z3.Ints("count pending waiting reserved balance")
    legal = valid(n, p, a, e, b)
    prove("initial state", True, valid(0, 0, 0, 0, Q))
    prove("full list supplies the watermark", z3.And(legal, n == POSITIONS), p >= WATER)
    prove("full priming request", z3.And(legal, n < POSITIONS), valid(n + 1, p + Q, a, e, b))
    prove("replace the last receipt", z3.And(legal, n == 0), valid(1, Q, a, e, b))

    # From the idle opening onward. Service can enable the allowance at
    # any preparation in this model, a superset of the legal schedules.
    old = z3.Bool("head_eligible")
    relief = z3.If(old, Q, 0)
    available = positive(low(a, PREVIEW) - e)
    forecast = b + available
    supplied = p >= WATER
    skip = z3.Or(supplied, n == POSITIONS, forecast + relief >= Q)
    floor = high(MIN, WATER - p - (POSITIONS - n - 1) * Q)
    target = z3.If(skip, 0, low(Q, high(floor, Q - forecast)))
    displaced = Q - target
    reserve = low(available, positive(displaced - positive(b)))
    room = z3.If(supplied, b, b + relief)
    debit = low(displaced - reserve, positive(room))
    count = n + z3.If(skip, 0, 1)
    guard = z3.And(legal, n > 0)

    prove("a free position can meet the size floor", z3.And(guard, n < POSITIONS), floor <= Q)
    prove("one preparation preserves every bound", guard,
          z3.And(count > 0, valid(count, p + target, a, e + reserve, b - debit)))
    prove("a positive request fits one position", z3.And(guard, z3.Not(skip)),
          between(MIN, target, Q))
    prove("ordinary displacement is fully paid", z3.And(guard, z3.Not(supplied)),
          debit + reserve == displaced)
    prove("a supplied queue incurs no new debt", z3.And(guard, supplied),
          z3.And(skip, b - debit >= low(0, b), debit + reserve <= displaced))
    prove("deeper debt requires a full substitution", z3.And(guard, b - debit < low(0, b)),
          z3.And(old, skip, z3.Not(supplied)))
    prove("no negative or repeated reservation", guard,
          z3.And(between(0, reserve, available), between(0, debit, displaced - reserve),
                 b - debit + a - (e + reserve) == b + a - e - (debit + reserve)))

    # check_return stops before queue insertion if the unspent portion
    # could put settlement above the upper limit.
    size = z3.Int("record")
    append = z3.And(legal, between(26, size, 65537), a + size <= MAX - b + e)
    prove("checked IP enters the waiting prefix", append, valid(n, p, a + size, e, b))
    retire = z3.And(legal, between(26, size, a))
    use = low(size, e)
    balance = b + size - use
    prove("IP retirement preserves every bound", retire,
          valid(n, p, a - size, e - use, balance))
    prove("IP retirement conserves unspent credit", retire,
          z3.And(balance + a - size - (e - use) == b + a - e, size == use + (balance - b)))
    cover = z3.And(legal, n > 0, between(MIN, size, Q),
                   between(MIN * (n - 1), p - size, Q * (n - 1)))
    prove("matching cover retirement preserves every bound", cover,
          valid(n - 1, p - size, a, e, b))

    # Byte method. Verified bytes lie either behind the read head or
    # inside the prefix already passed to the authenticated decoder.
    consumed, drained, future_ip, future_cover, prefix = z3.Ints(
        "consumed_verified drained future_ip future_cover prefix")
    partition = z3.And(between(0, consumed, drained), between(0, future_ip, a),
                       future_cover >= 0, future_cover + future_ip <= prefix)
    verified = consumed + future_ip + future_cover
    by_bytes = positive(low(positive(verified - drained), prefix) - a)
    prove("verified minus all drained bytes is conservative", partition, by_bytes <= future_cover)

    # Length method. Every fully counted cover frame contributes Q. On
    # consuming its first header byte, charge one. From byte two onward
    # charge the entire frame. FIFO permits only one split header.
    eaten = z3.Int("eaten")
    billed = z3.If(eaten >= 2, Q, z3.If(eaten == 1, 1, 0))
    prove("full cover frame is never undercharged", between(0, eaten, Q), billed >= eaten)
    prove("a retired full IP can cancel its own debit", eaten == Q, billed - Q == 0)
    # Summing the local inequalities gives bill + split >= past_full.
    # Other header debits can only increase the left side.
    past_full, future_full, bill, split = z3.Ints("past_full future_full bill split")
    lengths = z3.And(partition, between(0, future_full, future_cover),
                     past_full >= 0, bill >= 0, between(0, split, 1), bill + split >= past_full)
    by_length = low(positive(past_full + future_full - bill - split), prefix)
    proved = high(by_length, by_bytes)
    prove("overlapping lower bounds can be combined by maximum", lengths,
          between(0, proved, future_cover))
    base = low(PREVIEW, e + positive(14 * Q - b))
    extension = low(PREVIEW, base + proved)
    prove("extended preview stays within its byte budget", z3.And(legal, lengths),
          z3.And(between(base, extension, PREVIEW), extension - future_cover <= base))
    return {"logic": "QF_LIA", "nonempty_antecedents": len(results), "unsatisfiable_negations": results}


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    output = check()
    if args.check and output != json.loads((HERE / "ledger.json").read_bytes()):
        raise SystemExit("Ledger result differs")
    print(json.dumps(output, indent=2))
