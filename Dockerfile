# syntax=docker/dockerfile:1

FROM python:3.15-slim AS build

WORKDIR /src
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir --disable-pip-version-check ".[server,postgres]"


FROM python:3.15-slim

LABEL org.opencontainers.image.source="https://github.com/n1ftyn1k/dhan-gateway" \
      org.opencontainers.image.description="Self-hosted REST gateway for the DhanHQ v2 API" \
      org.opencontainers.image.licenses="MIT"

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SERVICE_HOST=0.0.0.0 \
    SERVICE_PORT=5003

RUN useradd --system --uid 10001 --create-home gateway \
    && mkdir -p /app/data \
    && chown -R gateway:gateway /app

COPY --from=build /opt/venv /opt/venv

WORKDIR /app
USER gateway

# SQLite token store (default DATABASE_URL=sqlite:///./data/dhan_gateway.db)
VOLUME ["/app/data"]
EXPOSE 5003

HEALTHCHECK --interval=30s --timeout=10s --start-period=20s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"SERVICE_PORT\"]}/liveness', timeout=5)"

# `dhan-gateway` execs gunicorn with exactly ONE worker (plus threads): the
# token-renewal scheduler runs in-process, and more workers would each start
# their own scheduler and fire the daily renewal several times.
CMD ["dhan-gateway"]
