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
    "HTTP write method": re.compile(r"\.(post|put|patch|delete)\(", re.I),
    "browser form fill/submit": re.compile(r"\.(fill|submit|type)\(\s*['\"]", re.I),
}

# path relative to src/prospector -> reason. Keep this list tiny and reviewed.
ALLOWED_WRITE_CALLS: dict[str, str] = {}


def _source_files() -> list[Path]:
    return sorted(SRC.rglob("*.py"))


def test_source_tree_exists() -> None:
    assert _source_files(), "no source files found"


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
