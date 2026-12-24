# syntax=docker/dockerfile:1.7
# Targets:
#   app (default)  CLI, workers, scheduler, metrics      docker build -t prospector .
#   playwright     + Chromium for JS-rendered sites      docker build --target playwright -t prospector:browser .
# Exact versions (Dependabot proposes new ones; rebuild once a month for Debian's fixes)

# ---------------------------------------------------------------- base
FROM python:3.13-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
WORKDIR /app

# ---------------------------------------------------- dashboard frontend
FROM node:26-slim@sha256:a74d637856659a6f5bb7e8e815a0c9c0be1901711ae0d0279c1e8a53e8d0c27e AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --no-audit --no-fund
COPY web ./
RUN npm run build

# ------------------------------------------------------------- builder
FROM base AS builder
COPY --from=ghcr.io/astral-sh/uv:0.14@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
# dependencies first: this layer is cached until pyproject.toml / uv.lock change
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project --extra sheets
COPY README.md ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable --extra sheets

FROM builder AS builder-browser
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable --extra sheets --extra browser

# ------------------------------------------------------------- runtime
FROM base AS runtime
RUN groupadd --system app && useradd --system --gid app --home-dir /app app \
    && mkdir -p /workspace /exports && chown app:app /workspace /exports
COPY alembic.ini config.example.yaml ./
COPY migrations ./migrations
COPY --from=web /web/dist ./web
ENV PATH=/app/.venv/bin:$PATH \
    PROSPECTOR_MIGRATIONS_DIR=/app/migrations \
    PROSPECTOR_WEB_DIR=/app/web \
    PROSPECTOR_CONFIG=/workspace/config.yaml \
    LOG_FORMAT=json
WORKDIR /workspace
ENTRYPOINT ["prospector"]
CMD ["--help"]

FROM runtime AS playwright
COPY --from=builder-browser /app/.venv /app/.venv
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
# system libraries + Chromium (needs root), then drop privileges
# libatomic1: Playwright's own Node needs it and the slim image does not have it
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 \
    && playwright install --with-deps --only-shell chromium \
    && chmod -R a+rX /ms-playwright \
    && rm -rf /var/lib/apt/lists/*
USER app

# last stage = default target
FROM runtime AS app
COPY --from=builder /app/.venv /app/.venv
USER app
