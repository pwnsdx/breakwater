#!/usr/bin/env python3
"""Optional temporal convolution sanity check on the anonymous synthetic corpora only.

Uses CPU PyTorch 2.10.0 and NumPy 2.4.2. The independent unit is a session.
No model weights, destinations, addresses or application data are saved.
"""

import argparse
from hashlib import sha256
import json
from statistics import mean
import sys

import numpy as np
import torch
from torch import nn

from blocks import BLOCK, SETS, allocate
from observe import paired
from stock import HERE, CORPORA, ARMS, LINKS, TASKS, plan, read
from analysis.observers import LABELS
from analysis.records import SEED, require

BINS = 180
REPEATS = (91, 1459, 8911)
EPOCHS = 24


def encode(windows, quantum, overhead):
    """Count packet events in 180 bins per window on each direction.

    Include total bytes and a phase within each bin. No duration, labels,
    session index, route indicator or negotiated period enter the model.
    The second half of the input is relative to the same session's mean.
    """
    x = np.zeros((len(windows), 10, BINS), dtype=np.float32)
    for i, window in enumerate(windows):
        for t, size in window:
            j = int(t / 10)
            side = 5 * int(size > 0)
            n = abs(size)
            category = 0 if n == overhead + 40 + quantum else 1 if n == overhead + 40 else 2
            x[i, side + category, j] += 1
            x[i, side + 3, j] += n / (overhead + 40 + quantum)
            x[i, side + 4, j] += t / 10 - j - 0.5
    x = np.arcsinh(x)
    return torch.from_numpy(np.concatenate([x, x - x.mean(axis=0, keepdims=True)], axis=1))


def network(classes):
    layers = []
    channels = 20
    for width, span in [(24, 7), (32, 5), (40, 5)]:
        layers += [nn.Conv1d(channels, width, span, padding=span // 2, bias=False),
                   nn.BatchNorm1d(width), nn.GELU(), nn.MaxPool1d(3), nn.Dropout(0.10)]
        channels = width
    layers += [nn.AdaptiveAvgPool1d(5), nn.Flatten(), nn.Linear(5 * channels, classes)]
    return nn.Sequential(*layers)


def fit(x, y, test, classes, seed):
    torch.manual_seed(seed)
    net = network(classes)
    optimizer = torch.optim.AdamW(net.parameters(), lr=0.003, weight_decay=0.01)
    schedule = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=EPOCHS)
    loss = nn.CrossEntropyLoss()
    for _ in range(EPOCHS):
        for batch in torch.randperm(len(x)).split(64):
            optimizer.zero_grad(set_to_none=True)
            loss(net(x[batch]), y[batch]).backward()
            optimizer.step()
        schedule.step()
    net.eval()
    with torch.inference_mode():
        return torch.cat([net(group).softmax(1) for group in test.split(64)])


def metrics(probs, truth, keys, classes):
    labels = truth.tolist()
    rows = probs.tolist()
    known = [label for i in range(0, len(rows), BLOCK)
             for label in allocate(rows[i:i + BLOCK], classes)]
    scores = {}
    chunk = len(labels) // len(keys)

    def store(name, result):
        require(len(result) == len(labels), "unexpected window count")
        scores[name] = {k: 100 * mean(result[i * chunk:(i + 1) * chunk]) for i, k in enumerate(keys)}

    store("ordinary", [int(i == j) for i, j in zip(labels, probs.argmax(1).tolist(), strict=True)])
    store("known_block", [int(i == j) for i, j in zip(labels, known, strict=True)])
    if classes == 3:
        idle = LABELS.index("idle")
        # Double the weight of the idle class in the test score. The
        # corresponding decision threshold corrects for the training prior.
        store("idle_active", [int((p[idle] >= 1 / 3) == (y == idle)) * (1.5 if y == idle else 0.75)
                              for p, y in zip(rows, labels, strict=True)])
    else:
        a, b = TASKS.index("gallery"), TASKS.index("bundle")
        store("equal_body", [int((p[a] >= p[b]) == (y == a)) * (classes / 2) if y in (a, b) else 0
                             for p, y in zip(rows, labels, strict=True)])
    return scores


def evaluate(name):
    corpus = CORPORA[name]
    path = HERE / (name + ".jsonl.gz")
    data = read(path, corpus)
    keys = [k for k in range(corpus.start, corpus.stop) if all(data[a][k][1] for a in ARMS)]
    train = [k for k in keys if k < corpus.split]
    test = [k for k in keys if k >= corpus.split]
    require(train and test and set(train).isdisjoint(test), "invalid split")
    labels = TASKS if corpus.tls else LABELS
    classes = len(labels)
    truth = torch.tensor([labels.index(label) for k in train + test for label in plan(k, corpus)[0]])
    for block in truth.split(BLOCK):
        require(torch.bincount(block, minlength=classes).tolist() == [BLOCK // classes] * classes,
                "unexpected block design")
    n = len(train) * corpus.windows
    train_y, test_y = truth[:n], truth[n:]
    result = {"sha256": sha256(path.read_bytes()).hexdigest(),
              "train": len(train), "test": len(test), "classes": classes}
    reports = {}
    for arm, q in ARMS.items():
        print(name, arm, file=sys.stderr, flush=True)
        x = torch.cat([encode(data[arm][k][1], q, corpus.envelope) for k in train + test])
        center = x[:n].mean((0, 2), keepdim=True)
        scale = x[:n].std((0, 2), keepdim=True).clamp(min=0.05)
        x = ((x - center) / scale).clamp(-12, 12)
        outputs = [fit(x[:n], train_y, x[n:], classes, SEED + seed) for seed in REPEATS]
        report = metrics(torch.stack(outputs).mean(0), test_y, test, classes)
        reports[arm] = report
        # Falsification control. Shuffle the training labels within each
        # six-window block while keeping the entire test set untouched.
        gen = torch.Generator().manual_seed(SEED)
        null_y = torch.cat([r[torch.randperm(BLOCK, generator=gen)] for r in train_y.split(BLOCK)])
        null = fit(x[:n], null_y, x[n:], classes, SEED + REPEATS[0])
        result[arm] = {
            "percent": {k: round(mean(p.values()), 2) for k, p in report.items()},
            "individual_percent": [round(100 * (p.argmax(1) == test_y).double().mean().item(), 2)
                                   for p in outputs],
            "shuffled_percent": round(100 * (null.argmax(1) == test_y).double().mean().item(), 2),
        }
    links = {k: LINKS[(k - corpus.start) % len(LINKS)][0] for k in test}
    result["paired"] = {m: paired(reports["reference"][m], reports["responsive"][m], links)
                        for m in reports["reference"]}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--set", choices=SETS, dest="corpus")
    parser.add_argument("--check", action="store_true", help="exact comparison on the original CPU build")
    args = parser.parse_args()
    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    torch.use_deterministic_algorithms(True)
    names = (args.corpus,) if args.corpus else SETS
    results = {name: evaluate(name) for name in names}
    if args.check:
        expected = json.loads((HERE / "temporal.json").read_text())
        require(results == {name: expected[name] for name in names}, "temporal model replay differs")
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
