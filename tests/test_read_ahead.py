"""Tests for the discrete-event receiver, including independent byte accounting."""

import random
import unittest
from itertools import accumulate

from analysis.read_ahead import Record, Trace, calibration_ms, simulate


FAST = [68] * 4
SLOW = [69] * 4


class ReadAheadTests(unittest.TestCase):
    def test_calibration_window_rounding_cap_and_gate(self):
        self.assertEqual(calibration_ms([999, 51, 59, 52, 55]), 76)
        self.assertEqual(calibration_ms([50, 59, 52, 55]), 78)
        self.assertEqual(calibration_ms([0, 100, 50, 80]), 214)
        stream = [Record("application", 913)]
        arrivals = [(0, 913)]
        self.assertEqual(simulate(stream, arrivals, FAST).observations[0].decoded_ms, 0)
        plain = simulate(stream, arrivals, FAST, read_ahead=False)
        self.assertEqual(plain.observations[0].decoded_ms, 38)
        self.assertEqual(simulate(stream, arrivals, SLOW), plain)

    def test_empty_and_fragmented_arrivals_do_not_bank_grants(self):
        self.assertEqual(simulate([], [], FAST), Trace())
        trace = simulate([Record("cover", 915)], [(1, 1), (76, 1), (200, 913)], FAST)
        self.assertEqual(trace.reads, [(38, 1), (76, 1), (228, 912), (266, 1)])
        self.assertEqual(trace.observations[0].decoded_ms, 228)
        self.assertEqual(trace.observations[0].feedback_ms, 266)

    def test_peek_stops_at_complete_frame_and_resumes_after_overlap(self):
        # The third record extends one byte beyond the first window.
        stream = [Record("application", n) for n in (1000, 1000, 737)]
        trace = simulate(stream, [(0, 2737)], FAST)
        self.assertEqual(
            trace.forwarded, [(0, 0, 912), (0, 912, 2000), (38, 2000, 2737)]
        )
        self.assertEqual([o.decoded_ms for o in trace.observations], [0, 0, 38])
        self.assertEqual([o.feedback_ms for o in trace.observations], [38, 76, 114])

    def test_real_read_can_straddle_previous_peek(self):
        stream = [Record("cover", 1000), Record("application", 3000)]
        trace = simulate(stream, [(0, 4000)], FAST)
        self.assertEqual(
            trace.forwarded[:3], [(0, 0, 912), (0, 912, 1000), (38, 1000, 1824)]
        )
        self.assertEqual(trace.observations[1].decoded_ms, 76)

    def test_backward_bounds_with_and_without_hidden_bytes(self):
        stream = [
            Record("application", 912),
            Record("cover", 912),
            Record("application", 800),
        ]
        plain = simulate(stream, [(0, 2624)], FAST)
        self.assertEqual([o.end_bound for o in plain.observations], [912, 1824, 2624])
        self.assertEqual([o.feedback_ms for o in plain.observations], [0, 38, 76])
        hidden = simulate(stream + [Record("internal", 112)], [(0, 2736)], FAST)
        self.assertEqual([o.end_bound for o in hidden.observations], [912, 1936, 2736])
        self.assertEqual([o.feedback_ms for o in hidden.observations], [0, 76, 76])
        self.assertEqual([o.decoded_ms for o in hidden.observations], [0, 0, 0])

    def test_all_internal_and_long_visible_suffix(self):
        silent = simulate([Record("internal", 1900)], [(0, 1900)], FAST)
        self.assertEqual(silent.observations, [])
        self.assertEqual(silent.reads, [(0, 912), (38, 912), (76, 76)])
        stream = [Record("internal", 1000)] + [Record("cover", 200)] * 8
        trace = simulate(stream, [(0, 2600)], FAST)
        self.assertEqual(
            [o.end_bound for o in trace.observations], list(range(1200, 2601, 200))
        )

    def test_bad_inputs(self):
        for arrivals in ([], [(-1, 1)], [(1, 1), (0, 1)], [(0, 0)], [(0, 3)]):
            with self.assertRaises(ValueError):
                simulate([Record("cover", 2)], arrivals, FAST)
        with self.assertRaises(ValueError):
            simulate([Record("application", 0)], [], FAST)
        with self.assertRaises(ValueError):
            calibration_ms([30, 30, 30])

    def test_randomized_streams(self):
        rng = random.Random(211)
        for case in range(250):
            with self.subTest(case=case):
                stream = [
                    Record(
                        rng.choice(("application", "cover", "internal")),
                        rng.randint(1, 3200),
                    )
                    for _ in range(rng.randint(1, 26))
                ]
                ends = list(accumulate(r.size for r in stream))
                arrivals = []
                remaining = ends[-1]
                time = 0
                while remaining:
                    count = min(remaining, rng.randint(1, 5000))
                    time += rng.randrange(120)
                    arrivals.append((time, count))
                    remaining -= count

                plain = simulate(stream, arrivals, FAST, read_ahead=False)
                ahead = simulate(stream, arrivals, FAST)
                self.assertEqual(ahead.reads, plain.reads)
                heads = {}
                consumed = 0
                for tick in range(0, ahead.reads[-1][0] + 1, 38):
                    available = sum(n for t, n in arrivals if t <= tick)
                    if available > consumed:
                        consumed = min(available, consumed + 912)
                        heads[tick] = consumed
                self.assertEqual(list(heads), [t for t, _ in ahead.reads])
                self.assertEqual(
                    list(heads.values()), list(accumulate(n for _, n in ahead.reads))
                )
                self.assertEqual(consumed, ends[-1])

                # Each byte reaches the decoder once, in order, within the
                # available prefix. A peek can end only at a record boundary.
                position = 0
                for tick, start, stop in ahead.forwarded:
                    self.assertEqual(position, start)
                    self.assertLess(start, stop)
                    self.assertLessEqual(stop, sum(n for t, n in arrivals if t <= tick))
                    self.assertLessEqual(stop, heads[tick] + 1824)
                    if stop > heads[tick]:
                        self.assertIn(stop, ends)
                    position = stop
                self.assertEqual(position, ends[-1])

                visible = [i for i, r in enumerate(stream) if r.kind != "internal"]
                self.assertEqual([o.index for o in ahead.observations], visible)
                for before, after in zip(
                    plain.observations, ahead.observations, strict=True
                ):
                    self.assertEqual(before.index, after.index)
                    self.assertLessEqual(after.decoded_ms, before.decoded_ms)
                    self.assertLessEqual(before.decoded_ms - after.decoded_ms, 76)
                    self.assertGreaterEqual(after.end_bound, ends[after.index])
                    first_due = next(
                        t for t, head in heads.items() if head >= after.end_bound
                    )
                    self.assertEqual(after.feedback_ms, first_due)
                    self.assertGreaterEqual(after.feedback_ms, before.decoded_ms)


if __name__ == "__main__":
    unittest.main()
