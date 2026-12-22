from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from prospector.storage.integrity import duplicate_rows
from prospector.storage.models import (
    Contact,
    GuestPostPage,
    LinkPolicy,
    SampleArticle,
    SiteStatus,
    Website,
)
from prospector.storage.repositories import Repos, build_upsert, month_start


@pytest.mark.parametrize("dialect_name", ["postgresql", "sqlite"])
def test_build_upsert_sql(dialect_name: str) -> None:
    from sqlalchemy.dialects import postgresql, sqlite

    dialect = {"postgresql": postgresql, "sqlite": sqlite}[dialect_name].dialect()
    stmt = build_upsert(dialect_name, Website, {"domain": "a.com", "niche": "seo"}, ["domain"])
    sql = " ".join(str(stmt.compile(dialect=dialect)).split())
    assert "ON CONFLICT (domain) DO UPDATE SET niche = excluded.niche" in sql
    assert sql.endswith(("RETURNING websites.id", "RETURNING id"))
    assert "first_seen" in sql  # python-side defaults are applied on insert

    # nothing to update: still returns the existing id
    stmt = build_upsert(dialect_name, Website, {"domain": "a.com"}, ["domain"])
    sql = " ".join(str(stmt.compile(dialect=dialect)).split())
    assert "DO UPDATE SET domain = excluded.domain" in sql


def test_build_upsert_rejects_unknown_dialect() -> None:
    with pytest.raises(RuntimeError, match="unsupported"):
        build_upsert("mysql", Website, {"domain": "a.com"}, ["domain"])


def _count(session, model) -> int:
    return session.execute(select(func.count()).select_from(model)).scalar_one()


# ------------------------------------------------------------------------ websites


def test_website_upsert_never_duplicates(repos: Repos) -> None:
    first = repos.websites.upsert("https://WWW.Site.co.in/blog/", niche="seo")
    again = repos.websites.upsert("site.co.in", site_name="Site")
    sub = repos.websites.upsert("https://blog.site.co.in")
    assert first == again == sub
    assert _count(repos.session, Website) == 1

    site = repos.websites.get("site.co.in")
    assert site.domain == "site.co.in"
    assert site.niche == "seo"  # None/missing fields do not wipe earlier values
    assert site.site_name == "Site"
    assert site.status == "new"
    assert site.first_seen.tzinfo is not None


def test_website_upsert_keeps_first_seen(repos: Repos) -> None:
    wid = repos.websites.upsert("example.com")
    original = repos.websites.get_by_id(wid).first_seen
    repos.websites.upsert("example.com", first_seen=original + timedelta(days=5), niche="x")
    assert repos.websites.get_by_id(wid).first_seen == original


def test_website_upsert_validates(repos: Repos) -> None:
    with pytest.raises(ValueError):
        repos.websites.upsert("example.com", status="weird")
    with pytest.raises(ValueError, match="unknown websites columns"):
        repos.websites.upsert("example.com", colour="blue")
    with pytest.raises(ValueError):
        repos.websites.upsert("localhost")


def test_set_status_and_queries(repos: Repos) -> None:
    now = datetime(2026, 6, 15, tzinfo=UTC)
    a = repos.websites.upsert("a.com")
    b = repos.websites.upsert("b.com")
    repos.websites.upsert("c.com")
    repos.websites.set_status(a, SiteStatus.CRAWLED, http_status=200, crawled_at=now)
    repos.websites.set_status(b, "skipped", skip_reason="robots.txt disallows /")
    repos.websites.upsert("d.com", last_crawled=now - timedelta(days=40), status="crawled")

    assert [w.domain for w in repos.websites.list_by_status("new")] == ["c.com"]
    assert repos.websites.get("b.com").skip_reason == "robots.txt disallows /"
    assert repos.websites.count_by_status() == {"crawled": 2, "new": 1, "skipped": 1}
    recent = repos.websites.recently_crawled(["a.com", "b.com", "d.com", "zz.com"], 30, now=now)
    assert recent == {"a.com"}
    assert repos.websites.recently_crawled(["a.com"], 0, now=now) == set()


# ------------------------------------------------------------------ child entities


def test_child_upserts_are_idempotent(repos: Repos) -> None:
    wid = repos.websites.upsert("example.com")
    url = "https://example.com/write-for-us"

    p1 = repos.guest_post_pages.upsert(wid, url, pricing="free", accepted_topics=["seo"])
    p2 = repos.guest_post_pages.upsert(wid, url, pricing="paid", word_count_rule="1000+ words")
    assert p1 == p2
    [page] = repos.guest_post_pages.for_site(wid)
    assert page.pricing == "paid"
    assert page.accepted_topics == ["seo"]
    assert page.word_count_rule == "1000+ words"

    a1 = repos.sample_articles.upsert(wid, "https://example.com/p1", title="One")
    a2 = repos.sample_articles.upsert(wid, "https://example.com/p1", dofollow_links=4)
    assert a1 == a2
    assert repos.sample_articles.for_site(wid)[0].dofollow_links == 4

    c1 = repos.contacts.upsert(wid, "email", "Editor@Example.com", "https://example.com/contact")
    c2 = repos.contacts.upsert(wid, "email", "editor@example.com", "https://example.com/about")
    repos.contacts.upsert(wid, "form", "https://example.com/contact", "https://example.com/contact")
    assert c1 == c2
    contacts = repos.contacts.for_site(wid)
    assert [(c.type, c.value) for c in contacts] == [
        ("email", "editor@example.com"),
        ("form", "https://example.com/contact"),
    ]
    assert contacts[0].source_url == "https://example.com/about"

    l1 = repos.link_policies.upsert(wid, stated_policy="dofollow", confidence=0.4)
    l2 = repos.link_policies.upsert(wid, final_label="mixed", confidence=0.5, needs_review=True)
    assert l1 == l2
    policy = repos.link_policies.get(wid)
    assert (policy.stated_policy, policy.final_label, policy.needs_review) == (
        "dofollow",
        "mixed",
        True,
    )

    for model in (GuestPostPage, SampleArticle, Contact, LinkPolicy):
        assert _count(repos.session, model) == (2 if model is Contact else 1)


