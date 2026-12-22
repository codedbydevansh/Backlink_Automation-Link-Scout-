# Audit of backlink-prospector

State audited: commit `06535c0` (main), 2026-12-22, Windows 11, Docker 29.5.3.
Every line below was observed by running something in this session, not taken from
comments or commit messages.

## Baseline commands

| Command | Result |
|---|---|
| `uv sync --frozen` | OK, 61 packages |
| `ruff check .` | clean |
| `pytest` | 577 passed, 5 deselected (e2e), 81 s. **SQLite and fakeredis only**: nothing ran on real Postgres or Redis |
| Migrations on empty Postgres 16, up / down / up | OK |
| `docker compose config --quiet` | exit 0 |
| `--help` for the root command and all 13 subcommands | exit 0 |
| `docker compose up -d postgres redis` (the README's setup step) | **FAILS on this PC**: port 5432 is already used by another container |
| Secrets in git history (pattern scan, `.env`, `config.yaml`, service accounts) | none found |
| `.env` | does not exist yet, so `SERPAPI_KEY` and `USER_AGENT_CONTACT_EMAIL` are missing |

## Phases

| Phase | State | Evidence |
|---|---|---|
| 0 Project setup | Partial | Installs and lints. Port clash stops the documented setup (H8); Ollama is on by default (M4) |
| 1 Config, domains, DB | Partial | Migrations and upserts work on Postgres; NUL bytes, long URLs and long values crash it (H7). Private suffixes already handled |
| 2 Discovery | Broken | Paid results are lost when the quota runs out (C2); paging stops early (H5); uses `num`; no quota check |
| 3 Queue and workers | Broken | A killed worker's site can never finish, even with `--resume` (C1). Workers run natively on Windows (H9) |
| 4 Crawler | Partial | Fetches private addresses (C3); 401/403/429 mishandled (H3); delay kept in memory only (H4) |
| 5 Extractors | Partial | Works, with false emails (M1) |
| 6 Classifier | Broken against the new rules | 6 of 10 confidence cases wrong (H1), one article can skew the ratio (H2) |
| 7 Storage and review | Partial | One transaction per site is in place. Review queue follows the old rules (H1) |
| 8 Outputs | Done | Formula escaping, UTF-8 BOM and atomic write are present; to be re-checked in Excel terms at the end |
| 9 Observability | Broken | Setting `SENTRY_DSN` crashes every command (H6) |
| 10 Deployment | Partial | Image builds; compose clashes on 5432 (H8). Backup restore never tested |
| 11 E2E and docs | Partial | Gold-set harness exists, the gold set is empty. No offline multi-site end-to-end test, no `smoke-test` command |

## Bugs

### Critical

| # | Where | What happens (evidence) | Cause | Planned fix |
|---|---|---|---|---|
| C1 | `queue/jobs.py` `_process_domain`, `queue/locks.py`, `queue/runner.py` `resume_run` | After a worker is killed its lock stays for 30 min. The re-queued job sees the lock, returns "locked" and counts as finished, but the site stays `pending`. `run --resume` changes nothing, the run never closes, and the daily scheduler then never starts a new run | Lock has no link to a live job; "locked" is treated as success; resume only replaces orphans if *no* worker is alive | Short lock with heartbeat; a locked job is rescheduled, not dropped; resume replaces jobs whose worker is gone |
| C2 | `discovery/service.py` `_search` / `run` | Quota ran out after 2 paid searches: 2 searches recorded as done, **0 sites stored**. The results are never fetched again that month | Results are stored only after all queries end | Store each page's results in the same transaction that records the search |
| C3 | `crawler/fetcher.py`, `crawler/js_fallback.py` | The crawler fetched `http://127.0.0.1/latest/meta-data` and returned its content. Redirects and robots.txt are unchecked too | No address check | Resolve and refuse non-public addresses on every connection, including redirects, robots.txt and the browser |

### High

| # | Where | What happens (evidence) | Planned fix |
|---|---|---|---|
| H1 | `classifier/final.py` | Agree with 5 links gives 0.7 (should be 0.75); observed only with 10 gives 0.6 (0.7); 2 links are trusted (should count as not observed); below 0.6 is not flagged for review | Implement the corrected table |
| H2 | `extractors/articles.py` `counts` | 20 links to one domain in one article count as 20 | Count each external domain once per article; store raw counts as well |
| H3 | `crawler/pipeline.py`, `discovery/service.py` `_store` | 401/403 become `blocked`, not `skipped`. 429 is given up on as `blocked` instead of retried. Skipped sites return to `new` after 30 days | 401/403: `skipped`, never automatic. 429: temporary, retried |
| H4 | `crawler/rate_limiter.py`, `pipeline.py` | The delay lives in one process's memory, so it resets with each job. `Crawl-delay` is applied only after the homepage was fetched | Keep the next allowed time in Redis; apply `Crawl-delay` as soon as robots.txt is read |
| H5 | `discovery/service.py`, `providers/serpapi.py` | A page with 9 results and more available ended the query. `start` depends on `results_per_query`, and `num` is sent although Google ignores it | Page by 10 with `start`, trust "has more", drop `results_per_query` |
| H6 | `observability/sentry.py` | `TypeError: Unknown option 'send_default_pii'` with the locked sentry-sdk 3.1.0. The test used a fake SDK, so it passed | Use the options of the installed SDK; test with the real one; remove query strings (API key) from breadcrumbs |
| H7 | `storage/repositories.py` | On Postgres, a NUL byte, a broken Unicode character, a contact over 500 characters or an article URL over ~2,700 bytes makes the whole site fail. SQLite accepts all of them | Clean text and limit lengths in one place; run repository tests on Postgres |
| H8 | `docker-compose.yml` | Setup fails if 5432 is taken (it is, on this PC) | Configurable host ports with less common defaults |
| H9 | `queue/workers.py`, `cli.py` | Workers run natively on Windows | Refuse there; `run` only queues, Docker does the work |

### Medium

| # | Where | What happens | Planned fix |
|---|---|---|---|
| M1 | `extractors/contacts.py` | Accepted as emails: `u003einfo@…`, a 40-character tracking hash, `icon@3x.site.com`, `pixel@tracking.mailchimp.com`, `you@company.com` | Tighter filters |
| M2 | `classifier/stated.py` | "Not only do we offer dofollow links" gives nofollow; "Dofollow links: no." and the question "Do you offer dofollow links?" give dofollow | Handle these forms |
| M3 | `crawler/fetcher.py` | A badly compressed page or an invalid link raises an unexpected error and fails the whole site | Treat as a failed page |
| M4 | `.env.example` | `OLLAMA_URL` is filled in, so an optional part is on by default | Leave it blank |
| M5 | `cli.py`, `discovery/service.py` | No planned search count before a real run; no check of the remaining SerpApi quota | Print the plan; check `account.json`; never log the response |
| M6 | `crawler/fetcher.py` | robots.txt has no size limit; a redirect loop is retried as if temporary | Limit it; mark loops as permanent |

### Low

| # | What | Planned fix |
|---|---|---|
| L1 | CI never tests against Postgres or Redis | Add both as services |
| L2 | README describes the old behaviour in several places | Update |

## Missing features

- `prospector smoke-test` with hard limits (Step 5)
- Offline end-to-end test over 6 fake sites (Step 4)
- Saved raw search responses with the key removed

## Search engine decision

SerpApi's documentation has no separate "Light Fast" engine: that address shows the
`google_light` page. It documents `intitle:`, pages by `start` in tens and does not promise
more results per search, so it would not save searches. The `google` engine stays.
