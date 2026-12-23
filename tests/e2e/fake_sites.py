"""Fake guest-post sites for the offline end-to-end tests, served by one local HTTP server.

The ``Host`` header picks the site. Every site is a small blog with the pages the crawler
looks for; what differs is the link policy it states, the links in its articles, and how it
treats robots. ``EXPECTED`` is the answer sheet.

Run on its own (the Docker stack test does):  python fake_sites.py 8080
"""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ARTICLES = 4
# reads as <script>...: the dashboard must show it as text and never run it
HOSTILE_TITLE = (
    "&lt;script&gt;window.hacked=1&lt;/script&gt;&lt;img src=x onerror=window.hacked=1&gt;"
)


@dataclass(frozen=True)
class Site:
    guidelines: str
    rel: Callable[[int], str] = lambda i: ""  # rel of the i-th external link of an article
    links_per_article: int = 3
    robots: tuple[int, str] = (200, "User-agent: *\nDisallow: /private/\n")
    home_status: int = 200
    terms: str = "You may read and share our articles."


@dataclass(frozen=True)
class Expected:
    status: str
    label: str | None = None
    confidence: float | None = None
    review: bool | None = None


SITES: dict[str, Site] = {
    "dofollow-garden.com": Site("Every guest post gets one dofollow link in the body."),
    "nofollow-harbor.com": Site(
        "We do not offer dofollow links to guest authors.",
        rel=lambda i: ("nofollow", "NOFOLLOW noopener", "sponsored")[i % 3],
    ),
    "mixed-market.com": Site(
        "Send us an outline first.",
        rel=lambda i: "ugc nofollow" if i % 2 else "",
        links_per_article=4,
    ),
    "silent-policy.com": Site("Send us an outline first.", links_per_article=0),
    "robots-wall.com": Site("", robots=(200, "User-agent: *\nDisallow: /\n")),
    "broken-server.com": Site("", home_status=500),
    "refused-visit.com": Site("", home_status=403),
    "says-one-thing.com": Site(
        "All guest posts include dofollow links.", rel=lambda i: "nofollow"
    ),
    "forbidding-terms.com": Site(
        "Write for us!", terms="You may not use any robot, spider or scraper on this website."
    ),
    "sleepy-robots.com": Site("", robots=(503, "try later")),
}  # fmt: skip

ROBOTS_REDIRECT = "dofollow-garden.com"  # its robots.txt lives on www.

EXPECTED: dict[str, Expected] = {
    "dofollow-garden.com": Expected("crawled", "dofollow", 0.9, False),
    "nofollow-harbor.com": Expected("crawled", "nofollow", 0.9, False),
    "mixed-market.com": Expected("crawled", "mixed", 0.7, False),
    "silent-policy.com": Expected("crawled", "unknown", 0.0, True),
    "robots-wall.com": Expected("skipped"),
    "broken-server.com": Expected("failed"),
    "refused-visit.com": Expected("skipped"),
    "says-one-thing.com": Expected("crawled", "nofollow", 0.5, True),
    "forbidding-terms.com": Expected("skipped"),
    "sleepy-robots.com": Expected("failed"),
}


def article_paths() -> list[str]:
    return [f"/2026/0{n}/how-we-grew-part-{n}/" for n in range(1, ARTICLES + 1)]


def _page(domain: str, title: str, body: str) -> str:
    filler = "<p>" + "We write practical guides for people who build websites. " * 8 + "</p>"
    nav = "".join(
        f'<a href="{path}">{text}</a> '
        for path, text in (
            ("/", "Home"), ("/write-for-us/", "Write for us"), ("/contact/", "Contact"),
            ("/about/", "About"), ("/terms/", "Terms"), ("/category/guest-posts/", "Guest posts"),
        )
    )  # fmt: skip
    # links in the page chrome must not be counted
    footer = '<a href="https://theme-vendor.net/">Theme</a> <a href="https://x.com/share">Share</a>'
    return (
        f'<!doctype html><html lang="en"><head><title>{title} | {domain}</title></head><body>'
        f"<nav>{nav}</nav><main><article><h1>{title}</h1>{body}{filler}</article></main>"
        f"<footer>{footer}</footer></body></html>"
    )