def test_child_validation(repos: Repos) -> None:
    wid = repos.websites.upsert("example.com")
    with pytest.raises(ValueError):
        repos.contacts.upsert(wid, "phone", "123", "https://example.com")
    with pytest.raises(ValueError, match="source_url"):
        repos.contacts.upsert(wid, "email", "a@example.com", "")
    with pytest.raises(ValueError, match="confidence"):
        repos.link_policies.upsert(wid, confidence=1.2)
    with pytest.raises(ValueError):
        repos.link_policies.upsert(wid, final_label="maybe")
    with pytest.raises(ValueError):
        repos.guest_post_pages.upsert(wid, "https://example.com/g", pricing="cheap")


def test_db_constraints_enforced(repos: Repos) -> None:
    s = repos.session
    s.add(Website(domain="x.com", status="bogus"))
    with pytest.raises(IntegrityError):
        s.flush()
    s.rollback()

    s.add(Contact(website_id=999, type="email", value="a@x.com", source_url="u"))
    with pytest.raises(IntegrityError):  # foreign key
        s.flush()
    s.rollback()


def test_delete_site_cascades(repos: Repos) -> None:
    wid = repos.websites.upsert("example.com")
    repos.contacts.upsert(wid, "email", "a@example.com", "https://example.com/contact")
    repos.sample_articles.upsert(wid, "https://example.com/p")
    repos.link_policies.upsert(wid)
    repos.crawl_log.add(stage="fetch", status="ok", website_id=wid)
    s = repos.session
    s.delete(s.get(Website, wid))
    s.flush()
    for model in (Contact, SampleArticle, LinkPolicy):
        assert _count(s, model) == 0


# ------------------------------------------------------------------- search cycle


def test_month_start() -> None:
    assert month_start(datetime(2026, 12, 21, 15, 30, tzinfo=UTC)) == datetime(
        2026, 12, 1, tzinfo=UTC
    )


def test_search_queries_cycle(repos: Repos) -> None:
    sq = repos.search_queries
    now = datetime(2026, 12, 21, tzinfo=UTC)
    last_month = datetime(2026, 11, 30, 23, 59, tzinfo=UTC)

    sq.record('"write for us" seo', "serpapi", 1, 10, run_at=last_month)
    assert not sq.already_run_this_cycle('"write for us" seo', "serpapi", 1, now=now)

    sq.record('"write for us" seo', "serpapi", 1, 8, run_at=now)
    sq.record('"write for us" seo', "serpapi", 2, 3, run_at=now)
    assert sq.already_run_this_cycle('"write for us" seo', "serpapi", 1, now=now)
    assert not sq.already_run_this_cycle('"write for us" seo', "serpapi", 3, now=now)
    assert not sq.already_run_this_cycle('"write for us" seo', "dataforseo", 1, now=now)
    assert sq.count_this_cycle("serpapi", now=now) == 2
    assert sq.count_this_cycle(now=now) == 2


def test_crawl_log_add(repos: Repos) -> None:
    row = repos.crawl_log.add(
        stage="robots", status="ok", run_id="r1", url="https://e.com/robots.txt", duration_ms=12
    )
    assert row.id and row.created_at.tzinfo is not None


def test_text_that_postgres_refuses_is_cleaned(repos: Repos) -> None:
    """PostgreSQL rejects NUL and lone surrogates; SQLite does not, so run this on both."""
    wid = repos.websites.upsert("odd.com", niche="n" * 150)
    repos.websites.set_info(wid, site_name="A\x00cme \ud83d")
    repos.websites.set_status(wid, "failed", skip_reason="bad\x00byte")
    links = [{"url": "https://a.com/", "anchor": "x\x00y\udfff", "rel": [], "zone": "body"}]
    repos.sample_articles.upsert(wid, "https://odd.com/a", title="t\x00", links=links)
    repos.crawl_log.add(stage="article", status="ok", website_id=wid, error="e\x00")
    site = repos.websites.get("odd.com")
    assert (site.site_name, site.skip_reason, len(site.niche)) == ("Acme ", "badbyte", 100)
    assert repos.sample_articles.for_site(wid)[0].links[0]["anchor"] == "xy"


def test_duplicate_rows_sees_what_constraints_miss(repos: Repos) -> None:
    wid = repos.websites.upsert("dup.com")
    repos.sample_articles.upsert(wid, "https://dup.com/a")
    assert not any(duplicate_rows(repos.session).values())
    repos.sample_articles.upsert(wid, "https://dup.com/A/")
    assert duplicate_rows(repos.session)["sample_articles"] == 1
    repos.sample_articles.upsert(wid, "http://www.dup.com/a")  # same page, other address
    assert duplicate_rows(repos.session)["sample_articles"] == 2
