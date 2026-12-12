"""Discrete-event model of receiver read-ahead on a synthetic ordered stream.

All lengths include framing. A perfect decoder authenticates complete records
instantly and emits application and cover events in order. Internal records
consume bytes silently. Record indices are for evaluation only. The feedback
rule sees only visible lengths and the cumulative number of forwarded bytes.

The arrival schedule is fixed across runs. There is no network, cryptography,
processing cost, backpressure, loss, or feedback into the sender. Equal reads
in this model do not establish equal observable traffic on a real connection.
"""

from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass, field
from itertools import accumulate
from typing import Literal, NamedTuple

SLOT_MS = 38
GRANT = 912
LOOK_AHEAD = 2 * GRANT


class Record(NamedTuple):
    kind: Literal["application", "cover", "internal"]
    size: int


@dataclass
class Observation:
    index: int
    decoded_ms: int
    end_bound: int
    feedback_ms: int | None = None


@dataclass
class Trace:
    reads: list[tuple[int, int]] = field(default_factory=list)  # time, count
    forwarded: list[tuple[int, int, int]] = field(
        default_factory=list
    )  # time, start, stop
    observations: list[Observation] = field(default_factory=list)


def calibration_ms(samples: Sequence[int]) -> int:
    """Return the delay estimate used once to select the frozen reserve."""
    window = samples[-4:]
    if len(window) != 4 or any(type(t) is not int or t < 0 for t in window):
        raise ValueError("need four nonnegative integer round trips in ms")
    spread = max(window) - min(window)
    lead = 8 + min((spread + 7) // 8, 6)
    return max(window) + spread + lead


def simulate(
    records: Sequence[Record],
    arrivals: Sequence[tuple[int, int]],
    round_trips_ms: Sequence[int],
    *,
    read_ahead: bool = True,
) -> Trace:
    """Run until drained, starting at t=0. Arrivals win ties with ticks.

    Each (time_ms, byte_count) supplies the next bytes, independently of
    record boundaries. Supply the entire stream. Only positive reads are logged.
    """
    five_slots = calibration_ms(round_trips_ms) <= 2 * SLOT_MS
    for kind, size in records:
        if (
            kind not in ("application", "cover", "internal")
            or type(size) is not int
            or size <= 0
        ):
            raise ValueError("expected a known record type and a positive byte length")
    ends = list(accumulate(r.size for r in records))
    total = ends[-1] if ends else 0
    last_time = supplied = 0
    for time, count in arrivals:
        if (
            type(time) is not int
            or time < last_time
            or type(count) is not int
            or count <= 0
        ):
            raise ValueError(
                "expected ordered nonnegative times and positive byte counts"
            )
        last_time = time
        supplied += count
    if supplied != total:
        raise ValueError("arrival counts must sum to the stream length")

    trace = Trace()
    visible = trace.observations
    tick = available = consumed = sent = 0
    arrival = decoded = committed = 0

    def forward(stop: int) -> None:
        nonlocal sent, decoded
        if stop <= sent:
            return  # Already sent by a previous peek.
        trace.forwarded.append((tick, sent, stop))
        sent = stop
        while decoded < len(ends) and ends[decoded] <= sent:
            if records[decoded].kind != "internal":
                visible.append(Observation(decoded, tick, sent))
            decoded += 1

        # A visible record must fit before its own bound. Earlier records
        # end before it begins. Invisible bytes can only make this conservative.
        for i in range(len(visible) - 1, committed, -1):
            current, earlier = visible[i], visible[i - 1]
            earlier.end_bound = min(
                earlier.end_bound, current.end_bound - records[current.index].size
            )

    while consumed < total:
        if consumed == available:  # Skip empty ticks. No credit carries over.
            next_ms = arrivals[arrival][0]
            tick = max(tick, (next_ms + SLOT_MS - 1) // SLOT_MS * SLOT_MS)
        while arrival < len(arrivals) and arrivals[arrival][0] <= tick:
            available += arrivals[arrival][1]
            arrival += 1

        count = min(GRANT, available - consumed)
        trace.reads.append((tick, count))
        consumed += count
        forward(consumed)
        if read_ahead and five_slots:
            # One non-consuming window based on the real head, even when
            # earlier peeks have already forwarded part of this window.
            limit = min(available, consumed + LOOK_AHEAD)
            complete = bisect_right(ends, limit)
            if complete > decoded:
                forward(ends[complete - 1])

        while committed < len(visible) and visible[committed].end_bound <= consumed:
            visible[committed].feedback_ms = tick
            committed += 1
        tick += SLOT_MS
    return trace


def main() -> None:
    """All bytes arrive at t=0, so decode time is receiver latency."""
    stream = [
        Record("cover", GRANT),
        Record("application", GRANT),
        Record("application", 800),
        Record("internal", 112),
    ]
    arrivals = [(0, 3 * GRANT)]
    samples = [50, 51, 52, 50]
    plain = simulate(stream, arrivals, samples, read_ahead=False)
    ahead = simulate(stream, arrivals, samples)
    print("Synthetic burst at 0 ms, five-slot reserve")
    print("Reads (ms, bytes)", plain.reads)
    print("Reads unchanged with read-ahead", plain.reads == ahead.reads)
    print("Record       baseline_ms  ahead_ms  saved_slots  end_bound  feedback_ms")
    for before, after in zip(plain.observations, ahead.observations, strict=True):
        saved = (before.decoded_ms - after.decoded_ms) // SLOT_MS
        print(
            f"{stream[after.index].kind:11} {before.decoded_ms:12} {after.decoded_ms:9}"
            f" {saved:12} {after.end_bound:10} {after.feedback_ms:12}"
        )
    print("The 112-byte internal record is silent. The first application ends")
    print("at byte 1824, but its bound is 1936. Feedback waits until 76 ms.")


if __name__ == "__main__":
    main()
