"""SerpAPI provider against saved responses (respx; no real network)."""

import json
from pathlib import Path

import httpx
import pytest
import respx

from prospector.discovery.providers import (
    AuthError,
    QuotaExceededError,
    RateLimitedError,
    SearchProviderError,
    SerpApiProvider,
)
from prospector.discovery.providers.serpapi import ACCOUNT_URL, SERPAPI_URL, parse_response

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "serpapi"
KEY = "test-secret-key-123"


def fixture(name: str) -> dict:
    return json.loads((FIX / name).read_text(encoding="utf-8"))


class SleepRecorder:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


@pytest.fixture
def sleeper() -> SleepRecorder:
    return SleepRecorder()


@pytest.fixture
async def provider(sleeper):
    async with httpx.AsyncClient() as client:
        yield SerpApiProvider(KEY, client=client, sleep=sleeper, max_retries=3)


@respx.mock
async def test_parses_results_and_pagination(provider) -> None:
    route = respx.get(SERPAPI_URL).mock(
        return_value=httpx.Response(200, json=fixture("page1.json"))
    )
    page = await provider.search('"write for us" digital marketing', page=1)
    assert len(page.results) == 10
    assert page.results[0].url == "https://www.growthblog.com/write-for-us/"
    assert page.results[0].position == 1
    assert page.has_more is True

    params = route.calls.last.request.url.params
    assert params["q"] == '"write for us" digital marketing'
    assert params["engine"] == "google"
    assert params["start"] == "0"
    assert params["api_key"] == KEY
    assert "num" not in params  # Google pages are 10; only sent when configured otherwise
    assert route.calls.last.request.method == "GET"


@respx.mock
async def test_last_page_and_missing_links(provider) -> None:
    route = respx.get(SERPAPI_URL).mock(
        return_value=httpx.Response(200, json=fixture("page2_last.json"))
    )
    page = await provider.search("q", page=2)
    assert [r.url for r in page.results] == [
        "https://techwriters.dev/write-for-us",
        "http://startupnotes.in/contribute/",
    ]
    assert page.has_more is False
    assert route.calls.last.request.url.params["start"] == "10"


@respx.mock
async def test_no_results_is_not_an_error(provider) -> None:
    respx.get(SERPAPI_URL).mock(return_value=httpx.Response(200, json=fixture("no_results.json")))
    page = await provider.search("very obscure query")
    assert page.results == [] and page.has_more is False


@respx.mock
async def test_invalid_key_fails_fast_without_leaking_key(provider, sleeper) -> None:
    route = respx.get(SERPAPI_URL).mock(
        return_value=httpx.Response(401, json=fixture("invalid_key.json"))
    )
    with pytest.raises(AuthError) as info:
        await provider.search("q")
    assert route.call_count == 1 and sleeper.calls == []
    assert KEY not in str(info.value)


@respx.mock
async def test_out_of_searches_is_fatal(provider) -> None:
    respx.get(SERPAPI_URL).mock(
        return_value=httpx.Response(429, json=fixture("out_of_searches.json"))
    )
    with pytest.raises(QuotaExceededError):
        await provider.search("q")


@respx.mock
async def test_429_honours_retry_after_then_succeeds(provider, sleeper) -> None:
    route = respx.get(SERPAPI_URL).mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "7"}, json={}),
            httpx.Response(429, json={}),
            httpx.Response(200, json=fixture("page2_last.json")),
        ]
    )
    page = await provider.search("q")
    assert route.call_count == 3
    assert sleeper.calls == [7.0, 4.0]  # Retry-After, then exponential backoff (2**2)
    assert len(page.results) == 2


@respx.mock
async def test_429_exhausted_raises_rate_limited(provider, sleeper) -> None:
    route = respx.get(SERPAPI_URL).mock(return_value=httpx.Response(429, json={}))
    with pytest.raises(RateLimitedError) as info:
        await provider.search("q")
    assert route.call_count == 4  # 1 + max_retries
    assert sleeper.calls == [2.0, 4.0, 8.0]
    assert KEY not in str(info.value)


@respx.mock
async def test_retry_after_is_capped(sleeper) -> None:
    respx.get(SERPAPI_URL).mock(
        side_effect=[
            httpx.Response(503, headers={"Retry-After": "3600"}),
            httpx.Response(200, json=fixture("page2_last.json")),
        ]
    )
    async with httpx.AsyncClient() as client:
        p = SerpApiProvider(KEY, client=client, sleep=sleeper, max_backoff=30)
        await p.search("q")
    assert sleeper.calls == [30]


@respx.mock
async def test_timeouts_and_5xx_are_retried(provider, sleeper) -> None:
    respx.get(SERPAPI_URL).mock(
        side_effect=[
            httpx.ReadTimeout("slow"),
            httpx.ConnectError("refused"),
            httpx.Response(502),
            httpx.Response(200, json=fixture("page1.json")),
        ]
    )
    page = await provider.search("q")
    assert len(page.results) == 10
    assert len(sleeper.calls) == 3


@respx.mock
async def test_persistent_5xx_is_search_error(provider) -> None:
    respx.get(SERPAPI_URL).mock(return_value=httpx.Response(500))
    with pytest.raises(SearchProviderError) as info:
        await provider.search("q")
    assert not isinstance(info.value, RateLimitedError)


@respx.mock
async def test_other_4xx_not_retried(provider, sleeper) -> None:
    route = respx.get(SERPAPI_URL).mock(
        return_value=httpx.Response(400, json={"error": "Missing query `q` parameter."})
    )
    with pytest.raises(SearchProviderError, match="Missing query"):
        await provider.search("")
    assert route.call_count == 1 and sleeper.calls == []


@respx.mock
async def test_pages_by_ten_and_never_sends_num(provider) -> None:
    """Google ignores ``num``; SerpApi documents start = 0, 10, 20."""
    route = respx.get(SERPAPI_URL).mock(return_value=httpx.Response(200, json={}))
    page = await provider.search("q", page=3)
    params = route.calls.last.request.url.params
    assert params["start"] == "20" and "num" not in params
    assert page.results == []


@respx.mock
async def test_remaining_searches_returns_only_the_number(provider, caplog) -> None:
    respx.get(ACCOUNT_URL).respond(
        json={"api_key": KEY, "account_email": "me@corp.com", "total_searches_left": 241}
    )
    with caplog.at_level("DEBUG"):
        assert await provider.remaining_searches() == 241
    assert KEY not in caplog.text and "me@corp.com" not in caplog.text


@respx.mock
async def test_raw_response_has_no_key(provider) -> None:
    body = {
        "api_key": KEY,
        "search_metadata": {"json_endpoint": f"https://serpapi.com/x.json?api_key={KEY}"},
        "organic_results": [{"link": "https://a.com/"}],
    }
    respx.get(SERPAPI_URL).respond(json=body)
    page = await provider.search("q")
    assert KEY not in json.dumps(page.raw)
    assert parse_response(page.raw).results == page.results  # a saved copy can be replayed


async def test_rejects_empty_key_and_bad_page(provider) -> None:
    with pytest.raises(ValueError):
        SerpApiProvider("")
    with pytest.raises(ValueError):
        await provider.search("q", page=0)
