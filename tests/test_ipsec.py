"""Synthetic measurements for the fixed, five-arm IPsec comparison."""

import gzip
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from analysis import ipsec, records


def mock_row(i, arm, *, failed=False):
    row = dict(arm=arm, block=i, link_ms=16, jitter_ms=2)
    if failed:
        return dict(row, failure="interrupted", log_digest="f" * 64)
    row.update(
        dummy=17 if arm == "clock" else 0,
        gateway=None
        if arm == "economy"
        else {"in": 50, "out": 60, "proto_errors": 17 if arm == "clock" else 0},
        read_ahead=True if arm in ("hybrid", "economy") else None,
        source="c" * 64,
        sha256={k: sha256(k.encode()).hexdigest() for k in ipsec.BUILDS},
        windows=[],
    )
    for label, clear in records.schedule(i, 7000):
        # The clock has a constant upload trace, but its downloads still
        # identify all three labels. Hybrid has the opposite signature.
        size = {"idle": 100, "even": 300, "burst": 600}[label]
        up = 400 if arm == "clock" else size
        down = 400 if arm == "hybrid" else size
        row["windows"].append(
            dict(
                label=label,
                clear=clear,
                delay_ms=[
                    (80 if arm == "hybrid" else 100) if n < 0 else 34 for _, n in clear
                ],
                outer=[[5, -up], [10, down]],
            )
        )
    return row


