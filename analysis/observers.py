"""Exploratory nonlinear observers of the released synthetic workloads."""

from itertools import groupby, pairwise
from math import isqrt
from random import Random

from .metrics import partition, rates
from .records import SEED, checked_study, require

LABELS = ("idle", "even", "burst")
TREES = 127
DRAWS = 5000


def _features(packets):
    """Integer features from one outer window, without the workload or link label."""
    trace = [(round(ms * 1000), size) for ms, size in packets]
    runs = [len(list(g)) for _, g in groupby(trace, key=lambda p: p[1] > 0)]
    result = [len(runs), max(runs, default=0), sum(n == 1 for n in runs)]
    for sign in (-1, 1):
        times, sizes = [], []
        counts, volumes = [0] * 12, [0] * 12
        for t, n in trace:
            if n * sign > 0:
                times.append(t)
                sizes.append(abs(n))
                k = min(t // 150_000, 11)
                counts[k] += 1
                volumes[k] += abs(n)
        gaps = sorted(b - a for a, b in pairwise(times))
        result.extend(
            [
                len(sizes),
                sum(sizes),
                len(set(sizes)),
                sum(n <= 128 for n in sizes),
                sum(n == 1016 for n in sizes),
                sum(n >= 1340 for n in sizes),
                sum(gap < 5000 for gap in gaps),
                sum(abs(gap - 38000) for gap in gaps),
            ]
        )
        for pct in (10, 25, 50, 75, 90, 100):
            result.append(gaps[(pct * len(gaps) - 1) // 100] if gaps else 0)
        for bins in (counts, volumes):
            result.extend(bins)
            # Contrast the first 1.2 seconds with the half-length guard.
            result.append(sum(bins[:8]) - 2 * sum(bins[8:]))
    return tuple(result)


def _ranks(rows):
    """Twice the zero-based midrank. Ties stay tied, regardless of window order."""
    columns = []
    for values in zip(*rows, strict=True):
        ordered = sorted(values)
        columns.append([2 * ordered.index(x) + ordered.count(x) - 1 for x in values])
    return list(zip(*columns, strict=True))


def _tree(rows, rng, classes=len(LABELS)):
    """Randomized thresholds, greedy Gini splits, plurality leaves."""
    votes = [0] * classes
    for _, y in rows:
        votes[y] += 1
    n = len(rows)
    plurality = votes.index(max(votes))
    if votes[plurality] == n:
        return plurality

    # Uniformly sample columns without replacement by partial Fisher-Yates.
    width = len(rows[0][0])
    columns = list(range(width))
    best = None
    numerator, denominator = -1, 1
    for i in range(isqrt(width)):
        j = i + int(rng.random() * (width - i))
        columns[i], columns[j] = columns[j], columns[i]
        col = columns[i]
        values = [x[col] for x, _ in rows]
        lo, hi = min(values), max(values)
        if lo == hi:
            continue
        cut = lo + int(rng.random() * (hi - lo))
        left = [0] * classes
        for x, y in rows:
            if x[col] <= cut:
                left[y] += 1
        a = sum(left)
        b = n - a
        # Maximize sum of squared counts divided by child size, exactly.
        score = b * sum(v * v for v in left) + a * sum(
            (v - u) ** 2 for v, u in zip(votes, left, strict=True)
        )
        if score * denominator > numerator * a * b:
            numerator, denominator = score, a * b
            best = col, cut
    if best is None:
        return plurality
    col, cut = best
    lower = [r for r in rows if r[0][col] <= cut]
    upper = [r for r in rows if r[0][col] > cut]
    return col, cut, _tree(lower, rng, classes), _tree(upper, rng, classes)


def _predict(forest, row, labels=LABELS):
    votes = [0] * len(labels)
    for node in forest:
        while isinstance(node, tuple):
            col, cut, lower, upper = node
            node = lower if row[col] <= cut else upper
        votes[node] += 1
    return labels[votes.index(max(votes))]


def _predict_blocks(features, train_labels, test, classes=LABELS):
    require(set(train_labels).isdisjoint(test), "training and test overlap")
    require(len(classes) >= 2 and len(set(classes)) == len(classes), "invalid classes")
    training = [
        (x, classes.index(y))
        for i, labels in train_labels.items()
        for x, y in zip(features[i], labels, strict=True)
    ]
    rng = Random(SEED)
    forest = [_tree(training, rng, len(classes)) for _ in range(TREES)]
    return {i: [_predict(forest, x, classes) for x in features[i]] for i in test}


def _interval(correct):
    """Fixed-model whole-block bootstrap, preserving both link counts."""
    rng = Random(SEED)
    links = [[v for i, v in correct.items() if i % 2 == parity] for parity in (0, 1)]
    hits = sorted(
        sum(sum(rng.choices(group, k=len(group))) for group in links)
        for _ in range(DRAWS)
    )
    return [hits[(q * DRAWS - 1) // 1000] / (6 * len(correct)) for q in (25, 975)]


def _score(features, sessions, train, test, complete):
    labels = {i: [w["label"] for w in sessions[i]["windows"]] for i in train}
    predictions = _predict_blocks(features, labels, test)
    pairs = {
        i: [
            (w["label"], y)
            for w, y in zip(sessions[i]["windows"], predictions[i], strict=True)
        ]
        for i in test
    }
    result = {
        k: rates(p for i in ids for p in pairs[i]) for k, ids in partition(test).items()
    }
    if complete:
        result["bootstrap95"] = _interval(
            {i: sum(a == b for a, b in p) for i, p in pairs.items()}
        )
    return result


def run():
    fingerprints = {}
    report = {
        "trees": TREES,
        "seed": SEED,
        "features": len(_features([])),
        "bootstrap_draws": DRAWS,
    }
    for study, size in (("reference", 8), ("short", 12)):
        arms, failures, _ = checked_study(study, fingerprints)
        train = list(range(size))
        test = sorted(
            i
            for i in next(iter(arms.values()))
            if i >= size and all("windows" in runs[i] for runs in arms.values())
        )
        results = {
            "training": train,
            "held_out": test,
            "failures": failures,
            "window": {},
            "rank": {},
        }
        for name, sessions in arms.items():
            windows = {
                i: [_features(w["outer"]) for w in sessions[i]["windows"]]
                for i in train + test
            }
            ranks = {i: _ranks(rows) for i, rows in windows.items()}
            for mode, data in (("window", windows), ("rank", ranks)):
                results[mode][name] = _score(data, sessions, train, test, not failures)
        report[study] = results
    return report
