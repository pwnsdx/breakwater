"""Check common service by enumeration and independent maximum byte matching."""

from itertools import product
from random import Random
import unittest

from analysis.overlap import accuracy_floor, common_trace, run
from analysis.records import OFFSETS, schedule


def assignable(demand, offered, delay):
    if not demand:
        return True
    t = demand[0]
    return any(
        t <= slot <= t + delay
        and assignable(demand[1:], offered[:j] + offered[j + 1 :], delay)
        for j, slot in enumerate(offered)
    )


def exhaustive(plans, delay):
    units = [[t for t, n in stream for _ in range(n)] for stream in plans]
    minimum = sum(map(len, units))
    for amounts in product(range(minimum + 1), repeat=3 + delay):
        if sum(amounts) >= minimum:
            continue
        service = [t for t, count in enumerate(amounts) for _ in range(count)]
        if all(assignable(events, service, delay) for events in units):
            minimum = len(service)
    return minimum


def maximum_shared_mass(a, b, delay):
    """Match real bytes with overlapping service windows in each direction."""
    matched = 0
    for direction in (-1, 1):
        left, right = [
            [[t, abs(n)] for t, n in plan if direction * n > 0] for plan in (a, b)
        ]
        i = j = 0
        while i < len(left) and j < len(right):
            t, x = left[i]
            u, y = right[j]
            if t + delay < u:
                i += 1
            elif u + delay < t:
                j += 1
            else:
                # Any crossed matches can be uncrossed under a common delay,
                # so the earliest compatible pair can always match first.
                shared = min(x, y)
                matched += shared
                left[i][1] -= shared
                right[j][1] -= shared
                if x == shared:
                    i += 1
                if y == shared:
                    j += 1
    return matched


class OverlapTests(unittest.TestCase):
    def test_nominal_plans_against_maximum_matching(self):
        report = run()
        plans = []
        for block in range(8, 24):
            windows = list(schedule(block, OFFSETS["reference"]))
            even = [p for label, p in windows if label == "even"]
            burst = [p for label, p in windows if label == "burst"]
            plans.extend(zip(even, burst, strict=True))
        self.assertEqual(len(plans), 32)
        curves = report["deadline_ms"]
        self.assertEqual(set(map(int, curves)), {0, 38, 76, 100, 150, 200, 300, 500})
        for key, curve in curves.items():
            delay = int(key)
            for i, ((a, b), row) in enumerate(zip(plans, curve["pairs"], strict=True)):
                with self.subTest(deadline=delay, block=8 + i // 2, repetition=i % 2):
                    q = sum(abs(n) for _, n in a)
                    self.assertEqual(q, sum(abs(n) for _, n in b))
                    self.assertEqual(row["payload"], q)
                    # A common byte can serve both plans exactly when matched.
                    self.assertEqual(
                        row["common"], 2 * q - maximum_shared_mass(a, b, delay)
                    )

    def test_deadline_inclusive(self):
        plans = [[(0, 20)], [(5, 20)]]
        self.assertEqual(common_trace(plans, 5), [(5, 20)])
        self.assertEqual(common_trace(plans, 4), [(4, 20), (9, 20)])

    def test_directions_are_independent(self):
        self.assertEqual(common_trace([[(1, 12)], [(1, -12)]], 0), [(1, -12), (1, 12)])
        self.assertEqual(common_trace([[], []], 50), [])

    def test_subsequences_matter(self):
        a, b = [(0, 4), (1, 1)], [(0, 1), (3, 4)]
        self.assertEqual(sum(n for _, n in common_trace([a, b], 1)), 9)

    def test_enumerated_schedules(self):
        rng = Random(529)
        for _ in range(36):
            plans = [
                sorted((rng.randrange(3), 1) for _ in range(rng.randint(1, 3)))
                for _ in range(2)
            ]
            d = rng.randrange(2)
            result = common_trace(plans, d)
            self.assertEqual(sum(n for _, n in result), exhaustive(plans, d))

    def test_floor(self):
        self.assertEqual(accuracy_floor(10, 10, 10), 0.5)
        self.assertEqual(accuracy_floor(10, 20, 10), 1)
        self.assertEqual(accuracy_floor(10, 20, 15), 0.75)
        self.assertEqual(accuracy_floor(10, 20, 25), 0.5)
        with self.assertRaises(ValueError):
            accuracy_floor(10, 20, 9)

    def test_looser_deadline_never_costs_more(self):
        summary = run()
        self.assertEqual(summary["pairs"], 32)
        curves = zip(
            *(r["pairs"] for r in summary["deadline_ms"].values()), strict=True
        )
        for values in curves:
            costs = [v["common"] for v in values]
            self.assertEqual(costs, sorted(costs, reverse=True))
