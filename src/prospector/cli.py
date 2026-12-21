"""Command-line interface. Commands are added phase by phase."""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, NoReturn

import typer
from sqlalchemy.exc import OperationalError, ProgrammingError

from prospector import __version__
from prospector.config import CONFIG_PATH_ENV, AppContext, ConfigError

app = typer.Typer(
    name="prospector",
    help="Backlink prospecting: discover, crawl and classify guest-post sites (no outreach).",
    no_args_is_help=True,
    pretty_exceptions_show_locals=False,  # never print secrets held in local variables
)


def _fail(message: object) -> NoReturn:
    typer.secho(str(message), fg=typer.colors.RED, err=True)
    raise typer.Exit(code=2)


def _db_error(exc: Exception) -> NoReturn:
    text = str(getattr(exc, "orig", exc))
    if "no such table" in text or "does not exist" in text:
        _fail("Database tables are missing. Run: prospector init-db")
    _fail(f"Cannot connect to the database: {text}. Is it running? (docker compose up -d postgres)")


def _app_ctx(ctx: typer.Context) -> AppContext:
    return ctx.obj if isinstance(ctx.obj, AppContext) else AppContext()


def _session_factory(app_ctx: AppContext):
    from prospector.storage.db import make_engine, make_session_factory

    return make_session_factory(make_engine(app_ctx.settings.database_url))


@app.callback()
def main(
    ctx: typer.Context,
    config: Annotated[
        Path | None,
        typer.Option(
            "--config",
            "-c",
            help="Path to config.yaml (default: $PROSPECTOR_CONFIG or ./config.yaml).",
        ),
    ] = None,
) -> None:
    """Backlink prospector CLI."""
    ctx.obj = AppContext(config_path=config)


@app.command()
def version() -> None:
    """Print the installed version."""
    typer.echo(__version__)


@app.command("init-db")
def init_db(ctx: typer.Context) -> None:
    """Create or upgrade the database schema (alembic upgrade head)."""
    from prospector.storage.migrate import upgrade

    try:
        upgrade(_app_ctx(ctx).settings.database_url)
    except ConfigError as exc:
        _fail(exc)
    except OperationalError as exc:
        _db_error(exc)
    typer.echo("Database schema is up to date.")


@app.command()
def discover(
    ctx: typer.Context,
    niche: Annotated[
        str | None,
        typer.Option("--niche", "-n", help="Only this niche (default: every niche in config)."),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Print the queries and worst-case cost; send nothing."),
    ] = False,
    seeds: Annotated[
        bool, typer.Option("--seeds/--no-seeds", help="Merge seed CSV / Sheet.")
    ] = True,
) -> None:
    """Find candidate sites via search + seed lists and store them with status 'new'."""
    from prospector.discovery.providers import FatalProviderError, make_provider
    from prospector.discovery.query_builder import build_queries
    from prospector.discovery.service import DiscoveryService

    app_ctx = _app_ctx(ctx)
    try:
        cfg = app_ctx.config
        if dry_run:
            queries = build_queries([niche] if niche else cfg.niches, cfg.footprints)
            for q in queries:
                typer.echo(q.query)
            typer.echo(
                f"\n{len(queries)} queries x up to {cfg.search.max_pages} pages = at most "
                f"{len(queries) * cfg.search.max_pages} requests "
                f"(monthly budget {cfg.search.monthly_budget}). Nothing was sent."
            )
            return
        seed_list = _load_seeds(app_ctx) if seeds else []
        factory = _session_factory(app_ctx)
        provider = make_provider(app_ctx)
    except ConfigError as exc:
        _fail(exc)

    async def _run():
        async with provider:
            service = DiscoveryService(cfg, factory, provider, run_id=uuid.uuid4().hex)
            return await service.run(niche=niche, seeds=seed_list)

    try:
        report = asyncio.run(_run())
    except FatalProviderError as exc:
        _fail(exc)
    except (OperationalError, ProgrammingError) as exc:
        _db_error(exc)

    for line in report.summary_lines():
        typer.echo(line)
    for err in report.errors[:10]:
        typer.secho(f"  ! {err}", fg=typer.colors.YELLOW)


def _redis(app_ctx: AppContext):
    """Connected Redis client, or a clear error."""
    from redis.exceptions import ConnectionError as RedisConnectionError
    from redis.exceptions import TimeoutError as RedisTimeoutError

    from prospector.queue import connection

    conn = connection.get_redis(app_ctx.settings.redis_url)
    try:
        conn.ping()
    except (RedisConnectionError, RedisTimeoutError) as exc:
        _fail(f"Cannot connect to Redis: {exc}. Is it running? (docker compose up -d redis)")
    return conn


@contextmanager
def _child_env(app_ctx: AppContext) -> Iterator[None]:
    """Worker processes read config.yaml themselves: point them at the same file."""
    old = os.environ.get(CONFIG_PATH_ENV)
    os.environ[CONFIG_PATH_ENV] = str(app_ctx.config_path)
    try:
        yield
    finally:
        if old is None:
            os.environ.pop(CONFIG_PATH_ENV, None)
        else:
            os.environ[CONFIG_PATH_ENV] = old


