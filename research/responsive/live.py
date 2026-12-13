#!/usr/bin/env python3
"""Measure a synthetic session inside an offline, disposable Docker container.

The only interfaces at launch must be loopback. Both OpenVPN servers,
clients, credentials and workloads are local to the container. Standard
output is a single anonymous row for stock.py. See README.md for the lab.
"""

import argparse
from collections import deque
from contextlib import ExitStack
import json
from math import ceil
import os
from pathlib import Path
from random import Random
import select
import selectors
import socket
import struct
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic, sleep

import live_http
import stock

RENEWAL = stock.Corpus(19010, 19028, 19046, 0, 56, 1, 6, True)
CYCLES = 15

LO = "127.0.0.1"
SERVER = (LO, 22192)
INNER = "10.77.0.2"
OUTER = "198.18.0.2"
HANDOFF = """#!/usr/bin/python3
import array, os, socket
fd = int(os.environ["TUNTAP_SOCKET_FD"])
with socket.socket(socket.AF_UNIX) as s:
    s.connect("device")
    control = [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [fd]))]
    s.sendmsg([os.environ["ifconfig_local"].encode("ascii")], control)
    s.recv(1)
"""


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def credentials():
    def openssl(*args):
        subprocess.run(["openssl", *args], check=True, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)

    key = "-newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes".split()
    openssl("req", "-x509", *key, "-keyout", "ca.key", "-out", "ca.crt",
            "-days", "1", "-subj", "/CN=offline")
    for role in ("server", "client"):
        openssl("req", *key, "-keyout", f"{role}.key", "-out", f"{role}.csr",
                "-subj", f"/CN={role}")
        Path("usage").write_text(f"extendedKeyUsage={role}Auth\n"
                                 "keyUsage=digitalSignature,keyAgreement\n")
        openssl("x509", "-req", "-in", f"{role}.csr", "-CA", "ca.crt",
                "-CAkey", "ca.key", "-CAcreateserial", "-out", f"{role}.crt",
                "-days", "1", "-extfile", "usage")
    path = Path("handoff")
    path.write_text(HANDOFF)
    path.chmod(0o700)


def echo(seq, size, reply=False):
    a, b = socket.inet_aton(INNER), socket.inet_aton("10.77.0.1")
    if reply:
        a, b = b, a
    ip = struct.pack("!BBHHHBBH4s4s", 69, 0, size, seq, 0, 64, 1, 0, a, b)
    msg = struct.pack("!BBHHH", 0 if reply else 8, 0, 0, 8829, seq)
    msg += bytes([seq % 239 + 1]) * (size - 28)
    return (ip[:10] + struct.pack("!H", live_http.checksum(ip)) + ip[12:]
            + msg[:2] + struct.pack("!H", live_http.checksum(msg)) + msg[4:])


def stop(p):
    if p.poll() is None:
        p.terminate()
        try:
            p.wait(2)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()


