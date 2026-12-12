"""Minimum common service for fixed, equal-volume, time-shifted workloads.

The observer sees signed byte counts and times. The server model here is a
mathematical queue with no rate or packet boundaries. Times are integer ms.
"""

from bisect import bisect_left
from collections import defaultdict, deque
from statistics import mean

from .records import OFFSETS, require, schedule


def _demands(streams, deadline_ms):
    """Emit every contiguous release/deadline interval within each stream."""
    for stream in streams:
        for i, (start, _) in enumerate(stream):
            amount = 0
            for t, n in stream[i:]:
                amount += n
                yield start, t + deadline_ms, amount


def _service(streams, deadline_ms):
    by_end = defaultdict(list)
    for start, end, amount in _demands(streams, deadline_ms):
        by_end[end].append((start, amount))
    times = sorted(by_end)
    # prefix[k] is the minimum total through the first k possible endpoints.
    # bisect_left means a tick exactly at release is eligible for service.
    prefix = [0]
    for end in times:
        needed = max(prefix[bisect_left(times, start)] + n for start, n in by_end[end])
        total = max(prefix[-1], needed)
        if total > prefix[-1]:
            yield end, total - prefix[-1]
        prefix.append(total)


def _feasible(stream, service, deadline_ms):
    """Independent earliest-deadline check, discarding unused capacity."""
    queue = deque(stream)
    for end, grant in service:
        while grant and queue and queue[0][0] <= end:
            t, n = queue.popleft()
            if end > t + deadline_ms:
                return False
            if n > grant:
                queue.appendleft((t, n - grant))
            grant = max(0, grant - n)
    return not queue


def common_trace(plans, deadline_ms):
    """Return one signed trace serving every alternative plan separately."""
    require(
        type(deadline_ms) is int and deadline_ms >= 0, "negative or noninteger deadline"
    )
    trace = []
    for plan in plans:
        last = 0
        for t, n in plan:
            require(
                type(t) is int and t >= last and type(n) is int and n != 0,
                "bad release",
            )
            last = t
    for direction in (-1, 1):
        streams = [
            [(t, abs(n)) for t, n in plan if n * direction > 0] for plan in plans
        ]
        service = list(_service(streams, deadline_ms))
        for stream in streams:
            require(
                _feasible(stream, service, deadline_ms), "common trace misses deadline"
            )
        trace.extend((t, direction * n) for t, n in service)
    return sorted(trace)


def accuracy_floor(payload, shared, budget):
    """Equal-prior optimal binary accuracy with a hard, per-byte deadline."""
    require(0 <= payload <= shared and budget >= payload, "infeasible cost")
    if shared == payload:
        return 0.5
    return max(0.5, 1 - (budget - payload) / (2 * (shared - payload)))


def run():
    # Nominal plans for all held-out reference blocks, before scheduler slip.
    pairs = []
    for i in range(8, 24):
        by_label = defaultdict(list)
        for label, plan in schedule(i, OFFSETS["reference"]):
            by_label[label].append(plan)
        for a, b in zip(by_label["even"], by_label["burst"], strict=True):
            require([n for _, n in a] == [n for _, n in b], "different messages")
            pairs.append((a, b))

    cost = {}
    for d in (0, 38, 76, 100, 150, 200, 300, 500):
        rows = []
        for a, b in pairs:
            q = sum(abs(n) for _, n in a)
            shared = sum(abs(n) for _, n in common_trace([a, b], d))
            require(q <= shared <= 2 * q, "cost outside trivial bounds")
            rows.append(
                {
                    "payload": q,
                    "common": shared,
                    "factor": shared / q,
                    "accuracy_at_1.2x": accuracy_floor(q, shared, q * 1.2),
                }
            )
        cost[str(d)] = {
            "mean_factor": mean(r["factor"] for r in rows),
            "min_factor": min(r["factor"] for r in rows),
            "max_factor": max(r["factor"] for r in rows),
            "mean_accuracy_floor_at_1.2x_each": mean(
                r["accuracy_at_1.2x"] for r in rows
            ),
            "pairs": rows,
        }
    return {"pairs": len(pairs), "deadline_ms": cost}
