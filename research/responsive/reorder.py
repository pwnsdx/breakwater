#!/usr/bin/env python3
"""Replay the bounded reorder experiment without dropping failed sessions."""

import argparse
from collections import Counter
import csv
from hashlib import sha256
import json
from pathlib import Path
from statistics import median

from stock import BUSY, LINKS, plan, require

HERE = Path(__file__).resolve().parent
HOLDS = {"pilot": (0, 2, 6, 12, 20), "confirmation": (0, 32)}
STARTS = {"pilot": 2154, "confirmation": 2118}
FIELDS = "study session hold_ms rtt_ms jitter_ms every extra_ms loss_every period_ms outcome verified median_ms p95_ms max_ms up down inversions up_loss down_loss".split()


def read(path):
    arms = {(s, t): {} for s, delays in HOLDS.items() for t in delays}
    paths = {}
    with path.open(encoding="ascii") as f:
        rows = csv.DictReader(f)
        require(rows.fieldnames == FIELDS, "unexpected reorder fields")
        for r in rows:
            require(set(r) == set(FIELDS), "extra reorder data")
            s = r["study"]
            arm = s, int(r["hold_ms"])
            require(arm in arms, "unexpected delay")
            k = int(r["session"]) - STARTS[s]
            require(0 <= k < 18 and k not in arms[arm], "duplicate or unknown trial")
            config = tuple(int(r[f]) for f in FIELDS[3:8])
            require(config == paths.setdefault(k, config), "link mismatch")
            require(config[:2] in LINKS and 0 <= config[2] <= 15 and 0 <= config[3] <= 27,
                    "invalid perturbation")
            require(r["outcome"] in ("timeout", "channel", "complete"), "unexpected failure")
            require(int(r["period_ms"]) in (6, 8, 10, 12, 14, 16, 19, 22, 26, 32, 38),
                    "invalid interval")
            if r["outcome"] == "complete":
                _, events = plan(int(r["session"]), BUSY)
                expected = sum(t < 16200 for t, _ in events)
                require(int(r["verified"]) == expected, "missing response")
                p50, p95, longest = (float(r[f]) for f in FIELDS[11:14])
                require(0 < p50 <= p95 <= longest <= 151000, "invalid response time")
            else:
                require(all(not r[f] for f in FIELDS[10:14]), "failure counted as complete")
            up, down, inv, a, b = (int(r[f]) for f in FIELDS[14:])
            require(0 <= inv <= down and min(up, down, a, b) >= 0, "invalid counters")
            loss = config[4]
            require((a, b) == ((up // loss, down // loss) if loss else (0, 0)),
                    "wrong loss schedule")
            arms[arm][k] = r
    require(all(len(group) == 18 for group in arms.values()), "missing reorder attempt")
    return arms


def compare(pairs):
    require(pairs, "no completed pairs")
    return {
        "pairs": len(pairs),
        "median_session_p95_ms": [
            round(median(float(p[i]["p95_ms"]) for p in pairs), 2) for i in (0, 1)
        ],
        "median_paired_p95_ratio": round(median(
            float(a["p95_ms"]) / float(b["p95_ms"]) for a, b in pairs
        ), 3),
        "faster_p95": sum(float(a["p95_ms"]) > float(b["p95_ms"]) for a, b in pairs),
    }


def evaluate(path):
    arms = read(path)
    report = {"sha256": sha256(path.read_bytes()).hexdigest()}
    for (study, delay), cases in arms.items():
        stats = {"outcomes": dict(sorted(Counter(r["outcome"] for r in cases.values()).items()))}
        if delay:
            pairs = [(arms[(study, 0)][k], row) for k, row in cases.items()
                     if row["outcome"] == arms[(study, 0)][k]["outcome"] == "complete"]
            stats["paired"] = compare(pairs)
            stats["same_clock"] = compare([(a, b) for a, b in pairs
                                           if a["period_ms"] == b["period_ms"]])
        report.setdefault(study, {})[str(delay)] = stats
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    output = evaluate(HERE / "reorder.csv")
    if args.check:
        require(output == json.loads((HERE / "reorder.json").read_text()), "reorder drift")
    print(json.dumps(output, indent=2))
