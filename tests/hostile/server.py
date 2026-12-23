"""A hostile website on this computer. The path chooses the attack.

Reached through ``PROSPECTOR_TEST_HOSTS`` as ``hostile.com``, so requests take the real way:
address guard, client, limits.
"""

from __future__ import annotations

import gzip
import threading
import time
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST = "hostile.com"


def bomb(megabytes: int, layers: int = 1) -> bytes:
    """``megabytes`` of zeros, compressed ``layers`` times. Built piece by piece."""
    packer = zlib.compressobj(9, zlib.DEFLATED, 31)
    out = b"".join(packer.compress(bytes(1 << 20)) for _ in range(megabytes)) + packer.flush()
    for _ in range(layers - 1):
        out = gzip.compress(out, 9)
    return out


class _Handler(BaseHTTPRequestHandler):
    server: HostileSite

    def log_message(self, *args) -> None:
        pass

    def _send(self, body: bytes, status: int = 200, **headers: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "text/html")
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _stream(self, piece: bytes, pause: float) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        try:
            while True:
                self.wfile.write(piece)
                self.wfile.flush()
                time.sleep(pause)
        except OSError:
            return  # the crawler hung up, as it should

    def do_GET(self) -> None:
        self.server.seen.append(self.path)
        if self.path in self.server.packed:
            body, coding = self.server.packed[self.path]
            self._send(body, Content_Encoding=coding)
        elif self.path == "/drip/":  # a few bytes at a time, for ever
            self._stream(b"<p>x</p>", 0.2)
        elif self.path == "/endless/":
            self._stream(b"<p>x</p>" * 8000, 0)
        elif self.path.startswith("/loop"):
            self._send(b"", 302, Location=self.path + "x")
        elif self.path == "/inside/":
            self._send(b"", 302, Location="http://127.0.0.1:1/secret")
        elif self.path == "/robots.txt":
            self._send(b"", 404)
        else:
            self._send(b"<html><body>ok</body></html>")


class HostileSite(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.seen: list[str] = []
        self.packed = {
            "/gzip-200-mb/": (bomb(200), "gzip"),
            "/gzip-twice/": (bomb(200, 2), "gzip, gzip"),
            "/gzip-ten-times/": (bomb(200, 10), ", ".join(["gzip"] * 10)),
            "/unknown-coding/": (b"xxxx", "br"),
            "/broken-gzip/": (b"\x1f\x8b-not-gzip", "gzip"),
        }
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def hosts(self) -> str:
        """Value for PROSPECTOR_TEST_HOSTS."""
        address = f"127.0.0.1:{self.server_address[1]}"
        return f"{HOST}={address},www.{HOST}={address}"
