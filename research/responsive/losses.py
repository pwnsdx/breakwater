#!/usr/bin/env python3
"""Replay burst-loss trials on the local, encrypted OpenVPN entry link."""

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
FIELDS = ("series session method rtt_ms jitter_ms side planned offset_ms request_ms outcome "
          "period_ms erased_ms verified other_down p50_ms p95_ms max_ms repairs stride").split()
PERIODS = {6, 8, 10, 12, 14, 16, 19, 22, 26, 32, 38}
PILOT = (1201, [(0, 120), (1300, 120), (2460, 120)], ("up", "down"),
         [(38, 2), (92, 5), (177, 6)], range(1, 5))
SEPARATE = (2401, [(511, 105), (2139, 127)], ("up",),
            [(34, 2), (89, 4), (162, 5)], ((2, 2), (2, 3), (3, 2), (3, 3), (4, 2)))
DESIGNS = {
    "pilot": (("single",), *PILOT),
    "instrumented": (("single", "aligned"), *PILOT),
    "short": (("single", "four"), 1401, [(311, 118), (1581, 196), (3025, 71)],
              ("up", "down"), [(25, 2), (69, 4), (118, 4), (157, 5), (203, 6)], range(6)),
    "long": (("four", "flight"), 1701, [(640, 148), (2170, 83)], ("up",),
             [(29, 2), (84, 4), (136, 5), (187, 6)], (4, 5, 6, 7, 9, 12)),
    "confirm": (("single", "flight"), 1801, [(898, 108), (2318, 167)],
                ("up", "down"), [(32, 2), (63, 3), (105, 4), (147, 5), (196, 6)], range(8)),
    "advance": (("flight", "growth"), 2201, [(479, 117), (2030, 97)], ("up",),
                [(35, 2), (89, 4), (141, 5), (195, 6)], (2, 4, 6, 7, 9, 12)),
    "ceiling": (("flight", "growth", "stretch", "widen"), 2301, [(584, 112), (2735, 95)],
                ("up",), [(33, 2), (86, 4), (138, 4), (188, 6)], (0, 3, 6, 8, 10, 12)),
    "separate": (("single", "widen"), *SEPARATE),
    "masked": (("compact", "map"), *SEPARATE),
    "final": (("single", "map"), 2501, [(437, 140), (1970, 96)], ("up", "down"),
              [(33, 2), (77, 3), (133, 5), (199, 6)],
              (0, 1, 2, 4, 7, 12, (2, 2), (3, 2), (3, 3), (4, 2))),
}


def expected(design):
    methods, start, offsets, sides, links, counts = design
    cases = product(offsets, sides, links, counts)
    return {(i, method): (d, j, side, width, offset, spacing, stride)
            for i, ((offset, spacing), side, (d, j), n) in enumerate(cases, start)
            for width, stride in [n if isinstance(n, tuple) else (n, 1)]
            for method in methods}


def validate(row):
    outcome = row["outcome"]
    count = int(row["planned"])
    offset = int(row["offset_ms"])
    losses = [int(x) for x in row["erased_ms"].split()]
    repairs = [int(x) for x in row["repairs"].split()]
    size = 1 if row["method"] == "single" else 4
    require(not repairs or (row["series"] == "instrumented" and
                            all(1 <= n <= size for n in repairs)), "unexpected repair evidence")
    require(len(losses) <= count and sorted(losses) == losses and
            all(offset <= t < 18000 for t in losses), "invalid loss schedule")
    if row["period_ms"]:
        require(int(row["period_ms"]) in PERIODS and
                outcome in ("complete", "timeout", "channel", "overload"), "unknown clock or stop")
    else:
        require(outcome == "latency" and not losses and not repairs, "unexpected link activity")
    if outcome == "complete":
        wanted = 4300 // int(row["request_ms"]) + 1
        require(int(row["verified"]) == wanted and len(losses) == count, "short test")
        require(0 < float(row["p50_ms"]) <= float(row["p95_ms"]) <=
                float(row["max_ms"]) < 18000 and int(row["other_down"]) >= 0, "bad delivery")
    else:
        require(not any(row[k] for k in FIELDS[12:17]), "incomplete timing sample")


