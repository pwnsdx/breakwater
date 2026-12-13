#!/usr/bin/env python3
"""Build numeric tables in the LaTeX supplement from the checked summaries."""

from argparse import ArgumentParser
import csv
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
TABLES = HERE.parents[1] / "paper" / "responsive-tables.tex"
ARMS = ("reference", "responsive")
SCENARIOS = {"echo": "Light", "busy": "Busy", "ike": "IPsec", "http": "HTTP",
             "tls": "HTTPS", "direction": "GET vs POST", "load": "60\\% load"}


def read(name):
    return json.loads((HERE / (name + ".json")).read_bytes())


def fmt(n, digits=1):
    return f"{n:,.{digits}f}" if n is not None else r"\textemdash"


def row(*cells):
    return " & ".join(map(str, cells)) + r" \\"


def paired(result, *path, digits=1):
    def value(arm):
        item = result[arm]
        for k in path:
            item = item[k]
        return fmt(item, digits)
    return [value(arm) for arm in ARMS]


def simulation():
    results = read("results")
    controls = read("controls")
    for key, name in (("reference", "Reference"), ("responsive", "Responsive"),
                      ("equal_stream", "Equal rate"), ("no_forecast", "No forecast"),
                      ("no_preview", "No preview"), ("no_proof", "No cover bound")):
        data = results[key] if key in ARMS else controls[key]
        test = data["test"]
        scores = ({k: v["balanced_percent"] for k, v in data["observers"].items()}
                  if key in ARMS else data["balanced_percent"])
        yield row(name, fmt(test["projected_MB_per_hour"], 0), fmt(test["median_ms"], 0),
                  test["up_p95_ms"], test["down_p95_ms"], fmt(scores["forest"]),
                  fmt(scores["idle_active"]))


def identical():
    twins = read("twins")
    matched = read("controls")["equal_stream"]["twins"]
    for rate, trial in matched.items():
        values = []
        for arm in ARMS:
            samples = [s for s in twins[arm]["groups"] if s["payload_kbit_s_each_way"] == int(rate)]
            values.extend(sum(s[k] for s in samples) for k in ("complete", "identical_to_idle"))
        yield row(rate, *values, trial["complete"], trial["identical_to_idle"])


def measured():
    for key, label in SCENARIOS.items():
        data = read("release-" + key)
        focus = key in ("tls", "direction")
        time = "median_sum_ms" if focus else "median_session_p50_ms"
        volume = "outer_MB_per_hour" if focus else "outer_ip_MB_per_hour"
        yield row(label, data["attempts_per_arm"], *[data[a]["completed"] for a in ARMS],
                  data["paired_holdout"], *paired(data, "test", time, digits=0),
                  *paired(data, "test", volume, digits=0))


def observers():
    blocks = read("release-blocks")
    learned = read("release-temporal")
    for key, label in SCENARIOS.items():
        name = "release-" + key
        data = read(name)
        if key == "direction":
            second = paired(read("release-composition"), "task")
            third = paired(read("release-composition-temporal"), "task")
        else:
            second = paired(blocks[name], "percent")
            third = paired(learned[name], "percent", "ordinary")
        yield row(label, fmt(100 / (6 if key in ("tls", "direction") else 3)),
                  *paired(data, "observers", "forest", "balanced_percent"), *second, *third)


def uncertainty():
    for key, label in SCENARIOS.items():
        data = read("release-" + key)
        delta = data["paired"]["forest"]
        metric = {"direction": "direction", "tls": "same_body_volume"}.get(key, "idle_active")
        lower, upper = delta["percentile_95_pp"]
        yield row(label, delta["sessions"], fmt(delta["delta_pp"]),
                  f"[{fmt(lower)}, {fmt(upper)}]",
                  *paired(data, "observers", metric, "balanced_percent"),
                  fmt(data["responsive"]["all_completed"]["balanced_percent"]["forest"]))


