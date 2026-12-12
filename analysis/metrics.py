"""Block-wise inference and descriptive measurements on the released traces."""

from collections import Counter
import math
from random import Random
from statistics import median, mean

from .classify import evaluate
from .records import SEED, require

MODELS = ("centroid", "knn3", "timing_centroid")


def p95(values):
    seq = sorted(values)
    return seq[(95 * len(seq) - 1) // 100]


def strict_wins(reductions, margin=0):
    """Count ties against improvement, retaining them in the denominator."""
    n = len(reductions)
    wins = sum(d > margin for d in reductions)
    return {
        "wins": wins,
        "pairs": n,
        "ties": reductions.count(margin),
        "p": sum(math.comb(n, k) for k in range(wins, n + 1)) / (1 << n),
    }


def rates(pairs):
    matrix = Counter(pairs)
    labels = sorted({y for y, _ in matrix})
    table = {y: {p: matrix[y, p] for p in labels} for y in labels}
    correct = sum(table[y][y] for y in labels)
    n = matrix.total()
    return dict(
        correct=correct,
        total=n,
        accuracy=correct / n,
        balanced=mean(table[y][y] / sum(table[y].values()) for y in labels),
        confusion=table,
    )


def measure(session, models):
    output = {}
    block = session["block"]
    for key, by_id in models.items():
        pairs = []
        for win, guess in zip(session["windows"], by_id[block], strict=True):
            if guess is None:
                continue
            label = win["label"]
            if key == "idle_active" and label != "idle":
                label = "active"
            pairs.append((label, guess))
        output[key] = pairs
    data = [
        (w["label"], signed, ms)
        for w in session["windows"]
        for (_, signed), ms in zip(w["clear"], w["delay_ms"], strict=True)
    ]
    wire = [signed for w in session["windows"] for _, signed in w["outer"]]
    return dict(pairs=output, deliveries=data, packets=wire)


def summarize(rows, ids):
    selected = [rows[i] for i in ids]
    packets = [size for row in selected for size in row["packets"]]
    data = [event for row in selected for event in row["deliveries"]]
    cost = sum(map(abs, packets))
    payload = sum(abs(n) for _, n, _ in data)
    models = {
        name: rates(pair for row in selected for pair in row["pairs"][name])
        for name in selected[0]["pairs"]
    }
    latency = {}
    for direction, sign in [("up", -1), ("down", 1), ("both", 0)]:
        for label in ["even", "burst", "all"]:
            sample = [
                t
                for y, n, t in data
                if (not sign or sign * n > 0) and (y == label or label == "all")
            ]
            latency[direction + "_" + label] = dict(
                n=len(sample), median=median(sample), p95=p95(sample)
            )
    return dict(
        sessions=len(ids),
        delivered=len(data),
        outer_bytes=cost,
        payload_bytes=payload,
        ratio=cost / payload,
        mb_hour=cost / len(ids) / 3000,
        models=models,
        strongest=max(
            (models[m]["accuracy"] for m in MODELS if m in models), default=None
        ),
        latency_ms=latency,
        down_full=packets.count(1016),
        down_partial=sum(128 < n < 1016 for n in packets),
        down_small=sum(0 < n <= 128 for n in packets),
        up_full=packets.count(-1016),
    )


def partition(ids):
    return {
        "all": ids,
        "16": [i for i in ids if i % 2 == 0],
        "32": [i for i in ids if i % 2],
    }


def fit_sessions(grouped, timing):
    training = list(range(12 if timing else 8))
    available = sorted(
        i
        for i in next(iter(grouped.values()))
        if i not in training and all("windows" in runs[i] for runs in grouped.values())
    )
    summaries, blocks = {}, {}
    for arm, runs in grouped.items():
        fits = evaluate(
            [runs[i] for i in training + available], training, available, timing
        )
        rows = {i: measure(runs[i], fits) for i in available}
        summaries[arm] = {
            k: summarize(rows, subset) for k, subset in partition(available).items()
        }
        metrics = {}
        for i in available:
            row = summarize(rows, [i])
            metrics[i] = dict(
                correct=row["models"]["centroid"]["correct"],
                ratio=row["ratio"],
                burst_ms=row["latency_ms"]["both_burst"]["p95"],
                down_ms=row["latency_ms"]["down_burst"]["p95"],
                hits=[row["models"][k]["correct"] for k in MODELS if k in fits],
            )
        blocks[arm] = metrics
    return summaries, blocks, available


def head_to_head(blocks):
    outcomes = {}
    for other in ("mirror", "paired"):
        outcomes[other] = {}
        for field in ("correct", "ratio", "burst_ms"):
            savings = [
                value[field] - blocks["economy"][i][field]
                for i, value in blocks[other].items()
            ]
            test = strict_wins(savings)
            test.update(
                passed=test["p"] <= 0.05 / 6,
                median_economy_minus_reference=-median(savings),
            )
            outcomes[other][field] = test
    return outcomes


def privacy_screen(blocks, ids):
    """Conditional paired bootstrap. Never split the six windows in a block."""
    gen = Random(SEED)
    strata = [[i for i in ids if i % 2 == parity] for parity in range(2)]

    def best(arm, sample):
        columns = zip(*(blocks[arm][i]["hits"] for i in sample), strict=True)
        return max(map(sum, columns))

    def difference(sample):
        return (
            100 * (best("after", sample) - best("before", sample)) / (6 * len(sample))
        )

    def draw():
        return [
            i for group in strata if group for i in gen.choices(group, k=len(group))
        ]

    upper = p95(difference(draw()) for _ in range(10000))
    return dict(change_pp=difference(ids), upper_pp=upper, below_margin=upper < 5)


def paired(blocks, ids, complete):
    # The source clock was rounded to the nearest microsecond.
    reductions = [
        round(blocks["before"][i]["down_ms"] * 1000)
        - round(blocks["after"][i]["down_ms"] * 1000)
        for i in ids
    ]
    result = dict(
        pairs=len(ids),
        wins=sum(d > 19000 for d in reductions),
        median_reduction_ms=median(reductions) / 1000,
        reductions_ms=[v / 1000 for v in reductions],
    )
    if complete:
        result.update(
            sign=strict_wins(reductions, 19000), privacy=privacy_screen(blocks, ids)
        )
    return result


def message_cost(groups):
    output = {}
    for arm, runs in groups.items():
        raw = []
        for row in runs.values():
            active = row["outer"][row["active"]]
            large = sum(abs(n) >= 1340 for _, n in active)
            if arm != "economy":
                require(large >= 540, "cell count inconsistent with bound")
            raw.append(
                dict(
                    block=row["block"],
                    active=sum(abs(n) for _, n in active),
                    total=sum(abs(n) for trace in row["outer"] for _, n in trace),
                    large=large,
                )
            )
        output[arm] = dict(
            delivered=sum(len(row["delivery_ms"]) for row in runs.values()),
            p95=p95(t for row in runs.values() for t in row["delivery_ms"]),
            minimum_large=min(v["large"] for v in raw),
            active_mean=mean(v["active"] for v in raw),
            total_mean=mean(v["total"] for v in raw),
            total_max=max(v["total"] for v in raw),
            blocks=raw,
        )
    return output


def period_check(runs, ids):
    """Post hoc active-only classification using a known 385 ms period."""
    import cmath

    def scores(indices):
        for i in indices:
            for w in runs[i]["windows"]:
                if w["label"] == "idle":
                    continue
                times = [t for t, n in w["outer"] if n > 0]
                z = sum(cmath.exp(2j * math.pi * t / 385) for t in times)
                yield w["label"], abs(z) / max(1, len(times))

    train = list(scores(range(12)))
    centers = {
        label: mean(x for y, x in train if y == label) for label in ("even", "burst")
    }
    return rates(
        (y, min(centers, key=lambda k: abs(x - centers[k]))) for y, x in scores(ids)
    )
