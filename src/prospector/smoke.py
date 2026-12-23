"""``prospector smoke-test``: one small live run with hard limits.

The limits are constants, not settings, and are enforced here:

- ``MAX_SEARCHES`` paid searches in total, over all runs of this command. Each one is
  written to a ledger file *before* it is sent, so a crash cannot hide it.
- ``MAX_SITES`` websites, the same ones on every run.
- ``MAX_PAGES`` pages per website, stored with the crawl run so the workers obey it.

The first run saves the search response (without credentials) and every later run uses that
copy, so repeating the test costs nothing. Page copies are kept as evidence for checking
the results by hand. Everything lives under ``data/`` (git-ignored).
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from redis import Redis
from rq import Worker
from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from prospector.config import AppContext, data_dir
from prospector.discovery.providers import RESPONSE_PARSERS, make_provider
from prospector.discovery.providers.base import SearchPage, SearchProvider, SearchProviderError
from prospector.discovery.query_builder import QuerySpec
from prospector.discovery.service import DiscoveryReport, DiscoveryService
from prospector.domain_utils import try_normalise_domain
from prospector.outputs.csv_export import write_csv
from prospector.outputs.leads import LeadFilter, lead_rows
from prospector.queue.runner import run_summary, start_run
from prospector.storage.db import session_scope
from prospector.storage.integrity import duplicate_rows, row_counts
from prospector.storage.migrate import head_revision
from prospector.storage.models import SiteStatus, Website
from prospector.storage.repositories import Repos

MAX_SEARCHES = 3
MAX_SITES = 5
MAX_PAGES = 8
NICHE = "web development"
QUERY = '"web development" "write for us"'
RUN_TIMEOUT = 20 * 60
RUN_OVER = ("completed", "stopped", "failed", "paused")


class SmokeTestError(RuntimeError):
    """The smoke test cannot go on; the message says what to do."""


@dataclass
class Ledger:
    """Searches sent and sites chosen, over all runs of the smoke test."""

    path: Path
    searches_sent: int = 0
    domains: list[str] = field(default_factory=list)
    runs: list[str] = field(default_factory=list)

    @classmethod
    def load(cls, folder: Path) -> Ledger:
        path = folder / "ledger.json"
        if not path.is_file():
            return cls(path)
        return cls(path, **json.loads(path.read_text(encoding="utf-8")))

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {k: getattr(self, k) for k in ("searches_sent", "domains", "runs")}
        self.path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def count_search(self) -> None:
        if self.searches_sent >= MAX_SEARCHES:
            raise SmokeTestError(
                f"The smoke test already used its {MAX_SEARCHES} searches; not sending more."
            )
        self.searches_sent += 1
        self.save()


@dataclass
class SmokeResult:
    run_id: str
    summary: dict[str, Any]
    sites: list[dict[str, Any]]
    duplicates: dict[str, int]
    counts: dict[str, int]
    csv_path: Path
    csv_rows: int
    pages_dir: Path
    searches_this_run: int
    searches_total: int
    cost_usd: float
    left_before: int | None
    left_after: int | None

    @property
    def ok(self) -> bool:
        return self.summary["status"] == "completed" and not any(self.duplicates.values())


# ------------------------------------------------------------------ preflight


def preflight(app_ctx: AppContext, factory: sessionmaker[Session], conn: Redis) -> list[str]:
    """Everything that must be true before anything is spent. Raises SmokeTestError."""
    app_ctx.require_contact_email()
    with session_scope(factory) as s:
        try:
            current = s.execute(text("SELECT version_num FROM alembic_version")).scalar()
        except Exception as exc:
            raise SmokeTestError(
                f"Database not ready ({type(exc).__name__}). Run: prospector init-db"
            ) from None
        dialect = s.get_bind().dialect.name
    if current != head_revision():
        raise SmokeTestError("Migrations are not up to date. Run: prospector init-db")
    conn.ping()
    workers = Worker.count(connection=conn)
    if not workers:
        raise SmokeTestError("No worker is running. Run: docker compose up -d worker")
    return [f"database: {dialect}, schema {current}", f"redis: ok, {workers} worker(s)"]


# --------------------------------------------------------------------- search


def _saved_response(saved: Path, provider: str) -> SearchPage | None:
    """The saved search, or None if there is none or it holds no result at all (then it
    cannot be replayed, and a new search is needed)."""
    if not saved.is_file():
        return None
    page = RESPONSE_PARSERS[provider](json.loads(saved.read_text(encoding="utf-8")))
    return page if page.results else None


async def _search(
    provider: SearchProvider, ledger: Ledger, saved: Path, echo: Callable[[str], None]
) -> tuple[SearchPage, int, int | None]:
    """(results, searches sent now, searches left before). Uses the saved copy if any.
    Closes the provider: its connections cannot outlive this event loop."""
    async with provider:
        return await _search_once(provider, ledger, saved, echo)


async def _search_once(
    provider: SearchProvider, ledger: Ledger, saved: Path, echo: Callable[[str], None]
) -> tuple[SearchPage, int, int | None]:
    if (page := _saved_response(saved, provider.name)) is not None:
        echo(f"search: using the saved response {saved.name} (0 searches)")
        return page, 0, None
    left = await provider.remaining_searches()
    if left is None or left < MAX_SEARCHES:
        raise SmokeTestError(
            f"{provider.name}: {left} searches left on the account; {MAX_SEARCHES} are needed."
        )
    cost = provider.estimate_cost(QUERY)
    price = f" (up to ${cost:.3f})" if cost is not None else ""
    echo(f"search: account has {left} searches left; sending 1{price}: {QUERY}")
    ledger.count_search()
    page = await provider.search(QUERY)
    saved.parent.mkdir(parents=True, exist_ok=True)
    if saved.is_file():  # keep the unusable one for the record
        saved.replace(saved.with_name(f"unusable-{ledger.searches_sent - 1}-{saved.name}"))
    saved.write_text(json.dumps(page.raw, indent=2, ensure_ascii=False), encoding="utf-8")
    return page, 1, left


def _choose_sites(page: SearchPage, service: DiscoveryService, ledger: Ledger) -> list[str]:
    """The first MAX_SITES usable domains of the search; then fixed for every later run."""
    if not ledger.domains:
        found = dict.fromkeys(filter(None, (try_normalise_domain(r.url) for r in page.results)))
        usable = [d for d in found if not service.blocklist.is_blocked(d)]
        ledger.domains = usable[:MAX_SITES]
        ledger.save()
    return ledger.domains[:MAX_SITES]


def _requeue(factory: sessionmaker[Session], domains: list[str]) -> None:
    """Crawl the same sites again, except those a rule excluded (never retried)."""
    with session_scope(factory) as s:
        websites = Repos(s).websites
        for domain in domains:
            site = websites.get(domain)
            if site is not None and site.status not in (SiteStatus.SKIPPED, SiteStatus.BLOCKED):
                websites.set_status(site.id, SiteStatus.NEW)


# ------------------------------------------------------------------------ run


def wait_for_run(
    factory: sessionmaker[Session],
    run_id: str,
    echo: Callable[[str], None],
    *,
    timeout: float = RUN_TIMEOUT,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Follow a run that the workers process, until it finishes or ``timeout`` passes."""
    deadline = time.monotonic() + timeout
    shown = None
    while True:
        summary = run_summary(factory, run_id)
        if summary["states"] != shown:
            shown = summary["states"]
            echo("  " + ", ".join(f"{k} {v}" for k, v in sorted(shown.items())))
        if summary["status"] in RUN_OVER or time.monotonic() > deadline:
            return summary
        sleep(2)


