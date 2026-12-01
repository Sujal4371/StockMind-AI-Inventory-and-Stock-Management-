# syntax=docker/dockerfile:1
# StockMind backend: one image for the API, the worker and the migrate job.

FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
RUN useradd --create-home --uid 10001 stockmind

FROM base AS deps
COPY requirements.txt ./
RUN pip install -r requirements.txt

# Development image: adds test tools; source is bind-mounted by docker-compose.dev.yml.
FROM deps AS dev
COPY requirements-dev.txt ./
RUN pip install -r requirements-dev.txt
COPY . .
USER stockmind
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--reload", "--no-proxy-headers", "--timeout-keep-alive", "75"]

# Runtime image (default).
FROM deps AS runtime
COPY alembic.ini pyproject.toml ./
COPY alembic ./alembic
COPY app ./app
USER stockmind
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=6 \
  CMD python -c "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2).status == 200 else 1)"
# --no-proxy-headers: client IPs are resolved by the app itself against TRUSTED_PROXIES.
# --timeout-keep-alive 75: idle connections must outlive the Next.js proxy's pooled sockets
# (Node drops idle sockets after 5 s). With uvicorn's default of 5 s both sides close at the
# same moment, and a request sent on a just-closed socket fails with ECONNRESET (a 500).
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers", "--timeout-keep-alive", "75"]
