#!/usr/bin/env python3
"""Replay matched HTTP transactions, including incomplete sessions in the denominator."""

import argparse
from collections import Counter
import csv
from hashlib import sha256
import json
from pathlib import Path
from random import Random
from statistics import median

from observe import DRAWS, SEED, require

HERE = Path(__file__).resolve().parent
SIZES = (5, 20, 50, 100, 200)
BITS = sum(SIZES) * 1024 * 8
ARMS = ("reference", "responsive")
WAYS = ("get", "post")
FREQ = (6, 8, 10, 12, 14, 16, 19, 22, 26, 32, 38)


def design():
    cases = []
    for repeat in range(6):
        for d, j in ((36, 3), (90, 5), (176, 6)):
            cases.extend([("tcp", d, j, "serial", 0), ("h3", d, j, "serial", 1200)])
            if repeat < 3:
                cases.append(("h3", d, j, "parallel", 1252))
        if repeat < 3:
            cases.append(("tcp", 285, 2, "serial", 0))
    Random(62006).shuffle(cases)
    return cases


def validate(row, case):
    arm = row["arm"]
    require(arm in ARMS, "unknown arm")
    require(case == tuple(row[k] for k in ("protocol", "base_ms", "jitter_ms", "layout", "quic_bytes")),
            "case differs from plan")
    require(row["outcome"] in ("complete", "channel", "timeout", "latency", "overload", "other"),
            "unknown outcome")
    complete = row["outcome"] == "complete"
    periods = (38,) if arm == "reference" else FREQ + (() if complete else (0,))
    require(row["period_ms"] in periods, "impossible period")
    for w in WAYS:
        connect = row[w + "_connect_ms"]
        ms = row[w + "_ms"]
        parts = [row[f"{w}_{n}_kib_ms"] for n in SIZES]
        if ms is None:
            require(not complete and connect is None and not any(t is not None for t in parts),
                    "incomplete timings")
            continue
        require(0 < ms <= 151000 and all(t and 0 < t <= ms + 1 for t in parts), "invalid body")
        reused = row["protocol"] == "h3" and w == "post"
        require(connect == 0 if reused else connect > 0, "missing or doubled handshake")
        # TCP opens one connection per direction. H3 reuses one connection
        # and reports the handshake separately. Milliseconds were rounded.
        body_time = sum(parts) if row["layout"] == "serial" else max(parts)
        expected = body_time + (connect if row["protocol"] == "tcp" else 0)
        require(ms >= expected - 4, "inconsistent transaction time")
    require(row["post_ms"] is None or row["get_ms"] is not None, "upload without download")
    echo = [row[f"echo_{stat}_ms"] for stat in ("p50", "p95", "max")]
    if complete:
        require(row["echo_count"] > 0 and row["total_entry_bytes"] >= 2 * BITS // 8,
                "missing ancillary observations")
        require(0 < echo[0] <= echo[1] + 0.06 and echo[1] <= echo[2] + 0.06, "invalid echo order")
    else:
        require(all(v is None for v in [*echo, row["echo_count"], row["total_entry_bytes"]]),
                "incomplete trial marked as successful")


def read(path):
    plan = design()
    rows = {a: {} for a in ARMS}
    with path.open(encoding="ascii", newline="") as f:
        for record in csv.DictReader(f):
            row = {}
            for k, x in record.items():
                if k in ("arm", "outcome", "protocol", "layout"):
                    row[k] = x
                elif not x:
                    row[k] = None
                else:
                    row[k] = float(x) if k.startswith("echo_") and k.endswith("_ms") else int(x)
            key = row["session"]
            require(key in range(len(plan)), "invalid session")
            validate(row, plan[key])
            block = rows[row["arm"]]
            require(key not in block, "duplicate trial")
            block[key] = row
    for a in ARMS:
        require(set(rows[a]) == set(range(len(plan))), "missing trial")
    return rows


