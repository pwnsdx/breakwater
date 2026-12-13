#!/usr/bin/env python3
"""Replay the same frozen secondary observers on fresh trial identifiers."""

import argparse
from hashlib import sha256
import json

from stock import HERE, VERIFICATION, RELEASE
from analysis.records import require


# Recorded before fitting to the earlier trials. The observer programs are
# shared across revisions. Only the data and the ID ranges change here.
PROGRAMS = {
    "blocks": "06834516aef583c1af73c1065ae31191e45c20d125baab7068cc8ecf698f1188",
    "temporal": "6db2a13f15acb260e51deac18a06fe16f9cc4cadef665879df7bcf30aa140ff6",
}


def check_programs():
    for name, digest in PROGRAMS.items():
        source = (HERE / f"{name}.py").read_bytes().replace(b"\r\n", b"\n")
        require(sha256(source).hexdigest() == digest, f"observer source changed: {name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--temporal", action="store_true", help="optional CPU PyTorch replay")
    parser.add_argument("--set", choices=VERIFICATION | RELEASE, dest="corpus")
    parser.add_argument("--release", action="store_true")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    check_programs()
    if args.temporal:
        import torch
        from temporal import evaluate
        torch.set_num_threads(1)
        torch.set_num_interop_threads(1)
        torch.use_deterministic_algorithms(True)
    else:
        from blocks import evaluate
    release = args.release or args.corpus in RELEASE
    names = (args.corpus,) if args.corpus else tuple(RELEASE if release else VERIFICATION)
    require(not release or all(n in RELEASE for n in names), "unexpected evaluation group")
    result = {name: evaluate(name) for name in names}
    if args.check:
        observer = "temporal" if args.temporal else "blocks"
        group = "release" if release else "verification"
        expected = json.loads((HERE / f"{group}-{observer}.json").read_text())
        require(result == {name: expected[name] for name in names}, "observer replay differs")
        if not args.corpus:
            require(result == expected, "corpus list changed")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
