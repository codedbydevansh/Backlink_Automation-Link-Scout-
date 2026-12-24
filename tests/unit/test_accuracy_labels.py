# ruff: noqa: E501  (the texts of the made-up pages)
"""The answer key: choosing and saving sites, and the page where a person labels them."""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

from prospector.accuracy.label_page import create_label_app, marked_copy
from prospector.accuracy.prepare import Candidate, candidates, ranked, save_site, save_sites
from prospector.accuracy.saved_web import NoWait, Recorder, Replay, SavedPages
from prospector.accuracy.store import IMPROVE, LOCKED, NO_PAGE, Answer, Key
from prospector.config import AppConfig
from prospector.crawler.pipeline import crawl_domain
from prospector.crawler.rate_limiter import DomainRateLimiter
from prospector.storage.repositories import Repos

CONFIG = AppConfig(
    niches=["seo"], footprints=["write for us"], crawl={"max_retries": 0, "js_fallback": False}
)
EMAIL = "a@b.co"
HTML = {"content-type": "text/html"}
GOOD = Answer("dofollow", NO_PAGE, "free", "ed@site.com")


# --------------------------------------------------------------------------- choice


def many() -> list[Candidate]:
    out = []
    for label, n in (("dofollow", 90), ("unknown", 80), ("mixed", 11), ("nofollow", 9)):
        out += [Candidate(f"{label}-{i}.com", label, f"niche{i % 5}", i % 3 == 0) for i in range(n)]
    return out


def test_the_choice_is_a_mix_and_can_be_repeated() -> None:
    first = ranked(many(), 60, seed=1)[:60]
    assert first == ranked(list(reversed(many())), 60, seed=1)[:60]
    assert first != ranked(many(), 60, seed=2)[:60]
    count = {name: sum(c.label == name for c in first) for name in WANTED_LABELS}
    assert count == {"dofollow": 24, "unknown": 18, "mixed": 9, "nofollow": 9}
    assert len({c.niche for c in first}) == 5
    assert 24 <= sum(c.low_confidence for c in first) <= 36
    assert len(ranked(many(), 60, seed=1)) == len(many())  # the others stand by


WANTED_LABELS = ("dofollow", "unknown", "mixed", "nofollow")


def test_rare_labels_are_replaced() -> None:
    found = [c for c in many() if c.label in ("dofollow", "unknown")]
    assert len({c.domain for c in ranked(found, 60, seed=1)[:60]}) == 60


def test_candidates_come_from_the_automatic_label(repos: Repos) -> None:
    site = repos.websites.upsert("site.com", status="crawled", niche="seo")
    repos.link_policies.save_classification(
        site, final_label="dofollow", confidence=0.5, needs_review=True, stated_policy="dofollow"
    )
    repos.link_policies.apply_review(site, "nofollow", None)  # by hand, perhaps by accident
    skipped = repos.websites.upsert("skipped.com", status="skipped")
    repos.link_policies.upsert(skipped, final_label="dofollow", confidence=0.9)
    assert candidates(repos.session) == [Candidate("site.com", "dofollow", "seo", True)]


# ---------------------------------------------------------------------------- split


def test_the_split_is_even_fixed_and_not_visible_in_the_order(tmp_path) -> None:
    key = Key(tmp_path)
    key.choose([f"s{i}.com" for i in range(61)], seed=5)
    parts = list(key.split.values())
    assert parts.count(IMPROVE) == 30 and parts.count(LOCKED) == 31
    assert 10 < sum(p == LOCKED for p in parts[:31]) < 21  # mixed, not one block
    assert Key.load(tmp_path).split == key.split
    with pytest.raises(ValueError, match="already"):
        key.choose(["other.com"], seed=6)


def test_answers_survive(tmp_path) -> None:
    key = Key(tmp_path)
    key.choose(["a.com", "b.com"], seed=1)
    key.save_answer("a.com", None)
    key.save_answer("a.com", GOOD)
    key.save_answer("b.com", None)
    again = Key.load(tmp_path)
    assert again.answers == {"a.com": GOOD} and again.skipped == ["b.com"]
    assert list(again.answered(key.split["a.com"])) == ["a.com"]
    with pytest.raises(KeyError):
        key.save_answer("other.com", GOOD)
    with pytest.raises(KeyError):
        key.pages("../../etc")


# ------------------------------------------------------------------------- saved web


