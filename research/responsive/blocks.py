#!/usr/bin/env python3
"""A lab-aware observer knows the multiset of tasks in each six-window block."""

import argparse
from bisect import bisect_right
from functools import lru_cache
from hashlib import sha256
from itertools import pairwise, permutations
import json
from random import Random
from statistics import median, mean

from observe import paired
from stock import HERE, CORPORA, ARMS, LINKS, TASKS, plan, read
from analysis import observers
from analysis.records import SEED, require

SETS = ("outer-final", "busy-final", "ike-final", "http", "tls")
BLOCK = 6


def describe(values):
    seq = sorted(values)
    if not seq:
        return (0,) * 8
    middle = seq[len(seq) // 2]
    return (len(seq), sum(seq), sum(abs(x - middle) for x in seq),
            *(seq[(len(seq) - 1) * p // 100] for p in (1, 25, 50, 95, 100)))


def interactions(packets, quantum, overhead):
    """Integer microseconds on the same rescaled axis as the primary observers."""
    trace = [(round(1000 * t), n) for t, n in packets]
    empty = 40 + overhead
    full = empty + quantum
    times = {s: [t for t, n in trace if n * s == full] for s in (-1, 1)}
    gaps = [b - a for a, b in pairwise(times[-1])]
    period = max(1, round(median(gaps))) if gaps else 1
    row = []
    for s in (-1, 1):
        large = times[s]
        other = times[-s]
        residuals = [b - a - period for a, b in pairwise(large)]
        previous = []
        for t in large:
            i = bisect_right(other, t)
            if i:
                previous.append(t - other[i - 1])
        for series in (residuals, previous, [abs(x) for x in residuals]):
            row.extend(describe(series))
        direction = [(t, n * s) for t, n in trace if n * s > 0]
        for kind in (0, 1, 2):
            # Empty, full, everything else (including partial data and SACKs).
            bins = [0] * 12
            at = []
            for t, n in direction:
                if kind == (0 if n == empty else 1 if n == full else 2):
                    bins[min(t // 150_000, 11)] += 1
                    at.append(t)
            row.extend(bins)
            row.extend(describe(b - a for a, b in pairwise(at)))
        # Signed lead/lag of full-sized packets at 75 ms boundaries.
        lead = [bisect_right(large, t) - bisect_right(other, t)
                for t in range(75_000, 1_800_001, 75_000)]
        row.extend(lead)
        row.extend(describe(b - a for a, b in pairwise(lead)))
    return tuple(row)


def contextualize(windows):
    """Only unlabelled windows within this block enter the ranks."""
    require(len(windows) % BLOCK == 0, "partial block")
    ranked = []
    for pos in range(0, len(windows), BLOCK):
        ranked.extend(observers._ranks(windows[pos:pos + BLOCK]))
    return ranked


def votes(forest, row, count):
    counts = [0] * count
    for node in forest:
        while isinstance(node, tuple):
            col, cut, lower, upper = node
            node = lower if row[col] <= cut else upper
        counts[node] += 1
    return counts


@lru_cache(maxsize=2)
def allocations(classes):
    require(classes in (3, 6), "unsupported design")
    return sorted(set(permutations(list(range(classes)) * (BLOCK // classes))))


def allocate(block, classes):
    require(len(block) == BLOCK, "partial block")
    # Maximize the sum of votes under the known multiplicity. A tie is
    # resolved lexicographically, independently of the workload order.
    return max(allocations(classes), key=lambda order:
               sum(row[y] for row, y in zip(block, order, strict=True)))


def classify(features, targets, train, test, labels):
    require(train and test and set(train).isdisjoint(test), "invalid split")
    rows = [(x, labels.index(y)) for k in train
            for x, y in zip(features[k], targets[k], strict=True)]
    rng = Random(SEED)
    forest = [observers._tree(rows, rng, len(labels)) for _ in range(observers.TREES)]
    guesses = {}
    for k in test:
        ballots = [votes(forest, x, len(labels)) for x in features[k]]
        guesses[k] = [labels[i] for j in range(0, len(ballots), BLOCK)
                      for i in allocate(ballots[j:j + BLOCK], len(labels))]
    return guesses


def evaluate(name, src=HERE):
    corpus = CORPORA[name]
    path = src / (name + ".jsonl.gz")
    data = read(path, corpus)
    keys = [k for k in range(corpus.start, corpus.stop)
            if all(data[arm][k][1] is not None for arm in ARMS)]
    train = [k for k in keys if k < corpus.split]
    test = [k for k in keys if k >= corpus.split]
    labels = TASKS if corpus.tls else observers.LABELS
    truth = {k: plan(k, corpus)[0] for k in keys}
    design = sorted(list(labels) * (BLOCK // len(labels)))
    require(all(sorted(row[j:j + BLOCK]) == design for row in truth.values()
                for j in range(0, len(row), BLOCK)), "unbalanced block")
    result = {
        "sha256": sha256(path.read_bytes()).hexdigest(),
        "train": len(train), "test": len(test), "windows": len(test) * corpus.windows,
        "chance_percent": round(100 / len(labels), 2),
    }
    per_session = {}
    for a, q in ARMS.items():
        features = {k: contextualize([interactions(w, q, corpus.envelope)
                                     for w in data[a][k][1]]) for k in keys}
        guesses = classify(features, {k: truth[k] for k in train}, train, test, labels)
        hits = {k: sum(x == y for x, y in zip(truth[k], guesses[k], strict=True)) for k in test}
        per_session[a] = {k: v * 100 / corpus.windows for k, v in hits.items()}
        result[a] = {"correct": sum(hits.values()), "percent": round(mean(per_session[a].values()), 2)}
    links = {k: LINKS[(k - corpus.start) % len(LINKS)][0] for k in keys}
    result["paired"] = paired(per_session["reference"], per_session["responsive"], links)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--set", choices=SETS, dest="corpus")
    args = parser.parse_args()
    result = {k: evaluate(k) for k in ((args.corpus,) if args.corpus else SETS)}
    if args.check:
        expected = json.loads((HERE / "blocks.json").read_text())
        require(all(v == expected[k] for k, v in result.items()), "block replay changed")
        if not args.corpus:
            require(result == expected, "corpus list changed")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
