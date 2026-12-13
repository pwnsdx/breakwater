#!/usr/bin/env python3
"""Compare shorter upload slots with equal-sized grants on the same entry paths."""

import argparse
from collections import Counter
import csv
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
from statistics import median

from stock import require

HERE = Path(__file__).resolve().parent
ARMS = ("full", "576-scaled", "768-scaled", "576-fixed", "768-fixed")
SCREENS = {
    "grouped": (201, ("full", "two", "three-two", "three")),
    "sharing": (301, ("full", "search", "couple", "share", "tighten", "active")),
    "phase": (401, ("full", "gentle", "half", "gated", "extra", "twenty")),
}
PERIODS = (6, 8, 10, 12, 14, 16, 19, 22, 26, 32, 38)
WINDOWS = ("full", "34x60x10x0x2x6", "34x60x10x1x2x6", "0x65x10x0x1x6",
           "0x75x10x3x1x6", "32x30x8x2x1x6")
PATHS = ((36, 3, 550, 3000), (82, 4, 550, 950), (90, 5, 900, 2800),
         (176, 6, 550, 2600), (90, 5, 350, 2400), (36, 3, 900, 900),
         (90, 5, 2800, 900), (36, 3, 6000, 6000))
FIELDS = ("session method rtt_ms jitter_ms upload_kbps download_kbps load repetition "
          "outcome period_ms elapsed_ms first_min_ms first_max_ms pings p95_ms upload_bytes "
          "download_bytes packets irregular_low irregular_high").split()


