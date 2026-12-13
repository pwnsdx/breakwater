#!/usr/bin/env python3
"""Replay queue growth under key renewal and the matched load/length checks."""

import argparse
from hashlib import sha256
import json
from statistics import median

from durability import REQUESTS_PER_MINUTE
from inflight import paired
from tuning import HERE, read, require

Q = 1152
RUNS = {"baseline", "debt27", "watermark26", "watermark26_full", "lag25", "lag25_full"}
ARMS = ("control", "watermark26", "watermark26_full", "watermark27_full", "lag26_full", "lag25_full")
FIELDS = ("sec", "verified", "waiting", "recent_p50", "recent_p95", "up", "down",
          "elapsed_ms", "count", "pending", "balance", "reserved", "settled", "forwarded",
          "drained", "authenticated", "preview_ip", "waiting_records", "preview_limit")


def renewal(row):
    require(set(row) == {"period", "controls", "restarts", "received", "delays_ms", "samples"},
            "unexpected renewal fields")
    require(row["period"] in (6, 8, 10, 12, 14, 16, 19, 22, 26, 32, 38), "clock")
    require(row["controls"] == [21, 21, 1, 1] and row["restarts"] == [0] * 4, "channel change")
    mid, tail, worst = row["delays_ms"]
    require(0 < mid <= tail <= worst, "unusable latency sample")
    points = [dict(zip(FIELDS, s, strict=True)) for s in row["samples"]]
    require(len(points) == 31 and row["received"] == REQUESTS_PER_MINUTE * 30, "duration")
    for minute, p in enumerate(points):
        require(p["sec"] == 60 * minute and 0 <= p["verified"] + p["waiting"] <=
                REQUESTS_PER_MINUTE * minute, "inconsistent minute marker")
        require(0 <= p["recent_p50"] <= p["recent_p95"] <= worst, "rolling quantiles")
        require(1 <= p["count"] <= 32 and 128 * p["count"] <= p["pending"] <= Q * p["count"],
                "pending cover")
        require(-15 * Q <= p["balance"] <= 16 * Q and 0 <= p["reserved"] <= p["preview_ip"],
                "displacement ledger")
        require(0 <= p["preview_ip"] <= p["forwarded"] <= 23 * Q and 0 <= p["preview_limit"] <= 23 * Q,
                "preview extent")
        require(0 <= p["waiting_records"] <= 2 + 23 * Q // 26, "waiting records")
        for field in ("up", "down", "elapsed_ms", "settled", "drained", "authenticated", "verified"):
            require(p[field] >= 0 and (not minute or p[field] >= points[minute - 1][field]),
                    "non-monotone counter")
    first, last = points[0], points[-1]
    total = sum(last[k] - first[k] for k in ("up", "down"))
    return {"period_ms": row["period"], "complete": row["received"], "ms": row["delays_ms"],
            "MB_hour": round(total * .0036 / 1800, 2),
            "minute_medians_first_last_5_ms": [median(x["recent_p50"] for x in group)
                                               for group in (points[1:6], points[-5:])],
            "max_minute_p95_ms": max(p["recent_p95"] for p in points),
            "min_sampled_balance_Q": round(min(p["balance"] for p in points) / Q, 3),
            "sampled_pending_Q": [round(n / Q, 3) for n in
                                  (first["pending"], max(p["pending"] for p in points), last["pending"])]}


def design(_):
    workloads = [(0, "up", 1), (60, "up", 3), (0, "mix", 6), (0, "bulk", 1),
                 (95, "multi", 3), (5, "multi", 4), (20, "mix", 4), (45, "multi", 2),
                 (15, "up", 3), (20, "mix", 3)]
    for i, (remote, kind, n) in enumerate(workloads):
        for d, j in [(176, 6), (90, 5), (36, 3)]:
            yield d, j, remote, kind, n, 249 if i == 5 else 0, 320 if i == 6 else 0


def transfers(path):
    arms = read(path, {"trim": ARMS}, design)["trim"]
    out = {}
    for name, series in arms.items():
        for k, row in series.items():
            cap = (0, 0, 0, 0, 0, 0, 0, 350, 500, 550)[k // 3]
            require(row["step_kbit"] == cap and row["drops"] >= 0 and
                    (row["drops"] > 0) == bool(row["loss_period"]), "impairments")
        out[name] = paired(arms["control"], series)
        ordinary = [series[k] for k in range(15)]
        out[name]["no_impairment"] = {
            field: sum(p[field] for p in ordinary)
            for field in ("return_empty", "return_full", "return_other", "send_other")
        }
    return out


def evaluate(series, short):
    raw = json.loads(series.read_bytes())
    require(set(raw) == RUNS, "missing renewal study arm")
    return {"sha256": {p.name: sha256(p.read_bytes()).hexdigest() for p in (series, short)},
            "renewal": {k: renewal(v) for k, v in raw.items()}, "transfers": transfers(short)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    report = evaluate(HERE / "drift-series.json", HERE / "trim.csv")
    if args.check:
        require(report == json.loads((HERE / "drift.json").read_bytes()), "drift report mismatch")
    print(json.dumps(report, indent=2))
