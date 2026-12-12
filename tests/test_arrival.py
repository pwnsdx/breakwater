"""In-memory schedule and ledger checks for the two fixed-link studies."""

import unittest
from unittest.mock import patch

from analysis import arrival, interactive, records


def mock_row(study, block, arm, *, failed=False):
    """Minimal synthetic sessions with known delays and no real capture data."""
    row = dict(study=study, block=block, arm=arm, link_ms=16, jitter_ms=2)
    if failed:
        return dict(row, failure="interrupted", log_digest="a" * 64)
    revised = arm == "after"
    hashes = {"shape": arrival.CANDIDATE if revised else "b" * 64}
    row.update(
        source="c" * 64,
        sha256=hashes,
        calibration=dict(probes=[34] * 6, reserve=5, preview=True),
    )
    if revised:
        row["arrival"] = dict(grants=160, attempts=42, advances=21, bytes=19000)

    outer = [[0, -1016], [110, 1016]]
    if study == "fixed":
        row["windows"] = [
            dict(
                label=k,
                clear=v,
                outer=outer,
                delay_ms=[80 if revised else 100] * len(v),
            )
            for k, v in records.schedule(block, 5000)
        ]
    else:
        labels, requests = interactive.plan(block, offset=6000)
        row["windows"] = []
        step = 25000 if revised else 30000
        for label in labels:
            events = []
            for q, (up, lo, hi) in enumerate(requests):
                if label == "idle":
                    break
                t = 0 if label == "parallel" else 2 * q * step
                events.extend(
                    [
                        [q, 0, t, up, t + step],
                        [q, 1, t + step, lo, t + step * 2],
                        [q, 2, t + step, hi, t + step * 2],
                    ]
                )
            events.sort(key=lambda e: e[2])
            row["windows"].append(dict(label=label, events=events, outer=outer))
    return row


