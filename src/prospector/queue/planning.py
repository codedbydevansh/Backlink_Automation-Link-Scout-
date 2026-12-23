"""What would a run cost? Asked before it starts, by the dashboard and the scheduler."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session, sessionmaker

from prospector.config import AppConfig, AppContext, ConfigError
from prospector.discovery.providers import SearchProviderError, make_provider
from prospector.discovery.service import DiscoveryService
from prospector.queue.control import niche_filter, waiting_sites
from prospector.storage.db import session_scope


@dataclass(frozen=True)
class RunEstimate:
    searches: int  # paid result pages this run may use at most
    already_run: int  # pages of these queries paid for earlier this month
    budget_left: int
    account_left: int | None
    cost_usd: float | None
    waiting_sites: int  # found earlier, not crawled yet: part of the run, free
    blocked: str | None  # why it cannot start; None = it can


def run_config(config: AppConfig, niches: list[str], pages: int) -> AppConfig:
    search = config.search.model_copy(update={"max_pages": max(1, pages)})
    return config.model_copy(update={"niches": niches, "search": search})


async def estimate_run(
    ctx: AppContext,
    factory: sessionmaker[Session],
    *,
    niches: list[str],
    pages: int,
    site_limit: int | None = None,
) -> RunEstimate:
    with session_scope(factory) as s:
        waiting = len(waiting_sites(s, niche_filter(ctx.config, niches), site_limit))
    if not pages:
        blocked = None if waiting else "No site is waiting. Search at least 1 page per query."
        return RunEstimate(0, 0, 0, None, None, waiting, blocked)
    config = run_config(ctx.config, niches, pages)
    try:
        provider = make_provider(ctx, pages=pages, max_retries=1)
        async with provider:
            plan = await DiscoveryService(config, factory, provider).plan()
    except (ConfigError, SearchProviderError) as exc:
        return RunEstimate(0, 0, 0, None, None, waiting, str(exc))
    blocked = None
    if plan.planned > plan.budget_left:
        blocked = (
            f"This needs up to {plan.planned} searches, but the monthly budget has "
            f"{plan.budget_left} left."
        )
    elif plan.account_left is not None and plan.planned > plan.account_left:
        blocked = (
            f"This needs up to {plan.planned} searches, but the account can pay for "
            f"{plan.account_left}."
        )
    return RunEstimate(
        plan.planned, plan.already_run, plan.budget_left, plan.account_left, plan.cost_usd,
        waiting, blocked,
    )  # fmt: skip
