"""Per-site crawl pipeline (the RQ job's handler). Implemented in phase 4.

Until then this placeholder touches nothing: the site keeps status ``new``.
"""

from __future__ import annotations

from typing import Any


def crawl_site(domain: str, run_id: str, ctx: Any) -> str:
    return "noop: crawler not implemented yet"
