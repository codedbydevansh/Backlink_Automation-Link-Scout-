"""Webhook alerts to the operator's own Discord or Slack channel.

- when a run finishes: a short summary;
- when a run's error rate (dead sites / finished sites) passes a threshold: once per run.

The webhook URL comes only from ALERT_WEBHOOK_URL in .env and must be a Discord or
Slack webhook host. This POST is not outreach: it never goes to a crawled site.
See ALLOWED_WRITE_CALLS in tests/unit/test_compliance.py.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

import httpx
import structlog
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from prospector.queue.checkpoint import RunRepo
from prospector.storage.models import ItemState, LinkPolicy, RunItem, Website

log = structlog.get_logger(__name__)

DISCORD_HOSTS = {"discord.com", "discordapp.com", "ptb.discord.com", "canary.discord.com"}
SLACK_HOSTS = {"hooks.slack.com"}
MAX_TEXT = 1900  # Discord rejects messages over 2000 characters


class WebhookError(ValueError):
    pass


def webhook_kind(url: str) -> str:
    """'discord' or 'slack'; anything else is refused."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https":
        raise WebhookError("the alert webhook must use https")
    if host in DISCORD_HOSTS and parts.path.startswith("/api/webhooks/"):
        return "discord"
    if host in SLACK_HOSTS and parts.path.startswith("/services/"):
        return "slack"
    raise WebhookError("ALERT_WEBHOOK_URL must be a Discord or Slack incoming-webhook URL")


def send_alert(url: str | None, text: str, *, transport: httpx.BaseTransport | None = None) -> bool:
    """Send one message. Never raises: alerting must not break a crawl."""
    if not url:
        return False
    try:
        kind = webhook_kind(url)
    except WebhookError as exc:
        log.error("alert.bad_webhook", error=str(exc))
        return False
    text = text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1] + "…"
    payload = {"content": text} if kind == "discord" else {"text": text}
    try:
        with httpx.Client(timeout=10, transport=transport) as client:
            resp = client.post(url, json=payload)
        resp.raise_for_status()
    except httpx.HTTPError as exc:
        # the URL holds the webhook secret: log the kind only
        log.warning("alert.failed", kind=kind, error=type(exc).__name__)
        return False
    log.info("alert.sent", kind=kind)
    return True


# ------------------------------------------------------------------- messages


def run_stats(session: Session, run_id: str) -> dict[str, Any]:
    runs = RunRepo(session)
    run = runs.get(run_id)
    states = runs.counts(run_id)
    site_ids = select(RunItem.website_id).where(RunItem.run_id == run_id)
    statuses = dict(
        session.execute(
            select(Website.status, func.count())
            .where(Website.id.in_(site_ids))
            .group_by(Website.status)
        ).all()
    )
    labels = dict(
        session.execute(
            select(LinkPolicy.final_label, func.count())
            .where(LinkPolicy.website_id.in_(site_ids))
            .group_by(LinkPolicy.final_label)
        ).all()
    )
    finished = states.get(ItemState.DONE.value, 0) + states.get(ItemState.DEAD.value, 0)
    dead = states.get(ItemState.DEAD.value, 0)
    duration = None
    if run is not None and run.finished_at is not None:
        duration = (run.finished_at - run.started_at).total_seconds()
    return {
        "run_id": run_id,
        "total": run.total if run else 0,
        "states": states,
        "statuses": statuses,
        "labels": labels,
        "finished": finished,
        "dead": dead,
        "error_rate": dead / finished if finished else 0.0,
        "duration_s": duration,
    }


def _fmt_counts(counts: dict[str, int]) -> str:
    return ", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "none"


def run_finished_message(stats: dict[str, Any]) -> str:
    duration = stats["duration_s"]
    took = f" in {duration / 60:.1f} min" if duration is not None else ""
    return (
        f"Prospector run {stats['run_id']} finished{took}: {stats['total']} sites.\n"
        f"Sites: {_fmt_counts(stats['statuses'])}\n"
        f"Labels: {_fmt_counts(stats['labels'])}\n"
        f"Errors: {stats['dead']} dead ({stats['error_rate']:.0%})"
    )


def error_rate_message(stats: dict[str, Any], threshold: float) -> str:
    return (
        f"Prospector run {stats['run_id']}: error rate {stats['error_rate']:.0%} passed "
        f"{threshold:.0%} ({stats['dead']} of {stats['finished']} sites failed so far). "
        "Check `prospector stats` and the crawl_log."
    )


# ------------------------------------------------------------------ triggers


def notify_run_finished(session: Session, run_id: str, url: str | None, cfg: Any) -> bool:
    if not url or not cfg.on_run_finish:
        return False
    return send_alert(url, run_finished_message(run_stats(session, run_id)))


def check_error_rate(
    session: Session, run_id: str, url: str | None, cfg: Any, redis: Any = None
) -> bool:
    """Alert once per run when dead/finished >= threshold (after min_items finished)."""
    if not url or cfg.error_rate_threshold is None:
        return False
    stats = run_stats(session, run_id)
    if stats["finished"] < cfg.min_items or stats["error_rate"] < cfg.error_rate_threshold:
        return False
    if redis is not None:
        # one alert per run across all workers
        key = f"prospector:alert:error-rate:{run_id}"
        if not redis.set(key, b"1", nx=True, ex=7 * 24 * 3600):
            return False
    return send_alert(url, error_rate_message(stats, cfg.error_rate_threshold))
