"""Discovery service with an in-memory fake provider (no network)."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from prospector.config import AppConfig, CrawlConfig, SearchConfig
from prospector.discovery.providers.base import (
    AuthError,
    QuotaExceededError,
    SearchPage,
    SearchProvider,
    SearchProviderError,
    SearchResult,
)
from prospector.discovery.seeds import Seed
from prospector.discovery.service import DiscoveryService
from prospector.storage.db import make_session_factory, session_scope
from prospector.storage.models import CrawlLog, SearchQuery, Website
from prospector.storage.repositories import Repos

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)


class FakeProvider(SearchProvider):
    name = "fake"

    def __init__(self, pages=None, default=None, errors=None) -> None:
        self.pages = pages or {}  # (query, page) -> SearchPage
        self.default = default or SearchPage([], has_more=False)
        self.errors = errors or {}  # (query, page) -> exception
        self.calls: list[tuple[str, int]] = []

    async def search(self, query: str, page: int = 1) -> SearchPage:
        self.calls.append((query, page))
        if (query, page) in self.errors:
            raise self.errors[(query, page)]
        return self.pages.get((query, page), self.default)


def results(*urls: str, has_more: bool = False) -> SearchPage:
    return SearchPage([SearchResult(u) for u in urls], has_more=has_more)


def full_page(prefix: str, has_more: bool = True) -> SearchPage:
    return results(*[f"https://{prefix}{i}.com/write-for-us" for i in range(10)], has_more=has_more)


def make_config(**search) -> AppConfig:
    return AppConfig(
        niches=["digital marketing", "ai services"],
        footprints=["write for us"],
        search=SearchConfig(**{"max_pages": 3, "monthly_budget": 100, **search}),
        crawl=CrawlConfig(recrawl_after_days=30),
        blocklist=["spam-network.com"],
    )


@pytest.fixture
def factory(engine):
    return make_session_factory(engine)


def service(config, factory, provider, now=NOW) -> DiscoveryService:
    return DiscoveryService(config, factory, provider, run_id="run-1", clock=lambda: now)


def count(factory, model, *where) -> int:
    with session_scope(factory) as s:
        return s.execute(select(func.count()).select_from(model).where(*where)).scalar_one()


Q = '"write for us" digital marketing'


async def test_paging_and_storage(factory) -> None:
    provider = FakeProvider(
        pages={
            (Q, 1): full_page("a"),
            (Q, 2): results("https://www.b1.com/", "https://blog.b2.co.in/x", has_more=False),
        }
    )
    report = await service(make_config(), factory, provider).run(niche="digital marketing")

    assert provider.calls[:2] == [(Q, 1), (Q, 2)]  # stopped after the short page
    assert (Q, 3) not in provider.calls
    assert report.queries_planned == 3  # one niche x one footprint x 3 variants
    assert report.requests_sent == 4  # 2 pages for Q + 1 each for the other two variants
    assert report.new_sites == 12
    with session_scope(factory) as s:
        site = Repos(s).websites.get("b2.co.in")
        assert site.status == "new" and site.niche == "digital marketing"
    assert count(factory, SearchQuery) == 4
    assert count(factory, CrawlLog, CrawlLog.stage == "search") == 4


async def test_second_run_in_same_month_costs_nothing(factory) -> None:
    provider = FakeProvider(default=full_page("c", has_more=True))
    cfg = make_config(max_pages=2)
    first = await service(cfg, factory, provider).run()
    paid = len(provider.calls)
    assert paid == first.requests_sent == 2 * 3 * 2  # niches x variants x pages

    second = await service(cfg, factory, provider, now=NOW + timedelta(days=5)).run()
    assert len(provider.calls) == paid  # nothing new was sent
    assert second.requests_sent == 0 and second.requests_cached == paid
    assert count(factory, Website) == first.new_sites  # no duplicates


async def test_next_month_runs_again(factory) -> None:
    provider = FakeProvider()
    cfg = make_config(max_pages=1)
    await service(cfg, factory, provider).run(niche="ai services")
    await service(cfg, factory, provider, now=datetime(2027, 1, 2, tzinfo=UTC)).run(
        niche="ai services"
    )
    assert len(provider.calls) == 6


async def test_cached_short_page_stops_paging(factory) -> None:
    provider = FakeProvider(pages={(Q, 1): results("https://x1.com")})
    cfg = make_config()
    await service(cfg, factory, provider).run(niche="digital marketing")
    provider.calls.clear()
    await service(cfg, factory, provider).run(niche="digital marketing")
    assert provider.calls == []  # page 1 cached with < 10 results -> no page 2 request


async def test_monthly_budget_is_respected(factory) -> None:
    provider = FakeProvider(default=full_page("d", has_more=True))
    report = await service(make_config(monthly_budget=5), factory, provider).run()
    assert len(provider.calls) == 5
    assert report.budget_exhausted
    assert report.budget_used == 5 and report.budget_limit == 5

    # budget spent earlier this month (another run) counts too
    provider.calls.clear()
    report = await service(make_config(monthly_budget=5), factory, provider).run()
    assert provider.calls == [] and report.budget_exhausted


async def test_filters_blocklist_invalid_duplicates(factory) -> None:
    provider = FakeProvider(
        pages={
            (Q, 1): results(
                "https://medium.com/@x/post",
                "https://www.facebook.com/groups/g",
                "https://spam-network.com/a",
                "https://good.com/a",
                "https://www.good.com/b",
                "javascript:void(0)",
                "http://192.168.1.1/",
            )
        }
    )
    report = await service(make_config(), factory, provider).run(niche="digital marketing")
    assert report.blocked == 3
    assert report.invalid == 2
    assert report.duplicates == 1
    assert report.new_sites == 1


async def test_seeds_are_merged_first(factory) -> None:
    provider = FakeProvider(pages={(Q, 1): results("https://seeded.com/write-for-us")})
    seeds = [
        Seed("https://www.seeded.com", "seo", "csv:seeds.csv"),
        Seed("other-seed.org", None, "csv:seeds.csv"),
        Seed("not a domain", None, "csv:seeds.csv"),
    ]
    report = await service(make_config(), factory, provider).run(
        niche="digital marketing", seeds=seeds
    )
    assert report.seeds_seen == 3
    assert report.duplicates == 1 and report.invalid == 1
    with session_scope(factory) as s:
        repo = Repos(s).websites
        assert repo.get("seeded.com").niche == "seo"  # seed niche wins
        assert repo.get("other-seed.org").niche == "digital marketing"  # run niche as default


async def test_recently_crawled_skipped_old_ones_requeued(factory) -> None:
    with session_scope(factory) as s:
        repo = Repos(s).websites
        repo.upsert("fresh.com", status="crawled", last_crawled=NOW - timedelta(days=3))
        repo.upsert("stale.com", status="crawled", last_crawled=NOW - timedelta(days=45))
        repo.upsert("waiting.com", status="new", niche="old niche")
        repo.upsert("robots-skipped.com", status="skipped", skip_reason="robots")
    provider = FakeProvider(
        pages={
            (Q, 1): results(
                "https://fresh.com",
                "https://stale.com",
                "https://waiting.com",
                "https://robots-skipped.com",
            )
        }
    )
    report = await service(make_config(), factory, provider).run(niche="digital marketing")
    assert report.recently_crawled == 1
    assert report.requeued_sites == 1
    assert report.already_queued == 1
    assert report.ruled_out == 1
    with session_scope(factory) as s:
        repo = Repos(s).websites
        assert repo.get("fresh.com").status == "crawled"
        assert repo.get("stale.com").status == "new"
        skipped = repo.get("robots-skipped.com")
        assert skipped.status == "skipped" and skipped.skip_reason == "robots"  # never again
        assert repo.get("waiting.com").niche == "old niche"  # first niche kept
        assert repo.get("stale.com").niche == "digital marketing"  # filled in when empty


async def test_provider_error_moves_on(factory) -> None:
    provider = FakeProvider(
        pages={('intitle:"write for us" digital marketing', 1): results("https://ok.com")},
        errors={(Q, 1): SearchProviderError("SerpAPI: server error (HTTP 500)")},
    )
    report = await service(make_config(), factory, provider).run(niche="digital marketing")
    assert report.provider_errors == 1
    assert report.new_sites == 1
    assert count(factory, SearchQuery, SearchQuery.query == Q) == 0  # failed: not "paid"
    assert count(factory, CrawlLog, CrawlLog.status == "error") == 1


async def test_fatal_error_aborts(factory) -> None:
    provider = FakeProvider(errors={(Q, 1): AuthError("bad key")})
    with pytest.raises(AuthError):
        await service(make_config(), factory, provider).run(niche="digital marketing")
    assert len(provider.calls) == 1


async def test_results_already_paid_for_survive_an_empty_account(factory) -> None:
    """The quota ran out on the third search: the first two must keep their sites."""
    pages = {(Q, 1): full_page("p"), (Q, 2): full_page("q")}
    errors = {(Q, 3): QuotaExceededError("no searches left")}
    with pytest.raises(QuotaExceededError):
        await service(make_config(), factory, FakeProvider(pages, errors=errors)).run()
    assert count(factory, SearchQuery) == 2
    assert count(factory, Website) == 20


async def test_short_page_with_more_results_continues(factory) -> None:
    """Google often shows 8-9 organic results on a page that is not the last one."""
    short = results(*[f"https://n{i}.com/" for i in range(9)], has_more=True)
    provider = FakeProvider(pages={(Q, 1): short, (Q, 2): results("https://last.com/")})
    svc = service(make_config(), factory, provider)
    await svc.run(niche="digital marketing")
    assert (Q, 2) in provider.calls and (Q, 3) not in provider.calls

    again = FakeProvider()
    report = await service(make_config(), factory, again).run(niche="digital marketing")
    assert again.calls == [] and report.requests_cached == 4


class AccountProvider(FakeProvider):
    def __init__(self, left: int | Exception, **kw) -> None:
        super().__init__(**kw)
        self.left = left

    async def remaining_searches(self) -> int | None:
        if isinstance(self.left, Exception):
            raise self.left
        return self.left


async def test_plan_and_account_limit(factory) -> None:
    provider = AccountProvider(2, default=full_page("z"))
    svc = service(make_config(monthly_budget=50), factory, provider)
    plan = await svc.plan("ai services")
    assert (plan.planned, plan.budget_left, plan.account_left, plan.limit) == (9, 50, 2, 2)
    assert provider.calls == []  # planning is free
    report = await svc.run(niche="ai services", plan=plan)
    assert len(provider.calls) == 2 and report.budget_exhausted


async def test_plan_does_not_count_pages_already_run(factory) -> None:
    pages = {(Q, 1): full_page("a"), (Q, 2): results("https://b.com/")}
    await service(make_config(), factory, FakeProvider(pages=pages)).run("digital marketing")
    plan = await service(make_config(), factory, FakeProvider()).plan("digital marketing")
    assert (plan.planned, plan.already_run) == (0, 9)


async def test_failed_account_check_keeps_the_monthly_budget(factory) -> None:
    provider = AccountProvider(SearchProviderError("timeout"), default=full_page("z"))
    plan = await service(make_config(monthly_budget=4), factory, provider).plan()
    assert plan.account_left is None and plan.limit == 4
