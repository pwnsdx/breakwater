#!/usr/bin/env python3
"""Replay six-probe rate selection from stock, encrypted, rate-limited paths."""

import argparse
from collections import Counter
import csv
from hashlib import sha256
import json
from pathlib import Path
from random import Random
from statistics import mean
import subprocess
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
LIMITS = (350, 550, 800, 1100, 1500, 2200, 8000)
PATHS = ((18, 1), (36, 3), (50, 8), (75, 12), (90, 5), (176, 6))
LEGS = ("both", "up", "down")
SELECT = (6, 8, 10, 12, 14, 16, 19, 22, 26, 32)
SPLIT = 252
BITS = (1152 + 40 + 56) * 8


def design():
    cases = [(d, j, c, leg) for _ in range(3) for d, j in PATHS for c in LIMITS for leg in LEGS]
    Random(81832).shuffle(cases)
    return cases


def hints(xs):
    w, z, a, b, c, d = xs
    # Positive contributions from matched directional pairs, rounded up.
    up = max(c - a, 0) + max(d - b, 0)
    down = max(a - b, 0) + max(c - d, 0)
    selected = 5 * ((max(up, down) + 1) // 2) / 4

    def signed(large, small):
        return 5 * max(0, large - b + abs(small - a)) / 8

    return {
        "no_size_hint": 0, "chosen": selected, "signed_pairs": signed(c, d),
        "include_warmup": signed((3 * c + w) / 4, (3 * d + z) / 4),
    }


def interval(xs, floor, slots=24):
    high = max(xs[2:])
    jitter = high - min(xs[2:])
    lead = 8 + min(6, (jitter + 7) // 8)
    if max(xs) >= 900 or high + jitter + lead > 342:
        return 0
    for t in SELECT:
        preparation = t if t <= 10 else min(lead, t - 1)
        if t >= floor and high + jitter + preparation <= (slots - 3) * t:
            return t
    return 38


def load(path):
    with path.open(encoding="ascii") as f:
        rows = csv.reader(f)
        header = next(rows)
        if header != ["id", "base_ms", "jitter_ms", "cap_kbit_s", "cap_direction",
                      "warm_large", "warm_small", "short_large", "short_small",
                      "full_large", "full_small", "pilot_ms"]:
            raise ValueError("unexpected calibration fields")
        for i, (row, condition) in enumerate(zip(rows, design(), strict=True)):
            d, j, c = map(int, row[1:4])
            if i != int(row[0]) or (d, j, c, row[4]) != condition:
                raise ValueError("unexpected link")
            xs = list(map(int, row[5:11]))
            if len(row) != 12 or min(xs) < 0:
                raise ValueError("invalid round trips")
            if interval(xs, hints(xs)["chosen"], 16) != int(row[11]):
                raise ValueError("recorded pilot period differs from replay")
            yield c, xs


def report(rows):
    # This compares a nominal large packet in each direction with the
    # configured bottleneck. ACKs, losses, and late wakes are not modeled.
    results = {}
    for mode in hints([0] * 6):
        periods, coverage, excess = [], [], []
        for cap, xs in rows:
            tick = interval(xs, hints(xs)[mode])
            if tick:
                periods.append(tick)
                target = BITS / tick
                oracle = min(cap, BITS / interval(xs, 0))
                coverage.append(min(target, cap) / oracle)
                excess.append(target / cap)
        results[mode] = {
            "admitted": len(periods),
            "period_counts_ms": {str(k): v for k, v in sorted(Counter(periods).items())},
            "mean_share_of_capped_ceiling_percent": round(100 * mean(coverage), 2),
            "below_75_percent_of_ceiling": sum(x < 0.75 for x in coverage),
            "over_110_percent_of_cap": sum(x > 1.10 for x in excess),
            "over_150_percent_of_cap": sum(x > 1.50 for x in excess),
        }
    return results


def evaluate(path):
    rows = list(load(path))
    return {
        "sha256": sha256(path.read_bytes()).hexdigest(),
        "attempts": len(rows), "development_count": SPLIT,
        "development": report(rows[:SPLIT]), "holdout": report(rows[SPLIT:]),
    }


def compiled(selector, root=None):
    """Run a local selector against the Rust library without network or Cargo."""
    core = (root or HERE.parents[1]) / "rust/core/src/lib.rs"
    with TemporaryDirectory() as work:
        lib = Path(work) / "libbreakwater_core.rlib"
        exe = Path(work) / "check_clock"
        subprocess.run(["rustc", "--edition=2024", "--crate-name", "breakwater_core",
                        "--crate-type=rlib", core, "-o", lib], check=True)
        subprocess.run(["rustc", "--edition=2024", HERE / selector,
                        "--extern", f"breakwater_core={lib}", "-o", exe], check=True)
        return subprocess.check_output([exe], text=True).splitlines()


def check_rust(path):
    actual = compiled("check_clock.rs")
    for i, ((_, xs), t) in enumerate(zip(load(path), actual, strict=True)):
        if interval(xs, hints(xs)["chosen"]) != int(t):
            raise ValueError(f"Rust clock mismatch on calibration {i}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--rust", action="store_true", help="cross-check with rustc")
    args = parser.parse_args()
    if args.rust:
        check_rust(HERE / "clock.csv")
    result = evaluate(HERE / "clock.csv")
    if args.check and result != json.loads((HERE / "clock.json").read_text()):
        raise ValueError("rate replay mismatch")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
