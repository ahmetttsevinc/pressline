# syntax=docker/dockerfile:1
# Single image for every Python service (web, ingest, simulator, migrate, reset).

FROM ghcr.io/astral-sh/uv:0.5-python3.12-bookworm-slim AS builder
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /app

# Dependencies first: this layer is reused until pyproject.toml / uv.lock change.
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project

COPY README.md ./
COPY src ./src
# --reinstall-package: never reuse a cached wheel of the project itself, which
# the cache mount would otherwise serve after source-only changes.
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable --reinstall-package pressline


FROM python:3.12-slim-bookworm AS runtime
ARG VERSION=0.0.0-dev
ARG GIT_SHA=unknown
ARG BUILT_AT=unknown
ENV PRESSLINE_VERSION=${VERSION} \
    PRESSLINE_GIT_SHA=${GIT_SHA} \
    PRESSLINE_BUILT_AT=${BUILT_AT} \
    PRESSLINE_CONFIG_FILE=/app/config/pressline.yaml \
    PATH="/app/.venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN groupadd --system --gid 10001 pressline \
    && useradd --system --uid 10001 --gid pressline --home-dir /app --no-create-home pressline

WORKDIR /app
COPY --from=builder /app/.venv /app/.venv
COPY alembic.ini ./
COPY migrations ./migrations
COPY config ./config

USER pressline
EXPOSE 8000
CMD ["uvicorn", "pressline.api.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
