# Audit report: security, bugs, accuracy

Audited: commit `f584a5e`, 23 and 24 December 2026. No product code was changed.
Every finding below was reproduced, unless it says "Suspected". Attacks ran only against
throwaway containers, a demo copy and local test pages. Paid searches used: **0**.

## Summary

The basics are sound: private addresses, robots.txt, SQL, foreign requests to the dashboard,
crawled text as plain text, CSV formulas and secrets all held up when attacked. The two big
problems are elsewhere.

1. **The main result is not well supported.** The label should say how a site links from
   *guest* posts. The tool never checks whether an article is a guest post. On the real data,
   78 of 86 automatic "dofollow" labels come from samples without any guest listing.
2. **One bad page can do too much.** 1,788 bytes from a hostile site kill a worker, one
   impossible date discards a whole site, and a short outage at a site erases its good label.

| Severity | Security | Bugs | Accuracy | Total |
|---|---|---|---|---|
| Critical | 0 | 0 | 1 | **1** |
| High | 3 | 2 | 3 | **8** |
| Medium | 6 | 3 | 6 | **15** |
| Low | 5 | 4 | 2 | **11** |

Severity is judged by the effect in this project (one PC, local ports, a small team), not by a
scanner's score.

---

## What became of the findings (Part 2)

All Critical, High and Medium findings and nine of the eleven Low ones are fixed. Each fix has a test that failed
before it; the full suite ran before every commit.

| Commit | Findings |
|---|---|
| `de49367` | ACC-01 |
| `df8c25c` | SEC-02, and the time limit per page of SEC-06 |
| `11cd2d9` | SEC-06, BUG-02 |
| `85ba568` | BUG-01, SEC-07 |
| `6739e8e`, `c8c1963` | SEC-03, SEC-04, SEC-05 |
| `4750da9` | SEC-01, BUG-10 |
| `2f2e996` | ACC-02, ACC-03, ACC-04, ACC-12 |
| `a8657e2` | ACC-05, ACC-06, ACC-07, ACC-08, ACC-09, ACC-10, ACC-11 |
| `80bd34d` | BUG-03, BUG-04 |
| `82b869f` | SEC-08, SEC-12 |
| `8d189ba` | PRIV-01 |
| `8877b65` | BUG-05 |
| `ccaa324` | SEC-09 |
| `2a830fe` | BUG-06, BUG-07, BUG-08, BUG-09, SEC-11 |

**Found during the fixes:** BUG-10 (Medium): the documented image with the browser did not build,
because a system library was missing. Fixed.

**Not fixed, on purpose:** SEC-10 (holes in Debian packages for which no fix exists; rebuild the
images once a month) and SEC-13 (terms in other languages than English are not understood).

---

## Critical

### ACC-01 The label is based on articles nobody checked to be guest posts
- **Where:** `crawler/pipeline.py` `SiteCrawler._articles`, `classifier/observed.py`
- **Proof:** Articles come from guest listings, but also from the feed, the sitemap and the
  home page, and all count the same. The source is not stored. Real data: 169 sites have
  sampled articles, only 10 of them had a readable guest listing. Of 86 automatic "dofollow"
  labels, 8 had one; only 19 of the 86 sites state any policy in writing.
- **Effect:** Staff articles often have followed links where guest articles do not, so these
  sites are called dofollow without evidence. This costs real outreach work. The earlier report
  names one proven case (qalbit.com).
- **Planned fix:** An article counts only with a guest sign: guest byline or author bio,
  contributor page, or guest category. The sign is stored with each article. Without any, the
  observed policy is "not observed". Look harder for guest articles (contributor and author
  pages, guest categories, feed authors).
- **Consequence to know before you say go:** many of today's "dofollow" labels will become
  "unknown" until guest articles are found. That is honest, but the share of unknowns, 42 %
  today, will go up first.

## High

### SEC-01 A page opened in the browser fallback can read services inside your network
- **Where:** `crawler/js_fallback.py` `guard_route`, `PlaywrightRenderer.render`
- **Proof:** Real Chromium, local servers. Requests to an internal address were refused when
  direct, but got through by redirect (image, frame, `fetch`) and by WebSocket. The page read
  the internal answer. Playwright does not ask the guard again for redirects, and Chromium
  resolves names itself after the check. Chromium also starts with `--no-sandbox`, downloads
  are allowed, and a page that moves to another site has that site's content stored as its own.
- **Effect:** A hostile site could read your router page, local tools or Redis. **Not active
  today:** the browser is only in the optional `playwright` image, which you do not use.
