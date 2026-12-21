"""Outputs: lead rows, CSV (formula-safe), Google Sheet sync, stats, dashboard, CLI."""

import csv
import io
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from prospector.cli import app
from prospector.config import ConfigError
from prospector.outputs import dashboard
from prospector.outputs.csv_export import to_csv_text, write_csv
from prospector.outputs.leads import COLUMNS, LeadFilter, as_table, lead_rows, safe_cell
from prospector.outputs.sheet_sync import sync_to_sheet
from prospector.outputs.stats import collect_stats, format_stats
from prospector.queue.checkpoint import RunRepo
from prospector.storage import migrate
from prospector.storage.db import make_engine, make_session_factory, session_scope
from prospector.storage.repositories import Repos

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def seed(repos: Repos) -> None:
    def site(domain, niche, label, conf, status="crawled", **kw):
        wid = repos.websites.upsert(domain, status=status, niche=niche, site_name=kw.get("name"))
        if status == "crawled":
            repos.link_policies.upsert(
                wid, final_label=label, confidence=conf, stated_policy=kw.get("stated", "dofollow"),
                stated_evidence=kw.get("evidence"), observed_dofollow=kw.get("do", 9),
                observed_nofollow=kw.get("no", 1), observed_ratio=kw.get("ratio", 0.9),
                needs_review=kw.get("review", False),
            )  # fmt: skip
        return wid

    a = site("alpha.com", "seo", "dofollow", 0.9, name="Alpha Blog", evidence="One dofollow link.")
    repos.guest_post_pages.upsert(a, "https://alpha.com/old-guidelines/", pricing="paid")
    repos.guest_post_pages.upsert(
        a, "https://alpha.com/write-for-us/", pricing="free", accepted_topics=["SEO", "PPC"],
        word_count_rule="min 1000 words", guidelines_summary="Free posts.",
        pricing_source_text="Guest posting is free.",
    )  # fmt: skip
    repos.contacts.upsert(a, "email", "hello@alpha.com", "https://alpha.com/contact/")
    repos.contacts.upsert(a, "email", "editor@alpha.com", "https://alpha.com/write-for-us/")
    repos.contacts.upsert(a, "form", "https://alpha.com/contact/", "https://alpha.com/contact/")
    repos.contacts.upsert(a, "social", "https://x.com/alpha", "https://alpha.com/")
    repos.contacts.upsert(a, "editor", "Jane Smith", "https://alpha.com/write-for-us/")
    repos.sample_articles.upsert(a, "https://alpha.com/p1/")
    repos.sample_articles.upsert(a, "https://alpha.com/p2/")

    b = site("beta.org", "seo", "mixed", 0.5, review=True, ratio=0.5, name='=HYPERLINK("x")')
    repos.contacts.upsert(b, "email", "-pitch@beta.org", "https://beta.org/c/")
    site("gamma.net", "travel", "nofollow", 0.6, stated="not_mentioned", ratio=0.0, do=0, no=7)
    site("delta.io", "travel", "unknown", 0.0, ratio=None, do=0, no=0, stated="not_mentioned")
    site("new-site.com", "seo", None, None, status="new")
    site("skipped.com", "seo", None, None, status="skipped")
    RunRepo(repos.session).create(run_id="run-1")
    repos.search_queries.record("q", "serpapi", 1, 10, run_at=datetime.now(UTC))
    repos.search_queries.record("q", "serpapi", 1, 10, run_at=datetime.now(UTC) - timedelta(400))
    repos.session.commit()


@pytest.fixture
def db(repos: Repos) -> Repos:
    seed(repos)
    return repos


# --------------------------------------------------------------------- leads


