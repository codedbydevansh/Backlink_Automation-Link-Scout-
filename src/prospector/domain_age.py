"""When was a domain registered? Asked at the registries themselves, over RDAP (the successor
of WHOIS): free, public and made for programs. Only the date is read, nothing about the owner.

Some country endings have no RDAP server: then there is no answer.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Iterable
from datetime import date

import httpx

from prospector.crawler.netguard import PrivateAddressError, guarded_transport

SERVERS = "https://data.iana.org/rdap/dns.json"  # which registry answers for which ending
PAUSE = 1.0  # seconds between two questions
MAX_BYTES = 2_000_000
HEADERS = {"accept": "application/rdap+json, application/json", "user-agent": "LinkScout/1.0"}


async def _json(client: httpx.AsyncClient, url: str) -> dict | None:
    """The answer, or None: a missing domain, a busy or broken server."""
    if not url.startswith("https://"):
        return None
    try:
        async with client.stream("GET", url, headers=HEADERS, timeout=20) as resp:
            if resp.status_code != 200:
                return None
            body = bytearray()
            async for chunk in resp.aiter_bytes():
                body += chunk
                if len(body) > MAX_BYTES:
                    return None
        data = json.loads(body)
    except (httpx.HTTPError, httpx.InvalidURL, PrivateAddressError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _servers(data: dict | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for endings, urls in (data or {}).get("services") or []:
        if url := next((u for u in urls if u.startswith("https://")), None):
            out |= {ending.lower(): url.rstrip("/") for ending in endings}
    return out


def registered_on(answer: dict | None, today: date) -> date | None:
    for event in (answer or {}).get("events") or []:
        if isinstance(event, dict) and event.get("eventAction") == "registration":
            try:
                day = date.fromisoformat(str(event.get("eventDate"))[:10])
            except ValueError:
                return None
            return day if date(1985, 1, 1) <= day <= today else None
    return None


async def registration_dates(
    domains: Iterable[str],
    found: Callable[[str, date | None], None],
    *,
    today: date,
    transport: httpx.AsyncBaseTransport | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    """Calls ``found(domain, day or None)`` for each domain, one after the other. A domain is
    left out if its registry could not be asked at all, so that it is asked again next time."""
    transport = transport or guarded_transport()
    async with httpx.AsyncClient(
        transport=transport, trust_env=False, follow_redirects=False
    ) as client:
        servers = _servers(await _json(client, SERVERS))
        if not servers:
            return
        for domain in domains:
            server = servers.get(domain.rsplit(".", 1)[-1])
            if server is None:
                found(domain, None)
                continue
            if (answer := await _json(client, f"{server}/domain/{domain}")) is not None:
                found(domain, registered_on(answer, today))
            await sleep(PAUSE)