def _site_rows(factory: sessionmaker[Session], domains: list[str]) -> list[dict[str, Any]]:
    with session_scope(factory) as s:
        leads = {r["domain"]: r for r in lead_rows(s, LeadFilter())}
        sites = s.execute(select(Website).where(Website.domain.in_(domains))).scalars()
        by_domain = {w.domain: (w.status, w.skip_reason) for w in sites}
    out = []
    for domain in domains:
        status, reason = by_domain.get(domain, ("missing", None))
        lead = leads.get(domain, {}) if status == SiteStatus.CRAWLED else {}
        out.append({"domain": domain, "status": status, "reason": reason, "lead": lead})
    return out


def run_smoke_test(
    app_ctx: AppContext,
    factory: sessionmaker[Session],
    conn: Redis,
    echo: Callable[[str], None],
    *,
    provider: SearchProvider | None = None,
    timeout: float = RUN_TIMEOUT,
) -> SmokeResult:
    folder = data_dir() / "smoke-test"
    ledger = Ledger.load(folder)
    name = provider.name if provider else app_ctx.config.search.provider
    saved = folder / f"search-{name}.json"
    echo(
        f"limits: {MAX_SEARCHES} searches in total ({ledger.searches_sent} used), "
        f"{MAX_SITES} sites, {MAX_PAGES} pages per site"
    )
    for line in preflight(app_ctx, factory, conn):
        echo(line)
    if provider is None:
        # one page, and no retries: a retried request could be billed twice
        def new_provider() -> SearchProvider:
            return make_provider(app_ctx, pages=1, max_retries=0)

        replay = _saved_response(saved, name) is not None
        provider = _Replay(name) if replay else new_provider()
    else:
        given = provider

        def new_provider() -> SearchProvider:
            return given

    # 1. search once, or replay
    page, sent, left_before = asyncio.run(_search(provider, ledger, saved, echo))
    service = DiscoveryService(app_ctx.config, factory, provider, run_id="smoke-test")
    spec = QuerySpec(QUERY, NICHE, "write for us", "phrase")
    report = DiscoveryReport()
    if sent:
        service.store_page(spec, 1, page, report)
    else:
        service.store_results(spec, page, report)
    domains = _choose_sites(page, service, ledger)
    if not domains:
        raise SmokeTestError("The search found no usable site.")
    echo(f"sites found: {len(page.results)} results; crawling {len(domains)}: {', '.join(domains)}")

    # 2. crawl through the real queue. No whole-site retries: they would exceed the page cap.
    _requeue(factory, domains)
    config = app_ctx.config
    config = config.model_copy(update={"crawl": config.crawl.model_copy(update={"max_retries": 0})})
    plan = start_run(factory, conn, config, only=domains, max_pages=MAX_PAGES, save_pages=True)
    ledger.runs.append(plan.run_id)
    ledger.save()
    echo(f"run {plan.run_id}: {plan.items} site(s) queued")
    summary = wait_for_run(factory, plan.run_id, echo, timeout=timeout)

    # 3. export and check
    with session_scope(factory) as s:
        rows = [r for r in lead_rows(s, LeadFilter()) if r["domain"] in domains]
        duplicates, counts = duplicate_rows(s), row_counts(s)
    csv_path = write_csv(rows, folder / "leads.csv")
    left_after = asyncio.run(_left(new_provider())) if sent else None
    cost = page.cost_usd if sent else 0.0
    return SmokeResult(
        run_id=plan.run_id,
        summary=summary,
        sites=_site_rows(factory, domains),
        duplicates=duplicates,
        counts=counts,
        csv_path=csv_path,
        csv_rows=len(rows),
        pages_dir=data_dir() / "pages" / plan.run_id,
        searches_this_run=sent,
        searches_total=ledger.searches_sent,
        cost_usd=cost,
        left_before=left_before,
        left_after=left_after,
    )


