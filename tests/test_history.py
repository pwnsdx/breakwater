import unittest

from analysis.history import _features, history, pooled


def diagnostic(name, sizes, steady, burst):
    windows = [
        {"label": label, "outer": [[1, -size], [2, 100]], "delay_ms": delay}
        for label, size, delay in zip(
            ("idle", "steady", "burst"), sizes, ([], steady, burst)
        )
    ]
    return {
        "name": name,
        "window_ms": 1200,
        "guard_ms": 600,
        "sessions": [{"windows": windows * 3} for _ in range(3)],
    }


class HistoryTests(unittest.TestCase):
    def test_missing_and_unrounded_gaps(self):
        missing = [0, 0, 0, 0, 0, 0, 1]
        self.assertEqual(_features([]), missing * 2)
        packets = [[0, -128], [1, 200], [4.9999, -128]]
        self.assertEqual(
            _features(packets),
            [
                2,
                256,
                1,
                2,
                4.9999,
                0,
                1,
                1,
                200,
                1,
                0,
                0,
                0,
                1,
            ],
        )

    def test_leave_one_session_out(self):
        row = diagnostic("example", [200, 400, 600], [10], [2, 6])
        reversed_order = diagnostic("other", [600, 400, 200], [10], [2, 6])
        row["sessions"][2] = reversed_order["sessions"][2]
        # With one regular and one reversed session, all centers coincide.
        # With both regular sessions in training, only steady matches.
        self.assertEqual(
            history([row]),
            {
                "example": {
                    "correct": 9,
                    "total": 27,
                    "delivered": 27,
                    "burst_p95_ms": 6,
                    "burst_median_ms": 4,
                    "steady_median_ms": 10,
                    "mb_hour": 1.5,
                    "bytes_window": 500,
                }
            },
        )

    def test_pool_observations_and_keep_training_rounds_separate(self):
        first = diagnostic("first", [200, 400, 600], [1, 2], [1, 2, 3])
        second = diagnostic("second", [600, 400, 200], [100], [500])
        result = pooled([first, second])
        self.assertEqual(result["correct"], 54)
        self.assertEqual(result["total"], 54)
        self.assertEqual(result["delivered"], 63)
        self.assertEqual(result["steady_median_ms"], 2)
        self.assertEqual(result["burst_median_ms"], 2.5)
        self.assertEqual(result["burst_p95_ms"], 500)

    def test_p95_uses_nearest_rank(self):
        row = diagnostic("rank", [200, 400, 600], [1], list(range(1, 21)))
        self.assertEqual(pooled([row])["burst_p95_ms"], 19)
