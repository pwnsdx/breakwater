#!/usr/bin/env python3
"""Replay two userspace policies over isolated virtual TCP connections."""

import argparse
import hashlib
import json
import os
from pathlib import Path
from statistics import median, mean
import subprocess
import sys
from tempfile import TemporaryDirectory

from observe import ROOT, WINDOW_MS, paired, predictions, score
from analysis.metrics import p95
from analysis.records import SEED, require, schedule

HERE = Path(__file__).resolve().parent
PATHS = (10, 22, 47, 90, 145)
OFFSET = 522000
ARMS = ("reference", "responsive")
DIVISION = 300


def plans(folder, count):
    truth = {}
    with (folder / "plans").open("w", encoding="ascii") as output:
        for i in range(count):
            windows = list(schedule(i, OFFSET))
            truth[i] = [label for label, _ in windows]
            messages = [
                (WINDOW_MS * j + timestamp, payload)
                for j, (_, events) in enumerate(windows)
                for timestamp, payload in events
            ]
            require(len(messages) == 96, "unexpected message count")
            print(
                i,
                PATHS[i % len(PATHS)],
                *(n for pair in messages for n in pair),
                file=output,
            )
    return truth


def trial(folder):
    subprocess.run(
        [
            "cargo", "test", "--offline", "--locked", "--release",
            "-p", "breakwater-transport", "--lib",
            "userspace::tests::study::study_paths", "--", "--ignored", "--exact",
        ],
        env={**os.environ, "BREAKWATER_STUDY": str(folder)},
        cwd=ROOT / "rust",
        stdout=sys.stderr,
        check=True,
    )


def parse(path, count):
    packets, delays, intervals, lengths = {}, {}, {}, set()
    seen = set()
    key = None
    with path.open(encoding="ascii") as stream:
        for line in stream:
            if not line.strip():
                continue
            kind, a, b = line.split()
            x, value = int(a), int(b)
            if kind == "B":
                require(x not in seen and value in (0, 1), "invalid completion record")
                seen.add(x)
                key = x if value else None
                if key is not None:
                    packets[key] = [[] for _ in range(6)]
                    delays[key] = []
            elif key is None:
                continue
            elif kind == "C":
                lengths.add(x)
                intervals[key] = value
            elif kind == "P":
                j, ms = divmod(x, WINDOW_MS)
                require(0 <= j < 6 and abs(value) >= 40, "invalid packet")
                packets[key][j].append((ms, value + (64 if value > 0 else -64)))
            elif kind == "D":
                delays[key].append(value)
            else:
                raise ValueError(f"unrecognized measurement {kind}")
    require(seen == set(range(count)), "missing session")
    require(len(lengths) == 1, "slot length changed within an arm")
    require(set(packets) == set(intervals), "missing interval")
    for key, windows in packets.items():
        require(len(delays[key]) == 96, "incomplete delivery")
        for w in windows:
            w.sort(key=lambda entry: entry[0])
            require({n > 0 for t, n in w} == {True, False}, "missing direction")
    return packets, delays, intervals, lengths.pop()


def summarize(keys, packets, delays, intervals):
    samples = [v for k in keys for v in delays[k]]
    times = [abs(n) for n in samples]
    wire = [abs(n) for k in keys for w in packets[k] for _, n in w]
    duration = len(keys) * 6 * WINDOW_MS / 1000
    return {
        "sessions": len(keys),
        "messages": len(times),
        "intervals_ms": sorted({intervals[k] for k in keys}),
        "median_ms": median(times),
        "up_p95_ms": p95([-v for v in samples if v < 0]),
        "down_p95_ms": p95([v for v in samples if v > 0]),
        "packets_per_second": round(len(wire) / duration, 1),
        "inner_ip_MB_per_hour": round((sum(wire) - 64 * len(wire)) * 0.0036 / duration, 2),
        "projected_MB_per_hour": round(sum(wire) * 0.0036 / duration, 2),
    }


def evaluate(folder, division):
    count = 2 * division
    truth = plans(folder, count)
    trial(folder)
    links = {i: PATHS[i % len(PATHS)] for i in truth}
    accuracies = {}
    result = {
        "seed": SEED + OFFSET,
        "train_sessions": division,
        "test_sessions": division,
        "windows_per_session": 6,
        "messages_per_session": 96,
    }
    for arm in ARMS:
        path = folder / f"{arm}.txt"
        data, delays, periods, quantum = parse(path, count)
        train = [k for k in range(division) if k in data]
        test = [k for k in range(division, count) if k in data]
        guesses = predictions(data, truth, train, test, quantum)
        metrics, accuracies[arm] = score(truth, guesses)
        by_link = {}
        for ms in PATHS:
            keys = [k for k in test if links[k] == ms]
            by_link[ms] = {
                **summarize(keys, data, delays, periods),
                "forest_percent": round(mean(accuracies[arm]["forest"][k] for k in keys), 2),
            }
        result[arm] = {
            "quantum": quantum,
            "trace_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "failed_sessions": sorted(set(truth) - set(data)),
            "test": summarize(test, data, delays, periods),
            "by_one_way_ms": by_link,
            "observers": metrics,
        }
    result["paired"] = {
        name: paired(reference, accuracies["responsive"][name], links)
        for name, reference in accuracies["reference"].items()
    }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="compare with the released summary")
    parser.add_argument("--smoke", action="store_true", help="run only ten sessions per split")
    parser.add_argument("--keep", type=Path, help="save raw synthetic observations in a new directory")
    args = parser.parse_args()
    if args.smoke and args.check:
        parser.error("--smoke and --check are mutually exclusive")
    with TemporaryDirectory(prefix="breakwater-study-") as tmp:
        if args.keep:
            args.keep.mkdir()
        result = evaluate((args.keep or Path(tmp)).resolve(), 10 if args.smoke else DIVISION)
    if args.check:
        require(
            json.loads(json.dumps(result)) == json.loads((HERE / "results.json").read_text()),
            "replay differs from the released summary",
        )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
