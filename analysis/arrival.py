"""Descriptive analysis of arrival-triggered previews on the 16 ms link.

Two independent sets of 32 matched blocks. Keep the assigned split even if a
session fails. All observer fits and matched summaries use a single link.
"""

import gzip
from hashlib import sha256
import json
from random import Random
import re
from statistics import median

from . import classify, interactive, metrics, observers, records
from .read_ahead import LOOK_AHEAD, SLOT_MS, calibration_ms
from .records import require

DATA = records.ROOT / "research" / "arrival.jsonl.gz"
CANDIDATE = "5d7cec91be8353a249f109c0aa4d3b5a035276f5272358ec69195cf9568b9b7e"
COHORTS = {"fixed": 5000, "interactive": 6000}
BUILDS = ("before", "after")
TRAINING = range(12)
TEST = range(12, 32)
COUNTERS = ("grants", "attempts", "advances", "bytes")


def order():
    for name, offset in COHORTS.items():
        shuffle = Random(records.SEED + offset).shuffle
        for block in range(32):
            pair = list(BUILDS)
            shuffle(pair)
            for build in pair:
                yield name, block, build


def _check_receiver(row):
    setup = row["calibration"]
    require(
        len(setup["probes"]) == 6
        and all(type(t) is int and t >= 0 for t in setup["probes"]),
        "invalid probes",
    )
    flight = (calibration_ms(setup["probes"]) + SLOT_MS - 1) // SLOT_MS
    reserve = 5 if flight <= 2 else 6 if flight == 3 else max(7, flight + 2)
    require(
        reserve == setup["reserve"] <= 11 and setup["preview"] is (reserve == 5),
        "inconsistent startup decision",
    )
    enabled = row["arm"] == "after" and setup["preview"]
    require(("arrival" in row) == enabled, "unexpected or missing arrival counters")
    if enabled:
        counters = row["arrival"]
        require(
            set(counters) == set(COUNTERS)
            and all(type(v) is int for v in counters.values()),
            "invalid counters",
        )
        grants, attempts, advances, moved = (counters[k] for k in COUNTERS)
        require(0 <= advances <= attempts < grants == 160, "invalid preview counts")
        require(advances <= moved <= advances * LOOK_AHEAD, "invalid preview bytes")


def _check_window_set(row):
    if row["study"] == "fixed":
        records.check_windows(row, COHORTS["fixed"])
        return
    labels, requests = interactive.plan(row["block"], offset=COHORTS["interactive"])
    require(
        [w["label"] for w in row["windows"]] == labels, "unexpected interaction order"
    )
    for w in row["windows"]:
        interactive.check_exchange(w, requests)
    require(
        {n > 0 for w in row["windows"] for _, n in w["outer"]} == {False, True},
        "one-sided capture",
    )


def validate(rows):
    baseline = interactive.expected_builds()["after"]
    identities = {"before": baseline, "after": {**baseline, "shape": CANDIDATE}}
    for row, key in zip(rows, order(), strict=True):
        observed = (row["study"], row["block"], row["arm"])
        require(
            type(row["block"]) is int and observed == key,
            "wrong study, block or build order",
        )
        require((row["link_ms"], row["jitter_ms"]) == (16, 2), "unexpected link")
        if "failure" in row:
            require(
                row["failure"]
                and re.fullmatch("[0-9a-f]{64}", row["log_digest"])
                and set(row).isdisjoint(
                    {"source", "sha256", "windows", "calibration", "arrival"}
                ),
                "invalid failure record",
            )
            continue
        require(re.fullmatch("[0-9a-f]{64}", row["source"]), "bad source digest")
        require(row["sha256"] == identities[row["arm"]], "unexpected build")
        _check_receiver(row)
        _check_window_set(row)


def load():
    raw = DATA.read_bytes()
    signature = DATA.with_name("arrival.sha256").read_text().split()
    require(
        signature == [sha256(raw).hexdigest(), DATA.name],
        "arrival dataset checksum mismatch",
    )
    rows = [json.loads(line) for line in gzip.decompress(raw).splitlines()]
    validate(rows)
    return rows


def _fixed_scores(by_id, test):
    ids = [*TRAINING, *test]
    guesses = classify.evaluate(
        [by_id[i] for i in ids], list(TRAINING), test, timing=True
    )
    truth = {i: [w["label"] for w in by_id[i]["windows"]] for i in TRAINING}
    values = {
        i: [observers._features(w["outer"]) for w in by_id[i]["windows"]] for i in ids
    }
    guesses["window_forest"] = observers._predict_blocks(values, truth, test)
    guesses["rank_forest"] = observers._predict_blocks(
        {i: observers._ranks(v) for i, v in values.items()}, truth, test
    )
    return guesses