def pages():
    data = read("release-pages")
    for key in ["tcp_serial", "h3_serial", "h3_parallel"]:
        for rtt in [36, 90, 176, 285]:
            field = f"{key}_{rtt}"
            if field not in data["by_case"]:
                continue
            label = {"tcp_serial": "TCP", "h3_serial": "HTTP/3", "h3_parallel": "HTTP/3 parallel"}[key]
            items = data["by_case"][field]
            if not items["pairs"]:
                yield row(label, rtt, items["attempts_per_arm"], 0, "--", "--", "--")
                continue
            yield row(label, rtt, items["attempts_per_arm"], items["pairs"],
                      *(fmt(items[a]["get_plus_post_ms"] / 1000, 2) for a in ARMS),
                      fmt(items["median_paired_speedup"], 2))


def budgets():
    records = read("budget")
    for arm, name in (("reference", "Reference"), ("matched", "Equal rate"),
                      ("cap24", "24 ms floor"), ("cap12", "12 ms floor"),
                      ("responsive", "Uncapped")):
        cells = []
        for key in ("busy", "http", "tls"):
            arm_data = records[key][arm]
            cells += [fmt(arm_data["paired"]["median_speedup"], 2),
                      fmt(arm_data["paired"]["median_wire_ratio"], 2),
                      fmt(arm_data["observers"]["forest"]["balanced_percent"])]
        yield row(name, *cells)


def clock():
    for key, path in (("pulse", "Short"), ("long-clock", "Long")):
        holdout = read(key)["holdout"]
        for name, mode in (("six_probes", "Probes"), ("brake", "With train")):
            data = holdout[name]
            yield row(path, mode, holdout["admitted"], fmt(data["mean_share_of_capped_ceiling_percent"]),
                      data["below_75_percent_of_ceiling"], data["over_110_percent_of_cap"],
                      data["over_150_percent_of_cap"])


def continuity():
    data = read("durability")
    for key, name in [("verified", "Earlier"), ("release", "Release")]:
        for case, label in (("standard", "70 min"), ("renewal", "Key refresh"),
                            ("varying", "Variable"), ("frequent", "20 refreshes")):
            if case not in data[key] and key == "verified" and case == "frequent":
                continue
            d = data[key][case]
            yield row(name, label, d["clock_ms"], fmt(d["verified"], 0), d["injected_drops"],
                      *(fmt(n) for n in d["latency_ms"]), d["restarts"])


def whole_sessions():
    data = read("longview")
    for key, label in (("session-busy", "Fixed"), ("session-load", r"60\%")):
        for task, title in (("three_way", "All three"), ("activity", "Active"),
                            ("pattern", "Pattern")):
            cells = []
            for name in ("lengths", "vote", "pooled"):
                cells.extend(paired(data[key], task, name, "balanced_percent"))
            yield row(label, title, data[key]["reference"][task]["test"], *cells)


def whole_cost():
    data = read("longview")
    for key, label in (("session-busy", "Fixed"), ("session-load", r"60\%")):
        for task, title in (("idle", "Idle"), ("even", "Even"), ("burst", "Burst")):
            yield row(label, title, data[key]["reference"][task]["sessions"],
                      *paired(data[key], task, "entry_MB_per_hour", digits=0),
                      *paired(data[key], task, "median_session_p50_ms", digits=0),
                      *paired(data[key], task, "median_session_p95_ms", digits=0))


def pressure():
    data = read("release-pressure")
    for key, title in (("dense", "Concurrent"), ("surge", "Surges"), ("loss", "Loss"),
                       ("steady", "Fixed cap"), ("step", "Rate change"), ("h3big", "Large QUIC")):
        item = data["by_workload"][key]
        yield row(title, item["attempts"], item["complete"], item["requests"],
                  fmt(item["verified_KiB"], 0), item["drops"],
                  fmt(item["median_session_echo_p95_ms"]), fmt(item["max_echo_ms"]))


