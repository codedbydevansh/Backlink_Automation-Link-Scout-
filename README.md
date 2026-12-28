<p align="center">
  <img src="docs/images/banner.png" alt="Synapse Link Scout: find the sites worth a backlink" width="100%">
</p>

<p align="center">
  <img alt="Python 3.11+" src="https://img.shields.io/badge/Python-3.11%2B-3a74f2?style=flat-square&logo=python&logoColor=white">
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-dashboard_API-3a74f2?style=flat-square&logo=fastapi&logoColor=white">
  <img alt="React and TypeScript" src="https://img.shields.io/badge/React-TypeScript-3a74f2?style=flat-square&logo=react&logoColor=white">
  <img alt="PostgreSQL 16" src="https://img.shields.io/badge/PostgreSQL-16-5e6ad2?style=flat-square&logo=postgresql&logoColor=white">
  <img alt="Redis 7" src="https://img.shields.io/badge/Redis-7-5e6ad2?style=flat-square&logo=redis&logoColor=white">
  <img alt="Docker Compose" src="https://img.shields.io/badge/Docker-Compose-5e6ad2?style=flat-square&logo=docker&logoColor=white">
</p>

<p align="center">
  <a href="#the-workflow"><b>Workflow</b></a> &nbsp;·&nbsp;
  <a href="#the-dashboard"><b>Dashboard</b></a> &nbsp;·&nbsp;
  <a href="#how-a-label-is-decided"><b>Labels</b></a> &nbsp;·&nbsp;
  <a href="#architecture"><b>Architecture</b></a> &nbsp;·&nbsp;
  <a href="#quick-start"><b>Quick start</b></a> &nbsp;·&nbsp;
  <a href="docs/GUIDE.md"><b>Complete guide</b></a>
</p>

Many sites say "write for us". Few say what a guest author's link is worth, and some promise a
dofollow link that turns out to be nofollow. **Synapse Link Scout** finds these sites in your
niches, reads their guidelines and guest articles, and labels each one **dofollow**, **nofollow**,
**mixed** or **unknown**, with a confidence score and the evidence behind it.

![The Sites page with one site opened: label, evidence, guidelines and contacts](docs/screenshots/sites-panel-dark.png)

<p align="center"><sub>All screenshots show made-up demo data.</sub></p>

## The workflow

![Six steps: discover, queue, crawl, extract, classify, review and export](docs/images/workflow.png)

| Step | What happens | What you get |
|---|---|---|
| **1. Discover** | Every niche is searched together with phrases such as "write for us" and "guest post". Your own list of sites can be added. The cost is shown before anything is sent. | A list of candidate sites without duplicates |
| **2. Queue** | Each site becomes one job. Four workers share the jobs, and a site whose worker dies is picked up again. | A run you can pause, resume and stop |
| **3. Crawl** | robots.txt, homepage, terms, guidelines, contact page, then guest articles. At most 25 pages per site, with 2 to 5 seconds between them. | Every request logged with its duration |
| **4. Extract** | Topics, word count, pricing, a short summary, and the contact details a site publishes for this purpose. | Each contact with the page it was found on |
| **5. Classify** | The promise on the page is compared with the links in real guest articles. | A label, a confidence score and the evidence |
| **6. Review and export** | Doubtful sites wait for your decision. A label you set is never overwritten. | One row per site, as CSV or in Google Sheets |

## The dashboard

Everything runs from one page on your own computer, at `http://localhost:8700`.

<table>
  <tr>
    <td width="50%" valign="top"><img src="docs/screenshots/overview-dark.png" alt="Overview page"><br><b>Overview</b><br>The current run, what needs your attention, and the labels in each niche.</td>
    <td width="50%" valign="top"><img src="docs/screenshots/review-dark.png" alt="Review page"><br><b>Review</b><br>What the site says, next to what its links show. Decide with one key.</td>
  </tr>
  <tr>
    <td valign="top"><img src="docs/screenshots/marketplace-dark.png" alt="Marketplace page with filters and website cards"><br><b>Marketplace</b><br>The sites that take guest posts, with filters, categories and a shortlist.</td>
    <td valign="top"><img src="docs/screenshots/marketplace-light.png" alt="Marketplace page in the light theme, filtered"><br><b>Choose and export</b><br>Filter by category, link type, price or language, and export the result.</td>
  </tr>
  <tr>
    <td valign="top"><img src="docs/screenshots/run-dark.png" alt="One run with its failures and its log"><br><b>Runs</b><br>Every run with its cost, its failures by cause, and a live log.</td>
    <td valign="top"><img src="docs/screenshots/settings-dark.png" alt="Settings page"><br><b>Settings</b><br>Niches, search phrases, blocklist, limits, budget and schedule.</td>
  </tr>
  <tr>
    <td valign="top"><img src="docs/screenshots/login-dark.png" alt="Sign-in page"><br><b>Sign-in</b><br>One team password. Switch it on when others can reach the computer.</td>
    <td valign="top"><img src="docs/screenshots/sites-panel-light.png" alt="Sites page in the light theme"><br><b>Light and dark</b><br>Follows your system, or stays the way you set it.</td>
  </tr>