def read(path, policies=ARMS, start=0, loads=("get", "post"), paths=PATHS, repeats=2):
    plans = {}
    arms = {name: {} for name in policies}
    with path.open(encoding="ascii") as stream:
        rows = csv.DictReader(stream)
        require(rows.fieldnames == FIELDS, "unexpected transfer fields")
        for r in rows:
            require(set(r) == set(FIELDS) and None not in r.values(), "damaged row")
            session = int(r["session"])
            key = tuple(int(r[f]) for f in FIELDS[2:6]), r["load"], int(r["repetition"])
            require(key == plans.setdefault(session, key), "unpaired transfer")
            require(r["method"] in arms, "unexpected policy")
            cases = arms[r["method"]]
            require(session not in cases, "duplicate transfer")
            cases[session] = r
            outcome = r["outcome"]
            require(outcome in ("complete", "timeout", "latency", "startup-timeout", "channel",
                                "startup-channel"), "unknown outcome")
            if outcome in ("latency", "startup-timeout", "startup-channel"):
                require(not r["period_ms"], "clock before admission")
            else:
                require(int(r["period_ms"]) in PERIODS,
                        "invalid steady period")
            if outcome != "complete":
                require(not any(r[f] for f in FIELDS[10:]), "failed transfer has timings")
                continue
            elapsed, first, second, pings = (int(r[f]) for f in FIELDS[10:14])
            require(0 < first <= second <= elapsed < 55000 and
                    0 < float(r["p95_ms"]) <= elapsed + 50 and
                    1 <= pings <= 1 + (elapsed + 50) // 1300, "invalid response timing")
            up, down, packets, low, high = (int(r[f]) for f in FIELDS[15:])
            require(min(up, down) > 0 and 0 <= low <= high < packets and
                    28 * packets <= up + down <= 1500 * packets, "invalid entry counts")
            require((down if r["load"] == "get" else up) >= 310 * 1024, "incomplete bodies")
    expected = set(product(paths, loads, range(repeats)))
    require(set(plans) == set(range(start, start + len(expected))) and
            set(plans.values()) == expected and
            all(arm.keys() == plans.keys() for arm in arms.values()), "incomplete design")
    return plans, arms


def compare(pairs):
    def ratio(metric):
        return round(median(metric(b) / metric(a) for a, b in pairs), 4)

    def lengths(side):
        return [sum(int(pair[side][field]) for pair in pairs)
                for field in ("irregular_low", "irregular_high")]

    return {
        "completed_pairs": len(pairs),
        "faster": sum(int(b["elapsed_ms"]) < int(a["elapsed_ms"]) for a, b in pairs),
        "median_speedup": ratio(lambda r: 1 / int(r["elapsed_ms"])),
        "median_elapsed_ratio": ratio(lambda r: int(r["elapsed_ms"])),
        "median_entry_ratio": ratio(lambda r: int(r["upload_bytes"]) + int(r["download_bytes"])),
        "median_p95_ratio": ratio(lambda r: float(r["p95_ms"])),
        "irregular_packets_full": lengths(0),
        "irregular_packets_short": lengths(1),
    }


def repeat(path):
    """Keep the original failed transfer separate from its diagnostic repetitions."""
    schedule = Counter({290: 3, 310: 6, 330: 6, 350: 15, 380: 3, 390: 3, 400: 3})
    expected = ["repeat", *FIELDS[:1], *FIELDS[2:7], *FIELDS[8:11], *FIELDS[13:17]]
    with path.open(encoding="ascii") as stream:
        rows = csv.DictReader(stream)
        require(rows.fieldnames == expected, "unexpected repeat fields")
        for i, r in enumerate(rows):
            require(set(r) == set(expected) and int(r["repeat"]) == i, "unordered diagnostic")
            require((r["session"], r["rtt_ms"], r["jitter_ms"], r["download_kbps"],
                     r["load"]) == ("12", "90", "5", "2400", "get"), "different test plan")
            speed = int(r["upload_kbps"])
            require(schedule[speed] > 0 and r["outcome"] == "complete", "invalid repetition")
            schedule[speed] -= 1
            require(0 < float(r["p95_ms"]) <= int(r["elapsed_ms"]) < 55000 and
                    int(r["period_ms"]) in (26, 32, 38) and int(r["pings"]) > 0 and
                    min(int(r[f]) for f in ("upload_bytes", "download_bytes")) > 0,
                    "invalid diagnostic counters")
    require(not any(schedule.values()), "missing clock repetitions")
    return {"sha256": sha256(path.read_bytes()).hexdigest(),
            "same_path": 15, "other_uplink": 24, "completed": 39}


def bottleneck(path):
    """Five application-window controls against the same full-width schedule."""
    plans, arms = read(path, WINDOWS, 60, ("get",))
    out = {"sha256": sha256(path.read_bytes()).hexdigest(), "attempts_per_arm": len(plans)}
    for name in WINDOWS[1:]:
        pairs = [(arms["full"][i], arms[name][i]) for i in plans]
        require(all(a["outcome"] == b["outcome"] == "complete" for a, b in pairs),
                "incomplete window test")
        same = [(a, b) for a, b in pairs if a["period_ms"] == b["period_ms"]]
        out[name] = {"all": compare(pairs), "equal_period": compare(same)}
    return out


def phase_clocks(path, arms):
    """Check the integer write accumulator against the period at admission."""
    expected = {(sid, name): int(row["period_ms"]) for name, arm in arms.items() if name != "full"
                for sid, row in arm.items() if row["period_ms"]}
    result = {"sha256": sha256(path.read_bytes()).hexdigest()}
    with path.open(encoding="ascii") as f:
        rows = csv.DictReader(f)
        require(rows.fieldnames == ["session", "method", "step", "modulus"], "bad timing header")
        for r in rows:
            require(set(r) == set(rows.fieldnames) and None not in r.values(), "bad timing fields")
            name = r["method"]
            t = expected.pop((int(r["session"]), name), None)
            require(t is not None, "absent or duplicate clock")
            step, mod = int(r["step"]), int(r["modulus"])
            counts = result.setdefault(name, {"unchanged": 0, "active": 0})
            if (step, mod) == (1, 1):
                counts["unchanged"] += 1
                continue
            original, rem = divmod(mod, 1152)
            require(rem == 0 and original in PERIODS and t < original and 2 * t >= original,
                    "invalid interval change")
            if name == "gentle":
                require(3 * t >= 2 * original, "invalid gentle interval")
            numerator = 1107 * t + 45 * original
            if name == "extra":
                numerator = min((104 * numerator + 99) // 100, mod)
            require(step == numerator and mod <= 2 * step <= 2 * mod, "invalid write fraction")
            counts["active"] += 1
    require(not expected, "missing clocks")
    return result


def screen(path, policies=ARMS, start=0):
    plans, arms = read(path, policies, start)
    output = {"sha256": sha256(path.read_bytes()).hexdigest()}
    if path.stem == "phase":
        output["clocks"] = phase_clocks(path.with_name("phase-clocks.csv"), arms)
    for group, load in product(("slower_upload", "other"), ("get", "post")):
        sessions = [i for i, (p, task, _) in plans.items()
                    if (p[2] < p[3]) == (group == "slower_upload") and task == load]
        summary = {"attempts_per_arm": len(sessions)}
        for name, arm in arms.items():
            summary[name] = dict(sorted(Counter(arm[i]["outcome"] for i in sessions).items()))
            if name != "full":
                pairs = [(arms["full"][i], arm[i]) for i in sessions
                         if arms["full"][i]["outcome"] == arm[i]["outcome"] == "complete"]
                require(pairs, "no comparable observations")
                summary[name]["paired"] = compare(pairs)
        output.setdefault(group, {})[load] = summary
    return output


def evaluate(path):
    output = screen(path)
    output["diagnostic"] = repeat(path.with_name("duplex-repeat.csv"))
    output["window_tests"] = bottleneck(path.with_name("bottleneck.csv"))
    for key, (start, policies) in SCREENS.items():
        output[key] = screen(path.with_name(f"{key}.csv"), policies, start)
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    result = evaluate(HERE / "duplex.csv")
    if args.check:
        require(result == json.loads((HERE / "duplex.json").read_text()), "duplex drift")
    print(json.dumps(result, indent=2))
