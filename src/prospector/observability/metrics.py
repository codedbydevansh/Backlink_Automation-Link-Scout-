"""Prometheus metrics, computed from the database and Redis when scraped.

Workers are separate processes (and containers), so in-process counters would each see
only a slice. Instead `prospector metrics` serves values read from the shared state:

- prospector_pages_fetched_total{stage,status}   crawl_log rows (every HTTP fetch)
- prospector_errors_total{stage}                  crawl_log rows with an error status
- prospector_sites{status}                        websites per status
- prospector_link_labels{label}                   link_policies per final label
- prospector_queue_length{queue}                  jobs waiting in each RQ queue
- prospector_dead_letters                         sites in the dead-letter table
- prospector_review_queue                         sites waiting for manual review
- prospector_scrape_errors_total                  failed collections (DB/Redis down)

Counters derived from crawl_log only go down if old log rows are purged.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from typing import Any

import structlog
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily
from prometheus_client.registry import CollectorRegistry
from sqlalchemy import func, select

from prospector.storage.db import session_scope
from prospector.storage.models import CrawlLog, DeadLetter, LinkPolicy, SiteStatus, Website
from prospector.storage.review import queue_size

log = structlog.get_logger(__name__)

ERROR_STATUSES = ("error", "http_error", "robots_unreachable")
FETCH_STAGES_EXCLUDED = ("search", "extract", "classify", "store", "job")


class ProspectorCollector:
    def __init__(
        self,
        session_factory,
        redis: Any = None,
        *,
        cache_seconds: float = 10.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.factory = session_factory
        self.redis = redis
        self.cache_seconds = cache_seconds
        self.clock = clock
        self._cache: tuple[float, dict[str, Any]] | None = None
        self.scrape_errors = 0

    # ------------------------------------------------------------ data

    def _snapshot(self) -> dict[str, Any]:
        now = self.clock()
        if self._cache is not None and now - self._cache[0] < self.cache_seconds:
            return self._cache[1]
        data: dict[str, Any] = {}
        with session_scope(self.factory) as s:
            data["log"] = s.execute(
                select(CrawlLog.stage, CrawlLog.status, func.count()).group_by(
                    CrawlLog.stage, CrawlLog.status
                )
            ).all()
            data["sites"] = dict(
                s.execute(select(Website.status, func.count()).group_by(Website.status)).all()
            )
            data["labels"] = dict(
                s.execute(
                    select(LinkPolicy.final_label, func.count()).group_by(LinkPolicy.final_label)
                ).all()
            )
            data["dead"] = s.execute(select(func.count()).select_from(DeadLetter)).scalar_one()
            data["review"] = queue_size(s)
        data["queues"] = self._queue_lengths()
        self._cache = (now, data)
        return data

    def _queue_lengths(self) -> dict[str, int]:
        if self.redis is None:
            return {}
        from prospector.queue.connection import get_queues

        return {q.name: q.count for q in get_queues(self.redis)}

    # --------------------------------------------------------- collect

    def collect(self) -> Iterator[Any]:
        try:
            data = self._snapshot()
        except Exception as exc:  # DB or Redis down: report it, don't crash the server
            self.scrape_errors += 1
            log.warning("metrics.collect_failed", error=type(exc).__name__)
            data = None

        errors = CounterMetricFamily(
            "prospector_scrape_errors", "Metric collections that failed (DB/Redis down)"
        )
        errors.add_metric([], self.scrape_errors)
        yield errors
        if data is None:
            return

        pages = CounterMetricFamily(
            "prospector_pages_fetched", "HTTP fetches by crawl stage and outcome",
            labels=["stage", "status"],
        )  # fmt: skip
        errs = CounterMetricFamily(
            "prospector_errors", "Failed fetches/steps by stage", labels=["stage"]
        )
        by_stage: dict[str, int] = {}
        for stage, status, n in data["log"]:
            if stage not in FETCH_STAGES_EXCLUDED:
                pages.add_metric([stage, status], n)
            if status in ERROR_STATUSES:
                by_stage[stage] = by_stage.get(stage, 0) + n
        for stage, n in sorted(by_stage.items()):
            errs.add_metric([stage], n)
        yield pages
        yield errs

        sites = GaugeMetricFamily("prospector_sites", "Websites per status", labels=["status"])
        for status in SiteStatus:
            sites.add_metric([status.value], data["sites"].get(status.value, 0))
        yield sites

        labels = GaugeMetricFamily(
            "prospector_link_labels", "Classified sites per final label", labels=["label"]
        )
        for label, n in sorted(data["labels"].items()):
            labels.add_metric([label], n)
        yield labels

        queues = GaugeMetricFamily(
            "prospector_queue_length", "Jobs waiting per RQ queue", labels=["queue"]
        )
        for name, n in sorted(data["queues"].items()):
            queues.add_metric([name], n)
        yield queues

        yield GaugeMetricFamily("prospector_dead_letters", "Sites in the dead-letter table",
                                value=data["dead"])  # fmt: skip
        yield GaugeMetricFamily("prospector_review_queue", "Sites waiting for manual review",
                                value=data["review"])  # fmt: skip


def make_registry(session_factory, redis: Any = None, **kw: Any) -> CollectorRegistry:
    registry = CollectorRegistry(auto_describe=False)
    registry.register(ProspectorCollector(session_factory, redis, **kw))
    return registry


def serve(registry: CollectorRegistry, port: int, addr: str = "0.0.0.0") -> None:
    """Blocking HTTP server for /metrics."""
    from prometheus_client import start_http_server

    server, thread = start_http_server(port, addr=addr, registry=registry)
    log.info("metrics.listening", port=port, addr=addr)
    try:
        while thread.is_alive():
            thread.join(1)
    except KeyboardInterrupt:
        server.shutdown()
