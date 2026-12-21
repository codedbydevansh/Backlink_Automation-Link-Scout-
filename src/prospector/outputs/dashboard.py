"""Streamlit dashboard: counts, lead search, review queue.

Run with ``prospector dashboard`` (binds to 127.0.0.1 only). Needs the optional
``dashboard`` extra. All data logic lives in outputs/leads.py, outputs/stats.py and
storage/review.py; this file is only layout.
"""

from __future__ import annotations

from typing import Any

from prospector.config import AppContext
from prospector.outputs.csv_export import to_csv_text
from prospector.outputs.leads import LeadFilter, lead_rows
from prospector.outputs.stats import collect_stats
from prospector.storage.db import make_engine, make_session_factory, session_scope
from prospector.storage.repositories import Repos
from prospector.storage.review import LABELS, format_item, review_queue

ALL = "All"
REVIEW_PAGE_SIZE = 20
TABLE_COLUMNS = [
    "domain", "site_name", "niche", "final_label", "confidence", "needs_review", "pricing",
    "emails", "contact_forms", "guidelines_url", "country", "language",
]  # fmt: skip


def _factory(st: Any):
    @st.cache_resource
    def build(url: str):
        return make_session_factory(make_engine(url))

    return build(AppContext().settings.database_url)


def _counts(st: Any, factory) -> list[str]:
    with session_scope(factory) as s:
        stats = collect_stats(s)
    cols = st.columns(5)
    for col, status in zip(cols, ("new", "crawled", "skipped", "blocked", "failed"), strict=True):
        col.metric(status.title(), stats.sites_by_status.get(status, 0))
    st.subheader("Link labels by niche")
    table = [
        {"niche": niche, **{lb: counts.get(lb, 0) for lb in LABELS}}
        for niche, counts in sorted(stats.labels_by_niche.items())
    ]
    st.dataframe(table, hide_index=True)
    st.caption(
        f"Review queue: {stats.review_queue} · reviewed: {stats.reviewed} · "
        f"dead letters: {stats.dead_letters}"
    )
    return sorted(stats.labels_by_niche)


def _leads(st: Any, factory, niches: list[str]) -> None:
    side = st.sidebar
    side.header("Filter leads")
    niche = side.selectbox("Niche", [ALL, *niches])
    label = side.selectbox("Label", [ALL, *LABELS])
    min_conf = side.slider("Minimum confidence", 0.0, 1.0, 0.0, 0.05)
    search = side.text_input("Search domain or name")
    flt = LeadFilter(
        niche=None if niche == ALL else niche,
        label=None if label == ALL else label,
        min_confidence=min_conf or None,
        search=search or None,
    )
    with session_scope(factory) as s:
        rows = lead_rows(s, flt)
    st.write(f"{len(rows)} lead(s)")
    st.dataframe([{c: r[c] for c in TABLE_COLUMNS} for r in rows], hide_index=True)
    st.download_button("Download CSV", to_csv_text(rows), "leads.csv", "text/csv")


def _review(st: Any, factory) -> None:
    with session_scope(factory) as s:
        items = review_queue(s, limit=REVIEW_PAGE_SIZE)
        s.expunge_all()
    if not items:
        st.info("The review queue is empty.")
        return
    st.write(f"Showing {len(items)} site(s), most urgent first.")
    for item in items:
        with st.expander(f"{item.domain} - {item.policy.final_label} ({item.why()})"):
            st.code("\n".join(format_item(item)), language=None)
            current = LABELS.index(item.policy.final_label)
            choice = st.radio("Label", LABELS, index=current, key=f"label-{item.domain}",
                              horizontal=True)  # fmt: skip
            note = st.text_input("Note", key=f"note-{item.domain}")
            if st.button("Save review", key=f"save-{item.domain}"):
                with session_scope(factory) as s:
                    Repos(s).link_policies.apply_review(item.website.id, choice, note)
                st.success(f"Saved {item.domain} as {choice}.")


def main(st: Any = None) -> None:
    if st is None:
        import streamlit as st  # optional dependency
    st.set_page_config(page_title="Backlink prospector", layout="wide")
    st.title("Backlink prospector")
    factory = _factory(st)
    niches = _counts(st, factory)
    leads_tab, review_tab = st.tabs(["Leads", "Review queue"])
    with leads_tab:
        _leads(st, factory, niches)
    with review_tab:
        _review(st, factory)


if __name__ == "__main__":
    main()
