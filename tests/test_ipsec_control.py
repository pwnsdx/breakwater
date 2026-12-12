"""Offline checks for the matched entry padding control."""

import gzip
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from analysis import ipsec, ipsec_control as control, records

BUILDS = {k: sha256(k.encode()).hexdigest() for k in ipsec.BUILDS}


def trial(i, arm, failed=False):
    row = dict(block=i, arm=arm, link_ms=16, jitter_ms=2)
    if failed:
        return dict(row, failure="interrupted", log_digest="f" * 64)
    size = {"hybrid": 300, "economy": 500, "plain": 200}[arm]
    return dict(
        row,
        source="a" * 64,
        sha256=BUILDS.copy(),
        dummy=0,
        read_ahead=(i != 0),
        gateway={"in": 7, "out": 8, "proto_errors": 0} if arm == "hybrid" else None,
        windows=[
            dict(
                label=label,
                clear=clear,
                delay_ms=[20] * len(clear),
                outer=[[10, -size], [40, 100]],
            )
            for label, clear in records.schedule(i, 8000)
        ],
    )


class ControlTests(unittest.TestCase):
    def setUp(self):
        main = patch.object(
            ipsec, "load", return_value=[{"sha256": BUILDS, "windows": []}]
        )
        main.start()
        self.addCleanup(main.stop)
        self.rows = [trial(*key) for key in control.order()]

    def test_cost_direction_and_matches(self):
        control.validate(self.rows)
        with patch.object(control, "load", return_value=self.rows):
            report = control.run()
        self.assertEqual(report["attempted"], 36)
        self.assertEqual(report["matched"], list(range(12)))
        self.assertEqual(report["verified_datagrams"], 36 * 96)
        stats = report["measurements"]["economy"]
        self.assertNotIn("models", stats)
        self.assertEqual(stats["mb_hour"], 1.2)
        self.assertEqual(stats["mb_hour_by_label"]["idle"], 1.2)
        self.assertEqual(stats["traffic"]["up"]["mb_hour"], 1.0)
        down = stats["traffic"]["down"]
        self.assertEqual(down["mb_hour"], 0.2)
        self.assertEqual(down["bytes"], 7200)
        self.assertAlmostEqual(down["packets_per_second"], 6 / 10.8)
        self.assertEqual(stats["latency_ms"]["up_burst"]["n"], 12 * 24)
        self.assertEqual(
            report["exploratory_diagnostics"]["plain"]["read_ahead_disabled"], [0]
        )
        paired = report["paired"]
        self.assertEqual(
            paired["hybrid_vs_economy"]["outer_bytes"]["reductions"], [1200] * 12
        )
        self.assertEqual(paired["hybrid_vs_plain"]["outer_bytes"]["losses"], 12)
        self.assertEqual(
            paired["plain_vs_economy"]["outer_bytes"]["median_reduction"], 1800
        )
        json.dumps(report, allow_nan=False)

    def test_no_replacement_for_failed_sessions(self):
        for count in (1, 12):
            rows = [
                trial(i, a, failed=(a == "plain" and i < count))
                for i, a in control.order()
            ]
            control.validate(rows)
            report = control.cohort(rows)
            self.assertEqual(len(report["failures"]), count)
            self.assertEqual(report["matched"], list(range(count, 12)))
            self.assertEqual(report["completed"]["plain"], 12 - count)
            self.assertEqual(report["verified_by_arm"]["hybrid"], 12 * 96)
            if count == 12:
                self.assertEqual(report["paired"], {})
                self.assertEqual(report["measurements"], {})
            else:
                self.assertEqual(report["measurements"]["hybrid"]["sessions"], 11)

    def test_requires_full_schedule_and_shuffled_order(self):
        self.assertEqual(
            [r["arm"] for r in self.rows[:3]], ["plain", "hybrid", "economy"]
        )
        with self.assertRaises(ValueError):
            control.validate(self.rows[:-1])
        with self.assertRaises(ValueError):
            control.validate(self.rows[::-1])
        active = next(w for w in self.rows[0]["windows"] if w["clear"])
        active["clear"][0] = (0, -42)
        with self.assertRaisesRegex(ValueError, "wrong schedule"):
            control.validate(self.rows)

    def test_build_and_diagnostics_validation(self):
        for index, changes in (
            (0, {"sha256": {**BUILDS, "shape": "a" * 64}}),
            (0, {"dummy": 1}),
            (1, {"gateway": None}),
            (1, {"gateway": {"in": 0, "out": 2, "proto_errors": 0}}),
            (2, {"gateway": self.rows[1]["gateway"]}),
            (0, {"read_ahead": 1}),
            (2, {"failure": "unexpected"}),
            (2, {"link_ms": 32}),
        ):
            with self.subTest(changes=changes):
                rows = self.rows.copy()
                rows[index] = {**rows[index], **changes}
                with self.assertRaises(ValueError):
                    control.validate(rows)

    def test_replay_checks_dataset_digest(self):
        with TemporaryDirectory() as work:
            path = Path(work) / "ipsec-control.jsonl.gz"
            blob = gzip.compress(b"\n".join(json.dumps(r).encode() for r in self.rows))
            path.write_bytes(blob)
            path.with_name("ipsec-control.sha256").write_text(
                f"{sha256(blob).hexdigest()}  {path.name}\n"
            )
            with patch.object(control, "DATA", path):
                self.assertEqual(len(control.load()), 36)
                path.write_bytes(b"corrupt")
                with self.assertRaisesRegex(ValueError, "checksum"):
                    control.load()
