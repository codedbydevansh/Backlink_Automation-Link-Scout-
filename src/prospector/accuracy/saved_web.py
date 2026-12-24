"""A small saved copy of a site that the crawler can crawl again, without the internet.

``Recorder`` stands between the crawler and the internet and keeps every answer. Requests to the
site keep their polite distance here, because an answer that is saved already needs no waiting.
``Replay`` gives the saved answers back. A page that was never asked for is "not found", and is
listed in ``missing`` so that nobody takes it for a fact about the site.
"""

from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path

import httpx

from prospector.crawler.fetcher import MAX_BYTES, Fetcher
from prospector.crawler.rate_limiter import DomainRateLimiter
from prospector.domain_utils import try_normalise_domain

_KEEP = ("content-type", "content-language", "x-robots-tag", "location", "retry-after")
_ERRORS = {
    c.__name__: c
    for c in (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout, httpx.ReadError,
              httpx.RemoteProtocolError, httpx.DecodingError)
}  # fmt: skip


class SavedPages:
    """One folder per site: index.json (address -> answer) and a compressed file per body."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.index: dict[str, dict] = {}
        if (path := folder / "index.json").exists():
            self.index = json.loads(path.read_text(encoding="utf-8"))

    def add(self, url: str, status: int, headers: list[tuple[str, str]], body: bytes) -> None:
        name = hashlib.sha256(url.encode()).hexdigest()[:20] + ".gz"
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / name).write_bytes(gzip.compress(body, 6, mtime=0))
        self.index[url] = {"status": status, "headers": headers, "file": name}
        self._save()

    def add_error(self, url: str, name: str) -> None:
        self.index[url] = {"error": name}
        self._save()

    def _save(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        text = json.dumps(self.index, indent=1, ensure_ascii=False)
        (self.folder / "index.json").write_text(text, encoding="utf-8")

    def body(self, url: str) -> bytes:
        return gzip.decompress((self.folder / self.index[url]["file"]).read_bytes())

    def answer(self, url: str) -> httpx.Response | None:
        """The saved answer; raises the saved error; None if there is neither."""
        entry = self.index.get(url)
        if entry is None:
            return None
        if "error" in entry:
            raise _ERRORS.get(entry["error"], httpx.ReadError)(entry["error"])
        headers = [(k, v) for k, v in entry["headers"]]
        return httpx.Response(entry["status"], headers=headers, content=self.body(url))


class Recorder(httpx.AsyncBaseTransport):
    def __init__(
        self, pages: SavedPages, live: httpx.AsyncBaseTransport, limiter: DomainRateLimiter,
        max_requests: int,
    ) -> None:  # fmt: skip
        self.pages, self.live, self.limiter = pages, live, limiter
        self.left = max_requests

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        known = self.pages.index.get(url, {})
        # an error or "try later" is not a fact yet: ask again
        if known.get("status", 500) < 500 and known.get("status") != 429:
            answer = self.pages.answer(url)
            assert answer is not None
            return answer
        if self.left <= 0:
            return httpx.Response(404, headers={"x-not-saved": "limit"})
        self.left -= 1
        await self.limiter.wait(try_normalise_domain(url) or url)
        try:
            response = await self.live.handle_async_request(request)
            try:
                body = await Fetcher._read(response, MAX_BYTES)
            finally:
                await response.aclose()
        except httpx.HTTPError as exc:
            self.pages.add_error(url, type(exc).__name__)
            raise
        headers = [(k, v) for k, v in response.headers.multi_items() if k in _KEEP]
        self.pages.add(url, response.status_code, headers, body)
        return httpx.Response(response.status_code, headers=headers, content=body)

    async def aclose(self) -> None:
        await self.live.aclose()


class Replay(httpx.AsyncBaseTransport):
    def __init__(self, pages: SavedPages) -> None:
        self.pages = pages
        self.missing: list[str] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        answer = self.pages.answer(url)
        if answer is None:
            self.missing.append(url)
            return httpx.Response(404)
        return answer


class NoWait(DomainRateLimiter):
    """For the crawler in front of a ``Recorder``, which does the waiting, and of a ``Replay``."""

    def __init__(self, real: DomainRateLimiter | None = None) -> None:
        super().__init__(0, 0)
        self.real = real

    async def wait(self, domain: str) -> float:
        return 0.0

    def set_crawl_delay(self, domain: str, seconds: float | None) -> None:
        if self.real is not None:
            self.real.set_crawl_delay(domain, seconds)
