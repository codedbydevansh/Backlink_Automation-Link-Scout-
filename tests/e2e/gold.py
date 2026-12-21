"""Helpers for the end-to-end gold-set test.

Everything here is pure (no network) so it is unit-tested in
``tests/unit/test_e2e_helpers.py``; the e2e test only feeds it real data.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import Table, func, select
from sqlalchemy.orm import Session

from prospector.crawler.robots import origin_of
from prospector.domain_utils import InvalidDomainError, normalise_domain
from prospector.storage.models import (
    Contact,
    FinalLabel,
    GuestPostPage,
    LinkPolicy,
    SampleArticle,
    Website,
)

GOLD_LABELS = frozenset(label.value for label in FinalLabel)
TARGET_ACCURACY = 0.9

# crawl_log stages that are processing steps, not HTTP requests
NON_REQUEST_STAGES = frozenset({"extract", "classify", "store", "job"})

# natural key of every table the pipeline writes; a re-run must not duplicate any of them
NATURAL_KEYS: dict[str, tuple[Table, tuple[str, ...]]] = {
    "websites": (Website.__table__, ("domain",)),
    "guest_post_pages": (GuestPostPage.__table__, ("website_id", "url")),
    "contacts": (Contact.__table__, ("website_id", "type", "value")),
    "sample_articles": (SampleArticle.__table__, ("website_id", "url")),
    "link_policies": (LinkPolicy.__table__, ("website_id",)),
}


# ------------------------------------------------------------------ gold set


@dataclass(frozen=True)
class GoldRow:
    domain: str
    label: str
    notes: str = ""


def parse_gold_set(text: str) -> list[GoldRow]:
    """Parse ``domain,true_label[,notes]`` rows. Blank lines and ``#`` lines are ignored."""
    numbered = [
        (n, line)
        for n, line in enumerate(text.splitlines(), start=1)
        if line.strip() and not line.lstrip().startswith("#")
    ]
    if not numbered:
        return []
    reader = csv.DictReader(io.StringIO("\n".join(line for _, line in numbered)))
    missing = {"domain", "true_label"} - set(reader.fieldnames or [])
    if missing:
        raise ValueError(f"gold set header must include {', '.join(sorted(missing))}")

    rows: list[GoldRow] = []
    seen: set[str] = set()
    for (line_no, _), record in zip(numbered[1:], reader, strict=True):
        raw_domain = (record.get("domain") or "").strip()
        label = (record.get("true_label") or "").strip().lower()
        try:
            domain = normalise_domain(raw_domain)
        except InvalidDomainError:
            raise ValueError(f"line {line_no}: {raw_domain!r} is not a domain") from None
        if label not in GOLD_LABELS:
            allowed = ", ".join(sorted(GOLD_LABELS))
            raise ValueError(f"line {line_no}: label {label!r} is not one of {allowed}")
        if domain in seen:
            raise ValueError(f"line {line_no}: {domain} is listed twice")
        seen.add(domain)
        rows.append(GoldRow(domain, label, (record.get("notes") or "").strip()))
    return rows


def load_gold_set(path: str | Path) -> list[GoldRow]:
    return parse_gold_set(Path(path).read_text(encoding="utf-8-sig"))


# ------------------------------------------------------------------- scoring


@dataclass(frozen=True)
class Outcome:
    """What the pipeline produced for one site."""

    status: str
    label: str | None = None
    confidence: float | None = None
    reason: str | None = None


@dataclass(frozen=True)
class Scored:
    gold: GoldRow
    outcome: Outcome

    @property
    def predicted(self) -> str:
        # a site that was skipped/failed has no label: shown as its status, counted as a miss
        if self.outcome.status == "crawled" and self.outcome.label:
            return self.outcome.label
        return f"({self.outcome.status})"

    @property
    def correct(self) -> bool:
        return self.predicted == self.gold.label


@dataclass
class Report:
    scored: list[Scored] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.scored)

    @property
    def correct(self) -> int:
        return sum(s.correct for s in self.scored)

    @property
    def accuracy(self) -> float:
        return self.correct / self.total if self.total else 0.0

    @property
    def crawled(self) -> list[Scored]:
        return [s for s in self.scored if s.outcome.status == "crawled"]

    @property
    def crawled_accuracy(self) -> float:
        crawled = self.crawled
        return sum(s.correct for s in crawled) / len(crawled) if crawled else 0.0

    def markdown(self) -> str:
        lines = [
            f"Label accuracy: {self.correct}/{self.total} = {self.accuracy:.0%} "
            f"(target {TARGET_ACCURACY:.0%}); crawled sites only: {self.crawled_accuracy:.0%}",
            "",
            "| domain | true | predicted | confidence | ok | note |",
            "|---|---|---|---|---|---|",
        ]
        for s in self.scored:
            conf = "" if s.outcome.confidence is None else f"{s.outcome.confidence:.2f}"
            note = (s.outcome.reason or s.gold.notes or "").replace("|", "/")[:80]
            mark = "yes" if s.correct else "NO"
            lines.append(
                f"| {s.gold.domain} | {s.gold.label} | {s.predicted} | {conf} | {mark} | {note} |"
            )
        return "\n".join(lines)


