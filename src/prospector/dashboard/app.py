"""The dashboard's HTTP API, and the built frontend next to it.

Every action calls the same function as the CLI. There is deliberately no route that sends a
message, submits a form or ignores robots.txt; ``test_dashboard_api`` keeps it that way.
"""

import os
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Annotated, Literal

import structlog
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, sessionmaker

from prospector import site_numbers
from prospector.config import AppConfig, AppContext, ConfigError
from prospector.dashboard import data
from prospector.dashboard import schemas as api
from prospector.dashboard.live import Live
from prospector.dashboard.security import COOKIE, SESSION_SECONDS, Guard, LoginLimit, Sessions
from prospector.discovery.blocklist import Blocklist
from prospector.discovery.seeds import parse_seed_csv
from prospector.domain_utils import try_normalise_domain
from prospector.extractors.categories import CATEGORIES
from prospector.outputs.csv_export import to_csv_text
from prospector.outputs.leads import lead_rows
from prospector.outputs.sites import (
    MARKET,
    SORTS,
    STAGES,
    SiteFilter,
    count_sites,
    facets,
    site_ids,
)
from prospector.queue import control
from prospector.queue.checkpoint import RunRepo
from prospector.queue.numbers_job import WORKING, ask, close_lost, enqueue_numbers, run_ended
from prospector.queue.planning import estimate_run
from prospector.storage import app_settings, audit
from prospector.storage.db import session_scope
from prospector.storage.models import CrawlRun, NumbersRequest, RunItem, SavedView, Website
from prospector.storage.repositories import Repos
from prospector.storage.review import queue_size

log = structlog.get_logger(__name__)

STATIC_DIR_ENV = "PROSPECTOR_WEB_DIR"
DEMO_REFUSAL = "This is demo data. Runs are switched off here."
SEED_BYTES = 1024 * 1024


def static_dir() -> Path:
    override = os.environ.get(STATIC_DIR_ENV)
    return Path(override) if override else Path(__file__).resolve().parents[3] / "web" / "dist"


