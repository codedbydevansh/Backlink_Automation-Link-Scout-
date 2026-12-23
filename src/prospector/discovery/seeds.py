"""Seed domains supplied by hand: a CSV file and/or a Google Sheet.

Both need a header row with a ``domain`` (or ``url`` / ``website``) column and may have a
``niche`` column.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from prospector.config import ConfigError

DOMAIN_COLUMNS = ("domain", "url", "website", "site")


@dataclass(frozen=True)
class Seed:
    value: str
    niche: str | None
    source: str


def _rows_to_seeds(rows: Iterable[Mapping[str, Any]], source: str) -> list[Seed]:
    seeds: list[Seed] = []
    for row in rows:
        lowered = {str(k).strip().lower(): v for k, v in row.items() if k is not None}
        value = next((str(lowered[c]).strip() for c in DOMAIN_COLUMNS if lowered.get(c)), "")
        if not value:
            continue
        niche = str(lowered.get("niche") or "").strip() or None
        seeds.append(Seed(value=value, niche=niche, source=source))
    return seeds


def _check_header(fieldnames: Iterable[str] | None, source: str) -> None:
    names = {str(f).strip().lower() for f in (fieldnames or [])}
    if not names & set(DOMAIN_COLUMNS):
        raise ConfigError(
            f"{source}: needs a header row with one of these columns: {', '.join(DOMAIN_COLUMNS)}"
        )


def read_seed_csv(path: str | Path) -> list[Seed]:
    path = Path(path)
    if not path.is_file():
        raise ConfigError(f"seed CSV not found: {path}")
    with path.open(encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        _check_header(reader.fieldnames, str(path))
        return _rows_to_seeds(reader, source=f"csv:{path.name}")


def parse_seed_csv(text: str) -> list[Seed]:
    """The same rules for a file that was uploaded instead of read from disk."""
    reader = csv.DictReader(io.StringIO(text, newline=""))
    _check_header(reader.fieldnames, "The file")
    return _rows_to_seeds(reader, source="upload")


def read_seed_sheet(sheet_id: str, service_account_file: str | None = None) -> list[Seed]:
    """Read the first worksheet of a Google Sheet (read-only) with a service account."""
    try:
        import gspread
    except ImportError:
        raise ConfigError(
            "google_sheet_id is set but gspread is not installed. Run: uv sync --extra sheets"
        ) from None
    try:
        client = (
            gspread.service_account(filename=service_account_file)
            if service_account_file
            else gspread.service_account()
        )
        worksheet = client.open_by_key(sheet_id).sheet1
        records = worksheet.get_all_records()
    except FileNotFoundError as exc:
        raise ConfigError(f"Google service account file not found: {exc.filename}") from None
    except Exception as exc:  # gspread raises many types; surface them clearly
        raise ConfigError(f"Could not read Google Sheet {sheet_id}: {exc}") from None
    if records:
        _check_header(records[0].keys(), f"sheet:{sheet_id}")
    return _rows_to_seeds(records, source=f"sheet:{sheet_id}")
