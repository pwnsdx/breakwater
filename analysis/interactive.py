"""Reconstruct the synthetic dependency experiment and score complete matches."""

from collections import Counter
import gzip
from hashlib import sha256
import json
from random import Random
import re
from statistics import median

from .classify import _Classifier, _features
from .metrics import p95, rates
from .read_ahead import calibration_ms
from .records import ROOT, SEED, read, require, trace_ok

RESEARCH = ROOT / "research"
ARMS = ("before", "after", "openvpn", "paired")
LABELS = ("idle", "serial", "parallel")
WINDOW_US = 2_800_000


def order():
    rng = Random(SEED + 4000)
    for i in range(32):
        arms = list(ARMS if i < 24 else ARMS[:2])
        rng.shuffle(arms)
        for arm in arms:
            yield arm, i


def plan(i, *, offset=4000):
    rng = Random(SEED + offset + i)
    labels = list(LABELS)
    rng.shuffle(labels)
    return labels, [
        (-rng.randint(80, 220), rng.randint(320, 620), rng.randint(480, 960))
        for _ in range(4)
    ]


def check_exchange(window, sizes):
    trace_ok(window["outer"], WINDOW_US)
    events = window["events"]
    label = window["label"]
    require(len(events) == (0 if label == "idle" else 12), "wrong message count")
    delivery = {}
    prev = 0
    for q, part, t, n, end in events:
        require(
            q in range(4) and part in range(3) and (q, part) not in delivery,
            "unexpected message",
        )
        require(
            n == sizes[q][part] and prev <= t < end < WINDOW_US,
            "bad message size or time",
        )
        if part:
            ready = delivery.get((q, 0), WINDOW_US)
        elif q and label == "serial":
            ready = max(delivery.get((q - 1, k), WINDOW_US) for k in (1, 2))
        else:
            ready = 0
        require(ready <= t, "causality violation")
        delivery[q, part] = end
        prev = t
    if label == "parallel":
        require([e[1] for e in events[:4]] == [0] * 4, "parallel fanout missing")


def expected_builds():
    # Compare digests to the original measurements, never a saved report.
    reference = {r["arm"]: r["sha256"] for r in read("reference") if r["block"] == 0}
    revised = next(
        r["sha256"] for r in read("short") if r["build"] == "after" and r["block"] == 0
    )
    return dict(
        before=reference["economy"],
        after=revised,
        openvpn=reference["openvpn"],
        paired=reference["paired"],
    )


def load():
    blob = (RESEARCH / "interactive.jsonl.gz").read_bytes()
    require(
        (RESEARCH / "SHA256SUMS").read_text().strip()
        == sha256(blob).hexdigest() + "  interactive.jsonl.gz",
        "interactive data changed",
    )
    rows = [json.loads(line) for line in gzip.decompress(blob).splitlines()]
    require(
        [(r["arm"], r["block"]) for r in rows] == list(order()),
        "unexpected batch order or sample count",
    )
    stamps = expected_builds()
    for r in rows:
        arm, i = r["arm"], r["block"]
        require(
            r["link_ms"] == ((16, 32) if i < 24 else (48, 80))[i % 2]
            and r["jitter_ms"] == (2 if i < 24 else 6),
            "wrong link",
        )
        if "failure" in r:
            require(
                "windows" not in r and re.fullmatch("[0-9a-f]{64}", r["log_digest"]),
                "missing failure log digest",
            )
            require(
                r["failure"] == "reserve exceeded"
                and arm in ARMS[:2]
                and len(r["probes"]) == 6
                and calibration_ms(r["probes"]) > 9 * 38,
                "invalid admission failure",
            )
            continue
        require(re.fullmatch("[0-9a-f]{64}", r["source"]), "missing measurement digest")
        require(r["sha256"] == stamps[arm], "build mismatch")
        if arm == "paired":
            require(r["policy_block"] == i, "wrong policy pair")
        if arm in ARMS[:2]:
            c = r["calibration"]
            require(len(c["probes"]) == 6, "wrong probe count")
            flight = (calibration_ms(c["probes"]) + 37) // 38
            reserve = 5 if flight <= 2 else 6 if flight == 3 else max(7, flight + 2)
            require(c["reserve"] == reserve <= 11, "reserve mismatch")
            if arm == "after":
                require(c["preview"] is (reserve == 5), "wrong activation")
        labels, sizes = plan(i)
        require([w["label"] for w in r["windows"]] == labels, "workload order mismatch")
        for window in r["windows"]:
            check_exchange(window, sizes)
        require(
            {n > 0 for w in r["windows"] for _, n in w["outer"]} == {True, False},
            "incomplete capture",
        )
    return rows


