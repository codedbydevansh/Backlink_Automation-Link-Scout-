# Baseline before the audit

State: commit `f584a5e` on `audit/full`, 24 December 2026, Windows 11, Docker 29.5.3,
Python 3.13. This commit is `main` plus the finished but uncommitted work of 23 December
(sign-in page, logo, theme, worker display). No product code was changed for this file.

| Measure | Value |
|---|---|
| Tests on SQLite and fakeredis | 795 passed, 1 skipped (needs PostgreSQL), 0 failed |
| Tests on real PostgreSQL 16 and Redis 7 | 796 passed, 0 failed |
| Coverage (lines and branches) | 92 % |
| Weakest modules | `crawler/js_fallback.py` 60 %, `cli.py` 67 %, `queue/workers.py`, `crawler/netguard.py` |
| `ruff check`, `ruff format` | clean |
| `tsc` (strict) | clean |
| `mypy` 2.4.1 | 177 messages, none a real error (see REPORT.md, false alarms) |
| Local end-to-end test (`test_offline_flow`, 10 fake sites) | 5 runs, 5 passed, 46 to 49 s each: failure rate 0 % |
| Docker stack tests (23 December, same code for these parts) | 4 tests, all passed on their last run |

## Rows in the real database

| Table | Rows | | Table | Rows |
|---|---|---|---|---|
| websites | 247 | | crawl_runs | 9 |
| link_policies | 189 | | run_items | 280 |
| guest_post_pages | 83 | | dead_letters | 3 |
| contacts | 1,431 | | search_queries | 36 |
| sample_articles | 826 | | audit_log | 16 |
| crawl_log | 4,643 | | worker_heartbeats | 4 |

Labels: dofollow 90, unknown 79, mixed 11, nofollow 9. Eleven of them were set by hand.

## Accuracy

Not known. There is no answer key yet; that is Part 3. The shares above say what the tool
answered, not whether it is right.
