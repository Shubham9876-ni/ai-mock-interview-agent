# syntax=docker/dockerfile:1
FROM ghcr.io/astral-sh/uv:0.13.13 AS uv-bin

FROM python:3.13-slim AS dependencies
COPY --from=uv-bin /uv /uvx /bin/
WORKDIR /app
ENV UV_PROJECT_ENVIRONMENT=/app/.venv \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1
COPY server/pyproject.toml server/uv.lock /app/server/
RUN uv sync --project /app/server --locked --no-dev --no-install-project

FROM python:3.13-slim AS runtime
ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONPATH=/app \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/home/app
WORKDIR /app
RUN groupadd --system app && useradd --system --gid app --home-dir /home/app app \
    && mkdir -p /app/uploads /home/app/.cache \
    && chown -R app:app /app /home/app
COPY --from=dependencies --chown=app:app /app/.venv /app/.venv
COPY --chown=app:app backend/ /app/backend/
COPY --chown=app:app modules/ /app/modules/
USER app
EXPOSE 8000
CMD ["uvicorn", "backend.app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
