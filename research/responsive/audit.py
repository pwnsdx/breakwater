#!/usr/bin/env python3
"""Check the supplementary trial registers and aggregate the isolated host measurements."""

from argparse import ArgumentParser
from collections import Counter, defaultdict
import csv
import gzip
from hashlib import sha256
from itertools import product
import json
from statistics import median

import live_access
from stock import HERE, ARMS, LONG_VIEW, RELEASE, require

RECOVERY = "6291fae"
RESPONSIVE = "e9f174c"
CLOCKS = (6, 8, 10, 12, 14, 16, 19, 22, 26, 32, 38)
LINKS = ("fast", "asymmetric", "limited", "distant", "uplink")
SIMULATED = LINKS[:-1] + ("variable",)
ENTRIES = ("openvpn", "ikev2")
INTEGRATION = ("setup revision entry task link pair arm outcome period_ms elapsed_ms bodies "
               "replies expected kbit_s p95_ms dns dns_max_ms refused_exit_test").split()
CONTINUITY = ("build entry link target_s planned_losses outcome period_ms marker_s batches verified "
              "dns_first p50_ms p95_ms max_ms").split()


def rows(file, fields):
    with (HERE / file).open(encoding="ascii", newline="") as stream:
        reader = csv.DictReader(stream)
        require(reader.fieldnames == fields, f"wrong schema in {file}")
        for r in reader:
            require(None not in r and None not in r.values(), f"broken row in {file}")
            yield r


def group_names():
    for setup in ("pilot", "model"):
        yield setup, RESPONSIVE, "simulated", "tls", SIMULATED, 3
    yield "model", RESPONSIVE, "simulated", "download", SIMULATED, 1
    for entry in ENTRIES:
        yield "embedded", RESPONSIVE, entry, "tls", ("local",), 6
        yield "embedded", RESPONSIVE, entry, "tls", LINKS, 3
        yield "embedded", RESPONSIVE, entry, "download", ("local", *LINKS), 1
        yield "embedded", RECOVERY, entry, "tls", ("local",), 1
    for task in ("h2", "h3"):
        yield "embedded", RESPONSIVE, "openvpn", task, ("fast", "asymmetric", "uplink"), 3


def schedule():
    for setup, revision, entry, task, links, count in group_names():
        for link in links:
            retry = (entry, task, link) == ("openvpn", "download", "uplink")
            for rep in range(1, count + 1 + retry):
                for arm in (ARMS if revision == RESPONSIVE else ("responsive",)):
                    yield setup, revision, entry, task, link, rep, arm


def host_record(row):
    setup, revision, entry, task, link, pair, arm, outcome = (row[k] for k in INTEGRATION[:8])
    require(outcome in ("complete", "channel", "teardown"), "unknown outcome")
    require(outcome != "teardown" or setup == "pilot", "unexpected fixture error")
    if setup == "pilot":
        require(not row["period_ms"], "no clock in pilot")
    else:
        require(int(row["period_ms"]) in ((38,) if arm == "reference" else CLOCKS), "bad clock")
    require(int(row["elapsed_ms"]) > 0, "missing elapsed time")
    rejection = (task == "tls" and link == "local" and arm == "responsive" and pair == "1")
    require(row["refused_exit_test"] == ("1" if rejection else ""), "unexpected refusal test")
    if task == "download":
        require(not row["bodies"] and 0 < int(row["replies"]) <= int(row["expected"]), "bad replies")
        require(all(int(row[k]) > 0 for k in INTEGRATION[13:17]), "missing download data")
        if outcome == "complete":
            require(row["replies"] == row["expected"] and int(row["dns"]) == 19, "short run")
    else:
        require(not any(row[k] for k in INTEGRATION[11:17]), "unexpected download field")
        require(int(row["bodies"]) == (4 if task == "tls" else 13), "incomplete response")
    return setup, revision, entry, task, link, int(pair), arm


def matched(pairs, task):
    key = "kbit_s" if task == "download" else "elapsed_ms"
    x = [(int(a[key]), int(b[key])) for a, b in pairs]
    require(x, "no complete host pairs")
    gains = [b / a if task == "download" else a / b for a, b in x]
    return {"pairs": len(x), "wins": sum(g > 1 for g in gains),
            "reference": median(a for a, _ in x), "responsive": median(b for _, b in x),
            "median_gain": round(median(gains), 4)}


def host():
    trials = {}
    for r in rows("integration.csv", INTEGRATION):
        k = host_record(r)
        require(k not in trials, "duplicate host trial")
        trials[k] = r
    require(set(trials) == set(schedule()), "wrong host design")
    report = {}
    groups = defaultdict(list)
    for (setup, rev, entry, task, link, i, arm), a in trials.items():
        name = f"{setup}-{entry}-{task}"
        if rev == RECOVERY:
            report[f"{name}-{rev}"] = {"elapsed_ms": int(a["elapsed_ms"]), "outcome": a["outcome"]}
            continue
        if arm != "reference":
            continue
        b = trials[setup, rev, entry, task, link, i, "responsive"]
        for subset in ((link, "paths") if link != "local" else (link,)):
            groups[name, subset, task].append((a, b))
        if task in ("h2", "h3"):
            groups["embedded-openvpn-pages", "paths", "pages"].append((a, b))
    for (name, subset, task), group in groups.items():
        finished = [(a, b) for a, b in group if a["outcome"] == b["outcome"] == "complete"]
        summary = {"outcomes": dict(Counter(r["outcome"] for pair in group for r in pair)),
                   "attempted_pairs": len(group),
                   "verified_bodies": sum(int(r["bodies"] or 0) for pair in group for r in pair)}
        if finished:
            summary.update(matched(finished, task))
        report.setdefault(name, {})[subset] = summary
    return report


