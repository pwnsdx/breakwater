"""Reproduce the seven follow-up investigations separately from the original paper."""

import argparse
import json
from statistics import mean

from . import envelopes, interactive, observers, overlap, receiver_study
from .records import ROOT, check_files, checked_study
from .replay import normalized
from .trace_chart import draw


def idle_rates():
    groups, _, _ = checked_study("short", {})
    windows = [
        w
        for i, r in groups["after"].items()
        if i >= 12 and "windows" in r and "windows" in groups["before"][i]
        for w in r["windows"]
    ]
    return {
        label: mean(
            sum(abs(n) for _, n in w["outer"]) for w in windows if w["label"] == label
        )
        / 500
        for label in ("idle", "even", "burst")
    }


def results():
    check_files()
    return normalized(
        {
            "observers": observers.run(),
            "receiver": receiver_study.run(),
            "envelopes": envelopes.run(),
            "interactive": interactive.run(),
            "overlap": overlap.run(),
            "short_revised_mb_hour": idle_rates(),
        }
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify the published follow-up results without writing",
    )
    options = parser.parse_args()
    output = ROOT / "results" / "research.json"
    values = results()
    data = (
        json.dumps(values, indent=2, sort_keys=True, allow_nan=False) + "\n"
    ).encode()
    figure = ROOT / "results" / "interactive.svg"
    svg = draw(interactive.load()).encode("utf-8")
    if options.check:
        for path, content in ((output, data), (figure, svg)):
            if not path.is_file() or path.read_bytes() != content:
                raise SystemExit(f"Follow-up differs from {path.name}")
        print("Verified the follow-up research.")
    else:
        output.write_bytes(data)
        figure.write_bytes(svg)
        print("Wrote results/research.json and results/interactive.svg")
    for group, r in values["interactive"].items():
        print(
            f"Interactive {group} sessions completed {sum(r['completed'].values())}/{r['attempted']}."
        )
    print("Receiver and schedule experiments are simulations.")


if __name__ == "__main__":
    main()
