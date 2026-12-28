"""The whole flow without the internet: discover -> queue -> crawl -> extract -> classify ->
store -> export, over fake sites on a local server.

Real HTTP over real sockets, the real CLI, queue, worker and database code. Only the
outside world is replaced: the fake sites and a saved search response. Uses PostgreSQL and
Redis when TEST_DATABASE_URL / TEST_REDIS_URL are set, else SQLite and fakeredis.
"""

from __future__ import annotations

import csv
from pathlib import Path

import pytest
import yaml
from sqlalchemy import select
from starlette.testclient import TestClient
from typer.testing import CliRunner

from prospector.cli import app
from prospector.config import AppContext, load_config, load_settings
from prospector.crawler import fetcher
from prospector.dashboard.app import create_app
from prospector.discovery.providers import serpapi
from prospector.queue import connection, jobs
from prospector.queue.workers import make_worker
from prospector.storage.db import make_engine, make_session_factory, session_scope
from prospector.storage.integrity import duplicate_rows, row_counts
from prospector.storage.models import CrawlLog, DeadLetter, Website
from prospector.storage.repositories import Repos
from tests.e2e.fake_sites import EXPECTED, SITES, FakeSitesServer, host_map, search_response

NICHE = "web development"
CONFIG = {
    "niches": [NICHE],
    "footprints": ["write for us"],
    "search": {"max_pages": 1},
    "crawl": {"min_delay": 0.02, "max_delay": 0.03, "max_retries": 1, "js_fallback": False},
    "queue": {"retry_intervals": [0], "lock_ttl": 3},
}


def cli(*args: str) -> str:
    result = CliRunner().invoke(app, list(args), env={"COLUMNS": "200"})
    assert result.exit_code == 0, result.output
    return result.output


@pytest.fixture
def world(tmp_path: Path, monkeypatch, database_url, conn):
    """Local server, database, queue and configuration, wired up through the environment."""
    server = FakeSitesServer(("127.0.0.1", 0), serpapi=search_response()).start()
    if database_url == "sqlite://":  # the CLI opens its own connections: needs a file
        database_url = f"sqlite:///{(tmp_path / 'e2e.db').as_posix()}"
    base = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setattr(serpapi, "SERPAPI_URL", f"{base}/search.json")
    monkeypatch.setattr(serpapi, "ACCOUNT_URL", f"{base}/account.json")
    monkeypatch.setattr(connection, "get_redis", lambda url: conn)
    monkeypatch.setattr(jobs, "get_redis", lambda url: conn)
    for name, value in {
        "PROSPECTOR_ENV": "test",
        "PROSPECTOR_TEST_HOSTS": host_map(f"127.0.0.1:{server.server_port}"),
        "DATABASE_URL": database_url,
        "SERPAPI_KEY": "offline-key",
        "USER_AGENT_CONTACT_EMAIL": "ops@example.org",
    }.items():
        monkeypatch.setenv(name, value)
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(CONFIG), encoding="utf-8")
    monkeypatch.setattr(fetcher, "BACKOFF_BASE", 0.1)  # only the waiting is shortened
    jobs.set_worker_context(None)
    engine = make_engine(database_url)
    yield server, make_session_factory(engine), conn
    jobs.set_worker_context(None)
    engine.dispose()
    server.shutdown()
    server.server_close()


def crawl_all(conn) -> None:
    make_worker(conn, simple=True).work(burst=True, with_scheduler=True, logging_level="ERROR")


