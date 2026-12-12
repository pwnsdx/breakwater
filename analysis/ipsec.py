"""Offline five-arm IPsec comparison on the 16 ms link.

Compare only complete blocks and never replace a failed session. Fit observed
directions independently so the other side contributes no sizes or timestamps.
"""

from collections import Counter
import gzip
from hashlib import sha256
import json
from random import Random
import re
from statistics import median

from . import classify, metrics, observers, records
from .records import require

DATA = records.ROOT / "research" / "ipsec.jsonl.gz"
OFFSET = 7000
ARMS = ("stock", "padded", "clock", "hybrid", "economy")
BUILDS = {
    "charon",
    "charon-tfc",
    "swanctl",
    "shape",
    "client",
    "padded-entry",
    "openvpn",
}
TRAINING = range(8)
TEST = range(8, 24)
CENTROIDS = ("centroid", "upload_centroid", "download_centroid")
GATEWAY_FIELDS = ("in", "out", "proto_errors")


def order():
    rng = Random(records.SEED + OFFSET)
    for block in range(TEST.stop):
        arms = list(ARMS)
        rng.shuffle(arms)
        for arm in arms:
            yield block, arm


def _digest(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value)


def validate(rows):
    identities = None
    common = {"block", "arm", "link_ms", "jitter_ms"}
    for row, (block, arm) in zip(rows, order(), strict=True):
        require(
            type(row["block"]) is int and (row["block"], row["arm"]) == (block, arm),
            "unexpected block or arm order",
        )
        require((row["link_ms"], row["jitter_ms"]) == (16, 2), "unexpected link")
        if "failure" in row:
            require(
                set(row) == common | {"failure", "log_digest"}
                and isinstance(row["failure"], str)
                and row["failure"].strip()
                and _digest(row["log_digest"]),
                "invalid failure record",
            )
            continue
        require(
            set(row)
            == common
            | {"windows", "dummy", "source", "sha256", "gateway", "read_ahead"}
            and _digest(row["source"]),
            "invalid measurement record",
        )
        stamps = row["sha256"]
        require(
            isinstance(stamps, dict)
            and stamps.keys() == BUILDS
            and all(_digest(v) for v in stamps.values())
            and stamps["charon"] != stamps["charon-tfc"],
            "invalid build identifiers",
        )
        if identities is None:
            identities = stamps
        require(stamps == identities, "build changed")
        dummy = row["dummy"]
        require(
            type(dummy) is int and (dummy > 0 if arm == "clock" else dummy == 0),
            "unexpected dummy count",
        )
        gateway = row["gateway"]
        if arm == "economy":
            require(gateway is None, "unexpected gateway")
        else:
            require(
                isinstance(gateway, dict)
                and gateway.keys() == set(GATEWAY_FIELDS)
                and all(type(n) is int for n in gateway.values())
                and min(gateway["in"], gateway["out"]) > 0
                and gateway["proto_errors"] >= 0,
                "invalid gateway counters",
            )
        require(
            type(row["read_ahead"]) is bool
            if arm in ("hybrid", "economy")
            else row["read_ahead"] is None,
            "invalid read-ahead decision",
        )
        records.check_windows(row, OFFSET)


def load():
    blob = DATA.read_bytes()
    require(
        DATA.with_name("ipsec.sha256").read_text().split()
        == [sha256(blob).hexdigest(), DATA.name],
        "IPsec dataset checksum mismatch",
    )
    rows = [json.loads(line) for line in gzip.decompress(blob).splitlines()]
    validate(rows)
    return rows


def _directional_centroid(by_id, test, sign):
    def features(i):
        for w in by_id[i]["windows"]:
            packets = [(t, n) for t, n in w["outer"] if sign * n > 0]
            yield w["label"], classify._features(packets, False)[0]

    training = {label: [] for label in observers.LABELS}
    for i in TRAINING:
        for label, x in features(i):
            training[label].append(x)
    model = classify._Classifier(training)
    return {i: [model.centroid(x) for _, x in features(i)] for i in test}


def _predictions(by_id, test):
    ids = [*TRAINING, *test]
    guesses = classify.evaluate(
        [by_id[i] for i in ids], list(TRAINING), test, timing=True
    )
    guesses["upload_centroid"] = _directional_centroid(by_id, test, -1)
    guesses["download_centroid"] = _directional_centroid(by_id, test, 1)
    truth = {i: [w["label"] for w in by_id[i]["windows"]] for i in TRAINING}
    values = {
        i: [observers._features(w["outer"]) for w in by_id[i]["windows"]] for i in ids
    }
    guesses["window_forest"] = observers._predict_blocks(values, truth, test)
    guesses["rank_forest"] = observers._predict_blocks(
        {i: observers._ranks(v) for i, v in values.items()}, truth, test
    )
    return guesses


def _traffic(samples, sign):
    sizes = Counter(
        abs(n) for row in samples.values() for n in row["packets"] if n * sign > 0
    )
    mode = min(sizes, key=lambda n: (-sizes[n], n))
    return dict(
        packets=sizes.total(),
        bytes=sum(n * count for n, count in sizes.items()),
        distinct_sizes=len(sizes),
        min_bytes=min(sizes),
        max_bytes=max(sizes),
        modal_bytes=mode,
        modal_packets=sizes[mode],
    )


