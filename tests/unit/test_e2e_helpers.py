"""Offline tests for the e2e gold-set helpers and harness (no real network)."""

from __future__ import annotations

import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import respx
from sqlalchemy import Column, Integer, MetaData, String, Table, insert

from prospector.config import AppConfig, CrawlConfig
from tests.e2e.gold import (
    GOLD_LABELS,
    GoldRow,
    LogRow,
    Outcome,
    delay_violations,
    disallowed_fetches,
    duplicate_keys,
    load_gold_set,
    min_gaps,
    parse_gold_set,
    robots_order_violations,
    score,
)
from tests.site_mock import BASE, DOMAIN, mount

ROOT = Path(__file__).resolve().parents[2]
T0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)

# ------------------------------------------------------------------ gold set


def test_committed_template_is_valid_and_empty() -> None:
    assert load_gold_set(ROOT / "tests/e2e/gold_set.csv") == []


def test_parse_gold_set_normalises_and_ignores_comments() -> None:
    text = (
        "# comment\n\ndomain,true_label,notes\n"
        "https://WWW.Blog.co.uk/write-for-us/,DoFollow,checked 5 posts\n"
        "# example.com,nofollow\n"
        "other.io,unknown,\n"
    )
    assert parse_gold_set(text) == [
        GoldRow("blog.co.uk", "dofollow", "checked 5 posts"),
        GoldRow("other.io", "unknown", ""),
    ]


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("a.com,follow\n", "line 2: label 'follow'"),
        ("a.com,dofollow\nwww.a.com,mixed\n", "line 3: a.com is listed twice"),
        ("not a domain,mixed\n", "line 2: 'not a domain' is not a domain"),
    ],
)
def test_parse_gold_set_rejects_bad_rows(body: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        parse_gold_set("domain,true_label\n" + body)


def test_parse_gold_set_requires_header() -> None:
    with pytest.raises(ValueError, match="true_label"):
        parse_gold_set("domain,label\na.com,dofollow\n")


def test_gold_labels_match_classifier_labels() -> None:
    assert {"dofollow", "nofollow", "mixed", "unknown"} == GOLD_LABELS


# ------------------------------------------------------------------- scoring


def test_score_counts_skipped_sites_as_misses() -> None:
    gold = [GoldRow("a.com", "dofollow"), GoldRow("b.com", "nofollow"),
            GoldRow("c.com", "mixed"), GoldRow("d.com", "unknown")]  # fmt: skip
    report = score(
        gold,
        {
            "a.com": Outcome("crawled", "dofollow", 0.9),
            "b.com": Outcome("crawled", "mixed", 0.5),
            "c.com": Outcome("skipped", reason="robots.txt disallows the homepage"),
        },
    )
    assert [s.predicted for s in report.scored] == ["dofollow", "mixed", "(skipped)", "(missing)"]
    assert report.correct == 1 and report.total == 4
    assert report.accuracy == 0.25
    assert report.crawled_accuracy == 0.5
    md = report.markdown()
    assert "1/4 = 25%" in md and "target 90%" in md
    assert "| c.com | mixed | (skipped) |  | NO | robots.txt disallows the homepage |" in md


# ------------------------------------------------------- crawl_log politeness


def row(seconds: float, url: str, stage: str = "home", *, ms: int | None = 100,
        site: int = 1, run: str = "r1") -> LogRow:  # fmt: skip
    """A request that *ended* at T0+seconds and took ``ms`` milliseconds."""
    return LogRow(site, run, stage, url, "ok", ms, T0 + timedelta(seconds=seconds))


def test_log_row_request_and_start_time() -> None:
    r = row(10, f"{BASE}/", ms=1500)
    assert r.is_request and r.started_at == T0 + timedelta(seconds=8.5)
    assert not row(10, f"{BASE}/", stage="extract").is_request  # processing stage
    assert not row(10, f"{BASE}/x", ms=None).is_request  # refused: no request made


def test_delay_violations_use_request_start_times() -> None:
    rows = [
        row(0.1, f"{BASE}/robots.txt", "robots"),
        # slow page: ended 4 s later but started 2.5 s after robots -> fine
        row(4.0, f"{BASE}/", ms=1500),
        # fast page started 1.0 s after the previous one started -> too early
        row(3.6, f"{BASE}/contact/", "contact", ms=100),
        # other site / other run: never compared with site 1
        row(0.2, "https://other.com/robots.txt", "robots", site=2),
        row(3.7, f"{BASE}/", run="r2"),
    ]
    bad = delay_violations(rows, min_delay=2)
    assert len(bad) == 1
    assert (bad[0].first_url, bad[0].second_url) == (f"{BASE}/", f"{BASE}/contact/")
    assert bad[0].gap_seconds == pytest.approx(1.0)
    assert min_gaps(rows)[("r1", 1)] == pytest.approx(1.0)
    assert delay_violations(rows, min_delay=1.1, tolerance=0.25) == []


def test_robots_must_be_requested_first_per_origin() -> None:
    rows = [
        row(0, f"{BASE}/robots.txt", "robots"),
        row(3, f"{BASE}/"),
        row(6, f"https://www.{DOMAIN}/about/", "about"),  # new origin, no robots yet
        row(9, f"https://www.{DOMAIN}/robots.txt", "robots"),
        row(12, f"https://www.{DOMAIN}/contact/", "contact"),
        row(0, "https://late.com/", site=2),  # page before its robots.txt
        row(3, "https://late.com/robots.txt", "robots", site=2),
    ]
    bad = robots_order_violations(rows)
    assert [r.url for r in bad] == [f"https://www.{DOMAIN}/about/", "https://late.com/"]


def test_disallowed_fetches() -> None:
    rows = [
        row(0, f"{BASE}/robots.txt", "robots"),
        row(3, f"{BASE}/private/x/", "article"),
        row(6, f"{BASE}/ok/", "article"),
        row(7, f"{BASE}/private/refused/", "article", ms=None),  # refused, not fetched
        row(9, "https://unknown.com/private/", "home"),
    ]

    def allowed(url: str) -> bool | None:
        if url.startswith("https://unknown.com"):
            return None  # robots.txt unreadable now: can't judge
        return "/private/" not in url

    assert [r.url for r in disallowed_fetches(rows, allowed)] == [f"{BASE}/private/x/"]


# ---------------------------------------------------------------- duplicates


def test_duplicate_keys_counts_extra_rows(engine) -> None:
    meta = MetaData()
    t = Table("t", meta, Column("id", Integer, primary_key=True),
              Column("site", Integer), Column("value", String))  # fmt: skip
    meta.create_all(engine)
    from sqlalchemy.orm import Session

    with Session(engine) as s:
        assert duplicate_keys(s, t, ["site", "value"]) == 0
        s.execute(insert(t), [{"site": 1, "value": "a"}, {"site": 1, "value": "b"},
                              {"site": 1, "value": "a"}, {"site": 1, "value": "a"},
                              {"site": 2, "value": "a"}])  # fmt: skip
        assert duplicate_keys(s, t, ["site", "value"]) == 2
        assert duplicate_keys(s, t, ["site"]) == 3


# ------------------------------------------------------------ e2e plumbing


def test_e2e_tests_are_excluded_by_default() -> None:
    pytest_cfg = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["pytest"]
    assert "-m 'not e2e and not docker'" in pytest_cfg["ini_options"]["addopts"]
    text = (ROOT / "tests/e2e/test_gold_set.py").read_text(encoding="utf-8")
    assert "pytestmark = pytest.mark.e2e" in text
    ci = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "-m e2e" not in ci


@respx.mock
def test_harness_runs_full_pipeline_twice_against_mock_site(tmp_path) -> None:
    """The real e2e harness, pointed at the fixture site instead of the internet."""
    from tests.e2e.harness import run_gold_set

    mount(respx.mock)
    config = AppConfig(
        niches=["seo"],
        footprints=["write for us"],
        crawl=CrawlConfig(min_delay=0.1, max_delay=0.12, max_retries=1, js_fallback=False),
    )
    run = run_gold_set(
        [GoldRow(DOMAIN, "mixed")], config, "ops@example.com",
        f"sqlite:///{(tmp_path / 'e2e.db').as_posix()}",
    )  # fmt: skip

    assert run.report.accuracy == 1.0, run.report.markdown()
    assert len(run.run_ids) == 2 and run.run_ids[0] != run.run_ids[1]
    first, second = run.counts
    assert first == second  # same site re-crawled: nothing added
    assert first["websites"] == 1 and first["link_policies"] == 1
    assert first["contacts"] > 0 and first["sample_articles"] == 5
    assert all(n == 0 for n in run.duplicates().values())
    assert run.export_domains() == [DOMAIN]

    rows = run.log_rows()
    assert {r.run_id for r in rows} == set(run.run_ids)
    assert any(r.stage == "robots" for r in rows)
    assert run.robots_order_violations() == []
    assert run.delay_violations(tolerance=0.05) == []
    assert run.disallowed_fetches() == []  # re-reads the (mocked) robots.txt
    assert f"{BASE}/private/members-area/" not in {r.url for r in rows if r.is_request}

    md = run.markdown()
    assert "1/1 = 100%" in md and "Rows after pass 2" in md
