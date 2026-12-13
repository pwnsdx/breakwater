#!/usr/bin/env python3
"""Compare bounded receive windows under identical offered datagrams in the virtual link."""

from argparse import ArgumentParser
import csv
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
import re
from statistics import median
from tempfile import TemporaryDirectory

from replay import HERE, p95, require, trial
from twins import read

DELAYS = (13, 25, 42, 55, 66, 79, 91, 104, 121, 139, 153)
LOADS = (42, 56, 62, 69, 76, 82, 89)
TIMES = (6, 8, 10, 12, 14, 16, 19, 22, 26, 32, 38)
DURATION = 10800
BASE = 117200
CONTROL = "map24"
METHODS = (
    CONTROL, "prefix24", "map28", "map31", "same28", "same31",
    "brake28", "brake31", "prefix28", "prefix31",
)
FIELDS = ("arm seed delay utilization size group interrupted packets period "
          "complete idle busy p95").split()


def period(delay, arm=CONTROL):
    """The measured calibration on this deterministic virtual path, in ms."""
    require(arm in METHODS and delay in DELAYS, "unknown calibration")
    flight = 21 if arm.startswith("same") else int(arm[-2:]) - 3
    return next(t for t in TIMES if 2 * delay + 6 + (t if t <= 10 else 8) <= flight * t)


def count_events(delay, size, load):
    # 28 header bytes, 26 framing bytes, one 45-byte command per scheduled slot.
    # Always derive offers from the control, even on a faster experimental clock.
    return DURATION * 1107 * load // (100 * period(delay) * (size + 54))


def events(delay, size, group, load, interrupted):
    n = count_events(delay, size, load)
    for i in range(n):
        t = i // group * group * DURATION // n
        if not interrupted or t < 3900 or 6010 <= t < 7475 or 8740 <= t < 9760:
            yield t, -size
            yield t, size


def plans(output=None):
    for i, (delay, size, group) in enumerate(product(DELAYS, (512, 1024), (1, 6))):
        seed = BASE + i
        if output is not None:
            print(seed, delay, file=output)
        yield seed, delay, 0, size, group, 0, 0
        for load, interrupted in product(LOADS, (0, 1)):
            stream = events(delay, size, group, load, interrupted)
            if output is None:
                count = sum(1 for _ in stream)
            else:
                pairs = list(stream)
                count = len(pairs)
                print(seed, delay, *(v for pair in pairs for v in pair), file=output)
            yield seed, delay, load, size, group, interrupted, count


def digest(packets):
    # Stable sort preserves emission order at identical timestamps.
    packets.sort(key=lambda pair: pair[0])
    return sha256("".join(f"{t} {n}\n" for t, n in packets).encode("ascii")).hexdigest()


def clocks(path):
    with path.open(encoding="ascii") as f:
        for line in f:
            if line.startswith("C "):
                _, quantum, interval = line.split()
                require(quantum == "1152", "wrong byte quantum")
                yield int(interval)


def regenerate(arm, directory):
    with (directory / "plans").open("w", encoding="ascii") as out:
        specs = list(plans(out))
    trial(directory)
    source = directory / "responsive.txt"
    for spec, result, t in zip(specs, read(source), clocks(source), strict=True):
        seed, delay, load, _, _, _, count = spec
        (sid, ok), packets, delays = result
        require(seed == sid and ok in (0, 1) and t == period(delay, arm), "invalid execution")
        if ok:
            require(len(delays) == count and {v > 0 for _, v in packets} == {True, False},
                    "incomplete simulation")
        if not load:
            require(ok, "idle control failed")
            idle = digest(packets)
            continue
        yield [arm, *spec, t, ok, idle, digest(packets) if ok else "", p95(delays) if ok else ""]


def read_rows(path):
    specs = [s for s in plans() if s[2]]
    rows = {}
    with path.open(encoding="ascii", newline="") as stream:
        raw = csv.reader(stream)
        require(next(raw) == FIELDS, "unknown virtual study format")
        for arm, spec in product(METHODS, specs):
            line = next(raw, [])
            require(len(line) == len(FIELDS) and line[0] == arm and
                    tuple(map(int, line[1:8])) == spec, "missing or misplaced offer")
            t, ok = map(int, line[8:10])
            idle, busy, delay = line[10:]
            require(t == period(spec[1], arm) and ok in (0, 1), "unknown admission")
            require(re.fullmatch("[a-f0-9]{64}", idle), "invalid idle digest")
            group = rows.setdefault(arm, [])
            if group and group[-1][1] == spec[0]:
                require(idle == group[-1][-3], "changed idle control")
            if ok:
                require(re.fullmatch("[a-f0-9]{64}", busy) and 0 < int(delay) < 30000,
                        "invalid delivery")
            else:
                require(busy == delay == "", "partial run scored as a delivery")
            group.append([arm, *spec, t, ok, idle, busy, int(delay) if ok else ""])
        require(next(raw, None) is None, "unexpected measurements")
    return rows


def evaluate(path):
    rows = read_rows(path)
    reference = rows[CONTROL]
    result = {"sha256": sha256(path.read_bytes()).hexdigest(), "attempts": len(reference)}
    for arm, records in rows.items():
        finished = [r for r in records if r[9]]
        pairs = [(r, s) for r, s in zip(reference, records, strict=True) if r[9] and s[9]]
        result[arm] = {
            "complete": len(finished),
            "identical": sum(r[-2] == r[-3] for r in finished),
            "interrupted": sum(r[6] for r in finished),
            "by_offered_percent": [sum(r[3] == u for r in finished) for u in LOADS],
            "common": len(pairs),
            "control_only": sum(r[9] for r in reference) - len(pairs),
            "candidate_only": len(finished) - len(pairs),
            "median_p95_ms": median(r[-1] for r in finished),
            "paired_p95_ratio": round(median(s[-1] / r[-1] for r, s in pairs), 4),
            "mean_rate_ratio": round(sum(r[8] / s[8] for r, s in zip(reference, records))
                                     / len(reference), 4),
            "periods_ms": [period(delay, arm) for delay in DELAYS],
        }
    return result


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--rust", choices=METHODS, help="replay an exact, matching Rust checkout")
    args = parser.parse_args()
    source = HERE / "demand.csv"
    output = evaluate(source)
    if args.rust:
        with TemporaryDirectory() as tmp:
            actual = list(regenerate(args.rust, Path(tmp)))
        require(actual == read_rows(source)[args.rust], "virtual study differs from recorded arm")
    if args.check:
        require(output == json.loads((HERE / "demand.json").read_text()), "load study changed")
    print(json.dumps(output, indent=2))
