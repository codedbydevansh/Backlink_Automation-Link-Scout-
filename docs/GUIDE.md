# The complete guide

Every command, setting and rule in detail. For the overview, see the [README](../README.md).

Finds websites that accept guest posts, crawls them politely, extracts their guidelines,
public contact details and sample articles, and labels their link policy
(**dofollow / nofollow / mixed / unknown**) with a confidence score. Everything is stored
in Postgres and exported as one CSV row per site.

## What it does and doesn't do

| It does | It never does |
|---|---|
| Search Google (via DataForSEO or SerpApi) for "write for us"-style pages in your niches | Send email or any other message |
| Merge your own seed list (CSV or Google Sheet) | Submit forms (contact forms are only *detected*) |
| Read robots.txt first and obey it; skip sites whose terms forbid scraping or cannot be read | Log in, create accounts, or solve CAPTCHAs |
| Wait 2–5 s between requests to a site, retry a limited number of times, identify itself with a contact email | Crawl pages robots.txt disallows |
| Extract guidelines, word-count rules, pricing, topics, public site-level contacts (with the URL each was found on) | Collect personal data beyond what a site publishes for contact |
| Classify dofollow/nofollow from what the site says *and* what its guest posts actually do | Guess silently: uncertain sites go to a manual review queue |

A test (`tests/unit/test_compliance.py`) fails the build if outreach code appears
(SMTP, form posts, logins).

## How it works

```
discover ─► websites (status new) ─► run ─► Redis queue ─► workers
                                                          │
            robots.txt ─► homepage ─► terms check ─► guidelines / contact / about
            ─► 3-5 guest articles (author/category pages, RSS, sitemap)
                                                          │
            extract (site info, guidelines, contacts, articles)
            ─► classify link policy ─► store (one transaction per site)
                                                          │
            review (uncertain labels) ─► export CSV / Google Sheet ─► stats, dashboard
```

Every HTTP request and processing stage is written to `crawl_log` with its duration.
Runs are checkpointed, so a crash or Ctrl-C loses nothing: `prospector run --resume`.

## Setup

Needs Docker Desktop (running) and Python 3.11+. Postgres, Redis and the crawl workers run in
Docker; the commands run on your computer (Windows, macOS or Linux) or in Docker.

```bash
python -m pip install uv
uv sync                                  # add --extra browser / sheets as needed
cp config.example.yaml config.yaml
sh scripts/make-secrets.sh               # creates .env with new passwords; Windows: see below
docker compose up -d --build             # everything: database, workers, dashboard, backup
```

Then open **http://localhost:8700**. That is the dashboard; everything below can also be done
with the commands.

The **scheduler** starts too but does nothing until you switch it on in the dashboard's Settings
(or with `schedule.enabled` in `config.yaml`), because a daily run costs searches.

`make-secrets` writes `.env`, next to `docker-compose.yml`, with random passwords for the
database and Redis. Existing lines stay and nothing is shown. On Windows:
`powershell -ExecutionPolicy Bypass -File scripts\make-secrets.ps1`. Then add three lines
yourself:

```ini
USER_AGENT_CONTACT_EMAIL=
DATAFORSEO_LOGIN=
DATAFORSEO_PASSWORD=
```

Every other variable is optional; all of them are listed below.

**Updating from a version without these passwords:** wait until no run is active, run
`make-secrets` once, then `docker compose up -d --build`. The data stays. Afterwards the
database user is `prospector_app`; the old user `prospector` can only be used inside the
container (`docker compose exec postgres psql -U prospector`).

Then prove the setup with one small live run. It has hard limits (3 searches in total, 5 sites,
8 pages per site); the first run spends 1 search and repeats are free:

```bash
uv run prospector smoke-test
```

Optional extras:

| Extra | Adds | Install |
|---|---|---|
| `browser` | Playwright, for sites that only render with JavaScript | Docker: see [`docker-compose.browser.yml`](../docker-compose.browser.yml) |
| `sheets` | gspread: seed list from / export to Google Sheets | `uv sync --extra sheets` |