class Site:
    def __init__(self) -> None:
        self.asked: list[str] = []
        self.down = False
        self.pages = {
            "/": '<a href="/write-for-us/">Write for us</a><a href="/category/guest-posts/">Guest posts</a>'
            '<a href="/contact/">Contact</a>',
            "/write-for-us/": "<main><h1>Write for us</h1><p>We accept guest posts. Send your draft.</p></main>",
            "/contact/": "<p>ed@site.com</p>",
            "/category/guest-posts/": "".join(
                f'<h2><a href="/how-to-grow-part-{i}/">P{i}</a></h2>' for i in range(9)
            ),
            **{f"/how-to-grow-part-{i}/": f'<article><p>{"word " * 40}<a href="https://p{i}.com/">x</a></p></article>'
               for i in range(9)},
        }  # fmt: skip

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request.url.path)
        if self.down:
            raise httpx.ConnectError("offline")
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private/\nCrawl-delay: 7")
        if (text := self.pages.get(request.url.path)) is None:
            return httpx.Response(404, headers=HTML)
        return httpx.Response(200, headers=[*HTML.items(), ("x-robots-tag", "noindex"),
                                            ("set-cookie", "secret=1")], text=text)  # fmt: skip


class Clock:
    def __init__(self) -> None:
        self.now, self.slept = 0.0, []

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


async def test_a_saved_site_can_be_crawled_again_offline(tmp_path) -> None:
    site, clock = Site(), Clock()
    limiter = DomainRateLimiter(2, 5, clock=lambda: clock.now, sleep=clock.sleep)
    problem = await save_site(
        "site.com", tmp_path, CONFIG, EMAIL, live=httpx.MockTransport(site), limiter=limiter
    )
    assert problem is None
    assert len(site.asked) == len(set(site.asked))  # nothing twice, although two crawls ask
    assert min(clock.slept) >= 6.9 and len(clock.slept) == len(site.asked) - 1  # their Crawl-delay
    index = (tmp_path / "pages" / "site.com" / "index.json").read_text()
    assert "secret" not in index  # no cookies

    site.down = True
    replay = Replay(SavedPages(tmp_path / "pages" / "site.com"))
    result = await crawl_domain(
        "site.com", CONFIG, EMAIL, log_fetch=lambda *_: None, transport=replay, limiter=NoWait()
    )
    assert result.pages["guidelines"].final_url == "https://site.com/write-for-us/"
    assert len(result.articles) == 5 and result.articles[0].headers["x-robots-tag"] == "noindex"
    assert replay.missing == []


async def test_what_was_not_saved_is_told(tmp_path) -> None:
    replay = Replay(SavedPages(tmp_path))
    async with httpx.AsyncClient(transport=replay) as client:
        assert (await client.get("https://site.com/new/")).status_code == 404
    assert replay.missing == ["https://site.com/new/"]


async def test_a_short_outage_is_not_saved_as_the_truth(tmp_path) -> None:
    site = Site()
    site.down = True
    recorder = Recorder(SavedPages(tmp_path), httpx.MockTransport(site), DomainRateLimiter(0, 0), 5)
    async with httpx.AsyncClient(transport=recorder) as client:
        with pytest.raises(httpx.ConnectError):
            await client.get("https://site.com/")
        with pytest.raises(httpx.ConnectError):  # replaying it gives the same error
            SavedPages(tmp_path).answer("https://site.com/")
        site.down = False
        assert (await client.get("https://site.com/")).status_code == 200
        for n in range(6):
            last = await client.get(f"https://site.com/{n}/")
        assert last.headers["x-not-saved"] == "limit" and len(site.asked) == 5


async def test_sites_that_cannot_be_used_are_replaced(tmp_path) -> None:
    tried = []

    async def save(domain, *_args) -> str | None:
        tried.append(domain)
        return "skipped: terms" if domain.endswith("3.com") else None

    order = [Candidate(f"s{i}.com", "dofollow", "", False) for i in range(9)]
    usable = await save_sites(
        order, Key(tmp_path), 5, CONFIG, EMAIL, at_once=1, say=lambda _: None, save=save
    )
    assert usable == ["s0.com", "s1.com", "s2.com", "s4.com", "s5.com"] and len(tried) == 6


# ------------------------------------------------------------------------ label page


@pytest.fixture
async def key(tmp_path) -> Key:
    key, clock = Key(tmp_path), Clock()
    limiter = DomainRateLimiter(0, 0, clock=lambda: clock.now, sleep=clock.sleep)
    for domain in ("site.com", "b.com"):
        live = httpx.MockTransport(Site())
        await save_site(domain, tmp_path, CONFIG, EMAIL, live=live, limiter=limiter)
    key.choose(["site.com", "b.com"], seed=1)
    return key


