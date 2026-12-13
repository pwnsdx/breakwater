#!/usr/bin/env python3
"""Replay the clock refinement trial with two persistent HTTP connections."""

from argparse import ArgumentParser
import csv
from hashlib import sha256
import json
from random import Random
from statistics import median

from observe import require
from periods import HERE, ORIGINAL

FINE = tuple(sorted((*ORIGINAL, 7, 11, 13, 23, 29)))
LINKS = ((36, 3), (90, 5), (176, 6), (226, 4))
CAPS = (350, 450, 785, 925, 1475, 3500)
VERIFY_LINKS = ((18, 2), (52, 5), (76, 7), (119, 8), (162, 7), (208, 6))
VERIFY_CAPS = (410, 525, 650, 840, 1150, 1590, 4800)
DESIGN = {"spokes": (601, LINKS, CAPS), "spoke-verify": (701, VERIFY_LINKS, VERIFY_CAPS)}
ARMS = ("standard", "finer")
FIELDS = ("id", "arm", "rtt_ms", "extra_ms", "cap_kbit", "leg", "status",
          "initial_ms", "period_ms", "time_ms", "first_ms", "second_ms",
          "echoed", "echo_p95_ms", "bytes", "up_ack", "up_full", "up_other",
          "down_ack", "down_full", "down_other")


def parse(r, spec):
    require(tuple(r) == FIELDS and r["arm"] in ARMS, "wrong clock trial")
    start, links, caps = spec
    i = int(r["id"]) - start
    turn, step = divmod(i, len(links) * len(caps))
    require(turn in range(3), "unexpected clock trial ID")
    link, j = divmod(step, len(caps))
    require((int(r["rtt_ms"]), int(r["extra_ms"])) == links[link] and
            int(r["cap_kbit"]) == caps[j] and
            r["leg"] == ("both", "up", "down")[(turn + j) % 3], "mismatched rate limit")
    if r["status"] == "latency":
        require(not any(r[k] for k in FIELDS[7:]), "measurement after rejected admission")
        return i, r["arm"], None
    require(r["status"] == "complete", "unknown transfer outcome")
    data = {k: (float(r[k]) if k == "echo_p95_ms" else int(r[k])) for k in FIELDS[7:]}
    require(data["initial_ms"] in ORIGINAL and data["period_ms"] in
            (ORIGINAL if r["arm"] == "standard" else FINE), "unexpected clock")
    require(0 < data["first_ms"] <= data["second_ms"] <= data["time_ms"] and
            data["echo_p95_ms"] > 0 and data["echoed"] > 0 and
            all(n >= 0 for n in data.values()), "invalid HTTP timing")
    full = data["up_full"] + data["down_full"]
    extra = data["up_other"] + data["down_other"]
    residual = data["bytes"] - 1248 * full - 96 * (data["up_ack"] + data["down_ack"])
    require(full > 0 and 28 * extra <= residual <= 1500 * extra, "invalid packet totals")
    data["first_pair_ms"] = (data["first_ms"] + data["second_ms"]) / 2
    data["limit_ratio"] = 9984 / (caps[j] * data["period_ms"])
    return i, r["arm"], data


def summarize(pairs):
    if not pairs:
        return {"pairs": 0}

    def ratio(key):
        return round(median(b[key] / a[key] for a, b in pairs), 4)

    times = [b["time_ms"] / a["time_ms"] for a, b in pairs]
    random = Random(379112)
    sample = sorted(median(random.choices(times, k=len(times))) for _ in range(5000))
    return {
        "pairs": len(pairs),
        "faster": sum(b["time_ms"] < a["time_ms"] for a, b in pairs),
        "ratio": {k: ratio(k) for k in
                  ("time_ms", "first_pair_ms", "echo_p95_ms", "bytes")},
        "time_ratio_95": [round(sample[i], 4) for i in (124, 4874)],
        "other_returns": [sum(p[j]["down_other"] for p in pairs) for j in (0, 1)],
        "over_110_percent": [sum(p[j]["limit_ratio"] > 1.10 for p in pairs) for j in (0, 1)],
    }


def evaluate(path):
    spec = DESIGN[path.stem]
    start, links, caps = spec
    trials_per_arm = 3 * len(links) * len(caps)
    trials = {}
    with path.open() as f:
        for record in csv.DictReader(f):
            i, arm, data = parse(record, spec)
            require((i, arm) not in trials, "duplicate clock result")
            trials[i, arm] = data
    require(len(trials) == 2 * trials_per_arm, "incomplete clock study")
    pairs = [tuple(trials[i, arm] for arm in ARMS) for i in range(trials_per_arm)
             if all(trials[i, arm] for arm in ARMS)]
    return {
        "sha256": sha256(path.read_bytes()).hexdigest(),
        "periods": list(FINE),
        "refused": {arm: [i + start for i in range(trials_per_arm) if trials[i, arm] is None]
                    for arm in ARMS},
        "all": summarize(pairs),
        "equal_initial": summarize([(a, b) for a, b in pairs if a["initial_ms"] == b["initial_ms"]]),
        "used_new_period": summarize([(a, b) for a, b in pairs if b["period_ms"] not in ORIGINAL]),
    }


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--confirm", action="store_true")
    args = parser.parse_args()
    name = "spoke-verify" if args.confirm else "spokes"
    report = evaluate(HERE / (name + ".csv"))
    if args.check:
        require(report == json.loads((HERE / (name + ".json")).read_bytes()), "clock trial changed")
    print(json.dumps(report, indent=2))
