"""Optional: copy lead rows into a Google Sheet tab (gspread + service account).

Writes only to the operator's own spreadsheet. The tab is replaced on every sync and
values are written RAW, so nothing scraped is ever evaluated as a formula. The first
tab is never touched: it may hold the seed list (see discovery/seeds.py).
"""

from __future__ import annotations

from typing import Any

from prospector.config import ConfigError
from prospector.outputs.leads import COLUMNS, as_table

DEFAULT_WORKSHEET = "Leads"


def _client(service_account_file: str | None) -> Any:
    try:
        import gspread
    except ImportError:
        raise ConfigError("Sheet sync needs gspread. Run: uv sync --extra sheets") from None
    try:
        if service_account_file:
            return gspread.service_account(filename=service_account_file)
        return gspread.service_account()
    except FileNotFoundError as exc:
        raise ConfigError(f"Google service account file not found: {exc.filename}") from None


def _worksheet(spreadsheet: Any, title: str, rows: int, cols: int) -> Any:
    for ws in spreadsheet.worksheets():
        if ws.title == title:
            if getattr(ws, "index", None) == 0:
                raise ConfigError(
                    f"Refusing to overwrite the first tab {title!r}: it may hold your seeds. "
                    "Use another worksheet name."
                )
            return ws
    return spreadsheet.add_worksheet(title=title, rows=rows, cols=cols)


def sync_to_sheet(
    rows: list[dict[str, object]],
    sheet_id: str,
    *,
    worksheet: str = DEFAULT_WORKSHEET,
    service_account_file: str | None = None,
    client: Any = None,
) -> int:
    """Replace the ``worksheet`` tab with the leads; returns the number of data rows."""
    client = client or _client(service_account_file)
    try:
        spreadsheet = client.open_by_key(sheet_id)
        table = as_table(rows)
        ws = _worksheet(spreadsheet, worksheet, rows=len(table) + 10, cols=len(COLUMNS))
        ws.clear()
        # keywords: gspread 5 and 6 order the positional arguments differently
        ws.update(values=table, range_name="A1", value_input_option="RAW")
    except ConfigError:
        raise
    except Exception as exc:  # gspread raises many types; surface them clearly
        raise ConfigError(f"Could not write to Google Sheet {sheet_id}: {exc}") from None
    return len(rows)