async def _left(provider: SearchProvider) -> int | None:
    """For the report only, so a failure here must not hide the results."""
    async with provider:
        try:
            return await provider.remaining_searches()
        except SearchProviderError:
            return None


class _Replay(SearchProvider):
    """Stands in for the provider when its saved response is used: it cannot search."""

    def __init__(self, name: str) -> None:
        self.name = name

    async def search(self, query: str, page: int = 1) -> SearchPage:
        raise SmokeTestError("the saved response must be used, not a new search")


def report_lines(result: SmokeResult) -> list[str]:
    stamp = datetime.now(UTC)
    lines = [f"smoke test {result.run_id} ({stamp:%Y-%m-%d %H:%M} UTC): {result.summary['status']}"]
    for site in result.sites:
        lead = site["lead"]
        if lead:
            lines.append(
                f"  {site['domain']}: {lead['final_label']} (confidence {lead['confidence']}), "
                f"emails: {lead['emails'] or '-'}, forms: {lead['contact_forms'] or '-'}"
            )
        else:
            lines.append(f"  {site['domain']}: {site['status']} - {site['reason'] or 'no reason'}")
    surplus = {k: v for k, v in result.duplicates.items() if v}
    lines.append(f"duplicate rows: {surplus or 0}   rows: {result.counts}")
    lines.append(f"export: {result.csv_rows} row(s) in {result.csv_path}")
    lines.append(f"page copies to check by hand: {result.pages_dir}")
    used = f"searches used: {result.searches_this_run} now, {result.searches_total} in total"
    if result.cost_usd:
        used += f", charged ${result.cost_usd:.4f}"
    if result.left_before is not None:
        used += f" (account: {result.left_before} before, {result.left_after} after)"
    lines.append(used)
    return lines
