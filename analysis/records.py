"""Integrity checks on the normalized measurement records. No client code is required."""

from collections import Counter
import gzip
import hashlib
import json
import math
from pathlib import Path
import random
import re

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
SEED = 20261212
ARMS = ("economy", "mirror", "paired", "openvpn", "wireguard")
OFFSETS = {"reference": 0, "aggregate": 1000, "both": 2000, "short": 3000}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def check_files():
    expected = {}
    for line in (DATA / "SHA256SUMS").read_text().splitlines():
        digest, filename = line.split("  ")
        expected[filename] = digest
    actual = {
        f.name: hashlib.sha256(f.read_bytes()).hexdigest()
        for f in DATA.glob("*.jsonl.gz")
    }
    require(
        actual == expected and len(actual) == 10, "data inventory or SHA-256 mismatch"
    )


def read(name):
    with gzip.open(DATA / f"{name}.jsonl.gz", "rt", encoding="utf-8") as stream:
        return [json.loads(line) for line in stream]


def schedule(block, offset):
    """Reconstruct planned events independently of the captured send timestamps."""
    rng = random.Random(SEED + offset + block)
    labels = ["idle", "even", "burst"] * 2
    rng.shuffle(labels)
    payloads = [
        [rng.randint(144, 620) * sign for sign in (-1, 1) * 12] for _ in range(2)
    ]
    seen = Counter()
    for label in labels:
        plan = []
        if label != "idle":
            for j, size in enumerate(payloads[seen[label]]):
                cluster, within = divmod(j, 8)
                t = 48 * j if label == "even" else 385 * cluster + 4 * within
                plan.append((t + rng.randrange(4), size))
            seen[label] += 1
        yield label, plan


def trace_ok(trace, duration):
    last = 0
    for t, n in trace:
        require(
            last <= t <= duration and type(n) is int and 28 <= abs(n) <= 65535,
            "invalid outer packet",
        )
        last = t


def check_windows(record, offset):
    block = record["block"]
    for index, (window, (label, plan)) in enumerate(
        zip(record["windows"], schedule(block, offset), strict=True)
    ):
        require(window["label"] == label, f"wrong label in block {block}")
        last = 0
        for (ms, size), (due, expected), delay in zip(
            window["clear"], plan, window["delay_ms"], strict=True
        ):
            require(
                last <= ms < 1200 and ms >= due and size == expected,
                f"wrong schedule in block {block}",
            )
            require(0 < delay <= (6 - index) * 1800 - ms + 0.001, "incomplete delivery")
            last = ms
        trace_ok(window["outer"], 1800)
    signs = {n > 0 for w in record["windows"] for _, n in w["outer"]}
    require(len(signs) == 2, "capture lacks one direction")


def check_messages(row):
    require(row["active"] == (row["block"] // 2) % 2, "wrong measurement order")
    require(
        len(row["outer"]) == 2 and len(row["sent_ms"]) == 540,
        "incomplete message series",
    )
    for trace in row["outer"]:
        trace_ok(trace, 4000)
    previous = 0
    for t, delay in zip(row["sent_ms"], row["delivery_ms"], strict=True):
        require(
            previous <= t < 4000 and 0 < delay and t + delay <= 4000.001,
            "message outside its interval",
        )
        previous = t


def checked_study(study, fingerprints):
    """One block per run and arm. Account for the one failed attempt explicitly."""
    public = study in ("reference", "messages")
    labels = (
        (ARMS if study == "reference" else ARMS[:3]) if public else ("before", "after")
    )
    count = {"reference": 24, "messages": 8}.get(study, 48)
    grouped = {label: {} for label in labels}
    failures = []
    active = Counter()
    for record in read(study):
        block = record["block"]
        require(type(block) is int and 0 <= block < count, "invalid block")
        arm = record["arm"]
        label = arm if public else record["build"]
        require(label in labels and (public or arm == "economy"), "wrong arm")
        require(block not in grouped[label], "duplicate block")
        require(
            record["delay_ms"] == 16 * (1 + block % 2) and record["jitter_ms"] == 2,
            "wrong link",
        )
        grouped[label][block] = record
        if arm == "economy":
            c = record["calibration"]
            require(
                (c["period"], c["slot"]) == (38, 912) and len(c["probes"]) == 6,
                "wrong shaping profile",
            )
            times = c["probes"][-4:]
            spread = max(times) - min(times)
            lead = 8 + min(math.ceil(spread / 8), 6)
            estimate = max(times) + spread
            flight = math.ceil((estimate + lead) / 38)
            reserve = 5 if flight <= 2 else 6 if flight == 3 else max(7, flight + 2)
            require(
                c["lead"] == lead
                and c["window"] == max(2, math.ceil(estimate / 38))
                and c["reserve"] == reserve <= 11
                and c["prefill"] == max(11, 2 * reserve - 3),
                "inconsistent calibration",
            )
            if study == "short" and label == "after":
                use = reserve == 5
                require(c["preview"] is use, "inconsistent calibration")
                active[str(record["delay_ms"])] += int(use)
        if "failure" in record:
            failures.append([label, block, record["failure"]])
            require(
                "windows" not in record and "log_digest" in record,
                "invalid failure record",
            )
            continue
        required = {"openvpn"}
        if arm == "economy":
            required.update(("shape", "client", "padded-entry"))
        elif arm != "openvpn":
            required.add("wgref")
            if arm == "paired":
                required.add("policies.json")
        require(set(record["sha256"]) == required, "missing build identifiers")
        for key, digest in record["sha256"].items():
            if label == "after" and key == "shape":
                key = study + "-launcher"
            require(
                re.fullmatch("[0-9a-f]{64}", digest)
                and fingerprints.setdefault(key, digest) == digest,
                "build changed",
            )
        if study == "messages":
            check_messages(record)
        else:
            check_windows(record, OFFSETS[study])
    require(all(len(group) == count for group in grouped.values()), "missing trial")
    expected = [["after", 37, "cover timeout"]] if study == "short" else []
    require(failures == expected, "failure ledger mismatch")
    if not public:
        require(
            fingerprints[study + "-launcher"] != fingerprints["shape"],
            "identical builds",
        )
    return grouped, failures, dict(active)
