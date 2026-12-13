#!/usr/bin/env python3
"""A complete connection carries one label. No mixed idle/active windows."""

import argparse
from collections import Counter
import hashlib
import json
from statistics import median

import stock
from observe import features, paired
from analysis import observers
from analysis.records import require

TASKS = {
    "three_way": ("idle", "even", "burst"),
    "activity": ("idle", "active"),
    "pattern": ("even", "burst"),
}


def aggregate(rows):
    """Include rare events, temporal variation and the total observed volume."""
    result = []
    for values in zip(*rows, strict=True):
        result.extend((min(values), max(values), median(values), sum(values),
                       sum(v * v for v in values),
                       sum(abs(b - a) for a, b in zip(values, values[1:]))))
    return tuple(result)


def vectors(windows, quantum, envelope):
    out = {"vote": {}, "pooled": {}, "lengths": {}}
    empty = 40 + envelope
    for key, packets in windows.items():
        rows = [features(w, quantum, envelope) for w in packets]
        out["vote"][key] = rows
        out["pooled"][key] = [aggregate(rows)]
        sizes = Counter(n for w in packets for _, n in w)
        vector = []
        for sign in (-1, 1):
            only = {sign * n: count for n, count in sizes.items() if sign * n > 0}
            count = sum(only.values())
            full = only.get(empty + quantum, 0)
            acks = only.get(empty, 0)
            vector.extend((count, sum(n * c for n, c in only.items()), len(only),
                           full, acks, count - full - acks))
        out["lengths"][key] = [tuple(vector)]
    return out


def predict(rows, train, test, truth, classes):
    labels = {}
    dataset = {k: rows[k] for k in test}
    for k in train:
        # The two original active classes together have twice as many
        # opportunities. Balance the training design before any failures.
        repeat = 2 if "active" in classes and truth[k] == "idle" else 1
        dataset[k] = rows[k] * repeat
        labels[k] = [truth[k]] * len(dataset[k])
    guesses = observers._predict_blocks(dataset, labels, test, classes)
    # First in the fixed class order wins ties, including 12-12 votes.
    return {k: max(classes, key=guesses[k].count) for k in test}


def measure(truth, predicted, classes):
    totals = Counter(truth[k] for k in predicted)
    require(set(totals) == set(classes), "missing test class")
    confusion = [[sum(truth[k] == y and guess == p for k, guess in predicted.items())
                  for p in classes] for y in classes]
    weighted = {k: (100 * len(predicted) / (len(classes) * totals[truth[k]]))
                if guess == truth[k] else 0 for k, guess in predicted.items()}
    return {"balanced_percent": round(sum(weighted.values()) / len(predicted), 2),
            "truth_by_prediction": confusion}, weighted


def evaluate(path, corpus):
    require(corpus.continuous, "expected whole-session workload")
    sample = stock.read(path, corpus)
    keys = list(range(corpus.start, corpus.stop))
    label = {k: stock.session_label(k, corpus) for k in keys}
    strata = {k: (label[k], (k - corpus.start) % len(stock.LINKS)) for k in keys}
    good = [k for k in keys if all(sample[a][k][1] is not None for a in stock.ARMS)]
    train = [k for k in good if k < corpus.split]
    test = [k for k in good if k >= corpus.split]
    result = {"sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
              "attempts_per_arm": len(keys), "paired_training": len(train),
              "paired_holdout": len(test), "target_percent": corpus.percent}
    scores = {}
    for arm, q in stock.ARMS.items():
        data = sample[arm]
        failures = {str(k): [row["outcome"], row["stage"], label[k]]
                    for k, (row, trace) in data.items() if trace is None}
        report = {"completed": len(keys) - len(failures), "failed_sessions": failures}
        windows = {k: data[k][1] for k in good}
        inputs = vectors(windows, q, corpus.envelope)
        for group in TASKS["three_way"]:
            use = [k for k in test if label[k] == group]
            require(use, "empty stratum")
            wire = sum(abs(n) for k in use for w in windows[k] for _, n in w)
            rows = [data[k][0] for k in use]
            report[group] = {
                "sessions": len(use), "echoes": sum(r["echoes"] for r in rows),
                "entry_MB_per_hour": round(0.0036 * wire / (43.2 * len(use)), 2),
                "median_session_p50_ms": median(r["ms"][0] for r in rows) if group != "idle" else None,
                "median_session_p95_ms": median(r["ms"][1] for r in rows) if group != "idle" else None,
            }
        scores[arm] = {}
        for task, classes in TASKS.items():
            truth = {k: ("active" if task == "activity" and y != "idle" else y)
                     for k, y in label.items()}
            fit = [k for k in train if truth[k] in classes]
            held = [k for k in test if truth[k] in classes]
            require({truth[k] for k in fit} == set(classes), "missing training class")
            report[task] = {"classes": list(classes), "train": len(fit), "test": len(held)}
            scores[arm][task] = {}
            for method, rows in inputs.items():
                predicted = predict(rows, fit, held, truth, classes)
                summary, accuracy = measure(truth, predicted, classes)
                report[task][method] = summary
                scores[arm][task][method] = accuracy
        result[arm] = report
    result["paired"] = {
        task: {method: paired(ref, scores["responsive"][task][method], strata)
               for method, ref in methods.items()}
        for task, methods in scores["reference"].items()
    }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    output = {key: evaluate(stock.HERE / f"{key}.jsonl.gz", corpus)
              for key, corpus in stock.LONG_VIEW.items()}
    if args.check:
        require(output == json.loads((stock.HERE / "longview.json").read_bytes()),
                "whole-session results changed")
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()
