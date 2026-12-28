"""Buying numbers from the dashboard: only what was approved, once, and only with a price."""

from __future__ import annotations

import json
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select

from prospector.config import AppConfig
from prospector.discovery.providers.dataforseo import (
    API_BASE,
    NUMBERS,
    DataForSeoProvider,
    numbers_price,
)
from prospector.domain_age import SERVERS
from prospector.queue import control, discovery_job, numbers_job
from prospector.queue.connection import get_queues
from prospector.queue.locks import DomainLock
from prospector.site_numbers import price
from prospector.storage.db import session_scope
from prospector.storage.models import NumbersRequest, SiteNumbers, Website, utcnow
from prospector.storage.repositories import Repos

from .test_dashboard_api import (  # noqa: F401
    client,
    factory,
    handler,
    make_client,
    upload,
    work,
)
from .test_dashboard_api import config as plain_config  # noqa: F401
from .test_site_numbers import _no_sleep, body

FILE = "domain\nfresh.com\nother.com\n"


@pytest.fixture
def config(plain_config) -> AppConfig:  # noqa: F811
    search = plain_config.search.model_copy(update={"provider": "dataforseo"})
    return plain_config.model_copy(update={"search": search})


@pytest.fixture
def paid(respx_mock, monkeypatch):
    """The API, as the worker sees it; the dashboard itself never has a real login."""
    respx_mock.get(SERVERS).respond(json={"services": []})
    provider = lambda wc, pages: DataForSeoProvider("me", "s", sleep=_no_sleep, max_retries=0)  # noqa: E731
    monkeypatch.setattr(discovery_job, "_provider", provider)
    return {
        what: respx_mock.post(API_BASE + kind.path).mock(
            side_effect=lambda request, what=what: httpx.Response(
                200, json=body(what, json.loads(request.content)[0]["targets"])
            )
        )
        for what, kind in NUMBERS.items()
    }


def add_page(factory, *domains) -> None:  # noqa: F811
    with session_scope(factory) as s:
        for domain in domains:
            site = Repos(s).websites.get(domain)
            Repos(s).guest_post_pages.upsert(site.id, f"https://{domain}/write-for-us")


def bought(factory) -> set[str]:  # noqa: F811
    with session_scope(factory) as s:
        stmt = select(Website.domain).join(SiteNumbers).where(SiteNumbers.checked_at.is_not(None))
        return set(s.execute(stmt).scalars())


def requests(paid) -> int:
    return sum(route.call_count for route in paid.values())


def test_the_button_buys_what_was_shown(client, factory, conn, handler, paid) -> None:  # noqa: F811
    add_page(factory, "good.com", "mixed.com")
    shown = client.get("/api/numbers").json()
    assert (shown["available"], shown["sites"], shown["working"]) == (True, 2, False)
    assert shown["cost_usd"] == pytest.approx(price(2))
    assert requests(paid) == 0  # looking costs nothing

    answer = client.post("/api/numbers", json={"max_cost_usd": shown["cost_usd"]})
    assert answer.status_code == 201 and answer.json()["working"]
    again = client.post("/api/numbers", json={"max_cost_usd": shown["cost_usd"]})
    assert again.status_code == 409  # a second click pays nothing
    work(conn)
    assert bought(factory) == {"good.com", "mixed.com"} and requests(paid) == len(NUMBERS)
    after = client.get("/api/numbers").json()
    assert (after["sites"], after["working"], after["failed"]) == (0, False, False)
    assert after["message"] == "Numbers for 2 sites."
    assert after["spent_usd"] == pytest.approx(price(2))
    assert client.post("/api/numbers", json={"max_cost_usd": 1}).status_code == 409


def test_a_higher_price_than_shown_is_refused(client, factory, conn, paid) -> None:  # noqa: F811
    add_page(factory, "good.com")
    shown = client.get("/api/numbers").json()["cost_usd"]
    add_page(factory, "mixed.com")  # one more in the meantime
    answer = client.post("/api/numbers", json={"max_cost_usd": shown})
    assert answer.status_code == 409 and "now costs" in answer.json()["detail"]
    assert client.post("/api/numbers", json={"max_cost_usd": 100}).status_code == 422


