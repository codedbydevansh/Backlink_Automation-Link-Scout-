"""Detect JavaScript-only pages and (optionally) render them with Playwright.

Playwright is an optional extra (``uv sync --extra browser`` + ``playwright install
chromium``). The renderer only *navigates* (GET) and reads the DOM: it never clicks,
types or submits anything. Page scripts are held to the same rules: requests other than GET
and requests to non-public addresses are blocked.
"""

from __future__ import annotations

import re

from prospector.crawler.html import soup_of
from prospector.crawler.netguard import is_public_url

MIN_TEXT_CHARS = 300
_SHELL_MARKERS = re.compile(
    r'id=["\'](root|app|__next|__nuxt|svelte|ember-app)["\']|ng-app|data-reactroot',
    re.I,
)
_ENABLE_JS = re.compile(r"enable javascript|javascript (is )?(required|disabled)", re.I)


def looks_js_rendered(html: str) -> bool:
    """Little visible text plus an SPA shell / many scripts / an "enable JavaScript" note."""
    soup = soup_of(html)
    scripts = len(soup.find_all("script"))
    noscript = " ".join(n.get_text(" ") for n in soup.find_all("noscript"))
    for tag in soup(["script", "style", "noscript", "template", "svg"]):
        tag.decompose()
    text_len = len(" ".join(soup.get_text(" ").split()))
    if text_len >= MIN_TEXT_CHARS:
        return False
    if _ENABLE_JS.search(noscript) or _SHELL_MARKERS.search(html):
        return True
    return scripts >= 3 or (text_len < 50 and scripts >= 1)


async def guard_route(route) -> None:
    """Playwright route handler: only GET, only http(s), only public addresses."""
    request = route.request
    allowed = request.method == "GET" and request.url.startswith(("http://", "https://"))
    if allowed and await is_public_url(request.url):
        await route.continue_()
    else:
        await route.abort()


class PlaywrightRenderer:
    """Headless Chromium. ``render`` returns None when Playwright is not installed."""

    def __init__(self, user_agent: str, timeout_s: float = 30) -> None:
        self.user_agent = user_agent
        self.timeout_ms = int(timeout_s * 1000)

    @staticmethod
    def available() -> bool:
        try:
            import playwright.async_api  # noqa: F401
        except ImportError:
            return False
        return True

    async def render(self, url: str) -> str | None:
        try:
            from playwright.async_api import async_playwright
        except ImportError:
            return None
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            try:
                context = await browser.new_context(user_agent=self.user_agent)
                await context.route("**/*", guard_route)
                page = await context.new_page()
                await page.goto(url, wait_until="networkidle", timeout=self.timeout_ms)
                return await page.content()
            finally:
                await browser.close()
