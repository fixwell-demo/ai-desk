FROM ghcr.io/astral-sh/uv:0.14.0 AS uv

FROM python:3.12-slim AS builder
COPY --from=uv /uv /uvx /bin/
ENV UV_PYTHON_DOWNLOADS=0 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
WORKDIR /app
# Dependencies first, so source edits do not invalidate this layer.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    uv sync --frozen --no-dev --no-install-project
COPY pyproject.toml uv.lock ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable

FROM python:3.12-slim
LABEL org.opencontainers.image.source=https://github.com/fixwell-demo/ai-desk
# Group and user with fixed ids, so that a Compose file can name the pair.
RUN groupadd --system --gid 10001 app && useradd --system --uid 10001 --gid app --no-create-home app
# Uploaded documents: outside the application, and writable by nobody else.
RUN install -d -m 0700 -o app -g app /data/uploads
WORKDIR /app
COPY --from=builder /app/.venv /app/.venv
COPY alembic.ini ./
COPY migrations ./migrations
COPY evals ./evals
COPY reports ./reports
COPY --chmod=755 docker/entrypoint.sh docker/migrate.sh ./docker/
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 EVALS_DIR=/app/evals REPORTS_DIR=/app/reports UPLOAD_DIR=/data/uploads
USER app
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"]
# No access log: it would record every visitor's IP address.
CMD ["uvicorn", "ai_desk.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