</table>

`Ctrl K` finds any site or command, and `?` lists the shortcuts.

## How a label is decided

The question is what a **guest author** gets. How a site links in its own articles does not answer
it, so only articles with a sign that a guest wrote them are counted.

```mermaid
flowchart TD
    A["Find the site's real invitation<br/>to guest authors"] --> B["What it says<br/>the exact sentence about links"]
    A --> C["What it does<br/>links in its guest articles"]
    B --> D{"Compare"}
    C --> D
    D -->|"both agree"| E["That label<br/>confidence 0.75 to 0.9"]
    D -->|"only the articles tell"| F["Observed label<br/>confidence 0.6 to 0.7"]
    D -->|"they disagree"| G["Observed label<br/>confidence 0.5"]
    D -->|"only a promise"| H["Stated label<br/>confidence 0.4"]
    D -->|"no evidence"| I["unknown<br/>confidence 0"]
    G --> R["Your review"]
    H --> R
    I --> R
```

Thin evidence, such as a single guest article or nothing newer than two years, also goes to your
review. "Unknown" is an honest answer here: the tool does not guess.

> [!NOTE]
> The labels have not yet been measured against a set of sites checked by hand. Until then, look
> at the evidence before you rely on a label. The tool to measure it is included:
> [How accurate are the labels?](docs/GUIDE.md#how-accurate-are-the-labels)

## Architecture

```mermaid
flowchart LR
    You(["You"]) --> Dash["Dashboard<br/>FastAPI and React"]
    You --> Cli["Command line"]
    Dash --> Redis[("Redis<br/>jobs, locks, delays")]
    Cli --> Redis
    Sched["Scheduler<br/>daily run, optional"] --> Redis
    Redis --> Work["4 workers<br/>search, crawl, classify"]
    Work --> Search["DataForSEO<br/>or SerpApi"]
    Work --> Sites["Guest-post sites"]
    Work --> PG[("PostgreSQL")]
    PG --> Dash
    PG --> Out["CSV or<br/>Google Sheets"]
    PG --> Back["Daily backup"]
```

| Part | Built with |
|---|---|
| Crawler and classifier | Python, httpx, Beautiful Soup, lxml, optional Playwright for pages that need JavaScript |
| Queue | Redis and RQ, with checkpoints, locks and a list of failed sites to retry |
| Storage | PostgreSQL, SQLAlchemy, Alembic migrations |
| Dashboard | FastAPI, React, TypeScript, Vite, Tailwind CSS |
| Operations | Docker Compose, Prometheus metrics, JSON logs, optional Sentry and Discord or Slack alerts |

## Quick start

You need [Docker Desktop](https://www.docker.com/products/docker-desktop/) and a
[DataForSEO](https://app.dataforseo.com/api-access) or [SerpApi](https://serpapi.com/) account for
the searches.

**1. Get the code and create the passwords**

Windows (PowerShell):

```powershell
git clone https://github.com/codedbydevansh/Backlink_Automation-Link-Scout-.git
cd Backlink_Automation-Link-Scout-
Copy-Item config.example.yaml config.yaml
powershell -ExecutionPolicy Bypass -File scripts\make-secrets.ps1
```

macOS or Linux:

```bash
git clone https://github.com/codedbydevansh/Backlink_Automation-Link-Scout-.git
cd Backlink_Automation-Link-Scout-
cp config.example.yaml config.yaml
sh scripts/make-secrets.sh
```

**2. Add your own values to the new `.env` file**

```ini
USER_AGENT_CONTACT_EMAIL=
DATAFORSEO_LOGIN=
DATAFORSEO_PASSWORD=
```

The contact email is shown to every site the crawler visits, so that its owner can reach you.

**3. Start everything**

```bash
docker compose up -d --build
```

Open **http://localhost:8700**, choose your niches in Settings, and press **Start run**. You see the
number of searches and what they cost before anything is sent.

<details>
<summary><b>All values in <code>.env</code></b></summary>

| Variable | Needed | What it is |
|---|---|---|
| `POSTGRES_PASSWORD`, `REDIS_PASSWORD` | yes | Created by `make-secrets` |
| `DATABASE_URL`, `REDIS_URL` | yes | Written by `make-secrets` |
| `USER_AGENT_CONTACT_EMAIL` | to crawl | Your contact address, sent with every request |
| `DATAFORSEO_LOGIN`, `DATAFORSEO_PASSWORD` | to search | API login and API password |
| `SERPAPI_KEY` | instead of the above | When `search.provider` is `serpapi` |
| `DASHBOARD_PASSWORD` | no | Turns on the sign-in page |
| `DASHBOARD_PORT`, `DASHBOARD_ALLOWED_HOSTS` | no | Another port, or extra host names |
| `ALERT_WEBHOOK_URL` | no | Discord or Slack messages about runs |
| `SENTRY_DSN` | no | Error reports |
| `OLLAMA_URL` | no | Summaries from a language model on your own computer |
| `GOOGLE_SERVICE_ACCOUNT_FILE` | no | Access to Google Sheets |
| `LOG_FORMAT`, `LOG_LEVEL` | no | How logs are written |

`.env` is never committed. More about each one is in the [guide](docs/GUIDE.md#env-secrets-never-commit-it).

</details>

## Everyday commands

The dashboard can do most of this too.

| Command | What it does |
|---|---|
| `docker compose run --rm cli discover --dry-run` | Shows the searches and their cost, sends nothing |
| `docker compose run --rm cli discover` | Finds new sites (paid searches) |
| `docker compose run --rm cli run --wait` | Crawls all waiting sites and follows the run |
| `docker compose run --rm cli stats` | Counts by status, niche and label |
| `docker compose run --rm cli export --label dofollow --min-confidence 0.7 --out /exports/leads.csv` | Writes `exports/leads.csv` |
| `docker compose exec backup sh /scripts/backup.sh` | Makes a backup now |

**What it costs:** with the example settings (3 niches, 6 phrases, 3 result pages) one full search
costs at most **$0.144** with DataForSEO, at the prices of 22 December 2026. A search you already
paid for this month is not sent again, and a monthly budget is a hard limit.

## Polite and safe by design

| Towards other sites | Towards you |
|---|---|
| robots.txt is read first and always obeyed | The dashboard listens on your own computer only, unless a password is set |
| Sites whose terms forbid automated access are skipped | Keys stay in `.env`; the page only shows "Configured" or "Missing" |
| 2 to 5 seconds between requests to one site | Text from crawled pages is treated as untrusted everywhere |
| Says who it is, with your contact address | The crawler cannot reach private or internal addresses |
| Never sends email, submits forms, logs in or solves CAPTCHAs | Contacts not seen again for 12 months are deleted |

A [test](tests/unit/test_compliance.py) fails the build if code for sending messages, submitting
forms or logging in appears.

## Tests

More than 1,100 automated tests cover the units, the complete flow over fake sites, and attacks by
hostile pages, servers and queue jobs.

```bash
uv sync
uv run pytest              # needs no internet, database or Redis
uv run ruff check .
```

Every push also runs them on Python 3.11 and 3.13, on real PostgreSQL and Redis, and checks the
dashboard in a real browser.

## Project layout

```text
src/prospector/
  discovery/      search providers, queries, budget, your own site list
  queue/          jobs, checkpoints, locks, failed sites
  crawler/        fetching, robots.txt, delays, terms, page finder
  extractors/     guidelines, contacts, articles, signs of guest authors
  classifier/     what a site says, what it does, the final label
  storage/        database models, review queue, audit log
  dashboard/      API, live updates, sign-in and request checks
  outputs/        site list, CSV, Google Sheets, statistics
web/              the dashboard's page
migrations/       database versions
scripts/          passwords, database user, backup
tests/            unit, hostile and end-to-end tests
```

## Documentation

The [complete guide](docs/GUIDE.md) covers every command and setting, the label rules, production use
and troubleshooting.