- **Planned fix:** Send all browser traffic through a local proxy that uses the same address
  check at the moment of connecting. Sandbox on, downloads, service workers and WebSockets off,
  stay on the site, limit size and time.

### SEC-02 A 1,788-byte page kills a worker or fills the PC's memory
- **Where:** `crawler/fetcher.py` `_read`
- **Proof:** `Content-Encoding: gzip, gzip`: 1,788 bytes unpack to 1 GB, 13 KB to 8 GB. The
  size limit is checked only after unpacking. The worker was killed at 512 MB. The real workers
  have no memory limit (`memory.max` = `max`).
- **Effect:** One site stops a worker and can slow down or freeze the PC, and is then retried.
- **Planned fix:** Unpack in small steps with the limit applied to the output, refuse more than
  one compression layer, and set a memory limit for each container.

### SEC-03 Anyone who can write to Redis can run code in the workers
- **Where:** `docker-compose.yml` (no password), `queue/enqueue.py`, `queue/workers.py` (pickle)
- **Proof:** On a test copy, one entry written to Redis made the worker run my command as user
  `app`. The real Redis answers on `127.0.0.1:16379` without a password.
- **Effect:** Any program on this PC can take over the workers, including the DataForSEO login
  they hold. Not reachable from other computers.
- **Planned fix:** RQ's JSON serializer (the job data is two strings, so it fits) and a Redis
  password created during setup.

### BUG-01 A short outage erases a good label and is reported as success
- **Where:** `crawler/pipeline.py` `_try`, `store_result`; `SampleArticleRepo.prune`
- **Proof:** First crawl: dofollow 0.7, 5 articles. Second crawl with all article pages
  answering 503: status "crawled", label **unknown 0.0, 0 articles kept**. Real case:
  microsoft.com, 40 of 40 article requests failed, stored as "crawled, unknown".
- **Effect:** "We could not look" is stored as "there is nothing there". Every re-crawl can
  destroy correct results.
- **Planned fix:** Count failed article pages. If most of them failed for a temporary reason,
  the site is tried again later and the old evidence and label stay.

### BUG-02 One impossible date discards the whole site
- **Where:** `extractors/articles.py:149`, `:152`, `:174`; `extractors/text.py` `json_ld`
- **Proof:** `0000-00-00 00:00:00` in a page's date (left by some blog systems), `2023-02-31`,
  an address with `/2023/02/31/`, `0001-01-01T00:00:00+05:00`, and deeply nested JSON-LD each
  raise an error that ends the crawl of the site.
- **Effect:** All results for the site are lost, after up to 4 full attempts. Not seen in the
  real data so far.
- **Planned fix:** A bad date is "no date"; broken structured data is ignored.

### ACC-02 The wrong page is taken as "write for us" page
- **Where:** `crawler/page_finder.py` `ROLE_PATTERNS`, `extractors/guidelines.py`
  `looks_like_guidelines`
- **Proof:** A page *about* guest posting is accepted, and its text becomes the site's policy
  ("dofollow", "free"). Real data: by their address, about 19 of 83 stored pages are something
  else: shops selling guest posts, articles, software contributor lists, a search page. Your
  answer key will give the exact number.
- **Effect:** Wrong policy, pricing and topics; sellers of links appear as prospects.
- **Planned fix:** Require signs that the site speaks for itself and invites authors, and
  signs against: service or price list, normal article, contributor list.

### ACC-03 Common sentences about link policy are misread, mostly as "dofollow"
- **Where:** `classifier/stated.py`
- **Proof:** 11 of 21 test sentences are wrong, 10 of them as "dofollow". Examples: "We stopped
  giving dofollow links in 2024", "Requests for dofollow links will be rejected", "Dofollow
  links are only given to paying partners", "What is a dofollow link? A dofollow link passes
  authority". "Bio dofollow, body nofollow" is not seen as mixed. The two examples in your list
  are read correctly.
- **Effect:** False dofollow, with confidence up to 0.9 when the links seem to agree.
- **Planned fix:** Refusals, past tense, conditions and definitions as general rules; bio and
  body read separately.

### ACC-04 The page that Google found is thrown away
- **Where:** `discovery/service.py` `_store` (only the domain is kept)
- **Proof:** Searches look for "write for us" pages and return their exact address. The crawler
  then has to guess it again from the home page. Real data: 106 of 189 crawled sites have no
  guidelines page; 220 guessed addresses gave a 404.
