"""Command-line interface. Commands are added phase by phase."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Annotated, NoReturn

import typer
from sqlalchemy.exc import OperationalError, ProgrammingError

from prospector import __version__
from prospector.config import AppContext, ConfigError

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
