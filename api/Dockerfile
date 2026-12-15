# syntax=docker/dockerfile:1
# Step 14: production image for the FastAPI backend.
#
#   docker build -t ai-workspace-api api/
#
# Two stages: "builder" has uv and installs the locked dependencies into /app/.venv;
# "runtime" copies only that venv + our code into a clean slim image (no uv, no build caches,
# no tests, no .env). It runs as a non-root user with production-safe defaults:
# ENVIRONMENT=production makes the API refuse to start with unsafe settings (app/config.py),
# and LLM_MODE=fake is refused there too. EMAIL_PROVIDER=demo: approved emails are shown in the
# app, never sent, until the deploy sets EMAIL_PROVIDER=resend with a key.
#
# Cloud Run needs linux/amd64. On an Apple Silicon Mac do NOT build here: Cloud Build or GitHub
# Actions build it on amd64 machines (see api/cloudbuild.yaml and DEPLOY.md).

ARG PYTHON_VERSION=3.12

# ---- 1. builder ------------------------------------------------------------------------------
FROM python:${PYTHON_VERSION}-slim-bookworm AS builder
COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /app

# Dependencies first (only pyproject + lock): this layer is cached until the lock file changes.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-dev --no-install-project

# Then the code (.dockerignore keeps out tests, evals, .env, caches).
COPY . /app
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev

# ---- 2. runtime ------------------------------------------------------------------------------
FROM python:${PYTHON_VERSION}-slim-bookworm AS runtime

# Feature 3: ffmpeg turns uploaded recordings into 16 kHz mono pieces for speech-to-text. It runs
# as a separate, short-lived process (core/audio/ffmpeg.py). No "recommended" packages.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# A fixed, unprivileged user. Files stay owned by root, so the app cannot modify its own code.
RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app

WORKDIR /app
COPY --from=builder /app /app

ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    ENVIRONMENT=production \
    LLM_MODE=real \
    EMAIL_PROVIDER=demo \
    PORT=8000

# The Kiwi model (kiwipiepy_model, ~100 MB) is a Python package in the venv: check at build
# time that it loads, so a broken image fails here and not on the first request.
RUN python -c "from core.retrieval.korean import load_analyzer; load_analyzer()"

USER app
EXPOSE 8000

# Liveness only (/health never touches the database). Platforms with their own health checks
# (Cloud Run's startup probe) use those; this one is for `docker run` / docker compose.
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/health' % os.environ.get('PORT', '8000'), timeout=4)"]

# One worker: every worker loads its own Kiwi (~0.4 GB); Cloud Run scales with instances instead.
# --proxy-headers: the platform's load balancer terminates HTTPS in front of us (https scheme).
# Per-IP rate limits do NOT trust uvicorn's client address (it takes the leftmost, client-written
# X-Forwarded-For entry); they use FORWARDED_IP_HOPS instead (core/ratelimit.py).
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port \"$PORT\" --proxy-headers --forwarded-allow-ips='*' --no-server-header"]