class Lab:
    def __init__(self, stack, renewal=False):
        self.renewal = renewal
        self.stack = stack
        self.children = []
        self.sel = stack.enter_context(selectors.DefaultSelector())
        self.ctl = stack.enter_context(socket.socket(socket.AF_UNIX))
        self.ctl.bind("device")
        self.ctl.listen()
        self.udp = stack.enter_context(socket.socket(type=socket.SOCK_DGRAM))
        self.udp.bind((LO, 0))
        self.client = None

    def start(self, name, args, fds=()):
        log = self.stack.enter_context(open(name + ".log", "w"))
        proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                pass_fds=fds)
        self.stack.callback(stop, proc)
        self.children.append(proc)

    def alive(self):
        require(all(p.poll() is None for p in self.children), "lab process terminated")

    def launch(self, outer, port):
        protocol = "udp4" if outer else "tcp4"
        for role in ("server", "client"):
            server = role == "server"
            label = ("outer-" if outer else "inner-") + role
            binary = "/stock" if server or outer else "/codec"
            proto = protocol if outer else protocol + "-" + role
            args = [binary, "--dev", "tun", "--proto", proto, "--ca", "ca.crt",
                    "--cert", role + ".crt", "--key", role + ".key", "--data-ciphers",
                    "AES-128-GCM", "--verb", "3", "--disable-dco"]
            if server:
                args += ["--dh", "none", "--server", "198.18.0.0" if outer else "10.77.0.0",
                         "255.255.255.0", "--topology", "subnet", "--port",
                         str(SERVER[1]) if outer else "21194",
                         "--local", LO if outer else "198.18.0.1"]
                if not outer:
                    args.append("--tcp-nodelay")
            else:
                args += ["--client", "--remote", LO, str(port), "--nobind",
                         "--remote-cert-tls", "server", "--dev-node",
                         "unix:" + str(Path("handoff").resolve()), "--script-security", "2",
                         "--route-noexec", "--ifconfig-noexec", "--connect-retry-max", "1",
                         "--remap-usr1", "SIGTERM"]
                if self.renewal and not outer:
                    args += ["--reneg-sec", "90"]
            self.start(label, args)
            if server:
                deadline = monotonic() + 8
                while "Initialization Sequence Completed" not in Path(label + ".log").read_text():
                    self.alive()
                    require(monotonic() < deadline, "server startup deadline")
                    sleep(0.01)

    def receive_device(self, expected):
        helper = self.stack.enter_context(self.ctl.accept()[0])
        helper.settimeout(3)
        address, anc, flags, _ = helper.recvmsg(64, socket.CMSG_SPACE(4))
        require(address == expected.encode("ascii") and not flags and len(anc) == 1
                and anc[0][:2] == (socket.SOL_SOCKET, socket.SCM_RIGHTS), "bad lab handoff")
        fd, = struct.unpack("i", anc[0][2])
        return self.stack.enter_context(socket.socket(fileno=fd))

    def pair(self):
        pair = socket.socketpair(type=socket.SOCK_DGRAM)
        for s in pair:
            self.stack.enter_context(s)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 512 * 1024)
            s.setblocking(False)
        return pair

    def connect(self, session, arm):
        self.launch(True, self.udp.getsockname()[1])
        deadline = monotonic() + 8
        while True:
            self.alive()
            require(monotonic() < deadline, "entry startup deadline")
            ready = select.select([self.udp, self.ctl], [], [], 0.1)[0]
            if self.udp in ready:
                data, peer = self.udp.recvfrom(65536)
                if self.client is None:
                    require(peer[0] == LO and peer != SERVER, "invalid entry")
                    self.client = peer
                require(peer in (self.client, SERVER), "unexpected peer")
                self.udp.sendto(data, SERVER if peer == self.client else self.client)
            if self.ctl in ready:
                self.outer = self.receive_device(OUTER)
                break
        listen = self.stack.enter_context(socket.socket())
        listen.bind((LO, 0))
        listen.listen()
        self.launch(False, listen.getsockname()[1])
        listen.settimeout(5)
        codec = self.stack.enter_context(listen.accept()[0])
        codec.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        codec.setblocking(False)
        self.gate = self.stack.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM))
        self.gate.bind("parent")
        self.entry, e = self.pair()
        self.tun, t = self.pair()
        self.app, a = self.pair()
        fds = [s.fileno() for s in (e, codec, t, a)]
        self.start("relay", ["/runner", *map(str, fds), str(121819793 + session), arm], fds)
        self.inner = None
        for s in (self.udp, self.outer, self.entry, self.ctl, self.gate, self.app, self.tun):
            self.sel.register(s, selectors.EVENT_READ)

    def bridge(self, sock):
        if sock is self.ctl:
            require(self.inner is None, "duplicate exit device")
            self.inner = self.receive_device(INNER)
            self.sel.register(self.inner, selectors.EVENT_READ)
            self.gate.sendto(b"G", "gate")
        else:
            peer = {self.entry: self.outer, self.outer: self.entry,
                    self.tun: self.inner, self.inner: self.tun}[sock]
            peer.send(sock.recv(65536))


