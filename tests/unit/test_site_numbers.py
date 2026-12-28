"""Traffic, backlinks and spam score (paid) and domain age (free): cost, limits, storage."""

from __future__ import annotations

import json
from datetime import date, timedelta

import httpx
import pytest
import respx
from sqlalchemy import select
from typer.testing import CliRunner

from prospector import cli, site_numbers
from prospector.cli import app
from prospector.discovery.providers import NoAnswerError, QuotaExceededError
from prospector.discovery.providers.dataforseo import (
    API_BASE,
    NUMBERS,
    DataForSeoProvider,
    numbers_price,
)
from prospector.domain_age import SERVERS, registered_on
from prospector.site_numbers import price, update_numbers
from prospector.storage.db import make_session_factory, session_scope
from prospector.storage.models import AuditLog, SiteNumbers, Website, utcnow
from prospector.storage.repositories import Repos

VALUES = {
    "traffic": {"metrics": {"organic": {"etv": 1234.6, "count": 88}}},
    "link rank": {"rank": 41},
    "linking sites": {"referring_domains": 70, "referring_main_domains": 60},
    "backlinks": {"backlinks": 5_000_000_000},
    "spam score": {"spam_score": 0},
}


def body(what: str, domains: list[str], cost: float | None = None) -> dict:
    cost = numbers_price(what, len(domains)) if cost is None else cost
    items = [{"target": d, **VALUES[what]} for d in domains]
    task = {"status_code": 20000, "cost": cost, "result": [{"items": items}]}
    return {"status_code": 20000, "cost": cost, "tasks": [task]}


@pytest.fixture
def factory(engine):
    f = make_session_factory(engine)
    with session_scope(f) as s:
        for domain, page, status, excluded in (
            ("a.com", True, "crawled", False),
            ("b.org", True, "crawled", False),
            ("no-page.com", False, "crawled", False),
            ("skipped.com", True, "skipped", False),
            ("excluded.com", True, "crawled", True),
        ):
            repos = Repos(s)
            site = repos.websites.upsert(domain, status=status, excluded=excluded)
            if page:
                repos.guest_post_pages.upsert(site, f"https://{domain}/write")
    return f


@pytest.fixture
def paid(respx_mock):
    return {
        what: respx_mock.post(API_BASE + kind.path).mock(
            side_effect=lambda request, what=what: httpx.Response(
                200, json=body(what, json.loads(request.content)[0]["targets"])
            )
        )
        for what, kind in NUMBERS.items()
    }


@pytest.fixture
def registry(respx_mock):
    servers = {"services": [[["com"], ["http://old.test/", "https://rdap.test/v1/"]]]}
    respx_mock.get(SERVERS).respond(json=servers)
    events = [
        {"eventAction": "last changed", "eventDate": "2025-01-01T00:00:00Z"},
        {"eventAction": "registration", "eventDate": "2009-03-04T05:06:07Z"},
    ]
    return respx_mock.get("https://rdap.test/v1/domain/a.com").respond(json={"events": events})


async def _no_sleep(_seconds: float) -> None:
    return None


def run(factory, *, max_cost=1.0, provider=True, **more):
    client = DataForSeoProvider("me", "secret", sleep=_no_sleep, max_retries=1)
    return update_numbers(
        factory, client if provider else None, max_cost=max_cost, sleep=_no_sleep,
        transport=httpx.AsyncHTTPTransport(), **more,
    )  # fmt: skip


def stored(factory) -> dict[str, SiteNumbers]:
    with session_scope(factory) as s:
        stmt = select(Website.domain, SiteNumbers).join(
            SiteNumbers, SiteNumbers.website_id == Website.id
        )
        found = dict(s.execute(stmt).tuples().all())
        s.expunge_all()
        return found


def test_the_price_is_known_before() -> None:
    assert price(0) == 0
    assert price(100) == pytest.approx(0.012 + 0.012 + 4 * (0.024 + 0.0036))
    assert price(1001) == pytest.approx(price(1000) + price(1))  # a second round of requests


