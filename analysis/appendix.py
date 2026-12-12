"""Descriptive replay of exploratory runs, including unsuccessful attempts."""

from collections import Counter
from itertools import pairwise
from math import isfinite
from statistics import median

from .history import history, pooled
from .records import read, require, trace_ok


def _attempts(rows):
    failures = []
    completed = []
    seen = set()
    for row in rows:
        digest = row["log_digest"] if "failure" in row else row["source"]
        require(digest not in seen, "duplicate attempt")
        seen.add(digest)
        if "failure" in row:
            require(
                not ({"windows", "latency_ms", "trace"} & row.keys()), "mixed outcome"
            )
            failures.append(
                {k: row[k] for k in ("trial", "block", "failure") if k in row}
            )
        else:
            completed.append(row)
    return completed, {
        "attempted": len(rows),
        "completed": len(completed),
        "failed": len(failures),
        "failure_reasons": dict(Counter(r["failure"] for r in failures)),
        "failures": failures,
    }


def _capture(packets):
    # The full captures can start before the experiment's time origin.
    require(
        packets
        and all(
            isfinite(t) and type(n) is int and 28 <= abs(n) <= 65535 for t, n in packets
        )
        and all(a[0] <= b[0] for a, b in pairwise(packets)),
        "invalid full capture",
    )


def _integration(rows):
    require(len({r["trial"] for r in rows}) == len(rows), "duplicate integration trial")
    completed, result = _attempts(rows)
    outcomes = {}
    delivered = Counter()
    tcp_trials = 0
    for row in completed:
        _capture(row["trace"])
        metrics = row["metrics"]
        trial = {
            "padded_entry": row["padded_entry"],
            "entry_loss_ms": metrics["entry_loss_ms"],
        }
        for direction, expected in (("download", 29), ("upload", 26)):
            delays = row["latency_ms"][direction]
            logged = metrics[direction]
            require(
                len(delays) == logged["delivered"] == expected
                and all(0 < ms < float("inf") for ms in delays)
                and max(delays) == logged["max_ms"]
                # Logged medians have two decimal places. Samples have three.
                and abs(median(delays) - logged["median_ms"]) <= 0.0055,
                "inconsistent integration latencies",
            )
            delivered[direction] += len(delays)
            trial[direction + "_median_ms"] = median(delays)
        if "entry_uploads" in metrics:
            counts = metrics["entry_uploads"]
            require(
                counts["outer"] - counts["tunnel"] == counts["excess"],
                "wrong upload excess",
            )
            trial["entry_upload_excess"] = counts["excess"]
        if "tcp_bytes" in metrics:
            require(
                metrics["tcp_bytes"] == {"download": 8192, "upload": 2048},
                "short TCP transfer",
            )
            tcp_trials += 1
        outcomes[row["trial"]] = trial
    return dict(
        result, delivered=dict(delivered), tcp_trials=tcp_trials, outcomes=outcomes
    )


def _windows(session, counts, repetitions, duration):
    labels = Counter(w["label"] for w in session["windows"])
    require(labels == {k: repetitions for k in counts}, "unbalanced windows")
    for w in session["windows"]:
        require(
            len(w["clear"]) == len(w["delay_ms"]) == counts[w["label"]]
            and all(0 < ms and isfinite(ms) for ms in w["delay_ms"]),
            "incomplete window delivery",
        )
        trace_ok(w["outer"], duration)


def _pilots(rows):
    completed, result = _attempts(rows)
    for row in completed:
        _windows(row, {"idle": 0, "even": 24, "burst": 24}, 2, 1800)
    return dict(
        result,
        completed_by_arm=dict(Counter(r["arm"] for r in completed)),
        delivered=sum(len(w["delay_ms"]) for r in completed for w in r["windows"]),
    )


def _diagnostics(rows):
    by_name = {r["name"]: r for r in rows}
    require(len(by_name) == len(rows), "duplicate diagnostic name")
    for row in rows:
        require(
            row["window_ms"] == 1200
            and row["guard_ms"] == 600
            and len(row["sessions"]) == len({s["seed"] for s in row["sessions"]}) == 3,
            "wrong diagnostic design",
        )
        for session in row["sessions"]:
            _windows(
                session, {"idle": 0, "steady": 40, "burst": 15}, 3, row["window_ms"]
            )
    matching = {}
    for entry in ("plain", "padded"):
        for build in ("base", "current"):
            key = f"{entry}-{build}"
            matching[key] = pooled([by_name[f"match{i}-{key}"] for i in (1, 2)])
    return {"history": history(rows), "all": pooled(rows), "matching": matching}


def _prototype(rows):
    require(
        len({(r["campaign"], r["index"]) for r in rows}) == len(rows),
        "duplicate prototype",
    )
    overload = {}
    estimates = Counter()
    totals = Counter()
    bins = Counter()
    for r in rows:
        _capture(r["full_trace"])
        require(
            r["trace"] == [p for p in r["full_trace"] if 0 <= p[0] < 96 * 30],
            "incorrect prototype interval",
        )
        require(r["delivered"] == r["app"], "incomplete prototype delivery")
        record_bytes = sum(int(size) * n for size, n in r["record_sizes"].items())
        if r["mode"] == "settled":
            require(record_bytes == r["total_b_bytes"], "record histogram mismatch")
        if r["name"] == "overload":
            require(r["campaign"] not in overload, "duplicate overload")
            overload[r["campaign"]] = {
                "mode": r["mode"],
                "median_delay_ms": r["median_delay_ms"],
                "max_delay_ms": r["max_delay_ms"],
                "record_bytes": record_bytes,
            }
        elif r["mode"] == "settled":
            # The estimator uses the whole capture, including pre-roll and tail.
            estimate = sum(n - 104 for _, n in r["full_trace"] if n > 128)
            estimates[str(estimate)] += 1
            totals[str(record_bytes)] += 1
            # Count empty bins too, using only the 2.88 s observation interval.
            hits = Counter(int(t // 30) for t, n in r["trace"] if n == 1128)
            bins.update(str(hits[i]) for i in range(96))
    return {
        "trials": len(rows),
        "delivered": sum(r["delivered"] for r in rows),
        "overload": overload,
        "settled_light": {
            "trials": estimates.total(),
            "estimate_bytes_histogram": dict(estimates),
            "record_bytes_histogram": dict(totals),
            "bins": bins.total(),
            "packets_per_bin_histogram": dict(bins),
        },
    }


def _policy_index(rows):
    require(
        sorted(r["block"] for r in rows) == list(range(24)),
        "wrong paired policy blocks",
    )
    for field in ("id", "source_id"):
        require(
            len({r[field] for r in rows}) == len(rows), "duplicate policy identifier"
        )
    result = {"count": len(rows)}
    for side in ("client", "server"):
        budgets = [r[side + "_budget"] for r in rows]
        limits = {r[side + "_limit"] for r in rows}
        require(
            all(type(n) is int and n >= 0 for n in budgets)
            and len(limits) == 1
            and 0 < min(limits) <= 1,
            "invalid policy budget or limit",
        )
        result[side] = {
            "min_budget": min(budgets),
            "median_budget": median(budgets),
            "max_budget": max(budgets),
            "zero_budgets": budgets.count(0),
            "limit": min(limits),
        }
    return result


def appendix() -> dict:
    """Summarize each exploratory dataset on its own measurement scale."""
    return {
        "integration": _integration(read("integration")),
        "prototype": _prototype(read("prototype")),
        "pilots": _pilots(read("pilots")),
        "policy_index": _policy_index(read("policy-index")),
        "diagnostics": _diagnostics(read("diagnostics")),
    }