def score(gold: Sequence[GoldRow], outcomes: Mapping[str, Outcome]) -> Report:
    missing = Outcome(status="missing", reason="not in the database")
    return Report([Scored(g, outcomes.get(g.domain, missing)) for g in gold])


# ------------------------------------------------------- crawl_log politeness


@dataclass(frozen=True)
class LogRow:
    website_id: int | None
    run_id: str | None
    stage: str
    url: str | None
    status: str
    duration_ms: int | None
    created_at: datetime

    @property
    def is_request(self) -> bool:
        """An HTTP request was made (fetch rows carry a duration; refusals don't)."""
        return (
            self.stage not in NON_REQUEST_STAGES
            and self.duration_ms is not None
            and self.url is not None
        )

    @property
    def started_at(self) -> datetime:
        """The row is written when the request ends; ``duration_ms`` gives the start."""
        return self.created_at - timedelta(milliseconds=self.duration_ms or 0)


def _per_crawl(rows: Iterable[LogRow]) -> dict[tuple, list[LogRow]]:
    groups: dict[tuple, list[LogRow]] = {}
    for row in rows:
        if row.is_request:
            groups.setdefault((row.run_id, row.website_id), []).append(row)
    for group in groups.values():
        group.sort(key=lambda r: r.started_at)
    return groups


@dataclass(frozen=True)
class GapViolation:
    run_id: str | None
    website_id: int | None
    first_url: str | None
    second_url: str | None
    gap_seconds: float


def delay_violations(
    rows: Iterable[LogRow], min_delay: float, tolerance: float = 0.25
) -> list[GapViolation]:
    """Pairs of consecutive requests to one site that started less than ``min_delay`` apart.

    ``tolerance`` absorbs clock/DB write jitter in the reconstructed start times.
    """
    bad = []
    for (run_id, website_id), group in _per_crawl(rows).items():
        for a, b in zip(group, group[1:], strict=False):
            gap = (b.started_at - a.started_at).total_seconds()
            if gap < min_delay - tolerance:
                bad.append(GapViolation(run_id, website_id, a.url, b.url, round(gap, 3)))
    return bad


def min_gaps(rows: Iterable[LogRow]) -> dict[tuple, float]:
    """Smallest gap (seconds) between consecutive requests, per (run_id, website_id)."""
    out = {}
    for key, group in _per_crawl(rows).items():
        gaps = [
            (b.started_at - a.started_at).total_seconds()
            for a, b in zip(group, group[1:], strict=False)
        ]
        if gaps:
            out[key] = min(gaps)
    return out


def robots_order_violations(rows: Iterable[LogRow]) -> list[LogRow]:
    """Requests to an origin made before that origin's robots.txt was requested."""
    bad = []
    for group in _per_crawl(rows).values():
        seen: set[str] = set()
        for row in group:
            origin = origin_of(row.url or "")
            if row.stage == "robots":
                seen.add(origin)
            elif origin not in seen:
                bad.append(row)
    return bad


def disallowed_fetches(
    rows: Iterable[LogRow], allowed: Callable[[str], bool | None]
) -> list[LogRow]:
    """Page requests that robots.txt forbids. ``allowed(url)`` returns None when unknown."""
    return [
        row
        for row in rows
        if row.is_request and row.stage != "robots" and allowed(row.url or "") is False
    ]


# ---------------------------------------------------------------- duplicates


def duplicate_keys(session: Session, table: Table, key_cols: Sequence[str]) -> int:
    """How many extra rows share a natural key (0 = duplicate-free)."""
    cols = [table.c[name] for name in key_cols]
    per_key = select(func.count().label("n")).select_from(table).group_by(*cols).subquery()
    extra = session.execute(select(func.coalesce(func.sum(per_key.c.n - 1), 0))).scalar_one()
    return int(extra)


def duplicate_report(session: Session) -> dict[str, int]:
    return {
        name: duplicate_keys(session, table, cols) for name, (table, cols) in NATURAL_KEYS.items()
    }


def row_counts(session: Session) -> dict[str, int]:
    return {
        name: session.execute(select(func.count()).select_from(table)).scalar_one()
        for name, (table, _cols) in NATURAL_KEYS.items()
    }
