"""Recompute the public tables, diagram, and supporting results offline."""

import argparse
import csv
from io import StringIO
import json

from . import metrics
from .records import ROOT, OFFSETS, check_files, checked_study


def studies():
    check_files()
    builds, results = {}, {}
    csv_out = StringIO()
    writer = csv.writer(csv_out, lineterminator="\n")
    writer.writerow(
        [
            "study",
            "arm",
            "block",
            "link_ms",
            "centroid_correct",
            "knn3_correct",
            "timing_correct",
            "outer_per_payload",
            "burst_p95_ms",
            "down_burst_p95_ms",
        ]
    )
    for study in OFFSETS:
        groups, failures, enabled = checked_study(study, builds)
        summary, blocks, ids = metrics.fit_sessions(groups, timing=study != "reference")
        sessions = [
            r for group in groups.values() for r in group.values() if "windows" in r
        ]
        result = dict(
            held_out=ids,
            completed=len(sessions),
            failures=failures,
            delivered=sum(len(w["clear"]) for r in sessions for w in r["windows"]),
            measurements=summary,
        )
        results[study] = result
        for arm, runs in blocks.items():
            for i, row in runs.items():
                hits = row["hits"]
                writer.writerow(
                    [
                        study,
                        arm,
                        i,
                        groups[arm][i]["delay_ms"],
                        *hits,
                        *([""] if len(hits) == 2 else []),
                        f"{row['ratio']:.8f}",
                        row["burst_ms"],
                        row["down_ms"],
                    ]
                )

        if study == "reference":
            tests = metrics.head_to_head(blocks)
            result.update(
                tests=tests,
                all_six=all(x["passed"] for t in tests.values() for x in t.values()),
            )
            continue
        result["paired"] = {
            label: metrics.paired(blocks, subset, complete=not failures)
            for label, subset in metrics.partition(ids).items()
        }
        if failures:
            result["preview_enabled"] = enabled
            result["exploratory_385ms"] = {
                arm: metrics.period_check(runs, ids) for arm, runs in groups.items()
            }
        else:
            pooled = result["paired"]["all"]
            result["pooled_screen_passed"] = (
                pooled["sign"]["p"] <= 0.05 and pooled["privacy"]["below_margin"]
            )
    messages, _, _ = checked_study("messages", builds)
    results["messages"] = metrics.message_cost(messages)
    results["builds"] = builds
    return results, csv_out.getvalue()


def normalized(value):
    """Keep enough digits for the tables while removing platform rounding noise."""
    if isinstance(value, dict):
        return {k: normalized(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [normalized(v) for v in value]
    if isinstance(value, float):
        return round(value, 10)
    return value


def artifacts():
    from .appendix import appendix
    from .figures import tables, chart

    main, csv_text = studies()
    main["appendix"] = appendix()
    main = normalized(main)
    return {
        "results/summary.json": json.dumps(
            main, indent=2, sort_keys=True, allow_nan=False
        )
        + "\n",
        "results/blocks.csv": csv_text,
        "results/comparison.svg": chart(main),
        "paper/tables.tex": tables(main),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="compare results with checked-in files without writing",
    )
    options = parser.parse_args()
    stale = []
    outputs = artifacts()
    for name, text in outputs.items():
        target = ROOT / name
        if options.check:
            if not target.is_file() or target.read_bytes() != text.encode("utf-8"):
                stale.append(name)
        else:
            target.parent.mkdir(exist_ok=True, parents=True)
            target.write_bytes(text.encode("utf-8"))
    if stale:
        raise SystemExit(
            "Results differ. Inspect the inputs and replay code. Files: "
            + ", ".join(stale)
        )
    print(
        "Verified saved results."
        if options.check
        else "Rebuilt results and paper tables."
    )
    results = json.loads(outputs["results/summary.json"])
    tests = [
        test["passed"]
        for group in results["reference"]["tests"].values()
        for test in group.values()
    ]
    print(f"Economy passed {sum(tests)} of {len(tests)} planned comparisons.")
    if results["short"]["failures"]:
        completed = results["short"]["completed"]
        total = completed + len(results["short"]["failures"])
        print(
            f"Short-path follow-up incomplete ({completed}/{total} sessions). Descriptive results only."
        )


if __name__ == "__main__":
    main()
