#!/usr/bin/env python3
"""Check the workloads, losses and verified byte counts of the isolated stress runs."""

import argparse
from collections import Counter
import csv
from hashlib import sha256
import json
from pathlib import Path
from statistics import median

from pages import FREQ
from observe import require

HERE = Path(__file__).resolve().parent
SIZES = {"dense": 10, "surge": 6, "loss": 10, "steady": 8, "step": 8, "h3big": 6}
MEASURED = ("transfer_ms", "samples", "p95_ms", "max_ms", "entry_bytes")


def validate(r):
    h3 = r["study"] == "h3big"
    count = r["clients"]
    require(1 <= count <= 8 and r["period_ms"] in FREQ, "unexpected clock or client count")
    require(r["base_ms"] in (36, 90, 176) and r["jitter_ms"] in (3, 5, 6), "unplanned path")
    require(r["pause_ms"] in (0, 260, 430), "unplanned pause")
    require(r["cap_from"] in ("none", "pre", "post") and r["leg"] in ("up", "down", "both"),
            "unknown limit")
    require((r["cap_kbit_s"] == 0) == (r["cap_from"] == "none"), "inconsistent capacity")
    require(0 <= r["drop_up"] and 0 <= r["drop_down"], "invalid drops")
    if not r["loss_period"]:
        require(not (r["drop_up"] or r["drop_down"]), "unplanned drop")
    if h3:
        require(count == 1 and r["request"] in ("serial", "parallel"), "unknown H3 stream layout")
        require(r["quic_connect_ms"] > 0 and r["udp_max"] in (1200, 1252), "missing QUIC settings")
        bodies = 2 * (375 if r["case"] == 4 else 1796)
        requests = 10
    else:
        require(r["request"] in ("multi", "mix", "up", "bulk"), "unknown request type")
        require(r["quic_connect_ms"] == r["udp_max"] == 0, "QUIC data in TCP trial")
        bulk = r["request"] == "bulk"
        bodies, requests = (400 if bulk else 155) * count, (2 if bulk else 3) * count
    require(r["requests"] == requests and r["body_KiB"] == bodies, "inconsistent workload")
    if r["outcome"] == "timeout":
        require(all(r[k] is None for k in MEASURED), "partial run scored as a transfer")
        return
    require(r["outcome"] == "complete" and r["transfer_ms"] > 0, "incomplete stress record")
    require(r["samples"] > 0 and 0 < r["p95_ms"] <= r["max_ms"] + .06, "invalid echo summary")
    require(r["entry_bytes"] >= bodies * 1024, "undercounted bytes")


def read(path):
    rows = []
    with path.open(encoding="ascii", newline="") as stream:
        for record in csv.DictReader(stream):
            row = {}
            for k, s in record.items():
                if k in ("study", "request", "cap_from", "leg", "outcome"):
                    row[k] = s
                elif not s and k in MEASURED:
                    row[k] = None
                elif k in ("p95_ms", "max_ms"):
                    row[k] = float(s)
                else:
                    row[k] = int(s)
            validate(row)
            rows.append(row)
    require(Counter(r["study"] for r in rows) == SIZES, "unknown or incomplete study")
    for group, n in SIZES.items():
        require({r["case"] for r in rows if r["study"] == group} == set(range(n)),
                "duplicate or missing trial")
    return rows


def summary(rows):
    # A sum of concurrent transfers is aggregate goodput. GET and POST
    # run sequentially for H3, with one separate handshake.
    attempts = len(rows)
    failures = {f"{r['study']}/{r['case']}": r["outcome"] for r in rows if r["outcome"] != "complete"}
    rows = [r for r in rows if r["outcome"] == "complete"]
    rates = [8192 * r["body_KiB"] / r["transfer_ms"] for r in rows]
    return {
        "attempts": attempts, "complete": len(rows), "failures": failures,
        "requests": sum(r["requests"] for r in rows),
        "verified_KiB": sum(r["body_KiB"] for r in rows),
        "drops": sum(r["drop_up"] + r["drop_down"] for r in rows),
        "range_aggregate_kbit_s": [round(fn(rates), 1) for fn in (min, max)],
        "median_session_echo_p95_ms": round(median(r["p95_ms"] for r in rows), 2),
        "max_echo_ms": max(r["max_ms"] for r in rows),
    }


def evaluate(path):
    rows = read(path)
    return {
        "sha256": sha256(path.read_bytes()).hexdigest(),
        "all": summary(rows),
        "by_workload": {k: summary([r for r in rows if r["study"] == k]) for k in SIZES},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--final", action="store_true", help="use the second series")
    group.add_argument("--verify", action="store_true", help="use the verification series")
    group.add_argument("--threshold", action="store_true", help="use the 26-slot prototype")
    group.add_argument("--release", action="store_true", help="use the final adapter")
    args = parser.parse_args()
    name = "verify-pressure" if args.verify else "resilience" if args.final else "pressure"
    if args.threshold or args.release:
        name = "threshold-pressure" if args.threshold else "release-pressure"
    result = evaluate(HERE / f"{name}.csv")
    if args.check:
        require(result == json.loads((HERE / f"{name}.json").read_text()), "pressure replay mismatch")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