def test_offline_end_to_end(world, tmp_path: Path) -> None:
    server, factory, conn = world

    cli("init-db")
    output = cli("discover", "--niche", NICHE)
    assert "planned searches:    up to 3" in output and "account has left: 100" in output
    assert "never-show-me" not in output and "offline-key" not in output
    cli("run", "--workers", "0")
    crawl_all(conn)

    # every site ends as expected
    with session_scope(factory) as s:
        repos = Repos(s)
        assert {w.domain for w in s.execute(select(Website)).scalars()} == set(SITES)
        for domain, want in EXPECTED.items():
            site = repos.websites.get(domain)
            assert site.status == want.status, (domain, site.skip_reason)
            if want.label is None:
                assert site.skip_reason, f"{domain}: no reason recorded"
                continue
            policy = repos.link_policies.get(site.id)
            got = (policy.final_label, policy.confidence, policy.needs_review)
            assert got == (want.label, want.confidence, want.review), domain
            has_source = policy.stated_source_url == f"http://{domain}/write-for-us/"
            assert has_source == bool(policy.stated_evidence), domain
            emails = {c.value for c in repos.contacts.for_site(site.id) if c.type == "email"}
            assert emails == {f"hello@{domain}", f"editor@{domain}"}
            assert all(c.source_url.startswith("http") for c in repos.contacts.for_site(site.id))
            [page] = repos.guest_post_pages.for_site(site.id)
            assert (page.word_count_rule, page.pricing) == ("min 1200 words", "free")
        garden = repos.link_policies.get(repos.websites.get("dofollow-garden.com").id)
        # 4 articles x 3 partners; the partner linked 6 times in each article counts once
        assert (garden.observed_dofollow, garden.raw_dofollow) == (12, 32)
        assert "dofollow link in the body" in garden.stated_evidence
        dead = {
            repos.websites.get_by_id(d.website_id).domain
            for d in s.execute(select(DeadLetter)).scalars()
        }
        assert dead == {"broken-server.com", "sleepy-robots.com"}  # only temporary failures

    # what the sites saw: rules respected, nothing ever submitted
    assert {method for _, method, _, _ in server.requests} == {"GET"}
    assert set(server.paths("robots-wall.com")) == {"/robots.txt"}
    assert set(server.paths("sleepy-robots.com")) == {"/robots.txt"}
    assert set(server.paths("forbidding-terms.com")) == {"/robots.txt", "/", "/terms/"}
    assert server.paths("refused-visit.com") == ["/robots.txt", "/"]  # asked once
    for domain in SITES:
        assert server.paths(domain)[0] == "/robots.txt"

    # export
    out = tmp_path / "leads.csv"
    cli("export", "--niche", NICHE, "--out", str(out))
    raw = out.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")  # Excel needs the BOM
    rows = list(csv.DictReader(raw.decode("utf-8-sig").splitlines()))
    crawled = {d for d, want in EXPECTED.items() if want.status == "crawled"}
    assert {r["domain"] for r in rows} == crawled and len(rows) == len(crawled)

    # the same again: nothing new is searched, nothing is duplicated
    with session_scope(factory) as s:
        before = row_counts(s)
        for domain in crawled:
            site = Repos(s).websites.get(domain)
            Repos(s).websites.set_status(site.id, "new")
    assert "requests sent:       0" in cli("discover", "--niche", NICHE)
    cli("run", "--workers", "0")
    crawl_all(conn)
    with session_scope(factory) as s:
        after = row_counts(s)
        assert not any(duplicate_rows(s).values())
        assert s.execute(select(CrawlLog).where(CrawlLog.status == "refused")).first() is None
    assert after.pop("run_items") > before.pop("run_items")  # one row per site and run
    assert after == before


def test_an_uploaded_file_ends_in_sites_and_marketplace(world, tmp_path: Path) -> None:
    server, factory, conn = world
    cli("init-db")
    ctx = AppContext(load_settings(dashboard_password=None), load_config(tmp_path / "config.yaml"))
    host = "http://localhost:8700"
    client = TestClient(
        create_app(ctx, factory, conn, web=Path("no-frontend"), background=False),
        base_url=host,
        headers={"origin": host, "x-waypost": "1", "content-type": "text/csv"},
    )
    file = "domain,price\ndofollow-garden.com,45\nrobots-wall.com,20\n"
    answer = client.post("/api/settings/seeds?crawl=true", content=file)
    assert answer.json()["crawling"] == 2, answer.text

    def shown(path: str) -> dict[str, dict]:
        return {r["domain"]: r for r in client.get(path).json()["rows"]}

    assert set(shown("/api/sites")) == {"dofollow-garden.com", "robots-wall.com"}
    assert shown("/api/market") == {}  # nobody has looked at them yet
    crawl_all(conn)
    sites = shown("/api/sites")
    assert sites["dofollow-garden.com"]["status"] == "crawled"
    assert sites["robots-wall.com"]["status"] == "skipped"  # its robots.txt says no
    # only the site that takes guest posts, with what the crawl found and not the file's price
    market = shown("/api/market")
    assert set(market) == {"dofollow-garden.com"}
    assert market["dofollow-garden.com"]["pricing"] == "free"
    assert set(server.paths("robots-wall.com")) == {"/robots.txt"}
