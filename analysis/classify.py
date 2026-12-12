"""Replay the window classifiers for one arm using only outer packet traces."""

from itertools import chain, pairwise
from math import fsum
from statistics import mean, pstdev


def _features(packets, timing, *, bins_100ms=18):
    """Return the summary vector and, when requested, its timing extension."""
    summary = []
    detail = []
    for sign in (-1, 1):
        times = []
        sizes = []
        bins = [0] * bins_100ms
        if timing:
            counts = [0] * 48
            volumes = [0] * 48
        for ms, signed_bytes in packets:
            size = sign * signed_bytes
            if size <= 0:
                continue
            times.append(ms)
            sizes.append(size)
            bins[min(int(ms // 100), bins_100ms - 1)] += 1
            if timing and 0 <= ms <= 1800:
                index = int(ms // 38)
                counts[index] += 1
                volumes[index] += size

        # Restore the trace's microsecond precision before applying the 5 ms cutoff.
        gaps = [round(b - a, 3) for a, b in pairwise(times)]
        summary.extend(
            [
                len(sizes),
                sum(sizes),
                len(set(sizes)),
                sum(s <= 128 for s in sizes),
                mean(gaps) if gaps else 0,
                pstdev(gaps) if gaps else 0,
                sum(gap < 5 for gap in gaps),
                max(bins),
                bins.count(0),
            ]
        )
        if timing:
            detail.extend(counts)
            detail.extend(volumes)
    return summary, summary + detail if timing else []


class _Classifier:
    """Fit centroids and coordinate scales. Group order breaks all ties."""

    def __init__(self, groups):
        if not all(groups.values()):
            raise ValueError("each class needs at least one training window")
        self.groups = groups
        rows = chain.from_iterable(groups.values())
        self.scales = [pstdev(column) or 1 for column in zip(*rows, strict=True)]
        self.centers = {
            label: [mean(column) for column in zip(*samples, strict=True)]
            for label, samples in groups.items()
        }

    def _distance(self, a, b):
        return fsum(
            ((x - y) / scale) ** 2
            for x, y, scale in zip(a, b, self.scales, strict=True)
        )

    def centroid(self, row):
        return min(
            self.groups, key=lambda label: self._distance(row, self.centers[label])
        )

    def knn3(self, row):
        # A stable distance sort preserves group order for equidistant neighbors.
        distances = [
            (self._distance(row, sample), label)
            for label, samples in self.groups.items()
            for sample in samples
        ]
        distances.sort(key=lambda pair: pair[0])
        votes = [label for _, label in distances[:3]]
        return max(self.groups, key=votes.count)


def evaluate(
    records: list[dict], train: list[int], test: list[int], timing: bool
) -> dict[str, dict[int, list[str | None]]]:
    """Predict in recorded window order, preserving idle slots in even_burst."""
    sessions = {record["block"]: record["windows"] for record in records}
    if len(sessions) != len(records):
        raise ValueError("expected one session per block")
    if set(train).intersection(test):
        raise ValueError("training and test blocks overlap")

    def rows(block):
        for window in sessions[block]:
            yield window["label"], *_features(window["outer"], timing)

    groups = {"idle": [], "even": [], "burst": []}
    detailed = {label: [] for label in groups}
    for block in train:
        for label, summary, extended in rows(block):
            groups[label].append(summary)
            if timing:
                detailed[label].append(extended)

    three = _Classifier(groups)
    patterns = _Classifier({"even": groups["even"], "burst": groups["burst"]})
    activity = _Classifier(
        {
            "idle": groups["idle"] * 2,
            "active": groups["even"] + groups["burst"],
        }
    )
    results = {"centroid": {}, "knn3": {}, "even_burst": {}, "idle_active": {}}
    if timing:
        timed = _Classifier(detailed)
        results["timing_centroid"] = {}

    for block in test:
        samples = list(rows(block))
        results["centroid"][block] = [three.centroid(x) for _, x, _ in samples]
        results["knn3"][block] = [three.knn3(x) for _, x, _ in samples]
        results["even_burst"][block] = [
            None if label == "idle" else patterns.centroid(x) for label, x, _ in samples
        ]
        results["idle_active"][block] = [activity.centroid(x) for _, x, _ in samples]
        if timing:
            results["timing_centroid"][block] = [
                timed.centroid(x) for _, _, x in samples
            ]
    return results