class Link:
    """Apply the same synthetic FIFO path after the entry handshake."""

    def __init__(self, lab, session, shape):
        self.lab = lab
        self.delay, self.jitter = shape
        self.rng = Random(session + 330)
        self.queues = [deque(), deque()]
        self.trace = []

    def enqueue(self, t):
        data, peer = self.lab.udp.recvfrom(65536)
        require(peer in (self.lab.client, SERVER), "unexpected UDP peer")
        down = int(peer == SERVER)
        if not down:
            self.trace.append((t, -len(data) - 28))
        q = self.queues[down]
        at = t + (self.delay / 2 + self.rng.random() * self.jitter) / 1000
        q.append((max(at, q[-1][0] if q else 0), data))

    def release(self, t):
        for down, q in enumerate(self.queues):
            while q and q[0][0] <= t:
                _, data = q.popleft()
                if down:
                    self.trace.append((t, len(data) + 28))
                self.lab.udp.sendto(data, self.lab.client if down else SERVER)
        return min([t + 0.010] + [q[0][0] for q in self.queues if q])

    def pack(self, origin):
        end = int(origin * 1e6)
        limit = end + 43_200_000
        samples = []
        for tick, size in self.trace:
            when = int(tick * 1e6)
            if end <= when < limit:
                samples.extend((when - end, size))
                end = when
        return samples


def renewal_summary(row, origin, link, period, extra):
    """Keep interval summaries only, including the control traffic."""
    width = 43_200_000
    blocks = [[0] * 5 for _ in range(CYCLES)]
    first = int(origin * 1e6)
    for t, size in link.trace:
        i = (int(t * 1e6) - first) // width
        if not 0 <= i < len(blocks):
            continue
        block = blocks[i]
        block[0] += abs(size)
        block[1 if size < 0 else 2] += 1
        block[3 if size < 0 else 4] += int(abs(size) not in (96, 1248))
    logs = [Path(name + ".log").read_text()
            for name in ("inner-client", "inner-server", "outer-client", "outer-server")]
    return {"arm": row["arm"], "session": row["session"], "period": period,
            "outcome": "complete", "blocks": blocks, **extra,
            "controls": [s.count("Control Channel: TLS") for s in logs],
            "restarts": [s.count("restarting") for s in logs]}


