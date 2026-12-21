"""Serve tests/fixtures/site as https://examplesite.com through respx, with a fake clock."""

from __future__ import annotations

import random
import re
from pathlib import Path

import httpx
import respx

from prospector.crawler.rate_limiter import DomainRateLimiter

FIX = Path(__file__).resolve().parent / "fixtures" / "site"
DOMAIN = "examplesite.com"
BASE = f"https://{DOMAIN}"

ARTICLE_PATHS = [
    "/2024/06/guest-post-alpha-seo-tips/",
    "/2024/06/guest-post-beta-content-strategy/",
    "/2024/05/guest-post-gamma-ppc-mistakes/",
    "/2024/07/delta-analytics-dashboards-guide/",
    "/2024/06/epsilon-link-building-myths/",
    "/2023/01/an-old-marketing-post/",
    "/2024/08/newest-sitemap-only-post/",
    "/2022/03/older-sitemap-only-post/",
    "/2024/05/homepage-article-on-local-seo/",
    "/2024/04/email-marketing-benchmarks-report/",
]


def read(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


def html(body: str, status: int = 200, **headers: str) -> httpx.Response:
    return httpx.Response(
        status, headers={"content-type": "text/html; charset=utf-8", **headers}, text=body
    )


def xml(body: str) -> httpx.Response:
    return httpx.Response(200, headers={"content-type": "application/xml"}, text=body)


def text(body: str, status: int = 200) -> httpx.Response:
    return httpx.Response(status, headers={"content-type": "text/plain"}, text=body)


def site_routes() -> dict[str, httpx.Response]:
    routes = {
        "/robots.txt": text(read("robots.txt")),
        "/": html(read("home.html")),
        "/write-for-us/": html(read("write-for-us.html")),
        "/contact/": html(read("contact.html")),
        "/about/": html(read("about.html")),
        "/terms-of-service/": html(read("terms_ok.html")),
        "/category/guest-posts/": html(read("category-guest-posts.html")),
        "/feed/": xml(read("feed.xml")),
        "/sitemap_index.xml": xml(read("sitemap_index.xml")),
        "/post-sitemap.xml": xml(read("post-sitemap.xml")),
    }
    template = read("article.html")
    for path in ARTICLE_PATHS:
        title = path.strip("/").rsplit("/", 1)[-1].replace("-", " ").title()
        routes[path] = html(template.replace("{title}", title))
    return routes


class FakeClock:
    """Shared fake time for the rate limiter and backoff sleeps; records request times."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []
        self.request_times: list[tuple[float, str]] = []

    def time(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def limiter(self, min_delay: float = 2, max_delay: float = 5) -> DomainRateLimiter:
        return DomainRateLimiter(
            min_delay, max_delay, clock=self.time, sleep=self.sleep, rng=random.Random(7)
        )


def mount(
    router: respx.MockRouter,
    overrides: dict[str, httpx.Response | Exception | list] | None = None,
    clock: FakeClock | None = None,
    base: str = BASE,
) -> dict[str, httpx.Response]:
    routes = site_routes()
    routes.update(overrides or {})
    for path, response in routes.items():
        route = router.get(base + path)
        if isinstance(response, list):
            route.mock(side_effect=_timed(response, clock, path))
        elif isinstance(response, Exception):
            route.mock(side_effect=_timed([response], clock, path, repeat=True))
        else:
            route.mock(side_effect=_timed([response], clock, path, repeat=True))
    # anything else on these hosts is a 404 (never a real network call)
    host = re.escape(DOMAIN)
    router.get(url__regex=rf"^https?://(www\.)?{host}/.*").mock(
        side_effect=_timed([html("<h1>Not found</h1>", 404)], clock, "*", repeat=True)
    )
    return routes


def _timed(responses: list, clock: FakeClock | None, path: str, repeat: bool = False):
    queue = list(responses)

    def side_effect(request: httpx.Request):
        if clock is not None:
            clock.request_times.append((clock.now, str(request.url)))
        item = queue[0] if repeat else queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return httpx.Response(item.status_code, headers=item.headers, content=item.content)

    return side_effect