def _drain_with_workers(app_ctx: AppContext, conn, workers: int) -> None:
    from prospector.queue.workers import drain, run_worker_pool

    url = app_ctx.settings.redis_url
    typer.echo(f"Starting {workers} worker(s)... (Ctrl+C stops; `run --resume` continues)")
    with _child_env(app_ctx):
        try:
            drain(conn, lambda: run_worker_pool(url, workers))
        except KeyboardInterrupt:
            _fail("Interrupted. Continue later with: prospector run --resume")


def _print_summary(summary: dict) -> None:
    states = ", ".join(f"{k} {v}" for k, v in sorted(summary["states"].items())) or "no items"
    typer.echo(f"run {summary['run_id']}: {summary['status']} ({summary['total']} sites: {states})")
    typer.echo(f"dead-letter queue: {summary['dead_letters']} domain(s)")


WorkersOpt = Annotated[
    int,
    typer.Option(
        "--workers",
        "-w",
        min=0,
        help="Worker processes to start here (0 = only enqueue; workers run elsewhere).",
    ),
]


@app.command()
def run(
    ctx: typer.Context,
    resume: Annotated[
        bool, typer.Option("--resume", help="Continue the latest unfinished run.")
    ] = False,
    workers: WorkersOpt = 4,
    limit: Annotated[
        int | None, typer.Option("--limit", min=1, help="At most N new sites in this run.")
    ] = None,
    run_id: Annotated[
        str | None, typer.Option("--run-id", help="With --resume: which run to continue.")
    ] = None,
    abandon_previous: Annotated[
        bool,
        typer.Option(
            "--abandon-previous",
            help="Close an unfinished run and drop its queued jobs, then start a new run.",
        ),
    ] = False,
) -> None:
    """Queue every 'new' site (one job per domain) and process them with workers."""
    from prospector.queue.runner import (
        NothingToResumeError,
        UnfinishedRunError,
        resume_run,
        run_summary,
        start_run,
    )

    app_ctx = _app_ctx(ctx)
    try:
        cfg = app_ctx.config
        app_ctx.require_contact_email()  # the crawler will not run without one
        factory = _session_factory(app_ctx)
        conn = _redis(app_ctx)
        if resume:
            plan = resume_run(factory, conn, cfg, run_id=run_id)
        else:
            plan = start_run(factory, conn, cfg, limit=limit, abandon_previous=abandon_previous)
    except (ConfigError, UnfinishedRunError, NothingToResumeError) as exc:
        _fail(exc)
    except (OperationalError, ProgrammingError) as exc:
        _db_error(exc)

    verb = "Resuming" if plan.resumed else "Started"
    typer.echo(
        f"{verb} run {plan.run_id}: {plan.items} site(s), {plan.enqueued} enqueued, "
        f"{plan.already_queued} already in the queue."
    )
    if workers and plan.items:
        _drain_with_workers(app_ctx, conn, workers)
    _print_summary(run_summary(factory, plan.run_id))


@app.command("retry-failed")
def retry_failed_cmd(
    ctx: typer.Context,
    limit: Annotated[int | None, typer.Option("--limit", min=1)] = None,
    workers: WorkersOpt = 0,
) -> None:
    """Move dead-lettered domains back into the queue (low priority) as a new run."""
    from prospector.queue.runner import retry_failed, run_summary

    app_ctx = _app_ctx(ctx)
    try:
        cfg = app_ctx.config
        factory = _session_factory(app_ctx)
        conn = _redis(app_ctx)
        plan = retry_failed(factory, conn, cfg, limit=limit)
    except ConfigError as exc:
        _fail(exc)
    except (OperationalError, ProgrammingError) as exc:
        _db_error(exc)

    if not plan.items:
        typer.echo("The dead-letter queue is empty.")
        return
    typer.echo(f"Re-queued {plan.enqueued} domain(s) as run {plan.run_id}.")
    if workers:
        _drain_with_workers(app_ctx, conn, workers)
    else:
        typer.echo("Process them with `prospector run --resume` or a running `prospector worker`.")
    _print_summary(run_summary(factory, plan.run_id))


@app.command()
def worker(
    ctx: typer.Context,
    burst: Annotated[bool, typer.Option("--burst", help="Exit when the queues are empty.")] = False,
) -> None:
    """Run one long-lived worker (what the Docker worker containers run)."""
    from prospector.queue.workers import worker_main

    app_ctx = _app_ctx(ctx)
    try:
        app_ctx.config  # validate before starting  # noqa: B018
        app_ctx.require_contact_email()
        conn = _redis(app_ctx)
    except ConfigError as exc:
        _fail(exc)
    conn.close()
    with _child_env(app_ctx):
        worker_main(app_ctx.settings.redis_url, burst)


def _load_seeds(app_ctx: AppContext):
    from prospector.discovery.seeds import read_seed_csv, read_seed_sheet

    cfg = app_ctx.config
    seeds = []
    if cfg.seed_csv:
        if cfg.seed_csv.is_file():
            seeds += read_seed_csv(cfg.seed_csv)
        else:
            typer.secho(f"Seed CSV {cfg.seed_csv} not found; skipping.", fg=typer.colors.YELLOW)
    if cfg.google_sheet_id:
        seeds += read_seed_sheet(cfg.google_sheet_id, app_ctx.settings.google_service_account_file)
    return seeds


if __name__ == "__main__":
    app()