def speed(rows, key, way):
    """Useful kbit/s based on all verified bodies in a five-object transaction."""
    return BITS / rows[key][way + "_ms"]


def transaction(row):
    """Both directions, each handshake counted once. Exclude sleeps and shutdown."""
    return row["get_ms"] + row["post_ms"] + (
        row["get_connect_ms"] if row["protocol"] == "h3" else 0
    )


def summarize(rows, indices):
    def typical(fn):
        return round(median(fn(rows[k]) for k in indices), 2)

    return {
        "sessions": len(indices),
        "get_kbit_s": round(median(speed(rows, k, "get") for k in indices), 2),
        "post_kbit_s": round(median(speed(rows, k, "post") for k in indices), 2),
        "get_first_5_KiB_ms": typical(lambda r: r["get_5_kib_ms"]),
        "get_plus_post_ms": typical(transaction),
        "concurrent_echo_p95_ms": typical(lambda r: r["echo_p95_ms"]),
        "concurrent_echo_count": sum(rows[i]["echo_count"] for i in indices),
        "observed_entry_bytes": typical(lambda r: r["total_entry_bytes"]),
    }


def compare(rows, keys, bootstrap=False):
    ready = {a: [k for k in keys if rows[a][k]["outcome"] == "complete"] for a in ARMS}
    common = sorted(set(ready["reference"]) & set(ready["responsive"]))
    result = {
        "attempts_per_arm": len(keys),
        "completed": {a: len(ready[a]) for a in ARMS},
        "pairs": len(common),
    }
    if not common:
        return result
    for a in ARMS:
        result[a] = summarize(rows[a], common)
    gain = {
        k: transaction(rows["reference"][k]) / transaction(rows["responsive"][k])
        for k in common
    }
    result["median_paired_speedup"] = round(median(gain.values()), 3)
    result["faster_pairs"] = sum(x > 1 for x in gain.values())
    if bootstrap:
        strata = {}
        for k in common:
            r = rows["reference"][k]
            label = (r["protocol"], r["base_ms"], r["layout"])
            strata.setdefault(label, []).append(gain[k])
        rng = Random(SEED)
        draws = sorted(
            median(v for group in strata.values() for v in rng.choices(group, k=len(group)))
            for _ in range(DRAWS)
        )
        result["paired_speedup_percentile_95"] = [round(draws[i], 3) for i in (124, 4874)]
        result["all_completed"] = {a: summarize(rows[a], ready[a]) for a in ARMS}
    return result


def evaluate(path):
    rows = read(path)
    groups = {}
    for i, (proto, rtt, _, layout, _) in enumerate(design()):
        groups.setdefault(f"{proto}_{layout}_{rtt}", []).append(i)
    return {
        "sha256": sha256(path.read_bytes()).hexdigest(),
        "payload_bytes_per_method": BITS // 8,
        "outcomes": {a: dict(Counter(r["outcome"] for r in rows[a].values())) for a in ARMS},
        "both_bodies_verified": {
            a: sum(r["post_ms"] is not None for r in rows[a].values()) for a in ARMS
        },
        "all": compare(rows, range(len(design())), True),
        "by_case": {k: compare(rows, v) for k, v in sorted(groups.items())},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--final", action="store_true", help="score the second series")
    group.add_argument("--verify", action="store_true", help="score the verification series")
    group.add_argument("--threshold", action="store_true", help="score the 26-slot prototype")
    group.add_argument("--release", action="store_true", help="score the final adapter")
    parser.add_argument("--check", action="store_true", help="compare with the released summary")
    args = parser.parse_args()
    stem = "verify-pages" if args.verify else "transfers" if args.final else "pages"
    if args.threshold or args.release:
        stem = "threshold-pages" if args.threshold else "release-pages"
    result = evaluate(HERE / f"{stem}.csv")
    if args.check:
        require(result == json.loads((HERE / f"{stem}.json").read_text()), "HTTP replay mismatch")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
