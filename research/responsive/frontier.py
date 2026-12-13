#!/usr/bin/env python3
"""Replay return-pressure experiments with steady and interrupted UDP trains."""

from argparse import ArgumentParser
import csv
from hashlib import sha256
import json
import re
from statistics import median

from observe import require
from twins import HERE, workload

CASES = ((90, 600), (145, 375), (47, 900), (65, 810), (77, 800), (32, 1180),
         (54, 1090), (120, 500))
FIELDS = ("arm", "case", "one_way_ms", "kbit", "group", "interrupted", "packets",
          "idle_digest", "busy_digest", "p95_ms")
BASELINE = "4x32x112x0x0x0x0x84x0x0"
BOUND = "4x32x112x112x0x0x0x84x0x0"


def design():
    yield BASELINE
    yield BOUND
    for mode in (1, 3):
        for start, slew in ((54, 0), (40, 3), (32, 5)):
            for amount in (4, 8, 16, 24, 32, 40):
                for repayment in ((0, 64, 256) if amount >= 8 else (0, 64)):
                    yield f"4x32x112x112x{amount}x{start}x{mode}x84x{slew}x{repayment}"
    for amount in (4, 6, 8):
        for start in (48, 56, 60, 64, 68, 72, 76):
            for slew in (0, 3, 6):
                yield f"4x32x112x112x{amount}x{start}x1x84x{slew}x0"
    for amount in (1, 2, 3, 5, 7, 9, 10, 11, 12):
        for start in (56, 68):
            yield f"4x32x112x112x{amount}x{start}x1x84x0x0"


def sessions():
    for delay, rate in CASES:
        for group in (1, 4):
            for interrupted in (0, 1):
                count = sum(1 for time, _ in workload(rate, group) if not interrupted or
                            time < 4700 or 6900 <= time < 7600 or 9750 <= time < 10400)
                yield delay, rate, group, interrupted, count


def summarize(arm, base):
    result = {}
    for n, label in enumerate(("continuous", "interrupted")):
        subset = sorted(k for k in arm if k % 2 == n and arm[k])
        exact = [k for k in subset if arm[k][1]]
        paired = [k for k in subset if base[k]]
        result[label] = {
            "completed": len(subset), "exact": len(exact),
            "different_cases": [k for k in subset if k not in exact],
            "matched": len(paired),
            "paired_tail_ratio": round(median(arm[k][0] / base[k][0] for k in paired), 4)
            if paired else None,
        }
    return result


def evaluate(path):
    trials = {name: {} for name in design()}
    specs = list(sessions())
    idle = {}
    with path.open() as stream:
        for row in csv.DictReader(stream):
            require(tuple(row) == FIELDS and row["arm"] in trials, "invalid pressure trial")
            group, i = trials[row["arm"]], int(row["case"])
            require(i in range(len(specs)) and i not in group, "unexpected pressure case")
            require(tuple(int(row[k]) for k in FIELDS[2:7]) == specs[i], "workload mismatch")
            digest, active = row["idle_digest"], row["busy_digest"]
            require(re.fullmatch("[0-9a-f]{64}", digest) and idle.setdefault(i, digest) == digest,
                    "invalid or inconsistent idle twin")
            group[i] = None
            if row["p95_ms"]:
                tail = int(row["p95_ms"])
                require(re.fullmatch("[0-9a-f]{64}", active) and 0 < tail < 12800, "invalid busy twin")
                group[i] = tail, digest == active
            else:
                require(active == "", "unfinished twin must have no equality verdict")
    require(len(trials) == 185 and all(len(g) == len(specs) for g in trials.values()),
            "incomplete pressure study")
    return {"sha256": sha256(path.read_bytes()).hexdigest(), "trials_per_arm": len(specs),
            "methods": {key: summarize(values, trials[BASELINE]) for key, values in trials.items()}}


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    output = evaluate(HERE / "frontier.csv")
    if args.check:
        require(output == json.loads((HERE / "frontier.json").read_bytes()), "changed pressure data")
    print(json.dumps(output, indent=2))