def create_app(
    ctx: AppContext,
    factory: sessionmaker[Session],
    conn: Redis,
    *,
    demo: bool = False,
    web: Path | None = None,
    background: bool = True,
) -> FastAPI:
    settings = ctx.settings
    password = settings.dashboard_password
    sessions = Sessions(password.get_secret_value() if password else None)
    limit = LoginLimit()

    def config() -> AppConfig:
        """config.yaml plus the saved changes, read again every time."""
        with session_scope(factory) as s:
            changes = app_settings.get_value(s, app_settings.CONFIG_KEY)
        return app_settings.effective_config(ctx.file_config, changes)

    live = Live(ctx, factory, conn, config, demo=demo)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if background:
            live.start()
        yield
        live.stop()

    problems: dict[int | str, dict] = {
        code: {"model": api.Problem} for code in (400, 401, 403, 404, 409, 422)
    }
    # Python 3.13 gave this code a new name; web/openapi.json must not depend on the version
    problems[422]["description"] = "Unprocessable Content"
    app = FastAPI(
        title="Waypost", version="1", lifespan=lifespan, docs_url=None, redoc_url=None,
        openapi_url=None, responses=problems,
    )  # fmt: skip
    app.state.live = live
    hosts = (settings.dashboard_allowed_hosts or "").split(",")
    app.add_middleware(Guard, sessions=sessions, allowed_hosts=hosts)

    def db() -> Iterator[Session]:
        with session_scope(factory) as s:
            yield s

    Db = Annotated[Session, Depends(db, scope="function")]

    def actor() -> str:
        with session_scope(factory) as s:
            return app_settings.display_name(s)

    def live_run(run_id: str) -> api.RunOut:
        live.nudge()
        with session_scope(factory) as s:
            return data.run_detail(s, run_id).run

    def no_demo() -> None:
        if demo:
            raise HTTPException(409, DEMO_REFUSAL)

    # ------------------------------------------------------------------------ errors

    def answer(status: int):
        async def handler(_request: Request, exc: Exception) -> JSONResponse:
            return JSONResponse({"detail": str(exc)}, status_code=status)

        return handler

    app.add_exception_handler(control.RunConflictError, answer(409))
    app.add_exception_handler(control.RunNotFoundError, answer(404))
    app.add_exception_handler(ConfigError, answer(422))

    async def away(_request: Request, exc: Exception) -> JSONResponse:
        log.error("dashboard.backend_away", error=type(exc).__name__)
        what = "Redis" if isinstance(exc, RedisError) else "The database"
        return JSONResponse({"detail": f"{what} is not reachable."}, status_code=503)

    app.add_exception_handler(OperationalError, away)
    app.add_exception_handler(RedisError, away)

    # ----------------------------------------------------------------------- session

    @app.get("/api/session", operation_id="getSession")
    def get_session(request: Request) -> api.Session:
        ok = sessions.valid(request.cookies.get(COOKIE))
        return api.Session(login_required=sessions.required, logged_in=ok, demo=demo)

    @app.post("/api/login", operation_id="login")
    async def login(body: api.LoginIn, request: Request, response: Response) -> api.Session:
        if wait := limit.wait():
            raise HTTPException(
                429,
                f"Too many wrong passwords. Please wait {wait} seconds.",
                headers={"Retry-After": str(wait)},
            )
        token = sessions.login(body.password)
        if token is None:
            limit.failed()
            raise HTTPException(401, "That password is not right.")
        limit.succeeded()
        response.set_cookie(
            COOKIE,
            token,
            max_age=SESSION_SECONDS,
            httponly=True,
            samesite="strict",
            secure=request.headers.get("origin", "").startswith("https://"),
        )
        return api.Session(login_required=True, logged_in=True, demo=demo)

    @app.post("/api/logout", operation_id="logout")
    def logout(request: Request, response: Response) -> api.Session:
        sessions.logout(request.cookies.get(COOKIE))
        response.delete_cookie(COOKIE, httponly=True, samesite="strict")
        return api.Session(
            login_required=sessions.required, logged_in=not sessions.required, demo=demo
        )

    # ---------------------------------------------------------------- overview, live

    @app.get("/api/health", operation_id="health")
    def health(s: Db) -> dict[str, str]:
        s.execute(select(1))
        conn.ping()
        return {"status": "ok"}

    @app.get("/api/overview", operation_id="getOverview")
    def get_overview() -> api.Overview:
        return live.snapshot()

    @app.get("/api/events", operation_id="events", include_in_schema=False)
    async def events() -> StreamingResponse:
        headers = {"cache-control": "no-store", "x-accel-buffering": "no"}
        return StreamingResponse(live.listen(), media_type="text/event-stream", headers=headers)

    # ------------------------------------------------------------------------- sites

    def to_filter(f: api.FilterIn) -> SiteFilter:
        if f.stage is not None and f.stage not in STAGES:
            raise HTTPException(422, f"Unknown stage {f.stage!r}")
        return SiteFilter(**f.model_dump())

    def query_filter(
        q: str = "",
        niche: Annotated[list[str], Query()] = [],  # noqa: B006 - FastAPI copies it
        category: Annotated[list[str], Query()] = [],  # noqa: B006
        language: Annotated[list[str], Query()] = [],  # noqa: B006
        label: Annotated[list[str], Query()] = [],  # noqa: B006
        status: Annotated[list[str], Query()] = [],  # noqa: B006
        pricing: Annotated[list[str], Query()] = [],  # noqa: B006
        has: Annotated[list[Literal["email", "form", "guidelines"]], Query()] = [],  # noqa: B006
        min_confidence: Annotated[float | None, Query(ge=0, le=1)] = None,
        stage: str | None = None,
        review: bool = False,
        run_id: str | None = None,
        excluded: bool = False,
        shortlisted: bool = False,
        min_traffic: Annotated[int | None, Query(ge=0, le=10**12)] = None,
        min_rank: Annotated[int | None, Query(ge=0, le=100)] = None,
        max_spam: Annotated[int | None, Query(ge=0, le=100)] = None,
    ) -> SiteFilter:
        return to_filter(
            api.FilterIn(
                q=q[:200], niche=niche, label=label, status=status, pricing=pricing, has=has,
                min_confidence=min_confidence, stage=stage, review=review, run_id=run_id,
                excluded=excluded, category=category, language=language, shortlisted=shortlisted,
                min_traffic=min_traffic, min_rank=min_rank, max_spam=max_spam,
            )
        )  # fmt: skip

    def selected(s: Session, selection: api.Selection) -> list[int]:
        if (selection.ids is None) == (selection.filter is None):
            raise HTTPException(422, "Choose either sites or a filter.")
        if selection.ids is not None:
            return list(dict.fromkeys(selection.ids))
        without = set(selection.without)
        return [i for i in site_ids(s, to_filter(selection.filter)) if i not in without]

    @app.get("/api/sites", operation_id="listSites")
    def list_sites(
        s: Db,
        flt: Annotated[SiteFilter, Depends(query_filter)],
        sort: str = "confidence",
        order: Literal["asc", "desc"] = "desc",
        limit: Annotated[int, Query(ge=1, le=500)] = 200,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> api.SitePage:
        if sort not in SORTS:
            raise HTTPException(422, f"Cannot sort by {sort!r}")
        page = {"sort": sort, "descending": order == "desc", "limit": limit, "offset": offset}
        return data.site_page(s, flt, count_sites(s, flt), **page)

    @app.get("/api/sites/facets", operation_id="siteFacets")
    def site_facets(s: Db) -> api.Facets:
        return api.Facets(**facets(s))

    @app.get("/api/market", operation_id="listMarket")
    def list_market(
        s: Db,
        flt: Annotated[SiteFilter, Depends(query_filter)],
        sort: str = "confidence",
        order: Literal["asc", "desc"] = "desc",
        limit: Annotated[int, Query(ge=1, le=100)] = 25,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> api.MarketPage:
        """The sites that take guest posts, with the details for a card."""
        if sort not in SORTS:
            raise HTTPException(422, f"Cannot sort by {sort!r}")
        page = {"sort": sort, "descending": order == "desc", "limit": limit, "offset": offset}
        flt = replace(flt, stage=MARKET.stage, has=[*{*flt.has, *MARKET.has}])
        return data.market_page(s, flt, count_sites(s, flt), **page)

    @app.get("/api/market/facets", operation_id="marketFacets")
    def market_facets(s: Db) -> api.Facets:
        return api.Facets(**facets(s, MARKET))

    @app.get("/api/market/categories", operation_id="marketCategories")
    def market_categories() -> list[str]:
        return list(CATEGORIES)

    @app.post("/api/sites/export", operation_id="exportSites", response_class=Response)
    def export_sites(s: Db, selection: api.Selection) -> Response:
        ids = selected(s, selection)
        rows = lead_rows(s, ids=ids)
        audit.record(
            s, app_settings.display_name(s), "sites.export", "sites", "-", new={"sites": len(rows)}
        )
        return Response(
            "\ufeff" + to_csv_text(rows),  # the BOM makes Excel read it as UTF-8
            media_type="text/csv; charset=utf-8",
            headers={"content-disposition": 'attachment; filename="sites.csv"'},
        )

    @app.post("/api/sites/bulk", operation_id="changeSites")
    def change_sites(body: api.BulkIn) -> api.BulkOut:
        who = actor()
        if body.category is not None and body.category not in CATEGORIES:
            raise HTTPException(422, f"Unknown category {body.category!r}")
        with session_scope(factory) as s:
            ids = selected(s, body.selection)
            if not ids:
                raise HTTPException(422, "No site is selected.")
            if body.action != "recrawl":
                changes: dict[str, object] = {"excluded": body.action == "exclude"}
                if body.action == "set_niche":
                    changes = {"niche": (body.niche or "").strip() or None}
                elif body.action == "set_category":
                    changes = {"category": body.category, "category_by_hand": True}
                elif body.action in ("shortlist", "unshortlist"):
                    changes = {"shortlisted": body.action == "shortlist"}
                stmt = update(Website).where(Website.id.in_(ids)).values(**changes)
                n = s.execute(stmt.execution_options(synchronize_session=False)).rowcount
                single = str(ids[0]) if len(ids) == 1 else "-"
                audit.record(
                    s, who, f"site.{body.action}", "site", single, new={**changes, "sites": n}
                )
        if body.action == "recrawl":
            no_demo()
            run_id, n = control.crawl_sites(factory, conn, config(), ids, actor=who)
            live.nudge()
            return api.BulkOut(changed=n, run_id=run_id)
        live.nudge()
        return api.BulkOut(changed=n)

    def detail(s: Session, site_id: int) -> api.SiteDetail:
        found = data.site_detail(s, site_id)
        if found is None:
            raise HTTPException(404, "This site does not exist.")
        return found

    @app.get("/api/sites/{site_id}", operation_id="getSite")
    def get_site(s: Db, site_id: int) -> api.SiteDetail:
        return detail(s, site_id)

    @app.post("/api/sites/{site_id}/label", operation_id="setLabel")
    def set_label(s: Db, site_id: int, body: api.LabelIn) -> api.SiteDetail:
        policies = Repos(s).link_policies
        before = policies.get(site_id)
        if before is None:
            raise HTTPException(404, "This site has no label to change yet. Crawl it first.")
        same = before.manual_label == body.label and not before.needs_review
        if not (same and body.note in (None, before.review_note)):  # a second click: no change
            who = app_settings.display_name(s)
            policies.apply_review(site_id, body.label, body.note, actor=who)
        live.nudge()
        return detail(s, site_id)

    @app.post("/api/sites/{site_id}/label/undo", operation_id="undoLabel")
    def undo_label(s: Db, site_id: int) -> api.SiteDetail:
        Repos(s).link_policies.undo_review(site_id, actor=app_settings.display_name(s))
        live.nudge()
        return detail(s, site_id)

    @app.get("/api/review", operation_id="getReview")
    def get_review(
        s: Db,
        limit: Annotated[int, Query(ge=1, le=50)] = 20,
        skip: Annotated[list[int], Query(max_length=500)] = [],  # noqa: B006
    ) -> api.ReviewQueue:
        """``skip``: sites put aside in this window; they stay in the queue."""
        return data.review_page(s, queue_size(s), limit, set(skip))

    # -------------------------------------------------------------------------- runs

    @app.get("/api/runs", operation_id="listRuns")
    def list_runs(
        s: Db,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> api.RunList:
        return data.run_list(s, limit, offset)

    async def estimate(body: api.RunIn) -> api.Estimate:
        effective = AppContext(settings=settings, config=config())
        result = await estimate_run(
            effective, factory, niches=body.niches, pages=body.pages, site_limit=body.site_limit
        )
        with session_scope(factory) as s:
            active = RunRepo(s).active()
            running = active.run_id if active is not None else None
        out = api.Estimate(**vars(result))
        if running:
            out.blocked = f"Run {running} is still active. Only one run at a time."
        return out

    @app.post("/api/runs/estimate", operation_id="estimateRun")
    async def estimate_a_run(body: api.RunIn) -> api.Estimate:
        no_demo()
        return await estimate(body)

    @app.post("/api/runs", operation_id="startRun", status_code=201)
    async def start_run(body: api.RunIn) -> api.RunOut:
        no_demo()
        wanted = await estimate(body)
        if wanted.blocked:
            raise HTTPException(409, wanted.blocked)
        run_id = control.request_run(
            factory, conn, config(), niches=body.niches, pages=body.pages,
            site_limit=body.site_limit, searches_planned=wanted.searches, actor=actor(),
        )  # fmt: skip
        return live_run(run_id)

    @app.get("/api/runs/{run_id}", operation_id="getRun")
    def get_run(s: Db, run_id: str) -> api.RunDetail:
        found = data.run_detail(s, run_id)
        if found is None:
            raise control.RunNotFoundError(run_id)
        return found

    @app.get("/api/runs/{run_id}/log", operation_id="getRunLog")
    def get_log(
        s: Db,
        run_id: str,
        after: int | None = None,
        before: int | None = None,
        site: str = "",
        level: Literal["warning", "error"] | None = None,
        limit: Annotated[int, Query(ge=1, le=1000)] = 300,
    ) -> api.LogPage:
        return data.log_page(
            s, run_id, after=after, before=before, site=site, level=level, limit=limit
        )

    @app.post("/api/runs/{run_id}/pause", operation_id="pauseRun")
    def pause_run(run_id: str) -> api.RunOut:
        control.pause(factory, conn, run_id, actor=actor())
        return live_run(run_id)

    @app.post("/api/runs/{run_id}/resume", operation_id="resumeRun")
    def resume_run(run_id: str) -> api.RunOut:
        control.resume(factory, conn, config(), run_id, actor=actor())
        return live_run(run_id)

    @app.post("/api/runs/{run_id}/stop", operation_id="stopRun")
    def stop_run(run_id: str) -> api.RunOut:
        control.stop(factory, conn, run_id, actor=actor())
        return live_run(run_id)

    @app.post("/api/runs/{run_id}/retry", operation_id="retryRun")
    def retry_run(run_id: str) -> api.RunOut:
        no_demo()
        new_id, _ = control.retry_failures(factory, conn, config(), run_id=run_id, actor=actor())
        return live_run(new_id)

    # ----------------------------------------------------------------------- numbers

    def numbers_available() -> bool:
        login = settings.dataforseo_login and settings.dataforseo_password
        return not demo and bool(login) and config().search.provider == "dataforseo"

    def numbers_price_ok(price: float, approved: float) -> None:
        if price > approved + 1e-9:
            raise HTTPException(409, f"This now costs ${price:.3f}. Please look at it again.")

    def numbers_missing(s: Session, run_id: str | None) -> dict[str, site_numbers.Owed]:
        if run_id is None:
            return site_numbers.missing(s)
        if s.get(CrawlRun, run_id) is None:
            raise control.RunNotFoundError(run_id)
        of_run = select(RunItem.website_id).where(RunItem.run_id == run_id)
        return site_numbers.missing(s, set(s.execute(of_run).scalars()))

    @app.get("/api/numbers", operation_id="getNumbers")
    def get_numbers(s: Db, run_id: str | None = None) -> api.NumbersStatus:
        close_lost(s, conn)
        owed = numbers_missing(s, run_id)
        same = NumbersRequest.run_id == run_id if run_id else NumbersRequest.run_id.is_(None)
        newest = select(NumbersRequest).order_by(NumbersRequest.id.desc())
        ended = NumbersRequest.state.in_(["done", "failed"])
        last = s.execute(newest.where(same, ended).limit(1)).scalar_one_or_none()
        waiting = select(func.sum(NumbersRequest.limit_usd)).where(
            NumbersRequest.run_id == run_id, NumbersRequest.state == "waiting"
        )
        return api.NumbersStatus(
            available=numbers_available(), sites=len(owed), cost_usd=site_numbers.cost(owed),
            working=numbers_working(s), waiting_usd=s.scalar(waiting) if run_id else None,
            message=last.message if last else None, spent_usd=last.cost_usd if last else 0,
            failed=last is not None and last.state == "failed",
        )  # fmt: skip

    def numbers_working(s: Session) -> bool:
        stmt = select(NumbersRequest.id).where(NumbersRequest.state.in_(WORKING)).limit(1)
        return s.scalar(stmt) is not None

    @app.post("/api/numbers", operation_id="buyNumbers", status_code=201)
    def buy_numbers(body: api.NumbersIn) -> api.NumbersStatus:
        """Costs money: only for the sites that are missing numbers now, and never more than
        the price that was shown."""
        no_demo()
        if not numbers_available():
            raise HTTPException(409, "These numbers come from DataForSEO, which is not set up.")
        conn.ping()
        with session_scope(factory) as s:
            close_lost(s, conn)
            if numbers_working(s):
                raise HTTPException(409, "Numbers are being fetched already.")
            owed = numbers_missing(s, body.run_id)
            if not owed:
                raise HTTPException(409, "No site needs numbers.")
            numbers_price_ok(site_numbers.cost(owed), body.max_cost_usd)
            sites = [site.website_id for site in owed.values()]
            who = app_settings.display_name(s)
            request_id = ask(s, sites, body.max_cost_usd, actor=who, run_id=body.run_id)
        enqueue_numbers(conn, request_id)
        with session_scope(factory) as s:
            return get_numbers(s, body.run_id)

    # ---------------------------------------------------------------------- settings

    def config_out(cfg: AppConfig) -> api.ConfigOut:
        every = cfg.model_dump(mode="json")
        parts = {
            section: {name: every[section][name] for name in names}
            for section, names in app_settings.EDITABLE.items()
            if section
        }
        return api.ConfigOut(**{n: every[n] for n in app_settings.EDITABLE[""]}, **parts)

    def settings_out() -> api.SettingsOut:
        with session_scope(factory) as s:
            changes = app_settings.get_value(s, app_settings.CONFIG_KEY)
            name = app_settings.display_name(s)
        cfg = app_settings.effective_config(ctx.file_config, changes)
        changed = []
        for key, value in changes.items():
            changed += [f"{key}.{k}" for k in value] if isinstance(value, dict) else [key]

        def key(name: str, note: str, *values: object) -> api.KeyStatus:
            # only whether it is there; the value itself never leaves the server
            return api.KeyStatus(
                name=name, note=note, configured=all(v is not None for v in values)
            )

        return api.SettingsOut(
            name=name,
            config=config_out(cfg),
            defaults=config_out(ctx.file_config),
            changed=sorted(changed),
            provider=cfg.search.provider,
            keys=[
                key("DataForSEO login", "Searches", settings.dataforseo_login,
                    settings.dataforseo_password),
                key("SerpApi key", "Searches, the alternative", settings.serpapi_key),
                key("Contact email", "Shown to every site the crawler visits",
                    settings.user_agent_contact_email),
                key("Alert webhook", "Messages to Discord or Slack, optional",
                    settings.alert_webhook_url),
                key("Sentry", "Error reports, optional", settings.sentry_dsn),
            ],
        )  # fmt: skip

    @app.get("/api/settings", operation_id="getSettings")
    def get_settings() -> api.SettingsOut:
        return settings_out()

    @app.put("/api/settings", operation_id="saveSettings")
    def save_settings(body: api.SettingsIn) -> api.SettingsOut:
        with session_scope(factory) as s:
            who = app_settings.display_name(s)
            if body.changes:
                app_settings.save_changes(s, ctx.file_config, body.changes, actor=who)
            if body.name is not None and body.name.strip() and body.name.strip() != who:
                new = {"name": body.name.strip()}
                app_settings.set_value(s, app_settings.PROFILE_KEY, new)
                audit.record(
                    s, who, "settings.name", "settings", "name", old={"name": who}, new=new
                )
        live.nudge()
        return settings_out()

    async def seed_rows(request: Request) -> list[dict[str, str]]:
        kind = request.headers.get("content-type", "").split(";")[0].strip()
        if kind not in ("text/csv", "text/plain"):
            raise HTTPException(422, "Please choose a CSV file.")
        raw = await request.body()
        if len(raw) > SEED_BYTES:
            raise HTTPException(413, "The file is larger than 1 MB.")
        if b"\x00" in raw:
            raise HTTPException(422, "This is not a text file.")
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise HTTPException(422, "Please save the file as UTF-8 text.") from None
        return [{"value": seed.value, "niche": seed.niche or ""} for seed in parse_seed_csv(text)]

    def check_seeds(s: Session, rows: list[dict[str, str]]) -> tuple[api.SeedPreview, dict]:
        blocklist = Blocklist(config().blocklist)
        out = dict.fromkeys(("new", "known", "blocked", "invalid", "duplicates"), 0)
        sample: list[dict[str, str]] = []
        fresh: dict[str, str | None] = {}
        seen: set[str] = set()
        known = set(s.execute(select(Website.domain)).scalars())
        for row in rows:
            domain = try_normalise_domain(row["value"])
            if domain is None:
                result = "invalid"
            elif domain in seen:
                result = "duplicates"
            elif blocklist.is_blocked(domain):
                result = "blocked"
            else:
                result = "known" if domain in known else "new"
            seen.add(domain or "")
            out[result] += 1
            if result == "new":
                fresh[domain] = row["niche"] or None
            if len(sample) < 50:
                shown = {"input": row["value"][:200], "site": domain or "", "niche": row["niche"]}
                sample.append({**shown, "result": result})
        return api.SeedPreview(total=len(rows), sample=sample, **out), fresh

    csv_body = {
        "requestBody": {"content": {"text/csv": {"schema": {"type": "string"}}}, "required": True}
    }

    @app.post("/api/settings/seeds/preview", operation_id="previewSeeds", openapi_extra=csv_body)
    async def preview_seeds(request: Request) -> api.SeedPreview:
        rows = await seed_rows(request)
        with session_scope(factory) as s:
            preview = check_seeds(s, rows)[0]
        if numbers_available():
            preview.numbers_usd = site_numbers.price(preview.new)
        return preview

    @app.post("/api/settings/seeds", operation_id="importSeeds", openapi_extra=csv_body)
    async def import_seeds(
        request: Request,
        crawl: bool = False,
        numbers_max_usd: Annotated[float | None, Query(ge=0, le=25)] = None,
    ) -> api.SeedPreview:
        """``crawl``: visit the new sites at once, and only those. Costs no searches.
        ``numbers_max_usd``: afterwards buy numbers for those that take guest posts."""
        if numbers_max_usd is not None and not (crawl and numbers_available()):
            raise HTTPException(422, "Numbers need DataForSEO, and a crawl first.")
        rows = await seed_rows(request)
        if crawl:
            no_demo()
            conn.ping()  # without the queue nothing is saved, so the file can be sent again
        with session_scope(factory) as s:
            preview, fresh = check_seeds(s, rows)
            if numbers_max_usd is not None:
                numbers_price_ok(site_numbers.price(len(fresh)), numbers_max_usd)
            for domain, niche in fresh.items():
                Repos(s).websites.upsert(domain, niche=niche, status="new")
            who = app_settings.display_name(s)
            audit.record(s, who, "sites.import", "sites", "-", new={"sites": len(fresh)})
            s.flush()
            stmt = select(Website.id).where(Website.domain.in_(fresh))
            added = list(s.execute(stmt).scalars()) if crawl else []
        if added:
            preview.run_id, preview.crawling = control.crawl_sites(
                factory, conn, config(), added, actor=actor(), source="import"
            )
            if numbers_max_usd is not None:
                with session_scope(factory) as s:
                    ask(
                        s, added, numbers_max_usd, actor=app_settings.display_name(s),
                        run_id=preview.run_id, after_run=True,
                    )  # fmt: skip
                run_ended(factory, conn, preview.run_id)  # if it was over before that was saved
        live.nudge()
        return preview

    @app.get("/api/views", operation_id="listViews")
    def list_views(s: Db) -> list[api.ViewOut]:
        rows = s.execute(select(SavedView).order_by(SavedView.name)).scalars()
        return [api.ViewOut(id=v.id, name=v.name, query=v.query) for v in rows]

    @app.post("/api/views", operation_id="saveView", status_code=201)
    def save_view(body: api.ViewIn) -> api.ViewOut:
        try:
            with session_scope(factory) as s:
                view = SavedView(name=body.name.strip(), query=body.query)
                s.add(view)
                s.flush()
                return api.ViewOut(id=view.id, name=view.name, query=view.query)
        except IntegrityError:
            raise HTTPException(409, "A view with this name exists already.") from None

    @app.delete("/api/views/{view_id}", operation_id="deleteView", status_code=204)
    def delete_view(s: Db, view_id: int) -> None:
        view = s.get(SavedView, view_id)
        if view is not None:
            s.delete(view)

    @app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "DELETE"],
                   include_in_schema=False)  # fmt: skip
    def unknown(path: str) -> None:
        raise HTTPException(404, "There is nothing at this address.")

    # ---------------------------------------------------------------------- frontend

    folder = web or static_dir()
    if (folder / "index.html").is_file():
        app.mount("/assets", StaticFiles(directory=folder / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def page(path: str) -> FileResponse:
            """Every other address is a screen of the single-page app."""
            name = path if path in ("favicon.png", "theme.js") else "index.html"
            return FileResponse(folder / name, headers={"cache-control": "no-cache"})

    return app