def _measure(by_id, test, fit):
    guesses = _predictions(by_id, test) if fit else {}
    samples = {i: metrics.measure(by_id[i], guesses) for i in test}
    summary = metrics.summarize(samples, test)
    # The earlier OpenVPN summary assumes a full packet is 1,016 bytes.
    for key in ("down_full", "down_partial", "down_small", "up_full", "strongest"):
        del summary[key]
    summary["traffic"] = dict(up=_traffic(samples, -1), down=_traffic(samples, 1))
    # Each label occupies two windows of 1.8 s per session.
    summary["mb_hour_by_label"] = {
        label: sum(
            abs(n)
            for i in test
            for w in by_id[i]["windows"]
            if w["label"] == label
            for _, n in w["outer"]
        )
        / (1000 * len(test))
        for label in observers.LABELS
    }
    # Session counts include warm-up outside the six capture windows.
    summary["session_dummy_sends"] = sum(by_id[i]["dummy"] for i in test)
    blocks = {
        "outer_bytes": [sum(map(abs, row["packets"])) for row in samples.values()]
    }
    for direction, sign in (("up", -1), ("down", 1)):
        blocks[f"{direction}_burst_p95_ms"] = [
            metrics.p95(
                t
                for label, n, t in row["deliveries"]
                if label == "burst" and n * sign > 0
            )
            for row in samples.values()
        ]
    if fit:
        for model in CENTROIDS:
            blocks[model + "_correct"] = [
                sum(y == guess for y, guess in row["pairs"][model])
                for row in samples.values()
            ]
    summary["by_block"] = blocks
    return summary


def _compare(reference, candidate):
    """Report differences in held-out order. A win means the candidate was lower."""
    result = {}
    for key, base in reference["by_block"].items():
        values = [
            round(a - b, 3)
            for a, b in zip(base, candidate["by_block"][key], strict=True)
        ]
        result[key] = dict(
            reductions=values,
            median_reduction=median(values),
            wins=sum(d > 0 for d in values),
            losses=sum(d < 0 for d in values),
            ties=values.count(0),
        )
    return result


def _diagnostics(group):
    """Include every completed session, even those outside the matched test set."""
    counters = [r["gateway"] for r in group.values() if r["gateway"] is not None]
    return dict(
        sessions=len(group),
        session_dummy_sends=sum(r["dummy"] for r in group.values()),
        gateway={k: sum(c[k] for c in counters) for k in GATEWAY_FIELDS}
        if counters
        else None,
        # The namespace-wide error counter is not specific to dummy packets.
        proto_error_mismatch_blocks=sorted(
            i
            for i, r in group.items()
            if r["gateway"] is not None and r["gateway"]["proto_errors"] != r["dummy"]
        ),
        read_ahead_disabled=sorted(
            i for i, r in group.items() if r["read_ahead"] is False
        ),
    )


def _native_lengths(group):
    """Post hoc check of the downlink against the expected ESP-in-UDP envelope.

    Sorting intentionally ignores packet order. This calculation uses the known
    synthetic workload, which is unavailable to the passive classifiers.
    """
    matches = total = 0
    for row in group.values():
        for window in row["windows"]:
            # Inner IPv4 + UDP add 28. Include the two-byte ESP trailer, then
            # align to four bytes. Outer IP, UDP, ESP, IV and tag add 60.
            expected = sorted(
                60 + 4 * ((n + 28 + 2 + 3) // 4) for _, n in window["clear"] if n > 0
            )
            observed = sorted(n for _, n in window["outer"] if n > 0)
            total += 1
            matches += expected == observed
    return dict(windows=total, matching_download_sizes=matches)


def _both_enabled(completed, test):
    """Post hoc check for startup differences. Preserve the full primary fit."""
    arms = ("hybrid", "economy")
    ids = [i for i in test if all(completed[a][i]["read_ahead"] for a in arms)]
    delay = {}
    if ids:
        for a in arms:
            delays = _measure(completed[a], ids, fit=False)["latency_ms"]
            delay[a] = delays["down_burst"]
    return dict(blocks=ids, down_burst_ms=delay)


def cohort(rows):
    completed = {
        arm: {r["block"]: r for r in rows if r["arm"] == arm and "windows" in r}
        for arm in ARMS
    }
    matched = set.intersection(*(set(group) for group in completed.values()))
    train = sorted(matched.intersection(TRAINING))
    test = sorted(matched.intersection(TEST))
    fit = len(train) == len(TRAINING) and bool(test)
    deliveries = {
        arm: sum(len(w["delay_ms"]) for r in group.values() for w in r["windows"])
        for arm, group in completed.items()
    }
    result = dict(
        attempted=len(rows),
        completed={a: len(group) for a, group in completed.items()},
        failures=[
            {key: r[key] for key in ("block", "arm", "failure")}
            for r in rows
            if "failure" in r
        ],
        verified_datagrams=sum(deliveries.values()),
        verified_by_arm=deliveries,
        exploratory_diagnostics={
            a: _diagnostics(group) for a, group in completed.items()
        },
        exploratory_native_lengths={
            a: _native_lengths(completed[a]) for a in ("stock", "padded", "clock")
        },
        exploratory_both_enabled=_both_enabled(completed, test),
        training=train,
        held_out=test,
        classifiers_fit=fit,
        measurements={},
        paired={},
    )
    if test:
        stats = {arm: _measure(group, test, fit) for arm, group in completed.items()}
        result["measurements"] = stats
        comparisons = [(a, "stock") for a in ARMS[1:]] + [("hybrid", "economy")]
        result["paired"] = {
            f"{a}_vs_{b}": _compare(stats[b], stats[a]) for a, b in comparisons
        }
    return result


def run():
    return cohort(load())
