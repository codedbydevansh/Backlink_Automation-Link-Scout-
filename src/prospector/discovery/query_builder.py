"""Turn niches x footprints into search queries."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

VARIANTS: tuple[str, ...] = ("phrase", "intitle", "inurl")


@dataclass(frozen=True)
class QuerySpec:
    query: str
    niche: str
    footprint: str
    variant: str


def footprint_slug(footprint: str) -> str:
    """``"Write for us"`` -> ``write-for-us`` (for ``inurl:``)."""
    return re.sub(r"[^a-z0-9]+", "-", footprint.lower()).strip("-")


def _render(variant: str, footprint: str, niche: str) -> str:
    if variant == "phrase":
        return f'"{footprint}" {niche}'
    if variant == "intitle":
        return f'intitle:"{footprint}" {niche}'
    if variant == "inurl":
        return f"inurl:{footprint_slug(footprint)} {niche}"
    raise ValueError(f"unknown query variant: {variant!r}")


def build_queries(
    niches: Iterable[str],
    footprints: Iterable[str],
    variants: Sequence[str] = VARIANTS,
) -> list[QuerySpec]:
    """Every niche x footprint x variant, in a stable order, without duplicates.

    ``"write for us"`` + ``ai services`` gives::

        "write for us" ai services
        intitle:"write for us" ai services
        inurl:write-for-us ai services
    """
    footprints = list(footprints)
    seen: set[str] = set()
    specs: list[QuerySpec] = []
    for niche in niches:
        niche = " ".join(niche.split())
        if not niche:
            continue
        for raw_fp in footprints:
            fp = " ".join(raw_fp.strip().strip('"').split())
            if not fp:
                continue
            for variant in variants:
                query = _render(variant, fp, niche)
                key = query.lower()
                if key not in seen:
                    seen.add(key)
                    specs.append(QuerySpec(query=query, niche=niche, footprint=fp, variant=variant))
    return specs