def read(path, designs=DESIGNS):
    plan = {name: expected(design) for name, design in designs.items()}
    arms = {name: {method: {} for method in design[0]} for name, design in designs.items()}
    with path.open(encoding="ascii") as f:
        rows = csv.DictReader(f)
        require(rows.fieldnames == FIELDS, "unexpected loss fields")
        for r in rows:
            require(set(r) == set(FIELDS) and None not in r.values(), "damaged row")
            group, i, method = r["series"], int(r["session"]), r["method"]
            case = (int(r["rtt_ms"]), int(r["jitter_ms"]), r["side"],
                    int(r["planned"]), int(r["offset_ms"]), int(r["request_ms"]), int(r["stride"]))
            require(group in plan and plan[group].pop((i, method), None) == case,
                    "unexpected, duplicate or unpaired loss trial")
            validate(r)
            arms[group][method][i] = r
    require(not any(plan.values()), "missing loss trial")
    return arms


def counts(rows):
    rows = list(rows)
    outcomes = dict(sorted(Counter(r["outcome"] for r in rows).items()))
    complete = [r for r in rows if r["outcome"] == "complete"]
    return {
        "attempts": len(rows),
        "outcomes": outcomes,
        "admitted": sum(bool(r["period_ms"]) for r in rows),
        "full_loss_schedule": sum(bool(r["period_ms"]) and
                                  len(r["erased_ms"].split()) == int(r["planned"]) for r in rows),
        "erased": sum(len(r["erased_ms"].split()) for r in rows),
        "verified": sum(int(r["verified"]) for r in complete),
        "repairs_by_gap": dict(sorted(Counter(k for r in rows for k in r["repairs"].split()).items())),
    }


def compare(arms, ids):
    methods = list(arms)
    out = {m: counts(arms[m][i] for i in ids) for m in methods}
    if len(methods) < 2:
        return out
    good = [i for i in ids if all(r[i]["outcome"] == "complete" for r in arms.values())]
    if len(methods) == 2:
        a, b = arms.values()
        paired = Counter(("both" if i in good else "first" if a[i]["outcome"] == "complete"
                          else "second" if b[i]["outcome"] == "complete" else "neither") for i in ids)
        out["completion"] = {k: paired[k] for k in ("both", "first", "second", "neither")}
    else:
        out["completion"] = {"all": len(good), "incomplete": len(ids) - len(good)}
    if good:
        out["paired"] = {m: {
            "p50_ms": round(median(float(r[i]["p50_ms"]) for i in good), 2),
            "p95_ms": round(median(float(r[i]["p95_ms"]) for i in good), 2),
            "max_ms": max(float(r[i]["max_ms"]) for i in good),
            "other_down": sum(int(r[i]["other_down"]) for i in good),
        } for m, r in arms.items()}
    return out


def evaluate(path, designs=DESIGNS):
    groups = read(path, designs)
    result = {"sha256": sha256(path.read_bytes()).hexdigest()}
    for group, arms in groups.items():
        first = next(iter(arms.values()))
        cases = {"all": list(first)}
        for i, r in first.items():
            n = int(r["planned"])
            side = r["side"]
            stride = int(r["stride"])
            key = side + "_" + str(n) + (f"_step_{stride}" if stride > 1 else "")
            cases.setdefault(key, []).append(i)
            cases.setdefault("spaced" if stride > 1 else "adjacent", []).append(i)
            if n <= 1:
                cases.setdefault("zero_one", []).append(i)
            if side == "up" and 2 <= n <= (4 if group == "short" else 5):
                cases.setdefault("short_up", []).append(i)
        result[group] = {"methods": list(arms), **{k: compare(arms, ids) for k, ids in cases.items()}}
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    output = evaluate(HERE / "losses.csv")
    if args.check:
        require(output == json.loads((HERE / "losses.json").read_bytes()), "changed loss trials")
    print(json.dumps(output, sort_keys=True, indent=2))