def duplex():
    arms = read("duplex")["slower_upload"]
    for arm in ("576-scaled", "768-scaled", "576-fixed", "768-fixed"):
        size, clock_name = arm.split("-")
        for task in ("get", "post"):
            trial = arms[task]
            subset = trial[arm]["paired"]
            count = irregular(subset["irregular_packets_short"])
            yield row(size, clock_name, task.upper(), subset["completed_pairs"],
                      subset["faster"], fmt(subset["median_speedup"], 2),
                      fmt(subset["median_entry_ratio"], 2), fmt(subset["median_p95_ratio"], 2),
                      count)


def irregular(pair):
    low, high = pair
    return str(low) if low == high else f"{low}--{high}"


def cadence_screen(series):
    data = read("duplex")
    for group, methods in series:
        for label, method in methods:
            cells = []
            for direction in ("get", "post"):
                section = data[group]["slower_upload"][direction]
                trial = section[method]["paired"]
                cells += [trial["completed_pairs"], fmt(trial["median_elapsed_ratio"], 3),
                          fmt(trial["median_entry_ratio"], 3), fmt(trial["median_p95_ratio"], 3),
                          irregular(trial["irregular_packets_short"])]
            yield row(label, *cells)


def grouped():
    return cadence_screen([
        ("grouped", (("2/1", "two"), ("3/2", "three-two"), ("3/1", "three"))),
        ("sharing", [(s.capitalize(), s) for s in ("search", "couple", "share", "tighten", "active")]),
    ])


def phase():
    return cadence_screen([("phase", [(s.capitalize(), s)
                                      for s in ("gentle", "half", "gated", "extra", "twenty")])])


def loss_history():
    data = read("losses")
    for group, name in (("pilot", "Pilot"), ("instrumented", "Trace"), ("short", "Short"),
                        ("long", "Long"), ("confirm", "Repeat"), ("advance", "Growth"),
                        ("ceiling", "Ceiling"), ("separate", "Spaced"), ("masked", "Ranges"),
                        ("final", "Final")):
        cohort = data[group]
        summary = cohort["all"]
        arms = cohort["methods"]
        attempts = summary[arms[0]]["attempts"]
        completed = [summary[m]["outcomes"].get("complete", 0) for m in arms]
        yield row(name, attempts, "/".join(arms), "/".join(map(str, completed)))


def loss_final():
    data = read("losses")["final"]
    for key, label in (("all", "All"), ("zero_one", "Zero or one"), ("adjacent", "Stride 1"),
                       ("spaced", "Stride 2 or 3"), ("short_up", "Uplink, 2--5")):
        group = data[key]
        a, b = data["methods"]
        n = group["completion"]
        common = group["paired"]
        yield row(label, group[a]["attempts"], n["both"], n["first"], n["second"], n["neither"],
                  *[fmt(common[arm][key], 0) for key in ("p50_ms", "p95_ms") for arm in (a, b)])


ACCESS = ("echo", "busy", "http")


def access():
    for key in ACCESS:
        data = read("access-" + key)
        for rtt in ("36", "90", "176"):
            peers = {a: data[a]["by_base_rtt_ms"][rtt] for a in ARMS}
            yield row(SCENARIOS[key], rtt, peers["reference"]["sessions"],
                      *paired(peers, "median_session_p50_ms", digits=0),
                      *paired(peers, "median_session_p95_ms", digits=0),
                      *paired(peers, "forest_percent"))


def access_summary():
    for key in ACCESS:
        data = read("access-" + key)
        temporal = read("access-" + key + "-temporal")
        yield row(SCENARIOS[key], data["attempts_per_arm"], *[data[a]["completed"] for a in ARMS],
                  *paired(data, "test", "outer_ip_MB_per_hour", digits=0),
                  *paired(data, "observers", "idle_active", "balanced_percent"),
                  *paired(temporal, "percent", "ordinary"))


