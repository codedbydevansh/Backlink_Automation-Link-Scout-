"""Manual review: queue rules, sticky human labels, one transaction per site, CLI."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from prospector.cli import app
from prospector.crawler.pipeline import SiteCrawlResult, store_result
from prospector.extractors.contacts import FoundContact
from prospector.extractors.site import SiteExtraction
from prospector.extractors.site_info import SiteInfo
from prospector.storage import migrate
from prospector.storage.db import make_engine, make_session_factory, session_scope
from prospector.storage.models import ContactType, SiteStatus
from prospector.storage.repositories import Repos
from prospector.storage.review import format_item, queue_size, review_item, review_queue

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def add_site(repos: Repos, domain: str, label: str, conf: float, review: bool = False, **kw):
    wid = repos.websites.upsert(
        domain, status=kw.pop("status", "crawled"), niche=kw.pop("niche", "seo")
    )
    repos.link_policies.upsert(
        wid,
        final_label=label,
        confidence=conf,
        needs_review=review,
        stated_policy=kw.pop("stated", "dofollow"),
        stated_evidence=kw.pop("evidence", "One dofollow link in your bio."),
        observed_dofollow=kw.pop("do", 3),
        observed_nofollow=kw.pop("no", 3),
        observed_ratio=kw.pop("ratio", 0.5),
    )
    return wid


@pytest.fixture
def queue_db(repos: Repos) -> Repos:
    add_site(repos, "confident.com", "dofollow", 0.9)  # not queued
    add_site(repos, "agree-few.com", "dofollow", 0.7)  # not queued (>= 0.6)
    add_site(repos, "observed-only.com", "nofollow", 0.6)  # boundary: not queued
    add_site(repos, "stated-only.com", "dofollow", 0.4, ratio=None, do=0, no=0)
    add_site(repos, "nothing.com", "unknown", 0.0, ratio=None, do=0, no=0,
             stated="not_mentioned", evidence=None)  # fmt: skip
    add_site(repos, "disagree.com", "mixed", 0.5, review=True)
    add_site(repos, "other-niche.com", "nofollow", 0.5, review=True, niche="travel")
    add_site(repos, "skipped.com", "unknown", 0.0, status="skipped")  # not crawled
    repos.session.commit()
    return repos


# ---------------------------------------------------------------------- queue


def test_queue_membership_and_order(queue_db: Repos) -> None:
    items = review_queue(queue_db.session)
    # flagged (needs_review) first, then lowest confidence, then domain
    assert [i.domain for i in items] == [
        "disagree.com",
        "other-niche.com",
        "nothing.com",
        "stated-only.com",
    ]
    assert queue_size(queue_db.session) == 4
    assert [i.why() for i in items] == [
        "stated dofollow disagrees with observed mixed",
        "stated dofollow disagrees with observed nofollow",
        "no guest article found, and no written link policy",
        "stated policy only, too few links observed",
    ]


def test_queue_filters(queue_db: Repos) -> None:
    assert [i.domain for i in review_queue(queue_db.session, niche="TRAVEL")] == ["other-niche.com"]
    assert [i.domain for i in review_queue(queue_db.session, label="dofollow")] == [
        "stated-only.com"
    ]
    assert len(review_queue(queue_db.session, limit=2)) == 2
    assert queue_size(queue_db.session, niche="seo") == 3


def test_apply_review_removes_from_queue(queue_db: Repos) -> None:
    wid = queue_db.websites.get("disagree.com").id
    queue_db.link_policies.apply_review(wid, "dofollow", "  bio link is followed  ", now=T0)
    queue_db.session.commit()
    policy = queue_db.link_policies.get(wid)
    assert (policy.final_label, policy.confidence, policy.needs_review) == ("dofollow", 1.0, False)
    assert policy.review_note == "bio link is followed" and policy.reviewed_at == T0
    assert "disagree.com" not in [i.domain for i in review_queue(queue_db.session)]


def test_apply_review_validation(repos: Repos) -> None:
    wid = repos.websites.upsert("bare.com")
    with pytest.raises(LookupError):
        repos.link_policies.apply_review(wid, "dofollow")
    add_site(repos, "x.com", "mixed", 0.5)
    with pytest.raises(ValueError):
        repos.link_policies.apply_review(repos.websites.get("x.com").id, "maybe")


def test_reviewed_label_survives_reclassification(repos: Repos) -> None:
    wid = add_site(repos, "sticky.com", "mixed", 0.5, review=True)
    repos.link_policies.apply_review(wid, "dofollow", "checked by hand")
    repos.link_policies.save_classification(
        wid,
        stated_policy="nofollow",
        stated_evidence="All links are nofollow.",
        observed_dofollow=0,
        observed_nofollow=9,
        observed_ratio=0.0,
        final_label="nofollow",
        confidence=0.9,
        needs_review=False,
    )
    p = repos.link_policies.get(wid)
    # evidence refreshed ...
    assert (p.stated_policy, p.observed_nofollow, p.observed_ratio) == ("nofollow", 9, 0.0)
    # ... human decision kept
    assert (p.final_label, p.confidence, p.review_note) == ("dofollow", 1.0, "checked by hand")
    assert p.reviewed_at is not None


def test_unreviewed_classification_is_replaced(repos: Repos) -> None:
    wid = add_site(repos, "auto.com", "mixed", 0.5, review=True)
    repos.link_policies.save_classification(wid, final_label="dofollow", confidence=0.9,
                                            needs_review=False)  # fmt: skip
    p = repos.link_policies.get(wid)
    assert (p.final_label, p.confidence, p.needs_review) == ("dofollow", 0.9, False)


def test_format_item_shows_evidence(repos: Repos) -> None:
    wid = add_site(repos, "show.com", "mixed", 0.5, review=True)
    repos.guest_post_pages.upsert(wid, "https://show.com/write-for-us/",
                                  guidelines_summary="Free posts.", pricing="free")  # fmt: skip
    repos.sample_articles.upsert(
        wid,
        "https://show.com/a/",
        dofollow_links=1,
        nofollow_links=1,
        links=[
            {"url": "https://a.com/", "rel": [], "anchor": "", "zone": "body"},
            {"url": "https://b.com/", "rel": ["nofollow"], "anchor": "", "zone": "bio"},
            {"url": "https://nav.com/", "rel": [], "anchor": "", "zone": "nav"},
        ],
    )
    text = "\n".join(format_item(review_item(repos.session, "show.com")))
    assert "NEEDS REVIEW" in text
    assert 'Stated: dofollow - "One dofollow link in your bio."' in text
    assert "Guidelines: https://show.com/write-for-us/  (pricing: free)" in text
    assert "Observed: 3 dofollow / 3 nofollow domains (ratio 0.50) in 1 sample articles" in text
    assert "raw links 0 / 0" in text
    assert "body: https://a.com/  rel=follow" in text
    assert "bio: https://b.com/  rel=nofollow" in text
    assert "nav.com" not in text  # only counted zones are shown
    assert review_item(repos.session, "missing.com") is None


# -------------------------------------------------------- one transaction per site


def _extraction(urls: list[str]) -> SiteExtraction:
    from prospector.extractors.articles import ArticleData

    return SiteExtraction(
        SiteInfo(site_name="Site"),
        contacts=[FoundContact(ContactType.EMAIL, "a@site.com", "https://site.com/c/")],
        articles=[ArticleData(url=u) for u in urls],
    )


def test_store_result_is_all_or_nothing(engine, monkeypatch) -> None:
    factory = make_session_factory(engine)
    with session_scope(factory) as s:
        wid = Repos(s).websites.upsert("site.com", status="new")

    from prospector.storage import repositories

    def boom(*_a, **_k):
        raise RuntimeError("disk full")

    monkeypatch.setattr(repositories.SampleArticleRepo, "upsert", boom)
    with pytest.raises(RuntimeError):
        store_result(
            factory, wid, SiteCrawlResult("site.com"), _extraction(["https://site.com/a/"])
        )
    with session_scope(factory) as s:
        repos = Repos(s)
        site = repos.websites.get("site.com")
        # status, site name and contacts were rolled back with the failed article write
        assert (site.status, site.site_name) == ("new", None)
        assert repos.contacts.for_site(wid) == []


def test_recrawl_replaces_sample_articles(engine) -> None:
    factory = make_session_factory(engine)
    with session_scope(factory) as s:
        wid = Repos(s).websites.upsert("site.com", status="new")
    result = SiteCrawlResult("site.com", status=SiteStatus.CRAWLED)
    store_result(factory, wid, result, _extraction(["https://site.com/a/", "https://site.com/b/"]))
    store_result(factory, wid, result, _extraction(["https://site.com/b/", "https://site.com/c/"]))
    with session_scope(factory) as s:
        urls = sorted(a.url for a in Repos(s).sample_articles.for_site(wid))
    assert urls == ["https://site.com/b/", "https://site.com/c/"]


# ------------------------------------------------------------------------ CLI


@pytest.fixture
def cli_db(tmp_path: Path, monkeypatch) -> str:
    db_url = f"sqlite:///{(tmp_path / 'r.db').as_posix()}"
    migrate.upgrade(db_url)
    (tmp_path / "config.yaml").write_text(
        yaml.safe_dump({"niches": ["seo"], "footprints": ["write for us"]}), encoding="utf-8"
    )
    monkeypatch.setenv("DATABASE_URL", db_url)
    factory = make_session_factory(make_engine(db_url))
    with session_scope(factory) as s:
        repos = Repos(s)
        add_site(repos, "disagree.com", "mixed", 0.5, review=True)
        add_site(repos, "stated-only.com", "dofollow", 0.4, ratio=None, do=0, no=0)
        add_site(repos, "confident.com", "dofollow", 0.9)
    return db_url


def _invoke(*args: str, input: str | None = None):
    return CliRunner().invoke(app, ["review", *args], input=input, env={"COLUMNS": "200"})


def _policy(db_url: str, domain: str):
    factory = make_session_factory(make_engine(db_url))
    with session_scope(factory) as s:
        repos = Repos(s)
        p = repos.link_policies.get(repos.websites.get(domain).id)
        return p.final_label, p.confidence, p.needs_review, p.review_note


def test_cli_list(cli_db) -> None:
    result = _invoke("--list")
    assert result.exit_code == 0, result.output
    assert "2 site(s) in the review queue." in result.output
    assert "disagree.com" in result.output and "stated-only.com" in result.output
    assert "confident.com" not in result.output
    assert _policy(cli_db, "disagree.com")[2] is True  # --list changes nothing


def test_cli_interactive_override_and_confirm(cli_db) -> None:
    # site 1: bad key, then override to nofollow with a note; site 2: confirm, no note
    result = _invoke(input="x\nn\nchecked 3 posts\nc\n\n")
    assert result.exit_code == 0, result.output
    assert "Stated: dofollow" in result.output  # evidence was shown
    assert "Please type one of" in result.output
    assert "Done: 2 reviewed, 0 skipped." in result.output
    assert _policy(cli_db, "disagree.com") == ("nofollow", 1.0, False, "checked 3 posts")
    assert _policy(cli_db, "stated-only.com") == ("dofollow", 1.0, False, None)
    assert "0 site(s) in the review queue." in _invoke("--list").output


def test_cli_skip_and_quit(cli_db) -> None:
    result = _invoke(input="s\nq\n")
    assert "Done: 0 reviewed, 1 skipped." in result.output
    assert _policy(cli_db, "disagree.com")[2] is True
    assert _policy(cli_db, "stated-only.com")[1] == 0.4


def test_cli_scripted(cli_db) -> None:
    result = _invoke("--domain", "confident.com", "--set", "mixed", "--note", "spot check")
    assert result.exit_code == 0, result.output
    assert "confident.com: dofollow -> mixed (reviewed)" in result.output
    assert _policy(cli_db, "confident.com") == ("mixed", 1.0, False, "spot check")
    assert _invoke("--domain", "disagree.com", "--confirm").exit_code == 0
    assert _policy(cli_db, "disagree.com")[:3] == ("mixed", 1.0, False)


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--set", "dofollow"], "--set and --confirm need --domain"),
        (["--label", "great"], "Unknown label 'great'"),
        (["--domain", "x.com", "--set", "dofollow", "--confirm"], "either --set or --confirm"),
        (["--domain", "never-crawled.com"], "has no link classification yet"),
    ],
)
def test_cli_errors(cli_db, args, message) -> None:
    result = _invoke(*args)
    assert result.exit_code == 2
    assert message in result.output


def test_cli_missing_tables(tmp_path, monkeypatch) -> None:
    (tmp_path / "config.yaml").write_text(
        yaml.safe_dump({"niches": ["seo"], "footprints": ["x"]}), encoding="utf-8"
    )
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / 'empty.db').as_posix()}")
    result = _invoke("--list")
    assert result.exit_code == 2 and "prospector init-db" in result.output


def test_a_long_queue_needs_few_questions(queue_db: Repos) -> None:
    """BUG-08: it asked the database twice per site, 13 seconds for 3,899 sites."""
    from sqlalchemy import event

    for n in range(60):
        site = add_site(queue_db, f"more-{n}.com", "unknown", 0.0)
        queue_db.sample_articles.upsert(site, f"https://more-{n}.com/a-b-c/", title="T")
    asked = []
    engine = queue_db.session.get_bind()
    event.listen(engine, "before_cursor_execute", lambda *a: asked.append(a[2]))
    items = review_queue(queue_db.session)
    assert len(items) == 64 and len(asked) <= 4
    assert next(i for i in items if i.domain == "more-7.com").articles[0].title == "T"
