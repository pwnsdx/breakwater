#!/usr/bin/env python3
"""Measure the cost of waiting for an already authenticated cover prefix."""

import argparse
from collections import Counter
import csv
from hashlib import sha256
import json
from pathlib import Path
from statistics import median

from observe import require

HERE = Path(__file__).resolve().parent
PATHS = ((18, 1), (36, 3), (50, 8), (75, 12), (90, 5), (176, 6))
SERIES = {
    "pilot": (15500, 4, ("control", "verified1", "verified2", "verified2_depth32", "verified3")),
    "confirmation": (15600, 12, ("control", "conservative")),
    "turn": (16800, 4, ("control", "opener", "opener_follow", "opener_follow_lag2")),
    "margin": (17300, 4, ("control", "follow", "follow_lag2", "opener_follow_margin1",
                          "opener_follow_margin2", "opener_follow_margin3", "opener_follow_margin4",
                          "opener_follow_margin4_lag2")),
}


def read(path):
    trials = {key: {} for key in SERIES}
    with path.open(encoding="ascii", newline="") as src:
        for raw in csv.DictReader(src):
            series, arm = raw["series"], raw["method"]
            case, rtt, jitter = (int(raw[k]) for k in ("case", "rtt_ms", "jitter_ms"))
            group = trials[series].setdefault(case, {})
            require(arm not in group and (rtt, jitter) in PATHS, "duplicate trial or unexpected path")
            require(all(r["rtt"] == rtt for r in group.values()), "unpaired path")
            outcome = raw["outcome"]
            require(outcome in ("complete", "channel", "timeout", "latency", "overload"), "unknown outcome")
            row = {"outcome": outcome, "rtt": rtt}
            if outcome == "complete":
                period = int(raw["period_ms"])
                require(period in (6, 8, 10, 12, 14, 16, 19, 22, 26, 32, 38), "unknown period")
                require(int(raw["samples"]) == 24, "missing echoes")
                times = [float(raw[k]) for k in ("p50_ms", "p95_ms", "max_ms")]
                require(0 < times[0] <= times[1] <= times[2], "impossible timings")
                row.update(period=period, p50=times[0], p95=times[1])
            else:
                require(not any(raw[k] for k in ("period_ms", "samples", "p50_ms", "p95_ms", "max_ms")),
                        "unexpected timing for a failure")
            group[arm] = row
    for series, (start, repeats, arms) in SERIES.items():
        rows = trials[series]
        require(set(rows) == set(range(start, start + repeats * len(PATHS))), "missing trial")
        require(all(set(group) == set(arms) for group in rows.values()), "missing method")
        paths = Counter(group["control"]["rtt"] for group in rows.values())
        require(paths == {rtt: repeats for rtt, _ in PATHS}, "unbalanced paths")
    return trials


def paired(rows):
    if not rows:
        return {"pairs": 0}
    medians = [[round(median(r[i][key] for r in rows), 2) for i in (0, 1)] for key in ("p50", "p95")]
    return {
        "pairs": len(rows),
        "p50_ms": medians[0], "p95_ms": medians[1],
        "paired_delta_ms": round(median(b["p50"] - a["p50"] for a, b in rows), 2),
        "faster": sum(b["p50"] < a["p50"] for a, b in rows),
    }


def evaluate(path):
    stats = {"sha256": sha256(path.read_bytes()).hexdigest()}
    for series, rows in read(path).items():
        methods = stats[series] = {}
        for arm in SERIES[series][2]:
            ok = [(r["control"], r[arm]) for r in rows.values()
                  if r["control"]["outcome"] == r[arm]["outcome"] == "complete"]
            groups = {}
            for rtt, _ in PATHS:
                group = [(a, b) for a, b in ok if a["rtt"] == rtt]
                same = [(a, b) for a, b in group if a["period"] == b["period"]]
                groups[str(rtt)] = {**paired(group), "same_period": paired(same)}
            methods[arm] = {
                "outcomes": dict(Counter(r[arm]["outcome"] for r in rows.values())),
                "overall": paired(ok), "by_rtt": groups,
            }
    return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    result = evaluate(HERE / "interactive.csv")
    if args.check:
        require(result == json.loads((HERE / "interactive.json").read_text()), "timing drift")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