def continuity():
    result = []
    for r in rows("continuity.csv", CONTINUITY):
        require(r["entry"] in ENTRIES and r["link"] in LINKS, "unknown continuity test")
        require(int(r["period_ms"]) in CLOCKS, "unsupported clock")
        require(r["outcome"] in ("complete", "cover-timeout", "ordering-check"), "bad outcome")
        if r["marker_s"]:
            require(0 < int(r["marker_s"]) <= int(r["target_s"]), "bad checkpoint")
            require(0 < int(r["dns_first"]) <= int(r["batches"]) <= int(r["verified"]), "bad count")
            require(0 < int(r["p50_ms"]) <= int(r["p95_ms"]) <= int(r["max_ms"]), "bad times")
        else:
            require(not any(r[k] for k in CONTINUITY[7:]), "invented checkpoint")
        if r["outcome"] == "complete":
            require(r["target_s"] and r["target_s"] == r["marker_s"], "short session")
        elif r["marker_s"]:
            require(int(r["marker_s"]) < int(r["target_s"]), "unexpected final checkpoint")
        if r["build"] == RECOVERY:
            gaps = [int(x) for x in r["planned_losses"].split()]
            require(gaps == ([3, 5, 7, 9, 10, 12] if r["target_s"] == "124" else []), "bad losses")
            result.append(r)
    require(Counter((a["entry"], a["target_s"]) for a in result)
            == Counter(product(ENTRIES, ("124", "3600"))), "missing continuity trial")
    return result


def unfinished_design():
    series = {**{k: RELEASE[k] for k in ("release-load", "release-busy")},
              **LONG_VIEW, **live_access.DESIGN}
    for k, c in series.items():
        yield from product(["repeat"], [k], ARMS, range(c.start, c.stop))
    yield from product(["pressure"], ["prefix"], ("map", "prefix"), range(31010, 31082))
    yield from product(["visibility"], ["fixed-horizon"], ("map", "single"), range(36010, 36550))
    arms = ("current", "pay16x32x0x0x0", "pay16x32x2x0x0", "pay16x32x4x0x0",
            "pay16x32x2x1x0", "pay14x40x4x1x0", "pay16x32x4x1x4", "pay12x40x6x0x3")
    yield from product(["window"], ["short-request"], arms, range(1001, 1037))
    paths = [f"{p}-{k}" for p, k in product(("h2", "h3"), ("wifi", "cell", "low"))]
    yield from product(["browser-model"], paths, ("reference", "map"), range(1, 5))


def interrupted():
    planned = set(unfinished_design())
    counts = defaultdict(Counter)
    for r in rows("interrupted.csv", ["study", "design", "arm", "trial", "outcome"]):
        k = r["study"], r["design"], r["arm"], int(r["trial"])
        require(k in planned, "duplicate or unplanned attempt")
        planned.remove(k)
        require(r["outcome"] in ("complete", "channel", "guest", "latency", "timeout",
                                 "source_full", "unobserved"), "unknown disposition")
        counts[k[0]][r["outcome"]] += 1
    require(not planned, "missing disposition")
    return {k: {"planned": sum(c.values()), "recorded": sum(c.values()) - c["unobserved"],
                "counts": dict(sorted(c.items()))} for k, c in sorted(counts.items())}


def variants():
    """Compare every stored field, including failed cases and the idle digest."""
    names = ("bound-b", "bound-br", "bound-bre", "bound-brep", "bound-e", "staging-18",
             "staging-21", "staging-25", "staging-25a", "staging-25p", "staging-32x", "staging-32xp")
    fields = "seed delay utilization size group interrupted packets complete idle busy p95".split()
    controls = {"map24": [], "prefix24": []}
    with (HERE / "demand.csv").open(encoding="ascii", newline="") as stream:
        for r in csv.DictReader(stream):
            if r["arm"] in controls:
                controls[r["arm"]].append([r[k] for k in fields])
    positions = Counter()
    with gzip.open(HERE / "variants.csv.gz", "rt", encoding="ascii", newline="") as stream:
        reader = csv.reader(stream)
        require(next(reader) == ["variant", *fields], "wrong variant schema")
        for arm, *values in reader:
            expected = controls["prefix24" if arm.endswith("p") else "map24"]
            pos = positions[arm]
            require(pos < len(expected) and values == expected[pos], "variant differs from control")
            positions[arm] += 1
    require(positions == Counter({a: 616 for a in names}), "incomplete capacity comparison")
    return dict(positions)


def fingerprints():
    """SHA-256 of archived inputs and numeric results, in standard checksum format."""
    for path in sorted(HERE.iterdir()):
        if path.suffix in (".csv", ".gz", ".json", ".jsonl"):
            yield f"{sha256(path.read_bytes()).hexdigest()}  {path.name}\n"


def evaluate():
    files = ("interrupted.csv", "integration.csv", "continuity.csv", "variants.csv.gz",
             "producer-errors.json")
    return {"sha256": {f: sha256((HERE / f).read_bytes()).hexdigest() for f in files},
            "host": host(), "continuity": continuity(), "interrupted": interrupted(),
            "equal_rows": variants()}


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true")
    group.add_argument("--manifest", action="store_true", help="print the data manifest")
    args = parser.parse_args()
    if args.manifest:
        print("".join(fingerprints()), end="")
        raise SystemExit(0)
    output = evaluate()
    if args.check:
        require(output == json.loads((HERE / "audit.json").read_bytes()), "changed study register")
        require("".join(fingerprints()) == (HERE / "SHA256SUMS").read_text(encoding="ascii"),
                "changed data files")
    print(json.dumps(output, indent=2))