def test_only_sites_of_the_marketplace_and_only_once(factory, paid, registry) -> None:
    report = run(factory)
    assert (report.sites, report.dates, report.stopped) == (2, 1, None)
    assert report.cost_usd == pytest.approx(price(2))
    found = stored(factory)
    assert set(found) == {"a.com", "b.org"}
    a = found["a.com"]
    assert (a.traffic, a.keywords, a.link_rank, a.linking_sites, a.backlinks, a.spam_score) == (
        1235, 88, 41, 60, 5_000_000_000, 0,
    )  # fmt: skip
    assert a.registered_on == date(2009, 3, 4)
    assert found["b.org"].registered_on is None and found["b.org"].age_checked_at is not None
    sent = json.loads(paid["link rank"].calls[0].request.content)
    assert sent == [{"targets": ["a.com", "b.org"], "rank_scale": "one_hundred"}]

    again = run(factory)  # nothing is old yet: nothing is asked, nothing is paid
    assert again.cost_usd == 0 and all(route.call_count == 1 for route in paid.values())
    with session_scope(factory) as s:
        notes = [a.new for a in s.execute(select(AuditLog)).scalars()]
        s.get(
            SiteNumbers, s.scalar(select(Website.id).where(Website.domain == "a.com"))
        ).checked_at = utcnow() - timedelta(days=91)
    assert notes == [{"sites": 2, "cost_usd": round(price(2), 4), "dates": 1}]
    assert run(factory).sites == 1  # only the old one


def test_the_limit_is_checked_before_every_request(factory, paid, registry) -> None:
    limit = numbers_price("traffic", 2) + numbers_price("link rank", 2) + 0.001
    report = run(factory, max_cost=limit)
    assert "limit" in report.stopped and report.cost_usd <= limit
    assert [paid[w].call_count for w in NUMBERS] == [1, 1, 0, 0, 0]
    a = stored(factory)["a.com"]
    assert (a.traffic, a.link_rank, a.backlinks, a.checked_at) == (1235, 41, None, None)


def test_a_surprising_price_stops_everything(factory, paid, registry) -> None:
    paid["traffic"].mock(return_value=httpx.Response(200, json=body("traffic", ["a.com"], 0.5)))
    report = run(factory)
    assert "instead of" in report.stopped and report.cost_usd == 0.5
    assert paid["link rank"].call_count == 0
    assert stored(factory)["a.com"].traffic == 1235  # it was paid for


def test_what_was_paid_is_kept_when_a_later_request_fails(factory, paid, registry) -> None:
    paid["link rank"].mock(side_effect=httpx.ReadTimeout("late"))
    with pytest.raises(NoAnswerError):
        run(factory)
    assert paid["link rank"].call_count == 1  # it may have been charged: not sent again
    assert stored(factory)["a.com"].traffic == 1235
    with session_scope(factory) as s:
        cost = s.execute(select(AuditLog)).scalars().one().new["cost_usd"]
    assert cost == pytest.approx(numbers_price("traffic", 2), abs=1e-4)


def test_a_second_try_does_not_pay_for_saved_numbers(factory, paid, registry) -> None:
    """2026-12-28: the account's daily limit stopped a purchase after three of five answers,
    and the next try bought those three again."""
    works = paid["backlinks"].side_effect
    over = {"status_code": 40203, "status_message": "The money limit per day has been exceeded."}
    paid["backlinks"].mock(return_value=httpx.Response(200, json={**over, "tasks": None}))
    # b.org is not in this answer: that was paid for too
    paid["traffic"].mock(return_value=httpx.Response(200, json=body("traffic", ["a.com"])))
    with pytest.raises(QuotaExceededError):
        run(factory)
    calls = {what: route.call_count for what, route in paid.items()}
    with session_scope(factory) as s:
        s.add(site := Website(domain="new.org", status="crawled"))
        s.flush()
        Repos(s).guest_post_pages.upsert(site.id, "https://new.org/write")

    paid["backlinks"].mock(side_effect=works, return_value=None)
    paid["traffic"].mock(return_value=httpx.Response(200, json=body("traffic", ["new.org"])))
    report = run(factory)
    first = ("traffic", "link rank", "linking sites")
    for what, route in paid.items():
        assert route.call_count == calls[what] + 1
        asked = json.loads(route.calls[-1].request.content)[0]["targets"]
        assert asked == (["new.org"] if what in first else ["a.com", "b.org", "new.org"]), what
    assert report.sites == 3 and report.stopped is None
    assert report.cost_usd == pytest.approx(
        sum(numbers_price(what, 1 if what in first else 3) for what in NUMBERS)
    )
    found = stored(factory)
    assert (found["a.com"].traffic, found["a.com"].backlinks) == (1235, 5_000_000_000)
    assert all(found[d].checked_at for d in ("a.com", "b.org", "new.org"))
    assert run(factory).cost_usd == 0


