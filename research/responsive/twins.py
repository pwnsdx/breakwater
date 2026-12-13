#!/usr/bin/env python3
"""Compare packet metadata to an idle world using exactly the same virtual link."""

import argparse
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

from replay import ARMS, HERE, PATHS, WINDOW_MS, p95, require, trial

PAYLOAD = 512
RATES = (8, 25, 50, 100, 150, 300, 600, 900, 1200)
DURATION = 6 * WINDOW_MS
REPEATS = 10
SEED = 5700


def workload(kbps, group):
    """Offer the same rate in both directions. Each packet carries 512 application bytes."""
    count = kbps * DURATION // (8 * PAYLOAD)
    for i in range(count):
        t = (i // group * group) * DURATION // count
        yield t, -PAYLOAD
        yield t, PAYLOAD


def plans(folder):
    with (folder / "plans").open("w", encoding="ascii") as output:
        for i in range(REPEATS * len(PATHS)):
            ms = PATHS[i % len(PATHS)]
            seed = SEED + i
            for rate, group in [(0, 1)] + [(n, g) for n in RATES for g in (1, 4)]:
                events = list(workload(rate, group))
                print(seed, ms, *(x for pair in events for x in pair), file=output)
                yield seed, ms, rate, group, len(events)


def read(path):
    header = None
    with path.open(encoding="ascii") as f:
        for line in f:
            if not line.strip():
                continue
            tag, x, y = line.split()
            x, y = int(x), int(y)
            if tag == "B":
                if header is not None:
                    yield header, packets, delays
                header = (x, y)
                packets, delays = [], []
            elif tag == "P":
                packets.append((x, y))
            elif tag == "D":
                delays.append(abs(y))
            elif tag != "C":
                raise ValueError(f"invalid observation {tag}")
    require(header is not None, "no results")
    yield header, packets, delays


def compare(path, specs):
    groups = defaultdict(list)
    for spec, result in zip(specs, read(path), strict=True):
        seed, ms, rate, group, count = spec
        (key, ok), packets, delays = result
        require(seed == key and ok in (0, 1), "invalid or misplaced session")
        # Inbound packets are logged at their delivery time. Keep stable
        # ordering for simultaneous observations at the client.
        packets.sort(key=lambda z: z[0])
        if ok:
            require(len(delays) == count, "incomplete delivery")
            require({n > 0 for _, n in packets} == {True, False}, "missing direction")
        if rate == 0:
            require(ok and count == 0, "missing idle control")
            idle = packets
            continue
        same = bool(ok) and packets == idle
        groups[rate, group].append((ms, ok, same, p95(delays) if ok else None))
    result = []
    for (rate, g), rows in groups.items():
        tails = [v for *_, v in rows if v is not None]
        result.append({
            "payload_kbit_s_each_way": rate,
            "packets_per_burst": g,
            "attempts": len(rows),
            "complete": len(tails),
            "identical_to_idle": sum(same for _, _, same, _ in rows),
            "median_completed_p95_ms": median(tails) if tails else None,
            "by_one_way_ms": {
                ms: {
                    "complete": sum(ok for link, ok, _, _ in rows if link == ms),
                    "identical": sum(same for link, _, same, _ in rows if link == ms),
                } for ms in PATHS
            },
        })
    return {"trace_sha256": sha256(path.read_bytes()).hexdigest(), "groups": result}


def evaluate(folder):
    specs = list(plans(folder))
    trial(folder)
    return {
        "payload_bytes": PAYLOAD,
        "duration_ms": DURATION,
        "idle_controls_per_arm": REPEATS * len(PATHS),
        **{a: compare(folder / f"{a}.txt", specs) for a in ARMS},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="breakwater-twins-") as tmp:
        result = json.loads(json.dumps(evaluate(Path(tmp))))
    if args.check:
        require(result == json.loads((HERE / "twins.json").read_text()), "twin replay mismatch")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
