"""``prospector seed-demo``: made-up data to develop and try the dashboard with.

It lives in a database of its own (``<name>_demo``). All sites use the reserved ``.example``
ending, so none of them can exist and nothing can ever be crawled by mistake.
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta

from sqlalchemy import create_engine, insert, text
from sqlalchemy.engine import make_url

from prospector.config import ConfigError
from prospector.extractors.categories import categorise
from prospector.storage import migrate
from prospector.storage.db import make_engine
from prospector.storage.models import (
    Contact,
    CrawlLog,
    CrawlRun,
    DeadLetter,
    GuestPostPage,
    LinkPolicy,
    RunItem,
    SampleArticle,
    SiteNumbers,
    Website,
    utcnow,
)

DEMO_REDIS_DB = 9
# awkward content on purpose: markup that must stay text, and a name without an end
HOSTILE = "<script>window.hacked=1</script><img src=x onerror=window.hacked=1>"
AWKWARD = {
    1: ("markup-in-the-name.example", HOSTILE),
    2: (f"a-{'very-' * 10}long.{'sub-domain-' * 4}name.example", "A very long name " * 12),
}
SUFFIX = "_demo"
NICHES = ["web development", "digital marketing", "ai services"]
_FIRST = [
    "bright", "north", "open", "quiet", "rapid", "solid", "urban", "vivid", "amber", "cedar",
    "delta", "ember", "fable",
]  # fmt: skip
_SECOND = [
    "pixel", "harbor", "ledger", "signal", "garden", "studio", "market", "metric", "canvas",
    "orbit", "beacon", "forge",
]  # fmt: skip
_THIRD = [
    "blog", "weekly", "lab", "hub", "notes", "journal", "daily", "guide", "press", "works",
    "collective", "review",
]  # fmt: skip
_TOPICS = [
    "SEO", "Web design", "Hosting", "Content marketing", "Analytics", "Machine learning",
    "E-commerce", "Accessibility", "Email marketing", "Product design",
]  # fmt: skip
_SAYS = {
    "dofollow": "Every guest author gets one dofollow link in the article body.",
    "nofollow": "We do not offer dofollow links; all outgoing links are nofollow.",
}
_SKIPS = [
    "robots.txt disallows https://{d}/ for ProspectorBot",
    'terms of service forbid automated access (https://{d}/terms/): "No robots or scrapers."',
    "homepage refused us (HTTP 403)",
    "homepage redirects to another site: https://moved.example/",
]
_FAILURES = [
    "TransientCrawlError: homepage unreachable: timeout",
    "TransientCrawlError: homepage returned HTTP 503",
    "TransientCrawlError: robots.txt returned HTTP 429",
]


def demo_url(database_url: str) -> str:
    url = make_url(database_url)
    if url.database in (None, "", ":memory:"):
        raise ConfigError("The demo needs a PostgreSQL or a SQLite file database.")
    name = url.database
    if url.get_backend_name() == "sqlite":
        stem, dot, ending = name.rpartition(".")
        name = f"{stem}{SUFFIX}{dot}{ending}" if dot else name + SUFFIX
    else:
        name += SUFFIX
    return url.set(database=name).render_as_string(hide_password=False)


def _empty_database(database_url: str) -> str:
    """Create the demo database, or empty it if it exists. Only ever the demo one."""
    target = make_url(demo_url(database_url))
    assert target.database is not None and SUFFIX in target.database
    if target.get_backend_name() != "sqlite":
        admin = create_engine(database_url, isolation_level="AUTOCOMMIT")
        with admin.connect() as c:
            c.execute(text(f'DROP DATABASE IF EXISTS "{target.database}" WITH (FORCE)'))
            c.execute(text(f'CREATE DATABASE "{target.database}"'))
        admin.dispose()
    url = target.render_as_string(hide_password=False)
    if target.get_backend_name() == "sqlite":
        from pathlib import Path

        Path(target.database).unlink(missing_ok=True)
    migrate.upgrade(url)
    return url


def _policy(rng: random.Random) -> dict:
    """A label with evidence that fits it, by the same rules as the real classifier."""
    stated = rng.choices(["not_mentioned", "dofollow", "nofollow"], [70, 20, 10])[0]
    total = rng.choice([0, 0, 1, 2, 4, 6, 8, 12, 15, 22])
    share = rng.choices([1.0, 0.9, 0.5, 0.1, 0.0], [45, 15, 12, 8, 20])[0]
    follow = round(total * share)
    seen = None
    if total >= 3:
        ratio = follow / total
        seen = "dofollow" if ratio >= 0.8 else "nofollow" if ratio <= 0.2 else "mixed"
    if seen is None:
        label, confidence = (stated, 0.4) if stated != "not_mentioned" else ("unknown", 0.0)
    elif stated == "not_mentioned":
        label, confidence = seen, 0.7 if total >= 10 else 0.6
    elif stated == seen:
        label, confidence = seen, 0.9 if total >= 10 else 0.75
    else:
        label, confidence = seen, 0.5
    return {
        "stated_policy": stated,
        "stated_evidence": _SAYS.get(stated),
        "observed_dofollow": follow,
        "observed_nofollow": total - follow,
        "observed_ratio": follow / total if seen else None,
        "guest_articles": 3 if total else 0,
        "body_dofollow": follow,
        "body_nofollow": total - follow,
        "raw_dofollow": follow * 2,
        "raw_nofollow": (total - follow) * 2,
        "final_label": label,
        "confidence": confidence,
        "auto_label": label,
        "auto_confidence": confidence,
        "needs_review": confidence < 0.6,
    }


def _articles(rng: random.Random, wid: int, domain: str, policy: dict) -> list[dict]:
    links = [
        {
            "url": f"https://partner{i}.example/guide",
            "rel": [] if i < policy["observed_dofollow"] else ["nofollow"],
            "anchor": f"Partner guide {i + 1}",
            "zone": "body",
        }
        for i in range(policy["observed_dofollow"] + policy["observed_nofollow"])
    ]
    out = []
    for n in range(3):
        mine = links[n::3]
        follow = sum(not lk["rel"] for lk in mine)
        out.append(
            {
                "website_id": wid,
                "url": f"https://{domain}/2026/{n + 1:02d}/how-we-grew-part-{n + 1}/",
                "title": f"How we grew, part {n + 1}",
                "published_at": utcnow() - timedelta(days=30 * n + rng.randrange(20)),
                "outbound_links": len(mine),
                "dofollow_links": follow,
                "nofollow_links": len(mine) - follow,
                "dofollow_domains": follow,
                "nofollow_domains": len(mine) - follow,
                "links": mine,
                "guest_sign": "guest category",
            }
        )
    return out


def _site_numbers(rng: random.Random, wid: int, now: datetime) -> dict:
    known = rng.random() < 0.95  # about the smallest sites nobody has data
    linking = round(10 ** rng.uniform(1, 4.5))
    values = {
        "traffic": round(10 ** rng.uniform(1, 6)),
        "keywords": round(10 ** rng.uniform(1, 5)),
        "linking_sites": linking,
        "backlinks": linking * rng.randrange(2, 60),
        "link_rank": rng.randrange(5, 80),
        "spam_score": rng.choice([0, 1, 3, 8, 15, 32, 60]),
    }
    return {
        "website_id": wid, "checked_at": now, "age_checked_at": now,
        "registered_on": (now - timedelta(days=rng.randrange(200, 9000))).date(),
        **(values if known else dict.fromkeys(values)),
    }  # fmt: skip


def seed_demo(database_url: str, count: int = 10_000) -> int:
    url = _empty_database(database_url)
    rng = random.Random(7)  # the same data every time
    now = utcnow()
    rows: dict[type, list[dict]] = {
        m: []
        for m in (
            CrawlRun, Website, LinkPolicy, GuestPostPage, Contact, SampleArticle, RunItem,
            DeadLetter, CrawlLog, SiteNumbers,
        )
    }  # fmt: skip
    runs = [f"demo-run-{n}" for n in range(1, 7)]
    for n, run_id in enumerate(runs):
        started = now - timedelta(days=(len(runs) - n) * 5, hours=2)
        rows[CrawlRun].append(
            {
                "run_id": run_id, "status": "stopped" if n == 2 else "completed",
                "started_at": started, "finished_at": started + timedelta(minutes=50 + 9 * n),
                "state_changed_at": started, "source": "dashboard", "requested_by": "Demo",
                "niches": NICHES, "pages": 3, "searches_planned": 54, "searches_used": 54 - 6 * n,
                "cost_usd": 0.144 - 0.016 * n, "total": 0, "save_pages": False, "phase": "crawl",
            }
        )  # fmt: skip
    for wid in range(1, count + 1):
        name = f"{rng.choice(_FIRST)}-{rng.choice(_SECOND)}-{rng.choice(_THIRD)}"
        domain = f"{name}-{wid}.example"
        status = rng.choices(["crawled", "skipped", "failed", "new"], [80, 12, 4, 4])[0]
        site_name = name.replace("-", " ").title()
        if wid in AWKWARD:
            (domain, site_name), status = AWKWARD[wid], "crawled"
        run = rng.randrange(len(runs))
        at = now - timedelta(days=(len(runs) - run) * 5, minutes=rng.randrange(90))
        reason = None
        if status == "skipped":
            reason = rng.choice(_SKIPS).format(d=domain)
        elif status == "failed":
            reason = rng.choice(_FAILURES)
        rows[Website].append(
            {
                "id": wid, "domain": domain, "site_name": site_name,
                "niche": rng.choice(NICHES), "language": "en", "country": None, "status": status,
                "skip_reason": reason, "first_seen": at - timedelta(minutes=20),
                "last_crawled": None if status == "new" else at,
                "http_status": 200 if status == "crawled" else None, "excluded": False,
                "category": None, "category_by_hand": False, "shortlisted": False,
            }
        )  # fmt: skip
        if status == "new":
            continue
        rows[RunItem].append(
            {
                "run_id": runs[run], "website_id": wid, "attempts": 1, "outcome": status,
                "state": "dead" if status == "failed" else "done", "updated_at": at,
                "last_error": reason if status == "failed" else None,
            }
        )  # fmt: skip
        if status == "failed":
            rows[DeadLetter].append(
                {
                    "website_id": wid, "run_id": runs[run], "error": reason, "retry_count": 4,
                    "failed_at": at,
                }
            )  # fmt: skip
        if status != "crawled":
            continue
        policy = _policy(rng)
        if wid in AWKWARD:
            policy["stated_evidence"] = site_name + " " + _SAYS["dofollow"]
        page = f"https://{domain}/write-for-us/"
        has_page = rng.random() < 0.6 or policy["stated_evidence"] is not None
        policy["stated_source_url"] = page if policy["stated_evidence"] else None
        rows[LinkPolicy].append({"website_id": wid, "classified_at": at, **policy})
        rows[SampleArticle] += _articles(rng, wid, domain, policy)
        if wid in AWKWARD:
            for article in rows[SampleArticle][-3:]:
                article["title"] = site_name
        if has_page:
            topics = rng.sample(_TOPICS, 4)
            if rng.random() < 0.8:
                rows[SiteNumbers].append(_site_numbers(rng, wid, now))
            rows[Website][-1]["category"] = categorise(topics=topics)
            rows[GuestPostPage].append(
                {
                    "website_id": wid, "url": page, "source_url": page, "updated_at": at,
                    "guidelines_summary": "We welcome original, practical articles from people "
                    "who do the work. Send a short outline first.",
                    "accepted_topics": topics,
                    "word_count_rule": rng.choice(["min 800 words", "1000-1500 words", None]),
                    "pricing": rng.choices(["not_stated", "free", "paid", "sponsored"],
                                           [55, 20, 10, 15])[0],
                }
            )  # fmt: skip
        found = []
        if rng.random() < 0.7:
            found.append(("email", f"editor@{domain}"))
        if rng.random() < 0.45:
            found.append(("form", f"https://{domain}/contact/"))
        if rng.random() < 0.6:
            found.append(("social", f"https://social.example/{name}"))
        rows[Contact] += [
            {"website_id": wid, "type": k, "value": v, "found_at": at,
             "source_url": f"https://{domain}/contact/"}
            for k, v in found
        ]  # fmt: skip
        if run == len(runs) - 1 and wid % 6 == 0:  # a log for the newest run
            stages = ["robots", "homepage", "guidelines", "article", "article", "store", "job"]
            for n, stage in enumerate(stages):
                rows[CrawlLog].append(
                    {
                        "website_id": wid, "run_id": runs[run], "stage": stage, "status": "ok",
                        "url": None if stage in ("store", "job") else f"https://{domain}/{stage}/",
                        "http_status": None if stage in ("store", "job") else 200, "error": None,
                        "duration_ms": rng.randrange(80, 1900),
                        "created_at": at + timedelta(seconds=3 * n),
                    }
                )  # fmt: skip
    engine = make_engine(url)
    with engine.begin() as c:
        for model, values in rows.items():
            for start in range(0, len(values), 2000):
                c.execute(insert(model), values[start : start + 2000])
        if engine.dialect.name == "postgresql":  # ids were given by hand
            c.execute(text("SELECT setval('websites_id_seq', (SELECT max(id) FROM websites))"))
            c.execute(text("ANALYZE"))
    engine.dispose()
    return count