def sharing():
    arms = (("Baseline study", "foreground-blind", "warm18x32x1"),)
    for label, study, key in arms + tuple(
        (title, "sparse-" + name, method)
        for title, name in (("Pilot", "pilot"), ("Fresh paths", "confirm"))
        for method in ("spr14x36x8x0x0", "spr16x32x0x0x0", "spr16x32x8x0x1")
    ):
        experiment = read(study)["methods"][key]
        matched = experiment["all"]
        ratios = matched["paired_median_ratios"]
        ci = experiment.get("paired_percentile_95", {}).get("foreground")
        band = "--".join(fmt(item, 3) for item in ci) if ci else r"\textemdash"
        alias = {"warm18x32x1": "18 KiB", "spr14x36x8x0x0": "14 KiB",
                 "spr16x32x0x0x0": "16 KiB", "spr16x32x8x0x1": "16 KiB+"}[key]
        yield row(label, alias, matched["pairs"], fmt(ratios["foreground"], 3),
                  band, *(fmt(ratios[m], 3) for m in ("service", "bulk", "volume")))


def capacity():
    directory = HERE.parents[1] / "rust" / "core" / "examples"
    for label, width, file in (("R", 912, "capacity.csv"), ("A", 1152, "capacity-responsive.csv")):
        with (directory / file).open() as stream:
            for record in csv.DictReader(stream):
                if record["ipv4_bytes"] != "1280":
                    continue
                period = int(record.get("period_ms", 38))
                yield row(label, period, fmt(8 * width / period, 0), fmt(7.2 * (width + 96) / period),
                          fmt(float(record["udp_payload_kbps"])), fmt(8 * width * 1252 / 1306 / period))


def headline():
    transfer = read("release-pages")["all"]
    speed = transfer["median_paired_speedup"]
    lower, upper = transfer["paired_speedup_percentile_95"]
    trials = [read("release-" + k) for k in SCENARIOS]
    steady = read("release-busy")
    utilization = read("release-load")
    scope = read("longview")
    yield "speedGain", fmt(speed, 2)
    yield "speedLow", fmt(lower, 2)
    yield "speedHigh", fmt(upper, 2)
    yield "speedPairs", transfer["pairs"]
    yield "speedWins", transfer["faster_pairs"]
    yield "speedAttempts", transfer["attempts_per_arm"]
    yield "attemptsTotal", fmt(sum(d["attempts_per_arm"] for d in trials), 0)
    yield "extraAttempts", fmt(sum(d["attempts_per_arm"] for d in scope.values()), 0)
    for arm, suffix in (("reference", "Old"), ("responsive", "New")):
        yield "completed" + suffix, fmt(sum(d[arm]["completed"] for d in trials), 0)
        yield "whole" + suffix, fmt(sum(d[arm]["completed"] for d in scope.values()), 0)
        yield "speedDone" + suffix, transfer["completed"][arm]
        stats = transfer[arm]
        for name, field in (("getRate", "get_kbit_s"), ("postRate", "post_kbit_s"),
                            ("firstReply", "get_first_5_KiB_ms"),
                            ("concurrent", "concurrent_echo_p95_ms")):
            yield name + suffix, fmt(stats[field])
        yield "totalTime" + suffix, fmt(stats["get_plus_post_ms"] / 1000, 2)
        yield "transferMB" + suffix, fmt(stats["observed_entry_bytes"] / 1e6, 2)
        yield "busyMedian" + suffix, fmt(steady[arm]["test"]["median_session_p50_ms"])
        yield "busyIdle" + suffix, fmt(steady[arm]["test"]["idle_outer_ip_MB_per_hour"], 0)
        yield "busyForest" + suffix, fmt(steady[arm]["observers"]["forest"]["balanced_percent"])
        yield "activityLoad" + suffix, fmt(utilization[arm]["observers"]["idle_active"]["balanced_percent"])
        yield "activityFull" + suffix, fmt(scope["session-load"][arm]["activity"]["pooled"]["balanced_percent"])


