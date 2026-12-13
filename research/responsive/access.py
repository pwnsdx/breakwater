#!/usr/bin/env python3
"""Replay the three access-limited workloads with the frozen observers."""

import argparse
import json
from unittest.mock import patch

from live_access import DESIGN
import stock
from stock import HERE, require
from verification import check_programs


def replay(name, kind):
    with patch.dict(stock.CORPORA, DESIGN):
        if kind == "primary":
            data = stock.evaluate(HERE / f"{name}.jsonl.gz", DESIGN[name])
            return json.loads(json.dumps(data))
        if kind == "blocks":
            import blocks
            return blocks.evaluate(name)
        import temporal
        return temporal.evaluate(name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--set", choices=DESIGN, dest="corpus")
    parser.add_argument("--observer", choices=("primary", "blocks", "temporal"), default="primary")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    check_programs()
    if args.observer == "temporal":
        import torch
        torch.set_num_threads(1)
        torch.set_num_interop_threads(1)
        torch.use_deterministic_algorithms(True)
    outputs = {}
    for name in ((args.corpus,) if args.corpus else DESIGN):
        outputs[name] = replay(name, args.observer)
        if args.check:
            suffix = "" if args.observer == "primary" else "-" + args.observer
            expected = json.loads((HERE / f"{name}{suffix}.json").read_bytes())
            require(outputs[name] == expected, f"{name} {args.observer} differs")
    print(json.dumps(outputs[args.corpus] if args.corpus else outputs, indent=2))


if __name__ == "__main__":
    main()