@pytest.fixture
def client(key) -> TestClient:
    base = "http://127.0.0.1:8750"
    return TestClient(create_label_app(key), base_url=base, headers={"origin": base})


FORM = {"label": "mixed", "guest_page": NO_PAGE, "pricing": "paid", "email": " Ed@Site.com "}


def test_labelling(client, key) -> None:
    assert "Start" in client.get("/").text
    n = key.domains.index("site.com") + 1
    text = client.get(f"/site/{n}").text
    assert "https://site.com/write-for-us/" in text and text.count("copy with marked links") >= 6
    answer = client.post(f"/site/{n}", data=FORM, follow_redirects=False)
    assert answer.status_code == 303
    assert Key.load(key.folder).answers["site.com"] == Answer(
        "mixed", NO_PAGE, "paid", "ed@site.com"
    )
    assert client.get("/").url.path == f"/site/{3 - n}"  # the open one
    client.post(f"/site/{3 - n}", data={"skip": "1"})
    assert "labels done" in client.get("/").text
    assert 'value="mixed" checked' in client.get(f"/site/{n}").text  # can be changed later


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"label": ""}, "what happens to the links"),
        ({"guest_page": "other", "other_page": "site.com/x"}, "full address"),
        ({"pricing": "cheap"}, "price"),
        ({"email": "nobody"}, "e-mail"),
    ],
)
def test_incomplete_answers_are_not_saved(client, key, change, message) -> None:
    text = client.post("/site/1", data=FORM | change).text
    assert message in text and key.answers == {}


def test_the_page_never_tells_what_the_workflow_thinks(client, key) -> None:
    """Only question texts may contain these words, and they are the same for every site."""
    pages = [client.get(f"/site/{n}").text for n in (1, 2)]
    for word in ("confidence", "predict", "improve", "locked", "guest category", "score"):
        assert not any(word in p.lower() for p in pages), word
    for word in ("dofollow", "nofollow", "mixed", "unknown"):  # only in the options
        assert pages[0].lower().count(word) == pages[1].lower().count(word), word
    assert '" checked' not in pages[0]  # nothing is suggested
    assert "split" in (key.folder / "sites.json").read_text()  # stored, not shown


def test_the_label_page_is_for_this_computer_only(client) -> None:
    assert client.get("/", headers={"host": "evil.example"}).status_code == 400
    foreign = client.post("/site/1", data=FORM, headers={"origin": "http://evil.example"})
    assert foreign.status_code == 403
    policy = client.get("/site/1").headers["content-security-policy"]
    assert "default-src 'none'" in policy and "script" not in policy
    assert client.get("/copy/1?url=file:///etc/passwd").status_code == 404
    assert client.get("/site/99", follow_redirects=False).headers["location"] == "/"


def test_a_marked_copy_is_harmless_and_shows_every_rel() -> None:
    source = """<html><head><meta name="robots" content="index, nofollow"><script>bad()</script></head>
    <body onload="bad()"><nav><a href="/">Home</a></nav><article><h1 style="x">T</h1>
    <p>Text <a href="https://a.com/" onclick="bad()">one</a> <a rel="ugc,nofollow" href="https://b.com/">two</a>
    <a href="/inside/">three</a> <a href="javascript:bad()">four</a> &lt;script&gt;x&lt;/script&gt;</p>
    <img src="https://track.er/x.gif"><iframe src="https://evil.example"></iframe>
    <form action="https://evil.example"><input name="q"></form><!-- <script>bad()</script> -->
    </article></body></html>"""
    copy = marked_copy("https://site.com/p/", source, [("x-robots-tag", "noindex")], "site.com")
    for bad in (
        "<script",
        "bad()",
        "onclick",
        "onload",
        "<img",
        "<iframe",
        "<form",
        "<input",
        "javascript:",
    ):
        assert bad not in copy, bad
    assert "&lt;script&gt;x&lt;/script&gt;" in copy
    assert '<span class="rel yes" id="link1">no rel</span>' in copy.split("one</a>")[1][:60]
    assert "rel=&quot;ugc,nofollow&quot;" in copy.split("two</a>")[1][:80]
    assert "rel" not in copy.split("three</a>")[1][:12]  # the site's own links need none
    assert "robots: index, nofollow; header: noindex" in copy
