#!/usr/bin/env python3
"""Exercise one predeclared loss schedule with the public offline example.

Both VPN paths are disposable. The loss is applied between the two UDP
sockets inside a networkless guest. No host configuration or other traffic
is involved. The egress and ingress schedules use exactly the same clock.
"""

import argparse
from collections import deque
from contextlib import ExitStack
import json
from math import ceil
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

import live
from losses import DESIGNS, expected, require


class Erasures(live.Link):
    def __init__(self, lab, sid, plan):
        delay, jitter, side, count, offset, _, stride = plan
        super().__init__(lab, sid, (delay, jitter))
        self.leg = int(side == "down")
        self.count = count
        self.stride = stride
        self.seen = 0
        self.offset = offset / 1000
        self.origin = None
        self.erased = []

    def enqueue(self, now):
        q = self.queues[self.leg]
        before = len(q)
        super().enqueue(now)
        if (len(q) == before + 1 and self.origin is not None
                and now - self.origin >= self.offset and len(self.erased) < self.count
                and len(q[-1][1]) + 28 == 1248):
            if self.seen % self.stride == 0:
                q.pop()
                self.erased.append(round((now - self.origin) * 1000))
            self.seen += 1


def exercise(lab, link, requests, duration, row):
    schedule = deque(requests)
    planned = len(schedule)
    pending = deque()
    delays = []
    deadline = monotonic() + 18
    while monotonic() < deadline:
        lab.alive()
        now = monotonic()
        if link.origin is not None:
            while schedule and now >= link.origin + schedule[0][0] / 1000:
                _, n = schedule.popleft()
                seq = 1 + len(pending) + len(delays)
                lab.app.send(live.echo(seq, n))
                pending.append((seq, n, now))
            if now >= link.origin + duration and not pending:
                require(not schedule and len(delays) == planned, "short run")
                require(len(link.erased) == link.count, "missing loss")
                delays.sort()
                return {
                    **row, "outcome": "complete", "verified": len(delays),
                    "other_down": sum(t >= link.origin and size > 0 and size not in (96, 1248)
                                      for t, size in link.trace),
                    "ms": [round(delays[ceil(len(delays) * q) - 1], 1)
                           for q in (0.50, 0.95, 1)] if delays else [],
                }
        until = link.release(now)
        if link.origin is not None and schedule:
            until = min(until, link.origin + schedule[0][0] / 1000)
        for key, _ in lab.sel.select(max(0, until - monotonic())):
            now = monotonic()
            s = key.fileobj
            if s is lab.udp:
                link.enqueue(now)
            elif s is lab.gate:
                data = s.recv(2)
                require(len(data) == 1 and link.origin is None, "invalid admission")
                row["period_ms"] = data[0]
                link.origin = now + 1.5
            elif s is lab.app:
                require(pending, "extra reply")
                seq, n, sent = pending.popleft()
                require(s.recv(65536)[12:] == live.echo(seq, n, True)[12:], "unexpected response")
                delays.append((now - sent) * 1000)
            else:
                lab.bridge(s)
    raise RuntimeError("session deadline")


def run(series, sid):
    design = DESIGNS[series]
    plan = expected(design).get((sid, design[0][0]))
    require(plan is not None, "unknown case")
    spacing = plan[5]
    requests = [(i * spacing, 160 if i % 10 else 1040) for i in range(4300 // spacing + 1)]
    return trial(series, sid, plan, requests, 4800)


def trial(series, sid, plan, requests, duration_ms, *, trace=False):
    require(Path("/.dockerenv").is_file() and os.listdir("/sys/class/net") == ["lo"],
            "requires a new Docker container with --network none")
    os.umask(0o077)
    with TemporaryDirectory() as work, ExitStack() as stack:
        stack.callback(os.chdir, os.getcwd())
        os.chdir(work)
        live.credentials()
        lab = live.Lab(stack)
        lab.connect(sid, "responsive")
        link = Erasures(lab, sid, plan)
        row = {"series": series, "session": sid, "erased_ms": link.erased}
        try:
            result = exercise(lab, link, requests, duration_ms / 1000, row)
        except RuntimeError:
            log = Path("relay.log").read_text()
            if "Stopped ready=" not in log:
                raise
            cause = log.split("cause=")[-1].splitlines()[0]
            reasons = {"Some(Timeout)": "timeout", "Some(Overload)": "overload",
                       "Some(Latency)": "latency", "None": "channel"}
            require(cause in reasons, "unclassified relay stop")
            result = {**row, "outcome": reasons[cause]}
        if trace:
            samples = []
            if link.origin is not None:
                previous = int(link.origin * 1e6)
                end = previous + 1000 * duration_ms
                for tick, size in link.trace:
                    when = int(tick * 1e6)
                    if previous <= when < end:
                        samples.extend((when - previous, size))
                        previous = when
            result["samples"] = samples
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("series", choices=DESIGNS)
    parser.add_argument("session", type=int)
    args = parser.parse_args()
    print(json.dumps(run(args.series, args.session), separators=(",", ":")))
