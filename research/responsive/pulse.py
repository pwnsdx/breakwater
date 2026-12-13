#!/usr/bin/env python3
"""Replay the clock from authenticated pre-admission traffic only."""

import argparse
from collections import Counter
import csv
from hashlib import sha256
from itertools import pairwise
import json
from pathlib import Path
from random import Random
from statistics import mean

import clock

HERE = Path(__file__).resolve().parent
SPLIT = 252
N = 10


def design(long=False):
    paths = ((164, 4), (184, 6), (205, 4), (225, 7), (250, 4), (275, 3), (292, 2)) if long else clock.PATHS
    caps = (350, 450, 550, 750, 1200, 3500) if long else clock.LIMITS
    for batch in range(3 if long else 4):
        cases = [(d, j, c, leg) for d, j in paths for c in caps for leg in clock.LEGS]
        Random((346144 if long else 838802) + batch).shuffle(cases)
        yield from cases


def floor(tx, rx, initial, brake=False):
    n = len(rx)
    if (not (6 if brake else N) <= n <= N or len(tx) != N
            or any(v < u + 6 for u, v in pairwise(tx[:n]))
            or any(v < u for u, v in pairwise(rx)) or any(r < t for r, t in zip(rx, tx[:n], strict=True))):
        return None
    gaps = [(max(tx[j] - tx[i], rx[j] - rx[i]), j - i)
            for i in range(n) for j in range(i + 3, n)]
    if n == N and initial == 6 and sum(2 * gap <= 15 * steps for gap, steps in gaps) > len(gaps) // 2:
        return 6
    slopes = sorted((gap + steps - 1) // steps for gap, steps in gaps)
    return max(7 if n == N else initial, slopes[len(slopes) // 2])


def decode(fields, case_id, condition, long=False):
    link = (*map(int, fields[1:4]), fields[4])
    if len(fields) != 33 or int(fields[0]) != case_id or condition != link:
        raise ValueError(f"unexpected condition at {case_id}")
    probes = list(map(int, fields[5:11]))
    initial = clock.interval(probes, clock.hints(probes)["chosen"])
    if min(probes) < 0 or int(fields[11]) != initial:
        raise ValueError(f"incorrect initial clock at {case_id}")
    tx = [int(x) for x in fields[12:22] if x]
    rx = [int(x) for x in fields[22:32] if x]
    if (initial and (len(tx) != N or tx[0] != 0)) or (not initial and (tx or rx)):
        raise ValueError("unexpected train after calibration")
    if any(fields[22 + len(rx):32]) or rx != sorted(rx):
        raise ValueError("invalid arrival prefix")
    estimate = floor(tx, rx, initial, True)
    if len(rx) >= 6 and estimate is None:
        raise ValueError("inconsistent completed train")
    chosen = initial if estimate is None else clock.interval(probes, estimate)
    full = chosen if len(rx) == N else initial
    # The first development sweep used 12 transmitted slots, of which
    # only 10 are replayed. The long-link holdout tested shorter prefixes.
    reported = chosen if long and case_id >= 126 else full
    expected = str(reported) if (long or case_id >= SPLIT) and initial else ""
    if fields[32] != expected:
        raise ValueError(f"incorrect observed choice at {case_id}")
    return link[2], clock.interval(probes, 0), initial, full, chosen, len(rx)


def load(path, long=False):
    with path.open(encoding="ascii") as f:
        rows = csv.reader(f)
        names = ["id", "rtt_ms", "jitter_ms", "cap_kbit_s", "cap_direction",
                 *[f"probe{i+1}_ms" for i in range(6)], "six_ms",
                 *[f"tx{i+1}_ms" for i in range(N)], *[f"rx{i+1}_ms" for i in range(N)],
                 "measured_ms"]
        if next(rows) != names:
            raise ValueError("unexpected train fields")
        return [decode(row, i, cond, long) for i, (row, cond) in enumerate(zip(rows, design(long), strict=True))]


def report(rows):
    admitted = [r for r in rows if r[2]]
    result = {"attempts": len(rows), "admitted": len(admitted),
              "full_train": sum(r[-1] == N for r in admitted),
              "brake_changed": sum(r[3] < r[4] for r in admitted)}
    # Compare nominal symmetric full packets against the rate-limited link.
    # This is not application throughput. The observer sees additional ACKs.
    for index, name in [(2, "six_probes"), (3, "train"), (4, "brake")]:
        ratios, shares, periods = [], [], []
        for row in admitted:
            cap, shortest, period = row[0], row[1], row[index]
            rate = clock.BITS / period
            ceiling = min(cap, clock.BITS / shortest)
            ratios.append(rate / cap)
            shares.append(min(cap, rate) / ceiling)
            periods.append(period)
        result[name] = {
            "period_counts_ms": {str(k): v for k, v in sorted(Counter(periods).items())},
            "mean_share_of_capped_ceiling_percent": round(100 * mean(shares), 2),
            "below_75_percent_of_ceiling": sum(x < .75 for x in shares),
            "over_110_percent_of_cap": sum(x > 1.10 for x in ratios),
            "over_150_percent_of_cap": sum(x > 1.50 for x in ratios),
            "over_150_without_full_train": sum(x > 1.50 and r[-1] < N
                                               for x, r in zip(ratios, admitted, strict=True)),
        }
    return result


def evaluate(path, long=False):
    rows = load(path, long)
    split = 126 if long else SPLIT
    return {"sha256": sha256(path.read_bytes()).hexdigest(),
            "development": report(rows[:split]), "holdout": report(rows[split:])}


def check_rust(root=None):
    observed = clock.compiled("check_pulse.rs", root)
    rows = load(HERE / "pulse.csv") + load(HERE / "long-clock.csv", True)
    for i, (row, line) in enumerate(zip(rows, observed, strict=True)):
        if tuple(map(int, line.split())) != row[2:5]:
            raise ValueError(f"Rust selector mismatch at {i}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--rust", action="store_true", help="cross-check with rustc")
    parser.add_argument("--long", action="store_true", help="long-delay replication")
    args = parser.parse_args()
    path = HERE / ("long-clock.csv" if args.long else "pulse.csv")
    if args.rust:
        check_rust()
    result = evaluate(path, args.long)
    if args.check and result != json.loads(path.with_suffix(".json").read_text()):
        raise ValueError("train replay mismatch")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
