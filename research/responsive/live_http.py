"""Synthetic HTTP/1.1 fixture. Called only from the isolated Linux lab."""

from contextlib import ExitStack
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import socket
import struct
import subprocess
from threading import Barrier, Event, Thread
from time import monotonic, sleep

SIZE = 20 * 1024
WINDOW_MS = 7200


def checksum(data):
    data += bytes(len(data) % 2)
    total = sum(struct.unpack(f"!{len(data) // 2}H", data))
    while total > 65535:
        total = (total & 65535) + (total >> 16)
    return 65535 - total


def mapped(packet, to_server):
    """Use distinct synthetic /24s for two local TCP endpoints in one namespace."""
    if (len(packet) < 40 or len(packet) > 1280 or packet[0] != 69 or packet[9] != 6
            or packet[6] & 0x3f or packet[7]):
        raise ValueError("unexpected lab packet")
    if to_server:
        src, dst = "10.77.0.2", "10.77.0.1"
    else:
        src, dst = "198.19.0.1", "198.19.0.2"
    pair = socket.inet_aton(src) + socket.inet_aton(dst)
    data = packet[20:36] + bytes(2) + packet[38:]
    tcp = checksum(pair + struct.pack("!HH", 6, len(data)) + data)
    ip = checksum(packet[:10] + bytes(2) + pair)
    return (packet[:10] + struct.pack("!H", ip) + pair
            + data[:16] + struct.pack("!H", tcp) + data[18:])


def browser(stack):
    import fcntl
    if not Path("/.dockerenv").is_file() or "browser0" in os.listdir("/sys/class/net"):
        raise RuntimeError("expected a fresh disposable lab")
    tun = os.open("/dev/net/tun", os.O_RDWR | os.O_NONBLOCK)
    stack.callback(os.close, tun)
    # Linux TUNSETIFF, IFF_TUN | IFF_NO_PI.
    fcntl.ioctl(tun, 0x400454ca, struct.pack("16sH", b"browser0", 0x1001))
    subprocess.run("ip addr add 198.19.0.2/24 dev browser0".split(), check=True)
    subprocess.run("ip link set dev browser0 mtu 1280 up".split(), check=True)
    return tun


def body(index):
    return bytes([index + 1]) * SIZE


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def do_GET(self):
        data = body(int(self.path[1:]))
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class Downloads:
    """Preconnect all three lanes. No setup, teardown or echo in the trace."""

    def __init__(self, stack: ExitStack, plan):
        self.origin = None
        self.failed = Event()
        self.done = Event()
        self.close = Event()
        self.results = []
        self.ready = Barrier(3, action=self._start, timeout=30)
        self.complete = Barrier(3, action=self.done.set, timeout=100)
        server = stack.enter_context(ThreadingHTTPServer(("10.77.0.1", 8080), Handler))
        Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        stack.callback(server.shutdown)
        stack.callback(self.close.set)
        for lane in range(3):
            tasks = [(i, t) for i, (t, n) in enumerate(plan) if n == lane]
            Thread(target=self._lane, args=(tasks,), daemon=True).start()

    def _start(self):
        self.origin = monotonic() + 1.5

    def _lane(self, tasks):
        conn = HTTPConnection("198.19.0.1", 8080, timeout=30)
        try:
            conn.connect()
            initial = conn.sock
            self.ready.wait()
            for index, ms in tasks:
                target = self.origin + ms / 1000
                sleep(max(0, target - monotonic()))
                start = monotonic()
                conn.request("GET", f"/{index:02d}")
                response = conn.getresponse()
                if response.status != 200 or response.read() != body(index) or conn.sock is not initial:
                    raise RuntimeError("incomplete or reconnected stream")
                end = monotonic()
                spill = (end - self.origin) * 1000 >= (1 + ms // WINDOW_MS) * WINDOW_MS
                self.results.append(((end - start) * 1000, start - target > 0.050, spill))
            self.complete.wait()
            self.close.wait(70)
        except Exception:
            self.failed.set()
            self.ready.abort()
            self.complete.abort()
        finally:
            conn.close()

    def summary(self):
        delays, late, spill = zip(*self.results, strict=True)
        return list(delays), {"late": sum(late), "spill": sum(spill)}
