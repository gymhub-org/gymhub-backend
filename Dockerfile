# GymHub backend (FastAPI). Build: docker build -t gymhub-backend:local .
# Runs behind a reverse proxy (Traefik in Dokploy), which terminates TLS.
FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Dependencies first so this layer is cached until requirements.txt changes.
COPY requirements.txt .
# pip is removed afterwards: it vendors an outdated setuptools (CVE-2025-47273) and is
# not needed at runtime.
RUN pip install -r requirements.txt && pip uninstall -y pip

# Application code stays owned by root: the runtime user can read it, not modify it.
COPY app/ app/
COPY alembic.ini .

# Build info reported by GET /health (set by release.yml).
ARG APP_VERSION=dev
ARG GIT_COMMIT=local
ENV APP_VERSION=$APP_VERSION GIT_COMMIT=$GIT_COMMIT

RUN useradd --system --no-create-home --uid 10001 app
USER 10001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"]

# The database is migrated once, before any worker starts (the container does not start if that fails).
# Then two worker processes by default (WEB_CONCURRENCY overrides): handlers are sync and run in a thread
# pool, so a second process also uses a second core.
CMD ["sh", "-c", "python -m app.migrate && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers ${WEB_CONCURRENCY:-2} --proxy-headers --forwarded-allow-ips=*"]
