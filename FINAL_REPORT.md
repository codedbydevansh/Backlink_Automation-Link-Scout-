# Final report

Branch `fix/audit-and-finish`, 22 December 2026. Everything marked PASS was run in this
session. The starting point and the first bug list are in `AUDIT.md`.

**In short:** the workflow runs end to end on real sites, within your limits, with DataForSEO
as the search provider. No checklist item fails. **The labels are not proven yet:** five sites
cannot show how accurate they are, and one of the five labels is wrong (qalbit.com; the tool
flagged it for review itself). Check labels by hand until you have run the gold set, see below.

## Checklist

| # | Item | Result | Evidence |
|---|---|---|---|
| 1 | Fresh clone, README steps only | PASS | `git clone`, `uv sync`, copy the two example files, `docker compose up -d --build`: all services up, `prospector stats` works |
| 2 | `ruff` clean, all tests pass | PASS | `ruff check .` clean; 702 tests pass on SQLite and fakeredis, and the same 702 on real PostgreSQL and Redis. Not included: the Docker test (item 8) and the gold-set test, which needs your data |
| 3 | Migrations on an empty Postgres | PASS | `prospector init-db`: 0001 to 0006; also down and up again |
| 4 | Offline end-to-end test | PASS | `tests/e2e/test_offline_flow.py`: 10 fake sites, all with the expected label or skip reason |
| 5 | Live test within the limits | PASS | `prospector smoke-test`: 2 of 3 searches, 5 sites, at most 8 pages each. Provider changed from SerpApi to DataForSEO at your request |
| 6 | Second run, 0 duplicates | PASS | Last two live runs: 0 surplus rows in every table and equal counts. The logs (`crawl_log`, `crawl_runs`, `run_items`) grow by design. An earlier repeat did store one page twice (http and https); fixed |
| 7 | robots.txt respected, 2 s or more per host | PASS | Last live run: robots.txt first on all 5 sites, smallest gap 2.123 s. Earlier live runs broke the 2 s rule when robots.txt was redirected; fixed |
| 8 | Worker killed, then `run --resume` | PASS | `pytest -m docker`: worker killed in the middle of a site, run finished, smallest gap 2.070 s |
| 9 | Every contact and policy has a source URL | PASS | `source_url` is required for contacts; the new `stated_source_url` is set for every stated policy |
| 10 | CSV opens and matches the database | PASS | Opened in Excel: 5 sites, no formulas; 5 crawled sites in the database |
| 11 | No secrets in git, logs, images | PASS | Searched for the real login and password in git history, container logs, image, database and `data/`: not found |
| 12 | Cannot send email or submit a form | PASS | `test_compliance.py`; the fake sites received only GET requests. The three POSTs in the code go to DataForSEO, your own Ollama and your own webhook |
| 13 | Backup and restore | PASS | Live data restored into a second database, all 9 tables identical |

## The five live sites

| Site | Label | Confidence | Contacts | Checked by hand |
|---|---|---|---|---|
| websiteep.com | dofollow | 0.7 | 2 emails, contact form | All links real, but they come from a single article |
| webcode.tools | nofollow | 0.6 | 1 email | Correct for the 3 articles read. They are news posts, not guest posts |
| qalbit.com | dofollow | 0.5, review | 2 emails, contact form | **Label wrong.** The page says links to the guest author are nofollow; the followed links are sources the editors cite. The tool saw the contradiction and flagged it |
| codewithbismillah.com | unknown | 0.0, review | 2 emails, Google form | Correct: no link policy stated, no articles found |
| sitepoint.com | unknown | 0.0, review | 1 email | No link evidence found within 8 pages |

No site was skipped by a rule in this sample. Every stored email, policy sentence and counted
link was found again on the saved copy of its page. The copies are in `data/pages/`.

## Searches and cost

2 searches, $0.008; your balance went from $1.000 to $0.992. The second search was needed
because Google now hides result addresses behind `google.com/goto` links and the first request
did not ask DataForSEO to resolve them. All repeats used the saved response.

## Bugs fixed: 33

20 from the audit (3 critical, 9 high, 6 medium, 2 low) and 13 found later, 11 of them only
because of the live run. Each has a test. The most important:

1. A killed worker's site could never finish, and blocked all later daily runs.
2. Search results already paid for were lost when the quota ran out.
3. The crawler could be sent to private addresses on your PC or network.
4. The confidence table was wrong in 6 of 10 cases.
5. Requests less than 2 s apart when robots.txt was redirected.
6. Personal accounts of a site's staff were collected.
7. Setting `SENTRY_DSN` crashed every command.
8. Odd characters or long URLs made a whole site fail on PostgreSQL, but not in the tests.

## Before you trust the labels

Five sites say nothing about accuracy. Fill in `tests/e2e/gold_set.csv` with **10 or more sites
whose policy you checked yourself**, then run `uv run pytest -m e2e -s`. The target is 90%.

## Known limits

- **What is measured.** The label comes from recent articles, which are not always guest posts.
  A site that follows its own sources but not guest authors looks "dofollow" (qalbit.com).
  Trust 0.9 and 0.75 more than 0.7 and 0.6: the latter have no written policy behind them.
- One article with 10 linked sites is enough for confidence 0.7 (websiteep.com).
- Topic and summary texts are rough on unusual page layouts.
- A contact removed from a site stays in the database until the 12-month clean-up.
- A `skipped` site is never tried again, and there is no command to undo that.
- DataForSEO prices in the estimate are from 22 December 2026.

**Not tested:** SerpApi with a real key, the Playwright image, Google Sheets, the Streamlit
dashboard, Ollama, real Sentry and webhook delivery, the scheduler overnight, the GitHub
workflow (there is no remote yet), and a Linux or macOS host.

**Skipped:** no optional feature was needed for the core flow, so none was extended.

## Every day

Docker Desktop must be running. In the project folder:

```powershell
docker compose up -d worker
```
```powershell
uv run prospector discover
```
```powershell
uv run prospector run --wait
```
```powershell
uv run prospector review
```
```powershell
uv run prospector export --min-confidence 0.7 --out leads.csv
```

`discover` prints the most it can cost first (up to $0.144 with the current config) and does not
pay twice for a query in the same month.

To run it automatically at 02:00 UTC instead, including the paid discovery and a daily backup:

```powershell
docker compose up -d
```