class ArrivalTests(unittest.TestCase):
    def setUp(self):
        helper = patch.object(
            interactive, "expected_builds", return_value={"after": {"shape": "b" * 64}}
        )
        helper.start()
        self.addCleanup(helper.stop)
        self.rows = [mock_row(*key) for key in arrival.order()]

    def test_paired_statistics_and_classification(self):
        arrival.validate(self.rows)
        with patch.object(arrival, "load", return_value=self.rows):
            report = arrival.run()
        fixed, requests = report["fixed"], report["interactive"]
        self.assertEqual(fixed["verified_datagrams"], 64 * 96)
        self.assertEqual(requests["verified_datagrams"], 64 * 24)
        self.assertEqual(fixed["arrival"]["held_out"]["attempts"], 20 * 42)
        self.assertEqual(fixed["paired"]["down_burst_p95"]["reductions_ms"], [20] * 20)
        self.assertEqual(requests["paired"]["serial"]["median_reduction_ms"], 40)
        self.assertEqual(requests["paired"]["parallel"]["median_reduction_ms"], 10)
        for arm in arrival.BUILDS:
            study = fixed["measurements"][arm]
            self.assertEqual(study["latency_ms"]["down_burst"]["n"], 20 * 24)
            for key in (
                "centroid",
                "knn3",
                "timing_centroid",
                "window_forest",
                "rank_forest",
            ):
                self.assertEqual(study["models"][key]["total"], 120)
            self.assertEqual(study["models"]["idle_active"]["balanced"], 0.5)
            self.assertEqual(study["strongest_with_forests"], 1 / 3)
            other = requests["measurements"][arm]
            self.assertEqual(other["models"]["centroid"]["total"], 60)
            self.assertEqual(other["models"]["serial_parallel"]["total"], 40)

    def test_startup_mismatch_is_kept_in_the_main_comparison(self):
        rows = [s for s in self.rows if s["study"] == "interactive"]
        row = next(s for s in rows if s["block"] == 19 and s["arm"] == "before")
        row["calibration"] = dict(probes=[69] * 6, reserve=6, preview=False)
        arrival.validate(self.rows)
        report = arrival.cohort("interactive", rows)
        self.assertEqual(report["read_ahead_disabled"], {"before": [19], "after": []})
        self.assertEqual(report["paired"]["serial"]["earlier"], 20)
        subset = report["exploratory_both_enabled"]
        self.assertNotIn(19, subset["held_out"])
        self.assertEqual(subset["paired"]["serial"]["earlier"], 19)
        self.assertEqual(
            report["measurements"]["before"]["models"]["centroid"]["total"], 60
        )

    def test_missing_pairs_cannot_change_training(self):
        rows = [
            mock_row(s, i, a, failed=(a == "before" and i in {2, 13}))
            for s, i, a in arrival.order()
        ]
        arrival.validate(rows)
        with patch.object(arrival, "load", return_value=rows):
            results = arrival.run()
        for result in results.values():
            self.assertFalse(result["classifiers_fit"])
            self.assertNotIn(13, result["held_out"])
            self.assertEqual(len(result["training"]), 11)
            self.assertEqual(result["completed"], {"before": 30, "after": 32})
            self.assertEqual(result["arrival"]["all"]["sessions"], 32)
            self.assertEqual(result["arrival"]["held_out"]["sessions"], 19)
            for data in result["measurements"].values():
                self.assertEqual(data["sessions"], 19)
                self.assertEqual(data["models"], {})

    def test_single_failed_evaluation_block(self):
        rows = [
            mock_row(s, i, a, failed=(a == "after" and i == 20))
            for s, i, a in arrival.order()
            if s == "interactive"
        ]
        result = arrival.cohort("interactive", rows)
        self.assertEqual(result["training"], list(range(12)))
        self.assertEqual(len(result["failures"]), 1)
        self.assertNotIn(20, result["held_out"])
        self.assertEqual(result["verified_datagrams"], 63 * 24)
        for arm in arrival.BUILDS:
            self.assertEqual(
                result["measurements"][arm]["models"]["centroid"]["total"], 57
            )

    def test_ledger_requires_every_attempt_in_order(self):
        with self.assertRaises(ValueError):
            arrival.validate(self.rows[:-1])
        self.rows[0], self.rows[1] = self.rows[1], self.rows[0]
        with self.assertRaises(ValueError):
            arrival.validate(self.rows)

    def test_invalid_activation_or_preview_budget(self):
        event = next(r for r in self.rows if r["arm"] == "after")
        event["arrival"]["attempts"] = 160
        with self.assertRaisesRegex(ValueError, "invalid preview counts"):
            arrival.validate(self.rows)
        event.pop("arrival")
        with self.assertRaisesRegex(ValueError, "missing arrival"):
            arrival.validate(self.rows)

    def test_reject_wrong_build_and_sizing(self):
        self.rows[0]["sha256"]["shape"] = "a" * 64
        with self.assertRaisesRegex(ValueError, "unexpected build"):
            arrival.validate(self.rows)
        self.rows[0] = mock_row(*next(arrival.order()))
        event = next(w for w in self.rows[0]["windows"] if w["clear"])
        event["clear"][0] = (0, -4)
        with self.assertRaisesRegex(ValueError, "wrong schedule"):
            arrival.validate(self.rows)

    def test_bad_checksum_rejected_before_decompression(self):
        with patch.object(arrival, "DATA") as source:
            source.read_bytes.return_value = b"changed"
            source.with_name.return_value.read_text.return_value = (
                "a" * 64 + "  arrival.jsonl.gz"
            )
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                arrival.load()

    def test_altered_failure_record(self):
        self.rows[0]["failure"] = "synthetic"
        self.rows[0]["log_digest"] = "f" * 64
        with self.assertRaisesRegex(ValueError, "invalid failure record"):
            arrival.validate(self.rows)

    def test_no_evaluation_data(self):
        rows = [
            mock_row(s, i, a, failed=(i >= 12))
            for s, i, a in arrival.order()
            if s == "fixed"
        ]
        report = arrival.cohort("fixed", rows)
        self.assertEqual(report["held_out"], [])
        self.assertFalse(report["classifiers_fit"])
        self.assertEqual(report["paired"], {})
        self.assertEqual(report["measurements"], {})
