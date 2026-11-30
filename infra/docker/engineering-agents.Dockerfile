# Software Engineering Agents images.
#   target "worker":  Temporal workers (workflows, agents, sandbox). No benchmark data: hidden tests and reference
#                     patches never exist in the image the agents run in.
#   target "control": API + dashboard + benchmark evaluator (has evals/ and targets/).

FROM node:22-alpine AS dashboard
WORKDIR /dashboard
COPY dashboard/package.json dashboard/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY dashboard/ ./
RUN npm run build

FROM python:3.12-slim AS base
COPY --from=ghcr.io/astral-sh/uv:0.12.22 /uv /usr/local/bin/uv
# Security updates of the base image. Bump SECURITY_REFRESH when a scan finds a fixed package: a cached layer
# with the same command would otherwise keep the old packages.
ARG SECURITY_REFRESH=2026-11-30
RUN echo "security refresh $SECURITY_REFRESH" \
 && apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && apt-get install -y --no-install-recommends git ripgrep \
 && rm -rf /var/lib/apt/lists/*
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    ENGINEERING_AGENTS_DATA_DIR=/data
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-install-project --no-dev
COPY src/ ./src/
RUN uv sync --frozen --no-dev
# the wheelhouse index (what add_dependency may pin), without the benchmark
COPY targets/shopapi/requirements.txt ./targets/shopapi/requirements.txt
COPY targets/ledgerlib/requirements.txt ./targets/ledgerlib/requirements.txt
COPY targets/wheelhouse/ ./targets/wheelhouse/
COPY sandbox/images/tools.txt ./sandbox/images/tools.txt
RUN useradd --system --uid 10001 --home-dir /data engineering-agents && mkdir -p /data && chown engineering-agents /data \
 && git config --system safe.directory '*'

FROM base AS worker
USER engineering-agents
EXPOSE 9100
CMD ["engineering-agents", "worker", "--queues", "workflows,agents"]

FROM base AS control
COPY targets/ ./targets/
COPY evals/ ./evals/
COPY sandbox/ ./sandbox/
COPY --from=dashboard /dashboard/dist ./dashboard/dist
ENV ENGINEERING_AGENTS_DASHBOARD_DIR=/app/dashboard/dist
USER engineering-agents
EXPOSE 8000
CMD ["engineering-agents", "api"]
