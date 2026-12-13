"""Six synthetic HTTPS tasks inside the isolated network used by live.py."""

from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPSConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ssl
import subprocess
from threading import Event, Thread
from time import monotonic, sleep

from live_http import WINDOW_MS

HOST = "198.19.0.1"
PORT = 8443
# Each task starts with a 2 KiB index. Each group waits for the previous
# group to finish. Negative sizes are POST bodies with a 1 KiB response.
# The list within a group maps one request to each persistent connection.
WAVES = {
    "memo": ((6,),),
    "feed": ((6,), (9, 9, 6)),
    "gallery": ((10, 10, 10), (10, 10, 10)),
    "bundle": ((60,),),
    "form": ((-40,),),
    "ticker": ((4,), (4,), (4,), (4,)),
    # Each transfer adds exactly 96 KiB of application bodies, including
    # the 1 KiB response to each POST. Every visit starts with the same index.
    "get": ((96,),),
    "get_split": ((32, 32, 32),),
    "get_sequence": ((32,), (32,), (32,)),
    "post": ((-95,),),
    "post_split": ((-31, -31, -31),),
    "post_sequence": ((-31,), (-31,), (-31,)),
}


def payload(kib):
    return bytes([kib]) * (kib * 1024)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def send_body(self, kib):
        data = payload(kib)
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        kib = int(self.path[1:])
        if kib not in (1, 2, 4, 6, 9, 10, 32, 60, 96):
            self.send_error(400)
            return
        self.send_body(kib)

    def do_POST(self):
        kib = {str(n * 1024): n for n in (31, 40, 95)}.get(self.headers.get("Content-Length"))
        if kib is None or self.rfile.read(kib * 1024) != payload(kib):
            self.send_error(400)
            return
        self.send_body(1)


def contexts():
    # A fresh certificate for an isolated, reserved benchmark address.
    subprocess.run([
        "openssl", "req", "-new", "-x509", "-nodes", "-newkey", "ec",
        "-pkeyopt", "ec_paramgen_curve:prime256v1", "-days", "1",
        "-keyout", "site.key", "-out", "site.pem", "-subj", "/CN=pages.invalid",
        "-addext", "subjectAltName=IP:" + HOST, "-addext", "extendedKeyUsage=serverAuth",
    ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain("site.pem", "site.key")
    client = ssl.create_default_context(cafile="site.pem")
    for context in (client, server):
        context.minimum_version = context.maximum_version = ssl.TLSVersion.TLSv1_3
    return server, client


def fetch(conn, kib):
    initial = conn.sock
    if initial is None or initial.version() != "TLSv1.3":
        raise RuntimeError("no TLS 1.3 connection")
    if kib < 0:
        conn.request("POST", "/01", body=payload(-kib))
    else:
        conn.request("GET", f"/{kib:02d}")
    response = conn.getresponse()
    expected = 1 if kib < 0 else kib
    if response.status != 200 or response.read() != payload(expected) or conn.sock is not initial:
        raise RuntimeError("short, changed or reconnected HTTPS stream")


class Tasks:
    def __init__(self, stack, order):
        self.origin = None
        self.failed = Event()
        self.done = Event()
        self.results = []
        server_ctx, self.client_ctx = contexts()
        server = stack.enter_context(ThreadingHTTPServer(("10.77.0.1", PORT), Handler))
        server.socket = server_ctx.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
        Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        stack.callback(server.shutdown)
        self.lanes = [HTTPSConnection(HOST, PORT, timeout=16, context=self.client_ctx) for _ in range(3)]
        for conn in self.lanes:
            stack.callback(conn.close)
        Thread(target=self._run, args=(order,), daemon=True).start()

    def _run(self, order):
        try:
            with ThreadPoolExecutor(max_workers=3) as pool:
                for conn in self.lanes:
                    conn.connect()
                    fetch(conn, 1)
                self.origin = monotonic() + 1.5
                for index, name in enumerate(order):
                    start_at = self.origin + index * WINDOW_MS / 1000 + 0.1
                    sleep(max(0, start_at - monotonic()))
                    start = monotonic()
                    fetch(self.lanes[0], 2)
                    for wave, sizes in enumerate(WAVES[name]):
                        if name == "ticker":
                            sleep(max(0, start + 0.9 * wave - monotonic()))
                        list(pool.map(fetch, self.lanes, sizes))
                    end = monotonic()
                    spill = end >= self.origin + (index + 1) * WINDOW_MS / 1000
                    self.results.append((round((end - start) * 1000, 1), start - start_at > 0.050, spill))
                self.done.set()
        except Exception:
            self.failed.set()

    def summary(self):
        ms, late, spill = zip(*self.results, strict=True)
        return list(ms), {"late": sum(late), "spill": sum(spill), "page_ms": list(ms)}
