"""Offline byte-service model for schedules chosen before a synthetic session.

The model assumes paired padded packets, instantaneous FIFO service and no
feedback from the TCP receiver. The only times simulated are queueing times.
"""

from collections import deque
from math import isfinite
from random import Random

from .metrics import p95
from .records import read, require

# Time step in ms, byte budget for one direction. Each pair of the shuffled
# schedule is a permutation of two slots and shares a boundary with lean.
PROFILES = ("baseline", "lean", "shuffled")
_FIXED = {"baseline": (38, 912), "lean": (60, 712)}
_PAIR = ((52, 616), (68, 808))
RESERVED = (45, 128)
FRAMING = 28 + 26
OUTER = 104
QUEUE_LIMIT = 3 * 912


def slots(duration_ms, profile="baseline", seed=0):
    """Yield (tick in ms, budget in bytes) in (0, duration_ms]."""
    require(profile in PROFILES, "unknown schedule")
    require(isfinite(duration_ms) and duration_ms >= 0, "invalid duration")
    if profile in _FIXED:
        period, quantum = _FIXED[profile]
        for tick in range(period, int(duration_ms) + 1, period):
            yield tick, quantum
        return

    rng = Random(seed)
    tick = 0
    while tick < duration_ms:
        pair = _PAIR if rng.getrandbits(1) else _PAIR[::-1]
        for gap, quantum in pair:
            tick += gap
            if tick > duration_ms:
                return
            yield tick, quantum


def simulate(events, duration_ms, profile="baseline", seed=0, queue_limit=None):
    """Stream signed UDP payloads into independent per-direction byte queues.

    Events must be ordered (ms, signed length). Negative means upstream.
    Arrivals win ties. Drain a partial record before moving to the next.
    Drop an entire new record if the per-direction byte limit would be
    exceeded. Both these drops and records still queued at the end have
    delay None. No extra service is granted after the specified interval.
    """
    require(
        queue_limit is None or (type(queue_limit) is int and queue_limit >= 0),
        "invalid queue limit",
    )
    offered = list(events)
    previous = 0
    for time, size in offered:
        require(
            previous <= time <= duration_ms and type(size) is int and size != 0,
            "invalid event",
        )
        previous = time

    queued = [0, 0]
    peak = [0, 0]
    queues = (deque(), deque())
    delays = [None] * len(offered)
    dropped = cursor = outer = 0

    def enqueue(tick):
        nonlocal cursor, dropped
        while cursor < len(offered) and offered[cursor][0] <= tick:
            _, size = offered[cursor]
            d = int(size > 0)
            amount = abs(size) + FRAMING
            if queue_limit is not None and queued[d] + amount > queue_limit:
                dropped += 1
            else:
                queues[d].append((cursor, amount))
                queued[d] += amount
                peak[d] = max(peak[d], queued[d])
            cursor += 1

    for tick, quantum in slots(duration_ms, profile, seed):
        enqueue(tick)
        outer += 2 * (quantum + OUTER)
        for d, queue in enumerate(queues):
            budget = quantum - RESERVED[d]
            while budget and queue:
                idx, n = queue.popleft()
                used = min(n, budget)
                budget -= used
                queued[d] -= used
                if used == n:
                    delays[idx] = round(tick - offered[idx][0], 6)
                else:
                    queue.appendleft((idx, n - used))
    enqueue(duration_ms)
    return dict(
        delays_ms=delays,
        outer_bytes=outer,
        up_peak_bytes=peak[0],
        down_peak_bytes=peak[1],
        dropped=dropped,
        pending=sum(map(len, queues)),
    )


def _windows(sessions):
    """Group contiguous demand by integer duration, keeping its largest size.

    Input times are recorded to microseconds. For integer periods and deadlines,
    flooring the interval length to whole ms leaves the worst-phase count intact.
    """
    demand = ({}, {})
    for events in sessions:
        for d, by_span in enumerate(demand):
            arrivals = [
                (round(t * 1000), abs(n) + FRAMING)
                for t, n in events
                if int(n > 0) == d
            ]
            for i, (start, _) in enumerate(arrivals):
                amount = 0
                for end, size in arrivals[i:]:
                    amount += size
                    span = (end - start) // 1000
                    by_span[span] = max(amount, by_span.get(span, 0))
    return demand


