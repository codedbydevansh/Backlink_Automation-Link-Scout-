"""Live updates. One background thread looks at the database and Redis, repairs a run after a
crash, and hands every change to the open browser windows (Server-Sent Events)."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import AsyncIterator, Callable

import structlog
from redis import Redis
from sqlalchemy.orm import Session, sessionmaker

from prospector.config import AppConfig, AppContext, ConfigError
from prospector.dashboard import schemas as api
from prospector.dashboard.data import overview
from prospector.discovery.providers import make_provider
from prospector.discovery.providers.base import SearchProviderError
from prospector.discovery.query_builder import build_queries
from prospector.queue import control
from prospector.storage.db import session_scope
from prospector.storage.models import utcnow
from prospector.storage.repositories import Repos

log = structlog.get_logger(__name__)

TICK = 1.0  # seconds between looks while somebody is watching
REPAIR_EVERY = 10.0
SEARCHES_EVERY = 300.0
PING_EVERY = 10.0  # the browser treats silence as a lost connection


class Live:
    def __init__(
        self,
        ctx: AppContext,
        factory: sessionmaker[Session],
        conn: Redis,
        config: Callable[[], AppConfig],
        *,
        demo: bool = False,
    ) -> None:
        self.ctx, self.factory, self.conn, self.config, self.demo = ctx, factory, conn, config, demo
        self._listeners: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue[str]]] = set()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._searches: tuple[int | None, object] = (None, None)
        self._searches_at = 0.0
        self._last = ""

    # ------------------------------------------------------------------ what to show

    def search_status(self) -> api.SearchStatus:
        cfg = self.config()
        configured = False
        if not self.demo:
            try:
                make_provider(self.ctx)
                configured = True
            except ConfigError:
                pass
        if configured and time.monotonic() - self._searches_at > SEARCHES_EVERY:
            self._searches_at = time.monotonic()
            self._searches = (self._ask_provider(), utcnow())
        with session_scope(self.factory) as s:
            used = Repos(s).search_queries.count_this_cycle(cfg.search.provider)
        left, checked = self._searches
        return api.SearchStatus(
            provider=cfg.search.provider,
            configured=configured,
            left=left,
            budget_left=max(0, cfg.search.monthly_budget - used),
            checked_at=checked,
        )

    def _ask_provider(self) -> int | None:
        async def ask() -> int | None:
            async with make_provider(self.ctx, max_retries=0) as provider:
                return await provider.remaining_searches()

        try:
            return asyncio.run(ask())
        except SearchProviderError as exc:
            log.warning("dashboard.searches_unknown", error=str(exc))
            return None

    def searches_changed(self) -> None:
        self._searches_at = 0.0

    def snapshot(self) -> api.Overview:
        cfg = self.config()
        workers = [] if self.demo else control.sync_workers(self.factory, self.conn)
        search = self.search_status()
        queries = build_queries(cfg.niches, cfg.footprints, cfg.search.query_variants)
        with session_scope(self.factory) as s:
            return overview(
                s,
                demo=self.demo,
                workers=workers,
                search=search,
                usual_searches=len(queries) * cfg.search.max_pages,
            )

    # ------------------------------------------------------------------- background

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="dashboard-live", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def nudge(self) -> None:
        """Something was just changed here: tell everybody now, not at the next tick."""
        self._wake.set()

    def _run(self) -> None:
        repaired = 0.0
        while not self._stop.is_set():
            try:
                if not self.demo and time.monotonic() - repaired > REPAIR_EVERY:
                    repaired = time.monotonic()
                    control.reconcile(self.factory, self.conn, self.config())
                if self._listeners:
                    self._publish(self.snapshot())
            except Exception as exc:  # database or Redis away: keep trying
                log.warning("dashboard.update_failed", error=type(exc).__name__)
            self._wake.wait(TICK)
            self._wake.clear()

    def _publish(self, data: api.Overview) -> None:
        same = data.model_dump_json(exclude={"at": True, "run": {"seconds": True}})
        if same == self._last:
            return
        self._last = same
        message = f"event: overview\ndata: {data.model_dump_json()}\n\n"
        with self._lock:
            listeners = list(self._listeners)
        for loop, queue in listeners:
            loop.call_soon_threadsafe(queue.put_nowait, message)

    # -------------------------------------------------------------------- listeners

    async def listen(self) -> AsyncIterator[str]:
        entry = (asyncio.get_running_loop(), asyncio.Queue())
        with self._lock:
            self._listeners.add(entry)
        try:
            yield "retry: 2000\n\n"
            first = await asyncio.to_thread(self.snapshot)
            yield f"event: overview\ndata: {first.model_dump_json()}\n\n"
            while not self._stop.is_set():
                try:
                    yield await asyncio.wait_for(entry[1].get(), timeout=PING_EVERY)
                except TimeoutError:
                    yield "event: ping\ndata: {}\n\n"
        finally:
            with self._lock:
                self._listeners.discard(entry)
