#!/usr/bin/env python3
"""Compare packet-length tails under a clock-relative echo load."""

from argparse import ArgumentParser
from collections import Counter
from hashlib import sha256
import json
from statistics import median, mean

from rotation import lengths
import stock
from stock import HERE, require

METHODS = ("routed", "newdriver", "cushion1", "cushion2", "bound108s1c4",
           "ruler104s24c4", "plain108s24c4", "raw112s1c4", "fastdriver")
LIMITS = ("fastdriver", "residual4x4x4", "residual3x4x4", "integral4x4x4",
          "integral0x4x4", "longsize24x4x4", "residual3x2x4")
RELIEF = ("residual4x4x4", "relief4x54x0", "relief4x72x0", "relief6x64x0",
          "relief8x54x0", "relief4x54x1", "relief4x64x2")
DESIGN = {
    "fraction-load": (stock.Corpus(18310, 18322, 18334, 0, 56, percent=60), METHODS),
    "guard-trial": (stock.Corpus(18410, 18422, 18434, 0, 56, percent=60), LIMITS),
    "relief-trial": (stock.Corpus(18610, 18622, 18634, 0, 56, percent=60), RELIEF),
}
LABELS = ("idle", "even", "burst")


def sample(row, corpus):
    trial = {k: v for k, v in row.items() if k != "variant"}
    require(trial["arm"] == "responsive", "unexpected clock arm")
    if row["outcome"] != "complete":
        stock.decode(trial, corpus)
        return {"outcome": row["outcome"]}
    counts = trial.pop("footprints")
    require(set(trial) == {"arm", "outcome", "session", "ms", "period", "echoes"}, "echo fields")
    period = row["period"]
    require(period in (6, 8, 10, 12, 14, 16, 19, 22, 26, 32, 38), "clock")
    p50, p95, longest = trial["ms"]
    require(0 < p50 <= p95 <= longest <= 151000, "invalid response times")
    labels, plan = stock.plan(row["session"], corpus, "responsive", period)
    require(row["echoes"] == len(plan), "missing echo")
    out = {"outcome": "complete", "period": period, "median": p50, "p95": p95,
           "volume": 0, "echoes": len(plan), **{label: [] for label in LABELS}}
    for label, hist in zip(labels, counts, strict=True):
        volume, up, down, uother, dother = lengths(hist)
        require(up > 0 and down > 0, "missing direction")
        out["volume"] += volume
        # The 104-byte event is tabulated separately, as in footprint.py.
        out[label].append((uother, dother, dother - dict(hist).get(104, 0)))
    return out


def describe(series, control):
    complete = {k: v for k, v in series.items() if v["outcome"] == "complete"}
    same = [k for k in sorted(complete) if control[k]["outcome"] == "complete"
            and control[k]["period"] == complete[k]["period"]]
    result = {
        "outcomes": dict(sorted(Counter(v["outcome"] for v in series.values()).items())),
        "echoes": sum(v["echoes"] for v in complete.values()),
        "same_period": len(same),
        "paired_ms_ratio": {k: round(median(complete[i][k] / control[i][k] for i in same), 4)
                            for k in ("median", "p95")} if same else {},
        "volume": sum(v["volume"] for v in complete.values()),
    }
    for label in LABELS:
        windows = [w for v in complete.values() for w in v[label]]
        if windows:
            result[label] = {
                "windows": len(windows),
                "mean_other_up": round(mean(w[0] for w in windows), 3),
                "mean_other_down": round(mean(w[1] for w in windows), 3),
                "mean_excluding_104_down": round(mean(w[2] for w in windows), 3),
                "more_than_two_excluding_104_down": sum(w[2] > 2 for w in windows),
            }
    return result


def evaluate(path):
    corpus, methods = DESIGN[path.stem]
    trials = {a: {} for a in methods}
    for line in path.read_bytes().splitlines():
        row = json.loads(line)
        group, k = trials[row["variant"]], row["session"]
        require(corpus.start <= k < corpus.stop and k not in group, "unexpected echo session")
        group[k] = sample(row, corpus)
    require(all(len(s) == corpus.stop - corpus.start for s in trials.values()), "missing session")
    return {"sha256": sha256(path.read_bytes()).hexdigest(),
            "methods": {k: describe(s, trials[methods[0]]) for k, s in trials.items()}}


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    output = {name: evaluate(HERE / (name + ".jsonl")) for name in DESIGN}
    if args.check:
        require(output == json.loads((HERE / "fraction.json").read_bytes()), "load study changed")
    print(json.dumps(output, indent=2))