- **Effect:** Missing policy, pricing, topics and contacts for more than half of the sites.
- **Planned fix:** Store the found address and try it first, with the checks of ACC-02.

---

## Medium

| ID | Where | What, and proof | Effect | Planned fix |
|---|---|---|---|---|
| SEC-04 | `docker-compose.yml` postgres | The app's user is a superuser (`usesuper = t`) with the default password `prospector`. On a test copy this gave a shell command on the database server | Any program on this PC can read and change everything | Own user without superuser rights, own password |
| SEC-05 | `docker-compose.yml` | Every container can read `/workspace/.env`, `.git` and `backups`; `app` (metrics) also gets the DataForSEO login and dashboard password. No memory limit, `no-new-privileges` or dropped rights | One broken part exposes all | Mount only `config.yaml` and `seeds.csv`, give each service only its secrets, set limits |
| SEC-06 | `fetcher.py`, extractors | A page sending a few bytes every half second is never given up (stopped by my test after 25 s with a 5 s timeout). 25 KB of small lists or 50 KB of nested tags take over 14 s to parse. Only the 30-minute job limit ends it, up to 4 times | One site blocks a worker for up to 2 hours | Total time limit per page and for parsing; fix the two slow searches |
| SEC-07 | `pipeline.py` `_terms_forbid` | If the terms page answers 403 or times out, the crawl goes on. Real: webix.com, microsoft.com, streetdirectory.com | A safety check that fails, allows | Terms page exists but cannot be read: skip, or try later |
| SEC-08 | `dashboard/app.py` login | 200 wrong passwords in 6.2 s, no lockout; other users wait 4.2 s meanwhile. The old session still works after signing out | Matters once the dashboard is opened to a network | Limit tries, do not block others, end sessions on the server |
| PRIV-01 | `scheduler.py`, `data/pages` | Old contacts are deleted only if the daily schedule is on, and it is off. Page copies are never deleted; 78 of 148 contain email addresses | Personal data stays for ever | Clean-up independent of the schedule, including page copies |
| BUG-03 | `discovery/service.py` | Two searches at the same time (`discover` and a dashboard run) both pay for the same query: 1 query, 2 paid | Small extra cost | Reserve a query before sending it |
| BUG-04 | `providers/dataforseo.py`, `service.py` | A search that was sent but not answered is not counted and is sent again next time: 2 sent, 0 counted | Budget can be exceeded | Record it as "sent, no answer" |
| BUG-05 | `checkpoint.add_items`, `control._enqueue` | Starting a run over 10,000 waiting sites takes 48 s | The page seems to hang | Insert and queue in groups |
| ACC-05 | `articles.py` `outbound_links` | `rel="ugc,nofollow"` and `rel="nofollow,noopener"` are read as dofollow. Capitals are fine. Not found in the current data | False dofollow | Your corrected version |
| ACC-06 | `observed.py` | Bio and body links are added up: 3 followed in the body and 3 nofollow in the bio give "mixed" | Hides the rule that matters | Two results, stored and shown separately |
| ACC-07 | `pipeline._articles` | No preference for recent articles. Real: 127 of 826 are older than 2 years, 219 have no date. Sitemaps are sorted by last change, not by publishing date | Old policies | Prefer the last 12 months, mark older evidence |
| ACC-08 | `observed.py` | Few articles can decide. Real: 6 of 88 labels rest on one article, in 15 one article gives 70 % or more of the links | One odd article decides | Require at least 2 guest articles, else lower confidence |
| ACC-09 | `articles.py` | `noindex` pages and links through `/go/` or `/out/` are not recorded at all | Weak links look normal, or evidence looks missing | Record and show both |
| ACC-10 | `js_fallback.py` | `rel` changed by JavaScript is never noticed. Needs the browser, so after SEC-01 | Unknown | Compare raw and rendered page for a small sample |

## Low

