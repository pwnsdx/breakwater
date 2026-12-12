"""Regression checks for the dependency experiment and its matched denominators."""

from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from analysis import interactive as lab
from analysis.research import idle_rates


class InteractionTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = lab.load()
        cls.results = lab.run()

    def test_schedule_and_digests(self):
        self.assertEqual(len(self.rows), 112)
        self.assertEqual(len(set(lab.order())), 112)
        for row in self.rows:
            if row["arm"] == "paired" and "windows" in row:
                self.assertEqual(row["policy_block"], row["block"])
        self.assertEqual(self.results["primary"]["attempted"], 96)
        self.assertEqual(self.results["stress"]["attempted"], 16)

    def test_reference_not_overwritten_by_differences(self):
        result = self.results["primary"]["all"]
        self.assertIn("serial", result["economy_differences"])
        self.assertIn("parallel", result["economy_differences"])
        for arm in lab.ARMS:
            summary = result[arm]
            n = len(result["blocks"])
            self.assertEqual(summary["sessions"], n)
            self.assertEqual(summary["three_way"]["total"], 3 * n)
            self.assertEqual(summary["active"]["total"], 2 * n)
            self.assertEqual(
                summary["serial"]["p95_ms"], max(summary["serial"]["per_session_ms"])
            )
            self.assertEqual(set(summary["three_way"]["confusion"]), set(lab.LABELS))
        self.assertNotIn("three_way", self.results["stress"]["all"]["after"])

    def test_ledger_and_missing_stress_pairs(self):
        main = self.results["primary"]
        self.assertEqual(main["verified_messages"], 2304)
        self.assertEqual(main["preview_enabled"], {"16": 12})
        self.assertEqual(main["all"]["blocks"], list(range(8, 24)))
        self.assertEqual(main["16"]["economy_differences"]["serial"]["earlier"], 8)
        self.assertEqual(main["all"]["after"]["three_way"]["correct"], 12)
        stress = self.results["stress"]
        self.assertEqual(stress["completed"], {"before": 3, "after": 8})
        self.assertEqual(stress["preview_enabled"], {})
        self.assertEqual(stress["80"], {"blocks": []})
        self.assertEqual(stress["48"]["blocks"], [24, 26, 30])
        self.assertEqual([x["block"] for x in stress["failures"]], [25, 27, 28, 29, 31])

    def test_dependency_enforced(self):
        row = next(r for r in self.rows if "windows" in r)
        w = deepcopy(next(w for w in row["windows"] if w["label"] == "serial"))
        # Make the preceding response arrive after the next request.
        w["events"][2][-1] = w["events"][3][2] + 1
        with self.assertRaisesRegex(ValueError, "causality violation"):
            lab.check_exchange(w, lab.plan(row["block"])[1])

    def test_exclude_incomplete_match(self):
        rows = deepcopy(self.rows)
        row = next(r for r in rows if r["block"] == 9 and r["arm"] == "openvpn")
        row.pop("windows")
        row["failure"] = "unit test"
        with patch.object(lab, "load", return_value=rows):
            primary = lab.run()["primary"]
        self.assertNotIn(9, primary["all"]["blocks"])
        for arm in lab.ARMS:
            self.assertEqual(
                primary["all"][arm]["sessions"], len(primary["all"]["blocks"])
            )
        self.assertTrue(all(i >= 8 for i in primary["all"]["blocks"]))

    def test_window_rate_units(self):
        self.assertEqual(
            {k: round(v, 1) for k, v in idle_rates().items()},
            {"idle": 232.7, "even": 232.3, "burst": 233.0},
        )
