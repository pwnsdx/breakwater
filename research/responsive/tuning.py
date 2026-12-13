#!/usr/bin/env python3
"""Exploratory paired trials of different clock, window and upload policies."""

from argparse import ArgumentParser
from collections import Counter
import csv
from hashlib import sha256
import json
from pathlib import Path
from statistics import median

from observe import require

HERE = Path(__file__).resolve().parent
METHODS = {
    "flight": ("release", "previous", "prime25", "prime26", "minimum3", "minimum4", "missing6",
               "flight10", "flight14", "share16", "share20"),
    "split": ("release", "fine", "upload704", "upload512"),
}


def design(series):
    paths = [(176, 6), (90, 5), (36, 3)]
    groups = [(0, "bulk", 1), (95, "multi", 3), (0, "mix", 6), (0, "multi", 4)]
    if series == "flight":
        for d, j in paths + [(285, 2)]:
            yield d, j, 0, "multi", 3, 0, 0
    else:
        paths = [(36, 1), (90, 2), (176, 6), (36, 3)]
        groups += [(0, "up", 2), (0, "multi", 2)]
    for d, j in paths:
        for remote, kind, n in groups:
            yield d, j, remote, kind, n, 249 if n == 4 else 0, 320 if n == 6 else 0


def read(path, methods=METHODS, cases=design):
    trials = {series: {a: {} for a in arms} for series, arms in methods.items()}
    with path.open(encoding="ascii", newline="") as src:
        for row in csv.DictReader(src):
            for k, s in row.items():
                if k not in ("series", "method", "outcome", "load"):
                    row[k] = (float(s) if k == "echo_p95_ms" else int(s)) if s else None
            series, arm, case = row["series"], row["method"], row["case"]
            data = trials[series][arm]
            require(case not in data, "duplicate trial")
            design_fields = ("rtt_ms", "jitter_ms", "remote_ms", "load", "clients",
                             "loss_period", "pause_ms")
            require(tuple(row[k] for k in design_fields) == list(cases(series))[case], "wrong case")
            outcome = row["outcome"]
            require(outcome in ("complete", "latency", "timeout"), "unknown outcome")
            require(row["admitted"] in (0, 1), "unknown admission status")
            if outcome == "complete":
                require(row["admitted"] == 1 and row["period_ms"] >= 3, "missing clock")
                per = 400 if row["load"] == "bulk" else 155
                require(row["body_KiB"] == per * row["clients"], "wrong transfer size")
                require(row["entry_bytes"] >= row["body_KiB"] * 1024, "byte count")
                require(row["ms"] > 0 and row["samples"] > 0 and row["echo_p95_ms"] > 0, "timings")
                require(row["return_full"] > 0 and row["return_other"] >= 0, "packet count")
            else:
                require(row["ms"] is None and row["entry_bytes"] is None, "failed measurement")
            data[case] = row
    for series, arms in trials.items():
        for data in arms.values():
            require(set(data) == set(range(len(list(cases(series))))), "missing trial")
    return trials


def compare(baseline, variant):
    keys = [k for k in baseline if variant[k]["outcome"] == baseline[k]["outcome"] == "complete"]
    clean = [k for k in keys if not baseline[k]["pause_ms"] and not baseline[k]["loss_period"]]

    def ratio(field, subset=keys):
        return round(median(variant[k][field] / baseline[k][field] for k in subset), 3) if subset else None

    return {
        "outcomes": dict(sorted(Counter(r["outcome"] for r in variant.values()).items())),
        "paired": len(keys), "median_duration_ratio": ratio("ms"),
        "median_entry_volume_ratio": ratio("entry_bytes"),
        "median_echo_p95_ratio": ratio("echo_p95_ms"),
        "by_load_duration_ratio": {kind: ratio("ms", [i for i in keys if baseline[i]["load"] == kind])
                                   for kind in sorted({v["load"] for v in baseline.values()})},
        "without_loss_or_pause": {
            "paired": len(clean),
            "other_returns": [sum(values[k]["return_other"] for k in clean)
                              for values in (baseline, variant)],
        },
    }


def evaluate(path):
    results = {"sha256": sha256(path.read_bytes()).hexdigest()}
    for series, arms in read(path).items():
        results[series] = {key: compare(arms["release"], data) for key, data in arms.items()}
    return results


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    result = evaluate(HERE / "tuning.csv")
    if args.check:
        require(result == json.loads((HERE / "tuning.json").read_text()), "pilot replay mismatch")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
