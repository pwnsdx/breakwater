#!/usr/bin/env python3
"""Can an observer recover the direction or grouping of equal-size HTTPS transfers?"""

import argparse
from hashlib import sha256
import json
from statistics import mean

import blocks
from observe import paired
from stock import HERE, ARMS, LINKS, DIRECTION, RELEASE_DIRECTION, TRANSFERS, plan, read
from verification import check_programs
from analysis.records import SEED, require


def responses(labels, estimates, keys):
    """Report the six-way result and its two coarser interpretations."""
    scores = {"task": {}, "direction": {}, "layout": {}}
    for k in keys:
        left, right = labels[k], estimates[k]
        require(sorted(left) == sorted(TRANSFERS), "wrong workload")
        require(len(right) == 6 and all(name in TRANSFERS for name in right), "wrong prediction")
        project = (lambda x: x, lambda x: x.partition("_")[0], lambda x: x.partition("_")[2])
        for field, part in zip(scores, project, strict=True):
            scores[field][k] = 100 * mean(part(x) == part(y) for x, y in zip(left, right, strict=True))
    return scores


def joint(matrix, labels, train, test):
    features = {k: blocks.contextualize(windows) for k, windows in matrix.items()}
    predictions = blocks.classify(features, {k: labels[k] for k in train}, train, test, TRANSFERS)
    return responses(labels, predictions, test)


def neural(examples, labels, train, test):
    import torch
    from temporal import REPEATS, fit

    x = torch.cat([examples[k] for k in train + test])
    n = len(train) * len(TRANSFERS)
    center = x[:n].mean((0, 2), keepdim=True)
    scale = x[:n].std((0, 2), keepdim=True).clamp(min=0.05)
    x = ((x - center) / scale).clamp(-12, 12)
    assignments = {
        "task": ([TRANSFERS.index(name) for k in train for name in labels[k]], 6),
        "direction": ([int(name.startswith("post")) for k in train for name in labels[k]], 2),
        "layout": ([TRANSFERS.index(name) % 3 for k in train for name in labels[k]], 3),
    }
    scores = {}
    actual = [[TRANSFERS.index(name) for name in labels[k]] for k in test]
    for metric, (ids, classes) in assignments.items():
        y = torch.tensor(ids)
        predictions = [fit(x[:n], y, x[n:], classes, SEED + seed) for seed in REPEATS]
        rows = torch.stack(predictions).mean(0).reshape(len(test), 6, classes)
        guesses = rows.argmax(2).tolist()
        targets = {6: lambda t: t, 3: lambda t: t % 3, 2: lambda t: t // 3}
        scores[metric] = {
            k: 100 * mean(guess == targets[classes](idx) for guess, idx in zip(g, t, strict=True))
            for k, g, t in zip(test, guesses, actual, strict=True)
        }
        if classes == 6:
            joint_pred = {k: [TRANSFERS[i] for i in blocks.allocate(row, 6)]
                          for k, row in zip(test, rows.tolist(), strict=True)}
            scores.update({"joint_" + key: value
                           for key, value in responses(labels, joint_pred, test).items()})
    return scores


def evaluate(temporal=False, release=False):
    check_programs()
    path = HERE / ("release-direction.jsonl.gz" if release else "direction.jsonl.gz")
    corpus = RELEASE_DIRECTION if release else DIRECTION
    data = read(path, corpus)
    keys = [k for k in range(corpus.start, corpus.stop) if all(data[a][k][1] for a in ARMS)]
    train = [k for k in keys if k < corpus.split]
    test = [k for k in keys if k >= corpus.split]
    require(train and test and set(train).isdisjoint(test), "invalid split")
    truth = {k: plan(k, corpus)[0] for k in keys}
    report = {"sha256": sha256(path.read_bytes()).hexdigest(),
              "train": len(train), "test": len(test), "windows": len(test) * 6}
    scores = {}
    for arm, quantum in ARMS.items():
        if temporal:
            from temporal import encode
            features = {k: encode(data[arm][k][1], quantum, corpus.envelope) for k in keys}
            scores[arm] = neural(features, truth, train, test)
        else:
            features = {k: [blocks.interactions(w, quantum, corpus.envelope)
                            for w in data[arm][k][1]] for k in keys}
            scores[arm] = joint(features, truth, train, test)
        report[arm] = {m: round(mean(s.values()), 2) for m, s in scores[arm].items()}
    links = {k: LINKS[(k - corpus.start) % len(LINKS)][0] for k in test}
    report["paired"] = {m: paired(scores["reference"][m], scores["responsive"][m], links)
                        for m in scores["reference"]}
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--temporal", action="store_true", help="optional CPU PyTorch replay")
    parser.add_argument("--release", action="store_true")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.temporal:
        import torch
        torch.set_num_threads(1)
        torch.set_num_interop_threads(1)
        torch.use_deterministic_algorithms(True)
    report = evaluate(args.temporal, args.release)
    if args.check:
        name = "composition-temporal.json" if args.temporal else "composition.json"
        path = HERE / ("release-" + name if args.release else name)
        require(report == json.loads(path.read_text()), "direction replay changed")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
