"""Offline receiver experiment with fixed arrivals and zero-cost decoding.

An optional extra peek can advance decoding between grants. A second cursor
keeps feedback on the scheduled decoder's original byte boundaries.
"""

from bisect import bisect_right
from dataclasses import dataclass, field
from itertools import accumulate
from random import Random
from statistics import median

from .metrics import p95
from .read_ahead import (
    GRANT,
    LOOK_AHEAD,
    SLOT_MS,
    Observation,
    Record,
    Trace,
    calibration_ms,
    simulate,
)
from .records import require


@dataclass
class Trial:
    trace: Trace = field(default_factory=Trace)
    # (time, number of bytes inspected) for additional peeks only
    extra: list[tuple[int, int]] = field(default_factory=list)
    peak_queue: int = 0


def compare(records, arrivals, samples, *, wait_ms=0):
    """Run the original receiver and a separate event loop on the same input.

    The original model validates the inputs. The candidate receives no timing,
    grant or feedback information from that run.
    """
    require(type(wait_ms) is int and 0 <= wait_ms < SLOT_MS, "invalid preview wait")
    usual = simulate(records, arrivals, samples)
    trial = Trial()
    if calibration_ms(samples) > 2 * SLOT_MS:
        trial.trace = usual  # Outside the five-slot gate both use normal reads.
        return usual, trial

    ends = list(accumulate(r.size for r in records))
    trace = trial.trace
    events = trace.observations
    arrived = head = sent = decoded = eligible = credited = 0
    batch = next_tick = scheduled = 0
    last_extra = -1

    def decode(time, stop):
        nonlocal sent, decoded
        if stop <= sent:
            return
        trace.forwarded.append((time, sent, stop))
        sent = stop
        while decoded < len(ends) and ends[decoded] <= sent:
            if records[decoded].kind != "internal":
                # Zero is a placeholder for observations the scheduled
                # cursor has yet to admit to the feedback queue.
                events.append(Observation(decoded, time, 0))
            decoded += 1

    def scheduled_boundary(time, stop):
        nonlocal eligible, scheduled
        if stop <= scheduled:
            return
        scheduled = stop
        decode(time, stop)
        # Match the grouping of a decoder fed only on scheduled boundaries.
        # This model can associate an observation with its encrypted frame.
        while eligible < len(events) and ends[events[eligible].index] <= stop:
            events[eligible].end_bound = stop
            eligible += 1
        limit = stop
        for i in range(eligible - 1, credited - 1, -1):
            event = events[i]
            event.end_bound = min(event.end_bound, limit)
            limit = event.end_bound - records[event.index].size

    def peek_stop():
        window = min(arrived, head + LOOK_AHEAD)
        count = bisect_right(ends, window)
        return ends[count - 1] if count else 0

    while head < (ends[-1] if ends else 0):
        time = next_tick
        if batch < len(arrivals):
            first = arrivals[batch][0]
            if arrived == head and first > next_tick:
                # Skip expired grants. An arrival can still trigger a peek.
                next_tick = ((first + SLOT_MS - 1) // SLOT_MS) * SLOT_MS
            time = min(first, next_tick)
        extra = (
            time < next_tick
            and time // SLOT_MS != last_extra
            and sent < head + LOOK_AHEAD
        )
        if extra:
            # One optional coalescing timer. The scheduled read wins ties.
            time = min(time + wait_ms, next_tick)
        while batch < len(arrivals) and arrivals[batch][0] <= time:
            arrived += arrivals[batch][1]
            batch += 1
        trial.peak_queue = max(trial.peak_queue, arrived - head)
        if time == next_tick:
            count = min(GRANT, arrived - head)
            if count:
                trace.reads.append((time, count))
                head += count
                scheduled_boundary(time, head)
                stop = peek_stop()
                if stop > head:
                    scheduled_boundary(time, stop)
                while eligible > credited and events[credited].end_bound <= head:
                    events[credited].feedback_ms = time
                    credited += 1
            next_tick += SLOT_MS
        elif extra:
            last_extra = time // SLOT_MS
            trial.extra.append((time, min(LOOK_AHEAD, arrived - head)))
            decode(time, peek_stop())

    require(usual.reads == trace.reads, "the candidate changed socket consumption")
    for old, new in zip(usual.observations, events, strict=True):
        require(
            old.index == new.index
            and old.feedback_ms == new.feedback_ms
            and old.end_bound == new.end_bound
            and old.decoded_ms >= new.decoded_ms,
            "delivery or feedback invariant failed",
        )
    return usual, trial


def _stream(seed, *, interval=38, batch=1, split=False, stall=0):
    """A fixed-size stream to isolate arrival phase and queue pressure."""
    rng = Random(seed)
    records, arrivals, offered, ready = [], [], [], []
    for i in range(96):
        t = i * interval
        app = rng.randint(144, 620) + 54
        control = 96 if i % 7 == 0 else 0
        records.extend(
            [Record("application", app), Record("cover", GRANT - app - control)]
        )
        if control:
            records.append(Record("internal", control))
        offered.append(t)
        if (i + 1) % batch == 0:
            arrival = t + 16 + rng.randint(-2, 2)
            if i >= 24 and stall:
                arrival = max(arrival, 24 * interval + 16 + stall)
            if split:
                arrivals.append((arrival, 64))
                arrival += 3
            arrivals.append((arrival, batch * GRANT - (64 if split else 0)))
            ready.extend([arrival] * batch)
    return records, arrivals, offered, ready


def _scenario(**settings):
    waits = [[], []]
    delays = [[], []]
    feedback = []
    extra = inspected = peak = 0
    for seed in range(32):
        records, arrivals, offered, ready = _stream(7840 + seed, **settings)
        usual, trial = compare(records, arrivals, [31, 33, 34, 32])
        for index, trace in enumerate((usual, trial.trace)):
            app = [
                o.decoded_ms
                for o in trace.observations
                if records[o.index].kind == "application"
            ]
            waits[index].extend(a - t for a, t in zip(app, ready, strict=True))
            delays[index].extend(a - t for a, t in zip(app, offered, strict=True))
        cover = [
            o.feedback_ms
            for o in usual.observations
            if records[o.index].kind == "cover"
        ]
        feedback.extend(a - t for a, t in zip(cover, offered, strict=True))
        extra += len(trial.extra)
        inspected += sum(n for _, n in trial.extra)
        peak = max(peak, trial.peak_queue)

    def latency(i):
        return dict(
            ready_wait_p95_ms=p95(waits[i]),
            delivery_median_ms=median(delays[i]),
            delivery_p95_ms=p95(delays[i]),
        )

    savings = [a - b for a, b in zip(*delays, strict=True)]
    return dict(
        records_per_kind=len(savings),
        scheduled=latency(0),
        candidate=latency(1),
        earlier=sum(x > 0 for x in savings),
        median_saved_ms=median(savings),
        peak_unread_bytes=peak,
        feedback_p95_ms=p95(feedback),
        feedback_over_900ms=sum(t > 900 for t in feedback),
        extra_peeks=extra,
        extra_inspected_bytes=inspected,
    )


def _phase_sweep():
    """One cell. Sweep the first arrival across every millisecond of a slot."""
    records = [Record("application", 400), Record("cover", GRANT - 400)]
    result = {}
    for gap in (0, 3, 7):
        output = {}
        for wait in (0, 4):
            savings = []
            for t in range(SLOT_MS):
                arrivals = [(t, 64), (t + gap, GRANT - 64)]
                old, new = compare(records, arrivals, [32] * 4, wait_ms=wait)
                savings.append(
                    old.observations[0].decoded_ms
                    - new.trace.observations[0].decoded_ms
                )
            output[str(wait)] = dict(
                phases=len(savings),
                earlier=sum(d > 0 for d in savings),
                median_saved_ms=median(savings),
                max_saved_ms=max(savings),
            )
        result[str(gap)] = output
    return result


def run():
    """Summarize paired receiver runs. All times are synthetic, in ms."""
    return {
        "phase_sweep": _phase_sweep(),
        "steady": _scenario(),
        "fragmented": _scenario(split=True),
        "batched_four": _scenario(batch=4),
        "stall_at_capacity": _scenario(stall=1140),
        "stall_with_slack": _scenario(stall=1140, interval=57),
        "overload": _scenario(interval=28),
    }
