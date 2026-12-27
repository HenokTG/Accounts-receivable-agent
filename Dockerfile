# One image serves the API and the web app.
FROM node:24-alpine AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.15-slim
COPY --from=ghcr.io/astral-sh/uv:0.13.14 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app/backend
# The packages change less often than the code, so they get a layer of their own.
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project --no-cache
COPY backend/ ./
RUN uv sync --frozen --no-dev --no-cache
COPY --from=web /web/dist /app/web

ENV PATH="/app/backend/.venv/bin:$PATH" PYTHONUNBUFFERED=1 WEB_DIR=/app/web
# Loading everything once leaves the compiled files in the image, so a small host starts sooner.
RUN alembic --help > /dev/null && python -c "import receivables.main, uvicorn, \
  receivables.adapters.stripe_billing, receivables.adapters.gemini"
RUN useradd --system --no-create-home agent
USER agent
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=40s \
  CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen(f\"http://127.0.0.1:{os.environ.get('PORT', '8000')}/healthz\")"]
# The database is brought up to date first; exec lets the server receive the stop signal.
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn receivables.main:create --factory --host 0.0.0.0 --port ${PORT:-8000}"]