def test_lead_rows_one_row_per_crawled_site_with_contacts(db: Repos) -> None:
    rows = lead_rows(db.session)
    assert [r["domain"] for r in rows] == ["alpha.com", "gamma.net", "beta.org", "delta.io"]
    alpha = rows[0]
    assert set(alpha) == set(COLUMNS)
    assert alpha["emails"] == "hello@alpha.com; editor@alpha.com"
    assert alpha["contact_forms"] == "https://alpha.com/contact/"
    assert alpha["socials"] == "https://x.com/alpha" and alpha["editors"] == "Jane Smith"
    assert alpha["contact_source_urls"] == (
        "https://alpha.com/contact/; https://alpha.com/write-for-us/; https://alpha.com/"
    )
    # the newest guidelines page wins
    assert alpha["guidelines_url"] == "https://alpha.com/write-for-us/"
    assert (alpha["pricing"], alpha["accepted_topics"]) == ("free", "SEO; PPC")
    assert alpha["sample_articles"] == 2 and alpha["stated_evidence"] == "One dofollow link."
    delta = rows[-1]
    assert (delta["emails"], delta["guidelines_url"], delta["observed_ratio"]) == ("", "", "")


@pytest.mark.parametrize(
    ("flt", "domains"),
    [
        (LeadFilter(niche="SEO"), ["alpha.com", "beta.org"]),
        (LeadFilter(label="dofollow"), ["alpha.com"]),
        (LeadFilter(min_confidence=0.6), ["alpha.com", "gamma.net"]),
        (LeadFilter(niche="travel", label="nofollow"), ["gamma.net"]),
        (LeadFilter(search="ALPHA"), ["alpha.com"]),
        (LeadFilter(search="blog"), ["alpha.com"]),  # site name
        (LeadFilter(label="dofollow", min_confidence=0.95), []),
    ],
)
def test_lead_filters(db: Repos, flt, domains) -> None:
    assert [r["domain"] for r in lead_rows(db.session, flt)] == domains


def test_lead_filter_validation() -> None:
    with pytest.raises(ValueError):
        LeadFilter(label="great")
    with pytest.raises(ValueError):
        LeadFilter(min_confidence=1.5)


# ----------------------------------------------------------------------- csv


@pytest.mark.parametrize(
    ("value", "safe"),
    [
        ('=HYPERLINK("http://evil")', '\'=HYPERLINK("http://evil")'),
        ("+1 555", "'+1 555"),
        ("-pitch@beta.org", "'-pitch@beta.org"),
        ("@SUM(A1)", "'@SUM(A1)"),
        ("\t=1", "'\t=1"),
        ("hello@alpha.com", "hello@alpha.com"),
        (0.5, 0.5),
        (-1, -1),  # numbers are not text formulas
        (True, True),
    ],
)
def test_safe_cell(value, safe) -> None:
    assert safe_cell(value) == safe


def test_csv_neutralises_formulas_and_round_trips(db: Repos) -> None:
    text = to_csv_text(lead_rows(db.session))
    table = list(csv.reader(io.StringIO(text)))
    assert table[0] == COLUMNS
    beta = next(r for r in table if r[0] == "beta.org")
    row = dict(zip(COLUMNS, beta, strict=True))
    assert row["site_name"] == '\'=HYPERLINK("x")'
    assert row["emails"] == "'-pitch@beta.org"
    assert len(table) == 5


def test_write_csv_utf8_bom_and_atomic(db: Repos, tmp_path: Path) -> None:
    db.websites.upsert("alpha.com", site_name="Café Ünïcode")
    out = write_csv(lead_rows(db.session), tmp_path / "out" / "leads.csv")
    raw = out.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")  # Excel-friendly BOM
    assert "Café Ünïcode" in raw.decode("utf-8-sig")
    assert [p.name for p in out.parent.iterdir()] == ["leads.csv"]  # no temp files left


def test_empty_export_has_header_only() -> None:
    assert to_csv_text([]) == ",".join(COLUMNS) + "\n"


# --------------------------------------------------------------------- sheet


class FakeWorksheet:
    def __init__(self, title: str, index: int) -> None:
        self.title, self.index = title, index
        self.cleared = False
        self.updates: list[tuple] = []

    def clear(self) -> None:
        self.cleared = True

    def update(self, *, values, range_name, value_input_option=None) -> None:
        self.updates.append((values, range_name, value_input_option))