class IPsecTests(unittest.TestCase):
    def setUp(self):
        self.rows = [mock_row(*key) for key in ipsec.order()]

    def test_native_download_alignment_and_empty_windows(self):
        sample = {
            0: {
                "windows": [
                    {
                        "clear": [[1, -210], [2, 620], [3, 145]],
                        "outer": [[0, -712], [1, 236], [2, 712]],
                    },
                    {"clear": [], "outer": [[1, -712]]},
                    {"clear": [[1, 620]], "outer": [[3, 708]]},
                ]
            }
        }
        self.assertEqual(
            ipsec._native_lengths(sample), dict(windows=3, matching_download_sizes=2)
        )

    def test_paired_statistics_and_directional_predictions(self):
        ipsec.validate(self.rows)
        with patch.object(ipsec, "load", return_value=self.rows):
            report = ipsec.run()
        self.assertEqual(report["attempted"], 120)
        self.assertEqual(report["verified_datagrams"], 120 * 96)
        self.assertEqual(report["training"], list(range(8)))
        self.assertEqual(report["held_out"], list(range(8, 24)))
        self.assertTrue(report["classifiers_fit"])
        clock = report["measurements"]["clock"]
        self.assertEqual(clock["session_dummy_sends"], 17 * 16)
        self.assertEqual(clock["traffic"]["up"]["distinct_sizes"], 1)
        self.assertEqual(clock["traffic"]["down"]["distinct_sizes"], 3)
        self.assertEqual(clock["traffic"]["up"]["modal_packets"], 96)
        self.assertEqual(clock["traffic"]["down"]["modal_bytes"], 100)
        self.assertEqual(clock["traffic"]["up"]["bytes"], 400 * 96)
        self.assertEqual(
            clock["outer_bytes"],
            clock["traffic"]["up"]["bytes"] + clock["traffic"]["down"]["bytes"],
        )
        self.assertEqual(
            clock["mb_hour_by_label"], {"idle": 1.0, "even": 1.4, "burst": 2.0}
        )
        self.assertAlmostEqual(clock["mb_hour"], 4.4 / 3)
        self.assertEqual(
            clock["latency_ms"]["down_burst"], dict(n=384, median=34, p95=34)
        )
        self.assertEqual(clock["models"]["centroid"]["correct"], 96)
        self.assertEqual(clock["models"]["upload_centroid"]["correct"], 32)
        self.assertEqual(clock["models"]["download_centroid"]["correct"], 96)
        hybrid = report["measurements"]["hybrid"]
        self.assertEqual(hybrid["models"]["upload_centroid"]["correct"], 96)
        self.assertEqual(hybrid["models"]["download_centroid"]["correct"], 32)
        for key in (
            "knn3",
            "window_forest",
            "rank_forest",
            "timing_centroid",
            "idle_active",
        ):
            self.assertEqual(hybrid["models"][key]["total"], 96)
        self.assertEqual(hybrid["models"]["even_burst"]["total"], 64)
        self.assertEqual(len(report["paired"]), 5)
        paired = report["paired"]["hybrid_vs_economy"]
        self.assertEqual(paired["up_burst_p95_ms"]["reductions"], [20] * 16)
        self.assertEqual(paired["down_burst_p95_ms"]["ties"], 16)
        self.assertEqual(paired["outer_bytes"]["losses"], 16)
        self.assertEqual(paired["download_centroid_correct"]["median_reduction"], 4)
        self.assertEqual(
            report["paired"]["clock_vs_stock"]["upload_centroid_correct"]["wins"], 16
        )
        json.dumps(report, allow_nan=False)

    def test_startup_sensitivity_does_not_change_the_matching_or_fit(self):
        for row in self.rows:
            if row["arm"] == "hybrid" and row["block"] == 15:
                row["read_ahead"] = False
        report = ipsec.cohort(self.rows)
        self.assertIn(15, report["held_out"])
        subset = report["exploratory_both_enabled"]
        self.assertNotIn(15, subset["blocks"])
        self.assertEqual(subset["down_burst_ms"]["economy"]["n"], 15 * 24)
        self.assertEqual(
            report["measurements"]["economy"]["models"]["centroid"]["total"], 16 * 6
        )

    def test_missing_training_block_does_not_move_the_split(self):
        rows = [
            mock_row(i, a, failed=(a == "hybrid" and i in {7, 15}))
            for i, a in ipsec.order()
        ]
        ipsec.validate(rows)
        report = ipsec.cohort(rows)
        self.assertEqual(report["completed"]["hybrid"], 22)
        self.assertEqual(report["verified_datagrams"], 118 * 96)
        self.assertEqual(len(report["failures"]), 2)
        self.assertEqual(report["training"], list(range(7)))
        self.assertFalse(report["classifiers_fit"])
        self.assertNotIn(15, report["held_out"])
        for arm in ipsec.ARMS:
            stats = report["measurements"][arm]
            self.assertEqual(stats["sessions"], 15)
            self.assertEqual(stats["models"], {})
        self.assertNotIn("centroid_correct", report["paired"]["padded_vs_stock"])

    def test_one_missing_test_session_keeps_the_training_set(self):
        rows = [
            mock_row(i, a, failed=(a == "clock" and i == 12)) for i, a in ipsec.order()
        ]
        ipsec.validate(rows)
        report = ipsec.cohort(rows)
        self.assertTrue(report["classifiers_fit"])
        self.assertEqual(report["held_out"], [i for i in range(8, 24) if i != 12])
        self.assertEqual(report["verified_by_arm"]["stock"], 24 * 96)
        for stats in report["measurements"].values():
            self.assertEqual(stats["models"]["centroid"]["total"], 90)
            self.assertEqual(stats["delivered"], 15 * 96)
        self.assertEqual(
            report["paired"]["clock_vs_stock"]["upload_centroid_correct"]["wins"], 15
        )

    def test_no_test_matches(self):
        rows = [
            mock_row(i, a, failed=(a == "clock" and i >= 8)) for i, a in ipsec.order()
        ]
        ipsec.validate(rows)
        report = ipsec.cohort(rows)
        self.assertEqual(report["held_out"], [])
        self.assertFalse(report["classifiers_fit"])
        self.assertEqual(report["measurements"], {})
        self.assertEqual(report["paired"], {})

    def test_no_missing_or_reordered_session(self):
        self.assertEqual(
            [r["arm"] for r in self.rows[:5]],
            ["hybrid", "economy", "stock", "padded", "clock"],
        )
        with self.assertRaises(ValueError):
            ipsec.validate(self.rows[:-1])
        self.rows[0], self.rows[1] = self.rows[1], self.rows[0]
        with self.assertRaisesRegex(ValueError, "arm order"):
            ipsec.validate(self.rows)

    def test_reject_conflicting_measurement_and_failure(self):
        self.rows[0].update(failure="timeout", log_digest="a" * 64)
        with self.assertRaisesRegex(ValueError, "failure record"):
            ipsec.validate(self.rows)

    def test_reject_changes_to_builds_or_link(self):
        self.rows[1]["sha256"]["shape"] = "e" * 64
        with self.assertRaisesRegex(ValueError, "build changed"):
            ipsec.validate(self.rows)
        self.rows[0]["sha256"].pop("openvpn")
        with self.assertRaisesRegex(ValueError, "build identifiers"):
            ipsec.validate(self.rows)
        self.rows[0]["link_ms"] = 32
        with self.assertRaisesRegex(ValueError, "unexpected link"):
            ipsec.validate(self.rows)

    def test_clock_sends_are_whole_counts_on_one_arm(self):
        for arm, value in (
            ("clock", 0),
            ("hybrid", 1),
            ("stock", False),
            ("clock", -3),
        ):
            row = next(r for r in self.rows if r["arm"] == arm)
            original = row["dummy"]
            row["dummy"] = value
            with self.assertRaisesRegex(ValueError, "dummy count"):
                ipsec.validate(self.rows)
            row["dummy"] = original

    def test_exploratory_counters_include_training_and_unmatched_sessions(self):
        rows = [
            mock_row(i, a, failed=(a == "hybrid" and i == 2)) for i, a in ipsec.order()
        ]
        by_key = {(r["arm"], r["block"]): r for r in rows}
        by_key["clock", 2]["gateway"]["proto_errors"] = 16
        by_key["clock", 8]["gateway"]["proto_errors"] = 18
        by_key["padded", 3]["gateway"]["proto_errors"] = 1
        by_key["hybrid", 4]["read_ahead"] = False
        by_key["economy", 17]["read_ahead"] = False
        ipsec.validate(rows)
        report = ipsec.cohort(rows)
        diag = report["exploratory_diagnostics"]
        self.assertEqual(diag["clock"]["session_dummy_sends"], 17 * 24)
        self.assertEqual(
            diag["clock"]["gateway"],
            {"in": 50 * 24, "out": 60 * 24, "proto_errors": 17 * 24},
        )
        self.assertEqual(diag["clock"]["proto_error_mismatch_blocks"], [2, 8])
        self.assertEqual(diag["padded"]["proto_error_mismatch_blocks"], [3])
        self.assertEqual(diag["hybrid"]["sessions"], 23)
        self.assertEqual(diag["hybrid"]["read_ahead_disabled"], [4])
        self.assertEqual(diag["stock"]["read_ahead_disabled"], [])
        self.assertEqual(diag["economy"]["read_ahead_disabled"], [17])
        self.assertIsNone(diag["economy"]["gateway"])

    def test_reject_invalid_gateway_and_read_ahead_records(self):
        by_arm = {r["arm"]: r for r in self.rows[:5]}
        valid = by_arm["stock"]["gateway"]
        for arm, field, value in (
            ("stock", "gateway", None),
            ("economy", "gateway", valid),
            ("padded", "gateway", {**valid, "other": 1}),
            ("clock", "gateway", {**valid, "proto_errors": -1}),
            ("hybrid", "gateway", {**valid, "in": 0}),
            ("hybrid", "gateway", {**valid, "out": True}),
            ("stock", "read_ahead", False),
            ("hybrid", "read_ahead", 0),
            ("economy", "read_ahead", None),
        ):
            with self.subTest(arm=arm, field=field, value=value):
                original = by_arm[arm][field]
                by_arm[arm][field] = value
                with self.assertRaisesRegex(ValueError, "gateway|read-ahead"):
                    ipsec.validate(self.rows)
                by_arm[arm][field] = original

    def test_reject_altered_workload_and_single_direction(self):
        for w in self.rows[0]["windows"]:
            w["outer"].pop()
        with self.assertRaisesRegex(ValueError, "lacks one direction"):
            ipsec.validate(self.rows)
        active = next(w for w in self.rows[0]["windows"] if w["clear"])
        active["clear"][0] = (0, -4)
        with self.assertRaisesRegex(ValueError, "wrong schedule"):
            ipsec.validate(self.rows)

    def test_checksum_enforced_before_decompression(self):
        with TemporaryDirectory() as work:
            path = Path(work) / "ipsec.jsonl.gz"
            blob = gzip.compress(b"\n".join(json.dumps(r).encode() for r in self.rows))
            path.write_bytes(blob)
            path.with_name("ipsec.sha256").write_text(
                f"{sha256(blob).hexdigest()}  {path.name}\n"
            )
            with patch.object(ipsec, "DATA", path):
                self.assertEqual(len(ipsec.load()), 120)
                path.write_bytes(b"bad")
                with self.assertRaisesRegex(ValueError, "checksum"):
                    ipsec.load()
