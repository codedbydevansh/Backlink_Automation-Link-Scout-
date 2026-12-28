"""Command-line interface. Commands are added phase by phase."""

from __future__ import annotations

import asyncio
import contextlib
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
    from prospector.observability.logging import configure_logging
    from prospector.observability.sentry import init_from_settings

    configure_logging()  # env defaults first, so even settings errors are logged as JSON
    ctx.obj = AppContext(config_path=config)
    # commands that need settings report a missing/invalid .env themselves
    with contextlib.suppress(ConfigError):
        settings = ctx.obj.settings
        configure_logging(settings.log_format, settings.log_level)  # .env values
        init_from_settings(settings)


@app.command()
def version() -> None:
    """Print the installed version."""
    typer.echo(__version__)


@app.command("init-db")
def init_db(ctx: typer.Context) -> None:
    """Create or upgrade the database schema (alembic upgrade head)."""
    from prospector.storage.db import session_scope
    from prospector.storage.migrate import upgrade
    from prospector.storage.repositories import Repos

    try:
        upgrade(_app_ctx(ctx).settings.database_url)
    except ConfigError as exc:
        _fail(exc)
    except OperationalError as exc:
        _db_error(exc)
    typer.echo("Database schema is up to date.")
    with session_scope(_session_factory(_app_ctx(ctx))) as s:
        if done := Repos(s).websites.fill_categories():
            typer.echo(f"{done} sites got a category.")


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
            niches = [niche] if niche else cfg.niches
            queries = build_queries(niches, cfg.footprints, cfg.search.query_variants)
            for q in queries:
                typer.echo(q.query)
            limit = cfg.search.daily_budget
            daily = "" if limit is None else f", daily limit {limit}"
            typer.echo(
                f"\n{len(queries)} queries x up to {cfg.search.max_pages} pages = at most "
                f"{len(queries) * cfg.search.max_pages} searches "
                f"(monthly budget {cfg.search.monthly_budget}{daily}). Nothing was sent."
            )
            if cfg.search.provider == "dataforseo":
                from prospector.discovery.providers.dataforseo import estimate_cost

                cost = sum(estimate_cost(q.query, cfg.search.max_pages) for q in queries)
                typer.echo(f"Estimated cost: up to ${cost:.3f}")
            return
        seed_list = _load_seeds(app_ctx) if seeds else []
        factory = _session_factory(app_ctx)
        provider = make_provider(app_ctx)
    except ConfigError as exc:
        _fail(exc)

    async def _run():
        async with provider:
            service = DiscoveryService(cfg, factory, provider, run_id=uuid.uuid4().hex)
            plan = await service.plan(niche)
            for line in plan.lines():  # what it may cost, before anything is sent
                typer.echo(line)
            return await service.run(niche=niche, seeds=seed_list, plan=plan)

    from prospector.observability.logging import log_context

    try:
        with log_context(run_id=f"discover-{uuid.uuid4().hex[:8]}"):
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


def _worker_count(workers: int | None, default: int) -> int:
    from prospector.queue.workers import IS_WINDOWS, WorkersNotSupportedError

    if workers is None:
        return 0 if IS_WINDOWS else default
    if workers and IS_WINDOWS:
        _fail(WorkersNotSupportedError())
    return workers


def _warn_without_workers(conn) -> None:
    from rq import Worker

    if not Worker.count(connection=conn):
        typer.secho(
            "No worker is running, so nothing will be crawled yet. "
            "Start them with: docker compose up -d worker",
            fg=typer.colors.YELLOW,
        )


def _print_summary(summary: dict) -> None:
    states = ", ".join(f"{k} {v}" for k, v in sorted(summary["states"].items())) or "no items"
    typer.echo(f"run {summary['run_id']}: {summary['status']} ({summary['total']} sites: {states})")
    typer.echo(f"dead-letter queue: {summary['dead_letters']} domain(s)")


WorkersOpt = Annotated[
    int | None,
    typer.Option(
        "--workers",
        "-w",
        min=0,
        help="Worker processes to start here (0 = only enqueue; the Docker workers do the work). "
        "Default: 0 on Windows, where workers cannot run, else 4.",
        show_default=False,
    ),
]