def measure(row, lab, corpus):
    session = row["session"]
    _, plan = stock.plan(session, corpus)
    cycles = CYCLES if corpus == RENEWAL else 1
    if cycles > 1:
        plan *= cycles
    steps = deque([] if corpus.http else plan)
    waiting = deque()
    delays = []
    link = Link(lab, session, stock.LINKS[(session - corpus.start) % 3])
    browser = downloads = origin = None
    if corpus.http:
        browser = live_http.browser(lab.stack)
        lab.sel.register(browser, selectors.EVENT_READ)
    deadline = monotonic() + 151 + 43.2 * (cycles - 1)
    row["stage"] = "pre_admission"
    while monotonic() < deadline:
        lab.alive()
        t = monotonic()
        if downloads:
            require(not downloads.failed.is_set(), "HTTP fixture failed")
            origin = downloads.origin
        if origin is not None:
            while steps and t >= origin + steps[0][0] / 1000:
                _, n = steps.popleft()
                seq = len(delays) + len(waiting) + 1
                lab.app.send(echo(seq, n))
                waiting.append((seq, n, t))
            if (t >= origin + 43.2 * cycles and not waiting and not steps
                    and (not downloads or downloads.done.is_set())):
                extra = {}
                if downloads:
                    delays, extra = downloads.summary()
                if cycles > 1:
                    require(len(delays) == len(plan), "incomplete renewal run")
                    return renewal_summary(row, origin, link, period, extra)
                expected = len(plan) if corpus.percent or corpus.continuous else corpus.echoes
                require(len(delays) == expected, "incomplete transfer")
                delays.sort()
                ms = [round(delays[ceil(len(delays) * p) - 1], 1) for p in (0.50, 0.95, 1)] if delays else []
                complete = {**row, "outcome": "complete", "period": period, "ms": ms,
                            corpus.unit: len(delays), "samples": link.pack(origin), **extra}
                del complete["stage"]
                stock.decode(complete, corpus)
                return complete

        until = link.release(t)
        if origin is not None and steps:
            until = min(until, origin + steps[0][0] / 1000)
        for key, _ in lab.sel.select(max(0, until - monotonic())):
            t = monotonic()
            s = key.fileobj
            if s is lab.udp:
                link.enqueue(t)
            elif s is lab.gate:
                ready = s.recv(2)
                require(len(ready) == 1 and row["stage"] == "pre_admission", "invalid clock")
                period = ready[0]
                row["stage"] = "admitted"
                if corpus.percent:
                    _, plan = stock.plan(session, corpus, row["arm"], period)
                    steps = deque(plan)
                if corpus.tls:
                    import live_tls
                    downloads = live_tls.Tasks(lab.stack, plan)
                elif browser is not None:
                    downloads = live_http.Downloads(lab.stack, plan)
                else:
                    origin = t + 1.5
            elif s == browser:
                packet = os.read(browser, 65536)
                if packet[9] == 6:
                    lab.app.send(live_http.mapped(packet, True))
            elif s is lab.app:
                packet = lab.app.recv(65536)
                if browser is not None:
                    if packet[9] == 6:
                        os.write(browser, live_http.mapped(packet, False))
                else:
                    seq, n, sent = waiting.popleft()
                    require(packet[12:] == echo(seq, n, True)[12:], "unexpected response")
                    delays.append((t - sent) * 1000)
            else:
                lab.bridge(s)
    raise RuntimeError("session deadline")


def run(arm, session):
    require(Path("/.dockerenv").is_file() and os.listdir("/sys/class/net") == ["lo"],
            "requires a new Docker container with --network none")
    practice = stock.Corpus(4140, 4158, 4176, 0, 56, 3, 6)
    tls_pilot = stock.Corpus(8140, 8143, 8146, 0, 56, 1, 6, True)
    corpus = next((c for c in (stock.OUTER, stock.BUSY, stock.HTTP, practice,
                                stock.OUTER_FINAL, stock.BUSY_FINAL, stock.TLS, tls_pilot,
                                stock.VERIFY_ECHO, stock.VERIFY_BUSY, stock.VERIFY_TLS,
                                stock.VERIFY_HTTP, stock.UTILIZATION,
                                *stock.BUDGET.values(), stock.DIRECTION, RENEWAL,
                                *(c for c in stock.RELEASE.values() if c.envelope == 56),
                                stock.RELEASE_DIRECTION, *stock.LONG_VIEW.values(),
                                stock.Corpus(14140, 14143, 14146, 0, 56, percent=60))
                   if c.start <= session < c.stop), None)
    require(corpus is not None, "unknown session")
    os.umask(0o077)
    row = {"arm": arm, "session": session}
    with TemporaryDirectory() as work, ExitStack() as stack:
        previous = os.getcwd()
        os.chdir(work)
        stack.callback(os.chdir, previous)
        credentials()
        require(corpus != RENEWAL or arm == "responsive", "renewal requires the fast adapter")
        lab = Lab(stack, corpus == RENEWAL)
        lab.connect(session, arm)
        try:
            return measure(row, lab, corpus)
        except RuntimeError:
            log = Path("relay.log").read_text()
            if "Stopped ready=" not in log:
                raise
            cause = log.split("cause=")[-1].splitlines()[0]
            reasons = {"Some(Timeout)": "timeout", "Some(Overload)": "overload",
                       "Some(Latency)": "latency", "None": "channel"}
            row["outcome"] = reasons.get(cause, "other")
            stock.decode(row, corpus)
            return row


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arm", choices=stock.ARMS)
    parser.add_argument("session", type=int)
    args = parser.parse_args()
    print(json.dumps(run(args.arm, args.session), separators=(",", ":")))
