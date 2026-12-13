#!/usr/bin/env python3
"""Measure startup and key-renewal effects within the same HTTPS connection."""

from argparse import ArgumentParser
from collections import Counter
from hashlib import sha256
import json
from math import fsum
from statistics import median

from stock import HERE, LINKS, require

LONG_ARMS = ("baseline", "watermark26", "watermark27_full", "watermark26_full", "brake",
             "margin", "fragment", "release")
SHORT_ARMS = ("baseline", "brake", "raw108s1c4", "raw112s1c4", "bound105s1c1", "bound108s1c4",
              "plain104s24c1", "ruler101s24c1", "ruler102s24c2", "ruler104s24c4",
              "ruler102s1c2", "plain108s24c4")
SHORT_CASES = (19019, 19022, 19025, 19020, 19028, 19031, 19034, 19021)
NORMAL = (96, 1248)


def lengths(counts):
    hist = dict(counts)
    require(len(hist) == len(counts) and all(40 <= abs(s) <= 1500 and n > 0
            and type(n) is int for s, n in hist.items()), "length histogram")
    measure = sum(n * abs(s) for s, n in hist.items())
    packets = [sum(n for s, n in hist.items() if sign * s > 0 and
                   (not other or abs(s) not in NORMAL))
               for other in (False, True) for sign in (-1, 1)]
    return [measure, *packets]


def session(row, cycles):
    require(row["arm"] == "responsive", "unexpected clock arm")
    if row["outcome"] != "complete":
        require(row["outcome"] in ("timeout", "channel", "latency", "overload", "other") and
                row["stage"] in ("pre_admission", "admitted", "unknown"), "unknown outcome")
        return {"outcome": row["outcome"]}
    frames, handshakes, restarts = row["blocks"], row["controls"], row["restarts"]
    require(len(frames) == cycles and len(row["page_ms"]) == cycles * 6, "incomplete TLS block")
    require(row["period"] in (6, 8, 10, 12, 14, 16, 19, 22, 26, 32, 38), "clock")
    require(0 <= row["late"] <= 6 * cycles and 0 <= row["spill"] <= 6 * cycles, "scheduling")
    require(all(0 < ms < 151000 for ms in row["page_ms"]), "invalid timings")
    require(len(handshakes) == len(restarts) == 4 and min(handshakes) >= 1 and min(restarts) >= 0,
            "missing channel counts")
    for volume, up, down, uother, dother in frames:
        require(0 <= uother < up and 0 <= dother < down, "packet count")
        require((up + down) * 40 <= volume <= (up + down) * 1500, "wire volume")
    if "freqs" in row:
        require([lengths(f) for f in row["freqs"]] == frames, "inconsistent block totals")
    # Keep the final two-decimal summaries stable across Python's change
    # to the float summation algorithm in 3.12.
    delays = [fsum(row["page_ms"][i:i + 6]) for i in range(0, 6 * cycles, 6)]
    return {"outcome": "complete", "period": row["period"], "median": median(delays),
            "first": median(delays[:2]), "last": median(delays[-2:]), "spill": row["spill"],
            "late": row["late"], "restarts": sum(restarts), "handshakes": handshakes[0],
            "up": sum(f[1] for f in frames), "down": sum(f[2] for f in frames),
            "other_up": sum(f[3] for f in frames), "other_down": sum(f[4] for f in frames),
            "first_other_down": sum(f[4] for f in frames[:2]),
            "post_other_down": sum(f[4] for f in frames[2:]),
            "MB_hour": sum(f[0] for f in frames) * 0.0036 / (43.2 * cycles)}


def summarize(data, base):
    valid = {k: v for k, v in data.items() if v["outcome"] == "complete"}
    matched = [k for k in sorted(valid) if base[k]["outcome"] == "complete"]
    same = [k for k in matched if valid[k]["period"] == base[k]["period"]]

    def ratio(keys):
        return round(median(valid[k]["median"] / base[k]["median"] for k in keys), 4) if keys else None

    summary = {"outcomes": dict(sorted(Counter(r["outcome"] for r in data.values()).items())),
               "paired": len(matched), "paired_duration_ratio": ratio(matched),
               "same_clock": len(same), "same_clock_duration_ratio": ratio(same)}
    if valid:
        summary["median"] = {key: round(median(x[key] for x in valid.values()), 2)
                             for key in ("first", "last", "median", "MB_hour")}
        summary["median_last_over_first"] = round(median(v["last"] / v["first"]
                                                         for v in valid.values()), 4)
        summary["total"] = {key: sum(x[key] for x in valid.values())
                            for key in ("late", "spill", "handshakes", "restarts", "up", "down",
                                        "other_up", "other_down", "first_other_down", "post_other_down")}
        summary["max_other_down_per_session"] = max(v["other_down"] for v in valid.values())
    return summary


def evaluate(path, arms, cases, cycles):
    by_arm = {arm: {} for arm in arms}
    for line in path.read_bytes().splitlines():
        r = json.loads(line)
        key = r["session"]
        group = by_arm[r["variant"]]
        require(key in cases and key not in group, "unexpected or repeated session")
        group[key] = session(r, cycles)
    require(all(set(v) == set(cases) for v in by_arm.values()), "missing measurement")
    out = {"sha256": sha256(path.read_bytes()).hexdigest(), "cycles": cycles}
    for arm, values in by_arm.items():
        out[arm] = summarize(values, by_arm[arms[0]])
        out[arm]["by_base_RTT"] = {}
        for i, (delay, _) in enumerate(LINKS):
            group = {k: v for k, v in values.items() if (k - 19010) % 3 == i}
            if group:
                sample = summarize(group, by_arm[arms[0]])
                out[arm]["by_base_RTT"][str(delay)] = {
                    "pairs": sample["paired"], "ratio": sample["paired_duration_ratio"],
                    "other_down": sample.get("total", {}).get("other_down")}
    return out


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--short", action="store_true")
    args = parser.parse_args()
    name = "phase" if args.short else "rotation"
    design = (SHORT_ARMS, SHORT_CASES, 5) if args.short else (LONG_ARMS, range(19010, 19019), 15)
    result = evaluate(HERE / (name + "-series.jsonl"), *design)
    if args.check:
        require(result == json.loads((HERE / (name + ".json")).read_bytes()), name + " replay mismatch")
    print(json.dumps(result, indent=2))
