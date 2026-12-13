#!/usr/bin/env python3
"""Replay the paired write-deadline diagnostic."""

from argparse import ArgumentParser
from collections import Counter
import gzip
from hashlib import sha256
import json
from statistics import median

from duplex import PERIODS
import stock
from stock import HERE, require

METHODS = ("map", "one", "two", "four")
CLOCK_IDS = (28121, 28127, 28118, 28130, 28119, 28131, 28122, 28134, 28120, 28129, 28126, 28135)
COUNTERS = ("loop_max_us", "over_38_ms", "over_100_ms", "pending_peak", "submitted", "received")


def meter(rows):
    """Exclude the first partial second after admission. Only count observed sends."""
    previous = 0
    active = []
    for row in rows:
        require(len(row) == 22 and all(type(x) is int and x >= 0 for x in row), "bad counters")
        second, t, sent, *rest = row
        require(second > previous, "repeated second")
        previous = second
        if sent:
            require(t in PERIODS and row[18] <= sent and row[21] >= row[18], "bad pacing")
            active.append(row)
    if len(active) < 2:
        return {}
    active = active[1:]
    require(len({r[1] for r in active}) == 1, "clock changed under load")
    sums = [sum(col) for col in zip(*active, strict=True)]
    tx = sums[2]
    # The gap counter adds max(0, separation - T) on every write.
    return {
        "sends": tx,
        "clock_ms": active[0][1],
        "mean_gap_ms": round(active[0][1] + sums[21] / tx, 4),
        "late_percent": round(100 * sums[18] / tx, 3),
        "max_gap_ms": max(row[19] for row in active),
        "max_buffered": max(row[9] for row in active),
        "max_service_age": max(row[13] for row in active),
        "brake_ticks": sums[6],
        "blocked_with_input": sums[7],
        "due_stream_short": sums[16],
        "due_no_socket_room": sums[15],
    }


def decode(sample):
    row = sample["record"]
    sid = row["session"]
    require(sid in CLOCK_IDS, "unknown clock trial")
    corpus = stock.LONG_VIEW["session-load"]
    label = stock.session_label(sid, corpus)
    require(label != "idle", "inactive clock diagnostic")
    require(row["arm"] == "responsive" and sample["method"] in METHODS, "wrong policy")
    fields = {"method", "record", "source_full", *COUNTERS}
    require(all(type(sample[k]) is int and sample[k] >= 0 for k in COUNTERS), "bad source counters")
    require(sample["over_100_ms"] <= sample["over_38_ms"] and
            bool(sample["over_100_ms"]) == (sample["loop_max_us"] > 100000) and
            bool(sample["over_38_ms"]) == (sample["loop_max_us"] > 38000), "bad loop counters")
    require(sample["submitted"] >= sample["received"] and
            sample["submitted"] >= sample["pending_peak"] >= sample["submitted"] - sample["received"],
            "invalid producer accounting")
    ok = row["outcome"] == "complete"
    require(type(sample["source_full"]) is bool and
            sample["source_full"] == (row["outcome"] == "other"), "unknown source interruption")
    out = {"label": label, "load": corpus.percent, "complete": ok, "outcome": row["outcome"],
           "producer": sample["source_full"], "loop": sample["loop_max_us"],
           "backlog": sample["pending_peak"]}
    fields.add("duty")
    counters = meter(sample["duty"])
    if ok:
        require(set(row) == {"arm", "session", "outcome", "ms", "period", "echoes"} and
                row["period"] == counters.get("clock_ms") and
                0 < row["ms"][0] <= row["ms"][1] <= row["ms"][2], "bad clock observation")
    else:
        stock.decode(row, corpus)
    out["meter"] = counters
    require(set(sample) == fields, "unknown source field")
    if ok:
        count = stock.per_window(corpus, "responsive", row["period"]) * 24
        require(row["echoes"] == sample["submitted"] == sample["received"] == count, "short test")
        out.update(period=row["period"], p95=row["ms"][1], replies=count)
    return out


def read(path):
    groups = {name: {} for name in METHODS}
    with gzip.open(path, "rt", encoding="ascii") as f:
        for line in f:
            sample = json.loads(line)
            value = decode(sample)
            sid = sample["record"]["session"]
            arm = groups[sample["method"]]
            require(sid not in arm, "duplicate pressure observation")
            arm[sid] = value
    require(all(set(arm) == set(CLOCK_IDS) for arm in groups.values()), "missing clock or pressure run")
    return groups


def evaluate(path):
    groups = read(path)
    result = {"sha256": sha256(path.read_bytes()).hexdigest(), "attempts": len(CLOCK_IDS)}
    control = groups["map"]
    for name, arm in groups.items():
        finished = {k for k, v in arm.items() if v["complete"]}
        common = {k for k in finished if control[k]["complete"]}
        same = {k for k in common if control[k]["period"] == arm[k]["period"]}
        require(same, "no complete pairs on the same clock")
        ratio = median(arm[k]["p95"] / control[k]["p95"] for k in same)
        report = {
            "outcomes": dict(sorted(Counter(v["outcome"] for v in arm.values()).items())),
            "completed": len(finished),
            "source_full": sum(v["producer"] for v in arm.values()),
            "loop_over_100ms": sum(v["loop"] > 100000 for v in arm.values()),
            "max_loop_us": max(v["loop"] for v in arm.values()),
            "common": len(common), "equal_period": len(same),
            "candidate_only": len(finished - common),
            "control_only": sum(v["complete"] for v in control.values()) - len(common),
            "median_matched_p95_ratio": round(ratio, 4),
            "median_complete_p95_ms": round(median(arm[k]["p95"] for k in finished), 2),
        }
        report["measured"] = sum(bool(v["meter"]) for v in arm.values())
        report["median_counters"] = {
            metric: round(median(v["meter"][metric] for v in arm.values() if v["meter"]), 4)
            for metric in sorted(arm[min(same)]["meter"])
        }
        report["median_gap_ratio"] = round(median(arm[k]["meter"]["mean_gap_ms"] /
                                                  control[k]["meter"]["mean_gap_ms"]
                                                  for k in same), 4)
        result[name] = report
    return result


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    output = evaluate(HERE / "encoder.jsonl.gz")
    if args.check:
        require(output == json.loads((HERE / "encoder.json").read_text()), "clock results changed")
    print(json.dumps(output, indent=2))
