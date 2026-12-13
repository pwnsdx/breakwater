"""Quick checks on the responsive adapter study. Full replays live in the Makefile."""

import csv
import gzip
from hashlib import sha256
import json
import sys
from types import SimpleNamespace
import unittest

from analysis import observers
from analysis.records import ROOT

STUDY = ROOT / "research" / "responsive"
sys.path.insert(0, str(STUDY))
try:
    import audit
    import blocks
    import budget
    import clock
    import comparison
    import composition
    import demand
    import drift
    import duplex
    import durability
    import encoder
    import flight
    import footprint
    import foreground
    import fraction
    import frontier
    import inflight
    import interactive
    import live_access
    import live_losses
    import live_tls
    import longview
    import losses
    import pages
    import period_trial
    import periods
    import pressure
    import pulse
    import reorder
    import report
    import rotation
    import sensitivity
    import sites
    import stock
    import transitions
    import tuning
    import verification
finally:
    sys.path.pop(0)


def saved(name):
    return json.loads((STUDY / f"{name}.json").read_bytes())


class WindowTests(unittest.TestCase):
    def test_virtual_demand_uses_the_control_clock_for_the_offers(self):
        self.assertEqual(demand.period(104), 12)
        self.assertEqual(demand.period(104, "same31"), 12)
        self.assertEqual(demand.period(104, "map31"), 8)
        plan = list(demand.events(104, 512, 6, 62, False))
        self.assertEqual(len(plan), 2 * (10800 * 1107 * 62 // (100 * 12 * 566)))
        self.assertEqual(plan[:12], [(0, -512), (0, 512)] * 6)
        self.assertEqual(list(demand.events(104, 512, 6, 62, True)),
                         [(t, n) for t, n in plan if t < 3900 or 6010 <= t < 7475 or 8740 <= t < 9760])

    def test_clock_counters_exclude_first_partial_second(self):
        def epoch(second, tick, count, slip):
            return [second, tick, count] + [0] * 18 + [slip]
        sample = [epoch(1, 38, 0, 0), epoch(2, 6, 2, 8000), epoch(3, 6, 125, 250)]
        result = encoder.meter(sample)
        self.assertEqual(result["mean_gap_ms"], 8)
        self.assertEqual(result["sends"], 125)
        with self.assertRaises(ValueError):
            encoder.meter(sample + [epoch(4, 8, 120, 40)])

    def test_loss_fixture_counts_only_full_frames_on_the_chosen_leg(self):
        source = SimpleNamespace(udp=SimpleNamespace(), client=("127.0.0.1", 5001))
        link = live_losses.Erasures(source, 2501, (77, 3, "up", 2, 500, 140, 2))
        link.origin = 10

        def packet(t, size=1220, sender=source.client):
            source.udp.recvfrom = lambda _: (bytes(size), sender)
            link.enqueue(t)

        packet(10.49)  # early
        packet(10.51, 68)  # ACK only
        packet(10.52, sender=live_losses.live.SERVER)
        packet(10.53)  # removed
        packet(10.54)
        packet(10.55, 1219)  # short
        packet(10.56)  # removed
        packet(10.57)
        self.assertEqual(link.erased, [530, 560])
        self.assertEqual([len(q) for q in link.queues], [5, 1])

    def test_completion_and_missing_predictions_have_different_denominators(self):
        labels = ("idle", "active")
        # A missing idle trial contributes half as much as the only active one.
        self.assertEqual(sensitivity.bounds([[1, 0], [0, 0]], [2, 1]), [25, 100])
        self.assertEqual(sensitivity.bounds([[1, 1], [1, 0]], [2, 1]), [25, 25])
        truth = {0: "idle", 1: "active", 2: "active", 3: "idle", 4: "active"}
        pred = sensitivity.only_completion([0, 1, 2], [3, 4], labels, truth, {1, 4})
        self.assertEqual(pred["balanced_percent"], 100)
        self.assertEqual(pred["predict_if_stopped"], "active")
        # Holdout labels must not enter the decision.
        truth[3], truth[4] = truth[4], truth[3]
        self.assertEqual(sensitivity.only_completion([0, 1, 2], [3, 4], labels,
                                                      truth, {1, 4})["balanced_percent"], 0)

    def test_incomplete_or_impossible_loss_schedules(self):
        with (STUDY / "losses.csv").open(encoding="ascii") as f:
            row = next(r for r in csv.DictReader(f) if r["outcome"] == "complete" and int(r["planned"]) > 1)
        losses.validate(row)
        for change in ({"verified": "1"}, {"erased_ms": "3 2"}, {"period_ms": "11"},
                       {"outcome": "timeout"}, {"repairs": "1"}, {"erased_ms": ""}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                losses.validate({**row, **change})

    def test_exact_stream_positions_match_the_rust_packer(self):
        examples = ROOT / "rust" / "core" / "examples"
        for name, width, periods in (("capacity", 912, (38,)),
                                     ("capacity-responsive", 1152, (*clock.SELECT, 38))):
            with (examples / (name + ".csv")).open() as stream:
                data = list(csv.DictReader(stream))
            first = width - 45 - 26
            sizes = (64, 256, 512, first, first + 1, 1200, 1280)
            self.assertCountEqual([(int(r.get("period_ms", 38)), int(r["ipv4_bytes"])) for r in data],
                                  [(t, size) for t in periods for size in sizes])
            for record in data:
                def end(i):
                    return (i + 1) * length + 45 * (1 + i * length // (width - 45))
                length = int(record["ipv4_bytes"]) + 26
                period = int(record.get("period_ms", 38))
                self.assertEqual(int(record["first_record_slots"]), (end(0) + width - 1) // width)
                total = int(record["completed_records"])
                self.assertLessEqual(end(total - 1), 120_000 * width)
                self.assertGreater(end(total), 120_000 * width)
                for field, headers in (("ip_kbps", 26), ("udp_payload_kbps", 54)):
                    rate = 8 * (length - headers) * total / (120_000 * period)
                    self.assertAlmostEqual(float(record[field]), rate, delta=0.000501)

    def test_asymmetric_legs_charge_full_packets_and_ack_bytes_once(self):
        peer = live_access.live.SERVER
        frames = iter([(bytes(1220), "up"), (bytes(68), "up"), (bytes(1220), peer)])
        lab = SimpleNamespace(client="up", udp=SimpleNamespace(recvfrom=lambda size: next(frames)))
        link = live_access.SerializedLink(lab, 1, (90, 5))
        link.rng = SimpleNamespace(random=lambda: 0.0)
        for _ in range(3):
            link.enqueue(0)
        up, down = link.queues
        self.assertAlmostEqual(up[0][0], 0.045 + 1248 * 0.008 / 350)
        self.assertAlmostEqual(up[1][0], up[0][0] + 96 * 0.008 / 350)
        self.assertAlmostEqual(down[0][0], 0.045 + 1248 * 0.008 / 2400)
        self.assertEqual(link.trace, [(0, -1248), (0, -96)])
        self.assertEqual(set(live_access.RATES), set(stock.LINKS))

    def test_release_uses_fresh_sessions_and_balanced_paths(self):
        used = set()
        for corpus in (*stock.VERIFICATION.values(), stock.DIRECTION, *stock.BUDGET.values(),
                       *stock.RELEASE.values(), stock.RELEASE_DIRECTION, *stock.LONG_VIEW.values()):
            ids = set(range(corpus.start, corpus.stop))
            self.assertTrue(used.isdisjoint(ids))
            self.assertEqual(corpus.split - corpus.start, corpus.stop - corpus.split)
            self.assertEqual((corpus.split - corpus.start) % len(stock.LINKS), 0)
            used.update(ids)
        for corpus, tasks in [(stock.RELEASE["release-tls"], stock.TASKS),
                              (stock.RELEASE_DIRECTION, stock.TRANSFERS)]:
            for key in range(corpus.start, corpus.stop):
                self.assertEqual(sorted(stock.plan(key, corpus)[0]), sorted(tasks))

    def test_whole_session_design_and_idle_validation(self):
        for corpus in stock.LONG_VIEW.values():
            for first in (corpus.start, corpus.split):
                for path in range(3):
                    ids = range(first + path, first + path + 108, 3)
                    names = [stock.session_label(k, corpus) for k in ids]
                    self.assertEqual(sorted(names), sorted(["idle", "even", "burst"] * 12))
                    idle = ids[names.index("idle")]
                    self.assertEqual(stock.plan(idle, corpus, "responsive", 8), (["idle"] * 24, []))
                    # The time axis is in delta microseconds.
                    row = dict(session=idle, arm="responsive", outcome="complete", ms=[],
                               echoes=0, period=8, samples=[0, -1248, 0, 1248] +
                               [1800000, -1248, 0, 1248] * 23)
                    self.assertEqual(len(stock.decode(row, corpus)), 24)
                    with self.assertRaises(ValueError):
                        stock.decode(dict(row, ms=[1, 1, 1]), corpus)
                    for name in ("even", "burst"):
                        labels, requests = stock.plan(ids[names.index(name)], corpus,
                                                      "responsive", 8)
                        self.assertEqual(labels, [name] * 24)
                        n = (stock.per_window(corpus, "responsive", 8)
                             if corpus.percent else corpus.per_active)
                        self.assertEqual(len(requests), 24 * n)

    def test_whole_session_metrics_give_equal_weight_to_classes(self):
        truth = {0: "idle", 1: "active", 2: "active"}
        pred = {key: "active" for key in truth}
        report, weights = longview.measure(truth, pred, ("idle", "active"))
        self.assertEqual(report["balanced_percent"], 50)
        self.assertEqual(report["truth_by_prediction"], [[0, 1], [0, 2]])
        self.assertEqual(sum(weights.values()) / 3, 50)
        self.assertEqual(longview.aggregate([(2,), (1,), (4,)]), (1, 4, 2, 7, 21, 4))

    def test_length_check_distinguishes_direction_and_size(self):
        hist = [[-1248, 5], [-96, 7], [96, 3], [104, 8], [174, 4], [1248, 2]]
        self.assertEqual(rotation.lengths(hist),
                         [7 * 1248 + 10 * 96 + 8 * 104 + 4 * 174, 12, 17, 0, 12])
        for bad in (hist + [[-96, 1]], [[0, 2]], [[-1248, 0]], [[1248, 1.1]]):
            with self.assertRaises(ValueError):
                rotation.lengths(bad)

    def row(self):
        samples = []
        for i in range(24):
            samples.extend([0 if i == 0 else 1799000, -1248, 1000, 1248])
        return dict(arm="responsive", session=9010, outcome="complete",
                    ms=[56, 70, 72], period=6, echoes=192, samples=samples)

    def test_exact_boundaries_and_sign(self):
        rows = stock.decode(self.row(), stock.VERIFY_ECHO)
        self.assertEqual(rows, [[(0.0, -1248), (1.0, 1248)]] * 24)
        row = dict(self.row(), session=40)
        self.assertEqual(stock.decode(row)[0], [(0.0, -1312), (1.0, 1312)])

    def test_invalid_measurements_and_unexpected_fields(self):
        for changes in (dict(period=5), dict(echoes=191), dict(ms=[2, 1, 3]),
                        dict(session=9100), dict(arm="reference"), dict(note=1),
                        dict(samples=[0, 100, -10, -180]), dict(samples=[0, -1501]),
                        dict(samples=[43_200_000, 900]), dict(samples=[0, 100, 25])):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                stock.decode(dict(self.row(), **changes), stock.VERIFY_ECHO)
        failure = dict(arm="responsive", session=9010, outcome="timeout", stage="admitted")
        self.assertIsNone(stock.decode(failure, stock.VERIFY_ECHO))
        with self.assertRaises(ValueError):
            stock.decode(dict(failure, samples=[0, 30]), stock.VERIFY_ECHO)

    def test_rate_normalized_design(self):
        corpus = stock.UTILIZATION
        for key in (corpus.start, corpus.split, corpus.stop - 1):
            order, unused = stock.plan(key, corpus)
            self.assertEqual(unused, [])
            self.assertEqual([order.count(label) for label in observers.LABELS], [8, 8, 8])
            for arm, interval in (("reference", 38), ("responsive", 6), ("responsive", 38)):
                labels, packets = stock.plan(key, corpus, arm, interval)
                self.assertEqual(labels, order)
                n = stock.per_window(corpus, arm, interval)
                self.assertEqual(n % 6, 0)
                self.assertLessEqual(abs(n - 0.6 * stock.ARMS[arm] * 1800 / (1078 * interval)), 3)
                for i, label in enumerate(labels):
                    window = [size for t, size in packets if t // 1800 == i]
                    self.assertEqual(window, [] if label == "idle" else [1052] * n)

    def test_block_constraint_and_ties(self):
        self.assertEqual(len(blocks.allocations(3)), 90)
        self.assertEqual(len(blocks.allocations(6)), 720)
        self.assertEqual(blocks.allocate([[1] * 3] * 6, 3), (0, 0, 1, 1, 2, 2))
        ordered = [[int(i == j) for j in range(6)] for i in reversed(range(6))]
        self.assertEqual(blocks.allocate(ordered, 6), tuple(reversed(range(6))))
        with self.assertRaises(ValueError):
            blocks.allocate(ordered[1:], 6)

    def test_isolated_budgets_are_valid_only_in_their_own_series(self):
        trial = dict(self.row(), session=15010, period=48, echoes=1056)
        budget.validate("matched", trial, stock.BUDGET["busy"])
        self.assertEqual(1152 * 38, 912 * trial["period"])
        with self.assertRaises(ValueError):
            budget.validate("cap24", trial, stock.BUDGET["busy"])
        with self.assertRaises(ValueError):
            stock.decode(dict(trial, session=10010), stock.VERIFY_BUSY)

    def test_https_transfer_direction_and_layout(self):
        labels, plan = stock.plan(stock.DIRECTION.start, stock.DIRECTION)
        self.assertEqual(labels, plan)
        self.assertEqual(set(labels), set(stock.TRANSFERS))
        for task in labels:
            parts = [n for wave in live_tls.WAVES[task] for n in wave]
            body = sum(abs(n) + (n < 0) for n in parts)
            self.assertEqual(body, 96)
            self.assertTrue(all((n < 0) == task.startswith("post") for n in parts))
        truth = {k: stock.plan(k, stock.DIRECTION)[0] for k in range(18010, 18031)}
        vectors = {k: [(stock.TRANSFERS.index(label),) for label in order]
                   for k, order in truth.items()}
        metrics, _ = sites.score(vectors, truth, list(range(18010, 18030)), [18030], stock.TRANSFERS)
        self.assertEqual(set(metrics), {"forest", "rank_forest", "direction", "layout"})
        self.assertTrue(all(m["balanced_percent"] == 100 for m in metrics.values()))

    def test_observer_classes_and_split(self):
        xs = {i: [(j,) for j in range(6)] for i in range(21)}
        train = {i: stock.TASKS for i in range(20)}
        self.assertEqual(observers._predict_blocks(xs, train, [20], stock.TASKS),
                         {20: list(stock.TASKS)})
        with self.assertRaises(ValueError):
            observers._predict_blocks(xs, train, [19], stock.TASKS)
        with self.assertRaises(ValueError):
            observers._predict_blocks(xs, train, [20], ("memo", "memo"))

    def test_equal_bodies_can_be_grouped_without_giving_away_direction(self):
        labels = {12: stock.TRANSFERS}
        flipped = {12: stock.TRANSFERS[3:] + stock.TRANSFERS[:3]}
        scores = composition.responses(labels, flipped, [12])
        self.assertEqual({name: row[12] for name, row in scores.items()},
                         {"task": 0, "direction": 0, "layout": 100})
        with self.assertRaises(ValueError):
            composition.responses(labels, {12: ["get"] * 5}, [12])


class StudyTests(unittest.TestCase):
    def test_numeric_archive_manifest(self):
        manifest = (STUDY / "SHA256SUMS").read_text(encoding="ascii")
        self.assertEqual("".join(audit.fingerprints()), manifest)

    def test_paired_cost_is_sensitive_to_large_blocks(self):
        net, typical, flips, count = comparison.paired_cost()
        self.assertEqual((net, flips, count), (-389775, 3, 16))
        self.assertAlmostEqual(typical, 5.4515461605)

    def test_paper_tables_and_comparison_match_the_studies(self):
        comparison.check()
        self.assertEqual(report.TABLES.read_text(encoding="utf-8"), report.render())

    def test_readme_uses_paired_observations(self):
        lines = (ROOT / "README.md").read_text(encoding="utf-8").splitlines()
        for key, label in (("busy", "OpenVPN · busy echo"), ("ike", "IKEv2 · busy echo"),
                           ("http", "OpenVPN · HTTP"), ("load", "OpenVPN · 60% of each schedule’s capacity")):
            name = "release-" + key
            d, corpus = saved(name), stock.RELEASE[name]
            old, new = (d[a] for a in stock.ARMS)
            self.assertEqual(old["test"]["sessions"], new["test"]["sessions"])
            self.assertIn(comparison.table(
                f"[{label}](research/responsive/{name}.json)",
                f"{old['test']['sessions']}/{corpus.stop - corpus.split}",
                *(f"{arm['observers']['forest']['balanced_percent']:.2f}%" for arm in (old, new)),
                " → ".join(f"{arm['test']['median_session_p95_ms']:,.0f}" for arm in (old, new)) + " ms"
            ), lines)
        data = saved("release-pages")["all"]
        for k, label, factor, places, units in (
                ("get_plus_post_ms", "GET and POST, including setup", 1000, 2, "s"),
                ("get_kbit_s", "Download payload", 1, 0, "kbit/s"),
                ("post_kbit_s", "Upload payload", 1, 0, "kbit/s"),
                ("concurrent_echo_p95_ms", "Concurrent echo p95", 1, 1, "ms"),
                ("observed_entry_bytes", "Entry data during the transfer", 1e6, 2, "MB")):
            self.assertIn(comparison.table(label, *(f"{data[arm][k] / factor:,.{places}f} {units}"
                                                    for arm in stock.ARMS)), lines)

    def test_trial_register_and_exclusions(self):
        study = audit.evaluate()
        self.assertEqual(study, saved("audit"))
        self.assertEqual(sum(r["planned"] for r in study["interrupted"].values()), 3984)
        self.assertEqual(sum(r["recorded"] for r in study["interrupted"].values()), 965)
        self.assertEqual(study["host"]["embedded-openvpn-pages"]["paths"]["pairs"], 17)
        self.assertEqual(study["host"]["embedded-openvpn-download"]["paths"]["attempted_pairs"], 6)
        for r in study["continuity"]:
            if r["target_s"] == "3600":
                self.assertEqual(r["outcome"], "cover-timeout")
                self.assertLess(int(r["marker_s"]), 3600)
            else:
                self.assertEqual((r["outcome"], r["verified"]), ("complete", "1180"))

    def test_sender_pressure_and_flight_replays(self):
        self.assertEqual(encoder.evaluate(STUDY / "encoder.jsonl.gz"), saved("encoder"))
        self.assertEqual(flight.evaluate(STUDY / "flight.csv"), saved("flight"))
        self.assertEqual(demand.evaluate(STUDY / "demand.csv"), saved("demand"))

    def test_selection_bounds_and_source_failures(self):
        effects = saved("sensitivity")
        for k, c in stock.LONG_VIEW.items():
            self.assertEqual(sensitivity.evaluate(saved("longview")[k], c), effects[k])
        source = saved("producer-errors")
        for name, n in [("session-load", 20), ("release-load", 4)]:
            with gzip.open(STUDY / f"{name}.jsonl.gz", "rt", encoding="ascii") as f:
                errors = [r for r in map(json.loads, f) if r["outcome"] == "other"]
            self.assertTrue(all(r["stage"] == "admitted" for r in errors))
            found = {str(r["session"]): r["arm"] for r in errors}
            self.assertEqual(len(errors), len(found))
            self.assertEqual(source[name], found)
            self.assertEqual(len(found), n)

    def test_all_compressed_digests_and_attempt_counts(self):
        self.assertEqual({p.name.removesuffix(".jsonl.gz") for p in STUDY.glob("*.jsonl.gz")},
                         set(stock.CORPORA) | set(stock.LONG_VIEW) | set(live_access.DESIGN) |
                         {"budget-" + name for name in stock.BUDGET} |
                         {"encoder"})
        for name, corpus in stock.LONG_VIEW.items():
            record = saved("longview")[name]
            self.assertEqual(record["sha256"],
                             sha256((STUDY / f"{name}.jsonl.gz").read_bytes()).hexdigest())
            self.assertEqual(record["attempts_per_arm"], corpus.stop - corpus.start)
            for arm in stock.ARMS:
                data = record[arm]
                self.assertEqual(data["completed"] + len(data["failed_sessions"]),
                                 record["attempts_per_arm"])
                self.assertEqual(data["idle"]["echoes"], 0)
                self.assertIsNone(data["idle"]["median_session_p50_ms"])
        for name, corpus in (stock.CORPORA | live_access.DESIGN).items():
            with self.subTest(name=name):
                digest = sha256((STUDY / (name + ".jsonl.gz")).read_bytes()).hexdigest()
                report = saved(name)
                self.assertEqual(report["sha256"], digest)
                self.assertEqual(report["attempts_per_arm"], corpus.stop - corpus.start)
                for arm in stock.ARMS:
                    data = report[arm]
                    self.assertEqual(data["completed"] + len(data["failed_sessions"]),
                                     report["attempts_per_arm"])
        costs = saved("budget")
        for key, corpus in stock.BUDGET.items():
            path = STUDY / f"budget-{key}.jsonl.gz"
            self.assertEqual(costs[key]["sha256"], sha256(path.read_bytes()).hexdigest())
            for name in budget.FLOORS:
                data = costs[key][name]
                self.assertEqual(data["completed"] + len(data["failed_sessions"]),
                                 corpus.stop - corpus.start)

    def test_frozen_secondary_observers(self):
        verification.check_programs()
        for name in live_access.DESIGN:
            primary = saved(name)
            for kind in ("blocks", "temporal"):
                result = saved(name + "-" + kind)
                self.assertEqual(result["sha256"], primary["sha256"])
                self.assertEqual(result["train"], primary["paired_training"])
                self.assertEqual(result["test"], primary["paired_holdout"])
        for name in ("composition", "composition-temporal",
                     "release-composition", "release-composition-temporal"):
            result = saved(name)
            source = saved("release-direction" if name.startswith("release-") else "direction")
            self.assertEqual(result["sha256"], source["sha256"])
            self.assertEqual(result["train"], source["paired_training"])
            self.assertEqual(result["test"], source["paired_holdout"])
        for name, sets in (("", blocks.SETS), ("verification-", stock.VERIFICATION),
                           ("release-", stock.RELEASE)):
            for kind in ("blocks", "temporal"):
                results = saved(name + kind)
                self.assertEqual(set(results), set(sets))
                for key, result in results.items():
                    with self.subTest(observer=name + kind, key=key):
                        source = saved(key)
                        self.assertEqual(result["sha256"], source["sha256"])
                        self.assertEqual(result["train"], source["paired_training"])
                        self.assertEqual(result["test"], source["paired_holdout"])

    def test_numeric_tables(self):
        methods = {
            "clock": clock, "pulse": pulse, "inflight": inflight, "interactive": interactive,
            "reorder": reorder, "transitions": transitions, "tuning": tuning,
            "foreground": foreground, "spokes": period_trial,
            "spoke-verify": period_trial,
            "frontier": frontier, "duplex": duplex, "losses": losses,
            "pressure": pressure, "resilience": pressure, "verify-pressure": pressure,
            "threshold-pressure": pressure, "release-pressure": pressure,
            "pages": pages, "transfers": pages, "verify-pages": pages,
            "threshold-pages": pages, "release-pages": pages,
        }
        for name, program in methods.items():
            with self.subTest(name=name):
                self.assertEqual(program.evaluate(STUDY / (name + ".csv")), saved(name))
        self.assertEqual(pulse.evaluate(STUDY / "long-clock.csv", long=True), saved("long-clock"))
        self.assertEqual({name: fraction.evaluate(STUDY / (name + ".jsonl"))
                          for name in fraction.DESIGN}, saved("fraction"))
        self.assertEqual(periods.evaluate(), saved("periods"))
        self.assertEqual(saved("periods")["five_more"]["periods"], saved("spokes")["periods"])
        self.assertEqual(durability.evaluate(STUDY / "soak.json"), saved("durability"))
        self.assertEqual(drift.evaluate(STUDY / "drift-series.json", STUDY / "trim.csv"), saved("drift"))
        self.assertEqual(foreground.evaluate(STUDY / "foreground-repeat.csv", repeat=True),
                         saved("foreground-repeat"))
        self.assertEqual(foreground.evaluate(STUDY / "foreground-wait.csv", wait=True),
                         saved("foreground-wait"))
        self.assertEqual(foreground.evaluate(STUDY / "foreground-blind.csv", blind=True),
                         saved("foreground-blind"))
        for series in foreground.EXTRA:
            name = "sparse-" + series
            self.assertEqual(foreground.evaluate(STUDY / (name + ".csv"), series=series), saved(name))
        self.assertEqual(rotation.evaluate(STUDY / "rotation-series.jsonl", rotation.LONG_ARMS,
                                           range(19010, 19019), 15), saved("rotation"))
        self.assertEqual(rotation.evaluate(STUDY / "phase-series.jsonl", rotation.SHORT_ARMS,
                                           rotation.SHORT_CASES, 5), saved("phase"))
        self.assertEqual({name: footprint.evaluate(STUDY / (name + ".jsonl"))
                          for name in footprint.DESIGN}, saved("footprint"))