def completion_us(window):
    """Interaction latency, including every causal dependency and both link directions."""
    events = window["events"]
    return max(e[-1] for e in events) - events[0][2]


def score(sessions, test, labels, *, train=range(8)):
    def features(i):
        for w in sessions[i]["windows"]:
            if w["label"] in labels:
                packets = [(us / 1000, n) for us, n in w["outer"]]
                yield w["label"], _features(packets, False, bins_100ms=28)[0]

    training = {label: [] for label in labels}
    for i in train:
        for label, x in features(i):
            training[label].append(x)
    fit = _Classifier(training)
    return rates((label, fit.centroid(x)) for i in test for label, x in features(i))


def measure(sessions, ids):
    windows = [w for i in ids for w in sessions[i]["windows"]]
    cost = sum(abs(n) for w in windows for _, n in w["outer"])
    result = dict(
        sessions=len(ids),
        outer_bytes=cost,
        mb_hour=cost * 3600 / (len(windows) * WINDOW_US),
    )
    for label in LABELS[1:]:
        times = [completion_us(w) for w in windows if w["label"] == label]
        result[label] = dict(
            median_ms=median(times) / 1000,
            p95_ms=p95(times) / 1000,
            per_session_ms=[t / 1000 for t in times],
        )
    return result


def compare(groups, ids, train_ok):
    result = {"blocks": ids}
    if not ids:
        return result
    for arm, sessions in groups.items():
        stats = measure(sessions, ids)
        if train_ok:
            stats["three_way"] = score(sessions, ids, LABELS)
            stats["active"] = score(sessions, ids, LABELS[1:])
        result[arm] = stats
    result["economy_differences"] = {}
    for label in LABELS[1:]:
        before, after = (result[arm][label]["per_session_ms"] for arm in ARMS[:2])
        reductions = [round(x - y, 3) for x, y in zip(before, after, strict=True)]
        result["economy_differences"][label] = dict(
            earlier=sum(t > 0 for t in reductions),
            median_reduction_ms=median(reductions),
        )
    return result


def run():
    rows = load()
    result = {}
    for cohort, arms, blocks in [
        ("primary", ARMS, range(24)),
        ("stress", ARMS[:2], range(24, 32)),
    ]:
        records = [r for r in rows if r["block"] in blocks]
        groups = {
            arm: {r["block"]: r for r in records if r["arm"] == arm and "windows" in r}
            for arm in arms
        }
        complete = [i for i in blocks if all(i in group for group in groups.values())]
        train_ok = all(i in complete for i in range(8))
        test = [i for i in complete if i >= 8]
        output = dict(
            attempted=len(records),
            completed={arm: len(group) for arm, group in groups.items()},
            failures=[
                {key: r[key] for key in ("arm", "block", "link_ms", "failure")}
                for r in records
                if "failure" in r
            ],
            verified_messages=24 * sum(len(g) for g in groups.values()),
            preview_enabled=dict(
                Counter(
                    str(r["link_ms"])
                    for r in groups["after"].values()
                    if r["calibration"]["preview"]
                )
            ),
            all=compare(groups, test, train_ok),
        )
        for link in sorted({r["link_ms"] for r in records}):
            ids = [i for i in test if groups["after"][i]["link_ms"] == link]
            output[str(link)] = compare(groups, ids, train_ok)
        if cohort == "primary":
            output["including_training"] = compare(groups, complete, False)
        result[cohort] = output
    return result
