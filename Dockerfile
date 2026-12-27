# ADDED: Install only the locked runtime packages.
FROM python:3.13-slim AS dependencies
COPY --from=ghcr.io/astral-sh/uv:0.13.6 /uv /bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev

FROM python:3.13-slim
WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY --from=dependencies /app/.venv .venv
COPY alembic.ini ./
COPY app app
COPY migrations migrations
COPY scripts/seed_admin.py scripts/evaluation.py scripts/
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=10s --start-period=5s --timeout=7s \
  CMD ["python", "-c", "from urllib.request import urlopen; urlopen('http://127.0.0.1:8000/ready', timeout=6)"]
# Keep the connection open between five-second rider pings.
CMD ["uvicorn", "app.main:asgi", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--timeout-keep-alive", "75"]
