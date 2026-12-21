# backlink-prospector

Finds websites that accept guest posts, crawls them politely, extracts their guidelines,
public contact details and sample articles, and classifies their link policy
(dofollow / nofollow / mixed).

**Scope: data collection and storage only.** It never sends email, never submits forms,
never logs in, and never contacts site owners.

> Work in progress. Full documentation arrives in phase 11.

## Quick start (dev)

```bash
python -m pip install uv
uv sync
cp .env.example .env
cp config.example.yaml config.yaml
docker compose up -d        # postgres + redis
uv run prospector --help
uv run pytest
uv run ruff check .
```
