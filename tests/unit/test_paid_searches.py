"""BUG-03, BUG-04: no search is paid twice, and none is forgotten in the budget."""

from __future__ import annotations

import asyncio
import contextlib
import threading
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx

from prospector.config import AppConfig
from prospector.discovery.providers.base import (
    NoAnswerError,
    QuotaExceededError,
    SearchPage,
    SearchProvider,
    SearchProviderError,
    SearchResult,
)
from prospector.discovery.providers.dataforseo import DataForSeoProvider
from prospector.discovery.providers.serpapi import SerpApiProvider
from prospector.discovery.service import DiscoveryService
from prospector.storage.db import make_session_factory, session_scope
from prospector.storage.models import SearchQuery
from prospector.storage.repositories import Repos, Reservation

NOW = datetime(2026, 5, 10, 12, tzinfo=UTC)


def config(budget: int = 50, pages: int = 1, footprints: int = 1) -> AppConfig:
    return AppConfig(
        niches=["seo"],
        footprints=[f"write for us {n}" for n in range(footprints)],
        search={"max_pages": pages, "monthly_budget": budget, "variants": ["phrase"]},
    )


class Provider(SearchProvider):
    name = "fake"

    def __init__(self, answer=None, pages: int = 1) -> None:
        self.answer, self.pages_per_request = answer, pages
        self.sent: list[str] = []

    def estimate_cost(self, query: str) -> float:
        return 0.002

    async def search(self, query: str, page: int = 1) -> SearchPage:
        self.sent.append(query)
        if isinstance(self.answer, BaseException):
            raise self.answer
        if self.answer is not None:
            await self.answer()
        found = [SearchResult(url=f"https://site{len(self.sent)}.com/write-for-us/")]
        return SearchPage(results=found, page_counts=(1,), cost_usd=0.002)


@pytest.fixture
def factory(engine):
    return make_session_factory(engine)


def rows(factory) -> list[tuple[str, str | None]]:
    with session_scope(factory) as s:
        return [(r.state, r.cycle) for r in s.query(SearchQuery).order_by(SearchQuery.id)]


def used(factory, now: datetime = NOW) -> int:
    with session_scope(factory) as s:
        return Repos(s).search_queries.count_this_cycle("fake", now=now)


def service(factory, provider, cfg=None, now: datetime = NOW) -> DiscoveryService:
    return DiscoveryService(cfg or config(), factory, provider, clock=lambda: now)


# --------------------------------------------------------------------------- BUG-03


async def test_two_searches_at_once_pay_once(factory) -> None:
    second = Provider()

    async def meanwhile() -> None:  # the first one is still waiting for its answer
        report = await service(factory, second).run()
        assert report.requests_sent == 0

    first = Provider(answer=meanwhile)
    await service(factory, first).run()
    assert len(first.sent) == 1 and second.sent == []
    assert used(factory) == 1 and rows(factory) == [("done", "2026-05")]


async def test_programs_share_one_budget(factory) -> None:
    other = Provider()

    async def meanwhile() -> None:
        await service(factory, other, config(budget=3, footprints=6)).run()

    first = Provider(answer=meanwhile)
    report = await service(factory, first, config(budget=3, footprints=6)).run()
    assert len(first.sent) + len(other.sent) == 3 == used(factory)
    assert report.budget_exhausted


def test_the_database_refuses_a_second_reservation(factory) -> None:
    """Many threads at the same moment, each like a program of its own."""
    if factory.kw["bind"].dialect.name != "postgresql":
        pytest.skip("needs a real database server")
    got: list[Reservation] = []
    start = threading.Barrier(8)

    def claim() -> None:
        start.wait()
        with session_scope(factory) as s:
            got.append(Repos(s).search_queries.reserve("q", "fake", [1, 2], 100, now=NOW))

    threads = [threading.Thread(target=claim) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert got.count(Reservation.OK) == 1 and got.count(Reservation.TAKEN) == 7
    assert used(factory) == 2


async def test_pages_that_were_not_billed_are_free_again(factory) -> None:
    provider = Provider(pages=3)
    await service(factory, provider, config(pages=3)).run()
    assert rows(factory) == [("done", "2026-05")]  # three reserved, one billed


# --------------------------------------------------------------------------- BUG-04


async def test_a_search_without_answer_counts(factory) -> None:
    lost = Provider(answer=NoAnswerError("no answer (ReadTimeout)"))
    report = await service(factory, lost).run()
    assert (report.requests_sent, report.cost_usd, report.provider_errors) == (1, 0.002, 1)
    assert used(factory) == 1 and rows(factory) == [("no_answer", None)]
    # later it may be tried again, and that one counts as well
    again = Provider()
    await service(factory, again).run()
    assert len(again.sent) == 1 and used(factory) == 2
    assert rows(factory) == [("no_answer", None), ("done", "2026-05")]


async def test_lost_searches_cannot_exceed_the_budget(factory) -> None:
    for _ in range(5):
        lost = Provider(answer=NoAnswerError("no answer"))
        await service(factory, lost, config(budget=2)).run()
    assert used(factory) == 2


@pytest.mark.parametrize("error", [SearchProviderError("cannot connect"), QuotaExceededError("0")])
async def test_a_search_that_was_never_sent_does_not_count(factory, error) -> None:
    with contextlib.suppress(QuotaExceededError):
        await service(factory, Provider(answer=error)).run()
    assert used(factory) == 0 and rows(factory) == []


async def test_a_killed_program_does_not_block_the_search_for_ever(factory) -> None:
    killed = Provider(answer=asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await service(factory, killed).run()
    assert rows(factory) == [("no_answer", None)]  # stopped, but in time to say so

    with session_scope(factory) as s:  # no time for anything: power cut
        Repos(s).search_queries.reserve("other", "fake", [1], 100, now=NOW)
    with session_scope(factory) as s:
        repo = Repos(s).search_queries
        soon, later = NOW + timedelta(minutes=5), NOW + timedelta(hours=1)
        assert repo.reserve("other", "fake", [1], 100, now=soon) is Reservation.TAKEN
        assert repo.reserve("other", "fake", [1], 100, now=later) is Reservation.OK
        assert repo.count_this_cycle("fake", now=later) == 3


async def test_a_new_month_starts_again(factory) -> None:
    await service(factory, Provider()).run()
    june = datetime(2026, 6, 1, 0, 5, tzinfo=UTC)
    provider = Provider()
    await service(factory, provider, now=june).run()
    assert len(provider.sent) == 1 and used(factory, june) == 1


@respx.mock
@pytest.mark.parametrize(
    ("error", "lost"),
    [
        (httpx.ReadTimeout("x"), True),
        (httpx.RemoteProtocolError("x"), True),
        (httpx.ConnectError("x"), False),
        (httpx.ConnectTimeout("x"), False),
    ],
)
async def test_providers_know_whether_a_search_was_sent(error, lost) -> None:
    async def no_wait(_s: float) -> None:
        return None

    respx.route().mock(side_effect=error)
    async with httpx.AsyncClient() as client:
        for provider in (
            DataForSeoProvider("a", "b", client=client, sleep=no_wait),
            SerpApiProvider("k", client=client, sleep=no_wait),
        ):
            with pytest.raises(SearchProviderError) as caught:
                await provider.search("q")
            assert isinstance(caught.value, NoAnswerError) is lost, provider.name
