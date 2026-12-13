#!/usr/bin/env python3
"""Limit the two directions of the isolated encrypted entry independently."""

import argparse
import json
from unittest.mock import patch

import live
import stock
from stock import require

RATES = {(36, 3): (550, 950), (90, 5): (350, 2400), (176, 6): (900, 2800)}
DESIGN = {f"access-{name}": stock.RELEASE[f"release-{name}"]
          for name in ("echo", "busy", "http")}


class SerializedLink(live.Link):
    """Charge the full IPv4 datagram, including ACK-only traffic, to one leg."""

    def __init__(self, lab, session, shape):
        super().__init__(lab, session, shape)
        self.rates = RATES[shape]

    def enqueue(self, t):
        up, down = self.queues
        previous = len(up), len(down)
        super().enqueue(t)
        # The parent places the datagram after propagation and the existing
        # FIFO tail. Add exactly its own wire time on the selected leg.
        direction = int(len(down) != previous[1])
        q = self.queues[direction]
        require(len(q) == previous[direction] + 1, "missing entry datagram")
        start, data = q[-1]
        q[-1] = start + (len(data) + 28) * 0.008 / self.rates[direction], data


def run(arm, session):
    require(any(c.start <= session < c.stop for c in DESIGN.values()), "unknown access test")
    # One session per process. Preserve the frozen original lab and the
    # workload's seed. Only the two serializers change.
    with patch.object(live, "Link", SerializedLink):
        return live.run(arm, session)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arm", choices=stock.ARMS)
    parser.add_argument("session", type=int)
    args = parser.parse_args()
    print(json.dumps(run(args.arm, args.session), separators=(",", ":")))
