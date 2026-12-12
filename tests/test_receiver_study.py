"""Conservation and stress checks on the arrival-triggered receiver model."""

from itertools import accumulate
from random import Random
import unittest

from analysis.read_ahead import GRANT, LOOK_AHEAD, SLOT_MS, Record
from analysis.receiver_study import compare, run


class ReceiverStudyTests(unittest.TestCase):
    def test_control_tail_cannot_change_feedback(self):
        stream = [
            Record("cover", GRANT),
            Record("cover", GRANT),
            Record("application", GRANT),
            Record("application", 800),
            Record("internal", 112),
        ]
        original, candidate = compare(
            stream, [(0, 912), (10, 1824), (20, 912)], [32] * 4
        )
        self.assertEqual(candidate.extra, [(10, 1824)])
        self.assertEqual(original.observations[2].decoded_ms, 38)
        item = candidate.trace.observations[2]
        self.assertEqual(item.decoded_ms, 10)
        # Tightening this bound to its true end at byte 2736 would
        # advance the model's feedback by one full slot.
        self.assertEqual(item.end_bound, 2848)
        self.assertEqual(item.feedback_ms, 114)
        self.assertEqual(
            candidate.trace.forwarded, [(0, 0, 912), (10, 912, 2736), (38, 2736, 3648)]
        )

    def test_timer_and_tick_ties(self):
        stream = [Record("application", 400)]
        arrivals = [(10, 64), (13, 336)]
        _, now = compare(stream, arrivals, [32] * 4)
        _, wait = compare(stream, arrivals, [32] * 4, wait_ms=4)
        self.assertEqual(now.extra, [(10, 64)])
        self.assertEqual(now.trace.observations[0].decoded_ms, 38)
        self.assertEqual(wait.extra, [(14, 400)])
        self.assertEqual(wait.trace.observations[0].decoded_ms, 14)
        _, tie = compare(stream, [(34, 64), (38, 336)], [32] * 4, wait_ms=4)
        self.assertEqual(tie.extra, [])
        self.assertEqual(tie.trace.reads, [(38, 400)])

    def test_gate_and_empty_stream(self):
        _, empty = compare([], [], [32] * 4)
        self.assertEqual(empty.extra, [])
        original, off = compare([Record("application", 2600)], [(9, 2600)], [69] * 4)
        self.assertEqual(off.trace, original)
        self.assertEqual(off.extra, [])
        for n in (-1, 38, 1.5):
            with self.assertRaises(ValueError):
                compare([], [], [32] * 4, wait_ms=n)

    def test_unseen_bytes_and_credit_bounds(self):
        rng = Random(34474)
        for case in range(250):
            records = [
                Record(
                    rng.choice(("application", "cover", "internal")),
                    rng.randint(1, 3700),
                )
                for _ in range(rng.randint(1, 16))
            ]
            ends = list(accumulate(r.size for r in records))
            remaining = ends[-1]
            arrivals = []
            t = 0
            while remaining:
                n = min(rng.randint(1, 3200), remaining)
                t += rng.randrange(110)
                arrivals.append((t, n))
                remaining -= n
            with self.subTest(case=case):
                old, trial = compare(
                    records, arrivals, [32] * 4, wait_ms=rng.randrange(38)
                )
                trace = trial.trace
                self.assertEqual(trace.reads, old.reads)
                slots = [t // SLOT_MS for t, _ in trial.extra]
                self.assertEqual(len(slots), len(set(slots)))
                self.assertTrue(all(0 < n <= LOOK_AHEAD for _, n in trial.extra))
                pos = 0
                for t, start, stop in trace.forwarded:
                    read = sum(n for at, n in trace.reads if at <= t)
                    available = sum(n for at, n in arrivals if at <= t)
                    self.assertEqual(start, pos)
                    self.assertGreater(stop, start)
                    self.assertLessEqual(stop, min(available, read + LOOK_AHEAD))
                    if stop > read:
                        self.assertIn(stop, ends)
                    pos = stop
                self.assertEqual(pos, ends[-1])
                for a, b in zip(old.observations, trace.observations, strict=True):
                    self.assertEqual(a.feedback_ms, b.feedback_ms)
                    self.assertGreaterEqual(b.end_bound, ends[b.index])
                    self.assertLessEqual(
                        b.end_bound,
                        sum(n for t, n in trace.reads if t <= b.feedback_ms),
                    )
                    self.assertTrue(0 <= a.decoded_ms - b.decoded_ms < SLOT_MS)

    def test_stress_and_fragmentation(self):
        results = run()
        self.assertEqual(results["steady"]["candidate"]["delivery_p95_ms"], 18)
        self.assertEqual(results["fragmented"]["earlier"], 0)
        self.assertEqual(results["batched_four"]["earlier"], 1536)
        self.assertEqual(results["stall_at_capacity"]["feedback_over_900ms"], 2304)
        self.assertEqual(results["stall_with_slack"]["feedback_over_900ms"], 480)
        self.assertEqual(
            results["overload"]["scheduled"], results["overload"]["candidate"]
        )
        sweep = results["phase_sweep"]
        self.assertEqual(sweep["3"]["4"]["earlier"], 36)
        self.assertEqual(sweep["3"]["0"]["earlier"], 3)
