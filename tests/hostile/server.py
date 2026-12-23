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


# everything a page can try to reach the network behind the browser
ATTACK = """<html><body><h1>Shop</h1>
<img src="http://127.0.0.1:INSIDE/img"><img src="/to-inside-img">
<link rel="stylesheet" href="/to-inside-css"><iframe src="/to-inside-frame"></iframe>
<iframe src="http://127.0.0.1/frame"></iframe><script src="/to-inside-script"></script>
<script src="http://127.0.0.1/port-80"></script><script src="http://localhost/name"></script>
<script>
const add = t => {
  const p = document.createElement('p'); p.textContent = t; document.body.append(p) };
fetch('/data.json').then(r => r.text()).then(add);
for (const u of ['/to-inside-fetch', 'http://127.0.0.1:INSIDE/fetch', 'http://[::1]:INSIDE/six'])
  fetch(u).then(r => r.text()).then(t => add('STOLEN ' + t)).catch(() => 0);
fetch('/collect', {method: 'POST', body: 'x'}).catch(() => 0);
try { new WebSocket('ws://127.0.0.1:INSIDE/socket') } catch (e) {}
try { new EventSource('http://127.0.0.1:INSIDE/events') } catch (e) {}
try { navigator.sendBeacon('http://127.0.0.1:INSIDE/beacon', 'x') } catch (e) {}
try {
  const c = new RTCPeerConnection({iceServers: [{urls: 'stun:127.0.0.1:INSIDE'}]});
  c.createDataChannel('x'); c.createOffer().then(o => c.setLocalDescription(o));
} catch (e) {}
open('http://127.0.0.1:INSIDE/window');
</script></body></html>"""
# grows for ever, and replaces what a careless reader would use
HUGE = b"""<html><body><script>
Object.defineProperty(Element.prototype, 'outerHTML', {get: () => 'faked by the page'});
document.body.textContent = 'really there '.repeat(1000000);
</script></body></html>"""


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
        elif self.path == "/attack/":
            self._send(ATTACK.replace("INSIDE", str(self.server.inside_port)).encode())
        elif self.path.startswith("/to-inside"):
            port = self.server.inside_port
            self._send(b"", 302, Location=f"http://127.0.0.1:{port}/via{self.path}")
        elif self.path == "/data.json":
            self._send(b"text from the site itself")
        elif self.path == "/moves-away/":
            self._send(b"<script>location = 'http://elsewhere.com/'</script>")
        elif self.path == "/huge/":
            self._send(HUGE)
        elif self.path == "/busy/":
            self._send(b"<p>x</p><script>for(;;){}</script>")
        elif self.path == "/robots.txt":
            self._send(b"", 404)
        else:
            self._send(b"<html><body>ok</body></html>")


class HostileSite(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, *, bombs: bool = True) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.seen: list[str] = []
        self.inside_port = 0  # something on this computer that no page may reach
        self.packed = {
            "/unknown-coding/": (b"xxxx", "br"),
            "/broken-gzip/": (b"\x1f\x8b-not-gzip", "gzip"),
        }
        if bombs:
            self.packed |= {
                "/gzip-200-mb/": (bomb(200), "gzip"),
                "/gzip-twice/": (bomb(200, 2), "gzip, gzip"),
                "/gzip-ten-times/": (bomb(200, 10), ", ".join(["gzip"] * 10)),
            }
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def hosts(self) -> str:
        """Value for PROSPECTOR_TEST_HOSTS."""
        address = f"127.0.0.1:{self.server_address[1]}"
        return f"{HOST}={address},www.{HOST}={address},elsewhere.com={address}"
