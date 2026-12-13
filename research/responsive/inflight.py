#!/usr/bin/env python3
"""Exploratory paired trials of receive depth, app windows and cover-aware previews."""

from argparse import ArgumentParser
from hashlib import sha256
import json

from tuning import HERE, compare, design, read, require

METHODS = {
    "depth": ("control", "depth16", "depth20", "depth28", "depth32", "depth36",
              "absolute", "opening12", "share36x40"),
    "queues": ("control", "piggy2", "quant3", "upload40x44", "depth28_piggy2", "depth32_piggy2",
               "upload40x44_piggy2_quant3", "upload48x54_quant3"),
    "suffix": ("control", "verified1", "verified2", "verified3", "verified2_depth28",
               "verified2_depth32", "verified3_depth32"),
    "confirmation": ("control", "conservative"),
    "segmentation": ("control", "align1086x1041", "align65535x1041", "align1086x65535",
                     "align1086x1041_astart8", "room3", "align1086x1041_room3"),
    "timers": ("control", "opener", "opener_tandem", "opener_tandem_precise",
               "tandem", "precise"),
    "turn": ("control", "opener", "opener_follow", "opener_follow_lag2"),
    "margin": ("control", "follow", "follow_lag2", "opener_follow_margin1",
               "opener_follow_margin2", "opener_follow_margin3", "opener_follow_margin4",
               "opener_follow_margin4_lag2"),
}


def cases(series):
    if series not in ("queues", "segmentation", "turn", "margin"):
        yield from design("flight")
        return
    groups = [(0, "up", 1), (60, "up", 3), (0, "mix", 6), (0, "bulk", 1),
              (95, "multi", 3), (0, "multi", 4)]
    for remote, kind, n in groups:
        for d, j in [(176, 6), (90, 5), (36, 3)]:
            yield d, j, remote, kind, n, 249 if n == 4 else 0, 320 if n == 6 else 0


def paired(control, arm):
    summary = compare(control, arm)
    same = {k for k in control if control[k]["period_ms"] == arm[k]["period_ms"]
            and control[k]["outcome"] == arm[k]["outcome"] == "complete"}
    matched = compare({k: control[k] for k in sorted(same)}, arm)
    summary["same_period"] = {k: v for k, v in matched.items() if k.startswith("median_") or k == "paired"}
    for data in (control, arm):
        require(all(data[k]["send_full"] > 0 and data[k]["send_empty"] >= 0 for k in same),
                "missing forward packets")
    summary["same_period"]["empty_per_100_full"] = [
        round(100 * sum(data[k]["send_empty"] for k in same) / sum(data[k]["send_full"] for k in same), 2)
        for data in (control, arm)
    ] if same else []
    return summary


def evaluate(path):
    results = {"sha256": sha256(path.read_bytes()).hexdigest()}
    for series, arms in read(path, METHODS, cases).items():
        results[series] = {key: paired(arms["control"], data) for key, data in arms.items()}
    return results


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    result = evaluate(HERE / "inflight.csv")
    if args.check:
        require(result == json.loads((HERE / "inflight.json").read_text()), "inflight replay mismatch")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
