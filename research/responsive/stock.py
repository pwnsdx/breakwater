#!/usr/bin/env python3
"""Replay signed IP sizes and relative time on isolated OpenVPN links."""

import argparse
from collections import Counter
from dataclasses import dataclass
import gzip
import hashlib
import json
from pathlib import Path
from random import Random
from statistics import mean, median

from observe import WINDOW_MS, paired, predictions, score
from analysis.records import require

HERE = Path(__file__).resolve().parent
TRACES = HERE / "stock.jsonl.gz"
START, SPLIT, STOP = 40, 70, 100


@dataclass(frozen=True)
class Corpus:
    start: int
    split: int
    stop: int
    projection: int
    envelope: int
    per_active: int = 12
    windows: int = 24
    tls: bool = False
    percent: int = 0
    continuous: bool = False

    @property
    def echoes(self):
        require(not self.percent and not self.continuous, "workload depends on the trial")
        if self.tls:
            return self.windows
        return self.windows * 2 // 3 * self.per_active

    @property
    def http(self):
        return self.windows == 6

    @property
    def milliseconds(self):
        return 43200 // self.windows

    @property
    def unit(self):
        if self.tls:
            return "pages"
        return "gets" if self.http else "echoes"


INNER = Corpus(START, SPLIT, STOP, 64, 64)
OUTER = Corpus(1010, 1100, 1190, 0, 56)
BUSY = Corpus(2010, 2100, 2190, 0, 56, 66)
IKE = Corpus(3010, 3070, 3130, 0, 64, 66)
HTTP = Corpus(4010, 4055, 4100, 0, 56, 3, 6)
PILOT = Corpus(4140, 4158, 4176, 0, 56, 3, 6)
OUTER_FINAL = Corpus(5010, 5070, 5130, 0, 56)
BUSY_FINAL = Corpus(6010, 6070, 6130, 0, 56, 66)
IKE_FINAL = Corpus(7010, 7070, 7130, 0, 64, 66)
TLS = Corpus(8010, 8070, 8130, 0, 56, 1, 6, True)
VERIFY_ECHO = Corpus(9010, 9055, 9100, 0, 56)
VERIFY_BUSY = Corpus(10010, 10070, 10130, 0, 56, 66)
VERIFY_IKE = Corpus(11010, 11070, 11130, 0, 64, 66)
VERIFY_TLS = Corpus(12010, 12070, 12130, 0, 56, 1, 6, True)
VERIFY_HTTP = Corpus(13010, 13055, 13100, 0, 56, 3, 6)
UTILIZATION = Corpus(14010, 14070, 14130, 0, 56, percent=60)
VERIFICATION = {
    "verify-echo": VERIFY_ECHO, "verify-busy": VERIFY_BUSY, "verify-ike": VERIFY_IKE,
    "verify-tls": VERIFY_TLS, "verify-http": VERIFY_HTTP, "utilization": UTILIZATION,
}
BUDGET = {
    "busy": Corpus(15010, 15040, 15070, 0, 56, 66),
    "tls": Corpus(16010, 16040, 16070, 0, 56, 1, 6, True),
    "http": Corpus(17010, 17040, 17070, 0, 56, 3, 6),
}
DIRECTION = Corpus(18010, 18070, 18130, 0, 56, 1, 6, True)
# Distinct random seeds and equal representation of all three paths on
# either side of the split. No window is shared between train and test.
RELEASE = {
    "release-echo": Corpus(20010, 20070, 20130, 0, 56),
    "release-busy": Corpus(21010, 21100, 21190, 0, 56, 66),
    "release-ike": Corpus(22010, 22100, 22190, 0, 64, 66),
    "release-tls": Corpus(23010, 23100, 23190, 0, 56, 1, 6, True),
    "release-http": Corpus(24010, 24070, 24130, 0, 56, 3, 6),
    "release-load": Corpus(25010, 25100, 25190, 0, 56, percent=60),
}
RELEASE_DIRECTION = Corpus(26010, 26100, 26190, 0, 56, 1, 6, True)
LONG_VIEW = {
    "session-busy": Corpus(27010, 27118, 27226, 0, 56, per_active=66, continuous=True),
    "session-load": Corpus(28010, 28118, 28226, 0, 56, percent=60, continuous=True),
}
TRANSFERS = ("get", "get_split", "get_sequence", "post", "post_split", "post_sequence")
TASKS = ("memo", "feed", "gallery", "bundle", "form", "ticker")
CORPORA = {
    "stock": INNER, "outer": OUTER, "busy": BUSY, "ike": IKE, "http": HTTP,
    "outer-final": OUTER_FINAL, "busy-final": BUSY_FINAL, "ike-final": IKE_FINAL, "tls": TLS,
    "http-first": PILOT, "http-repeat": PILOT, "direction": DIRECTION, **VERIFICATION,
    **RELEASE, "release-direction": RELEASE_DIRECTION,
}
ARMS = {"reference": 912, "responsive": 1152}
LINKS = ((36, 3), (90, 5), (176, 6))


