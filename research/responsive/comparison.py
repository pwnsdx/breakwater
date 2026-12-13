#!/usr/bin/env python3
"""Regenerate the comparison tables and rate-control figure from published summaries."""

from argparse import ArgumentParser
import gzip
import json
from pathlib import Path
from statistics import median
from xml.sax.saxutils import escape

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
ARMS = ("reference", "responsive")
SCENARIOS = {"echo": "Light echo", "busy": "Busy echo", "load": "60% load", "ike": "IPsec",
             "http": "HTTP", "tls": "HTTPS", "direction": "GET vs POST"}
WORK = {"busy": "Busy echo", "http": "HTTP", "tls": "HTTPS"}


def read(name):
    return json.loads((HERE / f"{name}.json").read_bytes())


def table(*cells):
    return "| " + " | ".join(map(str, cells)) + " |"


def winners():
    results = json.loads((ROOT / "results/summary.json").read_bytes())["reference"]["tests"]
    yield table("Original criterion", "Wins vs Mirror", "p", "Wins vs Paired", "p", "Passes")
    yield table(*(["---"] + ["---:"] * 5))
    for k, label in (("correct", "Fewer correct labels"), ("ratio", "Fewer bytes per payload byte"),
                     ("burst_ms", "Lower burst p95")):
        row = []
        passed = 0
        for arm in ("mirror", "paired"):
            result = results[arm][k]
            passed += result["passed"]
            row.extend([f"{result['wins']}/{result['pairs']}", f"{result['p']:.6g}"])
        yield table(label, *row, f"{passed}/2")


def paired_cost():
    """Reconcile the pooled cost with the typical matched block, without refitting any model."""
    study = json.loads((ROOT / "results/summary.json").read_bytes())["reference"]
    arms = ("economy", "paired")
    blocks = {i: {} for i in study["held_out"]}
    with gzip.open(ROOT / "data/reference.jsonl.gz", "rt", encoding="utf-8") as stream:
        for trial in map(json.loads, stream):
            i, arm = trial["block"], trial["arm"]
            if i not in blocks or arm not in arms:
                continue
            if arm in blocks[i]:
                raise ValueError(f"duplicate {arm} record for block {i}")
            blocks[i][arm] = tuple(sum(abs(size) for w in trial["windows"] for _, size in w[field])
                                   for field in ("clear", "outer"))
    delta, ratios = [], []
    for pair in blocks.values():
        (a, x), (b, y) = (pair[k] for k in arms)
        if a != b or a <= 0:
            raise ValueError("the two arms must carry identical payload volumes")
        delta.append(x - y)
        ratios.append((x - y) / a)
    for k in arms:
        summary = study["measurements"][k]["all"]
        if sum(pair[k][1] for pair in blocks.values()) != summary["outer_bytes"]:
            raise ValueError("outer bytes do not match the historical comparison")
    if round(median(ratios), 10) != study["tests"]["paired"]["ratio"]["median_economy_minus_reference"]:
        raise ValueError("median cost difference disagrees with the historical comparison")
    net = sum(delta)
    return net, median(ratios), sum(net * (net - d) < 0 for d in delta), len(delta)


def volume_note():
    net, typical, flips, count = paired_cost()
    yield (f"Across all {count} matched blocks, Breakwater used **{abs(net):,} "
           f"{'fewer' if net < 0 else 'more'} outer bytes** than Paired. The median paired difference "
           f"(Breakwater minus Paired) was **{typical:+.2f} outer bytes per payload byte**. "
           "A few large differences can outweigh many smaller ones in the total.")
    yield ""
    yield (f"As a sensitivity check, we omitted one [test block](../../data/reference.jsonl.gz) "
           f"at a time. The sign of the total byte difference reversed in **{flips}/{count}** "
           "deletions. Both arms carried the same payload in each block. This descriptive check "
           "retains all blocks in the reported estimates and leaves the six original tests unchanged.")


def observations():
    yield table("Release study", "Attempts per arm", "Completed", "Test pairs",
                "Forest (%)", "Δ pp [95% interval]", "Temporal (%)")
    yield table(*(["---"] + ["---:"] * 6))
    temporal = read("release-temporal")
    for key, name in SCENARIOS.items():
        run = read("release-" + key)
        score = run["paired"]["forest"]
        left, right = score["percentile_95_pp"]
        done = " → ".join(str(run[a]["completed"]) for a in ARMS)
        forest = " → ".join(f"{run[a]['observers']['forest']['balanced_percent']:.2f}" for a in ARMS)
        if key == "direction":
            times = read("release-composition-temporal")
            tcn = " → ".join(f"{times[a]['task']:.2f}" for a in ARMS)
        else:
            times = temporal["release-" + key]
            tcn = " → ".join(f"{times[a]['percent']['ordinary']:.2f}" for a in ARMS)
        yield table(name, run["attempts_per_arm"], done, score["sessions"], forest,
                    f"{score['delta_pp']:+.2f} [{left:+.2f}, {right:+.2f}]", tcn)


