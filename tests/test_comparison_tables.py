"""Keep the two README arm comparisons aligned with the published replays."""

import json
import unittest

from analysis.records import ROOT, ARMS


class ComparisonTables(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lines = (ROOT / "README.md").read_text().replace("**", "").splitlines()

    def expect_row(self, title, values):
        row = "| " + " | ".join([title, *values]) + " |"
        self.assertIn(row, self.lines)

    def test_reference_table(self):
        data = json.loads((ROOT / "results/summary.json").read_bytes())["reference"][
            "measurements"
        ]
        rows = [data[arm]["all"] for arm in ARMS]
        self.expect_row(
            "Correct activity labels out of 96",
            [str(r["models"]["centroid"]["correct"]) for r in rows],
        )
        self.expect_row(
            "Correct even vs. burst labels out of 64",
            [str(r["models"]["even_burst"]["correct"]) for r in rows],
        )
        self.expect_row(
            "Outer bytes per payload byte", [f"{r['ratio']:.2f}" for r in rows]
        )
        self.expect_row(
            "Estimated outer traffic (MB/h)", [f"{r['mb_hour']:.1f}" for r in rows]
        )
        self.expect_row(
            "Burst delivery p95, both directions (ms)",
            [f"{r['latency_ms']['both_burst']['p95']:.1f}" for r in rows],
        )

    def test_dependency_table(self):
        data = json.loads((ROOT / "results/research.json").read_bytes())["interactive"][
            "primary"
        ]["all"]
        for arm, label in [
            ("before", "Breakwater before read-ahead"),
            ("after", "Breakwater revised"),
            ("paired", "DAITA lab · Paired"),
            ("openvpn", "Stock OpenVPN"),
        ]:
            row = data[arm]
            self.assertEqual(row["three_way"]["total"], 48)
            self.expect_row(
                label,
                [
                    str(row["three_way"]["correct"]),
                    f"{row['serial']['median_ms']:,.1f} ms",
                    f"{row['parallel']['median_ms']:,.1f} ms",
                    f"{row['mb_hour']:.1f}",
                ],
            )
