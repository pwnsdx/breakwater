#!/usr/bin/env python3
"""Measure the speed, wire cost and observability of four stream budgets."""

import argparse
from collections import Counter
import gzip
from hashlib import sha256
import json
from statistics import median

import observe
import sites
import stock
from observe import paired, require
from stock import HERE, BUDGET, LINKS

# All five use the same release source. A higher minimum period caps rate.
# Only temporary, isolated control builds can change this minimum.
FLOORS = {"reference": 38, "matched": 48, "cap24": 24, "cap12": 12, "responsive": 6}
INTERVALS = (6, 8, 10, 12, 14, 16, 19, 22, 26, 32, 38)


def validate(method, row, corpus):
    require(method in FLOORS, "unknown rate control")
    arm = "reference" if method == "reference" else "responsive"
    require(arm == row["arm"], "wrong implementation")
    windows = stock.decode(row, corpus)
    if windows is not None:
        periods = {max(FLOORS[method], ms) for ms in INTERVALS}
        require(row["period"] in periods, "stream cap violated")
    return windows


def read(path, corpus):
    data = {a: {} for a in FLOORS}
    with gzip.open(path, "rt", encoding="ascii") as source:
        for line in source:
            row = json.loads(line)
            name = row.pop("method")
            trace = validate(name, row, corpus)
            k = row["session"]
            require(k not in data[name], "duplicate trial")
            row.pop("samples", None)
            data[name][k] = (row, trace)
    for group in data.values():
        require(set(group) == set(range(corpus.start, corpus.stop)), "missing attempts")
    return data


def fit(rows, corpus, truth, train, test):
    packets = {k: rows[k][1] for k in train + test}
    q = stock.ARMS[rows[train[0]][0]["arm"]]
    if corpus.tls:
        matrix = {k: [observe.features(w, q, corpus.envelope) for w in block]
                  for k, block in packets.items()}
        return sites.score(matrix, truth, train, test)
    return observe.score(truth, observe.predictions(packets, truth, train, test, q, corpus.envelope))


def performance(rows, keys, truth, corpus):
    if corpus.tls:
        return sites.performance(rows, keys, truth)
    return stock.summarize(rows, keys, truth, corpus)


def cost(row, tls):
    # For pages, sum the six visits. For the other workloads use the
    # within-session median reported by the measurement harness.
    return sum(row["page_ms"]) if tls else row["ms"][0]


def ratios(original, current, keys, corpus):
    waits, volume = [], []
    for k in keys:
        left, right = original[k], current[k]
        waits.append(cost(left[0], corpus.tls) / cost(right[0], corpus.tls))
        wire = [sum(abs(n) for w in trial[1] for _, n in w) for trial in (left, right)]
        volume.append(wire[1] / wire[0])
    return {"median_speedup": round(median(waits), 3),
            "median_wire_ratio": round(median(volume), 3),
            "faster": sum(r > 1 for r in waits)}


def evaluate(path, corpus):
    data = read(path, corpus)
    keys = list(range(corpus.start, corpus.stop))
    truth = {k: stock.plan(k, corpus)[0] for k in keys}
    links = {k: LINKS[(k - corpus.start) % len(LINKS)][0] for k in keys}
    good = [k for k in keys if all(group[k][1] is not None for group in data.values())]
    train = [k for k in good if k < corpus.split]
    test = [k for k in good if k >= corpus.split]
    require(train and test, "no complete sets")
    report = {
        "sha256": sha256(path.read_bytes()).hexdigest(),
        "attempts_per_arm": len(keys), "joint_training": len(train), "joint_holdout": len(test),
        "test_by_link": dict(sorted(Counter(links[k] for k in test).items())),
        "time_statistic": "sum_of_six_visits" if corpus.tls else "median_response",
    }
    reference_scores = None
    for name in FLOORS:
        rows = data[name]
        failures = {k: r["outcome"] for k, (r, trace) in rows.items() if trace is None}
        metrics, scores = fit(rows, corpus, truth, train, test)
        if name == "reference":
            reference_scores = scores
        more = [k for k in keys if rows[k][1] is not None]
        fit_all = [k for k in more if k < corpus.split]
        held = [k for k in more if k >= corpus.split]
        alternate = metrics if more == good else fit(rows, corpus, truth, fit_all, held)[0]
        report[name] = {
            "completed": len(more), "failed_sessions": failures,
            "failure_counts": dict(sorted(Counter(failures.values()).items())),
            "failure_stages": dict(sorted(Counter(rows[k][0]["stage"] for k in failures).items())),
            "test": performance(rows, test, truth, corpus), "observers": metrics,
            "paired": {
                **ratios(data["reference"], rows, test, corpus),
                "forest": paired(reference_scores["forest"], scores["forest"], links),
            },
            "all_completed": {
                "training": len(fit_all), "test": performance(rows, held, truth, corpus),
                "balanced_percent": {k: v["balanced_percent"] for k, v in alternate.items()},
            },
        }
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--set", choices=BUDGET, dest="corpus")
    args = parser.parse_args()
    names = (args.corpus,) if args.corpus else tuple(BUDGET)
    result = {k: evaluate(HERE / f"budget-{k}.jsonl.gz", BUDGET[k]) for k in names}
    if args.check:
        expected = json.loads((HERE / "budget.json").read_text())
        require(json.loads(json.dumps(result)) == {k: expected[k] for k in names}, "budget drift")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