def _fixed(by_id, test, fit):
    guesses = _fixed_scores(by_id, test) if fit else {}
    samples = {i: metrics.measure(by_id[i], guesses) for i in test}
    summary = metrics.summarize(samples, test)
    summary["down_burst_p95_by_block_ms"] = [
        metrics.p95(
            t
            for label, size, t in samples[i]["deliveries"]
            if size > 0 and label == "burst"
        )
        for i in test
    ]
    if fit:
        summary["strongest_with_forests"] = max(
            summary["models"][key]["accuracy"]
            for key in (*metrics.MODELS, "window_forest", "rank_forest")
        )
    return summary


def _interactive(by_id, test, fit):
    summary = interactive.measure(by_id, test)
    summary["delivered"] = sum(
        len(w["events"]) for i in test for w in by_id[i]["windows"]
    )
    summary["models"] = {}
    if fit:
        for name, labels in (
            ("centroid", interactive.LABELS),
            ("serial_parallel", interactive.LABELS[1:]),
        ):
            summary["models"][name] = interactive.score(
                by_id, test, labels, train=TRAINING
            )
    return summary


def _summarize(values):
    return dict(
        reductions_ms=values,
        median_reduction_ms=median(values),
        earlier=sum(t > 0 for t in values),
        later=sum(t < 0 for t in values),
        ties=values.count(0),
    )


def _differences(before, after):
    """Report one reduction per matched block in the same order as held_out."""
    return _summarize([round(x - y, 3) for x, y in zip(before, after, strict=True)])


def _diagnostics(rows):
    sessions = [r["arrival"] for r in rows if "arrival" in r]
    return {
        "sessions": len(sessions),
        "sessions_with_advance": sum(s["advances"] > 0 for s in sessions),
        **{k: sum(s[k] for s in sessions) for k in COUNTERS},
    }


def cohort(name, rows):
    """Require a complete pair for comparison and keep all attempts in the ledger."""
    failures = [
        {k: r[k] for k in ("block", "arm", "failure")} for r in rows if "failure" in r
    ]
    completed = {
        a: {r["block"]: r for r in rows if r["arm"] == a and "windows" in r}
        for a in BUILDS
    }
    matched = set(completed["before"]).intersection(completed["after"])
    train = sorted(matched.intersection(TRAINING))
    test = sorted(matched.intersection(TEST))
    fit = len(train) == len(TRAINING) and bool(test)
    observations = "delay_ms" if name == "fixed" else "events"
    deliveries = {
        a: sum(len(w[observations]) for r in sessions.values() for w in r["windows"])
        for a, sessions in completed.items()
    }
    disabled = {
        a: sorted(i for i, row in sessions.items() if not row["calibration"]["preview"])
        for a, sessions in completed.items()
    }
    eligible = [i for i in test if all(i not in blocks for blocks in disabled.values())]
    sensitivity = dict(held_out=eligible, paired={})
    result = dict(
        read_ahead_disabled=disabled,
        exploratory_both_enabled=sensitivity,
        attempted=len(rows),
        completed={a: len(v) for a, v in completed.items()},
        failures=failures,
        verified_datagrams=sum(deliveries.values()),
        verified_by_build=deliveries,
        training=train,
        held_out=test,
        classifiers_fit=fit,
        arrival={
            "all": _diagnostics(completed["after"].values()),
            "held_out": _diagnostics(completed["after"][i] for i in test),
        },
        measurements={},
        paired={},
    )
    if not test:
        return result
    evaluate = _fixed if name == "fixed" else _interactive
    before, after = (evaluate(completed[arm], test, fit) for arm in BUILDS)
    result["measurements"] = {"before": before, "after": after}
    if name == "fixed":
        result["paired"]["down_burst_p95"] = _differences(
            before["down_burst_p95_by_block_ms"], after["down_burst_p95_by_block_ms"]
        )
    else:
        for mode in interactive.LABELS[1:]:
            result["paired"][mode] = _differences(
                before[mode]["per_session_ms"], after[mode]["per_session_ms"]
            )
    # Post hoc sensitivity only. Never change the primary fit, cost or latency.
    if eligible:
        for metric, series in result["paired"].items():
            subset = [
                d
                for i, d in zip(test, series["reductions_ms"], strict=True)
                if i in eligible
            ]
            sensitivity["paired"][metric] = _summarize(subset)
    return result


def run():
    rows = load()
    return {
        name: cohort(name, [row for row in rows if row["study"] == name])
        for name in COHORTS
    }