class FakeSpreadsheet:
    def __init__(self, titles: list[str]) -> None:
        self.tabs = [FakeWorksheet(t, i) for i, t in enumerate(titles)]

    def worksheets(self):
        return list(self.tabs)

    def add_worksheet(self, title, rows, cols):
        ws = FakeWorksheet(title, len(self.tabs))
        self.tabs.append(ws)
        return ws


class FakeClient:
    def __init__(self, spreadsheet) -> None:
        self.spreadsheet = spreadsheet
        self.opened: list[str] = []

    def open_by_key(self, key):
        self.opened.append(key)
        if isinstance(self.spreadsheet, Exception):
            raise self.spreadsheet
        return self.spreadsheet


def test_sheet_sync_creates_tab_and_writes_raw(db: Repos) -> None:
    sheet = FakeSpreadsheet(["Seeds"])
    client = FakeClient(sheet)
    n = sync_to_sheet(lead_rows(db.session), "sheet-123", client=client)
    assert n == 4 and client.opened == ["sheet-123"]
    seeds_tab, leads_tab = sheet.tabs
    assert not seeds_tab.cleared and seeds_tab.updates == []  # first tab untouched
    assert leads_tab.title == "Leads" and leads_tab.cleared
    [(values, cell, mode)] = leads_tab.updates
    assert (cell, mode) == ("A1", "RAW")  # never evaluated as formulas
    assert values == as_table(lead_rows(db.session))


def test_sheet_sync_reuses_tab(db: Repos) -> None:
    sheet = FakeSpreadsheet(["Seeds", "Leads"])
    sync_to_sheet([], "s", client=FakeClient(sheet))
    assert len(sheet.tabs) == 2 and sheet.tabs[1].updates[0][0] == [COLUMNS]


def test_sheet_sync_refuses_first_tab() -> None:
    with pytest.raises(ConfigError, match="first tab"):
        sync_to_sheet([], "s", worksheet="Seeds", client=FakeClient(FakeSpreadsheet(["Seeds"])))


def test_sheet_sync_errors_are_clear() -> None:
    with pytest.raises(ConfigError, match="Could not write to Google Sheet s: 404"):
        sync_to_sheet([], "s", client=FakeClient(RuntimeError("404 not found")))


def test_sheet_sync_without_gspread(monkeypatch) -> None:
    import builtins

    real_import = builtins.__import__

    def no_gspread(name, *args, **kwargs):
        if name == "gspread":
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_gspread)
    with pytest.raises(ConfigError, match="uv sync --extra sheets"):
        sync_to_sheet([], "s")


# --------------------------------------------------------------------- stats


def test_stats(db: Repos) -> None:
    st = collect_stats(db.session, search_budget=250)
    assert st.total_sites == 6
    assert st.sites_by_status == {"crawled": 4, "new": 1, "skipped": 1}
    assert st.labels_by_niche == {
        "seo": {"dofollow": 1, "mixed": 1},
        "travel": {"nofollow": 1, "unknown": 1},
    }
    assert st.contacts_by_type == {"email": 3, "form": 1, "social": 1, "editor": 1}
    assert st.sites_with_email == 2
    assert st.review_queue == 2  # beta (needs review) + delta (0.0)
    assert st.searches_this_month == 1  # last year's search does not count
    assert st.last_run["run_id"] == "run-1"

    text = "\n".join(format_stats(st))
    assert "Sites: 6" in text and "crawled   4" in text
    assert "Contacts: 3 emails (2 sites), 1 forms, 1 socials, 1 editors" in text
    assert "Paid searches this month: 1 of 250" in text
    assert "Last run: run-1 running" in text


def test_stats_empty_db(session) -> None:
    text = "\n".join(format_stats(collect_stats(session)))
    assert "Sites: 0" in text and "Last run" not in text


# ----------------------------------------------------------------- dashboard