def test_a_request_covers_no_other_sites(client, factory, conn, handler, paid) -> None:  # noqa: F811
    add_page(factory, "good.com")
    client.post("/api/numbers", json={"max_cost_usd": price(1)})
    add_page(factory, "mixed.com")  # after the click, before the worker starts
    work(conn)
    assert bought(factory) == {"good.com"}


def test_an_approval_is_used_once(client, factory, conn, handler, paid) -> None:  # noqa: F811
    add_page(factory, "good.com")
    client.post("/api/numbers", json={"max_cost_usd": price(1)})
    work(conn)
    with session_scope(factory) as s:  # so that there would be something to buy again
        s.query(SiteNumbers).update({"checked_at": utcnow() - timedelta(days=200)})
        request_id = s.scalar(select(NumbersRequest.id))
    numbers_job.enqueue_numbers(conn, request_id)
    work(conn)
    assert requests(paid) == len(NUMBERS)


def test_an_import_can_buy_after_the_crawl(client, factory, conn, handler, paid) -> None:  # noqa: F811
    add_page(factory, "good.com")  # was there before: not part of the file
    limit = upload(client, FILE, "/api/settings/seeds/preview").json()["numbers_usd"]
    assert limit == pytest.approx(price(2))
    handler.during["fresh.com"] = lambda _run: add_page(factory, "fresh.com")
    url = f"/api/settings/seeds?crawl=true&numbers_max_usd={limit}"
    run_id = upload(client, FILE, url).json()["run_id"]
    before = client.get("/api/numbers", params={"run_id": run_id}).json()
    assert before["waiting_usd"] == pytest.approx(limit) and requests(paid) == 0
    work(conn)
    assert bought(factory) == {"fresh.com", "other.com"}  # with or without a guest post page
    after = client.get("/api/numbers", params={"run_id": run_id}).json()
    assert (after["sites"], after["waiting_usd"]) == (0, None)
    assert after["spent_usd"] == pytest.approx(price(2))


def test_an_import_buys_nothing_by_itself(client, factory, conn, handler, paid) -> None:  # noqa: F811
    handler.during["fresh.com"] = lambda _run: add_page(factory, "fresh.com")
    run_id = upload(client, FILE, "/api/settings/seeds?crawl=true").json()["run_id"]
    work(conn)
    shown = client.get("/api/numbers", params={"run_id": run_id}).json()
    assert (shown["sites"], shown["waiting_usd"], requests(paid)) == (2, None, 0)  # later
    # the button in Marketplace is about the sites that are shown there
    assert client.get("/api/numbers").json()["sites"] == 1
    client.post("/api/numbers", json={"run_id": run_id, "max_cost_usd": shown["cost_usd"]})
    work(conn)
    assert bought(factory) == {"fresh.com", "other.com"}
    row = next(r for r in client.get("/api/sites").json()["rows"] if r["domain"] == "other.com")
    assert (row["traffic"], row["link_rank"], row["spam_score"]) == (1235, 41, 0)
    detail = client.get(f"/api/sites/{row['id']}").json()
    assert detail["numbers"]["backlinks"] == 5_000_000_000


def test_excluded_sites_of_a_run_are_not_paid_for(client, factory, conn, handler, paid) -> None:  # noqa: F811
    run_id = upload(client, FILE, "/api/settings/seeds?crawl=true").json()["run_id"]
    work(conn)
    with session_scope(factory) as s:
        Repos(s).websites.get("other.com").excluded = True
    shown = client.get("/api/numbers", params={"run_id": run_id}).json()
    assert shown["sites"] == 1
    client.post("/api/numbers", json={"run_id": run_id, "max_cost_usd": shown["cost_usd"]})
    work(conn)
    assert bought(factory) == {"fresh.com"}


