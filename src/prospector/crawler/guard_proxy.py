"""The browser's only way out: a proxy on this machine that applies the crawler's rules.

A browser opens connections by itself: for redirects, scripts, frames and sockets. Checking the
addresses that a page mentions is not enough, because a redirect or a second DNS answer can
still lead inside. So the browser connects to nothing but this proxy, and the proxy connects
through :class:`GuardedBackend`, exactly like the crawler: public addresses only.

Only web ports, only GET outside of TLS, and a limit on the total size.
"""

from __future__ import annotations

import asyncio
import contextlib
from types import TracebackType

import httpcore
import httpx

from prospector.crawler.netguard import GuardedBackend, PrivateAddressError

MAX_HEADER = 64 * 1024
MAX_TOTAL = 30 * 1024 * 1024  # everything one page loads
_PIECE = 64 * 1024


class GuardProxy:
    """``async with GuardProxy() as proxy: ... proxy.url``"""

    def __init__(self, timeout: float = 20, max_total: int = MAX_TOTAL) -> None:
        self.timeout = timeout
        self.left = max_total
        self.refused: list[str] = []  # addresses that were not public
        self._backend = GuardedBackend()
        self._tasks: set[asyncio.Task] = set()

    async def __aenter__(self) -> GuardProxy:
        self._server = await asyncio.start_server(self._accept, "127.0.0.1", 0, limit=MAX_HEADER)
        port = self._server.sockets[0].getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._server.close()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None
        self._tasks.add(task)
        try:
            await self._serve(reader, writer)
        except (OSError, TimeoutError, httpcore.NetworkError, httpcore.TimeoutException):
            pass  # the browser sees a closed connection, like any network failure
        finally:
            self._tasks.discard(task)
            writer.close()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            async with asyncio.timeout(self.timeout):
                head = await reader.readuntil(b"\r\n\r\n")
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            return
        request, *lines = head.decode("latin-1").split("\r\n")
        method, _, rest = request.partition(" ")
        target = rest.rpartition(" ")[0]
        tunnel = method == "CONNECT"
        try:
            url = httpx.URL(f"https://{target}/" if tunnel else target)
        except (httpx.InvalidURL, ValueError):
            return await self._refuse(writer, "400 Bad Request")
        port = url.port or (443 if tunnel else 80)
        names = {line.partition(":")[0].strip().lower() for line in lines if line}
        if not url.host or port != (443 if tunnel else 80):
            return await self._refuse(writer, "403 Forbidden")
        if not tunnel and (
            method != "GET"
            or url.scheme != "http"
            or names & {"upgrade", "content-length", "transfer-encoding"}
        ):
            return await self._refuse(writer, "405 Method Not Allowed")
        try:
            upstream = await self._backend.connect_tcp(url.host, port, self.timeout)
        except PrivateAddressError as exc:
            self.refused.append(str(exc))
            return await self._refuse(writer, "403 Forbidden")
        except (httpcore.NetworkError, httpcore.TimeoutException):
            return await self._refuse(writer, "502 Bad Gateway")
        try:
            if tunnel:
                writer.write(b"HTTP/1.1 200 OK\r\n\r\n")
                await self._both_ways(reader, writer, upstream)
            else:
                keep = [
                    line for line in lines
                    if line and not line.lower().startswith(("proxy-", "connection:"))
                ]  # fmt: skip
                path = url.raw_path.decode("ascii")
                text = "\r\n".join([f"GET {path} HTTP/1.1", *keep, "Connection: close", "", ""])
                await upstream.write(text.encode("latin-1"), self.timeout)
                await self._down(upstream, writer)
        finally:
            await upstream.aclose()

    async def _both_ways(self, reader, writer, upstream) -> None:
        async def up() -> None:
            while piece := await reader.read(_PIECE):
                self._count(piece)
                await upstream.write(piece, self.timeout)

        first = [asyncio.create_task(up()), asyncio.create_task(self._down(upstream, writer))]
        try:
            await asyncio.wait(first, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in first:
                task.cancel()
            await asyncio.gather(*first, return_exceptions=True)

    async def _down(self, upstream, writer: asyncio.StreamWriter) -> None:
        while piece := await upstream.read(_PIECE, self.timeout):
            self._count(piece)
            writer.write(piece)
            await writer.drain()

    def _count(self, piece: bytes) -> None:
        self.left -= len(piece)
        if self.left < 0:
            raise ConnectionError("the page loads too much")

    async def _refuse(self, writer: asyncio.StreamWriter, status: str) -> None:
        writer.write(
            f"HTTP/1.1 {status}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode()
        )
        with contextlib.suppress(OSError):
            await writer.drain()