class FakeSt:
    """Just enough of the streamlit API to run the dashboard top to bottom."""

    def __init__(self, *, save: bool = False, label: str | None = None) -> None:
        self.calls: list[tuple] = []
        self.save, self.label = save, label
        self.sidebar = self

    def cache_resource(self, fn):
        return fn

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def columns(self, n):
        return [self] * n

    def tabs(self, names):
        return [self] * len(names)

    def expander(self, title):
        self.calls.append(("expander", title))
        return self

    def selectbox(self, label, options, index=0, **kw):
        return options[index]

    def slider(self, label, lo, hi, value, step=None):
        return value

    def text_input(self, label, **kw):
        return "spot-checked" if label == "Note" else ""

    def radio(self, label, options, index=0, **kw):
        return self.label or options[index]

    def button(self, label, **kw):
        return self.save

    def __getattr__(self, name):
        def record(*args, **kwargs):
            self.calls.append((name, *args))

        return record


@pytest.fixture
def file_db(tmp_path: Path, monkeypatch) -> str:
    url = f"sqlite:///{(tmp_path / 'o.db').as_posix()}"
    migrate.upgrade(url)
    (tmp_path / "config.yaml").write_text(
        yaml.safe_dump({"niches": ["seo"], "footprints": ["write for us"]}), encoding="utf-8"
    )
    monkeypatch.setenv("DATABASE_URL", url)
    with session_scope(make_session_factory(make_engine(url))) as s:
        seed(Repos(s))
    return url


def test_dashboard_renders(file_db) -> None:
    st = FakeSt()
    dashboard.main(st)
    names = [c[0] for c in st.calls]
    assert ("metric", "Crawled", 4) in st.calls
    assert "download_button" in names
    expanders = [c[1] for c in st.calls if c[0] == "expander"]
    assert expanders[0].startswith("beta.org - mixed")
    lead_table = next(
        c[1] for c in st.calls if c[0] == "dataframe" and c[1] and "domain" in c[1][0]
    )
    assert [r["domain"] for r in lead_table] == ["alpha.com", "gamma.net", "beta.org", "delta.io"]


def test_dashboard_saves_review(file_db) -> None:
    dashboard.main(FakeSt(save=True, label="nofollow"))
    with session_scope(make_session_factory(make_engine(file_db))) as s:
        repos = Repos(s)
        p = repos.link_policies.get(repos.websites.get("beta.org").id)
        assert (p.final_label, p.confidence, p.review_note) == ("nofollow", 1.0, "spot-checked")


# ----------------------------------------------------------------------- CLI


def _invoke(*args: str):
    return CliRunner().invoke(app, list(args), env={"COLUMNS": "200"})


def test_cli_export_file(file_db, tmp_path: Path) -> None:
    out = tmp_path / "leads.csv"
    result = _invoke("export", "--label", "dofollow", "--min-confidence", "0.7", "--out", str(out))
    assert result.exit_code == 0, result.output
    assert "Wrote 1 lead(s)" in result.output
    rows = list(csv.DictReader(io.StringIO(out.read_text(encoding="utf-8-sig"))))
    assert [r["domain"] for r in rows] == ["alpha.com"]
    assert rows[0]["emails"] == "hello@alpha.com; editor@alpha.com"


def test_cli_export_stdout_and_niche(file_db) -> None:
    result = _invoke("export", "--niche", "travel", "--out", "-")
    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[0].startswith("domain,site_name")
    assert [line.split(",")[0] for line in result.output.splitlines()[1:]] == [
        "gamma.net",
        "delta.io",
    ]


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--label", "great"], "Unknown label 'great'"),
        (["--sheet", "--out", "-"], "--sheet needs leads_sheet_id"),
    ],
)
def test_cli_export_errors(file_db, args, message) -> None:
    result = _invoke("export", *args)
    assert result.exit_code == 2 and message in result.output


def test_cli_export_bad_confidence(file_db) -> None:
    assert _invoke("export", "--min-confidence", "1.5").exit_code == 2


def test_cli_stats(file_db) -> None:
    result = _invoke("stats")
    assert result.exit_code == 0, result.output
    assert "Sites: 6" in result.output and "Review queue: 2" in result.output


def test_cli_dashboard_needs_streamlit(file_db, monkeypatch) -> None:
    import importlib.util

    real = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util, "find_spec", lambda name, *a: None if name == "streamlit" else real(name)
    )
    result = _invoke("dashboard")
    assert result.exit_code == 2 and "uv sync --extra dashboard" in result.output
