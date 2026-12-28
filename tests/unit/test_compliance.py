"""Guard rail: the codebase must never contain outreach capabilities.

Fails the build if source code imports mail libraries or issues HTTP methods that
could submit forms (POST/PUT/PATCH/DELETE). Search-provider APIs that need POST must be
added to ALLOWED_WRITE_CALLS explicitly, with a justification.
"""

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "prospector"

FORBIDDEN_PATTERNS = {
    "mail library import": re.compile(r"^\s*(import|from)\s+(smtplib|email\.mime|yagmail)\b", re.M),
    # .post/.put/.patch( anywhere; .delete( only on HTTP-client-like names, because
    # SQLAlchemy sessions and RQ jobs legitimately have .delete() for local data.
    "HTTP write method": re.compile(
        r"\.(post|put|patch)\("
        r"|\b(httpx|requests|aiohttp|client|http_client|http|browser|page)\.delete\("
        r"|\.(request|stream|build_request)\(\s*['\"](POST|PUT|PATCH|DELETE)['\"]",
        re.I,
    ),
    "browser form fill/submit": re.compile(r"\.(fill|submit|type)\(\s*['\"]", re.I),
}

# path relative to src/prospector -> reason. Keep this list tiny and reviewed.
# path relative to src/prospector -> (reason, guard). Each file may hold exactly one write
# call, and the guard text must appear in it, proving where the POST can go.
ALLOWED_WRITE_CALLS: dict[str, tuple[str, str]] = {
    # Ollama's /api/generate only accepts POST. The URL is the operator's own OLLAMA_URL
    # from .env (a local LLM server), never a crawled site; see test_extractors_summary.
    "extractors/summariser.py": (
        "local Ollama summary API (POST /api/generate)",
        'f"{self.base_url}/api/generate"',
    ),
    # DataForSEO's API only accepts POST. It goes to the search API's fixed address, with the
    # operator's own login, never to a crawled site; see test_dataforseo_provider.
    "discovery/providers/dataforseo.py": (
        "search and site numbers (POST to the paths written in this file)",
        'API_BASE = "https://api.dataforseo.com/v3"',
    ),
    # Run alerts to the operator's own Discord/Slack webhook (ALERT_WEBHOOK_URL). Any
    # other host is refused before the POST; see test_observability.
    "observability/alerts.py": (
        "operator's Discord/Slack webhook alerts",
        "kind = webhook_kind(url)",
    ),
}


# The dashboard's own routes: "@app.post('/api/...')" at the start of a line *receives* a
# request, it cannot send one. Only this exact form, only in this file. The complete list of
# those routes is checked in test_dashboard_api.
ROUTE = re.compile(r"^    @app\.(post|put|delete)\((?=\s*[\"']/api/)", re.M)


def _scanned(rel: str, text: str) -> str:
    return ROUTE.sub("    @route(", text) if rel == "dashboard/app.py" else text


def _source_files() -> list[Path]:
    return sorted(SRC.rglob("*.py"))


def test_guard_patterns() -> None:
    http = FORBIDDEN_PATTERNS["HTTP write method"]
    for bad in (
        "await client.post(url, data=form)",
        "httpx.put(url)",
        "requests.patch(u)",
        "client.delete(url)",
        "await client.request('POST', url)",
        'client.stream("PUT", url)',
    ):
        assert http.search(bad), bad
    for ok in ("session.delete(row)", "job.delete()", "await client.get(url)", "s.delete(dl)"):
        assert not http.search(ok), ok
    assert FORBIDDEN_PATTERNS["mail library import"].search("import smtplib")
    assert FORBIDDEN_PATTERNS["browser form fill/submit"].search("page.fill('#email', x)")


def test_source_tree_exists() -> None:
    assert _source_files(), "no source files found"


def test_allowed_write_calls_are_minimal() -> None:
    """Each allow-listed file holds exactly one write call, behind its guard."""
    http = FORBIDDEN_PATTERNS["HTTP write method"]
    for rel, (_reason, guard) in ALLOWED_WRITE_CALLS.items():
        text = (SRC / rel).read_text(encoding="utf-8")
        matches = list(http.finditer(text))
        assert len(matches) == 1, f"{rel}: expected exactly one write call"
        assert guard in text, f"{rel}: guard {guard!r} missing"
        if "api/generate" in guard:  # the URL is built right in the call
            call = text[matches[0].start() : matches[0].start() + 200]
            assert "/api/generate" in call
        else:  # the guard runs before the call
            assert text.index(guard) < matches[0].start(), f"{rel}: guard after the call"


def test_only_route_definitions_are_left_out_of_the_scan() -> None:
    http = FORBIDDEN_PATTERNS["HTTP write method"]
    route = '    @app.post("/api/runs", status_code=201)\n'
    assert not http.search(_scanned("dashboard/app.py", route))
    assert http.search(_scanned("dashboard/data.py", route))  # no other file
    for call in ('    httpx.post("/api/x")', "    client.post(url)", "    x = app.post('/api/y')"):
        assert http.search(_scanned("dashboard/app.py", call)), call


def test_no_outreach_capabilities() -> None:
    violations: list[str] = []
    for path in _source_files():
        rel = path.relative_to(SRC).as_posix()
        text = _scanned(rel, path.read_text(encoding="utf-8"))
        for label, pattern in FORBIDDEN_PATTERNS.items():
            if label == "HTTP write method" and rel in ALLOWED_WRITE_CALLS:
                continue
            for match in pattern.finditer(text):
                line = text.count("\n", 0, match.start()) + 1
                violations.append(f"{rel}:{line}: {label}: {match.group(0)!r}")
    assert not violations, "Outreach-capable code found:\n" + "\n".join(violations)
