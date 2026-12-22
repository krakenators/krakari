# Stage 1: Build SvelteKit static PWA bundle
FROM node:22-slim AS frontend-builder

WORKDIR /frontend

COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci

COPY frontend/ ./
RUN npm run build

# Stage 2: Hardened non-root FastAPI runtime serving API + static SvelteKit SPA
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LOCAL_STORAGE_DIR=/data/blobs

WORKDIR /app

# Install Python dependencies BEFORE copying app code for clean Docker layer caching
COPY pyproject.toml README.md ./
RUN pip install --no-cache-dir --upgrade pip setuptools wheel \
    && mkdir -p app \
    && touch app/__init__.py \
    && pip install --no-cache-dir --no-build-isolation . \
    && rm -rf app

COPY app ./app
COPY alembic.ini ./
COPY alembic ./alembic
COPY migrations ./migrations
COPY --from=frontend-builder /frontend/build ./static

RUN pip install --no-cache-dir --no-deps --no-build-isolation . \
    && pip uninstall -y setuptools wheel \
    && useradd --create-home --uid 1000 --shell /usr/sbin/nologin appuser \
    && mkdir -p /data/blobs \
    && chown -R appuser:appuser /app /data/blobs

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/live', timeout=3)" || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
