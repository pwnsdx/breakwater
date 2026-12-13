#!/usr/bin/env python3
"""Explore whether return lengths change with the direction of an HTTPS transfer."""

from argparse import ArgumentParser
from collections import Counter
from hashlib import sha256
import json
from statistics import median, mean

from rotation import lengths
import stock
from stock import HERE, plan, DIRECTION, require

DESIGN = {
    "shape-pilot": (18160, 18184, ("newdriver", "cushion1", "cushion2", "fraction2",
                                    "fraction1", "fraction1p1", "fraction2p1", "fraction4")),
    "shape-guard": (18210, 18246, ("newdriver", "fourths1", "fourths2", "fourths3", "cushion1")),
    "shape-limit": (18510, 18540, ("fastdriver", "residual4x4x4", "integral0x4x4")),
}


def sample(row, corpus):
    keys = {"session", "arm", "outcome", "variant"}
    require(row["arm"] == "responsive", "unexpected policy")
    if row["outcome"] != "complete":
        require(set(row) == keys | {"stage"}, "bad failure")
        stock.decode({k: v for k, v in row.items() if k != "variant"}, corpus)
        return {"outcome": row["outcome"]}
    require(set(row) == keys | {"period", "ms", "pages", "page_ms", "footprints", "late", "spill"},
            "unexpected observation")
    require(row["period"] in (6, 8, 10, 12, 14, 16, 19, 22, 26, 32, 38), "clock")
    pages = row["page_ms"]
    require(row["pages"] == len(pages) == 6 and all(0 < t <= 151000 for t in pages), "task vector")
    ordered = sorted(pages)
    require(row["ms"] == [ordered[2], ordered[5], ordered[5]], "timing summary")
    require(0 <= row["late"] <= 6 and 0 <= row["spill"] <= 6, "schedule")
    out = {"outcome": "complete", "period": row["period"], "duration": sum(pages),
           "volume": 0, "other_up": 0, "other_down": 0, "late": row["late"], "spill": row["spill"],
           "get": [], "post": []}
    labels, _ = plan(row["session"], DIRECTION)
    for name, counts in zip(labels, row["footprints"], strict=True):
        volume, up, down, uother, dother = lengths(counts)
        require(up > 0 and down > 0, "missing direction")
        out["volume"] += volume
        out["other_up"] += uother
        out["other_down"] += dother
        # The diagnostic excludes the common 104-byte size explicitly.
        # Its cause cannot be inferred just from the outer lengths.
        out[name.partition("_")[0]].append(dother - dict(counts).get(104, 0))
    return out


def describe(series, control):
    complete = {k: v for k, v in series.items() if v["outcome"] == "complete"}
    pairs = [k for k in sorted(complete) if control[k]["outcome"] == "complete"]
    same = [k for k in pairs if control[k]["period"] == complete[k]["period"]]
    result = {"outcomes": dict(sorted(Counter(v["outcome"] for v in series.values()).items())),
              "pairs": len(pairs), "same_clock": len(same)}
    for group, ids in (("paired", pairs), ("fixed", same)):
        if ids:
            result[group] = {
                name: round(median(complete[k][name] / control[k][name] for k in ids), 4)
                for name in ("duration", "volume")
            }
    for key in ("late", "spill", "other_up", "other_down"):
        result[key] = sum(v[key] for v in complete.values())
    if not complete:
        return result
    for side in ("get", "post"):
        x = [n for s in complete.values() for n in s[side]]
        result[side] = {"windows": len(x), "nonstandard": sum(x),
                        "any": sum(n > 0 for n in x), "over_two": sum(n > 2 for n in x)}
    result["within_session_percent"] = round(100 * mean(
        (a > b) + 0.5 * (a == b) for s in complete.values()
        for a in s["post"] for b in s["get"]), 2)
    return result


def evaluate(path):
    start, stop, arms = DESIGN[path.stem]
    corpus = stock.Corpus(start, (start + stop) // 2, stop, 0, 56, 1, 6, True)
    trials = {a: {} for a in arms}
    for line in path.read_bytes().splitlines():
        row = json.loads(line)
        group, k = trials[row["variant"]], row["session"]
        require(k in range(start, stop) and k not in group, "unexpected session")
        group[k] = sample(row, corpus)
    require(all(len(s) == stop - start for s in trials.values()), "missing session")
    return {"sha256": sha256(path.read_bytes()).hexdigest(),
            "methods": {k: describe(s, trials[arms[0]]) for k, s in trials.items()}}


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    output = {name: evaluate(HERE / (name + ".jsonl")) for name in DESIGN}
    if args.check:
        require(output == json.loads((HERE / "footprint.json").read_bytes()), "length test changed")
    print(json.dumps(output, indent=2))
