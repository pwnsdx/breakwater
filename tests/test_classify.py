import unittest
from statistics import pstdev

from analysis.classify import _features, evaluate


def session(block, *windows):
    return {"block": block, "windows": list(windows)}


def window(label, down, up, ms=0):
    return {"label": label, "outer": [[ms, -down], [ms, up]]}


class FeatureTests(unittest.TestCase):
    def test_empty_window(self):
        base, extended = _features([], True)
        self.assertEqual(base, ([0] * 8 + [18]) * 2)
        self.assertEqual(extended, base + [0] * 192)

    def test_round_gaps_before_thresholding(self):
        base, _ = _features([[3.008, -40], [8.008, -40]], False)
        self.assertEqual(base[4:7], [5, 0, 0])

    def test_directions_gaps_and_bin_boundaries(self):
        packets = [
            [0, -128],
            [4, -129],
            [9, -128],
            [37, 300],
            [38, 400],
            [100, -128],
            [1799, 123],
            [1800, 123],
        ]
        base, extended = _features(packets, True)
        self.assertEqual(
            base[:9], [4, 513, 2, 3, 100 / 3, pstdev([4, 5, 91]), 1, 3, 16]
        )
        self.assertEqual(base[9:13], [4, 946, 3, 2])
        self.assertEqual(base[-3:], [2, 2, 16])
        self.assertEqual(
            extended,
            base
            + [3, 0, 1]
            + [0] * 45
            + [385, 0, 128]
            + [0] * 45
            + [1, 1]
            + [0] * 45
            + [2]
            + [300, 400]
            + [0] * 45
            + [246],
        )


class EvaluationTests(unittest.TestCase):
    def test_tied_summaries_and_distinct_timing(self):
        burst = window("burst", 200, 200, 76)
        even = window("even", 200, 200, 38)
        idle = window("idle", 200, 200, 0)
        train = session(8, burst, burst, even, even, idle, idle)
        test = session(3, even, idle, burst)
        self.assertEqual(
            evaluate([test, train], [8], [3], True),
            {
                "centroid": {3: ["idle"] * 3},
                "knn3": {3: ["idle"] * 3},
                "even_burst": {3: ["even", None, "even"]},
                "idle_active": {3: ["idle"] * 3},
                "timing_centroid": {3: ["even", "idle", "burst"]},
            },
        )

    def test_balanced_activity_and_split_votes(self):
        train = session(
            0,
            window("idle", 200, 200),
            window("even", 200, 400),
            window("burst", 400, 400),
        )
        test = session(1, window("even", 200, 330))
        results = evaluate([train, test], [0], [1], False)
        self.assertNotIn("timing_centroid", results)
        self.assertEqual(results["centroid"][1], ["even"])
        self.assertEqual(results["knn3"][1], ["idle"])
        # Doubling idle in training moves the activity boundary above 330.
        self.assertEqual(results["idle_active"][1], ["idle"])

    def test_pattern_scales_exclude_idle(self):
        train = session(
            0,
            window("idle", 500, 300),
            window("even", 200, 200),
            window("burst", 400, 400),
        )
        test = session(1, window("even", 400, 225))
        results = evaluate([train, test], [0], [1], False)
        self.assertEqual(results["centroid"][1], ["idle"])
        self.assertEqual(results["even_burst"][1], ["burst"])

    def test_three_neighbors_can_outvote_the_nearest(self):
        train = session(
            0,
            window("idle", 200, 200),
            window("even", 205, 200),
            window("burst", 208, 200),
            window("burst", 209, 200),
        )
        test = session(1, window("idle", 205, 200))
        self.assertEqual(evaluate([train, test], [0], [1], False)["knn3"][1], ["burst"])

    def test_reject_ambiguous_splits(self):
        with self.assertRaisesRegex(ValueError, "overlap"):
            evaluate([session(1)], [1], [1], False)
        with self.assertRaisesRegex(ValueError, "one session"):
            evaluate([session(1), session(1)], [1], [], False)
