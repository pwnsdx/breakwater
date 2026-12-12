"""Validate the released traces and replay the block-level comparisons offline."""

import csv
import unittest
from unittest.mock import patch

from analysis import metrics, records, replay


class ValidationTests(unittest.TestCase):
    def test_inventory_and_corrupt_archive(self):
        records.check_files()
        with patch.object(records.Path, "read_bytes", return_value=b"changed"):
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                records.check_files()

    def test_reject_modified_payload_and_delivery(self):
        record = records.read("reference")[0]
        window = next(w for w in record["windows"] if w["clear"])
        window["clear"][0][1] *= -1
        with self.assertRaisesRegex(ValueError, "wrong schedule"):
            records.check_windows(record, 0)
        window["clear"][0][1] *= -1
        window["delay_ms"][0] = 0
        with self.assertRaisesRegex(ValueError, "incomplete delivery"):
            records.check_windows(record, 0)

    def test_reject_invalid_wire_events(self):
        for trace in ([[1, 100], [0, -100]], [[1800.001, -28]], [[1, 27]]):
            with (
                self.subTest(trace=trace),
                self.assertRaisesRegex(ValueError, "invalid outer"),
            ):
                records.trace_ok(trace, 1800)

    def test_reject_duplicate_and_missing_blocks(self):
        rows = records.read("reference")
        for changed, reason in (
            (rows + rows[:1], "duplicate block"),
            (rows[1:], "missing trial"),
        ):
            with patch.object(records, "read", return_value=changed):
                with self.assertRaisesRegex(ValueError, reason):
                    records.checked_study("reference", {})

    def test_reject_policy_substitution_between_studies(self):
        fingerprints = {}
        records.checked_study("reference", fingerprints)
        messages = records.read("messages")
        row = next(r for r in messages if r["arm"] == "paired")
        row["sha256"]["policies.json"] = "0" * 64
        with patch.object(records, "read", return_value=messages):
            with self.assertRaisesRegex(ValueError, "build changed"):
                records.checked_study("messages", fingerprints)

    def test_reject_inconsistent_calibration_and_failure_ledger(self):
        rows = records.read("short")
        after = {r["block"]: r for r in rows if r["build"] == "after"}
        with patch.object(records, "read", return_value=rows):
            for block, key, value in (
                (0, "lead", 0),
                (0, "preview", False),
                (0, "reserve", 6),
                (1, "reserve", 7),
                (1, "window", 3),
                (1, "prefill", 12),
            ):
                with (
                    self.subTest(block=block, key=key),
                    patch.dict(after[block]["calibration"], {key: value}),
                ):
                    with self.assertRaisesRegex(ValueError, "inconsistent calibration"):
                        records.checked_study("short", {})
            after[37]["failure"] = "different failure"
            with self.assertRaisesRegex(ValueError, "failure ledger"):
                records.checked_study("short", {})


class InferenceTests(unittest.TestCase):
    def test_nearest_rank_p95(self):
        self.assertEqual(metrics.p95(range(20, 0, -1)), 19)
        self.assertEqual(metrics.p95(range(1, 22)), 20)

    def test_ties_count_against_improvement(self):
        self.assertEqual(
            metrics.strict_wins([18, 19, 20, 20], margin=19),
            {"pairs": 4, "wins": 2, "ties": 1, "p": 11 / 16},
        )

    def test_threshold_uses_integer_microseconds(self):
        # Direct float subtraction gives 139.002 - 120.002 > 19.
        blocks = {
            "before": {
                i: {"down_ms": ms} for i, ms in enumerate((139.001, 139.002, 139.003))
            },
            "after": {i: {"down_ms": 120.002} for i in range(3)},
        }
        result = metrics.paired(blocks, [0, 1, 2], complete=False)
        self.assertEqual(result["reductions_ms"], [18.999, 19, 19.001])
        self.assertEqual(result["wins"], 1)

    def test_select_best_model_per_arm_after_stratified_resampling(self):
        # Three even and seven odd blocks. Within each stratum every draw
        # gives the same totals. The best model changes from 14 to 17 hits.
        ids = [2, 4, 6, 1, 3, 5, 7, 9, 11, 13]
        blocks = {
            "before": {i: {"hits": [0, 2, 0] if i % 2 else [4, 0, 0]} for i in ids},
            "after": {i: {"hits": [2, 0, 0] if i % 2 else [1, 1, 0]} for i in ids},
        }
        self.assertEqual(
            metrics.privacy_screen(blocks, ids),
            {"change_pp": 5, "upper_pp": 5, "below_margin": False},
        )


class PublishedStudyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.studies, csv_text = replay.studies()
        cls.blocks = list(csv.DictReader(csv_text.splitlines()))

    def test_held_out_blocks_exported_once_per_arm(self):
        expected = [
            (study, arm, i)
            for study in records.OFFSETS
            for arm in self.studies[study]["measurements"]
            for i in self.studies[study]["held_out"]
        ]
        self.assertCountEqual(
            [(r["study"], r["arm"], int(r["block"])) for r in self.blocks],
            expected,
        )
        for row in self.blocks:
            self.assertEqual(row["timing_correct"] == "", row["study"] == "reference")

    def test_reference_and_paired_policies(self):
        reference = self.studies["reference"]
        self.assertFalse(reference["failures"])
        policies = records.read("policy-index")
        self.assertCountEqual([p["block"] for p in policies], range(24))
        self.assertEqual(len({p["id"] for p in policies}), 24)
        self.assertEqual(len({p["source_id"] for p in policies}), 24)
        for policy in policies:
            self.assertAlmostEqual(policy["client_limit"], 0.7125)
            self.assertAlmostEqual(policy["server_limit"], 0.7125)

        summary = reference["measurements"]
        self.assertEqual(reference["held_out"], list(range(8, 24)))
        for arm in summary.values():
            self.assertEqual(arm["all"]["delivered"], 1536)
            self.assertEqual(arm["all"]["payload_bytes"], 585264)
        economy = summary["economy"]["all"]
        self.assertEqual(economy["outer_bytes"], 10964045)
        self.assertEqual(economy["latency_ms"]["both_burst"]["p95"], 281.453)
        self.assertEqual(economy["models"]["centroid"]["correct"], 24)
        self.assertEqual(economy["models"]["even_burst"]["total"], 64)
        self.assertEqual(economy["models"]["idle_active"]["total"], 96)

        tests = reference["tests"]
        self.assertFalse(reference["all_six"])
        self.assertEqual(tests["paired"]["correct"]["p"], 17 / 65536)
        self.assertTrue(tests["paired"]["correct"]["passed"])
        self.assertFalse(tests["paired"]["ratio"]["passed"])
        self.assertTrue(tests["mirror"]["ratio"]["passed"])
        self.assertFalse(tests["mirror"]["burst_ms"]["passed"])

    def test_message_accounting_and_cell_bound(self):
        costs = self.studies["messages"]
        self.assertEqual({v["delivered"] for v in costs.values()}, {4320})
        self.assertEqual(costs["economy"]["total_max"], 608690)
        self.assertEqual(costs["paired"]["minimum_large"], 796)
        groups, _, _ = records.checked_study("messages", {})
        row = groups["paired"][0]
        row["outer"][row["active"]] = [[0, 1340]] * 539
        with self.assertRaisesRegex(ValueError, "cell count"):
            metrics.message_cost(groups)

    def test_complete_comparisons(self):
        for study, wins, median, upper_hits in (
            ("aggregate", 29, 53.4935, 4),
            ("both", 24, 65.9585, 10),
        ):
            with self.subTest(study=study):
                trial = self.studies[study]
                self.assertFalse(trial["failures"])
                self.assertEqual(trial["held_out"], list(range(12, 48)))
                self.assertTrue(trial["pooled_screen_passed"])
                result = trial["paired"]["all"]
                self.assertEqual(result["sign"]["wins"], wins)
                self.assertEqual(result["median_reduction_ms"], median)
                self.assertEqual(result["privacy"]["upper_pp"], 100 * upper_hits / 216)

    def test_timeout_removes_both_members_and_suppresses_inference(self):
        short = self.studies["short"]
        self.assertEqual(short["preview_enabled"], {"16": 24, "32": 0})
        self.assertEqual(short["failures"], [["after", 37, "cover timeout"]])
        self.assertEqual(short["completed"], 95)
        self.assertEqual(short["held_out"], [i for i in range(12, 48) if i != 37])
        summary = short["measurements"]
        for arm in ("before", "after"):
            self.assertEqual(summary[arm]["32"]["sessions"], 17)
            self.assertEqual(summary[arm]["16"]["sessions"], 18)
            self.assertEqual(short["exploratory_385ms"][arm]["total"], 140)
        self.assertEqual(short["paired"]["all"]["wins"], 21)
        self.assertNotIn("pooled_screen_passed", short)
        for result in short["paired"].values():
            self.assertNotIn("sign", result)
            self.assertNotIn("privacy", result)