def _min_quantum(demand, period, deadline):
    """Necessary fixed slot size for every phase and every relative deadline."""
    if period > deadline:
        return None
    required = 0
    for minimum, by_span in zip(RESERVED, demand, strict=True):
        for span, total in by_span.items():
            ticks = (span + deadline) // period
            required = max(required, minimum + (total + ticks - 1) // ticks)
    return required


def _frontier(sessions):
    demand = _windows(sessions)
    bounds = {}
    for deadline in (100, 150, 200, 250, 300):
        feasible = []
        for period in range(20, 81):
            quantum = _min_quantum(demand, period, deadline)
            if quantum is not None and quantum <= 912:
                feasible.append((7.2 * (quantum + OUTER) / period, period, quantum))
        if feasible:
            rate, period, quantum = min(feasible)
            bounds[str(deadline)] = dict(
                minimum_mb_hour=round(rate, 3), period_ms=period, quantum_bytes=quantum
            )
        else:
            bounds[str(deadline)] = None
    return bounds


def _finish_delays(sessions, period, quantum):
    """Fixed-clock FIFO in service-byte coordinates, with zero-load gaps."""
    for events in sessions:
        assigned = [0, 0]
        for time, size in events:
            d = int(size > 0)
            capacity = quantum - RESERVED[d]
            # Each past tick has exhausted or expired all its service.
            past = max(0, (round(time * 1000) - 1) // (period * 1000))
            assigned[d] = max(assigned[d], past * capacity) + abs(size) + FRAMING
            end = period * ((assigned[d] + capacity - 1) // capacity)
            yield round(end - time, 6)


def _cost_capped(sessions):
    """Best pooled queue p95 in our fixed-clock grid for a 100 MB/h ceiling."""
    candidates = []
    for period in range(20, 81):
        # 7.2 * (Q + OUTER) / period <= 100, with exact integer rounding.
        quantum = min(912, 1000 * period // 72 - OUTER)
        delays = list(_finish_delays(sessions, period, quantum))
        if all(
            round((t + delay) * 1000) <= 10800000
            for (t, _), delay in zip(
                (event for session in sessions for event in session),
                delays,
                strict=True,
            )
        ):
            candidates.append((p95(delays), period, quantum))
    if not candidates:
        return None
    delay, period, quantum = min(candidates)
    return dict(
        p95_ms=delay,
        period_ms=period,
        quantum_bytes=quantum,
        nominal_mb_hour=round(7.2 * (quantum + OUTER) / period, 3),
    )


def _summarize(sessions, duration_ms, profile, queue_limit):
    # These PRNG draws are independent of all workload generator state.
    keys = Random(469684)
    trials = [
        simulate(events, duration_ms, profile, keys.getrandbits(128), queue_limit)
        for events in sessions
    ]
    delays = [t for trial in trials for t in trial["delays_ms"]]
    pending = sum(t["pending"] for t in trials)
    dropped = sum(t["dropped"] for t in trials)
    complete = not (pending or dropped)
    cost = sum(t["outer_bytes"] for t in trials)
    return dict(
        sessions=len(trials),
        offered=len(delays),
        pending=pending,
        dropped=dropped,
        late_or_missing_100ms=sum(t is None or t > 100 for t in delays),
        max_ms=max(delays) if complete else None,
        p95_ms=p95(delays) if complete else None,
        up_peak_bytes=max(t["up_peak_bytes"] for t in trials),
        down_peak_bytes=max(t["down_peak_bytes"] for t in trials),
        outer_bytes=cost,
        mb_hour=round(cost * 3.6 / (duration_ms * len(trials)), 3),
    )


def run():
    short = sorted(
        (
            r
            for r in read("short")
            if r["build"] == "after" and r["block"] >= 12 and "windows" in r
        ),
        key=lambda r: r["block"],
    )
    require(
        [r["block"] for r in short] == [i for i in range(12, 48) if i != 37],
        "unexpected follow-up sample",
    )
    sessions = [
        [(1800 * i + t, n) for i, w in enumerate(r["windows"]) for t, n in w["clear"]]
        for r in short
    ]
    messages = sorted(
        (r for r in read("messages") if r["arm"] == "economy"), key=lambda r: r["block"]
    )
    require(
        [r["block"] for r in messages] == list(range(8)), "unexpected message sample"
    )
    active = [
        [(t, 64 if i % 2 else -64) for i, t in enumerate(r["sent_ms"])]
        for r in messages
    ]
    return dict(
        nominal_mb_hour={
            key: round(7.2 * (q + OUTER) / t, 3)
            for key, (t, q) in {**_FIXED, "shuffled": _FIXED["lean"]}.items()
        },
        short={key: _summarize(sessions, 10800, key, None) for key in PROFILES},
        messages={key: _summarize(active, 4000, key, None) for key in PROFILES},
        messages_limited={
            key: _summarize(active, 4000, key, QUEUE_LIMIT) for key in PROFILES
        },
        queue_limit_bytes=QUEUE_LIMIT,
        strict_deadline_grid=_frontier(sessions),
        best_under_100_mb_hour=_cost_capped(sessions),
    )
