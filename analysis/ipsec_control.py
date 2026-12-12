"""Exploratory cost comparison of hybrid and two OpenVPN entry variants."""

import gzip
from hashlib import sha256
import json
from random import Random

from . import ipsec, records
from .records import require

DATA = records.ROOT / "research" / "ipsec-control.jsonl.gz"
OFFSET = 8000
ARMS = ("hybrid", "economy", "plain")
BLOCKS = 12


def order():
    rng = Random(records.SEED + OFFSET)
    for block in range(BLOCKS):
        arms = list(ARMS)
        rng.shuffle(arms)
        for arm in arms:
            yield block, arm


def validate(rows):
    # The primary ledger checks the identity of all seven executables.
    builds = next((r["sha256"] for r in ipsec.load() if "windows" in r), None)
    require(builds is not None, "missing primary build identifiers")
    common = {"block", "arm", "link_ms", "jitter_ms"}
    for row, (block, arm) in zip(rows, order(), strict=True):
        require(
            type(row["block"]) is int and (row["block"], row["arm"]) == (block, arm),
            "unexpected block or arm order",
        )
        require((row["link_ms"], row["jitter_ms"]) == (16, 2), "unexpected link")
        if "failure" in row:
            require(
                set(row) == common | {"failure", "log_digest"}
                and isinstance(row["failure"], str)
                and row["failure"].strip()
                and ipsec._digest(row["log_digest"]),
                "invalid failure record",
            )
            continue
        require(
            set(row)
            == common
            | {"windows", "dummy", "source", "sha256", "gateway", "read_ahead"}
            and ipsec._digest(row["source"])
            and type(row["dummy"]) is int
            and row["dummy"] == 0
            and type(row["read_ahead"]) is bool,
            "invalid control measurement",
        )
        require(row["sha256"] == builds, "build differs from primary study")
        g = row["gateway"]
        if arm == "hybrid":
            require(
                isinstance(g, dict)
                and g.keys() == set(ipsec.GATEWAY_FIELDS)
                and all(type(n) is int for n in g.values())
                and min(g["in"], g["out"]) > 0
                and g["proto_errors"] >= 0,
                "invalid gateway counters",
            )
        else:
            require(g is None, "unexpected gateway")
        records.check_windows(row, OFFSET)


def load():
    blob = DATA.read_bytes()
    require(
        DATA.with_name("ipsec-control.sha256").read_text().split()
        == [sha256(blob).hexdigest(), DATA.name],
        "IPsec control checksum mismatch",
    )
    rows = [json.loads(line) for line in gzip.decompress(blob).splitlines()]
    validate(rows)
    return rows


def _measure(group, matched):
    stats = ipsec._measure(group, matched, fit=False)
    del stats["models"]
    # Each complete session contributes six windows of 1.8 seconds.
    for direction in stats["traffic"].values():
        direction["mb_hour"] = direction["bytes"] / (3000 * len(matched))
        direction["packets_per_second"] = direction["packets"] / (10.8 * len(matched))
    return stats


def cohort(rows):
    groups = {
        a: {r["block"]: r for r in rows if r["arm"] == a and "windows" in r}
        for a in ARMS
    }
    matched = sorted(set.intersection(*(set(g) for g in groups.values())))
    deliveries = {
        a: sum(len(w["delay_ms"]) for r in g.values() for w in r["windows"])
        for a, g in groups.items()
    }
    stats, paired = {}, {}
    if matched:
        stats = {a: _measure(g, matched) for a, g in groups.items()}
        for arm, base in (
            ("hybrid", "economy"),
            ("hybrid", "plain"),
            ("plain", "economy"),
        ):
            comparison = ipsec._compare(stats[base], stats[arm])
            paired[f"{arm}_vs_{base}"] = {"outer_bytes": comparison["outer_bytes"]}
    return dict(
        attempted=len(rows),
        completed={a: len(g) for a, g in groups.items()},
        failures=[
            {key: r[key] for key in ("block", "arm", "failure")}
            for r in rows
            if "failure" in r
        ],
        verified_datagrams=sum(deliveries.values()),
        verified_by_arm=deliveries,
        matched=matched,
        exploratory_diagnostics={a: ipsec._diagnostics(g) for a, g in groups.items()},
        measurements=stats,
        paired=paired,
    )


def run():
    return cohort(load())
