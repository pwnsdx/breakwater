#!/usr/bin/env python3
"""Isolate the rate, early delivery and traffic forecast in temporary offline builds."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from replay import DIVISION, HERE, ROOT, parse, plans, predictions, require, score, summarize
import twins

CONTROLS = ("equal_stream", "no_forecast", "no_preview", "no_proof")


def change(path, old, new):
    text = path.read_text()
    require(text.count(old) == 1, f"source changed in {path.name}")
    path.write_text(text.replace(old, new))


def copy_source(folder, arm):
    """Edit a scratch copy. Never add a run-time escape hatch to the relay."""
    rust = folder / "rust"
    rust.mkdir()
    for name in ("Cargo.toml", "Cargo.lock"):
        shutil.copyfile(ROOT / "rust" / name, rust / name)
    for name in ("core", "transport", "relay", "cli"):
        shutil.copytree(ROOT / "rust" / name, rust / name)
    study = rust / "transport/src/study.rs"
    # The reference observations are already present in replay.py.
    change(study, '        ("reference", Cadence::Reference),\n', "")
    if arm == "equal_stream":
        # 1152 / 48 == 912 / 38. Retain the normal warm-up cap so
        # admission still precedes the same silence deadline.
        clock = rust / "core/src/cadence.rs"
        change(clock, "        Timing {\n            cadence: self,",
               "        let period = if self == Self::Responsive { 48 } else { period };\n"
               "        Timing {\n            cadence: self,")
        # A 26 ms warm-up can leave more than a 48 ms flight on a long
        # path. Allow only *whole* skipped periods before the study starts.
        # Keep the exact equality throughout the measured workload.
        change(study, "assert_eq!(t - prev, period);",
               "if t < start { assert!(t > prev && (t-prev) % period == 0); } "
               "else { assert_eq!(t - prev, period); }")
    elif arm == "no_forecast":
        change(rust / "core/src/controller.rs",
               "let available = preview_ip\n",
               "let _ = preview_ip;\n        let available = 0usize\n")
    elif arm == "no_preview":
        change(study, "if shape.controller.read_ahead() && shape.admitted {",
               "if shape.controller.read_ahead() && shape.admitted && cadence != Cadence::Responsive {")
    elif arm == "no_proof":
        change(study, "shape.ingress.preview_limit(&shape.controller)", "shape.controller.preview_limit()")
    else:
        raise ValueError(arm)
    return rust


def trial(rust, folder):
    subprocess.run(
        [
            "cargo", "test", "--offline", "--locked", "--release", "-p", "breakwater-transport",
            "--lib", "userspace::tests::study::study_paths", "--", "--ignored", "--exact",
        ],
        env={**os.environ, "BREAKWATER_STUDY": str(folder), "CARGO_TARGET_DIR": str(folder / "target")},
        cwd=rust, stdout=sys.stderr, check=True,
    )


def measure(folder, arm):
    rust = copy_source(folder, arm)
    path = folder / "responsive.txt"
    truth = plans(folder, DIVISION * 2)
    trial(rust, folder)
    data, delays, periods, q = parse(path, len(truth))
    train = sorted(k for k in data if k < DIVISION)
    test = sorted(k for k in data if k >= DIVISION)
    metrics, _ = score(truth, predictions(data, truth, train, test, q))
    summary = {
        "trace_sha256": sha256(path.read_bytes()).hexdigest(),
        "completed": len(data), "test": summarize(test, data, delays, periods),
        "balanced_percent": {k: v["balanced_percent"] for k, v in metrics.items()},
    }
    path.unlink()
    specs = list(twins.plans(folder))
    trial(rust, folder)
    by_rate = twins.compare(path, specs)
    summary["twin_sha256"] = by_rate["trace_sha256"]
    summary["twins"] = {}
    for rate in twins.RATES:
        cells = [r for r in by_rate["groups"] if r["payload_kbit_s_each_way"] == rate]
        summary["twins"][str(rate)] = {
            k: sum(r[k] for r in cells) for k in ("attempts", "complete", "identical_to_idle")
        }
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    result = {}
    for arm in CONTROLS:
        print(arm, file=sys.stderr)
        with TemporaryDirectory(prefix="breakwater-control-") as tmp:
            result[arm] = measure(Path(tmp).resolve(), arm)
    if args.check:
        require(result == json.loads((HERE / "controls.json").read_text()), "control replay mismatch")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