Ollama, Google Sheets, Sentry and webhooks are off until you configure them; nothing needs them.

### `.env` (secrets; never commit it)

| Variable | Required | What it is |
|---|---|---|
| `POSTGRES_PASSWORD`, `REDIS_PASSWORD` | yes | Created by `make-secrets`. If you choose your own, use only letters and digits, then run it again so that the two addresses below match |
| `DATABASE_URL` | yes | Written by `make-secrets`: the Docker database as commands on this computer reach it. Change the port with `POSTGRES_PORT` (and `REDIS_PORT`) and run `make-secrets` again |
| `REDIS_URL` | yes | The same for Redis |
| `USER_AGENT_CONTACT_EMAIL` | to crawl | Put in the User-Agent (`ProspectorBot/1.0 (+contact: you@…)`) so site owners can reach you. Crawling refuses to start without it. |
| `DATAFORSEO_LOGIN`, `DATAFORSEO_PASSWORD` | for `discover` | API login and API password from [app.dataforseo.com/api-access](https://app.dataforseo.com/api-access). The API password is generated for you; it is not your account password. Needed when `search.provider: dataforseo`. |
| `SERPAPI_KEY` | for `discover` | Instead of the above, when `search.provider: serpapi`. From [serpapi.com/manage-api-key](https://serpapi.com/manage-api-key). |
| `OLLAMA_URL` | no | e.g. `http://localhost:11434`. If it answers, guideline summaries come from a local LLM; otherwise from key sentences. |
| `SENTRY_DSN` | no | Error reporting (no personal data or local variables are sent). |
| `ALERT_WEBHOOK_URL` | no | Discord or Slack webhook (https only) for run summaries and error-rate alerts. |
| `GOOGLE_SERVICE_ACCOUNT_FILE` | no | Service-account JSON for Sheets (default `~/.config/gspread/service_account.json`). |
| `DASHBOARD_PORT` | no | The dashboard's port on this computer when it runs in Docker (8700). |
| `DASHBOARD_PASSWORD` | no | Turns the login page on: everybody who opens the dashboard needs this password. On Windows, `powershell -ExecutionPolicy Bypass -File scripts\set-password.ps1` asks for it and applies it (`-Remove` turns it off). Otherwise add the line and run `docker compose up -d --no-deps dashboard`. Required before it may listen on any address other than 127.0.0.1. |
| `DASHBOARD_ALLOWED_HOSTS` | no | Extra host names (comma separated) under which the dashboard may be opened, e.g. `seo-box.lan`. |
| `LOG_FORMAT` / `LOG_LEVEL` | no | `json` (default) or `console`; `DEBUG`…`ERROR`. |

### `config.yaml` (behaviour; validated at start-up)

`config.example.yaml` documents every key. The ones you will touch most:

| Key | Default | Meaning |
|---|---|---|
| `niches` | 3 examples | Topics to search for, e.g. `digital marketing` |
| `footprints` | 6 phrases | "write for us", "guest post", … combined with each niche |
| `search.provider` | `dataforseo` | `dataforseo` or `serpapi` |
| `search.variants` | null | Query forms: `phrase`, `intitle`, `inurl`. null = all three for SerpApi, only `phrase` for DataForSEO, which charges 5 times the price for the other two |
| `search.location_code` / `language_code` | 2840 / en | DataForSEO: country (2840 = United States) and language of the search |
| `search.max_pages` | 3 | Pages per query. Each page is 1 paid search with about 10 results (Google ignores requests for more) |
| `search.monthly_budget` | 250 | Hard cap on paid searches per calendar month. Discovery also stops when the account is empty |
| `search.daily_budget` | null | The same per day (UTC). Discovery stops cleanly when it is reached, and goes on with the next query on another day. With DataForSEO and the `phrase` form a search costs at most $0.004, so `25` means at most $0.10 a day |
| `crawl.min_delay` / `max_delay` | 2 / 5 | Random gap (s) between requests to one site; kept in Redis so it holds across workers; a longer robots.txt `Crawl-delay` wins |
| `crawl.max_pages_per_site` | 25 | Page budget per site. A crawl that is cut off by it never replaces a better founded label |
| `crawl.sample_articles` | 5 | Guest articles inspected per site |
| `crawl.recrawl_after_days` | 30 | Discovery skips sites crawled more recently. Sites with status `skipped` are never queued again |
| `classifier.dofollow_threshold` / `nofollow_threshold` | 0.8 / 0.2 | Observed followed-link ratio for each label |
| `blocklist` | social, platforms, marketplaces | Domains never crawled |
| `seed_csv` / `google_sheet_id` | `seeds.csv` / none | Your own candidate sites (one `domain` column) |
| `schedule.run_at` | `02:00` | Daily job time (UTC) for the `scheduler` service |

Most of these can also be changed on the dashboard's Settings page. Those changes are kept in
the database, on top of `config.yaml`, and the commands and workers use them too.

A mistake stops the program with the exact key and reason, e.g.
`crawl.max_delay (1) must be >= crawl.min_delay (2)`.

## Dashboard

`docker compose up -d --build` starts it with everything else, at http://localhost:8700. To run
it without Docker, build the page once and start the server (Postgres and Redis must be up):

```bash
npm --prefix web ci && npm --prefix web run build
uv run prospector dashboard
```

![Sites, with one site opened (demo data)](screenshots/sites-panel-dark.png)

| Screen | What it is for |
|---|---|
| Overview | The current run with Pause, Resume and Stop; how many sites are at each step; what needs you |
| Sites | All sites: search, filter, sort, select, export exactly what you see. A click opens the evidence, guidelines and contacts next to the list |
| Marketplace | Only the sites that take guest posts, as cards: price, link type, article length, contact, sample article. Filter by category, link type, price and language; keep a shortlist; exclude a site; export the list |
| Review | Doubtful labels, one at a time: `1` dofollow, `2` nofollow, `3` mixed, `4` unknown, `S` skip, `Z` undo |
| Runs | Every run, its live log, and failures by cause with a retry for the temporary ones |
| Settings | Niches, footprints, blocklist, limits, schedule, search budget, your own list of sites |

`Ctrl K` finds sites and commands on every screen; `?` lists the shortcuts. Light, dark or
"follow the system" is chosen in Settings, for each browser separately.

- **Before a run starts** you see how many searches it will use and how many are left. A run that
  would go over the budget cannot be started. Only one run can be active.
- **Pause**: workers finish the site they are on, then wait. Resume goes on from there; searches
  that were paid for are not repeated. **Stop**: workers stop after the page they are on, the
  finished sites are kept, and the others wait for the next run.
- **A label you set by hand stays.** If a later crawl disagrees, the site comes back to Review.
- **Numbers on the cards** come from outside sources, once somebody runs `prospector site-numbers`.
  Traffic, keywords, backlinks and spam score are estimates of DataForSEO (about $0.13 for 100
  sites); the domain age comes from the public registries and is free. "Link rank" is DataForSEO's
  own score, not the DR of Ahrefs. "No data" means that the source was asked and knows nothing.
- **Category and niche are two things.** The niche is the topic of the search that found the site.
  The category is what the site is about, from its own words: the topics it accepts, its article
  titles and its name. If these do not tell, it says "Not known". A category you choose on the card
  stays, whatever a later crawl finds.
- A worker without a sign of life for 60 seconds is shown as offline. If none is left, the run
  fails with a message instead of running for ever, and can be resumed.
- Every action is written to `audit_log`, with the name from Settings, the old and the new value.

**Security.** The dashboard listens on 127.0.0.1 only. It refuses to start on another address
unless `DASHBOARD_PASSWORD` is set. It answers only to known host names, and changes something
only when the request comes from its own page. API keys are shown as "Configured" or "Missing",
never sent. There is no button or address for sending messages, submitting forms or ignoring
robots.txt.

**Demo data.** To try it without touching your data:

```bash
uv run prospector seed-demo              # 10,000 made-up .example sites, in a database of their own
uv run prospector dashboard --demo --port 8701
```

**Working on the page** (`web/`): run `uv run prospector dashboard --demo`, then
`npm --prefix web run dev` and open http://localhost:5173; all base components are at
`/dev/components`. After a change to the API, regenerate its types:
`uv run python -m prospector.dashboard.openapi web/openapi.json && npm --prefix web run types`.

## CLI

All commands accept `--config path/to/config.yaml` (default: `$PROSPECTOR_CONFIG` or
`./config.yaml`). Run `prospector <command> --help` for every option.

| Command | What it does |
|---|---|
| `prospector init-db` | Create or upgrade the schema (Alembic `upgrade head`). Safe to re-run. |
| `prospector discover [--niche "digital marketing"] [--dry-run] [--no-seeds]` | Search for every niche × footprint (or one niche), merge seeds, drop blocklisted and recently crawled domains, store the rest as `new`. Prints the planned number of searches and what the account has left before it sends anything; `--dry-run` stops there. Queries already run this month are not paid for again. That includes a search that got no answer: it may have been charged, so it waits for the next month. |
| `prospector run [--limit N] [--wait]` | Start a run over every `new` site: one queued job per domain, crawled by the Docker workers. `--wait` follows it to the end. `--workers N` starts workers in this process instead (Linux/macOS only). |
| `prospector run --resume [--run-id ID]` | Continue the latest (or given) unfinished run after a crash, its search included. Sites of a killed worker are found and queued again (can take a minute). |
| `prospector run --abandon-previous` | Close an unfinished run, drop its queued jobs, start fresh. |
| `prospector retry-failed [--limit N] [--workers 0]` | Move dead-lettered sites (out of retries) into a new low-priority run. |
| `prospector worker [--burst]` | One long-lived worker; what the Docker `worker` containers run. Does not start on Windows. |
| `prospector smoke-test` | One small live run with hard limits, then a report: labels, contacts, skip reasons, duplicates, searches used. Copies of the pages are kept in `data/pages/` to check by hand. |
| `prospector review` | Walk the review queue (needs review, or confidence < 0.6): shows evidence, then **c**onfirm / **d**ofollow / **n**ofollow / **m**ixed / **u**nknown / **s**kip / **q**uit. |
| `prospector review --list` | Only list the queue. Filters: `--niche`, `--label`, `--limit`. |
| `prospector review --domain site.com --set dofollow --note "checked 3 posts"` | Non-interactive review of one site (or `--confirm` the current label). A reviewed label is never overwritten by a later crawl. |
| `prospector export --label dofollow --min-confidence 0.7 --out leads.csv` | One row per crawled site with contacts joined. Also `--niche`; `--out -` writes to stdout; `--sheet` also replaces the `Leads` tab of the Google Sheet (never the first tab). |
| `prospector stats` | Counts by status, niche and label; contacts; review queue; searches this month; last run. |
| `prospector pause` / `prospector stop` | Pause or stop the active run, like the buttons on the dashboard. `run --resume` goes on after a pause. |
| `prospector dashboard [--port 8700] [--demo]` | The dashboard, on this computer only. |
| `prospector seed-demo [--sites 10000]` | Fill a separate demo database with made-up sites. |
| `prospector scheduler [--once]` | Daily job: purge old contacts → discover → queue a crawl run. `--once` runs it now and exits (for host cron or Airflow). |
| `prospector site-numbers [--dry-run] [--max-cost 0.25] [--older-than 90]` | Traffic, backlinks, spam score and domain age for the marketplace's sites that have none yet, or old ones. Says the price first and never passes the limit. In Docker: `docker compose run --rm cli site-numbers` |
| `prospector purge-old-contacts --months 12 [--dry-run]` | Data retention: delete contact details not found again in the last N calendar months. |
| `prospector metrics [--port 9100] [--addr 127.0.0.1]` | Prometheus `/metrics`: pages fetched, errors, sites per status, labels, queue length, dead letters, review queue. |
| `prospector version` | Installed version. |

### Typical session

```bash
uv run prospector discover --niche "digital marketing" --dry-run   # see the cost first
uv run prospector discover --niche "digital marketing"
uv run prospector run --wait
uv run prospector stats
uv run prospector review
uv run prospector export --label dofollow --min-confidence 0.7 --out leads.csv
```

### Site statuses

| Status | Meaning |
|---|---|
| `new` | Found, not crawled yet |
| `crawled` | Crawled and classified |
| `skipped` | Deliberately not crawled: robots.txt disallows the homepage, the terms forbid scraping (the sentence is saved as evidence), HTTP 401/403, `Crawl-delay` too long, a non-public address, or a redirect to another site. Never retried automatically |
| `failed` | The homepage is gone, or a temporary problem (timeout, 429, 5xx) outlasted all retries; the latter are in the dead-letter queue for `retry-failed` |

`skip_reason` always says why.

## How the link label is decided

The question is: what does a **guest author** get? How a site links in its own articles does
not answer it.

1. **The right page.** The page that the search found, then the site's own links, then usual
   addresses are tried until one really is the site's invitation to guest authors. Articles
   *about* guest posting, sellers of posts, lists of other sites, contributor lists of software
   and closed pages do not count.
2. **Stated policy.** That page is searched for dofollow/nofollow/sponsored statements. "We
   **stopped** giving dofollow links", "only for sponsors", "a dofollow link is a link that..."
   and rules for affiliate or sponsored links are understood as what they are. If the author bio
   and the article are treated differently, the policy is `mixed`. The exact sentence is stored.
3. **Observed policy.** Only articles with a sign that a guest wrote them count: a guest-post
   category, a contributor page, a guest byline, or an author bio that links to the author's own
   site. In them, only links to other sites inside the article or the author bio count. `rel`
   with `nofollow`, `sponsored` or `ugc` counts as nofollow; `meta robots nofollow` or a matching
   `X-Robots-Tag` makes all links nofollow. Each site counts once per article. If the last 12
   months give enough evidence, older articles are left out. Followed ratio ≥ 0.8 → dofollow,
   ≤ 0.2 → nofollow, otherwise mixed; bio and article that differ → mixed. Fewer than 3 links
   count as no observation. Links through the site's own redirects (`/go/...`) are shown, not
   counted, and `noindex` pages are marked.
4. **Final label and confidence**:

| Situation | Label | Confidence |
|---|---|---|
| Stated and observed agree, 10+ links | that label | 0.9 |
| Stated and observed agree, 3-9 links | that label | 0.75 |
| Only observed, 10+ links | observed | 0.7 |
| Only observed, 3-9 links | observed | 0.6 |
| They disagree | observed | 0.5, review |
| Observed, but only one guest article, or most links from one, or nothing newer than 2 years | observed | at most 0.5, review |
| Only a statement | stated | 0.4, review |
| Nothing to go on | unknown | 0.0, review |
| Reviewed by a person | your label | 1.0 |

If pages do not answer, nothing is stored and the site is tried again later: "could not look" is
never taken for "nothing there".

## Common changes

### Add a niche

Add it to `niches` in `config.yaml` (so the daily scheduler and a plain `discover`
include it), preview the cost, then discover and crawl:

```bash
uv run prospector discover --niche "cyber security" --dry-run
uv run prospector discover --niche "cyber security"
uv run prospector run
```

`--niche` also accepts a phrase that is not in `niches`, for a one-off search. Each niche costs
`footprints × variants × max_pages` searches at most, counted against `monthly_budget`: with
the defaults 6 × 1 × 3 = 18 for DataForSEO and 6 × 3 × 3 = 54 for SerpApi. Leads are tagged with their niche, so
`export --niche "cyber security"` gives just those.

To add your own candidate sites, put them in `seeds.csv` (column `domain`) or the Google
Sheet set by `google_sheet_id`; `discover` merges them. Or upload a CSV file on the dashboard
(Settings > Add your own sites): its new sites are crawled at once, without a search. They are
all listed in Sites; Marketplace shows the ones where a guest post page was found. Only the
`domain` and `niche` columns are read.

Traffic, backlinks, link rank and spam score cost money (DataForSEO). The dashboard buys them
only when somebody says so: with "Get numbers" on the page of a finished run or in Marketplace,
or with "Then get traffic, backlinks and spam score" while importing a file. Both show the price
first and stop when DataForSEO charges more than that. In Marketplace the button is about the sites
shown there; on a run's page and while importing it is about all sites of that run or file, also
those without a guest post page. Sites shows the numbers too, excluded sites are never paid for. If a purchase
breaks off, the next one asks and pays only for what is still missing. The same on the command
line: `prospector site-numbers --dry-run`.

### Switch search provider

Set `search.provider` in `config.yaml`. Two names are accepted:

- `dataforseo` (needs `DATAFORSEO_LOGIN` and `DATAFORSEO_PASSWORD`). Billed per page of 10
  results from your balance: $0.004 for the first page of a query and $0.002 for each further
  page (live method, price list of 22 December 2026). All pages of a query come in one request.
  The first page includes a check for "poisoned" results, which Google shows to some automated
  searches. `search.daily_budget` limits the searches of one day. For a second, hard limit in
  dollars, set one in the [DataForSEO panel](https://app.dataforseo.com/api-settings).
- `serpapi` (needs `SERPAPI_KEY`). Billed per search from a monthly plan.

With the example config (3 niches, 6 footprints, 3 pages) one full discovery costs at most
18 queries x $0.008 = $0.144 with DataForSEO. `discover --dry-run` shows the estimate for yours.

The Google Custom Search JSON API is deliberately not supported: it is closed to new
customers and shuts down on 1 January 2027.

To add a provider:
1. Subclass `SearchProvider` in `src/prospector/discovery/providers/` and implement
   `async search(query, page) -> SearchPage`. Raise `RateLimitedError` (retried),
   `AuthError` / `QuotaExceededError` (stop the run) or `SearchProviderError` (skip the
   query).
2. Add its name to `SearchConfig.provider` in `config.py` and build it in `make_provider()`.
3. Put its credentials in `.env` and `Settings`.
4. Tests with saved JSON responses under `tests/fixtures/` (mocked with `respx`). If its API
   needs POST requests, add the file to the reviewed allow-list in `test_compliance.py`.

The budget guard and the "already searched this month" cache work for any provider.

## Running it in production (Docker)

```bash
cp config.example.yaml config.yaml   # and create .env, see Setup
docker compose up -d --build
docker compose run --rm cli stats
docker compose run --rm cli export --label dofollow --out /exports/leads.csv   # -> ./exports/
```

| Service | Role |
|---|---|
| `postgres`, `redis` | Data and queue (Redis persists jobs to disk) |
| `db-setup` | Gives the application a database user of its own, which cannot do anything on the server |
| `migrate` | Runs `init-db` once before the others start |
| `dashboard` | The control dashboard on `127.0.0.1:8700` |
| `worker` | 4 workers by default (`WORKERS=8 docker compose up -d`) |
| `scheduler` | Daily purge → discover → crawl run at `schedule.run_at` UTC |
| `app` | Prometheus metrics on `127.0.0.1:9100` |
| `cli` | One-off commands: `docker compose run --rm cli …`. The only one that sees the project folder |
| `backup` | Daily `pg_dump` at 03:30 UTC into `./backups`, verified, 14 days kept |

- Ports are bound to localhost only.
- Each container gets only the keys it needs, cannot change its own files, has no special
  rights and limited memory (`WORKER_MEMORY`, 1g per worker). After changing `config.yaml` run
  `docker compose restart`.
- For sites that need JavaScript, add the browser to the workers:
  `docker compose -f docker-compose.yml -f docker-compose.browser.yml up -d --build`. The
  browser reaches public addresses only and runs in Chromium's own sandbox. If the server does
  not allow that sandbox (some hardened Linux systems), such pages stay unrendered.
- To reach Ollama on the host, set `OLLAMA_URL=http://host.docker.internal:11434`.
- Take a backup now: `docker compose exec backup sh /scripts/backup.sh`
- Restore a backup into a second database, to check it without touching the real one:
  `docker compose exec postgres createdb -U prospector -O prospector_app restore_check`, then
  `docker compose exec backup pg_restore --no-owner -d restore_check /backups/prospector-<stamp>.dump`.
  To replace the real data, use `--clean --if-exists -d prospector` instead.

CI (`.github/workflows/ci.yml`) runs ruff, pytest on Python 3.11 and 3.13, ShellCheck and
a Compose check on every push and PR. On `main` it also builds both images.

## How accurate are the labels?

Only a person can tell. These commands compare the tool with a person's answers:

```bash
prospector label --prepare   # once: picks 60 crawled sites and saves their pages (no search)
prospector label             # opens a page on this computer: one site after the other, 4 questions
```

The page never shows what the tool thinks. Each article can be opened as a saved copy that shows
the `rel` of every link to another site. Answers are saved at once, so you can stop and go on
later. The sites are split by chance, once: one half is for improving the rules, the other half
stays locked until the end, because rules can be made to fit any sites one has looked at.

Everything is in `data/accuracy`, which is not in git: the saved pages belong to other people and
may hold personal data. Delete the folder when you no longer need it.

## Tests

```bash
uv run pytest            # no internet: unit tests plus the offline end-to-end test
uv run ruff check .
```

The offline end-to-end test (`tests/e2e/test_offline_flow.py`) runs the whole flow, from
discovery to export, over ten fake sites on a local server.

By default the database tests use SQLite and fakeredis. Set `TEST_DATABASE_URL` and
`TEST_REDIS_URL` to run the same tests on real servers (throwaway ones: that Redis database
is emptied). CI does both.

`uv run pytest -m docker -s` starts a separate Docker stack with fake sites, kills a worker in
the middle of a site, resumes the run, and checks the 2 s delay in `crawl_log`. It also starts,
pauses, resumes and stops a run in a real browser, and kills all workers to see that the
dashboard notices. Build the image first: `docker compose build app`, and for the browser part
`npm --prefix web ci` and `npx --prefix web playwright install --only-shell chromium`.

`npm --prefix web run test:e2e -- --project=demo` checks the page itself against the demo
dashboard: keyboard use, accessibility in both themes, speed with 10,000 sites, all states.

### End-to-end test with the gold set

`tests/e2e/gold_set.csv` holds about 10 sites whose link policy you checked by hand. The
file explains how to check one. Each row is `domain,true_label,notes`.

```bash
uv run pytest -m e2e -s
```

It crawls the real sites through the real queue, worker, extractors and classifier. It
needs no Postgres or Redis: it uses a temporary SQLite database built by the migrations,
plus fakeredis. It runs everything twice and checks that:

- label accuracy is at least **90%** (a skipped site counts as a miss);
- the second run creates **no duplicate** sites, pages, contacts, articles or policies, and
  the export has one row per site;
- every crawl requested **robots.txt first**, and no fetched URL is disallowed by it;
- requests to one site started at least `crawl.min_delay` seconds apart. This is computed
  from `crawl_log` timestamps.

It needs `USER_AGENT_CONTACT_EMAIL` and takes roughly 1–2 minutes per site per run. The
report is printed and saved to `tests/e2e/report.md`. The test is excluded from normal
runs and CI.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `DATABASE_URL: Field required` or another config error at start-up | Create `.env` as shown in Setup. The message names the bad key. |
| `USER_AGENT_CONTACT_EMAIL is not set; refusing to crawl` | Set it in `.env`. It is required for polite crawling. |
| `Cannot connect to the database` / `Cannot connect to Redis` | `docker compose up -d redis db-setup`; check the URLs in `.env`. |
| `required variable POSTGRES_PASSWORD is missing` / `password authentication failed` | Run `scripts/make-secrets` (see Setup), then `docker compose up -d`. |
| `Run … is not finished` | `prospector run --resume`, or `--abandon-previous` to start over. |
| Discovery reports `budget this month: 250/250` and sends nothing | Wait for next month or raise `search.monthly_budget`. Already-run queries are cached, not re-billed. |
| `DataForSEO refused the login` / `SerpAPI rejected the API key` | Check `.env`. For DataForSEO use the API password from the API Access page, and verify the account first. Discovery stops instead of burning retries. |
| `DataForSEO: no searches possible` | The balance is empty, or your own cost limit in the DataForSEO panel is reached. |
| Many sites `skipped` | Read `skip_reason`: robots.txt, terms, 401/403 or Crawl-delay. This is intended behaviour. |
| Pages look empty / labels `unknown` on JS-heavy sites | Install the `browser` extra (or use the Playwright image) so JS-only pages are rendered. |
| Sites stuck in a run after a crash | `prospector run --resume`. Without it the workers recover them by themselves within a few minutes. |
| `No worker is running` | `docker compose up -d worker`, then `docker compose logs worker`. |
| `failed` sites | `prospector retry-failed`; `crawl_log` has each error. |
| Wrong label | `prospector review --domain site.com --set nofollow --note "…"`. Reviews survive re-crawls. |
| `Workers do not run on Windows` | Intended: they need Linux. Use `docker compose up -d worker`; every other command works on Windows. |
| `port is already allocated` | Set another `POSTGRES_PORT` / `REDIS_PORT` / `DASHBOARD_PORT` in `.env`, and the same port in `DATABASE_URL` / `REDIS_URL`. |
| Windows: `ports are not available` / `forbidden by its access permissions` | Windows has reserved that port (`netsh interface ipv4 show excludedportrange protocol=tcp` lists them; it changes after a restart). Pick a number below 49152, as above. |
| Want readable logs | `LOG_FORMAT=console` in `.env`. |
| `export --sheet` refuses | It never writes the first tab: set `leads_worksheet` to another tab name. |

## Example output

Three rows of a real export (22 December 2026), 9 of the 32 columns; the others hold contacts,
their source pages, evidence texts and dates. Labels are not checked by hand: `needs_review`
and the confidence say how far to trust them.

| domain | final_label | confidence | needs_review | observed_dofollow | observed_nofollow | pricing | word_count_rule | guidelines_url |
|---|---|---|---|---|---|---|---|---|
| websiteep.com | dofollow | 0.7 | False | 10 | 0 | sponsored | 1000-1500 words | https://websiteep.com/write-for-us/ |
| webcode.tools | nofollow | 0.6 | False | 0 | 9 | not_stated | min 800 words | https://webcode.tools/guest-post-write-for-us-tech-business-ai/ |
| qalbit.com | dofollow | 0.5 | True | 3 | 0 | not_stated | 1200-2200 words | https://qalbit.com/write-for-us/ |

## Project layout

```
src/prospector/
  config.py           settings (.env) and config.yaml validation
  domain_utils.py     domain/URL normalisation (offline public-suffix list)
  discovery/          query builder, search providers, seeds, blocklist, budget
  queue/              RQ jobs, run checkpoints, locks, dead-letter queue, workers
  crawler/            fetcher, robots.txt, rate limiter, terms check, page finder, JS fallback
  extractors/         site info, guidelines, contacts, articles, summariser
  classifier/         stated, observed and final link policy
  accuracy/           the answer key: choosing sites, saving pages, the labelling page
  storage/            SQLAlchemy models, repositories, review queue, migrations runner
  outputs/            the site list and its filters, leads, CSV, Google Sheet sync, stats
  dashboard/          the dashboard's API, live updates, security checks
  observability/      JSON logs, metrics, Sentry, webhook alerts
  scheduler.py        daily job
  smoke.py            smoke-test command and its limits
web/                  the dashboard's page (React, TypeScript)
migrations/           Alembic versions
scripts/              make-secrets, db-setup, set-password, backup
tests/unit/           unit tests;  tests/hostile/  attacks by pages, servers and queue jobs
tests/e2e/            offline, Docker and gold-set tests
```
