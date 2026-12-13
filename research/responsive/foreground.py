#!/usr/bin/env python3
"""Replay requests on two interactive HTTP connections during a sustained transfer."""

from argparse import ArgumentParser
from collections import Counter, defaultdict
import csv
from hashlib import sha256
import json
from random import Random
from statistics import median

from stock import HERE, LINKS
from observe import require


# Each application connection has its own sequential HTTP/1.1 driver.
METHODS = (
    "current", "repeat", "span3x1x10",
    "span7x1x10", "span10x1x10", "span5x0x10",
    "span5x2x8", "lead", "span4x1x12_lead",
    "inflight", "fair2x12x30x1", "fair4x14x30x2",
    "fair7x14x30x2", "fair7x14x30x0", "fair10x18x32x1",
    "fair12x22x32x2", "fair7x14x32x2_halfshare", "fair7x16x32x2_instant",
    "await18x14x0x0", "await18x20x18x1", "await24x20x22x0",
    "await32x20x20x1", "await32x0x18x1", "await42x24x22x1_choose",
    "await22x8x18x0_choose_round", "choose", "round",
    "await18x8x18x0",
)
PROFILES = ((0, "down", 1), (60, "up", 1), (0, "duplex", 2),
            (95, "down", 2), (15, "up", 4), (30, "down", 4))
REPEAT = ("current", "repeat", "await32x20x20x1", "await18x20x18x1", "expect", "signal")
REPEAT_LINKS = ((27, 3), (75, 5), (154, 6))
REPEAT_PROFILES = ((20, "down", 1), (95, "up", 1), (0, "duplex", 2),
                   (115, "down", 2), (30, "up", 4), (45, "down", 4)) * 3
WAIT = ("current", "repeat", "warm24x30x0", "warm22x24x1",
        "warm20x28x1", "warm18x32x1", "warm24x42x1", "warm24x24x2",
        "warm22x36x2", "warm26x30x3", "warm24x30x3", "warm30x30x0")
WAIT_LINKS = ((32, 3), (80, 4), (166, 5))
WAIT_PROFILES = ((40, "down", 1), (87, "up", 1), (20, "duplex", 2),
                 (82, "down", 2), (15, "up", 3), (66, "down", 4)) * 2
BLIND = ("current", "warm18x32x1")
BLIND_LINKS = ((23, 3), (83, 5), (182, 5))
BLIND_PROFILES = ((11, "down", 1), (30, "up", 1), (65, "duplex", 2),
                  (108, "down", 2), (82, "up", 4), (0, "down", 4)) * 3
PILOT = ("current", "warm18x32x1", "spr16x32x0x0x0", "spr14x36x8x0x0",
         "spr14x36x12x0x0", "spr16x48x12x1x0", "spr16x32x8x2x1",
         "spr18x32x8x1x0", "spr16x32x8x0x1", "spr12x48x8x3x1")
PILOT_PROFILES = ((30, "down", 1), (14, "up", 1), (43, "duplex", 2),
                  (94, "down", 2), (72, "up", 4), (6, "down", 4)) * 2
CONFIRM = ("current", "spr14x36x8x0x0", "spr16x32x0x0x0", "spr16x32x8x0x1")
CONFIRM_PROFILES = ((22, "down", 1), (40, "up", 1), (35, "duplex", 2),
                    (100, "down", 2), (28, "up", 3), (85, "down", 4)) * 4
TAIL = ("current", "spr16x32x0x0x0", "tail10x42x4x0", "tail12x48x2x0",
        "tail14x42x8x0", "tail12x48x4x1", "tail14x42x2x2", "tail12x36x4x3")
TAIL_PROFILES = ((28, "down", 1), (75, "up", 1), (50, "duplex", 2),
                 (92, "down", 2), (20, "up", 3), (60, "down", 4)) * 2
EXTRA = {
    "pilot": (PILOT, PILOT_PROFILES, ((31, 3), (87, 4), (174, 6)), 701),
    "confirm": (CONFIRM, CONFIRM_PROFILES, ((39, 2), (104, 6), (192, 6)), 801),
    "tail": (TAIL, TAIL_PROFILES, ((30, 2), (83, 4), (159, 6)), 901),
}
CLOCK = (6, 8, 10, 12, 14, 16, 19, 22, 26, 32, 38)
FIELDS = ("method", "session", "base_ms", "jitter_ms", "destination_ms", "direction",
          "connections", "outcome", "period", "entry_bytes", "other_returns", "ping_p95_ms",
          "bulk_ms", "service_ms", "elapsed_ms")


def design(repeat=False, wait=False, blind=False, series=None):
    if series:
        return EXTRA[series]
    if blind:
        return BLIND, BLIND_PROFILES, BLIND_LINKS, 601
    if wait:
        return WAIT, WAIT_PROFILES, WAIT_LINKS, 501
    if repeat:
        return REPEAT, REPEAT_PROFILES, REPEAT_LINKS, 401
    return METHODS, PROFILES, LINKS, 301