| ID | What | Plan |
|---|---|---|
| SEC-09 | GitHub Actions and base images are pinned by tag, not by SHA or digest. There is no GitHub copy yet | Fix, quick |
| SEC-10 | Debian packages in the image: 209 known holes, 2 critical and 64 high, **none of those with a fix available**. Python packages: 0 | Rebuild monthly; the app does not use the affected `perl` |
| SEC-11 | The summary from a local AI model is free text without a fixed schema. It never decides a label. Ollama is off | Fix, quick |
| SEC-12 | The session cookie has no `Secure` flag. Correct for `http://localhost`, wrong for a network | Set it when https is used |
| SEC-13 | Terms in other languages than English are not understood (2 of 189 crawled sites) | List as a limit |
| BUG-06 | If Redis is away longer than the lock lasts, two workers can crawl one site; the first does not notice | Stop when the lock is lost |
| BUG-07 | `straße.de` becomes `strasse.de`, another site | Use the current standard for such names |
| BUG-08 | `prospector review` loads the whole list: 13 s with 3,899 sites | Load one by one |
| BUG-09 | Contacts and guideline pages that vanished from a site stay for up to 12 months | Remove after a complete crawl |
| ACC-11 | `X-Robots-Tag: bingbot: nofollow` is applied as if it were for Google | Fix, quick |
| ACC-12 | "Sponsored posts are marked as sponsored" is taken as the policy for guest posts | With ACC-03 |

## Your list of known accuracy bugs

| # | Point | Result |
|---|---|---|
| 1 | `rel` with commas or capitals | Commas: real bug (ACC-05). Capitals: correct |
| 2 | Wrong articles sampled | Real, critical (ACC-01) |
| 3 | Bio and body mixed | Real (ACC-06) |
| 4 | Page-level nofollow, also `none` and `googlebot` | Correct, except headers for other bots (ACC-11) |
| 5 | Links behind redirects | Not counted as dofollow (correct), but not recorded (ACC-09) |
| 6 | `noindex` pages | Not recorded (ACC-09) |
| 7 | `rel` changed by JavaScript | Not checked (ACC-10) |
| 8 | Old articles | Real (ACC-07) |
| 9 | Negation | Your two examples are correct; 11 of 21 other sentences are wrong (ACC-03) |
| 10 | Wrong page | Real (ACC-02) |

## Checked and found in order

| Area | How |
|---|---|
| Private addresses in normal requests | 29 address forms, 8 name forms such as `2130706433` and `0x7f000001`, on Windows and Linux. The checked address is the one used |
| Endless pages, redirect loops, XML bombs, XML reading local files, robots.txt with 30 wildcards | Attacked, all stopped |
| 3 MB of text built to hang patterns | No pattern grows explosively. The slow parts are in SEC-06 |
| Database | No SQL built from outside text |
| Foreign websites calling the dashboard | 7 wrong `Host` and `Origin` values refused; without a login every data address answers 401 |
| Crawled text and links in the page | Plain text; only `http(s)` links |
| CSV and Sheets | `=`, `+`, `-`, `@`, tab and carriage return are neutralised |
| Secrets | gitleaks over all 31 commits: 0. Image: none. No key needs replacing |
| Containers | Run as a normal user, ports on `127.0.0.1` only |
| Hidden failures | All 14 broad `except` blocks read; each logs or reports. The real ones are BUG-01 and SEC-07 |
| Running it twice | No duplicates (existing test) |

## Scanners

| Tool | Version | Result after checking by hand |
|---|---|---|
| ruff | as locked | clean |
| mypy | 2.4.1 | 177 messages, 0 real |
| bandit | 1.9.4 | 6, 0 real |
| semgrep | 1.188.0, 327 rules | 15, 9 real (SEC-09) |
| pip-audit | 2.10.1 | 0 |
| npm audit | npm of Node 22 | 0 in 178 packages |
| gitleaks | 8.30.1 | 0 |
| grype | 0.122.1 | 209 in Debian packages (SEC-10) |

Trivy was not used: releases 0.69.4 to 0.69.6 carried malware in March 2026
(GHSA-69fq-xp46-6x23).

| False alarm | Why |
|---|---|
| mypy: 31 missing arguments, 70 argument types | The checker does not know pydantic's defaults; HTML attributes have loose types |
| bandit B104, all addresses | Inside the container; published on `127.0.0.1` only |
| bandit B311, weak random | Delay between requests and demo data |
| bandit B101, B105 | Two `assert` for types; a word that is not a password |
| semgrep: SQL text (4) | Fixed text, and the operator's own demo database name |
| semgrep: Dockerfile without user (2) | An unfinished build stage; both final images set `USER app` |

## Not covered

- Real network attacks and other people's sites, on purpose.
- Google Sheets, Sentry and webhooks with real accounts.
- How accurate the labels are. That needs your answer key (Part 3).

## Question about your data

11 labels are marked "set by hand" and count as 100 % certain. They were set on 23 December in
three short moments, 2 to 30 seconds apart, in the order dofollow, nofollow, mixed, unknown, on
sites in alphabetical order for which the tool had no evidence. That looks like trying the
keys. If so, they should be undone. I changed nothing.
