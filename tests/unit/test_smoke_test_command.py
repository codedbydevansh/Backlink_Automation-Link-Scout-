"""``prospector smoke-test``: the limits hold, and repeating it costs nothing."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from prospector import smoke
from prospector.config import AppConfig, AppContext, CrawlConfig, load_settings
from prospector.discovery.providers.base import SearchPage, SearchProvider, SearchResult
from prospector.queue.checkpoint import RunRepo
from prospector.queue.jobs import WorkerContext, set_worker_context
from prospector.queue.workers import make_worker
from prospector.smoke import MAX_PAGES, MAX_SEARCHES, Ledger, SmokeTestError, run_smoke_test
from prospector.storage import migrate
from prospector.storage.db import make_engine, make_session_factory, session_scope
from prospector.storage.models import SiteStatus
from prospector.storage.repositories import Repos

LINKS = [f"https://site{i}.com/write-for-us" for i in range(9)]


class CountingProvider(SearchProvider):
    name = "serpapi"

    def __init__(self, left: int = 90, fail: bool = False) -> None:
        self.left, self.fail, self.sent = left, fail, 0

    async def search(self, query: str, page: int = 1) -> SearchPage:
        self.sent += 1
        self.left -= 1
        if self.fail:
            raise RuntimeError("crash right after sending")
        raw = {"organic_results": [{"link": u} for u in ["https://facebook.com/x", *LINKS]]}
        return SearchPage([SearchResult(r["link"]) for r in raw["organic_results"]], raw=raw)

    async def remaining_searches(self) -> int | None:
        return self.left


@pytest.fixture
def ctx(tmp_path: Path, monkeypatch, conn):
    monkeypatch.setenv("PROSPECTOR_DATA_DIR", str(tmp_path / "data"))
    url = f"sqlite:///{(tmp_path / 's.db').as_posix()}"
    migrate.upgrade(url)
    factory = make_session_factory(make_engine(url))
    config = AppConfig(niches=["x"], footprints=["y"], crawl=CrawlConfig(max_retries=3))
    settings = load_settings(database_url=url, user_agent_contact_email="ops@corp.com")
    crawled: list[str] = []

    def handler(domain: str, run_id: str, wc) -> str:
        crawled.append(domain)
        with session_scope(factory) as s:
            assert RunRepo(s).get(run_id).max_pages == MAX_PAGES
            repos = Repos(s)
            site = repos.websites.get(domain)
            if domain == "site1.com":
                repos.websites.set_status(site.id, SiteStatus.SKIPPED, skip_reason="robots")
                return "skipped"
            if domain == "site2.com":
                raise TimeoutError("slow")
            repos.websites.set_status(site.id, SiteStatus.CRAWLED)
            repos.link_policies.save_classification(site.id, final_label="dofollow")
        return "crawled"

    set_worker_context(WorkerContext(config, factory, conn, handler))
    real_wait = smoke.wait_for_run

    def wait(*args, **kwargs):
        make_worker(conn, simple=True).work(burst=True, logging_level="ERROR")
        return real_wait(*args, **kwargs)

    monkeypatch.setattr(smoke, "wait_for_run", wait)
    monkeypatch.setattr(smoke.Worker, "count", lambda connection: 1)
    app_ctx = AppContext(settings=settings, config=config)

    def run(provider: SearchProvider | None):
        return run_smoke_test(app_ctx, factory, conn, lambda line: None, provider=provider)

    yield run, crawled, tmp_path / "data" / "smoke-test", factory
    set_worker_context(None)


def test_one_search_five_sites_then_free_repeats(ctx) -> None:
    run, crawled, folder, _ = ctx
    provider = CountingProvider()
    first = run(provider)
    assert first.ok and provider.sent == 1
    assert (first.left_before, first.left_after, first.searches_total) == (90, 89, 1)
    assert crawled == [f"site{i}.com" for i in range(5)]  # not facebook, not a sixth, no retry
    assert first.csv_rows == 3
    reasons = {s["domain"]: s["reason"] for s in first.sites}
    assert reasons["site1.com"] == "robots" and "TimeoutError" in reasons["site2.com"]

    crawled.clear()
    second = run(None)  # no provider, no key: only the saved response can be used
    assert (second.searches_this_run, second.searches_total) == (0, 1)
    assert crawled == ["site0.com", "site2.com", "site3.com", "site4.com"]  # never the skipped one
    assert not any(second.duplicates.values())
    assert second.counts["websites"] == first.counts["websites"] == 9


def test_search_limit_counts_crashed_searches(ctx) -> None:
    run, _, folder, _ = ctx
    provider = CountingProvider(fail=True)
    for _ in range(MAX_SEARCHES):
        with pytest.raises(RuntimeError):
            run(provider)
    with pytest.raises(SmokeTestError, match="already used its 3 searches"):
        run(provider)
    assert provider.sent == MAX_SEARCHES
    assert json.loads((folder / "ledger.json").read_text())["searches_sent"] == 3


def test_needs_three_searches_on_the_account(ctx) -> None:
    run, *_ = ctx
    provider = CountingProvider(left=2)
    with pytest.raises(SmokeTestError, match="2 searches left"):
        run(provider)
    assert provider.sent == 0


def test_no_worker_means_nothing_is_spent(ctx, monkeypatch) -> None:
    run, *_ = ctx
    monkeypatch.setattr(smoke.Worker, "count", lambda connection: 0)
    provider = CountingProvider()
    with pytest.raises(SmokeTestError, match="docker compose up -d worker"):
        run(provider)
    assert provider.sent == 0


def test_an_edited_ledger_cannot_add_sites(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path / "ledger.json", domains=[f"s{i}.com" for i in range(20)])
    assert len(smoke._choose_sites(SearchPage(), None, ledger)) == smoke.MAX_SITES


def test_saved_response_without_results_is_replaced(ctx) -> None:
    """The first live search came back without a usable link; replaying it is pointless."""
    run, _, folder, _ = ctx
    Ledger(folder / "ledger.json", searches_sent=1).save()
    (folder / "search-serpapi.json").write_text('{"organic_results": []}', encoding="utf-8")
    provider = CountingProvider()
    result = run(provider)
    assert provider.sent == 1 and result.searches_total == 2  # still within the limit of 3
    assert (folder / "unusable-1-search-serpapi.json").is_file()
    run(None)
    assert provider.sent == 1
