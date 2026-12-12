import unittest

from analysis import observers


class ObserverTests(unittest.TestCase):
    def test_runs_packet_signs_and_guard_boundary(self):
        packets = [
            (0, -128),
            (5, -1016),
            (149.999, 1340),
            (150, 100),
            (1200, -128),
            (1800, 100),
        ]
        x = observers._features(packets)
        self.assertEqual(len(x), 83)
        self.assertEqual(x[:3], (4, 2, 2))  # Two pairs and two singletons.
        self.assertEqual(x[3:10], (3, 1272, 2, 2, 1, 0, 0))
        self.assertEqual(x[43:50], (3, 1540, 2, 2, 0, 1, 1))
        self.assertEqual(x[57:69], (1, 1) + (0,) * 9 + (1,))
        self.assertEqual(x[69], 0)  # Two early downloads and one in the guard.
        self.assertEqual(x[82], 1240)
        self.assertEqual(observers._features([]), (0,) * 83)

    def test_rank_is_local_and_ties_preserve_permutation_symmetry(self):
        rows = [(0, 40), (1, 40), (0, 50)]
        expected = [(1, 1), (4, 1), (1, 4)]
        self.assertEqual(observers._ranks(rows), expected)
        self.assertEqual(observers._ranks(rows[::-1]), expected[::-1])
        self.assertEqual(observers._ranks([(a, b + 100) for a, b in rows]), expected)

    def test_prediction_uses_training_labels_only(self):
        data = {0: [(0,), (100,), (200,)], 1: [(200,), (0,), (100,)]}
        labels = {0: ["idle", "even", "burst"]}
        self.assertEqual(
            observers._predict_blocks(data, labels, [1]),
            {1: ["burst", "idle", "even"]},
        )
        with self.assertRaisesRegex(ValueError, "overlap"):
            observers._predict_blocks(data, labels, [0])

    def test_no_split_or_vote_prefers_idle_on_ties(self):
        labels = {0: ["even", "idle", "burst"]}
        data = {0: [(1,)] * 3, 1: [(4,)]}
        self.assertEqual(observers._predict_blocks(data, labels, [1]), {1: ["idle"]})
        self.assertEqual(observers._predict([1, 2, 0], (7,)), "idle")

    def test_stratified_interval_keeps_link_counts_and_whole_blocks(self):
        self.assertEqual(observers._interval({0: 6, 2: 6, 3: 0}), [2 / 3, 2 / 3])

    def test_original_design_and_missing_pair(self):
        study = observers.run()
        ref = study["reference"]
        self.assertEqual(ref["training"], list(range(8)))
        self.assertEqual(ref["held_out"], list(range(8, 24)))
        for mode, counts in (
            ("window", [34, 91, 85, 96, 96]),
            ("rank", [32, 96, 92, 96, 96]),
        ):
            names = ("economy", "mirror", "paired", "openvpn", "wireguard")
            self.assertEqual(
                [ref[mode][arm]["all"]["correct"] for arm in names], counts
            )
            for value in ref[mode].values():
                self.assertEqual(value["all"]["total"], 96)
                self.assertEqual(len(value["bootstrap95"]), 2)
        short = study["short"]
        self.assertEqual(short["training"], list(range(12)))
        self.assertEqual(short["held_out"], [i for i in range(12, 48) if i != 37])
        self.assertEqual(short["failures"], [["after", 37, "cover timeout"]])
        for mode, expected in (("window", [88, 65]), ("rank", [74, 74])):
            for arm, correct in zip(("before", "after"), expected, strict=True):
                value = short[mode][arm]
                self.assertNotIn("bootstrap95", value)
                self.assertEqual(value["all"]["correct"], correct)
                self.assertEqual(value["16"]["total"], 108)
                self.assertEqual(value["32"]["total"], 102)
                matrix = value["all"]["confusion"]
                self.assertTrue(all(sum(row.values()) == 70 for row in matrix.values()))


if __name__ == "__main__":
    unittest.main()