def costs():
    budget = read("budget")
    yield table("Workload", "Policy", "Common test sessions", "Speed", "Entry bytes", "Forest (%)")
    yield table("---", "---", "---:", "---:", "---:", "---:")
    for key, name in WORK.items():
        d = budget[key]
        for k, title in (("matched", "Equal stream rate"), ("cap24", "24 ms floor"),
                         ("cap12", "12 ms floor"), ("responsive", "6 ms floor")):
            pair = d[k]["paired"]
            yield table(name, title, d["joint_holdout"], f"{pair['median_speedup']:.3f}×",
                        f"{pair['median_wire_ratio']:.3f}×",
                        f"{d[k]['observers']['forest']['balanced_percent']:.2f}")


def figure():
    """Common linear scale. Draw all four treatments for each workload."""
    budget = read("budget")
    ink, sea, rust, dim, gray = "#102b3c", "#007267", "#ad482b", "#435c6b", "#d4e2e4"
    out = ['<svg xmlns="http://www.w3.org/2000/svg" width="1120" height="628" viewBox="0 0 1120 628"'
           ' role="img" aria-labelledby="title description">',
           '<title id="title">Speed and entry bytes at four stream budgets</title>',
           '<desc id="description">All ratios compare Breakwater schedules. The largest gains require '
           'more data. At equal stream rate the two web workloads change little and busy echo slows down.'
           '</desc>', '<rect width="1120" height="628" rx="18" fill="#f8fbfb"/>',
           '<g font-family="Inter, Segoe UI, Helvetica, Arial, sans-serif">']

    def label(x, y, s, font=17, fill=ink, bold=False, anchor="start"):
        weight = 700 if bold else 400
        out.append(f'<text x="{x}" y="{y}" text-anchor="{anchor}" font-size="{font}" '
                   f'font-weight="{weight}" fill="{fill}">{escape(s)}</text>')

    def line(x1, y1, x2, y2, color=gray, width=1):
        out.append(f'<path d="M{x1} {y1}L{x2} {y2}" stroke="{color}" stroke-width="{width}"/>')

    label(35, 38, "BREAKWATER     /     RATE CONTROL", 16, sea, True)
    label(35, 80, "How much speed does the extra traffic buy?", 33, ink, True)
    label(35, 113, "Median paired ratios against the 38 ms reference. Both scales start at zero.", 20, dim)
    for start, title, color in [(330, "Speedup", sea), (726, "Entry bytes", rust)]:
        label(start, 159, title, 21, color, True)
        for t in (0, 1, 3, 5, 7):
            x = start + t * 38
            line(x, 191, x, 553, dim if t == 1 else gray, 1.5 if t == 1 else 1)
            label(x, 184, f"{t}×", 15, dim, t == 1, "middle")
    label(35, 179, "Workload", 17, dim, True)
    label(178, 179, "Rate setting", 17, dim, True)
    for j, (key, name) in enumerate(WORK.items()):
        y = 216 + j * 122
        line(35, y - 25, 1085, y - 25)
        label(35, y, name, 19, ink, True)
        label(35, y + 24, f"{budget[key]['joint_holdout']} test pairs", 16, dim)
        for i, (k, title) in enumerate((("matched", "Matched"), ("cap24", "24 ms floor"),
                                         ("cap12", "12 ms floor"), ("responsive", "6 ms floor"))):
            cy = y + i * 27
            label(178, cy, title, 17)
            pair = budget[key][k]["paired"]
            for x, stat, color in [(330, "median_speedup", sea), (726, "median_wire_ratio", rust)]:
                ratio = pair[stat]
                out.append(f'<rect x="{x}" y="{cy-12}" width="{38*ratio:.2f}" '
                           f'height="12" rx="3" fill="{color}"/>')
                label(x + 345, cy, f"{ratio:.2f}×", 17, color, True, "end")
    line(35, 553, 1085, 553)
    label(35, 583, "A speedup below 1× means slower delivery. Higher entry bytes mean more data used.", 17, ink)
    label(35, 608, "Isolated lab  /  900 attempts  /  Common completions within each workload  /  d067e50 base", 16, dim)
    return "\n".join(out + ["</g>", "</svg>", ""])


def replace(text, name, data):
    start, stop = f"<!-- {name} -->", f"<!-- /{name} -->"
    if text.count(start) != 1 or text.count(stop) != 1:
        raise ValueError(f"missing table boundaries for {name}")
    before, tail = text.split(start)
    _, after = tail.split(stop)
    return before + start + "\n\n" + "\n".join(data) + "\n\n" + stop + after


def documents():
    path = HERE / "comparison.md"
    text = path.read_text(encoding="utf-8")
    for name, rows in (("criteria", winners), ("volume", volume_note),
                       ("observations", observations), ("costs", costs)):
        text = replace(text, name, rows())
    return {path: text, HERE / "budgets.svg": figure()}


def check():
    for path, data in documents().items():
        if path.read_bytes() != data.encode("utf-8"):
            raise ValueError(f"stale {path.name}, run comparison.py --write")


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--write", action="store_true")
    args = parser.parse_args()
    if args.check:
        check()
    else:
        for path, value in documents().items():
            path.write_bytes(value.encode("utf-8"))
