#!/usr/bin/env python3
"""Measure selection effects and the information in a stopped connection."""

import argparse
from collections import Counter
import json

import longview
import stock
from stock import HERE, require


def bounds(matrix, totals):
    """Fill all missing predictions as wrong or right with their original weights."""
    require(len(matrix) == len(totals) > 0, "missing class")
    lower = upper = 0.0
    for i, (row, total) in enumerate(zip(matrix, totals, strict=True)):
        require(len(row) == len(matrix) and all(type(n) is int and n >= 0 for n in row)
                and total > 0 and sum(row) <= total, "invalid predictions")
        lower += row[i] / total
        upper += (row[i] + total - sum(row)) / total
    return [round(100 * x / len(matrix), 2) for x in (lower, upper)]


def only_completion(train, test, classes, truth, stopped):
    """Use a uniform prior and one feature. Fix ties in declared class order."""
    totals = Counter(truth[k] for k in train)
    require(set(totals) == set(classes), "missing training class")
    counts = Counter((truth[k], k in stopped) for k in train)
    choose = {flag: max(classes, key=lambda y: counts[y, flag] / totals[y]) for flag in (False, True)}
    pred = {k: choose[k in stopped] for k in test}
    result = longview.measure(truth, pred, classes)[0]
    return {**result, "predict_if_complete": choose[False], "predict_if_stopped": choose[True]}


def evaluate(source, corpus):
    ids = list(range(corpus.start, corpus.stop))
    label = {k: stock.session_label(k, corpus) for k in ids}
    failed = {a: set(map(int, source[a]["failed_sessions"])) for a in stock.ARMS}
    missing = set.union(*failed.values())
    require(missing.issubset(ids), "invalid missing trial")
    out = {}
    for task, classes in longview.TASKS.items():
        truth = {k: ("active" if task == "activity" and y != "idle" else y)
                 for k, y in label.items()}
        train = [k for k in ids if k < corpus.split and truth[k] in classes]
        test = [k for k in ids if k >= corpus.split and truth[k] in classes]
        totals = [sum(truth[k] == y for k in test) for y in classes]
        lost = [sum(k in missing and truth[k] == y for k in test) for y in classes]
        result = {"classes": list(classes), "holdout": totals, "unpaired": lost}
        for arm in stock.ARMS:
            row = source[arm][task]
            require(row["classes"] == list(classes) and row["test"] == sum(totals) - sum(lost),
                    "wrong test size")
            report = {"only_completion": only_completion(train, test, classes, truth, failed[arm])}
            for kind, metrics in row.items():
                if kind in ("classes", "train", "test"):
                    continue
                matrix = metrics["truth_by_prediction"]
                require([sum(r) for r in matrix] == [n - k for n, k in zip(totals, lost, strict=True)],
                        "missing predictions in wrong class")
                report[kind] = bounds(matrix, totals)
            result[arm] = report
        out[task] = result
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    data = json.loads((HERE / "longview.json").read_bytes())
    output = {k: evaluate(data[k], c) for k, c in stock.LONG_VIEW.items()}
    if args.check:
        require(output == json.loads((HERE / "sensitivity.json").read_bytes()), "changed selection effects")
    print(json.dumps(output, indent=2))
