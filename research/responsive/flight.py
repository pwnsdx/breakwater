#!/usr/bin/env python3
"""Compare larger flight sizes on complete and interrupted encrypted HTTP trials."""

from argparse import ArgumentParser
from collections import Counter
from hashlib import sha256
import json
from statistics import median

import duplex
from stock import HERE, require

METHODS = ("map24", "map28", "map31", "same31")
PATHS = ((36, 3, 6000, 6000), (90, 4, 6000, 6000), (122, 4, 6000, 6000),
         (160, 5, 6000, 6000), (176, 6, 6000, 6000), (230, 6, 6000, 6000),
         (279, 4, 6000, 6000), (176, 6, 900, 2800), (90, 5, 900, 2800),
         (90, 5, 350, 2400))


def compare(pairs):
    stats = duplex.compare(pairs)
    stats["irregular_control"] = stats.pop("irregular_packets_full")
    stats["irregular_candidate"] = stats.pop("irregular_packets_short")
    stats["median_first_max_ratio"] = round(median(int(b["first_max_ms"]) / int(a["first_max_ms"])
                                                    for a, b in pairs), 4)
    for i, method in enumerate(("control", "candidate")):
        stats[method] = {
            k: median(float(pair[i][k]) for pair in pairs)
            for k in ("elapsed_ms", "p95_ms", "period_ms", "first_max_ms")
        }
    return stats


def checks(pairs, missed):
    """The conservative difference uses the upper candidate and lower control bound."""
    def ratio(metric):
        return median(metric(b) / metric(a) for a, b in pairs)

    gap = sum(int(b["irregular_high"]) - int(a["irregular_low"]) for a, b in pairs)
    return {
        "elapsed": ratio(lambda r: int(r["elapsed_ms"])) <= .9,
        "concurrent": ratio(lambda r: float(r["p95_ms"])) <= 1.05,
        "entry": ratio(lambda r: int(r["upload_bytes"]) + int(r["download_bytes"])) <= 1.1,
        "completions": missed <= 1,
        "irregular": gap * 5 <= len(pairs),
    }


def evaluate(path):
    plans, arms = duplex.read(path, METHODS, 501, paths=PATHS, repeats=3)
    result = {"sha256": sha256(path.read_bytes()).hexdigest(), "attempts": len(plans)}
    result["outcomes"] = {
        m: dict(sorted(Counter(r["outcome"] for r in cases.values()).items()))
        for m, cases in arms.items()
    }
    reference = arms[METHODS[0]]
    done = {sid for sid, row in reference.items() if row["outcome"] == "complete"}
    for m in METHODS[1:]:
        arm = arms[m]
        completed = {sid for sid, row in arm.items() if row["outcome"] == "complete"}
        pairs = [(reference[sid], arm[sid]) for sid in sorted(done & completed)]
        require(pairs, "missing flight pairs")
        report = {"control_only": len(done - completed), "candidate_only": len(completed - done),
                  "overall": compare(pairs), "criteria": checks(pairs, len(done - completed))}
        for name, condition in {
            "short": lambda a, b: int(a["rtt_ms"]) <= 90,
            "long": lambda a, b: int(a["rtt_ms"]) > 90,
            "equal_period": lambda a, b: a["period_ms"] == b["period_ms"],
            "broadband": lambda a, b: a["upload_kbps"] == "6000",
            "limited": lambda a, b: a["upload_kbps"] != "6000",
            "get": lambda a, b: a["load"] == "get",
            "post": lambda a, b: a["load"] == "post",
        }.items():
            subset = [p for p in pairs if condition(*p)]
            report[name] = compare(subset) if subset else None
        result[m] = report
    return result


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    output = evaluate(HERE / "flight.csv")
    if args.check:
        require(output == json.loads((HERE / "flight.json").read_text()), "flight data changed")
    print(json.dumps(output, indent=2))
