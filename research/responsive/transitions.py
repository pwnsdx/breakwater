#!/usr/bin/env python3
"""Compare constrained paths, abrupt changes and an independent repetition."""
import argparse
from collections import Counter
import csv
from hashlib import sha256
import json
from pathlib import Path
from random import Random
from statistics import median

import clock
from observe import require
from pages import FREQ

HERE = Path(__file__).resolve().parent
ARMS = {
    "steady": ("ledger", "train"),
    "drop": ("ledger", "service", "shrink"),
    "mixed": ("ledger", "service"),
    "repeat": ("ledger", "witness", "brake"),
}
FIELDS = ("series session method base_ms jitter_ms cap_kbit_s limited flows introduced load "
          "pause_ms loss_period initial_ms period_ms outcome admitted requests ms echo_count "
          "echo_p95_ms entry_bytes drops").split()


def design():
    steady = [(d, j, c, clock.LEGS[(p + i) % 3], 2, "steady", "multi", 0, 0)
              for i, c in enumerate(clock.LIMITS) for p, (d, j) in enumerate(clock.PATHS)]
    paths = [(36, 3), (90, 5), (176, 6)]
    change = [(350, 2, "both"), (350, 2, "up"), (350, 2, "down"), (350, 6, "both"),
              (400, 4, "both"), (550, 3, "both")]
    drops = [(d, j, c, leg, n, "step", "multi", 0, 0) for d, j in [(36, 1)] + paths
             for c, n, leg in change]
    mixed = [(d, j, c, "both", n, when, load, pause, loss) for d, j in paths
             for c, n, when, load, pause, loss in (
                 (450, 3, "steady", "up", 0, 0), (650, 2, "step", "multi", 260, 0),
                 (600, 3, "steady", "multi", 0, 950), (0, 6, "step", "mix", 320, 0),
                 (0, 4, "step", "multi", 0, 385), (0, 1, "steady", "bulk", 0, 0))]
    for series, offset, rows in (("steady", 2000, steady), ("drop", 3000, drops),
                                 ("repeat", 4000, drops[6:]), ("mixed", 5000, mixed)):
        Random(62011 + offset).shuffle(rows)
        for i, case in enumerate(rows, offset):
            for method in ARMS[series]:
                yield (i, method), (series, *case)


def read(path):
    planned = dict(design())
    data = {}
    with path.open(encoding="ascii") as f:
        reader = csv.DictReader(f)
        require(reader.fieldnames == FIELDS, "unexpected fields")
        for r in reader:
            arm, num = r["method"], int(r["session"])
            key = num, arm
            case = (r["series"], *[r[k] for k in FIELDS[3:12]])
            require(key in planned and tuple(map(str, planned.pop(key))) == case, "unplanned trial")
            require(None not in r and r["admitted"] in ("0", "1"), "invalid enrollment")
            if r["admitted"] == "1":
                require(int(r["initial_ms"]) in FREQ and int(r["period_ms"]) in FREQ, "period")
                if arm in ("ledger", "witness"):
                    require(r["initial_ms"] == r["period_ms"], "unexpected clock change")
            outcome = r["outcome"]
            if outcome == "complete":
                require(r["admitted"] == "1", "unadmitted completion")
                n = int(r["flows"])
                require(int(r["requests"]) == n * (2 if r["load"] == "bulk" else 3), "load")
                r["body_KiB"] = n * (400 if r["load"] == "bulk" else 155)
                for k in ("ms", "entry_bytes", "requests", "echo_count", "drops"):
                    r[k] = int(r[k])
                    require(r[k] >= int(k != "drops"), "missing measurement")
                r["echo_p95_ms"] = float(r["echo_p95_ms"])
                require(0 < r["echo_p95_ms"] <= 155000, "invalid delay")
                require(int(r["loss_period"]) or not r["drops"], "unplanned loss")
            else:
                require(outcome in ("timeout", "latency", "overload", "channel"), "unexpected failure")
                require(all(r[k] == "" for k in FIELDS[16:]), "incomplete measurement")
            data.setdefault(r["series"], {}).setdefault(arm, {})[num] = r
    require(not planned, "missing attempts")
    return data


def comparison(a, b):
    good = [i for i in a if a[i]["outcome"] == b[i]["outcome"] == "complete"]
    require(good, "no complete pairs")
    out = {"pairs": len(good), "faster": sum(b[i]["ms"] < a[i]["ms"] for i in good)}
    for k in ("ms", "echo_p95_ms", "entry_bytes"):
        out[k] = {
            "baseline_median": median(a[i][k] for i in good),
            "candidate_median": median(b[i][k] for i in good),
            "median_paired_ratio": round(median(b[i][k] / a[i][k] for i in good), 4),
        }
    return out


def evaluate(path):
    data = read(path)
    result = {"sha256": sha256(path.read_bytes()).hexdigest()}
    for series, names in ARMS.items():
        group = data[series]
        summary = {}
        for name in names:
            rows = list(group[name].values())
            ok = [r for r in rows if r["outcome"] == "complete"]
            summary[name] = {
                "outcomes": dict(sorted(Counter(r["outcome"] for r in rows).items())),
                "failed_after_admission": sum(r["admitted"] == "1" for r in rows) - len(ok),
                "requests_in_completions": sum(r["requests"] for r in ok),
                "drops_in_completions": sum(r["drops"] for r in ok),
                "median_completed_kbit_s": round(median(r["body_KiB"] * 8192 / r["ms"]
                                                        for r in ok), 2),
            }
        result[series] = {
            "attempts_per_arm": len(group["ledger"]),
            "arms": summary,
            "versus_ledger": {m: comparison(group["ledger"], group[m]) for m in names[1:]},
        }
    result["drop"]["shrink_vs_service"] = comparison(data["drop"]["service"], data["drop"]["shrink"])
    result["repeat"]["brake_vs_witness"] = comparison(data["repeat"]["witness"], data["repeat"]["brake"])
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    result = evaluate(HERE / "transitions.csv")
    if args.check:
        require(result == json.loads((HERE / "transitions.json").read_text()), "transition mismatch")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
