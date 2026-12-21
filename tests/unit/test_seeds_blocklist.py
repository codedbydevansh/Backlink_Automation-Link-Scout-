import sys
from datetime import UTC, datetime

import pytest

from prospector.config import ConfigError
from prospector.discovery.blocklist import BASE_BLOCKLIST, Blocklist
from prospector.discovery.seeds import read_seed_csv, read_seed_sheet
from prospector.http_utils import parse_retry_after

# --------------------------------------------------------------------- blocklist


def test_base_blocklist_always_applies() -> None:
    bl = Blocklist()
    assert "medium.com" in bl and "facebook.com" in bl and "amazon.in" in bl
    assert "growthblog.com" not in bl
    assert len(bl) == len(BASE_BLOCKLIST)


def test_config_entries_are_normalised_and_added() -> None:
    bl = Blocklist(["https://www.Example-Spam.com/path", "not a domain"])
    assert bl.is_blocked("example-spam.com")
    assert len(bl) == len(BASE_BLOCKLIST) + 1


def test_subsites_of_blocked_domains() -> None:
    bl = Blocklist(["wordpress-host.com"], include_base=False)
    assert bl.is_blocked("someone.wordpress-host.com")
    assert not bl.is_blocked("notwordpress-host.com")


# ------------------------------------------------------------------------- seeds


def test_read_seed_csv(tmp_path) -> None:
    path = tmp_path / "seeds.csv"
    path.write_text(
        "\ufeffDomain,Niche,notes\n"
        "https://www.alpha.com/,seo,good\n"
        "beta.io,,\n"
        ",seo,empty row\n"
        "gamma.org,  Web Dev ,\n",
        encoding="utf-8",
    )
    seeds = read_seed_csv(path)
    assert [(s.value, s.niche) for s in seeds] == [
        ("https://www.alpha.com/", "seo"),
        ("beta.io", None),
        ("gamma.org", "Web Dev"),
    ]
    assert seeds[0].source == "csv:seeds.csv"


def test_read_seed_csv_url_column(tmp_path) -> None:
    path = tmp_path / "s.csv"
    path.write_text("url\nhttps://delta.com/x\n", encoding="utf-8")
    assert [s.value for s in read_seed_csv(path)] == ["https://delta.com/x"]


def test_seed_csv_errors(tmp_path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        read_seed_csv(tmp_path / "missing.csv")
    bad = tmp_path / "bad.csv"
    bad.write_text("name,niche\nfoo,seo\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="header row"):
        read_seed_csv(bad)


def test_seed_sheet_without_gspread(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "gspread", None)  # simulate not installed
    with pytest.raises(ConfigError, match="uv sync --extra sheets"):
        read_seed_sheet("sheet-id")


def test_seed_sheet_with_fake_gspread(monkeypatch) -> None:
    class FakeWorksheet:
        def get_all_records(self):
            return [{"Domain": "sheet-site.com", "Niche": "ai"}, {"Domain": "", "Niche": ""}]

    class FakeSpreadsheet:
        sheet1 = FakeWorksheet()

    class FakeClient:
        def open_by_key(self, key):
            assert key == "abc"
            return FakeSpreadsheet()

    class FakeGspread:
        @staticmethod
        def service_account(filename=None):
            assert filename == "sa.json"
            return FakeClient()

    monkeypatch.setitem(sys.modules, "gspread", FakeGspread)
    seeds = read_seed_sheet("abc", "sa.json")
    assert [(s.value, s.niche, s.source) for s in seeds] == [("sheet-site.com", "ai", "sheet:abc")]


# ------------------------------------------------------------------ retry-after


def test_parse_retry_after() -> None:
    now = datetime(2026, 12, 21, 12, 0, 0, tzinfo=UTC)
    assert parse_retry_after("120") == 120.0
    assert parse_retry_after("Mon, 21 Dec 2026 12:00:30 GMT", now=now) == 30.0
    assert parse_retry_after("Mon, 21 Dec 2026 11:00:00 GMT", now=now) == 0.0
    assert parse_retry_after(None) is None
    assert parse_retry_after("soon") is None
