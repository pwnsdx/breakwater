"""Reproduce the seven follow-up investigations separately from the original paper."""

import argparse
import json
from statistics import mean

from . import (
    arrival,
    arrival_chart,
    envelopes,
    interactive,
    observers,
    overlap,
    receiver_study,
)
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
    folder = ROOT / "results"
    values = results()
    trials = normalized(arrival.run())

    def encode(data):
        return (
            json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n"
        ).encode()

    artifacts = {
        "research.json": encode(values),
        "interactive.svg": draw(interactive.load()).encode(),
        "arrival.json": encode(trials),
        "arrival.svg": arrival_chart.draw(trials).encode(),
    }
    for name, content in artifacts.items():
        path = folder / name
        if options.check:
            if not path.is_file() or path.read_bytes() != content:
                raise SystemExit(f"Follow-up differs from {name}")
        else:
            path.write_bytes(content)
    print(
        "Verified the follow-up research."
        if options.check
        else "Wrote " + ", ".join(artifacts)
    )
    for group, r in trials.items():
        print(
            f"Arrival {group} sessions completed {sum(r['completed'].values())}/{r['attempted']}."
        )
    for group, r in values["interactive"].items():
        print(
            f"Interactive {group} sessions completed {sum(r['completed'].values())}/{r['attempted']}."
        )
    print(
        "The receiver model and schedule studies are simulations. The arrival study uses measurements."
    )


if __name__ == "__main__":
    main()
