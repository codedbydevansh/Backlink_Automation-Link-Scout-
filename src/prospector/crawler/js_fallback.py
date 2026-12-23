"""Detect JavaScript-only pages and (optionally) render them with Playwright.

Playwright is an optional extra (``uv sync --extra browser`` + ``playwright install
chromium``). The renderer only *navigates* (GET) and reads the DOM: it never clicks,
types or submits anything. Page scripts are held to the same rules: only GET, and only
through :class:`GuardProxy`, which connects to public addresses only. The browser runs in
Chromium's own sandbox; where that is not possible, pages are not rendered.
"""

from __future__ import annotations

import asyncio
import re

from prospector.crawler.guard_proxy import GuardProxy
from prospector.crawler.html import soup_of
from prospector.domain_utils import is_same_site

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


MAX_HTML = 5 * 1024 * 1024  # characters; like the crawler's own limit for a page
# what a page needs to build its text; frames are never read
_NEEDED = {"script", "xhr", "fetch"}
_BROWSER_ARGS = (
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",  # no way around the proxy
    "--webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--disable-quic",
)


class RenderError(Exception):
    """The page could not be rendered safely; the caller keeps the page as it was."""


def allowed_request(url: str, method: str, kind: str, page_url: str) -> bool:
    """The page itself, once, and the scripts and data it needs."""
    if method != "GET" or not url.startswith(("http://", "https://")):
        return False
    return kind in _NEEDED or (kind == "document" and url == page_url)


class PlaywrightRenderer:
    """Headless Chromium. ``render`` returns None when Playwright is not installed."""

    def __init__(self, user_agent: str, timeout_s: float = 30) -> None:
        self.user_agent = user_agent
        self.timeout = timeout_s

    @staticmethod
    def available() -> bool:
        try:
            import playwright.async_api  # noqa: F401
        except ImportError:
            return False
        return True

    async def render(self, url: str) -> str | None:
        if not self.available():
            return None
        try:
            async with asyncio.timeout(self.timeout * 2), GuardProxy(self.timeout) as proxy:
                return await self._render(url, proxy)
        except TimeoutError:
            raise RenderError("took too long") from None

    async def _render(self, url: str, proxy: GuardProxy) -> str:
        from playwright.async_api import async_playwright

        page_url = url.partition("#")[0]

        documents = 0

        async def guard(route) -> None:
            nonlocal documents
            request = route.request
            kind = request.resource_type
            documents += kind == "document"
            first = kind != "document" or documents == 1  # no frames, no windows, no moving on
            if first and allowed_request(request.url, request.method, kind, page_url):
                await route.continue_()
            else:
                await route.abort()

        async with async_playwright() as pw:
            browser = await pw.chromium.launch(
                headless=True,
                chromium_sandbox=True,  # fails instead of running without
                proxy={"server": proxy.url, "bypass": "<-loopback>"},  # not even for localhost
                args=list(_BROWSER_ARGS),
            )
            try:
                context = await browser.new_context(
                    user_agent=self.user_agent, accept_downloads=False, service_workers="block"
                )
                await context.route("**/*", guard)
                await context.route_web_socket(re.compile(""), lambda socket: socket.close())
                page = await context.new_page()
                await page.goto(page_url, wait_until="networkidle", timeout=self.timeout * 1000)
                if not is_same_site(page.url, url):
                    raise RenderError("the page moved to another site")
                return await self._html(context, page)
            finally:
                await browser.close()

    @staticmethod
    async def _html(context, page) -> str:
        """The finished page, cut in the browser. Asked in a world of its own, where the
        page's scripts cannot replace the functions used here."""
        cdp = await context.new_cdp_session(page)
        frame = (await cdp.send("Page.getFrameTree"))["frameTree"]["frame"]["id"]
        world = await cdp.send("Page.createIsolatedWorld", {"frameId": frame})
        answer = await cdp.send(
            "Runtime.evaluate",
            {
                "expression": f"document.documentElement.outerHTML.slice(0, {MAX_HTML})",
                "contextId": world["executionContextId"],
                "returnByValue": True,
                "timeout": 10_000,
            },
        )
        return str(answer["result"].get("value", ""))
