"""Replay the three-session economy diagnostics, keeping each round independent."""

from itertools import pairwise
from math import ceil
from statistics import mean, median, pstdev

from .classify import _Classifier


def _features(packets):
    values = []
    for sign in (-1, 1):
        times = []
        sizes = []
        for ms, size in packets:
            if sign * size > 0:
                times.append(ms)
                sizes.append(abs(size))
        # Historical diagnostics counted a missing gap as one short gap.
        gaps = [b - a for a, b in pairwise(times)] or [0]
        values.extend(
            [
                len(sizes),
                sum(sizes),
                len(set(sizes)),
                sum(s <= 128 for s in sizes),
                mean(gaps),
                pstdev(gaps),
                sum(gap < 5 for gap in gaps),
            ]
        )
    return values


def _correct(sessions):
    folds = [
        [(w["label"], _features(w["outer"])) for w in session["windows"]]
        for session in sessions
    ]
    correct = 0
    for held_out, test in enumerate(folds):
        train = {"idle": [], "steady": [], "burst": []}
        for index, fold in enumerate(folds):
            if index != held_out:
                for label, features in fold:
                    train[label].append(features)
        model = _Classifier(train)
        correct += sum(model.centroid(x) == label for label, x in test)
    return correct


def pooled(rows: list[dict]) -> dict:
    """Combine raw delay observations and sum independently scored rounds."""
    delays = {"idle": [], "steady": [], "burst": []}
    correct = total = duration_ms = outer_bytes = 0
    for row in rows:
        correct += _correct(row["sessions"])
        for session in row["sessions"]:
            for window in session["windows"]:
                total += 1
                duration_ms += row["window_ms"]
                delays[window["label"]].extend(window["delay_ms"])
                outer_bytes += sum(abs(size) for _, size in window["outer"])

    burst = sorted(delays["burst"])
    return {
        "correct": correct,
        "total": total,
        "delivered": sum(map(len, delays.values())),
        "burst_p95_ms": burst[ceil(0.95 * len(burst)) - 1],
        "burst_median_ms": median(burst),
        "steady_median_ms": median(delays["steady"]),
        "mb_hour": outer_bytes * 3.6 / duration_ms,
        "bytes_window": outer_bytes / total,
    }


def history(rows: list[dict]) -> dict[str, dict]:
    """Summarize each diagnostic by its original filename stem."""
    return {row["name"]: pooled([row]) for row in rows}
