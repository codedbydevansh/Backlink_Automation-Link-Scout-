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
ALLOWED_WRITE_CALLS: dict[str, str] = {
    # Ollama's /api/generate only accepts POST. The URL is the operator's own OLLAMA_URL
    # from .env (a local LLM server), never a crawled site; see test_extractors_summary.
    "extractors/summariser.py": "local Ollama summary API (POST /api/generate)",
}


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
    """Allow-listed files may only POST to Ollama's /api/generate, nothing else."""
    http = FORBIDDEN_PATTERNS["HTTP write method"]
    for rel in ALLOWED_WRITE_CALLS:
        text = (SRC / rel).read_text(encoding="utf-8")
        matches = list(http.finditer(text))
        assert len(matches) == 1, f"{rel}: expected exactly one write call"
        line = text[matches[0].start() : text.index("\n", matches[0].start() + 200)]
        assert "/api/generate" in line, f"{rel}: write call must target /api/generate"


def test_no_outreach_capabilities() -> None:
    violations: list[str] = []
    for path in _source_files():
        rel = path.relative_to(SRC).as_posix()
        text = path.read_text(encoding="utf-8")
        for label, pattern in FORBIDDEN_PATTERNS.items():
            if label == "HTTP write method" and rel in ALLOWED_WRITE_CALLS:
                continue
            for match in pattern.finditer(text):
                line = text.count("\n", 0, match.start()) + 1
                violations.append(f"{rel}:{line}: {label}: {match.group(0)!r}")
    assert not violations, "Outreach-capable code found:\n" + "\n".join(violations)
