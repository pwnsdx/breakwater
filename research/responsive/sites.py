#!/usr/bin/env python3
"""Can an access-link observer distinguish six synthetic HTTPS workloads?"""

import argparse
from collections import Counter
from hashlib import sha256
import json
from statistics import median, mean

from observe import features, paired
from stock import (HERE, TASKS, TLS, VERIFY_TLS, DIRECTION, RELEASE, RELEASE_DIRECTION,
                   TRANSFERS, LINKS, ARMS, plan, read)
from analysis import observers
from analysis.records import require

PAIR = ("gallery", "bundle")


def classifier(matrix, truth, train, test, classes):
    """No clock, application duration, path or session label enters the feature vectors."""
    select = {k: [i for i, y in enumerate(truth[k]) if y in classes] for k in train + test}
    xs = {k: [matrix[k][i] for i in v] for k, v in select.items()}
    ys = {k: [truth[k][i] for i in v] for k, v in select.items()}
    multiplicity = len(next(iter(ys.values()))) // len(classes)
    require(multiplicity > 0 and all(sorted(labels) == sorted(classes * multiplicity)
                                     for labels in ys.values()), "unbalanced tasks")
    predicted = observers._predict_blocks(xs, {k: ys[k] for k in train}, test, classes)
    counts = [[0] * len(classes) for _ in classes]
    accuracy = {}
    for k in test:
        hits = 0
        for expected, guess in zip(ys[k], predicted[k], strict=True):
            counts[classes.index(expected)][classes.index(guess)] += 1
            hits += int(expected == guess)
        accuracy[k] = hits * 100 / len(ys[k])
    return {
        "labels": classes, "confusion": counts,
        "balanced_percent": round(mean(accuracy.values()), 2),
    }, accuracy


def score(matrix, truth, train, test, tasks=TASKS):
    require(train and test, "empty split")
    models = {
        "forest": (matrix, truth, tasks),
        "rank_forest": ({k: observers._ranks(v) for k, v in matrix.items()}, truth, tasks),
    }
    if tasks == TRANSFERS:
        directions = {k: [t.partition("_")[0] for t in labels] for k, labels in truth.items()}
        layouts = {k: [t.partition("_")[2] or "single" for t in labels] for k, labels in truth.items()}
        models["direction"] = (matrix, directions, ("get", "post"))
        models["layout"] = (matrix, layouts, ("single", "split", "sequence"))
    else:
        models["same_body_volume"] = (matrix, truth, PAIR)
    metrics, per_session = {}, {}
    for model, (xs, ys, labels) in models.items():
        metrics[model], per_session[model] = classifier(xs, ys, train, test, labels)
    return metrics, per_session


def performance(arm, test, truth, tasks=TASKS):
    rows = [arm[k][0] for k in test]
    totals = [sum(row["page_ms"]) for row in rows]
    wire = sum(abs(n) for k in test for w in arm[k][1] for _, n in w)
    return {
        "sessions": len(rows),
        "page_loads": len(rows) * TLS.windows,
        "late": sum(r["late"] for r in rows),
        "spill": sum(r["spill"] for r in rows),
        "median_ms": {
            task: round(median(arm[k][0]["page_ms"][truth[k].index(task)] for k in test), 2)
            for task in tasks
        },
        "median_sum_ms": round(median(totals), 2),
        "outer_MB_per_hour": round(wire * 0.0036 / (43.2 * len(rows)), 2),
        "period_counts_ms": dict(sorted(Counter(r["period"] for r in rows).items())),
    }


def evaluate(path, corpus=TLS):
    data = read(path, corpus)
    tasks = TRANSFERS if corpus in (DIRECTION, RELEASE_DIRECTION) else TASKS
    keys = list(range(corpus.start, corpus.stop))
    truth = {k: plan(k, corpus)[0] for k in keys}
    links = {k: LINKS[(k - corpus.start) % len(LINKS)][0] for k in keys}
    good = [k for k in keys if all(data[a][k][1] is not None for a in ARMS)]
    train = [k for k in good if k < corpus.split]
    test = [k for k in good if k >= corpus.split]
    report = {
        "sha256": sha256(path.read_bytes()).hexdigest(),
        "attempts_per_arm": len(keys),
        "paired_training": len(train), "paired_holdout": len(test),
    }
    results = {}
    for name, q in ARMS.items():
        arm = data[name]
        failures = {k: row["outcome"] for k, (row, trace) in arm.items() if trace is None}
        matrix = {k: [features(w, q, corpus.envelope) for w in trace]
                  for k, (_, trace) in arm.items() if trace is not None}
        metrics, results[name] = score(matrix, truth, train, test, tasks)
        more_train = [k for k in matrix if k < corpus.split]
        more_test = [k for k in matrix if k >= corpus.split]
        other = metrics if len(matrix) == len(good) else score(matrix, truth, more_train, more_test, tasks)[0]
        report[name] = {
            "completed": len(matrix), "failed_sessions": failures,
            "failure_counts": dict(sorted(Counter(failures.values()).items())),
            "failure_stages": dict(sorted(Counter(arm[k][0]["stage"] for k in failures).items())),
            "test": performance(arm, test, truth, tasks), "observers": metrics,
            "all_completed": {
                "training": len(more_train), "test": performance(arm, more_test, truth, tasks),
                "balanced_percent": {k: v["balanced_percent"] for k, v in other.items()},
            },
        }
    report["paired"] = {
        k: paired(v, results["responsive"][k], links) for k, v in results["reference"].items()
    }
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--verify", action="store_true")
    group.add_argument("--direction", action="store_true")
    group.add_argument("--release-tls", action="store_true")
    group.add_argument("--release-direction", action="store_true")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    name, corpus = "tls", TLS
    if args.direction:
        name, corpus = "direction", DIRECTION
    if args.verify:
        name, corpus = "verify-tls", VERIFY_TLS
    if args.release_tls:
        name, corpus = "release-tls", RELEASE["release-tls"]
    if args.release_direction:
        name, corpus = "release-direction", RELEASE_DIRECTION
    result = json.loads(json.dumps(evaluate(HERE / (name + ".jsonl.gz"), corpus)))
    if args.check:
        require(result == json.loads((HERE / (name + ".json")).read_text()), "HTTPS replay mismatch")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