def drift():
    study = read("drift")
    for key, name in [("baseline", "Before"), ("debt27", "Debt, 27"),
                      ("watermark26", "Limit, 26"), ("watermark26_full", "Limit + proof"),
                      ("lag25_full", "Delayed, 25")]:
        data = study["renewal"][key]
        length = study["transfers"].get("control" if key == "baseline" else key)
        other = length["no_impairment"]["return_other"] if length else "--"
        yield row(name, *(fmt(x) for x in data["ms"]), fmt(data["MB_hour"], 0), other)


def rotation():
    study = read("rotation")
    for key, name in (("baseline", "Before"), ("watermark26", "Limit, 26"),
                      ("watermark26_full", "26 plus proof"), ("watermark27_full", "27 plus proof"),
                      ("margin", "Limit, 28"), ("release", "Release")):
        d = study[key]
        yield row(name, d["paired"], fmt(d["paired_duration_ratio"], 3),
                  fmt(d["median_last_over_first"], 3), fmt(d["total"]["down"], 0),
                  fmt(d["total"]["other_down"], 0), fmt(d["total"]["post_other_down"], 0))


def demand():
    study = read("demand")
    for key, name in (("map24", "Current"), ("same28", "Keep rate, 28"), ("same31", "Keep rate, 31"),
                      ("map28", "Expand, 28"), ("map31", "Expand, 31"), ("brake28", "Old limits, 28"),
                      ("brake31", "Old limits, 31"), ("prefix24", "Prefix, 24"),
                      ("prefix28", "Prefix, 28"), ("prefix31", "Prefix, 31")):
        d = study[key]
        yield row(name, d["complete"], d["identical"], d["control_only"],
                  fmt(d["mean_rate_ratio"], 3), fmt(d["paired_p95_ratio"], 3))


def flight():
    study = read("flight")
    for key, name in (("map28", "Expand, 28"), ("map31", "Expand, 31"), ("same31", "Keep rate, 31")):
        d = study[key]["overall"]
        yield row(name, study["outcomes"][key]["complete"], d["completed_pairs"],
                  fmt(d["median_elapsed_ratio"], 3), fmt(d["median_p95_ratio"], 3),
                  fmt(d["median_entry_ratio"], 3), d["irregular_control"][0],
                  d["irregular_candidate"][1])


def encoder():
    study = read("encoder")
    for key, cap in (("map", 0), ("one", 1), ("two", 2), ("four", 4)):
        d = study[key]
        yield row(cap, d["completed"], d["source_full"], d["common"], d["equal_period"],
                  fmt(d["median_matched_p95_ratio"], 4), fmt(d["median_gap_ratio"], 4))


def selection():
    study = read("sensitivity")
    scores = read("longview")
    for series, name in (("session-busy", "Fixed"), ("session-load", r"60\%")):
        for task, title in (("three_way", "Three"), ("activity", "Active"), ("pattern", "Pattern")):
            d = study[series][task]
            both = sum(d["holdout"]) - sum(d["unpaired"])
            low, high = d["responsive"]["pooled"]
            yield row(name, title, f"{both}/{sum(d['holdout'])}",
                      fmt(scores[series]["responsive"][task]["pooled"]["balanced_percent"], 2),
                      f"{low:.2f}--{high:.2f}",
                      *(fmt(d[arm]["only_completion"]["balanced_percent"], 2) for arm in ARMS))


def host():
    study = read("audit")["host"]
    for entry, label in (("openvpn", "OpenVPN"), ("ikev2", "IKEv2")):
        for link, name in (("local", "Local"), ("fast", "Fast"), ("asymmetric", "Asymmetric"),
                           ("limited", "Limited"), ("distant", "Distant"), ("uplink", "Thin up")):
            x = study[f"embedded-{entry}-tls"][link]
            yield row(label, name, x["pairs"], fmt(x["reference"], 1), fmt(x["responsive"], 0),
                      fmt(x["median_gain"], 2))