@app.command()
def run(
    ctx: typer.Context,
    resume: Annotated[
        bool, typer.Option("--resume", help="Continue the latest unfinished run.")
    ] = False,
    workers: WorkersOpt = None,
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
    wait: Annotated[
        bool, typer.Option("--wait", help="Follow the run until the workers have finished it.")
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
    workers = _worker_count(workers, default=4)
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
        + (" Its search goes on and may add more." if plan.searching else "")
    )
    if workers and (plan.items or plan.searching):
        _drain_with_workers(app_ctx, conn, workers)
    elif plan.items or plan.searching:
        _warn_without_workers(conn)
        if wait:
            from prospector.smoke import wait_for_run

            wait_for_run(factory, plan.run_id, typer.echo, timeout=24 * 3600)
    _print_summary(run_summary(factory, plan.run_id))


def _control(ctx: typer.Context, action: str, run_id: str | None) -> None:
    """Shared by pause and stop: the same functions the dashboard calls."""
    from prospector.queue import control
    from prospector.queue.checkpoint import RunRepo
    from prospector.storage.db import session_scope

    app_ctx = _app_ctx(ctx)
    try:
        factory = _session_factory(app_ctx)
        conn = _redis(app_ctx)
        with session_scope(factory) as s:
            active = RunRepo(s).active()
            run_id = run_id or (active.run_id if active else None)
        if run_id is None:
            _fail("No run is active.")
        getattr(control, action)(factory, conn, run_id)
        with session_scope(factory) as s:
            status = RunRepo(s).get(run_id).status
    except ConfigError as exc:
        _fail(exc)
    except (control.RunConflictError, control.RunNotFoundError) as exc:
        _fail(exc)
    except (OperationalError, ProgrammingError) as exc:
        _db_error(exc)
    typer.echo(f"run {run_id}: {status}")


RunIdOpt = Annotated[str | None, typer.Option("--run-id", help="Default: the active run.")]


@app.command()
def pause(ctx: typer.Context, run_id: RunIdOpt = None) -> None:
    """Pause the run: workers finish their current site and take no new one."""
    _control(ctx, "pause", run_id)


@app.command()
def stop(ctx: typer.Context, run_id: RunIdOpt = None) -> None:
    """Stop the run for good after the current page. Finished sites are kept."""
    _control(ctx, "stop", run_id)


@app.command("retry-failed")
def retry_failed_cmd(
    ctx: typer.Context,
    limit: Annotated[int | None, typer.Option("--limit", min=1)] = None,
    workers: WorkersOpt = None,
) -> None:
    """Move dead-lettered domains back into the queue (low priority) as a new run."""
    from prospector.queue.runner import UnfinishedRunError, retry_failed, run_summary

    app_ctx = _app_ctx(ctx)
    workers = _worker_count(workers, default=0)
    try:
        cfg = app_ctx.config
        factory = _session_factory(app_ctx)
        conn = _redis(app_ctx)
        plan = retry_failed(factory, conn, cfg, limit=limit)
    except (ConfigError, UnfinishedRunError) as exc:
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
        _warn_without_workers(conn)
    _print_summary(run_summary(factory, plan.run_id))


@app.command()
def worker(
    ctx: typer.Context,
    burst: Annotated[bool, typer.Option("--burst", help="Exit when the queues are empty.")] = False,
) -> None:
    """Run one long-lived worker (what the Docker worker containers run)."""
    from prospector.queue.workers import worker_main

    _worker_count(1, default=1)  # refuses on Windows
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


@app.command("smoke-test")
def smoke_test(ctx: typer.Context) -> None:
    """One small live run with hard limits: 3 searches in total, 5 sites, 8 pages per site.

    The first run sends 1 search and saves the response; later runs reuse it for free.
    """
    from prospector.discovery.providers import SearchProviderError
    from prospector.queue.runner import UnfinishedRunError
    from prospector.smoke import SmokeTestError, report_lines, run_smoke_test

    app_ctx = _app_ctx(ctx)
    try:
        factory = _session_factory(app_ctx)
        result = run_smoke_test(app_ctx, factory, _redis(app_ctx), typer.echo)
    except (ConfigError, SmokeTestError, SearchProviderError, UnfinishedRunError) as exc:
        _fail(exc)
    except (OperationalError, ProgrammingError) as exc:
        _db_error(exc)
    for line in report_lines(result):
        typer.echo(line)
    raise typer.Exit(0 if result.ok else 1)


_ACTIONS = {
    "c": "confirm",
    "d": "dofollow",
    "n": "nofollow",
    "m": "mixed",
    "u": "unknown",
    "s": "skip",
    "q": "quit",
}
_ACTION_PROMPT = "[c]onfirm / set [d]ofollow, [n]ofollow, [m]ixed, [u]nknown / [s]kip / [q]uit"


def _review_one(factory, item) -> str:
    """Show one site and apply the decision. Returns "saved", "skip" or "quit"."""
    from prospector.storage.db import session_scope
    from prospector.storage.review import format_item

    typer.echo("")
    for line in format_item(item):
        typer.echo(line)
    while True:
        choice = typer.prompt(_ACTION_PROMPT, default="s").strip().lower()[:1]
        if choice in _ACTIONS:
            break
        typer.secho("Please type one of c, d, n, m, u, s, q.", fg=typer.colors.YELLOW)
    action = _ACTIONS[choice]
    if action in ("quit", "skip"):
        return action
    label = item.policy.final_label if action == "confirm" else action
    note = typer.prompt("Note (optional)", default="", show_default=False)
    with session_scope(factory) as s:
        from prospector.storage.repositories import Repos

        Repos(s).link_policies.apply_review(item.website.id, label, note)
    typer.secho(f"  saved: {item.domain} -> {label}", fg=typer.colors.GREEN)
    return "saved"


@app.command()
def review(
    ctx: typer.Context,
    list_only: Annotated[
        bool, typer.Option("--list", help="Only list the queue; change nothing.")
    ] = False,
    limit: Annotated[int | None, typer.Option("--limit", min=1, help="At most N sites.")] = None,
    niche: Annotated[str | None, typer.Option("--niche", "-n", help="Only this niche.")] = None,
    label: Annotated[
        str | None, typer.Option("--label", help="Only sites with this current label.")
    ] = None,
    domain: Annotated[
        str | None,
        typer.Option("--domain", "-d", help="Review this site, even if it is not queued."),
    ] = None,
    set_label: Annotated[
        str | None,
        typer.Option("--set", help="With --domain: set this label without prompting."),
    ] = None,
    confirm: Annotated[
        bool, typer.Option("--confirm", help="With --domain: confirm the current label.")
    ] = False,
    note: Annotated[str | None, typer.Option("--note", help="Review note to save.")] = None,
) -> None:
    """Check uncertain link labels: shows the evidence, then confirm or override.

    Queue: sites flagged needs_review or with confidence < 0.6 that nobody reviewed yet.
    """
    from prospector.storage.db import session_scope
    from prospector.storage.repositories import Repos
    from prospector.storage.review import LABELS, queue_size, review_item, review_queue

    for value in (label, set_label):
        if value is not None and value not in LABELS:
            _fail(f"Unknown label {value!r}. Use one of: {', '.join(LABELS)}")
    if (set_label or confirm) and not domain:
        _fail("--set and --confirm need --domain.")
    if set_label and confirm:
        _fail("Use either --set or --confirm, not both.")

    app_ctx = _app_ctx(ctx)
    try:
        factory = _session_factory(app_ctx)
        with session_scope(factory) as s:
            if domain:
                items = [review_item(s, domain)]
                if items[0] is None:
                    _fail(f"{domain} has no link classification yet (crawl it first).")
            else:
                total = queue_size(s, niche=niche, label=label)
                items = review_queue(s, limit=limit, niche=niche, label=label)
            s.expunge_all()  # keep the loaded rows usable after the session closes
    except ConfigError as exc:
        _fail(exc)
    except (OperationalError, ProgrammingError) as exc:
        _db_error(exc)

    if domain and (set_label or confirm):
        item = items[0]
        new_label = set_label or item.policy.final_label
        with session_scope(factory) as s:
            Repos(s).link_policies.apply_review(item.website.id, new_label, note)
        typer.echo(f"{item.domain}: {item.policy.final_label} -> {new_label} (reviewed)")
        return

    if not domain:
        typer.echo(f"{total} site(s) in the review queue.")
    if list_only:
        for item in items:
            p = item.policy
            typer.echo(f"  {item.domain:40} {p.final_label:9} {p.confidence:.2f}  {item.why()}")
        return

    saved = skipped = 0
    for i, item in enumerate(items, 1):
        typer.echo(f"\n[{i}/{len(items)}]")
        outcome = _review_one(factory, item)
        if outcome == "quit":
            break
        saved += outcome == "saved"
        skipped += outcome == "skip"
    typer.echo(f"\nDone: {saved} reviewed, {skipped} skipped.")


@app.command()
def export(
    ctx: typer.Context,
    niche: Annotated[str | None, typer.Option("--niche", "-n", help="Only this niche.")] = None,
    label: Annotated[
        str | None, typer.Option("--label", help="dofollow, nofollow, mixed or unknown.")
    ] = None,
    min_confidence: Annotated[
        float | None,
        typer.Option("--min-confidence", min=0.0, max=1.0, help="Only labels at least this sure."),
    ] = None,
    out: Annotated[
        Path, typer.Option("--out", "-o", help="CSV file to write ('-' for stdout).")
    ] = Path("leads.csv"),
    sheet: Annotated[
        bool, typer.Option("--sheet", help="Also replace the Leads tab of the Google Sheet.")
    ] = False,
) -> None:
    """Write crawled sites as CSV leads: one row per site, contacts joined."""
    from prospector.outputs.csv_export import to_csv_text, write_csv
    from prospector.outputs.leads import LeadFilter, lead_rows
    from prospector.storage.db import session_scope
    from prospector.storage.review import LABELS

    if label is not None and label not in LABELS:
        _fail(f"Unknown label {label!r}. Use one of: {', '.join(LABELS)}")
    app_ctx = _app_ctx(ctx)
    try:
        cfg = app_ctx.config
        flt = LeadFilter(niche=niche, label=label, min_confidence=min_confidence)
        with session_scope(_session_factory(app_ctx)) as s:
            rows = lead_rows(s, flt)
    except ConfigError as exc:
        _fail(exc)
    except (OperationalError, ProgrammingError) as exc:
        _db_error(exc)

    if str(out) == "-":
        typer.echo(to_csv_text(rows), nl=False)
    else:
        path = write_csv(rows, out)
        typer.echo(f"Wrote {len(rows)} lead(s) to {path}")

    if sheet:
        from prospector.outputs.sheet_sync import sync_to_sheet

        sheet_id = cfg.leads_sheet_id or cfg.google_sheet_id
        if not sheet_id:
            _fail("--sheet needs leads_sheet_id (or google_sheet_id) in config.yaml.")
        try:
            n = sync_to_sheet(
                rows,
                sheet_id,
                worksheet=cfg.leads_worksheet,
                service_account_file=app_ctx.settings.google_service_account_file,
            )
        except ConfigError as exc:
            _fail(exc)
        typer.echo(f"Synced {n} lead(s) to Google Sheet tab {cfg.leads_worksheet!r}.")


@app.command()
def stats(ctx: typer.Context) -> None:
    """Counts by status, niche and label, contacts, review queue, searches, last run."""
    from prospector.outputs.stats import collect_stats, format_stats
    from prospector.storage.db import session_scope

    app_ctx = _app_ctx(ctx)
    try:
        budget = app_ctx.config.search.monthly_budget
        with session_scope(_session_factory(app_ctx)) as s:
            st = collect_stats(s, search_budget=budget)
    except ConfigError as exc:
        _fail(exc)
    except (OperationalError, ProgrammingError) as exc:
        _db_error(exc)
    for line in format_stats(st):
        typer.echo(line)


@app.command()
def dashboard(
    ctx: typer.Context,
    host: Annotated[
        str, typer.Option("--host", help="Other than 127.0.0.1 needs DASHBOARD_PASSWORD.")
    ] = "127.0.0.1",
    port: Annotated[int, typer.Option("--port")] = 8700,
    demo: Annotated[
        bool, typer.Option("--demo", help="Show the made-up data of `seed-demo` instead.")
    ] = False,
) -> None:
    """Open the control dashboard: runs, sites, review queue, settings."""
    import uvicorn

    from prospector.dashboard.app import create_app
    from prospector.dashboard.security import check_address
    from prospector.demo import DEMO_REDIS_DB, demo_url
    from prospector.queue import connection
    from prospector.storage.db import make_engine, make_session_factory
    from prospector.storage.migrate import upgrade

    app_ctx = _app_ctx(ctx)
    try:
        settings = app_ctx.settings
        password = settings.dashboard_password
        check_address(
            host,
            password=password.get_secret_value() if password else None,
            published_locally=settings.dashboard_published_locally,
        )
        app_ctx.file_config  # validate before starting  # noqa: B018
        url = demo_url(settings.database_url) if demo else settings.database_url
        if not demo:
            upgrade(url)
        conn = connection.get_redis(settings.redis_url) if demo else _redis(app_ctx)
        if demo:  # demo actions must never reach the real queue
            conn = connection.get_redis(f"{settings.redis_url.rsplit('/', 1)[0]}/{DEMO_REDIS_DB}")
        service = create_app(app_ctx, make_session_factory(make_engine(url)), conn, demo=demo)
    except ConfigError as exc:
        _fail(exc)
    except (OperationalError, ProgrammingError) as exc:
        _db_error(exc)
    typer.echo(f"Dashboard: http://127.0.0.1:{port}" + ("  (demo data)" if demo else ""))
    uvicorn.run(
        service, host=host, port=port, access_log=False, log_level="warning", log_config=None,
        server_header=False, timeout_graceful_shutdown=2,
    )  # fmt: skip


@app.command("seed-demo")
def seed_demo_cmd(
    ctx: typer.Context,
    sites: Annotated[int, typer.Option("--sites", min=10, max=50_000)] = 10_000,
) -> None:
    """Fill a separate demo database with made-up sites (for `dashboard --demo`)."""
    from prospector.demo import seed_demo

    try:
        url = _app_ctx(ctx).settings.database_url
        n = seed_demo(url, sites)
    except ConfigError as exc:
        _fail(exc)
    except (OperationalError, ProgrammingError) as exc:
        _db_error(exc)
    typer.echo(f"Demo database filled with {n:,} made-up sites. Your own data was not touched.")


@app.command()
def scheduler(
    ctx: typer.Context,
    once: Annotated[
        bool, typer.Option("--once", help="Run the daily job now and exit (for host cron).")
    ] = False,
) -> None:
    """Daily job at schedule.run_at (UTC): clean up and, if schedule.enabled, start a run."""
    from prospector import scheduler as sched

    app_ctx = _app_ctx(ctx)
    try:
        cfg = app_ctx.config
        settings = app_ctx.settings
    except ConfigError as exc:
        _fail(exc)
    webhook = settings.alert_webhook_url.get_secret_value() if settings.alert_webhook_url else None

    def job(*, clean_only: bool = False) -> sched.DailyReport:
        fresh = AppContext(config_path=app_ctx.config_path)  # with the latest settings
        clean_only = clean_only or not (once or fresh.config.schedule.enabled)
        steps = sched.cleanup_steps if clean_only else sched.daily_steps
        report = sched.run_steps(steps(fresh))
        sched.notify(report, webhook)
        for line in report.message().splitlines():
            typer.echo(line)
        return report

    if once:
        report = job()
        raise typer.Exit(0 if report.ok else 1)

    def run_at() -> str:
        return AppContext(config_path=app_ctx.config_path).config.schedule.run_at

    state = f"daily at {cfg.schedule.run_at} UTC" if cfg.schedule.enabled else "switched off"
    typer.echo(f"Scheduler started. Runs: {state}. Changes in Settings apply within a minute.")
    with _child_env(app_ctx):
        job(clean_only=True)  # a computer that is off at night would never clean up
        sched.run_forever(job, run_at)


@app.command()
def label(
    ctx: typer.Context,
    prepare: Annotated[
        bool,
        typer.Option("--prepare", help="First: choose sites and save their pages (no search)."),
    ] = False,
    sites: Annotated[int, typer.Option("--sites", min=2, help="With --prepare: how many.")] = 60,
    seed: Annotated[int, typer.Option("--seed", help="With --prepare: fixes the choice.")] = 2026,
    port: Annotated[int, typer.Option("--port", help="Port of the page.")] = 8750,
    browser: Annotated[bool, typer.Option("--browser/--no-browser", help="Open it.")] = True,
) -> None:
    """Build an answer key: a person labels sites, without seeing what the tool thinks."""
    from prospector.accuracy.store import Key

    app_ctx = _app_ctx(ctx)
    key = Key.load()
    if prepare:
        _prepare_labels(app_ctx, key, sites, seed)
        return
    if not key.split:
        _fail("No sites are prepared yet. Run: prospector label --prepare")
    import threading
    import webbrowser

    import uvicorn

    from prospector.accuracy.label_page import create_label_app

    url = f"http://127.0.0.1:{port}/"
    typer.echo(f"Label the sites here: {url}  (stop with Ctrl+C; every answer is saved at once)")
    if browser:
        threading.Timer(1, webbrowser.open, [url]).start()
    uvicorn.run(create_label_app(key), host="127.0.0.1", port=port, log_level="warning")


def _prepare_labels(app_ctx: AppContext, key, sites: int, seed: int) -> None:
    from prospector.accuracy.prepare import candidates, ranked, save_sites
    from prospector.storage.db import session_scope

    if key.split:
        _fail(f"{len(key.split)} sites are chosen already (folder {key.folder}).")
    try:
        config, email = app_ctx.config, app_ctx.require_contact_email()
        with session_scope(_session_factory(app_ctx)) as s:
            order = ranked(candidates(s), sites, seed)
    except ConfigError as exc:
        _fail(exc)
    except (OperationalError, ProgrammingError) as exc:
        _db_error(exc)
    typer.echo(f"Saving the pages of {sites} sites, slowly. This takes a while; no search is used.")
    usable = asyncio.run(save_sites(order, key, sites, config, email, say=typer.echo))
    if len(usable) < 2:
        _fail("Too few sites could be saved.")
    key.choose(usable, seed)
    typer.echo(f"{len(usable)} sites are ready. Label them with: prospector label")


@app.command("purge-old-contacts")
def purge_old_contacts(
    ctx: typer.Context,
    months: Annotated[
        int, typer.Option("--months", min=1, help="Delete contacts not seen for N months.")
    ] = 12,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Only count; delete nothing.")] = False,
) -> None:
    """Data retention: delete contact details not (re)found in the last N months."""
    from prospector.storage.db import session_scope
    from prospector.storage.repositories import Repos, months_ago

    cutoff = months_ago(months)
    app_ctx = _app_ctx(ctx)
    try:
        with session_scope(_session_factory(app_ctx)) as s:
            contacts = Repos(s).contacts
            n = contacts.count_older_than(cutoff) if dry_run else contacts.purge_older_than(cutoff)
    except ConfigError as exc:
        _fail(exc)
    except (OperationalError, ProgrammingError) as exc:
        _db_error(exc)
    verb = "Would delete" if dry_run else "Deleted"
    typer.echo(f"{verb} {n} contact(s) last found before {cutoff:%Y-%m-%d} ({months} months).")


@app.command("site-numbers")
def site_numbers_cmd(
    ctx: typer.Context,
    max_cost: Annotated[
        float, typer.Option("--max-cost", min=0, help="Never spend more than this, in USD.")
    ] = 0.25,
    older_than: Annotated[
        int, typer.Option("--older-than", min=1, help="Also renew numbers older than N days.")
    ] = 90,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Only say how many sites, and what it costs.")
    ] = False,
) -> None:
    """Traffic, backlinks, spam score and domain age for the marketplace's sites."""
    from prospector import site_numbers as numbers
    from prospector.discovery.providers import SearchProviderError, make_provider
    from prospector.discovery.providers.dataforseo import DataForSeoProvider
    from prospector.storage.db import session_scope
    from prospector.storage.models import SiteNumbers

    app_ctx = _app_ctx(ctx)
    try:
        factory = _session_factory(app_ctx)
        with session_scope(factory) as s:
            n = len(numbers.sites_without(s, SiteNumbers.checked_at, older_than))
        typer.echo(f"{n} sites need numbers. Price: ${numbers.price(n):.3f} (DataForSEO).")
        if dry_run:
            return
        provider = make_provider(app_ctx)
        if not isinstance(provider, DataForSeoProvider):
            _fail("These numbers come from DataForSEO (search.provider: dataforseo).")
        report = numbers.update_numbers(
            factory, provider, max_cost=max_cost, older_than_days=older_than, say=typer.echo
        )
    except (ConfigError, SearchProviderError) as exc:
        _fail(exc)
    except (OperationalError, ProgrammingError) as exc:
        _db_error(exc)
    typer.echo(
        f"Done: numbers for {report.sites} sites (${report.cost_usd:.4f}), "
        f"age of {report.dates} domains."
    )
    if report.stopped:
        _fail(f"Stopped early: {report.stopped}. What was paid for is saved.")


@app.command()
def metrics(
    ctx: typer.Context,
    port: Annotated[int, typer.Option("--port", help="Port for /metrics.")] = 9100,
    addr: Annotated[
        str, typer.Option("--addr", help="Bind address (0.0.0.0 inside Docker).")
    ] = "127.0.0.1",
) -> None:
    """Serve Prometheus metrics (pages, errors, sites per status, queue length)."""
    from prospector.observability.metrics import make_registry, serve

    app_ctx = _app_ctx(ctx)
    try:
        factory = _session_factory(app_ctx)
        conn = _redis(app_ctx)
    except ConfigError as exc:
        _fail(exc)
    typer.echo(f"Serving metrics on http://{addr}:{port}/metrics (Ctrl+C to stop)")
    serve(make_registry(factory, conn), port, addr)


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
