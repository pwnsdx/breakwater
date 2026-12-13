#!/usr/bin/env python3
"""Check all minute markers and replay the headline continuity results."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from observe import require

HERE = Path(__file__).resolve().parent
EXPECTED = {
    "standard": (4200, 0, 36, 3),
    "premature": (180, 45, 90, 5),
    "varying": (900, 0, 90, 5),
    "renewal": (360, 90, 90, 5),
    "frequent": (1800, 90, 36, 3),
}
SERIES = {
    "first": {11: "standard", 12: "premature", 13: "varying", 14: "renewal"},
    **{arm: {k + 1: "standard", k + 2: "renewal", k + 3: "varying"}
       for k, arm in [(20, "ledger"), (30, "train"), (40, "verified")]},
    **{arm: {k + 1: "standard", k + 2: "renewal", k + 3: "varying", k + 4: "frequent"}
       for k, arm in [(60, "threshold"), (70, "margin"), (80, "release")]},
}
REQUESTS_PER_MINUTE = 20 * 2 + 10 * 24 + 10 * 36 + 10 * 4
FIELDS = {"arm", "trial", "path", "rtt_ms", "jitter_ms", "requested_rekey_s", "planned_s",
          "planned_requests", "interval_ms", "markers", "outcome"}


def summary(row):
    complete = row["outcome"] == "complete"
    require(row["outcome"] in ("complete", "channel", "timeout"), "invalid result")
    extra = {"verified", "ms", "control_handshakes", "restarts"} if complete else {"relay_stopped_ms"}
    require(set(row) == FIELDS | extra, "unexpected duration fields")
    profile = (row["planned_s"], row["requested_rekey_s"], row["rtt_ms"], row["jitter_ms"])
    require(EXPECTED[row["path"]] == profile, "unexpected test conditions")
    request_count = profile[0] // 60 * REQUESTS_PER_MINUTE
    require(row["planned_requests"] == request_count, "wrong planned volume")
    require(row["interval_ms"] in (6, 8, 10, 12, 14, 16, 19, 22, 26, 32, 38), "invalid clock")
    points = row["markers"]
    require(1 <= len(points) <= profile[0] // 60 + 1, "invalid markers")
    last = [0] * 5
    for i, marker in enumerate(points):
        sec, verified, wait, mid, tail, up, down, lost_up, lost_down = marker
        require(sec == i * 60 and 0 <= verified + wait <= i * REQUESTS_PER_MINUTE,
                "time or workload mismatch")
        require(0 <= wait and 0 <= mid <= tail, "invalid response measurement")
        current = [verified, up, down, lost_up, lost_down]
        require(all(a <= b for a, b in zip(last, current, strict=True)), "counter regression")
        require(all(isinstance(n, int) for n in current), "non-integer counter")
        last = current
    require((last[3] + last[4] > 0) == (row["path"] == "varying"), "unexpected injected loss")
    report = {
        "outcome": row["outcome"],
        "clock_ms": row["interval_ms"],
        "complete_minutes": points[-1][0] // 60,
        "verified_through_marker": last[0],
        "injected_drops": sum(last[3:]),
    }
    if complete:
        require(points[-1][0] == profile[0] and row["verified"] == request_count,
                "incomplete session")
        require(0 < row["ms"][0] <= row["ms"][1] <= row["ms"][2], "invalid latency")
        require(len(row["control_handshakes"]) == len(row["restarts"]) == 4, "missing endpoints")
        require(all(n >= 1 for n in row["control_handshakes"]), "missing handshake")
        require(all(n >= 0 for n in row["restarts"]), "negative restart count")
        byte_count = sum(last[1:3]) - sum(points[0][5:7])
        report.update(
            verified=request_count, latency_ms=row["ms"],
            max_minute_p95_ms=max(p[4] for p in points),
            outer_MB_per_hour=round(byte_count * 0.0036 / profile[0], 2),
            exit_client_handshakes=row["control_handshakes"][0],
            entry_client_handshakes=row["control_handshakes"][2],
            restarts=sum(row["restarts"]),
        )
    else:
        require(row["relay_stopped_ms"] >= points[-1][0] * 1000, "impossible stop time")
        report["relay_stopped_ms"] = row["relay_stopped_ms"]
    return report


def evaluate(path):
    trials = json.loads(path.read_text())
    require(len({r["trial"] for r in trials}) == len(trials), "duplicate trial")
    result = {"sha256": sha256(path.read_bytes()).hexdigest()}
    for row in trials:
        require(row["arm"] in SERIES, "unknown arm")
        require(SERIES[row["arm"]].get(row["trial"]) == row["path"], "wrong trial")
        group = result.setdefault(row["arm"], {})
        require(row["path"] not in group, "duplicate condition")
        group[row["path"]] = summary(row)
    for arm, expected in SERIES.items():
        require(set(result.get(arm, {})) == set(expected.values()), f"missing run for {arm}")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    output = evaluate(HERE / "soak.json")
    if args.check:
        require(output == json.loads((HERE / "durability.json").read_text()), "continuity drift")
    print(json.dumps(output, indent=2))
