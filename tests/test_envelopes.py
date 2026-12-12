"""Accounting and bounds for the offline sender model."""

import unittest
from random import Random

from analysis.envelopes import (
    PROFILES,
    _finish_delays,
    _min_quantum,
    _windows,
    run,
    simulate,
    slots,
)


class EnvelopeTests(unittest.TestCase):
    def test_budget_is_independent_of_application_bytes(self):
        for profile in PROFILES:
            empty = simulate([], 10800, profile, seed=10)
            busy = simulate([(0, 1000000)], 10800, profile, seed=10)
            self.assertEqual(empty["outer_bytes"], busy["outer_bytes"])
            self.assertEqual(busy["pending"], 1)
            self.assertEqual(empty["pending"], 0)

    def test_random_pairs_share_the_lean_boundaries(self):
        seen = set()
        for seed in range(10):
            schedule = tuple(slots(1200, "shuffled", seed))
            self.assertEqual(schedule, tuple(slots(1200, "shuffled", seed)))
            seen.add(schedule)
            self.assertEqual(len(schedule), 20)
            for i in range(10):
                (t, first), (end, second) = schedule[2 * i : 2 * i + 2]
                self.assertEqual(end, 120 * (i + 1))
                self.assertIn((t - 120 * i, first), {(68, 808), (52, 616)})
                self.assertEqual(first + second, 2 * 712)
                self.assertEqual(
                    simulate([], end, "shuffled", seed)["outer_bytes"],
                    simulate([], end, "lean")["outer_bytes"],
                )
        self.assertGreater(len(seen), 1)

    def test_byte_exact_capacity_and_expiration(self):
        # No first-tick credit can be carried to the 76 ms tick.
        # 912 - 45 - 54 = 813 bytes up, 912 - 128 - 54 = 730 bytes down.
        for up, down, delays in [(-813, 730, [0, 0]), (-814, 731, [38, 38])]:
            result = simulate([(76, up), (76, down)], 114)
            self.assertEqual(result["delays_ms"], delays)
            self.assertEqual(result["outer_bytes"], 3 * 2 * 1016)

    def test_directional_drop_and_pending_are_distinct(self):
        result = simulate(
            [(0, 60), (0, 90), (0, -60), (61, -60)], 61, "lean", queue_limit=114
        )
        self.assertEqual(result["dropped"], 1)
        self.assertEqual(result["pending"], 1)
        self.assertEqual(result["delays_ms"], [60, None, 60, None])

    def test_partial_bytes_leave_room_for_later_admission(self):
        # At time 38 this record has 70 of its original 854 bytes left.
        row = simulate([(0, 800), (39, 730)], 114, queue_limit=854)
        self.assertEqual(row["delays_ms"], [76, 75])

    def test_incomplete_stream_expiration(self):
        row = simulate([(1, 32)], 10, "lean")
        self.assertEqual(row["outer_bytes"], 0)
        self.assertEqual(row["pending"], 1)
        self.assertEqual(row["down_peak_bytes"], 86)

    def test_invalid_inputs(self):
        with self.assertRaises(ValueError):
            simulate([], 30, "unknown")
        for events in [[(3, 10), (2, 10)], [(1, 0)], [(31, 100)]]:
            with self.assertRaises(ValueError):
                simulate(events, 30)

    def test_fast_clocks_agree_with_fifo(self):
        rng = Random(5501)
        for profile, period, q in [("baseline", 38, 912), ("lean", 60, 712)]:
            for _ in range(20):
                events = sorted(
                    [
                        (
                            rng.randrange(1000000) / 1000,
                            rng.choice([-1, 1]) * rng.randrange(1, 1300),
                        )
                        for _ in range(32)
                    ]
                    + [(0, -33), (period, 600), (period, -700)]
                )
                delays = simulate(events, 10000, profile)["delays_ms"]
                self.assertEqual(list(_finish_delays([events], period, q)), delays)

    def test_deadline_bound_for_contiguous_arrivals(self):
        # At 10 ms for all phases, [t,t+10] can contain just one grant.
        # The second arrival is just before 10 ms, so both can need one slot.
        arrivals = [(0, 100), (9.999, 100)]
        demand = _windows([arrivals])
        self.assertEqual(_min_quantum(demand, 10, 10), 128 + 2 * 154)
        self.assertIsNone(_min_quantum(demand, 11, 10))
        arrivals[1] = (10, 100)
        self.assertEqual(_min_quantum(_windows([arrivals]), 10, 10), 128 + 154)

    def test_recorded_workloads(self):
        report = run()
        short = report["short"]
        for row in short.values():
            self.assertEqual((row["sessions"], row["offered"]), (35, 3360))
            self.assertEqual(row["pending"] + row["dropped"], 0)
        self.assertEqual(short["lean"]["mb_hour"], 97.92)
        self.assertEqual(short["shuffled"]["outer_bytes"], short["lean"]["outer_bytes"])
        self.assertEqual(report["messages_limited"]["shuffled"]["dropped"], 45)
        self.assertIsNone(report["messages_limited"]["lean"]["p95_ms"])
        best = report["best_under_100_mb_hour"]
        self.assertEqual(best["p95_ms"], 154.48)
        self.assertLessEqual(best["nominal_mb_hour"], 100)
        self.assertEqual(
            report["strict_deadline_grid"]["100"]["minimum_mb_hour"], 212.276
        )