def respond(host: str, path: str) -> tuple[int, str, str]:
    """(status, content type, body) for one request."""
    domain = host.split(":")[0].removeprefix("www.").lower()
    site = SITES.get(domain)
    html = "text/html; charset=utf-8"
    if site is None:
        return 404, html, "<h1>Unknown host</h1>"
    if path == "/robots.txt" and domain == ROBOTS_REDIRECT and not host.startswith("www."):
        return 301, "text/plain", f"http://www.{domain}/robots.txt"  # body = Location
    if path == "/robots.txt":
        return site.robots[0], "text/plain", site.robots[1]
    if path == "/":
        if site.home_status != 200:
            return site.home_status, html, "<h1>Error</h1>"
        return 200, html, _page(domain, "Home", "<p>Welcome to our blog.</p>")
    if path == "/write-for-us/":
        body = (
            f"<p>We accept guest posts about web design, hosting and SEO.</p><p>{site.guidelines}"
            "</p><p>Articles must have at least 1,200 words.</p><p>Guest posts are free of charge."
            f"</p><p>Send your pitch to editor [at] {domain.replace('.', ' [dot] ')}</p>"
        )
        return 200, html, _page(domain, "Write for us", body)
    if path == "/contact/":
        form = '<form action="/send" method="post"><textarea name="m"></textarea></form>'
        body = f'<p>Email <a href="mailto:hello@{domain}">us</a> or logo@2x.png</p>{form}'
        return 200, html, _page(domain, "Contact", body)
    if path == "/about/":
        return 200, html, _page(domain, "About", "<p>We are based in Pune, India.</p>")
    if path == "/terms/":
        return 200, html, _page(domain, "Terms", f"<p>{site.terms}</p>")
    if path == "/category/guest-posts/":
        items = "".join(f'<h2><a href="{p}">Part {i}</a></h2>'
                        for i, p in enumerate(article_paths(), 1))  # fmt: skip
        return 200, html, _page(domain, "Guest posts", items)
    if path in article_paths():
        number = article_paths().index(path)
        links = []
        for i in range(site.links_per_article):
            rel = site.rel(i)
            attr = f' rel="{rel}"' if rel else ""
            links.append(f'<a href="https://partner{number}{i}.com/page"{attr}>source {i}</a>')
        # the same partner linked again and again: counts once
        links += [link.replace("/page", f"/again{n}") for n in range(5) for link in links[:1]]
        body = "<p>" + " ".join(links) + "</p>"
        title = HOSTILE_TITLE if domain == "dofollow-garden.com" else "How we grew"
        return 200, html, _page(domain, f"{title}, part {number + 1}", body)
    return 404, html, "<h1>Not found</h1>"


class FakeSitesServer(ThreadingHTTPServer):
    """Also answers as SerpApi (``serpapi`` = saved response) and keeps a request log."""

    daemon_threads = True

    def __init__(self, address: tuple[str, int], serpapi: dict | None = None) -> None:
        super().__init__(address, _Handler)
        self.serpapi = serpapi
        self.requests: list[tuple[float, str, str, str]] = []  # time, method, host, path

    def start(self) -> FakeSitesServer:
        threading.Thread(target=self.serve_forever, daemon=True).start()
        return self

    def paths(self, domain: str) -> list[str]:
        return [p for _, _, h, p in self.requests if h.removeprefix("www.") == domain]


class _Handler(BaseHTTPRequestHandler):
    server: FakeSitesServer

    def _answer(self) -> None:
        host = (self.headers.get("Host") or "").split(":")[0]
        path = self.path.split("?", 1)[0]
        self.server.requests.append((time.time(), self.command, host, path))
        if self.server.serpapi is not None and path in ("/search.json", "/account.json"):
            import json

            account = {"api_key": "never-show-me", "total_searches_left": 100}
            data = account if path == "/account.json" else self.server.serpapi
            status, ctype, body = 200, "application/json", json.dumps(data)
        else:
            status, ctype, body = respond(host, path)
        payload = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        if status == 301:
            self.send_header("Location", body)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = _answer

    def log_message(self, *args) -> None:
        pass


def host_map(address: str) -> str:
    """Value for PROSPECTOR_TEST_HOSTS: every fake site (and its www.) -> ``address``."""
    names = [n for d in SITES for n in (d, f"www.{d}")]
    return ",".join(f"{n}={address}" for n in names)


def search_response() -> dict:
    """What SerpApi would return for these sites: with noise, duplicates and a blocked site."""
    links = [f"http://{d}/write-for-us/?utm_source=x" for d in SITES]
    links += ["https://www.facebook.com/groups/guestposts", "http://www.dofollow-garden.com/blog"]
    return {
        "search_metadata": {"status": "Success"},
        "organic_results": [
            {"position": i, "title": f"Result {i}", "link": link} for i, link in enumerate(links, 1)
        ],
    }


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8080
    print(f"fake sites on port {port}: {', '.join(SITES)}", flush=True)
    FakeSitesServer(("0.0.0.0", port)).serve_forever()