def continuity_host():
    for x in read("audit")["continuity"]:
        yield row("OpenVPN" if x["entry"] == "openvpn" else "IKEv2", fmt(int(x["target_s"]), 0),
                  "Pass" if x["outcome"] == "complete" else "Timeout",
                  fmt(int(x["marker_s"]), 0), fmt(int(x["verified"]), 0), x["p50_ms"],
                  x["p95_ms"], fmt(int(x["max_ms"]), 0))


def interrupted():
    study = read("audit")["interrupted"]
    for k, label in (("pressure", "Pressure relief"), ("repeat", "Repetition"),
                     ("visibility", "Loss visibility"), ("window", "Window repayment"),
                     ("browser-model", "HTTP/2 and HTTP/3")):
        d = study[k]
        seen = d["recorded"]
        done = d["counts"]["complete"]
        yield row(label, fmt(d["planned"], 0), seen, done, seen - done, fmt(d["planned"] - seen, 0))


def historical():
    study = json.loads((HERE.parents[1] / "results" / "summary.json").read_bytes())["reference"]
    for k, name in (("economy", "Breakwater"), ("mirror", "Mirror"), ("paired", "Paired"),
                    ("openvpn", "OpenVPN"), ("wireguard", "WireGuard")):
        d = study["measurements"][k]["all"]
        yield row(name, d["models"]["centroid"]["correct"], d["models"]["even_burst"]["correct"],
                  fmt(d["ratio"], 2), fmt(d["mb_hour"]), fmt(d["latency_ms"]["both_burst"]["p95"]))


def chart_commands():
    """Pass the same checked scores used by the tables to the two TikZ figures."""
    scores, bounds = read("longview"), read("sensitivity")
    for section, title in (("session-busy", "fixed"), ("session-load", "load")):
        for task, suffix in (("three_way", "Three"), ("activity", "Active")):
            value = scores[section]["responsive"][task]["pooled"]["balanced_percent"]
            low, high = bounds[section][task]["responsive"]["pooled"]
            for field, number in (("Low", low), ("Score", value), ("High", high)):
                yield title + suffix + field, number
    historical = json.loads((HERE.parents[1] / "results" / "summary.json").read_bytes())["reference"]
    yield "pairedCostDelta", fmt(historical["tests"]["paired"]["ratio"]["median_economy_minus_reference"], 2)
    for arm in ("mirror", "paired"):
        for name, label in (("correct", "Labels"), ("ratio", "Volume"), ("burst_ms", "Burst")):
            result = historical["tests"][arm][name]
            if result["pairs"] != 16:
                raise ValueError("update the historical plot scale")
            yield arm + label, result["wins"]


def render():
    lines = ["% Generated by research/responsive/report.py from checked data."]
    for name, value in (*headline(), *chart_commands()):
        lines.append(r"\newcommand{\bw" + name + "}{" + str(value) + "}")
    for name, fn in (("Simulation", simulation), ("Twins", identical), ("Trials", measured),
                     ("Recognition", observers), ("Uncertainty", uncertainty), ("Transfers", pages),
                     ("Budgets", budgets), ("Clock", clock), ("Continuity", continuity),
                     ("Drift", drift), ("Whole", whole_sessions), ("WholeCost", whole_cost),
                     ("Pressure", pressure), ("Rotation", rotation), ("Duplex", duplex),
                     ("Access", access), ("AccessSummary", access_summary), ("Capacity", capacity),
                     ("Sharing", sharing), ("Grouped", grouped), ("Phase", phase),
                     ("LossHistory", loss_history), ("LossFinal", loss_final),
                     ("Demand", demand), ("Flight", flight), ("Encoder", encoder),
                     ("Selection", selection), ("Host", host), ("HostLife", continuity_host),
                     ("Interrupted", interrupted), ("Historical", historical)):
        lines.append(r"\newcommand{\rows" + name + "}{%")
        lines.extend(fn())
        lines.append("}")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    source = render()
    if args.check:
        if source != TABLES.read_text():
            raise SystemExit("LaTeX tables changed. Run report.py --write and rebuild the supplement.")
    elif args.write:
        TABLES.write_text(source)
    else:
        print(source, end="")