def per_window(corpus, arm, period):
    """Round 60% of the nominal stream capacity to six equal-sized groups."""
    require(corpus.percent and period > 0, "missing admitted clock")
    # 1,024 data + 28 IPv4/ICMP + 26 stream framing. Round to the nearest
    # group of six requests. Both directions carry the same offered volume.
    divisor = 100 * period * (1024 + 28 + 26) * 6
    return 6 * ((corpus.percent * WINDOW_MS * ARMS[arm] + divisor // 2) // divisor)


def session_label(session, corpus):
    """Keep 12 examples per label and path in both halves of a whole-session trial."""
    require(corpus.continuous and corpus.start <= session < corpus.stop, "wrong session")
    group, offset = divmod(session - corpus.start, 9)
    labels = ["idle", "even", "burst"]
    Random(962779 + corpus.start + 9 * group + offset % 3).shuffle(labels)
    return labels[offset // 3]


def plan(session, corpus=INNER, arm=None, period=None):
    """Every active window of a block has the same ordered lengths."""
    rng = Random(6317700 + session)
    if corpus.tls:
        order = list(TRANSFERS if corpus in (DIRECTION, RELEASE_DIRECTION) else TASKS)
        rng.shuffle(order)
        return order, order.copy()
    labels, requests = [], []
    for _ in range(corpus.windows // 6):
        names = ["idle", "even", "burst"] * 2
        rng.shuffle(names)
        if corpus.continuous:
            names = [session_label(session, corpus)] * 6
        if corpus.percent:
            # Keep the label order independent of the number of messages.
            n = per_window(corpus, arm, period) if arm else 0
            for label in names:
                if label != "idle":
                    for m in range(n):
                        group, step = divmod(m, n // 6)
                        t = 50 + (1660 * m // n if label == "even" else 290 * group + 3 * step)
                        requests.append((WINDOW_MS * len(labels) + t, 1052))
                labels.append(label)
            continue
        if corpus.http:
            for label in names:
                # Three persistent connections. Both active windows fetch
                # three 20 KiB bodies. Each connection carries one request.
                if label != "idle":
                    stride = 2100 if label == "even" else 15
                    for lane in range(3):
                        t = len(labels) * corpus.milliseconds + 100 + stride * lane
                        requests.append((t, lane))
                labels.append(label)
            continue
        heavy = corpus.per_active == 66
        sizes = [540] * 66 if heavy else [2 * rng.randint(70, 279) for _ in range(12)]
        for label in names:
            if label != "idle":
                for m, size in enumerate(sizes):
                    if heavy:
                        # 66 echoes per 1.8 s, with 512 data bytes each.
                        # Groups of eleven, or one packet every 27 ms.
                        t = 27 * m if label == "even" else 288 * (m // 11) + 5 * (m % 11)
                    else:
                        t = 96 * m if label == "even" else 385 * (m // 4) + 8 * (m % 4)
                    requests.append((WINDOW_MS * len(labels) + t + rng.randrange(5), size))
            labels.append(label)
    return labels, requests


def decode(row, corpus=INNER):
    """Recover windows from delta microseconds and signed IPv4 sizes."""
    a, key = row["arm"], row["session"]
    require(a in ARMS and key in range(corpus.start, corpus.stop), "unknown arm or session")
    if row["outcome"] != "complete":
        require(row["outcome"] in ("timeout", "channel", "latency", "overload", "other"),
                "unknown outcome")
        fields = {"arm", "session", "outcome"}
        if not corpus.projection:
            fields.add("stage")
            require(row.get("stage") in ("pre_admission", "admitted", "unknown"),
                    "invalid admission marker")
        require(set(row) == fields, "unexpected failure fields")
        return None
    extra = {"late", "spill"} if corpus.http else set()
    fields = {"arm", "session", "outcome", "ms", "period", corpus.unit, "samples"} | extra
    if corpus.tls:
        fields.add("page_ms")
    require(set(row) == fields,
            "unexpected session fields")
    periods = [38] if a == "reference" else [6, 8, 10, 12, 14, 16, 19, 22, 26, 32, 38]
    if corpus in BUDGET.values() and a == "responsive":
        periods.extend((24, 48))
    require(row["period"] in periods, "unexpected clock")
    if corpus.continuous:
        n = per_window(corpus, a, row["period"]) if corpus.percent else corpus.per_active
        expected = 0 if session_label(key, corpus) == "idle" else n * corpus.windows
    else:
        expected = (per_window(corpus, a, row["period"]) * corpus.windows * 2 // 3
                    if corpus.percent else corpus.echoes)
    require(row[corpus.unit] == expected, "missing response")
    for field in extra:
        require(type(row[field]) is int and 0 <= row[field] <= corpus.echoes, "invalid count")
    if expected:
        p50, p95, longest = row["ms"]
        require(0 < p50 <= p95 <= longest <= 151000, "invalid response times")
    else:
        require(corpus.continuous and row["ms"] == [], "idle session has a response time")
    if corpus.tls:
        values = sorted(row["page_ms"])
        require(len(values) == 6 and values[0] > 0 and
                [values[2], values[-1], values[-1]] == row["ms"], "wrong HTTPS task times")
    data = iter(row["samples"])
    elapsed = 0
    windows = [[] for _ in range(corpus.windows)]
    for dt, n in zip(data, data, strict=True):
        require(type(dt) is int and dt >= 0, "time went backwards")
        require(type(n) is int and 40 <= abs(n) <= 1500, "invalid IP size")
        elapsed += dt
        i, us = divmod(elapsed, corpus.milliseconds * 1000)
        require(i < corpus.windows, "outside measurement window")
        # The observers use 1.8 s as their time axis. Rescale all HTTP
        # timestamps uniformly, preserving order and relative spacing.
        t = us / 1000 / (corpus.milliseconds // WINDOW_MS)
        windows[i].append((t, n + (corpus.projection if n > 0 else -corpus.projection)))
    for w in windows:
        require({n > 0 for t, n in w} == {True, False}, "missing direction")
    return windows


def read(path, corpus=INNER):
    data = {a: {} for a in ARMS}
    with gzip.open(path, "rt", encoding="ascii") as f:
        for line in f:
            row = json.loads(line)
            trace = decode(row, corpus)
            dest = data[row["arm"]]
            k = row["session"]
            require(k not in dest, "duplicate session")
            row.pop("samples", None)
            dest[k] = (row, trace)
    for sessions in data.values():
        require(set(sessions) == set(range(corpus.start, corpus.stop)), "missing attempts")
    return data


def summarize(arm, keys, truth, corpus):
    rows = [arm[k][0] for k in keys]
    durations = [row["ms"] for row in rows]
    wire = [abs(n) for k in keys for w in arm[k][1] for t, n in w]
    idle = [
        abs(n) for k in keys
        for label, w in zip(truth[k], arm[k][1], strict=True)
        if label == "idle" for t, n in w
    ]
    duration = len(keys) * corpus.windows * corpus.milliseconds / 1000
    site = "projected" if corpus.projection else "outer_ip"
    return {
        "sessions": len(rows),
        corpus.unit: sum(row[corpus.unit] for row in rows),
        **({f: sum(row[f] for row in rows) for f in ("late", "spill")} if corpus.http else {}),
        "period_counts_ms": dict(sorted(Counter(row["period"] for row in rows).items())),
        "median_session_p50_ms": round(median(x[0] for x in durations), 2),
        "median_session_p95_ms": round(median(x[1] for x in durations), 2),
        "max_ms": max(x[2] for x in durations),
        "packets_per_second": round(len(wire) / duration, 1),
        f"{site}_MB_per_hour": round(sum(wire) * 0.0036 / duration, 2),
        f"idle_{site}_MB_per_hour": round(sum(idle) * 0.0036 / (duration / 3), 2),
    }


def evaluate(path, corpus=INNER):
    data = read(path, corpus)
    truth = {k: plan(k, corpus)[0] for k in range(corpus.start, corpus.stop)}
    links = {k: LINKS[(k - corpus.start) % len(LINKS)][0] for k in truth}
    good = [k for k in truth if all(data[a][k][1] is not None for a in ARMS)]
    train = [k for k in good if k < corpus.split]
    test = [k for k in good if k >= corpus.split]
    require(train and test, "no complete pairs")
    accuracies = {}
    report = {
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "attempts_per_arm": corpus.stop - corpus.start,
        "added_bytes_per_packet": corpus.projection,
        "paired_training": len(train),
        "paired_holdout": len(test),
        "windows_per_session": corpus.windows,
        **({"target_percent": corpus.percent} if corpus.percent else
           {f"{corpus.unit}_per_session": corpus.echoes}),
    }
    for a, q in ARMS.items():
        arm = data[a]
        failures = {k: row["outcome"] for k, (row, trace) in arm.items() if trace is None}
        packets = {k: arm[k][1] for k in good}
        metrics, accuracies[a] = score(truth, predictions(packets, truth, train, test, q, corpus.envelope))
        by_link = {}
        for ms, _ in LINKS:
            keys = [k for k in test if links[k] == ms]
            require(keys, "empty link stratum")
            by_link[ms] = {
                **summarize(arm, keys, truth, corpus),
                "forest_percent": round(mean(accuracies[a]["forest"][k] for k in keys), 2),
            }
        report[a] = {
            "completed": corpus.stop - corpus.start - len(failures),
            "failed_sessions": failures,
            "failure_counts": dict(sorted(Counter(failures.values()).items())),
            "failure_stages": dict(sorted(Counter(
                arm[k][0].get("stage", "unknown") for k in failures
            ).items())),
            "test": summarize(arm, test, truth, corpus),
            "by_base_rtt_ms": by_link,
            "observers": metrics,
        }
        # A session lost in one arm should not silently remove a difficult
        # observation in the other. Refit on every complete session in this
        # arm alone. These two sensitivity analyses are no longer paired.
        eligible = [k for k in truth if arm[k][1] is not None]
        fit = [k for k in eligible if k < corpus.split]
        held = [k for k in eligible if k >= corpus.split]
        supplemental = metrics
        if eligible != good:
            traces = {k: arm[k][1] for k in eligible}
            alternate = predictions(traces, truth, fit, held, q, corpus.envelope)
            supplemental, _ = score(truth, alternate)
        report[a]["all_completed"] = {
            "training": len(fit), "test": summarize(arm, held, truth, corpus),
            "balanced_percent": {
                name: values["balanced_percent"] for name, values in supplemental.items()
            },
        }
    report["paired"] = {
        name: paired(reference, accuracies["responsive"][name], links)
        for name, reference in accuracies["reference"].items()
    }
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--outer", action="store_const", const="outer", dest="name",
                        help="use measured encrypted entry UDP sizes")
    choice.add_argument("--busy", action="store_const", const="busy", dest="name",
                        help="use the higher load with a real entry")
    choice.add_argument("--ike", action="store_const", const="ike", dest="name",
                        help="use a strongSwan entry under the higher load")
    choice.add_argument("--http", action="store_const", const="http", dest="name",
                        help="use persistent HTTP/1.1 connections through both tunnels")
    for arm in ("http-first", "http-repeat"):
        choice.add_argument("--" + arm, action="store_const", const=arm, dest="name",
                            help="replay the HTTP pilot, sharing its reference observations")
    for arm in ("outer", "busy", "ike"):
        choice.add_argument("--" + arm + "-final", action="store_const",
                            const=arm + "-final", dest="name",
                            help=f"score independent release sessions for {arm}")
    for arm, corpus in (VERIFICATION | RELEASE).items():
        if not corpus.tls:
            choice.add_argument("--" + arm, action="store_const", const=arm, dest="name")
    parser.add_argument("--check", action="store_true", help="compare with the released summary")
    args = parser.parse_args()
    name = args.name or "stock"
    corpus = CORPORA[name]
    path = HERE / (name + ".jsonl.gz")
    result = json.loads(json.dumps(evaluate(path, corpus)))
    if args.check:
        require(result == json.loads((HERE / (name + ".json")).read_text()), "stock replay mismatch")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