def unpack(row, repeat=False, wait=False, blind=False, series=None):
    methods, profiles, links, start = design(repeat, wait, blind, series)
    require(tuple(row) == FIELDS and row["method"] in methods, "wrong application trial")
    i = int(row["session"]) - start
    require(0 <= i < len(profiles) * len(links), "bad session number")
    profile, link = divmod(i, len(links))
    require((int(row["destination_ms"]), row["direction"], int(row["connections"])) == profiles[profile]
            and (int(row["base_ms"]), int(row["jitter_ms"])) == links[link], "path mismatch")
    if row["outcome"] != "complete":
        require(row["outcome"] in ("timeout", "overload", "channel", "latency", "fixture")
                and not any(row[x] for x in FIELDS[8:]), "unexpected failure")
        return {"outcome": row["outcome"]}
    period = int(row["period"])
    if repeat or wait or blind or series == "pilot":
        require(period >= (8, 10, 12)[link], "period faster than the experimental floor")
    require(period in CLOCK and int(row["entry_bytes"]) > 384 * 1024
            and 0 <= int(row["other_returns"]) <= 500000, "bad traffic accounting")

    def delays(key, n):
        items = [float(t) for t in row[key].split()]
        require(len(items) == n and all(0 < t < 151000 for t in items), "bad timing vector")
        return items

    elapsed = delays("elapsed_ms", 8)
    service = delays("service_ms", 8)
    require(all(a >= b for a, b in zip(elapsed, service, strict=True)), "service exceeds elapsed time")
    return {"period": period, "outcome": "complete", "other": int(row["other_returns"]),
            "base": links[link][0], "direction": row["direction"],
            "foreground": median(elapsed), "slowest": max(elapsed), "service": median(service),
            "bulk": max(delays("bulk_ms", int(row["connections"]))),
            "volume": int(row["entry_bytes"]), "ping_p95": delays("ping_p95_ms", 1)[0]}


def compare(pairs):
    if not pairs:
        return {"pairs": 0}
    keys = ("foreground", "slowest", "service", "bulk", "volume", "ping_p95")
    return {"pairs": len(pairs),
            "faster_interactive": sum(a["foreground"] > b["foreground"] for a, b in pairs),
            "faster_both": sum(a["foreground"] > b["foreground"] and a["bulk"] > b["bulk"]
                               for a, b in pairs),
            "other_returns": [sum(pair[i]["other"] for pair in pairs) for i in range(2)],
            "paired_median_ratios": {
                key: round(median(b[key] / a[key] for a, b in pairs), 4) for key in keys}}


def intervals(pairs):
    """Keep the entire pair together, resampling within path and traffic direction."""
    groups = defaultdict(list)
    for i, (a, _) in enumerate(pairs):
        groups[(a["base"], a["direction"])].append(i)
    rng = Random(390172)
    ratios = {key: [b[key] / a[key] for a, b in pairs]
              for key in ("foreground", "service", "bulk", "volume")}
    scores = {key: [] for key in ratios}
    for _ in range(5000):
        sample = [rng.choice(items) for items in groups.values() for _ in items]
        for key, values in ratios.items():
            scores[key].append(median(values[i] for i in sample))
    result = {}
    for key, values in scores.items():
        values.sort()
        result[key] = [round(values[i], 4) for i in (125, 4874)]
    return result


def evaluate(path, repeat=False, wait=False, blind=False, series=None):
    methods, profiles, links, start = design(repeat, wait, blind, series)
    data = {method: {} for method in methods}
    with path.open(newline="") as stream:
        for row in csv.DictReader(stream):
            result = unpack(row, repeat, wait, blind, series)
            target = data[row["method"]]
            k = int(row["session"])
            require(k not in target, "duplicate trial")
            target[k] = result
    # Older instrumentation logged the provisional choice, before the
    # priming train could revise it. Never treat that subset as rate matched.
    report = {"sha256": sha256(path.read_bytes()).hexdigest(),
              "period_stage": "probe", "methods": {}}
    expected = set(range(start, start + len(profiles) * len(links)))
    for name, sessions in data.items():
        require(set(sessions) == expected, "missing trial")
        pairs = [(data["current"][k], sessions[k]) for k in sorted(expected)
                 if data["current"][k]["outcome"] == sessions[k]["outcome"] == "complete"]
        same = [(a, b) for a, b in pairs if a["period"] == b["period"]]
        report["methods"][name] = {
            "outcomes": dict(sorted(Counter(v["outcome"] for v in sessions.values()).items())),
            "all": compare(pairs), "same_probe_period": compare(same),
            "by_direction": {d: compare([pair for pair in pairs if pair[0]["direction"] == d])
                             for d in ("up", "down", "duplex")},
        }
        if series == "confirm" and pairs:
            report["methods"][name]["paired_percentile_95"] = intervals(pairs)
    return report


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--repeat", action="store_true")
    group.add_argument("--wait", action="store_true")
    group.add_argument("--blind", action="store_true")
    group.add_argument("--series", choices=EXTRA)
    args = parser.parse_args()
    name = "foreground"
    if args.series:
        name = "sparse-" + args.series
    elif args.blind:
        name += "-blind"
    elif args.wait:
        name += "-wait"
    elif args.repeat:
        name += "-repeat"
    result = evaluate(HERE / (name + ".csv"), args.repeat, args.wait, args.blind, args.series)
    if args.check:
        require(json.loads((HERE / (name + ".json")).read_text()) == result, "coexistence replay changed")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
