import json
import unittest

from analysis.appendix import (
    _integration,
    _pilots,
    _policy_index,
    _prototype,
    appendix,
)
from analysis.records import read


class AppendixTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = appendix()

    def test_strict_json_round_trip(self):
        self.assertEqual(
            self.report, json.loads(json.dumps(self.report, allow_nan=False))
        )

    def test_integration_outcomes(self):
        section = self.report["integration"]
        self.assertEqual(section["attempted"], 35)
        self.assertEqual(section["completed"], 31)
        self.assertEqual(section["tcp_trials"], 23)
        self.assertEqual(section["delivered"], {"download": 899, "upload": 806})
        self.assertEqual(
            section["failure_reasons"], {"admission rejected": 3, "cover timeout": 1}
        )
        self.assertEqual(section["failed"], len(section["failures"]))
        self.assertEqual(len(section["outcomes"]), 31)
        for failure in section["failures"]:
            self.assertNotIn(failure["trial"], section["outcomes"])

    def test_pilots_keep_failures_out_of_delivery_counts(self):
        section = self.report["pilots"]
        self.assertEqual(section["attempted"], 69)
        self.assertEqual(section["completed"], 66)
        self.assertEqual(section["failed"], 3)
        self.assertEqual(
            section["failure_reasons"], {"route loss": 1, "cover timeout": 2}
        )
        self.assertEqual(section["delivered"], 66 * 4 * 24)
        self.assertEqual(section["completed_by_arm"]["economy"], 62)

    def test_prototype_settlement_and_overload(self):
        section = self.report["prototype"]
        self.assertEqual(section["trials"], 34)
        light = section["settled_light"]
        self.assertEqual(light["trials"], 18)
        self.assertEqual(light["estimate_bytes_histogram"], {"133172": 16, "133246": 2})
        self.assertEqual(light["record_bytes_histogram"], {"132096": 16, "132170": 2})
        self.assertEqual(light["bins"], 1728)
        self.assertEqual(
            light["packets_per_bin_histogram"], {"0": 4, "1": 1720, "2": 4}
        )
        overload = section["overload"]
        self.assertEqual(overload["settled"]["median_delay_ms"], 744.88)
        self.assertEqual(overload["repeat"]["median_delay_ms"], 750.51)

    def test_prototype_window_boundaries_and_direction(self):
        row = next(r for r in read("prototype") if r["mode"] == "settled")
        row["trace"] = [[0, 1128], [29.9, 1128], [30, 1128], [31, -1128], [32, 128]]
        row["full_trace"] = [[-1, 129], *row["trace"], [2880, 1128]]
        light = _prototype([row])["settled_light"]
        # Four 1024-byte contributions plus 25 bytes before the window.
        self.assertEqual(light["estimate_bytes_histogram"], {"4121": 1})
        self.assertEqual(light["packets_per_bin_histogram"], {"0": 94, "1": 1, "2": 1})

    def test_distinct_policies_and_budget_ranges(self):
        policies = self.report["policy_index"]
        self.assertEqual(policies["count"], 24)
        self.assertEqual(policies["client"]["zero_budgets"], 1)
        self.assertEqual(policies["client"]["max_budget"], 1497)
        self.assertEqual(policies["server"]["min_budget"], 807)
        self.assertEqual(policies["server"]["max_budget"], 2249)
        self.assertAlmostEqual(policies["server"]["limit"], 0.7125)

    def test_matched_diagnostics_are_pooled_separately(self):
        diagnostics = self.report["diagnostics"]
        self.assertEqual(len(diagnostics["history"]), 46)
        self.assertEqual(diagnostics["all"]["total"], 46 * 27)
        self.assertEqual(diagnostics["all"]["correct"], 492)
        self.assertEqual(len(diagnostics["matching"]), 4)
        for name, result in diagnostics["matching"].items():
            rounds = [diagnostics["history"][f"match{i}-{name}"] for i in (1, 2)]
            self.assertEqual(result["correct"], sum(r["correct"] for r in rounds))
            self.assertEqual(result["total"], 54)
        self.assertEqual(
            diagnostics["matching"]["padded-current"]["burst_p95_ms"], 406.658
        )

    def test_inconsistent_records_are_rejected(self):
        policies = read("policy-index")
        policies[0]["id"] = policies[1]["id"]
        with self.assertRaisesRegex(ValueError, "duplicate policy"):
            _policy_index(policies)
        pilot = next(r for r in read("pilots") if "windows" in r)
        next(w for w in pilot["windows"] if w["delay_ms"])["delay_ms"].pop()
        with self.assertRaisesRegex(ValueError, "incomplete window"):
            _pilots([pilot])
        trial = next(r for r in read("integration") if "metrics" in r)
        trial["metrics"]["download"]["median_ms"] += 1
        with self.assertRaisesRegex(ValueError, "integration latencies"):
            _integration([trial])


if __name__ == "__main__":
    unittest.main()
