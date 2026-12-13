#!/usr/bin/env python3
"""How much speed can a finer fixed clock recover on the same recorded probes?"""

from argparse import ArgumentParser
from collections import Counter
import csv
from dataclasses import dataclass
from functools import lru_cache
import json
from statistics import mean

import clock
from pulse import HERE, floor, load
from observe import require

ORIGINAL = (*clock.SELECT, 38)
DENSE = tuple(range(6, 39))


@dataclass(frozen=True)
class Sample:
    cap: int
    path_limit: int
    need: int
    baseline: int

    def choose(self, periods):
        return next(t for t in periods if t >= self.need)

    def utilization(self, t):
        ceiling = min(self.cap, clock.BITS / self.path_limit)
        return min(self.cap, clock.BITS / t) / ceiling

    def excess(self, t):
        return clock.BITS / (t * self.cap)


def samples(path, long):
    checked = load(path, long)
    with path.open(newline="") as src:
        it = csv.reader(src)
        next(it)
        for i, (row, (_, _, initial, _, original, _)) in enumerate(zip(it, checked, strict=True)):
            if not initial:
                continue
            probes = list(map(int, row[5:11]))
            tx = [int(x) for x in row[12:22] if x]
            rx = [int(x) for x in row[22:32] if x]
            estimate = floor(tx, rx, initial, brake=True)
            peak = max(probes[2:])
            jitter = peak - min(probes[2:])
            lead = 8 + min(6, (jitter + 7) // 8)
            path_limit = next((t for t in DENSE if peak + jitter +
                               (t if t <= 10 else min(lead, t - 1)) <= 21 * t), 38)
            # Keep the six-probe decision unchanged. Require an authenticated
            # spacing sample to select any newly available period.
            need = initial if estimate is None else min(38, max(estimate, path_limit))
            case = Sample(int(row[3]), path_limit, need, original)
            require(case.choose(ORIGINAL) == original, "baseline mismatch")
            yield i, case


def optimize(train, count, include=()):
    """Partition ordered minimum periods into buckets by dynamic programming.

    The first legal millisecond maps to the bucket's upper edge. Keep 6
    and 38 ms, and optionally all existing edges. Minimize lost nominal
    capacity plus extra cost for overshooting an injected link limit.
    """
    @lru_cache(maxsize=None)
    def cost(left, right):
        if any(left < p < right for p in include):
            return float("inf")
        return sum(1 - case.utilization(right) + 10 * max(0, case.excess(right) - 1)
                   for case in train if left < case.need <= right)

    @lru_cache(maxsize=None)
    def best(last, n):
        if n == 1:
            return (0, (6,)) if last == 6 else (float("inf"), ())
        choices = []
        for prior in range(6, last):
            c, p = best(prior, n - 1)
            choices.append((c + cost(prior, last), p + (last,)))
        return min(choices, default=(float("inf"), ()))

    _, bins = best(38, count)
    require(len(bins) == count and set(include) <= set(bins), "no valid grid")
    return bins


def compare(cases, periods):
    pairs = [(r, r.choose(periods)) for r in cases]
    return {
        "admitted": len(pairs),
        "faster": sum(t < r.baseline for r, t in pairs),
        "slower": sum(t > r.baseline for r, t in pairs),
        "period_counts_ms": {str(k): v for k, v in sorted(Counter(t for _, t in pairs).items())},
        "mean_nominal_rate_ratio": round(mean(r.baseline / t for r, t in pairs), 4),
        "mean_capped_percent": round(100 * mean(r.utilization(t) for r, t in pairs), 3),
        "over_110_percent": sum(r.excess(t) > 1.10 for r, t in pairs),
        "new_over_110_percent": sum(r.excess(t) > 1.10 >= r.excess(r.baseline) for r, t in pairs),
        "new_over_125_percent": sum(r.excess(t) > 1.25 >= r.excess(r.baseline) for r, t in pairs),
    }


def evaluate():
    train, short, long = [], [], []
    for name, split, dest in (("pulse", 252, short), ("long-clock", 126, long)):
        for i, case in samples(HERE / (name + ".csv"), name == "long-clock"):
            (train if i < split else dest).append(case)
    rules = {
        "original": ORIGINAL, "same_count": optimize(train, 11),
        "two_more": optimize(train, 13, ORIGINAL), "five_more": optimize(train, 16, ORIGINAL),
        "front": tuple(sorted((*ORIGINAL, 7, 9))), "dense": DENSE,
    }
    return {name: {"periods": list(grid), "development": compare(train, grid),
                   "short": compare(short, grid), "long": compare(long, grid)}
            for name, grid in rules.items()}


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    report = evaluate()
    if args.check:
        require(report == json.loads((HERE / "periods.json").read_bytes()), "period replay changed")
    print(json.dumps(report, indent=2))
