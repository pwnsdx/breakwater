"""Session-held-out comparisons using only direction, size and packet time."""

from itertools import pairwise
from pathlib import Path
from random import Random
from statistics import mean, median
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from analysis import observers
from analysis.classify import _Classifier, _features
from analysis.metrics import rates
from analysis.records import SEED, require

DRAWS = 5000
WINDOW_MS = 1800


def features(packets, quantum, envelope=64):
    """Add full, empty and partial segment counts to the published observer."""
    row = list(observers._features(packets))
    for sign in (-1, 1):
        times = [t for t, n in packets if sign * n > 0]
        sizes = [abs(n) for t, n in packets if sign * n > 0]
        # 64 bytes for the projection, 56 for the measured UDP entry.
        empty = 40 + envelope
        full = quantum + empty
        partial = [t for t, n in packets if empty < n * sign < full]
        gaps = [b - a for a, b in pairwise(times)]
        typical = median(gaps) if gaps else 0
        row.extend(
            (
                sum(abs(d - typical) for d in gaps),
                len(partial),
                sizes.count(full),
                sizes.count(empty),
            )
        )
        for start in range(0, WINDOW_MS, 150):
            row.append(sum(start <= t < start + 150 for t in partial))
    return tuple(row)


def predictions(windows, truth, train, test, quantum, envelope=64):
    """Fit fresh observers per arm. Neither session IDs nor link labels are features."""
    require(set(train).isdisjoint(test), "training and test sessions overlap")
    matrix, short, timing = {}, {}, {}
    for key in train + test:
        packets = windows[key]
        require(len(packets) == len(truth[key]), "wrong window count")
        matrix[key] = [features(w, quantum, envelope) for w in packets]
        short[key], timing[key] = zip(*(_features(w, True) for w in packets), strict=True)

    def centroid(table):
        groups = {label: [] for label in observers.LABELS}
        for key in train:
            for label, row in zip(truth[key], table[key], strict=True):
                groups[label].append(row)
        model = _Classifier(groups)
        return {key: [model.centroid(x) for x in table[key]] for key in test}

    forest = observers._predict_blocks(matrix, {i: truth[i] for i in train}, test)
    # Train idle versus active directly. Duplicate only the training idle
    # windows to balance the two classes. Use "even" as the active class ID.
    weighted, binary = {}, {}
    for key in train:
        weighted[key], binary[key] = [], []
        for x, label in zip(matrix[key], truth[key], strict=True):
            count = 2 if label == "idle" else 1
            weighted[key].extend([x] * count)
            binary[key].extend(["idle" if label == "idle" else "even"] * count)
    active = observers._predict_blocks({**matrix, **weighted}, binary, test)
    return {
        "forest": forest,
        "centroid": centroid(short),
        "timing_centroid": centroid(timing),
        "idle_active": active,
    }


def score(truth, predicted):
    """Keep the confusion matrices and one balanced accuracy per session."""
    metrics, per_session = {}, {}
    for name, guesses in predicted.items():
        pairs = []
        per_session[name] = {}

        def label(y):
            if name == "idle_active":
                return "idle" if y == "idle" else "active"
            return y

        for key, block in guesses.items():
            observations = [
                (label(y), label(p)) for y, p in zip(truth[key], block, strict=True)
            ]
            pairs.extend(observations)
            per_session[name][key] = 100 * rates(observations)["balanced"]
        result = rates(pairs)
        metrics[name] = {
            "balanced_percent": round(100 * result["balanced"], 2),
            "confusion": result["confusion"],
        }
    return metrics, per_session


def paired(reference, candidate, links):
    """Paired, link-stratified session bootstrap. The fitted models stay fixed."""
    common = sorted(set(reference) & set(candidate))
    require(common, "no paired test sessions")
    groups = {}
    for key in common:
        groups.setdefault(links[key], []).append(candidate[key] - reference[key])
    rng = Random(SEED)
    distribution = sorted(
        sum(sum(rng.choices(values, k=len(values))) for values in groups.values())
        / len(common)
        for _ in range(DRAWS)
    )
    return {
        "sessions": len(common),
        "delta_pp": round(mean(candidate[k] - reference[k] for k in common), 2),
        "percentile_95_pp": [round(distribution[i], 2) for i in (124, 4874)],
    }