def test_a_stopped_run_buys_nothing(client, factory, conn, handler, paid) -> None:  # noqa: F811
    url = f"/api/settings/seeds?crawl=true&numbers_max_usd={price(2)}"
    run_id = upload(client, FILE, url).json()["run_id"]
    control.stop(factory, conn, run_id)
    work(conn)
    shown = client.get("/api/numbers", params={"run_id": run_id}).json()
    assert shown["waiting_usd"] is None and "stopped" in shown["message"]
    assert requests(paid) == 0


def test_an_import_with_a_wrong_price_saves_nothing(client, factory, paid) -> None:  # noqa: F811
    url = "/api/settings/seeds?crawl=true&numbers_max_usd=0.001"
    assert upload(client, FILE, url).status_code == 409
    without = f"/api/settings/seeds?numbers_max_usd={price(2)}"
    assert upload(client, FILE, without).status_code == 422
    with session_scope(factory) as s:
        assert Repos(s).websites.get("fresh.com") is None


def test_a_lost_request_does_not_block_the_next(client, factory, conn, handler, paid) -> None:  # noqa: F811
    add_page(factory, "good.com")
    client.post("/api/numbers", json={"max_cost_usd": price(1)})
    for queue in get_queues(conn):  # what pausing a run does
        queue.empty()
    assert client.get("/api/numbers").json()["working"]  # its job may still be on the way
    with session_scope(factory) as s:
        s.query(NumbersRequest).update({"created_at": utcnow() - timedelta(minutes=1)})
    lost = client.get("/api/numbers").json()
    assert lost["failed"] and not lost["working"] and "broke off" in lost["message"]
    with session_scope(factory) as s:  # a worker that was killed in the middle
        s.query(NumbersRequest).update({"state": "running"})
    lock = DomainLock(conn, numbers_job.LOCK, 5)
    assert lock.acquire() and client.get("/api/numbers").json()["working"]
    lock.release()
    assert not client.get("/api/numbers").json()["working"]
    assert client.post("/api/numbers", json={"max_cost_usd": price(1)}).status_code == 201
    work(conn)
    assert bought(factory) == {"good.com"}


def test_an_error_is_shown_with_what_was_spent(client, factory, conn, handler, paid) -> None:  # noqa: F811
    add_page(factory, "good.com")
    paid["backlinks"].mock(side_effect=httpx.ReadTimeout("slow"))
    client.post("/api/numbers", json={"max_cost_usd": price(1)})
    work(conn)
    shown = client.get("/api/numbers").json()
    assert shown["failed"] and "no answer" in shown["message"]
    assert 0 < shown["spent_usd"] < price(1)
    assert shown["sites"] == 1  # can be tried again


def test_after_an_error_only_the_rest_is_offered(client, factory, conn, handler, paid) -> None:  # noqa: F811
    add_page(factory, "good.com")
    works = paid["backlinks"].side_effect
    paid["backlinks"].mock(side_effect=httpx.ConnectError("down"))
    client.post("/api/numbers", json={"max_cost_usd": price(1)})
    work(conn)
    paid["backlinks"].mock(side_effect=works)
    first = client.get("/api/numbers").json()
    rest = first["cost_usd"]
    assert first["failed"] and first["sites"] == 1
    assert rest == pytest.approx(numbers_price("backlinks", 1) + numbers_price("spam score", 1))
    assert client.post("/api/numbers", json={"max_cost_usd": rest}).status_code == 201
    work(conn)
    after = client.get("/api/numbers").json()
    assert (after["sites"], after["failed"]) == (0, False)
    assert first["spent_usd"] + after["spent_usd"] == pytest.approx(price(1))  # nothing twice
    assert paid["traffic"].call_count == 1


def test_without_dataforseo_there_is_no_button(make_client, plain_config, factory) -> None:  # noqa: F811
    for other in (
        make_client(cfg=plain_config),
        make_client(dataforseo_login=None),
        make_client(demo=True),
    ):
        assert other.get("/api/numbers").json()["available"] is False
        assert other.post("/api/numbers", json={"max_cost_usd": 1}).status_code == 409
        assert upload(other, FILE, "/api/settings/seeds/preview").json()["numbers_usd"] is None