def test_saved_numbers_of_a_broken_try_get_old_too(factory, paid, registry) -> None:
    run(factory, max_cost=numbers_price("traffic", 2) + 0.001)
    days = lambda n: utcnow() - timedelta(days=n)  # noqa: E731
    with session_scope(factory) as s:
        for row in s.execute(select(SiteNumbers)).scalars():
            row.asked = {"traffic": days(60).isoformat()}
    run(factory)
    assert paid["traffic"].call_count == 1  # 60 days: still good
    dates = [n.checked_at for n in stored(factory).values()]
    assert all(days(61) < d < days(59) for d in dates)  # as old as its oldest number
    report = run(factory, older_than_days=30)
    assert paid["traffic"].call_count == 2 and paid["backlinks"].call_count == 1
    assert report.cost_usd == pytest.approx(numbers_price("traffic", 2))


def test_an_empty_account_is_said_clearly(factory, paid, registry) -> None:
    answer = {"status_code": 40200, "status_message": "Payment Required.", "tasks": None}
    paid["traffic"].mock(return_value=httpx.Response(200, json=answer))
    with pytest.raises(QuotaExceededError):
        run(factory)


def test_sites_without_data_are_not_zero(factory, paid, registry) -> None:
    paid["traffic"].mock(return_value=httpx.Response(200, json=body("traffic", ["a.com"])))
    nothing = {"target": "a.com", "rank": None}
    odd = body("link rank", [])
    odd["tasks"][0]["result"][0]["items"] = [nothing, {"target": "b.org", "rank": "7"}]
    paid["link rank"].mock(return_value=httpx.Response(200, json=odd))
    run(factory)
    found = stored(factory)
    assert found["b.org"].traffic is None and found["b.org"].checked_at is not None
    assert found["a.com"].link_rank is None and found["b.org"].link_rank is None


@pytest.mark.parametrize("answer", [httpx.Response(429), httpx.Response(200, text="<html>")])
def test_a_busy_registry_is_asked_again_next_time(factory, respx_mock, registry, answer) -> None:
    respx_mock.get("https://rdap.test/v1/domain/a.com").mock(return_value=answer)
    assert run(factory, provider=False).dates == 0
    assert "a.com" not in stored(factory)


@pytest.mark.parametrize(
    ("day", "expected"),
    [("2001-02-03", date(2001, 2, 3)), ("1970-01-01", None), ("2999-01-01", None), ("soon", None)],
)
def test_impossible_registration_dates_are_dropped(day, expected) -> None:
    answer = {"events": ["x", {"eventAction": "registration", "eventDate": day}]}
    assert registered_on(answer, date(2026, 12, 28)) == expected


def test_the_command_says_the_price_and_can_stop_there(factory, monkeypatch) -> None:
    monkeypatch.setattr(cli, "_session_factory", lambda _ctx: factory)
    monkeypatch.setattr(site_numbers, "update_numbers", lambda *_a, **_k: pytest.fail("paid"))
    result = CliRunner().invoke(app, ["site-numbers", "--dry-run"])
    assert result.exit_code == 0, result.output
    assert f"2 sites need numbers. Price: ${price(2):.3f}" in result.output


def test_nothing_goes_anywhere_else(factory, paid, registry) -> None:
    run(factory)
    hosts = {call.request.url.host for call in respx.calls}
    assert hosts <= {"api.dataforseo.com", "data.iana.org", "rdap.test"}
