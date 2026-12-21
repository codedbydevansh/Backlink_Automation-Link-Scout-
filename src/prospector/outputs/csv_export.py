"""CSV export of lead rows."""

from __future__ import annotations

import csv
import io
import os
import tempfile
from pathlib import Path

from prospector.outputs.leads import as_table


def to_csv_text(rows: list[dict[str, object]]) -> str:
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerows(as_table(rows))
    return buf.getvalue()


def write_csv(rows: list[dict[str, object]], path: str | Path) -> Path:
    """Write atomically (temp file + rename), UTF-8 with BOM so Excel shows accents."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as fh:
            csv.writer(fh, lineterminator="\n").writerows(as_table(rows))
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path
